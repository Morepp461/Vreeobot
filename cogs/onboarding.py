from __future__ import annotations

import asyncio

import discord
from discord import app_commands
from discord.ext import commands

from admin_checks import require_admin

import sheets


class OnboardingMessageModal(discord.ui.Modal, title="Custom Pesan Onboarding"):
    def __init__(self, current_message: str):
        super().__init__()
        self.message_input.default = current_message[:4000]

    message_input = discord.ui.TextInput(
        label="Isi pesan DM (Markdown Discord didukung)",
        style=discord.TextStyle.paragraph,
        max_length=4000,
    )

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=False)
        await asyncio.to_thread(
            sheets.upsert_guild_config, str(interaction.guild_id), onboarding_message=str(self.message_input)
        )
        await interaction.followup.send("Pesan onboarding di-update ✅", ephemeral=True)


class Onboarding(commands.GroupCog, name="onboarding"):
    """DM checklist otomatis buat member baru, lewat /onboarding ..."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        super().__init__()

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if member.bot:
            return
        try:
            welcome_rows = await asyncio.to_thread(
                sheets.supabase_select, "welcome_configs",
                f"?guild_id=eq.{member.guild.id}&enabled=eq.true&limit=1"
            )
            if isinstance(welcome_rows, list) and welcome_rows:
                return
            cfg = await asyncio.to_thread(sheets.get_guild_config, str(member.guild.id))
        except Exception as e:
            print(f"Gagal ambil config onboarding: {e}")
            return

        if not cfg or cfg.get("onboarding_enabled") != "TRUE":
            return

        embed = discord.Embed(
            title=f"👋 Selamat datang di {member.guild.name}!",
            description=cfg.get("onboarding_message") or sheets.DEFAULT_ONBOARDING_MESSAGE,
            color=discord.Color.blurple(),
        )
        try:
            await member.send(embed=embed)
        except discord.Forbidden:
            pass  # DM member ditutup, skip aja

    @app_commands.command(name="toggle", description="Nyalain/matiin DM onboarding otomatis buat member baru")
    @require_admin(administrator=True)
    async def toggle(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=False)
        guild_id = str(interaction.guild_id)
        cfg = await asyncio.to_thread(sheets.get_guild_config, guild_id)
        currently_on = cfg and cfg.get("onboarding_enabled") == "TRUE"
        new_state = "FALSE" if currently_on else "TRUE"
        await asyncio.to_thread(sheets.upsert_guild_config, guild_id, onboarding_enabled=new_state)
        status = "dimatikan ❌" if currently_on else "dinyalain ✅"
        await interaction.followup.send(f"DM onboarding otomatis {status}", ephemeral=True)

    @app_commands.command(name="set-message", description="Custom isi pesan DM onboarding (buka form)")
    @require_admin(administrator=True)
    async def set_message(self, interaction: discord.Interaction):
        guild_id = str(interaction.guild_id)
        cfg = await asyncio.to_thread(sheets.get_guild_config, guild_id)
        current = cfg.get("onboarding_message") if cfg else sheets.DEFAULT_ONBOARDING_MESSAGE
        await interaction.response.send_modal(OnboardingMessageModal(current or sheets.DEFAULT_ONBOARDING_MESSAGE))

    @app_commands.command(name="preview", description="Lihat preview pesan onboarding (dikirim ke DM kamu sendiri)")
    @require_admin(administrator=True)
    async def preview(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=False)
        guild_id = str(interaction.guild_id)
        cfg = await asyncio.to_thread(sheets.get_guild_config, guild_id)
        message = cfg.get("onboarding_message") if cfg else sheets.DEFAULT_ONBOARDING_MESSAGE

        embed = discord.Embed(
            title=f"👋 Selamat datang di {interaction.guild.name}!",
            description=message or sheets.DEFAULT_ONBOARDING_MESSAGE,
            color=discord.Color.blurple(),
        )
        try:
            await interaction.user.send(embed=embed)
            await interaction.followup.send("Preview udah dikirim ke DM kamu ✅", ephemeral=True)
        except discord.Forbidden:
            await interaction.followup.send("Gagal kirim DM (DM kamu ketutup).", ephemeral=True)

    @app_commands.command(name="status", description="Lihat status onboarding saat ini")
    async def status(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=False)
        cfg = await asyncio.to_thread(sheets.get_guild_config, str(interaction.guild_id))
        enabled = cfg and cfg.get("onboarding_enabled") == "TRUE"
        await interaction.followup.send(
            f"Status: {'🟢 nyala' if enabled else '🔴 mati'}\n"
            f"Pakai `/onboarding preview` buat liat isi pesannya.",
            ephemeral=True,
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(Onboarding(bot))
