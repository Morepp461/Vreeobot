from __future__ import annotations

import asyncio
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
    lower_room = min(7, actual)
    upper_room = min(7, 100 - actual)
    lower = actual - rng.randint(0, lower_room)
    upper = actual + rng.randint(0, upper_room)

    if upper - lower < 5:
        needed = 5 - (upper - lower)
        grow_down = min(needed, lower)
        lower -= grow_down
        needed -= grow_down
        upper = min(100, upper + needed)

    return f"Estimated {lower}–{upper}"


class _ScoutTargetTypeSelect(discord.ui.Select):
    def __init__(self, view: "_ScoutTeamView"):
        self.scout_view = view
        options = [
            discord.SelectOption(
                label="Team",
                value="team",
                description="Scout atribut teknis team.",
            ),
        ]
        if view.can_driver_scout:
            options.append(
                discord.SelectOption(
                    label="Driver",
                    value="driver",
                    description="Scout seluruh atribut driver (maks. 5x/hari untuk Team Owner).",
                )
            )
        super().__init__(placeholder="Pilih jenis target...", options=options)

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.scout_view.owner_id:
            await interaction.response.send_message("Menu ini bukan untuk kamu.", ephemeral=True)
            return
        self.scout_view.target_type = self.values[0]
        self.scout_view.clear_items()

        if self.scout_view.target_type == "driver":
            self.scout_view.add_item(
                _ScoutDriverSelect(self.scout_view, self.scout_view.drivers)
            )
            prompt = "Pilih driver yang mau di-scout:"
        else:
            self.scout_view.add_item(
                _ScoutTeamSelect(self.scout_view, self.scout_view.teams)
            )
            prompt = "Pilih team yang mau di-scout:"

        await interaction.response.edit_message(
            content=f"🛰️ **Technical Scout**\n{prompt}",
            view=self.scout_view,
        )


class _ScoutTeamSelect(discord.ui.Select):
    def __init__(self, view: "_ScoutTeamView", teams: list[str]):
        self.scout_view = view
        super().__init__(
            placeholder="Pilih team yang mau di-scout...",
            options=[
                discord.SelectOption(label=team[:100], value=team[:100])
                for team in teams[:25]
            ],
        )

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.scout_view.owner_id:
            await interaction.response.send_message("Menu ini bukan untuk kamu.", ephemeral=True)
            return
        self.scout_view.team_name = self.values[0]
        self.scout_view.clear_items()
        self.scout_view.add_item(_ScoutPackageSelect(self.scout_view))
        await interaction.response.edit_message(
            content=(
                f"🛰️ **Technical Scout**\n"
                f"Target: **{self.scout_view.team_name}**\n"
                "Pilih paket telemetry:"
            ),
            view=self.scout_view,
        )


class _ScoutDriverSelect(discord.ui.Select):
    def __init__(self, view: "_ScoutTeamView", drivers: list[str]):
        self.scout_view = view
        super().__init__(
            placeholder="Pilih driver yang mau di-scout...",
            options=[
                discord.SelectOption(label=driver[:100], value=driver[:100])
                for driver in drivers[:25]
            ],
        )

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.scout_view.owner_id:
            await interaction.response.send_message("Menu ini bukan untuk kamu.", ephemeral=True)
            return
        self.scout_view.driver_name = self.values[0]
        await self.scout_view.generate(interaction, "DRIVER")


class _ScoutPackageSelect(discord.ui.Select):
    def __init__(self, view: "_ScoutTeamView"):
        self.scout_view = view
        super().__init__(
            placeholder="Pilih paket telemetry...",
            options=[
                discord.SelectOption(
                    label="PREMIO",
                    value="PREMIO",
                    description="Scout 8 atribut acak dari PREMIO.",
                ),
                discord.SelectOption(
                    label="ZWEI",
                    value="ZWEI",
                    description="Scout 8 atribut acak dari ZWEI.",
                ),
            ],
        )

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.scout_view.owner_id:
            await interaction.response.send_message("Menu ini bukan untuk kamu.", ephemeral=True)
            return
        await self.scout_view.generate(interaction, self.values[0])


class _ScoutTeamView(discord.ui.View):
    def __init__(
        self,
        owner_id: int,
        teams: list[str],
        drivers: list[str],
        is_admin: bool,
        is_team_owner: bool,
        now: datetime,
    ):
        super().__init__(timeout=120)
        self.owner_id = owner_id
        self.is_admin = is_admin
        self.is_team_owner = is_team_owner
        self.can_driver_scout = is_admin or is_team_owner
        self.now = now
        self.teams = teams
        self.drivers = drivers
        self.target_type: str | None = None
        self.team_name: str | None = None
        self.driver_name: str | None = None
        self.add_item(_ScoutTargetTypeSelect(self))

    async def on_timeout(self):
        for item in self.children:
            item.disabled = True

    async def generate(self, interaction: discord.Interaction, package: str):
        # Acknowledge immediately because Sheets reads/rendering may exceed Discord's 3s window.
        await interaction.response.defer()
        user_id = str(self.owner_id)

        member = None
        if not self.is_admin:
            member = await asyncio.to_thread(sheets.get_member_by_discord_id, user_id)
            if not member or member["status"].strip().lower() not in {"", "active"}:
                await interaction.followup.send(
                    "Akun kamu belum punya profile aktif.",
                    ephemeral=True,
                )
                self.stop()
                return

        if package == "DRIVER":
            if not self.can_driver_scout:
                await interaction.followup.send(
                    "Scout driver hanya tersedia untuk Team Owner.",
                    ephemeral=True,
                )
                self.stop()
                return

            state = await asyncio.to_thread(get_spy_state, user_id)
            try:
                daily_count = int(state.get("daily_count", "0") or 0)
            except ValueError:
                daily_count = 0

            if not self.is_admin and daily_count >= 5:
                await interaction.followup.send(
                    "Batas Technical Scout driver hari ini sudah mencapai **5x**.",
                    ephemeral=True,
                )
                self.stop()
                return

            driver_name = self.driver_name
            if not driver_name:
                await interaction.followup.send(
                    "Pilih driver dulu.",
                    ephemeral=True,
                )
                return

            own_team = (member.get("team") or "").strip().casefold() if member else ""
            # Driver target harus berasal dari team lain. Daftar target berasal
            # dari member sheet sehingga nama driver tetap mengikuti data resmi.
            driver_member = await asyncio.to_thread(
                sheets.get_member_by_name,
                driver_name,
            )
            if driver_member and own_team:
                driver_team = (driver_member.get("team") or "").strip().casefold()
                if driver_team and driver_team == own_team:
                    await interaction.followup.send(
                        "Technical Scout driver harus mengarah ke driver dari team lain.",
                        ephemeral=True,
                    )
                    self.stop()
                    return

            dev = await asyncio.to_thread(sheets.read_driver_development, driver_name)
            source_skills = list(dev.get("skills", []))
            if not source_skills:
                await interaction.followup.send(
                    "Data atribut driver target belum tersedia.",
                    ephemeral=True,
                )
                self.stop()
                return

            rng = random.SystemRandom()
            report = [
                {
                    "name": item["name"],
                    "estimate": _fmt_range(item["final"], rng),
                    "package": "DRIVER",
                }
                for item in source_skills
            ]

            if not self.is_admin:
                await asyncio.to_thread(
                    set_spy_state,
                    user_id,
                    state.get("next_available", ""),
                    int(state.get("cooldown_days", "0") or 0),
                    driver_name,
                    daily_count + 1,
                    self.now.strftime("%Y-%m-%d"),
                )

            image = await asyncio.to_thread(
                render_spy_report,
                driver_name,
                report,
                0,
                "DRIVER SCOUT • MAX 5X/HARI" if not self.is_admin else "ADMIN • NO LIMIT",
            )
            await interaction.followup.send(
                content=f"🛰️ **Technical Scout — Driver / {driver_name}**",
                file=discord.File(image, filename="technical-scout.png"),
            )
            self.stop()
            return

        team_name = self.team_name
        if not team_name:
            await interaction.followup.send("Pilih team dulu.", ephemeral=True)
            return

        if not self.is_admin:
            own_team = (member.get("team") or "").strip().casefold() if member else ""
            if own_team and own_team == team_name.casefold():
                await interaction.followup.send(
                    "Technical Scout harus mengarah ke team lain.",
                    ephemeral=True,
                )
                self.stop()
                return

            state = await asyncio.to_thread(get_spy_state, user_id)
            if state["next_available"]:
                try:
                    next_available = datetime.fromisoformat(state["next_available"])
                except ValueError:
                    next_available = self.now
                if self.now < next_available:
                    remaining = next_available - self.now
                    hours = max(1, int(remaining.total_seconds() // 3600))
                    await interaction.followup.send(
                        f"Technical Scout masih cooldown. Coba lagi sekitar **{hours} jam** lagi.",
                        ephemeral=True,
                    )
                    self.stop()
                    return

        dev = await asyncio.to_thread(sheets.read_team_development, team_name, True)
        source_parts = list(
            dev.get("parts", [])
            if package == "PREMIO"
            else dev.get("zwei_parts", [])
        )
        if len(source_parts) < 8:
            await interaction.followup.send(
                f"Data {package} target belum punya minimal 8 atribut untuk di-scout.",
                ephemeral=True,
            )
            self.stop()
            return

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
            state = await asyncio.to_thread(get_spy_state, user_id)
            try:
                daily_count = int(state.get("daily_count", "0") or 0)
            except ValueError:
                daily_count = 0
            await asyncio.to_thread(
                set_spy_state,
                user_id,
                next_available.isoformat(),
                cooldown_days,
                team_name,
                daily_count,
                self.now.strftime("%Y-%m-%d"),
            )

        image = await asyncio.to_thread(
            render_spy_report,
            team_name,
            report,
            cooldown_days,
        )
        await interaction.followup.send(
            content=f"🛰️ **Technical Scout — {team_name} / {package}**",
            file=discord.File(image, filename="technical-scout.png"),
        )
        self.stop()


class TechnicalScout(commands.GroupCog, name="spy"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        super().__init__()

    @app_commands.command(
        name="scout",
        description="Technical Scout: pilih target Team atau Driver.",
    )
    async def scout(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=False)
        user_id = str(interaction.user.id)
        is_admin = bool(interaction.user.guild_permissions.administrator)
        state = await asyncio.to_thread(get_spy_state, user_id)
        now = datetime.now(sheets.WIB)

        member = None
        is_team_owner = False
        if not is_admin:
            member = await asyncio.to_thread(sheets.get_member_by_discord_id, user_id)
            if not member or member["status"].strip().lower() not in {"", "active"}:
                await interaction.followup.send(
                    "Akun kamu belum punya profile aktif.",
                    ephemeral=True,
                )
                return
            role = member.get("role", "").strip().lower()
            category = member.get("category", "").strip().lower()
            is_team_owner = (
                role in {"owner", "team owner"}
                or category in {"team owner"}
            )

        if not is_admin and not is_team_owner and state["next_available"]:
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
        drivers = list(targets.get("drivers", []))
        if not teams:
            await interaction.followup.send(
                "Daftar team belum tersedia.",
                ephemeral=True,
            )
            return

        if is_team_owner and not drivers:
            await interaction.followup.send(
                "Daftar driver belum tersedia.",
                ephemeral=True,
            )
            return

        await interaction.followup.send(
            "🛰️ **Technical Scout**\nPilih jenis target:",
            view=_ScoutTeamView(
                interaction.user.id,
                teams,
                drivers,
                is_admin,
                is_team_owner,
                now,
            ),
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(TechnicalScout(bot))
