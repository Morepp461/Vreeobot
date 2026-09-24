from __future__ import annotations

import asyncio

import discord
from discord import app_commands
from discord.ext import commands

import sheets
from premium_data import (
    add_hall_of_fame_record,
    get_audit_log,
    get_development_history,
    get_hall_of_fame,
    get_history_count,
)
from premium_graphics import (
    render_audit,
    render_control,
    render_hall,
    render_history,
    render_profile,
    render_race_center,
)


def _next_round(rounds, current):
    for i, item in enumerate(rounds):
        if str(item["round"]) == str(current):
            return rounds[i + 1] if i + 1 < len(rounds) else None
    return rounds[0] if rounds else None


def _admin_target(target: str | None) -> tuple[str, dict] | None:
    if not target:
        return None
    key = target.strip().casefold()
    targets = sheets.get_admin_development_targets()
    for team in targets["teams"]:
        if team.strip().casefold() == key:
            return "team", {"name": team, "team": team, "category": "team"}
    for driver in targets["drivers"]:
        if driver.strip().casefold() == key:
            return "driver", {"name": driver, "team": "", "category": "driver"}
    return None


class PremiumCenter(commands.GroupCog, name="race"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        super().__init__()

    @app_commands.command(name="weekend", description="Tampilkan Race Weekend Center premium.")
    async def weekend(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=False)
        guild_id = str(interaction.guild_id)
        cfg = await asyncio.to_thread(sheets.get_guild_config, guild_id)
        rounds = await asyncio.to_thread(sheets.get_calendar, guild_id)
        current = cfg.get("current_round") if cfg else ""
        cur = next((r for r in rounds if str(r["round"]) == str(current)), None)
        nxt = _next_round(rounds, current)
        image = await asyncio.to_thread(render_race_center, cur, nxt)
        await interaction.followup.send(file=discord.File(image, filename="race-weekend.png"))

    @app_commands.command(name="profile", description="Tampilkan Team/Driver Profile premium.")
    @app_commands.describe(target="Admin: nama Team atau Driver yang ingin dilihat.")
    async def profile(self, interaction: discord.Interaction, target: str | None = None):
        await interaction.response.defer(ephemeral=False)
        is_admin = await asyncio.to_thread(sheets.is_admin_member, str(interaction.user.id))

        if is_admin:
            selected = await asyncio.to_thread(_admin_target, target)
            if target and not selected:
                await interaction.followup.send("Target tidak ditemukan. Pakai nama Team/Driver yang terdaftar.", ephemeral=True)
                return
            if not selected:
                await interaction.followup.send(
                    "Admin: isi target dengan nama Team atau Driver untuk membuka profile.",
                    ephemeral=True,
                )
                return
            scope, member = selected
            development = await asyncio.to_thread(
                sheets.read_team_development if scope == "team" else sheets.read_driver_development,
                member["team"] if scope == "team" else member["name"],
            )
        else:
            if target:
                await interaction.followup.send("Parameter target hanya bisa dipakai Admin.", ephemeral=True)
                return
            member = await asyncio.to_thread(sheets.get_member_by_discord_id, str(interaction.user.id))
            if not member or member["status"].strip().lower() not in {"", "active"}:
                await interaction.followup.send("Akun kamu belum punya profile aktif.", ephemeral=True)
                return
            access = await asyncio.to_thread(sheets.get_member_development_access, str(interaction.user.id))
            if not access or access["scope"] == "admin":
                await interaction.followup.send("Profile Development hanya tersedia untuk Team/Driver.", ephemeral=True)
                return
            development = access["development"]

        image = await asyncio.to_thread(render_profile, member, development)
        await interaction.followup.send(file=discord.File(image, filename="profile.png"))

    @app_commands.command(name="history", description="Tampilkan Development History.")
    @app_commands.describe(target="Admin: nama Team atau Driver yang ingin dilihat.")
    async def history(self, interaction: discord.Interaction, target: str | None = None):
        await interaction.response.defer(ephemeral=False)
        is_admin = await asyncio.to_thread(sheets.is_admin_member, str(interaction.user.id))

        if is_admin:
            selected = await asyncio.to_thread(_admin_target, target)
            if target and not selected:
                await interaction.followup.send("Target tidak ditemukan. Pakai nama Team/Driver yang terdaftar.", ephemeral=True)
                return
            if not selected:
                await interaction.followup.send(
                    "Admin: isi target dengan nama Team atau Driver untuk membuka history.",
                    ephemeral=True,
                )
                return
            _, member = selected
            history_target = member["team"] if member["category"] == "team" else member["name"]
        else:
            if target:
                await interaction.followup.send("Parameter target hanya bisa dipakai Admin.", ephemeral=True)
                return
            member = await asyncio.to_thread(sheets.get_member_by_discord_id, str(interaction.user.id))
            if not member or member["status"].strip().lower() not in {"", "active"}:
                await interaction.followup.send("Akun kamu belum punya profile aktif.", ephemeral=True)
                return
            history_target = (
                member["team"]
                if member["category"].strip().lower() in {"team", "team owner", "principal"}
                else member["name"]
            )

        rows = await asyncio.to_thread(get_development_history, history_target)
        image = await asyncio.to_thread(render_history, history_target, rows)
        await interaction.followup.send(file=discord.File(image, filename="development-history.png"))

    @app_commands.command(name="hall", description="Tampilkan Hall of Fame season.")
    async def hall(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=False)
        rows = await asyncio.to_thread(get_hall_of_fame)
        image = await asyncio.to_thread(render_hall, rows)
        await interaction.followup.send(file=discord.File(image, filename="hall-of-fame.png"))

    @app_commands.command(name="hall-input", description="Admin: input satu record Hall of Fame.")
    @app_commands.describe(
        season="Nomor season",
        record_type="TEAM atau DRIVER",
        rank="Posisi akhir",
        team="Nama Team",
        driver="Nama Driver, wajib untuk type DRIVER",
        total="Total Upgrade pada record tersebut",
    )
    @app_commands.choices(record_type=[
        app_commands.Choice(name="TEAM", value="TEAM"),
        app_commands.Choice(name="DRIVER", value="DRIVER"),
    ])
    async def hall_input(
        self,
        interaction: discord.Interaction,
        season: app_commands.Range[int, 1, 9999],
        record_type: app_commands.Choice[str],
        rank: app_commands.Range[int, 1, 9999],
        team: str,
        driver: str = "",
        total: float = 0,
    ):
        allowed = await asyncio.to_thread(sheets.is_admin_member, str(interaction.user.id))
        if not allowed:
            await interaction.response.send_message("Khusus Admin.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            result = await asyncio.to_thread(
                add_hall_of_fame_record,
                season=int(season),
                record_type=record_type.value,
                rank=int(rank),
                team=team,
                driver=driver,
                total=float(total),
            )
        except ValueError as e:
            await interaction.followup.send(str(e), ephemeral=True)
            return
        except Exception:
            await interaction.followup.send("Gagal menyimpan record Hall of Fame.", ephemeral=True)
            return

        label = result["driver"] if result["type"] == "DRIVER" else result["team"]
        image = await asyncio.to_thread(render_hall, await asyncio.to_thread(get_hall_of_fame))
        await interaction.followup.send(
            f"Hall of Fame tersimpan: S{result['season']} • {result['type']} • #{result['rank']} • {label} "
            f"({result['total']:g} upgrade).",
            file=discord.File(image, filename="hall-of-fame-updated.png"),
            ephemeral=True,
        )

    @app_commands.command(name="control", description="Admin: tampilkan FIA Control Center.")
    async def control(self, interaction: discord.Interaction):
        allowed = await asyncio.to_thread(sheets.is_admin_member, str(interaction.user.id))
        if not allowed:
            await interaction.response.send_message("Khusus Admin.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        cfg = await asyncio.to_thread(sheets.get_development_config)
        rounds = await asyncio.to_thread(sheets.get_calendar, str(interaction.guild_id))
        history_count = await asyncio.to_thread(get_history_count)
        audit = await asyncio.to_thread(get_audit_log)
        image = await asyncio.to_thread(render_control, cfg, len(rounds), history_count, len(audit))
        await interaction.followup.send(file=discord.File(image, filename="fia-control-center.png"), ephemeral=True)

    @app_commands.command(name="audit", description="Admin: tampilkan Development Audit Log.")
    async def audit(self, interaction: discord.Interaction):
        allowed = await asyncio.to_thread(sheets.is_admin_member, str(interaction.user.id))
        if not allowed:
            await interaction.response.send_message("Khusus Admin.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        rows = await asyncio.to_thread(get_audit_log)
        image = await asyncio.to_thread(render_audit, rows)
        await interaction.followup.send(file=discord.File(image, filename="development-audit.png"), ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(PremiumCenter(bot))
