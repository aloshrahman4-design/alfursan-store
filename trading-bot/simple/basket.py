"""The whole idea of the bot, as arithmetic, with nothing that talks to a broker.

The owner described it in one breath, and this file is that description and nothing
more:

    "It puts out pending buy and sell orders. Say a sell trend comes: price falls,
     the trades go into profit, and it starts securing. It secures and walks with
     the move, and the moment the move turns, it is already secured and closes in
     profit. Not one trade - ALL the trades in profit from that sell, it secures
     them together."

So there are exactly three ideas here:

  1. A LADDER of pending stop orders on both sides of the price. Whichever way the
     market goes, they fill one after another.
  2. A BASKET: every filled position on one side is managed as a single thing, not
     as individuals. That is the part most bots get wrong and the part the owner
     was clearest about - "كلها يحجزها مباشرة".
  3. A TRAIL on the basket's combined profit. Once it has made enough to be worth
     keeping, the best figure seen is remembered, and the basket closes as soon as
     it gives back more than a set amount of that best figure.

Everything is kept separate from the broker so the logic can be read, tested, and
watched in a dry run before a single real order exists. Nothing here places, closes,
or modifies anything; it only ever answers "what should happen now".
"""


class Config:
    """Every number the bot uses, in one place, with no hidden defaults elsewhere."""

    def __init__(self, symbol="XAUUSD", lot=0.01, levels=3, step=1.00,
                 first_gap=0.50, stop_dollars=10.0,
                 secure_at=0.30, give_back=0.20, keep_min=0.0,
                 max_positions=12, max_loss=40.0, digits=2, contract=100.0):
        self.symbol = symbol
        self.lot = float(lot)              # size of each rung
        self.levels = int(levels)          # rungs per side
        self.step = float(step)            # price gap between rungs
        self.first_gap = float(first_gap)  # gap from price to the first rung
        # Per position, at the broker. This is the one number that turned a 525$
        # loss into a 10$ one on the owner's own account, so it is not optional.
        self.stop_dollars = float(stop_dollars)
        # The basket must make at least this before securing means anything. Below
        # it, the trail would fire on noise and pay the spread for nothing.
        self.secure_at = float(secure_at)
        # How much of the best figure the basket may give back before it closes.
        self.give_back = float(give_back)
        # Once armed, never hand back more than this. 0 means never close in loss.
        self.keep_min = float(keep_min)
        self.max_positions = int(max_positions)
        self.max_loss = float(max_loss)    # the basket's own stop, in dollars
        self.digits = int(digits)
        self.contract = float(contract)    # 100 oz for gold, 1 coin for bitcoin


# --- the ladder -----------------------------------------------------------------------
def ladder(price, cfg):
    """Where the pending orders belong, given a price.

    Buy stops sit above and sell stops below, so the market has to move to reach
    them. The first rung is `first_gap` away - placing it on top of the price gets
    it rejected by the broker and fills it on noise if it is not.
    """
    buys, sells = [], []
    for i in range(cfg.levels):
        offset = cfg.first_gap + i * cfg.step
        buys.append(round(price + offset, cfg.digits))
        sells.append(round(price - offset, cfg.digits))
    return {"buy": buys, "sell": sells}


def missing(wanted, existing, tol=None):
    """Which rungs are not in the book yet.

    Compared with a tolerance rather than exactly: a price that came back from the
    broker rounded differently is the same rung, and treating it as missing would
    stack a second order on top of the first on every single tick.
    """
    if tol is None:
        tol = 1e-9
    out = []
    for w in wanted:
        if not any(abs(float(e) - float(w)) <= tol for e in existing):
            out.append(w)
    return out


def stale(existing, wanted, tol=None):
    """Rungs in the book that no longer belong - the ladder has moved on."""
    if tol is None:
        tol = 1e-9
    out = []
    for e in existing:
        if not any(abs(float(e) - float(w)) <= tol for w in wanted):
            out.append(e)
    return out


# --- the basket -------------------------------------------------------------------------
def summarise(positions, side):
    """Everything open on one side, added up as one thing.

    `profit` is the combined figure. That is the whole point: the basket lives or
    dies together, so a single rung being underwater is not a reason to do anything
    while the group as a whole is ahead.
    """
    rows = [p for p in (positions or []) if str(p.get("side", "")).lower() == side]
    return {
        "side": side,
        "count": len(rows),
        "lots": round(sum(float(p.get("volume", 0)) for p in rows), 8),
        "profit": round(sum(float(p.get("profit", 0)) for p in rows), 2),
        "ids": [p.get("id") for p in rows],
    }


HOLD, CLOSE = "hold", "close"


def decide(profit, peak, armed, cfg):
    """What to do with a basket right now.

    `peak` is the best combined profit this basket has shown, `armed` whether it has
    ever been worth securing. Both are carried by the caller, because this function
    deliberately remembers nothing between calls - it is the same answer for the
    same inputs, every time, which is what makes it testable.
    """
    profit = float(profit)
    peak = max(float(peak), profit)
    armed = bool(armed) or peak >= cfg.secure_at

    # The basket's own stop comes first. If this is reached, nothing else matters.
    if profit <= -abs(cfg.max_loss):
        return {"action": CLOSE, "peak": peak, "armed": armed,
                "why": f"خسارة السلة `{profit:.2f}$` وصلت الحد `{cfg.max_loss:.2f}$`"}

    if armed:
        # The trail: give back more than this much of the best figure and the basket
        # is done. This is "the moment the move turns" in the owner's description.
        trail = peak - abs(cfg.give_back)
        if profit <= trail:
            return {"action": CLOSE, "peak": peak, "armed": armed,
                    "why": (f"ارتد السعر — أعلى ربح `{peak:.2f}$` "
                            f"ونزل لـ`{profit:.2f}$`، أقفل على ربح")}
        # The floor: once it has been worth securing, it does not go back to a loss.
        if profit <= cfg.keep_min:
            return {"action": CLOSE, "peak": peak, "armed": armed,
                    "why": (f"السلة رجعت لـ`{profit:.2f}$` بعد ما كانت `{peak:.2f}$` "
                            "— أقفل قبل ما تصير خسارة")}

    return {"action": HOLD, "peak": peak, "armed": armed,
            "why": (f"ماشي — `{profit:.2f}$` وأعلى نقطة `{peak:.2f}$`"
                    + ("" if armed else f" (ما وصل `{cfg.secure_at:.2f}$` بعد)"))}


# --- the per-position stop ---------------------------------------------------------------
# Kept here rather than imported so this folder runs on its own. The full version,
# with lot shrinking and broker minimum distances, is risk.py one directory up.
def stop_for(side, entry, volume, cfg, min_gap=0.0):
    """The stop price that caps one position's loss at `stop_dollars`.

    Returns None when the maths cannot be done, and None means DO NOT OPEN. A
    position whose loss cannot be bounded is the single thing that cost this
    account the most: one gold sell ran 105$ against it for -525$ with no stop.
    """
    try:
        entry, volume = float(entry), float(volume)
    except (TypeError, ValueError):
        return None
    if volume <= 0 or cfg.contract <= 0 or cfg.stop_dollars <= 0:
        return None
    distance = cfg.stop_dollars / (volume * cfg.contract)
    if min_gap and distance < min_gap:
        distance = float(min_gap)       # the broker will not accept closer
    q = 10.0 ** cfg.digits
    if str(side).lower() == "buy":
        # Rounded AWAY from the entry, never to nearest: rounding a stop toward the
        # entry quietly tightens it below the figure that was promised.
        return int((entry - distance) * q) / q
    return (int((entry + distance) * q) + 1) / q


def risk_of(side, entry, stop, volume, cfg):
    """What that stop actually costs if it is hit, in dollars."""
    try:
        return round(abs(float(entry) - float(stop)) * float(volume) * cfg.contract, 2)
    except (TypeError, ValueError):
        return None
