"""Product preview renderers (720x720 transparent PNG).

Every product has a built-in drawn mockup. A real photographed mockup can
replace it: put a PNG in the data folder `mockups/` and add to the product
in products.json:
    "mockup": {"base": "mug.png", "box": [x, y, w, h], "overlay": "mug_glass.png"}
`box` is where the photo goes on the base image; `overlay` (optional) is
drawn on top (reflections, frame edges...).
"""
import math
import random

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

from . import config
from .imaging import cropped, product_aspect, render_print_piece, shape_mask

S = 720


def _canvas():
    return Image.new("RGBA", (S, S), (0, 0, 0, 0))


def _shadow(out, box, radius=20, blur=18, opacity=110, offset=(0, 14), ellipse=False):
    m = Image.new("L", (S, S), 0)
    d = ImageDraw.Draw(m)
    x0, y0, x1, y1 = box
    b = (x0 + offset[0], y0 + offset[1], x1 + offset[0], y1 + offset[1])
    if ellipse:
        d.ellipse(b, fill=opacity)
    else:
        d.rounded_rectangle(b, radius=radius, fill=opacity)
    m = m.filter(ImageFilter.GaussianBlur(blur))
    sh = Image.new("RGBA", (S, S), (20, 10, 10, 0))
    sh.putalpha(m)
    out.alpha_composite(sh)


def _shadow_of(out, alpha, pos, blur=14, opacity=0.45):
    """Soft shadow that follows the real outline of the product (circle, heart, ...)."""
    m = Image.new("L", (S, S), 0)
    m.paste(alpha.point(lambda a: int(a * opacity)), pos)
    sh = Image.new("RGBA", (S, S), (20, 10, 10, 0))
    sh.putalpha(m.filter(ImageFilter.GaussianBlur(blur)))
    out.alpha_composite(sh)


def _gloss(size, mask, strength=70, angle_pos=0.30):
    """Diagonal soft highlight limited to mask."""
    w, h = size
    yy, xx = np.mgrid[0:h, 0:w]
    t = (xx / w * 0.6 + yy / h * 0.4)
    band = np.exp(-((t - angle_pos) ** 2) / 0.006) * strength + np.clip(0.25 - t, 0, 1) * strength * 0.8
    a = Image.fromarray(np.clip(band, 0, 255).astype("uint8"))
    a = ImageChops.multiply(a, mask)
    g = Image.new("RGBA", size, (255, 255, 255, 0))
    g.putalpha(a)
    return g


def _aspect(p):
    """Visible face of the product = canvas without bleed."""
    cw, ch = p["canvas_mm"]
    return cw / ch


def _radius(p, w, extra=0):
    if p.get("shape") == "rounded":
        return int(round((p.get("corner_mm") or 0) / p["canvas_mm"][0] * w)) + extra
    return 2 + extra   # a straight cut still has a hint of softness on screen


def _mask(p, size, extra=0):
    shape = p.get("shape", "rect")
    return shape_mask(size, shape if shape in ("circle", "heart") else "rounded", _radius(p, size[0] - 2 * extra, extra))


def _card(photo, p, crop, w, h):
    """The product face exactly as it will be printed (photo area, white margins, shape) at w x h px."""
    cw, ch = p["canvas_mm"]
    dpi = w / (cw / 25.4)
    piece = render_print_piece(photo, dict(p, mirror=False), crop, dpi)
    b = int(round((p.get("bleed_mm", 0) or 0) * dpi / 25.4))
    face = piece.crop((b, b, piece.width - b, piece.height - b)).resize((w, h), Image.LANCZOS).convert("RGBA")
    mask = _mask(p, (w, h))
    face.putalpha(mask)
    return face, mask


def _fit(aspect, max_w, max_h):
    if max_w / max_h > aspect:
        return int(max_h * aspect), max_h
    return max_w, int(max_w / aspect)


# ------------------------------------------------------------------ products

def mug(photo, p, crop):
    out = _canvas()
    cw, ch = p["canvas_mm"]
    dpi = 1100 / (cw / 25.4)
    wrap = render_print_piece(photo, dict(p, mirror=False), crop, dpi)
    wrap_arr = np.asarray(wrap)
    x0, x1, y0, y1, e = 165, 505, 175, 585, 56
    bw, bh = x1 - x0, y1 - y0
    cxm = (x0 + x1) / 2
    _shadow(out, (x0 - 10, y1 - 10, x1 + 70, y1 + 40), blur=16, opacity=120, offset=(0, 0), ellipse=True)

    # handle (behind body)
    hd = ImageDraw.Draw(out)
    hb = (x1 - 70, y0 + 70, x1 + 105, y0 + 320)
    hd.ellipse(hb, outline=(196, 196, 200, 255), width=44)
    hd.ellipse((hb[0] + 6, hb[1] + 6, hb[2] - 6, hb[3] - 6), outline=(236, 236, 240, 255), width=22)
    hd.ellipse((hb[0] + 14, hb[1] + 14, hb[2] - 18, hb[3] - 18), outline=(250, 250, 252, 255), width=6)

    # cylinder texture
    R = cw / (2 * math.pi)
    box = p.get("photo_box_mm") or [0, 0, cw, ch]
    centre_mm = box[0] + box[2] / 2
    xs = np.arange(bw)
    u = (xs + 0.5 - bw / 2) / (bw / 2)
    theta = np.arcsin(np.clip(u, -1, 1))
    s_mm = (centre_mm + theta * R) % cw
    src_cols = np.clip((s_mm / cw * wrap_arr.shape[1]).astype(int), 0, wrap_arr.shape[1] - 1)
    print_h = int(bh * 0.9)
    rows = np.clip((np.arange(print_h) / print_h * wrap_arr.shape[0]).astype(int), 0, wrap_arr.shape[0] - 1)
    tex = wrap_arr[rows][:, src_cols].astype(np.float32)
    body = np.full((bh + e, bw, 3), 250.0, dtype=np.float32)
    yoff = (e / 2 * np.sqrt(np.clip(1 - u ** 2, 0, 1))).astype(int)
    top_margin = int(bh * 0.05)
    for i in range(bw):
        y = top_margin + yoff[i]
        body[y:y + print_h, i] = tex[:, i]
    shade = 0.60 + 0.40 * np.clip(np.cos(theta + 0.35), 0, 1) ** 0.7
    spec = np.exp(-((u + 0.42) ** 2) / 0.006) * 70
    body = body * shade[None, :, None] + spec[None, :, None]
    body_img = Image.fromarray(np.clip(body, 0, 255).astype("uint8")).convert("RGBA")
    m = Image.new("L", (bw, bh + e), 0)
    md = ImageDraw.Draw(m)
    md.rectangle((0, e // 2, bw, bh), fill=255)
    md.ellipse((0, bh - e // 2, bw - 1, bh + e // 2), fill=255)
    md.ellipse((0, 0, bw - 1, e), fill=255)
    body_img.putalpha(m)
    out.alpha_composite(body_img, (x0, y0 - e // 2))
    # rim + inside
    d = ImageDraw.Draw(out)
    d.ellipse((x0, y0 - e // 2, x1, y0 + e // 2), fill=(236, 236, 240, 255))
    d.ellipse((x0 + 10, y0 - e // 2 + 7, x1 - 10, y0 + e // 2 - 5), fill=(190, 190, 196, 255))
    d.ellipse((x0 + 14, y0 - e // 2 + 14, x1 - 14, y0 + e // 2 - 2), fill=(214, 214, 220, 255))
    return out


def keychain(photo, p, crop):
    out = _canvas()
    w, h = _fit(_aspect(p), 400, 430)
    x, y = (S - w) // 2, 250
    base = Image.new("RGBA", (w + 14, h + 14), (246, 244, 240, 255))
    base.putalpha(_mask(p, (w + 14, h + 14), 7))
    _shadow_of(out, base.getchannel("A"), (x - 7, y + 7), blur=16, opacity=0.45)
    card, mask = _card(photo, p, crop, w, h)
    base.alpha_composite(card, (7, 7))
    base.alpha_composite(_gloss((w + 14, h + 14), base.getchannel("A"), 60))
    # hole: first solid point from the top on the centre line
    col = np.asarray(base.getchannel("A"))[:, (w + 14) // 2]
    solid = np.nonzero(col > 200)[0]
    top = int(solid[0]) if len(solid) else 0
    hole_c, hole_r = ((w + 14) // 2, top + 24), 13
    a = base.getchannel("A")
    ImageDraw.Draw(a).ellipse((hole_c[0] - hole_r, hole_c[1] - hole_r, hole_c[0] + hole_r, hole_c[1] + hole_r), fill=0)
    base.putalpha(a)
    ImageDraw.Draw(base).ellipse((hole_c[0] - hole_r - 2, hole_c[1] - hole_r - 2, hole_c[0] + hole_r + 2,
                                  hole_c[1] + hole_r + 2), outline=(170, 160, 150, 255), width=2)
    out.alpha_composite(base, (x - 7, y - 7))
    # split ring + chain
    d = ImageDraw.Draw(out)
    rc = (S // 2, y - 7 + hole_c[1] - 40)
    for rr, col, wd in ((44, (120, 120, 128, 255), 11), (44, (205, 205, 212, 255), 6), (42, (245, 245, 250, 255), 2)):
        d.ellipse((rc[0] - rr, rc[1] - rr, rc[0] + rr, rc[1] + rr), outline=col, width=wd)
    cy = rc[1] - 44
    for i in range(4):
        ly = cy - 20 - i * 26
        d.ellipse((S // 2 - 8, ly - 14, S // 2 + 8, ly + 14), outline=(150, 150, 158, 255), width=5)
    d.ellipse((S // 2 - 34, cy - 160, S // 2 + 34, cy - 92), outline=(140, 140, 148, 255), width=9)
    return out


def _find_coeffs(dst, src):
    A = []
    for (x, y), (X, Y) in zip(dst, src):
        A.append([x, y, 1, 0, 0, 0, -X * x, -X * y])
        A.append([0, 0, 0, x, y, 1, -Y * x, -Y * y])
    A = np.array(A, dtype=float)
    B = np.array(src, dtype=float).reshape(8)
    return np.linalg.solve(A, B).tolist()


def mousepad(photo, p, crop):
    out = _canvas()
    w, h = _fit(_aspect(p), 620, 520)
    card, _ = _card(photo, p, crop, w, h)
    card.alpha_composite(_gloss((w, h), card.getchannel("A"), 35, 0.25))
    quad = [(105, 190), (615, 190), (675, 585), (45, 585)]
    coeffs = _find_coeffs(quad, [(0, 0), (w, 0), (w, h), (0, h)])
    _shadow(out, (45, 200, 675, 600), radius=30, blur=20, opacity=120, offset=(0, 18))
    base = card.transform((S, S), Image.PERSPECTIVE, coeffs, Image.BICUBIC)
    thick = Image.new("RGBA", (S, S), (40, 40, 44, 0))
    thick.putalpha(base.getchannel("A"))
    out.alpha_composite(thick, (0, 9))
    out.alpha_composite(base)
    return out


def magnet(photo, p, crop):
    k = float(p.get("preview_scale", 1.0))
    w, h = _fit(_aspect(p), int(520 * k), int(440 * k))
    card = Image.new("RGBA", (w + 16, h + 16), (252, 252, 250, 255))
    card.putalpha(_mask(p, (w + 16, h + 16), 8))
    ph, _ = _card(photo, p, crop, w, h)
    card.alpha_composite(ph, (8, 8))
    card.alpha_composite(_gloss(card.size, card.getchannel("A"), 55))
    card = card.rotate(-5, expand=True, resample=Image.BICUBIC)
    out = _canvas()
    x, y = (S - card.width) // 2, (S - card.height) // 2 + 20
    sh = Image.new("RGBA", (S, S), (20, 10, 10, 0))
    m = Image.new("L", (S, S), 0)
    m.paste(card.getchannel("A").point(lambda a: a * 0.45), (x + 6, y + 14))
    sh.putalpha(m.filter(ImageFilter.GaussianBlur(14)))
    out.alpha_composite(sh)
    out.alpha_composite(card, (x, y))
    return out


def ornament(photo, p, crop):
    out = _canvas()
    D = 450
    x, y = (S - D) // 2, 205
    _shadow(out, (x + 20, y + D - 20, x + D - 20, y + D + 30), blur=18, opacity=100, offset=(0, 0), ellipse=True)
    disc = Image.new("RGBA", (D + 20, D + 20), (0, 0, 0, 0))
    ImageDraw.Draw(disc).ellipse((0, 0, D + 19, D + 19), fill=(212, 175, 55, 255))
    ImageDraw.Draw(disc).ellipse((4, 4, D + 15, D + 15), fill=(245, 215, 110, 255))
    ph = cropped(photo, 1.0, crop, D).convert("RGBA")
    ph.putalpha(shape_mask((D, D), "circle", 0))
    disc.alpha_composite(ph, (10, 10))
    # spherical highlight
    yy, xx = np.mgrid[0:D + 20, 0:D + 20]
    c = (D + 20) / 2
    dist = np.sqrt((xx - c * 0.68) ** 2 + (yy - c * 0.55) ** 2) / c
    hl = np.clip(1 - dist * 1.6, 0, 1) ** 2 * 120
    edge = np.clip((np.sqrt((xx - c) ** 2 + (yy - c) ** 2) / c - 0.82) * 4, 0, 1) * 60
    g = Image.new("RGBA", disc.size, (255, 255, 255, 0))
    g.putalpha(ImageChops.multiply(Image.fromarray(hl.astype("uint8")), disc.getchannel("A")))
    disc.alpha_composite(g)
    dk = Image.new("RGBA", disc.size, (60, 20, 0, 0))
    dk.putalpha(ImageChops.multiply(Image.fromarray(edge.astype("uint8")), disc.getchannel("A")))
    disc.alpha_composite(dk)
    d = ImageDraw.Draw(out)
    # ribbon
    d.polygon([(S // 2 - 6, 30), (S // 2 + 6, 30), (S // 2 + 4, y - 30), (S // 2 - 4, y - 30)], fill=(190, 20, 35, 255))
    d.ellipse((S // 2 - 22, y - 62, S // 2 + 22, y - 22), outline=(212, 175, 55, 255), width=8)
    out.alpha_composite(disc, (x - 10, y - 10))
    # cap
    d.rounded_rectangle((S // 2 - 38, y - 34, S // 2 + 38, y + 8), radius=8, fill=(201, 160, 48, 255))
    for i, col in enumerate(((236, 200, 90, 255), (180, 140, 35, 255))):
        d.line([(S // 2 - 34, y - 24 + i * 22), (S // 2 + 34, y - 24 + i * 22)], fill=col, width=4)
    # bow
    d.polygon([(S // 2, 36), (S // 2 - 60, 6), (S // 2 - 66, 66)], fill=(205, 25, 40, 255))
    d.polygon([(S // 2, 36), (S // 2 + 60, 6), (S // 2 + 66, 66)], fill=(205, 25, 40, 255))
    d.ellipse((S // 2 - 14, 22, S // 2 + 14, 50), fill=(170, 15, 30, 255))
    return out


def snowframe(photo, p, crop):
    out = _canvas()
    w, h = _fit(product_aspect(p), 470, 380)
    fw = 46
    X, Y = (S - w) // 2 - fw, (S - h) // 2 - fw + 10
    W, H = w + 2 * fw, h + 2 * fw
    _shadow(out, (X, Y, X + W, Y + H), radius=16, blur=18, opacity=130)
    frame = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(frame)
    d.rounded_rectangle((0, 0, W - 1, H - 1), radius=16, fill=(150, 24, 32, 255))
    d.rounded_rectangle((6, 6, W - 7, H - 7), radius=12, fill=(178, 32, 42, 255))
    d.rounded_rectangle((fw - 12, fw - 12, W - fw + 11, H - fw + 11), radius=6, fill=(212, 175, 55, 255))
    d.rectangle((fw - 4, fw - 4, W - fw + 3, H - fw + 3), fill=(120, 18, 26, 255))
    ph = cropped(photo, product_aspect(p), crop, w).resize((w, h), Image.LANCZOS).convert("RGBA")
    # snow globe effect: flakes + snow drift at the bottom
    rnd = random.Random(7)
    sn = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    sd = ImageDraw.Draw(sn)
    for _ in range(160):
        r = rnd.choice((1.5, 2, 2.5, 3, 4, 5))
        cx, cy = rnd.uniform(0, w), rnd.uniform(0, h)
        sd.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(255, 255, 255, rnd.randint(150, 240)))
    for _ in range(25):
        cx, cy = rnd.uniform(0, w), rnd.uniform(0, h)
        sd.text((cx, cy), "*", fill=(255, 255, 255, 200))
    pts = [(0, h)] + [(xx, h - 22 - 10 * math.sin(xx / 37) - 6 * math.sin(xx / 13)) for xx in range(0, w + 1, 6)] + [(w, h)]
    sd.polygon(pts, fill=(255, 255, 255, 235))
    ph.alpha_composite(sn.filter(ImageFilter.GaussianBlur(0.6)))
    ph.alpha_composite(_gloss((w, h), Image.new("L", (w, h), 255), 50, 0.2))
    frame.alpha_composite(ph, (fw, fw))
    frame.alpha_composite(_gloss((W, H), frame.getchannel("A"), 25, 0.15))
    out.alpha_composite(frame, (X, Y))
    return out


def metal(photo, p, crop):
    out = _canvas()
    w, h = _fit(_aspect(p), 600, 470)
    x, y = (S - w) // 2, (S - h) // 2
    _shadow(out, (x, y, x + w, y + h), radius=10, blur=22, opacity=140, offset=(14, 22))
    card, mask = _card(photo, p, crop, w, h)
    arr = np.asarray(card).astype(np.float32)
    arr[..., :3] = np.clip(arr[..., :3] * 1.06 + 4, 0, 255)  # punchy metal look
    card = Image.fromarray(arr.astype("uint8"))
    yy, xx = np.mgrid[0:h, 0:w]
    sheen = (np.sin((xx / w * 1.2 - yy / h * 0.8) * 9) * 0.5 + 0.5) ** 6 * 45
    sh = Image.new("RGBA", (w, h), (255, 255, 255, 0))
    sh.putalpha(ImageChops.multiply(Image.fromarray(sheen.astype("uint8")), mask))
    card.alpha_composite(sh)
    card.alpha_composite(_gloss((w, h), mask, 45, 0.22))
    out.alpha_composite(card, (x, y))
    return out


def photoprint(photo, p, crop):
    """A glossy 10x15 photo print lying on the table."""
    out = _canvas()
    w, h = _fit(_aspect(p), 640, 520)
    x, y = (S - w) // 2, (S - h) // 2
    _shadow(out, (x, y, x + w, y + h), radius=4, blur=16, opacity=120, offset=(10, 16))
    card, mask = _card(photo, dict(p, shape="rect"), crop, w, h)
    card.alpha_composite(_gloss((w, h), mask, 40, 0.25))
    out.alpha_composite(card, (x, y))
    return out


def custom(photo, p, crop):
    spec = p["mockup"]
    base = Image.open(config.MOCKUPS_DIR / spec["base"]).convert("RGBA")
    x, y, w, h = spec["box"]
    ph = cropped(photo, product_aspect(p), crop, int(w)).resize((int(w), int(h)), Image.LANCZOS).convert("RGBA")
    base.alpha_composite(ph, (int(x), int(y)))
    if spec.get("overlay"):
        base.alpha_composite(Image.open(config.MOCKUPS_DIR / spec["overlay"]).convert("RGBA"))
    base.thumbnail((S, S), Image.LANCZOS)
    out = _canvas()
    out.alpha_composite(base, ((S - base.width) // 2, (S - base.height) // 2))
    return out


RENDERERS = {"mug": mug, "keychain": keychain, "mousepad": mousepad, "magnet": magnet,
             "ornament": ornament, "snowframe": snowframe, "metal": metal, "print": photoprint}


def render_preview(photo, p, crop):
    if p.get("mockup") and (config.MOCKUPS_DIR / p["mockup"].get("base", "")).is_file():
        return custom(photo, p, crop)
    fn = RENDERERS.get(p.get("preview"), metal)
    return fn(photo, p, crop)
