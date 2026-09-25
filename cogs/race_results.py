from __future__ import annotations

import asyncio
import discord
from discord import app_commands
from discord.ext import commands

import sheets
from race_results_data import find_race_by_hash, make_import_hash, save_race
from race_results_parser import ParsedRace, _canonicalize, parse_race_image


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


def _preview_embed(parsed: ParsedRace, round_no: str, division: str = "") -> discord.Embed:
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


class EditDriverModal(discord.ui.Modal, title="Edit Driver"):
    row_number = discord.ui.TextInput(
        label="Nomor baris",
        placeholder="Contoh: 7",
        required=True,
        max_length=2,
    )
    driver_name = discord.ui.TextInput(
        label="Nama driver",
        placeholder="Pilih nama driver yang benar dari roster",
        required=True,
        max_length=80,
    )

    def __init__(self, view: "RaceImportView"):
        super().__init__()
        self.import_view = view

    async def on_submit(self, interaction: discord.Interaction):
        try:
            row_index = int(str(self.row_number.value).strip()) - 1
        except ValueError:
            await interaction.response.send_message("❌ Nomor baris harus berupa angka.", ephemeral=True)
            return

        if row_index < 0 or row_index >= len(self.import_view.parsed.results):
            await interaction.response.send_message(
                f"❌ Baris harus antara 1–{len(self.import_view.parsed.results)}.",
                ephemeral=True,
            )
            return

        edited = str(self.driver_name.value).strip()
        canonical = _canonicalize(edited, self.import_view.known_drivers, threshold=0.94)
        if not canonical:
            await interaction.response.send_message(
                "❌ Nama driver tidak ditemukan di roster aktif. Masukkan nama yang benar.",
                ephemeral=True,
            )
            return

        for index, row in enumerate(self.import_view.parsed.results):
            if index != row_index and row.get("driver", "").casefold() == canonical.casefold():
                await interaction.response.send_message(
                    f"❌ **{canonical}** sudah dipakai di baris {index + 1}.",
                    ephemeral=True,
                )
                return

        self.import_view.parsed.results[row_index]["driver"] = canonical
        await interaction.response.send_message(
            f"✅ Baris {row_index + 1} diperbaiki menjadi **{canonical}**.",
            ephemeral=True,
        )

        if self.import_view.message:
            await self.import_view.message.edit(
                embed=_preview_embed(self.import_view.parsed, self.import_view.round_no, self.import_view.division),
                view=self.import_view,
            )


class RaceImportView(discord.ui.View):
    def __init__(
        self,
        owner_id: int,
        guild_id: str,
        source_filename: str,
        import_hash: str,
        parsed: ParsedRace,
        round_no: str,
        known_drivers: list[str],
        division: str,
    ):
        super().__init__(timeout=180)
        self.owner_id = owner_id
        self.guild_id = guild_id
        self.source_filename = source_filename
        self.import_hash = import_hash
        self.parsed = parsed
        self.round_no = round_no
        self.known_drivers = known_drivers
        self.division = division
        self.message: discord.Message | discord.InteractionMessage | None = None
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
        if self.message:
            try:
                await self.message.edit(view=self)
            except Exception:
                pass

    @discord.ui.button(label="Edit Driver", style=discord.ButtonStyle.primary)
    async def edit_driver(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(EditDriverModal(self))

    @discord.ui.button(label="Confirm Import", style=discord.ButtonStyle.success)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        invalid = []
        seen: dict[str, int] = {}
        for index, row in enumerate(self.parsed.results, start=1):
            driver = row.get("driver", "").strip()
            if not driver:
                invalid.append(f"Baris {index}: nama driver belum diperbaiki.")
                continue
            canonical = _canonicalize(driver, self.known_drivers, threshold=0.94)
            if not canonical:
                invalid.append(f"Baris {index}: **{driver}** bukan nama driver roster.")
                continue
            row["driver"] = canonical
            key = canonical.casefold()
            if key in seen:
                invalid.append(f"Baris {index}: **{canonical}** duplikat dengan baris {seen[key]}.")
            else:
                seen[key] = index

        if invalid:
            await interaction.response.send_message(
                "❌ Belum bisa diimport karena masih ada nama driver yang bermasalah:\n"
                + "\n".join(f"• {item}" for item in invalid[:15])
                + "\n\nGunakan **Edit Driver** untuk memperbaiki barisnya.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        try:
            race_id = await asyncio.to_thread(
                save_race,
                self.guild_id,
                self.round_no,
                self.parsed.circuit,
                self.division,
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
        if self.message:
            await self.message.edit(view=self)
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
        if self.message:
            await self.message.edit(view=self)




class RaceResults(commands.GroupCog, name="race-result"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        super().__init__()

    @app_commands.command(name="import", description="Import hasil race dari screenshot.")
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(
        division="Divisi race",
        round_no="Round/putaran race",
        screenshot="Screenshot hasil race",
    )
    @app_commands.choices(
        division=[
            app_commands.Choice(name="Premio", value="Premio"),
            app_commands.Choice(name="Zwei", value="Zwei"),
        ]
    )
    async def import_result(
        self,
        interaction: discord.Interaction,
        division: app_commands.Choice[str],
        round_no: app_commands.Range[int, 1, 99],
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

            active_members = [
                member for member in roster
                if (
                    member.get("name")
                    and member.get("status", "").strip().casefold() in {"", "active"}
                )
            ]
            known_drivers = [
                member["name"]
                for member in active_members
                if (
                    "driver" in member.get("category", "").strip().casefold()
                    or "driver" in member.get("role", "").strip().casefold()
                )
            ]
            # Some guilds do not label drivers explicitly in Members.
            # Fall back to active members who belong to a team, instead of
            # passing an empty roster to the OCR canonicalizer.
            if len(known_drivers) < 10:
                known_drivers = [
                    member["name"]
                    for member in active_members
                    if member.get("team", "").strip()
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

        selected_round = str(round_no)
        if not selected_round:
            selected_round = await asyncio.to_thread(_match_round, guild_id, parsed.circuit)
        view = RaceImportView(
            interaction.user.id,
            guild_id,
            screenshot.filename,
            import_hash,
            parsed,
            selected_round,
            known_drivers,
            division.value,
        )

        message = await interaction.followup.send(
            embed=_preview_embed(parsed, selected_round, division.value),
            view=view,
            ephemeral=True,
            wait=True,
        )
        view.message = message


async def setup(bot: commands.Bot):
    await bot.add_cog(RaceResults(bot))
