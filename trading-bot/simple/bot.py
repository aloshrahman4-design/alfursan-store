"""The bot itself: a ladder of pending orders, and a basket that closes together.

Run it with no broker at all:      python bot.py --dry
Run it against MetaTrader 5:       python bot.py --live

The dry run invents a price that wanders, places the same ladder, fills the same
rungs and secures the same baskets, printing every decision. Nothing is connected
and no money exists - it is there so the logic can be watched for ten minutes
before anything real is risked.

The live run needs the MetaTrader5 package (Windows), with the terminal open and
logged in. It places real orders on whatever account that terminal is signed into,
so it refuses to start on a REAL account unless told to in as many words.
"""
import argparse
import logging
import random
import sys
import time

import basket

log = logging.getLogger("simple")

CFG = basket.Config(
    symbol="XAUUSD",
    lot=0.01,          # size of each rung
    levels=3,          # rungs per side
    step=1.00,         # dollars of price between rungs
    first_gap=0.50,    # dollars from price to the first rung
    stop_dollars=10.0, # the most one position may lose
    secure_at=0.30,    # the basket must make this before securing means anything
    give_back=0.20,    # give back this much of the best figure and it closes
    keep_min=0.0,      # once secured, never close below this
    max_positions=12,
    max_loss=40.0,     # the basket's own stop
)


# =====================================================================================
#  The two brokers. Both answer the same five questions, so the engine below never
#  knows which one it is talking to.
# =====================================================================================
class DryBroker:
    """A price that wanders and a book that fills. No account, no money, no network."""

    def __init__(self, cfg, start=4130.00, drift=0.0, vol=0.35, seed=None):
        self.cfg, self.price = cfg, float(start)
        self.drift, self.vol = float(drift), float(vol)
        self.rng = random.Random(seed)
        self.orders, self.positions, self.closed = [], [], []
        self.n = 0
        self.spread = 0.32

    def tick(self):
        self.price = round(self.price + self.drift + self.rng.gauss(0, self.vol), 2)
        self._fill()
        self._stops()

    def quote(self):
        return {"bid": round(self.price - self.spread / 2, 2),
                "ask": round(self.price + self.spread / 2, 2)}

    def _fill(self):
        for o in list(self.orders):
            hit = (self.price >= o["price"]) if o["side"] == "buy" else (self.price <= o["price"])
            if not hit:
                continue
            self.orders.remove(o)
            self.n += 1
            self.positions.append({"id": f"P{self.n}", "side": o["side"],
                                   "volume": o["volume"], "entry": o["price"],
                                   "stop": o["stop"], "profit": 0.0})
            log.info(f"   ↳ انضرب {o['side']} عند {o['price']}")
        self._mark()

    def _mark(self):
        for p in self.positions:
            move = self.price - p["entry"]
            if p["side"] == "sell":
                move = -move
            p["profit"] = round(move * p["volume"] * self.cfg.contract, 2)

    def _stops(self):
        for p in list(self.positions):
            if not p.get("stop"):
                continue
            hit = (self.price <= p["stop"]) if p["side"] == "buy" else (self.price >= p["stop"])
            if hit:
                log.info(f"   ↳ وقف ضرب على {p['id']} ({p['profit']}$)")
                self.positions.remove(p)
                self.closed.append(p)

    # --- the five questions ---
    def get_price(self):
        return self.quote()

    def get_positions(self):
        self._mark()
        return [dict(p) for p in self.positions]

    def get_orders(self):
        return [dict(o) for o in self.orders]

    def place(self, side, price, volume, stop):
        self.n += 1
        self.orders.append({"id": f"O{self.n}", "side": side, "price": price,
                            "volume": volume, "stop": stop})
        return True

    def cancel(self, oid):
        before = len(self.orders)
        self.orders = [o for o in self.orders if o["id"] != oid]
        return len(self.orders) < before

    def close(self, pid):
        for p in list(self.positions):
            if p["id"] == pid:
                self.positions.remove(p)
                self.closed.append(p)
                return True
        return False

    def account(self):
        self._mark()
        return {"balance": 1000.0, "equity": round(1000.0 + sum(p["profit"] for p in self.positions), 2),
                "demo": True}

    def min_gap(self):
        return 0.20


class MT5Broker:
    """The real terminal on this machine."""

    def __init__(self, cfg):
        self.cfg = cfg
        import MetaTrader5 as mt5            # noqa: N813 - Windows only
        self.mt5 = mt5
        if not mt5.initialize():
            raise SystemExit(f"ما كدرت أتصل بمنصة MT5: {mt5.last_error()}\n"
                             "افتح المنصة وسجّل دخول، وجرّب مرة ثانية.")
        info = mt5.symbol_info(cfg.symbol)
        if info is None:
            # Brokers rename things. Vantage, for one, may carry gold as XAUUSD+
            # or GOLD rather than XAUUSD, and a first run that dies on a name is
            # a wasted run. Find the near misses and name them.
            found = self.find_symbol(cfg.symbol)
            hint = ("\nالموجود عند وسيطك:\n  " + "\n  ".join(found)
                    if found else "\nما لگيت ولا اسم قريب.")
            raise SystemExit(f"ماكو أداة اسمها {cfg.symbol} عند وسيطك.{hint}\n"
                             f"شغّلها بالاسم الصحيح:  --symbol <الاسم>\n"
                             f"أو اعرض الكل:  python bot.py --live --list-symbols")
        if not mt5.symbol_select(cfg.symbol, True):
            raise SystemExit(f"ما كدرت أضيف {cfg.symbol} لـMarket Watch. "
                             "افتحه يدوي بالمنصة وجرّب مرة ثانية.")
        # Read the real numbers instead of trusting the defaults above. A gold
        # contract is 100 oz and a bitcoin one is a single coin: getting this wrong
        # is a hundredfold error in every dollar figure the bot computes.
        cfg.contract = float(info.trade_contract_size)
        cfg.digits = int(info.digits)
        self.info = info
        self.magic = 20261231

    def find_symbol(self, wanted):
        """Names at this broker that look like the one asked for."""
        all_syms = self.mt5.symbols_get()
        if not all_syms:
            return []
        want = (wanted or "").upper().strip()
        # The stem without a broker's decoration: XAUUSD+ -> XAUUSD, GOLD.m -> GOLD
        stem = "".join(ch for ch in want if ch.isalnum())
        alias = {"XAUUSD": ("XAU", "GOLD"), "XAGUSD": ("XAG", "SILVER"),
                 "BTCUSD": ("BTC", "BITCOIN")}.get(want, (stem[:3],) if stem else ())
        hits = []
        for s_ in all_syms:
            n = s_.name.upper()
            if stem and stem in "".join(ch for ch in n if ch.isalnum()):
                hits.append(s_.name)
            elif any(a and a in n for a in alias):
                hits.append(s_.name)
        return sorted(set(hits))[:25]

    def describe(self, name):
        """What this broker says about one instrument, in the bot's own terms."""
        i = self.mt5.symbol_info(name)
        if i is None:
            return None
        return {"symbol": i.name, "digits": int(i.digits),
                "contract": float(i.trade_contract_size),
                "min_lot": float(i.volume_min), "lot_step": float(i.volume_step),
                "max_lot": float(i.volume_max),
                "stops_level": int(i.trade_stops_level),
                "spread": int(i.spread)}

    def _filling(self):
        flags = int(getattr(self.info, "filling_mode", 0))
        if flags & 1:
            return self.mt5.ORDER_FILLING_FOK
        if flags & 2:
            return self.mt5.ORDER_FILLING_IOC
        return self.mt5.ORDER_FILLING_RETURN

    def get_price(self):
        t = self.mt5.symbol_info_tick(self.cfg.symbol)
        if t is None or t.bid <= 0 or t.ask <= 0:
            return None
        return {"bid": float(t.bid), "ask": float(t.ask)}

    def get_positions(self):
        rows = self.mt5.positions_get(symbol=self.cfg.symbol)
        if rows is None:
            return None                     # None means "could not read", not "empty"
        out = []
        for p in rows:
            if int(p.magic) != self.magic:
                continue                    # never touch anything that is not ours
            out.append({"id": str(p.ticket),
                        "side": "buy" if int(p.type) == 0 else "sell",
                        "volume": float(p.volume), "entry": float(p.price_open),
                        "stop": float(p.sl) or None, "profit": float(p.profit)})
        return out

    def get_orders(self):
        rows = self.mt5.orders_get(symbol=self.cfg.symbol)
        if rows is None:
            return None
        out = []
        for o in rows:
            if int(o.magic) != self.magic:
                continue
            t = int(o.type)
            if t not in (4, 5):             # buy stop, sell stop
                continue
            out.append({"id": str(o.ticket), "side": "buy" if t == 4 else "sell",
                        "price": float(o.price_open),
                        "volume": float(o.volume_current)})
        return out

    def place(self, side, price, volume, stop):
        req = {"action": self.mt5.TRADE_ACTION_PENDING, "symbol": self.cfg.symbol,
               "volume": float(volume),
               "type": self.mt5.ORDER_TYPE_BUY_STOP if side == "buy"
                       else self.mt5.ORDER_TYPE_SELL_STOP,
               "price": float(price), "sl": float(stop), "magic": self.magic,
               "comment": "simple", "type_time": self.mt5.ORDER_TIME_GTC,
               "type_filling": self.mt5.ORDER_FILLING_RETURN}
        r = self.mt5.order_send(req)
        # order_send does not raise. A rejected order looks exactly like a filled
        # one until the retcode is read.
        if r is None or r.retcode not in (10008, 10009):
            log.warning(f"رفض الوسيط {side} stop عند {price}: "
                        f"{getattr(r, 'retcode', '?')} {getattr(r, 'comment', '')}")
            return False
        return True

    def cancel(self, oid):
        r = self.mt5.order_send({"action": self.mt5.TRADE_ACTION_REMOVE,
                                 "order": int(oid)})
        return r is not None and r.retcode in (10008, 10009)

    def close(self, pid):
        rows = self.mt5.positions_get(ticket=int(pid))
        if not rows:
            return False
        p = rows[0]
        t = self.mt5.symbol_info_tick(self.cfg.symbol)
        is_buy = int(p.type) == 0
        r = self.mt5.order_send({
            "action": self.mt5.TRADE_ACTION_DEAL, "symbol": p.symbol,
            "volume": float(p.volume),
            "type": self.mt5.ORDER_TYPE_SELL if is_buy else self.mt5.ORDER_TYPE_BUY,
            "position": int(p.ticket), "price": t.bid if is_buy else t.ask,
            "deviation": 20, "magic": self.magic, "comment": "simple close",
            "type_time": self.mt5.ORDER_TIME_GTC, "type_filling": self._filling()})
        if r is None or r.retcode not in (10008, 10009):
            log.warning(f"ما كدرت أسكّر {pid}: {getattr(r, 'retcode', '?')}")
            return False
        return True

    def account(self):
        a = self.mt5.account_info()
        if a is None:
            return None
        return {"balance": float(a.balance), "equity": float(a.equity),
                "demo": int(a.trade_mode) in (0, 1)}

    def min_gap(self):
        return float(self.info.trade_stops_level) * (10 ** -self.cfg.digits)


# =====================================================================================
#  The engine. Two jobs, in this order: look after what is open, then re-arm.
# =====================================================================================
class Engine:
    def __init__(self, broker, cfg):
        self.b, self.cfg = broker, cfg
        # One of these per side. They are the only thing the bot remembers.
        self.state = {"buy": {"peak": 0.0, "armed": False},
                      "sell": {"peak": 0.0, "armed": False}}

    def step(self):
        px = self.b.get_price()
        if not px:
            log.warning("ماكو سعر — السوق مغلق أو الأداة مو مشتركة")
            return
        mid = (px["bid"] + px["ask"]) / 2
        positions = self.b.get_positions()
        orders = self.b.get_orders()
        if positions is None or orders is None:
            # Reading failed. An empty book would tell the bot there is nothing to
            # look after, which is the most dangerous wrong answer available.
            log.warning("ما كدرت أقرا الصفقات أو الأوامر — ما أسوي شي هذي الدورة")
            return

        self.manage(positions)
        self.rearm(mid, positions, orders)

    # --- job one: the baskets -----------------------------------------------------
    def manage(self, positions):
        for side in ("buy", "sell"):
            s = basket.summarise(positions, side)
            st = self.state[side]
            if s["count"] == 0:
                if st["armed"] or st["peak"]:
                    st["peak"], st["armed"] = 0.0, False   # the basket is gone; forget it
                continue

            d = basket.decide(s["profit"], st["peak"], st["armed"], self.cfg)
            st["peak"], st["armed"] = d["peak"], d["armed"]

            mark = "🔒" if st["armed"] else "  "
            log.info(f"{mark} سلة {side}: {s['count']} صفقة · {s['lots']} لوت · "
                     f"{s['profit']:+.2f}$ — {d['why']}")

            if d["action"] == basket.CLOSE:
                # The whole basket, together. This is the owner's own rule:
                # "كل الصفقات اللي داخلة بربح ... كلها يحجزها مباشرة".
                done, failed = 0, 0
                for pid in s["ids"]:
                    if self.b.close(pid):
                        done += 1
                    else:
                        failed += 1
                log.info(f"✅ سكّرت سلة {side}: {done} صفقة بـ{s['profit']:+.2f}$"
                         + (f" (فشل {failed})" if failed else ""))
                if not failed:
                    st["peak"], st["armed"] = 0.0, False

    # --- job two: the ladder --------------------------------------------------------
    def rearm(self, mid, positions, orders):
        want = basket.ladder(mid, self.cfg)
        tol = self.cfg.step / 2.0
        gap = self.b.min_gap()

        # Clear rungs the ladder has moved past. Without this the book grows every
        # time the price trends: the ladder is rebuilt around the new price while
        # the old rungs sit there, so a steady move leaves a sprawl of orders far
        # from the market that would all fill at once on a sharp reversal.
        for side in ("buy", "sell"):
            mine = [o for o in orders if o["side"] == side]
            dead = basket.stale([o["price"] for o in mine], want[side], tol)
            for price in dead:
                for o in mine:
                    if abs(o["price"] - price) <= 1e-9 and self.b.cancel(o["id"]):
                        log.info(f"   ألغيت {side} stop عند {price} — السلّم تحرك")
                        break

        # At the cap, clear the book instead of merely declining to add to it.
        # Orders already placed go on filling regardless, so a cap that only stops
        # new ones is not a cap: it was measured letting 6 positions open against
        # a limit of 4. This runs after the cleanup above, never instead of it.
        if len(positions) >= self.cfg.max_positions:
            left = [o for o in orders
                    if basket.missing([o["price"]], want["buy"] + want["sell"], tol) == []]
            for o in left:
                self.b.cancel(o["id"])
            log.info(f"   وصلت حد الصفقات ({self.cfg.max_positions}) — "
                     f"ألغيت `{len(left)}` أمر وما أضيف جديد")
            return

        for side in ("buy", "sell"):
            have = [o["price"] for o in orders
                    if o["side"] == side
                    and basket.missing([o["price"]], want[side], tol) == []]
            for price in basket.missing(want[side], have, tol):
                if abs(price - mid) < gap:
                    continue                 # the broker would refuse it anyway
                stop = basket.stop_for(side, price, self.cfg.lot, self.cfg, min_gap=gap)
                if stop is None:
                    # No stop means no order. Not a warning, a refusal.
                    log.warning(f"ما كدرت أحسب وقف لـ{side} عند {price} — ما أحط الأمر")
                    continue
                if self.b.place(side, price, self.cfg.lot, stop):
                    r = basket.risk_of(side, price, stop, self.cfg.lot, self.cfg)
                    log.info(f"   وضعت {side} stop {self.cfg.lot} عند {price} "
                             f"· وقف {stop} · مخاطرة {r}$")


def sizing_report(spec, lot, stop_dollars):
    """Turn one broker's instrument spec into the bot's own money terms.

    The spacing defaults in Config were chosen for gold, where a dollar of price
    is a meaningful step. Carry them to bitcoin unchanged and every rung of the
    ladder sits inside the spread: they fill instantly, all at a loss, and the
    basket stop fires before the idea has been tested at all. The numbers below
    are what make that visible before an order is sent rather than after.
    """
    tick = 10.0 ** -spec["digits"]
    per_price_unit = lot * spec["contract"]          # $ per 1.0 of price
    spread_price = spec["spread"] * tick
    lines = []
    add = lines.append
    add(f"  الأداة            {spec['symbol']}")
    add(f"  حجم العقد         {spec['contract']:g}   "
        f"(الذهب 100 أونصة · البتكوين عملة وحدة)")
    add(f"  الخانات           {spec['digits']}   (أصغر حركة {tick:g})")
    add(f"  اللوت             أقل {spec['min_lot']:g} · خطوة {spec['lot_step']:g} "
        f"· أكثر {spec['max_lot']:g}")
    add("")
    add(f"  بلوت {lot:g}:")
    add(f"    حركة 1.0 بالسعر  = {per_price_unit:,.4f}$")
    if per_price_unit <= 0:
        add("    ⚠️  ما أكدر أحسب — حجم العقد صفر")
        return lines, None
    add(f"    السبريد {spec['spread']} نقطة = {spread_price:g} بالسعر "
        f"= {spread_price * per_price_unit:,.4f}$  ← تدفعها بكل صفقة")
    min_gap = spec["stops_level"] * tick
    add(f"    أقل وقف يسمح بيه الوسيط = {min_gap:g} بالسعر "
        f"= {min_gap * per_price_unit:,.4f}$")
    want = stop_dollars / per_price_unit
    add(f"    وقف {stop_dollars:g}$ يعني مسافة {want:,.4f} بالسعر")
    if want < min_gap:
        add(f"    🔴 أصغر من حد الوسيط — خسارتك الحقيقية راح تكون "
            f"{min_gap * per_price_unit:,.2f}$ مو {stop_dollars:g}$")
    # Spacing has to be read off the spread, not copied from another instrument.
    step = max(spread_price * 3.0, min_gap * 1.5)
    arm = max(spread_price * per_price_unit * 2.0, 0.05)
    add("")
    add("  مقترح متناسب مع هذي الأداة:")
    add(f"    --step {step:,.4f}   (٣ أضعاف السبريد، حتى الدرجة ما تولد خاسرة)")
    add(f"    --gap  {step / 2.0:,.4f}")
    add(f"    يحجز فوق {arm:,.2f}$   (ضعف كلفة السبريد)")
    if spread_price * per_price_unit >= stop_dollars * 0.25:
        add(f"    ⚠️  السبريد ياكل "
            f"{spread_price * per_price_unit / stop_dollars * 100:.0f}% من الوقف "
            f"— كبّر الوقف أو اختار وقت سبريد أقل")
    return lines, {"step": step, "arm": arm, "per_price_unit": per_price_unit}


def main():
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--dry", action="store_true", help="تجربة بدون وسيط ولا فلوس")
    g.add_argument("--live", action="store_true", help="على منصة MT5 الحقيقية")
    ap.add_argument("--symbol", default=CFG.symbol)
    ap.add_argument("--ticks", type=int, default=0, help="للتجربة: عدد الدورات ثم يوقف")
    ap.add_argument("--sleep", type=float, default=2.0)
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--drift", type=float, default=-0.05,
                    help="للتجربة: اتجاه السعر (سالب = نازل)")
    ap.add_argument("--i-know-this-is-a-real-account", action="store_true")
    ap.add_argument("--list-symbols", action="store_true",
                    help="اعرض أسماء الأدوات عند وسيطك وأوقف")
    ap.add_argument("--describe", action="store_true",
                    help="اعرض أرقام الأداة بالفلوس (عقد، سبريد، وقف) وأوقف")
    ap.add_argument("--lot", type=float, default=CFG.lot)
    ap.add_argument("--stop", type=float, default=CFG.stop_dollars)
    a = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s",
                        datefmt="%H:%M:%S")
    CFG.symbol = a.symbol

    if a.dry:
        b = DryBroker(CFG, drift=a.drift, seed=a.seed)
        log.info("🧪 تجربة بدون وسيط — ماكو فلوس ولا اتصال")
    elif a.describe:
        import MetaTrader5 as mt5                      # noqa: N813
        if not mt5.initialize():
            raise SystemExit(f"ما كدرت أتصل بمنصة MT5: {mt5.last_error()}")
        if not mt5.symbol_select(a.symbol, True):
            mt5.shutdown()
            raise SystemExit(f"ما لگيت {a.symbol} عند وسيطك. "
                             f"جرّب:  --list-symbols --symbol {a.symbol}")
        i = mt5.symbol_info(a.symbol)
        if i is None:
            mt5.shutdown()
            raise SystemExit(f"ما كدرت أقرا {a.symbol}")
        spec = {"symbol": i.name, "digits": int(i.digits),
                "contract": float(i.trade_contract_size),
                "min_lot": float(i.volume_min), "lot_step": float(i.volume_step),
                "max_lot": float(i.volume_max),
                "stops_level": int(i.trade_stops_level), "spread": int(i.spread)}
        print()
        for ln in sizing_report(spec, a.lot, a.stop)[0]:
            print(ln)
        print()
        mt5.shutdown()
        return 0
    elif a.list_symbols:
        import MetaTrader5 as mt5                      # noqa: N813
        if not mt5.initialize():
            raise SystemExit(f"ما كدرت أتصل بمنصة MT5: {mt5.last_error()}")
        rows = mt5.symbols_get() or []
        want = a.symbol.upper()
        stem = "".join(c for c in want if c.isalnum())[:3]
        print(f"\nعدد الأدوات عند وسيطك: {len(rows)}")
        print(f"اللي تشبه {a.symbol}:\n")
        for s_ in rows:
            n = s_.name.upper()
            if stem and (stem in n or "GOLD" in n or "XAU" in n):
                print(f"  {s_.name:16} عقد {s_.trade_contract_size:<10g} "
                      f"خانات {s_.digits}  أقل لوت {s_.volume_min:<6g} "
                      f"خطوة {s_.volume_step:<6g} فرق {s_.spread}")
        print("\nشغّلها بـ:  --symbol <الاسم بالضبط>")
        mt5.shutdown()
        return 0
    else:
        b = MT5Broker(CFG)
        acct = b.account()
        if acct is None:
            raise SystemExit("ما كدرت أقرا الحساب.")
        kind = "تجريبي" if acct["demo"] else "🔴 حقيقي"
        log.info(f"متصل: {kind} · رصيد {acct['balance']}$ · "
                 f"{CFG.symbol} عقد {CFG.contract} خانات {CFG.digits}")
        if not acct["demo"] and not a.i_know_this_is_a_real_account:
            raise SystemExit(
                "🔴 هذا حساب حقيقي. إذا متأكد، شغّلها مع "
                "--i-know-this-is-a-real-account")

    log.info(f"الإعداد: {CFG.levels} درجات كل جهة · خطوة {CFG.step}$ · "
             f"لوت {CFG.lot} · وقف {CFG.stop_dollars}$ للصفقة · "
             f"يحجز فوق {CFG.secure_at}$ · يرتد عند {CFG.give_back}$")

    e = Engine(b, CFG)
    n = 0
    try:
        while True:
            n += 1
            if a.dry:
                b.tick()
                log.info(f"— دورة {n} · السعر {b.price}")
            e.step()
            if a.ticks and n >= a.ticks:
                break
            time.sleep(0 if a.dry and a.ticks else a.sleep)
    except KeyboardInterrupt:
        log.info("وقفت. الصفقات والأوامر باقية عند الوسيط مثل ما هي.")
        return 0
    if a.dry:
        booked = sum(p["profit"] for p in b.closed)
        live = sum(p["profit"] for p in b.get_positions())
        log.info(f"انتهت التجربة: سكّرت {len(b.closed)} صفقة بـ{booked:+.2f}$ · "
                 f"مفتوح {len(b.get_positions())} بـ{live:+.2f}$")
    return 0


if __name__ == "__main__":
    sys.exit(main())
