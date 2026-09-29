from __future__ import annotations

import asyncio
import time

import discord
from discord import app_commands
from discord.ext import commands

import sheets
from championship_chance_data import set_config
from cogs.championship_chance import _calculate, _season_number
from race_analytics_data import get_analytics_snapshot, get_all_races, get_all_results
from paddock_data import get_article_count_today, get_daily_article_limit
from race_news import get_news_queue_length


class AdminTools(commands.Cog):
    """Admin diagnostics that reuse existing Vreeo data paths."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        super().__init__()

    admin = app_commands.Group(
        name="admin",
        description="Diagnostic dan audit administrasi Vreeo.",
    )

    @admin.command(name="data-audit", description="Cari mismatch data Members, Race, Market, dan Calendar.")
    @app_commands.checks.has_permissions(administrator=True)
    async def data_audit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild_id = str(interaction.guild_id)
        findings: list[tuple[str, str]] = []

        try:
            members = await asyncio.to_thread(sheets.get_all_members_live)
            races, results = await asyncio.to_thread(
                lambda: (get_all_races(guild_id), get_all_results(guild_id))
            )
            calendar = await asyncio.to_thread(sheets.get_calendar, guild_id)
            market = await asyncio.to_thread(sheets.get_market_top, 100, None)
        except Exception as exc:
            await interaction.followup.send(
                f"Audit berhenti karena data source gagal dibaca: {type(exc).__name__}: {exc}",
                ephemeral=True,
            )
            return

        all_member_names = {
            str(m.get("name", "")).strip().casefold()
            for m in members
            if m.get("name")
            and m.get("status", "").strip().casefold() in {"", "active"}
            and (
                "driver" in m.get("category", "").casefold()
                or "driver" in m.get("role", "").casefold()
            )
        }

        blank_division = [
            m["name"] for m in members
            if m.get("name")
            and m.get("status", "").strip().casefold() in {"", "active"}
            and (
                "driver" in m.get("category", "").casefold()
                or "driver" in m.get("role", "").casefold()
            )
            and not m.get("division", "").strip()
        ]
        if blank_division:
            findings.append(("CRITICAL", f"Driver aktif tanpa Division: {', '.join(blank_division[:8])}"))

        race_map = {str(r.get("race_id")): r for r in races if r.get("race_id")}
        for race_id, race in race_map.items():
            if not str(race.get("season", "")).strip():
                findings.append(("CRITICAL", f"{race_id}: season kosong"))
            division = str(race.get("division", "")).strip().casefold()
            race_rows = [r for r in results if str(r.get("race_id")) == race_id]
            names = [str(r.get("driver", "")).strip().casefold() for r in race_rows if r.get("driver")]
            duplicates = sorted({n for n in names if names.count(n) > 1})
            if duplicates:
                findings.append(("CRITICAL", f"{race_id}: duplicate driver {', '.join(duplicates[:5])}"))
            missing_team = [str(r.get("driver", "")) for r in race_rows if not str(r.get("team", "")).strip()]
            if missing_team:
                findings.append(("WARNING", f"{race_id}: team kosong untuk {', '.join(missing_team[:5])}"))
            unknown_driver = sorted({n for n in names if n and n not in all_member_names})
            if unknown_driver:
                findings.append(("WARNING", f"{race_id}: driver tidak ditemukan di Members aktif: {', '.join(unknown_driver[:5])}"))
            if division not in {"premio", "zwei"}:
                findings.append(("CRITICAL", f"{race_id}: Division tidak valid/kosong"))

        calendar_rounds = [str(item.get("round", "")).strip() for item in calendar]
        duplicate_rounds = sorted({x for x in calendar_rounds if x and calendar_rounds.count(x) > 1})
        if duplicate_rounds:
            findings.append(("WARNING", f"Calendar duplicate round: {', '.join(duplicate_rounds)}"))

        member_names = {str(m.get("name", "")).strip().casefold() for m in members if m.get("name")}
        market_names = {str(row.get("nickname", "")).strip().casefold() for row in market if row.get("nickname")}
        market_orphans = sorted(name for name in market_names if name and name not in member_names)
        if market_orphans:
            findings.append(("WARNING", f"Market nickname tidak match Members: {', '.join(market_orphans[:8])}"))

        if not findings:
            findings.append(("OK", "Tidak ditemukan mismatch pada pemeriksaan saat ini."))

        critical = sum(level == "CRITICAL" for level, _ in findings)
        warning = sum(level == "WARNING" for level, _ in findings)
        embed = discord.Embed(
            title="Vreeo Data Audit",
            description=f"Critical: **{critical}** • Warning: **{warning}**\nAudit hanya membaca data; tidak melakukan auto-fix.",
            color=discord.Color.red() if critical else (discord.Color.orange() if warning else discord.Color.green()),
        )
        for index, (level, message) in enumerate(findings[:20], start=1):
            embed.add_field(name=f"{index}. {level}", value=message[:1024], inline=False)
        if len(findings) > 20:
            embed.set_footer(text=f"{len(findings) - 20} finding lain disembunyikan agar tidak memenuhi Discord embed.")
        await interaction.followup.send(embed=embed, ephemeral=True)

    @admin.command(name="championship-chance", description="Admin: set sisa round dan Sprint untuk kalkulasi WDC/WCC.")
    @app_commands.describe(
        remaining_rounds="Jumlah round yang belum dijalankan.",
        remaining_sprints="Jumlah sesi Sprint yang belum dijalankan.",
    )
    async def championship_chance(self, interaction: discord.Interaction, remaining_rounds: app_commands.Range[int, 0, 100], remaining_sprints: app_commands.Range[int, 0, 100]):
        allowed = await asyncio.to_thread(sheets.is_admin_member, str(interaction.user.id))
        if not allowed:
            await interaction.response.send_message("Khusus Admin.", ephemeral=True)
            return
        if remaining_sprints > remaining_rounds:
            await interaction.response.send_message("Jumlah Sprint tidak boleh melebihi jumlah round tersisa.", ephemeral=True)
            return
        if interaction.guild_id is None:
            await interaction.response.send_message("Command ini hanya bisa dipakai di server Vreeo.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        season = await asyncio.to_thread(_season_number)
        try:
            for target_division in ("Premio", "Zwei"):
                await asyncio.to_thread(
                    _calculate,
                    str(interaction.guild_id),
                    season,
                    int(remaining_rounds),
                    int(remaining_sprints),
                    target_division,
                )
            cfg = await asyncio.to_thread(
                set_config,
                str(interaction.guild_id),
                season,
                int(remaining_rounds),
                int(remaining_sprints),
                str(interaction.user.id),
            )
        except Exception as exc:
            await interaction.followup.send(f"Setting Championship Chance gagal divalidasi: {type(exc).__name__}: {exc}", ephemeral=True)
            return
        await interaction.followup.send(
            f"Championship Chance S{season} diset: **{cfg['remaining_rounds']} round** + **{cfg['remaining_sprints']} sprint**. Member bisa melihat hasil lewat `/championship-chance`.",
            ephemeral=True,
        )
    @admin.command(name="health", description="Cek kesehatan komponen utama Vreeo.")
    @app_commands.checks.has_permissions(administrator=True)
    async def health(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild_id = str(interaction.guild_id)
        rows: list[tuple[str, str, str]] = []

        rows.append(("Discord", "OK", f"{round(self.bot.latency * 1000)} ms"))

        async def check(name: str, fn, ok_text: str):
            started = time.monotonic()
            try:
                value = await asyncio.wait_for(asyncio.to_thread(fn), timeout=15.0)
                elapsed = round((time.monotonic() - started) * 1000)
                return (name, "OK", f"{ok_text(value)} • {elapsed} ms")
            except Exception as exc:
                elapsed = round((time.monotonic() - started) * 1000)
                return (name, "FAIL", f"{type(exc).__name__}: {exc} • {elapsed} ms")

        checks = await asyncio.gather(
            check(
                "Google Sheets",
                lambda: sheets.get_guild_config(guild_id),
                lambda _: "authenticated/readable",
            ),
            check(
                "Supabase",
                lambda: sheets.supabase_select(
                    "guild_configs",
                    f"?guild_id=eq.{guild_id}&select=guild_id&limit=1",
                ),
                lambda value: "reachable" if isinstance(value, list) else "unavailable",
            ),
            check(
                "Race Analytics",
                lambda: get_analytics_snapshot(guild_id),
                lambda value: f"{len(value[0])} races • {len(value[1])} results",
            ),
            check(
                "Market",
                lambda: sheets.get_market_top(1),
                lambda value: f"{len(value)} row checked",
            ),
            check(
                "Paddock Queue",
                lambda: get_news_queue_length(guild_id),
                lambda value: f"{value} queued",
            ),
        )
        rows.extend(checks)

        try:
            article_count = await asyncio.to_thread(get_article_count_today, guild_id)
            daily_limit = await asyncio.to_thread(get_daily_article_limit)
            rows.append(("Paddock Daily", "OK", f"{article_count}/{daily_limit} articles"))
        except Exception as exc:
            rows.append(("Paddock Daily", "FAIL", f"{type(exc).__name__}: {exc}"))

        embed = discord.Embed(
            title="🩺 Vreeo System Health",
            description="Diagnostic memakai jalur data yang sudah digunakan bot; tidak mengubah data.",
            color=discord.Color.green() if all(status == "OK" for _, status, _ in rows) else discord.Color.orange(),
        )
        for name, status, detail in rows:
            embed.add_field(name=f"{name} • {status}", value=detail[:1024], inline=False)
        embed.set_footer(text="Railway deployment status harus diverifikasi dari Railway, bukan diinferensikan dari bot.")
        await interaction.followup.send(embed=embed, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(AdminTools(bot))
