import asyncio

import discord
from discord.ext import commands

from config import DISCORD_TOKEN
from race_news import resume_news_workers
import sheets

intents = discord.Intents.default()
intents.members = True
intents.message_content = True

bot = commands.Bot(command_prefix="!", intents=intents)

INITIAL_EXTENSIONS = [
    "cogs.absen",
    "cogs.settings",
    "cogs.reminder",
    "cogs.autoreact",
    "cogs.license",
    "cogs.calendar",
    "cogs.highlight",
    "cogs.recruit",
    "cogs.market",
    "cogs.onboarding",
    "cogs.ticket",
    "cogs.development",
    "cogs.leaderboard",
    "cogs.premium_center",
    "cogs.development_admin",
    "cogs.tutup",
    "cogs.spy",
    "cogs.paddock",
    "cogs.race_results",
    "cogs.race_analytics",
    "cogs.admin_tools",
    "cogs.championship_chance",
    "cogs.notifications",
    "cogs.community",
    "cogs.automod",
    "cogs.custom_commands",
    "cogs.pro_community",
    "cogs.ai_platform",
    "cogs.web_dashboard",
]


@bot.event
async def setup_hook():
    for ext in INITIAL_EXTENSIONS:
        await bot.load_extension(ext)
    await bot.tree.sync()


@bot.event
async def on_ready():
    print(f"Bot login sebagai {bot.user} (ID: {bot.user.id})")
    print(f"Aktif di {len(bot.guilds)} server.")
    # Market Value formulas are Sheet-owned source-of-truth; on_ready never rewrites them.
    await resume_news_workers(bot)


if __name__ == "__main__":
    if not DISCORD_TOKEN:
        raise SystemExit("DISCORD_TOKEN belum diset di file .env / environment variable.")
    bot.run(DISCORD_TOKEN)
