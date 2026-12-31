"""Start the bot with the owner's switch in front of it.

    python live.py --dry      # the whole thing, with a pretend broker
    python live.py --live     # MetaTrader 5

Needs two things in the environment, never in the file and never in the repo:

    SIMPLE_TG_TOKEN     the Telegram bot token from BotFather
    SIMPLE_TG_CHAT      the only chat id the bot will obey

Not sure of the chat id? Start it without SIMPLE_TG_CHAT, message the bot, and it
replies with the id and refuses to do anything else until you set it. An open
trading switch is not a switch.

It connects, reports the account, and then WAITS. It places nothing until /on.
"""
import argparse
import asyncio
import logging
import os
import sys

import basket
import bot as runner
import control as ctl

log = logging.getLogger("live")

HELP = """*البوت المبسّط*

`/on` — شغّله. يحط السلّم ويدير السلال
`/off` — *وقفه.* يلغي كل أمر معلّق، ما يحط جديد.
         الصفقات المفتوحة تظل عليها وقف ويظل يديرها حتى تسكّر
`/panic` — *طوارئ.* يسكّر كل شي فوراً ويوقف
`/status` — الحساب والسلال والأوامر
`/settings` — الإعدادات الحالية
`/set <اسم> <رقم>` — غيّر إعداد وهو شغّال
`/log` — آخر 25 سطر مما سواه
`/help` — هذا

البوت يبدأ *موقوف* دائماً. ما يتحرك إلا لما تضغط `/on`."""


def build_cfg(args):
    c = basket.Config(
        symbol=args.symbol,
        lot=args.lot,
        levels=args.levels,
        step=args.step,
        first_gap=args.first_gap,
        stop_dollars=args.stop,
        secure_at=args.secure_at,
        give_back=args.give_back,
        keep_min=0.0,
        max_positions=args.max_positions,
        max_loss=args.basket_loss,
    )
    return c


async def run(args):
    token = os.environ.get("SIMPLE_TG_TOKEN", "").strip()
    if not token:
        raise SystemExit(
            "ماكو SIMPLE_TG_TOKEN.\n"
            "  Windows:  set SIMPLE_TG_TOKEN=<التوكن>\n"
            "  Linux:    export SIMPLE_TG_TOKEN=<التوكن>\n"
            "لا تحطه داخل أي ملف.")
    owner = os.environ.get("SIMPLE_TG_CHAT", "").strip()
    owner = int(owner) if owner.lstrip("-").isdigit() else None

    from telegram.constants import ParseMode
    from telegram.ext import Application, CommandHandler, MessageHandler, filters

    cfg = build_cfg(args)
    if args.dry:
        broker = runner.DryBroker(cfg, start=args.dry_start, drift=args.drift, seed=args.seed)
        where = "🧪 وسيط وهمي — ماكو فلوس"
    elif args.cloud:
        import broker_meta
        broker = broker_meta.MetaBroker(cfg)      # reads the real contract/digits
        acct = broker.account()
        if acct is None:
            raise SystemExit("ما كدرت أقرا الحساب من MetaApi.")
        where = ("تجريبي" if acct["demo"] else "🔴 *حساب حقيقي*") + " · عبر MetaApi"
        log.info(f"MetaApi: {acct.get('broker')} · {acct.get('server')} · "
                 f"رصيد {acct['balance']}")
    else:
        broker = runner.MT5Broker(cfg)          # reads the real contract size/digits
        acct = broker.account()
        if acct is None:
            raise SystemExit("ما كدرت أقرا الحساب من MT5.")
        where = ("تجريبي" if acct["demo"] else "🔴 *حساب حقيقي*")
        log.info(f"متصل: {where} · رصيد {acct['balance']} · {cfg.symbol} "
                 f"عقد {cfg.contract} خانات {cfg.digits}")

    C = ctl.Control(broker, cfg, owner_chat=owner)
    app = Application.builder().token(token).build()

    async def send(text):
        if C.owner:
            await app.bot.send_message(C.owner, text, parse_mode=ParseMode.MARKDOWN)
    C.notify = send

    def mine(update):
        """Only the owner. Everyone else gets the id and nothing else."""
        chat = update.effective_chat.id if update.effective_chat else None
        if C.owner is None:
            return False, (f"معرّف هذه المحادثة: `{chat}`\n"
                           "حطه بـ`SIMPLE_TG_CHAT` وشغّلني من جديد.")
        if chat != C.owner:
            log.warning(f"رفضت أمر من محادثة غير المالك: {chat}")
            return False, "ما أرد إلا على مالكي."
        return True, None

    def guard(fn):
        async def wrapped(update, context):
            ok, msg = mine(update)
            if not ok:
                await update.message.reply_text(msg, parse_mode=ParseMode.MARKDOWN)
                return
            out = await fn(update, context)
            if out:
                await update.message.reply_text(out, parse_mode=ParseMode.MARKDOWN)
        return wrapped

    @guard
    async def c_on(u, x):
        if not args.dry:
            a = await C._call(broker.account)
            if a and not a.get("demo"):
                log.warning("شغّال على حساب حقيقي بأمر المالك")
        return await C.turn_on()

    @guard
    async def c_off(u, x):
        return await C.turn_off()

    @guard
    async def c_panic(u, x):
        return await C.panic()

    @guard
    async def c_status(u, x):
        return await C.status()

    @guard
    async def c_settings(u, x):
        return C.settings()

    @guard
    async def c_set(u, x):
        if len(x.args) != 2:
            return "الصيغة: `/set <اسم> <رقم>` — مثال `/set lot 0.02`"
        return C.set_value(x.args[0], x.args[1])

    @guard
    async def c_log(u, x):
        if not C.lines:
            return "ما سويت شي بعد."
        return "```\n" + "\n".join(list(C.lines)[-25:]) + "\n```"

    @guard
    async def c_help(u, x):
        return HELP

    async def c_any(u, x):
        ok, msg = mine(u)
        if not ok:
            await u.message.reply_text(msg, parse_mode=ParseMode.MARKDOWN)

    for name, fn in (("on", c_on), ("off", c_off), ("panic", c_panic),
                     ("status", c_status), ("settings", c_settings),
                     ("set", c_set), ("log", c_log),
                     ("help", c_help), ("start", c_help)):
        app.add_handler(CommandHandler(name, fn))
    app.add_handler(MessageHandler(filters.ALL, c_any))

    await app.initialize()
    await app.start()
    await app.updater.start_polling(drop_pending_updates=True)

    if C.owner:
        acct = await C._call(broker.account)
        lines = [f"🤖 *وصلت.* {where}"]
        if acct:
            lines.append(f"• رصيد `{acct['balance']:,.2f}$` · "
                         f"رأس مال `{acct['equity']:,.2f}$`")
        lines += [f"• {cfg.symbol} · لوت `{cfg.lot}` · `{cfg.levels}` درجات كل جهة",
                  f"• وقف الصفقة `{cfg.stop_dollars}$` · "
                  f"حد الخسارة `{ctl.MAX_DAY_LOSS}$`",
                  "",
                  "🔴 *موقوف. ما حطيت ولا أمر.*",
                  "`/on` يشغّلني · `/help` للأوامر"]
        await send("\n".join(lines))

    task = asyncio.create_task(C.loop())
    log.info("شغّال. البوت موقوف حتى يجي /on")
    try:
        await task
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        await app.updater.stop()
        await app.stop()
        await app.shutdown()


def main():
    p = argparse.ArgumentParser()
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--dry", action="store_true",
                   help="وسيط وهمي — ماكو فلوس ولا اتصال")
    g.add_argument("--live", action="store_true",
                   help="منصة MT5 على هذا الجهاز (ويندوز)")
    g.add_argument("--cloud", action="store_true",
                   help="MetaApi — بدون أي منصة، يشتغل من أي سيرفر")
    p.add_argument("--symbol", default="XAUUSD")
    p.add_argument("--lot", type=float, default=0.01)
    p.add_argument("--levels", type=int, default=3)
    p.add_argument("--step", type=float, default=1.00)
    p.add_argument("--first-gap", dest="first_gap", type=float, default=0.50)
    p.add_argument("--stop", type=float, default=10.0, help="أقصى خسارة للصفقة")
    p.add_argument("--secure-at", dest="secure_at", type=float, default=0.30)
    p.add_argument("--give-back", dest="give_back", type=float, default=0.20)
    p.add_argument("--max-positions", dest="max_positions", type=int, default=12)
    p.add_argument("--basket-loss", dest="basket_loss", type=float, default=40.0)
    p.add_argument("--dry-start", dest="dry_start", type=float, default=4130.0)
    p.add_argument("--drift", type=float, default=-0.05)
    p.add_argument("--seed", type=int, default=None)
    args = p.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s",
                        datefmt="%H:%M:%S")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        print("\nوقفت. الصفقات والأوامر باقية عند الوسيط مثل ما هي.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
