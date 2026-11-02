from __future__ import annotations

import io
import math
import random
from datetime import datetime, timezone

from PIL import Image, ImageDraw, ImageFont, ImageFilter, ImageOps

WIDTH, HEIGHT = 1200, 338
PALETTES = [
    ((7, 9, 14), (190, 12, 36), (245, 245, 248)),
    ((8, 20, 39), (42, 126, 210), (246, 249, 255)),
    ((10, 10, 15), (224, 30, 35), (240, 240, 245)),
    ((25, 16, 8), (190, 142, 57), (255, 230, 170)),
    ((20, 5, 17), (223, 20, 75), (255, 225, 235)),
    ((3, 8, 24), (53, 113, 214), (226, 239, 255)),
    ((238, 231, 219), (175, 28, 44), (20, 20, 24)),
    ((5, 7, 12), (180, 16, 38), (250, 250, 252)),
]

def _font(size: int, bold: bool = False):
    paths = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
    ]
    for path in paths:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            pass
    return ImageFont.load_default()

def _logo(draw: ImageDraw.ImageDraw, x: int, y: int, scale: float, accent):
    # Angular V/F mark inspired by the supplied VREEO emblem, rendered without a backdrop.
    white = (242, 243, 246, 255)
    red = (220, 20, 43, 255)
    def poly(points, fill):
        draw.polygon([(int(x + px * scale), int(y + py * scale)) for px, py in points], fill=fill)
    poly([(0,0),(31,0),(65,45),(90,45),(105,65),(68,65),(48,43),(28,18),(18,18),(76,100),(76,130)], white)
    poly([(96,0),(155,0),(140,18),(111,18),(96,33),(82,57),(61,57),(78,26)], red)
    poly([(78,68),(124,68),(111,86),(91,86),(80,103),(96,124),(78,151),(78,112),(59,88)], red)
    draw.text((int(x-2*scale), int(y+158*scale)), "VREEO", font=_font(max(12,int(30*scale)), True), fill=white, stroke_width=0)

def _gradient(size, top, bottom):
    w, h = size
    base = Image.new("RGB", size)
    px = base.load()
    for yy in range(h):
        t = yy / max(1, h - 1)
        c = tuple(int(top[i] * (1-t) + bottom[i] * t) for i in range(3))
        for xx in range(w):
            px[xx, yy] = c
    return base

def _fit_name(name: str, max_width: int, size: int):
    font = _font(size, True)
    while size > 20 and font.getlength(name) > max_width:
        size -= 2
        font = _font(size, True)
    return font

def build_welcome_banner(member, avatar_bytes: bytes | None = None) -> io.BytesIO | None:
    try:
        idx = random.SystemRandom().randrange(8)
        base, accent, light = PALETTES[idx]
        image = _gradient((WIDTH, HEIGHT), base, tuple(max(0, c-3) for c in base))
        draw = ImageDraw.Draw(image, "RGBA")
        rng = random.Random(idx * 811 + datetime.now(timezone.utc).day)
        # Luxury geometric frame, light streaks and subtle carbon-like texture.
        for k in range(9):
            x = rng.randint(-250, WIDTH)
            draw.line((x, 0, x+220, HEIGHT), fill=(*accent, 28), width=rng.randint(2, 7))
        for x in range(0, WIDTH, 28):
            for y in range(0, HEIGHT, 28):
                if (x+y+idx*7) % 5 == 0:
                    draw.point((x, y), fill=(255,255,255,18))
        draw.rounded_rectangle((18, 18, WIDTH-18, HEIGHT-18), radius=26, outline=(*accent, 210), width=3)
        draw.line((40, 43, WIDTH-40, 43), fill=(*light, 80), width=1)
        draw.line((40, HEIGHT-42, WIDTH-40, HEIGHT-42), fill=(*accent, 150), width=2)
        # Large emblem watermark and small signature logo.
        _logo(draw, 1030, 85, 0.72, accent)
        draw.polygon([(0,260),(300,338),(0,338)], fill=(*accent,45))
        draw.polygon([(1200,0),(1010,0),(1200,120)], fill=(*accent,35))

        # Member avatar in a premium double-ring frame.
        avatar_x, avatar_y, radius = 166, 169, 104
        draw.ellipse((avatar_x-radius-12, avatar_y-radius-12, avatar_x+radius+12, avatar_y+radius+12),
                     fill=(0,0,0,210), outline=(*accent,255), width=8)
        draw.ellipse((avatar_x-radius-3, avatar_y-radius-3, avatar_x+radius+3, avatar_y+radius+3),
                     outline=(*light,210), width=3)
        if avatar_bytes:
            avatar = Image.open(io.BytesIO(avatar_bytes)).convert("RGB")
            avatar = ImageOps.fit(avatar, (radius*2, radius*2), method=Image.Resampling.LANCZOS)
            mask = Image.new("L", (radius*2, radius*2), 0)
            ImageDraw.Draw(mask).ellipse((0,0,radius*2-1,radius*2-1), fill=255)
            image.paste(avatar, (avatar_x-radius, avatar_y-radius), mask)
        else:
            draw.ellipse((avatar_x-radius, avatar_y-radius, avatar_x+radius, avatar_y+radius),
                         fill=(45,48,58,255))
            draw.text((avatar_x-45, avatar_y-24), "V", font=_font(72, True), fill=(*light,255))

        # Title and identity.
        draw.text((310, 76), "YOU ARE NOW PART OF", font=_font(20, True), fill=(*light,220))
        draw.text((305, 101), "VREEO COMMUNITY", font=_font(42, True), fill=(*light,255),
                  stroke_width=1, stroke_fill=(*accent,200))
        name = member.display_name or member.name
        draw.text((310, 165), name[:48], font=_fit_name(name[:48], 790, 38), fill=(255,255,255,255))
        count = member.guild.member_count or 0
        draw.rounded_rectangle((310, 220, 650, 276), radius=14, fill=(*accent,220))
        draw.text((330, 231), f"MEMBER  #{count}", font=_font(25, True), fill=(255,255,255,255))
        draw.text((680, 238), "WELCOME TO THE COMMUNITY", font=_font(17, True), fill=(*light,235))
        output = io.BytesIO()
        image.save(output, format="PNG", optimize=True)
        output.seek(0)
        return output
    except Exception as exc:
        print(f"WELCOME BANNER RENDER ERROR: {type(exc).__name__}: {exc}")
        return None
