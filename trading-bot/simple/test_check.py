"""The preflight. Run: python3 test_check.py

A check that misses a problem is worse than no check: it sends someone to a live
account believing it was looked at. Each failure below is one the owner can
really hit on a Vantage live account, and the check is asked to name it and give
the fix.
"""
import io, os, sys, types, contextlib, json, urllib.request, tempfile, shutil

TG_OK = {"ok": True, "result": {"username": "my_test_bot"}}
class _Resp:
    def __init__(self, payload): self._p = json.dumps(payload).encode()
    def read(self): return self._p
    def __enter__(self): return self
    def __exit__(self, *a): return False
def _stub_urlopen(url, timeout=None):
    return _Resp(TG_OK)
urllib.request.urlopen = _stub_urlopen
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

FAIL = 0
def yes(n, g):
    global FAIL
    if not g: FAIL += 1
    print(("PASS " if g else "FAIL ") + n + ("" if g else f"   got={g!r}"))
def no(n, g):
    global FAIL
    if g: FAIL += 1
    print(("PASS " if not g else "FAIL ") + n + ("" if not g else f"   got={g!r}"))
def eq(n, g, w):
    global FAIL
    ok_ = g == w
    if not ok_: FAIL += 1
    print(("PASS " if ok_ else "FAIL ") + n + ("" if ok_ else f"   got={g!r} want={w!r}"))


def fake_mt5(**kw):
    o = {"init": True, "trade_allowed": True, "connected": True, "symbol_ok": True,
         "trade_mode": 2, "balance": 100.0, "stops_level": 20, "spread": 32,
         "tick": True, "account": True, "contract": 100.0, "digits": 2}
    o.update(kw)
    class S:
        def __init__(s, name, cs=None, d=None):
            s.name = name
            s.trade_contract_size = o["contract"] if cs is None else cs
            s.digits = o["digits"] if d is None else d
            s.volume_min = s.volume_step = 0.01
            s.volume_max, s.trade_stops_level = 50.0, o["stops_level"]
            s.spread, s.filling_mode = o["spread"], 1
    BOOK = [S("XAUUSD+"), S("GOLD.std"), S("EURUSD+", 100000.0, 5),
            S("BTCUSD+", 1.0), S("US30+", 1.0, 1)]
    m = types.ModuleType("MetaTrader5"); m.__version__ = "5.0.45"
    m.initialize = lambda *a, **k: o["init"]
    m.last_error = lambda: (-10003, "IPC initialize failed")
    m.shutdown = lambda: None
    m.terminal_info = lambda: types.SimpleNamespace(
        name="MetaTrader 5", build=4755,
        trade_allowed=o["trade_allowed"], connected=o["connected"])
    m.account_info = (lambda: types.SimpleNamespace(
        login=35989937, server="VantageMarkets-Live 8",
        company="Vantage Global Prime LLP", trade_mode=o["trade_mode"],
        balance=o["balance"], equity=o["balance"], currency="USD",
        margin_free=o["balance"], trade_allowed=True)) if o["account"] else (lambda: None)
    m.symbols_get = lambda: BOOK
    m.symbol_info = (lambda n: next((x for x in BOOK if x.name == n), None)) \
        if o["symbol_ok"] else (lambda n: None)
    m.symbol_select = lambda n, b: True
    m.symbol_info_tick = (lambda n: types.SimpleNamespace(
        bid=4130.00, ask=4130.00 + o["spread"] * (10 ** -o["digits"]))) \
        if o["tick"] else (lambda n: None)
    return m


def run(argv, **kw):
    """One whole preflight; returns (exit code, everything it printed)."""
    sys.modules["MetaTrader5"] = fake_mt5(**kw)
    for mod in ("check",):
        sys.modules.pop(mod, None)
    import check
    buf = io.StringIO()
    old = sys.argv
    sys.argv = ["check.py"] + argv
    try:
        with contextlib.redirect_stdout(buf):
            code = check.main()
    finally:
        sys.argv = old
    return code, buf.getvalue()

def problem(out, text):
    """True only if `text` is a real failure - warnings never reach the summary."""
    if "مشكلة لازم تنحل" not in out:
        return False
    return text in out.split("مشكلة لازم تنحل", 1)[1]

def line_with(out, needle):
    for ln in out.splitlines():
        if needle in ln:
            return ln
    return ""

# Telegram is configured for every case below, so the only thing that can put a
# problem in the summary is the thing each case is actually testing.
GOOD_TG = {"SIMPLE_TG_TOKEN": "1234567890:AAEabcdefghijklmnopqrstuvwxyz123456",
           "SIMPLE_TG_CHAT": "987654321"}
os.environ.update(GOOD_TG)

try:
    print("--- a healthy terminal ---")
    code, out = run(["--symbol", "XAUUSD+", "--lot", "0.01", "--stop", "5"])
    eq("a healthy terminal passes clean", code, 0)
    yes("it reports the broker by name", "Vantage" in out)
    yes("and the server", "VantageMarkets-Live 8" in out)
    yes("and the login", "35989937" in out)
    yes("a live account is called out in red", "🔴" in out and "حقيقي" in out)
    yes("the contract size is read, not assumed", "حجم العقد 100" in out)
    yes("the broker's own stop floor is reported", "أقل مسافة وقف" in out)
    yes("so is the spread cost per trade", "كلفة الفرق" in out)
    yes("and the worst case in money AND percent", "من الرصيد" in out)


    print("\n--- the Python version must be one MetaTrader5 ships wheels for ---")
    # Outside 3.9-3.14 pip cannot install the package at all, and the error it
    # prints is about missing C build tools - nothing the reader can act on.
    import check as _cv

    class _V(tuple):
        major = property(lambda s: s[0])
        minor = property(lambda s: s[1])
        micro = property(lambda s: s[2])

    def ver_check(t3):
        real = sys.version_info
        sys.version_info = _V(t3)
        _cv.problems.clear(); _cv.notes.clear()
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                res = _cv.check_python()
        finally:
            sys.version_info = real
        return res, buf.getvalue(), list(_cv.problems)

    r, out, probs = ver_check((3, 15, 3))
    no("3.15 is refused", r)
    yes("as a real problem", probs)
    yes("naming the supported range", "3.9" in out and "3.14" in out)
    yes("and the exact command that fixes it", "py install 3.14" in out)
    r, out, _ = ver_check((3, 14, 0))
    yes("3.14 passes", r)
    r, out, _ = ver_check((3, 9, 0))
    yes("3.9 passes, the bottom of the range", r)
    r, out, probs = ver_check((3, 8, 10))
    no("3.8 is refused", r)
    yes("also with the fix", "py install 3.14" in out)
    _cv.problems.clear(); _cv.notes.clear()

    print("\n--- a netting account cannot hold the two-sided ladder ---")
    # basket.py holds buys above price and sells below at the same time. On a
    # netting account the broker merges them, so a filling sell closes an open
    # buy instead of opening anything - no error, no basket, and the arithmetic
    # describes a book that does not exist. It has to be refused up front.
    import check as _ck

    def acct(margin_mode):
        _ck.problems.clear(); _ck.notes.clear()
        a = types.SimpleNamespace(login=35989937, server="VantageMarkets-Live 8",
                                  company="Vantage", trade_mode=2, balance=200.0,
                                  equity=190.0, currency="USD", margin_free=180.0,
                                  trade_allowed=True)
        if margin_mode is not None:
            a.margin_mode = margin_mode
        fake = types.SimpleNamespace(account_info=lambda: a)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            _ck.check_account(fake)
        return buf.getvalue(), list(_ck.problems), list(_ck.notes)

    out, probs, _ = acct(2)
    yes("a hedging account passes", "Hedge" in out)
    no("with nothing flagged", probs)
    out, probs, _ = acct(0)
    yes("a netting account is a real problem", probs)
    yes("named as netting", "Netting" in out)
    yes("saying the sell closes the buy", "تسكّر" in out)
    yes("and warning that nothing will error", "ما تطلع رسالة خطأ" in out)
    # Naming the fault is half of it. A refusal that does not say what to do
    # about it just stops him with no way forward.
    # "Vantage" alone is no evidence: check_account prints the broker's name on
    # its own line, so an assertion on that word passed even with the remedy
    # stripped out. Match what only the remedy says.
    yes("and pointing at where to open a Hedge account", "بوابة" in out)
    yes("and giving the other way out", "لا تشغّل هذا البوت" in out)
    out, probs, _ = acct(1)
    yes("an exchange account is refused too", probs)
    out, probs, notes = acct(None)
    no("an unreadable mode is not called a failure", probs)
    yes("but it is not passed over in silence", notes)
    _ck.problems.clear(); _ck.notes.clear()

    print("\n--- a missing terminal is not a settings problem ---")
    import check
    # One error code covers both, but the fixes have nothing in common: a closed
    # terminal is started by initialize() itself, so "not found" can only mean
    # there is no MT5 on the machine. Pointing that reader at a checkbox inside
    # MT5 sends them looking for a menu in a program they have not got.
    def term(code, msg):
        check.problems.clear(); check.notes.clear()
        fake = types.SimpleNamespace(initialize=lambda: False,
                                     last_error=lambda: (code, msg))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            res = check.check_terminal(fake)
        return res, buf.getvalue()

    r, out = term(-10003, "IPC initialize failed, MetaTrader 5 x64 not found")
    no("an unreachable terminal fails the check", r)
    # The same error covers a closed MT5 and an absent one. Naming only one
    # sends half the readers to fix the wrong thing.
    yes("and tells him to open MT5 first", "افتح منصة MT5" in out)
    # Opening it is not enough on its own: a terminal sitting at the login
    # dialog reads as connected and then has no account behind it.
    yes("log in", "سجّل دخول" in out)
    yes("and leave it open", "خلّيها مفتوحة" in out)
    yes("saying why: the package does not start it", "ما تشغّلها هي" in out)
    yes("while still covering a missing install", "مو منصّبة" in out)
    yes("pointing at the broker's download", "Vantage" in out)
    yes("and ruling out the phone app", "الموبايل" in out)
    no("without sending him into a menu he may have no program for",
       "Allow algorithmic trading" in out)
    r, out = term(-10005, "IPC timeout")
    no("any other failure still fails", r)
    yes("but that one does point at the menu", "Allow algorithmic trading" in out)
    no("and does not claim it is missing", "مو منصّبة" in out)
    check.problems.clear(); check.notes.clear()

    print("\n--- the preflight result is written where Arabic can be read ---")
    # The console font Windows ships with has no Arabic glyphs, so the owner saw
    # a passing preflight as rows of boxes. Notepad renders it; the file has to
    # survive the trip for that to help.
    import importlib.util as _ilu
    _sp = _ilu.spec_from_file_location("setup_mod",
                                       os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                    "setup.py"))
    _setup = _ilu.module_from_spec(_sp)
    _sp.loader.exec_module(_setup)

    _tmp = tempfile.mkdtemp()
    _setup.REPORT = os.path.join(_tmp, "report.txt")
    _text = "  ✅ بايثون 3.14.11 — مدعومة\n  ❌ الرمز XAUUSD مو موجود\n"
    _setup.show_report(_text)
    yes("the report file is written", os.path.exists(_setup.REPORT))
    _raw = open(_setup.REPORT, "rb").read()
    yes("carrying the BOM older Notepad needs to read it as UTF-8",
        _raw.startswith(b"\xef\xbb\xbf"))
    yes("and CRLF, so Notepad keeps the lines apart", _raw.count(b"\r\n") == 2)
    yes("the Arabic survives the round trip",
        open(_setup.REPORT, encoding="utf-8-sig").read() == _text)
    _setup.REPORT = os.path.join(_tmp, "no", "such", "dir", "report.txt")
    _no_crash = True
    try:
        _r = _setup.show_report(_text)
    except Exception:
        _no_crash = False
        _r = None
    yes("an unwritable path does not crash the run", _no_crash)
    no("and reports that it showed nothing", _r)
    shutil.rmtree(_tmp, ignore_errors=True)

    print("\n--- a demo account reads as a demo account ---")
    code, out = run(["--symbol", "XAUUSD+"], trade_mode=0)
    yes("named as demo", "تجريبي" in out)
    no("and not flagged red", "🔴 النوع" in out)

    print("\n--- the terminal is not open ---")
    code, out = run(["--symbol", "XAUUSD+"], init=False)
    yes("it says it could not connect", "ما كدرت أتصل بالمنصة" in out)
    yes("with the broker's own error code", "-10003" in out)
    yes("and tells him to open and log in", "افتح منصة MT5" in out)
    # A dead terminal is a FAILURE, not a note - it must reach the summary.
    yes("and it counts as a real problem", problem(out, "ما كدرت أتصل بالمنصة"))
    eq("so the run fails", code, 1)
    no("it does not pretend to know the account", "35989937" in out)

    print("\n--- algorithmic trading is switched off ---")
    code, out = run(["--symbol", "XAUUSD+"], trade_allowed=False)
    yes("it is caught", "التداول الآلي مقفل" in out)
    yes("with the exact menu path", "Expert Advisors" in out)
    yes("as a real problem", problem(out, "التداول الآلي مقفل"))
    eq("and fails", code, 1)

    print("\n--- the terminal is open but offline ---")
    code, out = run(["--symbol", "XAUUSD+"], connected=False)
    yes("it is caught", "مو متصلة بالخادم" in out)
    yes("as a real problem", problem(out, "مو متصلة بالخادم"))
    eq("and fails", code, 1)

    print("\n--- the instrument has another name (his likely case) ---")
    code, out = run(["--symbol", "XAUUSD"], symbol_ok=False)
    yes("it says the name is not there", "ماكو أداة بهذا الاسم" in out)
    yes("and offers the real one", "XAUUSD+" in out)
    yes("and the other gold", "GOLD.std" in out)
    no("without suggesting a currency pair", "EURUSD+" in out)
    no("or an index", "US30+" in out)
    yes("as a real problem", problem(out, "ماكو أداة بهذا الاسم"))
    eq("and fails", code, 1)

    print("\n--- the stop is tighter than the broker allows ---")
    code, out = run(["--symbol", "XAUUSD+", "--lot", "0.01", "--stop", "0.30"],
                    stops_level=500)
    yes("it is caught", "أقرب من حد الوسيط" in out)
    # The number that matters: the bot widens the stop to the broker's floor, so
    # the loss that applies is the floor's. Printing what he typed would mislead
    # in the one case he most needs the truth.
    yes("it reports the loss the broker would really enforce", "5.00$" in out)
    yes("and says plainly it is not the figure he asked for", "مو 0.30$" in out)
    # The worst-case line must quote the ENFORCED loss. Printing the figure he
    # typed is a lie in the one case where he most needs the truth.
    worst = line_with(out, "أقصى خسارة")
    yes(f"the worst-case line quotes 5.00$, not 0.30$  [{worst.strip()}]",
        "5.00$" in worst)
    no("it does not quote the figure he asked for", "0.30$" in worst)
    yes("and is flagged, not ticked", "⚠️" in worst)
    yes("as a real problem", problem(out, "أقرب من حد الوسيط"))
    eq("and fails", code, 1)

    print("\n--- the market is shut ---")
    code, out = run(["--symbol", "XAUUSD+"], tick=False)
    yes("it says so", "السوق مغلق" in out)
    yes("and when gold trades", "الاثنين" in out)
    no("but does not call it a failure", "❌ ماكو سعر" in out)

    print("\n--- a tiny account ---")
    code, out = run(["--symbol", "XAUUSD+"], balance=30.0)
    yes("it warns about the size", "الرصيد" in out and "صغير" in out)

    print("\n--- bitcoin is one coin a lot, not a hundred ounces ---")
    code, out = run(["--symbol", "BTCUSD+", "--lot", "0.05", "--stop", "10"])
    yes("the contract size is read as 1", "حجم العقد 1" in out)
    # 10$ over 0.05 coins is 200$ of price. Reading 100 would say 2$ - a
    # hundredfold error that would place the stop almost on top of the entry.
    yes("so the stop distance is 200, not 2", "200.00" in out)

    print("\n--- Telegram ---")
    os.environ["SIMPLE_TG_TOKEN"] = "not-a-token"
    code, out = run(["--symbol", "XAUUSD+"])
    yes("a malformed token is rejected before any network call",
        "شكل التوكن غلط" in out)
    os.environ["SIMPLE_TG_TOKEN"] = "1234567890:AAEabcdefghijklmnopqrstuvwxyz123456"
    os.environ["SIMPLE_TG_CHAT"] = "not-a-number"
    code, out = run(["--symbol", "XAUUSD+"])
    yes("a non-numeric chat id is rejected", "مو رقم" in out)
    os.environ.pop("SIMPLE_TG_TOKEN"); os.environ.pop("SIMPLE_TG_CHAT")
    code, out = run(["--symbol", "XAUUSD+"])
    yes("a missing token is a failure, not a note",
        problem(out, "ماكو SIMPLE_TG_TOKEN"))
    yes("and points at BotFather", "BotFather" in out)
    os.environ.update(GOOD_TG)

    print("\n--- the token must not be inside a file ---")
    import tempfile, check as _chk
    tok = "1234567890:AAEabcdefghijklmnopqrstuvwxyz123456"
    with tempfile.TemporaryDirectory() as d:
        open(os.path.join(d, "live.py"), "w").write(f'TOKEN = "{tok}"\n')
        open(os.path.join(d, "clean.py"), "w").write("x = 1\n")
        open(os.path.join(d, "run.bat"), "w").write(f"set T={tok}\n")
        open(os.path.join(d, "test_thing.py"), "w").write(f'TOK = "{tok}"\n')
        hits = _chk.scan_for_token(tok, d)
        yes("a token pasted into live.py is caught", "live.py" in hits)
        yes("and into a .bat too", "run.bat" in hits)
        no("a file without it is not flagged", "clean.py" in hits)
        # Test fixtures carry made-up tokens; flagging those trains the reader to
        # ignore the warning, which is worse than not having one.
        no("a test file's fixture token is not flagged", "test_thing.py" in hits)
        eq("an empty token scans nothing", _chk.scan_for_token("", d), [])

        # settings.txt is where the token is SUPPOSED to live, so holding it is
        # not the failure. Git carrying it away is.
        open(os.path.join(d, "settings.txt"), "w").write(f"TOKEN={tok}\n")
        no("the intended local store is not flagged as a leak",
           "settings.txt" in _chk.scan_for_token(tok, d))
        no("and with no .gitignore at all it is not covered",
           _chk.gitignored("settings.txt", d))
        open(os.path.join(d, ".gitignore"), "w").write("*.pyc\n__pycache__/\n")
        no("a .gitignore that does not list it does not count",
           _chk.gitignored("settings.txt", d))
        open(os.path.join(d, ".gitignore"), "w").write("settings.txt\n*.pyc\n")
        yes("one that lists it does", _chk.gitignored("settings.txt", d))
        with open(os.path.join(d, ".gitignore"), "w") as g:
            g.write("  settings.txt  \n")
        yes("whitespace around the entry is tolerated",
            _chk.gitignored("settings.txt", d))
        yes("a missing .gitignore is not an error, just uncovered",
            _chk.gitignored("x", os.path.join(d, "nope")) is False)
        eq("a missing directory is not an error",
           _chk.scan_for_token(tok, os.path.join(d, "nope")), [])

    # ...and the two together: holding the token is fine, git carrying it is not.
    with tempfile.TemporaryDirectory() as d:
        os.environ.update(GOOD_TG)
        with open(os.path.join(d, "settings.txt"), "w") as f:
            f.write(f"TOKEN={tok}\n")
        sys.modules.pop("check", None)
        import check as _c2
        buf = io.StringIO()
        _c2.problems.clear(); _c2.notes.clear()
        with contextlib.redirect_stdout(buf):
            _c2.check_telegram(directory=d)
        out2 = buf.getvalue()
        yes("an unignored settings.txt holding the token is a PROBLEM",
            any("ما يتجاهله" in p[0] for p in _c2.problems))
        yes("and names the fix", any(".gitignore" in p[1] for p in _c2.problems))
        with open(os.path.join(d, ".gitignore"), "w") as f:
            f.write("settings.txt\n")
        _c2.problems.clear(); _c2.notes.clear()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            _c2.check_telegram(directory=d)
        no("once git ignores it, it is not a problem",
           any("ما يتجاهله" in p[0] for p in _c2.problems))
        yes("it is confirmed as safe instead", "git يتجاهله" in buf.getvalue())

    print("\n--- the verdict ---")
    code, out = run(["--symbol", "XAUUSD+", "--lot", "0.01", "--stop", "5"])
    yes("the token check passes against a good token", "التوكن شغّال" in out)
    yes("naming the bot", "my_test_bot" in out)
    yes("when all is well it prints the command to run", "python live.py --live" in out)
    yes("carrying the symbol it actually verified", "--symbol XAUUSD+" in out)
    yes("and says it will wait for /on", "/on" in out)
    code, out = run(["--symbol", "XAUUSD"], symbol_ok=False)
    yes("when not, it lists the problems numbered", "مشكلة لازم تنحل" in out)
    no("and does NOT print a run command", "python live.py --live" in out)
except Exception:
    import traceback; traceback.print_exc()
    print(); print("CRASHED - the run aborted, remaining checks never ran")
    sys.exit(1)


# --- "timed out" is not a diagnosis -----------------------------------------
# He watches a live account from his phone while the laptop trades, and the
# Bot API times out there while Telegram on the phone is fine. DNS that will
# not resolve, a connect that hangs and a handshake someone else answers each
# need a different fix, and he acts on whatever this says - so each failure
# has to produce its own instruction, not one generic "check your internet".
print("\n--- the probe names the stage, and the stage names the fix ---")


def remedy(stages):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        out = check.say_probe(stages)
    return out, buf.getvalue()


fix, shown = remedy([("dns", False, "gaierror")])
yes("dns down: blames the name, not the bot", "ما ينحلّ" in fix)
yes("and suggests a VPN", "VPN" in fix)
no("without claiming the connection was refused", "الاتصال ما يفتح" in fix)

fix, shown = remedy([("dns", True, "1.2.3.4"), ("tcp", False, "timeout")])
yes("tcp down: calls it a network block", "حجب بالشبكة" in fix)
yes("says plainly it is not the bot's fault", "مو مشكلة بالبوت" in fix)
yes("and gives the proxy setting verbatim", "SIMPLE_TG_PROXY" in fix)
yes("the passing dns stage is still shown", "1.2.3.4" in shown)

fix, _ = remedy([("dns", True, "1.2.3.4"), ("tcp", True, "ok"),
                 ("tls", False, "SSLError")])
yes("tls down: points at interception", "في شي بالنص" in fix)
no("and does not call it a plain block", "حجب بالشبكة" in fix)

fix, _ = remedy([("dns", True, "1.2.3.4"), ("tcp", True, "ok"),
                 ("tls", True, "cert")])
yes("all three pass: the network is cleared", "الشبكة توصل" in fix)
yes("so it points at the token instead", "التوكن" in fix)

# The probe stops at the first failure: there is nothing to learn from a TCP
# connect to a name that did not resolve, and a stage it never ran must not be
# reported as passing.
st = check.probe_telegram("no-such-host.invalid", timeout=3)
eq("a dead name stops after dns", [s[0] for s in st], ["dns"])
no("and that stage failed", st[0][1])

print()
print("ALL PASS" if FAIL == 0 else f"{FAIL} FAILED")
sys.exit(1 if FAIL else 0)
