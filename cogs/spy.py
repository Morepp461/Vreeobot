from __future__ import annotations

import asyncio
import hashlib
import random
from datetime import datetime, timedelta

import discord
from discord import app_commands
from discord.ext import commands

import sheets
from paddock_data import get_spy_state, set_spy_state
from paddock_graphics import render_spy_report


def _fmt_range(value: float, rng: random.Random) -> str:
    actual = max(0, min(100, float(value)))
    lower = max(0, int(round(actual)) - rng.randint(2, 4))
    upper = min(100, lower + rng.randint(5, 7))
    if upper <= lower:
        upper = min(100, lower + 5)
    return f"Estimated {lower}–{upper}"


class TechnicalScout(commands.GroupCog, name="spy"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        super().__init__()

    @app_commands.command(name="scout", description="Technical Scout: baca estimasi development team lain.")
    @app_commands.describe(target="Nama team yang ingin di-scout.")
    async def scout(self, interaction: discord.Interaction, target: str):
        await interaction.response.defer(ephemeral=False)
        user_id = str(interaction.user.id)
        is_admin = bool(interaction.user.guild_permissions.administrator)
        state = await asyncio.to_thread(get_spy_state, user_id)
        now = datetime.now(sheets.WIB)

        if not is_admin and state["next_available"]:
            try:
                next_available = datetime.fromisoformat(state["next_available"])
            except ValueError:
                next_available = now
            if now < next_available:
                remaining = next_available - now
                hours = max(1, int(remaining.total_seconds() // 3600))
                await interaction.followup.send(
                    f"Technical Scout masih cooldown. Coba lagi sekitar **{hours} jam** lagi.",
                    ephemeral=True,
                )
                return

        targets = await asyncio.to_thread(sheets.get_admin_development_targets)
        team_map = {name.casefold(): name for name in targets["teams"]}
        team_name = team_map.get(target.strip().casefold())
        if not team_name:
            await interaction.followup.send("Target team tidak ditemukan.", ephemeral=True)
            return

        member = None
        if not is_admin:
            member = await asyncio.to_thread(sheets.get_member_by_discord_id, user_id)
        if not is_admin and (not member or member["status"].strip().lower() not in {"", "active"}):
            await interaction.followup.send("Akun kamu belum punya profile aktif.", ephemeral=True)
            return

        own_team = (member or {}).get("team", "").strip().casefold()
        if not is_admin and own_team and own_team == team_name.casefold():
            await interaction.followup.send("Technical Scout harus mengarah ke team lain.", ephemeral=True)
            return

        dev = await asyncio.to_thread(sheets.read_team_development, team_name, True)
        parts = list(dev.get("parts", [])) + list(dev.get("zwei_parts", []))
        if not parts:
            await interaction.followup.send("Data technical target belum tersedia.", ephemeral=True)
            return

        # Sampel tetap konsisten ukurannya, tetapi estimasinya tetap tidak mengungkap nilai asli.
        seed_material = f"{user_id}|{team_name.casefold()}|{now.date().isoformat()}".encode("utf-8")
        seed = int.from_bytes(hashlib.sha256(seed_material).digest()[:8], "big")
        rng = random.Random(seed)
        sample = parts[:]
        rng.shuffle(sample)
        sample = sample[:8]

        report = []
        for item in sample:
            report.append({
                "name": item["name"],
                "estimate": _fmt_range(item["final"], rng),
                "package": "ZWEI" if item in dev.get("zwei_parts", []) else "PREMIO",
            })

        cooldown_days = random.randint(2, 4) if not is_admin else 0
        if not is_admin:
            next_available = now + timedelta(days=cooldown_days)
            await asyncio.to_thread(
                set_spy_state,
                user_id,
                next_available.isoformat(),
                cooldown_days,
                team_name,
            )

        image = await asyncio.to_thread(render_spy_report, team_name, report, cooldown_days)
        await interaction.followup.send(
            content=f"🛰️ **Technical Scout report — {team_name}**",
            file=discord.File(image, filename="technical-scout.png"),
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(TechnicalScout(bot))
