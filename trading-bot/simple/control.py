"""Telegram control for the simple bot: the owner's hand on the switch.

This exists because the owner is running the bot on a live account and watching
it himself. That makes the controls the product, not an accessory, and it sets
the rules this file follows:

  - It starts OFF. Connecting to the account places nothing. Nothing moves until
    the owner sends /on. The first thing that happens on a live account should be
    a message, not an order.
  - /off is a real stop: every pending order the bot placed is cancelled and no
    new one is placed. Open positions keep their broker-side stops and keep being
    looked after, so a basket already in profit can still close in profit rather
    than sitting untended until a stop is hit.
  - /panic closes everything now, positions included, and stays off.
  - Only the owner's chat is obeyed. A trading switch open to anyone who finds
    the bot is not a switch.

The decisions are still basket.py's and the orders still bot.py's; this layer
only starts, stops, and reports.
"""
import asyncio
import logging
import os
import time
from collections import deque

import basket
import bot as runner

log = logging.getLogger("control")

OFF, ON = "off", "on"

# How much the account may lose, from the balance seen at startup, before the bot
# turns itself off and says so. A number the owner can raise, not a suggestion.
MAX_DAY_LOSS = float(os.environ.get("SIMPLE_MAX_DAY_LOSS", "25"))
POLL_SECS = float(os.environ.get("SIMPLE_POLL_SECS", "3"))
BEAT_MINS = float(os.environ.get("SIMPLE_BEAT_MINS", "30"))


def _fmt(x, nd=2):
    try:
        return f"{float(x):,.{nd}f}"
    except (TypeError, ValueError):
        return "?"


class Control:
    """The engine, a switch in front of it, and a record of what it did."""

    def __init__(self, broker, cfg, owner_chat=None, real_ok=False):
        self.b, self.cfg = broker, cfg
        self.engine = runner.Engine(broker, cfg)
        self.mode = OFF                 # nothing happens until the owner says so
        self.owner = owner_chat
        self.lock = asyncio.Lock()
        self.lines = deque(maxlen=80)   # what to show when he asks what happened
        self.halt_reason = None
        # Equity, not balance. Balance ignores open positions and equity counts
        # them, so baselining one against the other books every trade that was
        # already open - his own manual ones included - as a loss the bot made
        # before it placed anything. On his account that was -20.79$ against a
        # 25$ brake at the first tick: the bot would have halted on the owner's
        # trade and looked broken doing it.
        self.start_equity = None
        self.started = time.time()
        self.ticks = 0
        self.errors = 0
        self.last_error = None
        # A broker that keeps failing leaves the bot alive but doing nothing. On a
        # live account that silence is the dangerous part, so it is broken after a
        # few failures in a row and again when the broker comes back.
        self.consec_fail = 0
        self.told_blind = False
        # bot.py refuses a real account without an explicit flag. live.py, the
        # one setup.py actually launches, had no such gate at all - the guard sat
        # on the path nobody takes and was missing from the path everyone takes.
        # It belongs here so both front ends inherit it and cannot drift apart.
        self.real_ok = real_ok
        self.notify = None              # set by main(): an async callable

    # --- the record -------------------------------------------------------------
    def note(self, text):
        stamp = time.strftime("%H:%M:%S")
        self.lines.append(f"{stamp} {text}")
        log.info(text)

    async def tell(self, text):
        if self.notify:
            try:
                await self.notify(text)
            except Exception as e:                      # never let a failed
                log.warning(f"ما كدرت أرسل للتليجرام: {e}")   # message stop trading

    # --- the switch -------------------------------------------------------------
    async def turn_on(self, confirm=False):
        """Start placing orders. On a real account, only on a second, explicit word.

        The first `on` against real money answers with the account, the balance
        and what the bot is about to risk, and does nothing. Saying it twice is
        not bureaucracy: `on` is three letters and the difference between a
        rehearsal and his own savings is invisible from the keyboard.
        """
        async with self.lock:
            if self.mode == ON:
                return "شغّال أصلاً."
            if not self.real_ok:
                acct = await self._call(self.b.account)
                if acct is None:
                    return ("❌ ما كدرت أقرا الحساب، فما راح أشغّل.\n"
                            "تأكد المنصة مفتوحة ومسجّل دخول، وجرّب مرة ثانية.")
                if not acct.get("demo"):
                    if not confirm:
                        self.note("طلبت تأكيد — حساب حقيقي")
                        return (
                            "🔴 *هذا حساب حقيقي — فلوسك الحقيقية.*\n"
                            f"• رقم `{acct.get('login', '؟')}` · "
                            f"رصيد `{acct.get('balance', 0):,.2f}$`\n"
                            f"• {self.cfg.symbol} · لوت `{self.cfg.lot}` · "
                            f"`{self.cfg.levels}` درجات كل جهة\n"
                            f"• وقف الصفقة `{self.cfg.stop_dollars}$` · "
                            f"حد الخسارة `{MAX_DAY_LOSS}$`\n\n"
                            "ما شغّلت شي. إذا متأكد، أرسل:\n"
                            "`on yes`")
                    self.note("المالك أكّد التشغيل على حساب حقيقي")
                self.real_ok = True
            self.mode = ON
            self.halt_reason = None
            self.note("شغّلني المالك")
            return "✅ *شغّال.* راح أحط السلّم وأدير السلال."

    async def turn_off(self, why="أوقفني المالك"):
        """Stop placing. Cancel what is waiting. Keep looking after what is open."""
        async with self.lock:
            self.mode = OFF
            self.halt_reason = why
            killed, failed = await self._clear_pendings()
            self.note(f"وقفت ({why}) — ألغيت {killed} أمر معلّق")
            msg = [f"🛑 *موقوف.* {why}",
                   f"• ألغيت `{killed}` أمر معلّق" + (f" (فشل `{failed}`)" if failed else ""),
                   "• ما راح أحط أوامر جديدة"]
            pos = await self._positions()
            if pos:
                tot = sum(float(p.get("profit", 0)) for p in pos)
                msg.append(f"• باقي `{len(pos)}` صفقة مفتوحة بـ`{_fmt(tot)}$` — "
                           "عليها وقف وراح أظل أديرها حتى تسكّر")
                msg.append("• تريد تسكّرها كلها الحين؟ `/panic`")
            else:
                msg.append("• ماكو صفقات مفتوحة")
            return "\n".join(msg)

    async def panic(self):
        """Everything closed, now. The owner's emergency, not a strategy decision."""
        async with self.lock:
            self.mode = OFF
            self.halt_reason = "طوارئ"
            killed, kfail = await self._clear_pendings()
            pos = await self._positions()
            if pos is None:
                self.note("طوارئ: ما كدرت أقرا الصفقات")
                return ("⚠️ ألغيت الأوامر المعلقة بس *ما كدرت أقرا الصفقات*.\n"
                        "سكّرها يدوي من المنصة وتأكد بنفسك.")
            before = sum(float(p.get("profit", 0)) for p in pos)
            done, fail = 0, 0
            for p in pos:
                if await self._call(self.b.close, p["id"]):
                    done += 1
                else:
                    fail += 1
            self.note(f"طوارئ: ألغيت {killed} أمر وسكّرت {done} صفقة")
            out = ["🚨 *طوارئ — سكّرت كل شي.*",
                   f"• ألغيت `{killed}` أمر معلّق" + (f" (فشل `{kfail}`)" if kfail else ""),
                   f"• سكّرت `{done}` صفقة بـ`{_fmt(before)}$`"]
            if fail:
                out.append(f"• ⚠️ *فشل `{fail}` صفقة — افتح المنصة وسكّرها يدوي*")
            out.append("• البوت موقوف. `/on` يرجّعه.")
            return "\n".join(out)

    # --- broker helpers (MT5 blocks, so it never runs on the event loop) ---------
    async def _call(self, fn, *a):
        try:
            return await asyncio.get_running_loop().run_in_executor(None, fn, *a)
        except Exception as e:
            self.errors += 1
            self.last_error = str(e)
            log.warning(f"فشل نداء الوسيط: {e}")
            return None

    async def _positions(self):
        return await self._call(self.b.get_positions)

    async def _clear_pendings(self):
        orders = await self._call(self.b.get_orders)
        if not orders:
            return 0, 0
        ok, bad = 0, 0
        for o in orders:
            if await self._call(self.b.cancel, o["id"]):
                ok += 1
            else:
                bad += 1
        return ok, bad

    # --- the loop -----------------------------------------------------------------
    async def loop(self):
        last_beat = time.time()
        while True:
            try:
                await self._once()
            except Exception as e:
                self.errors += 1
                self.last_error = f"{type(e).__name__}: {e}"
                self.note(f"خطأ بالدورة: {self.last_error}")
                log.exception("خطأ بالدورة")
                # A loop that dies silently is worse than one that reports and
                # keeps going; the switch still works either way.
                await self.tell(f"⚠️ صار خطأ بالدورة:\n`{self.last_error}`\n"
                                "البوت مستمر. ابعثلي النص هذا وأصلّحه.")
            if BEAT_MINS and time.time() - last_beat >= BEAT_MINS * 60:
                last_beat = time.time()
                await self.tell(await self.status())
            await asyncio.sleep(POLL_SECS)

    async def _once(self):
        async with self.lock:
            self.ticks += 1
            acct = await self._call(self.b.account)
            if acct and self.start_equity is None:
                self.start_equity = acct["equity"]

            # The money brake, checked whether running or stopped: a basket still
            # being looked after can bleed just as well as a new one.
            if acct and self.start_equity is not None:
                down = self.start_equity - acct["equity"]
                if down >= MAX_DAY_LOSS and self.mode == ON:
                    self.mode = OFF
                    self.halt_reason = f"الخسارة وصلت {_fmt(down)}$"
                    await self._clear_pendings()
                    self.note(f"قاطع: الخسارة {_fmt(down)}$ >= {_fmt(MAX_DAY_LOSS)}$")
                    await self.tell(
                        f"🛑 *وقفت نفسي.*\nالخسارة وصلت `{_fmt(down)}$` "
                        f"والحد `{_fmt(MAX_DAY_LOSS)}$`.\n"
                        f"ألغيت الأوامر المعلقة. الصفقات المفتوحة عليها وقف.\n"
                        f"`/status` للتفاصيل · `/panic` يسكّر كل شي · `/on` يرجّعني")
                    return

            px = await self._call(self.b.get_price)
            if not px:
                self.consec_fail += 1
                if self.consec_fail >= 5 and not self.told_blind:
                    self.told_blind = True
                    self.note(f"ما أكدر أقرا السعر — {self.consec_fail} محاولة")
                    await self.tell(
                        f"⚠️ *ما أكدر أقرا السعر* — `{self.consec_fail}` محاولة ورا بعض.\n"
                        + (f"آخر خطأ: `{str(self.last_error)[:90]}`\n" if self.last_error else "")
                        + "يمكن السوق مغلق أو المنصة انقطعت.\n"
                          "ما أحط ولا أمر بهالحالة. الصفقات المفتوحة عليها وقف عند الوسيط.")
                return
            if self.consec_fail:
                was = self.consec_fail
                self.consec_fail = 0
                if self.told_blind:
                    self.told_blind = False
                    self.note(f"رجع السعر بعد {was} محاولة فاشلة")
                    await self.tell(f"✅ رجع الاتصال بعد `{was}` محاولة فاشلة.")
            mid = (px["bid"] + px["ask"]) / 2
            positions = await self._positions()
            orders = await self._call(self.b.get_orders)
            if positions is None or orders is None:
                return                        # never act on a book we cannot read

            before = {s: len(basket.summarise(positions, s)["ids"]) for s in ("buy", "sell")}
            await asyncio.get_running_loop().run_in_executor(
                None, self.engine.manage, positions)
            # Report a basket that closed, because that is the moment he cares about.
            after = await self._positions()
            if after is not None:
                for side in ("buy", "sell"):
                    now = len(basket.summarise(after, side)["ids"])
                    if before[side] and now == 0:
                        await self.tell(f"✅ سكّرت سلة *{side}* — `{before[side]}` صفقة")

            if self.mode == ON:
                pos2 = after if after is not None else positions
                await asyncio.get_running_loop().run_in_executor(
                    None, self.engine.rearm, mid, pos2, orders)

    # --- what he sees -------------------------------------------------------------
    async def status(self):
        acct = await self._call(self.b.account)
        positions = await self._positions()
        orders = await self._call(self.b.get_orders)
        px = await self._call(self.b.get_price)

        head = "🟢 *شغّال*" if self.mode == ON else "🔴 *موقوف*"
        if self.mode == OFF and self.halt_reason:
            head += f" — {self.halt_reason}"
        out = [head]

        if acct:
            kind = "تجريبي" if acct.get("demo") else "🔴 حقيقي"
            out.append(f"• الحساب: {kind} · رصيد `{_fmt(acct['balance'])}$` · "
                       f"رأس مال `{_fmt(acct['equity'])}$`")
            if self.start_equity is not None:
                d = acct["equity"] - self.start_equity
                out.append(f"• من وقت التشغيل: `{d:+,.2f}$` "
                           f"(الحد `{_fmt(MAX_DAY_LOSS)}$`)")
            # get_positions already returns only this bot's own trades, so this
            # separates what the bot is responsible for from whatever else the
            # owner has open on the same account.
            if positions:
                own = sum(p["profit"] for p in positions)
                out.append(f"• منها صفقاتي أنا: `{own:+,.2f}$`")
            elif positions is not None:
                out.append("• صفقاتي أنا: لا شي مفتوح")
        else:
            out.append("• ⚠️ ما كدرت أقرا الحساب")

        if px:
            out.append(f"• {self.cfg.symbol} `{_fmt(px['bid'])}` / `{_fmt(px['ask'])}`")

        if positions is None:
            out.append("• ⚠️ ما كدرت أقرا الصفقات")
        elif not positions:
            out.append("• ماكو صفقات مفتوحة")
        else:
            for side in ("buy", "sell"):
                s = basket.summarise(positions, side)
                if not s["count"]:
                    continue
                st = self.engine.state[side]
                lock = "🔒" if st["armed"] else "  "
                out.append(f"{lock} سلة *{side}*: `{s['count']}` صفقة · "
                           f"`{s['lots']}` لوت · `{s['profit']:+,.2f}$`"
                           + (f" · أعلى `{_fmt(st['peak'])}$`" if st["armed"] else ""))
        out.append(f"• أوامر معلّقة: `{len(orders) if orders is not None else '?'}`")
        up = int(time.time() - self.started)
        out.append(f"• شغّال من `{up // 3600}س {up % 3600 // 60}د` · "
                   f"دورات `{self.ticks}` · أخطاء `{self.errors}`")
        if self.consec_fail:
            out.append(f"• ⚠️ ما أكدر أقرا السعر — `{self.consec_fail}` محاولة ورا بعض")
        if self.last_error:
            out.append(f"• آخر خطأ: `{self.last_error[:90]}`")
        return "\n".join(out)

    def settings(self):
        c = self.cfg
        return "\n".join([
            "*الإعدادات*",
            f"• الأداة `{c.symbol}` · لوت `{c.lot}` · درجات `{c.levels}` كل جهة",
            f"• خطوة `{c.step}$` · أول درجة `{c.first_gap}$`",
            f"• وقف الصفقة `{c.stop_dollars}$` · وقف السلة `{c.max_loss}$`",
            f"• يحجز فوق `{c.secure_at}$` · يرتد عند `{c.give_back}$`",
            f"• سقف الصفقات `{c.max_positions}` · حد الخسارة `{MAX_DAY_LOSS}$`",
            "",
            "غيّرها: `/set lot 0.02` · `/set give_back 0.3`",
        ])

    SETTABLE = ("lot", "levels", "step", "first_gap", "stop_dollars",
                "secure_at", "give_back", "keep_min", "max_positions", "max_loss")

    def set_value(self, key, raw):
        key = (key or "").strip().lower()
        if key not in self.SETTABLE:
            return f"ما أعرف `{key}`. المسموح: " + " · ".join(f"`{k}`" for k in self.SETTABLE)
        try:
            val = float(raw)
        except (TypeError, ValueError):
            return f"`{raw}` مو رقم."
        if val <= 0 and key not in ("keep_min", "first_gap"):
            return f"`{key}` لازم يكون أكبر من صفر."
        old = getattr(self.cfg, key)
        setattr(self.cfg, key, int(val) if key in ("levels", "max_positions") else val)
        self.note(f"غيّر {key}: {old} -> {getattr(self.cfg, key)}")
        return f"✅ `{key}`: `{old}` ← `{getattr(self.cfg, key)}`"
