"""Start the bot with the owner's switch in front of it.

    python live.py --dry      # the whole thing, with a pretend broker
    python live.py --live     # MetaTrader 5
    python live.py --live --console   # no Telegram: type the commands here

Needs two things in the environment, never in the file and never in the repo:

    SIMPLE_TG_TOKEN     the Telegram bot token from BotFather
    SIMPLE_TG_CHAT      the only chat id the bot will obey

Not sure of the chat id? Start it without SIMPLE_TG_CHAT, message the bot, and it
replies with the id and refuses to do anything else until you set it. An open
trading switch is not a switch.

It connects, reports the account, and then WAITS. It places nothing until /on.

With --console there is no Telegram at all: the same commands are typed into
this window. The owner's network times out on api.telegram.org while the phone
app works fine, which is normal where the Bot API is blocked but MTProto is not.
A switch that depends on a reachable third party is not a switch, so the console
is not a downgrade - it is the one control path that cannot be taken away.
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
`/on yes` — نفس الشي، بس يأكّد التشغيل على حساب *حقيقي*
`/off` — *وقفه.* يلغي كل أمر معلّق، ما يحط جديد.
         الصفقات المفتوحة تظل عليها وقف ويظل يديرها حتى تسكّر
`/panic` — *طوارئ.* يسكّر كل شي فوراً ويوقف
`/status` — الحساب والسلال والأوامر
`/settings` — الإعدادات الحالية
`/set <اسم> <رقم>` — غيّر إعداد وهو شغّال
`/log` — آخر 25 سطر مما سواه
`/help` — هذا

البوت يبدأ *موقوف* دائماً. ما يتحرك إلا لما تضغط `/on`.
وعلى حساب *حقيقي*، أول `/on` يوريك الحساب والرصيد وما يشغّل شي —
لازم `/on yes` حتى يبدي فعلاً."""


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


def make_broker(args):
    """The broker and the one-line description of where we are.

    Shared by both front ends so that the Telegram path and the console path
    cannot drift apart on which account they opened.
    """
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
    return cfg, broker, where


CONSOLE_HELP = """الأوامر — اكتبها هنا واضغط Enter (الشرطة / اختيارية):

  on        شغّله · يحط السلّم ويدير السلال
  on yes    نفس الشي، بس يأكّد التشغيل على حساب حقيقي
  off       وقفه · يلغي كل أمر معلّق، ما يحط جديد
            الصفقات المفتوحة تظل عليها وقف ويظل يديرها حتى تسكّر
  panic     طوارئ · يسكّر كل شي فوراً ويوقف
  status    الحساب والسلال والأوامر
  settings  الإعدادات الحالية
  set <اسم> <رقم>   غيّر إعداد وهو شغّال
  log       آخر 25 سطر مما سواه
  help      هذا
  quit      اطلع · ما يسكّر ولا صفقة، الوقف يبقى عند الوسيط

البوت يبدأ موقوف دائماً. ما يتحرك إلا لما تكتب on.
وعلى حساب حقيقي، أول on يوريك الحساب والرصيد وما يشغّل شي —
لازم تكتب  on yes  حتى يبدي فعلاً."""


QUIT_NOTE = ("  طلعت. الصفقات والأوامر باقية عند الوسيط مثل ما هي.\n"
             "  الوقف محطوط عند الوسيط، فهو شغّال حتى والبوت مطفي.")


async def dispatch(C, line):
    """One typed line -> (keep going?, what to print).

    Everything the keyboard can reach goes through here, and it never raises.
    That is the whole point: the only way to stop this bot in a hurry is to type
    at it, so a command that throws must not be able to take the reader down
    with it and leave a running bot with no switch. Returning the failure as
    text keeps the loop alive and tells him what happened.

    Separate from the I/O so it can be tested by calling it, rather than only by
    typing at a live process and hoping the interesting case comes up.
    """
    try:
        parts = line.strip().lstrip("/").split()
        if not parts:
            return True, None
        cmd, rest = parts[0].lower(), parts[1:]
        if cmd in ("quit", "exit", "q"):
            return False, QUIT_NOTE
        if cmd == "on":
            # `on yes` is the confirmation a real account demands. Anything else
            # after `on` is ignored rather than guessed at.
            out = await C.turn_on(confirm=bool(rest) and rest[0].lower()
                                  in ("yes", "y", "نعم", "اي", "ايه"))
        elif cmd in ("off", "panic", "status"):
            out = await {"off": C.turn_off, "panic": C.panic,
                         "status": C.status}[cmd]()
        elif cmd == "settings":
            out = C.settings()
        elif cmd == "set":
            out = (C.set_value(rest[0], rest[1]) if len(rest) == 2
                   else "الصيغة: set <اسم> <رقم> — مثال  set lot 0.02")
        elif cmd == "log":
            out = "\n".join(list(C.lines)[-25:]) or "ما سويت شي بعد."
        elif cmd in ("help", "h", "?"):
            out = CONSOLE_HELP
        else:
            out = f"ما أعرف «{cmd}». اكتب help."
    except Exception as e:
        log.exception("أمر فشل")
        return True, f"  ⚠️  الأمر فشل: {type(e).__name__}: {e}\n  البوت لا زال شغّال."
    if not out:
        return True, None
    # Markdown is for Telegram; a console just shows the asterisks.
    return True, str(out).replace("*", "").replace("`", "")


async def run_console(args):
    """The same switch, driven from this window instead of Telegram.

    Control holds every rule about what may happen; this only turns typed lines
    into calls on it. Keeping one Control behind both front ends is the point -
    a second copy of "is it allowed to trade yet" is a second copy that can be
    wrong.
    """
    cfg, broker, where = make_broker(args)
    C = ctl.Control(broker, cfg, owner_chat=0)   # 0: there is an owner, and it is
    #                                              whoever is at this keyboard.

    loop = asyncio.get_running_loop()

    async def send(text):
        # Strip the Markdown that Telegram wants and a console does not.
        print("\n" + text.replace("*", "").replace("`", ""), flush=True)
    C.notify = send

    acct = await C._call(broker.account)
    print()
    print("=" * 58)
    print(f"  وصلت. {where}".replace("*", ""))
    if acct:
        print(f"  رصيد {acct['balance']:,.2f}$ · رأس مال {acct['equity']:,.2f}$")
    print(f"  {cfg.symbol} · لوت {cfg.lot} · {cfg.levels} درجات كل جهة")
    print(f"  وقف الصفقة {cfg.stop_dollars}$ · حد الخسارة {ctl.MAX_DAY_LOSS}$")
    print()
    print("  🔴 موقوف. ما حطيت ولا أمر.")
    print("  اكتب  on  للتشغيل  ·  help  للأوامر  ·  panic  للطوارئ")
    print("=" * 58, flush=True)

    async def reader():
        # readline() blocks, so it runs off the loop. Without this the bot's own
        # cycle would stall every time it waited for a keystroke.
        while True:
            try:
                line = await loop.run_in_executor(None, sys.stdin.readline)
            except (EOFError, OSError):
                return
            if line == "":                       # stdin closed
                return
            keep, out = await dispatch(C, line)
            if out:
                print("\n" + out, flush=True)
            if not keep:
                return

    engine = asyncio.create_task(C.loop())
    keys = asyncio.create_task(reader())
    done, pending = await asyncio.wait({engine, keys},
                                       return_when=asyncio.FIRST_COMPLETED)
    for t in pending:
        t.cancel()
    for t in done:                               # surface a crash, never swallow it
        if not t.cancelled() and t.exception():
            raise t.exception()
    return 0


def tg_proxy():
    """The proxy the Bot API should go through, if the network needs one."""
    return os.environ.get("SIMPLE_TG_PROXY", "").strip() or None


def build_app(builder):
    """Route Telegram through a proxy when one is configured.

    api.telegram.org is blocked on plenty of networks while the Telegram app
    itself works, because the app speaks MTProto over many addresses and the
    Bot API is plain HTTPS to one name. The owner watches a live account from
    his phone, so this is the difference between having eyes on it and not.
    Both calls matter: polling for commands and sending alerts use separate
    connections, and proxying only one leaves the other blocked.
    """
    p = tg_proxy()
    if p:
        log.info("تليجرام عبر بروكسي: %s", p)
        builder = builder.proxy(p).get_updates_proxy(p)
    return builder


async def run(args):
    token = os.environ.get("SIMPLE_TG_TOKEN", "").strip()
    if not token:
        raise SystemExit(
            "ماكو SIMPLE_TG_TOKEN.\n"
            "  Windows:  set SIMPLE_TG_TOKEN=<التوكن>\n"
            "  Linux:    export SIMPLE_TG_TOKEN=<التوكن>\n"
            "لا تحطه داخل أي ملف.\n"
            "أو بدون تليجرام أصلاً:  python live.py --live --console")
    owner = os.environ.get("SIMPLE_TG_CHAT", "").strip()
    owner = int(owner) if owner.lstrip("-").isdigit() else None

    from telegram.constants import ParseMode
    from telegram.ext import Application, CommandHandler, MessageHandler, filters

    cfg, broker, where = make_broker(args)
    C = ctl.Control(broker, cfg, owner_chat=owner)
    app = build_app(Application.builder().token(token)).build()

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
        # Control holds the real-account gate; the front end only carries the
        # word through, so Telegram and the console cannot disagree about it.
        return await C.turn_on(
            confirm=bool(x.args) and x.args[0].lower()
            in ("yes", "y", "نعم", "اي", "ايه"))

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
    p.add_argument("--console", action="store_true",
                   help="بدون تليجرام — اكتب الأوامر بهذي النافذة")
    args = p.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s",
                        datefmt="%H:%M:%S")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        asyncio.run(run_console(args) if args.console else run(args))
    except KeyboardInterrupt:
        print("\nوقفت. الصفقات والأوامر باقية عند الوسيط مثل ما هي.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
