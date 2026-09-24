import asyncio
import io
import math
from pathlib import Path

import discord
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from discord import app_commands
from discord.ext import commands

from sheets import get_leaderboard_data, is_admin_member


FONT_DIR = Path(__file__).resolve().parent.parent / "assets" / "fonts"

WIDTH = 1600
MARGIN_X = 86
TABLE_W = WIDTH - (MARGIN_X * 2)
TITLE_H = 190
SECTION_GAP = 28
SECTION_HEADER_H = 70
COLUMN_HEADER_H = 54
ROW_H = 50

PANEL = (8, 12, 18, 225)
PANEL_ALT = (14, 19, 27, 225)
GRID = (108, 119, 132, 110)
TEXT = (242, 245, 248, 255)
MUTED = (170, 180, 191, 255)
RED = (218, 25, 35, 255)
GOLD = (244, 190, 58, 255)
SILVER = (190, 201, 214, 255)
BRONZE = (214, 135, 87, 255)


def _font(name: str, size: int):
    path = FONT_DIR / name
    if path.exists():
        return ImageFont.truetype(str(path), size)
    return ImageFont.load_default()


FONT_TITLE = _font("Philosopher-BoldItalic.ttf", 58)
FONT_SUBTITLE = _font("Philosopher-BoldItalic.ttf", 24)
FONT_SECTION = _font("Philosopher-BoldItalic.ttf", 31)
FONT_HEADER = _font("Philosopher-BoldItalic.ttf", 21)
FONT_BODY = _font("Philosopher-BoldItalic.ttf", 22)
FONT_BODY_BOLD = _font("Philosopher-BoldItalic.ttf", 23)
FONT_RANK = _font("Philosopher-BoldItalic.ttf", 25)
FONT_SCORE = _font("Philosopher-BoldItalic.ttf", 30)
FONT_FOOTER = _font("Philosopher-BoldItalic.ttf", 17)
TEXT_STROKE = 1


def _sharp_text(draw, xy, text, font, fill):
    draw.text(
        xy,
        text,
        font=font,
        fill=fill,
        stroke_width=TEXT_STROKE,
        stroke_fill=fill,
    )



def _fmt(value):
    value = float(value)
    return str(int(value)) if value.is_integer() else f"{value:g}"


def _fit_text(draw, text: str, font, max_width: int) -> str:
    text = str(text)
    if draw.textbbox((0, 0), text, font=font)[2] <= max_width:
        return text
    suffix = "…"
    while text and draw.textbbox((0, 0), text + suffix, font=font)[2] > max_width:
        text = text[:-1]
    return (text.rstrip() + suffix) if text else suffix


def _right_text(draw, text, x, y, font, fill):
    bbox = draw.textbbox((0, 0), text, font=font)
    _sharp_text(draw, (x - (bbox[2] - bbox[0]), y), text, font, fill)


def _rank_fill(rank: int):
    return {1: GOLD, 2: SILVER, 3: BRONZE}.get(rank, TEXT)


def _draw_top_accent(draw):
    draw.rectangle((0, 0, WIDTH, 8), fill=RED)
    draw.rectangle((0, 8, WIDTH, 12), fill=GOLD)
    for i in range(5):
        x = 48 + i * 24
        draw.polygon(
            [(x, 36), (x + 12, 36), (x + 42, 4), (x + 30, 4)],
            fill=(235, 35, 45, 230),
        )


def _draw_title(draw):
    x = MARGIN_X
    y = 34
    _sharp_text(draw, (x, y), "DEVELOPMENT CHAMPIONSHIP", FONT_TITLE, TEXT)
    _sharp_text(draw, (x + 4, y + 73), "F1-STYLE TEAM & DRIVER STANDINGS", FONT_SUBTITLE, GOLD)
    draw.line(
        (x, y + 108, WIDTH - MARGIN_X, y + 108),
        fill=(180, 190, 202, 95),
        width=2,
    )
    draw.rectangle((x, y + 108, x + 185, y + 112), fill=RED)


def _draw_section(draw, y, title, rows, kind):
    panel_h = SECTION_HEADER_H + COLUMN_HEADER_H + ROW_H * len(rows)
    x1, x2 = MARGIN_X, WIDTH - MARGIN_X
    draw.rounded_rectangle(
        (x1, y, x2, y + panel_h),
        radius=18,
        fill=PANEL,
        outline=(180, 190, 202, 80),
        width=2,
    )
    draw.rectangle((x1, y, x1 + 7, y + panel_h), fill=RED)
    _sharp_text(draw, (x1 + 30, y + 19), title, FONT_SECTION, TEXT)
    _sharp_text(draw, (x2 - 210, y + 25), "TOTAL UPGRADE", FONT_HEADER, MUTED)

    header_y = y + SECTION_HEADER_H
    draw.rectangle(
        (x1 + 1, header_y, x2 - 1, header_y + COLUMN_HEADER_H),
        fill=(23, 31, 43, 235),
    )
    draw.line(
        (x1 + 1, header_y + COLUMN_HEADER_H, x2 - 1, header_y + COLUMN_HEADER_H),
        fill=GRID,
        width=1,
    )

    if kind == "team":
        rank_x, team_x, score_x = x1 + 30, x1 + 125, x2 - 35
        _sharp_text(draw, (rank_x, header_y + 15), "#", FONT_HEADER, MUTED)
        _sharp_text(draw, (team_x, header_y + 15), "TEAM", FONT_HEADER, MUTED)
    else:
        rank_x, team_x, driver_x, score_x = x1 + 30, x1 + 125, x1 + 650, x2 - 35
        _sharp_text(draw, (rank_x, header_y + 15), "#", FONT_HEADER, MUTED)
        _sharp_text(draw, (team_x, header_y + 15), "TEAM", FONT_HEADER, MUTED)
        _sharp_text(draw, (driver_x, header_y + 15), "DRIVER", FONT_HEADER, MUTED)

    for i, item in enumerate(rows, start=1):
        row_y = header_y + COLUMN_HEADER_H + (i - 1) * ROW_H
        if i % 2 == 0:
            draw.rectangle((x1 + 1, row_y, x2 - 1, row_y + ROW_H), fill=PANEL_ALT)
        draw.line((x1 + 20, row_y + ROW_H, x2 - 20, row_y + ROW_H), fill=GRID, width=1)

        rank = f"{i:02d}"
        _sharp_text(draw, (rank_x, row_y + 11), rank, FONT_RANK, _rank_fill(i))

        if kind == "team":
            team = _fit_text(draw, item["team"], FONT_BODY_BOLD, score_x - team_x - 170)
            _sharp_text(draw, (team_x, row_y + 12), team, FONT_BODY_BOLD, TEXT)
        else:
            team = _fit_text(draw, item["team"], FONT_BODY, driver_x - team_x - 28)
            driver = _fit_text(draw, item["driver"], FONT_BODY_BOLD, score_x - driver_x - 160)
            _sharp_text(draw, (team_x, row_y + 13), team, FONT_BODY, MUTED)
            _sharp_text(draw, (driver_x, row_y + 12), driver, FONT_BODY_BOLD, TEXT)

        total = _fmt(item["total_upgrade"])
        _right_text(draw, total, score_x - 30, row_y + 7, FONT_SCORE, _rank_fill(i))
        _sharp_text(draw, (score_x - 24, row_y + 18), "UP", FONT_HEADER, MUTED)

    return y + panel_h


def _build_racing_background(height: int) -> Image.Image:
    image = Image.new("RGBA", (WIDTH, height), (4, 6, 10, 255))
    draw = ImageDraw.Draw(image, "RGBA")
    for y in range(height):
        t = y / max(1, height - 1)
        r = int(12 - 8 * t)
        g = int(18 - 11 * t)
        b = int(29 - 16 * t)
        horizon = max(0.0, 1.0 - abs(y - height * 0.22) / (height * 0.5))
        glow = int(5 * horizon)
        draw.line((0, y, WIDTH, y), fill=(r + glow, g + glow, b + glow, 255))

    lights = Image.new("RGBA", (WIDTH, height), (0, 0, 0, 0))
    ld = ImageDraw.Draw(lights, "RGBA")
    ld.ellipse((WIDTH - 760, -180, WIDTH + 100, 620), fill=(218, 25, 35, 45))
    ld.ellipse((WIDTH - 1050, 80, WIDTH - 80, 850), fill=(42, 88, 145, 25))
    lights = lights.filter(ImageFilter.GaussianBlur(85))
    image = Image.alpha_composite(image, lights)

    draw = ImageDraw.Draw(image, "RGBA")
    for i in range(24):
        x = 45 + i * 69
        radius = 2 + i % 3
        draw.ellipse((x-radius, 184-radius, x+radius, 184+radius), fill=(235, 239, 244, 105))
        draw.line((x, 190, x-20, 285), fill=(210, 218, 230, 22), width=2)

    points = []
    for i in range(260):
        t = i / 259 * 6.15
        points.append((1110 + 420 * math.cos(t) + 105 * math.cos(3*t),
                       520 + 235 * math.sin(t) + 65 * math.sin(2*t)))
    draw.line(points, fill=(240, 244, 248, 30), width=138, joint="curve")
    draw.line(points, fill=(12, 16, 22, 250), width=112, joint="curve")
    draw.line(points, fill=(55, 62, 73, 220), width=82, joint="curve")
    draw.line(points, fill=(6, 9, 13, 255), width=70, joint="curve")
    draw.line(points, fill=(225, 229, 235, 110), width=3, joint="curve")
    edge = points[18:-18:4]
    draw.line(edge, fill=(218, 25, 35, 125), width=7, joint="curve")
    draw.line(edge, fill=(244, 190, 58, 70), width=2, joint="curve")

    for i in range(9):
        x = 80 + i * 190
        draw.line((x, 30, x - 520, height), fill=(218, 25, 35, 34), width=24)
    for i in range(7):
        x = 180 + i * 245
        draw.line((x, 70, x - 470, height), fill=(244, 190, 58, 20), width=8)

    plate = Image.new("RGBA", (WIDTH, height), (0, 0, 0, 0))
    pd = ImageDraw.Draw(plate, "RGBA")
    pd.rounded_rectangle((58, 24, 1115, 166), 26, fill=(8, 12, 19, 150), outline=(255, 255, 255, 30), width=2)
    plate = plate.filter(ImageFilter.GaussianBlur(0.4))
    image = Image.alpha_composite(image, plate)
    draw = ImageDraw.Draw(image, "RGBA")

    cx, cy = 1240, 112
    shadow = Image.new("RGBA", (WIDTH, height), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow, "RGBA")
    sd.ellipse((cx-270, cy+18, cx+250, cy+100), fill=(0, 0, 0, 165))
    shadow = shadow.filter(ImageFilter.GaussianBlur(18))
    image = Image.alpha_composite(image, shadow)
    draw = ImageDraw.Draw(image, "RGBA")
    draw.polygon([(cx-225,cy+10),(cx-120,cy-26),(cx-54,cy-62),(cx+62,cy-56),
                  (cx+132,cy-22),(cx+238,cy+4),(cx+170,cy+19),(cx-205,cy+22)],
                 fill=(38,43,51,245), outline=(150,158,169,100))
    draw.polygon([(cx-70,cy-55),(cx+55,cy-51),(cx+103,cy-27),(cx-35,cy-30)],
                 fill=(8,11,16,250))
    draw.polygon([(cx-180,cy+8),(cx-42,cy-2),(cx+160,cy+6),(cx+225,cy+10),
                  (cx+120,cy+17),(cx-205,cy+17)], fill=(205,24,34,220))
    draw.line((cx-190,cy+3,cx+195,cy+9), fill=(246,190,58,155), width=3)
    for wx in (cx-165, cx+145):
        draw.ellipse((wx-34,cy+8,wx+34,cy+76), fill=(2,3,5,250))
        draw.ellipse((wx-20,cy+22,wx+20,cy+62), fill=(51,57,66,240))
        draw.ellipse((wx-10,cy+31,wx+10,cy+51), fill=(10,12,16,255))

    mask = Image.new("L", (WIDTH, height), 0)
    md = ImageDraw.Draw(mask)
    md.ellipse((-100, -140, WIDTH+100, height+140), fill=220)
    mask = mask.filter(ImageFilter.GaussianBlur(85))
    overlay = Image.new("RGBA", (WIDTH, height), (0,0,0,90))
    overlay.putalpha(Image.eval(mask, lambda p: 255-p))
    return Image.alpha_composite(image, overlay)

def render_leaderboard(data: dict) -> io.BytesIO:
    teams = data.get("teams", [])
    drivers = data.get("drivers", [])
    team_h = SECTION_HEADER_H + COLUMN_HEADER_H + ROW_H * len(teams)
    driver_h = SECTION_HEADER_H + COLUMN_HEADER_H + ROW_H * len(drivers)
    height = TITLE_H + SECTION_GAP + team_h + SECTION_GAP + driver_h + 76

    image = _build_racing_background(height)
    shade = Image.new("RGBA", (WIDTH, height), (4, 7, 11, 95))
    image = Image.alpha_composite(image, shade)
    draw = ImageDraw.Draw(image, "RGBA")
    _draw_top_accent(draw)
    _draw_title(draw)

    y = TITLE_H
    y = _draw_section(draw, y, "TEAM STANDINGS", teams, "team")
    y += SECTION_GAP
    _draw_section(draw, y, "DRIVER STANDINGS", drivers, "driver")

    _sharp_text(draw, (MARGIN_X, height - 45), "VREEOBOT  •  DEVELOPMENT DATA  •  LIVE FROM GOOGLE SHEETS", FONT_FOOTER, MUTED)

    output = io.BytesIO()
    image.convert("RGB").save(output, format="PNG", optimize=True)
    output.seek(0)
    return output


class Leaderboard(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(
        name="leaderboard",
        description="Tampilkan leaderboard Team dan Driver.",
    )
    async def leaderboard(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=False)

        try:
            if not is_admin_member(str(interaction.user.id)):
                await interaction.followup.send(
                    "Khusus Admin yang bisa menjalankan /leaderboard.",
                    ephemeral=True,
                )
                return

            data = get_leaderboard_data()
            if not data["teams"] and not data["drivers"]:
                await interaction.followup.send("Data Leaderboard kosong.", ephemeral=True)
                return

            image = await asyncio.to_thread(render_leaderboard, data)
            file = discord.File(image, filename="development-leaderboard.png")
            await interaction.followup.send(file=file, ephemeral=False)

        except Exception:
            await interaction.followup.send(
                "Gagal membuat gambar Leaderboard.",
                ephemeral=True,
            )


async def setup(bot: commands.Bot):
    await bot.add_cog(Leaderboard(bot))
