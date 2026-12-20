# Generates TailRemote Steam artwork (grid, wide, hero, logo, icon).
import sys
from PIL import Image, ImageDraw, ImageFont, ImageFilter
OUT = sys.argv[1]
BLACK = "/usr/share/fonts/lato-fonts/Lato-Black.ttf"
REG = "/usr/share/fonts/lato-fonts/Lato-Regular.ttf"
TOP, BOT = (14, 22, 40), (4, 6, 12)
ACC, ACC2 = (64, 196, 255), (140, 110, 255)

def bg(w, h):
    im = Image.new("RGB", (w, h))
    d = ImageDraw.Draw(im)
    for y in range(h):
        t = y / max(h - 1, 1)
        d.line([(0, y), (w, y)], fill=tuple(int(TOP[i] * (1 - t) + BOT[i] * t) for i in range(3)))
    glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    g = ImageDraw.Draw(glow)
    r = int(max(w, h) * 0.45)
    g.ellipse([w * 0.62 - r, h * 0.35 - r, w * 0.62 + r, h * 0.35 + r], fill=ACC2 + (70,))
    g.ellipse([w * 0.3 - r * .7, h * 0.7 - r * .7, w * 0.3 + r * .7, h * 0.7 + r * .7], fill=ACC + (55,))
    glow = glow.filter(ImageFilter.GaussianBlur(r * 0.45))
    im = Image.alpha_composite(im.convert("RGBA"), glow)
    # subtle grid
    g2 = Image.new("RGBA", (w, h), (0, 0, 0, 0)); gd = ImageDraw.Draw(g2)
    step = max(24, w // 40)
    for x in range(0, w, step): gd.line([(x, 0), (x, h)], fill=(255, 255, 255, 10))
    for y in range(0, h, step): gd.line([(0, y), (w, y)], fill=(255, 255, 255, 10))
    return Image.alpha_composite(im, g2)

def glyph(size):
    """Screen with a play arrow and signal arcs. Transparent RGBA, square."""
    S = size * 4
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
    lw = S // 22
    x0, y0, x1, y1 = S * .10, S * .30, S * .90, S * .80
    d.rounded_rectangle([x0, y0, x1, y1], radius=S * .07, outline=(235, 245, 255, 255), width=lw)
    d.rounded_rectangle([S * .38, y1 + lw * .6, S * .62, y1 + lw * 1.6], radius=lw // 2, fill=(235, 245, 255, 255))
    cx, cy, a = S * .5, (y0 + y1) / 2, S * .13
    d.polygon([(cx - a * .7, cy - a), (cx - a * .7, cy + a), (cx + a, cy)], fill=ACC + (255,))
    for k, rr in enumerate((S * .10, S * .17, S * .24)):
        d.arc([S * .5 - rr, S * .25 - rr, S * .5 + rr, S * .25 + rr], 215, 325,
              fill=(ACC if k % 2 == 0 else ACC2) + (255,), width=lw)
    return im.resize((size, size), Image.LANCZOS)

def wordmark(h, sub=True):
    f = ImageFont.truetype(BLACK, h)
    tmp = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    w1 = tmp.textlength("Tail", font=f); w2 = tmp.textlength("Remote", font=f)
    W = int(w1 + w2 + h * .1); H = int(h * (1.75 if sub else 1.3))
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
    d.text((0, 0), "Tail", font=f, fill=(255, 255, 255, 255))
    d.text((w1, 0), "Remote", font=f, fill=ACC + (255,))
    if sub:
        fs = ImageFont.truetype(REG, int(h * .26))
        d.text((h * .04, h * 1.28), "STREAM YOUR PC", font=fs, fill=(190, 205, 225, 255))
    return im.crop(im.getbbox())

def shadow(layer, blur):
    sh = Image.new("RGBA", layer.size, (0, 0, 0, 0))
    sh.putalpha(layer.getchannel("A").point(lambda v: int(v * .6)))
    return sh.filter(ImageFilter.GaussianBlur(blur))

def place(base, layer, x, y, blur=8):
    base.alpha_composite(shadow(layer, blur), (int(x), int(y) + blur // 2))
    base.alpha_composite(layer, (int(x), int(y)))

def logo_lockup(h):
    g = glyph(int(h * 1.5)); wm = wordmark(h)
    W = g.width + int(h * .35) + wm.width; H = max(g.height, wm.height)
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    im.alpha_composite(g, (0, (H - g.height) // 2))
    im.alpha_composite(wm, (g.width + int(h * .35), (H - wm.height) // 2))
    return im

# Grid (portrait) 600x900
p = bg(600, 900); g = glyph(360); place(p, g, 120, 170, 14)
wm = wordmark(92); place(p, wm, (600 - wm.width) // 2, 600, 8)
p.convert("RGB").save(f"{OUT}/grid_p.png")
# Wide 920x430
w = bg(920, 430); lk = logo_lockup(96); place(w, lk, (920 - lk.width) // 2, (430 - lk.height) // 2, 10)
w.convert("RGB").save(f"{OUT}/grid_wide.png")
# Hero 3840x1240 (no text; logo overlays it)
hr = bg(3840, 1240); g = glyph(1100); g.putalpha(g.getchannel("A").point(lambda v: int(v * .35)))
hr.alpha_composite(g, (2500, 70)); hr.convert("RGB").save(f"{OUT}/hero.png")
# Logo (transparent)
lg = logo_lockup(220); pad = 40
L = Image.new("RGBA", (lg.width + pad * 2, lg.height + pad * 2), (0, 0, 0, 0))
place(L, lg, pad, pad, 16); L.save(f"{OUT}/logo.png")
# Icon 256x256
ic = bg(256, 256); m = Image.new("L", (256, 256), 0)
ImageDraw.Draw(m).rounded_rectangle([0, 0, 255, 255], radius=48, fill=255)
place(ic, glyph(220), 18, 22, 6); ic.putalpha(m); ic.save(f"{OUT}/icon.png")
print("ok")
