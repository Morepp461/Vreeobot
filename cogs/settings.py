from __future__ import annotations

import asyncio

import discord
from discord import app_commands
from discord.ext import commands

import sheets


class Settings(commands.GroupCog, name="absen"):
    """Semua pengaturan bot absen, lewat /absen ..."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        super().__init__()

    @app_commands.command(name="set-channel", description="Set channel tempat tombol absen otomatis muncul tiap jam 6 pagi")
    @app_commands.checks.has_permissions(administrator=True)
    async def set_channel(self, interaction: discord.Interaction, channel: discord.TextChannel):
        await interaction.response.defer(ephemeral=True, thinking=False)
        await asyncio.to_thread(sheets.upsert_guild_config, str(interaction.guild_id), channel_id=channel.id)
        await interaction.followup.send(f"Channel absen di-set ke {channel.mention} ✅", ephemeral=True)

    @app_commands.command(name="set-role", description="Set role yang wajib absen (dipakai untuk reminder)")
    @app_commands.checks.has_permissions(administrator=True)
    async def set_role(self, interaction: discord.Interaction, role: discord.Role):
        await interaction.response.defer(ephemeral=True, thinking=False)
        await asyncio.to_thread(sheets.upsert_guild_config, str(interaction.guild_id), role_id=role.id)
        await interaction.followup.send(f"Role wajib absen di-set ke {role.mention} ✅", ephemeral=True)

    @app_commands.command(name="set-reminder", description="Aktifkan reminder DM jam sekian (WIB) buat yang belum absen")
    @app_commands.checks.has_permissions(administrator=True)
    async def set_reminder(
        self,
        interaction: discord.Interaction,
        jam: app_commands.Range[int, 0, 23],
        menit: app_commands.Range[int, 0, 59] = 0,
    ):
        await interaction.response.defer(ephemeral=True, thinking=False)
        await asyncio.to_thread(
            sheets.upsert_guild_config,
            str(interaction.guild_id),
            reminder_hour=jam,
            reminder_minute=menit,
            reminder_enabled="TRUE",
        )
        await interaction.followup.send(f"Reminder di-set jam {jam:02d}:{menit:02d} WIB ✅", ephemeral=True)

    @app_commands.command(name="reminder-off", description="Matikan reminder DM")
    @app_commands.checks.has_permissions(administrator=True)
    async def reminder_off(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=False)
        await asyncio.to_thread(sheets.upsert_guild_config, str(interaction.guild_id), reminder_enabled="FALSE")
        await interaction.followup.send("Reminder dimatikan ✅", ephemeral=True)

    @app_commands.command(name="status", description="Lihat pengaturan absen server ini saat ini")
    async def status(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=False)
        cfg = await asyncio.to_thread(sheets.get_guild_config, str(interaction.guild_id))
        if not cfg:
            await interaction.followup.send(
                "Belum ada pengaturan buat server ini. Mulai dari `/absen set-channel`.", ephemeral=True
            )
            return
        channel = f"<#{cfg['channel_id']}>" if cfg["channel_id"] else "belum di-set"
        role = f"<@&{cfg['role_id']}>" if cfg["role_id"] else "belum di-set"
        reminder = (
            f"jam {cfg['reminder_hour']}:{cfg['reminder_minute']} WIB"
            if cfg["reminder_enabled"] == "TRUE"
            else "nonaktif"
        )
        await interaction.followup.send(
            f"**Pengaturan Absen**\nChannel: {channel}\nRole wajib absen: {role}\nReminder: {reminder}",
            ephemeral=True,
        )

    @app_commands.command(name="post-now", description="[Testing] Munculin tombol absen sekarang, tanpa nunggu jam 6 pagi")
    @app_commands.checks.has_permissions(administrator=True)
    async def post_now(self, interaction: discord.Interaction):
        from cogs.absen import build_embed, AbsenView  # import lokal biar hindari circular import

        await interaction.response.send_message(embed=build_embed(), view=AbsenView())


async def setup(bot: commands.Bot):
    await bot.add_cog(Settings(bot))
