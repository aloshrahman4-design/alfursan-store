"""Check everything the bot needs, before the bot needs it. Places nothing.

    python check.py
    python check.py --symbol XAUUSD+

Goes through it in order - Python, the MetaTrader5 package, the terminal, the
account, the instrument, the arithmetic that comes out of it, and Telegram - and
says plainly what is ready and what is missing, with the fix for each. It only
ever reads: there is no code path in this file that opens, closes, or modifies
anything.
"""
import argparse
import json
import os
import sys
import urllib.request

OK, BAD, WARN = "✅", "❌", "⚠️ "
problems = []
notes = []


def head(t):
    print(f"\n{'─' * 58}\n{t}\n{'─' * 58}")


def ok(t):
    print(f"  {OK} {t}")


def bad(t, fix):
    print(f"  {BAD} {t}")
    print(f"      → {fix}")
    problems.append((t, fix))


def warn(t, fix=""):
    print(f"  {WARN}{t}")
    if fix:
        print(f"      → {fix}")
    notes.append(t)


# The versions MetaTrader5 publishes wheels for. Outside this range pip cannot
# install it at all, and the failure it prints is about missing C build tools,
# which tells the reader nothing about the actual cause.
MT5_MIN, MT5_MAX = (3, 9), (3, 14)


def check_python():
    head("١ · بايثون")
    v = sys.version_info
    if v[:2] < MT5_MIN:
        bad(f"نسختك {v.major}.{v.minor} — قديمة على حزمة MT5",
            "نصّب 3.14 بالأمر:  py install 3.14")
        return False
    if v[:2] > MT5_MAX:
        bad(f"نسختك {v.major}.{v.minor} — جديدة زيادة على حزمة MT5",
            f"الحزمة عندها نسخ لـ {MT5_MIN[0]}.{MT5_MIN[1]}–{MT5_MAX[0]}.{MT5_MAX[1]} بس · "
            f"نصّب 3.14 بالأمر:  py install 3.14  وشغّل START.bat من جديد")
        return False
    ok(f"بايثون {v.major}.{v.minor}.{v.micro} — مدعومة من حزمة MT5")
    if os.name != "nt":
        warn(f"هذا مو ويندوز ({os.name}) — حزمة MetaTrader5 تشتغل على ويندوز بس",
             "شغّل الفحص على حاسوب الويندوز اللي عليه المنصة")
    return True


def check_package():
    head("٢ · حزمة MetaTrader5")
    try:
        import MetaTrader5 as mt5
    except ImportError:
        bad("الحزمة مو منصّبة", "شغّل:  pip install MetaTrader5")
        return None
    ok(f"منصّبة · نسخة {getattr(mt5, '__version__', '?')}")
    return mt5


def check_terminal(mt5):
    head("٣ · منصة MT5")
    if not mt5.initialize():
        code, msg = mt5.last_error()
        # "not found" means the package could not reach a terminal, and that has
        # two causes, not one: MT5 is shut, or MT5 is not installed. I first
        # wrote this as "not installed", which was right the day the owner had
        # none and wrong the next morning when he had simply closed it - same
        # error, same words, a fix that sent him to download what he already
        # had. The package connects to a RUNNING terminal; it does not reliably
        # start a closed one. So lead with the far commoner cause and keep the
        # other as the fallback.
        if "not found" in str(msg).lower():
            bad(f"ما لگيت منصة MT5 شغّالة ({code}: {msg})",
                "١) افتح منصة MT5 على هذا الجهاز، سجّل دخول، وخلّيها مفتوحة — "
                "الحزمة تتصل بمنصة شغّالة، ما تشغّلها هي · "
                "٢) إذا المنصة أصلاً مو منصّبة على الويندوز، نزّلها من موقع "
                "وسيطك (Vantage) — منصة الموبايل ما تنفع")
        else:
            bad(f"ما كدرت أتصل بالمنصة ({code}: {msg})",
                "افتح منصة MT5، سجّل دخول، وخلّيها مفتوحة · "
                "وتأكد Tools → Options → Expert Advisors → Allow algorithmic trading")
        return False
    t = mt5.terminal_info()
    if t:
        ok(f"متصل · {t.name} build {t.build}")
        if not t.trade_allowed:
            bad("التداول الآلي مقفل بالمنصة",
                "Tools → Options → Expert Advisors → علّم Allow algorithmic trading")
        else:
            ok("التداول الآلي مسموح")
        if not t.connected:
            bad("المنصة مو متصلة بالخادم", "تأكد من الإنترنت وتسجيل الدخول")
        else:
            ok("متصلة بخادم الوسيط")
    return True


def check_account(mt5):
    head("٤ · الحساب")
    a = mt5.account_info()
    if a is None:
        bad("ما كدرت أقرا الحساب", "سجّل دخول بالمنصة")
        return None
    kinds = {0: "تجريبي (DEMO)", 1: "مسابقة (CONTEST)", 2: "🔴 حقيقي (REAL)"}
    kind = kinds.get(int(a.trade_mode), f"غير معروف ({a.trade_mode})")
    ok(f"رقم {a.login} · {a.server}")
    ok(f"الوسيط: {a.company}")
    print(f"  {'🔴' if int(a.trade_mode) == 2 else OK} النوع: {kind}")
    ok(f"الرصيد {a.balance:,.2f} {a.currency} · رأس المال {a.equity:,.2f}")
    if a.margin_free is not None:
        ok(f"الهامش المتاح {a.margin_free:,.2f}")
    # The whole design is a two-sided ladder: buys above price and sells below,
    # held at the same time on one symbol. Netting cannot hold both - the broker
    # merges them into one net position, so a sell rung filling against an open
    # buy silently closes it instead of opening anything. Nothing errors; the
    # basket just never forms, and the arithmetic in basket.py describes a book
    # that does not exist. Hedging is a property of the account, not a setting,
    # so the only honest answer is to refuse before a single order is sent.
    modes = {0: "Netting", 1: "Exchange", 2: "Hedging"}
    mm = getattr(a, "margin_mode", None)
    if mm is None:
        warn("ما كدرت أقرا نوع الحساب (Hedge لو Netting)",
             "شوف عنوان نافذة MT5 — لازم يكتب Hedge")
    elif int(mm) == 2:
        ok("الحساب Hedge — يقدر يمسك شراء وبيع سوا ✓")
    else:
        bad(f"الحساب {modes.get(int(mm), mm)} مو Hedge",
            "البوت يحط شراء وبيع على نفس الرمز بنفس الوقت · "
            "بحساب Netting الوسيط يدمجهم، فصفقة البيع تسكّر الشراء بدل ما تفتح · "
            "ما تطلع رسالة خطأ، بس السلة ما تتكوّن أبداً · "
            "افتح حساب Hedge من بوابة Vantage، أو لا تشغّل هذا البوت على هذا الحساب")
    if not a.trade_allowed:
        bad("الحساب ما يسمح بالتداول", "كلّم وسيطك — الحساب قد يكون للقراءة فقط")
    if a.balance < 50:
        warn(f"الرصيد {a.balance:,.2f} صغير — خلي اللوت 0.01 والوقف 5$")
    return a


def check_symbol(mt5, wanted):
    head(f"٥ · الأداة ({wanted})")
    i = mt5.symbol_info(wanted)
    if i is None:
        rows = mt5.symbols_get() or []
        stem = "".join(c for c in wanted.upper() if c.isalnum())[:3]
        near = sorted({s.name for s in rows
                       if stem in s.name.upper() or "GOLD" in s.name.upper()
                       or "XAU" in s.name.upper()})[:12]
        bad(f"ماكو أداة بهذا الاسم (الوسيط عنده {len(rows)} أداة)",
            ("جرّب واحدة من: " + " · ".join(near)) if near
            else "افتح Market Watch وشوف الاسم")
        return None
    if not mt5.symbol_select(wanted, True):
        bad("ما كدرت أضيفها لـMarket Watch", "افتحها يدوي بالمنصة")
        return None
    ok(f"موجودة: {i.name}")
    ok(f"حجم العقد {i.trade_contract_size:g} · خانات {i.digits}")
    ok(f"اللوت: أقل {i.volume_min:g} · خطوة {i.volume_step:g} · أكثر {i.volume_max:g}")
    tick = 10 ** -i.digits
    ok(f"أقل مسافة وقف يقبلها الوسيط: {i.trade_stops_level} نقطة = "
       f"{i.trade_stops_level * tick:.{i.digits}f}")
    t = mt5.symbol_info_tick(wanted)
    if t is None or t.bid <= 0:
        warn("ماكو سعر الحين — السوق مغلق على الأغلب",
             "الذهب يفتح الاثنين ويسكّر الجمعة")
    else:
        ok(f"السعر {t.bid} / {t.ask} · الفرق {(t.ask - t.bid):.{i.digits}f} "
           f"({i.spread} نقطة)")
    return i


def check_maths(info, mt5, lot, stop_dollars):
    """What the owner's chosen settings actually come to, in his currency."""
    head("٦ · الحساب بالأرقام")
    if info is None:
        warn("ما أكدر أحسب بدون الأداة")
        return
    contract = float(info.trade_contract_size)
    if lot < info.volume_min:
        bad(f"لوت {lot} أقل من حد الوسيط {info.volume_min:g}",
            f"استعمل --lot {info.volume_min:g}")
        lot = info.volume_min
    dist = stop_dollars / (lot * contract)
    tick = 10 ** -int(info.digits)
    min_dist = float(info.trade_stops_level) * tick
    ok(f"لوت {lot:g} · وقف {stop_dollars:g}$ → مسافة "
       f"{dist:.{info.digits}f} من السعر")
    # When the ask is tighter than the broker will take, the bot widens the stop
    # to the broker's floor rather than refusing. So the loss that actually
    # applies is the floor's, and reporting the figure he typed would be a lie in
    # the one case where he most needs the truth.
    effective = dist
    if dist < min_dist:
        effective = min_dist
        real = min_dist * lot * contract
        bad(f"هذي المسافة أقرب من حد الوسيط ({min_dist:.{info.digits}f})",
            f"الوقف راح ينوضع على حد الوسيط، يعني خسارتك الحقيقية "
            f"{real:.2f}$ مو {stop_dollars:.2f}$ — استعمل --stop {real:.2f} أو أكبر")
    else:
        ok(f"أوسع من حد الوسيط ({min_dist:.{info.digits}f}) — مقبول")
    t = mt5.symbol_info_tick(info.name)
    if t and t.ask > 0:
        spread_cost = (t.ask - t.bid) * lot * contract
        ok(f"كلفة الفرق لكل صفقة: {spread_cost:.2f}$")
        if spread_cost > stop_dollars * 0.25:
            warn(f"الفرق ياكل {spread_cost / stop_dollars * 100:.0f}% من الوقف",
                 "كبّر الوقف أو انتظر وقت فرق أقل")
    a = mt5.account_info()
    if a and a.balance:
        need = effective * lot * contract
        line = (f"أقصى خسارة للصفقة الوحدة ≈ {need:.2f}$ "
                f"({need / a.balance * 100:.1f}% من الرصيد)")
        (warn if effective > dist else ok)(line)


# The one file that is MEANT to hold the token: setup.py writes it there so a
# desktop user does not have to set an environment variable on every run. It is
# not a leak - but it is only safe while git is told to ignore it, so that is
# what gets checked instead of the file's mere existence.
LOCAL_STORE = "settings.txt"


def gitignored(name, directory):
    """Whether .gitignore in this directory really covers `name`."""
    path = os.path.join(directory, ".gitignore")
    try:
        with open(path, encoding="utf-8", errors="ignore") as f:
            lines = [ln.strip() for ln in f]
    except OSError:
        return False
    return name in lines


def scan_for_token(token, directory):
    """Files in `directory` that contain the token verbatim.

    This is for catching a token pasted into bot.py, live.py or a README - the
    way it really gets committed by accident. Two things are skipped. Test files
    carry made-up tokens as fixtures, and flagging those trains the reader to
    ignore the warning, which is worse than not having it. And settings.txt is
    where the token is supposed to live; that one is checked differently, by
    `gitignored`, because what matters there is not that it holds the token but
    whether git would carry it away.
    """
    if not token:
        return []
    hits = []
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return []
    for fn in names:
        if fn.startswith("test_") or fn == LOCAL_STORE:
            continue
        if not fn.endswith((".py", ".md", ".txt", ".json", ".bat", ".sh",
                            ".cfg", ".ini")):
            continue
        try:
            with open(os.path.join(directory, fn), encoding="utf-8",
                      errors="ignore") as f:
                if token in f.read():
                    hits.append(fn)
        except OSError:
            pass
    return hits


def probe_telegram(host="api.telegram.org", port=443, timeout=8):
    """Find out WHERE the Bot API connection dies, not just that it died.

    "timed out" is not a diagnosis. DNS that will not resolve, a TCP connect
    that hangs, and a TLS handshake someone else answers each need a different
    fix, and the owner is going to act on whatever this says. So each stage is
    tried in order and reported on its own.
    """
    import socket
    import ssl
    stages = []

    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
        addrs = sorted({i[4][0] for i in infos})
        stages.append(("dns", True, "، ".join(addrs[:3])))
    except Exception as e:
        stages.append(("dns", False, f"{type(e).__name__}: {e}"))
        return stages

    sock = None
    try:
        sock = socket.create_connection((addrs[0], port), timeout=timeout)
        stages.append(("tcp", True, f"{addrs[0]}:{port}"))
    except Exception as e:
        stages.append(("tcp", False, f"{type(e).__name__}: {e}"))
        return stages

    try:
        ctx = ssl.create_default_context()
        with ctx.wrap_socket(sock, server_hostname=host) as tls:
            cert = tls.getpeercert() or {}
            names = [v for k, v in cert.get("subject", [(("", ""),)])[-1]] or ["?"]
            issuer = "?"
            for part in cert.get("issuer", ()):
                for k, v in part:
                    if k == "organizationName":
                        issuer = v
            stages.append(("tls", True, f"الشهادة لـ{names[0]} · من {issuer}"))
        sock = None
    except Exception as e:
        stages.append(("tls", False, f"{type(e).__name__}: {e}"))
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
    return stages


def say_probe(stages):
    """Turn the probe into the one instruction that fits what actually failed."""
    got = {name: (good, detail) for name, good, detail in stages}
    for name, label in (("dns", "العنوان ينحلّ"), ("tcp", "الاتصال يفتح"),
                        ("tls", "التشفير يكتمل")):
        if name not in got:
            continue
        good, detail = got[name]
        if good:
            ok(f"{label} — {detail}")
        else:
            print(f"  {BAD} {label}: لا — {detail}")
    if "dns" in got and not got["dns"][0]:
        return ("اسم api.telegram.org ما ينحلّ على هذا الجهاز · "
                "يعني إما ماكو إنترنت أصلاً، أو مزوّد الإنترنت حاجب الاسم · "
                "جرّب VPN على اللابتوب")
    if "tcp" in got and not got["tcp"][0]:
        return ("العنوان ينحلّ بس الاتصال ما يفتح — هذا حجب بالشبكة، مو مشكلة بالبوت · "
                "الحل: VPN على اللابتوب، أو بروكسي للبوت بس:  "
                "set SIMPLE_TG_PROXY=socks5://127.0.0.1:1080")
    if "tls" in got and not got["tls"][0]:
        return ("الاتصال يفتح بس التشفير ينكسر — في شي بالنص يفحص الاتصال · "
                "جرّب VPN، أو شبكة ثانية مثل هوت سبوت الموبايل")
    return ("الشبكة توصل لتليجرام — فالمشكلة بالتوكن أو بالحزمة، مو بالحجب")


def check_telegram(directory=None):
    head("٧ · تليجرام")
    tok = os.environ.get("SIMPLE_TG_TOKEN", "").strip()
    chat = os.environ.get("SIMPLE_TG_CHAT", "").strip()
    if not tok:
        bad("ماكو SIMPLE_TG_TOKEN",
            "سوّ بوت جديد بـ@BotFather وحط التوكن:  set SIMPLE_TG_TOKEN=<التوكن>")
        return
    if ":" not in tok or len(tok) < 20:
        bad("شكل التوكن غلط", "لازم يكون مثل 1234567890:AAE...")
        return
    # Test the path the bot will actually use, proxy included: a preflight that
    # passes over a route the bot does not take is worse than no preflight.
    prox = os.environ.get("SIMPLE_TG_PROXY", "").strip()
    opener = urllib.request.urlopen
    if prox:
        ok(f"بروكسي تليجرام مضبوط: {prox}")
        if prox.startswith("socks"):
            warn("بروكسي socks ما أكدر أفحصه من هنا",
                 "البوت نفسه يدعمه · إذا فشل، جرّب بروكسي http بدله")
        else:
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({"http": prox, "https": prox})).open
    try:
        with opener(
                f"https://api.telegram.org/bot{tok}/getMe", timeout=12) as r:
            data = json.load(r)
        if data.get("ok"):
            ok(f"التوكن شغّال · البوت @{data['result'].get('username')}")
        else:
            bad(f"تليجرام رفض التوكن: {data.get('description')}",
                "تأكد من التوكن عند @BotFather")
            return
    except Exception as e:
        bad(f"ما كدرت أوصل تليجرام: {e}", "")
        # He watches from his phone while the laptop trades, so this is not a
        # warning he can shrug off: without it he has no eyes on a live account.
        print("      أفحص وين بالضبط ينقطع...")
        remedy = say_probe(probe_telegram())
        bad("تليجرام ما يوصل من هذا الجهاز", remedy)
        return
    if not chat:
        warn("ماكو SIMPLE_TG_CHAT",
             "شغّل live.py بدونه، ابعث للبوت رسالة، يرد بالمعرّف")
    elif not chat.lstrip("-").isdigit():
        bad(f"SIMPLE_TG_CHAT = '{chat}' مو رقم", "لازم رقم مثل 123456789")
    else:
        ok(f"محادثتك {chat} — ما يرد على غيرها")
    here = directory or os.path.dirname(os.path.abspath(__file__))
    for fn in scan_for_token(tok, here):
        bad(f"🔴 التوكن مكتوب داخل {fn}",
            "امسحه منه فوراً وسوّ توكن جديد بـ@BotFather — "
            "القديم انكشف · التوكن بالبيئة أو بـsettings.txt بس")
    store = os.path.join(here, LOCAL_STORE)
    if os.path.exists(store):
        if gitignored(LOCAL_STORE, here):
            ok(f"{LOCAL_STORE} محفوظ محلياً وgit يتجاهله")
        else:
            bad(f"🔴 {LOCAL_STORE} فيه التوكن وgit ما يتجاهله",
                f"ضيف سطر  {LOCAL_STORE}  لملف .gitignore قبل أي رفع")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--symbol", default="XAUUSD")
    p.add_argument("--lot", type=float, default=0.01)
    p.add_argument("--stop", type=float, default=5.0)
    a = p.parse_args()

    print("فحص الجاهزية — ما يفتح ولا صفقة، قراءة بس")
    mt5 = info = None
    if check_python():
        mt5 = check_package()
    if mt5 and check_terminal(mt5):
        check_account(mt5)
        info = check_symbol(mt5, a.symbol)
        check_maths(info, mt5, a.lot, a.stop)
    check_telegram()

    head("الخلاصة")
    if not problems:
        print(f"  {OK} كل شي جاهز."
              + (f"\n  {WARN}في {len(notes)} ملاحظة فوق." if notes else ""))
        print(f"\n  شغّله:\n    python live.py --live --symbol "
              f"{info.name if info else a.symbol} --lot {a.lot:g} "
              f"--levels 1 --max-positions 2 --stop {a.stop:g}")
        print("\n  يتصل ويستنى. ما يفتح ولا صفقة حتى تبعثله /on")
    else:
        print(f"  {BAD} {len(problems)} مشكلة لازم تنحل:\n")
        for i, (what, fix) in enumerate(problems, 1):
            print(f"   {i}. {what}\n      → {fix}")
    if mt5:
        mt5.shutdown()
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
