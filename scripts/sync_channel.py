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
  * A post edited in the channel is re-read (text/price update on the site).
  * A post deleted from the channel disappears from the site.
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

MAX_PAGES = 15          # 20 posts per page -> up to ~300 posts per run
MAX_IMAGES_PER_POST = 10
UA = "Mozilla/5.0 (compatible; store-catalog-sync/1.0)"

AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")

CATEGORIES = [
    ("فستان", ["فستان", "فساتين", "دريس"]),
    ("طقم", ["طقم", "اطقم", "أطقم", "سيت"]),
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

def to_number(raw, has_thousand_word):
    raw = raw.translate(AR_DIGITS).replace("٫", ".").replace("،", "").replace(",", "")
    try:
        n = float(raw)
    except ValueError:
        return 0
    if has_thousand_word or n < 1000:
        n *= 1000
    n = int(round(n))
    return n if 1000 <= n <= 5_000_000 else 0


NUM = r"(\d+(?:[.,٫]\d+)?)"
THOUSAND = r"\s*(الف|ألف|آلاف|الاف|k|K)?"


def find_price(text, labels):
    t = text.translate(AR_DIGITS)
    for label in labels:
        m = re.search(label + r"[^\d\n]{0,15}" + NUM + THOUSAND, t)
        if m:
            n = to_number(m.group(1), bool(m.group(2)))
            if n:
                return n
    return 0


def extract_product(post):
    text = post["text"]
    if re.search(r"#(مخفي|hide)", text):
        return None
    lines = [l for l in text.split("\n") if l.strip()]
    name = lines[0] if lines else "موديل جديد"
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
            price = to_number(m.group(1), True)

    sizes = []
    if re.search(r"فر[يى]\s*سايز|free\s*size", text, re.I):
        sizes.append("فري سايز")
    for s in re.findall(r"\b(XS|S|M|L|XL|XXL|XXXL|[2-5]XL)\b", text.upper()):
        if s not in sizes:
            sizes.append(s)

    low = text
    category = "منوعات"
    for cat, words in CATEGORIES:
        if any(w in low for w in words):
            category = cat
            break

    return {"name": name, "description": description, "price": price,
            "wholesalePrice": wholesale, "category": category, "sizes": sizes,
            "colors": []}


def ext_of(url):
    m = re.search(r"\.(jpe?g|png|webp)(?:\?|$)", url, re.I)
    return (m.group(1).lower() if m else "jpg").replace("jpeg", "jpg")


def save_images(post_id, urls):
    paths = []
    for i, u in enumerate(urls):
        rel = f"catalog/img/{post_id}_{i}.{ext_of(u)}"
        full = os.path.join(ROOT, rel)
        if not os.path.exists(full):
            try:
                data = fetch(u, binary=True)
            except Exception as e:
                log(f"  ! image {post_id}_{i} failed: {e}")
                continue
            with open(full, "wb") as f:
                f.write(data)
        paths.append(rel)
    return paths


# ─────────────────────────────────── main ───────────────────────────────────

def parse_dt(s):
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        return None


def main():
    cfg = json.load(open(CONFIG_PATH, encoding="utf-8"))
    channel = (cfg.get("channel") or "").strip().lstrip("@")
    channel = re.sub(r"^https?://t\.me/(s/)?", "", channel).strip("/")
    if not channel:
        log("No channel configured in catalog/config.json — nothing to do.")
        return 0
    since = parse_dt(cfg.get("since") or "1970-01-01T00:00:00+00:00")

    try:
        existing = {p["postId"]: p for p in json.load(open(PRODUCTS_PATH, encoding="utf-8"))}
    except Exception:
        existing = {}

    # 1. read the channel, newest page first, until we pass "since"
    scraped, before, pages = {}, None, 0
    while pages < MAX_PAGES:
        url = f"https://t.me/s/{channel}" + (f"?before={before}" if before else "")
        page_html = fetch(url)
        if os.environ.get("SYNC_DUMP") and pages == 0:
            for k in (7791, 7795, 7799):
                e = fetch(f"https://t.me/{channel}/{k}?embed=1&mode=tme")
                j = e.find("tgme_widget_message_bubble")
                body = re.sub(r"<svg.*?</svg>", "", e[j:j+5000], flags=re.S)
                log("EMBED", k, re.sub(r"\s+", " ", body)[:1500])
        page_posts, prev = parse_page(page_html)
        pages += 1
        if not page_posts:
            break
        for p in page_posts:
            scraped[p["id"]] = p
        oldest = min(page_posts, key=lambda p: p["id"])
        od = parse_dt(oldest["date"])
        if prev is None or (od and od < since):
            break
        before = prev
    if os.environ.get("SYNC_DUMP"):
        for pid in sorted(scraped)[-60:]:
            p = scraped[pid]
            log(f"DUMP {pid} {p['date'][:16]} img={len(p['images'])} text={p['text'][:160]!r}")
    if not scraped:
        log(f"Could not read any post from t.me/s/{channel} — is the channel public?")
        return 1
    lo, hi = min(scraped), max(scraped)
    log(f"Read {len(scraped)} posts ({pages} pages), ids {lo}..{hi}")

    # 2. build products
    products = dict(existing)
    for pid, post in scraped.items():
        d = parse_dt(post["date"])
        if not post["images"] or (d and d < since):
            continue
        info = extract_product(post)
        if info is None:
            products.pop(pid, None)
            continue
        old = existing.get(pid)
        if old and old.get("sourceImages") == post["images"]:
            images = old["images"]
        else:
            images = save_images(pid, post["images"])
        if not images:
            continue
        products[pid] = {"postId": pid, "id": f"tg{pid}", **info, "images": images,
                         "sourceImages": post["images"], "video": "",
                         "createdAt": post["date"],
                         "link": f"https://t.me/{channel}/{pid}"}

    # 3. drop posts deleted from the channel (only inside the range we just read)
    for pid in list(products):
        if lo <= pid <= hi and pid not in scraped:
            products.pop(pid)
            log(f"  - post {pid} was deleted from the channel")

    # 4. remove image files no product uses any more
    used = {img for p in products.values() for img in p["images"]}
    for fn in os.listdir(IMG_DIR):
        rel = f"catalog/img/{fn}"
        if fn != ".gitkeep" and rel not in used:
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
    return 0


if __name__ == "__main__":
    sys.exit(main())
