from __future__ import annotations

import asyncio

import discord
from discord import app_commands
from discord.ext import commands

import sheets

MEDALS = ["🥇", "🥈", "🥉"]


def _format_mv(value: float | None) -> str:
    return "—" if value is None else f"¢p {value:,.0f}"


def _fmt_num(v) -> str:
    """Format angka skor (bisa None/kosong) jadi teks rapi, tanpa .0 kalau bulat."""
    if v is None or v == "":
        return "—"
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    return str(int(f)) if f == int(f) else f"{f:g}"


class Market(commands.GroupCog, name="market"):
    """Market Value driver & principal, lewat /market ..."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        super().__init__()

    @app_commands.command(name="profile", description="Lihat Market Value 1 driver/principal (lengkap)")
    @app_commands.describe(nickname="Nickname persis seperti di spreadsheet Market Value")
    async def profile(self, interaction: discord.Interaction, nickname: str):
        await interaction.response.defer(thinking=True)
        try:
            data = await asyncio.wait_for(asyncio.to_thread(sheets.get_market_data, nickname), timeout=15.0)
        except Exception as e:
            await interaction.followup.send(f"Gagal ambil data dari spreadsheet Market Value: `{e}`")
            return

        if not data:
            await interaction.followup.send(f"**{nickname}** gak ketemu di spreadsheet Market Value.")
            return

        embed = discord.Embed(
            title=f"💰 {data['nickname']}" + (f" ({data['role']})" if data["role"] else ""),
            color=discord.Color.green(),
        )
        embed.add_field(name="License", value=data["license_tier"] or "—", inline=True)
        embed.add_field(name="Remaining Contract", value=f"{data['contract'] or '0'} season", inline=True)
        embed.add_field(name="\u200b", value="\u200b", inline=True)  # spacer biar rapi 3 kolom

        embed.add_field(name="Performance", value=_fmt_num(data["performance"]), inline=True)
        embed.add_field(name="Overall Skill", value=_fmt_num(data["skill"]), inline=True)
        embed.add_field(name="Achievement", value=_fmt_num(data["achievement"]), inline=True)
        embed.add_field(name="Activity", value=_fmt_num(data["activity"]), inline=True)
        embed.add_field(name="License Score", value=_fmt_num(data["license_score"]), inline=True)
        embed.add_field(name="Contract Score", value=_fmt_num(data["contract_score"]), inline=True)

        embed.add_field(name="MV Score", value=_fmt_num(data["mv_score"]), inline=False)

        mv = sheets._parse_mv(data["market_value"])
        mv_display = _format_mv(mv) if mv is not None else "—"

        change_suffix = ""
        mv_change = sheets._parse_mv(data["mv_change"]) if data["mv_change"] not in (None, "") else None
        if mv_change is not None and mv_change != 0:
            arrow = "▲" if mv_change > 0 else "▼"
            change_suffix = f"  ({arrow} {_format_mv(abs(mv_change))})"
        elif mv_change == 0:
            change_suffix = "  (▬ tidak berubah)"

        embed.add_field(name="Market Value", value=f"**{mv_display}**{change_suffix}", inline=False)
        await interaction.followup.send(embed=embed)

    @app_commands.command(name="top", description="Leaderboard Market Value tertinggi")
    @app_commands.describe(
        jumlah="Opsional: batasi jumlah hasil (kosongkan buat semua)",
        role="Filter role, contoh: Driver / Principal (kosongkan buat semua)",
    )
    async def top(
        self,
        interaction: discord.Interaction,
        jumlah: int | None = None,
        role: str | None = None,
    ):
        await interaction.response.defer(thinking=True)
        if jumlah is not None and not 1 <= jumlah <= 100:
            await interaction.followup.send('Jumlah harus antara 1 sampai 100.')
            return
        try:
            rows = await asyncio.wait_for(asyncio.to_thread(sheets.get_market_top, jumlah, role), timeout=15.0)
        except Exception as e:
            await interaction.followup.send(f"Gagal ambil data dari spreadsheet Market Value: `{e}`")
            return

        if not rows:
            msg = "Belum ada data Market Value di spreadsheet."
            if role:
                msg = f"Gak ada data Market Value buat role **{role}**."
            await interaction.followup.send(msg)
            return

        lines = []
        for i, r in enumerate(rows):
            prefix = MEDALS[i] if i < 3 else f"`#{i + 1}`"
            role_tag = f" ({r['role']})" if r["role"] else ""
            lines.append(f"{prefix} **{r['nickname']}**{role_tag} — {_format_mv(r['market_value'])}")

        title = "💰 Market Value Leaderboard"
        if role:
            title += f" — {role}"

        embed = discord.Embed(title=title, description="\n".join(lines), color=discord.Color.gold())
        await interaction.followup.send(embed=embed)

    @app_commands.command(name="rules", description="Lihat rumus & bobot scoring Market Value")
    async def rules(self, interaction: discord.Interaction):
        await interaction.response.defer(thinking=True)
        try:
            rules = await asyncio.wait_for(asyncio.to_thread(sheets.get_market_rules), timeout=15.0)
        except Exception as e:
            await interaction.followup.send(f"Gagal ambil data dari spreadsheet Market Value: `{e}`")
            return

        if not rules:
            await interaction.followup.send("Section 'Scoring Rules' belum ketemu/kosong di spreadsheet.")
            return

        embed = discord.Embed(
            title="📐 Market Value — Scoring Rules",
            description="Rumus & bobot ini dibaca langsung dari spreadsheet.",
            color=discord.Color.blue(),
        )
        for label, desc in rules:
            embed.add_field(name=label, value=desc or "—", inline=False)
        await interaction.followup.send(embed=embed)

    @app_commands.command(name="resync-race-scores", description="Hitung ulang Performance dan Achievement dari data race yang tersimpan.")
    @app_commands.checks.has_permissions(administrator=True)
    async def resync_race_scores(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            from race_analytics_data import get_analytics_snapshot, market_value_scores

            def sync():
                races, results = get_analytics_snapshot(str(interaction.guild_id))
                season = sheets.get_development_config().get("season", 1)
                performance, achievement = market_value_scores(results, races, season)
                sheets.sync_market_race_scores(performance, achievement)
                return len(performance), len(achievement)

            performance_count, achievement_count = await asyncio.wait_for(
                asyncio.to_thread(sync),
                timeout=30.0,
            )
        except Exception as exc:
            await interaction.followup.send(
                f"Resync Market gagal: `{exc}`",
                ephemeral=True,
            )
            return

        from race_news import publish_market_refresh_news
        news_result = await publish_market_refresh_news(self.bot, str(interaction.guild_id))
        await interaction.followup.send(
            f"Market Performance/Achievement berhasil di-resync. "
            f"Performance: **{performance_count}** driver • "
            f"Achievement: **{achievement_count}** driver. "
            f"Paddock update: **{news_result['queued']}** berita masuk antrean.",
            ephemeral=True,
        )
    @app_commands.command(name="backfill-resync-news", description="Buat berita Paddock dari hasil resync Market terakhir.")
    @app_commands.checks.has_permissions(administrator=True)
    async def backfill_resync_news(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            from race_news import publish_market_refresh_news
            result = await publish_market_refresh_news(self.bot, str(interaction.guild_id))
        except Exception as exc:
            await interaction.followup.send(f"Backfill berita Market gagal: \`{exc}\`", ephemeral=True)
            return
        if result["queued"]:
            message = "Berita Market dari hasil resync sudah masuk antrean Paddock."
        else:
            message = "Tidak ada berita Market yang ditambahkan ke antrean."
        await interaction.followup.send(message, ephemeral=True)

    @app_commands.command(name="overview", description="Ringkasan statistik Market Value semua member")
    async def overview(self, interaction: discord.Interaction):
        await interaction.response.defer(thinking=True)
        try:
            data = await asyncio.wait_for(asyncio.to_thread(sheets.get_market_overview), timeout=15.0)
        except Exception as e:
            await interaction.followup.send(f"Gagal ambil data dari spreadsheet Market Value: `{e}`")
            return

        if not data:
            await interaction.followup.send("Section 'Market Value Overview' belum ketemu/kosong di spreadsheet.")
            return

        embed = discord.Embed(title="📊 Market Value Overview", color=discord.Color.purple())
        for label, value in data:
            if value is None:
                display = "—"
            elif "market value" in label.lower():
                mv = sheets._parse_mv(value)
                display = _format_mv(mv) if mv is not None else str(value)
            else:
                display = _fmt_num(value)
            embed.add_field(name=label, value=display, inline=True)
        await interaction.followup.send(embed=embed)


async def setup(bot: commands.Bot):
    await bot.add_cog(Market(bot))
