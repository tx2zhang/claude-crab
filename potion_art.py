"""Artwork for the Tasks panel: Frutiger Aero glass (glossy, watery, bubbly)
crossed with the crow's Halloween cauldron. Pure Pillow + numpy, RGBA out,
everything drawn 2x and scaled down so curves stay smooth.

Every function takes device pixels already (the caller applies dp()).
"""

import math
import random
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter

SS = 2  # supersample factor

THEMES = {
    # Green cauldron potion under a purple night sky (matches the crow).
    "potion": {
        "top": (58, 38, 104), "bot": (14, 10, 32),
        "liquid": (96, 244, 158), "deep": (18, 122, 84),
        "accent": ((150, 250, 180), (28, 170, 96)),
        "orb": ((255, 168, 82), (214, 82, 16)),
        "input": (30, 22, 56),
        "text": "#f3f0ff", "dim": "#aaa3d2", "moved": "#8ff5b4", "wait": "#ffc37a",
    },
    # Pumpkin glow under an inky sky.
    "pumpkin": {
        "top": (50, 32, 70), "bot": (14, 9, 22),
        "liquid": (255, 156, 56), "deep": (150, 58, 10),
        "accent": ((255, 196, 112), (224, 104, 20)),
        "orb": ((188, 132, 255), (106, 52, 210)),
        "input": (30, 20, 40),
        "text": "#fff4ea", "dim": "#bfaab8", "moved": "#ffc785", "wait": "#ffd08a",
    },
    # Moonlit water: the most "Vista aqua", still a Halloween night.
    "moonlit": {
        "top": (22, 58, 96), "bot": (6, 14, 32),
        "liquid": (98, 222, 255), "deep": (10, 92, 148),
        "accent": ((140, 232, 255), (22, 140, 214)),
        "orb": ((255, 168, 82), (214, 82, 16)),
        "input": (12, 30, 54),
        "text": "#eef8ff", "dim": "#98b4cf", "moved": "#8fe6ff", "wait": "#ffc37a",
    },
}

SECTION_COLORS = {
    "To do": (255, 150, 52),      # pumpkin
    "Designing": (170, 116, 252), # witch purple
    "Testing": (112, 222, 124),   # slime
    "With dev": (72, 202, 242),   # aqua
    "Snoozed": (196, 188, 232),   # moonlight
}
WAIT_COLOR = (255, 198, 122)      # candle


def theme(name):
    return THEMES.get(name) or THEMES["potion"]


# ---------- primitives ----------

def _vgrad(w, h, c0, c1, a0=255, a1=255):
    t = np.linspace(0.0, 1.0, max(1, h))[:, None]
    arr = np.zeros((h, w, 4), dtype=np.float32)
    for i in range(3):
        arr[..., i] = c0[i] + (c1[i] - c0[i]) * t
    arr[..., 3] = a0 + (a1 - a0) * t
    return Image.fromarray(arr.clip(0, 255).astype(np.uint8), "RGBA")


def _rr_mask(w, h, r):
    m = Image.new("L", (w, h), 0)
    ImageDraw.Draw(m).rounded_rectangle([0, 0, w - 1, h - 1], radius=r, fill=255)
    return m


def _put(base, layer, mask=None, xy=(0, 0)):
    """Alpha-composite layer onto base, optionally clipped by mask."""
    if mask is not None:
        a = ImageChops.multiply(layer.getchannel("A"), mask)
        layer = layer.copy()
        layer.putalpha(a)
    tmp = Image.new("RGBA", base.size, (0, 0, 0, 0))
    tmp.paste(layer, xy)
    return Image.alpha_composite(base, tmp)


def _down(img, w, h):
    return img.resize((w, h), Image.LANCZOS)


def _darker(c, k):
    return tuple(int(v * k) for v in c)


def _lighter(c, k):
    return tuple(int(v + (255 - v) * k) for v in c)


# ---------- gel shapes ----------

def gel(w, h, c_top, c_bot, r=None, alpha=255):
    """Glossy jelly pill/rounded rect: gradient body, glassy top shine,
    soft inner glow at the bottom, darker rim."""
    W, H = w * SS, h * SS
    r = (h // 2 if r is None else r) * SS
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    mask = _rr_mask(W, H, r)
    img = _put(img, _vgrad(W, H, c_top, c_bot, alpha, alpha), mask)
    # bottom inner glow (light bouncing through the jelly)
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse([W * 0.1, H * 0.55, W * 0.9, H * 1.35],
                                 fill=_lighter(c_top, 0.5) + (int(90 * alpha / 255),))
    img = _put(img, glow.filter(ImageFilter.GaussianBlur(H * 0.18)), mask)
    # top shine
    # The shine is an inset copy of the pill's own shape, fading out halfway
    # down, and clipped to the pill so it can't poke past the rounded ends.
    inset = 2 * SS
    sm = Image.new("L", (W, H), 0)
    ImageDraw.Draw(sm).rounded_rectangle([inset, inset, W - 1 - inset, H - 1 - inset],
                                         radius=max(1, r - inset), fill=255)
    fade = _vgrad(W, H, (255, 255, 255), (255, 255, 255), 0, 0)
    a = np.zeros((H, W), dtype=np.float32)
    cut = max(1, int(H * 0.58))
    a[:cut, :] = (np.linspace(1.0, 0.0, cut) ** 1.6 * 150 * alpha / 255)[:, None]
    fade.putalpha(Image.fromarray(a.astype(np.uint8), "L"))
    img = _put(img, _with_alpha(fade, ImageChops.multiply(sm, mask)))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, W - 1, H - 1], radius=r,
                        outline=_darker(c_bot, 0.55) + (int(230 * alpha / 255),), width=SS)
    return _down(img, w, h)


def _with_alpha(layer, mask):
    a = ImageChops.multiply(layer.getchannel("A"), mask)
    out = layer.copy()
    out.putalpha(a)
    return out


def orb(d, c_top, c_bot, glyph=None, hot=False):
    """Round gel bubble button (close orb, checked checkbox)."""
    D = d * SS
    img = Image.new("RGBA", (D, D), (0, 0, 0, 0))
    m = Image.new("L", (D, D), 0)
    ImageDraw.Draw(m).ellipse([0, 0, D - 1, D - 1], fill=255)
    if hot:
        c_top, c_bot = _lighter(c_top, 0.2), _lighter(c_bot, 0.15)
    img = _put(img, _vgrad(D, D, c_top, c_bot), m)
    glow = Image.new("RGBA", (D, D), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse([D * 0.15, D * 0.5, D * 0.85, D * 1.15],
                                 fill=_lighter(c_top, 0.6) + (120,))
    img = _put(img, glow.filter(ImageFilter.GaussianBlur(D * 0.12)), m)
    sh = Image.new("RGBA", (D, D), (0, 0, 0, 0))
    ImageDraw.Draw(sh).ellipse([D * 0.16, D * 0.06, D * 0.84, D * 0.5], fill=(255, 255, 255, 150))
    img = _put(img, sh.filter(ImageFilter.GaussianBlur(D * 0.04)), m)
    dr = ImageDraw.Draw(img)
    dr.ellipse([0, 0, D - 1, D - 1], outline=_darker(c_bot, 0.55) + (235,), width=SS)
    if glyph == "x":
        k, cx = D * 0.2, D / 2
        for col, wd in (((0, 0, 0, 70), int(D * 0.16)), ((255, 255, 255, 255), int(D * 0.1))):
            dr.line([(cx - k, cx - k), (cx + k, cx + k)], fill=col, width=wd)
            dr.line([(cx - k, cx + k), (cx + k, cx - k)], fill=col, width=wd)
    elif glyph == "check":
        pts = [(D * 0.27, D * 0.52), (D * 0.44, D * 0.69), (D * 0.74, D * 0.33)]
        dr.line(pts, fill=(0, 0, 0, 60), width=int(D * 0.15), joint="curve")
        dr.line(pts, fill=(255, 255, 255, 255), width=int(D * 0.1), joint="curve")
    return _down(img, d, d)


def bubble(d, th, hot=False):
    """Empty checkbox: a glass soap bubble with a rim of liquid light."""
    D = d * SS
    img = Image.new("RGBA", (D, D), (0, 0, 0, 0))
    dr = ImageDraw.Draw(img)
    liq = th["liquid"]
    dr.ellipse([0, 0, D - 1, D - 1], fill=(255, 255, 255, 34 if hot else 18))
    inner = Image.new("RGBA", (D, D), (0, 0, 0, 0))
    ImageDraw.Draw(inner).ellipse([D * 0.1, D * 0.55, D * 0.9, D * 1.1], fill=liq + (70 if hot else 40,))
    m = Image.new("L", (D, D), 0)
    ImageDraw.Draw(m).ellipse([0, 0, D - 1, D - 1], fill=255)
    img = _put(img, inner.filter(ImageFilter.GaussianBlur(D * 0.1)), m)
    dr = ImageDraw.Draw(img)
    dr.ellipse([0, 0, D - 1, D - 1], outline=liq + (235 if hot else 150,), width=SS + (SS if hot else 0))
    dr.ellipse([D * 0.24, D * 0.16, D * 0.44, D * 0.32], fill=(255, 255, 255, 200))
    return _down(img, d, d)


def check(d, th, hot=False):
    a0, a1 = th["accent"]
    return orb(d, a0, a1, glyph="check", hot=hot)


def hover(w, h, th, r):
    W, H = w * SS, h * SS
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    mask = _rr_mask(W, H, r * SS)
    liq = th["liquid"]
    img = _put(img, _vgrad(W, H, liq, liq, 34, 16), mask)
    img = _put(img, _vgrad(W, H // 2, (255, 255, 255), (255, 255, 255), 26, 0), _rr_mask(W, H // 2, r * SS))
    ImageDraw.Draw(img).rounded_rectangle([0, 0, W - 1, H - 1], radius=r * SS,
                                          outline=liq + (110,), width=SS)
    return _down(img, w, h)


def outline(w, h, color, r):
    """Drop-target ring with a soft glow."""
    W, H = w * SS, h * SS
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    g = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(g).rounded_rectangle([SS * 2, SS * 2, W - SS * 3, H - SS * 3], radius=r * SS,
                                        outline=color + (120,), width=SS * 3)
    img = Image.alpha_composite(img, g.filter(ImageFilter.GaussianBlur(SS * 2)))
    ImageDraw.Draw(img).rounded_rectangle([SS * 2, SS * 2, W - SS * 3, H - SS * 3], radius=r * SS,
                                          fill=color + (26,), outline=color + (230,), width=SS)
    return _down(img, w, h)


def zone(w, h, th, r, hot=False):
    """The Done drop zone: a little pool of potion."""
    W, H = w * SS, h * SS
    liq = th["liquid"]
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    mask = _rr_mask(W, H, r * SS)
    img = _put(img, _vgrad(W, H, liq, th["deep"], 70 if hot else 34, 140 if hot else 70), mask)
    rnd = random.Random(7)
    dr = ImageDraw.Draw(img)
    for _ in range(9):
        side = rnd.choice((rnd.uniform(0.05, 0.36), rnd.uniform(0.64, 0.95)))   # keep the label clear
        bx, by, br = side * W, rnd.uniform(0.3, 0.9) * H, rnd.uniform(1.5, 4) * SS
        dr.ellipse([bx - br, by - br, bx + br, by + br], outline=(255, 255, 255, 110), width=SS)
    # dashed rim
    step = 7 * SS
    col = liq + (240 if hot else 150,)
    for x in range(int(r * SS), W - int(r * SS), step):
        dr.line([(x, 0), (x + step // 2, 0)], fill=col, width=SS)
        dr.line([(x, H - SS), (x + step // 2, H - SS)], fill=col, width=SS)
    for y in range(int(r * SS), H - int(r * SS), step):
        dr.line([(0, y), (0, y + step // 2)], fill=col, width=SS)
        dr.line([(W - SS, y), (W - SS, y + step // 2)], fill=col, width=SS)
    for (ax, ay, a0) in ((0, 0, 180), (W - 2 * r * SS, 0, 270), (W - 2 * r * SS, H - 2 * r * SS, 0),
                         (0, H - 2 * r * SS, 90)):
        dr.arc([ax, ay, ax + 2 * r * SS - SS, ay + 2 * r * SS - SS], a0, a0 + 90, fill=col, width=SS)
    return _down(img, w, h)


def slot(w, h, th, r):
    """The empty socket a lifted card leaves behind: sunken glass, dashed rim."""
    W, H = w * SS, h * SS
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    mask = _rr_mask(W, H, r * SS)
    img = _put(img, _vgrad(W, H, (0, 0, 0), (0, 0, 0), 95, 45), mask)
    # inner shadow along the top edge = looks pressed in
    sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle([0, -H * 0.5, W, H * 0.28], radius=r * SS, fill=(0, 0, 0, 90))
    img = _put(img, sh.filter(ImageFilter.GaussianBlur(3 * SS)), mask)
    d = ImageDraw.Draw(img)
    col = th["liquid"] + (120,)
    step = 6 * SS
    for x in range(int(r * SS), W - int(r * SS), step):
        d.line([(x, SS), (x + step // 2, SS)], fill=col, width=SS)
        d.line([(x, H - SS * 2), (x + step // 2, H - SS * 2)], fill=col, width=SS)
    for (ax, ay, a0) in ((SS, SS, 180), (W - 2 * r * SS - SS, SS, 270),
                         (W - 2 * r * SS - SS, H - 2 * r * SS - SS, 0), (SS, H - 2 * r * SS - SS, 90)):
        d.arc([ax, ay, ax + 2 * r * SS, ay + 2 * r * SS], a0, a0 + 90, fill=col, width=SS)
    for y in range(int(r * SS), H - int(r * SS), step):
        d.line([(SS, y), (SS, y + step // 2)], fill=col, width=SS)
        d.line([(W - SS * 2, y), (W - SS * 2, y + step // 2)], fill=col, width=SS)
    return _down(img, w, h)


def lift_shadow(w, h, r, pad):
    """Soft drop shadow for a lifted card. Image is (w+2pad, h+2pad)."""
    W, H, P = w * SS, h * SS, pad * SS
    img = Image.new("RGBA", (W + 2 * P, H + 2 * P), (0, 0, 0, 0))
    ImageDraw.Draw(img).rounded_rectangle([P, P, P + W, P + H], radius=r * SS, fill=(0, 0, 0, 150))
    img = img.filter(ImageFilter.GaussianBlur(P * 0.45))
    return _down(img, w + 2 * pad, h + 2 * pad)


def input_frame(w, h, th, r, hot=False):
    W, H = w * SS, h * SS
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    dr = ImageDraw.Draw(img)
    dr.rounded_rectangle([0, 0, W - 1, H - 1], radius=r * SS, fill=th["input"] + (255,),
                         outline=(th["liquid"] + (200,)) if hot else (255, 255, 255, 60), width=SS)
    dr.line([(r * SS, SS * 2), (W - r * SS, SS * 2)], fill=(0, 0, 0, 90), width=SS)
    return _down(img, w, h)


def crow_icon(h):
    """Small crow from the pet's own frame cache, trimmed to its ink."""
    try:
        src = Path(__file__).resolve().parent / "state" / "crow_frames" / "idle_000.png"
        im = Image.open(src).convert("RGBA")
        im = im.crop(im.getchannel("A").getbbox())
        return im.resize((max(1, int(im.width * h / im.height)), h), Image.LANCZOS)
    except Exception:
        return None


# ---------- the whole window ----------

def panel(w, h, th, s, title_h, box, liquid_h, seed=3):
    """Glass night window with a pool of glowing potion at the bottom.
    box = (x0, y0, x1, y1) of the frosted list area. Returns RGBA."""
    W, H = w * SS, h * SS
    R = int(16 * s * SS)
    mask = _rr_mask(W, H, R)
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    img = _put(img, _vgrad(W, H, th["top"], th["bot"]), mask)
    liq, deep = th["liquid"], th["deep"]

    # aurora: soft liquid-coloured light behind the title
    au = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(au).ellipse([-W * 0.25, -H * 0.12, W * 0.75, title_h * SS * 2.4], fill=liq + (46,))
    img = _put(img, au.filter(ImageFilter.GaussianBlur(28 * s * SS)), mask)

    # potion pool: wavy surface, glowing crest, bubbles
    ly = H - liquid_h * SS
    pool = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    pts = [(0, H)]
    for i in range(0, 61):
        x = W * i / 60
        y = ly + math.sin(i / 60 * math.pi * 3.2 + 0.6) * 3.5 * s * SS + math.sin(i / 60 * math.pi * 7.5) * 1.2 * s * SS
        pts.append((x, y))
    pts.append((W, H))
    pm = Image.new("L", (W, H), 0)
    ImageDraw.Draw(pm).polygon(pts, fill=255)
    body = _vgrad(W, H - int(ly) + int(8 * s * SS), liq, deep, 95, 175)
    pool.paste(body, (0, int(ly) - int(8 * s * SS)))
    pool.putalpha(ImageChops.multiply(pool.getchannel("A"), pm))
    img = _put(img, pool, mask)
    crest = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(crest).line(pts[1:-1], fill=liq + (220,), width=int(2 * SS * s))
    img = _put(img, crest.filter(ImageFilter.GaussianBlur(3 * s * SS)), mask)
    img = _put(img, crest, mask)
    rnd = random.Random(seed)
    bub = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    bd = ImageDraw.Draw(bub)
    m_in = box[2] * SS      # right edge of the list box: rising bubbles stay in the margin
    for i in range(24):
        if i < 14:   # resting along the floor of the pool, under the status text
            bx, by = rnd.uniform(0.03, 0.97) * W, rnd.uniform(H - 9 * s * SS, H - 3 * s * SS)
            br = rnd.uniform(1.3, 3.2) * s * SS
        else:        # escaping up the right margin
            bx = rnd.uniform(m_in + 3 * s * SS, W - 4 * s * SS)
            by = rnd.uniform(title_h * SS * 1.4, ly)
            br = rnd.uniform(1.0, 2.4) * s * SS
        bd.ellipse([bx - br, by - br, bx + br, by + br], fill=(255, 255, 255, 14),
                   outline=(255, 255, 255, 120 if i < 14 else 90), width=max(1, int(SS * s * 0.7)))
        bd.ellipse([bx - br * 0.5, by - br * 0.6, bx - br * 0.1, by - br * 0.2], fill=(255, 255, 255, 170))
    img = _put(img, bub, mask)

    # Aero gloss over the top
    gh = int(title_h * SS * 0.62)
    gl = _vgrad(W - 4 * SS, gh, (255, 255, 255), (255, 255, 255), 66, 6)
    img = _put(img, _with_alpha(gl, _rr_mask(W - 4 * SS, gh, R - 2 * SS)), None, (2 * SS, 2 * SS))

    # frosted list box
    x0, y0, x1, y1 = [v * SS for v in box]
    bw, bh = int(x1 - x0), int(y1 - y0)
    br_ = int(11 * s * SS)
    fr = _vgrad(bw, bh, (255, 255, 255), (255, 255, 255), 22, 10)
    img = _put(img, _with_alpha(fr, _rr_mask(bw, bh, br_)), None, (int(x0), int(y0)))
    # Lines go on their own layer and get composited: ImageDraw on RGBA
    # REPLACES alpha, which would punch see-through slits in the glass.
    lines = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(lines)
    d.rounded_rectangle([x0, y0, x1 - 1, y1 - 1], radius=br_, outline=(255, 255, 255, 44), width=SS)
    d.line([(x0 + br_, y0 + SS * 1.5), (x1 - br_, y0 + SS * 1.5)], fill=(255, 255, 255, 50), width=SS)
    d.rounded_rectangle([SS, SS, W - 1 - SS, H - 1 - SS], radius=R - SS,
                        outline=(255, 255, 255, 70), width=SS)
    img = Image.alpha_composite(img, lines)
    # dark outer rim (opaque, so drawing it straight on is fine)
    ImageDraw.Draw(img).rounded_rectangle([0, 0, W - 1, H - 1], radius=R,
                                          outline=(10, 6, 20, 255), width=SS)
    _witch_border(img, W, H, R, s)
    return _down(img, w, h)


def _witch_border(img, W, H, R, s):
    """Border from the crow's session card, minus the orange outer line:
    violet inner line, cobwebs in the top corners, gold sparkles below."""
    import halloween as hw
    d = ImageDraw.Draw(img)
    lw = max(1, round(2.2 * s * SS))
    thin = max(1, round(0.8 * s * SS))
    half = lw / 2 + SS   # keep the 1px dark rim outside it
    inset = 4 * s * SS
    d.rounded_rectangle([inset, inset, W - 1 - inset, H - 1 - inset],
                        radius=max(1, R - inset), outline=hw.VIOLET + (255,), width=thin)
    u = s
    web = 21 * u
    w_, h_ = W / SS, H / SS
    hw._cobweb(d, 2.2 * u, 2.2 * u, 1, 1, web, thin, SS)
    hw._cobweb(d, w_ - 2.2 * u, 2.2 * u, -1, 1, web, thin, SS)
    hw._sparkle(d, 7 * u, h_ - 6.5 * u, 2.6 * u, SS)
    hw._sparkle(d, w_ - 7 * u, h_ - 6.5 * u, 2.6 * u, SS)


def flatten(img, key=(255, 0, 255), edge_bg=(16, 12, 28)):
    """Tk can't do per-pixel window alpha, only a colour key. Pixels that are
    mostly transparent become the key; soft edge pixels are blended over a
    dark ink instead of magenta so there's no pink fringe."""
    a = np.asarray(img.getchannel("A"), dtype=np.float32)[..., None] / 255.0
    rgb = np.asarray(img.convert("RGB"), dtype=np.float32)
    bg = np.array(edge_bg, dtype=np.float32)
    out = rgb * a + bg * (1 - a)
    out[a[..., 0] < 0.35] = key
    return Image.fromarray(out.clip(0, 255).astype(np.uint8), "RGB")
