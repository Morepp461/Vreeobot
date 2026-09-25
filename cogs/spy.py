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
    actual = max(0, min(100, int(round(float(value)))))

    # Posisi nilai asli sengaja diacak di dalam range. Nilainya bisa menjadi
    # batas bawah, batas atas, atau berada di mana saja di antaranya.
    lower_room = min(7, actual)
    upper_room = min(7, 100 - actual)
    lower = actual - rng.randint(0, lower_room)
    upper = actual + rng.randint(0, upper_room)

    # Hindari range yang terlalu sempit tanpa memaksa nilai asli selalu di tengah.
    if upper - lower < 5:
        needed = 5 - (upper - lower)
        grow_down = min(needed, lower)
        lower -= grow_down
        needed -= grow_down
        upper = min(100, upper + needed)

    return f"Estimated {lower}–{upper}"


class _ScoutPackageSelect(discord.ui.Select):
    def __init__(self, view: "_ScoutTeamView"):
        self.scout_view = view
        super().__init__(
            placeholder="Pilih paket telemetry...",
            options=[
                discord.SelectOption(label="PREMIO", value="PREMIO", description="Scout 8 atribut acak dari PREMIO."),
                discord.SelectOption(label="ZWEI", value="ZWEI", description="Scout 8 atribut acak dari ZWEI."),
            ],
        )

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.scout_view.owner_id:
            await interaction.response.send_message("Menu ini bukan untuk kamu.", ephemeral=True)
            return
        await self.scout_view.generate(interaction, self.values[0])


class _ScoutTeamSelect(discord.ui.Select):
    def __init__(self, view: "_ScoutTeamView", teams: list[str]):
        self.scout_view = view
        super().__init__(
            placeholder="Pilih team yang mau di-scout...",
            options=[discord.SelectOption(label=team[:100], value=team[:100]) for team in teams[:25]],
        )

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.scout_view.owner_id:
            await interaction.response.send_message("Menu ini bukan untuk kamu.", ephemeral=True)
            return
        self.scout_view.team_name = self.values[0]
        self.scout_view.clear_items()
        self.scout_view.add_item(_ScoutPackageSelect(self.scout_view))
        await interaction.response.edit_message(
            content=f"🛰️ **Technical Scout**\nTarget: **{self.scout_view.team_name}**\nPilih paket telemetry:",
            view=self.scout_view,
        )


class _ScoutTeamView(discord.ui.View):
    def __init__(self, owner_id: int, teams: list[str], is_admin: bool, now: datetime):
        super().__init__(timeout=120)
        self.owner_id = owner_id
        self.is_admin = is_admin
        self.now = now
        self.team_name: str | None = None
        self.add_item(_ScoutTeamSelect(self, teams))

    async def on_timeout(self):
        for item in self.children:
            item.disabled = True

    async def generate(self, interaction: discord.Interaction, package: str):
        team_name = self.team_name
        if not team_name:
            await interaction.response.send_message("Pilih team dulu.", ephemeral=True)
            return

        await interaction.response.defer()
        user_id = str(self.owner_id)

        member = None
        if not self.is_admin:
            member = await asyncio.to_thread(sheets.get_member_by_discord_id, user_id)
            if not member or member["status"].strip().lower() not in {"", "active"}:
                await interaction.followup.send("Akun kamu belum punya profile aktif.", ephemeral=True)
                self.stop()
                return
            own_team = (member.get("team") or "").strip().casefold()
            if own_team and own_team == team_name.casefold():
                await interaction.followup.send("Technical Scout harus mengarah ke team lain.", ephemeral=True)
                self.stop()
                return

        dev = await asyncio.to_thread(sheets.read_team_development, team_name, True)
        source_parts = list(dev.get("parts", [])) if package == "PREMIO" else list(dev.get("zwei_parts", []))
        if len(source_parts) < 8:
            await interaction.followup.send(
                f"Data {package} target belum punya minimal 8 atribut untuk di-scout.",
                ephemeral=True,
            )
            self.stop()
            return

        # Setiap generate mengacak 8 atribut dari paket yang dipilih.
        rng = random.SystemRandom()
        sample = rng.sample(source_parts, 8)
        report = [
            {
                "name": item["name"],
                "estimate": _fmt_range(item["final"], rng),
                "package": package,
            }
            for item in sample
        ]

        cooldown_days = rng.randint(2, 4) if not self.is_admin else 0
        if not self.is_admin:
            next_available = self.now + timedelta(days=cooldown_days)
            await asyncio.to_thread(
                set_spy_state,
                user_id,
                next_available.isoformat(),
                cooldown_days,
                team_name,
            )

        image = await asyncio.to_thread(render_spy_report, team_name, report, cooldown_days)
        await interaction.followup.send(
            content=f"🛰️ **Technical Scout — {team_name} / {package}**",
            file=discord.File(image, filename="technical-scout.png"),
        )
        self.stop()


class TechnicalScout(commands.GroupCog, name="spy"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        super().__init__()

    @app_commands.command(name="scout", description="Technical Scout: pilih team lalu paket PREMIO/ZWEI.")
    async def scout(self, interaction: discord.Interaction):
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
        teams = list(targets.get("teams", []))
        if not teams:
            await interaction.followup.send("Daftar team belum tersedia.", ephemeral=True)
            return

        await interaction.followup.send(
            "🛰️ **Technical Scout**\nPilih team yang mau di-scout:",
            view=_ScoutTeamView(interaction.user.id, teams, is_admin, now),
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(TechnicalScout(bot))
