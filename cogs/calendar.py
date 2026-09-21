from __future__ import annotations

import asyncio

import discord
from discord import app_commands
from discord.ext import commands

import sheets


def _parse_rounds(raw: str) -> list[tuple[str, str]]:
    """
    Parse input kayak "1:Monaco, 2:Silverstone, 3:Suzuka" jadi
    [("1","Monaco"), ("2","Silverstone"), ("3","Suzuka")].
    """
    rounds = []
    for chunk in raw.split(","):
        chunk = chunk.strip()
        if not chunk or ":" not in chunk:
            continue
        round_no, circuit = chunk.split(":", 1)
        round_no, circuit = round_no.strip(), circuit.strip()
        if round_no and circuit:
            rounds.append((round_no, circuit))
    return rounds


class Calendar(commands.GroupCog, name="calendar"):
    """Kalender race 1 season, lewat /calendar ..."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        super().__init__()

    @app_commands.command(name="setup", description="Input kalender 1 season sekaligus (timpa yang lama)")
    @app_commands.describe(rounds='Format: "1:Monaco, 2:Silverstone, 3:Suzuka" (pisah koma, round:sirkuit)')
    @app_commands.checks.has_permissions(administrator=True)
    async def setup(self, interaction: discord.Interaction, rounds: str):
        await interaction.response.defer(ephemeral=True, thinking=False)
        parsed = _parse_rounds(rounds)
        if not parsed:
            await interaction.followup.send(
                'Format gak valid. Contoh yang bener: `1:Monaco, 2:Silverstone, 3:Suzuka`', ephemeral=True
            )
            return

        guild_id = str(interaction.guild_id)
        await asyncio.to_thread(sheets.replace_calendar, guild_id, parsed)
        await asyncio.to_thread(sheets.upsert_guild_config, guild_id, current_round=parsed[0][0])

        listing = "\n".join(f"Round {r}: {c}" for r, c in parsed)
        await interaction.followup.send(
            f"Kalender di-set ({len(parsed)} round), current round di-reset ke Round {parsed[0][0]}:\n{listing}",
            ephemeral=True,
        )

    @app_commands.command(name="list", description="Lihat kalender race season ini")
    async def list_calendar(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=False)
        guild_id = str(interaction.guild_id)
        rounds = await asyncio.to_thread(sheets.get_calendar, guild_id)
        if not rounds:
            await interaction.followup.send("Belum ada kalender. Admin bisa set lewat `/calendar setup`.", ephemeral=True)
            return

        cfg = await asyncio.to_thread(sheets.get_guild_config, guild_id)
        current = cfg.get("current_round") if cfg else ""

        lines = []
        for r in rounds:
            marker = " 👉" if r["round"] == current else ""
            lines.append(f"Round {r['round']}: {r['circuit']}{marker}")
        await interaction.followup.send("**Kalender Race**\n" + "\n".join(lines), ephemeral=True)

    @app_commands.command(name="current", description="Lihat round yang lagi berjalan/berikutnya")
    async def current(self, interaction: discord.Interaction):
        await interaction.response.defer(thinking=False)
        guild_id = str(interaction.guild_id)
        cfg = await asyncio.to_thread(sheets.get_guild_config, guild_id)
        current_round = cfg.get("current_round") if cfg else ""
        if not current_round:
            await interaction.followup.send("Belum ada round yang lagi berjalan. Cek `/calendar list`.")
            return

        rounds = await asyncio.to_thread(sheets.get_calendar, guild_id)
        match = next((r for r in rounds if r["round"] == current_round), None)
        if not match:
            await interaction.followup.send(f"Round {current_round} gak ketemu di kalender.")
            return
        await interaction.followup.send(f"🏁 **Round {match['round']}: {match['circuit']}**")

    @app_commands.command(name="next", description="Maju ke round berikutnya (abis race selesai)")
    @app_commands.checks.has_permissions(administrator=True)
    async def next_round(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=False)
        guild_id = str(interaction.guild_id)
        rounds = await asyncio.to_thread(sheets.get_calendar, guild_id)
        if not rounds:
            await interaction.followup.send("Belum ada kalender. Set dulu lewat `/calendar setup`.", ephemeral=True)
            return

        cfg = await asyncio.to_thread(sheets.get_guild_config, guild_id)
        current = cfg.get("current_round") if cfg else ""
        idx = next((i for i, r in enumerate(rounds) if r["round"] == current), -1)

        if idx == -1 or idx + 1 >= len(rounds):
            await interaction.followup.send("Udah round terakhir di kalender, gak ada lagi round berikutnya.", ephemeral=True)
            return

        next_r = rounds[idx + 1]
        await asyncio.to_thread(sheets.upsert_guild_config, guild_id, current_round=next_r["round"])
        await interaction.followup.send(f"Maju ke **Round {next_r['round']}: {next_r['circuit']}** ✅", ephemeral=True)

    @app_commands.command(name="set-current", description="Loncat langsung ke round tertentu")
    @app_commands.checks.has_permissions(administrator=True)
    async def set_current(self, interaction: discord.Interaction, round: str):
        await interaction.response.defer(ephemeral=True, thinking=False)
        guild_id = str(interaction.guild_id)
        rounds = await asyncio.to_thread(sheets.get_calendar, guild_id)
        match = next((r for r in rounds if r["round"] == round), None)
        if not match:
            await interaction.followup.send(f"Round {round} gak ketemu di kalender.", ephemeral=True)
            return
        await asyncio.to_thread(sheets.upsert_guild_config, guild_id, current_round=round)
        await interaction.followup.send(f"Current round di-set ke **Round {match['round']}: {match['circuit']}** ✅", ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(Calendar(bot))
