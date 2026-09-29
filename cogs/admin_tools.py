from __future__ import annotations

import asyncio
import time

import discord
from discord import app_commands
from discord.ext import commands

import sheets
from race_analytics_data import get_analytics_snapshot
from paddock_data import get_article_count_today, get_daily_article_limit
from race_news import get_news_queue_length


class AdminTools(commands.Cog):
    """Admin diagnostics that reuse existing Vreeo data paths."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        super().__init__()

    admin = app_commands.Group(
        name="admin",
        description="Diagnostic dan audit administrasi Vreeo.",
    )

    @admin.command(name="health", description="Cek kesehatan komponen utama Vreeo.")
    @app_commands.checks.has_permissions(administrator=True)
    async def health(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild_id = str(interaction.guild_id)
        rows: list[tuple[str, str, str]] = []

        rows.append(("Discord", "OK", f"{round(self.bot.latency * 1000)} ms"))

        async def check(name: str, fn, ok_text: str):
            started = time.monotonic()
            try:
                value = await asyncio.wait_for(asyncio.to_thread(fn), timeout=15.0)
                elapsed = round((time.monotonic() - started) * 1000)
                return (name, "OK", f"{ok_text(value)} • {elapsed} ms")
            except Exception as exc:
                elapsed = round((time.monotonic() - started) * 1000)
                return (name, "FAIL", f"{type(exc).__name__}: {exc} • {elapsed} ms")

        checks = await asyncio.gather(
            check(
                "Google Sheets",
                lambda: sheets.get_guild_config(guild_id),
                lambda _: "authenticated/readable",
            ),
            check(
                "Supabase",
                lambda: sheets.supabase_select(
                    "guild_configs",
                    f"?guild_id=eq.{guild_id}&select=guild_id&limit=1",
                ),
                lambda value: "reachable" if isinstance(value, list) else "unavailable",
            ),
            check(
                "Race Analytics",
                lambda: get_analytics_snapshot(guild_id),
                lambda value: f"{len(value[0])} races • {len(value[1])} results",
            ),
            check(
                "Market",
                lambda: sheets.get_market_top(1),
                lambda value: f"{len(value)} row checked",
            ),
            check(
                "Paddock Queue",
                lambda: get_news_queue_length(guild_id),
                lambda value: f"{value} queued",
            ),
        )
        rows.extend(checks)

        try:
            article_count = await asyncio.to_thread(get_article_count_today, guild_id)
            daily_limit = await asyncio.to_thread(get_daily_article_limit)
            rows.append(("Paddock Daily", "OK", f"{article_count}/{daily_limit} articles"))
        except Exception as exc:
            rows.append(("Paddock Daily", "FAIL", f"{type(exc).__name__}: {exc}"))

        embed = discord.Embed(
            title="🩺 Vreeo System Health",
            description="Diagnostic memakai jalur data yang sudah digunakan bot; tidak mengubah data.",
            color=discord.Color.green() if all(status == "OK" for _, status, _ in rows) else discord.Color.orange(),
        )
        for name, status, detail in rows:
            embed.add_field(name=f"{name} • {status}", value=detail[:1024], inline=False)
        embed.set_footer(text="Railway deployment status harus diverifikasi dari Railway, bukan diinferensikan dari bot.")
        await interaction.followup.send(embed=embed, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(AdminTools(bot))
