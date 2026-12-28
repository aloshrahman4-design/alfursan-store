"""The decision the guardian expert makes, in Python, so it can be tested.

MQL5 cannot be compiled or run where this was written, so `guardian.mq5` would
otherwise ship on confidence alone. This module is the expert's logic transcribed
line for line: the expert is a thin shell that reads the terminal and calls the
same decision. Every rule below is tested, and the expert is a direct translation
of `verdict()` - if one changes, the other must.

What the guardian is for. Every bot position now carries a stop the broker itself
holds, so a dead bot no longer means an unbounded loss. One hole is left: PENDING
ORDERS. A buy stop sitting in the book will fire whether or not the bot is alive,
and the position it creates has nobody watching it, nobody to trail it, nobody to
notice the account is already underwater. That is the hole this closes.

Why it cancels rather than closes. Open positions have stops; closing them on a
heartbeat gap would realise real losses because a Python process hiccuped, which is
a cure worse than the disease. Pending orders have no such protection and no cost to
cancel. So the default is cancel-and-shout, and closing positions is opt-in - the
same split the risk engine already uses (RISK_KILL_CANCELS=1, RISK_KILL_CLOSES=0).

Three failure modes it must not have, each one tested:
  * Firing because the bot has not started yet. A heartbeat that never existed is
    not a heartbeat that stopped.
  * Firing repeatedly. One trip, one action, then it latches until the bot returns.
  * Touching anything that is not the bot's. Manual trades carry magic 0 and are the
    owner's business, dead bot or not.
"""

MANUAL_MAGIC = 0

# Reasons, as the expert reports them.
OK = "ok"
NO_HEARTBEAT_YET = "no_heartbeat_yet"
STALE = "stale"
UNREADABLE = "unreadable"
ALREADY_TRIPPED = "already_tripped"


def parse_heartbeat(text):
    """The heartbeat file holds one unix timestamp. Anything else is unreadable.

    Returns a float, or None. None is NOT zero: a corrupt file must not read as
    'last seen at the epoch', which would look like the oldest possible heartbeat
    and trip the guardian instantly.
    """
    if text is None:
        return None
    try:
        value = float(str(text).strip().split()[0])
    except (ValueError, IndexError, AttributeError):
        return None
    if value <= 0:
        return None
    return value


def verdict(now, beat, stale_secs, seen_before=False, tripped=False, grace_secs=0.0):
    """Should the guardian act?

    `beat` is the parsed heartbeat (None when the file is missing or corrupt).
    `seen_before` records that a valid heartbeat has been read at least once in this
    run - without it, a terminal started before the bot would cancel the book on the
    first timer tick.
    """
    if tripped:
        return {"act": False, "why": ALREADY_TRIPPED}

    if beat is None:
        # Never seen one: the bot has not started. Seen one and now it is gone or
        # corrupt: that IS a failure, and it counts.
        if not seen_before:
            return {"act": False, "why": NO_HEARTBEAT_YET}
        return {"act": True, "why": UNREADABLE, "age": None}

    age = float(now) - float(beat)
    if age < 0:
        # A heartbeat from the future means the clocks disagree, not that the bot is
        # healthy. Treat it as fresh - acting on a clock skew would be worse - but a
        # skew beyond the grace is reported so it can be seen.
        if abs(age) > max(float(grace_secs), 60.0):
            return {"act": False, "why": UNREADABLE, "age": age, "skew": True}
        return {"act": False, "why": OK, "age": age}

    if age > float(stale_secs):
        return {"act": True, "why": STALE, "age": age}
    return {"act": False, "why": OK, "age": age}


def is_ours(magic, magics):
    """Magic 0 is the owner's own hand and is never the guardian's business."""
    try:
        m = int(magic)
    except (TypeError, ValueError):
        return False
    if m == MANUAL_MAGIC:
        return False
    return m in set(int(x) for x in (magics or ()))


def targets(orders, positions, magics, close_positions=False):
    """What the guardian would act on, given the book.

    Pending orders always; positions only when the owner has opted in.
    """
    out = {"cancel": [], "close": []}
    for o in orders or []:
        if is_ours(o.get("magic"), magics):
            out["cancel"].append(str(o.get("id")))
    if close_positions:
        for p in positions or []:
            if is_ours(p.get("magic"), magics):
                out["close"].append(str(p.get("id")))
    return out


# --- the writing side: what the bot must do for any of this to work ------------------
import os
import time as _time

HEARTBEAT_NAME = os.environ.get("GUARDIAN_FILE", "rh_heartbeat.txt")
HEARTBEAT_SECS = float(os.environ.get("GUARDIAN_BEAT_SECS", "20"))


def heartbeat_path(data_path, name=None):
    """Where the expert looks: the terminal's own MQL5\\Files sandbox.

    An expert can only read inside that folder, so the bot must write there and
    nowhere else. The path comes from the terminal itself rather than being guessed,
    because a machine with two installations has two of them.
    """
    if not data_path:
        return None
    return os.path.join(str(data_path), "MQL5", "Files", name or HEARTBEAT_NAME)


def write_heartbeat(path, now=None):
    """Write the timestamp, and never raise into the trading path.

    Written to a temporary file and moved into place, so the expert can never read a
    half-written line and conclude the bot has died.
    """
    if not path:
        return False
    stamp = int(now if now is not None else _time.time())
    tmp = f"{path}.tmp"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, "w", encoding="ascii") as fh:
            fh.write(f"{stamp}\n")
        os.replace(tmp, path)
        return True
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return False
