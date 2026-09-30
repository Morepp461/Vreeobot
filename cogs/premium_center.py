from __future__ import annotations

import asyncio

import discord
from discord import app_commands
from discord.ext import commands

import sheets
from premium_data import (
    add_hall_of_fame_entry,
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
    render_team_profile_premio,
    render_team_profile_zwei,
)


def _next_round(rounds, current):
    for i, item in enumerate(rounds):
        if str(item["round"]) == str(current):
            return rounds[i + 1] if i + 1 < len(rounds) else None
    return rounds[0] if rounds else None


def _resolve_admin_target(target: str) -> tuple[str, dict] | None:
    key = target.strip().casefold()
    if not key:
        return None
    targets = sheets.get_admin_development_targets()
    if key in {x.strip().casefold() for x in targets["teams"]}:
        return "team", sheets.read_team_development(target)
    if key in {x.strip().casefold() for x in targets["drivers"]}:
        return "driver", sheets.read_driver_development(target)
    return None


class HallInputModal(discord.ui.Modal, title="Input Hall of Fame"):
    season = discord.ui.TextInput(label="Season", placeholder="Contoh: 1", max_length=4)
    entry_type = discord.ui.TextInput(label="Type", placeholder="TEAM atau DRIVER", max_length=6)
    team = discord.ui.TextInput(label="Team", placeholder="Wajib untuk TEAM dan DRIVER", max_length=100)
    driver = discord.ui.TextInput(label="Driver", placeholder="Wajib jika type DRIVER", required=False, max_length=100)
    total = discord.ui.TextInput(label="Total Upgrade", placeholder="Contoh: 42", max_length=12)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        if not await asyncio.to_thread(sheets.is_admin_member, str(interaction.user.id)):
            await interaction.response.send_message("Khusus Admin.", ephemeral=True)
            return
        try:
            await asyncio.to_thread(
                add_hall_of_fame_entry,
                season=int(self.season.value.strip()),
                entry_type=self.entry_type.value.strip(),
                rank=1,
                team=self.team.value.strip(),
                driver=self.driver.value.strip(),
                total=float(self.total.value.strip().replace(",", ".")),
                actor=str(interaction.user),
            )
        except (ValueError, TypeError) as exc:
            await interaction.followup.send(f"Input ditolak: {exc}", ephemeral=True)
            return
        await interaction.followup.send(
            "Hall of Fame berhasil ditambahkan ke Google Sheets. 🏆",
            ephemeral=True,
        )


class PremiumCenter(commands.GroupCog, name="race-center"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        super().__init__()

    @app_commands.command(name="weekend", description="Tampilkan Race Weekend Center.")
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

    @app_commands.command(name="profile", description="Tampilkan profile Team/Driver.")
    @app_commands.describe(target="Khusus Admin: nama Team atau Driver yang ingin dilihat.")
    async def profile(self, interaction: discord.Interaction, target: str = ""):
        await interaction.response.defer(ephemeral=False)
        member = await asyncio.to_thread(sheets.get_member_by_discord_id, str(interaction.user.id))
        if not member or member["status"].strip().lower() not in {"", "active"}:
            await interaction.followup.send("Akun kamu belum punya profile aktif.", ephemeral=True)
            return

        is_admin = await asyncio.to_thread(sheets.is_admin_member, str(interaction.user.id))
        if is_admin:
            if not target.strip():
                await interaction.followup.send("Admin: isi target dengan nama Team atau Driver.", ephemeral=True)
                return
            resolved = await asyncio.to_thread(_resolve_admin_target, target)
            if not resolved:
                await interaction.followup.send("Target tidak ditemukan di daftar Development aktif.", ephemeral=True)
                return
            scope, dev = resolved
            if scope == "team":
                dev = await asyncio.to_thread(sheets.read_team_development, target, True)
            admin_member = {
                "name": target if scope == "driver" else "",
                "team": target,
                "category": "driver" if scope == "driver" else "team",
            }
            if scope == "team":
                premio_image = await asyncio.to_thread(render_team_profile_premio, admin_member, dev)
                zwei_image = await asyncio.to_thread(render_team_profile_zwei, admin_member, dev)
                await interaction.followup.send(
                    files=[
                        discord.File(premio_image, filename="profile-premio.png"),
                        discord.File(zwei_image, filename="profile-zwei.png"),
                    ]
                )
            else:
                image = await asyncio.to_thread(render_profile, admin_member, dev)
                await interaction.followup.send(file=discord.File(image, filename="profile.png"))
            return

        access = await asyncio.to_thread(sheets.get_member_development_access, str(interaction.user.id))
        if not access or access["scope"] == "admin":
            await interaction.followup.send("Profile Development hanya tersedia untuk Team/Driver.", ephemeral=True)
            return
        if access["scope"] == "team":
            access["development"] = await asyncio.to_thread(
                sheets.read_team_development, member["team"], True
            )
            premio_image = await asyncio.to_thread(
                render_team_profile_premio, member, access["development"]
            )
            zwei_image = await asyncio.to_thread(
                render_team_profile_zwei, member, access["development"]
            )
            await interaction.followup.send(
                files=[
                    discord.File(premio_image, filename="profile-premio.png"),
                    discord.File(zwei_image, filename="profile-zwei.png"),
                ]
            )
        else:
            image = await asyncio.to_thread(render_profile, member, access["development"])
            await interaction.followup.send(file=discord.File(image, filename="profile.png"))

    @app_commands.command(name="history", description="Tampilkan Development History.")
    @app_commands.describe(target="Khusus Admin: nama Team atau Driver.")
    async def history(self, interaction: discord.Interaction, target: str = ""):
        await interaction.response.defer(ephemeral=False)
        is_admin = await asyncio.to_thread(sheets.is_admin_member, str(interaction.user.id))
        if is_admin:
            if not target.strip():
                await interaction.followup.send("Admin: isi target dengan nama Team atau Driver.", ephemeral=True)
                return
            resolved = await asyncio.to_thread(_resolve_admin_target, target)
            if not resolved:
                await interaction.followup.send("Target tidak ditemukan di daftar Development aktif.", ephemeral=True)
                return
            rows = await asyncio.to_thread(get_development_history, target)
            image = await asyncio.to_thread(render_history, target, rows)
            await interaction.followup.send(file=discord.File(image, filename="development-history.png"))
            return

        member = await asyncio.to_thread(sheets.get_member_by_discord_id, str(interaction.user.id))
        if not member or member["status"].strip().lower() not in {"", "active"}:
            await interaction.followup.send("Akun kamu belum punya profile aktif.", ephemeral=True)
            return
        target_name = member["team"] if member["category"].strip().lower() in {"team", "team owner", "principal"} else member["name"]
        rows = await asyncio.to_thread(get_development_history, target_name)
        image = await asyncio.to_thread(render_history, target_name, rows)
        await interaction.followup.send(file=discord.File(image, filename="development-history.png"))

    @app_commands.command(name="hall", description="Tampilkan Hall of Fame.")
    async def hall(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=False)
        rows = await asyncio.to_thread(get_hall_of_fame)
        image = await asyncio.to_thread(render_hall, rows)
        await interaction.followup.send(file=discord.File(image, filename="hall-of-fame.png"))

    @app_commands.command(name="hall-input", description="Admin: input record Hall of Fame.")
    async def hall_input(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        allowed = await asyncio.to_thread(sheets.is_admin_member, str(interaction.user.id))
        if not allowed:
            await interaction.followup.send("Khusus Admin.", ephemeral=True)
            return
        await interaction.edit_original_response(view=None)
        await interaction.followup.send("Form Hall of Fame siap diisi.", ephemeral=True)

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
