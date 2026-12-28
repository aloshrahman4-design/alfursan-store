import asyncio
import errno
import hashlib
import hmac
import json
import logging
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone

from metaapi_cloud_sdk import MetaApi
from telegram import Bot, BotCommand, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.request import HTTPXRequest

META_API_TOKEN = os.environ.get("META_API_TOKEN", "")
ACCOUNT_ID = os.environ.get("ACCOUNT_ID", "")
TELEGRAM_BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
SYMBOL = os.environ.get("SYMBOL", "GOLD")
MAGIC_BUY, MAGIC_SELL = 777111, 777222
TRADE_LOT = float(os.environ.get("TRADE_LOT", "0.03"))
# The harvest thresholds are money, but the strategy is really about price distance:
# +2.00$ on 0.03 lot is a ~6.7$ move in gold. Shrink the lot without shrinking these and
# the same 2.00$ would need a 20$ move, so the bot would almost never harvest. Scale them
# with the lot instead, and the behaviour in price terms stays identical.
REF_LOT = 0.03
_scale = TRADE_LOT / REF_LOT if REF_LOT else 1.0
# Give-back as a share of the peak profit rather than a fixed sum: a trade that ran to +40$
BREAKOUT_DIST = float(os.environ.get("BREAKOUT_DIST", "4.50"))   # a price distance: never scaled
CONNECT_NOTE_QUIET_SECS = int(os.environ.get("CONNECT_NOTE_QUIET_SECS", "900"))
CONNECTION_STALE_SECS = 25  # if no successful price fetch in this window, force a reconnect

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_PATH = os.path.join(BASE_DIR, "bot.log")
CHAT_ID_PATH = os.path.join(BASE_DIR, "chat_id.txt")
ENV_PATH = os.path.join(BASE_DIR, ".env")
UPDATE_BRANCH = os.environ.get("UPDATE_BRANCH", "claude/range-harvester-stability-fix-kfz55i")
RAW_BASE = f"https://raw.githubusercontent.com/aloshrahman4-design/alfursan-store/{UPDATE_BRANCH}/trading-bot"
SAVER_STATE_PATH = os.path.join(BASE_DIR, "saver_state.json")
WEEKEND_SAVER = os.environ.get("WEEKEND_SAVER", "1") not in ("0", "false", "no")
WEEKEND_CLOSE_HOUR_UTC = int(os.environ.get("WEEKEND_CLOSE_HOUR_UTC", "21"))  # Friday
WEEKEND_OPEN_HOUR_UTC = int(os.environ.get("WEEKEND_OPEN_HOUR_UTC", "22"))    # Sunday
METAAPI_HOURLY_USD = float(os.environ.get("METAAPI_HOURLY_USD", "0.035"))     # ≈ $5.94 / 168h
BROKER = os.environ.get("BROKER", "metaapi").strip().lower()   # metaapi | mt5 | capital | paper
LEAN = os.environ.get("LEAN", "0") in ("1", "true", "yes")   # trading only: no news, no analysis
SIGNAL = os.environ.get("SIGNAL", "0") in ("1", "true", "yes")  # bot watches and alerts, user taps in MT5
ONDEMAND = os.environ.get("ONDEMAND", "1") not in ("0", "false", "no")        # allow idle sleeping at all
DEFAULT_EXEC_MODE = os.environ.get("EXEC_MODE", "fast")                       # fast = instant orders, save = cheapest
SESSION_HOURS_DEFAULT = float(os.environ.get("SESSION_HOURS", "3"))
IDLE_SLEEP_MINUTES = int(os.environ.get("IDLE_SLEEP_MINUTES", "20"))
WAKE_GRACE_MINUTES = int(os.environ.get("WAKE_GRACE_MINUTES", "30"))
WAKE_TIMEOUT_SECS = int(os.environ.get("WAKE_TIMEOUT_SECS", "120"))
# A never-deployed account has to be provisioned on MetaApi's side and then log in to the
# broker before it can quote anything. That is minutes on the first run, so a 30s wait made
# a perfectly healthy new account report "Timed out waiting for MetaApi to synchronize".
DEPLOY_TIMEOUT_SECS = int(os.environ.get("DEPLOY_TIMEOUT_SECS", "600"))
# When the fallback is in use, how long before trying for a streaming connection again.
# Streaming has to synchronize once, and that costs credits - so if the quota is already
# exhausted the first attempt fails and the bot would otherwise stay on the metered path
# for ever, still spending, never recovering.
STREAM_RETRY_SECS = float(os.environ.get("STREAM_RETRY_SECS", "900"))
# Refuse to run on metered reads. The RPC path is what drained the quota, and once the
# quota is gone the streaming handshake cannot get through either - so falling back to
# RPC keeps the bot blind AND keeps it spending, which is the loop it cannot leave.
# Waiting costs nothing and lets the window clear, so waiting is the better failure.
STREAM_ONLY = os.environ.get("STREAM_ONLY", "1") not in ("0", "false", "no")
# ...but not for ever. After this many failed handshakes, run metered rather than dead.
STREAM_GIVEUP_TRIES = int(os.environ.get("STREAM_GIVEUP_TRIES", "6"))
stream_fails = 0
stream_giveup_said = False
last_stream_try = 0.0
rpc_since = 0.0
# How long after boot a missing connection is still "connecting" rather than "broken".
BOOT_GRACE_SECS = float(os.environ.get("BOOT_GRACE_SECS", "90"))
started_at = time.time()
# Read positions and prices from MetaApi's streamed local cache instead of polling the
# metered API. Off only as an escape hatch if a broker's stream misbehaves.
STREAM_READS = os.environ.get("STREAM_READS", "1") not in ("0", "false", "no")
# How long an engine tick waits when reads ARE metered. The fast paths below are safe
# only against a local cache; against the API they are what exhausted the quota.
RPC_TICK_SECS = float(os.environ.get("RPC_TICK_SECS", "15"))
# --- TradingView webhook ------------------------------------------------------------
# TradingView posts alerts to ports 80/443 only, over IPv4, and cancels a request that
# takes more than three seconds. It sends no headers we could authenticate with, so the
# secret lives in the URL path and the four addresses it publishes are the only senders
# accepted. HOOK_MODE starts at "watch": signals are reported, not traded, until the user
# has seen them arrive correctly and arms it with /hook trade.
HOOK_ENABLED = os.environ.get("HOOK_ENABLED", "1") not in ("0", "false", "no")
HOOK_PORT = int(os.environ.get("HOOK_PORT", "80"))
HOOK_SECRET = os.environ.get("HOOK_SECRET", "")
HOOK_MODE = os.environ.get("HOOK_MODE", "watch").strip().lower()      # watch | trade
HOOK_HOST = os.environ.get("HOOK_HOST", "").strip()
HOOK_ALLOW_IPS = os.environ.get(
    "HOOK_ALLOW_IPS", "52.89.214.238,34.212.75.30,54.218.53.128,52.32.178.7")
HOOK_MAX_BODY = 8192
SETTABLE_KEYS = {
    "META_API_TOKEN": "توكن MetaApi",
    "ACCOUNT_ID": "رقم الحساب في MetaApi",
    "SYMBOL": "اسم الأداة عند الوسيط (ذهب، بيتكوين، ...)",
    "ANTHROPIC_API_KEY": "مفتاح Claude",
    "FINNHUB_API_KEY": "مفتاح الأخبار",
    "CLAUDE_MODEL": "نموذج Claude",
    "NEWS_POLL_MINUTES": "دقائق فحص الأخبار",
    "NEWS_MAX_ANALYSES_DAY": "حد تحليلات الأخبار يومياً",
    "DAILY_TRADE_HOUR_UTC": "ساعة صفقة اليوم (UTC)",
    "EXTRA_SYMBOLS": "الأسواق المرتبطة",
    "BROKER": "منصة التنفيذ (metaapi أو capital أو paper)",
    "BREAK_ENABLED": "تشغيل استراتيجية كسر النطاق",
    "BREAK_LOT": "لوت صفقة كسر النطاق",
    "BREAK_TF": "إطار الشمعة اللي يُقرأ منها النطاق",
    "BREAK_EDGE_PCT": "بُعد الفخ عن حافة النطاق كنسبة من عرضه",
    "BREAK_STOP_PCT": "الوقف كنسبة من عرض النطاق",
    "BREAK_MIN_RANGE": "أضيق نطاق يستاهل النصب",
    "BREAK_MAX_RANGE": "أوسع نطاق يستاهل النصب",
    "BREAK_MAX_LOSSES": "خسائر اليوم قبل ما يوقف",
    "BREAK_EXPIRY_MINS": "عمر الفخ قبل ما يُسحب",
    "ORDER_TTL_SECS": "كم ثانية يبقى الأمر المقترح صالحاً للتأكيد",
    "ORDER_LOT": "لوت `/order` الافتراضي إذا ما كتبت `lot`",
    "LISTEN_DEAD_SECS": "كم ثانية بلا استلام أوامر قبل ما يصيح (0 = مطفي)",
    "ADOPT_STOP_DOLLARS": "بُعد الوقف اللي يُحط على صفقة تسلّمها للبوت",
    "RISK_ENABLED": "تشغيل حدود المخاطرة كلها (1 أو 0)",
    "RISK_STOP_DOLLARS": "أقصى خسارة بالدولار لكل صفقة يفتحها البوت",
    "RISK_MAX_POSITIONS": "أقصى عدد صفقات مفتوحة للبوت بنفس الوقت",
    "RISK_MAX_LOTS_SYMBOL": "أقصى مجموع لوتات على الأداة الواحدة",
    "RISK_MAX_LOTS_GROUP": "أقصى مجموع لوتات للمجموعة (الذهب والبيتكوين سوية)",
    "RISK_MAX_LOTS_TOTAL": "أقصى مجموع لوتات بالحساب كله",
    "RISK_FLOAT_DD_PCT": "نسبة الخسارة العائمة اللي يوقف عندها القاطع",
    "RISK_DAY_LOSS_PCT": "نسبة خسارة اليوم المحققة اللي يوقف عندها القاطع",
    "RISK_MARGIN_FLOOR_PCT": "أرضية مستوى الهامش اللي يوقف تحتها",
    "RISK_KILL_CLOSES": "هل القاطع يسكّر الصفقات المفتوحة (1) أو يوقف الفتح بس (0)",
    "RISK_KILL_CANCELS": "هل القاطع يسحب أوامر البوت المعلّقة (1 أو 0)",
    "RISK_FIX_LATE": "حط وقف حتى على صفقة تعدّت حدها (يثبّت الخسارة) (1 أو 0)",
    "RISK_SWEEP": "مسح دوري يحط وقف على أي صفقة للبوت بلا وقف (1 أو 0)",
    "RISK_GROUPS": "تجميع الأدوات بميزانية لوت واحدة، مثل XAU:risk,BTC:risk",
    "RISK_TICK_SECS": "كل كم ثانية يفحص محرك المخاطرة",
    "LEDGER_ENABLED": "تسجيل كل صفقة بسجل مفصّل (1 أو 0)",
    "HEARTBEAT_MINS": "كل كم دقيقة يرسل نبضة وهو ماسك صفقات (0 = مطفي)",
    "UPDATE_BRANCH": "فرع GitHub اللي يسحب منه /update",
    # Settable on purpose. When this floor wrongly refused a 59-byte
    # requirements.txt the server could install nothing at all, the fix for the
    # check included, and there was no way to relax it without the SSH access
    # the owner does not have.
    "UPDATE_MIN_BYTES": "أقل حجم مقبول لملف كود بالتحديث",
    "UPDATE_MIN_TEXT_BYTES": "أقل حجم مقبول لملف نصي بالتحديث",
    "CAPITAL_API_KEY": "مفتاح Capital.com",
    "CAPITAL_EMAIL": "إيميل Capital.com",
    "CAPITAL_PASSWORD": "كلمة سر Capital.com",
    "CAPITAL_DEMO": "حساب تجريبي (1) أو حقيقي (0)",
    "CAPITAL_TRADE_SIZE": "حجم الصفقة عند Capital.com",
    "FORCE_IPV4": "إجبار الاتصال على IPv4 (1 أو 0)",
    "LEAN": "وضع التداول فقط بدون أخبار وتحليل (1 أو 0)",
    "SIGNAL": "وضع الإشارات: البوت ينبّه وأنت تنفّذ (1 أو 0)",
    "TRADE_LOT": "حجم اللوت",
    "BREAKOUT_DIST": "مسافة الاختراق للارتكاز الجديد",
    "HOOK_ENABLED": "استقبال إشارات TradingView (1 أو 0)",
    "HOOK_MODE": "تصرف الإشارة: watch مراقبة فقط أو trade تنفيذ",
    "HOOK_PORT": "منفذ استقبال الإشارات (80 أو 443)",
    "HOOK_HOST": "عنوان السيرفر العام للرابط",
    "HOOK_SECRET": "السر داخل رابط الإشارات",
    "HOOK_ALLOW_IPS": "عناوين TradingView المسموحة (فاضي = الكل)",
    "GRID_ENABLED": "تشغيل شبكة المضاعفة (1 أو 0)",
    "GRID_BASE_LOT": "لوت أول مستوى بالشبكة",
    "GRID_MAX_LOT": "سقف اللوت بالشبكة",
    "GRID_LEVELS": "عدد مستويات الشبكة بكل جهة",
    "GRID_STEP": "المسافة بين مستويات الشبكة بالدولار",
    "RESCUE_ENABLED": "تصفية الصفقات العالقة من أرباح الشبكة (1/0)",
    "RESCUE_STEPS": "كم خطوة يبتعد السعر قبل ما تُعتبر الصفقة عالقة",
    "RESCUE_RESERVE": "ربح محجوز ما ينصرف على التصفية أبداً",
    "GRID_RECENTER_STEPS": "كم خطوة يبتعد السعر قبل ما يعيد توسيط الشبكة (0 = مطفي)",
    "TRADE_GIVEBACK_PCT": "نسبة الارتداد من قمة ربح الصفقة اللي يغلق عندها (0 = مطفي)",
    "GIVEBACK_ARM_CASH": "الربح اللي تبدأ عنده ملاحقة القمة",
    "FLOOR_HEADROOM_CASH": "كم ربح إضافي قبل ما يثبّت الأرضية (فراغ بين الوقف والسعر)",
    "GRID_CONTRACT": "وحدات اللوت الواحد (الذهب 100 أونصة، البيتكوين 1)",
    "GRID_STEP_MIN_PCT": "أصغر خطوة مسموحة كنسبة من السعر (حارس)",
    "GRID_DOUBLE_EVERY": "يضاعف اللوت كل كم مستوى",
    "GRID_TP_CASH": "أقل ربح تغلق عليه الشبكة (الباسكت)",
    "GRID_TP_PER_TRADE": "هدف كل صفقة لحالها بالدولار (0 = مطفي)",
    "GRID_TRAIL_PCT": "ارتداد إغلاق الشبكة % من القمة (0 = فوري)",
    "GRID_TRAIL_MIN": "أقل ارتداد بالدولار قبل إغلاق الشبكة",
    "HALF_ENABLED": "تنصيف الصفقة المبتعدة (1 أو 0)",
    "HALF_DISTANCE": "كم دولار يبتعد السعر حتى ينصّف الصفقة",
    "HALF_MIN_LOT": "أصغر لوت يقبله وسيطك — ما ينقسم تحته",
    "GRID_BIAS": "اتجاه مثبّت: both أو down أو up",
    "GRID_TREND": "حارس الترند: يوقف الجهة اللي يدهسها السعر (1 أو 0)",
    "GRID_TREND_STEPS": "كم خطوة يبتعد السعر عن المركز حتى يعتبرها ترند",
    "GRID_TREND_HOLD": "كم ثانية لازم يثبت السعر قبل ما يوقف الجهة",
    "GRID_TREND_RELEASE": "كم خطوة يرجع السعر حتى ترجع الجهة للعمل",
    "GRID_RECOVER": "استرداد محدود: يزيد اللوت بعد دورات خاسرة (1 أو 0)",
    "GRID_RECOVER_AFTER": "كم دورة خاسرة قبل ما يزيد اللوت درجة",
    "GRID_RECOVER_STEP": "كم يزيد اللوت بكل درجة (جمع، مو مضاعفة)",
    "GRID_RECOVER_MAX": "سقف لوت الاسترداد — ما يتعداه أبداً",
    "BE_ENABLED": "تأمين الصفقة على نقطة الدخول (1 أو 0)",
    "BE_TRIGGER_CASH": "الربح اللي يأمّن الصفقة على الدخول",
    "BE_LOCK_CASH": "الربح المضمون بعد التأمين",
    "BE_TRAIL_CASH": "كم يتبع الوقف خلف القمة بالدولار",
    "BE_FLOOR_CASH": "الربح اللي ما ينزل الوقف تحته بعد ما يعبره",
    "STREAM_ONLY": "يرفض القناة المدفوعة وينتظر المجانية (1 أو 0)",
    "STREAM_RETRY_SECS": "كم ثانية ينتظر قبل ما يعيد محاولة القناة المجانية",
    "BE_MIN_GAP": "هامش أمان فوق مسافة الوسيط",
    "SERVER_TRAIL": "وقف متحرك ينفّذه السيرفر بدل البوت (1 أو 0)",
    "BE_SOFT": "حراسة برمجية قبل ما ينفع الستوب (1 أو 0)",
    "BE_SOFT_EXIT": "الربح اللي عنده يغلقها بالحراسة البرمجية",
    "GRID_MAX_POSITIONS": "أقصى عدد صفقات شبكة مفتوحة بنفس الوقت",
    "GRID_ADD_STOP_PCT": "يوقف فتح مستويات عند هذي النسبة من حد الخسارة",
    "GRID_STOP_DIST": "وقف ثابت بالدولار على كل أمر جديد (0 = مطفي)",
    "GRID_EQUITY_BRAKE_PCT": "يوقف أي توسّع إذا نزل الحساب هذي النسبة تحت رصيده",
    "GRID_REFILL": "سدّ فجوات الشبكة تلقائياً (1 أو 0)",
    "GRID_GAP_FACTOR": "كم خطوة تعتبر فجوة تستاهل أمر جديد",
    "GRID_SIDE_HARVEST": "حصد كل جهة لحالها (1) أو المجموع (0)",
    "GRID_RELEASE_LOSERS": "ترك الخاسرة مفتوحة لك (1 أو 0)",
    "GRID_RELEASED_STEP": "كل كم دولار غطس ينبهك على صفقتك",
    "GRID_RELEASED_SUMMARY_MIN": "كل كم دقيقة يرسل متابعة صفقاتك",
    "GRID_MAX_LOSS": "حد خسارة الشبكة بالدولار (0 = نسبة)",
    "GRID_MAX_LOSS_PCT": "حد خسارة الشبكة كنسبة من الرصيد",
    "BOT_ACTIVE": "النظام شغّال (1) أو مطفي (0) — يبقى بعد إعادة التشغيل",
    "STOP_LOSS_DIST": "مسافة وقف الخسارة بالدولار",
    "TAKE_PROFIT_DIST": "مسافة الهدف بالدولار",
}
# Settings that are re-read while the bot runs, so changing them needs no restart.
# Everything else restarts. Add to this only with a line of proof that it is re-read.
# Exactly the keys that intel.refresh_keys() re-reads, which handle_setkey calls on
# every save. The first version of this list had seven entries; four of them were an
# assumption of mine that nothing checked, and all four are in fact read once at import.
# The audit now verifies every name here against the body of a refresh_keys(), so the
# list cannot drift back into wishful thinking.
LIVE_KEYS = {
    "ANTHROPIC_API_KEY",
    "FINNHUB_API_KEY",
    "CLAUDE_MODEL",
}

KEY_ALIASES = {
    "metaapi": "META_API_TOKEN", "token": "META_API_TOKEN", "meta": "META_API_TOKEN",
    "account": "ACCOUNT_ID", "acc": "ACCOUNT_ID", "id": "ACCOUNT_ID",
    "gold": "SYMBOL", "symbol": "SYMBOL", "asset": "SYMBOL",
    "claude": "ANTHROPIC_API_KEY", "anthropic": "ANTHROPIC_API_KEY",
    "news": "FINNHUB_API_KEY", "finnhub": "FINNHUB_API_KEY",
    "model": "CLAUDE_MODEL", "hour": "DAILY_TRADE_HOUR_UTC",
    "poll": "NEWS_POLL_MINUTES", "symbols": "EXTRA_SYMBOLS",
    "broker": "BROKER", "capkey": "CAPITAL_API_KEY", "capmail": "CAPITAL_EMAIL",
    "cappass": "CAPITAL_PASSWORD", "capdemo": "CAPITAL_DEMO", "capsize": "CAPITAL_TRADE_SIZE",
    "active": "BOT_ACTIVE", "system": "BOT_ACTIVE", "sl": "STOP_LOSS_DIST", "tp": "TAKE_PROFIT_DIST", "ipv4": "FORCE_IPV4", "break": "BREAK_ENABLED", "breaklot": "BREAK_LOT", "breaktf": "BREAK_TF", "breakedge": "BREAK_EDGE_PCT", "breakstop": "BREAK_STOP_PCT", "breakmin": "BREAK_MIN_RANGE", "breakmax": "BREAK_MAX_RANGE", "breaklosses": "BREAK_MAX_LOSSES", "breakexpiry": "BREAK_EXPIRY_MINS", "orderttl": "ORDER_TTL_SECS", "orderlot": "ORDER_LOT", "deaf": "LISTEN_DEAD_SECS", "branch": "UPDATE_BRANCH", "adoptsl": "ADOPT_STOP_DOLLARS", "risk": "RISK_ENABLED", "maxloss": "RISK_STOP_DOLLARS", "risksl": "RISK_STOP_DOLLARS", "maxpos": "RISK_MAX_POSITIONS", "maxlots": "RISK_MAX_LOTS_SYMBOL", "maxgroup": "RISK_MAX_LOTS_GROUP", "maxtotal": "RISK_MAX_LOTS_TOTAL", "maxdd": "RISK_FLOAT_DD_PCT", "maxday": "RISK_DAY_LOSS_PCT", "marginfloor": "RISK_MARGIN_FLOOR_PCT", "killcloses": "RISK_KILL_CLOSES", "killcancels": "RISK_KILL_CANCELS", "fixlate": "RISK_FIX_LATE", "sweep": "RISK_SWEEP", "groups": "RISK_GROUPS", "risktick": "RISK_TICK_SECS", "ledger": "LEDGER_ENABLED", "heartbeat": "HEARTBEAT_MINS", "pulse": "HEARTBEAT_MINS", "minbytes": "UPDATE_MIN_BYTES", "mintext": "UPDATE_MIN_TEXT_BYTES", "lean": "LEAN", "signal": "SIGNAL", "lot": "TRADE_LOT",
    # pct/trail/percent used to point at PULLBACK_PCT, which governs nothing now.
    # An alias that writes a value nobody reads is the exact failure this whole
    # session was spent on, so they point at the rule that is actually applied.
    "profit": "GIVEBACK_ARM_CASH", "arm": "GIVEBACK_ARM_CASH",
    "breakout": "BREAKOUT_DIST",
    "pct": "TRADE_GIVEBACK_PCT", "trail": "TRADE_GIVEBACK_PCT", "percent": "TRADE_GIVEBACK_PCT",
    "gridon": "GRID_ENABLED", "newsmax": "NEWS_MAX_ANALYSES_DAY",
    "gridlot": "GRID_BASE_LOT", "gridmax": "GRID_MAX_LOT", "gridlevels": "GRID_LEVELS",
    "gridstep": "GRID_STEP", "gridtp": "GRID_TP_CASH", "gridtpone": "GRID_TP_PER_TRADE", "gridtrail": "GRID_TRAIL_PCT", "gridtrailmin": "GRID_TRAIL_MIN", "be": "BE_TRIGGER_CASH", "beon": "BE_ENABLED", "belock": "BE_LOCK_CASH", "betrail": "BE_TRAIL_CASH", "befloor": "BE_FLOOR_CASH", "begap": "BE_MIN_GAP", "streamonly": "STREAM_ONLY", "streamwait": "STREAM_RETRY_SECS", "servertrail": "SERVER_TRAIL", "besoft": "BE_SOFT", "besoftexit": "BE_SOFT_EXIT",
    "rescue": "RESCUE_ENABLED", "rescuesteps": "RESCUE_STEPS",
    "rescuekeep": "RESCUE_RESERVE", "recenter": "GRID_RECENTER_STEPS", "giveback": "TRADE_GIVEBACK_PCT", "retrace": "TRADE_GIVEBACK_PCT",
    "befloorgap": "FLOOR_HEADROOM_CASH", "gridcontract": "GRID_CONTRACT", "contract": "GRID_CONTRACT", "gridstepmin": "GRID_STEP_MIN_PCT",
    "gridmaxpos": "GRID_MAX_POSITIONS", "gridaddstop": "GRID_ADD_STOP_PCT", "brake": "GRID_EQUITY_BRAKE_PCT", "gridstop": "GRID_STOP_DIST",
    "gridrefill": "GRID_REFILL", "gridgap": "GRID_GAP_FACTOR", "gridside": "GRID_SIDE_HARVEST",
    "half": "HALF_ENABLED", "halfdist": "HALF_DISTANCE", "halfmin": "HALF_MIN_LOT",
    "bias": "GRID_BIAS", "direction": "GRID_BIAS", "trend": "GRID_TREND", "gridtrend": "GRID_TREND", "trendsteps": "GRID_TREND_STEPS",
    "trendhold": "GRID_TREND_HOLD", "trendback": "GRID_TREND_RELEASE",
    "recover": "GRID_RECOVER", "recoverafter": "GRID_RECOVER_AFTER",
    "recoverstep": "GRID_RECOVER_STEP", "recovermax": "GRID_RECOVER_MAX",
    "gridkeep": "GRID_RELEASE_LOSERS", "gridstep2": "GRID_RELEASED_STEP",
    "gridwatch": "GRID_RELEASED_SUMMARY_MIN", "gridloss": "GRID_MAX_LOSS",
    "gridlosspct": "GRID_MAX_LOSS_PCT", "griddouble": "GRID_DOUBLE_EVERY",
    "hookmode": "HOOK_MODE", "hookport": "HOOK_PORT", "hookhost": "HOOK_HOST",
    "hooksecret": "HOOK_SECRET", "hookips": "HOOK_ALLOW_IPS", "hookon": "HOOK_ENABLED",
}
logging.basicConfig(
    format="%(asctime)s [%(levelname)s] %(message)s",
    level=logging.INFO,
    handlers=[logging.FileHandler(LOG_PATH), logging.StreamHandler()],
)
log = logging.getLogger("harvester")

try:
    import intel  # market intelligence layer (news, multi-timeframe TA, daily trade idea)
except Exception as _e:  # the trading engine must keep running even if intel is broken
    intel = None
    log.warning(f"intel module unavailable: {_e}")

try:
    import broker_paper  # virtual account on real prices: no broker, no KYC, no cost
except Exception as _e:
    broker_paper = None
    log.warning(f"broker_paper unavailable: {_e}")

try:
    import broker_capital  # free direct execution, no paid bridge
except Exception as _e:
    broker_capital = None
    log.warning(f"broker_capital unavailable: {_e}")
try:
    import broker_mt5     # the terminal on this machine: no quota, no bill, no bridge
except Exception as _e:
    broker_mt5 = None
    log.warning(f"broker_mt5 unavailable: {_e}")
try:
    import compare        # read two brokers side by side, trade on neither
except Exception as _e:
    compare = None
    log.warning(f"compare unavailable: {_e}")
try:
    import hedge          # the recovery order, with the cap the video has no equivalent of
except Exception as _e:
    hedge = None
    log.warning(f"hedge unavailable: {_e}")
try:
    import guardian       # the heartbeat the in-terminal expert watches
except Exception as _e:
    guardian = None
    log.warning(f"guardian unavailable: {_e}")

# How far a handed-over trade's stop goes when it has none. Widened at the time
# to clear whatever minimum the broker is quoting.
ADOPT_STOP_DOLLARS = float(os.environ.get("ADOPT_STOP_DOLLARS", "3"))
ENTRY_SAFETY_PATH = os.path.join(BASE_DIR, "entry_safety.py")
STUB_MARK = "IS_BOOTSTRAP_STUB"

# A last-resort stand-in, written to disk only when the real module is absent AND
# cannot be fetched. It is deliberately lopsided: everything that OPENS exposure
# fails closed, and everything that PROTECTS keeps working, because a bot that
# cannot guard the trades already open is more dangerous than one that cannot
# trade. It marks itself so the next start replaces it instead of trusting it.
_STUB = '''"""Bootstrap stand-in for entry_safety. Replaced on the next successful fetch."""
IS_BOOTSTRAP_STUB = True
MANUAL_MAGIC = 0


class EntryBlocked(RuntimeError):
    pass


def is_ours(position, magics, adopted=(), released=()):
    pid = str((position or {}).get("id"))
    if pid in {str(i) for i in (released or ())}:
        return False
    if pid in {str(i) for i in (adopted or ())}:
        return True
    return (position or {}).get("magic") in tuple(magics or ())


def owner_label(position, magics, adopted=(), released=()):
    pid = str((position or {}).get("id"))
    if pid in {str(i) for i in (released or ())}:
        return "released"
    if pid in {str(i) for i in (adopted or ())}:
        return "adopted"
    mg = (position or {}).get("magic")
    if mg in tuple(magics or ()):
        return "bot"
    return "manual" if mg in (MANUAL_MAGIC, None) else "foreign-ea"


def may_protect(position, magics, adopted=(), released=()):
    return is_ours(position, magics, adopted, released)


def may_close(position, magics, adopted=(), released=(), allowed=True):
    return bool(allowed) and is_ours(position, magics, adopted, released)


def needs_real_stop(position, trigger_cash, magics, adopted=(), released=()):
    if not is_ours(position, magics, adopted, released):
        return False
    try:
        if float((position or {}).get("unrealizedProfit", 0) or 0) < float(trigger_cash or 0):
            return False
        sl = (position or {}).get("stopLoss")
        return not (sl and float(sl))
    except (TypeError, ValueError):
        return True


def would_duplicate(price, is_buy, existing, tolerance):
    return True                       # cannot judge -> place nothing


def duplicate_report(existing, tolerance):
    return []


def reconcile(*a, **k):
    return {"vanished": [], "unexpected": [], "unprotected": [],
            "duplicates": [], "foreign": []}


def feed_is_stale(last_ok_ts, max_age_secs, now=None):
    return True


def entry_allowed(*a, **k):
    return False, "\u0646\u0633\u062e\u0629 \u0637\u0648\u0627\u0631\u0626 \u0645\u0646 \u0648\u062d\u062f\u0629 \u0627\u0644\u0623\u0645\u0627\u0646 \u2014 \u0645\u0627\u0643\u0648 \u0641\u062a\u062d \u0635\u0641\u0642\u0627\u062a"


def entry_lock_state(conn=None):
    return True, "\U0001f512 \u0648\u062d\u062f\u0629 \u0627\u0644\u0623\u0645\u0627\u0646 \u0646\u0627\u0642\u0635\u0629 \u2014 \u0646\u0633\u062e\u0629 \u0637\u0648\u0627\u0631\u0626: \u0627\u0644\u062d\u0631\u0627\u0633\u0629 \u0634\u063a\u0627\u0644\u0629 \u0648\u0627\u0644\u0641\u062a\u062d \u0645\u0642\u0641\u0648\u0644"


def require_entry_permission(**kwargs):
    raise EntryBlocked("entry_safety is a bootstrap stub: no new orders")
'''

ENTRY_SAFETY_STATE = "ok"


def ensure_entry_safety():
    """Make sure entry_safety.py exists before anything imports it.

    Returns "ok", "fetched" or "stub". Never raises: a bootstrap that can throw
    is a bootstrap that can brick the thing it was added to protect.
    """
    global ENTRY_SAFETY_STATE
    try:
        if os.path.exists(ENTRY_SAFETY_PATH):
            with open(ENTRY_SAFETY_PATH, encoding="utf-8", errors="replace") as f:
                if STUB_MARK not in f.read(2000):
                    ENTRY_SAFETY_STATE = "ok"
                    return ENTRY_SAFETY_STATE
        cmd = ["curl", "-fsSL", "--connect-timeout", "15", "--retry", "2",
               f"{RAW_BASE}/entry_safety.py", "-o", ENTRY_SAFETY_PATH + ".new"]
        if os.environ.get("FORCE_IPV4", "0") in ("1", "true", "yes"):
            cmd.insert(1, "-4")
        got = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
        tmp = ENTRY_SAFETY_PATH + ".new"
        if got.returncode == 0 and os.path.exists(tmp) and os.path.getsize(tmp) > 400:
            with open(tmp, encoding="utf-8", errors="replace") as f:
                body = f.read()
            if "def require_entry_permission" in body and STUB_MARK not in body:
                compile(body, tmp, "exec")          # never install something broken
                os.replace(tmp, ENTRY_SAFETY_PATH)
                ENTRY_SAFETY_STATE = "fetched"
                return ENTRY_SAFETY_STATE
        try:
            os.remove(tmp)
        except OSError:
            pass
    except Exception as e:                           # network, disk, anything
        log.warning(f"could not fetch entry_safety.py: {e}")
    if not os.path.exists(ENTRY_SAFETY_PATH):
        try:
            with open(ENTRY_SAFETY_PATH, "w", encoding="utf-8") as f:
                f.write(_STUB)
        except Exception as e:
            log.error(f"could not even write the entry_safety stub: {e}")
    ENTRY_SAFETY_STATE = "stub"
    return ENTRY_SAFETY_STATE


# Before ANY import that needs it - grid.py imports entry_safety too, and its
# import sits in a try/except that would swallow the failure and leave the bot
# running with no grid at all, which is a quieter disaster than the crash loop.
ensure_entry_safety()

try:
    import grid  # capped-martingale stop-order grid, its own magics, its own limits
except Exception as _e:
    grid = None
    log.warning(f"grid module unavailable: {_e}")

# entry_safety decides what the bot is allowed to TOUCH, so it must exist before
# anything imports it - and the one moment it is guaranteed NOT to exist is the
# upgrade that introduces it. The update is run by the code ALREADY on the server,
# whose CODE_FILES has six entries and no entry_safety.py. It downloads six files,
# compiles them (py_compile never executes an import, so a missing module passes),
# installs them, reports success, and restarts into ModuleNotFoundError - for ever,
# because the unit says Restart=always. No Telegram, no SSH, a live account.
# Simulated against a byte-identical copy of the server: that is exactly what
# happened. So this file repairs itself before importing anything that needs it.
import entry_safety as safety
from entry_safety import require_entry_permission

try:
    import order_desk                       # one conditional order, held by the broker
except Exception as _e:
    order_desk = None
    log.warning(f"order_desk unavailable: {_e}")

try:
    import range_break                      # two traps on the last hour's edges
except Exception as _e:
    range_break = None
    log.warning(f"range_break unavailable: {_e}")

try:
    # The loss cap, the exposure caps and the account switch. If this is missing the
    # bot does NOT fall back to trading without limits - every entry is refused until
    # it is back. A safety module that fails open is not a safety module.
    import risk
except Exception as _e:
    risk = None
    log.warning(f"risk module unavailable - entries will be refused: {_e}")

try:
    import ledger    # the append-only record of what was done and what it cost
except Exception as _e:
    ledger = None
    log.warning(f"ledger unavailable: {_e}")

try:
    import datafeed  # free prices, so analysis never keeps a billed account deployed
except Exception as _e:
    datafeed = None
    log.warning(f"datafeed module unavailable: {_e}")

bot = None
api_instance = None
account_instance = None
connection = None
# Read from the environment, not hardcoded. It used to be a plain True, so every restart
# switched the system back ON: /stop said "أطفيت النظام" and then exited, systemd brought
# the process back, and the anchor strategy was live again. The panel toggle had the same
# hole - and /update restarts too.
bot_active = os.environ.get("BOT_ACTIVE", "1") not in ("0", "false", "no")
chat_id_active = None
buy_anchor, sell_anchor = None, None
buy_waiting, sell_waiting = False, False
peak_buy_profit, peak_sell_profit = 0.0, 0.0
# Trades the user has taken over by attaching his own take profit in the platform.
handed_over_ids = set()
# Last seen state of every bot position, so a close done at the broker is noticed.
tracked_positions = {}
hook_last, hook_count = None, 0
# Peak profit per open position: the harvest trails each trade on its own.
# Reconnects are routine; announcing each one is noise.
last_connect_note = 0.0
hook_bound_port = None
total_profit = 0.0
buy_count, sell_count = 0, 0
last_price_ok = 0.0
saver_sleeping = False
slept_at = None
wake_until = 0.0
last_connection_error = ""
exec_mode = DEFAULT_EXEC_MODE   # "fast" = account stays hot, orders are instant; "save" = cheapest
session_until = 0.0             # temporary fast window started from Telegram
analysis_lock = asyncio.Lock()


def load_exec_mode():
    global exec_mode
    exec_mode = load_saver_state().get("mode", DEFAULT_EXEC_MODE)


def load_chat_id():
    global chat_id_active
    env_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if env_id:
        chat_id_active = int(env_id)
        return
    try:
        with open(CHAT_ID_PATH) as f:
            chat_id_active = int(f.read().strip())
    except Exception:
        pass


def remember_chat_id(cid):
    global chat_id_active
    if cid and cid != chat_id_active:
        chat_id_active = cid
        try:
            with open(CHAT_ID_PATH, "w") as f:
                f.write(str(cid))
        except Exception as e:
            log.warning(f"could not persist chat id: {e}")


def is_owner(cid):
    """The first chat that ever talked to the bot owns it; later chats are ignored."""
    return chat_id_active is None or cid == chat_id_active


def write_env_value(key, value):
    """Insert or replace KEY=VALUE in .env (systemd EnvironmentFile) and in this process."""
    lines, replaced = [], False
    if os.path.exists(ENV_PATH):
        with open(ENV_PATH) as f:
            for line in f.read().splitlines():
                if line.split("=", 1)[0].strip() == key:
                    # systemd reads the LAST assignment, so a leftover duplicate below would
                    # silently win and the new value would never take effect. Drop the extras.
                    if replaced:
                        continue
                    lines.append(f"{key}={value}")
                    replaced = True
                else:
                    lines.append(line)
    if not replaced:
        lines.append(f"{key}={value}")
    tmp = ENV_PATH + ".tmp"
    with open(tmp, "w") as f:
        f.write("\n".join(lines).rstrip() + "\n")
    os.replace(tmp, ENV_PATH)
    os.chmod(ENV_PATH, 0o600)
    os.environ[key] = value


async def validate_metaapi_token(candidate, account_id=None):
    """Prove a new MetaApi token really opens this account before it replaces the old one."""
    account_id = account_id if account_id is not None else ACCOUNT_ID
    probe = MetaApi(token=candidate)
    try:
        acct = await asyncio.wait_for(probe.metatrader_account_api.get_account(account_id), timeout=30.0)
        return None, getattr(acct, "state", "?")
    except Exception as e:
        return str(e), None
    finally:
        try:
            await asyncio.wait_for(probe.close(), timeout=5.0)
        except Exception:
            pass


async def list_metaapi_accounts(token):
    """Every trading account this token can open.

    Changing broker means a new account ID, and copying that ID off the MetaApi site on a
    phone is exactly where this setup used to stall. The token already knows the answer,
    so ask it instead of asking the user.
    """
    probe = MetaApi(token=token)
    try:
        accounts = await asyncio.wait_for(
            probe.metatrader_account_api.get_accounts_with_infinite_scroll_pagination(), timeout=45.0)
        return None, [{
            "id": a.id,
            "name": getattr(a, "name", "") or "",
            "state": getattr(a, "state", "?"),
            "server": getattr(a, "server", "") or "",
            "login": getattr(a, "login", "") or "",
        } for a in accounts]
    except Exception as e:
        return str(e), []
    finally:
        try:
            await asyncio.wait_for(probe.close(), timeout=5.0)
        except Exception:
            pass


def accounts_block(accounts):
    """Render discovered accounts so the user can tap-copy the one he wants."""
    out = []
    for a in accounts:
        label = a["name"] or a["login"] or "حساب"
        out.append(f"• *{label}* — `{a['server']}`\n  `/setkey account {a['id']}`")
    return "\n".join(out)


ACCOUNT_STATE_AR = {
    "UNDEPLOYED": "مطفي عند MetaApi",
    "DEPLOYING": "قيد التجهيز الآن",
    "DEPLOYED": "مجهّز وشغال",
    "UNDEPLOYING": "يُطفأ الآن",
    "DRAFT": "ناقص إعدادات عند MetaApi",
}
BROKER_LINK_AR = {
    "CONNECTED": "✅ متصل بالوسيط",
    "DISCONNECTED": "❌ غير متصل بالوسيط",
    "DISCONNECTED_FROM_BROKER": "❌ الوسيط رافض الدخول — تأكد من رقم الحساب وكلمة السر والسيرفر",
}


async def metaapi_account_line():
    """What MetaApi itself says about the account.

    When the bot cannot connect, the only question that matters is whether the account is
    still waking up or whether the broker is refusing it. Those need very different answers
    from the user, and the timeout message alone does not tell them apart.
    """
    token = os.environ.get("META_API_TOKEN", "")
    if not token or not ACCOUNT_ID:
        return None
    probe = MetaApi(token=token)
    try:
        acct = await asyncio.wait_for(probe.metatrader_account_api.get_account(ACCOUNT_ID), timeout=30.0)
        state = getattr(acct, "state", "?")
        status = getattr(acct, "connection_status", "?")
        return (f"• حالة الحساب: `{state}` — {ACCOUNT_STATE_AR.get(state, state)}\n"
                f"• الربط بالوسيط: {BROKER_LINK_AR.get(status, status)}")
    except Exception as e:
        return f"• ما كدرت أقرأ حالة الحساب: `{str(e)[:150]}`"
    finally:
        try:
            await asyncio.wait_for(probe.close(), timeout=5.0)
        except Exception:
            pass


async def broker_check():
    """One place that answers 'is the bot actually able to trade right now?'"""
    lines = [f"🔎 *فحص الاتصال* — المنصة: `{BROKER}`"]
    if connection is None:
        # A restart takes a few seconds to reconnect, and /check sent inside that window
        # answered with a hard X one line under "تم الاتصال بنجاح". That reads like a
        # failure when it is just the handshake still running, so say which it is.
        booting = (time.time() - started_at) < BOOT_GRACE_SECS and not last_connection_error
        if booting:
            lines.append("⏳ جاري الاتصال — البوت لسه يشبّك بعد إعادة التشغيل.\n"
                         "أرسل `/check` بعد لحظات.")
        else:
            lines.append("❌ ماكو اتصال حالياً.")
        if last_connection_error:
            # the MetaApi billing advice only makes sense while MetaApi is the platform
            hint = billing_hint(last_connection_error) if BROKER == "metaapi" else None
            lines.append(hint or f"آخر خطأ: `{last_connection_error[:250]}`")
        elif BROKER == "capital" and (broker_capital is None or not broker_capital.configured()):
            lines.append("لسه ما ربطت الحساب. أرسل:\n`/capital <مفتاح> <إيميل> <كلمة سر>`")
        elif saver_sleeping:
            lines.append("😴 الحساب نائم لتوفير الكلفة — أي زر تداول يرجّعه.")
        if BROKER == "metaapi":
            state_line = await metaapi_account_line()
            if state_line:
                lines.append(state_line)
                if "DEPLOYING" in state_line:
                    lines.append("⏳ خليه يكمّل التجهيز — ممكن ياخذ لحد ١٠ دقائق بأول مرة.")
        return "\n".join(lines)
    # Each read on its own. They used to share one try, so a single throttled call -
    # getAccountInformation, which MetaApi meters separately - hid the price, the
    # positions and the connection mode behind one error, and the real question
    # ("is anything working?") went unanswered.
    async def _read(what, coro, default=None):
        try:
            return await asyncio.wait_for(coro, timeout=10), None
        except Exception as e:
            return default, f"{what}: {str(e)[:160]}"

    acc, e1 = await _read("الرصيد", connection.get_account_information(), {})
    price, e2 = await _read("السعر", connection.get_symbol_price(symbol=SYMBOL), {})
    pos, e3 = await _read("الصفقات", connection.get_positions(), [])
    read_errors = [e for e in (e1, e2, e3) if e]
    lines.append("📡 القراءة: " + ("*بث مباشر* — مجانية ✅" if reads_are_free()
                 else "*استعلام مدفوع* — محدودة بحصة ⚠️"))
    lines.append(price_source_line())
    if grid is not None and grid.server_trail():
        lines.append("🔐 الحراسة: *عند السيرفر* — تشتغل حتى لو البوت مطفي")
    if stream_fails:
        lines.append(f"• حاولت أفتح القناة المجانية `{stream_fails}` مرة وما نجحت بعد"
                     + (" — أعيد المحاولة كل "
                        f"`{STREAM_RETRY_SECS/60:.0f}` دقيقة" if STREAM_ONLY else ""))
    if read_errors:
        lines.append("⚠️ *بعض القراءات فشلت:*")
        for e in read_errors:
            lines.append(f"• {e}")
        if any(grid is not None and grid.is_quota_error(e) for e in read_errors):
            lines.append("• 💡 حصة MetaApi انتهت. تتجدد على نافذة 6 ساعات متحركة.")
            lines.append("• البوت وقّف استعلاماته حتى ما يطوّل الانتظار — كل طلب مرفوض "
                         "يحسب عليك بعد.")
            lines.append("• ويجرّب البث المجاني كل ربع ساعة؛ أول ما ينجح تخلص المشكلة "
                         "نهائياً.")
    if grid is not None:
        note = grid.quota_note()
        if note:
            lines.append(note)
    if len(read_errors) == 3:
        # Saying "the connection works" over three None values is worse than useless:
        # it sends the user looking for a trading problem that does not exist.
        lines.append("❌ *ما كدرت أقرأ ولا شي من الوسيط* — ماكو أرقام أعرضها.")
        lines.append("• الصفقات المفتوحة بأمان عند الوسيط، بس أنا ما أشوفها الآن.")
        lines.append("• لو تريد تأمين فوري، حط ستوب يدوي من MT5 — أحترمه وما ألمسه.")
        if datafeed:
            lines.append(f"• {datafeed.calibration_line(SYMBOL)}")
        return "\n".join(lines)
    try:
        ours = [p for p in pos if p.get("magic") in (MAGIC_BUY, MAGIC_SELL)]
        gridded = [p for p in pos if grid is not None and p.get("magic") in grid.MAGICS]
        floating = round(float(acc.get("equity", 0) or 0) - float(acc.get("balance", 0) or 0), 2)
        lines += [
            "✅ الاتصال شغال",
            f"• الرصيد: `{acc.get('balance')} {acc.get('currency','')}` | السيولة: `{acc.get('equity')}`",
            f"• الربح/الخسارة العائمة: `{floating}$`",
            f"• السعر: bid `{price.get('bid')}` / ask `{price.get('ask')}`",
            f"• صفقات مفتوحة: `{len(pos)}` منها `{len(ours)}` ارتكاز و`{len(gridded)}` شبكة"
            + (f" — `{sum(1 for p in ours if user_took_over(p))}` سلّمتها لك" if any(user_took_over(p) for p in ours) else ""),
            f"• الوضع: {mode_label()}",
            f"• قاعدة الحصاد: يغلق إذا رجع {trail_rule_line()}",
        ]
        guarded = sum(1 for p in ours if has_stop_loss(p) and not user_took_over(p))
        if guarded:
            lines.append(f"• `{guarded}` صفقة عليها ستوب لوز منك — لسه تحت إدارتي عادي 🛡")
        if datafeed:
            lines.append(f"• {datafeed.calibration_line(SYMBOL)}")
        if intel:
            lines.append(f"• Claude: {'✅' if intel.claude_ready() else '❌ غير مضبوط'}")
    except Exception as e:
        lines.append(f"⚠️ الاتصال موجود بس الاستعلام فشل: `{str(e)[:250]}`")
    return "\n".join(lines)


async def handle_go_live():
    """/live — one command that puts the bot back on automatic execution through MetaApi.

    Switching broker used to mean editing .env over SSH: new account ID, new symbol name,
    SIGNAL off, BROKER back to metaapi. All of that is decided here from the token itself.
    """
    token = os.environ.get("META_API_TOKEN", "")
    if not token:
        await send_long("🔑 ناقص توكن MetaApi.\nأرسل: `/setkey metaapi <التوكن>`\n"
                        "وأنا أجيب رقم الحساب لوحدي بعدها.", markup=keyboard())
        return
    await send_long("⏳ أتأكد من الحساب قبل ما أحوّل للتنفيذ الآلي...")
    err, accounts = await list_metaapi_accounts(token)
    if err:
        await send_long(f"❌ ما كدرت أوصل MetaApi: `{err[:300]}`\n\n"
                        "إذا التوكن قديم أرسل: `/setkey metaapi <التوكن الجديد>`", markup=keyboard())
        return
    if not accounts:
        await send_long("⚠️ التوكن شغال بس ماكو أي حساب تداول مربوط بيه.\n"
                        "افتح MetaApi ← Accounts ← Add account واربط حساب MT5 الجديد، ثم أرسل /live.",
                        markup=keyboard())
        return
    chosen = next((a for a in accounts if a["id"] == ACCOUNT_ID), None)
    if chosen is None and len(accounts) == 1:
        chosen = accounts[0]
    if chosen is None:
        await send_long(f"عندك `{len(accounts)}` حسابات — اختر واحد وأرسل سطره، وبعدها أرسل /live:\n\n"
                        + accounts_block(accounts), markup=keyboard())
        return
    write_env_value("ACCOUNT_ID", chosen["id"])
    write_env_value("SIGNAL", "0")
    write_env_value("BROKER", "metaapi")
    label = chosen["name"] or chosen["login"] or chosen["id"]
    await send_long(
        "⚡ *رجعنا للتنفيذ الآلي*\n\n"
        f"• الحساب: *{label}* (`{chosen['server']}`)\n"
        f"• حالته: `{chosen['state']}`\n"
        f"• اللوت: `{TRADE_LOT}`\n"
        f"• أداة الذهب: `{SYMBOL}`\n\n"
        "البوت يفتح ويغلق الصفقات بنفسه من الآن — ما تحتاج تلمس المنصة.\n"
        "إذا اسم أداة الذهب مختلف عند وسيطك الجديد، أرسل `/gold` بعد ما يرجع وأنا أضبطه.\n\n"
        "♻️ أعيد التشغيل الآن...")
    os._exit(0)


GOLD_CROSSES = ("EUR", "GBP", "AUD", "JPY", "CHF", "CNH", "SGD", "HKD", "CAD", "NZD")


# What to look for when the owner names an instrument. Brokers spell these a dozen ways,
# so each entry is a list of substrings; `avoid` throws out the crosses of the same metal
# or coin (XAUEUR is gold, but not the gold we trade; BTCEUR likewise).
ASSET_HUNT = {
    "gold":  {"want": ("XAU", "GOLD"), "avoid": GOLD_CROSSES, "ar": "الذهب"},
    "btc":   {"want": ("BTC", "BITCOIN", "XBT"), "avoid": ("EUR", "GBP", "JPY", "AUD", "CHF"),
              "ar": "البيتكوين"},
    "eth":   {"want": ("ETH", "ETHEREUM"), "avoid": ("EUR", "GBP", "JPY"), "ar": "الإيثيريوم"},
    "silver": {"want": ("XAG", "SILVER"), "avoid": GOLD_CROSSES, "ar": "الفضة"},
}
ASSET_WORDS = {"gold": "gold", "ذهب": "gold", "xau": "gold",
               "btc": "btc", "bitcoin": "btc", "بيتكوين": "btc", "بتكوين": "btc",
               "eth": "eth", "ethereum": "eth", "إيثيريوم": "eth", "ايثيريوم": "eth",
               "silver": "silver", "فضة": "silver", "xag": "silver"}


def pick_symbol(which, symbols, prefix=""):
    """Which of the account's symbol names is the instrument `which`, or (None, why).

    Lifted out of /asset so that /order resolves a name the same way. It used to live
    inside that command, which meant a second command wanting the same answer had to
    copy it - and a copied rule is how this project lost three weeks. Pure: it is given
    the account's list and returns a choice, so a test can hand it any broker's naming.

    `prefix` is the command the owner should send to act on a name it offers. /asset
    passes its own, because tapping `/asset BTCUSD` goes down the path that also sets
    the lot size and the step for that instrument, while a bare name invites
    `/setkey symbol`, which skips both and leaves bitcoin running on gold's
    hundred-ounce contract. A suggestion that leads to the wrong command is worse
    than no suggestion.
    """
    hunt = ASSET_HUNT.get(which)
    if hunt is None:
        return None, f"ما أعرف أداة اسمها `{which}`"
    matches = [x for x in symbols if any(w in x.upper() for w in hunt["want"])]
    if not matches:
        # "Not found" with nothing else is a dead end. Show what the account actually
        # carries that is even vaguely related, so he can pick a name instead of
        # guessing whether the broker offers it at all.
        near = [x for x in symbols if any(k in x.upper() for k in
                ("BTC", "ETH", "CRYPTO", "COIN", "XAU", "XAG", "GOLD", "SILVER"))][:15]
        hint = ("\n\nالموجود بحسابك من هذا النوع:\n"
                + "\n".join(f"• `{prefix}{x}`" for x in near)) if near else \
               f"\n\nعدد أدوات حسابك `{len(symbols)}` وماكو ولا وحدة قريبة من هذا النوع."
        return None, (f"ما لكيت أداة {hunt['ar']} بهذا الحساب — "
                      f"يعني وسيطك ما يوفرها على الأغلب.{hint}")

    def _stripped(name):
        up = name.upper()
        for w in hunt["want"]:
            up = up.replace(w, "")
        return up

    # XAUEUR and BTCEUR are the same asset against another currency, not the one traded.
    best = [x for x in matches if not any(c in _stripped(x) for c in hunt["avoid"])] or matches
    # BTC against USD is the one being asked for. An account also lists BTCETH, BTCLTC,
    # BTCXAU and friends - every one of them bitcoin, none of them the instrument.
    usd = [x for x in best if _stripped(x) in ("USD", "USDT", "USDC")]
    if len(usd) == 1:
        best = usd
    if len(best) > 1:
        return None, ("لكيت أكثر من أداة " + hunt["ar"] + " — اختر واحدة وأرسل سطرها:\n\n"
                      + "\n".join(f"• `{prefix}{x}`" for x in best[:12]))
    return best[0], ""


async def resolve_symbol(word):
    """A word from the owner -> a name his broker actually quotes, or (None, why).

    Empty means the instrument the bot itself trades. A name the broker lists is taken
    as given. A word this does not know is REFUSED: it does not fall back to gold,
    because an order sized for gold and sent on bitcoin is a hundredfold mistake, and
    silently picking the default is how /asset once reported a switch that never
    happened.
    """
    global symbols_cache
    word = str(word or "").strip()
    if not word:
        return SYMBOL, ""
    if connection is None:
        return None, "ماكو اتصال بالوسيط"
    if not hasattr(connection, "get_symbols"):
        return None, "هذا الوسيط ما يعطي قائمة أدوات"
    try:
        symbols = list(symbols_cache) if symbols_cache else list(
            await asyncio.wait_for(connection.get_symbols(), timeout=30) or [])
    except Exception as e:
        return None, f"ما كدرت أجيب قائمة الأدوات: `{str(e)[:150]}`"
    symbols_cache = list(symbols)
    up = word.upper()
    exact = [x for x in symbols if x.upper() == up]
    if exact:
        return exact[0], ""
    which = ASSET_WORDS.get(word.lower())
    if which is None:
        opts = " · ".join(f"`{k}`" for k in ASSET_WORDS if k.isascii())
        return None, (f"ما أعرف أداة اسمها `{word}` وما راح أخمّن.\n"
                      f"المعروف: {opts}\nأو اكتب اسمها عند وسيطك بالضبط.")
    return pick_symbol(which, symbols, prefix="/asset ")


async def handle_gold_symbol(arg=""):
    """/gold or /asset <name> — ask the broker what this instrument is called here.

    `global` goes at the top, before any read of the name. Placed lower it is a
    SyntaxError that ast.parse happily accepts and only compile() catches - which is
    why every check in this project uses compile(), and why it is written here first.
    """
    global symbols_cache
    if connection is None:
        await send_long("ماكو اتصال بالحساب حالياً — أرسل /check وشوف السبب.", markup=keyboard())
        return
    if not hasattr(connection, "get_symbols"):
        await send_long("هذا الأمر يشتغل بوضع MetaApi فقط. أرسل /live أول.", markup=keyboard())
        return
    word = str(arg).strip().lower().lstrip("/")
    # Defaulting an unrecognised word to gold was the silent failure that cost him an
    # evening: "/asset <anything I do not know>" hunted GOLD, found GOLD, and answered
    # "already correct" - a success message for a switch that never happened. A word
    # this does not know is now a refusal, never a substitution.
    if not word:
        opts = " · ".join(f"`/asset {k}`" for k in ASSET_HUNT)
        await send_long(f"{whoami_line()}\n\nتريد تبدّلها؟ {opts}", markup=keyboard())
        return
    which = ASSET_WORDS.get(word)
    if which is None:
        # An exact broker symbol is a perfectly good answer to "which instrument" -
        # it is what the chooser above hands back. Taking it here keeps the lot size
        # and step setup on the path; /setkey symbol would skip both and leave
        # bitcoin running on gold's 100-ounce contract.
        guess = str(arg).strip().upper()
        if any(x.upper() == guess for x in (symbols_cache or [])) or _looks_like_symbol(guess):
            for name, spec in ASSET_HUNT.items():
                if any(w in guess for w in spec["want"]):
                    which = name
                    break
    if which is None:
        opts = " · ".join(f"`/asset {k}`" for k in ASSET_HUNT)
        await send_long(f"⚠️ ما أعرف أداة اسمها `{arg}` — وما راح أخمّن.\n"
                        f"المتاح: {opts}\n"
                        f"وإذا تعرف اسمها عند وسيطك بالضبط: `/setkey symbol <الاسم>`",
                        markup=keyboard())
        return
    hunt = ASSET_HUNT[which]
    await send_long(f"⏳ أدوّر على أداة {hunt['ar']} بحسابك...")
    try:
        symbols = await asyncio.wait_for(connection.get_symbols(), timeout=30)
    except Exception as e:
        await send_long(f"⚠️ ما كدرت أجيب قائمة الأدوات: `{str(e)[:250]}`", markup=keyboard())
        return
    symbols_cache = list(symbols)
    exact = [x for x in symbols if x.upper() == str(arg).strip().upper()]
    if exact:
        found = exact[0]
    else:
        found, why = pick_symbol(which, symbols, prefix="/asset ")
        if found is None:
            await send_long(f"⚠️ {why}", markup=keyboard())
            return
    try:  # a name that does not quote is the wrong name, however right it looks
        price = await asyncio.wait_for(connection.get_symbol_price(symbol=found), timeout=15)
    except Exception as e:
        await send_long(f"⚠️ لكيت `{found}` بس ما طلّع سعر: `{str(e)[:200]}`", markup=keyboard())
        return
    if found == SYMBOL:
        await send_long(f"✅ اسم أداة {hunt['ar']} صحيح أصلاً: `{SYMBOL}` — "
                        f"السعر `{price.get('bid')}`.", markup=keyboard())
        return
    write_env_value("SYMBOL", found)
    # Switching instrument changes what a lot IS and what a sane step is. The first
    # version only corrected these on the way TO crypto, so coming back to gold left
    # bitcoin's contract size of 1 and its $33 step in place - every margin check,
    # cash target and stop distance wrong by a hundredfold, silently. The fix is to
    # stop special-casing a direction and ask the BROKER what this instrument is.
    extra, bid = "", float(price.get("bid") or 0)
    spec = {}
    try:
        if hasattr(connection, "get_symbol_specification"):
            spec = await asyncio.wait_for(
                connection.get_symbol_specification(found), timeout=8.0) or {}
    except Exception as e:
        log.warning(f"could not read the specification for {found}: {e}")

    cs = float(spec.get("contractSize", 0) or 0)
    if cs > 0:
        write_env_value("GRID_CONTRACT", f"{cs:g}")
        extra += f"\n• حجم العقد من الوسيط: `{cs:g}` وحدة باللوت"
    if bid:
        nice = round(bid * 0.05 / 100.0, 2)
        write_env_value("GRID_STEP", f"{nice:g}")
        extra += f"\n• الخطوة `{nice:g}$` (نصف بالألف من السعر — نفس نسبة إعداد الذهب)"
    mn = float(spec.get("minVolume", 0) or 0)
    if mn > 0:
        try:
            lot = float(os.environ.get("GRID_BASE_LOT", "0.02") or 0.02)
        except ValueError:
            lot = 0.02
        if lot < mn:
            write_env_value("GRID_BASE_LOT", f"{mn:g}")
            write_env_value("GRID_MAX_LOT", f"{mn:g}")
            extra += f"\n• رفعت اللوت لـ`{mn:g}` — أقل لوت يقبله الوسيط هنا"

    # A hard stop is a price distance, and one carried over from another instrument is
    # meaningless: $1 is a sane stop on gold and sits inside the spread on bitcoin,
    # where the broker rejects every order that carries it.
    try:
        had = float(os.environ.get("GRID_STOP_DIST", "0") or 0)
    except ValueError:
        had = 0.0
    if had > 0:
        write_env_value("GRID_STOP_DIST", "0")
        extra += (f"\n• وألغيت الوقف الثابت (`{had:g}$`) — مسافة سعر من أداة ثانية "
                  f"ما لها معنى هنا")
    extra += "\n⚠️ شوف `/grid` قبل `/grid on` — راح يبيّن كل إعداد بالحركة الحقيقية"
    await send_long(f"✅ أداة {hunt['ar']} عند وسيطك اسمها `{found}` "
                    f"(السعر `{price.get('bid')}`) — ضبطتها.{extra}\n"
                    "♻️ أعيد التشغيل الآن...")
    os._exit(0)


async def handle_capital_setup(text, chat_id, message_id):
    """/capital <api_key> <email> <password> - verify, self-configure, switch over, restart."""
    parts = text.split()
    if len(parts) < 4:
        await send_long("الصيغة:\n`/capital <المفتاح> <الإيميل> <كلمة سر الـ API>`\n\n"
                        "المفتاح من capital.com ← Settings ← API integrations.")
        return
    api_key, email, password = parts[1], parts[2], " ".join(parts[3:])
    try:  # the credentials must not survive in the chat, whatever happens next
        await asyncio.wait_for(bot.delete_message(chat_id=chat_id, message_id=message_id), timeout=5.0)
    except Exception as e:
        log.warning(f"could not delete credentials message: {e}")

    if broker_capital is None:
        await send_long("⚠️ وحدة Capital.com غير موجودة. أرسل /update أولاً.")
        return

    await send_long("⏳ أفحص الحساب وأضبط كل شي تلقائياً...")
    os.environ.update({"CAPITAL_API_KEY": api_key, "CAPITAL_EMAIL": email,
                       "CAPITAL_PASSWORD": password, "CAPITAL_DEMO": os.environ.get("CAPITAL_DEMO", "1")})
    broker_capital.refresh_keys()

    probe = broker_capital.CapitalBroker()
    try:
        await asyncio.wait_for(probe.connect(), timeout=45)
        acc = await probe.get_account_information()
        price = await probe.get_symbol_price()
        rules = await probe.dealing_rules()
        candles = await probe.get_candles(SYMBOL, "15m", 50)
    except Exception as e:
        await send_long(f"❌ ما نجح الاتصال، وما غيّرت شي.\n`{str(e)[:400]}`\n\n"
                        "تأكد من: المفتاح، الإيميل، وكلمة سر الـ API (مو كلمة سر الدخول).", markup=keyboard())
        return
    finally:
        try:
            await probe.close()
        except Exception:
            pass

    size = max(rules["min_size"], 0.0) or 1.0
    for key, value in (("CAPITAL_API_KEY", api_key), ("CAPITAL_EMAIL", email),
                       ("CAPITAL_PASSWORD", password), ("CAPITAL_EPIC", rules["epic"]),
                       ("CAPITAL_TRADE_SIZE", str(size)), ("CAPITAL_DEMO", os.environ.get("CAPITAL_DEMO", "1")),
                       ("BROKER", "capital")):
        write_env_value(key, value)

    demo = os.environ.get("CAPITAL_DEMO", "1") not in ("0", "false", "no")
    await send_long(
        f"✅ *تم الربط بنجاح* ({'حساب تجريبي' if demo else 'حساب حقيقي'})\n\n"
        f"• الأداة: `{rules['epic']}` — {rules['name']}\n"
        f"• الرصيد: `{acc['balance']} {acc['currency']}` | السيولة: `{acc['equity']}`\n"
        f"• السعر الآن: bid `{price['bid']}` / ask `{price['ask']}`\n"
        f"• الشموع: `{len(candles)}` شمعة ١٥ دقيقة ✓\n"
        f"• حجم الصفقة: `{size}` (الحد الأدنى المسموح، ضبطته تلقائياً)\n"
        + (f"• أقل مسافة ستوب مسموحة: `{rules['min_stop_distance']}`\n" if rules.get("min_stop_distance") else "")
        + "\n♻️ أعيد التشغيل الآن على Capital.com — انتظر رسالة تأكيد الاتصال.")
    os._exit(0)


async def handle_setkey(text, chat_id, message_id):
    parts = text.split(maxsplit=2)
    if len(parts) < 3:
        await send_long("الصيغة: `/setkey claude sk-ant-...`\nأو: `/setkey news <finnhub_key>`")
        return
    name, value = parts[1].strip().lower(), parts[2].strip()
    key = KEY_ALIASES.get(name, name.upper())
    if key not in SETTABLE_KEYS:
        await send_long("مفتاح غير معروف. المسموح: " + "، ".join(sorted(KEY_ALIASES)))
        return
    # Telegram sends a multi-line paste as ONE message, so "/setkey gridmax 0.02" with
    # "/grid rearm" underneath arrived as the single value "0.02\n/grid rearm" and was
    # rejected as invalid - which reads like the LOT was refused, not the paste. Take the
    # first line and say what happened to the rest. Never run the extra lines: a command
    # the user did not mean to send twice is worse than one they have to resend.
    extra = ""
    if "\n" in value:
        value, _, rest = value.partition("\n")
        value = value.strip()
        rest = rest.strip()
        if rest:
            extra = ("\n\n⚠️ أخذت السطر الأول بس. باقي الرسالة ما نفّذتها:\n"
                     f"`{rest.splitlines()[0][:80]}`\nأرسلها برسالة منفصلة.")
    if not value:
        await send_long("القيمة غير صالحة.")
        return

    async def forget_message():
        try:  # delete the message so the secret does not linger in the chat history
            await asyncio.wait_for(bot.delete_message(chat_id=chat_id, message_id=message_id), timeout=5.0)
        except Exception as e:
            log.warning(f"could not delete key message: {e}")

    if key == "META_API_TOKEN":
        await send_long("⏳ أفحص التوكن الجديد وأدوّر على حساباتك قبل ما أستبدل القديم...")
        err, accounts = await list_metaapi_accounts(value)
        if err:
            await forget_message()
            await send_long(f"❌ التوكن الجديد ما اشتغل، خليت القديم مثل ما هو.\n`{err[:300]}`", markup=keyboard())
            return
        if not accounts:
            await forget_message()
            await send_long("⚠️ التوكن صحيح بس ماكو أي حساب تداول مربوط بيه.\n"
                            "افتح MetaApi ← Accounts ← Add account واربط حساب MT5، ثم أعد الأمر.",
                            markup=keyboard())
            return
        try:
            shutil.copy2(ENV_PATH, ENV_PATH + ".bak")
        except Exception as e:
            log.warning(f"env backup failed: {e}")
        write_env_value(key, value)
        await forget_message()
        # A new broker means a new account ID. Pick it automatically when the answer is
        # unambiguous, and only ask when the token really does open more than one account.
        chosen = next((a for a in accounts if a["id"] == ACCOUNT_ID), None)
        if chosen is None and len(accounts) == 1:
            chosen = accounts[0]
        if chosen is None:
            await send_long(
                "✅ التوكن صحيح وانحفظ.\n\n"
                f"لكن عندك `{len(accounts)}` حسابات — اختر واحد وأرسل سطره:\n\n"
                + accounts_block(accounts), markup=keyboard())
            return
        write_env_value("ACCOUNT_ID", chosen["id"])
        label = chosen["name"] or chosen["login"] or chosen["id"]
        await send_long(
            f"✅ التوكن صحيح وانحفظ، وربطته بحسابك *{label}* (`{chosen['server']}`).\n"
            f"حالة الحساب: `{chosen['state']}`\n"
            "♻️ أعيد التشغيل الآن.\n\n"
            "🔒 بعد ما يرجع البوت ويكتب لك ✅ تم الاتصال، امسح التوكن القديم من لوحة MetaApi.")
        os._exit(0)

    try:
        write_env_value(key, value)
        if intel is not None:
            intel.refresh_keys()
        if broker_capital is not None:
            broker_capital.refresh_keys()
    except Exception as e:
        await send_long(f"⚠️ فشل الحفظ: `{e}`")
        return
    await forget_message()
    # These are read once at import into module-level constants, so writing .env alone would
    # save the value and change nothing until the next restart. Restart now instead.
    # Inverted on purpose. This used to be a list of what DOES restart, and every new
    # setting read at import had to be remembered into it - HOOK_*, BOT_ACTIVE,
    # SERVER_TRAIL and others were all missed, so /setkey wrote the value, answered
    # "تم", and changed nothing at all. The default is now "restart", and the exceptions
    # are the handful of keys something genuinely re-reads while running. A needless
    # restart costs two seconds; a missed one is a setting that silently does nothing.
    if key not in LIVE_KEYS:
        await send_long(f"🔁 تم ضبط *{SETTABLE_KEYS[key]}* على `{value}`. "
                        f"أعيد التشغيل الآن...{extra}")
        await asyncio.sleep(1.5 if extra else 0)   # let the warning land before the exit
        os._exit(0)
    status = intel.keys_status() if intel is not None else ""
    await send_long(f"✅ تم حفظ *{SETTABLE_KEYS[key]}* وحذف الرسالة.{extra}\n\n{status}",
                    markup=keyboard())


CODE_FILES = ("range_harvester.py", "intel.py", "datafeed.py", "broker_capital.py",
              "broker_paper.py", "grid.py", "entry_safety.py", "range_break.py",
              "backtest_break.py", "order_desk.py", "risk.py", "ledger.py",
              "broker_mt5.py", "compare.py", "hedge.py", "guardian.py")


BACKUP_DIR = os.path.join(BASE_DIR, ".backup")
MIN_FILE_BYTES = int(os.environ.get("UPDATE_MIN_BYTES", "400"))
# A plain text file is allowed to be short, because some of them are. This floor
# only catches "nothing arrived"; WHAT the file must contain is checked separately,
# which is the part a byte count was never able to do.
MIN_TEXT_BYTES = int(os.environ.get("UPDATE_MIN_TEXT_BYTES", "20"))


def _move(src, dst):
    """Atomic within a filesystem, and needs no spare disk.

    The copy fallback is for ONE error: the two paths on different mounts, which
    os.replace cannot do. Catching every OSError here would have turned a full
    disk - the error this whole design exists to survive - back into a copy, and
    the copy into the same failure one layer down.
    """
    try:
        os.replace(src, dst)
    except OSError as e:
        if getattr(e, "errno", None) != errno.EXDEV:
            raise
        shutil.copy2(src, dst)
        try:
            os.remove(src)
        except OSError:
            pass


def _sha(path):
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
    except OSError:
        return None
    return h.hexdigest()


def sanity_check(tmpdir, files):
    """Reject a download that arrived truncated, empty, or as someone's error page.

    The first version held every file to one 400-byte floor. requirements.txt is
    four package names and a newline - 59 bytes, complete and correct - so the
    check refused it, and refusing one file refuses the whole update. That left
    the server unable to install anything at all, including the fix for the check
    itself, over a file that was never wrong. A floor has to come from what the
    file IS, not from one number applied to everything.
    """
    problems = []
    for name in files:
        path = os.path.join(tmpdir, name)
        try:
            size = os.path.getsize(path)
        except OSError:
            problems.append("\u2022 `%s` \u2014 \u0645\u0627 \u0648\u0635\u0644 \u0623\u0635\u0644\u0627\u064b" % name)
            continue
        floor = MIN_FILE_BYTES if name.endswith(".py") else MIN_TEXT_BYTES
        if size < floor:
            problems.append("\u2022 `%s` \u2014 `%d` \u0628\u0627\u064a\u062a\u060c \u0648\u0627\u0644\u062d\u062f \u0627\u0644\u0623\u062f\u0646\u0649 `%d`"
                            % (name, size, floor))
            continue
        try:
            with open(path, "rb") as f:
                head = f.read(400).lstrip().lower()
        except OSError as e:
            problems.append("\u2022 `%s` \u2014 \u0645\u0627 \u0623\u0643\u062f\u0631 \u0623\u0642\u0631\u0627\u0647: %s" % (name, str(e)[:60]))
            continue
        if head.startswith(b"<!doctype") or head.startswith(b"<html") or b"<html" in head:
            problems.append("\u2022 `%s` \u2014 \u0648\u0635\u0644\u062a \u0635\u0641\u062d\u0629 HTML \u0645\u0648 \u0643\u0648\u062f" % name)
            continue
        # A size floor cannot tell a short, correct file from a truncated one, so
        # each kind is checked for the shape it must have.
        if name == "requirements.txt":
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    body = f.read()
            except OSError:
                body = ""
            pkgs = [ln.strip() for ln in body.splitlines()
                    if ln.strip() and not ln.strip().startswith("#")]
            if not pkgs:
                problems.append("\u2022 `%s` \u2014 \u0645\u0627\u0643\u0648 \u0648\u0644\u0627 \u062d\u0632\u0645\u0629 \u0628\u064a\u0647" % name)
        elif name.endswith(".py"):
            # The WHOLE file, not its first few thousand bytes: range_harvester.py
            # opens with a long docstring and a wall of imports, so looking only at
            # the head reported "no functions" about a perfectly complete module.
            # This catches the truncation py_compile cannot - a cut that happens to
            # land on a valid statement boundary.
            # `def` OR `class`: the rule is "this module defines something", not
            # "this module defines a function". It still cannot vouch for a module
            # that is only constants - py_compile is what guards the rest.
            with open(path, encoding="utf-8", errors="replace") as f:
                _b = f.read()
            if "def " not in _b and "class " not in _b:
                problems.append("\u2022 `%s` \u2014 \u0645\u0627\u0643\u0648 \u0648\u0644\u0627 \u062f\u0627\u0644\u0629 \u0648\u0644\u0627 \u0635\u0646\u0641 \u0628\u0627\u0644\u0645\u0644\u0641" % name)
    return "\n".join(problems)


def swap_in(tmpdir, files):
    """Install the downloaded files, keeping a restorable copy of what was running.

    Everything moves with os.replace rather than copy. A move inside one filesystem
    is atomic and needs no extra disk, which matters because the commonest reason an
    install fails is a full disk - and a rollback that has to COPY fails for exactly
    the same reason, right when it is the only thing standing between the owner and
    a dead bot. .update and .backup both live inside BASE_DIR, so the move is always
    within one filesystem; the copy path below is only for the odd mount.

    Returns an error string, or None. On any failure every file is put back, so the
    bot keeps running the version it had rather than a half-replaced mixture.
    """
    try:
        if os.path.isdir(BACKUP_DIR):
            shutil.rmtree(BACKUP_DIR, ignore_errors=True)
        os.makedirs(BACKUP_DIR, exist_ok=True)
        for name in files:
            cur = os.path.join(BASE_DIR, name)
            if os.path.exists(cur):
                _move(cur, os.path.join(BACKUP_DIR, name))
    except Exception as e:
        restore_backup(files)             # put back whatever already moved out
        return ("\u26a0\ufe0f \u0645\u0627 \u0643\u062f\u0631\u062a \u0622\u062e\u0630 \u0646\u0633\u062e\u0629 \u0627\u062d\u062a\u064a\u0627\u0637\u064a\u0629\u060c \u0641\u0645\u0627 \u0628\u062f\u0651\u0644\u062a \u0634\u064a: `%s`" % str(e)[:200])

    # Python decides a cached .pyc is still good from the source file's (mtime, size).
    # os.replace keeps the downloaded file's own mtime, so a new version that happens to
    # be the same number of bytes and lands in the same second as the old one would be
    # SKIPPED in favour of the old bytecode - the update reports success and the server
    # keeps running the previous code. It is a narrow window, and it is the exact shape
    # of failure this project has already been bitten by twice: something is wrong and
    # nothing says so. Dropping the cache costs one directory and closes it for good.
    shutil.rmtree(os.path.join(BASE_DIR, "__pycache__"), ignore_errors=True)

    done = []
    try:
        for name in files:
            src, dst = os.path.join(tmpdir, name), os.path.join(BASE_DIR, name)
            want = _sha(src)
            _move(src, dst)
            # Verify the bytes that landed, not the bytes we meant to write.
            if _sha(dst) != want:
                raise OSError("%s: \u0627\u0644\u0645\u0643\u062a\u0648\u0628 \u0645\u0648 \u0646\u0641\u0633 \u0627\u0644\u0645\u0646\u0632\u0651\u0644" % name)
            done.append(name)
    except Exception as e:
        restored, failed = restore_backup(files)
        if failed:
            tail = ("\n\U0001f6a8 *\u0648\u0645\u0627 \u0643\u062f\u0631\u062a \u0623\u0631\u062c\u0651\u0639*: `%s` \u2014 \u0644\u0627 \u062a\u0639\u064a\u062f \u0627\u0644\u062a\u0634\u063a\u064a\u0644\u060c \u0631\u0627\u062c\u0639\u0646\u064a."
                    % ", ".join(failed))
        else:
            tail = "\n\u2705 \u0631\u062c\u0651\u0639\u062a `%d` \u0645\u0644\u0641 \u0644\u0644\u0646\u0633\u062e\u0629 \u0627\u0644\u0633\u0627\u0628\u0642\u0629." % restored
        return ("\u26a0\ufe0f \u0641\u0634\u0644 \u0627\u0644\u062a\u062b\u0628\u064a\u062a \u0639\u0646\u062f `%d` \u0645\u0646 `%d`: `%s`%s"
                % (len(done) + 1, len(files), str(e)[:200], tail))
    return None


def restore_backup(files=None):
    """Put the previous version back. Returns (restored count, names that failed)."""
    names = list(files or CODE_FILES + ("requirements.txt",))
    restored, failed = 0, []
    for name in names:
        src = os.path.join(BACKUP_DIR, name)
        if not os.path.exists(src):
            continue
        try:
            # Copy, not move: a second /rollback after a bad restart must still work.
            shutil.copy2(src, os.path.join(BASE_DIR, name))
            restored += 1
        except Exception as e:
            log.error("rollback failed for %s: %s" % (name, e))
            failed.append(name)
    return restored, failed


def self_update():
    """Download the newest code, compile it, swap it in. Returns an error string or None.

    Every failure has to come back as a message: an update that dies quietly leaves the
    user staring at '⏳ downloading…' forever, which is exactly what used to happen."""
    files = CODE_FILES + ("requirements.txt",)
    tmpdir = os.path.join(BASE_DIR, ".update")
    try:
        os.makedirs(tmpdir, exist_ok=True)
        # Same IPv6 trap as the API calls: GitHub resolves to an address this host cannot
        # route, and curl then hangs until the timeout instead of failing fast.
        curl = ["curl", "-fsSL", "--connect-timeout", "15", "--retry", "2", "--retry-delay", "2"]
        if os.environ.get("FORCE_IPV4", "0") in ("1", "true", "yes"):
            curl.append("-4")
        for name in files:
            try:
                got = subprocess.run(curl + [f"{RAW_BASE}/{name}", "-o", os.path.join(tmpdir, name)],
                                     capture_output=True, text=True, timeout=120)
            except subprocess.TimeoutExpired:
                return (f"⚠️ تحميل `{name}` تجاوز الوقت — الاتصال بـ GitHub بطيء أو محجوب.\n"
                        "جرب `/setkey ipv4 1` ثم `/update` مرة ثانية.")
            if got.returncode != 0:
                return f"⚠️ فشل التحميل ({name}): `{got.stderr.strip()[:200]}`"

        py = sys.executable
        new_req = os.path.join(tmpdir, "requirements.txt")
        old_req = os.path.join(BASE_DIR, "requirements.txt")
        # Installing packages is the slow part, and it is pointless when nothing changed.
        needs_pip = not os.path.exists(old_req) or open(new_req).read() != open(old_req).read()
        if needs_pip:
            try:
                pip = subprocess.run([py, "-m", "pip", "install", "-q", "-r", new_req],
                                     capture_output=True, text=True, timeout=600)
                if pip.returncode != 0:
                    log.warning(f"pip install failed: {pip.stderr[-300:]}")
            except subprocess.TimeoutExpired:
                log.warning("pip install timed out; continuing with the packages already installed")

        # An EMPTY file compiles perfectly, and so does a truncated one that happens
        # to end on a statement boundary. curl -f catches a 404, but a proxy or a
        # captive portal can answer 200 with an HTML page. Neither was checked, and
        # either would have installed cleanly and left the bot gutted.
        bad = sanity_check(tmpdir, files)
        if bad:
            return "⚠️ التحميل وصل ناقص أو غلط، أُلغي التحديث:\n" + bad

        comp = subprocess.run([py, "-m", "py_compile"] + [os.path.join(tmpdir, n) for n in CODE_FILES],
                              capture_output=True, text=True, timeout=180)
        if comp.returncode != 0:
            return f"⚠️ الكود الجديد فيه خطأ، أُلغي التحديث:\n`{comp.stderr.strip()[:400]}`"

        # Back up what is running, then swap. The old loop copied file by file with
        # no backup: a failure halfway through - disk full, a permission change, the
        # process killed - left a NEW range_harvester.py against an OLD grid.py,
        # a combination nobody has tested and no error message describes.
        err = swap_in(tmpdir, files)
        if err:
            return err
        return None
    except subprocess.TimeoutExpired as e:
        return f"⚠️ التحديث تجاوز الوقت المسموح عند: `{str(e)[:150]}`\nجرب مرة ثانية."
    except Exception as e:
        log.error(f"self_update failed: {e}", exc_info=True)
        return f"⚠️ فشل التحديث: `{str(e)[:300]}`\nالبوت مستمر بالنسخة الحالية."


HELP_TEXT = (
    "🤖 *أوامر البوت*\n"
    "• /start — لوحة التحكم\n"
    "• `/setkey claude sk-ant-...` — حفظ مفتاح Claude (تُحذف الرسالة تلقائياً)\n"
    "• `/capital <مفتاح> <إيميل> <كلمة سر>` — ربط Capital.com وضبط كل شي تلقائياً\n"
    "• /check — فحص الاتصال والحساب والسعر\n"
    "• /stop — *إيقاف كامل*: يغلق الصفقات، يلغي الأوامر، ويطفي النظام\n"
    "• /mine — صفقاتك المسلّمة: البوت يراقبها ولا يتدخل\n"
    "• /grid — شبكة المضاعفة المكبوحة (`/grid on` · `/grid off` · `/grid reset`)\n"
    "• /hook — ربط TradingView: الرابط والحالة (`/hook trade` للتنفيذ، `/hook watch` للمراقبة)\n"
    "• /live — رجوع للتنفيذ الآلي على MetaApi (يلقى حسابك لوحده)\n"
    "• /accounts — كل حساباتك بـ MetaApi وسطر جاهز للتبديل لأي واحد\n"
    "• /gold — يسأل وسيطك شنو اسم أداة الذهب ويضبطها\n"
    "• /asset btc — يبدّل الأداة للبيتكوين (أو gold / eth / silver)\n"
    "• /spec — يسأل وسيطك عن أقل لوت وأقرب وقف ويقارنها بإعداداتك\n"
    "• /trades — كل صفقة مفتوحة: مين يديرها، وقفها، وشنو يشتغل عليها الجاي\n"
    "• /adopt <رقم> — يخلي البوت يحمي صفقة فتحتها إنت بيدك (/unadopt يرجّعها)\n"
    "• /sleep — يستلم كل صفقاتك اليدوية ويحط وقف على كل وحدة (/sleep off يرجّعهن)\n"
    "• /break — فخّان على حافتي نطاق آخر ساعة (`/break on` · `/break off`)\n"
    "• `/order buy 3850 tp 3870 sl 3840` — أمر معلّق عند الوسيط، ينفّذ والبوت مطفي\n"
    "   وعلى أي أداة: `/order btc buy 95000 tp 97000 sl 94000`\n"
    "• /reconcile — يقارن اللي يحسبه البوت باللي عند الوسيط فعلاً\n"
    "• /testtrade — وضع اختبار التنفيذ: صفقة حقيقية وحدة `0.01` بوقف إلزامي\n"
    "• /rollback — يرجّع النسخة السابقة إذا طلع `/update` مشكلة\n"
    "• `/setkey branch <اسم الفرع>` — من أي فرع يسحب `/update`\n"
    "• /perf 30 — الأداء الحقيقي من صفقاتك المغلقة عند الوسيط\n"
    "• /risk — حدود المخاطرة، التعرّض الحالي، وحالة قاطع الأمان\n"
    "• /compare — يقارن وسيطك الحالي مع منصة MT5 على جهازك، بدون أي تداول\n"
    "• /why — يمشي بكل بوابات المحرك ويقول أي وحدة واقفة\n"
    "• `/setkey account <id>` — رقم الحساب بـ MetaApi\n"
    "• `/pause` — تجميد: يلغي الأوامر المعلّقة ويطفي النظام، "
    "**بدون ما يغلق ولا صفقة مفتوحة** (الحراسة تبقى شغالة عليها)\n"
    "• `/resume` — رجوع للعمل بعد `/pause` (أمر واحد يرجّع كل شي)\n"
    "• `/stop` — إيقاف كامل: يغلق كل صفقات البوت ويطفي كل شي\n"
    "• `/lot 0.01` — تغيير حجم اللوت (والحدود تتعدل معه تلقائياً)\n"
    "• /signal — وضع الإشارات: البوت ينبّه وأنت تنفّذ بـ MT5 (مجاني تماماً)\n"
    "• `/entry 4468.5` — تصحيح سعر دخولك الحقيقي (أضف sell للبيع)\n"
    "• 🤝 *تسليم صفقة:* حط هدف (TP) على أي صفقة للبوت من المنصة وهو يرفع يده عنها نهائياً — شيل الهدف ويرجع لها\n"
    "• 🛡 *ستوب لوز:* حطه بحرية — البوت يبقى يتحكم بالصفقة عادي، وإذا ضرب الستوب يخبرك ويوقف ذاك الجانب\n"
    "• /paper — تشغيل حساب تجريبي داخلي بدون وسيط ولا كلفة\n"
    "• /report — أداء الحساب التجريبي (ربح/خسارة، نسبة نجاح)\n"
    "• `/setkey metaapi <token>` — تبديل توكن MetaApi بعد فحصه\n"
    "• /savings — كم وفّرنا من كلفة MetaApi\n"
    "• `/session 3` — جلسة تداول ٣ ساعات بتنفيذ فوري ثم رجوع للتوفير\n"
    "• `/setkey news <key>` — مفتاح Finnhub (اختياري)\n"
    "• /keys — حالة المفاتيح\n"
    "• /update — سحب آخر نسخة من GitHub وإعادة التشغيل\n"
    "• /restart — إعادة تشغيل البوت\n"
    "• /help — هذه القائمة"
)


def keyboard():
    status = "🟢 النظام: شغال" if bot_active else "🔴 النظام: متوقف"
    rows = [
        [InlineKeyboardButton("📊 حالة النطاق والأرباح", callback_data="status"), InlineKeyboardButton("🥇 السعر اللحظي", callback_data="price")],
        [InlineKeyboardButton("🟢 ارتكاز شراء جديد", callback_data="anchor_buy"), InlineKeyboardButton("🔴 ارتكاز بيع جديد", callback_data="anchor_sell")],
        [InlineKeyboardButton("⚔️ ارتكاز مزدوج (شراء + بيع)", callback_data="anchor_dual")],
    ]
    if not LEAN:   # trading-only mode hides everything that is not an order
        rows += [
            [InlineKeyboardButton("🧠 استشارة السوق", callback_data="advisory"),
             InlineKeyboardButton("📰 آخر الأخبار", callback_data="news")],
            [InlineKeyboardButton("🎯 صفقة اليوم", callback_data="daily_trade")],
        ]
    # Grid controls. Everything here already existed as a typed command; the owner
    # should not have to remember a command name to change a lot or a direction.
    if grid is not None:
        g_on = "🕸 الشبكة: شغالة" if grid.GRID_ENABLED else "🕸 الشبكة: مطفية"
        bias = {"down": "🔻 هبوط فقط", "up": "🔺 صعود فقط"}.get(grid.GRID_BIAS, "↔️ الجهتين")
        lot = grid.GRID_BASE_LOT
        rows += [
            [InlineKeyboardButton(g_on, callback_data="grid_toggle"),
             InlineKeyboardButton(bias, callback_data="grid_bias")],
            [InlineKeyboardButton(f"➖ لوت", callback_data="lot_down"),
             InlineKeyboardButton(f"اللوت: {lot:g}", callback_data="noop"),
             InlineKeyboardButton(f"➕ لوت", callback_data="lot_up")],
            [InlineKeyboardButton("🔄 إعادة نصب", callback_data="grid_rearm"),
             InlineKeyboardButton("🧭 ليش ما ينصب", callback_data="grid_why")],
        ]
    rows += [
        [InlineKeyboardButton(mode_label(), callback_data="toggle_mode")],
        [InlineKeyboardButton(status, callback_data="toggle_bot")],
        [InlineKeyboardButton("🚨 إغلاق جميع صفقات البوت", callback_data="close_all")],
    ]
    return InlineKeyboardMarkup(rows)


# What the ➕/➖ buttons step through. Broker minimums vary, so the list is the
# sensible rungs rather than an arithmetic step that could land off the lot grid.
LOT_RUNGS = (0.01, 0.02, 0.03, 0.05, 0.08, 0.1, 0.15, 0.2, 0.3, 0.5, 1.0)


def next_lot(current, up):
    """The next rung above or below `current`, staying inside the list."""
    rungs = list(LOT_RUNGS)
    if up:
        later = [x for x in rungs if x > current + 1e-9]
        return later[0] if later else rungs[-1]
    earlier = [x for x in rungs if x < current - 1e-9]
    return earlier[-1] if earlier else rungs[0]


async def safe_reply(coro_func, **kwargs):
    for attempt in range(2):
        try:
            return await asyncio.wait_for(coro_func(**kwargs), timeout=6.0)
        except Exception as e:
            log.warning(f"reply attempt {attempt+1} failed: {e}")
            await asyncio.sleep(0.4)
    return None


def act(action, detail=""):
    """In signal mode the bot has no hands: it tells the user exactly what to tap in MT5."""
    if not SIGNAL:
        return None
    return (f"🔔🔔 *نفّذ الآن بالمنصة*\n\n*{action}*\n{detail}\n\n"
            f"• الأداة: `{SYMBOL}`  • اللوت: `{TRADE_LOT}`\n"
            f"⏱ نفّذها بسرعة — السعر يتحرك.")


async def notify(msg: str):
    if chat_id_active and bot:
        await send_long(msg)


async def send_long(text: str, markup=None):
    """Send text in <=3900-char chunks; fall back to plain text if Markdown fails."""
    if not (chat_id_active and bot):
        return
    chunks = [text[i:i + 3900] for i in range(0, len(text), 3900)] or [text]
    for i, chunk in enumerate(chunks):
        kb = markup if i == len(chunks) - 1 else None
        ok = await safe_reply(bot.send_message, chat_id=chat_id_active, text=chunk, parse_mode="Markdown", reply_markup=kb)
        if ok is None:
            await safe_reply(bot.send_message, chat_id=chat_id_active, text=chunk, reply_markup=kb)


async def fetch_candles(symbol, timeframe, limit=200):
    """Broker candles when the account is already awake, free candles otherwise.
    Analysis must never be a reason to keep a billed account deployed."""
    if connection is not None and hasattr(connection, "get_candles"):
        try:
            candles = await asyncio.wait_for(connection.get_candles(symbol, timeframe, limit), timeout=25.0)
            if candles and len(candles) >= 30:
                return candles
        except Exception as e:
            log.warning(f"broker candles failed ({symbol} {timeframe}), using free feed: {e}")
    if account_instance and not saver_sleeping:
        try:
            candles = await asyncio.wait_for(
                account_instance.get_historical_candles(symbol=symbol, timeframe=timeframe, limit=limit), timeout=25.0)
            if candles:
                return candles
        except Exception as e:
            log.warning(f"broker candles failed ({symbol} {timeframe}), using free feed: {e}")
    if datafeed is None:
        raise RuntimeError("no candle source available")
    return await datafeed.get_candles(symbol, timeframe, limit)


def always_open(symbol=None):
    """True for an instrument that has no weekend - crypto."""
    if datafeed is None:
        return False
    try:
        return datafeed.crypto_pair(symbol or SYMBOL) is not None
    except Exception:
        return False


def market_closed(now=None):
    """Gold is shut from Friday close to Sunday open. MetaApi bills per deployed hour,
    so those ~49 hours are pure waste unless we undeploy the account.

    Crypto has no weekend. Keeping gold's calendar after switching to bitcoin would
    undeploy the account every Saturday straight through a live, moving market.
    """
    if always_open():
        return False
    now = now or datetime.now(timezone.utc)
    wd, hour = now.weekday(), now.hour  # Mon=0 … Fri=4, Sat=5, Sun=6
    if wd == 4 and hour >= WEEKEND_CLOSE_HOUR_UTC:
        return True
    if wd == 5:
        return True
    if wd == 6 and hour < WEEKEND_OPEN_HOUR_UTC:
        return True
    return False


def load_saver_state():
    try:
        with open(SAVER_STATE_PATH) as f:
            return json.load(f)
    except Exception:
        return {"saved_hours": 0.0, "since": datetime.now(timezone.utc).strftime("%Y-%m-%d")}


def save_saver_state(state):
    try:
        with open(SAVER_STATE_PATH, "w") as f:
            json.dump(state, f)
    except Exception as e:
        log.warning(f"saver state save failed: {e}")


def savings_line():
    st = load_saver_state()
    h = st.get("saved_hours", 0.0)
    line = f"💰 وفّرنا `{round(h)}` ساعة تشغيل MetaApi ≈ `{round(h * METAAPI_HOURLY_USD, 2)}$` منذ {st.get('since','')}"
    since = st.get("since", "")
    try:
        days = max((datetime.now(timezone.utc) - datetime.strptime(since, "%Y-%m-%d").replace(tzinfo=timezone.utc)).days, 1)
        billed = max(days * 24 - h, 0)
        line += (f"\n📉 الكلفة الفعلية ≈ `{round(billed * METAAPI_HOURLY_USD, 2)}$` بدل "
                 f"`{round(days * 24 * METAAPI_HOURLY_USD, 2)}$` — أي `{round(h / (days * 24) * 100)}%` توفير")
    except Exception:
        pass
    return line


def code_version():
    """A fingerprint of the code actually running on this machine.

    Three times a fix was pushed, the owner read the old behaviour on his screen, and
    neither of us could tell whether the update had landed. The first attempt at this
    asked git for the commit - useless here, because /update downloads raw files from
    GitHub and the server holds no repository at all. So it hashes the source files
    themselves: no git needed, changes whenever any line does, and the same seven
    characters can be computed from the repo to compare against.
    """
    global _code_rev
    if _code_rev is None:
        try:
            h = hashlib.sha256()
            for name in sorted(CODE_FILES):
                path = os.path.join(BASE_DIR, name)
                h.update(name.encode())
                h.update(open(path, "rb").read() if os.path.exists(path) else b"")
            _code_rev = h.hexdigest()[:7]
        except Exception as e:
            log.info(f"version unavailable: {e}")
            _code_rev = "؟"
    return _code_rev


_code_rev = None


symbols_cache = []


def _looks_like_symbol(text):
    """A broker instrument name: letters and digits, with optional . / # decoration."""
    core = "".join(c for c in text if c.isalnum())
    return 3 <= len(core) <= 16 and core.isalnum() and not core.isdigit()


def whoami_line():
    """What instrument am I on, right now. The single line this evening needed.

    The owner switched to bitcoin, the switch failed, and nothing anywhere said so. He
    then read a gold panel, got a gold weekend message and a gold grid, and had no way
    to tell. Every connect, every /grid on and every panel now leads with this.
    """
    unit = "؟"
    try:
        unit = grid.UNIT_WORD.get(float(grid.GRID_CONTRACT), f"{grid.GRID_CONTRACT:g} وحدة")
    except Exception:
        pass
    shut = market_closed()
    mkt = ("🟢 مفتوح 24/7" if always_open()
           else "🔴 مغلق (عطلة نهاية الأسبوع)" if shut else "🟢 مفتوح")
    # If the safety module had to be stubbed, that belongs on the line the owner
    # reads most, not in a log file he cannot open. A bot running the stand-in
    # looks completely normal otherwise, and "looks normal while degraded" is the
    # exact failure this project keeps paying for.
    warn = ("\n🚨 *وحدة الأمان ناقصة — أشتغل بنسخة طوارئ*: الحراسة على الصفقات "
            "المفتوحة شغالة، والفتح مقفول. `/update` يصلحها."
            if ENTRY_SAFETY_STATE == "stub" else "")
    return (f"🎯 *الأداة: `{SYMBOL}`* · اللوت = `{unit}` · السوق {mkt}\n"
            f"🔖 النسخة `{code_version()}`{warn}")


async def our_positions_open():
    """Anything of ours the broker is holding — positions or armed pending orders.

    The grid was invisible here, because this only ever looked for the anchor magics. A
    grid with twenty-four stop orders and open positions read as "nothing going on", so the
    saver undeployed the account under it. The orders stay at the broker and keep filling
    either way: what sleeping actually removes is the basket stop and every pair of eyes.
    """
    if not connection:
        # Unknown, not empty. Reading this as "nothing is open" is what undeployed the
        # account at 5:40 while a position was live: the connection was down for a
        # redeploy, the saver took silence for an all-clear and slept, then woke a
        # minute later because work was obviously pending. Same rule as the exception
        # path below - when we cannot see, we stay awake.
        return True
    try:
        magics = (MAGIC_BUY, MAGIC_SELL) + (grid.MAGICS if grid is not None else ())
        pos = await asyncio.wait_for(connection.get_positions(), timeout=6.0)
        if any(p.get("symbol") == SYMBOL and p.get("magic") in magics for p in pos):
            return True
        if grid is not None and hasattr(connection, "get_orders"):
            if await grid.grid_orders(connection):
                return True
        return False
    except Exception as e:
        log.warning(f"position check before sleeping failed: {e}")
        return True  # unknown state -> stay awake, never risk an unwatched position


def fast_now():
    """True while orders must be instant: fast mode, or a trading session the user opened."""
    return exec_mode == "fast" or time.time() < session_until


def mode_label():
    if time.time() < session_until:
        mins = int((session_until - time.time()) / 60)
        return f"⚡ جلسة تداول ({mins} دقيقة متبقية)"
    return "⚡ التنفيذ: فوري" if exec_mode == "fast" else "💤 التنفيذ: اقتصادي"


def set_exec_mode(mode):
    global exec_mode
    exec_mode = mode
    st = load_saver_state()
    st["mode"] = mode
    save_saver_state(st)


async def work_pending():
    """Is there anything that genuinely requires a live broker connection?
    An armed anchor or an open position: yes. Idle watching: no — free data covers that."""
    if buy_anchor is not None or sell_anchor is not None:
        return True
    if grid is not None and grid.GRID_ENABLED and grid.load().get("armed"):
        return True
    return await our_positions_open()


async def wake_for_execution(reason="أمر تنفيذ"):
    """Bring the billed account back up on demand, and wait until it can actually trade."""
    global saver_sleeping, wake_until
    if BROKER != "metaapi":
        return connection is not None
    wake_until = time.time() + WAKE_GRACE_MINUTES * 60
    if connection:
        return True
    # No point making the user wait two minutes for a platform we already know is refusing us.
    blocked = billing_hint(last_connection_error) if last_connection_error else None
    if blocked:
        await notify("🚫 *التنفيذ متوقف* — منصة التداول رافضة الاتصال.\n\n" + blocked +
                     "\n\nأو بدّل لمنصة مجانية بأمر واحد:\n`/capital <مفتاح> <إيميل> <كلمة سر>`")
        return False
    saver_sleeping = False
    await notify(f"⚡ *{reason}:* أشغّل حساب MetaApi الآن...")
    for _ in range(int(WAKE_TIMEOUT_SECS / 2)):
        if connection:
            return True
        await asyncio.sleep(2)
    hint = billing_hint(last_connection_error) if last_connection_error else None
    await notify(hint or "⚠️ ما قدرت أشغّل الحساب خلال الوقت المتوقع. جرب مرة ثانية بعد لحظات.")
    return False


async def go_to_sleep(message):
    global saver_sleeping, slept_at
    acct = account_instance
    if not acct:
        return False
    await teardown_connection()
    try:
        await asyncio.wait_for(acct.undeploy(), timeout=60.0)
    except Exception as e:
        log.warning(f"undeploy failed: {e}")
        return False
    saver_sleeping = True
    slept_at = time.time()
    await notify(message)
    return True


async def wake_up(message):
    global saver_sleeping, slept_at
    saver_sleeping = False  # ensure_connection redeploys on its next pass
    if slept_at:
        st = load_saver_state()
        st["saved_hours"] = round(st.get("saved_hours", 0.0) + (time.time() - slept_at) / 3600, 2)
        save_saver_state(st)
        slept_at = None
    if message:
        await notify(message)


CLOSED_WARN_SECS = int(os.environ.get("CLOSED_WARN_SECS", "21600"))
BE_OFF_NOTE_SECS = int(os.environ.get("BE_OFF_NOTE_SECS", "900"))
last_beoff_note = 0.0   # at most once every 6h
UNMANAGED_NOTE_SECS = int(os.environ.get("UNMANAGED_NOTE_SECS", "1800"))
last_unmanaged = {}     # position id -> when we last said it is not ours
FOREIGN_NOTE_SECS = int(os.environ.get("FOREIGN_NOTE_SECS", "21600"))
last_foreign_note = 0.0  # a position on another instrument: mention, do not nag


async def cost_governor():
    """Keep the MetaApi account deployed only while it is actually needed.

    Deployed hours are the whole MetaApi bill, and the account is only needed to send
    and watch orders. So: asleep on weekends, asleep while idle, awake the moment an
    anchor is armed, a position is open, or a button asks to trade."""
    global saver_sleeping
    if BROKER != "metaapi":
        log.info("cost governor off: this broker has no deployed-hours bill")
        return
    if not WEEKEND_SAVER:
        log.info("cost governor disabled")
        return
    idle_since = None
    last_calibration = 0.0
    last_closed_warn = 0.0
    while True:
        try:
            closed = market_closed()
            needed = await work_pending() or time.time() < wake_until

            if not saver_sleeping and account_instance:
                if closed and not await our_positions_open():
                    idle_since = None
                    await go_to_sleep("😴 *توفير العطلة:* السوق مغلق، أوقفت حساب MetaApi.\n"
                                      "راح أرجّعه تلقائياً قبل الفتح.")
                elif closed:
                    # This used to fall through to the else below on the NEXT tick -
                    # same conditions, flag cleared, warn again - so one unchanged
                    # situation printed the same line every single minute. The flag now
                    # clears only when the market actually reopens, and a hard clock
                    # sits under it so no future wiring can turn this into a flood.
                    if time.time() - last_closed_warn > CLOSED_WARN_SECS:
                        last_closed_warn = time.time()
                        await notify("⚠️ السوق سكّر وعندك صفقة مفتوحة، فبقيت شغّال. "
                                     "سكّرها إذا تريد توفير الكلفة.")
                elif not closed and ONDEMAND and not fast_now() and not needed:
                    idle_since = idle_since or time.time()
                    if time.time() - idle_since >= IDLE_SLEEP_MINUTES * 60:
                        idle_since = None
                        await go_to_sleep(
                            f"💤 *توفير الخمول:* ماكو ارتكاز مسلّح ولا صفقة مفتوحة منذ {IDLE_SLEEP_MINUTES} دقيقة، "
                            "فأوقفت حساب MetaApi.\nالتحليل والأخبار مستمرة بالمصدر المجاني، وأي زر تداول يرجّعه بثواني.")
                else:
                    idle_since = None
                    last_closed_warn = 0.0   # reopened: the next close may speak again

            elif saver_sleeping and (needed or (not closed and (fast_now() or not ONDEMAND))):
                await wake_up("🌅 *رجعت أشتغل:* الحساب يشتغل والاتصال جارٍ.\n" + savings_line())

            # While awake, learn the gap between the broker's quote and the free feed,
            # so levels computed from free data stay in the broker's price frame.
            if connection and datafeed and time.time() - last_calibration > 1800:
                last_calibration = time.time()
                try:
                    p = await asyncio.wait_for(connection.get_symbol_price(symbol=SYMBOL), timeout=5.0)
                    mid = (p.get("bid", 0) + p.get("ask", 0)) / 2
                    free = await datafeed.get_candles(SYMBOL, "15m", 40, apply_offset=False)
                    datafeed.note_broker_price(SYMBOL, mid, free[-1]["close"])
                except Exception as e:
                    log.info(f"calibration skipped: {e}")
        except Exception as e:
            log.warning(f"cost_governor error: {e}")
        await asyncio.sleep(30)


def billing_hint(err_text):
    """Turn an opaque MetaApi failure into the one sentence that tells the user what to do."""
    t = err_text.lower()
    # "please top up your account" is what MetaApi actually returns when the balance runs out.
    if any(k in t for k in ("top up", "top-up", "topup", "payment", "402", "insufficient",
                            "balance", "subscription", "billing", "expired", "quota")):
        return ("💳 *مشكلة اشتراك/رصيد MetaApi.* الحساب موقوف من طرفهم.\n"
                "افتح app.metaapi.cloud → Billing واشحن الرصيد أو فعّل الشحن التلقائي (Auto top-up)، "
                "وراح يرجع البوت لحاله بدون أي أمر منك.")
    if any(k in t for k in ("unauthorized", "401", "invalid token", "forbidden", "403")):
        return ("🔑 *التوكن مرفوض.* أرسل لي التوكن الجديد بالأمر:\n"
                "`/setkey metaapi <التوكن>`\nراح أفحصه وأشغّل نفسي عليه.")
    return None


async def teardown_connection():
    global connection, account_instance, api_instance
    old_conn = connection
    connection = None
    if old_conn:
        try:
            await asyncio.wait_for(old_conn.close(), timeout=5.0)
        except Exception as e:
            log.warning(f"error closing stale connection: {e}")
    account_instance = None
    api_instance = None


async def ensure_connection():
    # rpc_since is read at the top of the loop and written further down, so the
    # declaration belongs here - a `global` after the first read is a SyntaxError.
    global connection, account_instance, api_instance, last_price_ok, rpc_since
    global stream_fails, stream_giveup_said, last_stream_try
    fail_streak, hinted = 0, None
    while True:
        try:
            if saver_sleeping:
                await asyncio.sleep(5)
                continue
            if connection:
                if last_price_ok and (time.time() - last_price_ok) > CONNECTION_STALE_SECS:
                    log.warning("No successful price fetch recently -> connection considered stale, forcing reconnect")
                    await teardown_connection()
                    continue
                # Stuck on the metered fallback: try for streaming again. The first
                # attempt can fail simply because the quota was already spent, and
                # without this the bot would stay on the expensive path for ever -
                # still spending it, never earning its way back.
                if (BROKER == "metaapi" and STREAM_READS and not reads_are_free()
                        and rpc_since and time.time() - rpc_since > STREAM_RETRY_SECS):
                    log.info("retrying a streaming connection to stop paying for reads")
                    await teardown_connection()
                    continue
                await asyncio.sleep(3)
                continue

            if BROKER == "paper":
                if broker_paper is None:
                    await asyncio.sleep(10)
                    continue
                conn = broker_paper.PaperBroker()
                await asyncio.wait_for(conn.connect(), timeout=30)
                connection = conn
                last_price_ok = time.time()
                fail_streak, hinted = 0, None
                acc = await conn.get_account_information()
                await notify(f"📄 **الحساب التجريبي الداخلي جاهز** — الرصيد `{acc['balance']}$`.\n"
                             "نفس الاستراتيجية، أسعار ذهب حقيقية، بدون أي وسيط.")
                continue

            if BROKER == "mt5":
                if broker_mt5 is None or not broker_mt5.available():
                    # Windows-only package. Saying this plainly beats a connection
                    # that retries for ever against a machine that cannot host it.
                    if not hinted:
                        hinted = True
                        await notify("🖥 **BROKER=mt5 بس حزمة MetaTrader5 مو منصّبة هنا.**\n"
                                     "تنصّب على ويندوز بس: `pip install MetaTrader5`، "
                                     "ولازم منصة MT5 شغّالة ومسجّل دخول على نفس الجهاز.")
                    await asyncio.sleep(30)
                    continue
                log.info("Attaching to the local MT5 terminal...")
                conn = broker_mt5.MT5Broker()
                await asyncio.wait_for(conn.connect(), timeout=90)
                connection = conn
                last_price_ok = time.time()
                fail_streak, hinted = 0, None
                acc = await conn.get_account_information()
                kind = {"ACCOUNT_TRADE_MODE_DEMO": "تجريبي 🧪",
                        "ACCOUNT_TRADE_MODE_CONTEST": "مسابقة 🏆",
                        "ACCOUNT_TRADE_MODE_REAL": "حقيقي 🔴"}.get(acc.get("type"), "غير معروف ❓")
                await notify(f"✅ **انربطت بمنصة MT5 على هذا الجهاز.**\n"
                             f"• الحساب: `{acc.get('login')}` عند `{acc.get('server')}`\n"
                             f"• النوع: {kind}\n"
                             f"• الرصيد: `{acc.get('balance')}$` · الملكية: `{acc.get('equity')}$`\n"
                             "القراءة محلية — ماكو حصة ولا فاتورة.")
                continue

            if BROKER == "capital":
                if broker_capital is None or not broker_capital.configured():
                    await asyncio.sleep(10)
                    continue
                log.info("Connecting Capital.com...")
                conn = broker_capital.CapitalBroker()
                await asyncio.wait_for(conn.connect(), timeout=45)
                connection = conn
                last_price_ok = time.time()
                fail_streak, hinted = 0, None
                await notify("✅ **تم الاتصال بحساب Capital.com بنجاح.**")
                continue

            log.info("Connecting MetaApi...")
            api_instance = MetaApi(token=META_API_TOKEN)
            account_instance = await api_instance.metatrader_account_api.get_account(ACCOUNT_ID)
            cold = account_instance.state != "DEPLOYED"
            if cold:
                await account_instance.deploy()
                await notify("⏳ **الحساب يجهّز عند MetaApi لأول مرة** — ياخذ لحد ١٠ دقائق.\n"
                             "خليه وأنا أكتب لك أول ما يخلص.")
                await account_instance.wait_deployed(timeout_in_seconds=DEPLOY_TIMEOUT_SECS)
            await account_instance.wait_connected(timeout_in_seconds=DEPLOY_TIMEOUT_SECS)
            # Streaming first: its reads are free and the API quota is what took the
            # bot off the air. RPC stays as the fallback, and the engines slow right
            # down when they are on it, because there every read is metered.
            conn = None
            # Once we have given up and are running metered, the handshake must still be
            # retried - but on the same 15-minute clock, not on every pass of this loop.
            # Without this the give-up path tried it again every few seconds, spending
            # the very credits it was waiting to get back.
            due = (not stream_fails) or (time.time() - last_stream_try >= STREAM_RETRY_SECS)
            if STREAM_READS and due:
                last_stream_try = time.time()
                try:
                    stream = account_instance.get_streaming_connection()
                    await stream.connect()
                    await stream.wait_synchronized(timeout_in_seconds=DEPLOY_TIMEOUT_SECS)
                    try:
                        await stream.subscribe_to_market_data(symbol=SYMBOL)
                    except Exception as e:
                        log.warning(f"market data subscribe failed: {e}")
                    conn = StreamingView(stream)
                    log.info("Connected MetaApi in STREAMING mode - reads are free")
                except Exception as e:
                    stream_fails += 1
                    log.warning(f"streaming handshake failed ({stream_fails}): {e}")
                    conn = None
                    if STREAM_ONLY and stream_fails < STREAM_GIVEUP_TRIES:
                        # Do NOT fall back. Running metered is what keeps the quota
                        # empty, which is what stops the handshake from working.
                        if stream_fails == 1:
                            await notify(
                                "🕶 *ما كدرت أفتح القناة المجانية* — وأرفض أشتغل على "
                                "القناة المدفوعة لأنها هي اللي استهلكت الحصة.\n"
                                f"• أنتظر `{STREAM_RETRY_SECS/60:.0f}` دقيقة وأعيد "
                                "المحاولة — السكوت يخلي الحصة تتجدد\n"
                                "• صفقاتك المفتوحة عند الوسيط بوقفها، ما تأثرت\n"
                                "• لو تريد تأمين فوري حط ستوب يدوي من MT5")
                        await asyncio.sleep(STREAM_RETRY_SECS)
                        continue
                    # Giving up on streaming for now. This branch had no `continue` and
                    # no sleep, so the loop came straight back, failed again, and sent
                    # the same notice - 24 of them in fifteen minutes. Say it ONCE, and
                    # never let a failure path run without a wait in it.
                    if STREAM_ONLY and not stream_giveup_said:
                        stream_giveup_said = True
                        await notify(
                            f"⚠️ فشلت القناة المجانية `{stream_fails}` مرات — "
                            "راح أشتغل على المدفوعة بأبطأ وتيرة ممكنة، "
                            f"وأبقى أجرّب المجانية كل `{STREAM_RETRY_SECS/60:.0f}` "
                            "دقيقة بالسكوت.\n"
                            "`/setkey streamonly 0` يوقف هذا الانتظار نهائياً.")
                else:
                    stream_fails = 0
                    stream_giveup_said = False
            if conn is None:
                conn = account_instance.get_rpc_connection()
                await conn.connect()
                await conn.wait_synchronized(timeout_in_seconds=DEPLOY_TIMEOUT_SECS)
                try:
                    await conn.subscribe_to_market_data(symbol=SYMBOL)
                except Exception:
                    pass
                log.warning("Connected MetaApi in RPC mode - every read is metered")
            connection = conn
            rpc_since = 0.0 if reads_are_free() else time.time()
            last_price_ok = time.time()
            fail_streak, hinted = 0, None
            log.info("Connected MetaApi OK!")
            # A reconnect every few minutes is worth a log line, not a message. Saying it
            # eleven times in twenty minutes teaches the user to scroll past the bot.
            global last_connect_note
            if time.time() - last_connect_note > CONNECT_NOTE_QUIET_SECS:
                last_connect_note = time.time()
                await notify("✅ **تم الاتصال بـ MetaApi بنجاح.**\n" + whoami_line())
        except Exception as e:
            global last_connection_error
            log.error(f"Connection error: {e}", exc_info=True)
            last_connection_error = str(e)
            fail_streak += 1
            hint = billing_hint(str(e))
            # Say it once, only after retries have clearly failed: this is a wall, not a blip.
            if hint and fail_streak >= 3 and hint != hinted:
                hinted = hint
                await notify(hint)
            await teardown_connection()
            # An empty balance or a rejected token is a wall, not a blip: retrying every few
            # seconds cannot fix it and only buries the user in repeats of the same message.
            await asyncio.sleep(600 if hint else min(5 * fail_streak, 60))


class StreamingView:
    """Reads served from MetaApi's local terminal-state cache; everything else passes on.

    This exists because the bot was polling itself off the air. Every tick asked the
    broker for positions and a price over the API, which is metered: roughly 150,000
    requests per six hours between the two engines, against a 4,320,000 CPU-credit
    quota. The quota ran out, every read started failing, and the protection guard went
    quiet - not because its logic was wrong, but because it could no longer see a price.

    A streaming connection is pushed updates over a websocket and keeps them in memory.
    Reading positions or a price out of that cache costs nothing and is fresher than a
    poll. Trades still go through the API, which is as it should be: those are rare.
    """

    def __init__(self, conn):
        self._conn = conn

    def __getattr__(self, name):
        return getattr(self._conn, name)   # trades, cancels, close, wait_synchronized...

    @property
    def streaming(self):
        return True

    async def get_positions(self):
        return list(self._conn.terminal_state.positions or [])

    async def get_orders(self, **kw):
        return list(self._conn.terminal_state.orders or [])

    async def get_symbol_price(self, symbol=None, **kw):
        price = self._conn.terminal_state.price(symbol or SYMBOL)
        if not price:
            raise RuntimeError(f"no streamed price for {symbol or SYMBOL} yet")
        return price

    async def get_account_information(self):
        info = self._conn.terminal_state.account_information
        if not info:
            raise RuntimeError("account information has not streamed in yet")
        return info

    async def get_symbol_specification(self, symbol):
        return self._conn.terminal_state.specification(symbol)


_price_note = {"free_used": 0, "broker_used": 0, "last_free": 0.0}


async def market_price(symbol=None):
    """The price, from whichever source does not cost a metered read.

    The broker's own quote while reads are free (streaming), the public feed otherwise.
    datafeed keeps a running calibration against this broker - the offset is applied
    inside get_candles - so the free number is not an approximation of a different
    market, it is this broker's price shifted by a measured median.

    This is the single biggest saving available: BOTH engines asked the broker for a
    price on every tick, and the price is the one thing they needed that was never
    worth paying for.
    """
    symbol = symbol or SYMBOL
    if connection is not None and reads_are_free():
        try:
            q = await asyncio.wait_for(
                connection.get_symbol_price(symbol=symbol), timeout=6.0)
            if q and q.get("bid"):
                _price_note["broker_used"] += 1
                if datafeed is not None:
                    # Keep the free feed honest while we can see the real thing.
                    try:
                        free = await datafeed.get_price_fast(symbol)
                        mid_b = (float(q["bid"]) + float(q["ask"])) / 2.0
                        mid_f = (float(free["bid"]) + float(free["ask"])) / 2.0
                        datafeed.note_broker_price(symbol, mid_b, mid_f - datafeed.offset(symbol))
                    except Exception:
                        pass
                return q
        except Exception as e:
            log.warning(f"broker price failed, falling back to the free feed: {e}")
    if datafeed is None:
        raise RuntimeError("no price source")
    q = await datafeed.get_price_fast(symbol)
    _price_note["free_used"] += 1
    _price_note["last_free"] = time.time()
    return q


def price_source_line():
    if reads_are_free():
        return "• 💹 السعر: من الوسيط مباشرة (البث مجاني)"
    if _price_note["free_used"]:
        extra = f" · {datafeed.calibration_line(SYMBOL)}" if datafeed else ""
        return (f"• 💹 السعر: *من المصدر المجاني* — ما يكلف ولا طلب"
                f" (`{_price_note['free_used']}` قراءة){extra}")
    return "• 💹 السعر: من الوسيط (استعلام مدفوع)"


def reads_are_free():
    """True when positions and prices come from the local cache instead of the API."""
    return bool(getattr(connection, "streaming", False))


async def safe_close_position(pos_id: str):
    for attempt in range(3):
        try:
            await asyncio.wait_for(connection.close_position(pos_id), timeout=5.0)
            return True
        except Exception as e:
            log.warning(f"close_position attempt {attempt+1} failed: {e}")
            await asyncio.sleep(0.5)
    return False


# --- the one door every market entry goes through ------------------------------------
#
# Four call sites used to send `create_market_*` with nothing but a magic number: no
# stop, no size check, no account check. The platform screenshots show the result -
# positions reading `S/L: -` while the floating loss went past 500$ on a 2700$ account,
# and a balance climbing on small wins the whole time the equity fell. The broker's own
# history puts a number on it: 75.8% of trades win, and the account still lost 2,537$,
# because the average loss is 18.90$ against a 4.52$ average win.
#
# So every entry now passes through here, and every one of these must hold before an
# order is sent:
#   * the risk module is loaded                     (missing -> refuse, never fail open)
#   * the instrument's contract size is known       (unknown -> refuse, never assume gold)
#   * the account switch has not tripped
#   * no exposure cap would be exceeded AFTER the trade
#   * a stop exists, priced in money, at a distance the broker will accept
# and after the send, the broker is asked whether it really holds that stop. If it does
# not, the position is closed at once. A live position with no stop is the single state
# this path exists to make impossible.
ENTRY_VERIFY_SECS = float(os.environ.get("ENTRY_VERIFY_SECS", "2.0"))

_day_pl = {"value": 0.0, "day": "", "at": 0.0, "ok": False}
DAY_PL_TTL = float(os.environ.get("DAY_PL_TTL", "300"))


async def realized_today(force=False):
    """Realised profit since midnight UTC, from the broker's closed deals.

    Cached: on a metered connection this is a billed read, and the daily loss limit it
    feeds does not change between two ticks of the same minute. Returns (value, known).
    `known` False means the broker could not answer - callers must not read 0.0 as "flat".
    """
    now = datetime.now(timezone.utc)
    today = now.strftime("%Y-%m-%d")
    if (not force and _day_pl["day"] == today
            and time.time() - _day_pl["at"] < DAY_PL_TTL):
        return _day_pl["value"], _day_pl["ok"]
    if connection is None or not hasattr(connection, "get_deals_by_time_range"):
        return _day_pl["value"], False
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        page = await asyncio.wait_for(
            connection.get_deals_by_time_range(start, now, 0, 1000), timeout=20.0)
    except Exception as e:
        log.warning(f"could not read today's deals: {str(e)[:120]}")
        return _day_pl["value"], False
    deals = (page or {}).get("deals", page if isinstance(page, list) else []) or []
    total = 0.0
    for d in deals:
        if not str(d.get("entryType") or "").upper().endswith("OUT"):
            continue
        for key in ("profit", "commission", "swap"):
            try:
                total += float(d.get(key, 0) or 0)
            except (TypeError, ValueError):
                pass
    _day_pl.update(value=round(total, 2), day=today, at=time.time(), ok=True)
    return _day_pl["value"], True


async def account_snapshot():
    """balance, equity, margin level. Any field may be None when the broker is quiet."""
    if connection is None:
        return None, None, None
    try:
        acct = await asyncio.wait_for(connection.get_account_information(), timeout=8.0)
    except Exception as e:
        log.warning(f"could not read the account: {str(e)[:120]}")
        return None, None, None

    def num(*keys):
        for k in keys:
            try:
                v = acct.get(k)
                if v is not None:
                    return float(v)
            except (TypeError, ValueError):
                continue
        return None

    return num("balance"), num("equity"), num("marginLevel", "margin_level")


async def entry_gate(symbol, lot):
    """Everything that can refuse an entry before a single byte is sent.

    Returns a refusal string, or None when the trade may proceed. Reads the book and
    the account once; both numbers are needed and neither can be guessed.
    """
    if risk is None:
        return ("وحدة الحماية `risk.py` مو موجودة — ما أفتح أي صفقة بدونها. "
                "أرسل `/update`.")
    if not risk.RISK_ENABLED:
        return None
    try:
        book = list(await asyncio.wait_for(connection.get_positions(), timeout=8.0) or [])
    except Exception as e:
        # Not knowing what is already open is not a licence to open more.
        return f"ما كدرت أقرا الصفقات المفتوحة (`{str(e)[:80]}`) — ما أفتح."
    breach = risk.cap_breach(symbol, lot, book, our_magics())
    if breach:
        return breach
    balance, equity, margin = await account_snapshot()
    if balance is None or equity is None:
        return "ما كدرت أقرا رصيد الحساب — ما أفتح."
    day, _known = await realized_today()
    verdict = risk.kill_verdict(balance, equity, margin, day)
    if verdict["tripped"]:
        return "قاطع الأمان شغّال — " + " · ".join(verdict["reasons"])
    return None


async def protected_entry(side, symbol=None, lot=None, magic=None, reason="",
                          cash=None, announce=True):
    """Open one market position carrying a stop the broker itself enforces, or none.

    Returns (opened: bool, message: str). Raises only safety.EntryBlocked, which the
    interlock uses to stop an entry without taking the surrounding loop down.
    """
    symbol = symbol or SYMBOL
    want_lot = float(TRADE_LOT if lot is None else lot)
    magic = MAGIC_BUY if magic is None else magic
    if connection is None:
        return False, "ماكو اتصال بالوسيط — ما فتحت."
    if risk is None:
        return False, ("وحدة الحماية `risk.py` مو موجودة — ما أفتح أي صفقة بدونها. "
                       "أرسل `/update`.")
    if side not in ("buy", "sell"):
        return False, f"اتجاه مو معروف `{side}` — ما فتحت."

    stop_it = await entry_gate(symbol, want_lot)
    if stop_it:
        if ledger is not None:
            ledger.blocked(stop_it, symbol=symbol, detail=reason, lot=want_lot)
        return False, f"🚧 *ما فتحت* — {stop_it}"

    spec = None
    try:
        spec = await grid.symbol_spec(connection, symbol)
        if spec is None or not spec.get("contract"):
            spec = await grid.symbol_spec(connection, symbol, force=True)
    except Exception as e:
        log.warning(f"spec read failed for {symbol}: {str(e)[:120]}")
    if not spec or not spec.get("contract"):
        msg = (f"ما أعرف حجم عقد `{symbol}` عند وسيطك — بدونه كل أرقام الدولار غلط، "
               f"فما أفتح. أرسل `/spec`.")
        if ledger is not None:
            ledger.blocked("unknown contract size", symbol=symbol, detail=reason)
        return False, "🚧 *ما فتحت* — " + msg

    try:
        q = await asyncio.wait_for(connection.get_symbol_price(symbol=symbol), timeout=8.0)
        bid, ask = float(q.get("bid", 0) or 0), float(q.get("ask", 0) or 0)
    except Exception as e:
        return False, f"ما كدرت أقرا سعر `{symbol}`: `{str(e)[:90]}` — ما فتحت."
    if not bid or not ask:
        return False, f"سعر `{symbol}` صفر — ما فتحت."

    ref = ask if side == "buy" else bid
    plan = risk.plan_stop(
        side, ref, want_lot, contract=spec["contract"], digits=int(spec.get("digits") or 2),
        cash=cash, gap=float(spec.get("gap") or 0.0), spread=max(0.0, ask - bid),
        min_lot=float(spec.get("min_lot") or 0.01),
        lot_step=float(spec.get("lot_step") or 0.01))
    if not plan["ok"]:
        if ledger is not None:
            ledger.blocked("no acceptable stop", symbol=symbol, detail=plan["why"])
        return False, "🚧 *ما فتحت* — " + plan["why"]
    sl, lot_final, risk_cash = plan["stop"], plan["lot"], plan["risk"]

    # The lot may have been cut to keep the loss inside its limit; if the smaller size
    # changes which caps apply, ask again rather than assume the first answer still holds.
    if plan["shrank"]:
        again = risk.cap_breach(symbol, lot_final,
                                list(await asyncio.wait_for(connection.get_positions(),
                                                            timeout=8.0) or []),
                                our_magics())
        if again:
            return False, "🚧 *ما فتحت* — " + again

    await refuse_entry(f"market={side}")          # raises EntryBlocked when locked

    maker = (connection.create_market_buy_order if side == "buy"
             else connection.create_market_sell_order)
    try:
        res = await asyncio.wait_for(
            maker(symbol=symbol, volume=lot_final, stop_loss=sl,
                  options={"magic": magic}), timeout=20.0)
    except asyncio.TimeoutError:
        # Unknown is not "no". Say so and do not retry; a retry here is how one
        # intended trade becomes two.
        if ledger is not None:
            ledger.write(ledger.STOP_FAIL, symbol=symbol, side=side, lot=lot_final,
                         why="send timed out", reason=reason)
        return False, ("🚨 *مهلة الإرسال انتهت — ما أعرف إذا وصلت*\n"
                       f"• افتح MT5 وشوف إذا أكو صفقة `{lot_final:g}` على `{symbol}`\n"
                       "• **ما أعيد المحاولة** — `/trades` يبيّن اللي أشوفه")
    except Exception as e:
        if ledger is not None:
            ledger.write(ledger.STOP_FAIL, symbol=symbol, side=side, lot=lot_final,
                         why=f"rejected: {str(e)[:100]}", reason=reason)
        return False, f"❌ *الوسيط رفض الأمر*: `{str(e)[:160]}`"

    # --- the send is not the trade. Ask the broker what it actually holds. ----------
    await asyncio.sleep(ENTRY_VERIFY_SECS)
    pid = None
    try:
        pid = (res or {}).get("positionId") or (res or {}).get("orderId")
    except AttributeError:
        pid = None
    try:
        book = list(await asyncio.wait_for(connection.get_positions(), timeout=10.0) or [])
    except Exception as e:
        if ledger is not None:
            ledger.opened(pid or "?", symbol, side, lot_final, ref, stop=sl,
                          risk=risk_cash, magic=magic, reason=reason,
                          verified=False)
        return True, (f"⚠️ *فتحت بس ما كدرت أتأكد من الوقف*: `{str(e)[:90]}`\n"
                      f"• افحص MT5 بنفسك الآن — المفروض وقف عند `{sl}`")
    mine = [x for x in book if x.get("symbol") == symbol and x.get("magic") == magic]
    pos = next((x for x in mine if str(x.get("id")) == str(pid)), None) if pid else None
    if pos is None and mine:
        pos = sorted(mine, key=lambda x: str(x.get("time") or ""))[-1]
    if pos is None:
        if ledger is not None:
            ledger.write(ledger.STOP_FAIL, symbol=symbol, side=side, lot=lot_final,
                         why="sent but no position found", reason=reason)
        return False, ("🚨 *أرسلت وما ألقى صفقة عند الوسيط* — افحص MT5 بنفسك. "
                       "ما أعيد المحاولة.")
    got = pos.get("stopLoss")
    try:
        got = float(got) if got else 0.0
    except (TypeError, ValueError):
        got = 0.0
    if not got:
        # The one state this whole path exists to prevent. Close it, do not explain it.
        closed_ok = await safe_close_position(pos.get("id"))
        if ledger is not None:
            ledger.write(ledger.STOP_FAIL, id=str(pos.get("id")), symbol=symbol,
                         side=side, lot=lot_final,
                         why="broker dropped the stop",
                         closed=bool(closed_ok), reason=reason)
        if closed_ok:
            return False, ("🛑 *الوسيط ما قبل الوقف — سكّرتها فوراً*\n"
                           "صفقة حقيقية بلا وقف ممنوعة.")
        return False, ("🚨🚨 *صفقة بلا وقف وما كدرت أسكّرها* — **سكّرها من MT5 حالاً.**")

    real_risk = round(abs(float(pos.get("openPrice") or ref) - got)
                      * lot_final * float(spec["contract"]), 2)
    if ledger is not None:
        ledger.opened(pos.get("id"), symbol, side, lot_final,
                      pos.get("openPrice") or ref, stop=got, risk=real_risk,
                      magic=magic, spread=round(ask - bid, 6), reason=reason,
                      contract=spec["contract"], verified=True)
    shrink_line = ("\n• " + plan["why"]) if plan["shrank"] else ""
    msg = (f"✅ *فتحت {('شراء' if side == 'buy' else 'بيع')} `{lot_final:g}` على "
           f"`{symbol}`*\n"
           f"• دخول `{pos.get('openPrice')}` · وقف `{got}` عند الوسيط ومتأكد منه\n"
           f"• أقصى خسارة `{real_risk}$` — يشتغل حتى لو البوت مطفي{shrink_line}")
    if announce:
        await notify(msg)
    return True, msg


async def set_new_buy_anchor(manual=False):
    global buy_anchor, buy_waiting, peak_buy_profit
    if not connection:
        return
    try:
        p = await asyncio.wait_for(connection.get_symbol_price(symbol=SYMBOL), timeout=3.0)
        ask = p.get("ask", 0)
        if ask == 0:
            return
        buy_anchor, buy_waiting, peak_buy_profit = ask, False, 0.0
        src = "يدويا 🎯" if manual else "تلقائيا 🚀"
        ok, why = await protected_entry("buy", SYMBOL, TRADE_LOT, MAGIC_BUY,
                                        reason=f"anchor {src}", announce=False)
        if not ok:
            # The anchor was set before the send and must not stay set on a refusal:
            # a side that believes it holds a trade it never opened waits for ever.
            buy_anchor, buy_waiting, peak_buy_profit = None, False, 0.0
            await notify(why)
            return
        await notify(act("🟢 افتح صفقة شراء (BUY)", f"• السعر التقريبي: `{buy_anchor}`")
                     or f"🟢 **ارتكاز شراء جديد ({src}):**\n• السعر: `{buy_anchor}`")
        await notify(why)
    except Exception as e:
        log.error(f"Buy err: {e}", exc_info=True)


async def set_new_sell_anchor(manual=False):
    global sell_anchor, sell_waiting, peak_sell_profit
    if not connection:
        return
    try:
        p = await asyncio.wait_for(connection.get_symbol_price(symbol=SYMBOL), timeout=3.0)
        bid = p.get("bid", 0)
        if bid == 0:
            return
        sell_anchor, sell_waiting, peak_sell_profit = bid, False, 0.0
        src = "يدويا 🎯" if manual else "تلقائيا 📉"
        ok, why = await protected_entry("sell", SYMBOL, TRADE_LOT, MAGIC_SELL,
                                        reason=f"anchor {src}", announce=False)
        if not ok:
            sell_anchor, sell_waiting, peak_sell_profit = None, False, 0.0
            await notify(why)
            return
        await notify(act("🔴 افتح صفقة بيع (SELL)", f"• السعر التقريبي: `{sell_anchor}`")
                     or f"🔴 **ارتكاز بيع جديد ({src}):**\n• السعر: `{sell_anchor}`")
        await notify(why)
    except Exception as e:
        log.error(f"Sell err: {e}", exc_info=True)


def trail_rule_line():
    """One line that states the harvest rule exactly as it will behave.

    It used to read PULLBACK_PCT, which stopped governing anything the moment the
    give-back moved into grid.take_giveback. /check and /lot then announced a rule
    the bot did not follow, from a number the owner could change with no effect.
    Reading the live owner of the rule is the only way this line can be true.
    """
    try:
        pct = float(grid.TRADE_GIVEBACK_PCT)
        arm = float(grid.GIVEBACK_ARM_CASH)
    except Exception:
        return "`?` — وحدة الشبكة مو محمّلة"
    if pct <= 0:
        return "⛔️ مطفية — `/setkey pct 10` يشغّلها"
    return (f"`{pct:g}%` من أعلى ربح توصله الصفقة، بعد ما تعدّي `{arm:g}$` "
            f"(قمة `20$` ← يغلق عند `{round(20 * (1 - pct / 100.0), 2)}$`)")


def user_took_over(p):
    """A take profit on a bot trade can only have come from the user.

    The bot opens every position bare — magic number only, no TP — so a TP showing up on
    one means the user set a target by hand in MT5. Two owners closing the same trade is
    how a position gets closed at the wrong moment, so the bot steps off instead.

    A stop loss deliberately does NOT count. A stop and the harvest rule do not compete:
    the stop only decides how much the trade may lose, the harvest only when a winner is
    taken, so the bot goes on managing a trade the user has protected.
    """
    tp = p.get("takeProfit")
    try:
        return tp is not None and float(tp) > 0
    except (TypeError, ValueError):
        return False


def has_stop_loss(p):
    sl = p.get("stopLoss")
    try:
        return sl is not None and float(sl) > 0
    except (TypeError, ValueError):
        return False


async def note_external_closes(mine):
    """Report a bot trade that disappeared without the bot closing it.

    A stop loss the user attached fires at the broker, not here. Without this the position
    would simply vanish: no message, no tally, and the side left holding an anchor it never
    re-enters — the bot would look alive while doing nothing at all.
    """
    global tracked_positions, buy_anchor, sell_anchor
    global buy_waiting, sell_waiting, peak_buy_profit, peak_sell_profit
    live = {p.get("id") for p in mine}
    for pid, info in list(tracked_positions.items()):
        if pid in live:
            info["missing"] = 0
            continue
        # One empty read can be a resync, not a close. Confirm it before saying anything.
        info["missing"] = info.get("missing", 0) + 1
        if info["missing"] < 2:
            continue
        tracked_positions.pop(pid, None)
        is_buy, side = info["buy"], ("الشراء" if info["buy"] else "البيع")
        if is_buy:
            buy_anchor, buy_waiting, peak_buy_profit = None, False, 0.0
        else:
            sell_anchor, sell_waiting, peak_sell_profit = None, False, 0.0
        await notify(
            f"🛑 *صفقة {side} انغلقت من المنصة مو مني*\n\n"
            f"• غالباً الستوب لوز اللي حاططه عليها، أو أغلقتها بيدك.\n"
            f"• آخر نتيجة شفتها عليها: `{round(info['profit'], 2)}$` — تقريبية، الرقم الدقيق بكشف حسابك.\n"
            f"• ما أعيد الدخول تلقائياً بعد ستوب، فجانب {side} صار فاضي.\n\n"
            "اضغط ارتكاز جديد لما تريد تكمل.")
    for p in mine:
        pid = p.get("id")
        entry = tracked_positions.setdefault(pid, {"buy": p.get("magic") == MAGIC_BUY, "profit": 0.0})
        entry["missing"] = 0
        try:
            entry["profit"] = float(p.get("unrealizedProfit", 0.0) or 0.0)
        except (TypeError, ValueError):
            pass


async def review_handovers(mine):
    """Announce a trade the user has taken over, and one he has handed back."""
    global handed_over_ids, buy_anchor, sell_anchor
    global buy_waiting, sell_waiting, peak_buy_profit, peak_sell_profit
    for p in mine:
        pid = p.get("id")
        is_buy = p.get("magic") == MAGIC_BUY
        side = "الشراء" if is_buy else "البيع"
        if user_took_over(p):
            if pid in handed_over_ids:
                continue
            handed_over_ids.add(pid)
            # The side goes idle rather than re-entering: the user is driving this one now.
            if is_buy:
                buy_anchor, buy_waiting, peak_buy_profit = None, False, 0.0
            else:
                sell_anchor, sell_waiting, peak_sell_profit = None, False, 0.0
            await notify(
                f"🤝 *سلّمتك الصفقة* — {side} `{p.get('volume')}`\n\n"
                f"• حطّيت عليها هدف `{p.get('takeProfit')}` بنفسك، فرفعت يدي عنها تماماً.\n"
                "• ما أغلقها ولا أحصدها، ولا يشملها زر «إغلاق جميع صفقات البوت».\n"
                f"• جانب {side} صار فاضي — اضغط ارتكاز جديد وقت ما تريد.\n\n"
                "تريدني أرجع أتحكم بيها؟ شيل الهدف من المنصة وأرجع لها فوراً.")
        elif pid in handed_over_ids:
            handed_over_ids.discard(pid)
            await notify(f"↩️ *رجعت أتحكم بصفقة {side}* — شلت الهدف عنها، فرجعت تحت إدارتي بنفس الحدود.")
    handed_over_ids &= {p.get("id") for p in mine}   # a closed trade must not linger here


# --- TradingView webhook -------------------------------------------------------------
BUY_WORDS = ("buy", "long", "شراء")
SELL_WORDS = ("sell", "short", "بيع")
CLOSE_WORDS = ("close", "exit", "flat", "اغلاق", "إغلاق", "اغلق", "أغلق")
HOOK_LABEL = {"buy": "🟢 شراء", "sell": "🔴 بيع", "close": "🚪 إغلاق"}


def read_signal(body):
    """Work out what an alert is asking for, from JSON or from plain text.

    The user writes the alert message himself in TradingView, so this reads intent rather
    than a fixed format: an Arabic 'فرصة شراء', an English 'buy', or a JSON payload all
    arrive here. A message carrying both sides is refused rather than guessed at — opening
    the wrong direction costs real money.
    """
    text = (body or "").strip()
    if text.startswith("{"):
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                text = " ".join(str(v) for v in data.values())
        except Exception:
            pass
    low = text.lower()
    if any(w in low for w in CLOSE_WORDS):
        return "close", text
    hit_buy = any(w in low for w in BUY_WORDS)
    hit_sell = any(w in low for w in SELL_WORDS)
    if hit_buy == hit_sell:          # both, or neither: never guess a direction
        return None, text
    return ("buy" if hit_buy else "sell"), text


async def open_bot_positions():
    """Every position the bot owns and still controls. Reads only — closes nothing."""
    if not connection:
        return []
    released = set(grid.load().get("released", [])) if grid is not None else set()
    magics = (MAGIC_BUY, MAGIC_SELL) + (grid.MAGICS if grid is not None else ())
    all_pos = await asyncio.wait_for(connection.get_positions(), timeout=6.0)
    return [p for p in all_pos
            if p.get("id") not in released
            and p.get("symbol") == SYMBOL and p.get("magic") in magics]


async def close_bot_positions():
    """Close every position the bot owns and still controls. Returns (closed, left alone)."""
    if not connection:
        return 0, 0
    closed, skipped = 0, 0
    # Trades handed to the user are his. A panic close that takes them anyway makes the
    # handover a lie, and he is the one holding the consequences.
    released = set(grid.load().get("released", [])) if grid is not None else set()
    all_pos = await asyncio.wait_for(connection.get_positions(), timeout=4.0)
    for p in all_pos:
        if p.get("id") in released:
            skipped += 1
            continue
        magics = (MAGIC_BUY, MAGIC_SELL) + (grid.MAGICS if grid is not None else ())
        if p.get("symbol") != SYMBOL or p.get("magic") not in magics:
            continue
        # The handover rule reads a take profit as "the user took this one over", which is
        # only true for anchor trades: the grid attaches its own TP to every order, so the
        # same test there would quietly exempt the entire grid from the panic button.
        if p.get("magic") in (MAGIC_BUY, MAGIC_SELL) and user_took_over(p):
            skipped += 1
            continue
        try:
            await asyncio.wait_for(connection.close_position(p["id"]), timeout=5.0)
            tracked_positions.pop(p["id"], None)
            closed += 1
        except Exception as e:
            log.warning(f"failed closing {p.get('id')}: {e}")
    # Closing positions while twenty stop orders stay armed is not stopping: the next tick
    # fills them again. Whatever closes the grid's trades disarms the grid.
    if grid is not None and hasattr(connection, "cancel_order"):
        try:
            await grid.cancel_all(connection)
        except Exception as e:
            log.warning(f"could not cancel grid orders while closing: {e}")
    return closed, skipped


async def on_hook_signal(body, ip):
    """Act on one alert. Runs after the HTTP reply, never inside it."""
    global hook_last, hook_count
    action, text = read_signal(body)
    short = (text.strip()[:200] or "(رسالة فارغة)")
    hook_count += 1
    hook_last = (datetime.now(timezone.utc).strftime("%H:%M:%S UTC"), action or "غير مفهومة", short[:120])
    log.info(f"webhook signal from {ip}: action={action} body={text[:120]!r}")

    if action is None:
        await notify(f"📡 *وصلت إشارة من TradingView* بس ما عرفت شتريد:\n`{short}`\n\n"
                     "لازم نص التنبيه يحتوي *شراء* أو *بيع* (أو buy / sell) — وحدة منهم مو الثنتين.")
        return
    label = HOOK_LABEL[action]
    if HOOK_MODE != "trade":
        await notify(f"📡 *إشارة {label} من TradingView*\n`{short}`\n\n"
                     "👁 وضع المراقبة — ما نفّذت شي.\n"
                     "لما تتأكد إن الإشارات تجيك صح وبوقتها، أرسل `/hook trade`.")
        return
    if not bot_active:
        await notify(f"📡 إشارة {label} وصلت، بس النظام مطفي من اللوحة — ما نفّذت.")
        return
    if not await wake_for_execution("إشارة TradingView"):
        await notify(f"📡 إشارة {label} وصلت بس ما كدرت أجهّز الحساب بالوقت — ما نفّذت.")
        return
    try:
        if action == "buy":
            await set_new_buy_anchor(manual=True)
        elif action == "sell":
            await set_new_sell_anchor(manual=True)
        else:
            closed, skipped = await close_bot_positions()
            msg = f"📡 إشارة إغلاق من TradingView — أغلقت `{closed}` صفقة."
            if skipped:
                msg += f"\n🤝 تركت `{skipped}` صفقة سلّمتها لك."
            await notify(msg)
    except Exception as e:
        log.error(f"webhook execution failed: {e}", exc_info=True)
        await notify(f"⚠️ إشارة {label} وصلت بس التنفيذ فشل: `{str(e)[:200]}`")


async def hook_server():
    """A tiny HTTP endpoint for TradingView alerts.

    Hand-rolled rather than pulling in a web framework: one route, one method, and the bot
    already has enough moving parts. The reply goes out before any trading work starts,
    because TradingView cancels a request that takes longer than three seconds.
    """
    if not (HOOK_ENABLED and HOOK_SECRET):
        log.info("webhook listener off (disabled or no secret)")
        return
    allow = {ip.strip() for ip in HOOK_ALLOW_IPS.split(",") if ip.strip()}
    want_path = f"/hook/{HOOK_SECRET}"

    async def handle(reader, writer):
        ok, body, ip = False, "", "?"
        try:
            peer = writer.get_extra_info("peername")
            ip = peer[0] if peer else "?"
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5.0)
            lines = head.decode("latin-1").split("\r\n")
            parts = lines[0].split()
            method, path = (parts + ["", ""])[:2]
            length = 0
            for h in lines[1:]:
                if h.lower().startswith("content-length:"):
                    try:
                        length = max(0, min(int(h.split(":", 1)[1].strip()), HOOK_MAX_BODY))
                    except ValueError:
                        length = 0
            if length:
                raw = await asyncio.wait_for(reader.readexactly(length), timeout=5.0)
                body = raw.decode("utf-8", "replace")
            ok = (method.upper() == "POST"
                  and hmac.compare_digest(path.strip(), want_path)
                  and (not allow or ip in allow))
            if not ok:
                log.warning(f"webhook rejected from {ip}: {method} {path[:40]}")
            status = b"200 OK" if ok else b"403 Forbidden"
            writer.write(b"HTTP/1.1 " + status + b"\r\nContent-Type: text/plain\r\n"
                         b"Content-Length: 2\r\nConnection: close\r\n\r\nok")
            await writer.drain()
        except Exception as e:
            ok = False
            log.warning(f"webhook request from {ip} failed: {e}")
        finally:
            try:
                writer.close()
            except Exception:
                pass
        if ok:   # answered first, traded second
            asyncio.create_task(on_hook_signal(body, ip))

    global hook_bound_port
    server = None
    # Port 80 needs a capability the unit file may not have yet. Falling back keeps the
    # endpoint alive on 8080; shouting about it on every restart only trains the user to
    # ignore the bot's messages, so the state is reported by /hook instead.
    for port in (HOOK_PORT, 8080) if HOOK_PORT < 1024 else (HOOK_PORT,):
        try:
            server = await asyncio.start_server(handle, "0.0.0.0", port)
            hook_bound_port = port
            break
        except Exception as e:
            log.warning(f"webhook could not bind port {port}: {e}")
    if server is None:
        hook_bound_port = None
        log.error("webhook listener could not bind any port")
        return
    log.info(f"webhook listening on 0.0.0.0:{hook_bound_port}{want_path}")
    async with server:
        await server.serve_forever()


def hook_status_text():
    port = hook_bound_port or HOOK_PORT
    host = HOOK_HOST or "<عنوان-السيرفر>"
    secret = HOOK_SECRET or "<السر>"
    url = (f"http://{host}/hook/{secret}" if port == 80 else
           f"https://{host}/hook/{secret}" if port == 443 else
           f"http://{host}:{port}/hook/{secret}")
    state = ("🚀 *تنفيذ* — الإشارة تفتح صفقة فعلية" if HOOK_MODE == "trade"
             else "👁 *مراقبة* — يخبرك بالإشارة بدون تنفيذ")
    lines = [
        "📡 *ربط TradingView*", "",
        f"• الحالة: {'✅ شغال' if HOOK_ENABLED and HOOK_SECRET else '❌ مطفي'}",
        f"• الوضع: {state}",
        f"• المنفذ: `{hook_bound_port or 'ماكو'}`" + (
            f" ⚠️ طلبنا `{HOOK_PORT}` بس ما انفتح — TradingView ما يرسل إلا على 80 أو 443"
            if hook_bound_port != HOOK_PORT else ""),
        f"• إشارات وصلت: `{hook_count}`",
    ]
    if hook_last:
        when, act, body = hook_last
        lines.append(f"• آخر إشارة: `{when}` → *{act}*\n  `{body}`")
    lines += ["", "*الرابط اللي تحطه بخانة Webhook URL:*", f"`{url}`", "",
              "*نص التنبيه:* اكتب فيه كلمة `شراء` أو `بيع` — وحدة بس.", "",
              "`/hook trade` للتنفيذ · `/hook watch` للمراقبة"]
    return "\n".join(lines)


def fetch_missing_modules():
    """Download any shipped module that is not on disk yet.

    A new module used to need two /update rounds: the first brought a range_harvester.py
    that knew about the file, the second actually fetched it. One round is enough now.
    """
    missing = [n for n in CODE_FILES if not os.path.exists(os.path.join(BASE_DIR, n))]
    if not missing:
        return []
    curl = ["curl", "-fsSL", "--connect-timeout", "15", "--retry", "2"]
    if os.environ.get("FORCE_IPV4", "0") in ("1", "true", "yes"):
        curl.append("-4")
    got = []
    for name in missing:
        dest = os.path.join(BASE_DIR, name + ".new")
        try:
            r = subprocess.run(curl + [f"{RAW_BASE}/{name}", "-o", dest],
                               capture_output=True, text=True, timeout=120)
            if r.returncode != 0:
                log.warning(f"could not fetch missing module {name}: {r.stderr[:160]}")
                continue
            c = subprocess.run([sys.executable, "-m", "py_compile", dest],
                               capture_output=True, text=True, timeout=60)
            if c.returncode != 0:
                log.warning(f"missing module {name} does not compile; ignoring it")
                os.remove(dest)
                continue
            os.replace(dest, os.path.join(BASE_DIR, name))
            got.append(name)
        except Exception as e:
            log.warning(f"fetching {name} failed: {e}")
    return got


async def handle_grid_command(text):
    """/grid — state and settings. /grid on | off | reset | now."""
    if grid is None:
        await send_long("⚠️ وحدة الشبكة غير موجودة — أرسل `/update` مرة ثانية.", markup=keyboard())
        return
    arg = text.split(maxsplit=1)[1].strip().lower() if len(text.split(maxsplit=1)) > 1 else ""
    if arg in ("on", "تشغيل"):
        grid.reset()                       # clears any halt left over from a stop
        grid.notices_reset()               # a command you typed always gets an answer
        write_env_value("GRID_ENABLED", "1")
        # "It will arm at the current price as soon as I am back" was said on a Saturday,
        # on gold, with the market shut until Sunday evening. True in the end, wildly
        # misleading in the moment - and it hid the fact that the instrument was still
        # gold when he believed he had moved to bitcoin.
        when = ("" if not market_closed() else
                "\n⏳ *بس السوق مغلق الآن* — ما راح تنصب شي قبل ما يفتح.")
        # Turning the grid on while the SYSTEM is paused does nothing at all, and used
        # to say so nowhere. This is the one place he is guaranteed to be looking.
        if os.environ.get("BOT_ACTIVE", "1") in ("0", "false", "no"):
            when += ("\n⏸ *وانتبه: النظام موقوف* — لازم `/resume` وإلا ما تنصب "
                     "الشبكة ولا أمر واحد.")
        await send_long(f"🕸 *شغّلت الشبكة.*\n{whoami_line()}\n"
                        f"تنصب نفسها على السعر الحالي أول ما أرجع.{when}\n"
                        "♻️ أعيد التشغيل...")
        os._exit(0)
    if arg in ("off", "stop", "ايقاف", "إيقاف"):
        if connection is not None:
            try:
                closed, booked, cancelled = await grid.teardown(connection)
                await send_long(f"🧹 أغلقت `{closed}` صفقة شبكة (`{booked:g}$`) "
                                f"وألغيت `{cancelled}` أمر معلّق.")
            except Exception as e:
                await send_long(f"⚠️ ما كدرت أنظّف الشبكة: `{str(e)[:200]}`")
        grid.reset()
        write_env_value("GRID_ENABLED", "0")
        await send_long("🛑 أطفيت الشبكة.\n♻️ أعيد التشغيل...")
        os._exit(0)
    if arg in ("down", "sell", "short", "هبوط", "بيع",
               "up", "buy", "long", "صعود", "شراء",
               "both", "all", "الاثنين", "كلها"):
        want = {"down": "down", "sell": "down", "short": "down", "هبوط": "down", "بيع": "down",
                "up": "up", "buy": "up", "long": "up", "صعود": "up", "شراء": "up"}.get(arg, "both")
        if want == grid.GRID_BIAS:
            await send_long(f"الاتجاه مثبّت أصلاً على *{grid.bias_text()}* — ما غيّرت شي.",
                            markup=keyboard())
            return
        # Pull the standing ladder first. Leaving it armed would keep the side the user
        # just stood down filling at the broker, which is the same hole the panel switch
        # had: the bot stops deciding, the broker keeps executing.
        cancelled = 0
        if connection is not None:
            try:
                cancelled = await grid.cancel_all(connection)
            except Exception as e:
                await send_long(f"⚠️ ما كدرت ألغي الأوامر القديمة: `{str(e)[:150]}`\n"
                                "ما غيّرت الاتجاه — ألغها من المنصة وجرّب مرة ثانية.",
                                markup=keyboard())
                return
        held = await grid.grid_positions(connection) if connection is not None else []
        write_env_value("GRID_BIAS", want)
        st = grid.load()
        st["armed"] = False
        st["crowded"] = False
        st["halted"] = False
        st["halt_reason"] = ""
        grid.save(st)
        grid.notices_reset()
        label = {"down": "هبوط فقط (بيع) 🔻", "up": "صعود فقط (شراء) 🔺"}.get(want, "الاثنين ↔️")
        lines = [f"🎯 *ثبّتت الاتجاه على: {label}*", ""]
        if want != "both":
            side_ar = "بيع" if want == "down" else "شراء"
            other_ar = "الشراء" if want == "down" else "البيع"
            lines += [f"• من الآن ما أفتح ولا صفقة {other_ar} — لا نصب ولا سدّ فجوات",
                      f"• السلّم الجاي كله أوامر {side_ar} ويتبع السعر",
                      "• والهامش ينص لأن جهة وحدة بس"]
        else:
            lines.append("• رجعت أنصب الجهتين مثل الأول")
        lines.append(f"• ألغيت `{cancelled}` أمر معلّق")
        if held:
            lines += [f"• تركت `{len(held)}` صفقة مفتوحة مثل ما هي — بوقفها وتأمينها",
                      "  (ما أغلق شي عند تغيير الاتجاه)"]
        lines.append("\n♻️ أعيد التشغيل وأنصب من جديد...")
        await send_long("\n".join(lines))
        await asyncio.sleep(1.0)
        os._exit(0)
    if arg in ("rearm", "relay", "نصب", "تنصيب", "جديد"):
        # Re-lay the ladder around the current price without touching what is open. The
        # positions stay, keep their stops, and still count toward GRID_MAX_POSITIONS.
        if connection is None:
            # Typed seconds after a restart the connection is simply not up yet. A flat
            # refusal reads as a fault and sends the owner hunting for one; the honest
            # answer is "wait a moment", so wait a moment. And say the engine lays the
            # ladder by itself anyway - rearm is for re-centring, not for starting.
            for _ in range(20):
                await asyncio.sleep(1.0)
                if connection is not None:
                    break
        if connection is None:
            await send_long("⏳ الاتصال لسه ما جهز — جرّب بعد شوي.\n"
                            "• وما تحتاج `/grid rearm` حتى تبدأ: المحرك ينصب لحاله أول "
                            "ما يتصل\n"
                            "• `rearm` للتوسيط من جديد على سعر حالي", markup=keyboard())
            return
        try:
            held = await grid.grid_positions(connection)
            cancelled = await grid.cancel_all(connection)
        except Exception as e:
            await send_long(f"⚠️ فشل: `{str(e)[:200]}`\nما غيّرت شي.", markup=keyboard())
            return
        st = grid.load()
        st["armed"] = False
        st["crowded"] = False
        grid.save(st)
        grid.notices_reset()
        room = max(0, grid.GRID_MAX_POSITIONS - len(held))
        lots = grid.ladder(base=grid.recovery_base(st.get("loss_streak", 0)))
        shown = ", ".join(f"{x:g}" for x in lots[:6])
        # Do not promise a ladder the engine cannot lay. At the position cap it will not
        # arm at all, and saying "خلال ثواني" there is what made a saved lot look unsaved.
        tail = (f"أنصب السلّم من جديد على السعر الحالي خلال ثواني...\n"
                f"• السلّم الجاي: `{shown} …`" if room > 0 else
                f"⚠️ *بس ما راح أنصب سلّم جديد هسه* — `{len(held)}` صفقة مفتوحة "
                f"وهذا سقف الصفقات (`{grid.GRID_MAX_POSITIONS}`).\n"
                f"• السلّم الجاي جاهز بإعداداتك الجديدة: `{shown} …`\n"
                f"• ينصب تلقائياً أول ما تنفك صفقة وحدة\n"
                f"• تريده فوراً؟ سكّر صفقة بالمنصة، أو ارفع السقف "
                f"بـ `/setkey gridmaxpos 10`")
        await send_long(
            "🕸 *أعيد نصب الشبكة بدون إغلاق*\n\n"
            f"• ألغيت `{cancelled}` أمر معلّق\n"
            f"• تركت `{len(held)}` صفقة مفتوحة مثل ما هي — بوقفها وتأمينها\n"
            f"• المساحة المتبقية: `{room}` صفقة\n\n" + tail)
        return
    if arg in ("reset", "تصفير", "center", "centre", "recenter", "تمركز"):
        # Clearing the state alone was a footgun: the engine would arm a fresh ladder on
        # top of the pending orders still sitting at the broker and double every level.
        if connection is None:
            grid.reset()
            await send_long("🔄 صفّرت حالة الشبكة. ماكو اتصال حالياً، فما كدرت أنظّف "
                            "الأوامر القديمة — افحصها بالمنصة قبل ما ترجع تشغّل.",
                            markup=keyboard())
            return
        try:
            closed, booked, cancelled = await grid.teardown(connection)
        except Exception as e:
            await send_long(f"⚠️ ما كدرت أنظّف الشبكة: `{str(e)[:200]}`\n"
                            "ما صفّرت شي — جرب مرة ثانية.", markup=keyboard())
            return
        grid.reset()
        await send_long(
            "🎯 *أعدت التمركز*\n\n"
            f"• أغلقت `{closed}` صفقة شبكة (`{booked:+g}$`)\n"
            f"• ألغيت `{cancelled}` أمر معلّق\n"
            "• صفقاتك المسلّمة ما لمستها\n\n"
            "🕸 أنصبها من جديد على السعر الحالي خلال ثواني...")
        return
    balance, px = 0.0, 0.0
    if connection is not None:
        try:
            acct = await asyncio.wait_for(connection.get_account_information(), timeout=6.0)
            balance = float(acct.get("balance", 0) or 0)
        except Exception:
            pass
    sp = 0.0
    try:   # free when reads are free, and the panel is useless without it on crypto
        q = await market_price(SYMBOL)
        _b, _a = float(q.get("bid", 0) or 0), float(q.get("ask", 0) or 0)
        px = (_b + _a) / 2.0
        sp = max(0.0, _a - _b)
    except Exception:
        pass
    await send_long(grid.status_text(balance, px, sp), markup=keyboard())


_entry_refusal_at = 0.0


async def refuse_entry(what=""):
    """Let the interlock stop an entry WITHOUT taking the loop down with it.

    The raise was planted inline in four market-order paths, three of them inside
    loops whose except clause does not exist. A lock that kills the engine also
    kills the protection running beside it - and the whole point of this lock is
    that closing and guarding stay alive while opening does not.
    """
    global _entry_refusal_at
    locked, line = safety.entry_lock_state(connection)
    if not locked:
        return
    if time.time() - _entry_refusal_at > 900:
        _entry_refusal_at = time.time()
        await notify("%s\n• ما فتحت صفقة جديدة — والحراسة على المفتوح شغالة مثل ما هي" % line)
    raise safety.EntryBlocked("entry refused by the interlock %s" % what)


async def open_test_trade():
    """Send exactly one live 0.01 order with a mandatory broker stop, or send none.

    Order of operations is the whole design, and it is not the obvious one:
      1. read the price and work out a stop the broker will actually accept
      2. SPEND the permit, on disk, fsynced
      3. only then send
      4. a timeout marks the outcome UNKNOWN and stops - never retries
      5. confirm the broker really holds the stop, and close at once if it does not
    Spending after a successful send would be simpler and wrong: the gap between
    sending and recording is where one permitted trade becomes an endless loop.
    """
    d = safety.test_permit()
    if not d or d.get("state") != "granted":
        await send_long("ماكو إذن فعّال. `/testtrade buy` أو `/testtrade sell`.",
                        markup=keyboard())
        return
    if connection is None:
        await send_long("ماكو اتصال بالوسيط — `/check`.", markup=keyboard())
        return
    side, lot = d["side"], float(d["lot"])
    want = float(d["sl_dollars"])

    try:
        px = await asyncio.wait_for(connection.get_symbol_price(symbol=SYMBOL), timeout=8.0)
        bid, ask = float(px.get("bid", 0) or 0), float(px.get("ask", 0) or 0)
    except Exception as e:
        await send_long(f"ما كدرت أقرا السعر: `{str(e)[:150]}` — ما أرسلت شي.",
                        markup=keyboard())
        return
    if not bid or not ask:
        await send_long("السعر صفر — ما أرسلت شي.", markup=keyboard())
        return
    spread = max(0.0, ask - bid)
    gap = 0.0
    try:
        gap = float(await grid.broker_stop_gap(connection, SYMBOL) or 0.0)
    except Exception:
        gap = 0.0
    # The broker refuses a stop closer than `gap`; the spread eats into the distance
    # on top of that. Take whichever is larger so the order is not bounced, and say
    # so, rather than sending 3$ and reading a rejection the owner cannot decode.
    dist = round(max(want, gap + spread + 0.10), 2)
    entry = ask if side == "buy" else bid
    sl = round(entry - dist, 2) if side == "buy" else round(entry + dist, 2)
    risk = round(dist * lot * float(getattr(grid, "GRID_CONTRACT", 100.0)), 2)

    token, err = safety.consume_test_permit(side, lot)      # ON DISK, BEFORE sending
    if err:
        await send_long(f"ما أرسلت: {err}", markup=keyboard())
        return

    maker = (connection.create_market_buy_order if side == "buy"
             else connection.create_market_sell_order)
    await send_long(f"📤 *أرسل صفقة الاختبار*\n"
                    f"• `{side}` `{lot:g}` على `{SYMBOL}`\n"
                    f"• وقف `{sl}` — بُعد `{dist}$` = خسارة `{risk}$`\n"
                    f"• الإذن انصرف قبل الإرسال — ماكو صفقة ثانية مهما صار")
    try:
        safety.require_entry_permission(stop_loss=sl, lot=lot, conn=connection,
                                        permit=token)
        await asyncio.wait_for(
            maker(symbol=SYMBOL, volume=lot, stop_loss=sl,
                  options={"magic": safety.MAGIC_TEST}), timeout=20.0)
    except asyncio.TimeoutError:
        safety.mark_permit_unknown("send timed out")
        await send_long(
            "🚨 *مهلة الإرسال انتهت — الحالة مجهولة*\n"
            "• ممكن الأمر وصل وممكن لا. **ما أعيد المحاولة.**\n"
            "• افتح MT5 الآن وشوف إذا أكو صفقة `0.01`\n"
            "• إذا أكو وما عليها وقف — سكّرها بيدك فوراً\n"
            "• `/trades` يبيّن اللي أشوفه أنا", markup=keyboard())
        return
    except Exception as e:
        safety.mark_permit_unknown(f"send failed: {str(e)[:120]}")
        await send_long(
            f"❌ *الوسيط رفض الأمر*: `{str(e)[:200]}`\n"
            f"• الإذن انصرف ولا يرجع تلقائياً — `/testtrade {side}` يعطي إذناً جديداً\n"
            f"• تأكد من MT5 قبلها إنه فعلاً ماكو صفقة", markup=keyboard())
        return

    await asyncio.sleep(2.0)
    try:
        pos = await asyncio.wait_for(connection.get_positions(), timeout=10.0) or []
    except Exception as e:
        safety.mark_permit_done(note="opened, could not verify")
        await send_long(f"⚠️ انفتحت بس ما كدرت أتأكد من الوقف: `{str(e)[:150]}`\n"
                        f"• افحص MT5 بنفسك الآن", markup=keyboard())
        return
    ours = [p for p in pos if p.get("magic") == safety.MAGIC_TEST
            and p.get("symbol") == SYMBOL]
    if not ours:
        safety.mark_permit_unknown("no position found after send")
        await send_long("🚨 *أرسلت وما ألقى صفقة* — افحص MT5 بنفسك. ما أعيد المحاولة.",
                        markup=keyboard())
        return
    p = ours[0]
    got = p.get("stopLoss")
    try:
        got = float(got) if got else 0.0
    except (TypeError, ValueError):
        got = 0.0
    if not got:
        # A live position with no stop is the one state this mode promised never to
        # produce. Close it immediately rather than explain it.
        try:
            await asyncio.wait_for(connection.close_position(p["id"]), timeout=10.0)
            safety.mark_permit_done(p.get("id"), "closed: broker dropped the stop")
            await send_long("🛑 *الوسيط ما قبل الوقف — سكّرتها فوراً*\n"
                            "صفقة حقيقية بلا وقف ممنوعة بهذا الوضع.", markup=keyboard())
        except Exception as e:
            safety.mark_permit_done(p.get("id"), "NO STOP, close failed")
            await send_long(f"🚨🚨 *صفقة بلا وقف وما كدرت أسكّرها*: `{str(e)[:150]}`\n"
                            f"**سكّرها من MT5 حالاً.**", markup=keyboard())
        return
    safety.mark_permit_done(p.get("id"), "open with a verified stop")
    await send_long(
        f"✅ *انفتحت وعليها وقف حقيقي عند الوسيط*\n"
        f"• رقمها `{p.get('id')}` · دخول `{p.get('openPrice')}`\n"
        f"• الوقف `{got}` — لازم تشوف الخط بالـMT5 على نفس الرقم\n"
        f"• أقصى خسارة متوقعة `{risk}$` (الفجوات ممكن تتعداها)\n"
        f"• ماكو صفقة ثانية: الإذن انتهى\n"
        f"• `/stop` يغلقها فوراً", markup=keyboard())


async def handle_testtrade(text):
    """/testtrade [buy|sell|off|go] - the single-trade execution test."""
    parts = text.split()
    arg = parts[1].strip().lower() if len(parts) > 1 else ""
    if arg in ("off", "cancel", "الغاء", "إلغاء"):
        ok = safety.revoke_test_permit()
        await send_long("⛔️ سحبت الإذن." if ok else "ماكو إذن أصلاً.", markup=keyboard())
        return
    if arg in ("buy", "sell", "شراء", "بيع"):
        side = "buy" if arg in ("buy", "شراء") else "sell"
        ok, msg = safety.grant_test_permit(side)
        if not ok:
            await send_long(f"❌ {msg}", markup=keyboard())
            return
        await send_long(
            f"🟡 *إذن صفقة اختبار واحدة*\n"
            f"• `{side}` · `{safety.TEST_LOT_CAP:g}` لوت · وقف `{safety.TEST_SL_DOLLARS:g}$`\n"
            f"• ينتهي بعد `{safety.TEST_TTL_SECS // 60}` دقيقة إذا ما استعملته\n"
            f"• الشبكة والتعزيز وإعادة الدخول تبقى مقفلة\n\n"
            f"`/testtrade go` ينفّذ · `/testtrade off` يسحب", markup=keyboard())
        return
    if arg in ("go", "run", "نفذ", "نفّذ"):
        await open_test_trade()
        return
    await send_long(
        f"🧪 *وضع اختبار التنفيذ*\n{safety.permit_line()}\n\n"
        f"`/testtrade buy` · `/testtrade sell` — يعطي إذن صفقة **وحدة**\n"
        f"`/testtrade go` — ينفّذها\n"
        f"`/testtrade off` — يسحب الإذن\n\n"
        f"الحدود: `{safety.TEST_LOT_CAP:g}` لوت · وقف `{safety.TEST_SL_DOLLARS:g}$` إلزامي "
        f"· صفقة وحدة ما تتكرر ولو انطفى البوت", markup=keyboard())


async def handle_rollback():
    """Put the previous version back after a bad update, from Telegram.

    /update keeps a copy of what was running. Without a way to ask for it back the
    owner's only recovery was SSH, which he does not have - so a working backup he
    could not reach was the same as no backup at all.
    """
    names = CODE_FILES + ("requirements.txt",)
    have = [n for n in names if os.path.exists(os.path.join(BACKUP_DIR, n))]
    if not have:
        await send_long(
            "ماكو نسخة احتياطية محفوظة — تننشأ أول مرة تسوي بيها `/update` "
            "بالنسخة الجديدة.", markup=keyboard())
        return
    await send_long("⏳ أرجّع النسخة السابقة...")
    restored, failed = restore_backup(names)
    if failed:
        await send_long("🚨 رجّعت `%d` وفشلت بـ: `%s`"
                        % (restored, ", ".join(failed)), markup=keyboard())
        return
    await send_long("✅ رجّعت `%d` ملف. جاري إعادة التشغيل..." % restored)
    await asyncio.sleep(1)
    os._exit(0)          # systemd Restart=always brings it back on the old code


HEARTBEAT_MINS = float(os.environ.get("HEARTBEAT_MINS", "0"))


async def range_break_engine():
    """Re-arm the two traps once per closed candle, and watch them in between.

    Deliberately thin. Everything that decides anything lives in range_break, and
    everything that exits a position lives in grid.take_giveback. This loop only
    answers "is it time to re-arm?" and "did one spring?", because the last engine
    that decided things in three places took a month to debug.
    """
    if range_break is None:
        return
    last_bar = None
    while True:
        try:
            await asyncio.sleep(20.0)
            if not range_break.BREAK_ENABLED or connection is None or datafeed is None:
                continue
            if not bot_active:
                continue              # /pause stops OPENING. Guards keep running.
            # Spring-check first: a filled trap leaves its twin naked, and that
            # matters more than being on time with the next pair.
            await range_break.watch(connection, notify)
            if range_break.armed_ids():
                continue
            if market_closed():
                continue
            try:
                candles = await datafeed.get_candles(SYMBOL, range_break.BREAK_TF, 5)
            except Exception as e:
                log.warning(f"range-break has no candles: {e}")
                continue
            rng = range_break.last_closed_range(candles)
            if not rng:
                continue
            bar = (candles[-2].get("time") if len(candles) >= 2 else None)
            if bar is not None and bar == last_bar:
                continue              # already armed on this one; do not re-pay
            # Nothing new is opened while we already hold one of these.
            try:
                pos = await asyncio.wait_for(connection.get_positions(), timeout=8.0) or []
            except Exception as e:
                log.warning(f"range-break could not read positions: {e}")
                continue
            if any(p.get("magic") == range_break.MAGIC_BREAK
                   and p.get("symbol") == SYMBOL for p in pos):
                continue
            ok, why = await range_break.arm(
                connection, SYMBOL, candles, notify,
                contract=float(getattr(grid, "GRID_CONTRACT", 100.0)))
            if ok:
                last_bar = bar
            elif why and "مطفي" not in why:
                global last_break_note
                if time.time() - last_break_note > 3600:
                    last_break_note = time.time()
                    await notify(f"🪤 ما نصبت: {why}")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning(f"range-break pass failed: {e}")
            await asyncio.sleep(10)


last_break_note = 0.0


ORDER_TTL_SECS = int(os.environ.get("ORDER_TTL_SECS", "300"))
# Its own lot, deliberately not grid's. GRID_BASE_LOT is 0.02 and governs a
# different strategy; a hand-placed order inheriting it would quietly be
# double what the command implies.
try:
    ORDER_LOT = float(os.environ.get("ORDER_LOT", "0.01"))
except (TypeError, ValueError):
    ORDER_LOT = 0.01
_pending_order = {}          # the plan waiting for /order yes


_order_subs = set()           # symbols already subscribed to for quotes


async def order_quote(sym):
    """bid/ask for any instrument, or (None, None, why).

    A symbol the bot does not itself trade is not subscribed to, and on MetaApi an
    unsubscribed symbol answers with nothing or with a stale price. One subscribe per
    symbol per session, then read.
    """
    if sym != SYMBOL and sym not in _order_subs:
        sub = getattr(connection, "subscribe_to_market_data", None)
        if sub is not None:
            try:
                await asyncio.wait_for(sub(symbol=sym), timeout=10.0)
                _order_subs.add(sym)
                await asyncio.sleep(1.0)      # let the first tick arrive
            except Exception as e:
                log.warning(f"could not subscribe to {sym}: {e}")
    try:
        q = await asyncio.wait_for(connection.get_symbol_price(symbol=sym), timeout=10.0)
    except Exception as e:
        return None, None, f"ما كدرت أقرا سعر `{sym}`: `{str(e)[:150]}`"
    bid, ask = float((q or {}).get("bid", 0) or 0), float((q or {}).get("ask", 0) or 0)
    if not (bid > 0 and ask > 0):
        return None, None, f"`{sym}` ما طلّع سعر صالح — تأكد من اسمها بـ `/asset`"
    return bid, ask, ""


async def handle_order_command(text):
    """/order - a conditional order the BROKER holds, on any instrument he names.

    Two steps on purpose. "3850" and "3580" differ by one keystroke on a phone, and
    the difference is a trade on the wrong side of the market. The first command
    prints exactly what will be signed, with the money in dollars; the second signs
    it. The plan expires so a forgotten one cannot be confirmed into a market that
    has moved under it.

    Every number that turns price into money is read from THAT symbol's own
    specification. Gold is 100 ounces a lot, bitcoin is 1 coin: carrying one
    instrument's contract size onto another is a hundredfold error in the direction
    that understates the risk, so an unknown contract size is a refusal, not a
    default.
    """
    global _pending_order
    if order_desk is None:
        await send_long("وحدة الأوامر مو محمّلة — `/update`.", markup=keyboard())
        return
    parts = text.split()
    arg = parts[1].strip().lower() if len(parts) > 1 else ""

    if arg in ("no", "cancel", "الغاء", "إلغاء") and len(parts) == 2:
        had = bool(_pending_order)
        _pending_order = {}
        await send_long("أُلغي الأمر المقترح." if had else "ماكو أمر مقترح.",
                        markup=keyboard())
        return

    if arg in ("yes", "ok", "نعم", "تمام"):
        plan = _pending_order
        _pending_order = {}
        if not plan:
            await send_long("ماكو أمر مقترح. اكتب `/order buy 3850 tp 3870 sl 3840`.",
                            markup=keyboard())
            return
        if time.time() - plan["at"] > ORDER_TTL_SECS:
            await send_long(f"⌛️ الاقتراح عدّى عليه `{ORDER_TTL_SECS // 60}` دقائق "
                            f"والسوق تحرك. اكتبه من جديد.", markup=keyboard())
            return
        await place_pending_order(plan["p"], plan["symbol"])
        return

    if arg in ("list", "قائمة", ""):
        await send_long(await pending_orders_text(), markup=keyboard())
        return

    if arg in ("drop", "سحب") and len(parts) > 2:
        oid = parts[2].strip("`")
        # Never cancel an order this command did not place. A pending order the
        # owner set by hand is magic 0 and is his alone - the same rule that keeps
        # the bot off his manual positions applies to his manual orders.
        try:
            book = await asyncio.wait_for(connection.get_orders(), timeout=10.0) or []
        except Exception as e:
            await send_long(f"⚠️ ما كدرت أقرا الأوامر فما أسحب شي: `{str(e)[:150]}`",
                            markup=keyboard())
            return
        target = next((o for o in book if str(o.get("id")) == str(oid)), None)
        if target is None:
            await send_long(f"ماكو أمر رقمه `{oid}` عند الوسيط.", markup=keyboard())
            return
        if target.get("magic") != order_desk.MAGIC_ORDER:
            await send_long(f"🚫 الأمر `{oid}` مو مني (magic "
                            f"`{target.get('magic')}`) — ما ألمسه. "
                            f"إذا هو إلك اسحبه من MT5.", markup=keyboard())
            return
        try:
            await asyncio.wait_for(connection.cancel_order(oid), timeout=8.0)
            await send_long(f"🧹 سحبت الأمر `{oid}`.", markup=keyboard())
        except Exception as e:
            await send_long(f"⚠️ ما كدرت أسحبه: `{str(e)[:150]}`", markup=keyboard())
        return

    # /order [أداة] buy 3850 tp 3870 sl 3840 [lot 0.02]
    SIDES = ("buy", "sell", "شراء", "بيع")
    word = ""                          # no instrument named -> the one the bot trades
    if arg not in SIDES:
        # The first word is an instrument, and the side follows it.
        nxt = parts[2].strip().lower() if len(parts) > 2 else ""
        if nxt not in SIDES:
            await send_long(
                "📋 *أمر معلّق عند الوسيط*\n"
                "`/order buy 3850 tp 3870 sl 3840`\n"
                "`/order btc buy 95000 tp 97000 sl 94000`\n"
                "`/order sell 3900 tp 3880 sl 3910 lot 0.02`\n\n"
                "• الوسيط ينفّذه ويغلقه — يشتغل والبوت مطفي\n"
                "• الأدوات: `gold` · `btc` · `eth` · `silver` أو اسمها عند وسيطك\n"
                "• بلا أداة = اللي يتداولها البوت الآن\n"
                "• `/order` يعرض المعلّق · `/order drop <رقم>` يسحب واحد\n"
                "• نوع الأمر (Limit أو Stop) أحسبه أنا من سعر السوق",
                markup=keyboard())
            return
        word, parts = arg, parts[:1] + parts[2:]     # drop the instrument word
        arg = parts[1].strip().lower()
    side = "buy" if arg in ("buy", "شراء") else "sell"
    if connection is None:
        await send_long("ماكو اتصال بالوسيط — `/check`.", markup=keyboard())
        return

    sym, why = await resolve_symbol(word)
    if sym is None:
        await send_long(f"❌ {why}", markup=keyboard())
        return

    def _num(key):
        for i, w in enumerate(parts):
            if w.lower() == key and i + 1 < len(parts):
                try:
                    return float(parts[i + 1])
                except ValueError:
                    return None
        return None

    try:
        price = float(parts[2])
    except (IndexError, ValueError):
        await send_long("ماكو سعر. مثال: `/order buy 3850 tp 3870 sl 3840`",
                        markup=keyboard())
        return
    tp, sl = _num("tp"), _num("sl")
    lot = _num("lot")

    bid, ask, why = await order_quote(sym)
    if bid is None:
        await send_long(f"❌ {why}", markup=keyboard())
        return

    # Everything that turns price into money comes from THIS symbol, asked of the
    # broker, cached per symbol. Nothing here is inherited from gold.
    spec = await grid.symbol_spec(connection, sym)
    if spec is None:
        await send_long(f"⚠️ وسيطك ما جاوب على مواصفات `{sym}`، وبدونها ما أعرف "
                        f"حجم العقد ولا أقرب وقف — فما أرسل شي. جرّب `/spec`.",
                        markup=keyboard())
        return
    if lot is None:
        # His own default, raised to the instrument's minimum when that is bigger.
        lot = max(ORDER_LOT, spec["min_lot"] or 0.0) or ORDER_LOT
        if spec["lot_step"]:
            st = spec["lot_step"]
            lot = round(round(lot / st) * st, 8) or st

    p, why = order_desk.check(side, price, tp, sl, bid, ask, gap=spec["gap"],
                              lot=lot, contract=spec["contract"],
                              digits=spec["digits"], symbol=sym,
                              lot_why=grid.lot_problem(lot, spec))
    if p is None:
        await send_long(f"❌ {why}", markup=keyboard())
        return
    _pending_order = {"p": p, "at": time.time(), "symbol": sym}
    await send_long(order_desk.plan_text(p, sym), markup=keyboard())


async def place_pending_order(p, symbol=None):
    """Send it, then read the broker's own book back to prove it is there."""
    symbol = symbol or p.get("symbol") or SYMBOL
    maker = getattr(connection, order_desk.maker_name(p["kind"]), None)
    if maker is None:
        await send_long(f"⚠️ الوسيط ما يدعم `{p['kind']}`.", markup=keyboard())
        return
    try:
        safety.require_entry_permission(stop_loss=p["sl"], lot=p["lot"],
                                        conn=connection)
    except Exception as e:
        await send_long(f"🔒 قفل الأمان رفض: `{str(e)[:160]}`\n"
                        f"• ما انرسل شي.", markup=keyboard())
        return
    try:
        res = await asyncio.wait_for(
            maker(symbol=symbol, volume=p["lot"], open_price=p["price"],
                  stop_loss=p["sl"], take_profit=p["tp"],
                  options={"magic": order_desk.MAGIC_ORDER}), timeout=20.0)
    except asyncio.TimeoutError:
        await send_long("🚨 *مهلة الإرسال — الحالة مجهولة*\n"
                        "• ممكن وصل وممكن لا. **ما أعيد المحاولة.**\n"
                        "• `/order` يعرض اللي عند الوسيط فعلاً", markup=keyboard())
        return
    except Exception as e:
        await send_long(f"❌ الوسيط رفض: `{str(e)[:200]}`", markup=keyboard())
        return
    oid = (res or {}).get("orderId")
    # Saying "sent" is not saying "the broker has it". Read it back.
    seen = None
    try:
        await asyncio.sleep(1.5)
        for o in (await asyncio.wait_for(connection.get_orders(), timeout=10.0) or []):
            if str(o.get("id")) == str(oid):
                seen = o
                break
    except Exception:
        seen = None
    if seen is None:
        await send_long(f"⚠️ أرسلته (`{oid}`) بس ما ألقيته بقائمة الوسيط.\n"
                        f"• افحص MT5 بنفسك قبل ما تعتمد عليه", markup=keyboard())
        return
    await send_long(
        f"✅ *الأمر عند الوسيط* — رقمه `{oid}` على `{symbol}`\n"
        f"• ينفّذ عند `{seen.get('openPrice', p['price'])}`\n"
        f"• هدف `{seen.get('takeProfit') or 'ماكو'}` · وقف `{seen.get('stopLoss') or 'ماكو'}`\n"
        f"• من الآن الوسيط مسؤول عنه — يشتغل والبوت مطفي\n"
        f"• `/order drop {oid}` يسحبه", markup=keyboard())


async def pending_orders_text():
    """What the broker is actually holding for us."""
    if connection is None:
        return "ماكو اتصال بالوسيط — `/check`."
    try:
        orders = await asyncio.wait_for(connection.get_orders(), timeout=10.0) or []
    except Exception as e:
        return f"⚠️ ما كدرت أقرا الأوامر: `{str(e)[:150]}`"
    mine = [o for o in orders if o.get("magic") == order_desk.MAGIC_ORDER]
    if not mine:
        return ("ماكو أوامر معلّقة من `/order`.\n"
                "مثال: `/order buy 3850 tp 3870 sl 3840`")
    out = [f"📋 *أوامرك المعلّقة* (`{len(mine)}`)"]
    for o in mine:
        out.append(f"• `{o.get('id')}` · `{o.get('symbol') or '?'}` · "
                   f"`{o.get('type', '?')}` `{o.get('volume')}` "
                   f"@ `{o.get('openPrice')}` · هدف `{o.get('takeProfit') or '—'}` "
                   f"· وقف `{o.get('stopLoss') or '—'}`")
    out.append("\n`/order drop <رقم>` يسحب واحد")
    return "\n".join(out)


async def handle_break_command(text):
    """/break - the state of the two traps, and the switch."""
    if range_break is None:
        await send_long("وحدة كسر النطاق مو محمّلة — `/update`.", markup=keyboard())
        return
    arg = (text.split()[1].strip().lower() if text.split()[1:2] else "")
    if arg in ("on", "1", "شغل"):
        write_env_value("BREAK_ENABLED", "1")
        await send_long("🟢 شغّلت كسر النطاق. أعيد التشغيل الآن...")
        await asyncio.sleep(1.0)
        os._exit(0)
    if arg in ("off", "0", "اطفي", "إطفاء"):
        if connection is not None and range_break.armed_ids():
            await range_break.cancel_all(connection)
        write_env_value("BREAK_ENABLED", "0")
        await send_long("🔴 طفّيت كسر النطاق وسحبت الفخاخ. أعيد التشغيل...")
        await asyncio.sleep(1.0)
        os._exit(0)
    if arg in ("cancel", "سحب", "الغاء"):
        n = (await range_break.cancel_all(connection)) if connection is not None else 0
        await send_long(f"🧹 سحبت `{n}` فخ.", markup=keyboard())
        return
    lines = [range_break.settings_line(), ""]
    ids = range_break.armed_ids()
    lines.append(f"• منصوب الآن: `{len(ids)}` فخ" if ids else "• ماكو فخاخ منصوبة")
    if range_break.stood_down():
        lines.append(f"• ⛔️ واقف لليوم — خسائر اليوم بلغت الحد")
    if datafeed is not None:
        try:
            candles = await datafeed.get_candles(SYMBOL, range_break.BREAK_TF, 5)
            rng = range_break.last_closed_range(candles)
            if rng:
                hi, lo = rng
                p, why = range_break.plan(hi, lo)
                if p:
                    lines += [
                        f"• آخر نطاق مغلق: `{lo}` — `{hi}` (عرضه `{p['range']}$`)",
                        f"• شراء فوق `{p['buy_at']}` · بيع تحت `{p['sell_at']}`",
                        f"• أقصى خسارة للمحاولة "
                        f"`{range_break.risk_cash(p['stop'], contract=float(getattr(grid, 'GRID_CONTRACT', 100.0)))}$`"]
                else:
                    lines.append(f"• {why}")
        except Exception as e:
            lines.append(f"• ⚠️ ماكو شموع: `{str(e)[:90]}`")
    lines += ["", "`/break on` · `/break off` · `/break cancel`"]
    await send_long("\n".join(lines), markup=keyboard())


async def heartbeat_engine():
    """Say "still here" on a timer, but only while something is open.

    He has no SSH. If this process dies at 3am, nothing tells him - the bot simply
    stops speaking, and silence from a bot that is usually silent looks identical to
    a bot that is working. A pulse turns that into a signal: one line an hour while
    he has money in the market, and its absence means something stopped.

    Deliberately off by default and silent when flat. A notification every hour on
    an empty account is noise, and noise is how a real alert gets ignored.
    """
    if HEARTBEAT_MINS <= 0:
        return
    while True:
        try:
            await asyncio.sleep(max(60.0, HEARTBEAT_MINS * 60.0))
            if connection is None or grid is None:
                continue
            pos = await asyncio.wait_for(connection.get_positions(), timeout=10.0) or []
            st = grid.load()
            magics = our_magics()
            mine = [p for p in pos if safety.is_ours(p, magics, grid.adopted_ids(),
                                                     st.get("released", []))]
            if not mine:
                continue                   # nothing at risk: nothing worth waking him
            pnl = round(sum(float(p.get("unrealizedProfit", 0) or 0) for p in mine), 2)
            guarded = sum(1 for p in mine if p.get("stopLoss"))
            peaks = [grid.peak_of(p.get("id")) for p in mine]
            best = max(peaks) if peaks else 0.0
            await notify(
                f"💓 *شغّال* — `{len(mine)}` صفقة · `{pnl:+.2f}$`\n"
                f"• `{guarded}` منها عليها وقف عند الوسيط\n"
                + (f"• أعلى قمة متابَعة `{best:.2f}$`\n" if best else "")
                + f"• النسخة `{code_version()}`")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning(f"heartbeat failed: {e}")


def our_magics():
    """Every magic number the bot is responsible for, in one place.

    This tuple was built by hand in three different functions. A strategy added
    to two of them and forgotten in the third would place trades that one guard
    protects and another ignores - which is precisely the shape of the bug that
    made the give-back appear dead for weeks. One definition, no exceptions.
    """
    mg = (MAGIC_BUY, MAGIC_SELL, safety.MAGIC_TEST)
    if grid is not None:
        mg = mg + tuple(grid.MAGICS)
    if range_break is not None:
        mg = mg + (range_break.MAGIC_BREAK,)
    if order_desk is not None:
        # A pending order placed by /order becomes a position with this magic when it
        # fills. Leaving it out meant the exposure caps did not count it, the stop
        # sweep did not protect it, and the give-back never saw it - the exact split
        # ownership this function was written to end.
        mg = mg + (order_desk.MAGIC_ORDER,)
    return mg


async def handle_sleep_command(text):
    """/sleep - hand every hand-opened trade over at once, each with a real stop.

    Typing /trades, reading an id off a phone screen and typing /adopt for each is
    friction at exactly the moment he has none to spare: he is going to bed, or the
    connection is about to drop. One command, and every answer says what the broker
    actually holds now, not what was requested.
    """
    if grid is None or connection is None:
        await send_long("محتاج اتصال بالوسيط — `/check`.", markup=keyboard())
        return
    if text.split()[1:2] and text.split()[1].lower() in ("off", "wake", "صحيت"):
        ids = list(grid.adopted_ids())
        for i in ids:
            grid.unadopt(i)
        await send_long(f"☀️ رجّعت `{len(ids)}` صفقة إلك — البوت ما يلمسها."
                        if ids else "ماكو صفقات مستلمة.", markup=keyboard())
        return
    try:
        pos = await asyncio.wait_for(connection.get_positions(), timeout=10.0) or []
    except Exception as e:
        await send_long(f"⚠️ ما كدرت أقرا الصفقات: `{str(e)[:150]}`", markup=keyboard())
        return
    st = grid.load()
    magics = our_magics()
    mine_already = [p for p in pos if safety.is_ours(p, magics, grid.adopted_ids(),
                                                     st.get("released", []))]
    yours = [p for p in pos if p not in mine_already]
    if not yours:
        await send_long(
            f"😴 ماكو صفقة يدوية أستلمها.\n"
            f"• `{len(mine_already)}` صفقة تحت حراستي أصلاً\n"
            f"• نام مرتاح — الحراسة تشتغل حتى والنظام متوقف", markup=keyboard())
        return
    lines = [f"😴 *استلمت `{len(yours)}` صفقة*", ""]
    for p in yours:
        pid = p.get("id")
        grid.adopt(pid)
        side = "شراء" if p.get("type") == "POSITION_TYPE_BUY" else "بيع"
        lines.append(f"*{side} `{p.get('volume')}` على `{p.get('symbol')}`* "
                     f"· `{float(p.get('unrealizedProfit', 0) or 0):+.2f}$` · رقمها `{pid}`")
        lines.append(await ensure_adopted_stop(pid))
    trig = getattr(grid, "GIVEBACK_ARM_CASH", 1.5)
    pct = getattr(grid, "TRADE_GIVEBACK_PCT", 0.0)
    lines += ["", f"• أتابع قمة كل وحدة من ربح `{trig:g}$` وأغلق لو رجعت `{pct:g}%`",
              "• الوقف عند الوسيط يشتغل حتى لو انطفى كل شي عندي",
              "• `/sleep off` يرجّعهن إلك"]
    await send_long("\n".join(lines), markup=keyboard())


async def handle_adopt_command(text):
    """Take over, or hand back, a trade the bot did not open.

    Protecting a trade means being allowed to close it, so this is never automatic:
    the owner names the position and is told, in the confirmation, exactly what the
    bot may now do to it.
    """
    drop = text.startswith("/unadopt")
    if grid is None:
        await send_long("وحدة الشبكة غير موجودة — `/update`.", markup=keyboard())
        return
    parts = text.split()
    ids = [i for i in grid.adopted_ids()]
    if len(parts) < 2:
        have = ("\n".join(f"• `{i}`" for i in ids) if ids else "ماكو ولا وحدة")
        await send_long(
            f"*الصفقات اللي تبنّاها البوت*\n{have}\n\n"
            f"`/adopt <رقم الصفقة>` — يخلي البوت يحمي صفقة ما فتحها\n"
            f"`/unadopt <رقم الصفقة>` — يرجّعها إلك\n"
            f"أرقام الصفقات من `/trades`.", markup=keyboard())
        return
    pid = parts[1].strip("`")
    if drop:
        ok = grid.unadopt(pid)
        await send_long(
            (f"🤝 رجّعت `{pid}` إلك — البوت ما يلمسها من الآن."
             if ok else f"`{pid}` أصلاً مو متبنّاة."), markup=keyboard())
        return
    # Refuse an id the broker does not have open: adopting a number that is not
    # there would sit in the state file looking like protection that exists.
    live = []
    if connection is not None:
        try:
            live = [str(p.get("id")) for p in
                    (await asyncio.wait_for(connection.get_positions(), timeout=8.0) or [])]
        except Exception as e:
            await send_long(f"⚠️ ما كدرت أقرا الصفقات: `{str(e)[:200]}`", markup=keyboard())
            return
    if live and pid not in live:
        await send_long(f"❌ ماكو صفقة مفتوحة رقمها `{pid}`. شوف `/trades`.",
                        markup=keyboard())
        return
    ok = grid.adopt(pid)
    if not ok:
        await send_long(f"`{pid}` متبنّاة من قبل.", markup=keyboard())
        return
    # A stop, NOW. The reason he hands a trade over is that he is about to stop
    # watching it - asleep, offline, busy - and until this the bot only started
    # protecting once profit cleared the broker's minimum distance, which on 0.01
    # lot of gold is about 2.82$. Hand over a trade at +0.50$ and go to sleep and
    # nothing at all was holding it. The bot-side trail dies with the process or
    # the connection; a broker stop does not, and that is the whole point here.
    line = await ensure_adopted_stop(pid)
    trig = getattr(grid, "GIVEBACK_ARM_CASH", 1.5)
    pct = getattr(grid, "TRADE_GIVEBACK_PCT", 0.0)
    await send_long(
        f"✅ *استلمت الصفقة `{pid}`*\n"
        f"{line}\n"
        f"• أتابع القمة من ربح `{trig:g}$`، وأغلق لو رجع `{pct:g}%` منها\n"
        f"• `/unadopt {pid}` يرجّعها إلك", markup=keyboard())


async def ensure_adopted_stop(pid, want=None):
    """Put a broker stop on a handed-over trade right away. Returns a line to show.

    Never moves a stop that is already there - his own stop is his decision - and
    never closes anything. A losing trade gets a stop, not an exit: deciding to take
    a loss stays with him.
    """
    if connection is None:
        return "• ⚠️ ماكو اتصال — ما كدرت أحط وقف الآن"
    try:
        pos = await asyncio.wait_for(connection.get_positions(), timeout=8.0) or []
    except Exception as e:
        return f"• ⚠️ ما كدرت أقرا الصفقة: `{str(e)[:90]}`"
    p = next((x for x in pos if str(x.get("id")) == str(pid)), None)
    if p is None:
        return "• ⚠️ ما لقيت الصفقة عند الوسيط"
    have = p.get("stopLoss")
    try:
        have = float(have) if have else 0.0
    except (TypeError, ValueError):
        have = 0.0
    if have:
        return f"• وقفك موجود عند `{have}` — ما لمسته"
    try:
        q = await asyncio.wait_for(
            connection.get_symbol_price(symbol=p.get("symbol") or SYMBOL), timeout=8.0)
        bid, ask = float(q.get("bid", 0) or 0), float(q.get("ask", 0) or 0)
    except Exception as e:
        return f"• ⚠️ ماكو سعر، فما حطيت وقف: `{str(e)[:90]}`"
    if not bid or not ask:
        return "• ⚠️ ماكو سعر، فما حطيت وقف"
    is_buy = p.get("type") == "POSITION_TYPE_BUY"
    gap = 0.0
    try:
        gap = float(await grid.broker_stop_gap(connection, p.get("symbol") or SYMBOL) or 0.0)
    except Exception:
        gap = 0.0
    spread = max(0.0, ask - bid)
    # ADOPT_STOP_DOLLARS is MONEY, and converting it to a price distance needs this
    # instrument's contract size and this position's volume. It used to be used as a
    # price distance directly, which is accidentally correct on gold - 0.01 lot of a
    # 100-ounce contract moves 1$ per 1$ of price - and badly wrong anywhere else: on
    # bitcoin, whose contract is 1 coin, "3" became a stop three dollars away from a
    # ninety-thousand-dollar price, which the first tick takes out. The money the
    # owner typed is the money he meant.
    sym = p.get("symbol") or SYMBOL
    want_cash = float(want or ADOPT_STOP_DOLLARS)
    spec = None
    try:
        spec = await grid.symbol_spec(connection, sym)
        if spec is None or not spec.get("contract"):
            # One forced retry before giving up. A cached failure is usually a network
            # blip, and this is a live trade being handed over for protection - worth
            # one more request before telling him to do it himself.
            spec = await grid.symbol_spec(connection, sym, force=True)
    except Exception:
        spec = None
    vol = 0.0
    try:
        vol = float(p.get("volume") or 0)
    except (TypeError, ValueError):
        vol = 0.0
    per = (vol * spec["contract"]) if (spec and spec.get("contract") and vol) else 0.0
    if per <= 0:
        # No contract size means no way to turn money into price. Refusing beats
        # inventing a distance on a live trade.
        return (f"• ⚠️ ما أعرف حجم عقد `{sym}` فما كدرت أحوّل `{want_cash:g}$` "
                f"لمسافة سعر — ما حطيت وقف. جرّب `/spec`.")
    digits = int(spec.get("digits") or 2)
    want_px = want_cash / per
    dist = round(max(want_px, gap + spread + (10.0 ** -digits) * 10), digits)
    ref = bid if is_buy else ask
    sl = round(ref - dist, digits) if is_buy else round(ref + dist, digits)
    try:
        await asyncio.wait_for(connection.modify_position(p["id"], stop_loss=sl), timeout=8.0)
    except Exception as e:
        return (f"• 🚨 *ما كدرت أحط وقف*: `{str(e)[:90]}`\n"
                f"  حطّه بيدك من MT5 — الصفقة بلا حماية عند الوسيط")
    # Read it back. "I sent it" is not "the broker took it", and the difference is
    # the whole value of the feature on a night he is not watching.
    try:
        again = await asyncio.wait_for(connection.get_positions(), timeout=8.0) or []
        q2 = next((x for x in again if str(x.get("id")) == str(pid)), None)
        got = float((q2 or {}).get("stopLoss") or 0)
    except Exception:
        got = 0.0
    if not got:
        return ("• 🚨 *الوسيط ما قبل الوقف* — الصفقة بلا حماية عنده\n"
                "  حطّه بيدك من MT5 الآن")
    # `per` is this instrument's own money-per-price, worked out above from its
    # contract size. GRID_CONTRACT used to be read here, which reported gold's
    # hundred ounces for whatever the position actually was.
    risk = round(abs(ref - got) * per, 2)
    return (f"• 🛡 حطيت وقف عند `{got}` على `{sym}` وتأكدت إنه عند الوسيط\n"
            f"  أقصى خسارة `{risk}$` — يشتغل حتى لو البوت مطفي أو النت مقطوع")


async def warn_unmanaged(pos, magics, released, adopted=frozenset()):
    """Say out loud when a profitable trade on our symbol is one we will never protect.

    The protection filters on magic number: a position opened by hand in MT5, or by
    another robot, is not the bot's and is left strictly alone. That is the right
    rule. What was wrong was doing it in silence - the owner watched a trade run to
    +2$ with no stop on it and had no way to tell "not mine" from "broken".
    """
    now = time.time()
    for p in (pos or []):
        if p.get("symbol") != SYMBOL:
            continue
        pid = p.get("id")
        if pid not in released and (p.get("magic") in magics
                                    or str(pid) in adopted):
            continue                      # ours; the rest of the loop handles it
        try:
            pl = float(p.get("unrealizedProfit", 0) or 0)
        except (TypeError, ValueError):
            continue
        trigger = float(getattr(grid, "BE_TRIGGER_CASH", 1.0) or 1.0)
        if pl < trigger or p.get("stopLoss"):
            continue                      # not yet worth protecting, or already stopped
        if now - last_unmanaged.get(pid, 0.0) < UNMANAGED_NOTE_SECS:
            continue
        last_unmanaged[pid] = now
        lot = float(p.get("volume", 0) or 0)
        side = "شراء" if p.get("type") == "POSITION_TYPE_BUY" else "بيع"
        why = ("سلّمتها إلي بـ/release" if pid in released
               else f"مو من فتح البوت (magic `{p.get('magic')}`)")
        await notify(
            f"⚠️ *صفقة رابحة بدون أي حماية*\n"
            f"• {side} `{lot:g}` على `{SYMBOL}` — ربح `{pl:+.2f}$` وماكو وقف\n"
            f"• السبب: {why}\n"
            f"• البوت ما يحط وقف على صفقة ما فتحها — هذا مقصود، مو عطل\n"
            f"• تريدني أديرها؟ `/adopt {pid}`  ·  تفاصيل الكل: `/trades`")
    for gone in [k for k in last_unmanaged
                 if k not in {p.get("id") for p in (pos or [])}]:
        last_unmanaged.pop(gone, None)
    await warn_foreign(pos)


async def warn_foreign(pos):
    """Name open positions on instruments the bot is not trading.

    Switching the bot from bitcoin back to gold left a BTCUSD position open. The
    filter is by symbol, so from that moment nothing watched it, nothing stopped
    it and nothing mentioned it - it appeared only inside the equity-brake
    warning, which fires once the damage is done. Said every six hours, because
    it is the owner's trade to close, not the bot's.
    """
    global last_foreign_note
    foreign = [p for p in (pos or []) if p.get("symbol") != SYMBOL]
    if not foreign or time.time() - last_foreign_note < FOREIGN_NOTE_SECS:
        return
    last_foreign_note = time.time()
    tot = round(sum(float(p.get("unrealizedProfit", 0) or 0) for p in foreign), 2)
    lines = "\n".join(
        f"• `{p.get('symbol')}` "
        f"{'شراء' if p.get('type') == 'POSITION_TYPE_BUY' else 'بيع'} "
        f"`{float(p.get('volume', 0) or 0):g}` · "
        f"`{float(p.get('unrealizedProfit', 0) or 0):+.2f}$`"
        for p in sorted(foreign, key=lambda q: float(q.get("unrealizedProfit", 0) or 0)))
    await notify(
        f"🧭 *عندك صفقات على أدوات غير `{SYMBOL}`* — `{tot:+.2f}$`\n{lines}\n"
        f"• البوت يشتغل على رمز واحد، فهاي *ما ينطيها وقف ولا يغلقها*\n"
        f"• غالباً بقايا تبديل أداة — سكّرها بإيدك أو `/asset` يرجّع البوت لها")


async def protect_engine():
    """Watch the price of every bot trade and never let a profitable one turn red.

    Its own task on purpose. The protection used to live inside the two engines, so it
    stopped the moment either stopped: switch the system off from the panel, or turn the
    grid off, and open trades kept running with nobody moving their stops. Nothing here
    opens, closes or widens anything - it only ever tightens a stop in the user's favour,
    so there is no state in which it is unsafe to be running.
    """
    if grid is None:
        return
    while True:
        try:
            if not (connection and getattr(grid, "BE_ENABLED", False)):
                # The quietest gate left in the project. BE_ENABLED=0 switches off
                # every stop, every trail and every exit this loop owns, for ever,
                # and nothing anywhere says so - the owner watches winning trades sit
                # unprotected and has no way to tell a disabled guard from a broken
                # one. If he has trades open, he hears about it.
                if connection and not getattr(grid, "BE_ENABLED", False):
                    global last_beoff_note
                    if time.time() - last_beoff_note > BE_OFF_NOTE_SECS:
                        last_beoff_note = time.time()
                        # Deliberately WITHOUT counting the open trades. Reading
                        # positions here would be a second get_positions in this loop,
                        # and one duplicate read per tick is exactly what burned the
                        # six-hour quota once already. The warning does not need a
                        # number to be true.
                        await notify(
                            "🚨 *الحماية مطفية بالكامل* (`BE_ENABLED=0`)\n"
                            "• ماكو وقف ولا تريلينغ ولا تأمين على أي صفقة\n"
                            "• `/setkey beon 1` يشغّلها\n"
                            "• `/trades` يبيّن وضع كل صفقة بالضبط")
                await asyncio.sleep(3)
                continue
            wait = grid.cooling_down()
            if wait and not reads_are_free():
                await asyncio.sleep(min(wait, 30.0))
                continue
            # The give-back guard reads unrealizedProfit off the position. It does
            # not need a quote, and it used to die with one: a failed price read
            # raised out of the whole pass, so a blocked public feed - Yahoo
            # answering 403, which it does - silently stopped the profit protection
            # on an account the broker was still streaming perfectly well. The price
            # is needed only to PLACE stops, so losing it must cost only that.
            bid = ask = 0.0
            try:
                price = await market_price(SYMBOL)
                grid.note_read_ok()
                bid = float(price.get("bid", 0) or 0)
                ask = float(price.get("ask", 0) or 0)
            except Exception as e:
                log.warning(f"price unavailable; stops wait, the give-back does not: {e}")
            released = set(grid.load().get("released", []))
            adopted = grid.adopted_ids()
            magics = our_magics()
            pos = await asyncio.wait_for(connection.get_positions(), timeout=6.0)
            # Ownership is decided in ONE place now - entry_safety.is_ours - so a
            # hand-opened trade (magic 0) cannot become ours because some call site
            # forgot to check. The release list still wins over an adoption there.
            mine = [p for p in pos
                    if p.get("symbol") == SYMBOL
                    and safety.is_ours(p, magics, adopted, released)]
            # Six rounds were spent asking why a winning trade carried no stop, each
            # one guessed from a photo of the chart, because a position the bot does
            # not own gets no stop, no trail and no exit AND SAYS NOTHING. The
            # exclusion is correct - the bot must not touch a trade it did not open -
            # but the silence made a deliberate rule indistinguishable from a broken
            # guard. `pos` is already in hand, so this costs no extra read.
            await warn_unmanaged(pos, magics, released, adopted)
            if mine:
                # FIRST, and whatever else is unavailable: the give-back. It needs
                # nothing but the profit already in hand, and it is the one action
                # here that converts a paper gain into a real one.
                await grid.take_giveback(connection, mine, notify)
                # Hand the rule to MetaApi first. Once a position carries it, its
                # protection no longer depends on this loop running at all.
                await grid.ensure_server_trail(connection, mine, notify)
                if bid and ask:
                    await grid.ensure_entry_stops(connection, mine, bid, ask, notify)
                    gap_floor = await grid.broker_stop_gap(connection, SYMBOL)
                    await grid.apply_breakeven(connection, mine, bid, ask, notify, "",
                                               gap_floor=gap_floor)
                # The window no broker stop can reach. Gated on bot_active: tightening a
                # stop is safe in any state, closing is not, and /pause must mean it.
                # The same `mine` is reused on purpose - re-reading cost a whole extra
                # API call per tick, and anything apply_breakeven has just protected is
                # far above BE_SOFT_EXIT, so soft_protect skips it on profit alone.
                # Closing belongs with the other closing actions, after every stop has
                # been tightened. Tightening is safe in any state and must keep running
                # while the system is paused; closing is an action and must not - so
                # this sits below apply_breakeven and carries the same permission.
                # And the owner's own rule: a stranded loser is paid off out of what
                # the grid has banked, never cut into fresh capital.
                if bid and ask:
                    await grid.rescue_stranded(connection, mine, bid, ask, notify,
                                               allowed=bot_active)
                    await grid.soft_protect(connection, mine, bid, ask, notify,
                                            allowed=bot_active)
            fast = 1.0 if mine else 3.0
            await asyncio.sleep(fast if reads_are_free() else RPC_TICK_SECS)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            if grid is not None and grid.note_api_error(e):
                await asyncio.sleep(10)
                continue
            log.warning(f"protect pass failed: {e}")
            await asyncio.sleep(5)


# --- the account-level switch, and the sweep that keeps every stop in place ---------
#
# protected_entry guarantees a stop on anything it opens. This covers everything it did
# not: positions that were already open when this code arrived, grid fills, and the case
# where a stop was accepted at the broker and later disappeared. It also watches the two
# numbers a per-trade cap cannot see - how far equity has fallen below balance, and how
# much the day has actually cost - because the screenshots showed exactly the failure a
# per-trade limit does not catch: thirty small wins banked while one open book bled 23%.
RISK_TICK_SECS = float(os.environ.get("RISK_TICK_SECS", "20"))
RISK_SWEEP = os.environ.get("RISK_SWEEP", "1") not in ("0", "false", "no")
# Putting a stop on a position that is ALREADY past its loss cap means realising that
# loss on the next tick. That is the owner's decision, not the bot's, so it is off by
# default and he is told instead.
RISK_FIX_LATE = os.environ.get("RISK_FIX_LATE", "0") not in ("0", "false", "no")
# A tripped switch that leaves the bot's own pending orders at the broker is decorative:
# they keep filling and opening the positions the switch was meant to prevent. Orders
# placed by hand with /order are never touched - those are his.
RISK_KILL_CANCELS = os.environ.get("RISK_KILL_CANCELS", "1") not in ("0", "false", "no")
RISK_ALERT_SECS = float(os.environ.get("RISK_ALERT_SECS", "3600"))

_risk_state = {"tripped": False, "said": 0.0, "late_said": {}, "last": {},
               "seen": {}, "missing": {}}


def auto_magics():
    """Magics the bot places WITHOUT being asked each time - the ones a kill may cancel.

    /order's magic is deliberately absent: the owner typed that order himself and it is
    not the automation's to withdraw. Magic 0 is absent for the same reason, louder.
    """
    mg = ()
    if grid is not None:
        mg = mg + tuple(grid.MAGICS)
    if range_break is not None:
        mg = mg + (range_break.MAGIC_BREAK,)
    return mg


async def ensure_bot_stop(pos):
    """Give one of the bot's own positions the broker stop it is missing.

    Returns a line to announce, or None when there was nothing to do. Never touches a
    position that is not the bot's, and never moves a stop that already exists.
    """
    if risk is None or connection is None or grid is None:
        return None
    pid = str(pos.get("id"))
    sym = pos.get("symbol") or SYMBOL
    try:
        vol = float(pos.get("volume") or 0)
        open_px = float(pos.get("openPrice") or 0)
    except (TypeError, ValueError):
        return None
    if vol <= 0 or open_px <= 0:
        return None
    spec = await grid.symbol_spec(connection, sym)
    if spec is None or not spec.get("contract"):
        spec = await grid.symbol_spec(connection, sym, force=True)
    if not spec or not spec.get("contract"):
        return (f"• ⚠️ صفقة `{pid}` على `{sym}` بلا وقف، وما أعرف حجم العقد — "
                f"ما أكدر أحسب الوقف. `/spec`")
    try:
        q = await asyncio.wait_for(connection.get_symbol_price(symbol=sym), timeout=8.0)
        bid, ask = float(q.get("bid", 0) or 0), float(q.get("ask", 0) or 0)
    except Exception:
        return None
    if not bid or not ask:
        return None

    is_buy = pos.get("type") == "POSITION_TYPE_BUY"
    side = "buy" if is_buy else "sell"
    digits = int(spec.get("digits") or 2)
    contract = float(spec["contract"])
    # Measured from the OPEN price, so the cap means what it says: this trade may cost
    # RISK_STOP_DOLLARS, not "RISK_STOP_DOLLARS from wherever price happens to be now".
    plan = risk.plan_stop(side, open_px, vol, contract=contract, digits=digits,
                          gap=float(spec.get("gap") or 0.0), spread=max(0.0, ask - bid),
                          min_lot=float(spec.get("min_lot") or 0.01),
                          lot_step=float(spec.get("lot_step") or 0.01))
    if not plan["ok"]:
        return f"• ⚠️ صفقة `{pid}`: {plan['why']}"
    sl = plan["stop"]
    now_px = bid if is_buy else ask
    passed = (sl >= now_px) if is_buy else (sl <= now_px)
    if passed:
        # Already losing more than the cap allows. Saying so beats realising it quietly.
        if not RISK_FIX_LATE:
            if time.time() - _risk_state["late_said"].get(pid, 0.0) > RISK_ALERT_SECS:
                _risk_state["late_said"][pid] = time.time()
                loss = round(abs(now_px - open_px) * vol * contract, 2)
                return (f"• 🚨 صفقة `{pid}` على `{sym}` بلا وقف وخسارتها `{loss}$` "
                        f"تعدّت الحد `{risk.RISK_STOP_DOLLARS:g}$`\n"
                        f"  ما أحط وقف الآن لأنه راح يتنفذ فوراً ويثبّت الخسارة — "
                        f"القرار إلك: `/close {pid}` أو خلّيها، أو شغّل `RISK_FIX_LATE`")
            return None
        gapped = float(spec.get("gap") or 0.0) + max(0.0, ask - bid) + (10.0 ** -digits) * 10
        sl = (risk.floor_to(now_px - gapped, digits) if is_buy
              else risk.ceil_to(now_px + gapped, digits))

    try:
        await asyncio.wait_for(connection.modify_position(pos["id"], stop_loss=sl),
                               timeout=8.0)
    except Exception as e:
        return f"• 🚨 صفقة `{pid}` بلا وقف وما كدرت أحطه: `{str(e)[:90]}`"
    # Sent is not held. Read it back before claiming anything is protected.
    try:
        again = await asyncio.wait_for(connection.get_positions(), timeout=8.0) or []
        back = next((x for x in again if str(x.get("id")) == pid), None)
        got = float((back or {}).get("stopLoss") or 0)
    except Exception:
        got = 0.0
    if not got:
        return (f"• 🚨 الوسيط ما قبل وقف صفقة `{pid}` — ما زالت بلا حماية. "
                f"حطّه بيدك من MT5")
    loss = round(abs(open_px - got) * vol * contract, 2)
    if ledger is not None:
        ledger.write(ledger.STOP_SET, id=pid, symbol=sym, stop=got, risk=loss,
                     why="sweep")
    return (f"• 🛡 حطيت وقف على صفقة `{pid}` (`{sym}`) عند `{got}` — "
            f"أقصى خسارة `{loss}$`")


async def cancel_auto_pendings(why=""):
    """Withdraw the bot's own pending orders. Returns how many were cancelled."""
    if connection is None or not hasattr(connection, "cancel_order"):
        return 0
    mg = set(auto_magics())
    if not mg:
        return 0
    try:
        orders = list(await asyncio.wait_for(connection.get_orders(), timeout=10.0) or [])
    except Exception as e:
        log.warning(f"could not read orders to cancel: {str(e)[:120]}")
        return 0
    done = 0
    for o in orders:
        try:
            m = int(o.get("magic") or 0)
        except (TypeError, ValueError):
            continue
        if m == 0 or m not in mg:
            continue                      # his, or another strategy's - never ours to pull
        try:
            await asyncio.wait_for(connection.cancel_order(o["id"]), timeout=8.0)
            done += 1
        except Exception as e:
            log.warning(f"cancel {o.get('id')} failed: {str(e)[:100]}")
    if done and ledger is not None:
        ledger.write(ledger.KILL, why=why, cancelled=done)
    return done


async def risk_engine():
    """Watch the account, keep every bot stop in place, and trip the switch once."""
    await asyncio.sleep(12.0)             # let the connection settle first
    while True:
        try:
            if risk is None or connection is None or not risk.RISK_ENABLED:
                await asyncio.sleep(RISK_TICK_SECS)
                continue
            try:
                book = list(await asyncio.wait_for(connection.get_positions(),
                                                   timeout=10.0) or [])
            except Exception:
                await asyncio.sleep(RISK_TICK_SECS)
                continue

            magics = our_magics()
            mine = [p for p in book if risk.is_ours(p, magics)]

            # 1. how far each open trade has travelled, for the journal. Free: the
            #    positions are already read, and nothing else can reconstruct MAE later.
            if ledger is not None:
                live = set()
                for p in mine:
                    pid = str(p.get("id"))
                    live.add(pid)
                    try:
                        pl = float(p.get("unrealizedProfit", 0) or 0)
                    except (TypeError, ValueError):
                        pl = 0.0
                    ledger.track(pid, pl, symbol=p.get("symbol"), lot=p.get("volume"))
                    _risk_state["seen"][pid] = {"symbol": p.get("symbol"),
                                                "lot": p.get("volume"), "pl": pl}
                    _risk_state["missing"].pop(pid, None)
                # A position that has left the book is a closed trade. One empty read
                # can be a resync rather than a close - the same mistake note_external_
                # closes was fixed for - so it has to be absent twice before it counts.
                for pid in [k for k in _risk_state["seen"] if k not in live]:
                    miss = _risk_state["missing"].get(pid, 0) + 1
                    _risk_state["missing"][pid] = miss
                    if miss < 2:
                        continue
                    info = _risk_state["seen"].pop(pid, {})
                    _risk_state["missing"].pop(pid, None)
                    ledger.closed(pid, symbol=info.get("symbol"),
                                  profit=round(float(info.get("pl") or 0.0), 2),
                                  why="left the book", lot=info.get("lot"))

            # 2. anything of ours without a broker stop
            if RISK_SWEEP:
                lines = []
                for p in mine:
                    sl = p.get("stopLoss")
                    try:
                        has = sl is not None and float(sl) > 0
                    except (TypeError, ValueError):
                        has = False
                    if has:
                        continue
                    said = await ensure_bot_stop(p)
                    if said:
                        lines.append(said)
                if lines:
                    await notify("🛡 *مسح الحماية*\n" + "\n".join(lines[:8]))

            # 3. the account itself
            balance, equity, margin = await account_snapshot()
            if balance is None or equity is None:
                await asyncio.sleep(RISK_TICK_SECS)
                continue
            day, _known = await realized_today()
            v = risk.kill_verdict(balance, equity, margin, day)
            _risk_state["last"] = {"balance": balance, "equity": equity,
                                   "margin": margin, "day": day, "verdict": v,
                                   "at": time.time()}
            if v["tripped"] and not _risk_state["tripped"]:
                _risk_state["tripped"] = True
                _risk_state["said"] = time.time()
                pulled = (await cancel_auto_pendings("kill switch")
                          if RISK_KILL_CANCELS else 0)
                if ledger is not None:
                    ledger.write(ledger.KILL, balance=balance, equity=equity,
                                 day=day, reasons=v["reasons"], cancelled=pulled)
                await notify(
                    "🛑 *قاطع الأمان اشتغل — وقّفت فتح أي صفقة جديدة*\n\n"
                    + "\n".join(f"• {r}" for r in v["reasons"])
                    + f"\n\n• الرصيد `{round(balance, 2)}$` · رأس المال "
                      f"`{round(equity, 2)}$` · فرق `{v['dd_pct']}%`"
                    + (f"\n• سحبت `{pulled}` أمر معلّق للبوت" if pulled else "")
                    + "\n• **ما سكّرت ولا صفقة مفتوحة** — هذا قرارك"
                    + "\n• `/risk` يبيّن كل شي · `/risk off` يوقف القاطع مؤقتاً")
            elif not v["tripped"] and _risk_state["tripped"]:
                _risk_state["tripped"] = False
                await notify(f"✅ *رجع الحساب تحت الحدود* — الفرق `{v['dd_pct']}%`. "
                             f"فتح الصفقات رجع يشتغل.")
            elif v["tripped"] and time.time() - _risk_state["said"] > RISK_ALERT_SECS:
                _risk_state["said"] = time.time()
                await notify("🛑 *القاطع لا زال شغّال* — " + " · ".join(v["reasons"]))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.error(f"risk engine iteration failed: {e}", exc_info=True)
        await asyncio.sleep(RISK_TICK_SECS)


async def heartbeat_file_engine():
    """Rewrite the heartbeat the in-terminal guardian watches.

    Only meaningful on a local terminal: the file has to land inside that terminal's
    own MQL5\\Files folder, which is the only place an expert may read. On any other
    broker this engine simply idles rather than writing somewhere nothing reads.
    """
    if guardian is None:
        return
    path, warned = None, False
    while True:
        try:
            if BROKER == "mt5" and connection is not None:
                if path is None:
                    dp = await connection.data_path()
                    path = guardian.heartbeat_path(dp)
                    if path:
                        log.info(f"guardian heartbeat -> {path}")
                if path and not guardian.write_heartbeat(path) and not warned:
                    warned = True
                    # Said once: a guardian that never sees a heartbeat will cancel
                    # the book, so a silent write failure is not a small thing.
                    await notify("⚠️ **ما أكدر أكتب نبضة الحارس** — "
                                 f"`{path}`\nالحارس داخل MT5 راح يحسبني ميت ويلغي "
                                 "الأوامر المعلقة. افحص صلاحيات المجلد.")
                elif path:
                    warned = False
        except Exception as e:
            log.warning(f"heartbeat file: {e}")
        await asyncio.sleep(guardian.HEARTBEAT_SECS if guardian else 20)


async def risk_report():
    """Every limit, what it is set to, and how close the account is to it right now."""
    if risk is None:
        return ("🚫 *وحدة الحماية `risk.py` مو محمّلة* — البوت يرفض فتح أي صفقة بهذا "
                "الوضع. أرسل `/update`.")
    st = risk.settings()
    L = ["🛡 *حدود المخاطرة*",
         ("الحالة: ✅ شغّالة" if st["enabled"] else "الحالة: ⚠️ *مطفية* — ماكو أي حد"),
         "",
         f"• أقصى خسارة للصفقة: `{st['stop_dollars']:g}$`",
         f"• أقصى صفقات مفتوحة: `{int(st['max_positions'])}`",
         f"• أقصى لوت: أداة `{st['max_lots_symbol']:g}` · مجموعة "
         f"`{st['max_lots_group']:g}` · الكل `{st['max_lots_total']:g}`",
         f"• القاطع: خسارة عائمة `{st['float_dd_pct']:g}%` · خسارة اليوم "
         f"`{st['day_loss_pct']:g}%` · هامش `{st['margin_floor_pct']:g}%`",
         "• عند التوقف: "
         + ("يسكّر الصفقات" if st["kill_closes"] else "يوقف الفتح بس، ما يسكّر")
         + (" · ويسحب الأوامر المعلّقة" if RISK_KILL_CANCELS else ""),
         ]
    if connection is None:
        L += ["", "⚠️ ماكو اتصال بالوسيط — ما أكدر أقرا الوضع الحالي."]
        return "\n".join(L)

    try:
        book = list(await asyncio.wait_for(connection.get_positions(), timeout=10.0) or [])
    except Exception as e:
        L += ["", f"⚠️ ما كدرت أقرا الصفقات: `{str(e)[:120]}`"]
        return "\n".join(L)
    e = risk.exposure(book, our_magics())
    L += ["", "📦 *المفتوح الآن*",
          f"• صفقات البوت: `{e['count']}` من `{int(st['max_positions'])}`",
          f"• مجموع اللوت: `{e['total']:g}` من `{st['max_lots_total']:g}`"]
    for sym, lots in sorted(e["symbol"].items()):
        L.append(f"  · `{sym}`: `{lots:g}` لوت (مجموعة "
                 f"`{risk.group_of(sym)}`)")
    if e["unprotected"]:
        ids = "، ".join(f"`{x.get('id')}`" for x in e["unprotected"][:6])
        L.append(f"• 🚨 *`{len(e['unprotected'])}` صفقة للبوت بلا وقف عند الوسيط*: {ids}")
        L.append("  المسح الدوري يحاول يحطه — إذا بقت، شوف `/risk` بعد دقيقة")
    else:
        L.append("• ✅ كل صفقات البوت عليها وقف عند الوسيط")

    balance, equity, margin = await account_snapshot()
    if balance is not None and equity is not None:
        day, known = await realized_today()
        v = risk.kill_verdict(balance, equity, margin, day)
        L += ["", "💰 *الحساب*",
              f"• الرصيد `{round(balance, 2)}$` · رأس المال `{round(equity, 2)}$`",
              f"• الخسارة العائمة `{v['dd_pct']}%` من حد `{st['float_dd_pct']:g}%`",
              (f"• اليوم: `{day:+g}$`" + ("" if known else " (تقريبي — ما قدرت أقرا)")),
              ("• مستوى الهامش `%g%%`" % margin) if margin else "• مستوى الهامش: ؟"]
        if v["tripped"]:
            L.append("• 🛑 *القاطع شغّال*: " + " · ".join(v["reasons"]))
        else:
            L.append("• ✅ القاطع ما اشتغل")

    if ledger is not None:
        h = ledger.health()
        rows = ledger.read_rows(days=30)
        sm = ledger.summary(rows)
        L += ["", "📒 *السجل (آخر 30 يوم)*"]
        if not h["enabled"]:
            L.append("• مطفي")
        elif h["error"]:
            L.append(f"• ⚠️ ما يكتب: `{h['error']}`")
        if sm["trades"]:
            be = risk.breakeven_avg_loss(sm["win_rate"], sm["avg_win"])
            L += [f"• صفقات `{sm['trades']}` · نجاح `{sm['win_rate']}%` · "
                  f"صافي `{sm['net']:+g}$`",
                  f"• متوسط ربح `{sm['avg_win']}$` · متوسط خسارة `{sm['avg_loss']}$`",
                  f"• *التوقع للصفقة: `{sm['expectancy']:+g}$`*"
                  + ("  ← سالب يعني الخسارة بالتصميم" if sm["expectancy"] < 0 else ""),
                  (f"• متوسط الخسارة المطلوب للتعادل: `{be}$`" if be else "")]
            if sm["p90_winner_mae"]:
                L.append(f"• 9 من كل 10 صفقات رابحة نزلت لحد `{sm['p90_winner_mae']}$` "
                         f"قبل ما تربح — وقف أقرب من هذا يقطعها")
        else:
            L.append("• ماكو صفقات مسجّلة بعد")
        if sm["blocked"]:
            L.append(f"• رفضت `{sm['blocked']}` محاولة فتح بسبب الحدود")
    return "\n".join(x for x in L if x != "")


async def detect_public_ip():
    """The address TradingView has to reach. Asked for once, then stored."""
    cmd = ["curl", "-fsS", "--max-time", "10", "https://api.ipify.org"]
    if os.environ.get("FORCE_IPV4", "0") in ("1", "true", "yes"):
        cmd.insert(1, "-4")
    try:
        got = await asyncio.to_thread(subprocess.run, cmd, capture_output=True, text=True, timeout=15)
        ip = (got.stdout or "").strip()
        return ip if ip.count(".") == 3 and len(ip) <= 15 else None
    except Exception as e:
        log.warning(f"public ip lookup failed: {e}")
        return None


async def handle_hook_command(text):
    """/hook — show the link and state. /hook trade | watch | off | on — change it."""
    global HOOK_HOST
    arg = text.split(maxsplit=1)[1].strip().lower() if len(text.split(maxsplit=1)) > 1 else ""
    if arg in ("trade", "تنفيذ"):
        if HOOK_MODE == "trade":
            await send_long("🚀 وضع التنفيذ مفعّل أصلاً.", markup=keyboard())
            return
        write_env_value("HOOK_MODE", "trade")
        await send_long("🚀 *فعّلت التنفيذ من إشارات TradingView*\n\n"
                        f"أي إشارة شراء أو بيع راح تفتح صفقة حقيقية بـ `{TRADE_LOT}` لوت فوراً.\n"
                        "ترجعه للمراقبة بأمر `/hook watch`.\n\n♻️ أعيد التشغيل...")
        os._exit(0)
    if arg in ("watch", "مراقبة"):
        write_env_value("HOOK_MODE", "watch")
        await send_long("👁 رجعته للمراقبة — يخبرك بالإشارة بدون أي تنفيذ.\n♻️ أعيد التشغيل...")
        os._exit(0)
    if arg in ("off", "stop", "ايقاف", "إيقاف"):
        write_env_value("HOOK_ENABLED", "0")
        await send_long("🛑 أطفيت استقبال الإشارات نهائياً.\n♻️ أعيد التشغيل...")
        os._exit(0)
    if arg in ("on", "تشغيل"):
        write_env_value("HOOK_ENABLED", "1")
        await send_long("✅ شغّلت استقبال الإشارات.\n♻️ أعيد التشغيل...")
        os._exit(0)
    if arg in ("new", "reset", "تجديد"):
        import secrets
        fresh = secrets.token_urlsafe(24)
        write_env_value("HOOK_SECRET", fresh)
        await send_long("🔑 بدّلت السر — الرابط القديم بطل.\n"
                        "بعد ما أرجع أرسل `/hook` وحدّث الرابط بـ TradingView.\n♻️ أعيد التشغيل...")
        os._exit(0)
    if not HOOK_HOST:
        await send_long("⏳ أدوّر على عنوان السيرفر العام...")
        found = await detect_public_ip()
        if found:
            HOOK_HOST = found
            write_env_value("HOOK_HOST", found)
    await send_long(hook_status_text(), markup=keyboard())


async def range_engine():
    global bot_active, connection, buy_anchor, sell_anchor, buy_waiting, sell_waiting
    global peak_buy_profit, peak_sell_profit, total_profit, buy_count, sell_count, last_price_ok

    while True:
        try:
            if not (bot_active and connection):
                await asyncio.sleep(1.0)
                continue
            price_data = await asyncio.wait_for(connection.get_symbol_price(symbol=SYMBOL), timeout=4.0)
            bid, ask = price_data.get("bid", 0), price_data.get("ask", 0)
            if ask == 0 or bid == 0:
                await asyncio.sleep(0.3)
                continue
            last_price_ok = time.time()

            all_pos = await asyncio.wait_for(connection.get_positions(), timeout=4.0)
            mine = [p for p in all_pos if p.get("symbol") == SYMBOL and p.get("magic") in (MAGIC_BUY, MAGIC_SELL)]
            await review_handovers(mine)
            await note_external_closes(mine)
            # a peak belongs to a position; drop it when the position is gone
            live_ids = {p.get("id") for p in mine}
            buy_pos = [p for p in mine if p.get("type") == "POSITION_TYPE_BUY" and p.get("magic") == MAGIC_BUY
                       and not user_took_over(p)]
            sell_pos = [p for p in mine if p.get("type") == "POSITION_TYPE_SELL" and p.get("magic") == MAGIC_SELL
                        and not user_took_over(p)]

            if len(buy_pos) > 0:
                if buy_anchor is None:
                    buy_anchor = buy_pos[-1].get("openPrice", ask)
                # Every position, each with its own peak. Managing only the last one left a
                # second الشراء trade open for good: it ran into profit, nothing watched it,
                # and price took the whole gain back.
                # The give-back harvest used to live here, a second copy of the rule
                # with its own threshold (MIN_CASH_PROFIT), its own peak dictionary
                # that died with the process, and a reach of exactly two magic
                # numbers - and the whole loop above it stops under /pause. Two
                # owners of one rule is why turning the feature "on" kept changing
                # nothing: whichever copy the owner configured, the other was the one
                # watching his trade. grid.take_giveback is the only owner now, it
                # runs in protect_engine which does not stop on /pause, and it covers
                # every magic the bot owns.
            elif buy_anchor is not None and buy_waiting:
                if ask >= (buy_anchor + BREAKOUT_DIST):
                    await set_new_buy_anchor(manual=False)
                    await asyncio.sleep(2.0)
                elif ask <= (buy_anchor + 0.25):
                    buy_waiting, peak_buy_profit = False, 0.0
                    ok, why = await protected_entry(
                        "buy", SYMBOL, TRADE_LOT, MAGIC_BUY,
                        reason="return to buy anchor", announce=False)
                    if ok:
                        await notify(act("🟢 افتح شراء (عودة للارتكاز)", f"• الارتكاز: `{buy_anchor}`")
                                     or f"🟢 **فتح شراء جديد لعودة السعر لارتكاز (`{buy_anchor}`)**")
                    await notify(why)
                    await asyncio.sleep(2.0)

            if len(sell_pos) > 0:
                if sell_anchor is None:
                    sell_anchor = sell_pos[-1].get("openPrice", bid)
                # Every position, each with its own peak. Managing only the last one left a
                # second البيع trade open for good: it ran into profit, nothing watched it,
                # and price took the whole gain back.
                # The give-back harvest used to live here, a second copy of the rule
                # with its own threshold (MIN_CASH_PROFIT), its own peak dictionary
                # that died with the process, and a reach of exactly two magic
                # numbers - and the whole loop above it stops under /pause. Two
                # owners of one rule is why turning the feature "on" kept changing
                # nothing: whichever copy the owner configured, the other was the one
                # watching his trade. grid.take_giveback is the only owner now, it
                # runs in protect_engine which does not stop on /pause, and it covers
                # every magic the bot owns.
            elif sell_anchor is not None and sell_waiting:
                if bid <= (sell_anchor - BREAKOUT_DIST):
                    await set_new_sell_anchor(manual=False)
                    await asyncio.sleep(2.0)
                elif bid >= (sell_anchor - 0.25):
                    sell_waiting, peak_sell_profit = False, 0.0
                    ok, why = await protected_entry(
                        "sell", SYMBOL, TRADE_LOT, MAGIC_SELL,
                        reason="return to sell anchor", announce=False)
                    if ok:
                        await notify(act("🔴 افتح بيع (عودة للارتكاز)", f"• الارتكاز: `{sell_anchor}`")
                                     or f"🔴 **فتح بيع جديد لعودة السعر لارتكاز (`{sell_anchor}`)**")
                    await notify(why)
                    await asyncio.sleep(2.0)
        except Exception as e:
            log.warning(f"Engine iteration error: {e}", exc_info=True)
            await asyncio.sleep(1.0)
        await asyncio.sleep(0.4)


async def run_analysis(query, label, producer):
    """Long-running Claude/news analyses: acknowledge fast, deliver as a new message."""
    if intel is None:
        await safe_reply(query.edit_message_text, text="⚠️ وحدة التحليل غير مثبتة على السيرفر.", reply_markup=keyboard(), parse_mode="Markdown")
        return
    if not account_instance and datafeed is None:
        await safe_reply(query.edit_message_text, text="⚠️ لا يوجد مصدر أسعار متاح.", reply_markup=keyboard(), parse_mode="Markdown")
        return
    if analysis_lock.locked():
        await safe_reply(query.edit_message_text, text="⏳ تحليل آخر قيد التنفيذ، انتظر لحظة.", reply_markup=keyboard(), parse_mode="Markdown")
        return
    async with analysis_lock:
        await safe_reply(query.edit_message_text, text=f"⏳ {label}... (قد يستغرق حتى دقيقة)", reply_markup=keyboard(), parse_mode="Markdown")
        try:
            text = await asyncio.wait_for(producer(), timeout=180.0)
        except Exception as e:
            log.error(f"{label} failed: {e}", exc_info=True)
            text = f"⚠️ فشل {label}: `{e}`"
        await send_long(text, markup=keyboard())


async def handle_callback(query):
    global bot_active, connection
    try:
        if not is_owner(query.message.chat_id):
            log.warning("ignoring callback from a non-owner chat")
            return
        remember_chat_id(query.message.chat_id)
        await asyncio.wait_for(query.answer(), timeout=2.0)
        data = query.data
        log.info(f"Telegram action: {data}")

        if data == "toggle_mode":
            global session_until
            session_until = 0.0
            set_exec_mode("save" if exec_mode == "fast" else "fast")
            if exec_mode == "fast":
                txt = ("⚡ **وضع التنفيذ الفوري**\nالحساب يبقى جاهز طول ساعات السوق، فالارتكاز ينفتح فوراً "
                       "بدون انتظار.\nالكلفة أعلى — استخدم الاقتصادي لما ما تكون متابع.")
                asyncio.create_task(wake_for_execution("تشغيل الوضع الفوري"))
            else:
                txt = ("💤 **وضع التوفير**\nالحساب ينام وقت الخمول، وأول ارتكاز بعد النوم ياخذ نص دقيقة تقريباً "
                       "لين يجهز.\nالتحليل والأخبار يبقون شغالين مجاناً.")
            await safe_reply(query.edit_message_text, text=txt, reply_markup=keyboard(), parse_mode="Markdown")
        elif data == "toggle_bot":
            bot_active = not bot_active
            write_env_value("BOT_ACTIVE", "1" if bot_active else "0")
            txt = "تم **تشغيل النظام** 🟢" if bot_active else "تم **إيقاف النظام** 🔴"
            if not bot_active and grid is not None and grid.GRID_ENABLED and grid.load().get("armed"):
                # The switch stops the bot managing, not the broker filling.
                txt += ("\n\n⚠️ *بس أوامر الشبكة لسه مسلّحة عند الوسيط* وتنفتح لحالها.\n"
                        "البوت ما يحرسها الآن.\n"
                        "`/pause` يلغيها **بدون ما يغلق أي صفقة مفتوحة**.\n"
                        "`/grid off` يلغيها ويغلق صفقات الشبكة معها.")
            await safe_reply(query.edit_message_text, text=txt, reply_markup=keyboard(), parse_mode="Markdown")
        elif data in ("anchor_buy", "anchor_sell", "anchor_dual"):
            if not await wake_for_execution("طلب ارتكاز"):
                return
            if data in ("anchor_buy", "anchor_dual"):
                await set_new_buy_anchor(manual=True)
            if data == "anchor_dual":
                await asyncio.sleep(0.5)
            if data in ("anchor_sell", "anchor_dual"):
                await set_new_sell_anchor(manual=True)
        elif data == "status":
            if connection:
                try:
                    info = await asyncio.wait_for(connection.get_account_information(), timeout=4.0)
                    all_pos = await asyncio.wait_for(connection.get_positions(), timeout=4.0)
                    b_pos = [p for p in all_pos if p.get("symbol") == SYMBOL and p.get("type") == "POSITION_TYPE_BUY" and p.get("magic") == MAGIC_BUY]
                    s_pos = [p for p in all_pos if p.get("symbol") == SYMBOL and p.get("type") == "POSITION_TYPE_SELL" and p.get("magic") == MAGIC_SELL]
                    b_prof = b_pos[-1].get("unrealizedProfit", 0) if b_pos else 0
                    s_prof = s_pos[-1].get("unrealizedProfit", 0) if s_pos else 0
                    b_txt = f"مفتوحة ({round(b_prof,2)}$)" if b_pos else ("انتظار" if buy_waiting else "جاهز")
                    s_txt = f"مفتوحة ({round(s_prof,2)}$)" if s_pos else ("انتظار" if sell_waiting else "جاهز")
                    bal, curr, eq = info.get("balance"), info.get("currency"), info.get("equity")
                    txt = (f"📊 **الحالة:**\n• الرصيد: `{bal} {curr}` | السيولة: `{eq}`\n"
                           f"• شراء: `{buy_anchor}` ({b_txt})\n• بيع: `{sell_anchor}` ({s_txt})\n"
                           f"• الأرباح: `{round(total_profit,2)}$`\n{savings_line()}")
                except Exception as e:
                    txt = f"⚠️ خطأ: `{e}`"
            elif saver_sleeping:
                txt = f"😴 **وضع توفير العطلة** — السوق مغلق وحساب MetaApi موقوف مؤقتاً.\n{savings_line()}"
            else:
                txt = "⚠️ جاري الاتصال..."
            await safe_reply(query.edit_message_text, text=txt, reply_markup=keyboard(), parse_mode="Markdown")
        elif data == "price":
            if connection:
                try:
                    p = await asyncio.wait_for(connection.get_symbol_price(symbol=SYMBOL), timeout=3.0)
                    txt = f"🥇 **الذهب:** Ask: `{p.get('ask')}` | Bid: `{p.get('bid')}`"
                except Exception:
                    txt = "🥇 جاري السعر..."
            elif datafeed:
                try:
                    p = await datafeed.get_price(SYMBOL)
                    txt = (f"🥇 **الذهب (تقريبي):** Ask: `{p['ask']}` | Bid: `{p['bid']}`\n"
                           f"{datafeed.calibration_line(SYMBOL)}\nالحساب المدفوع نائم — اضغط ارتكاز إذا تريد تنفيذ.")
                except Exception as e:
                    txt = f"⚠️ تعذّر جلب السعر المجاني: `{e}`"
            else:
                txt = "⚠️ جاري الاتصال..."
            await safe_reply(query.edit_message_text, text=txt, reply_markup=keyboard(), parse_mode="Markdown")
        elif data == "advisory":
            await run_analysis(query, "تحليل السوق", lambda: intel.market_brief_message(fetch_candles, SYMBOL))
        elif data == "news":
            await run_analysis(query, "جلب الأخبار", lambda: intel.news_now_message(fetch_candles, SYMBOL))
        elif data == "daily_trade":
            await run_analysis(query, "إعداد صفقة اليوم", lambda: intel.daily_trade_message(fetch_candles, SYMBOL))
        elif data == "noop":
            return                      # the lot label; tapping it does nothing

        elif data == "grid_toggle":
            if grid is None:
                await safe_reply(query.edit_message_text, text="وحدة الشبكة غير موجودة — `/update`.",
                                 reply_markup=keyboard(), parse_mode="Markdown")
                return
            turning_on = not grid.GRID_ENABLED
            write_env_value("GRID_ENABLED", "1" if turning_on else "0")
            if turning_on:
                grid.reset()            # clears a halt left over from a refused batch
                grid.notices_reset()
            await safe_reply(query.edit_message_text,
                             text=("🕸 *شغّلت الشبكة* — تنصب على السعر الحالي أول ما أرجع."
                                   if turning_on else
                                   "🕸 *طفّيت الشبكة* — الأوامر المعلّقة تنلغي، "
                                   "والصفقات المفتوحة تبقى مفتوحة."),
                             parse_mode="Markdown")
            await asyncio.sleep(1.0)
            os._exit(0)

        elif data == "grid_bias":
            if grid is None:
                return
            nxt = {"both": "down", "down": "up", "up": "both"}[grid.GRID_BIAS]
            write_env_value("GRID_BIAS", nxt)
            name = {"down": "🔻 هبوط فقط (بيع)", "up": "🔺 صعود فقط (شراء)",
                    "both": "↔️ الجهتين"}[nxt]
            await safe_reply(query.edit_message_text,
                             text=f"🎯 *الاتجاه: {name}*\nأعيد التشغيل وأنصب من جديد...",
                             parse_mode="Markdown")
            await asyncio.sleep(1.0)
            os._exit(0)

        elif data in ("lot_up", "lot_down"):
            if grid is None:
                return
            new = next_lot(grid.GRID_BASE_LOT, data == "lot_up")
            if abs(new - grid.GRID_BASE_LOT) < 1e-9:
                await safe_reply(query.answer, text="وصلت الحد", show_alert=False)
                return
            write_env_value("GRID_BASE_LOT", f"{new:g}")
            # The cap has to move with it, or the ladder silently keeps the old size.
            if new > grid.GRID_MAX_LOT:
                write_env_value("GRID_MAX_LOT", f"{new:g}")
            await safe_reply(query.edit_message_text,
                             text=f"📏 *اللوت: `{new:g}`*\nينطبق على السلّم الجاي. "
                                  f"أعيد التشغيل...",
                             parse_mode="Markdown")
            await asyncio.sleep(1.0)
            os._exit(0)

        elif data == "grid_rearm":
            if grid is None or connection is None:
                await safe_reply(query.edit_message_text,
                                 text="⏳ الاتصال لسه ما جهز — جرّب بعد شوي.",
                                 reply_markup=keyboard())
                return
            grid.notices_reset()
            try:
                cancelled = await grid.cancel_all(connection)
                st = grid.load(); st["armed"] = False; st["halted"] = False
                st["halt_reason"] = ""; grid.save(st)
                txt = (f"🔄 *أعيد النصب*\n• ألغيت `{cancelled}` أمر معلّق\n"
                       "• الصفقات المفتوحة ما لمستها\n• أنصب من جديد خلال ثواني...")
            except Exception as e:
                txt = f"⚠️ `{str(e)[:200]}`"
            await safe_reply(query.edit_message_text, text=txt,
                             reply_markup=keyboard(), parse_mode="Markdown")

        elif data == "grid_why":
            if grid is None:
                return
            px = 0.0
            try:
                q = await market_price(SYMBOL)
                px = (float(q.get("bid", 0) or 0) + float(q.get("ask", 0) or 0)) / 2
            except Exception:
                pass
            await safe_reply(query.edit_message_text,
                             text=await grid.why_not(connection, SYMBOL, bot_active, px),
                             reply_markup=keyboard(), parse_mode="Markdown")

        elif data == "close_all":
            if not connection and saver_sleeping:
                await wake_for_execution("طلب إغلاق الصفقات")
            if connection:
                try:
                    closed, skipped = await close_bot_positions()
                    txt = (f"🚨 **تم إغلاق `{closed}` من صفقات البوت**، "
                           "وألغيت أوامر الشبكة المعلّقة.")
                    if skipped:
                        txt += f"\n🤝 تركت `{skipped}` صفقة حاطط عليها هدف بنفسك — هي تحت إدارتك."
                except Exception as e:
                    txt = f"⚠️ `{e}`"
                await safe_reply(query.edit_message_text, text=txt, reply_markup=keyboard(), parse_mode="Markdown")
    except Exception as e:
        log.error(f"Callback error: {e}", exc_info=True)


async def process_update(update):
    # Declared once, at the top. Several branches below assign it (/resume, /pause,
    # /stop), and a `global` further down after an earlier branch has already assigned
    # the name is a SyntaxError that ast.parse does not catch - only compile() does.
    global bot_active
    try:
        if update.message and update.message.text:
            cid = update.message.chat_id
            if not is_owner(cid):
                log.warning(f"ignoring message from non-owner chat {cid}")
                return
            remember_chat_id(cid)
            text = update.message.text.strip()
            if text.startswith("/start"):
                await safe_reply(bot.send_message, chat_id=chat_id_active, text="🎯 **لوحة تحكم Range Harvester:**", reply_markup=keyboard(), parse_mode="Markdown")
            elif text.startswith("/capital"):
                await handle_capital_setup(text, cid, update.message.message_id)
            elif text.startswith("/resume") or text.startswith("/unpause"):
                # The exact inverse of /pause, in one command. Shipping /pause without it
                # left the way back as "/grid on, wait for the restart, then find the
                # panel button" - two steps and a wait, for undoing one command.
                bot_active = True
                write_env_value("BOT_ACTIVE", "1")
                lines = ["▶️ *رجّعت البوت للعمل*", ""]
                held = []
                if connection is not None:
                    try:
                        held = await open_bot_positions()
                    except Exception:
                        held = []
                if grid is not None:
                    grid.reset()          # clears any halt or stale armed flag
                    grid.notices_reset()  # answer this command, do not mute it
                    write_env_value("GRID_ENABLED", "1")
                    lines.append("• شغّلت الشبكة — تنصب نفسها على السعر الحالي أول ما أرجع")
                lines.append("• شغّلت النظام 🟢")
                if held:
                    lines += [
                        f"• `{len(held)}` صفقة مفتوحة رجعت تحت إدارة البوت",
                        "",
                        "⚠️ يعني رجع يشتغل عليها:",
                        f"• حصاد الباسكت عند `+{grid.GRID_TP_CASH:g}$` — يغلق الكل سوا",
                        "• ووقف الشبكة الكلي لو وصلته الخسارة العائمة",
                    ]
                lines.append("\n♻️ أعيد التشغيل...")
                await send_long("\n".join(lines))
                await asyncio.sleep(1.0)
                os._exit(0)
            elif text.startswith("/pause") or text.startswith("/freeze"):
                # "Stop the bot without closing my trades." /stop closes everything and
                # /grid off closes the grid's trades, so there was no command for this at
                # all - the panel switch left the broker's pending orders armed, and they
                # kept opening new trades with nobody managing them.
                bot_active = False
                write_env_value("BOT_ACTIVE", "0")
                lines = ["⏸ *جمّدت البوت — بدون ما أغلق ولا صفقة*", ""]
                cancelled = 0
                if grid is not None and connection is not None:
                    try:
                        cancelled = await grid.cancel_all(connection)
                    except Exception as e:
                        lines.append(f"• ⚠️ ما كدرت ألغي الأوامر المعلّقة: `{str(e)[:150]}`")
                elif connection is None:
                    lines.append("• ⚠️ ماكو اتصال — الأوامر المعلّقة باقية عند الوسيط، "
                                 "ألغها من المنصة بنفسك")
                if grid is not None:
                    st = grid.load()
                    st["armed"] = False
                    st["crowded"] = False
                    grid.save(st)
                    write_env_value("GRID_ENABLED", "0")
                held = []
                if connection is not None:
                    try:
                        held = await open_bot_positions()
                    except Exception:
                        held = []
                lines += [
                    f"• ألغيت `{cancelled}` أمر معلّق — ما ينفتح ولا صفقة جديدة",
                    "• أطفيت الشبكة والنظام (ويبقون مطفيين حتى بعد إعادة التشغيل)",
                    f"• تركت `{len(held)}` صفقة مفتوحة مثل ما هي",
                    "",
                    "🛡 *وهذا يبقى شغّال عليها:*",
                    "• وقف التعادل والتريلينغ — أي صفقة دخلت بالربح تبقى محروسة",
                    "• ما ينغلق شي تلقائياً بخسارة — وقف الشبكة الكلي مطفي هو بعد",
                    "",
                    "للرجوع: `/resume` — أمر واحد يرجّع كل شي.",
                ]
                await send_long("\n".join(lines), markup=keyboard())
            elif text.startswith("/stop"):
                bot_active = False
                write_env_value("BOT_ACTIVE", "0")   # or the restart below turns it back on
                lines = ["🛑 *إيقاف كامل*", ""]
                if connection is not None:
                    try:
                        closed, skipped = await close_bot_positions()
                        lines.append(f"• أغلقت `{closed}` صفقة")
                        if skipped:
                            lines.append(f"• تركت `{skipped}` صفقة مسلّمة إلك")
                    except Exception as e:
                        lines.append(f"• ⚠️ فشل الإغلاق: `{str(e)[:150]}`")
                else:
                    lines.append("• ⚠️ ماكو اتصال — ما كدرت أغلق شي، افحص المنصة بنفسك")
                if grid is not None:
                    grid.reset()
                    write_env_value("GRID_ENABLED", "0")
                    lines.append("• أطفيت الشبكة وألغيت أوامرها")
                lines += ["• أطفيت النظام — ما يفتح ولا صفقة جديدة", "",
                          "للرجوع: `/grid on` ثم زر *النظام* من اللوحة."]
                await send_long("\n".join(lines))
                await asyncio.sleep(1.0)
                os._exit(0)
            elif text.startswith("/mine"):
                if grid is None:
                    await send_long("⚠️ الوحدة غير موجودة — أرسل `/update`.", markup=keyboard())
                else:
                    await send_long(await grid.released_text(connection), markup=keyboard())
            elif text.startswith("/grid"):
                await handle_grid_command(text)
            elif text.startswith("/hook"):
                await handle_hook_command(text)
            elif text.startswith("/accounts"):
                token = os.environ.get("META_API_TOKEN", "")
                if not token:
                    await send_long("🔑 ماكو توكن MetaApi. أرسل `/setkey metaapi <التوكن>`.",
                                    markup=keyboard())
                else:
                    await send_long("⏳ أجيب حساباتك من MetaApi...")
                    err, accounts = await list_metaapi_accounts(token)
                    if err:
                        await send_long(f"❌ ما كدرت أوصل: `{err[:250]}`", markup=keyboard())
                    elif not accounts:
                        await send_long("⚠️ ماكو أي حساب مربوط بالتوكن.", markup=keyboard())
                    else:
                        now = next((a for a in accounts if a["id"] == ACCOUNT_ID), None)
                        head = (f"📒 *حساباتك* (`{len(accounts)}`)\n"
                                f"الشغّال الآن: *{(now or {}).get('name') or 'مو من هذي'}*"
                                f" — `{(now or {}).get('server', '؟')}`\n\n")
                        await send_long(head + accounts_block(accounts)
                                        + "\n\n⚠️ بدّل الحساب بعد `/stop` بس، حتى ما تترك "
                                          "صفقات مفتوحة بلا حارس.", markup=keyboard())
            elif text.startswith("/reconcile") or text.startswith("/مطابقة"):
                if grid is None or connection is None:
                    await send_long("محتاج اتصال بالوسيط أول — `/check`.", markup=keyboard())
                else:
                    await send_long(await grid.reconcile_report(
                        connection, SYMBOL, (MAGIC_BUY, MAGIC_SELL) + grid.MAGICS),
                        markup=keyboard())
            elif text.startswith("/testtrade") or text.startswith("/اختبار"):
                await handle_testtrade(text)
            elif text.startswith("/rollback"):
                await handle_rollback()
            elif text.startswith("/live"):
                await handle_go_live()
            elif text.startswith("/order") or text.startswith("/امر"):
                await handle_order_command(text)
            elif text.startswith("/break") or text.startswith("/كسر"):
                await handle_break_command(text)
            elif text.startswith("/sleep") or text.startswith("/نوم"):
                await handle_sleep_command(text)
            elif text.startswith("/adopt") or text.startswith("/unadopt"):
                await handle_adopt_command(text)
            elif text.startswith("/why") or text.startswith("/ليش"):
                if grid is None:
                    await send_long("وحدة الشبكة غير موجودة — `/update`.", markup=keyboard())
                else:
                    px = 0.0
                    try:
                        q = await market_price(SYMBOL)
                        px = (float(q.get("bid", 0) or 0) + float(q.get("ask", 0) or 0)) / 2
                    except Exception:
                        pass
                    await send_long(
                        await grid.why_not(connection, SYMBOL, bot_active, px),
                        markup=keyboard())
            elif text.startswith("/compare") or text.startswith("/قارن"):
                # Read the live broker and the local terminal side by side and report
                # every difference, trading on neither. The point is to make the switch
                # away from the paid bridge a measured decision, not a hopeful one.
                if compare is None:
                    await send_long("وحدة المقارنة مو محمّلة.", markup=keyboard())
                elif connection is None:
                    await send_long("ماكو اتصال بالوسيط الحالي — جرّب بعد شوي.",
                                    markup=keyboard())
                elif broker_mt5 is None or not broker_mt5.available():
                    await send_long(
                        "🖥 **المقارنة تحتاج منصة MT5 على نفس الجهاز.**\n"
                        "على ويندوز: `pip install MetaTrader5`، وافتح المنصة وسجّل دخول.\n"
                        "هسه البوت شغّال على وسيط ثاني، فماكو طرف ثاني أقارنه بيه.",
                        markup=keyboard())
                else:
                    await send_long("📊 أقرا من الطرفين... ثانية.", markup=keyboard())
                    other = None
                    try:
                        other = broker_mt5.MT5Broker()
                        await asyncio.wait_for(other.connect(), timeout=90)
                        a = await compare.snapshot(connection, SYMBOL, BROKER)
                        b = await compare.snapshot(other, SYMBOL, "mt5")
                        await send_long(
                            compare.render(compare.compare(a, b), BROKER, "mt5"),
                            markup=keyboard())
                    except Exception as e:
                        await send_long(f"ما كدرت أقارن: `{e}`", markup=keyboard())
                    finally:
                        # The comparison connection is its own; closing it must never
                        # disturb the one the bot actually trades on.
                        if other is not None:
                            try:
                                await other.close()
                            except Exception as e:
                                log.warning(f"compare: closing the second broker: {e}")
            elif text.startswith("/perf") or text.startswith("/أداء"):
                if connection is None or grid is None:
                    await send_long("ماكو اتصال — جرّب بعد شوي.", markup=keyboard())
                else:
                    _p = text.split()
                    _d = int(_p[1]) if len(_p) > 1 and _p[1].isdigit() else 30
                    await send_long(f"⏳ أقرا تاريخ آخر `{_d}` يوم من الوسيط...")
                    await send_long(
                        await grid.history_report(connection, SYMBOL, _d) + "\n"
                        + whoami_line(), markup=keyboard())
            elif text.startswith("/trades") or text.startswith("/صفقات"):
                if connection is None or grid is None:
                    await send_long("ماكو اتصال — جرّب بعد شوي.", markup=keyboard())
                else:
                    b = a = 0.0
                    try:
                        q = await market_price(SYMBOL)
                        b, a = float(q.get("bid", 0) or 0), float(q.get("ask", 0) or 0)
                    except Exception:
                        pass
                    await send_long(
                        await grid.trades_report(connection, SYMBOL, b, a)
                        + "\n" + whoami_line(), markup=keyboard())
            elif text.startswith("/risk") or text.startswith("/حدود"):
                _a = text.split()[1].strip().lower() if len(text.split()) > 1 else ""
                if _a in ("on", "تشغيل"):
                    write_env_value("RISK_ENABLED", "1")
                    await send_long("✅ شغّلت حدود المخاطرة.\n♻️ أعيد التشغيل...")
                    os._exit(0)
                elif _a in ("off", "ايقاف", "إيقاف"):
                    # Saying yes to this is saying yes to the state the screenshots
                    # showed, so it is spelled out rather than acknowledged quietly.
                    write_env_value("RISK_ENABLED", "0")
                    await send_long(
                        "⚠️ *أطفيت كل الحدود* — ماكو وقف إجباري، ماكو سقف لوت، "
                        "وماكو قاطع.\nترجعها بـ `/risk on`.\n♻️ أعيد التشغيل...")
                    os._exit(0)
                else:
                    await send_long(await risk_report() + "\n" + whoami_line(),
                                    markup=keyboard())
            elif text.startswith("/spec") or text.startswith("/rules"):
                if connection is None or grid is None:
                    await send_long("ماكو اتصال — جرّب بعد شوي.", markup=keyboard())
                else:
                    px = 0.0
                    try:
                        q = await market_price(SYMBOL)
                        px = (float(q.get("bid", 0) or 0) + float(q.get("ask", 0) or 0)) / 2
                    except Exception:
                        pass
                    await send_long(await grid.spec_report(connection, SYMBOL, px),
                                    markup=keyboard())
            elif text.startswith("/gold") or text.startswith("/asset"):
                _parts = text.split(maxsplit=1)
                _arg = _parts[1] if len(_parts) > 1 else (
                    "" if _parts[0].startswith("/asset") else "gold")
                await handle_gold_symbol(_arg)
            elif text.startswith("/paper"):
                write_env_value("BROKER", "paper")
                await send_long("📄 *تحويل إلى الحساب التجريبي الداخلي*\n"
                                "نفس الاستراتيجية بأسعار حقيقية، بدون وسيط ولا كلفة.\n"
                                "♻️ أعيد التشغيل الآن...")
                os._exit(0)
            elif text.startswith("/report"):
                await send_long(broker_paper.report() if broker_paper else "⚠️ الوحدة غير موجودة، أرسل /update أولاً.",
                                markup=keyboard())
            elif text.startswith("/lot"):
                parts = text.split()
                if len(parts) < 2:
                    await send_long(f"اللوت الحالي: `{TRADE_LOT}`\nللتغيير: `/lot 0.01`", markup=keyboard())
                else:
                    try:
                        lot = float(parts[1])
                    except ValueError:
                        lot = 0
                    if not 0 < lot <= 10:
                        await send_long("حجم غير صالح.")
                    else:
                        write_env_value("TRADE_LOT", str(lot))
                        # Nothing to rescale any more. The two thresholds this block
                        # used to resize - MIN_CASH_PROFIT and PULLBACK_CASH - were
                        # the dead give-back's, and the live rule is a PERCENTAGE of
                        # the peak, which is already lot-independent. The pinning
                        # machinery existed only to protect them from this block.
                        limits = f"• الارتداد: {trail_rule_line()}\n"
                        await send_long(
                            f"✅ *اللوت صار* `{lot}`\n\n"
                            f"والحدود:\n{limits}"
                            f"• الاختراق: `{BREAKOUT_DIST}$` (ما يتغير — مسافة سعر)\n\n"
                            "♻️ أعيد التشغيل...")
                        os._exit(0)
            elif text.startswith("/signal"):
                on = "off" not in text.lower()
                write_env_value("SIGNAL", "1" if on else "0")
                if on:
                    # the bookkeeping runs on free prices; the human is the one who executes
                    write_env_value("BROKER", "paper")
                    await send_long(
                        "🔔 *وضع الإشارات مفعّل*\n\n"
                        "البوت يراقب الذهب بأسعار حقيقية وبنفس استراتيجيتك، ويرسل لك أمر تنفيذ واضح:\n"
                        "«افتح شراء الآن» / «اغلق الآن، الربح +2.2$»\n"
                        "وأنت تنفّذ بضغطتين بتطبيق MT5.\n\n"
                        "✅ بدون MetaApi · بدون اشتراك · بدون توثيق هوية\n"
                        "♻️ أعيد التشغيل الآن...")
                else:
                    await send_long("🔄 أطفيت وضع الإشارات. ♻️ أعيد التشغيل...")
                os._exit(0)
            elif text.startswith("/entry"):
                parts = text.split()
                if len(parts) < 2:
                    await send_long("الصيغة: `/entry 4468.5` — سعر دخولك الحقيقي من المنصة.")
                else:
                    try:
                        price = float(parts[1])
                    except ValueError:
                        await send_long("السعر غير صالح.")
                    else:
                        global buy_anchor, sell_anchor
                        which = "buy" if "sell" not in text.lower() else "sell"
                        if which == "buy":
                            buy_anchor = price
                        else:
                            sell_anchor = price
                        await send_long(f"✅ ضبطت سعر دخول *{'الشراء' if which == 'buy' else 'البيع'}* على `{price}`.\n"
                                        "الأرباح تُحسب من هذا السعر الآن.", markup=keyboard())
            elif text.startswith("/lean"):
                on = "off" not in text.lower()
                write_env_value("LEAN", "1" if on else "0")
                await send_long(("🧹 *وضع التداول فقط*\nألغيت الأخبار والتحليل والصفقة اليومية. "
                                 "أزرار التداول فقط.\nترجعها بأمر `/lean off`."
                                 if on else
                                 "🔄 *رجعت الأخبار والتحليل*."))
                os._exit(0)
            elif text.startswith("/check"):
                await send_long(await broker_check(), markup=keyboard())
            elif text.startswith("/setkey"):
                await handle_setkey(text, cid, update.message.message_id)
            elif text.startswith("/session"):
                global session_until
                parts = text.split()
                try:
                    hours = float(parts[1]) if len(parts) > 1 else SESSION_HOURS_DEFAULT
                except ValueError:
                    hours = SESSION_HOURS_DEFAULT
                hours = max(0.25, min(hours, 24))
                session_until = time.time() + hours * 3600
                await send_long(f"⚡ فتحت جلسة تداول لمدة `{hours}` ساعة — التنفيذ فوري خلالها، "
                                "وبعدها يرجع للتوفير تلقائياً.", markup=keyboard())
                asyncio.create_task(wake_for_execution("بداية جلسة التداول"))
            elif text.startswith("/savings"):
                state = "😴 نائم الآن (توفير)" if saver_sleeping else ("🟢 السوق مفتوح" if not market_closed() else "⏳ بانتظار إغلاق الصفقات")
                await send_long(f"{savings_line()}\n• الحالة: {state}\n• الوضع: {mode_label()}", markup=keyboard())
            elif text.startswith("/keys"):
                await send_long(intel.keys_status() if intel is not None else "⚠️ وحدة التحليل غير مثبتة.", markup=keyboard())
            elif text.startswith("/update"):
                await send_long("⏳ جاري سحب آخر نسخة من GitHub... (لحد دقيقتين)")
                try:
                    err = await asyncio.wait_for(asyncio.to_thread(self_update), timeout=900)
                except asyncio.TimeoutError:
                    err = "⚠️ التحديث طوّل أكثر من اللازم وتوقف. البوت مستمر بالنسخة الحالية — جرب `/update` مرة ثانية."
                except Exception as e:
                    err = f"⚠️ فشل التحديث: `{str(e)[:300]}`"
                if err:
                    await send_long(err, markup=keyboard())
                else:
                    await send_long("✅ تم التحديث. جاري إعادة التشغيل...")
                    os._exit(0)
            elif text.startswith("/restart"):
                await send_long("♻️ إعادة التشغيل...")
                os._exit(0)
            elif text.startswith("/help"):
                await send_long(HELP_TEXT, markup=keyboard())
        elif update.callback_query:
            asyncio.create_task(handle_callback(update.callback_query))
    except Exception as e:
        # This used to log and stop there. The owner runs this from a phone with no
        # shell, so a line in a log file he cannot open is the same as silence - and
        # silence here looks exactly like a dead bot: the engines keep sending their
        # scheduled notices while every command he types vanishes. That happened, for
        # eight and a half hours, and the only evidence was that nothing came back.
        log.error(f"Process update error: {e}", exc_info=True)
        try:
            _cmd = ""
            if getattr(update, "message", None) and update.message.text:
                _cmd = update.message.text.strip().split()[0]
            await send_long(f"🚨 *الأمر `{_cmd or '؟'}` وقع بخطأ داخلي*\n"
                            f"`{type(e).__name__}: {str(e)[:300]}`\n"
                            f"• البوت شغّال — هذا الأمر وحده فشل\n"
                            f"• جرّب `/update` إذا تكرر")
        except Exception:
            log.error("could not even report the failure to telegram", exc_info=True)


# When the last getUpdates call actually came back. Sending and receiving are two
# different paths on this bot, and only one of them is visible to the owner: if the
# receiving half stops, the engines carry on posting their scheduled notices and the
# bot looks perfectly healthy while every command he types disappears. That is not a
# hypothetical - it ran that way for eight and a half hours before the process died,
# and nothing in the chat said so. This timestamp is what lets the bot notice.
_poll = {"ok": 0.0, "warned": 0.0}
try:
    LISTEN_DEAD_SECS = float(os.environ.get("LISTEN_DEAD_SECS", "300"))
except (TypeError, ValueError):
    LISTEN_DEAD_SECS = 300.0
# How long an engine must have been up for its failure to count as a stumble rather
# than a loop.
HEALTHY_RUN_SECS = 60.0


async def listener_watchdog():
    """Say it out loud when the bot can send but can no longer hear.

    Deliberately a separate task from the listener: a watchdog that lives inside the
    thing it watches reports nothing when that thing is the part that stopped.
    """
    while True:
        await asyncio.sleep(60)
        if LISTEN_DEAD_SECS <= 0 or not _poll["ok"]:
            continue                      # never polled yet; nothing to compare to
        quiet = time.time() - _poll["ok"]
        if quiet < LISTEN_DEAD_SECS:
            continue
        if time.time() - _poll["warned"] < 3600:
            continue                      # one warning an hour, not one a minute
        _poll["warned"] = time.time()
        await notify(f"🚨 *ما أستلم أوامر من `{int(quiet // 60)}` دقيقة*\n"
                     f"• الإرسال شغّال — هذي الرسالة دليله\n"
                     f"• بس أوامرك ما تصلني، فلا تعتمد على أي أمر ترسله\n"
                     f"• أعد تشغيل الخدمة من Oracle")


async def telegram_listener():
    offset = None
    conflicts = 0
    while True:
        try:
            updates = await asyncio.wait_for(bot.get_updates(offset=offset, timeout=10), timeout=20)
            conflicts = 0
            _poll["ok"] = time.time()
            for u in updates:
                offset = u.update_id + 1
                asyncio.create_task(process_update(u))
        except Exception as e:
            # A 409 means someone else is polling this token: the bot can still send, but
            # commands never arrive. Say so instead of failing silently forever.
            if "Conflict" in str(e) or "409" in str(e):
                conflicts += 1
                log.error(f"telegram conflict ({conflicts}): another poller holds this token")
                if conflicts == 5:
                    await notify("⚠️ *في نسخة ثانية من البوت شغالة* على نفس التوكن، فأوامرك ما تصلني.\n"
                                 "شغّل هذا مرة وحدة من Termux:\n"
                                 "`sudo systemctl stop tradingbot; pkill -f range_harvester.py; sudo systemctl start tradingbot`")
                await asyncio.sleep(min(5 * conflicts, 60))
                continue
            log.warning(f"telegram poll error: {e}")
            await asyncio.sleep(2)


async def supervise(name, coro_func):
    """Keep an engine running, and never let one die quietly.

    Every engine here is an endless loop, so returning is as much a fault as raising -
    but the old version logged "exited; not restarting" and returned, leaving a dead
    engine behind with nothing said to anyone. If that engine is the Telegram
    listener, the bot goes on sending its scheduled notices while every command the
    owner types disappears, which is indistinguishable from a crash he can see. It
    restarts now, and it says so.
    """
    restarts = 0
    while True:
        began = time.time()
        try:
            await coro_func()
            restarts += 1
            log.error(f"Task '{name}' returned unexpectedly (restart {restarts})")
            if restarts in (1, 5, 20):
                await notify(f"⚠️ *المحرك '{name}' توقف من نفسه* — أعيد تشغيله "
                             f"(المحاولة `{restarts}`).")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            restarts += 1
            log.error(f"Task '{name}' crashed unexpectedly: {e}", exc_info=True)
            await notify(f"⚠️ **خطأ داخلي في '{name}'، جاري إعادة التشغيل تلقائياً...**\n`{e}`")
        # An engine that ran for a decent stretch before falling over is not the same
        # animal as one failing instantly in a loop, so the count resets. Without that
        # the backoff only ever grows, and an engine that stumbles once a day ends up
        # waiting a minute to come back for no reason at all.
        if time.time() - began > HEALTHY_RUN_SECS:
            restarts = 1
        # Backs off so a task that fails instantly cannot spin the CPU, but never
        # stops trying: an engine nobody restarts is an engine nobody notices.
        await asyncio.sleep(min(3 * restarts, 60))


def claim_single_instance():
    """Only one process may poll Telegram. Two pollers on one token means getUpdates
    returns 409 and the bot silently stops receiving commands while still able to send —
    which looks exactly like 'it just stopped'. An old process lingering after a restart
    is the usual cause, so refuse to start rather than become the second one."""
    import fcntl
    lock_path = os.path.join(BASE_DIR, "bot.lock")
    handle = open(lock_path, "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log.error("another instance already holds the lock; exiting so it keeps the token")
        raise SystemExit(0)
    handle.write(str(os.getpid()))
    handle.flush()
    return handle          # held for the life of the process


async def main():
    global bot
    _lock = claim_single_instance()
    load_chat_id()
    load_exec_mode()
    request = HTTPXRequest(connection_pool_size=8, connect_timeout=5.0, read_timeout=15.0, write_timeout=10.0, pool_timeout=5.0)
    bot = Bot(token=TELEGRAM_BOT_TOKEN, request=request)
    await bot.initialize()
    try:
        await bot.set_my_commands([
            BotCommand("start", "لوحة التحكم"),
            BotCommand("keys", "حالة المفاتيح"),
            BotCommand("savings", "كم وفّرنا من كلفة MetaApi"),
            BotCommand("session", "جلسة تداول بتنفيذ فوري: /session 3"),
            BotCommand("check", "فحص الاتصال والحساب"),
            BotCommand("live", "تنفيذ آلي على MetaApi (البوت ينفّذ بنفسه)"),
            BotCommand("accounts", "قائمة حساباتك والتبديل بينها"),
            BotCommand("gold", "ضبط اسم أداة الذهب عند وسيطك تلقائياً"),
            BotCommand("asset", "ضبط الأداة: /asset btc أو /asset gold"),
            BotCommand("spec", "قواعد الوسيط للأداة ومقارنتها بإعداداتك"),
            BotCommand("trades", "كل صفقة مفتوحة: مين يديرها وشنو يحميها"),
            BotCommand("perf", "الأداء الحقيقي من تاريخ حسابك: /perf 30"),
            BotCommand("risk", "حدود المخاطرة والتعرّض وحالة قاطع الأمان"),
            BotCommand("compare", "يقارن الوسيط الحالي مع منصة MT5 بدون أي تداول"),
            BotCommand("why", "ليش الشبكة ما تنصب — يمشي بكل البوابات"),
            BotCommand("hook", "ربط TradingView: الرابط والحالة"),
            BotCommand("grid", "شبكة المضاعفة المكبوحة: الحالة والإعداد"),
            BotCommand("mine", "صفقاتك المسلّمة ومتابعتها"),
            BotCommand("pause", "تجميد: يوقف كل شي جديد ويخلي صفقاتك مفتوحة"),
            BotCommand("resume", "رجوع للعمل بعد التجميد"),
            BotCommand("stop", "إيقاف كامل: يغلق كل شي ويطفي البوت"),
            BotCommand("signal", "وضع الإشارات: أنت تنفّذ بـ MT5"),
            BotCommand("lot", "تغيير حجم اللوت: /lot 0.01"),
            BotCommand("entry", "تصحيح سعر الدخول: /entry 4468.5"),
            BotCommand("paper", "حساب تجريبي داخلي بدون وسيط"),
            BotCommand("report", "أداء الحساب التجريبي"),
            BotCommand("capital", "ربط Capital.com: /capital <مفتاح> <إيميل> <كلمة سر>"),
            BotCommand("setkey", "حفظ مفتاح: /setkey claude sk-ant-..."),
            BotCommand("update", "تحديث الكود من GitHub"),
            BotCommand("restart", "إعادة تشغيل البوت"),
            BotCommand("help", "قائمة الأوامر"),
        ])
    except Exception as e:
        log.warning(f"set_my_commands failed: {e}")
    pulled = await asyncio.to_thread(fetch_missing_modules)
    if pulled:
        log.info(f"fetched missing modules {pulled}; restarting to load them")
        os._exit(0)
    global HOOK_SECRET
    if HOOK_ENABLED and not HOOK_SECRET:
        import secrets
        HOOK_SECRET = secrets.token_urlsafe(24)
        write_env_value("HOOK_SECRET", HOOK_SECRET)
        log.info("generated a webhook secret")
    if grid is not None and datafeed is not None:
        # One price source for both engines, and it is the free one unless the broker's
        # reads happen to be free too. This is what lets the bot keep managing trades
        # while the API is throttled: it can still see, and moving a stop is a write.
        grid.PRICE_HOOK = market_price
        grid.set_symbol(SYMBOL)   # one source of truth for which instrument is ours
        log.info("grid price source: free feed (calibrated), broker only when streaming")
    log.info("Bot booting up (supervised mode)")
    tasks = [
        supervise("connection", ensure_connection),
        supervise("range_engine", range_engine),
        supervise("telegram_listener", telegram_listener),
        supervise("listener_watchdog", listener_watchdog),
        supervise("cost_governor", cost_governor),
        supervise("hook_server", hook_server),
        supervise("protect", protect_engine),
        supervise("heartbeat", heartbeat_engine),
        supervise("range_break", range_break_engine),
        # Runs whatever the strategy is doing, and whether or not /pause is on: the
        # account switch and the stop sweep are protection, and protection does not
        # take the same breaks the engine does.
        supervise("risk_engine", risk_engine),
        supervise("heartbeat_file", heartbeat_file_engine),
    ]
    if grid is not None:
        # Watching what was handed over is not conditional on the grid running: those
        # trades outlive it, and an unwatched one is how a small loss becomes a large one.
        tasks.append(supervise("released_watch", lambda: grid.released_watcher(
            lambda: connection, notify)))
        if grid.GRID_ENABLED:
            tasks.append(supervise("grid_engine", lambda: grid.grid_engine(
                lambda: connection, SYMBOL, notify, lambda: bot_active)))
    if intel is not None and not LEAN:
        tasks.append(supervise("news_watcher", lambda: intel.news_watcher(fetch_candles, SYMBOL, notify)))
        tasks.append(supervise("daily_scheduler", lambda: intel.daily_scheduler(fetch_candles, SYMBOL, notify)))
        log.info(f"broker={BROKER} | intel enabled: claude={'yes' if intel.claude_ready() else 'no'} news={'yes' if intel.FINNHUB_API_KEY else 'no'}")
    await asyncio.gather(*tasks)


if __name__ == "__main__":
    asyncio.run(main())
