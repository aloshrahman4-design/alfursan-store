"""Sync a PUBLIC Telegram channel into catalog/products.json — no bot, no token.

Reads the channel's public web preview (https://t.me/s/<channel>), turns every
post that has photos into a store product, downloads its photos into
catalog/img/ (so they are served by GitHub Pages and never expire), and writes
catalog/products.json, which index.html merges with the Firestore products.

Runs from .github/workflows/channel-sync.yml every few minutes. Free: GitHub
Actions is unlimited for public repositories. Python standard library only.

Rules:
  * Only posts newer than config "since" are imported (older ones are already
    in Firestore from the old bot).
  * Photo albums are paired with the text message posted right after them
    (that is how the channel posts: photos first, then name and price).
  * Posts from the last few days are re-read on every run, so an edited or
    deleted post updates on the site too.
  * A post whose text contains #مخفي or #hide is skipped.
"""

import html
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CATALOG = os.path.join(ROOT, "catalog")
IMG_DIR = os.path.join(CATALOG, "img")
CONFIG_PATH = os.path.join(CATALOG, "config.json")
PRODUCTS_PATH = os.path.join(CATALOG, "products.json")

MAX_IMAGES_PER_POST = 10
UA = "Mozilla/5.0 (compatible; store-catalog-sync/1.0)"

AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")

CATEGORIES = [
    ("فستان", ["فستان", "فساتين", "دريس"]),
    ("طقم", ["طقم", "اطقم", "أطقم", "سيت"]),
    ("دشداشة", ["دشداشه", "دشداشة", "دشاديش"]),
    ("تراك", ["تراك", "ترنك", "رياضي"]),
    ("حذاء", ["حذاء", "احذية", "أحذية", "كعب", "سليبر", "شوز", "بوت", "صندل", "نعال"]),
    ("قميص", ["قميص", "بلوز", "بلوزة", "تيشيرت", "تيشرت", "توب"]),
    ("بنطرون", ["بنطرون", "بنطلون", "جينز", "سروال"]),
    ("عباية", ["عباية", "عبايه", "عباءة"]),
    ("تنورة", ["تنورة", "تنوره", "جيب"]),
    ("بيجامة", ["بيجامة", "بيجامه", "منامة"]),
    ("جاكيت", ["جاكيت", "جاكت", "معطف", "كوت", "سترة"]),
    ("حقيبة", ["حقيبة", "حقيبه", "جنطة", "جنطه", "شنطة"]),
]


def log(*a):
    print(*a, flush=True)


def fetch(url, binary=False, tries=3):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=30) as r:
                data = r.read()
                return data if binary else data.decode("utf-8", "replace")
        except Exception as e:  # network hiccup: back off and retry
            last = e
            time.sleep(2 * (i + 1))
    raise last


# ───────────────────────── parsing the channel page ─────────────────────────

def clean_text(fragment):
    if not fragment:
        return ""
    s = re.sub(r"<br\s*/?>", "\n", fragment)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s)
    s = re.sub(r"[ \t‏‎]+", " ", s)
    return "\n".join(line.strip() for line in s.split("\n")).strip()


def parse_page(page_html):
    """Return (posts, before_id). posts: list of dicts, newest last."""
    posts = []
    chunks = page_html.split('class="tgme_widget_message_wrap')[1:]
    for ch in chunks:
        m = re.search(r'data-post="([^"/]+)/(\d+)"', ch)
        if not m:
            continue
        post_id = int(m.group(2))
        tm = re.search(r'<time[^>]*datetime="([^"]+)"', ch)
        date = tm.group(1) if tm else ""
        txt = re.search(
            r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', ch, re.S)
        text = clean_text(txt.group(1)) if txt else ""
        photos = re.findall(
            r'tgme_widget_message_photo_wrap[^"]*"[^>]*?background-image:url\(\'([^\']+)\'\)', ch)
        # video posts: use the video's thumbnail as the product picture
        thumbs = re.findall(
            r'tgme_widget_message_video_thumb"[^>]*?background-image:url\(\'([^\']+)\'\)', ch)
        seen, images = set(), []
        for u in photos + thumbs:
            if u not in seen:
                seen.add(u)
                images.append(u)
        posts.append({"id": post_id, "date": date, "text": text,
                      "images": images[:MAX_IMAGES_PER_POST]})
    prev = re.search(r'<link rel="prev" href="[^"]*before=(\d+)"', page_html)
    return posts, (int(prev.group(1)) if prev else None)


# ─────────────────────── turning a post into a product ───────────────────────

def to_number(raw, suffix):
    has_thousand_word = bool(suffix and re.search("الف|ألف|آلاف|الاف|k", suffix, re.I))
    half = bool(suffix and "نص" in suffix)
    raw = raw.translate(AR_DIGITS).replace("٫", ".").replace("،", "").replace(",", "")
    try:
        n = float(raw)
    except ValueError:
        return 0
    if half:
        n += 0.5
    if has_thousand_word or n < 1000:
        n *= 1000
    n = int(round(n))
    return n if 1000 <= n <= 5_000_000 else 0


NUM = r"(\d+(?:[.,٫]\d+)?)"
THOUSAND = r"\s*((?:و\s*نص\s*)?(?:الف|ألف|آلاف|الاف|k|K)|و\s*نص)?"


def find_price(text, labels):
    t = text.translate(AR_DIGITS)
    for label in labels:
        m = re.search(label + r"[^\d\n]{0,15}" + NUM + THOUSAND, t)
        if m:
            n = to_number(m.group(1), m.group(2) or "")
            if n:
                return n
    return 0


def extract_product(post):
    text = post["text"]
    if re.search(r"#(مخفي|hide)", text):
        return None
    lines = [l for l in text.split("\n") if l.strip()]
    name = lines[0] if lines else "موديل جديد"
    cut = re.search(r"\s(فر[يى]\s*سايز|يلبس|قياس|سعر|الدرزن|درزن|بسعر)", name)
    if cut and cut.start() >= 4:
        name = name[:cut.start()].strip(" -،,.")
    if len(name) > 90:
        name = name[:90].rsplit(" ", 1)[0] + "…"
    description = " · ".join(lines[1:])[:600]

    price = find_price(text, [r"سعر\s*(?:ال)?قطع[ةه]", r"سعر\s*(?:ال)?مفرد", r"(?:ال)?مفرد",
                              r"(?:ال)?قطع[ةه]\s*(?:الوحد[ةه])?", r"(?:ال)?سعر"])
    wholesale = find_price(text, [r"سعر\s*(?:ال)?دزن", r"سعر\s*(?:ال)?درزن", r"(?:ال)?درزن",
                                  r"(?:ال)?دزن", r"(?:ال)?جمل[ةه]"])
    if not price:  # a bare "25 الف" or "25000" anywhere in the post
        m = re.search(NUM + r"\s*(الف|ألف)", text.translate(AR_DIGITS))
        if m:
            price = to_number(m.group(1), "الف")
    if price and wholesale and price > wholesale / 4:
        # a typo like "١22 الف" next to a 185 الف dozen: try dropping the stray digit
        cand = to_number(str(price // 1000)[1:] or "0", "الف")
        price = cand if cand and wholesale / 14 <= cand <= wholesale / 4 else 0

    sizes = []
    if re.search(r"فر[يى]\s*سايز|free\s*size", text, re.I):
        sizes.append("فري سايز")
    for s in re.findall(r"\b(XS|S|M|L|XL|XXL|XXXL|[2-5]XL)\b", text.upper()):
        if s not in sizes:
            sizes.append(s)

    category, first_at = "منوعات", len(text) + 1
    for cat, words in CATEGORIES:
        for w in words:
            i = text.find(w)
            if 0 <= i < first_at:
                category, first_at = cat, i

    return {"name": name, "description": description, "price": price,
            "wholesalePrice": wholesale, "category": category, "sizes": sizes,
            "colors": []}


# ─────────────────────────────────── main ───────────────────────────────────

PAIR_GAP = 20 * 60          # photos and their caption-message within 20 minutes
MAX_IMAGES = 12             # per product
NORMAL_LOOKBACK = 4 * 86400 # after the first full import, re-read the last 4 days


def parse_dt(s):
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        return None


def ts(post):
    d = parse_dt(post["date"])
    return d.timestamp() if d else 0


def has_price(text):
    return bool(re.search(r"سعر|الف|ألف|درزن|دزن|مفرد", text))


def group_posts(posts):
    """The channel posts photos as one or more albums WITHOUT text, then a
    separate text message with name/price. Pair them. Returns a list of
    (key_post_id, text_post_or_None, [photo posts])."""
    groups, pending = [], []
    last_text = None

    def flush_orphans():
        # photos with no text after them: use the text sent just before them
        if not pending:
            return
        t = last_text if last_text and 0 <= ts(pending[0]) - ts(last_text) <= PAIR_GAP else None
        groups.append((pending[0]["id"], t, list(pending)))
        pending.clear()

    for p in posts:
        if pending and ts(p) - ts(pending[-1]) > PAIR_GAP:
            flush_orphans()
        if p["images"] and not p["text"]:
            pending.append(p)
        elif p["images"]:                      # photos with their own caption
            photos = pending + [p]
            pending.clear()
            groups.append((photos[0]["id"], p, photos))
            last_text = p
        elif p["text"]:                        # text-only message
            if pending:
                photos = list(pending)
                pending.clear()
                groups.append((photos[0]["id"], p, photos))
            elif has_price(p["text"]) and not (last_text and last_text["text"] == p["text"]):
                groups.append((p["id"], p, []))  # a priced post whose photos are missing
            last_text = p
    flush_orphans()
    return groups


def shrink(path):
    """Resize big photos so the site stays fast (Pillow is optional)."""
    try:
        from PIL import Image
    except ImportError:
        return
    try:
        with Image.open(path) as im:
            im = im.convert("RGB")
            im.thumbnail((1000, 1000))
            im.save(path, "JPEG", quality=78, optimize=True, progressive=True)
    except Exception as e:
        log(f"  ! could not resize {path}: {e}")


def save_group_images(key, urls):
    paths = []
    for i, u in enumerate(urls):
        rel = f"catalog/img/{key}_{i}.jpg"
        full = os.path.join(ROOT, rel)
        if not os.path.exists(full):
            try:
                data = fetch(u, binary=True)
            except Exception as e:
                log(f"  ! image {key}_{i} failed: {e}")
                continue
            with open(full, "wb") as f:
                f.write(data)
            shrink(full)
        paths.append(rel)
    return paths


def main():
    cfg = json.load(open(CONFIG_PATH, encoding="utf-8"))
    channel = (cfg.get("channel") or "").strip().lstrip("@")
    channel = re.sub(r"^https?://t\.me/(s/)?", "", channel).strip("/")
    if not channel:
        log("No channel configured in catalog/config.json — nothing to do.")
        return 0
    since = parse_dt(cfg.get("since") or "1970-01-01T00:00:00+00:00")
    state_path = os.path.join(CATALOG, "state.json")
    try:
        state = json.load(open(state_path, encoding="utf-8"))
    except Exception:
        state = {}
    if state.get("channel") != channel:
        state = {"channel": channel}
    full_import = not state.get("imported")
    stop_at = since if full_import else max(
        since, datetime.fromtimestamp(time.time() - NORMAL_LOOKBACK, timezone.utc))

    try:
        existing = {p["postId"]: p for p in json.load(open(PRODUCTS_PATH, encoding="utf-8"))}
    except Exception:
        existing = {}
    if full_import:
        existing = {}

    # 1. read the channel, newest page first, until we pass stop_at
    scraped, before, pages = {}, None, 0
    reached = False
    while pages < (150 if full_import else 10):
        url = f"https://t.me/s/{channel}" + (f"?before={before}" if before else "")
        page_posts, prev = parse_page(fetch(url))
        pages += 1
        if not page_posts:
            reached = True
            break
        for p in page_posts:
            scraped[p["id"]] = p
        od = parse_dt(min(page_posts, key=lambda p: p["id"])["date"])
        if prev is None or (od and od < stop_at):
            reached = True
            break
        before = prev
    if not scraped:
        log(f"Could not read any post from t.me/s/{channel} — is the channel public?")
        return 1
    posts = sorted(scraped.values(), key=lambda p: p["id"])
    log(f"Read {len(posts)} posts ({pages} pages), ids {posts[0]['id']}..{posts[-1]['id']}")
    if os.environ.get("SYNC_DUMP"):
        for p in posts[-60:]:
            log(f"DUMP {p['id']} {p['date'][:16]} img={len(p['images'])} text={p['text'][:160]!r}")

    # 2. the oldest half hour we read may be cut in the middle of a product:
    #    keep what we already had for it and rebuild everything newer
    edge = ts(posts[0]) + 1800
    window = [p for p in posts if ts(p) > edge and (parse_dt(p["date"]) or since) >= since]
    lo = window[0]["id"] if window else posts[-1]["id"] + 1
    products = {k: v for k, v in existing.items() if k < lo}

    for key, text_post, photos in group_posts(window):
        info = extract_product(text_post or {"text": ""})
        if info is None:
            continue
        urls = [u for ph in photos for u in ph["images"]][:MAX_IMAGES]
        images = save_group_images(key, urls)
        date = (text_post or photos[-1])["date"]
        products[key] = {"postId": key, "id": f"tg{key}", **info, "images": images,
                         "video": "", "createdAt": date,
                         "link": f"https://t.me/{channel}/{(text_post or photos[0])['id']}"}

    # 3. remove image files no product uses any more
    used = {img for p in products.values() for img in p["images"]}
    for fn in os.listdir(IMG_DIR):
        if fn != ".gitkeep" and f"catalog/img/{fn}" not in used:
            os.remove(os.path.join(IMG_DIR, fn))

    out = sorted(products.values(), key=lambda p: p["postId"], reverse=True)
    new_json = json.dumps(out, ensure_ascii=False, indent=1) + "\n"
    old_json = open(PRODUCTS_PATH, encoding="utf-8").read() if os.path.exists(PRODUCTS_PATH) else ""
    if new_json != old_json:
        with open(PRODUCTS_PATH, "w", encoding="utf-8") as f:
            f.write(new_json)
        log(f"products.json updated: {len(out)} products")
    else:
        log("No changes.")
    if full_import and reached:
        state["imported"] = True
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(state, f)
    return 0


# ──────────────────────── watch mode (near real time) ────────────────────────
#
# GitHub runs scheduled workflows very late (sometimes once every few hours),
# so the workflow instead keeps ONE run alive that checks the channel every
# minute. Checking is cheap: only the first channel page is read, and a full
# sync runs only when it changed (or every 15 minutes, to catch edits/deletes).

import hashlib
import subprocess


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)


def commit_and_push():
    last = int(git("log", "-1", "--format=%ct").stdout.strip() or 0)
    if time.time() - last > 30 * 86400:  # keep the repo "active" for GitHub
        with open(os.path.join(CATALOG, ".heartbeat"), "w") as f:
            f.write(datetime.now(timezone.utc).isoformat() + "\n")
    git("add", "-A", "catalog")
    if git("diff", "--cached", "--quiet").returncode == 0:
        return
    git("commit", "-q", "-m", "Sync new products from the Telegram channel")
    for _ in range(5):
        if git("pull", "--rebase", "-q", "origin", "main").returncode == 0 and \
           git("push", "-q", "origin", "HEAD:main").returncode == 0:
            log("  pushed to the site")
            return
        git("rebase", "--abort")
        time.sleep(5)
    log("  ! push failed, will retry next round")


def first_page_signature(channel):
    posts, _ = parse_page(fetch(f"https://t.me/s/{channel}"))
    raw = json.dumps([(p["id"], p["text"], p["images"]) for p in posts], ensure_ascii=False)
    return hashlib.sha1(raw.encode()).hexdigest()


def watch(minutes, every=60, full_every=15 * 60):
    cfg = json.load(open(CONFIG_PATH, encoding="utf-8"))
    channel = re.sub(r"^https?://t\.me/(s/)?", "", (cfg.get("channel") or "").strip().lstrip("@")).strip("/")
    if not channel:
        return main()
    end = time.time() + minutes * 60
    last_sig, last_full = None, 0.0
    while time.time() < end:
        try:
            sig = first_page_signature(channel)
            if sig != last_sig or time.time() - last_full > full_every:
                log(datetime.now(timezone.utc).strftime("%H:%M:%S"), "channel changed" if sig != last_sig else "periodic check")
                main()
                commit_and_push()
                last_sig, last_full = sig, time.time()
        except Exception as e:
            log("  ! round failed:", e)
        time.sleep(every)
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--watch":
        sys.exit(watch(float(sys.argv[2])))
    sys.exit(main())
