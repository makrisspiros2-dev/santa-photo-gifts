"""Christmas frame template: festive border, holly, snow and the shop logo around the photo.

The photo sits in a "window" inside a band that follows the product shape. The band runs into the
bleed, so the cut can land anywhere in it. The logo sits on a small cream plate that stays inside the
cut line. Everything is drawn in code at the print resolution; nothing is downloaded.
"""
import math
import random
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

from . import config

TEMPLATES = ("", "xmas", "xmas_nologo", "torn", "torn_nologo")
TORN = ("torn", "torn_nologo")

STYLES = {
    "red":   {"label": "Κόκκινο", "band": ((150, 14, 32), (98, 6, 20)), "gold": (222, 184, 92), "text": (255, 236, 190)},
    "green": {"label": "Πράσινο", "band": ((22, 92, 52), (10, 56, 32)), "gold": (222, 184, 92), "text": (255, 236, 190)},
    "night": {"label": "Μπλε νύχτα", "band": ((28, 48, 104), (12, 22, 58)), "gold": (226, 196, 120), "text": (240, 244, 255)},
}

BUNDLED_LOGO = config.APP_DIR / "config" / "templates" / "logo.png"
LOGO_NAME = "logo.png"


def user_logo_path():
    return config.DATA_DIR / "templates" / LOGO_NAME


def logo_path():
    for p in (user_logo_path(), BUNDLED_LOGO):
        if p.is_file():
            return p
    return None


def settings():
    t = dict(config.load_settings().get("template") or {})
    if t.get("style") not in STYLES:
        t["style"] = "red"
    t.setdefault("text", "")
    return t


def signature():
    """Changes whenever the look of the template changes (used in preview cache keys)."""
    t = settings()
    lp = logo_path()
    return [t["style"], t["text"], str(lp) if lp else "", int(lp.stat().st_mtime) if lp else 0]


# ------------------------------------------------------------------ geometry

def region_mm(p):
    if p.get("photo_box_mm"):
        return p["photo_box_mm"][2], p["photo_box_mm"][3]
    return p["canvas_mm"]


def band_mm(p):
    w, h = region_mm(p)
    return max(2.0, min(14.0, 0.075 * min(w, h)))


def torn_layout(w, h, logo=True):
    """Torn-photo template inside a w x h region (any unit): the photo box (torn edges inside it)
    and the strip under it for the logo. Returns (photo, logo) boxes as (x0, y0, x1, y1)."""
    m = 0.04 * min(w, h)
    if not logo:                                   # photo only: the whole height, no logo strip
        return (m, m, w - m, h - m), None
    logo_h = 0.22 * h
    photo = (m, m, w - m, h - logo_h)
    logo = (m, h - logo_h + 0.025 * h, w - m, h - 0.02 * h)
    return photo, logo


def window_aspect(p):
    w, h = region_mm(p)
    if p.get("template") in TORN:
        ph, _ = torn_layout(w, h, p.get("template") == "torn")
        return max(1.0, ph[2] - ph[0]) / max(1.0, ph[3] - ph[1])
    t = band_mm(p)
    return max(1.0, w - 2 * t) / max(1.0, h - 2 * t)


def _font(size, bold=True):
    names = (["/System/Library/Fonts/Supplemental/Georgia Bold.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
              "/Library/Fonts/Arial Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"] if bold else []) + \
            ["/System/Library/Fonts/Supplemental/Arial.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]
    for f in names:
        try:
            return ImageFont.truetype(f, size)
        except Exception:
            pass
    try:
        return ImageFont.load_default(size)
    except TypeError:  # very old Pillow
        return ImageFont.load_default()


def _heart(box, n=240):
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    pts = []
    for i in range(n):
        t = 2 * math.pi * i / n
        x = 16 * math.sin(t) ** 3
        y = 13 * math.cos(t) - 5 * math.cos(2 * t) - 2 * math.cos(3 * t) - math.cos(4 * t)
        pts.append((x, -y))
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    mx, Mx, my, My = min(xs), max(xs), min(ys), max(ys)
    return [(x0 + (x - mx) / (Mx - mx) * w, y0 + (y - my) / (My - my) * h) for x, y in pts]


def _draw_shape(d, shape, box, radius, fill=None, outline=None, width=1):
    if shape == "circle":
        d.ellipse(box, fill=fill, outline=outline, width=width)
    elif shape == "heart":
        pts = _heart(box)
        if fill is not None:
            d.polygon(pts, fill=fill)
        if outline is not None:
            d.line(pts + [pts[0]], fill=outline, width=width, joint="curve")
    else:
        d.rounded_rectangle(box, radius=max(0, int(radius)), fill=fill, outline=outline, width=width)


# ------------------------------------------------------------------ decorations

def _snowflake(d, cx, cy, r, colour, width):
    for k in range(6):
        a = math.pi / 3 * k
        ex, ey = cx + r * math.cos(a), cy + r * math.sin(a)
        d.line([(cx, cy), (ex, ey)], fill=colour, width=width)
        for s in (0.55,):
            bx, by = cx + r * s * math.cos(a), cy + r * s * math.sin(a)
            for da in (-0.6, 0.6):
                d.line([(bx, by), (bx + r * 0.3 * math.cos(a + da), by + r * 0.3 * math.sin(a + da))], fill=colour, width=width)


def _leaf(size, angle):
    """One holly leaf (spiky edge) pointing right, rotated by angle degrees."""
    L, Wd = size, size * 0.42
    im = Image.new("RGBA", (int(L * 1.2), int(L * 1.2)), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    cx, cy = im.width / 2, im.height / 2
    top, bot = [], []
    n = 7
    for i in range(n + 1):
        t = i / n
        x = cx - L / 2 + t * L
        half = Wd / 2 * math.sin(math.pi * t) ** 0.8
        spike = 1.0 if i % 2 else 0.62
        top.append((x, cy - half * (spike if 0 < i < n else 1)))
        bot.append((x, cy + half * (spike if 0 < i < n else 1)))
    d.polygon(top + bot[::-1], fill=(24, 104, 52, 255))
    d.polygon(top[: n // 2 + 2] + [(cx, cy)], fill=(36, 130, 66, 255))
    d.line([(cx - L / 2, cy), (cx + L / 2, cy)], fill=(140, 200, 120, 255), width=max(1, int(size / 40)))
    return im.rotate(angle, resample=Image.BICUBIC, expand=True)


def _holly(size):
    """Two leaves and three berries; size = overall width in px."""
    im = Image.new("RGBA", (int(size * 1.4), int(size * 1.1)), (0, 0, 0, 0))
    cx, cy = im.width / 2, im.height / 2
    for ang, dx in ((25, -0.24), (155, 0.24)):
        lf = _leaf(size * 0.62, ang)
        im.alpha_composite(lf, (int(cx + dx * size - lf.width / 2), int(cy - lf.height / 2 + size * 0.06)))
    d = ImageDraw.Draw(im)
    r = size * 0.085
    for bx, by in ((0, -0.02), (-0.12, 0.09), (0.12, 0.09)):
        x, y = cx + bx * size, cy + by * size
        d.ellipse((x - r, y - r, x + r, y + r), fill=(200, 16, 30, 255), outline=(110, 0, 10, 255), width=max(1, int(r / 6)))
        d.ellipse((x - r * 0.45, y - r * 0.6, x - r * 0.05, y - r * 0.2), fill=(255, 190, 190, 230))
    sh = Image.new("RGBA", im.size, (0, 0, 0, 0))
    sh.putalpha(im.getchannel("A").point(lambda a: int(a * 0.35)).filter(ImageFilter.GaussianBlur(max(1, size / 40))))
    out = Image.new("RGBA", im.size, (0, 0, 0, 0))
    out.alpha_composite(sh, (int(size / 60), int(size / 40)))
    out.alpha_composite(im)
    return out


_logo_cache = {}


def _logo():
    lp = logo_path()
    if not lp:
        return None
    key = (str(lp), lp.stat().st_mtime)
    if key not in _logo_cache:
        _logo_cache.clear()
        im = Image.open(lp).convert("RGBA")
        bbox = im.getchannel("A").point(lambda a: 255 if a > 8 else 0).getbbox()
        _logo_cache[key] = im.crop(bbox) if bbox else im
    return _logo_cache[key]


def _plate(h, max_w, style):
    """Cream plate with the logo (or a placeholder name) at height h px."""
    logo = _logo()
    pad = max(2, int(h * 0.14))
    inner_h = h - 2 * pad
    if logo is not None:
        lw = int(inner_h * logo.width / logo.height)
        if lw > max_w - 2 * pad:
            lw = max_w - 2 * pad
            inner_h = max(1, int(lw * logo.height / logo.width))
        content = logo.resize((max(1, lw), max(1, inner_h)), Image.LANCZOS)
    else:
        f = _font(max(6, int(inner_h * 0.62)))
        txt = "Magic Fix"
        bb = f.getbbox(txt)
        content = Image.new("RGBA", (bb[2] - bb[0] + 2, inner_h), (0, 0, 0, 0))
        ImageDraw.Draw(content).text((content.width / 2, inner_h / 2), txt, font=f, anchor="mm",
                                     fill=style["band"][1] + (255,))
        if content.width > max_w - 2 * pad:
            k = (max_w - 2 * pad) / content.width
            content = content.resize((max(1, int(content.width * k)), max(1, int(inner_h * k))), Image.LANCZOS)
    pw = content.width + 2 * pad + int(h * 0.2)
    ph = content.height + 2 * pad
    plate = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
    d = ImageDraw.Draw(plate)
    bw = max(1, int(ph * 0.06))
    d.rounded_rectangle((0, 0, pw - 1, ph - 1), radius=ph // 3, fill=style["gold"] + (255,))
    d.rounded_rectangle((bw, bw, pw - 1 - bw, ph - 1 - bw), radius=max(1, ph // 3 - bw), fill=(255, 250, 238, 255))
    plate.alpha_composite(content, ((pw - content.width) // 2, (ph - content.height) // 2))
    return plate


def _composite(dst, src, x, y):
    """alpha_composite that accepts positions partly outside the image."""
    cx, cy = max(0, -x), max(0, -y)
    if cx or cy:
        src = src.crop((cx, cy, src.width, src.height))
    dst.alpha_composite(src, (max(0, x), max(0, y)))


# ------------------------------------------------------------------ torn page

def _torn_edge(a, b, amp, step, rnd, inward_only, nx, ny):
    """Points from a to b (excluding b) pushed along the normal (nx, ny) like a torn paper edge.
    The normal points outwards; inward_only keeps every point on or inside the straight line."""
    (x0, y0), (x1, y1) = a, b
    length = math.hypot(x1 - x0, y1 - y0)
    n = max(4, int(length / max(1.0, step)))
    walk, vel, pts = 0.0, 0.0, []
    for i in range(n):
        t = i / n
        vel = vel * 0.7 + rnd.uniform(-0.22, 0.22)                         # slow wander of the tear
        walk = max(-1.0, min(1.0, walk * 0.97 + vel))
        tooth = rnd.uniform(-1, 1) * (0.9 if rnd.random() < 0.18 else 0.25)  # small fibres
        d = 0.75 * walk + 0.25 * tooth
        d = (-abs(d) if inward_only else d) * amp
        pts.append((x0 + (x1 - x0) * t + nx * d, y0 + (y1 - y0) * t + ny * d))
    return pts


def _torn_poly(box, amp, step, seed, inward_only=False, side_k=0.45):
    """Closed torn outline around box. Top and bottom are torn hard, the sides a little (side_k)."""
    x0, y0, x1, y1 = box
    rnd = random.Random(seed)
    return (_torn_edge((x0, y0), (x1, y0), amp, step, rnd, inward_only, 0, -1)
            + _torn_edge((x1, y0), (x1, y1), amp * side_k, step, rnd, inward_only, 1, 0)
            + _torn_edge((x1, y1), (x0, y1), amp, step, rnd, inward_only, 0, 1)
            + _torn_edge((x0, y1), (x0, y0), amp * side_k, step, rnd, inward_only, -1, 0))


def _mask(size, poly, ss=2):
    """Anti-aliased polygon mask (drawn ss times larger, then reduced)."""
    big = Image.new("L", (size[0] * ss, size[1] * ss), 0)
    ImageDraw.Draw(big).polygon([(x * ss, y * ss) for x, y in poly], fill=255)
    return big.resize(size, Image.LANCZOS)


def _logo_image(max_w, max_h, style):
    """The shop logo (badge as is, other logos on the cream plate) fitted inside max_w x max_h."""
    logo = _logo()
    if logo is not None and is_badge(logo):
        im = logo
    else:
        im = _plate(max(8, int(max_h * 0.8)), max_w, style)
    k = min(max_w / im.width, max_h / im.height)
    return im.resize((max(1, int(im.width * k)), max(1, int(im.height * k))), Image.LANCZOS)


def _shadow(alpha, blur, strength):
    pad = blur * 3
    a = Image.new("L", (alpha.width + 2 * pad, alpha.height + 2 * pad), 0)
    a.paste(alpha.point(lambda v: int(v * strength)), (pad, pad))
    sh = Image.new("RGBA", a.size, (0, 0, 0, 0))
    sh.putalpha(a.filter(ImageFilter.GaussianBlur(blur)))
    return sh, pad


def render_torn(photo_fn, p, W, H, b, dpi):
    """White background, the photo with torn top and bottom edges (a pale torn strip of the photo
    showing at each tear, like a page ripped out of a magazine) and the shop logo under it."""
    style = STYLES[settings()["style"]]
    rw, rh = W - 2 * b, H - 2 * b
    box, logo_box = [tuple(int(round(v + b)) for v in bx) if bx else None
                     for bx in torn_layout(rw, rh, p.get("template") == "torn")]
    out = Image.new("RGBA", (W, H), (255, 255, 255, 255))
    u = min(rw, rh)
    amp = 0.03 * u
    step = max(2.0, 0.006 * u)
    x0, y0, x1, y1 = box
    pw, ph = x1 - x0, y1 - y0
    img = photo_fn(pw, ph).convert("RGB")
    photo = Image.new("RGB", (W, H), "white")
    photo.paste(img, (x0, y0))
    # pale layer: the torn paper under the print (washed-out photo), inside the outer tear
    pale = Image.blend(img.convert("L").convert("RGB"), Image.new("RGB", img.size, (246, 246, 244)), 0.84)
    pale_l = Image.new("RGB", (W, H), "white")
    pale_l.paste(pale, (x0, y0))
    outer = _mask((W, H), _torn_poly(box, amp, step, 11, inward_only=True, side_k=0.08))
    depth = 0.055 * u                                    # how deep the pale strip reaches into the photo
    inner = _mask((W, H), _torn_poly((x0, y0 + depth, x1, y1 - depth), amp * 0.9, step * 0.8, 23,
                                     inward_only=False, side_k=0.0))
    inner = ImageChops.multiply(inner, outer)
    out.paste(pale_l, (0, 0), outer)
    # thin soft shade along the inner tear so the print looks lifted off the paper
    edge = inner.filter(ImageFilter.GaussianBlur(max(1, u * 0.004))).point(lambda v: int(v * 0.25))
    out.paste((90, 90, 90, 255), (0, int(max(1, u * 0.002))), ImageChops.multiply(edge, outer))
    out.paste(photo, (0, 0), inner)

    if logo_box is None:
        return out.convert("RGB")
    # logo under the photo
    lw, lh = logo_box[2] - logo_box[0], logo_box[3] - logo_box[1]
    lg = _logo_image(int(lw * 0.7), lh, style)
    x, y = int((logo_box[0] + logo_box[2]) / 2 - lg.width / 2), int((logo_box[1] + logo_box[3]) / 2 - lg.height / 2)
    out.alpha_composite(lg, (x, y))
    return out.convert("RGB")


# ------------------------------------------------------------------ render

def render(photo_fn, p, W, H, b, dpi):
    """Region image W x H px (bleed b px on every side, 0 for a photo box).
    photo_fn(w, h) must return the photo already cropped to w x h."""
    if p.get("template") in TORN:
        return render_torn(photo_fn, p, W, H, b, dpi)
    t_cfg = settings()
    style = STYLES[t_cfg["style"]]
    full = not p.get("photo_box_mm")
    shape = p.get("shape", "rect") if full else "rect"
    px = dpi / 25.4
    t = max(2, int(round(band_mm(p) * px)))
    cut = (b, b, W - b, H - b)                       # cut line
    win = (b + t, b + t, W - b - t, H - b - t)       # photo window
    ww, wh = win[2] - win[0], win[3] - win[1]
    rad_cut = ((p.get("corner_mm") or 0) * px) if shape == "rounded" else 0
    rad_win = max(rad_cut - t, t * 0.55) if shape in ("rect", "rounded") else 0

    # band: vertical gradient + scattered snow
    out = Image.new("RGB", (W, H))
    d = ImageDraw.Draw(out)
    c0, c1 = style["band"]
    for y in range(H):
        k = y / max(1, H - 1)
        d.line([(0, y), (W, y)], fill=tuple(int(c0[i] + (c1[i] - c0[i]) * k) for i in range(3)))
    snow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    sd = ImageDraw.Draw(snow)
    rnd = random.Random(7)
    n = int((W * H) / (t * t) * 0.9) + 12
    for _ in range(min(n, 900)):
        x, y = rnd.uniform(0, W), rnd.uniform(0, H)
        r = rnd.uniform(0.12, 0.3) * t
        a = rnd.randint(70, 170)
        if rnd.random() < 0.35:
            _snowflake(sd, x, y, r, (255, 255, 255, a), max(1, int(r / 7)))
        else:
            rr = r * 0.22
            sd.ellipse((x - rr, y - rr, x + rr, y + rr), fill=(255, 255, 255, a))
    out.paste(snow, (0, 0), snow)

    # photo in the window
    win_mask = Image.new("L", (W, H), 0)
    _draw_shape(ImageDraw.Draw(win_mask), shape, win, rad_win, fill=255)
    ph = photo_fn(ww, wh).convert("RGB")
    layer = Image.new("RGB", (W, H))
    layer.paste(ph, (win[0], win[1]))
    out.paste(layer, (0, 0), win_mask)

    # gold lines: around the photo and just inside the cut line
    d = ImageDraw.Draw(out)
    lw = max(1, int(t * 0.11))
    _draw_shape(d, shape, (win[0] - lw, win[1] - lw, win[2] + lw, win[3] + lw), rad_win + lw, outline=style["gold"], width=lw)
    inset = max(lw, int(t * 0.22))
    _draw_shape(d, shape, (cut[0] + inset, cut[1] + inset, cut[2] - inset, cut[3] - inset),
                max(0, rad_cut - inset) if shape == "rounded" else rad_win + t - inset,
                outline=style["gold"], width=max(1, lw // 2))

    out = out.convert("RGBA")
    rw, rh = cut[2] - cut[0], cut[3] - cut[1]

    # optional greeting in the top band (only where it can be read)
    text = (t_cfg.get("text") or "").strip()
    if text and min(rw, rh) >= 70 * px and shape in ("rect", "rounded"):
        f = _font(max(8, int(t * 0.56)))
        ImageDraw.Draw(out).text((W / 2, b + t / 2), text, font=f, anchor="mm", fill=style["text"])

    # holly
    hs = max(8, int(min(t * 2.7, min(rw, rh) * 0.26)))
    holly = _holly(hs)
    if shape == "heart":
        anchors = [(win[0] + ww * 0.24, win[1] + wh * 0.10)]
    elif shape == "circle":
        cx, cy = (win[0] + win[2]) / 2, (win[1] + win[3]) / 2
        anchors = [(cx + ww / 2 * math.cos(a), cy + wh / 2 * math.sin(a)) for a in (math.radians(225), math.radians(315))]
    else:
        anchors = [(win[0] + t * 0.3, win[1] + t * 0.3), (win[2] - t * 0.3, win[1] + t * 0.3)]
    for i, (ax, ay) in enumerate(anchors):
        h_im = holly if i == 0 or shape == "heart" else holly.transpose(Image.FLIP_LEFT_RIGHT)
        out.alpha_composite(h_im, (int(ax - h_im.width / 2), int(ay - h_im.height / 2)))

    # logo plate
    if p.get("template") == "xmas":
        plate_h = max(8, int(max(t * 1.7, min(rw, rh) * 0.16)))
        if shape == "heart":
            cy_, max_w = cut[1] + rh * 0.70, int(rw * 0.46)
        elif shape == "circle":
            cy_, max_w = cut[3] - t * 0.45 - plate_h / 2, int(rw * 0.5)
        else:
            cy_, max_w = cut[3] - t * 0.45 - plate_h / 2, int(rw * 0.62)
        logo = _logo()
        if logo is not None and is_badge(logo):
            # a logo with its own shape (e.g. the Magic Fix badge) goes on as is, a little larger
            lh = int(plate_h * 1.45)
            lw = int(lh * logo.width / logo.height)
            if lw > max_w:
                lw, lh = max_w, max(1, int(max_w * logo.height / logo.width))
            plate = logo.resize((max(1, lw), max(1, lh)), Image.LANCZOS)
            cy_ = min(cy_, cut[3] - t * 0.35 - lh / 2) if shape != "heart" else cy_
        else:
            plate = _plate(plate_h, max_w, style)
        if plate.width > max_w:
            plate = plate.resize((max_w, max(1, int(plate.height * max_w / plate.width))), Image.LANCZOS)
        blur = max(1, plate.height // 14)
        pad = blur * 3
        a = Image.new("L", (plate.width + 2 * pad, plate.height + 2 * pad), 0)
        a.paste(plate.getchannel("A").point(lambda v: int(v * 0.4)), (pad, pad))
        sh = Image.new("RGBA", a.size, (0, 0, 0, 0))
        sh.putalpha(a.filter(ImageFilter.GaussianBlur(blur)))
        x, y = int(W / 2 - plate.width / 2), int(cy_ - plate.height / 2)
        _composite(out, sh, x - pad + max(1, plate.height // 20), y - pad + max(1, plate.height // 12))
        out.alpha_composite(plate, (x, y))
    return out.convert("RGB")


# ------------------------------------------------------------------ logo clean-up

def clean_logo(im):
    """RGBA logo with a plain light background removed (white touching the border becomes transparent),
    soft edges kept, empty margins trimmed."""
    import numpy as np
    im = im.convert("RGBA")
    a = np.asarray(im).astype(np.int16)
    h, w = a.shape[:2]
    border = np.concatenate([a[0, :, :3], a[-1, :, :3], a[:, 0, :3], a[:, -1, :3]])
    opaque_border = np.concatenate([a[0, :, 3], a[-1, :, 3], a[:, 0, 3], a[:, -1, 3]]) > 250
    bg = np.median(border, axis=0)
    if opaque_border.mean() > 0.9 and bg.min() > 225 and np.abs(border - bg).max(axis=1).mean() < 12:
        dist = np.abs(a[:, :, :3] - bg).max(axis=2)
        near = dist < 40
        # keep only background connected to the border (white inside the logo stays)
        from PIL import ImageDraw as _D
        m = Image.fromarray((near * 255).astype("uint8"))
        seed = Image.new("L", (w + 2, h + 2), 255)
        seed.paste(m, (1, 1))
        _D.floodfill(seed, (0, 0), 128)
        conn = np.asarray(seed)[1:-1, 1:-1] == 128
        # soft edge: alpha from colour distance for the anti-aliased rim next to the background
        soft = np.clip((dist - 8) / 32.0, 0, 1)
        grow = np.asarray(Image.fromarray((conn * 255).astype("uint8")).filter(ImageFilter.MaxFilter(5))) > 0
        alpha = np.where(conn, 0, np.where(grow, soft * 255, 255))
        alpha = np.minimum(alpha, a[:, :, 3])
        out = np.dstack([a[:, :, :3], alpha]).astype("uint8")
        im = Image.fromarray(out)
    bbox = im.getchannel("A").point(lambda v: 255 if v > 8 else 0).getbbox()
    return im.crop(bbox) if bbox else im


def is_badge(logo):
    """True when the logo has its own shape (transparent corners): it is placed as is, without the cream plate."""
    w, h = logo.size
    A = logo.getchannel("A")
    corners = [A.getpixel((x, y)) for x, y in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1))]
    return sum(c < 40 for c in corners) >= 3
