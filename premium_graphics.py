from __future__ import annotations

import io
import math
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

FONT_DIR = Path(__file__).resolve().parent / "assets" / "fonts"
W = 1600
TEXT = (242, 245, 248, 255)
MUTED = (165, 174, 184, 255)
WHITE = (250, 250, 248, 255)
INK = (19, 22, 28, 255)
RED = (214, 43, 55, 255)
AMBER = (245, 174, 66, 255)
BLUE = (62, 145, 255, 255)
TEAL = (53, 204, 178, 255)
PURPLE = (143, 105, 255, 255)
PINK = (239, 87, 145, 255)
GREEN = (112, 221, 133, 255)
GRID = (120, 130, 142, 70)
STROKE = 1


def font(size: int, bold: bool = False):
    names = (
        ["LeagueSpartan-Black.ttf", "BigShoulders-Bold.ttf", "Magz.otf"]
        if bold
        else ["BigShoulders-Bold.ttf", "Magz.otf", "LeagueSpartan-Black.ttf"]
    )
    for name in names:
        path = FONT_DIR / name
        if path.exists():
            return ImageFont.truetype(str(path), size)
    return ImageFont.load_default()


F_TITLE = font(58, True)
F_SUB = font(22, True)
F_SECTION = font(30, True)
F_HEAD = font(19, True)
F_BODY = font(22)
F_BODY_B = font(24, True)
F_SMALL = font(17)
F_BIG = font(43, True)
F_TINY = font(14, True)

# Race Profile stat cards stay bold and large; chart telemetry values stay light.
F_PROFILE_STAT = font(43, True)

# Race Profile chart values use a genuinely light font so the telemetry reads cleanly.
def _thin_font(size: int):
    # Use a genuinely light system font; never fall back to the project's bold display fonts.
    candidates = [
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-ExtraLight.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Light.ttf"),
        Path("/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf"),
    ]
    for path in candidates:
        if path.exists():
            return ImageFont.truetype(str(path), size)
    return ImageFont.load_default()


F_PROFILE_VALUE = _thin_font(17)


def sharp(d, xy, text, f, fill=TEXT):
    d.text(xy, str(text), font=f, fill=fill, stroke_width=STROKE, stroke_fill=fill)


def fit(d, text, f, width):
    text = str(text)
    if d.textbbox((0, 0), text, font=f)[2] <= width:
        return text
    while text and d.textbbox((0, 0), text + "…", font=f)[2] > width:
        text = text[:-1]
    return (text.rstrip() + "…") if text else "…"


def save(im, optimize=True):
    out = io.BytesIO()
    im.convert("RGB").save(out, "PNG", optimize=optimize)
    out.seek(0)
    return out


def _grid(d, height, cell=70, fill=GRID):
    for x in range(0, W, cell):
        d.line((x, 0, x, height), fill=fill, width=1)
    for y in range(0, height, cell):
        d.line((0, y, W, y), fill=fill, width=1)


def _paper(height, top=(238, 239, 234, 255)):
    im = Image.new("RGBA", (W, height), top)
    d = ImageDraw.Draw(im, "RGBA")
    _grid(d, height, 88)
    for x in range(-200, W + 300, 260):
        d.line((x, 0, x - 260, height), fill=(255, 255, 255, 35), width=30)
    return im


def _dark(height, base=(10, 14, 20, 255)):
    im = Image.new("RGBA", (W, height), base)
    d = ImageDraw.Draw(im, "RGBA")
    for y in range(height):
        t = y / max(1, height - 1)
        d.line((0, y, W, y), fill=(10 + int(8*t), 14 + int(8*t), 20 + int(13*t), 255))
    return im


def _glow(im, box, color, blur=80, alpha=45):
    glow = Image.new("RGBA", im.size, (0, 0, 0, 0))
    g = ImageDraw.Draw(glow, "RGBA")
    g.ellipse(box, fill=color[:3] + (alpha,))
    glow = glow.filter(ImageFilter.GaussianBlur(blur))
    return Image.alpha_composite(im, glow)



@lru_cache(maxsize=2)
def _calendar_bg(height: int, accent=TEAL, second=PURPLE):
    gradient = Image.new("RGBA", (1, height), (0, 0, 0, 0))
    gd0 = ImageDraw.Draw(gradient, "RGBA")
    for y in range(height):
        t = y / max(1, height - 1)
        gd0.point((0, y), fill=(7 + int(8 * t), 12 + int(8 * t), 25 + int(13 * t), 255))
    im = gradient.resize((W, height), Image.Resampling.BILINEAR)
    glow = Image.new("RGBA", (W, height), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow, "RGBA")
    gd.ellipse((-260, -260, 650, 700), fill=accent[:3] + (48,))
    gd.ellipse((1050, 120, 1860, 930), fill=second[:3] + (42,))
    glow = glow.filter(ImageFilter.GaussianBlur(100))
    im = Image.alpha_composite(im, glow)
    d = ImageDraw.Draw(im, "RGBA")
    pts = []
    for i in range(240):
        t = i / 239 * 6.3
        pts.append((120 + i*5.6 + 80*math.sin(t), height*0.55 + 160*math.sin(t*1.25)))
    d.line(pts, fill=(220, 235, 248, 24), width=72, joint="curve")
    d.line(pts, fill=(3, 7, 15, 210), width=56, joint="curve")
    d.line(pts, fill=accent[:3] + (80,), width=2, joint="curve")
    return im

def render_calendar(rounds, current=""):
    cols, card_w, card_h = 5, 278, 202
    rows = 5
    h = 270 + rows * (card_h + 18) + 80
    im = _calendar_bg(h, TEAL, PURPLE)
    d = ImageDraw.Draw(im, "RGBA")
    sharp(d, (82, 62), "SEASON RACE CALENDAR", F_TITLE, TEXT)
    sharp(d, (86, 139), "25-ROUND CHAMPIONSHIP SCHEDULE", F_SUB, TEAL)
    d.line((82, 184, W-82, 184), fill=GRID, width=2)
    d.rectangle((82, 184, 330, 188), fill=TEAL)
    rounds = rounds[:25]
    for i in range(25):
        x = 82 + (i % cols) * (card_w + 18)
        y = 218 + (i // cols) * (card_h + 18)
        if i >= len(rounds):
            d.rounded_rectangle((x, y, x+card_w, y+card_h), 18, fill=(8,14,27,130), outline=(70,88,115,35), width=1)
            sharp(d, (x+22, y+24), "—", F_BIG, (75,92,115,150))
            continue
        r = rounds[i]
        active = str(r["round"]) == str(current)
        fill = (18, 37, 54, 245) if active else (12, 20, 37, 232)
        outline = TEAL if active else GRID
        d.rounded_rectangle((x, y, x+card_w, y+card_h), 18, fill=fill, outline=outline, width=2)
        try:
            round_no = int(float(r["round"]))
            round_text = f"ROUND {round_no:02d}"
        except (TypeError, ValueError):
            round_text = f"ROUND {str(r['round']).strip()[:4]}"
        sharp(d, (x+20, y+18), round_text, F_HEAD, TEAL if active else MUTED)
        sharp(d, (x+20, y+60), fit(d, r["circuit"], F_BODY_B, card_w-40), F_BODY_B, TEXT)
        sharp(d, (x+20, y+108), "GRAND PRIX", F_TINY, MUTED)
        sharp(d, (x+20, y+138), "CURRENT ROUND" if active else "CHAMPIONSHIP", F_SMALL, PINK if active else (112,130,153,255))
    sharp(d, (82, h-44), "VREEOBOT  •  RACE OPERATIONS  •  SEASON CALENDAR", F_TINY, MUTED)
    return save(im, optimize=False)



def _glass_panel(d, box, radius=24, fill=(18, 28, 45, 150), outline=(255,255,255,70), accent=None, width=2):
    x1,y1,x2,y2=box
    d.rounded_rectangle((x1+2,y1+4,x2+2,y2+4), radius, fill=(0,0,0,70))
    d.rounded_rectangle((x1,y1,x2,y2), radius, fill=fill, outline=outline, width=width)
    d.line((x1+radius, y1+2, x2-radius, y1+2), fill=(255,255,255,38), width=2)
    if accent:
        d.rounded_rectangle((x1+10,y1+10,x1+16,y2-10), 3, fill=accent)

def render_race_center(current, nxt):
    h = 920
    im = _dark(h, (8, 13, 24, 255))
    im = _glow(im, (1040, -180, 1730, 520), RED, 95, 34)
    im = _glow(im, (-250, 300, 600, 1050), BLUE, 110, 26)
    d = ImageDraw.Draw(im, "RGBA")
    d.rectangle((0, 0, W, 190), fill=(8,14,25,205), outline=(255,255,255,35), width=2)
    sharp(d, (78, 38), "RACE CONTROL", F_HEAD, RED)
    sharp(d, (78, 78), "WEEKEND STATUS", F_TITLE, WHITE)
    d.rounded_rectangle((1180, 18, W-18, 172), 28, fill=(214,43,55,170), outline=(255,255,255,85), width=2)
    sharp(d, (1230, 48), "LIVE", F_BIG, WHITE)
    for i, (label, item) in enumerate([("NOW", current), ("NEXT", nxt)]):
        x = 78 + i * 735
        _glass_panel(d, (x, 240, x+680, 720), 24, fill=(235,242,250,150), outline=(255,255,255,135), accent=RED if i == 0 else INK)
        d.rounded_rectangle((x+1, 240, x+679, 292), 22, fill=RED if i == 0 else (24,31,42,205))
        sharp(d, (x+24, 253), label, F_HEAD, WHITE)
        if item:
            try:
                round_no = int(float(item["round"]))
                round_text = f"ROUND {round_no:02d}"
            except (TypeError, ValueError):
                round_text = f"ROUND {item['round']}"
            sharp(d, (x+28, 330), round_text, F_BIG, RED if i == 0 else (28,35,48,255))
            sharp(d, (x+28, 405), fit(d, item["circuit"], F_TITLE, 610), F_TITLE, (28,35,48,255))
            d.line((x+28, 505, x+650, 505), fill=(30,35,42,80), width=2)
            sharp(d, (x+28, 545), "SESSION", F_TINY, (75,85,100,255))
            sharp(d, (x+28, 580), "ON THE GRID" if i == 0 else "UP NEXT", F_BODY_B, RED if i == 0 else (28,35,48,255))
        else:
            sharp(d, (x+28, 360), "NO DATA", F_BIG, (110,116,120,255))
            sharp(d, (x+28, 430), "Set the season calendar first.", F_BODY, (75,85,100,255))
    sharp(d, (78, 795), "TIMING TOWER  /  CHAMPIONSHIP OPERATIONS", F_TINY, INK)
    return save(im)


def render_profile(member, dev, leaderboard=None):
    h = 930
    im = _dark(h, (7, 12, 23, 255))
    d = ImageDraw.Draw(im, "RGBA")
    _grid(d, h, 120)
    accent = TEAL
    name = member["name"]
    sharp(d, (78, 48), "VREEOBOT / PROFILE", F_HEAD, accent)
    sharp(d, (78, 92), fit(d, name.upper(), F_TITLE, 1020), F_TITLE, WHITE)
    sharp(d, (80, 172), "DRIVER DEVELOPMENT TELEMETRY", F_SUB, MUTED)
    d.line((78, 215, 1522, 215), fill=accent, width=4)
    stats = [
        ("AVAILABLE", f"{dev['available_dp']:g} DDP"),
        ("DEV POINT", f"{dev['dev_point']:g}"),
        ("USED", f"{dev['used_dp']:g}"),
    ]
    for i, (label, value) in enumerate(stats):
        x = 78 + i * 485
        d.rounded_rectangle((x, 250, x+450, 390), 22, fill=(18,32,51,255), outline=(255,255,255,70), width=1)
        sharp(d, (x+24, 270), label, F_TINY, MUTED)
        sharp(d, (x+24, 305), value, F_PROFILE_STAT, accent if i != 1 else WHITE)
    items = dev.get("skills", [])
    sharp(d, (78, 450), "DRIVER SKILLS", F_SECTION, accent)
    for i, item in enumerate(items[:8]):
        y = 515 + i * 48
        sharp(d, (82, y), fit(d, item["name"], F_BODY, 560), F_BODY, WHITE)
        sharp(d, (700, y), f"{item['initial']:g}", F_PROFILE_VALUE, MUTED)
        d.rectangle((790, y+10, 1380, y+23), fill=(37,44,53,255))
        ratio = max(0, min(1, float(item["final"] or 0) / 100))
        d.rectangle((790, y+10, 790 + int(590*ratio), y+23), fill=accent)
        sharp(d, (1405, y-3), f"{item['final']:g}", F_PROFILE_VALUE, accent)
    sharp(d, (78, 885), "DRIVER TELEMETRY  /  LIVE DEVELOPMENT DATA", F_TINY, MUTED)
    return save(im)


def _render_team_profile_section(member, dev, items, section, accent, variant):
    # Team profile sengaja dipisah menjadi PREMIO dan ZWEI supaya 16+16
    # telemetry tidak dipaksa masuk satu canvas. Keduanya tetap liquid-glass,
    # tetapi punya visual identity berbeda.
    h = 1080
    base = (7, 12, 23, 255) if variant == "premio" else (10, 9, 24, 255)
    im = _dark(h, base)
    im = _glow(im, (-220, 180, 650, 980), accent, 110, 32)
    im = _glow(im, (1080, -160, 1740, 620), PURPLE if variant == "zwei" else BLUE, 120, 20)
    d = ImageDraw.Draw(im, "RGBA")
    _grid(d, h, 120)

    sharp(d, (78, 48), "VREEOBOT / TEAM PROFILE", F_HEAD, accent)
    sharp(d, (78, 92), fit(d, member["team"].upper(), F_TITLE, 1050), F_TITLE, WHITE)
    sharp(d, (80, 172), section + "  /  DEVELOPMENT TELEMETRY", F_SUB, accent)
    d.line((78, 215, 1522, 215), fill=accent, width=4)

    stats = [
        ("AVAILABLE", f"{dev['available_dp']:g} TDP"),
        ("DEV POINT", f"{dev['dev_point']:g}"),
        ("USED", f"{dev['used_dp']:g}"),
    ]
    for i, (label, value) in enumerate(stats):
        x = 78 + i * 485
        fill = (18,32,51,145) if variant == "premio" else (25,20,49,150)
        _glass_panel(d, (x, 250, x+450, 390), 22, fill=fill, outline=(255,255,255,65), accent=accent, width=1)
        sharp(d, (x+24, 270), label, F_TINY, MUTED)
        sharp(d, (x+24, 305), value, F_PROFILE_STAT, accent if i != 1 else WHITE)

    sharp(d, (78, 440), f"{section} CAR PARTS", F_SECTION, accent)
    if variant == "zwei":
        sharp(d, (1110, 454), "ZWEI / FULL SPEC", F_TINY, MUTED)

    for i, item in enumerate(items[:16]):
        y = 505 + i * 31
        row_fill = (18,32,51,255) if variant == "premio" else (27,22,50,255)
        d.rounded_rectangle((82, y-8, 1518, y+28), 10, fill=row_fill, outline=(255,255,255,55), width=1)
        sharp(d, (100, y), fit(d, item["name"], F_SMALL, 520), F_PROFILE_VALUE, WHITE)
        sharp(d, (690, y), f"{item['initial']:g}", F_PROFILE_VALUE, MUTED)
        d.rectangle((775, y+8, 1345, y+17), fill=(37,44,53,220))
        ratio = max(0, min(1, float(item["final"] or 0) / 100))
        d.rectangle((775, y+8, 775 + int(570*ratio), y+17), fill=accent)
        sharp(d, (1380, y-2), f"{item['final']:g}", F_PROFILE_VALUE, accent)

    footer = "PREMIO / PRIMARY PACKAGE" if variant == "premio" else "ZWEI / SECONDARY PACKAGE • ALL 16 CAR PARTS"
    sharp(d, (78, 1035), footer, F_TINY, MUTED)
    return save(im)


def render_team_profile_premio(member, dev):
    return _render_team_profile_section(member, dev, dev.get("parts", []), "PREMIO", RED, "premio")


def render_team_profile_zwei(member, dev):
    return _render_team_profile_section(member, dev, dev.get("zwei_parts", []), "ZWEI", PURPLE, "zwei")


def render_history(target, rows):
    h = 1160
    im = _dark(h, (11, 17, 30, 255))
    im = _glow(im, (-200, 200, 700, 1100), RED, 120, 24)
    d = ImageDraw.Draw(im, "RGBA")
    d.rounded_rectangle((55, 25, W-55, 145), 26, fill=(20,28,43,175), outline=(255,255,255,65), width=2)
    sharp(d, (80, 32), "DEVELOPMENT LEDGER", F_TITLE, WHITE)
    sharp(d, (1210, 45), "HISTORY", F_HEAD, AMBER)
    sharp(d, (82, 168), fit(d, target.upper(), F_SUB, 900), F_SUB, PINK)
    d.line((82, 214, 1518, 214), fill=RED, width=4)
    for x, label in [(84, "SEASON"), (230, "PERIOD"), (390, "ITEM"), (1010, "CHANGE"), (1210, "VALUE")]:
        sharp(d, (x, 245), label, F_HEAD, INK)
    for i, row in enumerate(rows[:12]):
        y = 292 + i * 61
        d.line((82, y+42, 1518, y+42), fill=(65,69,74,55), width=1)
        if i % 2 == 0:
            d.rounded_rectangle((82, y-10, 1518, y+43), 12, fill=(255,255,255,28), outline=(255,255,255,25), width=1)
        sharp(d, (84, y), row["season"], F_SMALL, INK)
        sharp(d, (230, y), f"P{row['period']}", F_SMALL, RED)
        sharp(d, (390, y), fit(d, row["item"], F_BODY, 570), F_BODY, INK)
        sharp(d, (1010, y), f"+{row['amount']}", F_BODY_B, RED)
        sharp(d, (1210, y), f"{row['before']} → {row['after']}", F_SMALL, (65,72,80,255))
    if not rows:
        sharp(d, (84, 350), "Belum ada riwayat upgrade yang tercatat.", F_BODY, MUTED)
    d.rounded_rectangle((55, h-62, W-55, h-8), 22, fill=(8,14,25,175), outline=(255,255,255,45), width=1)
    sharp(d, (82, h-38), "AUDITABLE DEVELOPMENT RECORD  /  VREEOBOT", F_TINY, WHITE)
    return save(im)


def render_hall(rows):
    h = 1080
    im = _dark(h, (13, 10, 25, 255))
    im = _glow(im, (40, -180, 850, 700), PURPLE, 120, 30)
    im = _glow(im, (850, 180, 1700, 1050), AMBER, 130, 20)
    d = ImageDraw.Draw(im, "RGBA")
    for x in range(0, W, 160):
        d.line((x, 0, x+80, h), fill=(120, 65, 50, 24), width=4)
    sharp(d, (82, 52), "CHAMPIONS GALLERY", F_TITLE, WHITE)
    sharp(d, (86, 130), "HALL OF FAME  /  SEASON CHAMPIONS", F_SUB, AMBER)
    d.line((82, 182, 1518, 182), fill=AMBER, width=4)
    champions = [r for r in rows if r["rank"] == 1]
    teams = [r for r in champions if r["type"] == "TEAM"]
    drivers = [r for r in champions if r["type"] == "DRIVER"]
    for x, title, data, accent in [(82, "TEAM CHAMPIONS", teams, AMBER), (818, "DRIVER CHAMPIONS", drivers, BLUE)]:
        _glass_panel(d, (x, 225, x+700, 930), 28, fill=(38,28,48,145), outline=accent[:3]+(120,), accent=accent, width=2)
        sharp(d, (x+30, 255), title, F_SECTION, accent)
        for i, row in enumerate(data[:8]):
            y = 330 + i * 72
            d.ellipse((x+28, y, x+74, y+46), fill=accent)
            sharp(d, (x+41, y+11), str(i+1), F_HEAD, INK)
            label = row["team"] if row["type"] == "TEAM" else row["driver"]
            sharp(d, (x+98, y+4), fit(d, label, F_BODY_B, 410), F_BODY_B, WHITE)
            if row["type"] == "DRIVER":
                sharp(d, (x+98, y+36), fit(d, row["team"], F_TINY, 410), F_TINY, MUTED)
            sharp(d, (x+570, y+12), f"{row['total']:g}", F_SMALL, accent)
        if not data:
            sharp(d, (x+30, 340), "Belum ada champion.", F_BODY, MUTED)
    sharp(d, (82, 1000), "ARCHIVE VAULT  /  MANUAL + AUTO SEASON RECORDS", F_TINY, MUTED)
    return save(im)


def render_control(cfg, calendar_count, history_count, audit_count):
    h = 900
    im = _dark(h, (6, 15, 19, 255))
    im = _glow(im, (-300, 100, 700, 900), GREEN, 120, 28)
    d = ImageDraw.Draw(im, "RGBA")
    _grid(d, h, 54)
    d.rounded_rectangle((55, 35, 1545, 845), 30, fill=(8,30,29,125), outline=(180,255,220,75), width=2)
    sharp(d, (85, 65), "FIA // CONTROL CONSOLE", F_TITLE, GREEN)
    sharp(d, (88, 135), "ADMIN OPERATIONS TERMINAL", F_SUB, WHITE)
    cards = [
        ("SEASON", str(cfg["season"])), ("BALANCING", "OPEN" if cfg["open"] else "CLOSED"),
        ("PERIOD", str(cfg["period"])), ("PREMIO CAP", f"{cfg['premio_team_cap']:g} TDP"),
        ("ZWEI CAP", f"{cfg['zwei_team_cap']:g} TDP"), ("DRIVER CAP", f"{cfg['driver_cap']:g} DDP"),
        ("CALENDAR", f"{calendar_count} ROUNDS"),
    ]
    for i, (label, value) in enumerate(cards):
        x = 88 + (i % 3) * 490
        y = 215 + (i // 3) * 230
        _glass_panel(d, (x, y, x+450, y+190), 20, fill=(10,36,34,135), outline=(180,255,220,55), accent=GREEN, width=1)
        sharp(d, (x+24, y+25), f"> {label}", F_HEAD, MUTED)
        sharp(d, (x+24, y+75), value, F_BIG, GREEN if label != "BALANCING" or cfg["open"] else RED)
    sharp(d, (88, 710), f"> HISTORY {history_count}   > AUDIT EVENTS {audit_count}", F_SMALL, GREEN)
    sharp(d, (88, 770), "> STATUS: READY", F_HEAD, GREEN)
    return save(im)


def render_audit(rows):
    h = 1220
    im = _dark(h, (7, 13, 27, 255))
    im = _glow(im, (-260, 160, 650, 1050), BLUE, 110, 34)
    im = _glow(im, (1000, 100, 1750, 850), TEAL, 120, 18)
    im = _glow(im, (-240, 260, 650, 1100), BLUE, 100, 40)
    d = ImageDraw.Draw(im, "RGBA")
    sharp(d, (82, 55), "SECURITY TRACE", F_TITLE, WHITE)
    sharp(d, (86, 132), "DEVELOPMENT AUDIT / EVENT STREAM", F_SUB, BLUE)
    d.line((84, 188, 1518, 188), fill=BLUE, width=4)
    d.line((205, 250, 205, 1070), fill=(150,210,255,100), width=3)
    for i, row in enumerate(rows[:16]):
        y = 255 + i * 50
        d.ellipse((191, y+8, 219, y+36), fill=BLUE if i < 3 else (62,145,255,90))
        sharp(d, (95, y), row["timestamp"][5:16], F_TINY, MUTED)
        sharp(d, (245, y), fit(d, row["action"], F_HEAD, 250), F_HEAD, BLUE)
        sharp(d, (515, y), fit(d, row["actor"], F_SMALL, 220), F_SMALL, WHITE)
        sharp(d, (760, y), fit(d, row["target"], F_SMALL, 280), F_SMALL, TEAL)
        sharp(d, (1070, y), fit(d, row["details"], F_SMALL, 430), F_SMALL, WHITE)
    if not rows:
        sharp(d, (95, 300), "Belum ada event audit.", F_BODY, MUTED)
    sharp(d, (82, 1150), "SECURITY TRACE  /  READ-ONLY AUDIT STREAM", F_TINY, MUTED)
    return save(im)
