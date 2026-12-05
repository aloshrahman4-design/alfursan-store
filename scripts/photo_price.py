"""Read the model code and price printed ON a product photo (OCR).

Some channels post photos only: every photo is a different model, and its
code ("YRY-20026", "Hasi-104") and price are drawn on the picture, e.g.

  * a coloured strip:   "135 الف | 12 زوج | 41-45 | جملة"
  * three labels:       "سعر الكارتون 82,000 · سعر الزوج 3,000 · Size 18-23"

Needs the `tesseract` program (installed by the workflow). Any reading that
does not add up is thrown away, so a wrong price never reaches the site:
the product then shows "السعر عند الطلب" and the photo still shows the price.
"""

import re
import shutil
import subprocess
import tempfile
import os

from PIL import Image, ImageChops, ImageOps

AVAILABLE = shutil.which("tesseract") is not None


def _ocr(img, psm="6", whitelist=None):
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
        path = f.name
    try:
        img.save(path)
        cmd = ["tesseract", path, "-", "-l", "eng", "--psm", psm]
        if whitelist:
            cmd += ["-c", f"tessedit_char_whitelist={whitelist}"]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        return r.stdout
    except Exception:
        return ""
    finally:
        os.remove(path)


def _white_text_mask(rgb):
    """Black where the pixel is light and grey (white lettering), else white."""
    h, s, v = rgb.convert("HSV").split()
    low_sat = s.point(lambda x: 255 if x < 80 else 0)
    bright = v.point(lambda x: 255 if x > 165 else 0)
    return ImageOps.invert(ImageChops.multiply(low_sat, bright))


def _coloured_box(rgb):
    """Bounding box of the saturated (coloured) area, or None."""
    h, s, v = rgb.convert("HSV").split()
    mask = ImageChops.multiply(s.point(lambda x: 255 if x > 110 else 0),
                               v.point(lambda x: 255 if x > 110 else 0))
    box = mask.getbbox()
    if not box:
        return None
    hist = mask.histogram()
    return box if hist[255] > 0.01 * rgb.width * rgb.height else None


QTYS = {6, 8, 10, 12, 15, 16, 18, 20, 24, 30, 36}


def _sizes(text):
    m = re.search(r"(\d{2})-(\d{2})", text)
    if m:
        a, b = sorted((int(m.group(1)), int(m.group(2))))
        if 15 <= a < b <= 50 and b - a <= 10:
            return f"{a}-{b}"
    return ""


def _strip_format(text):
    """'|41-45|9512|135' (sizes | <junk>pairs | <junk>price الف)."""
    parts = [x for x in text.replace(" ", "").split("|") if x]
    for i, seg in enumerate(parts[:-2]):
        size = _sizes(seg)
        if not size or not re.fullmatch(r"\d{2}-\d{2}", seg):
            continue
        q_seg, p_seg = parts[i + 1], parts[i + 2]
        if not (q_seg.isdigit() and p_seg.isdigit() and len(q_seg) >= 2 and len(p_seg) >= 2):
            return None
        q = int(q_seg[-2:])
        price = int(p_seg[-3:]) if len(p_seg) >= 3 and int(p_seg[-3:]) >= 100 else int(p_seg[-2:])
        if q not in QTYS or not 50 <= price <= 999:
            return None
        total = price * 1000
        return {"carton": total, "pairs": q, "pair": int(round(total / q / 250.0) * 250), "sizes": size}
    return None


def _labels_format(text):
    """'154,0006,00036-41' → carton 154,000, pair 6,000, sizes 36-41."""
    vals = re.findall(r"\d{1,3},\d{3}", text)
    if len(vals) != 2:
        return None
    carton, pair = (int(v.replace(",", "")) for v in vals)
    if carton < pair:
        carton, pair = pair, carton
    def ok(c, p):
        return p >= 500 and c % 1000 == 0 and p % 250 == 0 and 15 <= c / p <= 32
    if not ok(carton, pair):
        pair = int(str(pair)[1:] or 0)          # a stray digit stuck in front
        if not ok(carton, pair):
            return None
    return {"carton": carton, "pairs": 24, "pair": pair,
            "sizes": _sizes(text.split(vals[1], 1)[-1]) or _sizes(text)}


def _code(rgb):
    w, h = rgb.size
    top = rgb.crop((0, 0, w, int(h * 0.2)))
    top = top.resize((top.width * 2, top.height * 2), Image.LANCZOS)
    for img in (top.convert("L"), ImageOps.invert(top.convert("L"))):
        for m in re.finditer(r"\b([A-Za-z]{1,5})\s?[-_]\s?(\d{2,6})\b", _ocr(img, "11")):
            return f"{m.group(1).upper()}-{m.group(2)}"
    return ""


def read_photo(path):
    """Return {"code", "carton", "pairs", "pair", "sizes"} (price fields may be missing)."""
    out = {"code": ""}
    if not AVAILABLE:
        return out
    try:
        rgb = Image.open(path).convert("RGB")
    except Exception:
        return out
    w, h = rgb.size
    out["code"] = _code(rgb)

    def views():
        bottom = rgb.crop((0, int(h * 0.82), w, h))
        box = _coloured_box(bottom)
        if box:
            pill = bottom.crop(box)
            yield _white_text_mask(pill.resize((pill.width * 4, pill.height * 4), Image.LANCZOS))
        for start in (0.86, 0.80, 0.74):
            band = rgb.crop((0, int(h * start), w, h))
            yield _white_text_mask(band.resize((band.width * 3, band.height * 3), Image.LANCZOS))

    for img in views():
        for psm in ("7", "6", "11"):
            text = " ".join(_ocr(img, psm, "0123456789,|-").split())
            found = _strip_format(text) or _labels_format(text)
            if found:
                out.update(found)
                return out
    return out


if __name__ == "__main__":
    import sys
    for p in sys.argv[1:]:
        print(os.path.basename(p), read_photo(p))
