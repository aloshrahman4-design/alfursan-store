"""Sync one or more PUBLIC Telegram channels into catalog/products.json — no bot, no token.

Reads the channel's public web preview (https://t.me/s/<channel>), turns every
post that has photos into a store product, downloads its photos into
catalog/img/ (so they are served by GitHub Pages and never expire), and writes
catalog/products.json, which index.html merges with the Firestore products.

Runs from .github/workflows/channel-sync.yml every few minutes. Free: GitHub
Actions is unlimited for public repositories. Python standard library only.

Rules:
  * Channels are listed in catalog/config.json under "channels"; each has
    its own "since" date.
  * Only posts newer than a channel's "since" are imported (older ones are already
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
# SYNC_SITE picks which store folder to sync: "" is the clothes/wholesale store
# at the repo root, "skincare" is the skincare store in skincare/. Every path
# below (and every image path written into products.json) is relative to it.
SITE = os.environ.get("SYNC_SITE", "").strip("/")
SITE_DIR = os.path.join(ROOT, SITE) if SITE else ROOT
CATALOG = os.path.join(SITE_DIR, "catalog")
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


DEFAULT_CATEGORY = "منوعات"
DESCRIPTION_MAX = 600


def set_categories(cfg):
    """A store may list its own categories in config.json:
    "categories": [["سيروم", ["سيروم", "serum"]], ...], "defaultCategory": "...",
    and "descriptionMax" (how many characters of the post text to keep, default 600)."""
    global CATEGORIES, DEFAULT_CATEGORY
    if cfg.get("categories"):
        CATEGORIES = [(c[0], list(c[1])) for c in cfg["categories"]]
    DEFAULT_CATEGORY = cfg.get("defaultCategory") or DEFAULT_CATEGORY
    global DESCRIPTION_MAX
    DESCRIPTION_MAX = int(cfg.get("descriptionMax") or DESCRIPTION_MAX)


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
    description = " · ".join(lines[1:])[:DESCRIPTION_MAX]

    price = find_price(text, [r"سعر\s*(?:ال)?قطع[ةه]", r"سعر\s*(?:ال)?مفرد", r"(?:ال)?مفرد",
                              r"(?:ال)?قطع[ةه]\s*(?:الوحد[ةه])?", r"(?:ال)?سعر"])
    wholesale = find_price(text, [r"سعر\s*(?:ال)?دزن", r"سعر\s*(?:ال)?درزن", r"(?:ال)?درزن",
                                  r"(?:ال)?دزن", r"(?:ال)?جمل[ةه]"])
    if not price:  # a bare "25 الف" or "25000" anywhere in the post
        m = re.search(NUM + r"\s*(الف|ألف)", text.translate(AR_DIGITS))
        if m:
            price = to_number(m.group(1), "الف")
    if not price and not wholesale:  # "25000 دينار" / "25,000 د.ع"
        m = re.search(r"(\d{1,3}(?:[,،]\d{3})+|\d{4,7})\s*(?:دينار|د\.?\s*ع|IQD)", text.translate(AR_DIGITS), re.I)
        if m:
            price = to_number(m.group(1), "")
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

    category, first_at = DEFAULT_CATEGORY, len(text) + 1
    low = text.lower()
    for cat, words in CATEGORIES:
        for w in words:
            i = low.find(w.lower())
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
        full = os.path.join(SITE_DIR, rel)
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


def channel_name(raw):
    raw = (raw or "").strip().lstrip("@")
    return re.sub(r"^https?://t\.me/(s/)?", "", raw).strip("/")


def load_channels(cfg):
    set_categories(cfg)
    """config.json: {"channels": [{"channel": "...", "since": "..."}, ...]}
    (the old single {"channel", "since"} form still works). The FIRST channel
    keeps the original ids/file names (tg<post>, <post>_<i>.jpg); every other
    channel is prefixed with its name so post numbers never collide."""
    items = cfg.get("channels")
    if not items:
        items = [{"channel": cfg.get("channel"), "since": cfg.get("since")}]
    out = []
    for it in items:
        if isinstance(it, str):
            it = {"channel": it}
        name = channel_name(it.get("channel"))
        if name and name not in [c["name"] for c in out]:
            out.append({"name": name, "since": parse_dt(it.get("since") or "1970-01-01T00:00:00+00:00"),
                        "mode": it.get("mode") or "posts", "category": it.get("category") or DEFAULT_CATEGORY})
    for i, c in enumerate(out):
        c["prefix"] = "" if i == 0 else c["name"] + "_"
    return out


def read_channel(channel, stop_at, full_import):
    """Read the channel newest page first until we pass stop_at."""
    scraped, before, pages, reached = {}, None, 0, False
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
    return sorted(scraped.values(), key=lambda p: p["id"]), pages, reached


PHOTO_KEY = 100  # photo-mode product key = post id * 100 + photo number
OCR_CACHE = os.path.join(CATALOG, "ocr.json")


def fmt_iqd(n):
    return f"{n:,}"


def photo_products(ch, window):
    """Channels in "photos" mode post a separate model on every photo, with
    its code and price printed on the picture. Their text messages are only
    the channel's own contact/booking notice, so they are ignored."""
    import photo_price
    try:
        cache = json.load(open(OCR_CACHE, encoding="utf-8"))
    except Exception:
        cache = {}
    if not photo_price.AVAILABLE:
        log("  ! tesseract is not installed: photo prices will not be read")
    products = {}
    for post in window:
        if not post["images"] or re.search(r"#(مخفي|hide)", post["text"]):
            continue
        paths = save_group_images(f"{ch['prefix']}{post['id']}", post["images"][:MAX_IMAGES])
        for path in paths:
            i = int(path.rsplit("_", 1)[1].split(".")[0])
            fn = os.path.basename(path)
            if fn not in cache or (photo_price.AVAILABLE and cache[fn].get("unread")):
                info = photo_price.read_photo(os.path.join(SITE_DIR, path))
                if not photo_price.AVAILABLE:
                    info["unread"] = True
                cache[fn] = info
            info = cache[fn]
            key = post["id"] * PHOTO_KEY + i
            desc = []
            if info.get("carton"):
                desc.append(f"سعر الكارتون ({info['pairs']} زوج): {fmt_iqd(info['carton'])} دينار")
            if info.get("sizes"):
                desc.append(f"القياسات {info['sizes']}")
            products[key] = {
                "postId": key, "id": f"tg{ch['prefix']}{key}", "channel": ch["name"],
                "name": info.get("code") or "موديل جديد", "description": " · ".join(desc),
                "price": info.get("pair") or 0, "wholesalePrice": info.get("carton") or 0,
                "category": ch["category"], "sizes": [info["sizes"]] if info.get("sizes") else [],
                "colors": [], "images": [path], "video": "", "createdAt": post["date"],
                "link": f"https://t.me/{ch['name']}/{post['id'] + i}"}
    with open(OCR_CACHE, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=0, sort_keys=True)
    return products


def sync_one(ch, existing, st):
    """Return this channel's products {postId: product}, or None if unreadable."""
    channel, since, prefix = ch["name"], ch["since"], ch["prefix"]
    if st.get("mode", "posts") != ch["mode"]:  # the way products are made changed: start over
        st.clear()
    st["mode"] = ch["mode"]
    full_import = not st.get("imported")
    stop_at = since if full_import else max(
        since, datetime.fromtimestamp(time.time() - NORMAL_LOOKBACK, timezone.utc))
    if full_import:
        existing = {}

    posts, pages, reached = read_channel(channel, stop_at, full_import)
    if not posts:
        log(f"[{channel}] could not read any post from t.me/s/{channel} — is the channel public?")
        return None
    log(f"[{channel}] read {len(posts)} posts ({pages} pages), ids {posts[0]['id']}..{posts[-1]['id']}")
    if os.environ.get("SYNC_DUMP"):
        for p in posts[-60:]:
            log(f"DUMP {channel} {p['id']} {p['date'][:16]} img={len(p['images'])} text={p['text'][:160]!r}")

    # the oldest half hour we read may be cut in the middle of a product:
    # keep what we already had for it and rebuild everything newer
    edge = ts(posts[0]) + 1800
    window = [p for p in posts if ts(p) > edge and (parse_dt(p["date"]) or since) >= since]
    lo = window[0]["id"] if window else posts[-1]["id"] + 1
    if ch["mode"] == "photos":
        products = {k: v for k, v in existing.items() if k // PHOTO_KEY < lo}
        products.update(photo_products(ch, window))
        if full_import and reached:
            st["imported"] = True
        return products
    products = {k: v for k, v in existing.items() if k < lo}

    for key, text_post, photos in group_posts(window):
        info = extract_product(text_post or {"text": ""})
        if info is None:
            continue
        urls = [u for ph in photos for u in ph["images"]][:MAX_IMAGES]
        images = save_group_images(f"{prefix}{key}", urls)
        date = (text_post or photos[-1])["date"]
        products[key] = {"postId": key, "id": f"tg{prefix}{key}", "channel": channel,
                         **info, "images": images, "video": "", "createdAt": date,
                         "link": f"https://t.me/{channel}/{(text_post or photos[0])['id']}"}
    if full_import and reached:
        st["imported"] = True
    return products


def main():
    cfg = json.load(open(CONFIG_PATH, encoding="utf-8"))
    channels = load_channels(cfg)
    if not channels:
        log(f"No channel configured in {os.path.relpath(CONFIG_PATH, ROOT)} — nothing to do.")
        return 0
    state_path = os.path.join(CATALOG, "state.json")
    try:
        state = json.load(open(state_path, encoding="utf-8"))
    except Exception:
        state = {}
    if "channels" not in state:  # old single-channel state file
        old = {state["channel"]: {"imported": bool(state.get("imported"))}} if state.get("channel") else {}
        state = {"channels": old}

    try:
        old_list = json.load(open(PRODUCTS_PATH, encoding="utf-8"))
    except Exception:
        old_list = []
    by_channel = {}
    for p in old_list:
        by_channel.setdefault(p.get("channel") or channels[0]["name"], {})[p["postId"]] = p

    all_products, ok = [], 0
    for ch in channels:
        st = state["channels"].setdefault(ch["name"], {})
        try:
            got = sync_one(ch, by_channel.get(ch["name"], {}), st)
        except Exception as e:
            log(f"[{ch['name']}] ! failed: {e}")
            got = None
        if got is None:  # keep what we had, so one bad channel never empties the site
            got = by_channel.get(ch["name"], {})
        else:
            ok += 1
        for p in got.values():
            p.setdefault("channel", ch["name"])
        all_products.extend(got.values())
    state["channels"] = {c["name"]: state["channels"][c["name"]] for c in channels}
    if not ok:
        return 1

    # remove image files no product uses any more
    used = {img for p in all_products for img in p["images"]}
    for fn in os.listdir(IMG_DIR):
        if fn != ".gitkeep" and f"catalog/img/{fn}" not in used:  # paths are relative to SITE_DIR
            os.remove(os.path.join(IMG_DIR, fn))
    if os.path.exists(OCR_CACHE):
        cache = json.load(open(OCR_CACHE, encoding="utf-8"))
        kept = {k: v for k, v in cache.items() if f"catalog/img/{k}" in used}
        if kept != cache:
            with open(OCR_CACHE, "w", encoding="utf-8") as f:
                json.dump(kept, f, ensure_ascii=False, indent=0, sort_keys=True)

    out = sorted(all_products, key=lambda p: (p.get("createdAt") or "", p["postId"]), reverse=True)
    new_json = json.dumps(out, ensure_ascii=False, indent=1) + "\n"
    old_json = open(PRODUCTS_PATH, encoding="utf-8").read() if os.path.exists(PRODUCTS_PATH) else ""
    if new_json != old_json:
        with open(PRODUCTS_PATH, "w", encoding="utf-8") as f:
            f.write(new_json)
        log(f"products.json updated: {len(out)} products")
    else:
        log("No changes.")
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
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
    git("add", "-A", os.path.relpath(CATALOG, ROOT))
    if git("diff", "--cached", "--quiet").returncode == 0:
        return
    git("commit", "-q", "-m", "Sync new products from the Telegram channel" + (f" ({SITE})" if SITE else ""))
    for _ in range(5):
        if git("pull", "--rebase", "-q", "origin", "main").returncode == 0 and \
           git("push", "-q", "origin", "HEAD:main").returncode == 0:
            log("  pushed to the site")
            return
        git("rebase", "--abort")
        time.sleep(5)
    log("  ! push failed, will retry next round")


def first_page_signature(channels):
    sig = []
    for ch in channels:
        try:
            posts, _ = parse_page(fetch(f"https://t.me/s/{ch}"))
        except Exception as e:
            posts = [{"id": 0, "text": f"error {e}", "images": []}]
        sig.append([(p["id"], p["text"], p["images"]) for p in posts])
    raw = json.dumps(sig, ensure_ascii=False)
    return hashlib.sha1(raw.encode()).hexdigest()


def watch(minutes, every=60, full_every=15 * 60):
    cfg = json.load(open(CONFIG_PATH, encoding="utf-8"))
    channels = [c["name"] for c in load_channels(cfg)]
    if not channels:
        return main()
    end = time.time() + minutes * 60
    last_sig, last_full = None, 0.0
    while time.time() < end:
        try:
            sig = first_page_signature(channels)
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
