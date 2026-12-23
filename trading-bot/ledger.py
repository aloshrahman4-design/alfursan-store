"""An append-only record of what the bot did, next to what it cost.

The account's own history already answers "did this make money" - `grid.history_report`
reads the broker's closed deals and does not trust anything this process believes. What
the broker cannot answer is *why*: which rule opened the trade, what the spread was at
that second, how far the trade went against us before it came back, and whether the stop
that is about to be made mandatory would have cut a winner short.

That last question is the reason this file exists. The measured numbers say the bot wins
75.8% of the time and still loses money, because the average loss is four times the
average win. Capping the loss is the one change that flips the sign - and it is also the
one change that can make things worse, by turning trades that would have recovered into
realised losses. Nobody can settle that from the broker's history, because the history
only records what happened under the old rule. It needs the distance each trade travelled
against us before it finished: MAE. Without that field every argument about stop distance
is a matter of opinion.

So the rules here are:
  * it never raises into the trading path - a journal that can break a stop is worse
    than no journal,
  * it appends, never rewrites, so a crash mid-write costs one line and not the file,
  * and it records the inputs of a decision, not only its outcome, because an outcome
    without its inputs cannot be learned from.
"""
import json
import math
import os
import time
from datetime import datetime, timedelta, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _f(name, default):
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return float(default)


LEDGER_ENABLED = os.environ.get("LEDGER_ENABLED", "1") not in ("0", "false", "no")
LEDGER_PATH = os.environ.get("LEDGER_PATH") or os.path.join(BASE_DIR, "ledger.jsonl")
LEDGER_MAX_MB = _f("LEDGER_MAX_MB", 8.0)

# Events. Kept as plain strings so an old file stays readable by new code.
OPEN = "open"             # the bot opened a position
CLOSE = "close"           # a bot position left the book, however it left
STOP_SET = "stop_set"     # a broker stop was accepted
STOP_FAIL = "stop_fail"   # a broker stop was refused, or came back empty
BLOCKED = "blocked"       # an entry was refused by a cap or the kill switch
KILL = "kill"             # the account-level switch tripped
NOTE = "note"             # anything else worth being able to grep for later

_last_error = ""          # surfaced by /risk so a silently broken journal is visible
_writes = 0


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --- the live side: what a position did while it was open ----------------------------
#
# MAE and MFE cannot be read after the fact. They have to be watched. `track` is called
# from the loop that already reads positions, so it costs no extra broker request.
_live = {}


def track(pid, profit, **extra):
    """Remember the worst and best this position has been. Returns its running record."""
    pid = str(pid)
    rec = _live.get(pid)
    if rec is None:
        rec = {"mae": 0.0, "mfe": 0.0, "first_seen": time.time(), "ticks": 0}
        _live[pid] = rec
    try:
        x = float(profit)
    except (TypeError, ValueError):
        return rec
    rec["mae"] = min(rec["mae"], x)
    rec["mfe"] = max(rec["mfe"], x)
    rec["last"] = x
    rec["ticks"] = rec.get("ticks", 0) + 1
    if extra:
        rec.update(extra)
    return rec


def excursion(pid):
    """What `track` has gathered for this position, or zeros if it was never seen."""
    return dict(_live.get(str(pid)) or {"mae": 0.0, "mfe": 0.0, "ticks": 0})


def forget(pid):
    return _live.pop(str(pid), None)


def live_count():
    return len(_live)


def reset():
    """Only for tests - drops the in-memory excursion table."""
    _live.clear()


# --- the durable side ----------------------------------------------------------------
def _rotate(path, max_mb):
    """Move the file aside once it is large, keeping exactly one previous generation.

    Rotation happens before the write, never during it, so a line is never split across
    two files.
    """
    try:
        if max_mb <= 0 or not os.path.exists(path):
            return
        if os.path.getsize(path) < max_mb * 1024 * 1024:
            return
        old = path + ".1"
        if os.path.exists(old):
            os.remove(old)
        os.replace(path, old)
    except OSError:
        pass          # a journal that cannot rotate still writes; it just grows


def write(event, path=None, **fields):
    """Append one row. Returns the row, or {} when disabled or on failure.

    Never raises. Every caller of this is on the path of a real trade, and there is no
    failure here worth interrupting that for.
    """
    global _last_error, _writes
    row = {"t": now_iso(), "event": str(event)}
    for k, v in fields.items():
        if v is None:
            continue
        row[k] = v
    if not LEDGER_ENABLED:
        return {}
    target = path or LEDGER_PATH
    try:
        _rotate(target, LEDGER_MAX_MB)
        line = json.dumps(row, ensure_ascii=False, default=str)
        if "\n" in line:                       # json.dumps escapes these, but be sure
            line = line.replace("\n", " ")
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        _writes += 1
        _last_error = ""
    except Exception as e:                     # noqa: BLE001 - deliberately total
        _last_error = f"{type(e).__name__}: {str(e)[:120]}"
        return {}
    return row


def opened(pid, symbol, side, lot, price, stop=None, risk=None, magic=None,
           spread=None, reason="", path=None, **extra):
    return write(OPEN, path=path, id=str(pid), symbol=symbol, side=side, lot=lot,
                 price=price, stop=stop, risk=risk, magic=magic, spread=spread,
                 reason=reason, **extra)


def closed(pid, symbol=None, profit=None, price=None, why="", path=None, **extra):
    """Record the close together with how far the trade travelled each way.

    `mae` is the field that later answers whether a tighter stop would have helped or
    hurt: a losing trade whose MAE never reached the stop distance was not saved by the
    old rule, and a winning trade whose MAE went past it would have been cut short.
    """
    ex = excursion(pid)
    row = write(CLOSE, path=path, id=str(pid), symbol=symbol, profit=profit,
                price=price, why=why, mae=round(ex.get("mae", 0.0), 2),
                mfe=round(ex.get("mfe", 0.0), 2), ticks=ex.get("ticks", 0), **extra)
    forget(pid)
    return row


def blocked(why, symbol=None, detail="", path=None, **extra):
    return write(BLOCKED, path=path, symbol=symbol, why=why, detail=detail, **extra)


def health():
    return {"enabled": LEDGER_ENABLED, "path": LEDGER_PATH, "writes": _writes,
            "error": _last_error, "tracking": len(_live),
            "size": (os.path.getsize(LEDGER_PATH)
                     if os.path.exists(LEDGER_PATH) else 0)}


# --- reading it back -----------------------------------------------------------------
def read_rows(days=None, event=None, path=None, limit=200000):
    """Every row, newest last. A corrupt line is skipped, not fatal."""
    target = path or LEDGER_PATH
    out = []
    cutoff = None
    if days:
        cutoff = datetime.now(timezone.utc) - timedelta(days=float(days))
    for name in (target + ".1", target):        # oldest generation first
        if not os.path.exists(name):
            continue
        try:
            with open(name, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(row, dict):
                        continue
                    if event and row.get("event") != event:
                        continue
                    if cutoff is not None:
                        try:
                            when = datetime.fromisoformat(str(row.get("t")))
                            if when.tzinfo is None:
                                when = when.replace(tzinfo=timezone.utc)
                            if when < cutoff:
                                continue
                        except ValueError:
                            pass        # an unparseable date is kept, not silently cut
                    out.append(row)
                    if len(out) >= limit:
                        return out
        except OSError:
            continue
    return out


def summary(rows):
    """Aggregate closed trades. Pure - give it rows, get numbers, no files touched."""
    closes = [r for r in rows if r.get("event") == CLOSE]
    res = []
    for r in closes:
        try:
            res.append(float(r.get("profit")))
        except (TypeError, ValueError):
            continue
    wins = [x for x in res if x > 0]
    losses = [x for x in res if x < 0]
    gw, gl = sum(wins), -sum(losses)
    aw = (gw / len(wins)) if wins else 0.0
    al = (gl / len(losses)) if losses else 0.0
    rate = (len(wins) / len(res)) if res else 0.0
    # How far the winners had to go under water to get where they went. A stop placed
    # inside this distance would have turned them into losers.
    win_mae = [abs(float(r.get("mae") or 0.0)) for r in closes
               if (r.get("profit") or 0) > 0]
    win_mae.sort()
    return {
        "trades": len(res), "wins": len(wins), "losses": len(losses),
        "gross_win": round(gw, 2), "gross_loss": round(gl, 2),
        "avg_win": round(aw, 2), "avg_loss": round(al, 2),
        "win_rate": round(rate * 100, 1),
        "net": round(sum(res), 2),
        "pf": (round(gw / gl, 2) if gl else None),
        "expectancy": round(rate * aw - (1 - rate) * al, 3) if res else 0.0,
        "blocked": sum(1 for r in rows if r.get("event") == BLOCKED),
        "stop_fail": sum(1 for r in rows if r.get("event") == STOP_FAIL),
        "worst_winner_mae": round(-win_mae[-1], 2) if win_mae else 0.0,
        # The 90th percentile, by index rather than interpolation. `ceil` keeps small
        # samples honest: with two winners the p90 must be the deeper of the two, and
        # a plain int() would have handed back the shallower one.
        "p90_winner_mae": (round(-win_mae[min(len(win_mae) - 1,
                                              int(math.ceil(len(win_mae) * 0.9)) - 1)], 2)
                           if win_mae else 0.0),
    }
