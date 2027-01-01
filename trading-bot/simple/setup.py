"""One file that gets the bot from nothing to running, on Windows.

    START.bat          (or: python setup.py)

The owner has a Windows machine but finds the setup forbidding, which is a fair
reaction to "install Python, pip these, set two environment variables, find your
broker's name for gold, then run this". So this does all of it, in order, in
Arabic, and stops at the first thing that is actually wrong with a fix rather
than a traceback.

The batch file that calls this stays ASCII, because cmd.exe reads .bat in the
OEM codepage and Arabic in one comes out as mojibake. Python prints UTF-8
properly, so all the reading happens here.

Nothing here opens a trade. It ends by starting the bot, and the bot itself
starts switched off and waits for /on.
"""
import os
import subprocess
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CONF = os.path.join(HERE, "settings.txt")     # never committed; see .gitignore
NEEDED = [("MetaTrader5", "MetaTrader5"), ("telegram", "python-telegram-bot")]
# A SOCKS proxy needs this too. python-telegram-bot installs without it and
# raises only when it first tries to send, which on a live account is the worst
# possible moment to discover a missing package, so it is installed when a SOCKS
# proxy is configured rather than left to fail later.
SOCKS_PKG = ("socksio", "httpx[socks]")


def say(t=""):
    print(t, flush=True)


def rule():
    say("─" * 58)


def step(n, t):
    say()
    rule()
    say(f"  {n}/5 · {t}")
    rule()


def die(what, fix):
    say()
    say(f"  ❌ {what}")
    say(f"     → {fix}")
    say()
    sys.exit(1)


def ask(prompt, default=""):
    try:
        got = input(f"  {prompt}").strip()
    except (EOFError, KeyboardInterrupt):
        say()
        sys.exit(1)
    return got or default


# --- 1 ------------------------------------------------------------------------------
# MetaTrader5 ships binary wheels, and only for these. A newer Python is not a
# newer-and-better situation: pip simply cannot build it and fails with a wall of
# text about missing build tools, which tells the reader nothing.
MT5_MAX = (3, 14)
MT5_MIN = (3, 9)


def check_python():
    step(1, "بايثون")
    v = sys.version_info
    say(f"  بايثون {v.major}.{v.minor}.{v.micro}")
    if v[:2] < MT5_MIN:
        die(f"نسختك {v.major}.{v.minor} قديمة على حزمة MT5",
            "نصّب 3.14:  py install 3.14   أو نزّلها من python.org")
    if v[:2] > MT5_MAX:
        die(f"نسختك {v.major}.{v.minor} جديدة زيادة على حزمة MT5",
            f"الحزمة عندها نسخ لـ {MT5_MIN[0]}.{MT5_MIN[1]} حتى "
            f"{MT5_MAX[0]}.{MT5_MAX[1]} بس · "
            f"نصّب 3.14 بالأمر:  py install 3.14  "
            f"وبعدها افتح START.bat من جديد")
    say(f"  ✅ مدعومة من حزمة MT5 ({MT5_MIN[0]}.{MT5_MIN[1]}–{MT5_MAX[0]}.{MT5_MAX[1]})")
    if os.name != "nt":
        say(f"  ⚠️  هذا مو ويندوز ({os.name}) — حزمة MT5 تشتغل على ويندوز بس")


# --- 2 ------------------------------------------------------------------------------
def check_packages():
    step(2, "الحزم")
    missing = []
    for mod, pkg in NEEDED:
        try:
            __import__(mod)
            say(f"  ✅ {pkg}")
        except ImportError:
            missing.append(pkg)
    if not missing:
        return
    say(f"  ناقص: {', '.join(missing)} — أنصّبهن الحين (دقيقة تقريباً)")
    cmd = [sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check"]
    r = subprocess.run(cmd + missing)
    if r.returncode != 0:
        die("فشل التنصيب",
            f"جرّب يدوي:  {sys.executable} -m pip install " + " ".join(missing))
    for mod, pkg in NEEDED:
        try:
            __import__(mod)
        except ImportError:
            die(f"{pkg} ما انصّبت",
                "سكّر النافذة وافتح START.bat من جديد — أحياناً تحتاج إعادة تشغيل")
    say("  ✅ كل الحزم جاهزة")


# --- 3 ------------------------------------------------------------------------------
TOKEN_RE = re.compile(r"^\d{6,}:[A-Za-z0-9_-]{30,}$")


def bad_token(tok):
    r"""Why this is not a bot token, or None when it is one.

    The owner pasted a `cd` command at the token prompt and it was saved: the
    old check asked only for a colon and some length, and `C:\bot\...` has
    both. The preflight then failed with "URL can't contain control
    characters", which names nothing he could act on. A wrong token is the
    difference between watching a live account from his phone and not, so the
    shape is checked properly and the reason is named.
    """
    if not tok:
        return "ما دخلت توكن"
    if " " in tok or "\\" in tok or "/" in tok:
        return "هذا يشبه أمر أو مسار ملف، مو توكن"
    if ":" not in tok:
        return "ماكو «:» بالتوكن"
    left, _, right = tok.partition(":")
    if not left.isdigit():
        return "اللي قبل «:» لازم يكون أرقام بس"
    if len(right) < 30:
        return "اللي بعد «:» قصير جداً"
    if not TOKEN_RE.match(tok):
        return "فيه حروف ما تنتمي لتوكن"
    return None


def load_settings():
    out = {}
    if os.path.exists(CONF):
        with open(CONF, encoding="utf-8") as f:
            for line in f:
                if "=" in line and not line.startswith("#"):
                    k, _, v = line.partition("=")
                    out[k.strip()] = v.strip()
    return out


def save_settings(d):
    with open(CONF, "w", encoding="utf-8") as f:
        f.write("# إعداداتك. هذا الملف ما ينرفع لأي مكان — خلّيه على جهازك بس.\n")
        for k, v in d.items():
            f.write(f"{k}={v}\n")
    say("  💾 حفظت الإعدادات بـ settings.txt")


def get_settings():
    step(3, "الإعدادات")
    s = load_settings()
    if s.get("TOKEN"):
        say(f"  ✅ التوكن محفوظ (…{s['TOKEN'][-6:]})")
        say(f"  ✅ الأداة: {s.get('SYMBOL', 'XAUUSD')}")
        if ask("تريد تغيّرهن؟ (اكتب y للتغيير، أو Enter للمتابعة): ").lower() != "y":
            return s
    say()
    say("  محتاج توكن بوت تليجرام:")
    say("    • افتح تليجرام · دوّر @BotFather · أرسل /newbot")
    say("    • ⚠️  سوّ بوت جديد — لا تستعمل توكن «تداول الي» القديم،")
    say("       لأن الاثنين راح يتخانگون على نفس الرسائل")
    say()
    tok = ask("الصق التوكن هنا: ", s.get("TOKEN", ""))
    if not tok:
        die("ما دخلت توكن", "شغّل START.bat من جديد ولصق التوكن")
    why = bad_token(tok)
    if why:
        die(f"شكل التوكن غلط — {why}",
            "لازم يكون مثل 1234567890:AAEabc... — انسخه كامل من @BotFather · "
            "وانتبه لا تلصق أمر هنا بالغلط")
    sym = ask("اسم أداة الذهب [XAUUSD]: ", s.get("SYMBOL", "XAUUSD"))
    # The owner once pressed `y` at a prompt and it was stored as the symbol,
    # so every later run hunted a symbol named "y" and reported the gold symbol
    # missing. A broker symbol is never one or two characters, and the cost of
    # getting this wrong is a preflight that blames the broker for our own bad
    # input - so it is refused here rather than puzzled over later.
    if len(sym) < 3 or not sym.replace(".", "").replace("_", "").isalnum():
        die(f"«{sym}» مو اسم أداة",
            "اسم الأداة مثل XAUUSD أو BTCUSD · "
            "شغّل START.bat من جديد واكتبه كامل")
    s.update({"TOKEN": tok, "SYMBOL": sym})
    if s.get("CHAT"):
        s.pop("CHAT")                 # a new bot means a new chat to confirm
    save_settings(s)
    return s


# --- 4 ------------------------------------------------------------------------------
REPORT = os.path.join(HERE, "report.txt")


def show_report(text):
    """Put the preflight result somewhere the owner can actually read it.

    The console font Windows ships with by default carries no Arabic glyphs, so
    every Arabic line arrives as a row of empty boxes while the Latin words
    around it render fine. The owner hit exactly that: a passing run he could
    not read. Notepad renders the same text correctly, and the preflight result
    is the one output he must be able to read before any money is at risk.

    The BOM is what tells an older Notepad the file is UTF-8, and CRLF is what
    stops it running every line together.
    """
    try:
        with open(REPORT, "w", encoding="utf-8-sig", newline="\r\n") as f:
            f.write(text)
    except OSError:
        return False
    if os.name != "nt":
        return False
    try:
        subprocess.Popen(["notepad.exe", REPORT])
    except OSError:
        return False
    return True


def preflight(s):
    step(4, "فحص الجاهزية — ما يفتح ولا صفقة")
    env = dict(os.environ, SIMPLE_TG_TOKEN=s["TOKEN"], PYTHONIOENCODING="utf-8")
    if s.get("CHAT"):
        env["SIMPLE_TG_CHAT"] = s["CHAT"]
    r = subprocess.run([sys.executable, os.path.join(HERE, "check.py"),
                        "--symbol", s.get("SYMBOL", "XAUUSD"),
                        "--lot", "0.01", "--stop", "5"], env=env,
                       capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    out = (r.stdout or "") + (r.stderr or "")
    print(out, end="", flush=True)
    if show_report(out):
        # ASCII on purpose: if the console could render Arabic the owner would
        # not need this line at all.
        say()
        say("  >>> The same result just opened in Notepad, where Arabic reads")
        say("      properly. File: report.txt")
    if r.returncode == 0:
        return True
    say()
    say("  في مشاكل فوق لازم تنحل.")
    say("  صوّر الشاشة وابعثها لكلود — كل مشكلة مكتوب جنبها حلها.")
    say()
    # The commonest one by far, and the one with an easy answer.
    if ask("تريد أعرضلك أسماء الأدوات عند وسيطك؟ (y/Enter): ").lower() == "y":
        subprocess.run([sys.executable, os.path.join(HERE, "bot.py"), "--live",
                        "--list-symbols", "--symbol", s.get("SYMBOL", "XAUUSD")],
                       env=env)
        say()
        say("  شغّل START.bat من جديد وحط الاسم الصحيح.")
    return False


# --- 5 ------------------------------------------------------------------------------
def ensure_socks(proxy):
    """Install the SOCKS support a socks:// proxy needs, before it is needed."""
    if not proxy.startswith("socks"):
        return True
    mod, pkg = SOCKS_PKG
    try:
        __import__(mod)
        return True
    except ImportError:
        pass
    say(f"  بروكسي socks يحتاج {pkg} — أنصّبها...")
    r = subprocess.run([sys.executable, "-m", "pip", "install", "-q", pkg])
    if r.returncode == 0:
        say("  ✅ انصّبت")
        return True
    say(f"  ⚠️  ما كدرت أنصّب {pkg}")
    say(f"     جرّب يدوي:  {sys.executable} -m pip install \"{pkg}\"")
    return False


def telegram_reachable(token, timeout=8, proxy=None):
    """Can this machine actually talk to the Bot API right now?

    The owner's phone runs Telegram fine while his laptop times out on
    api.telegram.org, which is the normal shape of a block: the app speaks
    MTProto over many addresses, the Bot API is plain HTTPS to one name. The
    answer decides which switch he is offered, so it is worth the few seconds
    rather than finding out after the bot is holding live orders.
    """
    import json
    import urllib.request
    opener = urllib.request.urlopen
    if proxy and not proxy.startswith("socks"):
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy})).open
    elif proxy:
        # urllib cannot speak SOCKS, but the bot's Telegram client can. Calling
        # it unreachable here would push him to the console over a proxy that
        # actually works, so the bot is given the chance to try it.
        return True
    try:
        with opener(
                f"https://api.telegram.org/bot{token}/getMe", timeout=timeout) as r:
            return bool(json.load(r).get("ok"))
    except Exception:
        return False


def launch(s):
    step(5, "التشغيل")
    env = dict(os.environ, SIMPLE_TG_TOKEN=s["TOKEN"], PYTHONIOENCODING="utf-8")
    if s.get("CHAT"):
        env["SIMPLE_TG_CHAT"] = s["CHAT"]
    if s.get("PROXY"):
        env["SIMPLE_TG_PROXY"] = s["PROXY"]
        ensure_socks(s["PROXY"])

    say("  أفحص تليجرام...")
    console = not telegram_reachable(s["TOKEN"], proxy=s.get("PROXY"))
    if console:
        # Offer the fix here rather than only naming it: he watches from his
        # phone, so a blocked Bot API is the thing standing between him and any
        # view of a live account. Enter is a valid answer - he may not have one.
        say()
        say("  🔴 تليجرام ما يوصل. إذا عندك VPN أو بروكسي، هسه وقته.")
        say("     شغّل الـVPN بنافذة ثانية، أو الصق عنوان بروكسي.")
        say("     مثال:  http://127.0.0.1:8080   أو   socks5://127.0.0.1:1080")
        say("     أو اضغط Enter بس لتتجاوز وتشتغل من الكيبورد.")
        say()
        prox = ask("بروكسي (أو Enter): ", s.get("PROXY", ""))
        if prox:
            s["PROXY"] = prox
            save_settings(s)
            env["SIMPLE_TG_PROXY"] = prox
            ensure_socks(prox)
        say("  أفحص من جديد...")
        console = not telegram_reachable(s["TOKEN"], proxy=s.get("PROXY"))
        if not console:
            say("  ✅ وصل! راح تكدر تراقب من الموبايل.")

    say()
    say("  🔴 البوت يبدأ *موقوف*. ما يفتح ولا صفقة.")
    say()
    if console:
        # Never silently fall back: he has to know which switch is in his hand,
        # because it is the only way to stop a bot that is holding live orders.
        say("  🔴 ما كدرت أوصل تليجرام من هذا الجهاز.")
        say("     أغلب الظن api.telegram.org محجوب على شبكتك —")
        say("     تطبيق تليجرام بموبايلك يشتغل ببروتوكول ثاني، فهو مو دليل.")
        say()
        # He said plainly that the laptop runs the bot and he watches from his
        # phone. Falling back to the keyboard takes that away, so it is named as
        # a loss, not presented as an equivalent choice.
        say("  ⚠️  معناها *ما راح تكدر تراقب من الموبايل* — المراقبة من هذي")
        say("     النافذة بس، ولازم تكون عند اللابتوب حتى توقفه.")
        say()
        say("     شوف تفصيل العطل بتقرير الفحص (report.txt) — يكلك وين")
        say("     بالضبط ينقطع وشنو الحل.")
        say()
        say("     أسرع حل عادة: شغّل VPN على اللابتوب وأعد التشغيل.")
        say("     أو بروكسي للبوت بس:  set SIMPLE_TG_PROXY=http://...")
        say()
        say("  ✅ لهسه راح أشغّله بالتحكم من هذي النافذة.")
        say("     اكتب الأمر هنا واضغط Enter:")
        say("       on      يشغّله  (على حساب حقيقي:  on yes)")
        say("       status  يوريك كل شي")
        say("       off     يوقفه ويلغي الأوامر المعلّقة")
        say("       panic   يسكّر كل شي فوراً")
        say("       help    بقية الأوامر")
    else:
        say("     افتح تليجرام وأرسل لبوتك:")
        say("       /on      يشغّله  (على حساب حقيقي:  /on yes)")
        say("       /status  يوريك كل شي")
        say("       /off     يوقفه ويلغي الأوامر المعلّقة")
        say("       /panic   يسكّر كل شي فوراً")
        say()
        if not s.get("CHAT"):
            say("  ℹ️  أول مرة: أرسل للبوت أي رسالة، راح يرد بمعرّف محادثتك.")
            say("     حطه بـ settings.txt بسطر  CHAT=<الرقم>  وشغّل من جديد،")
            say("     حتى ما يرد على أي أحد غيرك.")
    say()
    say("  ⚠️  لا تسكّر هذي النافذة والبوت شغّال.")
    rule()
    say()
    cmd = [sys.executable, os.path.join(HERE, "live.py"), "--live",
           "--symbol", s.get("SYMBOL", "XAUUSD"),
           "--lot", "0.01", "--levels", "1",
           "--max-positions", "2", "--stop", "5"]
    if console:
        cmd.append("--console")
    try:
        subprocess.run(cmd, env=env)
    except KeyboardInterrupt:
        pass
    say()
    say("  البوت وقف. الصفقات والأوامر باقية عند وسيطك مثل ما هي.")


def main():
    say()
    say("  ╔════════════════════════════════════════════════════╗")
    say("  ║           البوت المبسّط — تشغيل كامل               ║")
    say("  ╚════════════════════════════════════════════════════╝")
    # ASCII on purpose. A reader who needs this cannot read a word of Arabic on
    # screen, so saying it in Arabic would be saying nothing.
    say("  Seeing boxes instead of Arabic? Right-click this window's title bar")
    say("  -> Properties -> Font -> pick \"Courier New\" -> OK.")
    check_python()
    check_packages()
    s = get_settings()
    if preflight(s):
        launch(s)
    return 0


if __name__ == "__main__":
    sys.exit(main())
