from __future__ import annotations
import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo
import discord
from discord.ext import commands, tasks
import attendance_store as store

WIB = ZoneInfo("Asia/Jakarta")

class Reminder(commands.Cog):
    def __init__(self, bot): self.bot = bot
    async def cog_load(self): self.reminder_loop.start()
    def cog_unload(self): self.reminder_loop.cancel()

    @tasks.loop(minutes=1)
    async def reminder_loop(self):
        now = datetime.now(WIB)
        try:
            for event in await asyncio.to_thread(store.open_events):
                guild = self.bot.get_guild(int(event["guild_id"]))
                if not guild: continue
                cfg = await asyncio.to_thread(store.config, str(guild.id))
                if not cfg.get("reminder_enabled") or cfg.get("reminder_hour") is None or cfg.get("reminder_minute") is None: continue
                if (now.hour, now.minute) != (int(cfg["reminder_hour"]), int(cfg["reminder_minute"])) or event.get("reminder_sent"): continue
                data = await asyncio.to_thread(store.bundle, event["id"])
                if not data: continue
                checked = {str(r["discord_user_id"]) for r in data["absences"]}
                await asyncio.to_thread(store.mark_reminder, event["id"])
                closes = datetime.fromisoformat(event["closes_at"].replace("Z", "+00:00"))
                for snapshot in data["members"]:
                    uid = str(snapshot["discord_user_id"])
                    if uid in checked: continue
                    member = guild.get_member(int(uid))
                    if not member: continue
                    try:
                        await member.send("Kamu belum check-in untuk event **" + (event.get("message") or "absensi") +
                                          "** di **" + guild.name + "**. Batas: <t:" + str(int(closes.timestamp())) + ":R>.")
                    except (discord.Forbidden, discord.HTTPException): pass
        except Exception as exc: print("ABSEN REMINDER FAILED:", exc)

    @reminder_loop.before_loop
    async def before_reminder_loop(self): await self.bot.wait_until_ready()

async def setup(bot): await bot.add_cog(Reminder(bot))
