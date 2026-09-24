import asyncio
import io
import math
from pathlib import Path

import discord
from PIL import Image, ImageDraw, ImageFont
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


FONT_TITLE = _font("LeagueSpartan-Black.ttf", 58)
FONT_SUBTITLE = _font("Tektur-Medium.ttf", 24)
FONT_SECTION = _font("LeagueSpartan-Black.ttf", 31)
FONT_HEADER = _font("Tektur-Medium.ttf", 21)
FONT_BODY = _font("Tektur-Medium.ttf", 22)
FONT_BODY_BOLD = _font("LeagueSpartan-Black.ttf", 23)
FONT_RANK = _font("LeagueSpartan-Black.ttf", 25)
FONT_SCORE = _font("LeagueSpartan-Black.ttf", 30)
FONT_FOOTER = _font("Tektur-Medium.ttf", 17)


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
    draw.text((x - (bbox[2] - bbox[0]), y), text, font=font, fill=fill)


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
    draw.text((x, y), "DEVELOPMENT CHAMPIONSHIP", font=FONT_TITLE, fill=TEXT)
    draw.text(
        (x + 4, y + 73),
        "F1-STYLE TEAM & DRIVER STANDINGS",
        font=FONT_SUBTITLE,
        fill=GOLD,
    )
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
    draw.text((x1 + 30, y + 19), title, font=FONT_SECTION, fill=TEXT)
    draw.text(
        (x2 - 210, y + 25),
        "TOTAL UPGRADE",
        font=FONT_HEADER,
        fill=MUTED,
    )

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
        draw.text((rank_x, header_y + 15), "#", font=FONT_HEADER, fill=MUTED)
        draw.text((team_x, header_y + 15), "TEAM", font=FONT_HEADER, fill=MUTED)
    else:
        rank_x, team_x, driver_x, score_x = x1 + 30, x1 + 125, x1 + 650, x2 - 35
        draw.text((rank_x, header_y + 15), "#", font=FONT_HEADER, fill=MUTED)
        draw.text((team_x, header_y + 15), "TEAM", font=FONT_HEADER, fill=MUTED)
        draw.text((driver_x, header_y + 15), "DRIVER", font=FONT_HEADER, fill=MUTED)

    for i, item in enumerate(rows, start=1):
        row_y = header_y + COLUMN_HEADER_H + (i - 1) * ROW_H
        if i % 2 == 0:
            draw.rectangle((x1 + 1, row_y, x2 - 1, row_y + ROW_H), fill=PANEL_ALT)
        draw.line((x1 + 20, row_y + ROW_H, x2 - 20, row_y + ROW_H), fill=GRID, width=1)

        rank = f"{i:02d}"
        draw.text((rank_x, row_y + 11), rank, font=FONT_RANK, fill=_rank_fill(i))

        if kind == "team":
            team = _fit_text(draw, item["team"], FONT_BODY_BOLD, score_x - team_x - 170)
            draw.text((team_x, row_y + 12), team, font=FONT_BODY_BOLD, fill=TEXT)
        else:
            team = _fit_text(draw, item["team"], FONT_BODY, driver_x - team_x - 28)
            driver = _fit_text(draw, item["driver"], FONT_BODY_BOLD, score_x - driver_x - 160)
            draw.text((team_x, row_y + 13), team, font=FONT_BODY, fill=MUTED)
            draw.text((driver_x, row_y + 12), driver, font=FONT_BODY_BOLD, fill=TEXT)

        total = _fmt(item["total_upgrade"])
        _right_text(draw, total, score_x - 30, row_y + 7, FONT_SCORE, _rank_fill(i))
        draw.text((score_x - 24, row_y + 18), "UP", font=FONT_HEADER, fill=MUTED)

    return y + panel_h


def _build_racing_background(height: int) -> Image.Image:
    image = Image.new("RGBA", (WIDTH, height), (7, 10, 15, 255))
    draw = ImageDraw.Draw(image, "RGBA")

    for y in range(height):
        t = y / max(1, height - 1)
        r = int(13 - 5 * t)
        g = int(17 - 7 * t)
        b = int(25 - 8 * t)
        draw.line((0, y, WIDTH, y), fill=(r, g, b, 255))

    points = []
    for i in range(220):
        t = i / 219 * 6.2
        x = 1160 + 390 * math.cos(t) + 95 * math.cos(3 * t)
        y = 470 + 220 * math.sin(t) + 55 * math.sin(2 * t)
        points.append((x, y))
    draw.line(points, fill=(190, 198, 210, 75), width=105, joint="curve")
    draw.line(points, fill=(55, 62, 73, 150), width=66, joint="curve")
    draw.line(points, fill=(220, 226, 234, 65), width=3, joint="curve")

    for i in range(10):
        x = 20 + i * 175
        draw.line((x, 0, x - 480, height), fill=(208, 23, 34, 105), width=14)
    for i in range(6):
        x = 120 + i * 250
        draw.line((x, 0, x - 430, height), fill=(239, 180, 48, 65), width=5)

    cx, cy = 1220, 120
    draw.rounded_rectangle(
        (cx - 230, cy - 12, cx + 220, cy + 32),
        14,
        fill=(15, 18, 24, 230),
    )
    draw.polygon(
        [
            (cx - 170, cy - 14),
            (cx - 70, cy - 62),
            (cx + 70, cy - 52),
            (cx + 175, cy - 8),
            (cx + 235, cy + 2),
            (cx + 150, cy + 8),
            (cx - 200, cy + 8),
        ],
        fill=(29, 33, 40, 240),
    )
    draw.polygon(
        [(cx - 55, cy - 54), (cx + 55, cy - 50), (cx + 95, cy - 28), (cx - 35, cy - 27)],
        fill=(190, 18, 28, 190),
    )
    for wx in (cx - 150, cx + 135):
        draw.ellipse((wx - 32, cy + 6, wx + 32, cy + 70), fill=(3, 4, 6, 245))
        draw.ellipse((wx - 18, cy + 20, wx + 18, cy + 56), fill=(46, 50, 58, 245))

    return image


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

    draw.text(
        (MARGIN_X, height - 45),
        "VREEOBOT  •  DEVELOPMENT DATA  •  LIVE FROM GOOGLE SHEETS",
        font=FONT_FOOTER,
        fill=MUTED,
    )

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
