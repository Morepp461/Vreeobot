import asyncio

import discord
from discord import app_commands
from discord.ext import commands

import sheets


class DevelopmentAdmin(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _require_admin(self, interaction: discord.Interaction) -> bool:
        allowed = await asyncio.to_thread(sheets.is_admin_member, str(interaction.user.id))
        if not allowed:
            await interaction.response.send_message("Khusus Admin.", ephemeral=True)
            return False
        return True

    @app_commands.command(name="development-open", description="Admin: buka Development/Balance.")
    async def development_open(self, interaction: discord.Interaction):
        if not await self._require_admin(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        cfg = await asyncio.to_thread(sheets.get_development_config)
        if cfg["open"]:
            await interaction.followup.send(
                f"Development sudah OPEN. Season {cfg['season']}, periode {cfg['period']}.",
                ephemeral=True,
            )
            return
        await asyncio.to_thread(sheets.set_development_config, open=True)
        await interaction.followup.send(
            f"Development dibuka. Season {cfg['season']}, periode {cfg['period']} ✅",
            ephemeral=True,
        )

    @app_commands.command(name="development-close", description="Admin: tutup Development/Balance.")
    async def development_close(self, interaction: discord.Interaction):
        if not await self._require_admin(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        cfg = await asyncio.to_thread(sheets.get_development_config)
        if not cfg["open"]:
            await interaction.followup.send("Development sudah CLOSED.", ephemeral=True)
            return
        await asyncio.to_thread(sheets.set_development_config, open=False)
        await interaction.followup.send(
            f"Development ditutup. Season {cfg['season']}, periode {cfg['period']} 🔒",
            ephemeral=True,
        )

    @app_commands.command(name="development-period", description="Admin: set periode balancing aktif (1-7).")
    @app_commands.describe(periode="Nomor periode balancing, 1 sampai 7")
    async def development_period(
        self,
        interaction: discord.Interaction,
        periode: app_commands.Range[int, 1, 7],
    ):
        if not await self._require_admin(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        await asyncio.to_thread(sheets.set_development_config, period=int(periode))
        await interaction.followup.send(
            f"Periode balancing aktif di-set ke **{periode}**. Pastikan Development OPEN sebelum member melakukan upgrade. ✅",
            ephemeral=True,
        )

    @app_commands.command(name="development-cap", description="Admin: ubah Development Cap season aktif.")
    @app_commands.describe(premio_team_cap="Cap Team Development PREMIO", zwei_team_cap="Cap Team Development ZWEI", driver_cap="Cap Driver Development")
    async def development_cap(
        self,
        interaction: discord.Interaction,
        premio_team_cap: app_commands.Range[int, 1, 1000],
        zwei_team_cap: app_commands.Range[int, 1, 1000],
        driver_cap: app_commands.Range[int, 1, 1000],
    ):
        if not await self._require_admin(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        cfg = await asyncio.to_thread(sheets.get_development_config)
        if cfg["open"]:
            await interaction.followup.send(
                "Tutup Development/Balance dulu sebelum mengubah cap season.",
                ephemeral=True,
            )
            return
        try:
            await asyncio.to_thread(
                sheets.set_development_config,
                premio_team_cap=int(premio_team_cap),
                zwei_team_cap=int(zwei_team_cap),
                driver_cap=int(driver_cap),
            )
        except ValueError as e:
            await interaction.followup.send(str(e), ephemeral=True)
            return
        await interaction.followup.send(
            f"Cap season **{cfg['season']}** diubah: PREMIO **{premio_team_cap}**, ZWEI **{zwei_team_cap}**, Driver **{driver_cap}**. ✅",
            ephemeral=True,
        )

    @app_commands.command(name="development-status", description="Admin: lihat status season, balancing, dan cap.")
    async def development_status(self, interaction: discord.Interaction):
        if not await self._require_admin(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        cfg = await asyncio.to_thread(sheets.get_development_config)
        state = "OPEN" if cfg["open"] else "CLOSED"
        await interaction.followup.send(
            f"**Development Status**\n"
            f"Season: **{cfg['season']}**\n"
            f"Balancing: **{state}**\n"
            f"Periode: **{cfg['period']}**\n"
            f"PREMIO Team Cap: **{_fmt(cfg['premio_team_cap'])}**\n"
            f"ZWEI Team Cap: **{_fmt(cfg['zwei_team_cap'])}**\n"
            f"Driver Cap: **{_fmt(cfg['driver_cap'])}**",
            ephemeral=True,
        )


def _fmt(value):
    value = float(value)
    return str(int(value)) if value.is_integer() else f"{value:g}"


async def setup(bot: commands.Bot):
    await bot.add_cog(DevelopmentAdmin(bot))
