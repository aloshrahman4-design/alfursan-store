"""The MetaTrader 5 terminal on this machine, behind the same surface as every other broker.

Why this file exists. The bot has been speaking to MT5 through MetaApi, a paid cloud
bridge, and that arrangement cost us three separate things:

  * money, on a metered quota that the engines are full of code to economise against,
  * about a second and a half of delay on every price, on a strategy whose average win
    is 4.52$ against a 0.32$ spread,
  * and once, the account itself - the bot went off the air for eight and a half hours
    and an unpaid balance is the prime suspect. A missed payment should not be able to
    stop a stop loss from being placed.

MetaQuotes' own `MetaTrader5` package talks to a terminal running on the same machine
over local IPC. No quota, no bill, no network in the path, and `symbol_info` answers the
questions `risk.py` must have exactly right - contract size, digits, lot step, and the
broker's real minimum stop distance - instead of the bot inferring them.

Three things about that package shape this file:

1. It is SYNCHRONOUS and not thread-safe, while the bot is asyncio throughout. Every
   call therefore goes through one dedicated worker thread. Not a pool - one thread, so
   two coroutines can never be inside the library at the same time.

2. `order_send` does not raise. It returns a result carrying a retcode, and a rejected
   order looks exactly like an accepted one until that number is read. Every write here
   checks it and raises with the terminal's own comment, so the existing paths - which
   already know how to report "the broker refused and here is what it said" - keep
   working unchanged.

3. The filling mode is per symbol and must be read from the symbol, not assumed. A
   hardcoded FOK is the single commonest reason a working EA refuses to trade at a new
   broker: retcode 10030, "Unsupported filling mode", on every order, for ever.

The package is Windows-only, so it cannot be imported where this was written. It is
imported defensively and the whole adapter is driven by an injected fake in the tests.
"""
import asyncio
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

log = logging.getLogger("harvester.mt5")

try:
    import MetaTrader5 as mt5
except Exception as _e:                 # noqa: BLE001 - Windows-only, absent elsewhere
    mt5 = None
    log.info(f"MetaTrader5 package not available here: {_e}")


def available():
    return mt5 is not None


def configured():
    """Enough to try. A terminal already logged in needs no credentials at all."""
    return mt5 is not None


# Login details are optional: when the terminal is already signed in, `initialize()`
# alone attaches to it. They are read from the environment and NEVER logged.
MT5_PATH = os.environ.get("MT5_PATH", "")           # terminal64.exe, when not default
MT5_LOGIN = os.environ.get("MT5_LOGIN", "")
MT5_PASSWORD = os.environ.get("MT5_PASSWORD", "")
MT5_SERVER = os.environ.get("MT5_SERVER", "")
MT5_TIMEOUT_MS = int(os.environ.get("MT5_TIMEOUT_MS", "60000"))
MT5_DEVIATION = int(os.environ.get("MT5_DEVIATION", "20"))   # slippage, in points
MT5_CALL_TIMEOUT = float(os.environ.get("MT5_CALL_TIMEOUT", "20"))

TRADE_MODE_AR = {0: "ACCOUNT_TRADE_MODE_DEMO", 1: "ACCOUNT_TRADE_MODE_CONTEST",
                 2: "ACCOUNT_TRADE_MODE_REAL"}

RETCODE_DONE = 10009          # TRADE_RETCODE_DONE
RETCODE_PLACED = 10008        # TRADE_RETCODE_PLACED - a pending order accepted
_OK_RETCODES = (RETCODE_DONE, RETCODE_PLACED)


def _n(value, default=0.0):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    return v


def _or_none(value):
    """MT5 writes 0.0 for 'no stop'. The engine reads absence as None, so translate.

    This is not cosmetic. `0.0` is falsy, so most checks survive it - but a report that
    prints a stop of `0.0` reads as a stop at zero, and that is the one number nobody
    should ever see next to a live position.
    """
    v = _n(value, 0.0)
    return v if v > 0 else None


def _iso(ts):
    try:
        return datetime.fromtimestamp(int(ts), tz=timezone.utc).isoformat(timespec="seconds")
    except (TypeError, ValueError, OSError, OverflowError):
        return ""


class MT5Broker:
    """Same surface as PaperBroker and CapitalBroker, backed by the local terminal."""

    # Local IPC, no API quota, nothing metered. The engines read this to decide whether
    # they may look at the market often; saying False here would slow a 2$ grid to a
    # fifteen-second tick for no reason at all.
    streaming = True

    def __init__(self, module=None):
        # `module` exists so the tests can drive this against a faithful fake. In
        # production it is always the real package.
        self.mt5 = module if module is not None else mt5
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mt5")
        self._selected = set()
        self._filling = {}
        self._connected = False

    # --- the one door into a library that is not thread-safe ------------------------
    async def _call(self, fn, *a, **kw):
        if self.mt5 is None:
            raise RuntimeError("MetaTrader5 package is not installed on this machine")
        loop = asyncio.get_running_loop()
        return await asyncio.wait_for(
            loop.run_in_executor(self._pool, lambda: fn(*a, **kw)), timeout=MT5_CALL_TIMEOUT)

    def _last_error(self):
        try:
            code, text = self.mt5.last_error()
            return f"{code}: {text}"
        except Exception:
            return "unknown error"

    # --- lifecycle --------------------------------------------------------------------
    async def connect(self):
        if self.mt5 is None:
            raise RuntimeError("MetaTrader5 package is not installed on this machine")
        kwargs = {"timeout": MT5_TIMEOUT_MS}
        if MT5_PATH:
            kwargs["path"] = MT5_PATH
        if MT5_LOGIN and MT5_PASSWORD and MT5_SERVER:
            try:
                kwargs["login"] = int(MT5_LOGIN)
            except (TypeError, ValueError):
                raise RuntimeError("MT5_LOGIN must be the account number")
            kwargs["password"] = MT5_PASSWORD
            kwargs["server"] = MT5_SERVER
        ok = await self._call(self.mt5.initialize, **kwargs)
        if not ok:
            # Never echo kwargs here: the password is in them.
            raise RuntimeError(f"could not attach to the MT5 terminal - {self._last_error()}")
        self._connected = True
        info = await self._call(self.mt5.account_info)
        if info is None:
            raise RuntimeError(f"terminal attached but no account is logged in - "
                               f"{self._last_error()}")
        log.info(f"mt5 attached: login={getattr(info, 'login', '?')} "
                 f"server={getattr(info, 'server', '?')} "
                 f"mode={TRADE_MODE_AR.get(getattr(info, 'trade_mode', None), '?')}")
        return self

    async def close(self):
        try:
            if self._connected and self.mt5 is not None:
                await self._call(self.mt5.shutdown)
        except Exception as e:
            log.warning(f"mt5 shutdown: {e}")
        finally:
            self._connected = False
            self._pool.shutdown(wait=False)
        return None

    # --- symbols ----------------------------------------------------------------------
    async def _select(self, symbol):
        """A symbol absent from Market Watch quotes as None. Add it once, then remember."""
        if symbol in self._selected:
            return
        ok = await self._call(self.mt5.symbol_select, symbol, True)
        if not ok:
            raise RuntimeError(f"the broker has no symbol named `{symbol}` "
                               f"({self._last_error()})")
        self._selected.add(symbol)

    async def _info(self, symbol):
        await self._select(symbol)
        info = await self._call(self.mt5.symbol_info, symbol)
        if info is None:
            raise RuntimeError(f"no specification for `{symbol}` ({self._last_error()})")
        return info

    async def get_symbol_price(self, symbol=None):
        symbol = symbol or ""
        await self._select(symbol)
        tick = await self._call(self.mt5.symbol_info_tick, symbol)
        if tick is None:
            raise RuntimeError(f"no quote for `{symbol}` ({self._last_error()})")
        bid, ask = _n(getattr(tick, "bid", 0)), _n(getattr(tick, "ask", 0))
        if bid <= 0 or ask <= 0:
            # Outside trading hours the terminal keeps returning the last tick with a
            # zero on one side. Reporting it as a price would have every dollar figure
            # downstream computed against nothing.
            raise RuntimeError(f"`{symbol}` is quoting {bid}/{ask} - the market is "
                               f"closed or the symbol is not subscribed")
        return {"bid": bid, "ask": ask, "time": _iso(getattr(tick, "time", 0))}

    async def get_symbol_specification(self, symbol):
        """The keys grid.normalise_spec reads, named the way MetaApi names them.

        Keeping MetaApi's spelling means risk.py, the grid and /spec need no branch for
        which broker answered - one shape, one set of rules.
        """
        info = await self._info(symbol)
        return {
            "symbol": getattr(info, "name", symbol),
            "digits": int(_n(getattr(info, "digits", 2), 2)),
            "contractSize": _n(getattr(info, "trade_contract_size", 0)),
            "minVolume": _n(getattr(info, "volume_min", 0)),
            "maxVolume": _n(getattr(info, "volume_max", 0)),
            "volumeStep": _n(getattr(info, "volume_step", 0)),
            # stopsLevel is in POINTS, which is what normalise_spec expects; it converts
            # with the digits above. MT5 calls the same number trade_stops_level.
            "stopsLevel": _n(getattr(info, "trade_stops_level", 0)),
            "freezeLevel": _n(getattr(info, "trade_freeze_level", 0)),
        }

    async def _filling_mode(self, symbol):
        """The filling the SYMBOL allows, read from the symbol.

        A hardcoded FOK is why a working robot refuses every order at a new broker:
        retcode 10030, unsupported filling mode, with nothing else wrong. The flags are
        a bitmask - 1 is FOK, 2 is IOC - and a symbol that offers neither takes RETURN.
        """
        if symbol in self._filling:
            return self._filling[symbol]
        info = await self._info(symbol)
        flags = int(_n(getattr(info, "filling_mode", 0)))
        fok = getattr(self.mt5, "ORDER_FILLING_FOK", 0)
        ioc = getattr(self.mt5, "ORDER_FILLING_IOC", 1)
        ret = getattr(self.mt5, "ORDER_FILLING_RETURN", 2)
        if flags & 1:
            mode = fok
        elif flags & 2:
            mode = ioc
        else:
            mode = ret
        self._filling[symbol] = mode
        return mode

    # --- account ------------------------------------------------------------------------
    async def get_account_information(self):
        info = await self._call(self.mt5.account_info)
        if info is None:
            raise RuntimeError(f"could not read the account ({self._last_error()})")
        mode = getattr(info, "trade_mode", None)
        return {
            "balance": round(_n(getattr(info, "balance", 0)), 2),
            "equity": round(_n(getattr(info, "equity", 0)), 2),
            "margin": round(_n(getattr(info, "margin", 0)), 2),
            "freeMargin": round(_n(getattr(info, "margin_free", 0)), 2),
            "marginLevel": round(_n(getattr(info, "margin_level", 0)), 2),
            "currency": getattr(info, "currency", "USD"),
            "leverage": _n(getattr(info, "leverage", 0)),
            "login": getattr(info, "login", ""),
            "server": getattr(info, "server", ""),
            # Spelled like MetaApi so one demo check covers both brokers.
            "type": TRADE_MODE_AR.get(mode if mode is None else int(mode), "UNKNOWN"),
        }

    # --- the book -----------------------------------------------------------------------
    def _position(self, p):
        return {
            "id": str(getattr(p, "ticket", "")),
            "symbol": getattr(p, "symbol", ""),
            "type": ("POSITION_TYPE_BUY" if int(_n(getattr(p, "type", 0))) == 0
                     else "POSITION_TYPE_SELL"),
            "volume": _n(getattr(p, "volume", 0)),
            "openPrice": _n(getattr(p, "price_open", 0)),
            "currentPrice": _n(getattr(p, "price_current", 0)),
            "stopLoss": _or_none(getattr(p, "sl", 0)),
            "takeProfit": _or_none(getattr(p, "tp", 0)),
            "magic": int(_n(getattr(p, "magic", 0))),
            "swap": _n(getattr(p, "swap", 0)),
            # The engine's rules are written against net money, and swap is money that
            # has already left the account. MetaApi reports profit without it, so this
            # keeps both sides comparable and reports the swap separately.
            "unrealizedProfit": round(_n(getattr(p, "profit", 0)), 2),
            "comment": getattr(p, "comment", ""),
            "time": _iso(getattr(p, "time", 0)),
        }

    async def get_positions(self):
        rows = await self._call(self.mt5.positions_get)
        if rows is None:
            # None means "the call failed", which is NOT the same as "nothing is open".
            # An empty book tells every guard it has nothing to protect.
            raise RuntimeError(f"could not read open positions ({self._last_error()})")
        return [self._position(p) for p in rows]

    _ORDER_TYPE = {2: "ORDER_TYPE_BUY_LIMIT", 3: "ORDER_TYPE_SELL_LIMIT",
                   4: "ORDER_TYPE_BUY_STOP", 5: "ORDER_TYPE_SELL_STOP",
                   6: "ORDER_TYPE_BUY_STOP_LIMIT", 7: "ORDER_TYPE_SELL_STOP_LIMIT"}

    def _order(self, o):
        t = int(_n(getattr(o, "type", -1), -1))
        return {
            "id": str(getattr(o, "ticket", "")),
            "symbol": getattr(o, "symbol", ""),
            "type": self._ORDER_TYPE.get(t, f"ORDER_TYPE_{t}"),
            "openPrice": _n(getattr(o, "price_open", 0)),
            "volume": _n(getattr(o, "volume_current", getattr(o, "volume_initial", 0))),
            "stopLoss": _or_none(getattr(o, "sl", 0)),
            "takeProfit": _or_none(getattr(o, "tp", 0)),
            "magic": int(_n(getattr(o, "magic", 0))),
            "comment": getattr(o, "comment", ""),
            "time": _iso(getattr(o, "time_setup", 0)),
        }

    async def get_orders(self, **kw):
        rows = await self._call(self.mt5.orders_get)
        if rows is None:
            raise RuntimeError(f"could not read pending orders ({self._last_error()})")
        return [self._order(o) for o in rows]

    # --- writes ---------------------------------------------------------------------------
    def _check(self, res, what):
        """order_send never raises. Read the retcode or you have not checked anything."""
        if res is None:
            raise RuntimeError(f"{what}: the terminal returned nothing "
                               f"({self._last_error()})")
        code = int(_n(getattr(res, "retcode", -1), -1))
        if code in _OK_RETCODES:
            return res
        comment = getattr(res, "comment", "") or ""
        extra = ""
        if code == 10030:
            extra = " (وضع التنفيذ مو مدعوم على هذي الأداة)"
        elif code in (10016, 10017):
            extra = " (الوقف قريب من السعر أكثر من حد الوسيط)"
        elif code == 10019:
            extra = " (ماكو هامش كافي)"
        raise RuntimeError(f"{what}: retcode {code} {comment}{extra}".strip())

    async def _deal(self, symbol, volume, side, stop_loss=None, take_profit=None,
                    options=None):
        await self._select(symbol)
        tick = await self.get_symbol_price(symbol)
        price = tick["ask"] if side == "buy" else tick["bid"]
        req = {
            "action": self.mt5.TRADE_ACTION_DEAL,
            "symbol": symbol,
            "volume": float(volume),
            "type": (self.mt5.ORDER_TYPE_BUY if side == "buy"
                     else self.mt5.ORDER_TYPE_SELL),
            "price": price,
            "deviation": MT5_DEVIATION,
            "magic": int((options or {}).get("magic", 0)),
            "comment": str((options or {}).get("comment", "rh"))[:31],
            "type_time": getattr(self.mt5, "ORDER_TIME_GTC", 0),
            "type_filling": await self._filling_mode(symbol),
        }
        # The stop travels WITH the order. Sending it afterwards leaves a window in
        # which a live position has no limit on it, and that window is exactly where
        # this project has been hurt before.
        if stop_loss:
            req["sl"] = float(stop_loss)
        if take_profit:
            req["tp"] = float(take_profit)
        res = self._check(await self._call(self.mt5.order_send, req),
                          f"{side} {volume} {symbol}")
        return {"positionId": str(getattr(res, "order", "") or getattr(res, "deal", "")),
                "orderId": str(getattr(res, "order", "")),
                "openPrice": _n(getattr(res, "price", price)),
                "volume": _n(getattr(res, "volume", volume))}

    async def create_market_buy_order(self, symbol=None, volume=None, stop_loss=None,
                                      take_profit=None, options=None, **kw):
        return await self._deal(symbol, volume, "buy", stop_loss, take_profit, options)

    async def create_market_sell_order(self, symbol=None, volume=None, stop_loss=None,
                                       take_profit=None, options=None, **kw):
        return await self._deal(symbol, volume, "sell", stop_loss, take_profit, options)

    async def _pending(self, kind, symbol, volume, open_price, stop_loss, take_profit,
                       options):
        await self._select(symbol)
        req = {
            "action": self.mt5.TRADE_ACTION_PENDING,
            "symbol": symbol,
            "volume": float(volume),
            "type": getattr(self.mt5, kind),
            "price": float(open_price),
            "magic": int((options or {}).get("magic", 0)),
            "comment": str((options or {}).get("comment", "rh"))[:31],
            "type_time": getattr(self.mt5, "ORDER_TIME_GTC", 0),
            # A pending order is filled on trigger, so it takes RETURN regardless of
            # what the symbol allows for immediate deals.
            "type_filling": getattr(self.mt5, "ORDER_FILLING_RETURN", 2),
        }
        if stop_loss:
            req["sl"] = float(stop_loss)
        if take_profit:
            req["tp"] = float(take_profit)
        res = self._check(await self._call(self.mt5.order_send, req),
                          f"{kind} {volume} {symbol} @ {open_price}")
        return {"orderId": str(getattr(res, "order", ""))}

    async def create_limit_buy_order(self, symbol=None, volume=None, open_price=None,
                                     stop_loss=None, take_profit=None, options=None, **kw):
        return await self._pending("ORDER_TYPE_BUY_LIMIT", symbol, volume, open_price,
                                   stop_loss, take_profit, options)

    async def create_limit_sell_order(self, symbol=None, volume=None, open_price=None,
                                      stop_loss=None, take_profit=None, options=None, **kw):
        return await self._pending("ORDER_TYPE_SELL_LIMIT", symbol, volume, open_price,
                                   stop_loss, take_profit, options)

    async def create_stop_buy_order(self, symbol=None, volume=None, open_price=None,
                                    stop_loss=None, take_profit=None, options=None, **kw):
        return await self._pending("ORDER_TYPE_BUY_STOP", symbol, volume, open_price,
                                   stop_loss, take_profit, options)

    async def create_stop_sell_order(self, symbol=None, volume=None, open_price=None,
                                     stop_loss=None, take_profit=None, options=None, **kw):
        return await self._pending("ORDER_TYPE_SELL_STOP", symbol, volume, open_price,
                                   stop_loss, take_profit, options)

    async def _find_position(self, position_id):
        rows = await self._call(self.mt5.positions_get, ticket=int(position_id))
        if rows:
            return rows[0]
        for p in await self._call(self.mt5.positions_get) or []:
            if str(getattr(p, "ticket", "")) == str(position_id):
                return p
        raise RuntimeError(f"position {position_id} is not open")

    async def modify_position(self, position_id, stop_loss=None, take_profit=None, **kw):
        p = await self._find_position(position_id)
        # MT5 replaces both fields on every SLTP request, so whichever one is not being
        # changed has to be re-sent as it stands. Omitting it CLEARS it - which, on the
        # take-profit side, would quietly delete a target the owner set by hand.
        sl = float(stop_loss) if stop_loss is not None else _n(getattr(p, "sl", 0))
        tp = float(take_profit) if take_profit is not None else _n(getattr(p, "tp", 0))
        req = {"action": self.mt5.TRADE_ACTION_SLTP,
               "symbol": getattr(p, "symbol", ""),
               "position": int(getattr(p, "ticket", position_id)),
               "sl": sl, "tp": tp}
        self._check(await self._call(self.mt5.order_send, req),
                    f"stop/target on {position_id}")
        return {"positionId": str(position_id)}

    async def close_position(self, position_id):
        p = await self._find_position(position_id)
        symbol = getattr(p, "symbol", "")
        is_buy = int(_n(getattr(p, "type", 0))) == 0
        tick = await self.get_symbol_price(symbol)
        req = {
            "action": self.mt5.TRADE_ACTION_DEAL,
            "symbol": symbol,
            "volume": _n(getattr(p, "volume", 0)),
            # A position is closed by the OPPOSITE deal against its ticket.
            "type": (self.mt5.ORDER_TYPE_SELL if is_buy else self.mt5.ORDER_TYPE_BUY),
            "position": int(getattr(p, "ticket", position_id)),
            "price": tick["bid"] if is_buy else tick["ask"],
            "deviation": MT5_DEVIATION,
            "magic": int(_n(getattr(p, "magic", 0))),
            "comment": "rh close",
            "type_time": getattr(self.mt5, "ORDER_TIME_GTC", 0),
            "type_filling": await self._filling_mode(symbol),
        }
        self._check(await self._call(self.mt5.order_send, req), f"close {position_id}")
        return {"positionId": str(position_id)}

    async def close_position_partially(self, position_id, volume, options=None):
        p = await self._find_position(position_id)
        symbol = getattr(p, "symbol", "")
        is_buy = int(_n(getattr(p, "type", 0))) == 0
        tick = await self.get_symbol_price(symbol)
        req = {
            "action": self.mt5.TRADE_ACTION_DEAL,
            "symbol": symbol,
            "volume": float(volume),
            "type": (self.mt5.ORDER_TYPE_SELL if is_buy else self.mt5.ORDER_TYPE_BUY),
            "position": int(getattr(p, "ticket", position_id)),
            "price": tick["bid"] if is_buy else tick["ask"],
            "deviation": MT5_DEVIATION,
            "magic": int(_n(getattr(p, "magic", 0))),
            "comment": "rh partial",
            "type_time": getattr(self.mt5, "ORDER_TIME_GTC", 0),
            "type_filling": await self._filling_mode(symbol),
        }
        self._check(await self._call(self.mt5.order_send, req),
                    f"partial close {position_id}")
        return {"positionId": str(position_id)}

    async def cancel_order(self, order_id):
        req = {"action": self.mt5.TRADE_ACTION_REMOVE, "order": int(order_id)}
        self._check(await self._call(self.mt5.order_send, req), f"cancel {order_id}")
        return {"orderId": str(order_id)}

    # --- history ---------------------------------------------------------------------------
    async def get_deals_by_time_range(self, start, end, offset=0, limit=1000):
        """Closed deals, shaped the way grid.history_report already reads them."""
        rows = await self._call(self.mt5.history_deals_get, start, end)
        if rows is None:
            return {"deals": []}
        out = []
        for d in rows:
            entry = int(_n(getattr(d, "entry", -1), -1))
            out.append({
                "id": str(getattr(d, "ticket", "")),
                "symbol": getattr(d, "symbol", ""),
                # entry 1 is DEAL_ENTRY_OUT: the deal that CLOSED a position and so
                # the only one carrying a result. history_report filters on this name.
                "entryType": ("DEAL_ENTRY_OUT" if entry == 1 else
                              "DEAL_ENTRY_IN" if entry == 0 else
                              "DEAL_ENTRY_INOUT" if entry == 2 else "DEAL_ENTRY_OTHER"),
                "type": int(_n(getattr(d, "type", -1), -1)),
                "volume": _n(getattr(d, "volume", 0)),
                "price": _n(getattr(d, "price", 0)),
                "profit": _n(getattr(d, "profit", 0)),
                "commission": _n(getattr(d, "commission", 0)),
                "swap": _n(getattr(d, "swap", 0)),
                "magic": int(_n(getattr(d, "magic", 0))),
                "brokerTime": _iso(getattr(d, "time", 0)),
            })
        out.sort(key=lambda r: r["brokerTime"])
        page = out[int(offset):int(offset) + int(limit)]
        return {"deals": page}

    async def get_candles(self, symbol=None, timeframe="1h", limit=200):
        tf = {"1m": "TIMEFRAME_M1", "5m": "TIMEFRAME_M5", "15m": "TIMEFRAME_M15",
              "30m": "TIMEFRAME_M30", "1h": "TIMEFRAME_H1", "4h": "TIMEFRAME_H4",
              "1d": "TIMEFRAME_D1"}.get(str(timeframe).lower(), "TIMEFRAME_H1")
        await self._select(symbol)
        rows = await self._call(self.mt5.copy_rates_from_pos, symbol,
                                getattr(self.mt5, tf), 0, int(limit))
        if rows is None:
            return []
        out = []
        for r in rows:
            try:
                out.append({"time": _iso(r["time"]), "open": float(r["open"]),
                            "high": float(r["high"]), "low": float(r["low"]),
                            "close": float(r["close"]),
                            "volume": float(r["tick_volume"])})
            except (KeyError, IndexError, TypeError, ValueError):
                continue
        return out

    async def data_path(self):
        """The terminal's own folder, so the heartbeat lands where an expert can read it.

        Asked of the terminal rather than guessed: a machine with two installations
        has two of these, and writing to the wrong one means a guardian that never
        sees a heartbeat and cancels the book on its first timer tick.
        """
        info = await self._call(self.mt5.terminal_info)
        if info is None:
            return None
        return getattr(info, "data_path", None) or None

    # --- no-ops the engine calls on a MetaApi connection ---------------------------------
    async def wait_synchronized(self, **kw):
        return True

    async def subscribe_to_market_data(self, **kw):
        return True
