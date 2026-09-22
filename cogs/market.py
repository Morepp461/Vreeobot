from __future__ import annotations

import asyncio

import discord
from discord import app_commands
from discord.ext import commands

import sheets

MEDALS = ["🥇", "🥈", "🥉"]


def _format_mv(value: float) -> str:
    return f"{value:,.0f} ¢p"


class Market(commands.GroupCog, name="market"):
    """Market Value driver & principal, lewat /market ..."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        super().__init__()

    @app_commands.command(name="profile", description="Lihat Market Value 1 driver/principal")
    @app_commands.describe(nickname="Nickname persis seperti di spreadsheet Market Value")
    async def profile(self, interaction: discord.Interaction, nickname: str):
        await interaction.response.defer(thinking=True)
        try:
            data = await asyncio.to_thread(sheets.get_market_data, nickname)
        except Exception as e:
            await interaction.followup.send(f"Gagal ambil data dari spreadsheet Market Value: `{e}`")
            return

        if not data:
            await interaction.followup.send(f"**{nickname}** gak ketemu di spreadsheet Market Value.")
            return

        mv = sheets._parse_mv(data["market_value"])
        mv_display = _format_mv(mv) if mv is not None else "—"

        embed = discord.Embed(title=f"💰 {data['nickname']}", color=discord.Color.green())
        embed.add_field(name="Role", value=data["role"] or "—", inline=True)
        embed.add_field(name="Remaining Contract", value=f"{data['contract'] or '0'} season", inline=True)
        embed.add_field(name="Market Value", value=f"**{mv_display}**", inline=False)
        await interaction.followup.send(embed=embed)

    @app_commands.command(name="top", description="Leaderboard Market Value tertinggi")
    @app_commands.describe(jumlah="Berapa banyak yang ditampilin (default 10, max 25)")
    async def top(self, interaction: discord.Interaction, jumlah: app_commands.Range[int, 1, 25] = 10):
        await interaction.response.defer(thinking=True)
        try:
            rows = await asyncio.to_thread(sheets.get_market_top, jumlah)
        except Exception as e:
            await interaction.followup.send(f"Gagal ambil data dari spreadsheet Market Value: `{e}`")
            return

        if not rows:
            await interaction.followup.send("Belum ada data Market Value di spreadsheet.")
            return

        lines = []
        for i, r in enumerate(rows):
            prefix = MEDALS[i] if i < 3 else f"`#{i + 1}`"
            role_tag = f" ({r['role']})" if r["role"] else ""
            lines.append(f"{prefix} **{r['nickname']}**{role_tag} — {_format_mv(r['market_value'])}")

        embed = discord.Embed(
            title="💰 Market Value Leaderboard",
            description="\n".join(lines),
            color=discord.Color.gold(),
        )
        await interaction.followup.send(embed=embed)


async def setup(bot: commands.Bot):
    await bot.add_cog(Market(bot))
