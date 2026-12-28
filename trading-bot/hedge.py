"""The one idea worth taking from the zone-recovery video, with the part that kills it removed.

What the video showed. A sell opens at 4341.3 with its stop at 4341.98, and a BUY STOP
sits at 4341.61 - INSIDE the stop distance. When price rises the hedge fills before the
stop is reached, so the loss is never realised; the account flips direction instead of
booking a loser. That part is genuinely clever and this module implements it.

What the video did NOT show, and what makes it a bomb. Nothing caps how many times that
can happen, and the lot doubles each time: 0.01, 0.02, 0.04, ... On a 2700$ account the
margin needed runs 9$, 26$, 61$, 130$, 269$, 547$, 1103$, 2214$, and at the ninth rung
4437$ - more than the account holds. Nine crossings of a zone 0.35$ wide, which gold on
a one-minute chart does in an ordinary hour. The strategy wins almost every time and
returns everything on the occasion it does not.

So this module does three things the video does not:

  * It REFUSES past a set number of jumps. Not a warning, a refusal. The default is 3,
    where the video's own arithmetic says the account survives comfortably.
  * It never plans a hedge without a stop of its own. A pending order with no stop is a
    naked position waiting for a trigger, and the whole project exists to prevent that.
  * It hands the proposed lot back to the existing caps before anything is sent, so the
    ladder cannot quietly climb past the per-symbol, per-group and total lot limits.

The arithmetic is pure and lives here; nothing in this file talks to a broker.
"""
import os

try:
    import risk
except Exception:                       # pragma: no cover - risk is required
    risk = None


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


def _b(name, default):
    return str(os.environ.get(name, default)).strip().lower() in ("1", "true", "yes", "on")


HEDGE_ENABLED = _b("HEDGE_ENABLED", "0")        # off until the owner turns it on
HEDGE_MAX_JUMPS = _i("HEDGE_MAX_JUMPS", 3)      # the cap the video has no equivalent of
HEDGE_PLACEMENT = _f("HEDGE_PLACEMENT", 0.60)   # how far from entry toward the stop
HEDGE_LOT_MULT = _f("HEDGE_LOT_MULT", 2.0)      # the video doubles; this is capped above
HEDGE_STOP_DOLLARS = _f("HEDGE_STOP_DOLLARS", 0.0)   # 0 -> inherit RISK_STOP_DOLLARS


def settings():
    return {"enabled": HEDGE_ENABLED, "max_jumps": HEDGE_MAX_JUMPS,
            "placement": HEDGE_PLACEMENT, "lot_mult": HEDGE_LOT_MULT,
            "stop_dollars": HEDGE_STOP_DOLLARS}


def opposite(side):
    return "sell" if str(side).lower() == "buy" else "buy"


def pending_kind(side):
    """A hedge is always a STOP order: it must fire as price moves against the position."""
    return "stop_sell" if str(side).lower() == "buy" else "stop_buy"


def ladder_cost(start_lot, jumps, contract, step):
    """What the video's ladder actually costs by rung `jumps`, in lots and in dollars.

    Kept here so the refusal can quote a number instead of asserting a danger.
    """
    total_lots, loss = 0.0, 0.0
    for n in range(1, int(jumps) + 1):
        lot = float(start_lot) * (HEDGE_LOT_MULT ** (n - 1))
        total_lots += lot
        loss += lot * float(contract) * (int(jumps) - n) * float(step)
    return {"lots": round(total_lots, 4), "loss": round(loss, 2)}


def plan_hedge(side, entry, stop, volume, contract, digits=2, gap=0.0, price=None,
               jump=0, max_jumps=None, placement=None, lot_mult=None,
               min_lot=0.01, lot_step=0.01, cash=None):
    """Where the recovery order goes, or why there must not be one.

    `side` is the side of the position being protected, `entry` its open price and
    `stop` the stop already at the broker. `price` is the live market price, needed
    because a pending order closer than `gap` to it is refused by the broker. `jump`
    is how many hedges deep this ladder already is.

    Returns a dict. `ok` False means DO NOT PLACE, with `why` in Arabic, ready to show.
    """
    side = str(side).lower()
    out = {"ok": False, "why": "", "side": opposite(side), "kind": pending_kind(side),
           "price": None, "lot": None, "stop": None, "jump": int(jump) + 1}

    if risk is None:
        out["why"] = "وحدة الحماية `risk.py` مو موجودة — ما أخطط أي تحوّط بدونها."
        return out
    if not HEDGE_ENABLED:
        out["why"] = "التحوّط مطفي (`HEDGE_ENABLED=0`)."
        return out

    cap = HEDGE_MAX_JUMPS if max_jumps is None else int(max_jumps)
    place = HEDGE_PLACEMENT if placement is None else float(placement)
    mult = HEDGE_LOT_MULT if lot_mult is None else float(lot_mult)

    # --- the refusal the video has no equivalent of ---------------------------------
    if int(jump) >= cap:
        # Quote the arithmetic rather than assert a danger: the next rungs are what
        # turn a clever idea into a margin call.
        nxt = ladder_cost(volume, int(jump) + 3, contract, abs(float(stop) - float(entry)))
        out["why"] = (f"وصلت حد القفزات `{cap}` — ما أزيد. "
                      f"ثلاث قفزات زيادة تعني `{nxt['lots']}` لوت مجموع. "
                      "هذا بالضبط اللي يفجّر الحساب بفيديوات الشبكات.")
        return out

    try:
        entry, stop = float(entry), float(stop)
        volume = float(volume)
    except (TypeError, ValueError):
        out["why"] = "أرقام الصفقة مو مقروءة — ما أخطط تحوّط."
        return out

    if not stop or stop <= 0:
        # The hedge's whole purpose is to fire before the stop. With no stop there is
        # no distance to sit inside, and the hedge becomes an ordinary extra position.
        out["why"] = "الصفقة بلا وقف — ماكو مسافة أحط التحوّط داخلها."
        return out

    # The stop must be on the losing side of the entry, or the geometry is nonsense.
    if side == "buy" and stop >= entry:
        out["why"] = "وقف الشراء فوق الدخول — الأرقام مقلوبة، ما ألمسها."
        return out
    if side == "sell" and stop <= entry:
        out["why"] = "وقف البيع تحت الدخول — الأرقام مقلوبة، ما ألمسها."
        return out

    if not (0.0 < place < 1.0):
        out["why"] = f"موضع التحوّط لازم بين 0 و 1، وصلني `{place}`."
        return out

    span = abs(stop - entry)

    # --- where it sits ----------------------------------------------------------------
    # Rounding goes TOWARD the entry on both sides. That is not a tidiness choice: it
    # guarantees the hedge price stays strictly inside the stop, so it can never end up
    # level with or beyond the stop it is meant to pre-empt.
    if side == "sell":
        raw = entry + span * place
        hedge_price = risk.floor_to(raw, digits)
        inside = hedge_price < stop
    else:
        raw = entry - span * place
        hedge_price = risk.ceil_to(raw, digits)
        inside = hedge_price > stop

    # NOTE: with the rounding above this is unreachable - for a sell, raw is always
    # below the stop and flooring only lowers it further; for a buy, the mirror. It is
    # kept as a backstop against a future change to the rounding, and no test can
    # reach it while the rounding is correct. Said here rather than implied, so nobody
    # deletes it believing it is covered.
    if not inside:
        out["why"] = (f"بعد التقريب صار التحوّط عند `{hedge_price}` وهو مو داخل الوقف "
                      f"`{stop}` — المسافة ضيقة، ما أحط.")
        return out

    # --- the broker's own minimum distance --------------------------------------------
    if price is not None and gap:
        try:
            if abs(float(hedge_price) - float(price)) < float(gap):
                out["why"] = (f"التحوّط عند `{hedge_price}` أقرب من حد الوسيط "
                              f"`{gap}` من السعر `{price}` — راح يرفضه.")
                return out
        except (TypeError, ValueError):
            pass

    # --- its size ----------------------------------------------------------------------
    # The size is a multiple of the position being protected, not a money target, so
    # it rounds to the broker's step directly. DOWN, never up: rounding a martingale
    # rung up compounds, and the whole point of this file is that the ladder grows
    # slower than the video's.
    lot_raw = volume * mult
    steps = int(lot_raw / float(lot_step) + 1e-9) if lot_step else 0
    lot = max(float(min_lot), round(steps * float(lot_step), 8))

    # --- its own stop -------------------------------------------------------------------
    # A pending order with no stop is a naked position waiting for a trigger. The hedge
    # gets the same protection as any other entry: measured in dollars, from its own
    # trigger price, through the same planner the rest of the bot uses.
    want = HEDGE_STOP_DOLLARS or (risk.RISK_STOP_DOLLARS if risk else 0.0)
    plan = risk.plan_stop(opposite(side), hedge_price, lot, contract, digits=digits,
                          cash=want, gap=gap, spread=0.0,
                          min_lot=min_lot, lot_step=lot_step)
    if not plan.get("ok"):
        out["why"] = f"ما كدرت أحسب وقف للتحوّط: {plan.get('why', '')}"
        return out

    out.update({"ok": True, "price": hedge_price, "lot": plan["lot"],
                "stop": plan["stop"], "risk": plan["risk"],
                "why": (f"تحوّط {out['kind']} `{plan['lot']}` عند `{hedge_price}` "
                        f"داخل الوقف `{stop}` · قفزة `{out['jump']}` من `{cap}`")})
    return out


def caps_allow(plan, symbol, positions, magics, groups=None, limits=None):
    """Run the proposed hedge past the exposure caps before anything is sent.

    The ladder's whole danger is that it grows. The caps already know the per-symbol,
    per-group and total limits, so the hedge asks them rather than keeping its own.
    """
    if not plan.get("ok"):
        return plan.get("why") or "التحوّط مرفوض."
    if risk is None:
        return "وحدة الحماية مو موجودة."
    return risk.cap_breach(symbol, float(plan["lot"]), positions, magics,
                           groups=groups, limits=limits)
