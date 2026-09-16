from __future__ import annotations

import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import discord
from discord.ext import commands, tasks

import sheets

WIB = ZoneInfo("Asia/Jakarta")


class Reminder(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self):
        self.reminder_loop.start()

    def cog_unload(self):
        self.reminder_loop.cancel()

    @tasks.loop(minutes=1)
    async def reminder_loop(self):
        now = datetime.now(WIB)
        for guild in self.bot.guilds:
            cfg = await asyncio.to_thread(sheets.get_guild_config, str(guild.id))
            if not cfg or cfg.get("reminder_enabled") != "TRUE":
                continue
            if cfg.get("reminder_hour", "") == "" or cfg.get("reminder_minute", "") == "":
                continue
            if now.hour != int(cfg["reminder_hour"]) or now.minute != int(cfg["reminder_minute"]):
                continue
            if not cfg.get("role_id"):
                continue

            role = guild.get_role(int(cfg["role_id"]))
            if role is None:
                continue

            absen_day = sheets.current_absen_day(now)
            sudah_absen = await asyncio.to_thread(sheets.get_absen_user_ids, str(guild.id), absen_day)

            for member in role.members:
                if member.bot or str(member.id) in sudah_absen:
                    continue
                try:
                    await member.send(
                        f"Hai {member.display_name}, kamu belum absen hari ini di **{guild.name}**. "
                        "Jangan lupa klik tombol absen ya! 🙏"
                    )
                except discord.Forbidden:
                    pass  # DM member ditutup, skip aja

    @reminder_loop.before_loop
    async def before_reminder_loop(self):
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot):
    await bot.add_cog(Reminder(bot))
