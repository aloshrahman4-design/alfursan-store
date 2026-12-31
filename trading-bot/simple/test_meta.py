"""The MetaApi adapter. Run: python3 test_meta.py

The fake below answers the way the real service does, including the parts that
cost money when they are mistranslated: "no stop" arriving as 0.0, a book that
could not be read arriving as None, and other people's trades sitting in the
same account.
"""
import asyncio, os, sys, types
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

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
def near(n, g, w, tol=1e-6):
    global FAIL
    try: ok = g is not None and abs(float(g) - float(w)) <= tol
    except (TypeError, ValueError): ok = False
    if not ok: FAIL += 1
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else f"   got={g!r} want={w!r}"))

MAGIC = 888001

class FakeConn:
    """Answers the way MetaApi does, spelling and all."""
    def __init__(self, **kw):
        self.o = {"state": "DEPLOYED", "bid": 4130.00, "ask": 4130.32,
                  "contract": 100.0, "digits": 2, "stops": 20, "type": "ACCOUNT_TRADE_MODE_REAL",
                  "spec_fails": False, "pos_fails": False, "ord_fails": False,
                  "place_fails": False, "slow": False}
        self.o.update(kw)
        self.positions, self.orders, self.sent, self.cancelled, self.closed = [], [], [], [], []
        self.n = 0
    async def connect(self): pass
    async def wait_synchronized(self, *a, **k): pass
    async def close(self): pass
    async def get_symbol_specification(self, s):
        if self.o["spec_fails"]:
            raise RuntimeError("ماكو أداة بهذا الاسم")
        return {"symbol": s, "digits": self.o["digits"],
                "contractSize": self.o["contract"], "stopsLevel": self.o["stops"],
                "minVolume": 0.01, "volumeStep": 0.01}
    async def get_symbol_price(self, symbol=None, **k):
        if self.o["slow"]: await asyncio.sleep(60)
        return {"bid": self.o["bid"], "ask": self.o["ask"]}
    async def get_positions(self):
        if self.o["pos_fails"]: raise RuntimeError("انقطع")
        return list(self.positions)
    async def get_orders(self):
        if self.o["ord_fails"]: raise RuntimeError("انقطع")
        return list(self.orders)
    async def get_account_information(self):
        return {"balance": 100.0, "equity": 98.5, "type": self.o["type"],
                "server": "VantageMarkets-Live 8", "login": 35989937,
                "broker": "Vantage Global Prime LLP"}
    async def _mk(self, kind, symbol, volume, open_price, stop_loss, take_profit, options):
        if self.o["place_fails"]:
            raise RuntimeError("رفض الوسيط")
        self.n += 1
        self.sent.append({"kind": kind, "symbol": symbol, "volume": volume,
                          "open_price": open_price, "stop_loss": stop_loss,
                          "take_profit": take_profit, "options": options})
        return {"orderId": f"O{self.n}"}
    async def create_stop_buy_order(self, symbol=None, volume=None, open_price=None,
                                    stop_loss=None, take_profit=None, options=None):
        return await self._mk("buy", symbol, volume, open_price, stop_loss, take_profit, options)
    async def create_stop_sell_order(self, symbol=None, volume=None, open_price=None,
                                     stop_loss=None, take_profit=None, options=None):
        return await self._mk("sell", symbol, volume, open_price, stop_loss, take_profit, options)
    async def cancel_order(self, oid):
        self.cancelled.append(oid); return {"ok": True}
    async def close_position(self, pid):
        self.closed.append(pid); return {"ok": True}

def build(**kw):
    """A MetaBroker wired to the fake, skipping only the network handshake."""
    import basket as B, broker_meta as M
    cfg = B.Config(symbol="XAUUSD", digits=2, contract=1.0)
    b = M.MetaBroker.__new__(M.MetaBroker)
    b.cfg, b._spec = cfg, {}
    b._loop = asyncio.new_event_loop()
    import threading
    b._thread = threading.Thread(target=b._loop.run_forever, daemon=True)
    b._thread.start()
    conn = FakeConn(**kw)
    b.conn = conn
    # Go through the adapter's own step rather than setting these by hand, so a
    # hardcoded contract size here is actually exercised.
    b.apply_spec(b._run(conn.get_symbol_specification("XAUUSD")))
    return b, conn, cfg

sys.modules.setdefault("metaapi_cloud_sdk",
                       types.SimpleNamespace(MetaApi=object))
import broker_meta as M
M.MetaApi = object

try:
    print("--- the specification is read, not assumed ---")
    b, conn, cfg = build()
    near("gold's contract size comes from the broker", cfg.contract, 100.0)
    eq("and its digits", cfg.digits, 2)
    near("the broker's stop floor is 20 points = 0.20", b.min_gap(), 0.20)

    b1b, _, cfg1b = build(contract=5000.0, digits=3)
    near("silver's 5000 is taken too, not forced to 100", cfg1b.contract, 5000.0)
    eq("and its three digits", cfg1b.digits, 3)
    b2, c2, cfg2 = build(contract=1.0, digits=2, stops=0)
    # Bitcoin is one coin a lot. Assuming a hundred is a hundredfold money error.
    near("bitcoin reads as 1, not 100", cfg2.contract, 1.0)
    near("a zero stops level is no floor", b2.min_gap(), 0.0)

    print("\n--- prices ---")
    q = b.get_price()
    near("bid", q["bid"], 4130.00); near("ask", q["ask"], 4130.32)
    b3, c3, _ = build(bid=0.0, ask=0.0)
    eq("a zero quote is not a price", b3.get_price(), None)

    print("\n--- positions: spelling, and whose they are ---")
    conn.positions = [
        {"id": "p1", "symbol": "XAUUSD", "type": "POSITION_TYPE_SELL", "volume": 0.01,
         "openPrice": 4131.0, "stopLoss": 4141.0, "unrealizedProfit": 1.25, "magic": MAGIC},
        {"id": "p2", "symbol": "XAUUSD", "type": "POSITION_TYPE_BUY", "volume": 0.02,
         "openPrice": 4129.0, "stopLoss": 0.0, "unrealizedProfit": -0.5, "magic": MAGIC},
        {"id": "p3", "symbol": "XAUUSD", "type": "POSITION_TYPE_BUY", "volume": 1.0,
         "openPrice": 4000.0, "stopLoss": 0.0, "unrealizedProfit": 99.0, "magic": 0},
        {"id": "p4", "symbol": "XAUUSD", "type": "POSITION_TYPE_BUY", "volume": 0.5,
         "openPrice": 4000.0, "stopLoss": 0.0, "unrealizedProfit": 5.0, "magic": 777333},
        {"id": "p5", "symbol": "EURUSD", "type": "POSITION_TYPE_BUY", "volume": 0.1,
         "openPrice": 1.08, "stopLoss": 0.0, "unrealizedProfit": 1.0, "magic": MAGIC},
    ]
    got = b.get_positions()
    eq("only this bot's own trades are seen", [p["id"] for p in got], ["p1", "p2"])
    # p3 is the owner's own hand-placed trade; p4 belongs to the big bot.
    no("a manual trade (magic 0) is never ours", any(p["id"] == "p3" for p in got))
    no("nor the big bot's", any(p["id"] == "p4" for p in got))
    no("nor another symbol", any(p["id"] == "p5" for p in got))
    eq("POSITION_TYPE_SELL becomes sell", got[0]["side"], "sell")
    eq("POSITION_TYPE_BUY becomes buy", got[1]["side"], "buy")
    near("openPrice becomes entry", got[0]["entry"], 4131.0)
    near("unrealizedProfit becomes profit", got[0]["profit"], 1.25)
    near("a real stop comes through", got[0]["stop"], 4141.0)
    # The one that matters: 0.0 means "no stop", and a position that looks
    # protected and is not is exactly how the account lost 525$.
    eq("a stopLoss of 0.0 becomes None, not 0.0", got[1]["stop"], None)
    no("so it is falsy, and the engine will see it as unprotected", got[1]["stop"])

    print("\n--- a book that cannot be read is NOT an empty book ---")
    bf, cf, _ = build(pos_fails=True)
    eq("a failed position read returns None", bf.get_positions(), None)
    bo, co, _ = build(ord_fails=True)
    eq("a failed order read returns None", bo.get_orders(), None)

    print("\n--- orders ---")
    conn.orders = [
        {"id": "o1", "symbol": "XAUUSD", "type": "ORDER_TYPE_BUY_STOP",
         "openPrice": 4132.0, "volume": 0.01, "magic": MAGIC},
        {"id": "o2", "symbol": "XAUUSD", "type": "ORDER_TYPE_SELL_STOP",
         "openPrice": 4128.0, "volume": 0.01, "magic": MAGIC},
        {"id": "o3", "symbol": "XAUUSD", "type": "ORDER_TYPE_BUY_LIMIT",
         "openPrice": 4100.0, "volume": 0.01, "magic": MAGIC},
        {"id": "o4", "symbol": "XAUUSD", "type": "ORDER_TYPE_BUY_STOP",
         "openPrice": 4132.0, "volume": 5.0, "magic": 0},
    ]
    go = b.get_orders()
    eq("only our own stop orders", sorted(o["id"] for o in go), ["o1", "o2"])
    no("a limit order is not ours to manage", any(o["id"] == "o3" for o in go))
    no("nor a manual pending order", any(o["id"] == "o4" for o in go))
    eq("BUY_STOP reads as buy", [o for o in go if o["id"] == "o1"][0]["side"], "buy")

    print("\n--- placing ---")
    yes("a stop buy is accepted", b.place("buy", 4132.50, 0.01, 4122.50))
    s = conn.sent[-1]
    eq("as a stop BUY", s["kind"], "buy")
    near("at the price asked", s["open_price"], 4132.50)
    # The stop travels WITH the order. Sent after, the order can fill naked in
    # the gap between the two calls.
    near("carrying its stop in the same call", s["stop_loss"], 4122.50)
    eq("stamped with this bot's magic", s["options"]["magic"], MAGIC)
    yes("a stop sell too", b.place("sell", 4127.50, 0.01, 4137.50))
    eq("as a stop SELL", conn.sent[-1]["kind"], "sell")
    bp, cp, _ = build(place_fails=True)
    no("a refused order reports failure, not success", bp.place("buy", 1.0, 0.01, 0.9))

    print("\n--- cancelling and closing ---")
    yes("cancel reports success", b.cancel("o1"))
    eq("and really cancelled it", conn.cancelled[-1], "o1")
    yes("close reports success", b.close("p1"))
    eq("and really closed it", conn.closed[-1], "p1")

    print("\n--- the account ---")
    a = b.account()
    near("balance", a["balance"], 100.0)
    near("equity", a["equity"], 98.5)
    no("a REAL account is not reported as demo", a["demo"])
    eq("the broker is named", a["broker"], "Vantage Global Prime LLP")
    bd, cd, _ = build(type="ACCOUNT_TRADE_MODE_DEMO")
    yes("a demo account is", bd.account()["demo"])
    bc, cc, _ = build(type="ACCOUNT_TRADE_MODE_CONTEST")
    yes("so is a contest account", bc.account()["demo"])
    bu, cu, _ = build(type="SOMETHING_NEW")
    no("but anything unrecognised is treated as REAL", bu.account()["demo"])

    print("\n--- a hung call does not hang the bot ---")
    M.CALL_TIMEOUT = 1.0
    bs, cs, _ = build(slow=True)
    import time as _t
    t0 = _t.time()
    got = bs.get_price()
    took = _t.time() - t0
    eq("it gives up and returns nothing", got, None)
    yes(f"within the timeout, not forever ({took:.1f}s)", took < 8)
    M.CALL_TIMEOUT = 20.0

    print("\n--- the engine cannot tell which broker it has ---")
    import bot as T
    b9, c9, cfg9 = build()
    cfg9.lot, cfg9.levels, cfg9.step = 0.01, 2, 1.0
    cfg9.first_gap, cfg9.stop_dollars = 0.5, 10.0
    cfg9.max_positions, cfg9.max_loss = 8, 40.0
    cfg9.secure_at, cfg9.give_back, cfg9.keep_min = 0.30, 0.20, 0.0
    e9 = T.Engine(b9, cfg9)
    e9.step()
    eq("it armed the whole ladder through MetaApi", len(c9.sent), 4)
    yes("every order carried a stop", all(s["stop_loss"] for s in c9.sent))
    yes("buys above the price", all(s["open_price"] > 4130.16
                                    for s in c9.sent if s["kind"] == "buy"))
    yes("sells below it", all(s["open_price"] < 4130.16
                              for s in c9.sent if s["kind"] == "sell"))
    # The risk each one carries must be the configured figure, through this
    # broker exactly as through the others.
    for s in c9.sent:
        r = abs(s["open_price"] - s["stop_loss"]) * s["volume"] * cfg9.contract
        yes(f"a {s['kind']} at {s['open_price']} risks {r:.2f}$, not more",
            9.99 <= r <= 10.10)
except Exception:
    import traceback; traceback.print_exc()
    print(); print("CRASHED - the run aborted, remaining checks never ran")
    sys.exit(1)

print()
print("ALL PASS" if FAIL == 0 else f"{FAIL} FAILED")
sys.exit(1 if FAIL else 0)
