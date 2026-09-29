from __future__ import annotations

import asyncio

import discord
from discord import app_commands
from discord.ext import commands

import sheets
from premium_graphics import render_calendar

_CALENDAR_CACHE: dict[str, tuple[tuple[tuple[str, str], ...], str, object]] = {}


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

    @app_commands.command(name="setup", description="KHUSUS ADMIN. Input jadwal 1 season sekaligus (timpa yang lama)")
    @app_commands.describe(rounds='Format: "1:Monaco, 2:Silverstone, 3:Suzuka" (pisah koma, round:sirkuit)')
    @app_commands.checks.has_permissions(administrator=True)
    async def setup(self, interaction: discord.Interaction, rounds: str):
        await interaction.response.defer(ephemeral=True, thinking=False)
        parsed = _parse_rounds(rounds)
        if not parsed:
            await interaction.followup.send(
                'Format salah dongo. Contoh yang bener: `1:Monaco, 2:Silverstone, 3:Suzuka`', ephemeral=True
            )
            return

        guild_id = str(interaction.guild_id)
        await asyncio.to_thread(sheets.replace_calendar, guild_id, parsed)
        await asyncio.to_thread(sheets.upsert_guild_config, guild_id, current_round=parsed[0][0])
        from race_news import publish_schedule_news
        await publish_schedule_news(self.bot, guild_id)
        _CALENDAR_CACHE.pop(guild_id, None)

        listing = "\n".join(f"Round {r}: {c}" for r, c in parsed)
        await interaction.followup.send(
            f"Kalender di-set ({len(parsed)} round), current round di-reset ke Round {parsed[0][0]}:\n{listing}",
            ephemeral=True,
        )

    @app_commands.command(name="list", description="Lihat jadwal race season ini")
    async def list_calendar(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=False, thinking=False)
        guild_id = str(interaction.guild_id)
        rounds_task = asyncio.to_thread(sheets.get_calendar, guild_id)
        cfg_task = asyncio.to_thread(sheets.get_guild_config, guild_id)
        rounds, cfg = await asyncio.gather(rounds_task, cfg_task)
        if not rounds:
            await interaction.followup.send("Belum ada jadwal. Hubungi admin.", ephemeral=True)
            return

        current = cfg.get("current_round") if cfg else ""

        cache_key = (
            guild_id,
            tuple((str(r["round"]), str(r["circuit"])) for r in rounds[:25]),
            str(current),
        )
        cached = _CALENDAR_CACHE.get(guild_id)
        if cached and cached[0] == cache_key[1] and cached[1] == cache_key[2]:
            image = cached[2]
            image.seek(0)
        else:
            image = await asyncio.to_thread(render_calendar, rounds, current)
            _CALENDAR_CACHE[guild_id] = (cache_key[1], cache_key[2], image)
            image.seek(0)

        await interaction.followup.send(
            file=discord.File(image, filename="season-calendar.png"),
            ephemeral=False,
        )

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
            await interaction.followup.send(f"Round {current_round} gak ketemu di jadwal.")
            return
        await interaction.followup.send(f"🏁 **Round {match['round']}: {match['circuit']}**")

    @app_commands.command(name="next", description="Maju ke round berikutnya (abis race selesai)")
    @app_commands.checks.has_permissions(administrator=True)
    async def next_round(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=False)
        guild_id = str(interaction.guild_id)
        rounds = await asyncio.to_thread(sheets.get_calendar, guild_id)
        if not rounds:
            await interaction.followup.send("Belum ada jadwal. Set dulu lewat `/calendar setup`.", ephemeral=True)
            return

        cfg = await asyncio.to_thread(sheets.get_guild_config, guild_id)
        current = cfg.get("current_round") if cfg else ""
        idx = next((i for i, r in enumerate(rounds) if r["round"] == current), -1)

        if idx == -1 or idx + 1 >= len(rounds):
            await interaction.followup.send("Udah round terakhir di kalender, gak ada lagi round berikutnya.", ephemeral=True)
            return

        next_r = rounds[idx + 1]
        await asyncio.to_thread(sheets.upsert_guild_config, guild_id, current_round=next_r["round"])
        from race_news import publish_schedule_news
        await publish_schedule_news(self.bot, guild_id)
        await interaction.followup.send(f"Maju ke **Round {next_r['round']}: {next_r['circuit']}** ✅", ephemeral=True)

    @app_commands.command(name="set-current", description="Loncat langsung ke round tertentu")
    @app_commands.checks.has_permissions(administrator=True)
    async def set_current(self, interaction: discord.Interaction, round: str):
        await interaction.response.defer(ephemeral=True, thinking=False)
        guild_id = str(interaction.guild_id)
        rounds = await asyncio.to_thread(sheets.get_calendar, guild_id)
        match = next((r for r in rounds if r["round"] == round), None)
        if not match:
            await interaction.followup.send(f"Round {round} gak ketemu di jadwal.", ephemeral=True)
            return
        await asyncio.to_thread(sheets.upsert_guild_config, guild_id, current_round=round)
        from race_news import publish_schedule_news
        await publish_schedule_news(self.bot, guild_id)
        await interaction.followup.send(f"Current round di-set ke **Round {match['round']}: {match['circuit']}** ✅", ephemeral=True)


    @app_commands.command(name="edit", description="KHUSUS ADMIN. Edit sirkuit buat 1 round (misal kalau ada typo)")
    @app_commands.describe(round="Nomor round yang mau diedit", circuit="Nama sirkuit yang baru")
    @app_commands.checks.has_permissions(administrator=True)
    async def edit(self, interaction: discord.Interaction, round: str, circuit: str):
        await interaction.response.defer(ephemeral=True, thinking=False)
        guild_id = str(interaction.guild_id)
        ok = await asyncio.to_thread(sheets.update_calendar_circuit, guild_id, round, circuit)
        if not ok:
            await interaction.followup.send(f"Round {round} gak ketemu di jadwal.", ephemeral=True)
            return
        _CALENDAR_CACHE.pop(guild_id, None)
        from race_news import publish_schedule_news
        await publish_schedule_news(self.bot, guild_id)
        await interaction.followup.send(f"Round {round} di-update jadi **{circuit}** ✅", ephemeral=True)

    @app_commands.command(name="add", description="KHUSUS ADMIN. Tambah 1 round baru tanpa nimpa yang lain")
    @app_commands.describe(round="Nomor round baru", circuit="Nama sirkuit")
    @app_commands.checks.has_permissions(administrator=True)
    async def add(self, interaction: discord.Interaction, round: str, circuit: str):
        await interaction.response.defer(ephemeral=True, thinking=False)
        guild_id = str(interaction.guild_id)
        existing = await asyncio.to_thread(sheets.get_calendar, guild_id)
        if any(r["round"] == round for r in existing):
            await interaction.followup.send(
                f"Round {round} udah ada di jadwal. Pakai `/calendar edit` kalau mau ganti sirkuitnya.",
                ephemeral=True,
            )
            return
        await asyncio.to_thread(sheets.add_calendar_round, guild_id, round, circuit)
        from race_news import publish_schedule_news
        await publish_schedule_news(self.bot, guild_id)
        _CALENDAR_CACHE.pop(guild_id, None)
        await interaction.followup.send(f"Round {round}: **{circuit}** ditambahin ke jadwal ✅", ephemeral=True)

    @app_commands.command(name="remove", description="KHUSUS ADMIN. Hapus 1 round dari jadwal")
    @app_commands.describe(round="Nomor round yang mau dihapus")
    @app_commands.checks.has_permissions(administrator=True)
    async def remove(self, interaction: discord.Interaction, round: str):
        await interaction.response.defer(ephemeral=True, thinking=False)
        guild_id = str(interaction.guild_id)
        ok = await asyncio.to_thread(sheets.remove_calendar_round, guild_id, round)
        if not ok:
            await interaction.followup.send(f"Round {round} gak ketemu di jadwal.", ephemeral=True)
            return
        _CALENDAR_CACHE.pop(guild_id, None)

        cfg = await asyncio.to_thread(sheets.get_guild_config, guild_id)
        if cfg and cfg.get("current_round") == round:
            await asyncio.to_thread(sheets.upsert_guild_config, guild_id, current_round="")
            from race_news import publish_schedule_news
            await publish_schedule_news(self.bot, guild_id)
            await interaction.followup.send(
                f"Round {round} dihapus ✅ (itu tadi current round, jadi di-reset — set ulang pakai `/calendar set-current`)",
                ephemeral=True,
            )
            return
        from race_news import publish_schedule_news
        await publish_schedule_news(self.bot, guild_id)
        await interaction.followup.send(f"Round {round} dihapus dari jadwal ✅", ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(Calendar(bot))
