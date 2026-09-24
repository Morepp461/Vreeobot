from __future__ import annotations

import io
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

FONT_DIR = Path(__file__).resolve().parent / "assets" / "fonts"
W = 1600
TEXT = (238, 242, 247, 255)
MUTED = (151, 164, 180, 255)
WHITE = (255, 255, 255, 255)
INK = (18, 22, 28, 255)
CYAN = (58, 214, 218, 255)
VIOLET = (132, 103, 235, 255)
PINK = (241, 77, 151, 255)
LIME = (173, 224, 91, 255)
ORANGE = (244, 151, 63, 255)
GOLD = (235, 191, 79, 255)
RED = (222, 64, 73, 255)
BLUE = (78, 144, 235, 255)
NAVY = (7, 12, 23, 255)
PANEL = (15, 22, 35, 238)
PANEL2 = (23, 32, 48, 242)
LINE = (124, 145, 169, 92)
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
F_SUB = font(23, True)
F_SECTION = font(29, True)
F_HEAD = font(20, True)
F_BODY = font(23)
F_BODY_B = font(24, True)
F_SMALL = font(17)
F_BIG = font(40, True)
F_TINY = font(15, True)


def sharp(draw, xy, text, f, fill=TEXT):
    draw.text(xy, str(text), font=f, fill=fill, stroke_width=STROKE, stroke_fill=fill)


def fit(draw, text, f, width):
    text = str(text)
    if draw.textbbox((0, 0), text, font=f)[2] <= width:
        return text
    while text and draw.textbbox((0, 0), text + "…", font=f)[2] > width:
        text = text[:-1]
    return (text.rstrip() + "…") if text else "…"


def save(im):
    out = io.BytesIO()
    im.convert("RGB").save(out, "PNG", optimize=True)
    out.seek(0)
    return out


def round_label(value) -> str:
    try:
        return f"{int(float(value)):02d}"
    except (TypeError, ValueError):
        return str(value).strip()[:4] or "—"


def _grid(draw, step=80, fill=(255, 255, 255, 14)):
    for x in range(0, W, step):
        draw.line((x, 0, x, 2000), fill=fill, width=1)
    for y in range(0, 2000, step):
        draw.line((0, y, W, y), fill=fill, width=1)


def _radial_bg(height, base, glow_a, glow_b):
    im = Image.new("RGBA", (W, height), base)
    glow = Image.new("RGBA", (W, height), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow, "RGBA")
    gd.ellipse((-320, -260, 650, 680), fill=glow_a[:3] + (70,))
    gd.ellipse((1050, 150, 1900, 980), fill=glow_b[:3] + (58,))
    glow = glow.filter(ImageFilter.GaussianBlur(120))
    return Image.alpha_composite(im, glow)


def _top_tag(draw, text, accent, x=82, y=34):
    draw.rounded_rectangle((x, y, x + 250, y + 34), 17, fill=(255, 255, 255, 18), outline=accent, width=1)
    sharp(draw, (x + 16, y + 8), text, F_TINY, accent)


def _header(draw, title, subtitle, accent, y=86):
    sharp(draw, (82, y), title, F_TITLE, TEXT)
    sharp(draw, (86, y + 76), subtitle, F_SUB, accent)
    draw.line((82, y + 121, W - 82, y + 121), fill=LINE, width=2)
    draw.rectangle((82, y + 121, 340, y + 125), fill=accent)


def render_calendar(rounds, current=""):
    # DESIGN: pit-wall board / warm amber paper on graphite.
    cols, card_w, card_h = 5, 278, 194
    h = 1290
    im = Image.new("RGBA", (W, h), (28, 31, 34, 255))
    d = ImageDraw.Draw(im, "RGBA")
    for y in range(h):
        shade = 28 + int(10 * y / h)
        d.line((0, y, W, y), fill=(shade, shade + 2, shade + 5, 255))
    _grid(d, 64, (255, 255, 255, 8))
    d.rectangle((0, 0, W, 18), fill=ORANGE)
    d.rectangle((0, h - 15, W, h), fill=(10, 12, 14, 255))
    _top_tag(d, "RACE CONTROL / 25", ORANGE)
    _header(d, "SEASON CALENDAR", "CHAMPIONSHIP BOARD • 25 ROUND CAPACITY", ORANGE, 86)
    rounds = rounds[:25]
    for i in range(25):
        x = 82 + (i % cols) * (card_w + 18)
        y = 235 + (i // cols) * (card_h + 18)
        if i >= len(rounds):
            d.rounded_rectangle((x, y, x + card_w, y + card_h), 12, fill=(18, 20, 22, 180), outline=(105, 112, 119, 55), width=1)
            sharp(d, (x + 22, y + 26), f"{i + 1:02d}", F_BIG, (92, 99, 106, 150))
            sharp(d, (x + 22, y + 90), "UNSCHEDULED", F_SMALL, (105, 112, 119, 150))
            continue
        r = rounds[i]
        active = str(r["round"]) == str(current)
        fill = (57, 43, 26, 245) if active else (35, 39, 43, 245)
        outline = ORANGE if active else (116, 123, 130, 90)
        d.rounded_rectangle((x, y, x + card_w, y + card_h), 12, fill=fill, outline=outline, width=2)
        d.rectangle((x, y, x + 8, y + card_h), fill=ORANGE if active else (82, 89, 96, 120))
        sharp(d, (x + 22, y + 17), f"ROUND {round_label(r['round'])}", F_HEAD, ORANGE if active else MUTED)
        sharp(d, (x + 22, y + 57), fit(d, r["circuit"], F_BODY_B, card_w - 44), F_BODY_B, TEXT)
        sharp(d, (x + 22, y + 111), "ON THE GRID" if active else "CHAMPIONSHIP", F_TINY, ORANGE if active else MUTED)
        sharp(d, (x + 22, y + 139), "CURRENT" if active else f"R{round_label(r['round'])}", F_SMALL, TEXT if active else (190, 195, 200, 255))
    sharp(d, (82, h - 55), "VREEOBOT • RACE OPERATIONS • PIT WALL EDITION", F_TINY, MUTED)
    return save(im)


def render_race_center(current, nxt):
    # DESIGN: split-screen night telemetry, intentionally unrelated to calendar board.
    h = 920
    im = Image.new("RGBA", (W, h), (5, 10, 22, 255))
    d = ImageDraw.Draw(im, "RGBA")
    for x in range(0, W, 20):
        d.line((x, 0, x - 500, h), fill=(78, 144, 235, 15), width=2)
    for i in range(9):
        y = 150 + i * 85
        d.line((0, y, W, y), fill=(58, 214, 218, 12), width=1)
    _top_tag(d, "LIVE / TELEMETRY", CYAN)
    _header(d, "RACE WEEKEND", "LIVE GRID • NEXT TARGET • SESSION STATUS", CYAN, 86)

    panels = [(72, 250, 760, 735, "CURRENT", current, CYAN), (840, 250, 1528, 735, "NEXT", nxt, VIOLET)]
    for x1, y1, x2, y2, label, item, accent in panels:
        d.rounded_rectangle((x1, y1, x2, y2), 24, fill=(9, 18, 34, 238), outline=accent, width=2)
        d.rectangle((x1 + 1, y1 + 1, x1 + 12, y2 - 1), fill=accent)
        sharp(d, (x1 + 34, y1 + 28), label, F_HEAD, accent)
        if item:
            sharp(d, (x1 + 34, y1 + 94), f"R{round_label(item['round'])}", F_BIG, TEXT)
            sharp(d, (x1 + 34, y1 + 160), fit(d, item["circuit"], F_TITLE, x2 - x1 - 68), F_TITLE, TEXT)
            d.line((x1 + 34, y1 + 255, x2 - 34, y1 + 255), fill=LINE, width=2)
            sharp(d, (x1 + 34, y1 + 292), "STATUS", F_TINY, MUTED)
            sharp(d, (x1 + 34, y1 + 328), "ON THE GRID" if label == "CURRENT" else "UP NEXT", F_BODY_B, accent)
            for n in range(4):
                yy = y1 + 395 + n * 42
                d.line((x1 + 34, yy, x2 - 34, yy), fill=(90, 110, 135, 35), width=1)
            sharp(d, (x1 + 34, y2 - 60), "RACE CONTROL FEED", F_TINY, MUTED)
        else:
            sharp(d, (x1 + 34, y1 + 170), "NO DATA", F_BIG, MUTED)
            sharp(d, (x1 + 34, y1 + 245), "Set the season calendar first.", F_BODY, MUTED)
    sharp(d, (72, 785), "VREEOBOT • RACE CONTROL • NIGHT TELEMETRY", F_TINY, MUTED)
    return save(im)


def render_profile(member, dev, leaderboard=None):
    # DESIGN: technical driver/team dossier / blueprint.
    h = 1110
    im = Image.new("RGBA", (W, h), (232, 235, 231, 255))
    d = ImageDraw.Draw(im, "RGBA")
    _grid(d, 52, (27, 37, 43, 15))
    d.rectangle((0, 0, W, 18), fill=LIME)
    d.rectangle((0, h - 18, W, h), fill=(27, 37, 43, 255))
    name = member["name"] if member["category"].strip().lower() == "driver" else member["team"]
    subtitle = "DRIVER DOSSIER" if member["category"].strip().lower() == "driver" else "TEAM DOSSIER"
    _top_tag(d, "TECHNICAL FILE", (35, 72, 83, 255))
    sharp(d, (82, 82), name.upper(), F_TITLE, (23, 30, 36, 255))
    sharp(d, (86, 157), "VREEOBOT • " + subtitle, F_SUB, (35, 72, 83, 255))
    d.line((82, 202, W - 82, 202), fill=(35, 72, 83, 90), width=2)

    cards = [
        ("AVAILABLE", f"{dev['available_dp']:g} " + ("DDP" if "skills" in dev else "TDP")),
        ("DEV POINT", f"{dev['dev_point']:g}"),
        ("USED", f"{dev['used_dp']:g}"),
    ]
    for i, (label, value) in enumerate(cards):
        x = 82 + i * 485
        d.rounded_rectangle((x, 235, x + 440, 405), 10, fill=(247, 248, 245, 235), outline=(35, 72, 83, 55), width=2)
        sharp(d, (x + 26, 262), label, F_TINY, (82, 100, 109, 255))
        sharp(d, (x + 26, 304), value, F_BIG, LIME if i == 0 else (23, 30, 36, 255))
    d.rounded_rectangle((82, 445, 1518, 965), 10, fill=(247, 248, 245, 245), outline=(35, 72, 83, 70), width=2)
    items = dev.get("skills", dev.get("parts", []))
    sharp(d, (116, 480), "TECHNICAL READOUT", F_SECTION, (35, 72, 83, 255))
    for i, item in enumerate(items[:8]):
        col, row = i // 4, i % 4
        x, y = 116 + col * 680, 548 + row * 92
        sharp(d, (x, y), fit(d, item["name"], F_BODY, 420), F_BODY, (23, 30, 36, 255))
        sharp(d, (x + 455, y + 2), f"{item['initial']:g}", F_SMALL, (90, 106, 114, 255))
        sharp(d, (x + 535, y - 2), f"→ {item['final']:g}", F_BODY_B, (35, 72, 83, 255))
        d.line((x, y + 43, x + 615, y + 43), fill=(35, 72, 83, 42), width=1)
    sharp(d, (82, 1038), "VREEOBOT • ENGINEERING DOSSIER • READ ONLY", F_TINY, (82, 100, 109, 255))
    return save(im)


def render_history(target, rows):
    # DESIGN: amber terminal / audit ledger.
    h = 1160
    im = Image.new("RGBA", (W, h), (12, 14, 15, 255))
    d = ImageDraw.Draw(im, "RGBA")
    _grid(d, 42, (244, 151, 63, 8))
    for y in range(210, h, 90):
        d.line((70, y, W - 70, y), fill=(244, 151, 63, 22), width=1)
    _top_tag(d, "LEDGER / READ ONLY", ORANGE)
    sharp(d, (82, 84), "DEVELOPMENT HISTORY", F_TITLE, TEXT)
    sharp(d, (86, 160), fit(d, target.upper(), F_SUB, 1000), F_SUB, ORANGE)
    d.line((82, 204, W - 82, 204), fill=ORANGE, width=2)
    d.rounded_rectangle((74, 232, 1526, 1025), 8, fill=(18, 20, 20, 245), outline=(244, 151, 63, 80), width=2)
    cols = [(110, "SEASON"), (255, "PERIOD"), (370, "ITEM"), (1000, "CHANGE"), (1190, "VALUE")]
    for x, label in cols:
        sharp(d, (x, 265), label, F_HEAD, ORANGE)
    for i, row in enumerate(rows[:12]):
        y = 318 + i * 56
        if i % 2 == 0:
            d.rectangle((92, y - 9, 1508, y + 39), fill=(31, 28, 24, 220))
        sharp(d, (110, y), row["season"], F_SMALL, MUTED)
        sharp(d, (255, y), f"P{row['period']}", F_SMALL, ORANGE)
        sharp(d, (370, y), fit(d, row["item"], F_BODY, 580), F_BODY, TEXT)
        sharp(d, (1000, y), f"+{row['amount']}", F_BODY_B, ORANGE)
        sharp(d, (1190, y), f"{row['before']} → {row['after']}", F_SMALL, LIME)
    if not rows:
        sharp(d, (110, 370), "Belum ada riwayat upgrade yang tercatat.", F_BODY, MUTED)
    sharp(d, (82, 1090), "VREEOBOT • DEVELOPMENT LEDGER • TIMESTAMPED EVENTS", F_TINY, MUTED)
    return save(im)


def render_hall(rows):
    # DESIGN: championship museum / dark marble + gold trophy vault.
    h = 1080
    im = Image.new("RGBA", (W, h), (21, 20, 18, 255))
    d = ImageDraw.Draw(im, "RGBA")
    for i in range(12):
        d.line((i * 180, 0, i * 180 - 420, h), fill=(235, 191, 79, 10), width=10)
    d.ellipse((560, -250, 1040, 350), fill=(235, 191, 79, 22))
    _top_tag(d, "ARCHIVE VAULT", GOLD)
    _header(d, "HALL OF FAME", "CHAMPIONSHIP RECORDS • SEASON ARCHIVE", GOLD, 86)

    # Stylized trophy emblem.
    d.ellipse((728, 185, 872, 330), outline=GOLD, width=4)
    d.arc((680, 200, 760, 330), 70, 285, fill=GOLD, width=5)
    d.arc((840, 200, 920, 330), 255, 110, fill=GOLD, width=5)
    d.rectangle((770, 300, 830, 355), fill=GOLD)
    d.rectangle((715, 352, 885, 370), fill=GOLD)

    teams = [r for r in rows if r["type"] == "TEAM" and r["rank"] == 1]
    drivers = [r for r in rows if r["type"] == "DRIVER" and r["rank"] == 1]
    for x, title, data, accent in [
        (82, "TEAM CHAMPIONS", teams, GOLD),
        (810, "DRIVER CHAMPIONS", drivers, CYAN),
    ]:
        d.rounded_rectangle((x, 405, x + 708, 900), 18, fill=(13, 14, 15, 245), outline=accent, width=2)
        sharp(d, (x + 32, 438), title, F_SECTION, accent)
        for i, row in enumerate(data[-6:][::-1]):
            y = 510 + i * 60
            d.line((x + 30, y + 42, x + 678, y + 42), fill=(150, 150, 145, 32), width=1)
            sharp(d, (x + 32, y), f"S{row['season']}", F_HEAD, MUTED)
            label = row["team"] if row["type"] == "TEAM" else row["driver"]
            sharp(d, (x + 150, y), fit(d, label, F_BODY_B, 400), F_BODY_B, TEXT)
            sharp(d, (x + 590, y), f"{row['total']:g}", F_SMALL, accent)
    if not teams and not drivers:
        sharp(d, (120, 500), "Belum ada season yang diarsipkan.", F_BODY, MUTED)
    sharp(d, (82, 1000), "VREEOBOT • ARCHIVE VAULT • FIA RECORD ROOM", F_TINY, MUTED)
    return save(im)


def render_control(cfg, calendar_count, history_count, audit_count):
    # DESIGN: red/black operations console.
    h = 900
    im = Image.new("RGBA", (W, h), (16, 10, 12, 255))
    d = ImageDraw.Draw(im, "RGBA")
    for y in range(0, h, 6):
        d.line((0, y, W, y), fill=(255, 255, 255, 5), width=1)
    d.rectangle((0, 0, 18, h), fill=RED)
    _top_tag(d, "ADMIN / FIA", RED)
    _header(d, "CONTROL CENTER", "SEASON OPERATIONS • PRIVILEGED VIEW", RED, 86)
    cards = [
        ("SEASON", str(cfg["season"]), GOLD),
        ("BALANCING", "OPEN" if cfg["open"] else "CLOSED", LIME if cfg["open"] else RED),
        ("PERIOD", str(cfg["period"]), CYAN),
        ("TEAM CAP", f"{cfg['team_cap']:g} TDP", VIOLET),
        ("DRIVER CAP", f"{cfg['driver_cap']:g} DDP", PINK),
        ("CALENDAR", f"{calendar_count} ROUNDS", ORANGE),
    ]
    for i, (label, value, accent) in enumerate(cards):
        x = 82 + (i % 3) * 495
        y = 230 + (i // 3) * 230
        d.rectangle((x, y, x + 455, y + 195), fill=(25, 18, 21, 245), outline=accent, width=2)
        d.rectangle((x + 18, y + 18, x + 25, y + 177), fill=accent)
        sharp(d, (x + 45, y + 30), label, F_HEAD, MUTED)
        sharp(d, (x + 45, y + 80), value, F_BIG, accent)
    sharp(d, (82, 735), f"HISTORY {history_count:03d}   •   AUDIT {audit_count:03d}", F_SMALL, MUTED)
    return save(im)


def render_audit(rows):
    # DESIGN: incident board / crimson security trace.
    h = 1220
    im = Image.new("RGBA", (W, h), (25, 9, 13, 255))
    d = ImageDraw.Draw(im, "RGBA")
    for i in range(8):
        d.polygon([(0, i * 170), (W, i * 170 - 90), (W, i * 170 - 35), (0, i * 170 + 55)], fill=(222, 64, 73, 9))
    _top_tag(d, "SECURITY / TRACE", RED)
    _header(d, "DEVELOPMENT AUDIT", "CHANGE TRACE • SECURITY LOG • READ ONLY", RED, 86)
    d.rounded_rectangle((72, 232, 1528, 1085), 10, fill=(16, 12, 15, 248), outline=RED, width=2)
    headers = [(110, "TIME"), (285, "ACTOR"), (540, "TARGET"), (835, "ACTION"), (1085, "DETAILS")]
    for x, label in headers:
        sharp(d, (x, 265), label, F_HEAD, RED)
    for i, row in enumerate(rows[:16]):
        y = 320 + i * 48
        if i % 2 == 0:
            d.rectangle((92, y - 7, 1508, y + 36), fill=(38, 18, 23, 220))
        sharp(d, (110, y), row["timestamp"][5:16], F_TINY, MUTED)
        sharp(d, (285, y), fit(d, row["actor"], F_SMALL, 220), F_SMALL, TEXT)
        sharp(d, (540, y), fit(d, row["target"], F_SMALL, 260), F_SMALL, CYAN)
        sharp(d, (835, y), fit(d, row["action"], F_TINY, 220), F_TINY, RED)
        sharp(d, (1085, y), fit(d, row["details"], F_SMALL, 380), F_SMALL, TEXT)
    if not rows:
        sharp(d, (110, 380), "Belum ada event audit.", F_BODY, MUTED)
    sharp(d, (82, 1150), "VREEOBOT • SECURITY TRACE • IMMUTABLE-STYLE VIEW", F_TINY, MUTED)
    return save(im)
