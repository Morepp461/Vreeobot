from __future__ import annotations

import asyncio
from datetime import datetime, time as dtime
from zoneinfo import ZoneInfo

import discord
from discord.ext import commands, tasks

import sheets

WIB = ZoneInfo("Asia/Jakarta")
POST_TIME = dtime(hour=6, minute=0, tzinfo=WIB)  # jam 06:00 WIB, tiap hari, otomatis selamanya


def build_embed(custom_message: str) -> discord.Embed:
    today_str = datetime.now(WIB).strftime("%A, %d %B %Y")
    return discord.Embed(
        title="📋 Absensi Harian",
        description=f"{custom_message}\n\n**{today_str}**\nBerlaku sampai jam 06:00 WIB besok.",
        color=discord.Color.green(),
    )


class AbsenView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)  # persistent, tetap aktif walau bot restart

    @discord.ui.button(label="✅ Absen Hadir", style=discord.ButtonStyle.success, custom_id="absen_button")
    async def absen_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        # Defer dulu biar gak kena limit 3 detik dari Discord, karena panggilan
        # ke Google Sheets di bawah ini butuh waktu network yang variatif.
        await interaction.response.defer(ephemeral=True, thinking=False)

        member = interaction.user
        guild_id = str(interaction.guild_id)
        user_id = str(member.id)
        absen_day = sheets.current_absen_day()

        nickname = member.display_name if isinstance(member, discord.Member) else member.name
        username = member.name if member.discriminator == "0" else f"{member.name}#{member.discriminator}"
        role_name = member.top_role.name if isinstance(member, discord.Member) and member.top_role else "-"

        try:
            sudah = await asyncio.to_thread(sheets.already_absen, guild_id, user_id, absen_day)
        except Exception as e:
            await interaction.followup.send(f"Gagal konek ke spreadsheet: `{e}`", ephemeral=True)
            return

        if sudah:
            await interaction.followup.send("Kamu sudah absen untuk periode ini ✅", ephemeral=True)
            return

        try:
            await asyncio.to_thread(
                sheets.record_absen, guild_id, absen_day, nickname, username, user_id, role_name
            )
        except Exception as e:
            await interaction.followup.send(f"Gagal simpan absen: `{e}`", ephemeral=True)
            return

        await interaction.followup.send(f"Absen berhasil dicatat, **{nickname}**! 🎉", ephemeral=False)


class Absen(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self):
        self.bot.add_view(AbsenView())
        self.daily_post.start()

    def cog_unload(self):
        self.daily_post.cancel()

    @tasks.loop(time=POST_TIME)
    async def daily_post(self):
        for guild in self.bot.guilds:
            cfg = await asyncio.to_thread(sheets.get_guild_config, str(guild.id))
            if not cfg or not cfg.get("channel_id"):
                continue
            channel = guild.get_channel(int(cfg["channel_id"]))
            if channel is None:
                continue

            content = None
            allowed_mentions = discord.AllowedMentions.none()
            if cfg.get("role_id"):
                role = guild.get_role(int(cfg["role_id"]))
                if role is not None:
                    content = role.mention
                    allowed_mentions = discord.AllowedMentions(roles=True)

            await channel.send(
                content=content,
                embed=build_embed(cfg.get("absen_message", sheets.DEFAULT_MESSAGE)),
                view=AbsenView(),
                allowed_mentions=allowed_mentions,
            )

    @daily_post.before_loop
    async def before_daily_post(self):
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot):
    await bot.add_cog(Absen(bot))
