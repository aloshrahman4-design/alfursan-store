"""Every rule in basket.py, checked. Run: python3 test_basket.py"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import basket as B
import bot as T

FAIL = 0
def eq(name, got, want):
    global FAIL
    ok = got == want
    if not ok: FAIL += 1
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got={got!r} want={want!r}"))
def near(name, got, want, tol=0.005):
    global FAIL
    try: ok = got is not None and abs(float(got)-float(want)) <= tol
    except (TypeError, ValueError): ok = False
    if not ok: FAIL += 1
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got={got!r} want~={want!r}"))
def yes(name, got):
    global FAIL
    if not got: FAIL += 1
    print(("PASS " if got else "FAIL ") + name + ("" if got else f"   got={got!r}"))
def no(name, got):
    global FAIL
    if got: FAIL += 1
    print(("PASS " if not got else "FAIL ") + name + ("" if not got else f"   got={got!r}"))

C = B.Config(digits=2, contract=100.0, lot=0.01, levels=3, step=1.0, first_gap=0.5,
             stop_dollars=10.0, secure_at=0.30, give_back=0.20, keep_min=0.0,
             max_positions=12, max_loss=40.0)

try:
    print("--- the ladder ---")
    L = B.ladder(4000.00, C)
    eq("three rungs above", L["buy"], [4000.50, 4001.50, 4002.50])
    eq("three rungs below", L["sell"], [3999.50, 3998.50, 3997.50])
    yes("buy rungs are all above the price", all(p > 4000.0 for p in L["buy"]))
    yes("sell rungs are all below it", all(p < 4000.0 for p in L["sell"]))
    near("the first rung is first_gap away", L["buy"][0] - 4000.0, 0.50)
    near("and the rest are step apart", L["buy"][1] - L["buy"][0], 1.00)
    eq("rungs are rounded to the symbol's digits",
       B.ladder(4000.005, B.Config(digits=2, levels=1, first_gap=0.0))["buy"], [4000.01])

    print("\n--- which rungs are missing ---")
    eq("all of them, on an empty book", B.missing([1.0, 2.0, 3.0], []), [1.0, 2.0, 3.0])
    eq("none, when they are all there", B.missing([1.0, 2.0], [1.0, 2.0]), [])
    eq("only the one that is not", B.missing([1.0, 2.0, 3.0], [1.0, 3.0]), [2.0])
    # The tolerance is what stops a second order stacking on the first every tick.
    eq("a rung that came back rounded is still the same rung",
       B.missing([4000.50], [4000.49], tol=0.5), [])
    eq("but a genuinely different rung is not",
       B.missing([4000.50], [4002.00], tol=0.5), [4000.50])
    eq("stale finds what no longer belongs", B.stale([1.0, 9.0], [1.0, 2.0], tol=0.1), [9.0])

    print("\n--- the basket ---")
    pos = [{"id": "a", "side": "sell", "volume": 0.01, "profit": 3.0},
           {"id": "b", "side": "sell", "volume": 0.01, "profit": -1.0},
           {"id": "c", "side": "buy",  "volume": 0.02, "profit": 5.0}]
    s = B.summarise(pos, "sell")
    eq("only the sells are in the sell basket", s["count"], 2)
    eq("and their ids are carried", s["ids"], ["a", "b"])
    near("their lots add up", s["lots"], 0.02)
    # The whole point: one rung underwater does not matter while the group is ahead.
    near("their profit is ONE combined figure", s["profit"], 2.0)
    eq("the buy basket is separate", B.summarise(pos, "buy")["count"], 1)
    eq("an empty book gives an empty basket", B.summarise([], "sell")["count"], 0)
    eq("so does None", B.summarise(None, "sell")["count"], 0)

    print("\n--- the decision ---")
    d = B.decide(0.10, 0.0, False, C)
    eq("below secure_at it just holds", d["action"], B.HOLD)
    no("and is not armed", d["armed"])
    near("but the peak is remembered", d["peak"], 0.10)

    d = B.decide(0.35, 0.10, False, C)
    yes("reaching secure_at arms it", d["armed"])
    eq("it does not close on the way up", d["action"], B.HOLD)

    # Armed, peak 1.00, give_back 0.20 -> the trail sits at 0.80.
    eq("armed and still above the trail: hold", B.decide(0.85, 1.00, True, C)["action"], B.HOLD)
    eq("exactly ON the trail: close", B.decide(0.80, 1.00, True, C)["action"], B.CLOSE)
    eq("below the trail: close", B.decide(0.79, 1.00, True, C)["action"], B.CLOSE)
    yes("and it says why, in the owner's terms",
        "ارتد" in B.decide(0.79, 1.00, True, C)["why"])

    # The floor. Peak 0.40, trail would be 0.20, but keep_min catches it first at 0.
    eq("once armed it never closes in loss", B.decide(-0.01, 0.40, True, C)["action"], B.CLOSE)
    # With the defaults the trail (peak - 0.20) always fires before the floor, because
    # arming needs peak >= 0.30. The floor is only reachable when give_back exceeds
    # secure_at - a setting the owner is free to choose - so it is tested there.
    W = B.Config(secure_at=0.30, give_back=0.50, keep_min=0.0, max_loss=40.0)
    yes("with give_back above secure_at the trail can sit below zero",
        0.35 - W.give_back < 0)
    eq("and there the floor is what closes it",
       B.decide(-0.10, 0.35, True, W)["action"], B.CLOSE)
    yes("saying it closed before turning into a loss",
        "قبل ما تصير خسارة" in B.decide(-0.10, 0.35, True, W)["why"])
    eq("while still in profit it holds", B.decide(0.05, 0.35, True, W)["action"], B.HOLD)
    yes("an unarmed basket is allowed to be negative",
        B.decide(-5.0, 0.0, False, C)["action"] == B.HOLD)

    # The basket stop, and it must come FIRST.
    eq("the basket stop closes it", B.decide(-40.0, 0.0, False, C)["action"], B.CLOSE)
    yes("and says so", "خسارة السلة" in B.decide(-40.0, 0.0, False, C)["why"])
    yes("it beats the trail when both apply",
        "خسارة السلة" in B.decide(-45.0, 1.00, True, C)["why"])
    eq("just inside the limit it holds", B.decide(-39.99, 0.0, False, C)["action"], B.HOLD)

    # The peak only ever rises, and `decide` remembers nothing by itself.
    near("the peak rises with the profit", B.decide(5.0, 2.0, True, C)["peak"], 5.0)
    near("and never falls back", B.decide(2.0, 5.0, True, C)["peak"], 5.0)
    yes("armed stays armed", B.decide(0.0, 5.0, True, C)["armed"])
    a = B.decide(1.23, 0.4, True, C); b = B.decide(1.23, 0.4, True, C)
    eq("the same inputs always give the same answer", a, b)

    print("\n--- the stop on each position ---")
    st = B.stop_for("buy", 4000.00, 0.01, C)
    near("a buy's stop is 10$ below", st, 3990.00, tol=0.011)
    near("and costs what it promised", B.risk_of("buy", 4000.0, st, 0.01, C), 10.0, tol=0.02)
    st = B.stop_for("sell", 4000.00, 0.01, C)
    near("a sell's stop is 10$ above", st, 4010.00, tol=0.011)
    yes("a buy's stop is BELOW the entry", B.stop_for("buy", 4000.0, 0.01, C) < 4000.0)
    yes("a sell's stop is ABOVE it", B.stop_for("sell", 4000.0, 0.01, C) > 4000.0)

    # Bigger lot, same dollars, so the stop must come closer.
    near("0.05 lots gets a 2.00$ distance, not 10.00$",
         4000.0 - B.stop_for("buy", 4000.0, 0.05, C), 2.00, tol=0.011)
    # This is the video's trade. 0.05 gold ran 105$ for -525$.
    # The video's trade, exactly. Rounding away from the entry costs at most one
    # tick, which on 0.05 lots of gold is 5 cents - so 10.00$ to 10.05$, never under.
    v_risk = B.risk_of("sell", 4031.85, B.stop_for("sell", 4031.85, 0.05, C), 0.05, C)
    tick = (10 ** -C.digits) * 0.05 * C.contract
    near("one tick on 0.05 gold is 5 cents", tick, 0.05)
    yes("the video's -525$ trade would have cost 10$, never less",
        10.0 <= v_risk <= 10.0 + tick + 1e-9)
    yes("instead of 525.40$", 525.40 / v_risk > 52)

    # Rounding must go AWAY from the entry, never to nearest: rounding toward it
    # silently makes the stop tighter than the figure that was promised.
    yes("a buy's stop rounds DOWN (away)",
        B.risk_of("buy", 4000.0, B.stop_for("buy", 4000.0, 0.01, C), 0.01, C) >= 10.0)
    yes("a sell's stop rounds UP (away)",
        B.risk_of("sell", 4000.0, B.stop_for("sell", 4000.0, 0.01, C), 0.01, C) >= 10.0)

    # 0.01 lots gives a distance of exactly 10.00, so rounding cannot show itself.
    # 0.03 gives 3.3333: floored it costs 10.02$, rounded to nearest only 9.99$ -
    # under the figure promised. That is why the direction is pinned, not the value.
    for v, want_floor, want_round in ((0.03, 3996.66, 3996.67),):
        got = B.stop_for("buy", 4000.00, v, C)
        near(f"a buy's stop on {v} lots floors to {want_floor}", got, want_floor, tol=1e-9)
        yes("which is NOT what rounding to nearest gives", abs(got - want_round) > 1e-9)
        yes("so the risk is never under the 10$ promised",
            B.risk_of("buy", 4000.0, got, v, C) >= 10.0)
        s_sell = B.stop_for("sell", 4000.00, v, C)
        near("and a sell's stop ceils to 4003.34", s_sell, 4003.34, tol=1e-9)
        yes("also never under 10$", B.risk_of("sell", 4000.0, s_sell, v, C) >= 10.0)

    near("the broker's minimum distance widens a too-close stop",
         B.stop_for("buy", 4000.0, 1.0, C, min_gap=0.50), 3999.50, tol=0.011)
    yes("but never narrows a wider one",
        B.stop_for("buy", 4000.0, 0.01, C, min_gap=0.50) < 3999.50)

    # No stop means do not open. Not a warning - a refusal.
    eq("zero volume gives no stop", B.stop_for("buy", 4000.0, 0.0, C), None)
    eq("garbage gives no stop", B.stop_for("buy", "abc", 0.01, C), None)
    eq("a zero contract size gives no stop",
       B.stop_for("buy", 4000.0, 0.01, B.Config(contract=0.0)), None)

    print("\n--- the bot, end to end ---")
    cfg = B.Config(digits=2, contract=100.0, lot=0.01, levels=2, step=1.0, first_gap=0.5,
                   stop_dollars=10.0, secure_at=0.30, give_back=0.20, max_positions=4,
                   max_loss=40.0)
    br = T.DryBroker(cfg, start=4000.0, drift=-0.40, vol=0.0, seed=1)
    en = T.Engine(br, cfg)
    en.step()
    eq("it arms four pending orders", len(br.get_orders()), 4)
    yes("every one carries a stop", all(o["stop"] for o in br.get_orders()))

    for _ in range(6):
        br.tick(); en.step()
    s = B.summarise(br.get_positions(), "sell")
    yes("a falling market fills the sell rungs", s["count"] >= 2)
    yes("and the basket is in profit", s["profit"] > 0)
    yes("and armed", en.state["sell"]["armed"])
    peak = en.state["sell"]["peak"]

    # Now turn it round. The whole basket should close, together.
    n_before = s["count"]
    br.drift = +0.60
    for _ in range(6):
        br.tick(); en.step()
        if B.summarise(br.get_positions(), "sell")["count"] == 0:
            break
    eq("on the reversal the WHOLE sell basket closed", len(B.summarise(br.get_positions(), "sell")["ids"]), 0)
    yes(f"all {n_before} of them, not one", len(br.closed) >= n_before)
    yes("and in profit", sum(p["profit"] for p in br.closed) > 0)
    near("the state resets for the next one", en.state["sell"]["peak"], 0.0)
    no("and disarms", en.state["sell"]["armed"])
    yes("the peak it reached was real", peak > 0)

    print("\n--- the bot refuses rather than opening blind ---")
    # A config where no stop can be computed. The engine must place nothing at all:
    # a pending order with no stop is a naked position waiting for a trigger.
    nostop = B.Config(digits=2, contract=100.0, lot=0.01, levels=3, step=1.0,
                      first_gap=0.5, stop_dollars=0.0, max_positions=12)
    eq("with no stop_dollars the maths gives None",
       B.stop_for("buy", 4000.0, 0.01, nostop), None)
    bns = T.DryBroker(nostop, start=4000.0, seed=1)
    T.Engine(bns, nostop).step()
    eq("and the engine places NOTHING", len(bns.get_orders()), 0)

    print("\n--- the ladder does not stack on itself ---")
    br4 = T.DryBroker(cfg, start=4000.0, drift=0.0, vol=0.0, seed=1)
    e4 = T.Engine(br4, cfg)
    e4.step()
    first = len(br4.get_orders())
    eq("a first pass arms the ladder", first, 4)
    e4.step()
    eq("a second pass at the same price adds nothing", len(br4.get_orders()), first)
    # The tolerance is what matters: a move smaller than half a step is the SAME
    # ladder. Without it every tick would stack another set of orders.
    br4.price = 4000.10
    e4.step()
    eq("a 0.10$ move is still the same ladder, not a new one",
       len(br4.get_orders()), first)
    br4.price = 4010.00
    e4.step()
    yes("but a 10$ move genuinely is a new one", len(br4.get_orders()) > 0)
    # ...and the rungs it moved past must be CLEARED, not left behind. Without
    # this a trending market leaves a sprawl of far orders that would all fill
    # at once on a sharp reversal.
    eq("the old ladder is cancelled, not left behind", len(br4.get_orders()), first)
    yes("and nothing is left more than one ladder away from the price",
        all(abs(o["price"] - 4010.00) <= cfg.first_gap + cfg.levels * cfg.step + 1e-9
            for o in br4.get_orders()))

    print("\n--- a trending market does not grow the book ---")
    br5 = T.DryBroker(cfg, start=4000.0, drift=-0.30, vol=0.0, seed=1)
    e5 = T.Engine(br5, cfg)
    worst = 0
    for _ in range(30):
        br5.tick(); e5.step()
        worst = max(worst, len(br5.get_orders()))
    rungs = cfg.levels * 2
    yes(f"after 30 trending ticks the book never exceeded {rungs + 2}", worst <= rungs + 2)
    yes("and ends at one ladder's worth", len(br5.get_orders()) <= rungs)
    reach = cfg.first_gap + cfg.levels * cfg.step
    yes(f"with nothing stranded further than {reach + cfg.step}$ from the price",
        all(abs(o["price"] - br5.price) <= reach + cfg.step
            for o in br5.get_orders()))

    print("\n--- the position cap is a cap, not a suggestion ---")
    # A cap that only declines to place new orders is not a cap: the ones already
    # on the book go on filling. Measured letting 6 positions open against 4.
    hard = B.Config(digits=2, contract=100.0, lot=0.01, levels=2, step=1.0,
                    first_gap=0.5, stop_dollars=10.0, secure_at=0.30,
                    give_back=0.20, max_positions=4, max_loss=40.0)
    br6 = T.DryBroker(hard, start=4000.0, drift=-0.30, vol=0.0, seed=1)
    e6 = T.Engine(br6, hard)
    most_pos, most_far = 0, 0.0
    for _ in range(30):
        br6.tick(); e6.step()
        most_pos = max(most_pos, len(br6.get_positions()))
        if br6.get_orders():
            most_far = max(most_far, max(abs(o["price"] - br6.price)
                                         for o in br6.get_orders()))
    eq(f"it never exceeds {hard.max_positions} open positions", most_pos, hard.max_positions)
    yes("and at the cap it CLEARS the pendings rather than letting them fill",
        len(br6.get_orders()) == 0 or len(br6.get_positions()) < hard.max_positions)
    # The cleanup must run even at the cap - otherwise stale rungs are stranded
    # forever, which is exactly how three orders ended up 8$ from the price.
    yes("nothing is ever stranded far from the price, even at the cap",
        most_far <= hard.first_gap + hard.levels * hard.step + hard.step)

    print("\n--- the bot refuses when it cannot see ---")
    class Blind(T.DryBroker):
        def get_positions(self): return None
    bl = Blind(cfg, start=4000.0, seed=1)
    e2 = T.Engine(bl, cfg)
    e2.step()
    eq("an unreadable book places NOTHING", len(bl.get_orders()), 0)

    cap = B.Config(digits=2, contract=100.0, lot=0.01, levels=3, step=1.0, first_gap=0.5,
                   stop_dollars=10.0, max_positions=2, max_loss=40.0)
    br3 = T.DryBroker(cap, start=4000.0, seed=1)
    br3.positions = [{"id": f"x{i}", "side": "buy", "volume": 0.01, "entry": 4000.0,
                      "stop": 3990.0, "profit": 0.0} for i in range(2)]
    T.Engine(br3, cap).step()
    eq("at the position cap it adds no new rungs", len(br3.get_orders()), 0)
    print("\n--- a broker that renames things ---")
    # Vantage carries gold as XAUUSD+, not XAUUSD. A first live run that dies on
    # a name is a wasted run, so the near misses are found and named.
    import types
    class _S:
        def __init__(s_, name, cs=100.0, d=2):
            s_.name, s_.trade_contract_size, s_.digits = name, cs, d
            s_.volume_min = s_.volume_step = 0.01
            s_.volume_max, s_.trade_stops_level = 50.0, 20
            s_.spread, s_.filling_mode = 32, 1
    book = [_S("XAUUSD+"), _S("XAGUSD+", 5000.0, 3), _S("GOLD.std"),
            _S("EURUSD+", 100000.0, 5), _S("BTCUSD+", 1.0), _S("US30+", 1.0, 1)]
    fake = types.ModuleType("MetaTrader5")
    fake.initialize = lambda *a, **k: True
    fake.last_error = lambda: (0, "ok")
    fake.symbols_get = lambda: book
    fake.symbol_info = lambda n: next((x for x in book if x.name == n), None)
    fake.symbol_select = lambda n, b_: True
    fake.account_info = lambda: types.SimpleNamespace(balance=100.0, equity=100.0,
                                                      trade_mode=2)
    sys.modules["MetaTrader5"] = fake

    try:
        T.MT5Broker(B.Config(symbol="XAUUSD"))
        died = ""
    except SystemExit as e:
        died = str(e)
    yes("a name the broker does not carry stops the run", died)
    yes("and the message names the one that IS there", "XAUUSD+" in died)
    yes("and the other gold too", "GOLD.std" in died)
    no("without offering something unrelated", "EURUSD+" in died)
    no("or the index", "US30+" in died)

    cfg7 = B.Config(symbol="XAUUSD+")
    br7 = T.MT5Broker(cfg7)
    near("the real contract size is read from the broker", cfg7.contract, 100.0)
    eq("and the real digits", cfg7.digits, 2)
    d7 = br7.describe("XAUUSD+")
    near("the broker's own minimum stop distance is read", d7["stops_level"], 20)
    near("which is 0.20$ of price on a 2-digit symbol",
         d7["stops_level"] * (10 ** -d7["digits"]), 0.20)
    # Bitcoin is one coin a lot, not a hundred. Reading it wrong is a 100x error.
    cfg8 = B.Config(symbol="BTCUSD+")
    T.MT5Broker(cfg8)
    near("bitcoin reads as 1 coin a lot, not 100", cfg8.contract, 1.0)
    near("so a 10$ stop on 0.05 BTC is 200$ of price",
         B.money_to_distance(10.0, 0.05, cfg8.contract)
         if hasattr(B, "money_to_distance") else 10.0 / (0.05 * cfg8.contract), 200.0)
    print("\n--- spacing has to come off the instrument, not off gold ---")
    # Config's step/gap were picked for gold, where a dollar of price is a real
    # step. Bitcoin is one coin a lot instead of a hundred ounces, so the same
    # number is ~135x too small: every rung lands inside the spread, fills at
    # once and at a loss, and the basket stop fires before the idea is tested.
    gold_spec = {"symbol": "XAUUSD", "digits": 2, "contract": 100.0,
                 "min_lot": 0.01, "lot_step": 0.01, "max_lot": 50.0,
                 "stops_level": 0, "spread": 32}
    btc_spec = dict(gold_spec, symbol="BTCUSD", contract=1.0, spread=4500)

    g_lines, g = T.sizing_report(gold_spec, 0.01, 5.0)
    b_lines, bt = T.sizing_report(btc_spec, 0.01, 5.0)
    near("gold: 1.0 of price is 1$ on 0.01 lots", g["per_price_unit"], 1.0)
    near("bitcoin: 1.0 of price is 1 cent", bt["per_price_unit"], 0.01)
    yes("so the suggested step is far wider on bitcoin", bt["step"] > g["step"] * 50)
    near("gold's suggestion lands near the shipped default of 1.00",
         g["step"], 0.96)
    yes("and the shipped default would be absurd on bitcoin",
        bt["step"] > 100.0)
    # The rule that makes it safe: a rung must clear the spread.
    for name, spec, res in (("gold", gold_spec, g), ("bitcoin", btc_spec, bt)):
        spread_price = spec["spread"] * (10 ** -spec["digits"])
        yes(f"{name}: the step clears the spread", res["step"] > spread_price)

    print("\n--- and it says so when the numbers do not work ---")
    # A broker minimum wider than the stop asked for means the real loss is the
    # broker's, not the one in the settings.
    wide = dict(gold_spec, stops_level=800)          # 8.00$ of price
    w_lines, _ = T.sizing_report(wide, 0.01, 5.0)
    yes("a stop under the broker's floor is flagged",
        any("أصغر من حد الوسيط" in ln for ln in w_lines))
    yes("quoting the loss that will really be taken",
        any("8.00$" in ln for ln in w_lines))
    no("and a workable stop is not flagged",
       any("أصغر من حد الوسيط" in ln for ln in g_lines))
    yes("a spread that eats a quarter of the stop is called out",
        any("ياكل" in ln for ln in T.sizing_report(gold_spec, 0.01, 1.0)[0]))
    no("a spread that does not, is not",
       any("ياكل" in ln for ln in T.sizing_report(gold_spec, 0.01, 50.0)[0]))
    bad_spec = dict(gold_spec, contract=0.0)
    yes("a zero contract size does not divide by zero",
        T.sizing_report(bad_spec, 0.01, 5.0)[1] is None)

    del sys.modules["MetaTrader5"]
except Exception:
    import traceback; traceback.print_exc()
    print(); print("CRASHED - the run aborted, remaining checks never ran")
    sys.exit(1)

print()
print("ALL PASS" if FAIL == 0 else f"{FAIL} FAILED")
sys.exit(1 if FAIL else 0)
