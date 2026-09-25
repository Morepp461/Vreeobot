from __future__ import annotations

import asyncio
import discord
from discord import app_commands
from discord.ext import commands

import sheets
from race_results_data import find_race_by_hash, make_import_hash, save_race
from race_results_parser import ParsedRace, parse_race_image


def _match_round(guild_id: str, circuit: str) -> str:
    if not circuit:
        return ""
    target = circuit.strip().casefold()
    try:
        calendar = sheets.get_calendar(guild_id)
    except Exception:
        return ""
    for item in calendar:
        if item["circuit"].strip().casefold() == target:
            return item["round"]
    return ""


def _preview_embed(parsed: ParsedRace, round_no: str) -> discord.Embed:
    embed = discord.Embed(
        title=f"🏁 Race Result Preview • {parsed.circuit or 'Unknown Circuit'}",
        description=(
            f"**Round:** {round_no or 'Tidak terdeteksi'}\n"
            f"**Fastest Lap:** {parsed.fastest_lap_driver or '?'} — {parsed.fastest_lap_time or '?'}\n"
            f"**Pole:** {parsed.pole_driver or '?'} — {parsed.pole_time or '?'}\n"
            f"**Driver of the Day:** {parsed.driver_of_the_day or '?'}"
        ),
    )

    for index, row in enumerate(parsed.results[:25], start=1):
        pos = row["pos"] or "?"
        label = f"{pos} • {row['driver'] or 'UNKNOWN'}"
        value = (
            f"{row['team'] or '?'} • G{row['grid'] or '?'}"
            f" • {row['time'] or '?'}"
            f" • {row['gap'] or '-'}"
            f"\nTyres: {row['tyres'] or '?'}"
        )
        embed.add_field(name=label[:256], value=value[:1024], inline=False)

    if parsed.warnings:
        embed.add_field(
            name="⚠️ Parser Warnings",
            value="\n".join(f"• {warning}" for warning in parsed.warnings)[:1024],
            inline=False,
        )

    embed.set_footer(text=f"{len(parsed.results)} rows detected • Check before Confirm")
    return embed


class RaceImportView(discord.ui.View):
    def __init__(
        self,
        owner_id: int,
        guild_id: str,
        source_filename: str,
        import_hash: str,
        parsed: ParsedRace,
        round_no: str,
    ):
        super().__init__(timeout=180)
        self.owner_id = owner_id
        self.guild_id = guild_id
        self.source_filename = source_filename
        self.import_hash = import_hash
        self.parsed = parsed
        self.round_no = round_no
        self.completed = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Preview ini hanya bisa dikonfirmasi oleh admin yang mengunggahnya.",
                ephemeral=True,
            )
            return False
        return True

    async def on_timeout(self):
        for child in self.children:
            child.disabled = True

    @discord.ui.button(label="Confirm Import", style=discord.ButtonStyle.success)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        try:
            race_id = await asyncio.to_thread(
                save_race,
                self.guild_id,
                self.round_no,
                self.parsed.circuit,
                self.parsed.fastest_lap_driver,
                self.parsed.fastest_lap_time,
                self.parsed.pole_driver,
                self.parsed.pole_time,
                self.parsed.driver_of_the_day,
                self.source_filename,
                self.import_hash,
                self.parsed.results,
            )
        except ValueError as exc:
            await interaction.followup.send(f"❌ {exc}", ephemeral=True)
            return
        except Exception as exc:
            print(f"Race result import error: {exc}")
            await interaction.followup.send(
                "❌ Gagal menyimpan race result. Cek log bot.",
                ephemeral=True,
            )
            return

        self.completed = True
        for child in self.children:
            child.disabled = True
        await interaction.message.edit(view=self)
        await interaction.followup.send(
            f"✅ Race result tersimpan sebagai **{race_id}**. "
            f"{len(self.parsed.results)} driver/result masuk ke ledger.",
            ephemeral=True,
        )

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.danger)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_message("Import dibatalkan.", ephemeral=True)
        self.completed = True
        for child in self.children:
            child.disabled = True
        await interaction.message.edit(view=self)


class RaceResults(commands.GroupCog, name="race-result"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        super().__init__()

    @app_commands.command(name="import", description="Import hasil race dari screenshot.")
    @app_commands.checks.has_permissions(administrator=True)
    async def import_result(
        self,
        interaction: discord.Interaction,
        screenshot: discord.Attachment,
    ):
        await interaction.response.defer(ephemeral=True)

        content_type = (screenshot.content_type or "").lower()
        if not content_type.startswith("image/"):
            await interaction.followup.send("❌ File harus berupa gambar.", ephemeral=True)
            return

        try:
            image_bytes = await screenshot.read()
            try:
                roster = await asyncio.to_thread(sheets.get_all_members)
            except Exception:
                roster = []

            known_drivers = [
                member["name"]
                for member in roster
                if (
                    member.get("name")
                    and (
                        "driver" in member.get("category", "").strip().casefold()
                        or "driver" in member.get("role", "").strip().casefold()
                    )
                    and member.get("status", "").strip().casefold() in {"", "active"}
                )
            ]
            known_teams = [
                member["team"]
                for member in roster
                if member.get("team", "").strip()
            ]

            parsed = await asyncio.to_thread(
                parse_race_image,
                image_bytes,
                known_drivers,
                known_teams,
            )
        except Exception as exc:
            print(f"Race parser error: {exc}")
            await interaction.followup.send(
                "❌ Screenshot tidak bisa diproses. Pastikan formatnya sama dengan "
                "hasil race yang dipakai Vreeobot.",
                ephemeral=True,
            )
            return

        if any(warning.startswith("BLOCKING:") for warning in parsed.warnings):
            blocking = [warning.removeprefix("BLOCKING:").strip() for warning in parsed.warnings if warning.startswith("BLOCKING:")]
            await interaction.followup.send(
                "❌ Import dihentikan supaya data tidak rusak.\n"
                + "\n".join(f"• {warning}" for warning in blocking)
                + "\n\nNama driver adalah kunci data, jadi screenshot harus menghasilkan nama yang 100% cocok dengan roster.",
                ephemeral=True,
            )
            return

        guild_id = str(interaction.guild_id)
        import_hash = make_import_hash(image_bytes)
        duplicate = await asyncio.to_thread(
            find_race_by_hash,
            import_hash,
        )
        if duplicate:
            await interaction.followup.send(
                f"⚠️ Screenshot ini sudah pernah diimport sebagai **{duplicate['race_id']}**.",
                ephemeral=True,
            )
            return

        round_no = await asyncio.to_thread(_match_round, guild_id, parsed.circuit)
        view = RaceImportView(
            interaction.user.id,
            guild_id,
            screenshot.filename,
            import_hash,
            parsed,
            round_no,
        )

        await interaction.followup.send(
            embed=_preview_embed(parsed, round_no),
            view=view,
            ephemeral=True,
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(RaceResults(bot))
