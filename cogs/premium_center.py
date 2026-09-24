from __future__ import annotations

import asyncio

import discord
from discord import app_commands
from discord.ext import commands

import sheets
from premium_data import get_audit_log, get_development_history, get_hall_of_fame
from premium_graphics import (
    render_audit, render_control, render_hall, render_history,
    render_profile, render_race_center,
)


def _next_round(rounds, current):
    for i, item in enumerate(rounds):
        if str(item["round"]) == str(current):
            return rounds[i + 1] if i + 1 < len(rounds) else None
    return rounds[0] if rounds else None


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
    async def profile(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=False)
        member = await asyncio.to_thread(sheets.get_member_by_discord_id, str(interaction.user.id))
        if not member or member["status"].strip().lower() not in {"", "active"}:
            await interaction.followup.send("Akun kamu belum punya profile aktif.", ephemeral=True)
            return
        access = await asyncio.to_thread(sheets.get_member_development_access, str(interaction.user.id))
        if not access or access["scope"] == "admin":
            await interaction.followup.send("Profile Development hanya tersedia untuk Team/Driver.", ephemeral=True)
            return
        image = await asyncio.to_thread(render_profile, member, access["development"])
        await interaction.followup.send(file=discord.File(image, filename="profile.png"))

    @app_commands.command(name="history", description="Tampilkan Development History milikmu.")
    async def history(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=False)
        member = await asyncio.to_thread(sheets.get_member_by_discord_id, str(interaction.user.id))
        if not member or member["status"].strip().lower() not in {"", "active"}:
            await interaction.followup.send("Akun kamu belum punya profile aktif.", ephemeral=True)
            return
        target = member["team"] if member["category"].strip().lower() in {"team", "team owner", "principal"} else member["name"]
        rows = await asyncio.to_thread(get_development_history, target)
        image = await asyncio.to_thread(render_history, target, rows)
        await interaction.followup.send(file=discord.File(image, filename="development-history.png"))

    @app_commands.command(name="hall", description="Tampilkan Hall of Fame season.")
    async def hall(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=False)
        rows = await asyncio.to_thread(get_hall_of_fame)
        image = await asyncio.to_thread(render_hall, rows)
        await interaction.followup.send(file=discord.File(image, filename="hall-of-fame.png"))

    @app_commands.command(name="control", description="Admin: tampilkan FIA Control Center.")
    async def control(self, interaction: discord.Interaction):
        allowed = await asyncio.to_thread(sheets.is_admin_member, str(interaction.user.id))
        if not allowed:
            await interaction.response.send_message("Khusus Admin.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        cfg = await asyncio.to_thread(sheets.get_development_config)
        rounds = await asyncio.to_thread(sheets.get_calendar, str(interaction.guild_id))
        history = await asyncio.to_thread(get_development_history, "__CONTROL_UNUSED__")
        audit = await asyncio.to_thread(get_audit_log)
        image = await asyncio.to_thread(render_control, cfg, len(rounds), len(history), len(audit))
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
