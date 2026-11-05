import asyncio

import discord
from discord.ext import commands

from config import DISCORD_TOKEN
from race_news import resume_news_workers
from vml_notifications import start_vml_dispatch_poller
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
    "cogs.milestone",
    "cogs.automod",
    "cogs.custom_commands",
    "cogs.pro_community",
    "cogs.millionaire",
    "cogs.ai_platform",
    "cogs.web_dashboard",
]


async def _sync_command_tree_with_backoff():
    delays = (0, 5, 15, 30, 60)
    for attempt, delay in enumerate(delays, 1):
        if delay:
            await asyncio.sleep(delay)
        try:
            await bot.tree.sync()
            print(f"COMMAND TREE SYNC OK (attempt {attempt})")
            return
        except Exception as exc:
            print(f"COMMAND TREE SYNC FAILED (attempt {attempt}): {type(exc).__name__}: {exc}")
    print("COMMAND TREE SYNC GAVE UP AFTER RETRIES; BOT REMAINS ONLINE.")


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

    asyncio.create_task(_sync_command_tree_with_backoff())

    if failed_extensions:
        print(
            "BOT STARTED WITH FAILED EXTENSIONS: "
            + ", ".join(ext for ext, _ in failed_extensions)
        )


@bot.event
async def on_ready():
    print(f"Bot login sebagai {bot.user} (ID: {bot.user.id})")
    print(f"Aktif di {len(bot.guilds)} server.")

    # Start VML delivery independently from optional Google Sheets news recovery.
    # A slow or failed news queue must never prevent registration DMs from dispatching.
    start_vml_dispatch_poller(bot)

    try:
        await resume_news_workers(bot)
    except Exception as exc:
        print(f"RACE NEWS WORKER RECOVERY FAILED: {type(exc).__name__}: {exc}")


if __name__ == "__main__":
    if not DISCORD_TOKEN:
        raise SystemExit("DISCORD_TOKEN belum diset di file .env / environment variable.")
    bot.run(DISCORD_TOKEN)
