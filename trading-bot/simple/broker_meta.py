"""The same bot, through MetaApi's cloud, with no terminal anywhere.

The owner works from a phone. MetaTrader 5's Python package is Windows-only, and
the MCP server built into MT5 binds to 127.0.0.1 and needs Claude running on that
same desktop - so neither of those is reachable from a phone. MetaApi is: it
holds the broker connection in its own cloud, so the bot can sit on the Linux VM
he already has and be driven entirely from Telegram.

This answers the same five questions as the other brokers, so basket.py and the
engine cannot tell which one they are talking to. Two differences are handled
here rather than leaking upward:

  - MetaApi's SDK is async and the engine is not. Rather than make the whole
    engine async and invalidate everything already tested against the synchronous
    path, the connection is driven on its own event loop in a background thread
    and each method blocks until that loop answers.

  - MetaApi spells things its own way (positionId, openPrice, POSITION_TYPE_BUY)
    and reports "no stop" as 0.0 rather than as nothing. Both are translated at
    this boundary, because a 0.0 that reaches the engine reads as a real stop at
    zero - a position that looks protected and is not.

The call signatures here are the ones range_harvester.py already uses against the
live service, not guesses from documentation.
"""
import asyncio
import logging
import os
import threading

log = logging.getLogger("meta")

try:
    from metaapi_cloud_sdk import MetaApi
except ImportError:                                   # pip install metaapi-cloud-sdk
    MetaApi = None

CALL_TIMEOUT = float(os.environ.get("SIMPLE_META_TIMEOUT", "20"))

# One magic for this bot, so it can never see or touch the big bot's trades or
# anything the owner placed by hand (which carry magic 0).
MAGIC = int(os.environ.get("SIMPLE_MAGIC", "888001"))


def available():
    return MetaApi is not None


def _or_none(v):
    """MetaApi writes 0.0 for 'no stop'. Zero is a price; 'none' is not."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f else None


class MetaBroker:
    """MetaApi, behind the same five questions the other brokers answer."""

    def __init__(self, cfg, token=None, account_id=None):
        if MetaApi is None:
            raise SystemExit("حزمة MetaApi مو منصّبة.\n"
                             "شغّل:  pip install metaapi-cloud-sdk")
        self.cfg = cfg
        self.token = token or os.environ.get("META_API_TOKEN", "").strip()
        self.account_id = account_id or os.environ.get("ACCOUNT_ID", "").strip()
        if not self.token:
            raise SystemExit("ماكو META_API_TOKEN بالبيئة.")
        if not self.account_id:
            raise SystemExit("ماكو ACCOUNT_ID بالبيئة.")
        self.conn = None
        self._spec = {}
        # Its own loop, on its own thread, so the engine stays synchronous.
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True,
                                        name="metaapi")
        self._thread.start()
        self._run(self._connect())

    # --- plumbing -----------------------------------------------------------------
    def _run(self, coro):
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return fut.result(timeout=CALL_TIMEOUT + 10)

    async def _connect(self):
        api = MetaApi(token=self.token)
        account = await api.metatrader_account_api.get_account(self.account_id)
        state = getattr(account, "state", "")
        if state in ("UNDEPLOYED", "DRAFT"):
            raise SystemExit(f"الحساب عند MetaApi حالته `{state}` — "
                             "ادخل لوحة MetaApi وشغّله (Deploy) وجرّب مرة ثانية.")
        # The streamed cache: reads come from it instead of being metered calls.
        self.conn = account.get_streaming_connection()
        await self.conn.connect()
        await self.conn.wait_synchronized({"timeoutInSeconds": 120})
        try:
            spec = await asyncio.wait_for(
                self.conn.get_symbol_specification(self.cfg.symbol), timeout=15)
        except Exception as e:
            raise SystemExit(f"ما كدرت أقرا مواصفات {self.cfg.symbol}: {e}\n"
                             "تأكد من اسم الأداة عند وسيطك.")
        self.apply_spec(spec)
        log.info(f"MetaApi متصل · {self.cfg.symbol} عقد {self.cfg.contract} "
                 f"خانات {self.cfg.digits}")

    def apply_spec(self, spec):
        """Take the broker's own numbers for this instrument.

        Gold is 100 ounces a lot and bitcoin is a single coin: assuming either is
        a hundredfold error in every dollar figure the bot computes, so these are
        never defaulted when the broker has told us.
        """
        self._spec = dict(spec or {})
        if self._spec.get("contractSize"):
            self.cfg.contract = float(self._spec["contractSize"])
        if self._spec.get("digits") is not None:
            self.cfg.digits = int(self._spec["digits"])
        return self._spec

    async def _one(self, coro, what):
        try:
            return await asyncio.wait_for(coro, timeout=CALL_TIMEOUT)
        except asyncio.TimeoutError:
            log.warning(f"{what}: انتهت المهلة")
            return None
        except Exception as e:
            log.warning(f"{what}: {e}")
            return None

    # --- the five questions ---------------------------------------------------------
    def get_price(self):
        q = self._run(self._one(
            self.conn.get_symbol_price(symbol=self.cfg.symbol), "السعر"))
        if not q:
            return None
        bid, ask = q.get("bid"), q.get("ask")
        if not bid or not ask or bid <= 0 or ask <= 0:
            return None                      # a zero quote is not a price
        return {"bid": float(bid), "ask": float(ask)}

    def get_positions(self):
        rows = self._run(self._one(self.conn.get_positions(), "الصفقات"))
        if rows is None:
            return None                      # could not read != nothing open
        out = []
        for p in rows:
            if str(p.get("symbol")) != self.cfg.symbol:
                continue
            if int(p.get("magic") or 0) != MAGIC:
                continue                     # never touch anything that is not ours
            out.append({
                "id": str(p.get("id")),
                "side": "buy" if "BUY" in str(p.get("type", "")).upper() else "sell",
                "volume": float(p.get("volume") or 0),
                "entry": float(p.get("openPrice") or 0),
                "stop": _or_none(p.get("stopLoss")),
                "profit": float(p.get("unrealizedProfit") or p.get("profit") or 0),
            })
        return out

    def get_orders(self):
        rows = self._run(self._one(self.conn.get_orders(), "الأوامر"))
        if rows is None:
            return None
        out = []
        for o in rows:
            if str(o.get("symbol")) != self.cfg.symbol:
                continue
            if int(o.get("magic") or 0) != MAGIC:
                continue
            kind = str(o.get("type", "")).upper()
            if "STOP" not in kind:
                continue                     # this bot places stop orders only
            out.append({"id": str(o.get("id")),
                        "side": "buy" if "BUY" in kind else "sell",
                        "price": float(o.get("openPrice") or 0),
                        "volume": float(o.get("volume") or 0)})
        return out

    def place(self, side, price, volume, stop):
        maker = (self.conn.create_stop_buy_order if side == "buy"
                 else self.conn.create_stop_sell_order)
        res = self._run(self._one(
            maker(symbol=self.cfg.symbol, volume=float(volume),
                  open_price=float(price), stop_loss=float(stop),
                  take_profit=None, options={"magic": MAGIC, "comment": "simple"}),
            f"أمر {side} عند {price}"))
        return bool(res and res.get("orderId"))

    def cancel(self, oid):
        return self._run(self._one(self.conn.cancel_order(str(oid)),
                                   f"إلغاء {oid}")) is not None

    def close(self, pid):
        return self._run(self._one(self.conn.close_position(str(pid)),
                                   f"تسكير {pid}")) is not None

    def account(self):
        a = self._run(self._one(self.conn.get_account_information(), "الحساب"))
        if not a:
            return None
        kind = str(a.get("type", "")).upper()
        return {"balance": float(a.get("balance") or 0),
                "equity": float(a.get("equity") or 0),
                # Anything not explicitly demo or contest is treated as real.
                "demo": ("DEMO" in kind or "CONTEST" in kind),
                "server": a.get("server"), "login": a.get("login"),
                "broker": a.get("broker")}

    def min_gap(self):
        """The broker's own minimum stop distance, in price."""
        pts = float(self._spec.get("stopsLevel") or 0)
        return pts * (10 ** -int(self.cfg.digits))

    def shutdown(self):
        try:
            self._run(self._one(self.conn.close(), "قطع الاتصال"))
        except Exception:
            pass
        self._loop.call_soon_threadsafe(self._loop.stop)
