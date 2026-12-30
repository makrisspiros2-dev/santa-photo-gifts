"""Photo handling: import, face-aware cropping, print pieces and print sheets."""
import hashlib
import io
import json
import math

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

from . import config, template

try:  # iPhone HEIC support (optional: Safari normally sends JPEG)
    import pillow_heif
    pillow_heif.register_heif_opener()
except Exception:  # pragma: no cover
    pillow_heif = None

try:
    import cv2
    import numpy as np
    _CASCADE = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    if _CASCADE.empty():
        _CASCADE = None
except Exception:  # pragma: no cover
    cv2 = None
    _CASCADE = None
try:
    import numpy as np
except Exception:  # pragma: no cover
    np = None

Image.MAX_IMAGE_PIXELS = 120_000_000
MM_PER_INCH = 25.4


def mm2px(mm, dpi):
    return int(round(mm * dpi / MM_PER_INCH))


# ---------------------------------------------------------------- import

# ------------------------------------------------------------- enhance
# Indoor photos in Santa's house: dim, warm (orange) light, flat. Make them bright and vivid,
# without turning Santa's red suit cyan or the faces grey.
ENHANCE_LEVELS = {
    #          white balance, clip %, target brightness, local contrast, colour, sharpen %
    "off":    None,
    "soft":   dict(wb=0.35, clip=0.3, target=0.46, clahe=1.2, color=1.10, sharp=40, max_gain=1.6, gamma_min=0.72),
    "normal": dict(wb=0.50, clip=0.5, target=0.50, clahe=1.6, color=1.22, sharp=60, max_gain=2.0, gamma_min=0.60),
    "strong": dict(wb=0.60, clip=0.9, target=0.53, clahe=2.1, color=1.35, sharp=80, max_gain=2.4, gamma_min=0.50),
}
ENHANCE_LABELS = {"off": "Χωρίς βελτίωση", "soft": "Ήπια", "normal": "Κανονική (προτείνεται)", "strong": "Έντονη"}


def enhance(img: Image.Image, level="normal") -> Image.Image:
    """Brighter, more contrast and livelier colours. Same size; returns a new RGB image."""
    k = ENHANCE_LEVELS.get(level)
    if not k:
        return img
    img = img.convert("RGB")
    # statistics on a small copy (fast, also for 12 MP iPhone photos)
    small = img.copy()
    small.thumbnail((400, 400))
    if np is None:  # no numpy: Pillow only
        out = ImageOps.autocontrast(img, cutoff=k["clip"], preserve_tone=True)
        out = ImageEnhance.Brightness(out).enhance(1.08)
        return ImageEnhance.Color(out).enhance(k["color"])
    a = np.asarray(small, dtype=np.float32) / 255.0
    lum = a @ np.array([0.299, 0.587, 0.114], dtype=np.float32)

    # 1. white balance (partial grey world on the mid-tones; gains limited so the scene stays warm)
    mid = (lum > 0.12) & (lum < 0.92)
    means = a[mid].mean(axis=0) if mid.sum() > 500 else a.reshape(-1, 3).mean(axis=0)
    gains = means.mean() / np.maximum(means, 1e-3)
    gains = np.clip(1 + (gains - 1) * k["wb"], 0.82, 1.22)
    gains = gains / gains.max()           # no channel is pushed past white; the levels step brightens

    # 2. levels: black and white points from the brightness histogram (same for R, G, B: colours keep their hue)
    lw = np.clip((a * gains) @ np.array([0.299, 0.587, 0.114], dtype=np.float32), 0, 1)
    lo = float(np.percentile(lw, k["clip"]))
    hi = float(np.percentile(lw, 100 - k["clip"] / 2))
    lo = min(lo, 0.06)                       # never crush more than a little shadow
    hi = max(hi, lo + 1 / k["max_gain"])     # a very dark photo: limited stretch, the rest by gamma

    # 3. brightness: gamma that brings the median to the target (only brightens, never darkens much)
    med = float(np.median(np.clip((lw - lo) / (hi - lo), 0, 1)))
    gamma = math.log(k["target"]) / math.log(min(max(med, 0.05), 0.95))
    gamma = min(max(gamma, k["gamma_min"]), 1.0)

    # white balance as a per-channel table, then brightness × the same factor for R, G and B
    # (keeps the colour ratios: dark orange areas do not lose all their blue)
    wb = []
    for c in range(3):
        wb.extend(np.clip(np.round(np.arange(256) * gains[c]), 0, 255).astype(np.uint8).tolist())
    out = img.point(wb)
    x = np.arange(256, dtype=np.float32) / 255.0
    y = np.clip((x - lo) / (hi - lo), 0, 1) ** gamma
    ratio = np.where(x > 1 / 255, y / np.maximum(x, 1 / 255), 0).astype(np.float32)
    ratio = np.minimum(ratio, k["max_gain"] * 2)
    L = np.asarray(out.convert("L"))
    rgb = np.asarray(out)
    res = np.empty_like(rgb)
    for r0 in range(0, rgb.shape[0], 512):     # in strips: little memory even for 12 MP
        f = ratio[L[r0:r0 + 512]][..., None]
        res[r0:r0 + 512] = np.clip(rgb[r0:r0 + 512] * f + 0.5, 0, 255).astype(np.uint8)
    out = Image.fromarray(res)

    # 4. local contrast on brightness only (CLAHE in Lab), mixed back softly
    if cv2 is not None and k["clahe"]:
        arr = np.asarray(out)
        lab = cv2.cvtColor(arr, cv2.COLOR_RGB2LAB)
        tiles = max(4, min(12, round(max(arr.shape[:2]) / 400)))
        cl = cv2.createCLAHE(clipLimit=k["clahe"], tileGridSize=(tiles, tiles))
        L = lab[:, :, 0]
        lab[:, :, 0] = cv2.addWeighted(cl.apply(L), 0.5, L, 0.5, 0)
        out = Image.fromarray(cv2.cvtColor(lab, cv2.COLOR_LAB2RGB))

    # 5. colour: "vibrance" – pale colours gain more than colours that are already strong (skin, the red suit)
    if cv2 is not None:
        hsv = cv2.cvtColor(np.asarray(out), cv2.COLOR_RGB2HSV)
        sat = hsv[:, :, 1].astype(np.float32) / 255.0
        amt = (k["color"] - 1) * 1.8
        hsv[:, :, 1] = np.clip(255 * sat * (1 + amt * (1 - sat)), 0, 255).astype(np.uint8)
        out = Image.fromarray(cv2.cvtColor(hsv, cv2.COLOR_HSV2RGB))
    else:
        out = ImageEnhance.Color(out).enhance(k["color"])
    # 6. sharpness (the print is larger than the phone screen)
    out = out.filter(ImageFilter.UnsharpMask(radius=max(1.5, max(out.size) / 2000), percent=k["sharp"], threshold=3))
    return out


def import_photo(raw: bytes, work_path, thumb_path, display_path, enhance_level="off", original_path=None):
    """Decode an uploaded image, fix orientation, enhance, store full-res work copy + thumbnails.

    original_path: small copy of the photo as taken (before/after preview in the settings)."""
    img = Image.open(io.BytesIO(raw))
    img = ImageOps.exif_transpose(img)
    if img.mode != "RGB":
        img = img.convert("RGB")
    icc = img.info.get("icc_profile")
    if original_path is not None:
        o = img.copy()
        o.thumbnail((1600, 1600), Image.LANCZOS)
        o.save(original_path, "JPEG", quality=88, **({"icc_profile": icc} if icc else {}))
    try:
        img = enhance(img, enhance_level)
    except Exception as e:  # pragma: no cover - never lose a photo because of the enhancement
        print("enhance error", e)
    kw = {"quality": 95, "subsampling": 0}
    if icc:
        kw["icc_profile"] = icc
    img.save(work_path, "JPEG", **kw)
    disp = img.copy()
    disp.thumbnail((1600, 1600), Image.LANCZOS)
    disp.save(display_path, "JPEG", quality=88)
    th = img.copy()
    th.thumbnail((480, 480), Image.LANCZOS)
    th.save(thumb_path, "JPEG", quality=82)
    return img.size


def detect_faces(path):
    """Face boxes as normalised (x, y, w, h). Empty list if OpenCV is unavailable."""
    if _CASCADE is None:
        return []
    img = Image.open(path).convert("L")
    scale = 1000 / max(img.size)
    if scale < 1:
        img = img.resize((int(img.width * scale), int(img.height * scale)))
    arr = np.asarray(img)
    min_side = max(24, int(min(arr.shape) * 0.05))
    found = _CASCADE.detectMultiScale(arr, scaleFactor=1.1, minNeighbors=6, minSize=(min_side, min_side))
    h, w = arr.shape
    return [(float(x) / w, float(y) / h, float(fw) / w, float(fh) / h) for (x, y, fw, fh) in found]


# ---------------------------------------------------------------- cropping

def product_aspect(p):
    if p.get("template"):
        return template.window_aspect(p)
    if p.get("photo_box_mm"):
        _, _, w, h = p["photo_box_mm"]
        return w / h
    cw, ch = p["canvas_mm"]
    b = p.get("bleed_mm", 0)
    return (cw + 2 * b) / (ch + 2 * b)


def auto_crop(img_w, img_h, aspect, faces):
    """Largest crop of the product's aspect, centred on the faces (or slightly above centre)."""
    if faces:
        # ignore tiny detections (decorations in the background are sometimes taken for faces)
        biggest = max(f[2] for f in faces)
        faces = [f for f in faces if f[2] >= biggest * 0.35]
        x0 = min(f[0] for f in faces)
        y0 = min(f[1] for f in faces)
        x1 = max(f[0] + f[2] for f in faces)
        y1 = max(f[1] + f[3] for f in faces)
        cx = (x0 + x1) / 2
        # faces sit in the upper part of a good portrait: aim a bit below the faces
        cy = (y0 + y1) / 2 + (y1 - y0) * 0.35
    else:
        cx, cy = 0.5, 0.45
    return {"cx": cx, "cy": cy, "zoom": 1.0}


ZOOM_MIN, ZOOM_MAX = 0.2, 4.0


def crop_box(img_w, img_h, aspect, crop):
    """Pixel box (l, t, r, b) for crop {cx, cy, zoom}.
    zoom >= 1: the box is inside the image. zoom < 1: the photo is smaller than the frame; along a side
    where the box is bigger than the photo, the box may go past the photo but the whole photo stays in it."""
    zoom = max(ZOOM_MIN, min(ZOOM_MAX, float(crop.get("zoom", 1.0))))
    if img_w / img_h > aspect:
        bh = img_h / zoom
        bw = bh * aspect
    else:
        bw = img_w / zoom
        bh = bw / aspect
    cx = float(crop.get("cx", 0.5)) * img_w
    cy = float(crop.get("cy", 0.5)) * img_h
    left = min(max(cx - bw / 2, 0), img_w - bw) if bw <= img_w else min(max(cx - bw / 2, img_w - bw), 0)
    top = min(max(cy - bh / 2, 0), img_h - bh) if bh <= img_h else min(max(cy - bh / 2, img_h - bh), 0)
    return (left, top, left + bw, top + bh)


def cropped(img, aspect, crop, out_w):
    l, t, r, b = crop_box(img.width, img.height, aspect, crop)
    out_h = max(1, int(round(out_w / aspect)))
    if l >= 0 and t >= 0 and r <= img.width + 1e-6 and b <= img.height + 1e-6:
        return img.resize((out_w, out_h), Image.LANCZOS, box=(l, t, min(r, img.width), min(b, img.height)))
    # photo smaller than the frame: white around it
    k = out_w / (r - l)
    out = Image.new("RGB", (out_w, out_h), "white")
    sw, sh = max(1, int(round(img.width * k))), max(1, int(round(img.height * k)))
    out.paste(img.convert("RGB").resize((sw, sh), Image.LANCZOS), (int(round(-l * k)), int(round(-t * k))))
    return out


# ---------------------------------------------------------------- print pieces

SHAPES = ("rect", "rounded", "circle", "heart")


def _heart_points(w, h, n=240):
    pts = []
    for i in range(n):
        t = 2 * math.pi * i / n
        x = 16 * math.sin(t) ** 3
        y = 13 * math.cos(t) - 5 * math.cos(2 * t) - 2 * math.cos(3 * t) - math.cos(4 * t)
        pts.append((x, y))
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    return [((x - x0) / (x1 - x0) * (w - 1), (y1 - y) / (y1 - y0) * (h - 1)) for x, y in pts]


def shape_mask(size, shape, radius_px):
    w, h = size
    m = Image.new("L", size, 0)
    d = ImageDraw.Draw(m)
    if shape == "circle":
        d.ellipse((0, 0, w - 1, h - 1), fill=255)
    elif shape == "heart":
        d.polygon(_heart_points(w, h), fill=255)
    elif shape == "rounded" and radius_px > 0:
        d.rounded_rectangle((0, 0, w - 1, h - 1), radius=min(radius_px, min(w, h) // 2), fill=255)
    else:
        d.rectangle((0, 0, w, h), fill=255)
    return m


def render_print_piece(photo: Image.Image, p: dict, crop: dict, dpi: int):
    """Exact-size printable image for one product (bleed included, mirrored if required)."""
    cw, ch = p["canvas_mm"]
    b = p.get("bleed_mm", 0) or 0
    W, H = mm2px(cw + 2 * b, dpi), mm2px(ch + 2 * b, dpi)
    aspect = product_aspect(p)
    piece = Image.new("RGB", (W, H), "white")
    if p.get("photo_box_mm"):
        x, y, w, h = p["photo_box_mm"]
        pw, ph = mm2px(w, dpi), mm2px(h, dpi)
        if p.get("template"):
            img = template.render(lambda a, c: cropped(photo, aspect, crop, a).resize((a, c), Image.LANCZOS), p, pw, ph, 0, dpi)
        else:
            img = cropped(photo, aspect, crop, pw).resize((pw, ph), Image.LANCZOS)
        piece.paste(img, (mm2px(x + b, dpi), mm2px(y + b, dpi)))
    else:
        if p.get("template"):
            img = template.render(lambda a, c: cropped(photo, aspect, crop, a).resize((a, c), Image.LANCZOS),
                                  p, W, H, mm2px(b, dpi), dpi)
        else:
            img = cropped(photo, aspect, crop, W).resize((W, H), Image.LANCZOS)
        # shape grows by the bleed so the cut line keeps colour all round
        radius = mm2px((p.get("corner_mm", 0) or 0) + b, dpi)
        mask = shape_mask((W, H), p.get("shape", "rect"), radius)
        piece.paste(img, (0, 0), mask)
    if p.get("mirror"):
        piece = ImageOps.mirror(piece)
    return piece


# ---------------------------------------------------------------- sheets

def _font(size):
    for f in ("/System/Library/Fonts/Supplemental/Arial.ttf", "/Library/Fonts/Arial.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(f, size)
        except Exception:
            pass
    try:
        return ImageFont.load_default(size)
    except TypeError:  # very old Pillow
        return ImageFont.load_default()


def pack_sheets(pieces, sheet_mm, margin_mm, gap_mm, dpi):
    """Shelf packing. pieces = [(label, Image)]. Returns list of [(label, Image, x, y)] per sheet."""
    SW, SH = mm2px(sheet_mm[0], dpi), mm2px(sheet_mm[1], dpi)
    M, G = mm2px(margin_mm, dpi), mm2px(gap_mm, dpi)
    usable_w, usable_h = SW - 2 * M, SH - 2 * M
    order = sorted(pieces, key=lambda it: max(it[1].size), reverse=True)
    sheets, warnings = [], []

    def new_sheet():
        sheets.append({"items": [], "shelf_y": M, "shelf_h": 0, "x": M})
        return sheets[-1]

    for label, img in order:
        # prefer the orientation that is wider (fills shelves better) but must fit
        cands = [img, img.rotate(90, expand=True)]
        cands = [c for c in cands if c.width <= usable_w and c.height <= usable_h]
        if not cands:
            warnings.append(f"{label}: larger than the sheet {sheet_mm[0]}x{sheet_mm[1]}mm")
            continue
        placed = False
        for sh in sheets:
            for c in cands:
                # current shelf
                if sh["x"] + c.width <= M + usable_w and sh["shelf_y"] + c.height <= M + usable_h and \
                        (sh["shelf_h"] == 0 or c.height <= sh["shelf_h"] or sh["x"] == M):
                    sh["items"].append((label, c, sh["x"], sh["shelf_y"]))
                    sh["x"] += c.width + G
                    sh["shelf_h"] = max(sh["shelf_h"], c.height)
                    placed = True
                    break
                # next shelf
                ny = sh["shelf_y"] + sh["shelf_h"] + G
                if sh["shelf_h"] and ny + c.height <= M + usable_h and c.width <= usable_w:
                    sh["shelf_y"], sh["shelf_h"], sh["x"] = ny, c.height, M
                    sh["items"].append((label, c, sh["x"], sh["shelf_y"]))
                    sh["x"] += c.width + G
                    placed = True
                    break
            if placed:
                break
        if not placed:
            sh = new_sheet()
            c = cands[0] if cands[0].width >= cands[-1].width else cands[-1]
            if c.height > usable_h:
                c = cands[0]
            sh["items"].append((label, c, M, M))
            sh["x"] = M + c.width + G
            sh["shelf_h"] = c.height
    return [s["items"] for s in sheets], (SW, SH), warnings


def compose_sheets(items, size, dpi, cut_marks, gap_mm, footer):
    pages = []
    mark_len = mm2px(min(3, max(1, gap_mm / 2 - 0.5)), dpi)
    off = mm2px(0.5, dpi)
    lw = max(1, mm2px(0.15, dpi))
    for i, sheet in enumerate(items):
        page = Image.new("RGB", size, "white")
        d = ImageDraw.Draw(page)
        for label, img, x, y in sheet:
            page.paste(img, (x, y))
            if cut_marks:
                r, b = x + img.width, y + img.height
                for cx, cy, sx, sy in ((x, y, -1, -1), (r, y, 1, -1), (x, b, -1, 1), (r, b, 1, 1)):
                    d.line([(cx + sx * off, cy), (cx + sx * (off + mark_len), cy)], fill="black", width=lw)
                    d.line([(cx, cy + sy * off), (cx, cy + sy * (off + mark_len))], fill="black", width=lw)
        if not footer:   # borderless photo paper: no room for a note
            pages.append(page)
            continue
        text = f"{footer}  -  sheet {i + 1}/{len(items)}"
        d.text((mm2px(5, dpi), size[1] - mm2px(4.2, dpi)), text, fill=(120, 120, 120), font=_font(mm2px(2.2, dpi)))
        pages.append(page)
    return pages


def save_atomic(path, write):
    """Write to a temporary file next to path, then rename: nobody ever sees a half-written file,
    and two writers of the same file cannot mix their bytes."""
    import os
    import threading
    path = str(path)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        write(tmp)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def save_pdf(pages, path, dpi):
    save_atomic(path, lambda t: pages[0].save(t, "PDF", save_all=True, append_images=pages[1:], resolution=dpi))


def calibration_page(sheet_mm, dpi, label):
    """A page with 100 mm / 50 mm rulers to check that printing is at 100 % scale."""
    SW, SH = mm2px(sheet_mm[0], dpi), mm2px(sheet_mm[1], dpi)
    page = Image.new("RGB", (SW, SH), "white")
    d = ImageDraw.Draw(page)
    f = _font(mm2px(4, dpi))
    fs = _font(mm2px(3, dpi))
    x0, y0 = mm2px(20, dpi), mm2px(30, dpi)
    d.text((x0, mm2px(12, dpi)), f"Santa Photo Gifts - calibration - {label}", fill="black", font=f)
    d.rectangle((x0, y0, x0 + mm2px(100, dpi), y0 + mm2px(50, dpi)), outline="black", width=mm2px(0.3, dpi))
    for mm in range(0, 101):
        x = x0 + mm2px(mm, dpi)
        ln = 5 if mm % 10 == 0 else (3.5 if mm % 5 == 0 else 2)
        d.line([(x, y0), (x, y0 + mm2px(ln, dpi))], fill="black", width=max(1, mm2px(0.15, dpi)))
    d.text((x0, y0 + mm2px(52, dpi)), "Rectangle must measure exactly 100 x 50 mm. Arrow must point RIGHT after transfer (mirror test).", fill="black", font=fs)
    # colour patches
    colors = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (0, 255, 255), (255, 0, 255), (255, 255, 0), (0, 0, 0),
              (128, 128, 128), (229, 194, 167), (196, 140, 110), (140, 90, 60), (200, 30, 40)]
    py = y0 + mm2px(65, dpi)
    for i, c in enumerate(colors):
        px = x0 + mm2px(i * 14, dpi)
        d.rectangle((px, py, px + mm2px(12, dpi), py + mm2px(12, dpi)), fill=c)
    d.text((x0, py + mm2px(14, dpi)), "R G B C M Y K grey + skin tones + christmas red", fill="black", font=fs)
    # arrow for mirror test
    ay = py + mm2px(30, dpi)
    d.polygon([(x0, ay), (x0 + mm2px(40, dpi), ay), (x0 + mm2px(40, dpi), ay - mm2px(6, dpi)),
               (x0 + mm2px(55, dpi), ay + mm2px(5, dpi)), (x0 + mm2px(40, dpi), ay + mm2px(16, dpi)),
               (x0 + mm2px(40, dpi), ay + mm2px(10, dpi)), (x0, ay + mm2px(10, dpi))], fill=(200, 30, 40))
    d.text((x0 + mm2px(60, dpi), ay), "RIGHT ->", fill="black", font=f)
    return page


def crop_hash(p, crop):
    keys = ("canvas_mm", "photo_box_mm", "bleed_mm", "shape", "corner_mm", "preview", "mockup", "preview_scale",
            "template")
    blob = json.dumps({"c": [round(crop["cx"], 4), round(crop["cy"], 4), round(crop["zoom"], 3)],
                       "p": {k: p.get(k) for k in keys}, "v": 3,
                       "t": template.signature() if p.get("template") else None}, sort_keys=True)
    return hashlib.sha1(blob.encode()).hexdigest()[:12]


# ---------------------------------------------------------------- test pattern / test print

def test_pattern(w=1800, h=1350):
    """Festive test image: grid, centre cross and an arrow that must point RIGHT after transfer."""
    img = Image.new("RGB", (w, h))
    d = ImageDraw.Draw(img)
    for y in range(h):
        t = y / h
        d.line([(0, y), (w, y)], fill=(int(150 - 90 * t), int(20 + 25 * t), int(40 + 20 * t)))
    step = w // 24
    for x in range(0, w, step):
        d.line([(x, 0), (x, h)], fill=(220, 180, 90), width=2)
    for y in range(0, h, step):
        d.line([(0, y), (w, y)], fill=(220, 180, 90), width=2)
    d.line([(w // 2, 0), (w // 2, h)], fill="white", width=6)
    d.line([(0, h // 2), (w, h // 2)], fill="white", width=6)
    for r in (h // 6, h // 3):
        d.ellipse((w // 2 - r, h // 2 - r, w // 2 + r, h // 2 + r), outline="white", width=6)
    f = _font(h // 9)
    d.text((w // 2, h // 2 - h // 12), "SANTA TEST", fill="white", font=f, anchor="mm")
    ay = int(h * 0.68)
    d.polygon([(w * 0.35, ay), (w * 0.58, ay), (w * 0.58, ay - h * 0.05), (w * 0.68, ay + h * 0.04),
               (w * 0.58, ay + h * 0.13), (w * 0.58, ay + h * 0.08), (w * 0.35, ay + h * 0.08)], fill=(255, 215, 80))
    d.text((w * 0.70, ay + h * 0.04), "R", fill="white", font=f, anchor="lm")
    return img


def render_test_piece(p, dpi, photo=None, label=""):
    """Print piece of a product with a test image, a cut line and its size written on it."""
    q = dict(p, mirror=False)
    img = photo if photo is not None else test_pattern()
    crop = {"cx": 0.5, "cy": 0.5, "zoom": 1.0}
    piece = render_print_piece(img, q, crop, dpi)
    cw, ch = p["canvas_mm"]
    b = p.get("bleed_mm", 0) or 0
    W, H = mm2px(cw, dpi), mm2px(ch, dpi)
    radius = mm2px(p.get("corner_mm", 0) or 0, dpi)
    cut = shape_mask((W, H), p.get("shape", "rect"), radius)
    edge = cut.filter(ImageFilter.FIND_EDGES).filter(ImageFilter.MaxFilter(3))
    layer = Image.new("RGB", (W, H), (255, 255, 255))
    piece.paste(layer, (mm2px(b, dpi), mm2px(b, dpi)), edge)
    if label:
        d = ImageDraw.Draw(piece)
        fs = max(10, mm2px(min(3.2, ch / 9), dpi))
        d.text((piece.width // 2, piece.height - mm2px(b, dpi) - fs), label, fill="white",
               font=_font(fs), anchor="mm", stroke_width=max(1, fs // 10), stroke_fill="black")
    if p.get("mirror"):
        piece = ImageOps.mirror(piece)
    return piece


def fits_sheet(p, sheet_mm, margin_mm):
    cw, ch = p["canvas_mm"]
    b = p.get("bleed_mm", 0) or 0
    w, h = cw + 2 * b, ch + 2 * b
    uw, uh = sheet_mm[0] - 2 * margin_mm, sheet_mm[1] - 2 * margin_mm
    return (w <= uw and h <= uh) or (h <= uw and w <= uh), (uw, uh)
