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
FONT_DISPLAY = os.path.join(FONT_DIR, "BricolageGrotesque-Bold.ttf")  # nickname/tim: bold modern + miring
FONT_RACE_NUMBER = os.path.join(FONT_DIR, "LeagueSpartan-Black.ttf")  # sesuai desain asli
FONT_TOTAL_POINT = os.path.join(FONT_DIR, "Magz.otf")                # sesuai desain asli

# === Koordinat di bawah diambil LANGSUNG dari file Canva asli (via Canva API,
# bukan tebak-tebak dari screenshot lagi), di-rata-rata dari beberapa tier
# buat toleransi variasi kecil antar halaman. Card = 1080x1350.
DIVIDER_LINE_Y = 1192                     # posisi persis garis merah statis di template

# Avatar: auto-fit (contain), gak pernah kepotong. Zoom out kalau kegedean,
# zoom in kalau kekecilan. Batas bawah PERSIS di atas garis merah (bukan nimpa).
AVATAR_MAX_WIDTH = 604
AVATAR_MAX_HEIGHT = 860
AVATAR_CENTER_X = 336
AVATAR_BOTTOM_Y = 1183                    # top dari garis merah (garis mulai 1183, tebal ~17px)

LOGO_BOX = (716, 1093, 972, 1210)
VREEO_LOGO_BOTTOM = 316                   # logo VREEO di kiri atas berakhir sekitar y=316
RACE_NUMBER_CENTER_X = 326
RACE_NUMBER_TOP_Y = VREEO_LOGO_BOTTOM + 4  # nempel tepat di bawah logo VREEO
RACE_NUMBER_FONT_SIZE = 605
RACE_NUMBER_OUTLINE_WIDTH = 6             # hollow/outline aja, sesuai request
TOTAL_POINT_CENTER = (889, 166)           # anchor tengah-tengah
TOTAL_POINT_FONT_SIZE = 232               # persis kayak file asli
TABLE_CENTER_X = 775
TABLE_VALUE_YS = [506, 637, 739, 853]     # urutan: WDC, Klasemen, Absen, Poster
TABLE_VALUE_FONT_SIZE = 44                # disesuaikan (font pengganti beda rasio ukuran dari font asli)
TABLE_VALUE_ALPHA = 178                   # opacity 0.7 di file asli

# Nickname & nama tim: simetris di atas/bawah garis merah (garis = penengah persis).
NICKNAME_TEAM_GAP = 55
NICKNAME_TEAM_CENTER_X = 336
NICKNAME_CENTER = (NICKNAME_TEAM_CENTER_X, DIVIDER_LINE_Y - NICKNAME_TEAM_GAP)
NICKNAME_MAX_WIDTH = 640
NICKNAME_FONT_SIZE = 100
TEAM_CENTER = (NICKNAME_TEAM_CENTER_X, DIVIDER_LINE_Y + NICKNAME_TEAM_GAP)
TEAM_MAX_WIDTH = 600
TEAM_FONT_SIZE = 44
TEXT_SHEAR = -0.22                        # efek miring buatan (racing/italic-ish)
TEXT_SHADOW_OFFSET = (5, 5)
TEXT_SHADOW_COLOR = (0, 0, 0, 140)        # shadow tipis, di depan avatar & belakang teks

# Warna diambil dari file Canva asli tiap tier (bukan estimasi visual lagi).
TIER_CONFIG = {
    "super license": {
        "file": "super.png",
        "race_number_color": (212, 175, 55),   # emas, khusus tier ini
        "total_color": (197, 32, 25),          # merah
        "value_color": (255, 237, 0),          # kuning emas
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


def _fit_resize(img: Image.Image, box_w: int, box_h: int) -> Image.Image:
    """Resize biar muat semua di dalam box tanpa kepotong (contain-fit)."""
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


def _draw_hollow_text(card: Image.Image, xy, text: str, font, outline_color, outline_width: int, anchor="mm"):
    """Teks hollow beneran (transparan di dalam, cuma garis tepi)."""
    mask = Image.new("L", card.size, 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.text(xy, text, font=font, fill=255, stroke_width=outline_width, stroke_fill=255, anchor=anchor)
    mdraw.text(xy, text, font=font, fill=0, stroke_width=0, anchor=anchor)
    color_layer = Image.new("RGBA", card.size, outline_color + (255,))
    card.paste(color_layer, (0, 0), mask)


def _draw_racing_text(card: Image.Image, center_xy, text: str, font, fill, shadow_color, shadow_offset, shear: float):
    """
    Teks miring ala racing + shadow tipis, di-render di layer terpisah biar
    shear-nya konsisten buat teks dan shadow-nya sekaligus, baru ditempel
    center-aligned di posisi yang diminta.
    """
    dummy = Image.new("RGBA", (10, 10))
    ddraw = ImageDraw.Draw(dummy)
    bbox = ddraw.textbbox((0, 0), text, font=font)
    text_w, text_h = bbox[2] - bbox[0], bbox[3] - bbox[1]

    pad = 24
    ox, oy = abs(shadow_offset[0]), abs(shadow_offset[1])
    layer_w, layer_h = text_w + ox + pad * 2, text_h + oy + pad * 2
    layer = Image.new("RGBA", (layer_w, layer_h), (0, 0, 0, 0))
    ldraw = ImageDraw.Draw(layer)
    origin = (pad - bbox[0], pad - bbox[1])
    ldraw.text(
        (origin[0] + shadow_offset[0], origin[1] + shadow_offset[1]), text, font=font, fill=shadow_color
    )
    ldraw.text(origin, text, font=font, fill=fill)

    # shear (miring) transform
    xshift = abs(shear) * layer_h
    sheared_w = layer_w + int(round(xshift))
    c = xshift if shear < 0 else 0
    sheared = layer.transform(
        (sheared_w, layer_h), Image.AFFINE, (1, shear, c, 0, 1, 0), resample=Image.BICUBIC
    )

    paste_x = int(center_xy[0] - sheared_w / 2)
    paste_y = int(center_xy[1] - layer_h / 2)
    card.alpha_composite(sheared, (paste_x, paste_y))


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

    # 1) Race number (nempel di belakang avatar) -> font League Spartan, hollow,
    #    nempel tepat di bawah logo VREEO
    race_font = ImageFont.truetype(FONT_RACE_NUMBER, RACE_NUMBER_FONT_SIZE)
    _draw_hollow_text(
        card, (RACE_NUMBER_CENTER_X, RACE_NUMBER_TOP_Y), str(race_number), race_font,
        cfg["race_number_color"], RACE_NUMBER_OUTLINE_WIDTH, anchor="ma",
    )
    draw = ImageDraw.Draw(card)  # re-init draw setelah base image berubah

    # 2) Avatar: auto-fit (contain), gak pernah kepotong. Zoom out kalau
    #    kegedean, zoom in kalau kekecilan, selalu nempel PAS di garis merah.
    avatar = Image.open(io.BytesIO(avatar_bytes)).convert("RGBA")
    avatar_fitted = _fit_resize(avatar, AVATAR_MAX_WIDTH, AVATAR_MAX_HEIGHT)
    aw, ah = avatar_fitted.size
    avatar_pos = (int(AVATAR_CENTER_X - aw / 2), int(AVATAR_BOTTOM_Y - ah))
    card.alpha_composite(avatar_fitted, avatar_pos)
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
    draw.text(TOTAL_POINT_CENTER, str(total or "0"), font=total_font, fill=cfg["total_color"], anchor="mm")

    # 5) Nickname & nama tim: font racing + miring + shadow tipis, simetris
    #    di atas/bawah garis merah statis di template.
    nickname_font = _fit_font(nickname.upper(), FONT_DISPLAY, NICKNAME_MAX_WIDTH, NICKNAME_FONT_SIZE)
    _draw_racing_text(
        card, NICKNAME_CENTER, nickname.upper(), nickname_font,
        (255, 255, 255), TEXT_SHADOW_COLOR, TEXT_SHADOW_OFFSET, TEXT_SHEAR,
    )

    team_font = _fit_font(team.upper(), FONT_DISPLAY, TEAM_MAX_WIDTH, TEAM_FONT_SIZE)
    _draw_racing_text(
        card, TEAM_CENTER, team.upper(), team_font,
        (255, 255, 255), TEXT_SHADOW_COLOR, TEXT_SHADOW_OFFSET, TEXT_SHEAR,
    )
    draw = ImageDraw.Draw(card)

    # 6) Tabel poin: WDC, Accumulative Point Tier III (klasemen), Absen, Upload Poster
    #    Opacity 0.7 sesuai file asli -> pakai alpha di fill color-nya.
    value_font = ImageFont.truetype(FONT_NUMBER, TABLE_VALUE_FONT_SIZE)
    value_color = tuple(cfg["value_color"]) + (TABLE_VALUE_ALPHA,)
    for value, y in zip([wdc, klasemen, absen, poster], TABLE_VALUE_YS):
        draw.text((TABLE_CENTER_X, y), _value_or_dash(value), font=value_font, fill=value_color, anchor="mm")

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
        tier="Kalau nickname GAK ADA di spreadsheet, pilih tier lisensinya manual di sini",
        wdc="(Cuma dipakai kalau nickname gak ketemu di spreadsheet) Poin WDC",
        klasemen="(Cuma dipakai kalau nickname gak ketemu di spreadsheet) Poin Accumulative Point Tier III",
        absen="(Cuma dipakai kalau nickname gak ketemu di spreadsheet) Poin Absen",
        poster="(Cuma dipakai kalau nickname gak ketemu di spreadsheet) Poin Upload Poster",
    )
    @app_commands.choices(tier=[
        app_commands.Choice(name="Amateur", value="amateur"),
        app_commands.Choice(name="Bronze", value="bronze"),
        app_commands.Choice(name="Silver", value="silver"),
        app_commands.Choice(name="Gold", value="gold"),
        app_commands.Choice(name="Super License", value="super license"),
    ])
    async def generate(
        self,
        interaction: discord.Interaction,
        nickname: str,
        race_number: str,
        team: str,
        avatar: discord.Attachment,
        logo: discord.Attachment,
        tier: app_commands.Choice[str] = None,
        wdc: int = 0,
        klasemen: int = 0,
        absen: int = 0,
        poster: int = 0,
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

        if data:
            # Nickname ketemu -> data poin & tier ngikutin spreadsheet, param manual diabaikan.
            tier_key = data["lisensi"].strip().lower()
            if tier_key not in TIER_CONFIG:
                await interaction.followup.send(
                    f"Kolom Lisensi buat **{data['nickname']}** isinya `{data['lisensi']}`, itu gak cocok "
                    f"sama 5 tier yang valid (Amateur/Bronze/Silver/Gold/Super License). Betulin dulu di spreadsheet."
                )
                return
            display_name = data["nickname"]
            wdc_val, klasemen_val, absen_val, poster_val, total_val = (
                data["wdc"], data["klasemen"], data["absen"], data["poster"], data["total"],
            )
        else:
            # Nickname gak ketemu -> wajib pilih tier manual, poin diisi manual, total auto-jumlah.
            if tier is None:
                await interaction.followup.send(
                    f"Nickname **{nickname}** gak ketemu di spreadsheet lisensi. "
                    "Kalau memang belum terdaftar, pilih dulu opsi `tier` pas jalanin command ini "
                    "(opsional: isi juga `wdc`, `klasemen`, `absen`, `poster` buat poinnya)."
                )
                return
            tier_key = tier.value
            display_name = nickname
            wdc_val, klasemen_val, absen_val, poster_val = str(wdc), str(klasemen), str(absen), str(poster)
            total_val = str(wdc + klasemen + absen + poster)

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
                display_name,
                team,
                race_number,
                avatar_bytes,
                logo_bytes,
                wdc_val,
                klasemen_val,
                absen_val,
                poster_val,
                total_val,
            )
        except Exception as e:
            await interaction.followup.send(f"Gagal generate kartu: `{e}`")
            return

        filename = f"license_{display_name.replace(' ', '_')}.png"
        tier_label = tier_key.title() if not data else data["lisensi"]
        note = "" if data else f" _(belum terdaftar di spreadsheet, tier manual, total poin {total_val})_"
        await interaction.followup.send(
            content=f"License card **{display_name}** — Tier **{tier_label}** 🏁{note}",
            file=discord.File(buf, filename=filename),
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(License(bot))
