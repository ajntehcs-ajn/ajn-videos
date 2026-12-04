"""Draws the AJN logo and writes every app icon from it.

Run:  python make-icons.py   (from app/assets; needs Pillow)
Outputs: ajn-logo.png (master), icon.png, android-icon-foreground.png,
android-icon-background.png, android-icon-monochrome.png, splash-icon.png, favicon.png
"""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = Path(__file__).parent
FONT = "C:/Windows/Fonts/seguibl.ttf"  # Segoe UI Black
BG_TOP, BG_BOTTOM = (28, 30, 40), (10, 11, 15)
RED_TOP, RED_BOTTOM = (255, 92, 112), (232, 32, 66)
WHITE = (255, 255, 255)
S = 2048  # draw big, scale down for crisp edges


def gradient(size, top, bottom):
    g = Image.new("RGB", (1, size))
    for y in range(size):
        t = y / (size - 1)
        g.putpixel((0, y), tuple(round(a + (b - a) * t) for a, b in zip(top, bottom)))
    return g.resize((size, size))


def mark(size, color_letters=WHITE, color_arrow=None, mono=False):
    """The AJN mark on a transparent canvas: letters + download arrow & tray."""
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    font = ImageFont.truetype(FONT, int(size * 0.36))
    text = "AJN"
    box = d.textbbox((0, 0), text, font=font)
    tw, th = box[2] - box[0], box[3] - box[1]
    tx = (size - tw) / 2 - box[0]
    ty = size * 0.20 - box[1]
    d.text((tx, ty), text, font=font, fill=color_letters + (255,))

    # Download arrow + tray under the letters.
    cx = size / 2
    top = size * 0.63
    shaft_w = size * 0.075
    head_w = size * 0.22
    head_h = size * 0.12
    tip = size * 0.84
    arrow = Image.new("L", (size, size), 0)
    a = ImageDraw.Draw(arrow)
    a.rounded_rectangle([cx - shaft_w / 2, top, cx + shaft_w / 2, tip - head_h * 0.6],
                        radius=shaft_w / 2, fill=255)
    a.polygon([(cx - head_w / 2, tip - head_h), (cx + head_w / 2, tip - head_h), (cx, tip)], fill=255)
    tray_y = size * 0.875
    tray_h = size * 0.045
    a.rounded_rectangle([size * 0.27, tray_y, size * 0.73, tray_y + tray_h], radius=tray_h / 2, fill=255)

    if mono:
        im.paste(Image.new("RGBA", (size, size), WHITE + (255,)), mask=arrow)
    else:
        red = gradient(size, RED_TOP, RED_BOTTOM).convert("RGBA")
        im.paste(red, mask=arrow)
    return im


def full_icon(size):
    """Square icon: dark gradient background with the mark, slight glow behind the arrow."""
    bg = gradient(S, BG_TOP, BG_BOTTOM).convert("RGBA")
    glow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse([S * 0.30, S * 0.58, S * 0.70, S * 0.98], fill=(255, 61, 87, 70))
    bg = Image.alpha_composite(bg, glow.filter(ImageFilter.GaussianBlur(S * 0.06)))
    m = mark(int(S * 0.82))
    off = (S - m.width) // 2
    bg.alpha_composite(m, (off, off))
    return bg.resize((size, size), Image.LANCZOS)


def adaptive_foreground(size):
    """Android adaptive icon foreground: mark kept inside the 66% safe zone."""
    canvas = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    m = mark(int(S * 0.56))
    off = (S - m.width) // 2
    canvas.alpha_composite(m, (off, off))
    return canvas.resize((size, size), Image.LANCZOS)


def adaptive_monochrome(size):
    canvas = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    m = mark(int(S * 0.56), mono=True)
    off = (S - m.width) // 2
    canvas.alpha_composite(m, (off, off))
    return canvas.resize((size, size), Image.LANCZOS)


def main():
    full = full_icon(1024)
    full.save(HERE / "ajn-logo.png")
    full.convert("RGB").save(HERE / "icon.png")
    adaptive_foreground(1024).save(HERE / "android-icon-foreground.png")
    gradient(1024, BG_TOP, BG_BOTTOM).save(HERE / "android-icon-background.png")
    adaptive_monochrome(1024).save(HERE / "android-icon-monochrome.png")
    splash = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    m = mark(int(S * 0.7))
    splash.alpha_composite(m, ((S - m.width) // 2, (S - m.height) // 2))
    splash.resize((1024, 1024), Image.LANCZOS).save(HERE / "splash-icon.png")
    full_icon(48).save(HERE / "favicon.png")
    print("icons written")


if __name__ == "__main__":
    main()
