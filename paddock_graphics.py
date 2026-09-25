from __future__ import annotations

import io
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from premium_graphics import (
    W,
    TEXT,
    MUTED,
    WHITE,
    TEAL,
    PURPLE,
    BLUE,
    PINK,
    F_TINY,
    F_SMALL,
    F_BODY,
    F_BODY_B,
    F_HEAD,
    F_SECTION,
    F_TITLE,
    F_BIG,
    sharp,
    fit,
    save,
)

FONT_DIR = Path(__file__).resolve().parent / "assets" / "fonts"


def _dark(height: int, base=(7, 12, 23, 255)):
    im = Image.new("RGBA", (W, height), base)
    d = ImageDraw.Draw(im, "RGBA")
    for y in range(height):
        t = y / max(1, height - 1)
        d.line((0, y, W, y), fill=(7 + int(8 * t), 12 + int(9 * t), 23 + int(12 * t), 255))
    return im


def _glow(im, box, color, blur=90, alpha=35):
    glow = Image.new("RGBA", im.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(glow, "RGBA")
    d.ellipse(box, fill=color[:3] + (alpha,))
    glow = glow.filter(ImageFilter.GaussianBlur(blur))
    return Image.alpha_composite(im, glow)


def _glass(d, box, accent, fill=(19, 29, 47, 165)):
    x1, y1, x2, y2 = box
    d.rounded_rectangle((x1+3, y1+5, x2+3, y2+5), 22, fill=(0, 0, 0, 70))
    d.rounded_rectangle((x1, y1, x2, y2), 22, fill=fill, outline=(255, 255, 255, 78), width=2)
    d.line((x1+24, y1+2, x2-24, y1+2), fill=(255, 255, 255, 42), width=2)
    d.rounded_rectangle((x1+12, y1+12, x1+17, y2-12), 3, fill=accent)


def render_spy_report(team, report, cooldown_days, status_label=None):
    h = 920
    im = _dark(h)
    im = _glow(im, (-240, 220, 650, 1050), TEAL, 120, 35)
    im = _glow(im, (1060, -180, 1740, 560), PURPLE, 110, 24)
    d = ImageDraw.Draw(im, "RGBA")
    sharp(d, (78, 46), "VREEOBOT / INTELIJEN TEKNIS", F_HEAD, TEAL)
    sharp(d, (78, 86), "TECHNICAL SCOUT", F_TITLE, WHITE)
    sharp(d, (80, 154), fit(d, team.upper(), F_SECTION, 900), F_SECTION, TEXT)
    cooldown_label = status_label or ("ADMIN • NO COOLDOWN" if cooldown_days <= 0 else f"COOLDOWN {cooldown_days} DAYS")
    sharp(d, (1110, 164), cooldown_label, F_TINY, TEAL if cooldown_days <= 0 else MUTED)
    d.line((78, 205, 1522, 205), fill=TEAL, width=3)

    for i, item in enumerate(report):
        col = i % 2
        row = i // 2
        x = 78 + col * 730
        y = 238 + row * 145
        _glass(d, (x, y, x+680, y+122), TEAL if item["package"] == "PREMIO" else PURPLE)
        sharp(d, (x+30, y+24), item["package"], F_TINY, TEAL if item["package"] == "PREMIO" else PURPLE)
        sharp(d, (x+30, y+54), fit(d, item["name"], F_BODY_B, 390), F_BODY_B, WHITE)
        sharp(d, (x+470, y+47), item["estimate"], F_BODY_B, TEXT)

    d.rounded_rectangle((78, 825, 1522, 875), 18, fill=(8, 15, 28, 180), outline=(255,255,255,45), width=1)
    sharp(d, (100, 842), "LEVEL: TECHNICAL SCOUT  •  ESTIMASI SAJA  •  DATA DEVELOPMENT TIDAK DIUBAH", F_TINY, MUTED)
    return save(im, optimize=False)


def _wrap(draw, text, font, max_width):
    words = str(text).split()
    lines = []
    line = ""
    for word in words:
        test = f"{line} {word}".strip()
        if draw.textbbox((0, 0), test, font=font)[2] <= max_width:
            line = test
        else:
            if line:
                lines.append(line)
            line = word
    if line:
        lines.append(line)
    return lines


def render_paddock_news(title, body, source_type, team="", image_bytes=None):
    h = 980
    im = _dark(h, (8, 12, 23, 255))
    im = _glow(im, (-260, 260, 650, 1000), BLUE, 125, 30)
    im = _glow(im, (1050, -170, 1750, 540), PURPLE, 115, 25)
    d = ImageDraw.Draw(im, "RGBA")

    sharp(d, (78, 44), "VREEO PADDOCK", F_TITLE, WHITE)
    sharp(d, (1200, 58), "MEJA BERITA", F_HEAD, TEAL)
    d.line((78, 128, 1522, 128), fill=TEAL, width=3)

    _glass(d, (78, 165, 990, 865), TEAL)
    sharp(d, (110, 200), source_type.upper(), F_HEAD, TEAL)
    if team:
        sharp(d, (110, 238), fit(d, team.upper(), F_SECTION, 820), F_SECTION, WHITE)
    title_y = 295 if team else 255
    title_lines = _wrap(d, title.upper(), F_TITLE, 820)
    for i, line in enumerate(title_lines[:3]):
        sharp(d, (110, title_y + i * 66), line, F_TITLE, WHITE)

    body_y = title_y + min(3, len(title_lines)) * 66 + 28
    body_lines = _wrap(d, body, F_BODY, 810)
    for i, line in enumerate(body_lines[:8]):
        sharp(d, (110, body_y + i * 38), line, F_BODY, TEXT)

    _glass(d, (1030, 165, 1522, 865), PURPLE, fill=(24, 19, 45, 170))
    sharp(d, (1062, 200), "MATERI SUMBER", F_HEAD, PURPLE)
    if image_bytes:
        try:
            source_im = Image.open(io.BytesIO(image_bytes)).convert("RGB")
            source_im = ImageOps.fit(source_im, (420, 420), method=Image.Resampling.LANCZOS)
            source_rgba = source_im.convert("RGBA")
            im.alpha_composite(source_rgba, (1065, 255))
            d.rounded_rectangle((1065, 255, 1485, 675), 18, outline=(255,255,255,75), width=2)
            sharp(d, (1062, 705), "VISUAL SUMBER TERLAMPIR", F_SMALL, TEXT)
        except Exception:
            sharp(d, (1062, 300), "VISUAL TERLAMPIR", F_BODY_B, TEXT)
    else:
        d.rounded_rectangle((1062, 255, 1485, 675), 18, fill=(10, 17, 31, 150), outline=(255,255,255,45), width=2)
        sharp(d, (1110, 420), "LAPORAN TEKS", F_BIG, MUTED)

    sharp(d, (1062, 755), "STATUS SUMBER", F_TINY, MUTED)
    source_upper = source_type.upper()
    if source_upper == "FIA":
        source_label = "PENGUMUMAN RESMI FIA"
    elif source_upper == "RACE RESULT":
        source_label = "RACE RESULT / VREEOBOT"
    else:
        source_label = "POSTINGAN TIM / VREEO PEDIA"
    sharp(d, (1062, 785), source_label, F_BODY_B, TEAL)
    sharp(d, (1062, 820), "VREEO PADDOCK", F_TINY, MUTED)
    return save(im, optimize=False)
