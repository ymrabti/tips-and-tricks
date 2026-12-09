"""Regenerate merwgs.ico / merwgs.png: `uv run python assets/make_icon.py`."""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

S = 1024  # draw large, downsample for anti-aliasing
OUT = Path(__file__).parent


def icon() -> Image.Image:
    # Squircle-ish tile with a vertical blue gradient (system blue family).
    top, bottom = (90, 200, 250), (0, 98, 224)
    grad = Image.new("RGBA", (S, S))
    gd = ImageDraw.Draw(grad)
    for y in range(S):
        t = y / (S - 1)
        gd.line([(0, y), (S, y)], fill=tuple(round(a + (b - a) * t) for a, b in zip(top, bottom)) + (255,))
    mask = Image.new("L", (S, S), 0)
    m = 56  # margin, like macOS icon grid
    ImageDraw.Draw(mask).rounded_rectangle([m, m, S - m, S - m], radius=int(S * 0.2), fill=255)
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    img.paste(grad, mask=mask)

    # Globe grid (white, slightly translucent meridians/parallels).
    d = ImageDraw.Draw(img)
    cx, cy, r, w = 455, 455, 285, 34
    white, soft = (255, 255, 255, 255), (255, 255, 255, 170)
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=white, width=w)
    for k in (0.45, 0.85):  # meridians
        d.ellipse([cx - r * k, cy - r, cx + r * k, cy + r], outline=soft, width=w // 2 + 4)
    d.line([cx, cy - r, cx, cy + r], fill=soft, width=w // 2 + 4)
    d.line([cx - r, cy, cx + r, cy], fill=white, width=w // 2 + 6)  # equator
    for dy in (-0.55, 0.55):  # parallels
        y = cy + r * dy
        half = (r**2 - (r * dy) ** 2) ** 0.5
        d.line([cx - half, y, cx + half, y], fill=soft, width=w // 2 + 4)

    # Map pin (bottom-right) with soft shadow.
    px, py, pr = 690, 610, 150
    pin = Image.new("L", (S, S), 0)
    pd = ImageDraw.Draw(pin)
    pd.ellipse([px - pr, py - pr, px + pr, py + pr], fill=255)
    pd.polygon([(px - pr * 0.86, py + pr * 0.5), (px + pr * 0.86, py + pr * 0.5), (px, py + pr * 2.05)], fill=255)
    shadow = Image.new("RGBA", (S, S), (0, 40, 110, 0))
    shadow.putalpha(pin.point(lambda a: a * 0.45).filter(ImageFilter.GaussianBlur(22)))
    img.alpha_composite(shadow, (10, 22))
    img.paste((255, 255, 255, 255), mask=pin)
    hole = pr * 0.42
    ImageDraw.Draw(img).ellipse([px - hole, py - hole, px + hole, py + hole], fill=(0, 122, 255, 255))

    # Keep the tile's rounded alpha (shadow must not leak outside the tile).
    img.putalpha(Image.composite(img.getchannel("A"), mask, mask))
    return img


if __name__ == "__main__":
    big = icon()
    big.resize((256, 256), Image.LANCZOS).save(OUT / "merwgs.png")
    big.resize((256, 256), Image.LANCZOS).save(
        OUT / "merwgs.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    )
    print("wrote", OUT / "merwgs.ico", OUT / "merwgs.png")
