"""Drive the console front end the way the owner will: by typing at it.

Not a unit test. It starts live.py as a real process, feeds keystrokes, and
reads what comes back, because the thing worth proving is that the switch in
his hands works - that the bot places nothing before he says so, that `off`
really clears the book, and that a typo does not take the loop down with it.
api.telegram.org times out on his network, so this is his only control path on
the day the other one is unavailable.
"""
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
FAIL = 0


def yes(what, cond):
    global FAIL
    print(("PASS  " if cond else "FAIL  ") + what)
    if not cond:
        FAIL += 1


def no(what, cond):
    yes(what, not cond)


def drive(script, args, timeout=45):
    """Run live.py --console, type `script` into it, return everything printed.

    Each entry is (seconds to wait first, line to type). The waits are what let
    the bot's own cycle get a turn between commands.
    """
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1",
               PYTHONDONTWRITEBYTECODE="1", SIMPLE_POLL_SECS="1",
               SIMPLE_BEAT_MINS="0")
    p = subprocess.Popen([sys.executable, "-B", os.path.join(HERE, "live.py"),
                          "--dry", "--console"] + args,
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                         errors="replace", env=env, cwd=HERE)
    try:
        for wait, line in script:
            time.sleep(wait)
            p.stdin.write(line + "\n")
            p.stdin.flush()
        out, _ = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        p.kill()
        out, _ = p.communicate()
        out += "\n[TIMED OUT - the process never exited]"
    return out


BASE = ["--symbol", "XAUUSD", "--lot", "0.01", "--levels", "2", "--step", "1.0",
        "--stop", "5", "--dry-start", "4000", "--drift", "-0.4", "--seed", "7"]

print("--- it starts stopped, and stays stopped until told otherwise ---")
# Four cycles go by with no command at all. Nothing may reach the broker.
out = drive([(5.0, "status"), (0.5, "quit")], BASE)
yes("it announces itself as stopped", "موقوف" in out)
yes("and says how to start it", "اكتب  on" in out)
no("no order was placed while nobody asked", "وضعت" in out)
yes("status works before it is started", "أوامر معلّقة: 0" in out)
yes("and several cycles really did run", "دورات" in out)

print("\n--- on places the ladder, off clears it, panic ends it ---")
out = drive([(1.0, "on"), (3.5, "status"), (1.0, "off"), (2.5, "panic"),
             (2.0, "quit")], BASE)
yes("on starts it", "شغّال. راح أحط السلّم" in out)
yes("and the ladder reaches the broker", out.count("وضعت") >= 4)
yes("every rung carries a stop", out.count("وقف") >= 4)
yes("status then shows the pending orders", "أوامر معلّقة: 4" in out)
yes("off cancels them", "ألغيت 4 أمر معلّق" in out)
yes("and says it will place no more", "ما راح أحط أوامر جديدة" in out)
yes("panic reports what it closed", "طوارئ — سكّرت كل شي" in out)
yes("and leaves it stopped", "البوت موقوف" in out)

print("\n--- quitting is not the same as closing the trades ---")
yes("it says the positions stay at the broker",
    "الصفقات والأوامر باقية عند الوسيط" in out)
yes("and that the stop works with the bot off",
    "شغّال حتى والبوت مطفي" in out)

print("\n--- a typo must not take the bot down with it ---")
out = drive([(1.0, "onn"), (1.0, "set"), (1.0, "set lot banana"),
             (1.0, "/on"), (3.0, "status"), (1.0, "quit")], BASE)
yes("an unknown word is refused by name", "ما أعرف «onn»" in out)
yes("a malformed set is told the form", "الصيغة: set" in out)
yes("a non-number is refused", "banana" in out or "رقم" in out)
yes("and the bot is still alive after all three", "أوامر معلّقة: 4" in out)
yes("a leading slash is accepted too", "شغّال. راح أحط السلّم" in out)
no("nothing crashed", "Traceback" in out)
no("and it exited on its own", "TIMED OUT" in out)

print("\n--- the money brake is reported, not hidden ---")
out = drive([(1.0, "settings"), (0.5, "quit")], BASE)
yes("settings are printed on request", "lot" in out)
no("with no Telegram markdown left in", "*lot*" in out)


# --- and the part no amount of typing can reach from outside ----------------
# Every command goes through dispatch(), and dispatch() must never raise: the
# keyboard is the only way to stop this bot in a hurry, so a throwing command
# that killed the reader would leave a running bot with no switch at all.
print("\n--- a command that throws must not take the switch with it ---")
import asyncio                                                    # noqa: E402
import importlib.util as _ilu                                     # noqa: E402

_sp = _ilu.spec_from_file_location("live_mod", os.path.join(HERE, "live.py"))
_live = _ilu.module_from_spec(_sp)
_sp.loader.exec_module(_live)


class Boom:
    """A Control whose every answer is an explosion."""

    lines = []

    def _raise(self):
        raise RuntimeError("الوسيط انقطع")

    async def turn_on(self, confirm=False):
        self._raise()

    async def turn_off(self):
        self._raise()

    async def panic(self):
        self._raise()

    async def status(self):
        self._raise()

    def settings(self):
        self._raise()

    def set_value(self, k, v):
        self._raise()


def once(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


for word in ("on", "off", "panic", "status", "settings", "set lot 0.02"):
    keep, out = once(_live.dispatch(Boom(), word))
    yes(f"a throwing `{word}` is survived", keep)
    yes(f"and `{word}` says what broke", "الوسيط انقطع" in (out or ""))
yes("and that the bot is still running",
    "لا زال شغّال" in (once(_live.dispatch(Boom(), "on"))[1] or ""))
keep, _ = once(_live.dispatch(Boom(), "quit"))
no("quit still quits even on a broken control", keep)
keep, out = once(_live.dispatch(Boom(), ""))
yes("an empty line is ignored", keep and out is None)
keep, out = once(_live.dispatch(Boom(), "   \n"))
yes("so is a line of spaces", keep and out is None)


# --- setup picks the switch that actually works on this machine -------------
# Offering the Telegram switch on a network that cannot reach api.telegram.org
# hands him a control he cannot use while the bot holds live orders. Worse
# would be falling back silently: he has to know which switch is in his hand.
print("\n--- setup offers the switch that works here, and says which ---")
_ssp = _ilu.spec_from_file_location("setup_mod", os.path.join(HERE, "setup.py"))
_setup = _ilu.module_from_spec(_ssp)
_ssp.loader.exec_module(_setup)

import contextlib                                                # noqa: E402
import io as _io                                                 # noqa: E402
import urllib.request                                            # noqa: E402


class _Resp:
    def __init__(self, body):
        self._b = body

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def with_telegram(behaviour):
    real = urllib.request.urlopen
    urllib.request.urlopen = behaviour
    try:
        return _setup.telegram_reachable("1234:TOKEN", timeout=1)
    finally:
        urllib.request.urlopen = real


yes("a bot that answers counts as reachable",
    with_telegram(lambda *a, **k: _Resp(b'{"ok": true, "result": {}}')))


def _boom(*a, **k):
    raise TimeoutError("timed out")


no("a timeout counts as unreachable", with_telegram(_boom))


def _refused(*a, **k):
    raise OSError("connection refused")


no("so does a refused connection", with_telegram(_refused))
no("and so does a reply that is not ok",
   with_telegram(lambda *a, **k: _Resp(b'{"ok": false}')))
no("and garbage that is not even JSON",
   with_telegram(lambda *a, **k: _Resp(b"<html>blocked</html>")))


def shown(reachable):
    """What launch() prints, without actually starting anything."""
    real_run, real_reach = _setup.subprocess.run, _setup.telegram_reachable
    seen = {}

    class Done:
        returncode = 0

    def fake_run(cmd, **k):
        seen["cmd"] = cmd
        return Done()

    real_ask, real_socks = _setup.ask, _setup.ensure_socks
    _setup.subprocess.run = fake_run
    _setup.telegram_reachable = lambda *a, **k: reachable
    # launch() now offers the proxy at the moment it is needed. Leaving ask()
    # real made this block for ever on stdin, which is how it was found.
    _setup.ask = lambda *a, **k: ""
    _setup.ensure_socks = lambda p: True
    _setup.save_settings = lambda d: None
    buf = _io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            _setup.launch({"TOKEN": "1234:TOKEN", "SYMBOL": "XAUUSD"})
    finally:
        _setup.subprocess.run, _setup.telegram_reachable = real_run, real_reach
        _setup.ask, _setup.ensure_socks = real_ask, real_socks
    return buf.getvalue(), seen.get("cmd", [])


out, cmd = shown(False)
yes("unreachable: it says so plainly", "ما كدرت أوصل تليجرام" in out)
yes("names the likely cause", "api.telegram.org" in out)
yes("and warns the phone app proves nothing", "مو دليل" in out)
yes("it launches the console switch", "--console" in cmd)
yes("and lists the typed commands", "panic   يسكّر كل شي فوراً" in out)
no("without telling him to open Telegram", "افتح تليجرام" in out)

out, cmd = shown(True)
yes("reachable: it points at Telegram", "افتح تليجرام" in out)
no("and does not pass --console", "--console" in cmd)
no("nor claims Telegram is unreachable", "ما كدرت أوصل تليجرام" in out)
yes("either way the bot starts stopped", "موقوف" in out)


# --- the confirmation word has to survive the front end ---------------------
# Control holds the real-account gate. If the console swallowed the word, the
# gate would be unreachable from the keyboard and he could never start at all;
# if it sent confirm=True for a bare `on`, the gate would not exist.
print("\n--- `on yes` reaches Control, a bare `on` does not ---")


class Spy:
    lines = []

    def __init__(self):
        self.seen = []

    async def turn_on(self, confirm=False):
        self.seen.append(confirm)
        return "ok"


for word, want in (("on", False), ("on yes", True), ("/on yes", True),
                   ("on y", True), ("on نعم", True), ("ON YES", True),
                   ("on maybe", False), ("on ", False)):
    sp = Spy()
    once(_live.dispatch(sp, word))
    yes(f"`{word.strip()}` -> confirm={want}", sp.seen == [want])


# --- the proxy is offered where it is needed, and socks is made to work ------
# He watches a live account from his phone while the laptop trades, so a
# blocked Bot API is not an inconvenience - it is the difference between having
# eyes on it and not. The fix is offered at the moment it fails, not only named.
print("\n--- a blocked Bot API offers the proxy, and says what is lost ---")

out, cmd = shown(False)
yes("it offers the proxy right there", "الصق عنوان بروكسي" in out)
yes("shows the form to paste", "socks5://127.0.0.1:1080" in out)
yes("says Enter is a valid answer", "اضغط Enter" in out)
yes("and names what he loses: the phone", "ما راح تكدر تراقب من الموبايل" in out)
yes("points at the detailed diagnosis", "report.txt" in out)
yes("and names the usual fix", "VPN" in out)

# A SOCKS proxy needs a package python-telegram-bot does not pull in, and it
# raises only on the first send. Finding that out mid-trade is the failure.
print("\n--- socks support is installed before it is needed ---")
_ran = []
_real_run, _real_say = _setup.subprocess.run, _setup.say
_setup.subprocess.run = lambda c, **k: (_ran.append(c), Done())[1]
_setup.say = lambda *a, **k: None


class Done:
    returncode = 0


try:
    yes("an http proxy needs nothing installed",
        _setup.ensure_socks("http://1.2.3.4:8080") and not _ran)
    _setup.ensure_socks("socks5://1.2.3.4:1080")
    installed = [c for c in _ran if "install" in c]
    if __import__("importlib.util", fromlist=["x"]).find_spec("socksio"):
        yes("already present: nothing is installed twice", not installed)
    else:
        yes("a socks proxy installs the package", bool(installed))
        yes("and installs the right one",
            any("httpx[socks]" in str(c) for c in installed))
finally:
    _setup.subprocess.run, _setup.say = _real_run, _real_say


# --- a keystroke must not become the symbol ---------------------------------
# The owner pressed `y` at one prompt and it was stored as the gold symbol, so
# every later run hunted a symbol named "y" and the preflight reported the
# broker missing XAUUSD among its 1397 instruments. The wrong input was ours;
# blaming the broker for it cost a morning.
print("\n--- a stray keystroke cannot be saved as the symbol ---")
_real_load, _real_save, _real_ask2 = (_setup.load_settings, _setup.save_settings,
                                      _setup.ask)
_setup.load_settings = lambda: {}
_setup.save_settings = lambda d: None


GOOD_TOKEN = "1234567890:AAEabcdefghijklmnopqrstuvwxyz123456"


def settings_with(symbol):
    """Drive get_settings() to the symbol prompt and answer it."""
    answers = iter([GOOD_TOKEN, symbol])
    _setup.ask = lambda *a, **k: next(answers)
    buf = _io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            return _setup.get_settings()["SYMBOL"], buf.getvalue()
    except SystemExit:
        return None, buf.getvalue()


try:
    for junk in ("y", "n", "", "x", "ab"):
        got, out = settings_with(junk)
        yes(f"`{junk}` is refused as a symbol", got is None)
        if junk:
            yes(f"and `{junk}` is named in the refusal", junk in out)
    yes("the refusal says what a symbol looks like",
        "XAUUSD" in settings_with("y")[1])
    for good in ("XAUUSD", "BTCUSD", "XAU.24H", "US_500", "EURUSD.a"):
        got, _ = settings_with(good)
        yes(f"`{good}` is accepted unchanged", got == good)
finally:
    (_setup.load_settings, _setup.save_settings,
     _setup.ask) = _real_load, _real_save, _real_ask2


# --- a pasted command must not be saved as the token ------------------------
# He pasted a `cd` command at the token prompt and it was stored: the old check
# asked only for a colon and some length, and `C:\bot\...` has both. The
# preflight then reported "URL can't contain control characters" and he had no
# way to see that the token was the problem.
print("\n--- only a real bot token is accepted as one ---")
yes("a real token is accepted",
    _setup.bad_token("1234567890:AAEabcdefghijklmnopqrstuvwxyz123456") is None)
yes("a long one too",
    _setup.bad_token("8012345678:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw-x7") is None)

for junk, label in (
        ("cd /d C:\\bot\\alfursan-store-range-harvester-safety-test", "a pasted command"),
        ("C:\\bot\\some\\very\\long\\windows\\path\\here", "a windows path"),
        ("y", "a keystroke"),
        ("", "nothing at all"),
        ("1234567890:short", "too short after the colon"),
        ("abcdefghij:AAEabcdefghijklmnopqrstuvwxyz123456", "letters before the colon"),
        ("1234567890 AAEabcdefghijklmnopqrstuvwxyz1234", "no colon at all"),
        ("1234567890:AAE abcdefghijklmnopqrstuvwxyz12", "a space inside"),
):
    yes(f"{label} is refused", _setup.bad_token(junk) is not None)

yes("a pasted path is called a command, not a short token",
    "أمر أو مسار" in _setup.bad_token("cd /d C:\\bot\\x\\y\\z\\longenough\\here"))
yes("and a genuinely short token says so",
    "قصير" in _setup.bad_token("1234567890:short"))


# --- and get_settings must actually use the guard ---------------------------
# Planting the old loose check back at the call site did not turn this suite
# red: bad_token was tested on its own, and nothing proved the prompt consults
# it. A guard nobody calls is not a guard.
print("\n--- the token prompt really consults the guard ---")
_real_load3, _real_save3, _real_ask3 = (_setup.load_settings,
                                        _setup.save_settings, _setup.ask)
_setup.load_settings = lambda: {}
_setup.save_settings = lambda d: None


def settings_token(tok):
    answers = iter([tok, "XAUUSD"])
    _setup.ask = lambda *a, **k: next(answers)
    buf = _io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            return _setup.get_settings()["TOKEN"], buf.getvalue()
    except SystemExit:
        return None, buf.getvalue()


try:
    # The exact shape that got saved: long enough, and it has a colon.
    pasted = "cd /d C:\\bot\\alfursan-store-range-harvester-safety-test"
    got, out = settings_token(pasted)
    yes("a pasted command is refused at the prompt", got is None)
    yes("and the refusal says why", "أمر أو مسار" in out)
    yes("and warns against pasting a command", "لا تلصق أمر" in out)

    got, out = settings_token("1234567890:tooshort")
    yes("a short token is refused at the prompt too", got is None)
    yes("with its own reason", "قصير" in out)

    got, _ = settings_token(GOOD_TOKEN)
    yes("and a real token gets through", got == GOOD_TOKEN)
finally:
    (_setup.load_settings, _setup.save_settings,
     _setup.ask) = _real_load3, _real_save3, _real_ask3

print()
print("ALL PASS" if FAIL == 0 else f"{FAIL} FAILED")
sys.exit(1 if FAIL else 0)
