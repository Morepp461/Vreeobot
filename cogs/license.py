from __future__ import annotations

import asyncio
import io
import os

import discord
from discord import app_commands
from discord.ext import commands
from PIL import Image, ImageDraw, ImageFont

import sheets

ASSETS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets")
TEMPLATE_DIR = os.path.join(ASSETS_DIR, "license")
FONT_DIR = os.path.join(ASSETS_DIR, "fonts")

FONT_NUMBER = os.path.join(FONT_DIR, "BigShoulders-Bold.ttf")       # fallback: tabel poin (Mokoto blm ada)
FONT_DISPLAY = os.path.join(FONT_DIR, "InstrumentSans-BoldItalic.ttf")  # nickname/tim: bold+miring
FONT_RACE_NUMBER = os.path.join(FONT_DIR, "LeagueSpartan-Black.ttf")  # sesuai desain asli
FONT_TOTAL_POINT = os.path.join(FONT_DIR, "Magz.otf")                # sesuai desain asli

# Semua koordinat di bawah based on template 1080x1350. Kalau template diganti
# dan posisinya beda, tinggal sesuaikan angka-angka ini.
AVATAR_BOX = (30, 340, 560, 1175)         # kiri, atas, kanan, bawah (pas di garis merah, gak nimpa)
LOGO_BOX = (690, 1000, 920, 1100)         # digedein + digeser ke bawah
RACE_NUMBER_POS = (10, 650)               # digeser turun biar gak nyundul logo VREEO
RACE_NUMBER_FONT_SIZE = 720
RACE_NUMBER_OUTLINE_WIDTH = 5             # efek hollow/outline aja
TOTAL_POINT_POS = (870, 150)              # digeser kanan
TOTAL_POINT_FONT_SIZE = 175               # digedein
TABLE_CENTER_X = 774
TABLE_VALUE_YS = [521, 637, 751, 864]     # digeser turun dikit (urutan: WDC, Klasemen, Absen, Poster)
TABLE_VALUE_FONT_SIZE = 46

# Garis merah statis di template ada di y=1191 -> nickname & nama tim dibikin
# simetris di atas/bawah garis itu (jarak sama, 58px), dan center-aligned
# (bukan left-aligned) biar preseisi kayak referensi desain.
DIVIDER_LINE_Y = 1191
NICKNAME_TEAM_GAP = 58
NICKNAME_TEAM_CENTER_X = 335
NICKNAME_POS = (NICKNAME_TEAM_CENTER_X, DIVIDER_LINE_Y - NICKNAME_TEAM_GAP)
NICKNAME_MAX_WIDTH = 460
NICKNAME_FONT_SIZE = 85
NICKNAME_SHADOW_OFFSET = (4, 4)
NICKNAME_SHADOW_COLOR = (0, 0, 0, 130)
TEAM_POS = (NICKNAME_TEAM_CENTER_X, DIVIDER_LINE_Y + NICKNAME_TEAM_GAP)
TEAM_MAX_WIDTH = 380
TEAM_FONT_SIZE = 42

# Warna disesuaikan per tier biar valid sama desain tier masing-masing.
TIER_CONFIG = {
    "super license": {
        "file": "super.png",
        "race_number_color": (212, 175, 55),   # emas
        "total_color": (197, 32, 25),          # merah
        "value_color": (245, 245, 245),        # putih
    },
    "gold": {
        "file": "gold.png",
        "race_number_color": (0, 0, 0),
        "total_color": (84, 84, 84),
        "value_color": (84, 84, 84),
    },
    "silver": {
        "file": "silver.png",
        "race_number_color": (0, 0, 0),
        "total_color": (0, 64, 255),
        "value_color": (0, 64, 255),
    },
    "bronze": {
        "file": "bronze.png",
        "race_number_color": (0, 0, 0),
        "total_color": (92, 225, 230),
        "value_color": (92, 225, 230),
    },
    "amateur": {
        "file": "amateur.png",
        "race_number_color": (0, 0, 0),
        "total_color": (255, 230, 0),
        "value_color": (255, 230, 0),
    },
}


def _fit_font(text: str, path: str, max_width: int, start_size: int, min_size: int = 14) -> ImageFont.FreeTypeFont:
    """Nyari ukuran font sebesar mungkin yang masih muat di max_width."""
    size = start_size
    font = ImageFont.truetype(path, size)
    while size > min_size:
        bbox = font.getbbox(text)
        if (bbox[2] - bbox[0]) <= max_width:
            break
        size -= 2
        font = ImageFont.truetype(path, size)
    return font


def _trim_transparent(img: Image.Image) -> Image.Image:
    """
    Crop ruang kosong transparan di pinggir gambar (biasa ada di PNG hasil
    remove-background), biar konten aslinya optimal ngisi box pas di-resize.
    """
    if img.mode != "RGBA":
        return img
    bbox = img.getchannel("A").getbbox()
    if bbox:
        return img.crop(bbox)
    return img


def _cover_resize(img: Image.Image, box_w: int, box_h: int) -> Image.Image:
    """Resize + center-crop biar penuh ngisi box tanpa gepeng (buat avatar)."""
    img = _trim_transparent(img)
    src_w, src_h = img.size
    scale = max(box_w / src_w, box_h / src_h)
    new_w, new_h = int(src_w * scale) + 1, int(src_h * scale) + 1
    resized = img.resize((new_w, new_h), Image.LANCZOS)
    left = (new_w - box_w) // 2
    top = (new_h - box_h) // 2
    return resized.crop((left, top, left + box_w, top + box_h))


def _fit_resize(img: Image.Image, box_w: int, box_h: int) -> Image.Image:
    """Resize biar muat semua di dalam box tanpa kepotong (buat logo)."""
    img = _trim_transparent(img)
    src_w, src_h = img.size
    scale = min(box_w / src_w, box_h / src_h)
    new_w, new_h = max(1, int(src_w * scale)), max(1, int(src_h * scale))
    return img.resize((new_w, new_h), Image.LANCZOS)


def _value_or_dash(raw: str) -> str:
    raw = (raw or "").strip()
    if not raw or raw == "0":
        return "—"
    return raw


def _draw_hollow_text(card: Image.Image, pos, text: str, font, outline_color, outline_width: int, anchor="lm"):
    """
    Teks hollow beneran (transparan di dalam, cuma garis tepi doang).
    Trik: gambar mask hitam-putih (area penuh dari stroke+fill), lalu 'lubangin'
    bagian dalam glyph-nya, baru mask itu dipakai buat nge-tempel warna outline.
    """
    mask = Image.new("L", card.size, 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.text(pos, text, font=font, fill=255, stroke_width=outline_width, stroke_fill=255, anchor=anchor)
    mdraw.text(pos, text, font=font, fill=0, stroke_width=0, anchor=anchor)
    color_layer = Image.new("RGBA", card.size, outline_color + (255,))
    card.paste(color_layer, (0, 0), mask)


def _draw_text_with_shadow(draw: ImageDraw.ImageDraw, pos, text: str, font, fill, shadow_color, offset, anchor="lm"):
    """Teks dengan shadow tipis di belakangnya (drop shadow biasa, bukan blok gelap)."""
    sx, sy = pos[0] + offset[0], pos[1] + offset[1]
    draw.text((sx, sy), text, font=font, fill=shadow_color, anchor=anchor)
    draw.text(pos, text, font=font, fill=fill, anchor=anchor)


def build_license_card(
    tier_key: str,
    nickname: str,
    team: str,
    race_number: str,
    avatar_bytes: bytes,
    logo_bytes: bytes,
    wdc: str,
    klasemen: str,
    absen: str,
    poster: str,
    total: str,
) -> io.BytesIO:
    cfg = TIER_CONFIG[tier_key]
    card = Image.open(os.path.join(TEMPLATE_DIR, cfg["file"])).convert("RGBA")
    draw = ImageDraw.Draw(card)

    # 1) Race number (nempel di belakang avatar) -> font League Spartan, hollow beneran
    race_font = ImageFont.truetype(FONT_RACE_NUMBER, RACE_NUMBER_FONT_SIZE)
    _draw_hollow_text(
        card, RACE_NUMBER_POS, str(race_number), race_font,
        cfg["race_number_color"], RACE_NUMBER_OUTLINE_WIDTH, anchor="lm",
    )
    draw = ImageDraw.Draw(card)  # re-init draw setelah base image berubah

    # 2) Avatar (PNG transparan), cover-fit, ditempel DI ATAS race number
    avatar = Image.open(io.BytesIO(avatar_bytes)).convert("RGBA")
    ax0, ay0, ax1, ay1 = AVATAR_BOX
    card.alpha_composite(_cover_resize(avatar, ax1 - ax0, ay1 - ay0), (ax0, ay0))
    draw = ImageDraw.Draw(card)  # re-init draw setelah base image berubah

    # 3) Logo tim
    logo = Image.open(io.BytesIO(logo_bytes)).convert("RGBA")
    lx0, ly0, lx1, ly1 = LOGO_BOX
    logo_fitted = _fit_resize(logo, lx1 - lx0, ly1 - ly0)
    lw, lh = logo_fitted.size
    logo_pos = (lx0 + (lx1 - lx0 - lw) // 2, ly0 + (ly1 - ly0 - lh) // 2)
    card.alpha_composite(logo_fitted, logo_pos)
    draw = ImageDraw.Draw(card)

    # 4) Total poin (pojok kanan atas) -> font Magz
    total_font = ImageFont.truetype(FONT_TOTAL_POINT, TOTAL_POINT_FONT_SIZE)
    draw.text(TOTAL_POINT_POS, str(total or "0"), font=total_font, fill=cfg["total_color"], anchor="mm")

    # 5) Nickname & nama tim, center-aligned, pakai shadow tipis
    nickname_font = _fit_font(nickname.upper(), FONT_DISPLAY, NICKNAME_MAX_WIDTH, NICKNAME_FONT_SIZE)
    _draw_text_with_shadow(
        draw, NICKNAME_POS, nickname.upper(), nickname_font,
        (255, 255, 255), NICKNAME_SHADOW_COLOR, NICKNAME_SHADOW_OFFSET, anchor="mm",
    )

    team_font = _fit_font(team.upper(), FONT_DISPLAY, TEAM_MAX_WIDTH, TEAM_FONT_SIZE)
    _draw_text_with_shadow(
        draw, TEAM_POS, team.upper(), team_font,
        (255, 255, 255), NICKNAME_SHADOW_COLOR, NICKNAME_SHADOW_OFFSET, anchor="mm",
    )

    # 6) Tabel poin: WDC, Accumulative Point Tier III (klasemen), Absen, Upload Poster
    value_font = ImageFont.truetype(FONT_NUMBER, TABLE_VALUE_FONT_SIZE)
    for value, y in zip([wdc, klasemen, absen, poster], TABLE_VALUE_YS):
        draw.text((TABLE_CENTER_X, y), _value_or_dash(value), font=value_font, fill=cfg["value_color"], anchor="mm")

    # PNG dukung transparansi -> sudut card yang rounded tetap transparan asli
    buf = io.BytesIO()
    card.save(buf, format="PNG")
    buf.seek(0)
    return buf


class License(commands.GroupCog, name="license"):
    """Generate license card driver, lewat /license generate"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        super().__init__()

    @app_commands.command(name="generate", description="Generate license card driver (hasil PNG)")
    @app_commands.describe(
        nickname="Nickname persis seperti di spreadsheet lisensi",
        race_number="Nomor race (angka besar di kartu)",
        team="Nama tim",
        avatar="Foto driver, PNG tanpa background",
        logo="Logo tim (PNG, idealnya transparan)",
    )
    async def generate(
        self,
        interaction: discord.Interaction,
        nickname: str,
        race_number: str,
        team: str,
        avatar: discord.Attachment,
        logo: discord.Attachment,
    ):
        await interaction.response.defer(thinking=True)

        if not (avatar.content_type or "").startswith("image/"):
            await interaction.followup.send("File avatar harus berupa gambar (PNG/JPG).")
            return
        if not (logo.content_type or "").startswith("image/"):
            await interaction.followup.send("File logo harus berupa gambar (PNG/JPG).")
            return

        try:
            data = await asyncio.to_thread(sheets.get_license_data, nickname)
        except Exception as e:
            await interaction.followup.send(f"Gagal ambil data dari spreadsheet lisensi: `{e}`")
            return

        if not data:
            await interaction.followup.send(
                f"Nickname **{nickname}** gak ketemu di spreadsheet lisensi. Cek lagi penulisannya."
            )
            return

        tier_key = data["lisensi"].strip().lower()
        if tier_key not in TIER_CONFIG:
            await interaction.followup.send(
                f"Kolom Lisensi buat **{data['nickname']}** isinya `{data['lisensi']}`, itu gak cocok "
                f"sama 5 tier yang valid (Amateur/Bronze/Silver/Gold/Super License). Betulin dulu di spreadsheet."
            )
            return

        try:
            avatar_bytes = await avatar.read()
            logo_bytes = await logo.read()
        except discord.HTTPException as e:
            await interaction.followup.send(f"Gagal download attachment: `{e}`")
            return

        try:
            buf = await asyncio.to_thread(
                build_license_card,
                tier_key,
                data["nickname"],
                team,
                race_number,
                avatar_bytes,
                logo_bytes,
                data["wdc"],
                data["klasemen"],
                data["absen"],
                data["poster"],
                data["total"],
            )
        except Exception as e:
            await interaction.followup.send(f"Gagal generate kartu: `{e}`")
            return

        filename = f"license_{data['nickname'].replace(' ', '_')}.png"
        await interaction.followup.send(
            content=f"License card **{data['nickname']}** — Tier **{data['lisensi']}** 🏁",
            file=discord.File(buf, filename=filename),
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(License(bot))
