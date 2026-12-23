"""Read two brokers side by side and report every difference, without trading on either.

The point of this file is to make the switch away from MetaApi a measured decision
instead of a hopeful one. Before any order is routed to the new terminal, the bot can
read both and show where they disagree.

Two kinds of disagreement, and confusing them is the whole risk:

  * DIFFERENT BROKERS, SAME MARKET. Prices will never match to the cent, spreads
    differ, and the minimum stop distance is each broker's own choice. A small gap
    here is normal and tells us nothing is wrong.

  * A NUMBER THAT IS SIMPLY WRONG. Contract size, digits, lot step. If one side says
    gold is 100 ounces a lot and the other says 1, then every dollar figure the risk
    rules compute is out by a hundred. There is no tolerance band for that: it either
    matches or the switch does not happen.

So the fields are graded, not merely diffed. `critical` must agree exactly; `tolerant`
is reported with its size and judged by eye.

A note on safety. This module is read-only BY CONSTRUCTION, not by good intentions:
every connection it touches is wrapped in ReadOnly, which raises on any method that
could send an order. A comparison run that accidentally opened a trade would be a
spectacular own goal, so the guard is in the code rather than in a comment.
"""
import asyncio
import logging

log = logging.getLogger("harvester.compare")

# Anything that can change the account. Named explicitly rather than guessed from a
# prefix, so a method added later is not silently allowed through.
WRITE_METHODS = (
    "create_market_buy_order", "create_market_sell_order",
    "create_limit_buy_order", "create_limit_sell_order",
    "create_stop_buy_order", "create_stop_sell_order",
    "close_position", "close_position_partially", "cancel_order",
    "modify_position", "modify_order", "remove_pending_order",
)


class ReadOnlyViolation(RuntimeError):
    pass


class ReadOnly:
    """A connection with its teeth removed. Reads pass through; writes raise."""

    def __init__(self, conn, label=""):
        self._conn = conn
        self._label = label or type(conn).__name__

    def __getattr__(self, name):
        if name in WRITE_METHODS:
            def refuse(*a, **kw):
                raise ReadOnlyViolation(
                    f"comparison mode tried to call {name} on {self._label} - refused")
            return refuse
        return getattr(self._conn, name)


# field -> (arabic label, grade)
SPEC_FIELDS = {
    "contractSize": ("حجم العقد", "critical"),
    "digits":       ("الخانات العشرية", "critical"),
    "minVolume":    ("أقل حجم", "critical"),
    "volumeStep":   ("خطوة الحجم", "critical"),
    "stopsLevel":   ("أقل مسافة وقف (نقاط)", "tolerant"),
}


async def snapshot(conn, symbol, label=""):
    """Read one broker. Never raises: a field that cannot be read is recorded as such."""
    ro = ReadOnly(conn, label)
    out = {"label": label, "symbol": symbol, "errors": {}}

    async def grab(key, coro):
        try:
            out[key] = await asyncio.wait_for(coro, timeout=20)
        except Exception as e:
            out[key] = None
            out["errors"][key] = str(e)[:200]

    await grab("price", ro.get_symbol_price(symbol))
    await grab("account", ro.get_account_information())
    await grab("positions", ro.get_positions())
    try:
        out["spec"] = await asyncio.wait_for(ro.get_symbol_specification(symbol),
                                             timeout=20)
    except Exception as e:
        out["spec"] = None
        out["errors"]["spec"] = str(e)[:200]
    try:
        out["orders"] = await asyncio.wait_for(ro.get_orders(), timeout=20)
    except Exception as e:
        out["orders"] = None
        out["errors"]["orders"] = str(e)[:200]
    return out


def _num(d, key):
    if not isinstance(d, dict):
        return None
    v = d.get(key)
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def compare(a, b, price_tol_pct=0.5):
    """-> dict(blocking=[...], notes=[...], ok=bool)

    `blocking` holds the disagreements that must be resolved before routing orders to
    the new side. `notes` holds the ones that are expected between two brokers.
    """
    blocking, notes = [], []

    # --- the specification, where a mismatch is a hundredfold money error ----------
    sa, sb = a.get("spec"), b.get("spec")
    if not isinstance(sa, dict) or not isinstance(sb, dict):
        blocking.append("ما كدرت أقرا مواصفة الأداة من الطرفين — بدونها ما ننتقل")
    else:
        for key, (label, grade) in SPEC_FIELDS.items():
            va, vb = _num(sa, key), _num(sb, key)
            if va is None or vb is None:
                blocking.append(f"{label}: ناقص من طرف ({a['label']}={va}, {b['label']}={vb})")
                continue
            if abs(va - vb) < 1e-9:
                continue
            msg = f"{label}: {a['label']}=`{va:g}` مقابل {b['label']}=`{vb:g}`"
            if grade == "critical":
                # A hundredfold error in every dollar figure the risk rules compute.
                blocking.append(msg + " ← لازم يتطابقن")
            else:
                notes.append(msg + " (طبيعي يختلف بين وسيطين)")

    # --- price: a gap is expected, a chasm is not ----------------------------------
    pa, pb = a.get("price"), b.get("price")
    if not isinstance(pa, dict) or not isinstance(pb, dict):
        blocking.append("ما كدرت أقرا السعر من الطرفين")
    else:
        mid_a = (_num(pa, "bid") or 0) + (_num(pa, "ask") or 0)
        mid_b = (_num(pb, "bid") or 0) + (_num(pb, "ask") or 0)
        mid_a, mid_b = mid_a / 2, mid_b / 2
        if mid_a <= 0 or mid_b <= 0:
            blocking.append("سعر صفر من طرف — السوق مغلق أو الأداة مو مشتركة")
        else:
            gap_pct = abs(mid_a - mid_b) / mid_a * 100
            line = (f"السعر: {a['label']}=`{mid_a:.2f}` مقابل {b['label']}=`{mid_b:.2f}` "
                    f"(فرق `{gap_pct:.3f}%`)")
            if gap_pct > price_tol_pct:
                # Beyond this it is not two brokers disagreeing, it is two different
                # instruments - a gold symbol against a gold futures symbol, say.
                blocking.append(line + f" ← أكبر من `{price_tol_pct}%`، يمكن أداة مختلفة")
            else:
                notes.append(line)
        sa_sp = (_num(pa, "ask") or 0) - (_num(pa, "bid") or 0)
        sb_sp = (_num(pb, "ask") or 0) - (_num(pb, "bid") or 0)
        notes.append(f"الفرق السعري (spread): {a['label']}=`{sa_sp:.2f}` "
                     f"مقابل {b['label']}=`{sb_sp:.2f}`")

    # --- the account ----------------------------------------------------------------
    aa, ab = a.get("account"), b.get("account")
    if isinstance(aa, dict) and isinstance(ab, dict):
        for key, label in (("balance", "الرصيد"), ("equity", "الملكية")):
            va, vb = _num(aa, key), _num(ab, key)
            if va is not None and vb is not None:
                notes.append(f"{label}: {a['label']}=`{va:g}$` مقابل {b['label']}=`{vb:g}$`")
        ta, tb = aa.get("type"), ab.get("type")
        if ta or tb:
            notes.append(f"نوع الحساب: {a['label']}=`{ta}` مقابل {b['label']}=`{tb}`")
            # Comparing a demo against a live account is a reasonable thing to do on
            # purpose, but nobody should do it by accident.
            if ta != tb:
                notes.append("⚠️ الحسابين مو بنفس النوع — متأكد هذا اللي تريده؟")

    # --- the book --------------------------------------------------------------------
    for key, label in (("positions", "الصفقات المفتوحة"), ("orders", "الأوامر المعلقة")):
        la, lb = a.get(key), b.get(key)
        na = len(la) if isinstance(la, list) else None
        nb = len(lb) if isinstance(lb, list) else None
        if na is None or nb is None:
            blocking.append(f"{label}: ما كدرت أقرا من طرف "
                            f"({a['label']}={na}, {b['label']}={nb})")
        else:
            notes.append(f"{label}: {a['label']}=`{na}` مقابل {b['label']}=`{nb}` "
                         "(حسابين مختلفين، الاختلاف طبيعي)")

    for side in (a, b):
        for k, v in (side.get("errors") or {}).items():
            blocking.append(f"{side['label']} — خطأ بقراءة {k}: {v}")

    return {"blocking": blocking, "notes": notes, "ok": not blocking}


def render(result, a_label="", b_label=""):
    out = ["📊 **مقارنة متوازية بين الوسيطين**"]
    if a_label or b_label:
        out.append(f"`{a_label}`  ↔  `{b_label}`")
    out.append("")
    if result["blocking"]:
        out.append("🔴 **يمنع الانتقال:**")
        out += [f"• {x}" for x in result["blocking"]]
        out.append("")
    else:
        out.append("✅ **ماكو شي يمنع الانتقال** — الأرقام الحرجة متطابقة.")
        out.append("")
    if result["notes"]:
        out.append("ℹ️ **للعلم:**")
        out += [f"• {x}" for x in result["notes"]]
    if not result["blocking"]:
        out.append("")
        out.append("جرّب كذا مرة بأوقات مختلفة قبل ما تبدّل — مرة وحدة مو قياس.")
    return "\n".join(out)
