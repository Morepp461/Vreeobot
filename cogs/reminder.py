from __future__ import annotations
import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo
import discord
from discord.ext import commands, tasks
import attendance_store as store

WIB = ZoneInfo("Asia/Jakarta")
MENTION_CHUNK_LIMIT = 1800


def mention_chunks(members):
    chunks, current, length = [], [], 0
    for member in members:
        mention = member.mention
        extra = len(mention) + (1 if current else 0)
        if current and length + extra > MENTION_CHUNK_LIMIT:
            chunks.append(current)
            current, length = [], 0
            extra = len(mention)
        current.append(member)
        length += extra
    if current:
        chunks.append(current)
    return chunks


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
                checked = {str(row["discord_user_id"]) for row in data["absences"]}
                pending = []
                for snapshot in data["members"]:
                    uid = str(snapshot["discord_user_id"])
                    if uid in checked: continue
                    member = guild.get_member(int(uid))
                    if member and not member.bot:
                        pending.append(member)

                if not pending:
                    await asyncio.to_thread(store.mark_reminder, event["id"])
                    continue

                channel = guild.get_channel(int(event["channel_id"]))
                if channel is None:
                    try: channel = await self.bot.fetch_channel(int(event["channel_id"]))
                    except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
                        print("ABSEN REMINDER CHANNEL UNAVAILABLE:", event["id"], exc)
                        continue

                closes = datetime.fromisoformat(event["closes_at"].replace("Z", "+00:00"))
                image_url = cfg.get("reminder_image_url")
                chunks = mention_chunks(pending)
                for index, chunk in enumerate(chunks, start=1):
                    embed = discord.Embed(
                        title="Absen atau namamu abadi di channel ini? 🗿",
                        description="Mereka belum absen nih, bantu follow up yahh.... **%s**.\nBatas absensi: <t:%d:F> (<t:%d:R>)." % (
                            (event.get("message") or "event absensi")[:500],
                            int(closes.timestamp()), int(closes.timestamp())
                        ),
                        color=discord.Color.red()
                    )
                    if image_url:
                        embed.set_image(url=image_url)
                    if len(chunks) > 1:
                        embed.set_footer(text="Daftar %d/%d" % (index, len(chunks)))
                    await channel.send(
                        content=" ".join(member.mention for member in chunk),
                        embed=embed,
                        allowed_mentions=discord.AllowedMentions(users=chunk, roles=False, everyone=False, replied_user=False)
                    )

                await asyncio.to_thread(store.mark_reminder, event["id"])
        except Exception as exc:
            print("ABSEN REMINDER FAILED:", exc)

    @reminder_loop.before_loop
    async def before_reminder_loop(self): await self.bot.wait_until_ready()


async def setup(bot): await bot.add_cog(Reminder(bot))
