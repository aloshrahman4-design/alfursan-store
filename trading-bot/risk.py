"""The rules that decide whether a trade may exist, and how large its loss may be.

Everything here is a pure function over numbers the caller has already read. No broker,
no network, no clock - so every rule can be tested against hand-worked arithmetic, which
is the only way to trust a file whose job is to cap losses.

Why it exists, in one calculation. The account's real history: 2308 closed trades, 75.8%
of them winners, average win 4.52$, average loss 18.90$.

    expectancy = 0.758 x 4.52 - 0.242 x 18.90 = -1.15$ per trade
    over 2308 trades                          = -2,648$

and the account actually lost 2,537.80$. The strategy picks direction well; it is the
size of the losing tail that loses the money. At a 75.8% win rate the average loss has to
come down to 14.16$ merely to break even, and to 10.89$ for a profit factor of 1.3. That
single number is the lever, so this file's first duty is to make it impossible for a bot
position to exist without a loss limit the broker itself will enforce.

Two things it deliberately does NOT do:

  * It does not widen a stop quietly. When the broker's minimum distance would cost more
    than the permitted loss, the honest answer is a smaller lot, and if the smallest
    tradable lot is still too much, no trade. A stop silently moved to three times the
    requested distance keeps the promise's words and breaks its meaning.
  * It does not close anything by itself. Refusing to open is reversible; closing is not.
    The account switch stops new entries and shouts; closing the book stays a decision
    the owner makes, unless he turns RISK_KILL_CLOSES on himself.

And one it refuses to guess at: a position whose contract size is unknown gets no
dollar-denominated stop at all, because every number downstream would be fiction.
"""
import math
import os

MANUAL_MAGIC = 0          # never ours, never counted, never touched


def _f(name, default):
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return float(default)


def _i(name, default):
    try:
        return int(float(os.environ.get(name, default)))
    except (TypeError, ValueError):
        return int(default)


def _b(name, default="1"):
    return os.environ.get(name, default) not in ("0", "false", "no", "")


RISK_ENABLED = _b("RISK_ENABLED", "1")

# --- the loss cap --------------------------------------------------------------------
# 10$ sits under the 14.16$ break-even and near the 10.89$ that would put the profit
# factor at 1.3. It is a starting point to be measured, not a law: ledger.summary()
# reports how deep the winners had to go under water, which is what says whether this
# number is cutting winners short.
RISK_STOP_DOLLARS = _f("RISK_STOP_DOLLARS", 10.0)
# Padding over the broker's own minimum distance, so a stop is not rejected by a tick.
RISK_STOP_PAD_TICKS = _f("RISK_STOP_PAD_TICKS", 10.0)

# --- how much may be open at once ----------------------------------------------------
RISK_MAX_POSITIONS = _i("RISK_MAX_POSITIONS", 6)
RISK_MAX_LOTS_SYMBOL = _f("RISK_MAX_LOTS_SYMBOL", 0.10)
RISK_MAX_LOTS_GROUP = _f("RISK_MAX_LOTS_GROUP", 0.15)
RISK_MAX_LOTS_TOTAL = _f("RISK_MAX_LOTS_TOTAL", 0.20)

# Gold and bitcoin are both priced in dollars and both sold off together in every
# liquidity squeeze of the last few years. Sharing one lot budget is not a claim that
# they are the same trade - it is a refusal to let the account hold two full-sized
# positions and call it diversification. Split them with
# RISK_GROUPS="XAU:metals,BTC:crypto" when you want them budgeted apart.
_DEFAULT_GROUPS = "XAU:risk,XAG:risk,BTC:risk,ETH:risk"


def _parse_groups(raw):
    out = []
    for part in str(raw or "").split(","):
        part = part.strip()
        if not part or ":" not in part:
            continue
        prefix, name = part.split(":", 1)
        prefix, name = prefix.strip().upper(), name.strip()
        if prefix and name:
            out.append((prefix, name))
    return out


RISK_GROUPS = _parse_groups(os.environ.get("RISK_GROUPS", _DEFAULT_GROUPS))

# --- the account switch --------------------------------------------------------------
RISK_FLOAT_DD_PCT = _f("RISK_FLOAT_DD_PCT", 8.0)      # equity below balance by this much
RISK_DAY_LOSS_PCT = _f("RISK_DAY_LOSS_PCT", 5.0)      # realised, since midnight UTC
RISK_MARGIN_FLOOR_PCT = _f("RISK_MARGIN_FLOOR_PCT", 300.0)
RISK_KILL_CLOSES = _b("RISK_KILL_CLOSES", "0")        # off: it never closes by itself


def settings():
    """Every live value in one dict, so /risk prints what is actually in force."""
    return {
        "enabled": RISK_ENABLED, "stop_dollars": RISK_STOP_DOLLARS,
        "pad_ticks": RISK_STOP_PAD_TICKS, "max_positions": RISK_MAX_POSITIONS,
        "max_lots_symbol": RISK_MAX_LOTS_SYMBOL, "max_lots_group": RISK_MAX_LOTS_GROUP,
        "max_lots_total": RISK_MAX_LOTS_TOTAL, "float_dd_pct": RISK_FLOAT_DD_PCT,
        "day_loss_pct": RISK_DAY_LOSS_PCT, "margin_floor_pct": RISK_MARGIN_FLOOR_PCT,
        "kill_closes": RISK_KILL_CLOSES, "groups": list(RISK_GROUPS),
    }


# --- rounding ------------------------------------------------------------------------
# A stop is rounded AWAY from the entry, never to-nearest. Rounding a buy's stop up by
# half a tick shortens the distance, and a distance that lands under the broker's
# minimum comes back as a rejection - which, on the entry path, means a position opens
# unprotected or does not open at all. Away is the only safe direction.
def floor_to(x, digits):
    q = 10.0 ** int(digits)
    return math.floor(float(x) * q + 1e-9) / q


def ceil_to(x, digits):
    q = 10.0 ** int(digits)
    return math.ceil(float(x) * q - 1e-9) / q


def money_to_distance(cash, volume, contract):
    """Price distance that costs `cash` on `volume` lots of a `contract`-unit instrument.

    Gold is 100 ounces a lot, so 0.01 lots move 1$ per 1$ of price. Bitcoin is 1 coin a
    lot, so 0.01 lots move 0.01$ per 1$ of price - the same ten-dollar stop is 10 price
    units on gold and 1000 on bitcoin. Returns None when the inputs cannot answer it;
    every caller must treat None as "do not trade", not as zero.
    """
    try:
        cash, volume, contract = float(cash), float(volume), float(contract)
    except (TypeError, ValueError):
        return None
    per = volume * contract
    if per <= 0 or cash <= 0 or not math.isfinite(per) or not math.isfinite(cash):
        return None
    return cash / per


def distance_to_money(distance, volume, contract):
    try:
        return abs(float(distance)) * float(volume) * float(contract)
    except (TypeError, ValueError):
        return 0.0


def size_for_risk(cash, distance, contract, min_lot=0.01, lot_step=0.01, max_lot=None):
    """The largest lot whose loss at `distance` stays within `cash`.

    This is the answer when the broker will not accept a stop as close as the money
    wanted. Widening the stop and keeping the lot would quietly multiply the risk;
    shrinking the lot keeps the promise. Rounds DOWN to the broker's step, and returns
    None when even the minimum lot costs more than permitted - which means no trade.
    """
    try:
        cash, distance, contract = float(cash), float(distance), float(contract)
        min_lot, lot_step = float(min_lot), float(lot_step)
    except (TypeError, ValueError):
        return None
    if cash <= 0 or distance <= 0 or contract <= 0 or lot_step <= 0:
        return None
    raw = cash / (distance * contract)
    steps = math.floor(raw / lot_step + 1e-9)
    lot = round(steps * lot_step, 8)
    if max_lot:
        lot = min(lot, float(max_lot))
    if lot < min_lot - 1e-9:
        return None
    return round(lot, 8)


def plan_stop(side, ref, volume, contract, digits=2, cash=None, gap=0.0, spread=0.0,
              min_lot=0.01, lot_step=0.01):
    """Work out the stop for an entry, or say why there must not be one.

    `ref` is the price the position will open at: the ask for a buy, the bid for a sell.
    `gap` is the broker's minimum stop distance in price units, `spread` the live spread.

    Returns a dict. `ok` False means DO NOT OPEN - the reason is in `why`, in Arabic,
    ready to show. `ok` True carries `stop`, the real `risk` in dollars, and `lot`, which
    may be smaller than the volume asked for when the broker's minimum distance forced it
    down. `shrank` is True in exactly that case, so the caller can say so out loud.
    """
    out = {"ok": False, "stop": None, "lot": None, "risk": None, "distance": None,
           "shrank": False, "why": "", "side": side, "ref": ref}
    try:
        ref = float(ref)
        volume = float(volume)
        digits = int(digits)
        gap = float(gap or 0.0)
        spread = max(0.0, float(spread or 0.0))
    except (TypeError, ValueError):
        out["why"] = "أرقام الدخول مو صالحة — ما أفتح."
        return out
    if side not in ("buy", "sell"):
        out["why"] = f"اتجاه مو معروف `{side}` — ما أفتح."
        return out
    if ref <= 0 or volume <= 0:
        out["why"] = "السعر أو الحجم صفر — ما أفتح."
        return out
    try:
        contract = float(contract or 0)
    except (TypeError, ValueError):
        contract = 0.0
    if contract <= 0:
        # The one thing that cannot be worked around. Without the contract size the
        # dollar figure is a guess, and a guessed loss cap is not a loss cap.
        out["why"] = ("ما أعرف حجم عقد هذه الأداة، فما أكدر أحوّل الدولار لمسافة سعر — "
                      "ما أفتح. جرّب `/spec`.")
        return out

    cash = float(RISK_STOP_DOLLARS if cash is None else cash)
    if cash <= 0:
        out["why"] = "حد الخسارة صفر — ما أفتح."
        return out

    tick = 10.0 ** -digits
    floor_dist = gap + spread + RISK_STOP_PAD_TICKS * tick   # what the broker will take
    want_dist = money_to_distance(cash, volume, contract)
    if want_dist is None:
        out["why"] = "ما كدرت أحسب مسافة الوقف — ما أفتح."
        return out

    lot, shrank = volume, False
    distance = want_dist
    if floor_dist > want_dist:
        # The broker will not hold a stop this close. Keep the money cap and cut the
        # size, rather than keep the size and let the loss grow to fit.
        distance = floor_dist
        smaller = size_for_risk(cash, distance, contract, min_lot, lot_step, volume)
        if smaller is None:
            out["why"] = (
                f"أقرب وقف يقبله الوسيط بُعده `{round(distance, digits)}` وهذا يكلّف أكثر "
                f"من `{cash:g}$` حتى بأصغر حجم `{min_lot:g}` — ما أفتح.")
            return out
        if smaller < volume - 1e-9:
            lot, shrank = smaller, True

    # Round away from the entry so the distance can only grow, never shrink below the
    # broker's minimum.
    if side == "buy":
        stop = floor_to(ref - distance, digits)
    else:
        stop = ceil_to(ref + distance, digits)
    real_dist = abs(ref - stop)
    if real_dist <= 0:
        out["why"] = "الوقف طلع على نفس سعر الدخول — ما أفتح."
        return out
    out.update(ok=True, stop=stop, lot=round(lot, 8), distance=round(real_dist, digits),
               risk=round(distance_to_money(real_dist, lot, contract), 2), shrank=shrank)
    if shrank:
        out["why"] = (f"صغّرت الحجم من `{volume:g}` إلى `{out['lot']:g}` حتى يبقى "
                      f"الوقف داخل `{cash:g}$`")
    return out


# --- what is open right now ----------------------------------------------------------
def group_of(symbol, groups=None):
    """Which lot budget this instrument draws on. Longest matching prefix wins."""
    name = str(symbol or "").upper()
    best, best_len = "other", -1
    for prefix, label in (groups if groups is not None else RISK_GROUPS):
        if name.startswith(prefix) and len(prefix) > best_len:
            best, best_len = label, len(prefix)
    return best


def is_ours(position, magics):
    """A position the bot may count and manage. Magic 0 is the owner's hand - never."""
    try:
        m = int(position.get("magic") or 0)
    except (TypeError, ValueError):
        return False
    if m == MANUAL_MAGIC:
        return False
    return m in set(int(x) for x in magics)


def exposure(positions, magics, groups=None):
    """Lots and counts the bot is responsible for, by symbol, by group, and in total."""
    per_symbol, per_group = {}, {}
    total = 0.0
    count = 0
    unprotected = []
    for p in positions or []:
        if not is_ours(p, magics):
            continue
        try:
            vol = float(p.get("volume") or 0)
        except (TypeError, ValueError):
            vol = 0.0
        sym = p.get("symbol") or ""
        grp = group_of(sym, groups)
        per_symbol[sym] = round(per_symbol.get(sym, 0.0) + vol, 8)
        per_group[grp] = round(per_group.get(grp, 0.0) + vol, 8)
        total = round(total + vol, 8)
        count += 1
        sl = p.get("stopLoss")
        try:
            has = sl is not None and float(sl) > 0
        except (TypeError, ValueError):
            has = False
        if not has:
            unprotected.append(p)
    return {"count": count, "total": total, "symbol": per_symbol, "group": per_group,
            "unprotected": unprotected}


def cap_breach(symbol, lot, positions, magics, groups=None, limits=None):
    """Reason this entry must not open, or None when every cap still has room.

    Checks the state AFTER the proposed trade, which is the state that matters.
    """
    if not RISK_ENABLED:
        return None
    lim = dict(settings())
    lim.update(limits or {})
    try:
        lot = float(lot or 0)
    except (TypeError, ValueError):
        return "حجم الصفقة مو رقم — ما أفتح."
    if lot <= 0:
        return "حجم الصفقة صفر — ما أفتح."
    e = exposure(positions, magics, groups)
    grp = group_of(symbol, groups)
    after_sym = round(e["symbol"].get(symbol, 0.0) + lot, 8)
    after_grp = round(e["group"].get(grp, 0.0) + lot, 8)
    after_tot = round(e["total"] + lot, 8)
    if e["count"] + 1 > int(lim["max_positions"]):
        return (f"عدد صفقات البوت وصل الحد `{int(lim['max_positions'])}` "
                f"(مفتوح `{e['count']}`) — ما أفتح زيادة.")
    if after_sym > float(lim["max_lots_symbol"]) + 1e-9:
        return (f"لوتات `{symbol}` راح تصير `{after_sym:g}` والحد "
                f"`{float(lim['max_lots_symbol']):g}` — ما أفتح.")
    if after_grp > float(lim["max_lots_group"]) + 1e-9:
        return (f"مجموعة `{grp}` راح تصير `{after_grp:g}` لوت والحد "
                f"`{float(lim['max_lots_group']):g}` — ما أفتح.")
    if after_tot > float(lim["max_lots_total"]) + 1e-9:
        return (f"مجموع لوتات البوت راح يصير `{after_tot:g}` والحد "
                f"`{float(lim['max_lots_total']):g}` — ما أفتح.")
    return None


# --- the account switch --------------------------------------------------------------
def float_dd_pct(balance, equity):
    """How far equity has fallen below balance, as a percentage of balance.

    This is the number the video showed and the account summary hides: balance 2713,
    equity 2074 - the bot booking small wins while the open book bled 31%.
    """
    try:
        balance, equity = float(balance), float(equity)
    except (TypeError, ValueError):
        return 0.0
    if balance <= 0:
        return 0.0
    drop = balance - equity
    return round(max(0.0, drop) / balance * 100.0, 2)


def kill_verdict(balance, equity, margin_level=None, day_realized=0.0, limits=None):
    """Should the bot stop opening? Returns a dict; `tripped` False means carry on.

    `day_realized` is the realised result since midnight UTC - negative is a loss.
    `margin_level` is the broker's percentage, None when it could not be read, in which
    case that one check is skipped rather than guessed.
    """
    lim = dict(settings())
    lim.update(limits or {})
    dd = float_dd_pct(balance, equity)
    reasons = []
    if not RISK_ENABLED:
        return {"tripped": False, "reasons": [], "dd_pct": dd, "day_pct": 0.0,
                "closes": False, "enabled": False}
    try:
        balance = float(balance)
    except (TypeError, ValueError):
        balance = 0.0
    day_pct = 0.0
    try:
        day_realized = float(day_realized or 0.0)
        if balance > 0 and day_realized < 0:
            day_pct = round(-day_realized / balance * 100.0, 2)
    except (TypeError, ValueError):
        day_pct = 0.0

    if float(lim["float_dd_pct"]) > 0 and dd >= float(lim["float_dd_pct"]):
        reasons.append(f"الخسارة العائمة `{dd}%` من الرصيد والحد "
                       f"`{float(lim['float_dd_pct']):g}%`")
    if float(lim["day_loss_pct"]) > 0 and day_pct >= float(lim["day_loss_pct"]):
        reasons.append(f"خسارة اليوم المحققة `{day_pct}%` والحد "
                       f"`{float(lim['day_loss_pct']):g}%`")
    if margin_level is not None:
        try:
            ml = float(margin_level)
            if ml > 0 and float(lim["margin_floor_pct"]) > 0 \
                    and ml < float(lim["margin_floor_pct"]):
                reasons.append(f"مستوى الهامش `{ml:g}%` تحت الأرضية "
                               f"`{float(lim['margin_floor_pct']):g}%`")
        except (TypeError, ValueError):
            pass
    return {"tripped": bool(reasons), "reasons": reasons, "dd_pct": dd,
            "day_pct": day_pct, "closes": bool(lim["kill_closes"]), "enabled": True}


# --- the arithmetic that justifies all of the above ----------------------------------
def expectancy(win_rate_pct, avg_win, avg_loss):
    """Dollars per trade. Negative means the strategy loses money by design."""
    try:
        p = float(win_rate_pct) / 100.0
        return round(p * float(avg_win) - (1 - p) * abs(float(avg_loss)), 4)
    except (TypeError, ValueError, ZeroDivisionError):
        return 0.0


def breakeven_avg_loss(win_rate_pct, avg_win):
    """The average loss at which this win rate breaks even. The lever, in one number."""
    try:
        p = float(win_rate_pct) / 100.0
        if p >= 1.0 or p <= 0.0:
            return None
        return round(p * float(avg_win) / (1 - p), 2)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def avg_loss_for_pf(win_rate_pct, avg_win, target_pf):
    """The average loss that would reach a given profit factor."""
    try:
        p = float(win_rate_pct) / 100.0
        target_pf = float(target_pf)
        if p >= 1.0 or p <= 0.0 or target_pf <= 0:
            return None
        return round(p * float(avg_win) / ((1 - p) * target_pf), 2)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def breakeven_win_rate(avg_win, avg_loss):
    try:
        aw, al = float(avg_win), abs(float(avg_loss))
        if aw + al <= 0:
            return None
        return round(al / (aw + al) * 100.0, 1)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
