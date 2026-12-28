"""The account exactly as the video shows it, and whether the new guards stop it.

Every number below was read off the trade panel in the owner's own recording of
9 November: balance 2705.23, equity 2079.67, ten positions, 625.56$ floating against
them, and one gold sell of 0.05 lots 105$ underwater at -525.40 - eighty-four per
cent of the entire loss in a single trade that had no stop on it.

While that was on screen the bot sent "أمّنت 1 صفقة — ربحت أكثر من 0.3": it was
banking thirty-cent wins on top of a six-hundred-dollar hole.

These are not invented scenarios. This file asks, of that exact book, whether each
guard built since would have fired - and it is the regression suite for the whole
safety effort, because if any of these ever goes green-to-red again, the bot has
returned to the state in the video.
"""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import risk as R

import asyncio
LOOP = asyncio.new_event_loop()
def run_gate(RH, sym, lot):
    return LOOP.run_until_complete(RH.entry_gate(sym, lot))
def run_entry(RH, side, sym, lot, magic):
    RH.refuse_entry = lambda why="": asyncio.sleep(0)
    RH.ENTRY_VERIFY_SECS = 0.01
    return LOOP.run_until_complete(
        RH.protected_entry(side, sym, lot, magic, reason="regression", announce=False))

FAIL = 0
def check(name, got, want):
    global FAIL
    ok = got == want
    if not ok: FAIL += 1
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got={got!r} want={want!r}"))
def near(name, got, want, tol=0.5):
    global FAIL
    try: ok = got is not None and abs(float(got)-float(want)) <= tol
    except (TypeError, ValueError): ok = False
    if not ok: FAIL += 1
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got={got!r} want~={want!r}"))
def truthy(name, got):
    global FAIL
    if not got: FAIL += 1
    print(("PASS " if got else "FAIL ") + name + ("" if got else f"   got={got!r}"))
def falsy(name, got):
    global FAIL
    if got: FAIL += 1
    print(("PASS " if not got else "FAIL ") + name + ("" if not got else f"   got={got!r}"))

# --- the book, as the panel shows it ------------------------------------------------
BALANCE, EQUITY, MARGIN_LEVEL = 2705.23, 2079.67, 5175.88
MAGICS = (777111, 777222, 777333, 777444, 777555, 777666, 777777)

def P(i, sym, side, vol, open_px, now_px, profit, magic=777111, sl=None):
    return {"id": f"v{i}", "symbol": sym, "volume": vol, "magic": magic,
            "type": "POSITION_TYPE_SELL" if side == "sell" else "POSITION_TYPE_BUY",
            "openPrice": open_px, "currentPrice": now_px,
            "unrealizedProfit": profit, "stopLoss": sl, "takeProfit": None}

BOOK = [
    P(1, "XAUUSD", "sell", 0.05, 4031.85, 4136.93, -525.40),   # no stop. the whole story
    P(2, "BTCUSD", "buy",  0.05, 76077.65, 75140.73, -46.84, magic=777222),
    P(3, "XAUUSD", "sell", 0.01, 4101.52, 4136.93, -35.41, magic=777333),
    P(4, "XAUUSD", "sell", 0.01, 4123.83, 4136.93, -13.10, magic=777333),
    P(5, "XAUUSD", "sell", 0.01, 4125.55, 4136.93, -11.38, magic=777333),
    P(6, "XAUUSD", "buy",  0.01, 4135.57, 4136.93,   1.05, magic=777444),
    P(7, "XAUUSD", "buy",  0.01, 4134.56, 4136.93,   2.06, magic=777444),
    P(8, "XAUUSD", "buy",  0.01, 4133.79, 4136.93,   2.83, magic=777444),
    P(9, "XAUUSD", "sell", 0.01, 4128.18, 4136.93,  -8.75, magic=777333),
    P(10,"XAUUSD", "buy",  0.01, 4132.12, 4136.62,   4.50, magic=777444),
]

try:
    # ===== 1. the kill switch: it should never have reached -625 =====================
    v = R.kill_verdict(BALANCE, EQUITY, margin_level=MARGIN_LEVEL)
    truthy("the kill switch fires on the video's account", v["tripped"])
    near("it reads the drawdown as 23.1%", v["dd_pct"], 23.1, tol=0.2)
    truthy("and gives a reason", len(v["reasons"]) > 0)

    # the point is not that it fires at -625, but that it fires LONG before
    trip_at = BALANCE * (R.RISK_FLOAT_DD_PCT / 100.0)
    near(f"the 8% limit trips at {trip_at:.0f}$, not 625$", trip_at, 216.4, tol=1.0)
    falsy("just under the limit it stays quiet",
          R.kill_verdict(BALANCE, BALANCE - trip_at + 1)["tripped"])
    truthy("just over it, it fires",
           R.kill_verdict(BALANCE, BALANCE - trip_at - 1)["tripped"])
    # margin level was healthy at 5175% - a margin-only guard would have seen nothing
    falsy("margin level alone would NOT have caught this",
          R.kill_verdict(BALANCE, BALANCE, margin_level=MARGIN_LEVEL)["tripped"])

    # ===== 2. the -525 position: a stop was the whole difference =====================
    # 0.05 lots of gold, 100oz a lot. A 10$ cap is 2.00$ of price.
    d = R.money_to_distance(10.0, 0.05, 100.0)
    near("a 10$ cap on 0.05 gold is 2.00$ of price", d, 2.00, tol=0.001)
    moved = 4136.93 - 4031.85
    near("the price moved 105.08$ against it", moved, 105.08, tol=0.01)
    truthy("which is 52x the distance the cap allows", moved / d > 50)
    near("the loss with a stop: 10$, not 525$",
         R.distance_to_money(d, 0.05, 100.0), 10.0, tol=0.01)

    plan = R.plan_stop("sell", 4031.85, 0.05, 100.0, digits=2, cash=10.0,
                       gap=0.20, spread=0.32)
    truthy("and the planner would have produced that stop at entry", plan["ok"])
    near("at 4033.85", plan["stop"], 4033.85, tol=0.05)
    near("risking 10$", plan["risk"], 10.0, tol=0.3)

    # ===== 3. the book itself: positions with no stop are visible as such ============
    e = R.exposure(BOOK, MAGICS)
    check("all ten positions are seen as the bot's", e["count"], 10)
    check("and every one is flagged unprotected", len(e["unprotected"]), 10)
    near("total exposure 0.18 lots", e["total"], 0.18, tol=0.001)
    near("gold alone 0.13", e["symbol"]["XAUUSD"], 0.13, tol=0.001)
    near("bitcoin 0.05", e["symbol"]["BTCUSD"], 0.05, tol=0.001)

    # ===== 4. the caps: the book is over three of them ===============================
    check(f"the position cap is {R.RISK_MAX_POSITIONS}", R.RISK_MAX_POSITIONS, 6)
    truthy("ten positions is over it", e["count"] > R.RISK_MAX_POSITIONS)
    why = R.cap_breach("XAUUSD", 0.01, BOOK, MAGICS)
    truthy(f"so an eleventh is refused ({(why or '')[:46]})", why)

    # the per-symbol cap: gold is already at 0.13 against a 0.10 limit
    truthy("gold is over its per-symbol cap", e["symbol"]["XAUUSD"] > R.RISK_MAX_LOTS_SYMBOL)
    # gold and bitcoin share one budget, which is the point of grouping them
    g = e["group"]
    truthy("gold and bitcoin are billed to one group", "risk" in g)
    near("that group holds 0.18", g["risk"], 0.18, tol=0.001)
    truthy("which is over the group cap", g["risk"] > R.RISK_MAX_LOTS_GROUP)

    # and the counterfactual: on an empty book the same trade is fine
    check("none of this blocks a first trade", R.cap_breach("XAUUSD", 0.01, [], MAGICS), None)

    # ===== 5. the pathology in one line ==============================================
    # "أمّنت 1 صفقة — ربحت أكثر من 0.3" while 625$ was floating against the account.
    secured = 0.30
    floating = BALANCE - EQUITY
    truthy("a 0.30$ win against 625$ floating is 1/2085th of the hole",
           floating / secured > 2000)
    # the account's own history said the same thing: 75.8% wins, still -2537 net
    near("expectancy at the account's real numbers is -1.15$ a trade",
         R.expectancy(75.8, 4.52, 18.90), -1.1476, tol=0.001)
    near("breaking even needed the average loss under 14.16$",
         R.breakeven_avg_loss(75.8, 4.52), 14.16, tol=0.01)
    truthy("and the -525 trade alone was 37x that",
           525.40 / R.breakeven_avg_loss(75.8, 4.52) > 37)

    # ===== 6. what the account would have been ======================================
    # Not a promise, an arithmetic floor: the same ten trades, each capped at 10$.
    capped = sum(min(abs(p["unrealizedProfit"]), 10.0)
                 for p in BOOK if p["unrealizedProfit"] < 0)
    won = sum(p["unrealizedProfit"] for p in BOOK if p["unrealizedProfit"] > 0)
    near("six losses capped at 10$ comes to 58.75", capped, 58.75, tol=0.01)
    near("against 10.44 in wins", won, 10.44, tol=0.01)
    near("so the same ten trades net -48.31, not -630", won - capped, -48.31, tol=0.01)
    near("a difference of 582$ on one screenful",
         sum(p["unrealizedProfit"] for p in BOOK) - (won - capped), -582.13, tol=1.0)
    truthy("which is inside the 8% limit, so the bot would still be trading",
           (capped - won) < BALANCE * 0.08)
    # ===== 7. the real bot, on the real book ========================================
    # risk.py agreeing is not the same as the BOT agreeing. This loads the actual
    # entry path and hands it the video's account, unchanged.
    try:
        import harness
    except ImportError:
        print("SKIP section 7 (harness not present; run from the dev scratchpad)")
        raise SystemExit(1 if FAIL else 0)
    RH = harness.load({"SYMBOL": "XAUUSD", "RISK_ENABLED": "1"})
    harness.quiet(RH)
    conn = harness.FakeConn(bid=4136.93, ask=4137.25, contract=100.0, digits=2,
                            balance=BALANCE, equity=EQUITY, margin_level=MARGIN_LEVEL)
    conn.positions = [dict(x) for x in BOOK]
    RH.connection = conn
    import grid as _g
    _g._last_conn = conn

    why = run_gate(RH, "XAUUSD", 0.01)
    truthy(f"the bot's own gate refuses a new trade ({(why or '')[:46]})", why)

    # and it refuses for the right reason: the switch, not merely the count
    RH.connection = harness.FakeConn(bid=4136.93, ask=4137.25, balance=BALANCE,
                                     equity=EQUITY, margin_level=MARGIN_LEVEL)
    RH.connection.positions = []
    _g._last_conn = RH.connection
    why = run_gate(RH, "XAUUSD", 0.01)
    truthy(f"even with an EMPTY book, the drawdown alone stops it ({(why or '')[:40]})",
           why)

    # the whole entry path, not just the gate
    ok, msg = run_entry(RH, "buy", "XAUUSD", 0.01, 777111)
    falsy("protected_entry opens nothing on the video's account", ok)
    check("and sent nothing to the broker", len(RH.connection.sent), 0)

    # the counterfactual: a healthy account on the same code still trades
    good = harness.FakeConn(bid=4136.93, ask=4137.25, balance=BALANCE,
                            equity=BALANCE - 20.0, margin_level=MARGIN_LEVEL)
    good.positions = []
    RH.connection = good
    _g._last_conn = good
    check("a healthy account passes the gate", run_gate(RH, "XAUUSD", 0.01), None)
    ok, msg = run_entry(RH, "buy", "XAUUSD", 0.01, 777111)
    truthy(f"and opens, with a stop ({msg[:40]})", ok)
    truthy("one position now exists", len(good.positions) == 1)
    truthy("carrying a broker-side stop", good.positions[0].get("stopLoss"))
except Exception:
    import traceback; traceback.print_exc()
    print(); print("CRASHED - the run aborted, remaining checks never ran")
    sys.exit(1)

print()
print("ALL PASS" if FAIL == 0 else f"{FAIL} FAILED")
sys.exit(1 if FAIL else 0)
