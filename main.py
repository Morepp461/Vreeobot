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
    failed_extensions = []

    for ext in INITIAL_EXTENSIONS:
        try:
            await bot.load_extension(ext)
        except Exception as exc:
            # Keep the bot online if one cog has a startup problem.
            failed_extensions.append((ext, exc))
            print(f"EXTENSION LOAD FAILED: {ext}: {type(exc).__name__}: {exc}")

    try:
        await bot.tree.sync()
    except Exception as exc:
        print(f"COMMAND TREE SYNC FAILED: {type(exc).__name__}: {exc}")

    if failed_extensions:
        print(
            "BOT STARTED WITH FAILED EXTENSIONS: "
            + ", ".join(ext for ext, _ in failed_extensions)
        )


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
