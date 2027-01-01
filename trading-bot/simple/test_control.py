"""The switch. Run: python3 test_control.py

The owner is watching a live account with his hand on these commands, so each one
is checked for what it actually does to the book, not for what it replies.
"""
import asyncio, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import basket as B
import bot as T
import control as C

FAIL = 0
def eq(n, g, w):
    global FAIL
    ok = g == w
    if not ok: FAIL += 1
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else f"   got={g!r} want={w!r}"))
def yes(n, g):
    global FAIL
    if not g: FAIL += 1
    print(("PASS " if g else "FAIL ") + n + ("" if g else f"   got={g!r}"))
def no(n, g):
    global FAIL
    if g: FAIL += 1
    print(("PASS " if not g else "FAIL ") + n + ("" if not g else f"   got={g!r}"))

LOOP = asyncio.new_event_loop()
def R(co): return LOOP.run_until_complete(co)

def fresh(**kw):
    cfg = B.Config(symbol="XAUUSD", digits=2, contract=100.0, lot=0.01, levels=2,
                   step=1.0, first_gap=0.5, stop_dollars=10.0, secure_at=0.30,
                   give_back=0.20, max_positions=8, max_loss=40.0)
    for k, v in kw.items():
        setattr(cfg, k, v)
    br = T.DryBroker(cfg, start=4000.0, drift=0.0, vol=0.0, seed=1)
    c = C.Control(br, cfg, owner_chat=123)
    sent = []
    async def grab(t): sent.append(t)
    c.notify = grab
    return cfg, br, c, sent

try:
    print("--- it starts off, and off means off ---")
    cfg, br, c, sent = fresh()
    eq("the mode starts OFF", c.mode, C.OFF)
    R(c._once())
    eq("a tick while off places NOTHING", len(br.get_orders()), 0)
    eq("and opens nothing", len(br.get_positions()), 0)
    R(c._once()); R(c._once())
    eq("still nothing, three ticks in", len(br.get_orders()), 0)

    print("\n--- /on actually starts it ---")
    msg = R(c.turn_on())
    eq("the mode is ON", c.mode, C.ON)
    R(c._once())
    eq("now the ladder is placed", len(br.get_orders()), 4)
    yes("every order carries a stop", all(o["stop"] for o in br.get_orders()))
    yes("saying it is running", "شغّال" in msg)
    yes("/on twice is harmless", "أصلاً" in R(c.turn_on()))

    print("\n--- /off clears the book and stops placing ---")
    out = R(c.turn_off())
    eq("the mode is OFF", c.mode, C.OFF)
    eq("EVERY pending order is gone", len(br.get_orders()), 0)
    yes("and it says how many it cancelled", "ألغيت" in out)
    R(c._once()); R(c._once())
    eq("and it places no more while off", len(br.get_orders()), 0)

    print("\n--- but an open basket is still looked after while off ---")
    # This is the point of /off not being /panic: a basket already in profit
    # should still be able to close in profit, not sit untended until a stop.
    cfg, br, c, sent = fresh()
    R(c.turn_on())
    br.drift = -0.50
    for _ in range(6):
        br.tick(); R(c._once())
    s = B.summarise(br.get_positions(), "sell")
    yes("a falling market filled some sells", s["count"] >= 1)
    yes("and the basket is armed", c.engine.state["sell"]["armed"])
    n_open = s["count"]

    R(c.turn_off())
    eq("after /off the positions are still open", len(br.get_positions()), n_open)
    yes("they still carry their stops", all(p["stop"] for p in br.get_positions()))
    eq("and no pending order is left", len(br.get_orders()), 0)
    br.drift = +0.80
    for _ in range(8):
        br.tick(); R(c._once())
        if not B.summarise(br.get_positions(), "sell")["ids"]:
            break
    eq("the basket still closed itself on the reversal",
       len(B.summarise(br.get_positions(), "sell")["ids"]), 0)
    yes("in profit", sum(p["profit"] for p in br.closed) > 0)
    eq("and it STAYED off throughout", c.mode, C.OFF)
    eq("placing nothing new", len(br.get_orders()), 0)

    print("\n--- /panic closes everything, now ---")
    cfg, br, c, sent = fresh()
    R(c.turn_on())
    br.drift = -0.50
    for _ in range(6):
        br.tick(); R(c._once())
    yes("there is something to close", len(br.get_positions()) > 0)
    had_orders = len(br.get_orders())
    out = R(c.panic())
    eq("every position is closed", len(br.get_positions()), 0)
    eq("every pending order is cancelled", len(br.get_orders()), 0)
    eq("and it is off", c.mode, C.OFF)
    yes("it reports the emergency", "طوارئ" in out)
    yes(f"it had {had_orders} orders to clear", had_orders > 0)
    R(c._once())
    eq("and stays empty afterwards", len(br.get_orders()), 0)

    print("\n--- /panic tells the truth when a close fails ---")
    cfg, br, c, sent = fresh()
    R(c.turn_on()); br.drift = -0.50
    for _ in range(5):
        br.tick(); R(c._once())
    br.close = lambda pid: False          # the broker refuses
    out = R(c.panic())
    yes("it does NOT claim success", "فشل" in out)
    yes("and tells him to close them by hand", "يدوي" in out)

    print("\n--- the money brake ---")
    cfg, br, c, sent = fresh()
    C.MAX_DAY_LOSS = 25.0
    R(c.turn_on()); R(c._once())
    c.start_balance = 1000.0
    br.account = lambda: {"balance": 1000.0, "equity": 970.0, "demo": True}
    R(c._once())
    eq("a 30$ loss against a 25$ limit turns it off", c.mode, C.OFF)
    eq("and clears the pendings", len(br.get_orders()), 0)
    yes("and tells the owner", any("وقفت نفسي" in t for t in sent))
    yes("naming the figure", any("25" in t or "30" in t for t in sent))
    # Just inside the limit it must NOT fire.
    cfg, br, c, sent = fresh()
    R(c.turn_on()); R(c._once())
    c.start_balance = 1000.0
    br.account = lambda: {"balance": 1000.0, "equity": 975.5, "demo": True}
    R(c._once())
    eq("a 24.50$ loss does not", c.mode, C.ON)

    print("\n--- it never acts on a book it cannot read ---")
    cfg, br, c, sent = fresh()
    R(c.turn_on())
    br.get_positions = lambda: None
    R(c._once())
    eq("an unreadable position list places nothing", len(br.get_orders()), 0)
    cfg, br, c, sent = fresh()
    R(c.turn_on())
    br.get_orders = lambda: None
    R(c._once())
    eq("an unreadable order list opens nothing", len(br.get_positions()), 0)

    print("\n--- a broker that throws does not kill the loop ---")
    cfg, br, c, sent = fresh()
    R(c.turn_on())
    def boom(): raise RuntimeError("الوسيط انقطع")
    br.get_price = boom
    try:
        R(c._once())
        raised = False
    except Exception:
        raised = True
    no("a throwing broker does NOT crash the tick", raised)
    eq("and nothing was placed", len(br.get_orders()), 0)
    yes("the error is recorded", c.errors > 0)
    yes("and named", c.last_error and "انقطع" in c.last_error)

    # Silence is the danger on a live account: it must say it has gone blind.
    for _ in range(6):
        R(c._once())
    yes("after five failures in a row it tells the owner",
        any("ما أكدر أقرا السعر" in t for t in sent))
    eq("it says so once, not every tick",
       sum("ما أكدر أقرا السعر" in t for t in sent), 1)
    yes("and status shows it too", "ما أكدر أقرا السعر" in R(c.status()))

    # And when the broker comes back, it says that too.
    br.get_price = lambda: {"bid": 3999.84, "ask": 4000.16}
    R(c._once())
    yes("recovery is reported", any("رجع الاتصال" in t for t in sent))
    eq("the failure counter resets", c.consec_fail, 0)
    yes("and it resumes placing", len(br.get_orders()) > 0)

    print("\n--- changing settings while it runs ---")
    cfg, br, c, sent = fresh()
    yes("a known setting changes", "✅" in c.set_value("lot", "0.02"))
    eq("and really changes", cfg.lot, 0.02)
    yes("an unknown one is refused", "ما أعرف" in c.set_value("nonsense", "1"))
    yes("so is a non-number", "مو رقم" in c.set_value("lot", "abc"))
    yes("so is zero where it makes no sense", "أكبر من صفر" in c.set_value("lot", "0"))
    eq("and the value is untouched after a refusal", cfg.lot, 0.02)
    yes("levels stays an integer", isinstance(
        (c.set_value("levels", "4"), cfg.levels)[1], int))
    # stop_dollars is settable, but 0 would mean no stop can be computed, so it
    # must be refused rather than quietly disabling every stop.
    yes("stop_dollars cannot be set to zero", "أكبر من صفر" in c.set_value("stop_dollars", "0"))

    print("\n--- status reports what is really there ---")
    cfg, br, c, sent = fresh()
    R(c.turn_on()); br.drift = -0.50
    for _ in range(5):
        br.tick(); R(c._once())
    st = R(c.status())
    yes("it says it is running", "شغّال" in st)
    yes("it names the account kind", "تجريبي" in st or "حقيقي" in st)
    yes("it shows the basket", "سلة" in st)
    yes("and the pending count", "أوامر معلّقة" in st)
    R(c.turn_off())
    st = R(c.status())
    yes("after /off it says stopped", "موقوف" in st)
    cfg, br, c, sent = fresh()
    br.get_positions = lambda: None
    st = R(c.status())
    yes("an unreadable book is reported as unreadable, not as empty",
        "ما كدرت أقرا الصفقات" in st)
except Exception:
    import traceback; traceback.print_exc()
    print(); print("CRASHED - the run aborted, remaining checks never ran")
    sys.exit(1)


print("\n--- real money takes a second word, demo does not ---")
# bot.py refuses a real account without an explicit flag; live.py, the one
# setup.py actually launches, had no gate at all. The guard sat on the path
# nobody takes. It lives in Control now so both front ends inherit it.
class Acct:
    def __init__(self, demo=True, readable=True):
        self.demo, self.readable = demo, readable

    def account(self):
        if not self.readable:
            return None
        return {"demo": self.demo, "login": 35989937,
                "balance": 212.34, "equity": 210.0}

    def get_price(self):
        return {"bid": 3570.0, "ask": 3570.3}

    def get_positions(self):
        return []

    def get_orders(self):
        return []

gcfg = B.Config(symbol="XAUUSD", lot=0.01, levels=1, stop_dollars=5.0)

K = C.Control(Acct(demo=True), gcfg, owner_chat=0)
out = R(K.turn_on())
eq("a demo account starts on the first word", K.mode, C.ON)
yes("and says so", "شغّال" in out)

K = C.Control(Acct(demo=False), gcfg, owner_chat=0)
out = R(K.turn_on())
eq("a real account does NOT start on the first word", K.mode, C.OFF)
yes("it says the money is real", "حساب حقيقي" in out)
yes("names the account", "35989937" in out)
yes("and the balance at stake", "212.34" in out)
yes("shows the lot it would trade", "0.01" in out)
yes("and the per-trade stop", "5.0" in out)
yes("states plainly that nothing was started", "ما شغّلت شي" in out)
yes("and gives the exact word that would", "on yes" in out)
out = R(K.turn_on(confirm=True))
eq("the confirmed word starts it", K.mode, C.ON)
yes("and that is recorded", any("أكّد" in ln for ln in K.lines))

# Confirming once is enough for the rest of the session: off then on again
# must not re-ask, or the owner learns to type `on yes` without reading it.
R(K.turn_off())
eq("off still stops it", K.mode, C.OFF)
R(K.turn_on())
eq("and a plain on works again after confirming once", K.mode, C.ON)

# A broker it cannot read is not a demo account.
K = C.Control(Acct(readable=False), gcfg, owner_chat=0)
out = R(K.turn_on())
eq("an unreadable account does not start", K.mode, C.OFF)
yes("and says why", "ما كدرت أقرا الحساب" in out)
no("without claiming it is real", "حساب حقيقي" in out)

# The pre-confirmed path, for an unattended run that was set up knowingly.
K = C.Control(Acct(demo=False), gcfg, owner_chat=0, real_ok=True)
R(K.turn_on())
eq("real_ok=True skips the question", K.mode, C.ON)



print()
print("ALL PASS" if FAIL == 0 else f"{FAIL} FAILED")
sys.exit(1 if FAIL else 0)
