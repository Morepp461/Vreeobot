from __future__ import annotations

import asyncio
import re
import uuid
import discord
from discord import app_commands
from discord.ext import commands

import sheets
from race_results_data import delete_race, find_race_by_hash, make_import_hash, save_race
from race_sessions_data import delete_session, find_session_by_hash, find_session_by_event, get_session_results, save_session
from race_news import publish_race_news, publish_session_news, delete_race_news, delete_session_news, retract_race_news
from race_results_parser import ParsedRace, _canonicalize, _normalize_gap, _normalize_time


def _sync_market_race_scores(guild_id: str) -> None:
    from race_analytics_data import get_analytics_snapshot, market_value_scores

    races, results = get_analytics_snapshot(guild_id)
    season = sheets.get_development_config().get("season", 1)
    performance, achievement = market_value_scores(results, races, season)
    # Race input owns only Market Value columns E (Performance) and G (Achievement).
    # F/Overall Skill remains Development-owned; K/L/M/N/O remain Sheet-owned.
    sheets.sync_market_race_scores(performance, achievement)



def _load_event_roster(division: str) -> tuple[list[str], list[str]]:
    roster = sheets.get_race_roster(division)
    known_drivers = sorted({str(name).strip() for name in roster.get("drivers", []) if str(name).strip()}, key=str.casefold)
    known_teams = sorted({str(name).strip() for name in roster.get("teams", []) if str(name).strip()}, key=str.casefold)
    if str(division).strip().casefold() in {"premio", "zwei"} and not known_drivers:
        raise ValueError(
            f"Roster {division} kosong. Import dihentikan agar division tidak tercampur."
        )
    return known_drivers, known_teams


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


def _warning_items(view: "RaceImportView") -> list[dict[str, object]]:
    """Recompute warnings from current editable data so fixed warnings disappear."""
    parsed = view.parsed
    items: list[dict[str, object]] = []

    def add(label: str, field: str, row: int | None = None):
        items.append({"label": label, "field": field, "row": row})

    if view.session_type == "RACE":
        if not parsed.fastest_lap_driver or not parsed.fastest_lap_time:
            add("Fastest Lap tidak lengkap", "fastest_lap_driver")
        if not parsed.pole_driver or not parsed.pole_time:
            add("Pole tidak lengkap", "pole_driver")
        if not parsed.driver_of_the_day:
            add("Driver of the Day tidak terbaca", "driver_of_the_day")

    for index, row in enumerate(parsed.results):
        n = index + 1
        driver = str(row.get("driver", "")).strip()
        if not driver:
            add(f"Baris {n}: driver tidak terbaca", "driver", n)
        elif view.known_drivers and not _canonicalize(driver, view.known_drivers, threshold=0.94):
            add(f"Baris {n}: driver tidak cocok roster", "driver", n)
        if not str(row.get("team", "")).strip():
            add(f"Baris {n}: team tidak terbaca", "team", n)
        if str(row.get("status", "FINISHED")).upper() == "FINISHED" and not str(row.get("time", "")).strip():
            add(f"Baris {n}: waktu finish tidak terbaca", "time", n)

    drivers = [str(r.get("driver", "")).strip().casefold() for r in parsed.results if str(r.get("driver", "")).strip()]
    if len(set(drivers)) != len(drivers):
        add("Ada driver duplikat", "driver")

    roster = {str(name).strip().casefold() for name in view.known_drivers if str(name).strip()}
    if roster:
        parsed_set = set(drivers)
        if len(parsed.results) != len(roster):
            add(
                f"Jumlah hasil {len(parsed.results)} tidak sama dengan roster {len(roster)} driver",
                "driver",
            )
        missing = sorted(roster - parsed_set)
        extra = sorted(parsed_set - roster)
        if missing:
            add("Driver roster belum terbaca: " + ", ".join(missing[:8]), "driver")
        if extra:
            add("Driver di luar roster: " + ", ".join(extra[:8]), "driver")
    return items


def _strict_import_validation(view: "RaceImportView") -> list[str]:
    """Final data-integrity gate before any Race/Session ledger write."""
    rows = view.parsed.results
    errors: list[str] = []
    expected = {str(name).strip().casefold() for name in view.known_drivers if str(name).strip()}
    actual = {
        str(row.get("driver", "")).strip().casefold()
        for row in rows
        if str(row.get("driver", "")).strip()
    }

    if expected and len(rows) != len(expected):
        errors.append(f"Jumlah hasil {len(rows)} tidak sama dengan roster {len(expected)} driver.")
    missing = sorted(expected - actual)
    extra = sorted(actual - expected)
    if missing:
        errors.append("Driver roster belum terbaca: " + ", ".join(missing[:8]) + ".")
    if extra:
        errors.append("Driver di luar roster event: " + ", ".join(extra[:8]) + ".")

    seen_positions: dict[int, int] = {}
    for index, row in enumerate(rows, start=1):
        driver = str(row.get("driver", "")).strip()
        status = str(row.get("status", "FINISHED")).strip().upper() or "FINISHED"
        pos = str(row.get("pos", "")).strip().upper()
        grid = str(row.get("grid", "")).strip()
        number = str(row.get("driver_number", "")).strip()
        time_value = str(row.get("time", "")).strip()
        team = str(row.get("team", "")).strip()

        if not driver:
            errors.append(f"Baris {index}: driver belum diisi.")
            continue
        if not team:
            errors.append(f"{driver}: team belum diisi.")
        if not re.fullmatch(r"\\d+", number):
            errors.append(f"{driver}: Driver Number harus angka.")
        if view.session_type == "QUALIFICATION":
            if not re.fullmatch(r"\\d+", grid):
                errors.append(f"{driver}: grid harus angka.")
        elif view.session_type == "RACE":
            if grid and not re.fullmatch(r"\\d+", grid):
                errors.append(f"{driver}: grid hasil Qualification tidak valid.")
        if status not in {"FINISHED", "DNF", "DNS", "DSQ"}:
            errors.append(f"{driver}: status tidak valid ({status}).")

        if status == "FINISHED":
            if not pos or not re.fullmatch(r"\\d+", pos):
                errors.append(f"{driver}: posisi FINISHED harus angka.")
            elif int(pos) in seen_positions:
                errors.append(
                    f"{driver}: posisi {pos} duplikat dengan baris {seen_positions[int(pos)]}."
                )
            else:
                seen_positions[int(pos)] = index
            if not time_value or not _normalize_time(time_value):
                errors.append(f"{driver}: waktu finish tidak valid.")
        else:
            if pos and pos != "DNF" and not re.fullmatch(r"\\d+", pos):
                errors.append(f"{driver}: posisi harus angka, DNF, atau kosong untuk {status}.")

        if view.session_type in {"RACE", "SPRINT"} and not str(row.get("tyres", "")).strip():
            errors.append(f"{driver}: compound tyre tidak terbaca.")

    return errors


def _warning_progress(view: "RaceImportView") -> str:
    current = len(_warning_items(view))
    total = max(view.initial_warning_count, current)
    resolved = max(0, total - current)
    return f"Parser Check: **{resolved}/{total}** warning selesai • **{current}** tersisa"


def _preview_embed(parsed: ParsedRace, round_no: str, division: str = "", view: "RaceImportView | None" = None) -> discord.Embed:
    embed = discord.Embed(
        title=f"🏁 {(view.session_type.title() if view else 'Race Result')} Preview • {parsed.circuit or 'Unknown Circuit'}",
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
        )
        embed.add_field(name=label[:256], value=value[:1024], inline=False)

    warnings = _warning_items(view) if view else parsed.warnings
    if warnings:
        warning_text = "\n".join(f"• {item['label']}" for item in warnings)
        embed.add_field(
            name=f"⚠️ Parser Warnings ({len(warnings)})",
            value=warning_text[:1024],
            inline=False,
        )
        if view:
            embed.add_field(name="📊 Progress", value=_warning_progress(view), inline=False)
    elif view:
        embed.add_field(
            name="✅ Parser Check",
            value=f"{view.initial_warning_count}/{view.initial_warning_count} warning selesai • Tidak ada parser warning tersisa.",
            inline=False,
        )
    embed.set_footer(text=f"{len(parsed.results)} rows detected • {'Warnings harus dibereskan dulu' if warnings else 'Siap untuk Edit Data / Confirm'}")
    return embed



class EditRaceDataModal(discord.ui.Modal, title="Edit Race Data"):
    row_number = discord.ui.TextInput(
        label="Nomor baris",
        placeholder="1-24 untuk result, kosong untuk header",
        required=False,
        max_length=2,
    )
    field = discord.ui.TextInput(
        label="Field",
        placeholder="driver, team, grid, time, gap, pos, driver_number, status, fastest_lap_driver, dll",
        required=True,
        max_length=32,
    )
    value = discord.ui.TextInput(
        label="Nilai baru",
        placeholder="Contoh: Charles Leclerc",
        required=True,
        max_length=100,
    )

    def __init__(self, view: "RaceImportView", preset_field: str = "", preset_row: int | None = None):
        super().__init__()
        self.import_view = view
        if preset_field:
            self.field.default = preset_field
        if preset_row is not None:
            self.row_number.default = str(preset_row)

    async def on_submit(self, interaction: discord.Interaction):
        field = str(self.field.value).strip().casefold().replace(" ", "_")
        aliases = {
            "driver": "driver",
            "nama": "driver",
            "name": "driver",
            "team": "team",
            "tim": "team",
            "grid": "grid",
            "time": "time",
            "gap": "gap",
            "driver_number": "driver_number",
            "number": "driver_number",
            "status": "status",
            "pos": "pos",
            "position": "pos",
            "fastest": "fastest_lap_driver",
            "fastest_lap": "fastest_lap_driver",
            "fastest_lap_driver": "fastest_lap_driver",
            "fastest_time": "fastest_lap_time",
            "fastest_lap_time": "fastest_lap_time",
            "dotd": "driver_of_the_day",
            "driver_of_the_day": "driver_of_the_day",
            "circuit": "circuit",
            "round": "round",
            "round_no": "round",
            "division": "division",
        }
        field = aliases.get(field, field)
        if field == "grid" and self.import_view.session_type == "RACE":
            await interaction.response.send_message(
                "❌ Grid Race otomatis mengikuti hasil Qualification. Grid tidak perlu dan tidak bisa diisi manual.",
                ephemeral=True,
            )
            return
        allowed = {
            "driver", "driver_number", "team", "grid", "time", "gap", "status", "pos",
            "fastest_lap_driver", "fastest_lap_time",
            "driver_of_the_day",
            "circuit", "round", "division",
        }
        if field not in allowed:
            await interaction.response.send_message(
                "❌ Field tidak dikenal. Gunakan driver, team, grid, time, gap, pos, "
                "fastest_lap_driver, fastest_lap_time, "
                "driver_of_the_day, circuit, round, atau division.",
                ephemeral=True,
            )
            return

        raw_value = str(self.value.value).strip()
        # Allow one header edit such as "Harendro Prabu. 1:35:834".
        if field in {"fastest_lap_driver", "pole_driver"}:
            match = re.match(r"^(.+?)\s*(?:\.|\s+[-—]\s+)\s*(\d{1,2}:\d{2}(?::\d{3})?(?:[.,]\d{3})?)$", raw_value)
            if match:
                driver_part, time_part = match.groups()
                if re.fullmatch(r"\d{1,2}:\d{2}:\d{3}", time_part):
                    time_part = time_part.replace(":", ".", 1)
                driver_canonical = _canonicalize(driver_part, self.import_view.known_drivers, threshold=0.94)
                if not driver_canonical:
                    await interaction.response.send_message(
                        "❌ Nama driver tidak ditemukan di roster aktif event ini.", ephemeral=True
                    )
                    return
                setattr(self.import_view.parsed, field, driver_canonical)
                time_field = "fastest_lap_time" if field == "fastest_lap_driver" else "pole_time"
                setattr(self.import_view.parsed, time_field, time_part.replace(",", "."))
                await interaction.response.send_message(
                    f"✅ {('Fastest Lap' if field == 'fastest_lap_driver' else 'Pole')} diperbarui.",
                    ephemeral=True,
                )
                if self.import_view.message:
                    await self.import_view.message.edit(
                        embed=_preview_embed(
                            self.import_view.parsed,
                            self.import_view.round_no,
                            self.import_view.division,
                            self.import_view,
                        ),
                        view=self.import_view,
                    )
                return
        if not raw_value:
            await interaction.response.send_message("❌ Nilai baru tidak boleh kosong.", ephemeral=True)
            return

        if field in {"fastest_lap_time", "pole_time", "time"}:
            if field == "time":
                row_text_for_time = str(self.row_number.value).strip()
                try:
                    row_index_for_time = int(row_text_for_time) - 1
                except ValueError:
                    row_index_for_time = -1
                current_status = ""
                if 0 <= row_index_for_time < len(self.import_view.parsed.results):
                    current_status = str(
                        self.import_view.parsed.results[row_index_for_time].get("status", "")
                    ).strip().upper()
                if current_status in {"DNF", "DNS", "DSQ"}:
                    normalized_laps = _normalize_gap(raw_value)
                    if normalized_laps and "Laps" in normalized_laps:
                        raw_value = normalized_laps
                    else:
                        normalized_time = _normalize_time(raw_value)
                        if not normalized_time:
                            await interaction.response.send_message(
                                "❌ Untuk DNF/DNS/DSQ, Time boleh `+14 Laps` atau waktu valid.",
                                ephemeral=True,
                            )
                            return
                        raw_value = normalized_time
                else:
                    normalized_time = _normalize_time(raw_value)
                    if not normalized_time:
                        await interaction.response.send_message(
                            "❌ Format waktu tidak valid. Contoh: `1:35.825` atau `1:35:825`.",
                            ephemeral=True,
                        )
                        return
                    raw_value = normalized_time
            else:
                normalized_time = _normalize_time(raw_value)
                if not normalized_time:
                    await interaction.response.send_message(
                        "❌ Format waktu tidak valid. Contoh: `1:35.825` atau `1:35:825`.",
                        ephemeral=True,
                    )
                    return
                raw_value = normalized_time

        if field in {"driver", "fastest_lap_driver", "pole_driver", "driver_of_the_day"}:
            canonical = _canonicalize(raw_value, self.import_view.known_drivers, threshold=0.94)
            if not canonical:
                await interaction.response.send_message(
                    "❌ Nama driver tidak ditemukan di roster aktif event ini.",
                    ephemeral=True,
                )
                return
            raw_value = canonical

        if field == "division":
            value_cf = raw_value.casefold()
            if value_cf not in {"premio", "zwei"}:
                await interaction.response.send_message("❌ Division hanya Premio atau Zwei.", ephemeral=True)
                return
            raw_value = "Premio" if value_cf == "premio" else "Zwei"

        if field == "round":
            try:
                round_int = int(raw_value)
                if not 1 <= round_int <= 99:
                    raise ValueError
                raw_value = str(round_int)
            except ValueError:
                await interaction.response.send_message("❌ Round harus angka 1-99.", ephemeral=True)
                return

        row_text = str(self.row_number.value).strip()
        header_fields = {
            "fastest_lap_driver", "fastest_lap_time", "pole_driver", "pole_time",
            "driver_of_the_day", "circuit", "round", "division",
        }
        if field in header_fields:
            if row_text:
                await interaction.response.send_message(
                    "❌ Field header tidak memakai nomor baris. Kosongkan Nomor baris.",
                    ephemeral=True,
                )
            else:
                setattr(self.import_view.parsed, field, raw_value)
                await interaction.response.send_message(f"✅ **{field}** diperbarui.", ephemeral=True)
        else:
            try:
                row_index = int(row_text) - 1
            except ValueError:
                await interaction.response.send_message(
                    "❌ Nomor baris wajib diisi untuk field hasil race.",
                    ephemeral=True,
                )
                return
            if row_index < 0 or row_index >= len(self.import_view.parsed.results):
                await interaction.response.send_message(
                    f"❌ Baris harus antara 1–{len(self.import_view.parsed.results)}.",
                    ephemeral=True,
                )
                return

            if field == "driver":
                for index, row in enumerate(self.import_view.parsed.results):
                    if index != row_index and row.get("driver", "").casefold() == raw_value.casefold():
                        await interaction.response.send_message(
                            f"❌ **{raw_value}** sudah dipakai di baris {index + 1}.",
                            ephemeral=True,
                        )
                        return

            self.import_view.parsed.results[row_index][field] = raw_value
            await interaction.response.send_message(
                f"✅ Baris {row_index + 1}: **{field}** diperbarui.",
                ephemeral=True,
            )

        if field == "round":
            self.import_view.round_no = raw_value
            calendar = await asyncio.to_thread(sheets.get_calendar, self.import_view.guild_id)
            match = next((item for item in calendar if str(item["round"]) == raw_value), None)
            if match:
                self.import_view.parsed.circuit = match["circuit"]
        elif field == "division":
            self.import_view.division = raw_value

        self.import_view.warning_select.refresh()
        if self.import_view.message:
            await self.import_view.message.edit(
                embed=_preview_embed(
                    self.import_view.parsed,
                    self.import_view.round_no,
                    self.import_view.division,
                    self.import_view,
                ),
                view=self.import_view,
            )




class ParserWarningSelect(discord.ui.Select):
    def __init__(self, view: "RaceImportView"):
        self.import_view = view
        super().__init__(
            placeholder="🛠️ Pilih Parser Warning untuk diperbaiki",
            options=[],
            row=1,
        )
        self.refresh()

    def refresh(self):
        warnings = _warning_items(self.import_view)
        options = []
        seen_targets: dict[str, int] = {}
        for item in warnings[:25]:
            target = f"{item['field']}|{item['row'] if item['row'] is not None else ''}"
            occurrence = seen_targets.get(target, 0)
            seen_targets[target] = occurrence + 1
            options.append(
                discord.SelectOption(
                    label=str(item["label"])[:100],
                    # Multiple warnings can legitimately point at the same
                    # field/row. Keep the target stable while making each
                    # Discord option value unique.
                    value=f"{target}|{occurrence}"[:100],
                    description="Pilih untuk memperbaiki warning ini",
                )
            )
        self.options = options or [
            discord.SelectOption(label="Semua parser warning selesai", value="none")
        ]
        self.disabled = not warnings


    async def callback(self, interaction: discord.Interaction):
        warnings = _warning_items(self.import_view)
        selected = self.values[0]
        if selected == "none":
            await interaction.response.send_message("✅ Semua parser warning sudah selesai.", ephemeral=True)
            return
        try:
            selected_field, selected_row, selected_occurrence = selected.rsplit("|", 2)
            selected_row_value = int(selected_row) if selected_row else None
            occurrence = int(selected_occurrence)
        except (ValueError, TypeError):
            selected_field = ""
            selected_row_value = None
            occurrence = -1

        matches = [
            warning
            for warning in warnings
            if str(warning["field"]) == selected_field
            and warning["row"] == selected_row_value
        ]
        item = matches[occurrence] if 0 <= occurrence < len(matches) else None
        if item is None:
            await interaction.response.send_message("❌ Warning sudah berubah. Coba pilih lagi.", ephemeral=True)
            return
        await interaction.response.send_modal(
            EditRaceDataModal(
                self.import_view,
                preset_field=str(item["field"]),
                preset_row=item["row"] if item["row"] is not None else None,
            )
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
        session_type: str = "RACE",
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
        self.session_type = session_type
        self.message: discord.Message | discord.InteractionMessage | None = None
        self.completed = False
        self.initial_warning_count = max(1, len(_warning_items(self)))
        self.warning_select = ParserWarningSelect(self)
        self.add_item(self.warning_select)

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

    @discord.ui.button(label="Edit Data", style=discord.ButtonStyle.primary)
    async def edit_data(self, interaction: discord.Interaction, button: discord.ui.Button):
        if _warning_items(self):
            await interaction.response.send_message("⚠️ Selesaikan semua Parser Warning dulu dari dropdown di atas.", ephemeral=True)
            return
        await interaction.response.send_modal(EditRaceDataModal(self))

    @discord.ui.button(label="Confirm Import", style=discord.ButtonStyle.success)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if _warning_items(self):
            await interaction.response.send_message("❌ Masih ada Parser Warning. Selesaikan semuanya dulu.", ephemeral=True)
            return
        invalid = []
        expected = {str(name).strip().casefold() for name in self.known_drivers if str(name).strip()}
        actual = {
            str(row.get("driver", "")).strip().casefold()
            for row in self.parsed.results
            if str(row.get("driver", "")).strip()
        }
        if expected and len(self.parsed.results) != len(expected):
            invalid.append(
                f"Jumlah hasil {len(self.parsed.results)} tidak sama dengan roster {len(expected)} driver."
            )
        missing = sorted(expected - actual)
        extra = sorted(actual - expected)
        if missing:
            invalid.append("Driver roster belum terbaca: " + ", ".join(missing[:8]) + ".")
        if extra:
            invalid.append("Driver di luar roster event: " + ", ".join(extra[:8]) + ".")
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

        if self.session_type == "RACE":
            try:
                qualification = await asyncio.to_thread(
                    find_session_by_event,
                    self.guild_id,
                    int(float(sheets.get_development_config().get("season", 1))),
                    self.round_no,
                    "QUALIFICATION",
                    self.division,
                )
                if not qualification:
                    invalid.append(
                        f"Qualification Round {self.round_no} {self.division} belum tersimpan; "
                        "Race tidak bisa mengambil Grid otomatis."
                    )
                else:
                    qualification_results = await asyncio.to_thread(
                        get_session_results, qualification["session_id"]
                    )
                    grid_by_driver = {
                        str(row.get("driver", "")).strip().casefold(): str(row.get("grid", "")).strip()
                        for row in qualification_results
                        if str(row.get("driver", "")).strip()
                    }
                    missing_grid = []
                    for row in self.parsed.results:
                        driver_key = str(row.get("driver", "")).strip().casefold()
                        inherited_grid = grid_by_driver.get(driver_key, "")
                        if not inherited_grid:
                            missing_grid.append(str(row.get("driver", "")).strip() or "Unknown")
                        else:
                            row["grid"] = inherited_grid
                    if missing_grid:
                        invalid.append(
                            "Grid Qualification tidak ditemukan untuk: "
                            + ", ".join(missing_grid[:8]) + "."
                        )
            except Exception as exc:
                invalid.append(
                    f"Gagal mengambil Grid dari Qualification: {type(exc).__name__}: {exc}"
                )

        invalid.extend(_strict_import_validation(self))
        if invalid:
            await interaction.response.send_message(
                "❌ Belum bisa diimport karena data hasil belum valid:\n"
                + "\n".join(f"• {item}" for item in invalid[:15])
                + "\n\nGunakan **Edit Data** untuk memperbaiki data sebelum Confirm Import.",
                ephemeral=True,
            )
            return

        await interaction.response.send_message("⏳ Menyimpan hasil ke ledger...", ephemeral=True)
        try:
            if self.session_type == "RACE":
                record_id = await asyncio.to_thread(
                    save_race,
                    self.guild_id, self.round_no, self.parsed.circuit, self.division,
                    self.parsed.fastest_lap_driver, self.parsed.fastest_lap_time,
                    self.parsed.pole_driver, self.parsed.pole_time,
                    self.parsed.driver_of_the_day, self.source_filename,
                    self.import_hash, self.parsed.results,
                )
            else:
                record_id = await asyncio.to_thread(
                    save_session,
                    self.guild_id, self.round_no, self.parsed.circuit, self.session_type,
                    self.division, self.source_filename, self.import_hash, self.parsed.results,
                    self.parsed.fastest_lap_driver, self.parsed.fastest_lap_time,
                    self.parsed.pole_driver, self.parsed.pole_time,
                )
        except ValueError as exc:
            await interaction.edit_original_response(content=f"❌ {exc}")
            return
        except Exception as exc:
            print(f"Race result import error: {exc}")
            await interaction.edit_original_response(content="❌ Gagal menyimpan race result. Cek log bot.")
            return

        # Qualification, Sprint, and Race all affect the same Market Performance
        # snapshot because Pole contributes +2 Championship points.
        if self.session_type in {"QUALIFICATION", "SPRINT", "RACE"}:
            try:
                await asyncio.to_thread(_sync_market_race_scores, self.guild_id)
            except Exception as exc:
                print(f"Market Value session-score sync error: {exc}")

        news_result = None
        try:
            if self.session_type == "RACE":
                fallback_race = {
                    "race_id": record_id,
                    "round": self.round_no,
                    "circuit": self.parsed.circuit,
                    "pole_driver": self.parsed.pole_driver,
                    "fastest_lap_driver": self.parsed.fastest_lap_driver,
                    "driver_of_the_day": self.parsed.driver_of_the_day,
                }
                news_result = await publish_race_news(
                    interaction.client,
                    self.guild_id,
                    record_id,
                    fallback_race=fallback_race,
                    fallback_rows=self.parsed.results,
                )
            else:
                news_result = await publish_session_news(
                    interaction.client,
                    self.guild_id,
                    record_id,
                    fallback_session={
                        "session_id": record_id,
                        "session_type": self.session_type,
                        "round": self.round_no,
                        "division": self.division,
                        "circuit": self.parsed.circuit,
                        "fastest_lap_driver": self.parsed.fastest_lap_driver,
                    },
                    fallback_rows=self.parsed.results,
                )
        except Exception as exc:
            # Ledger save must stay successful even if the external Sheets quota
            # temporarily blocks Paddock. Keep the error visible in logs and
            # surface the news state in the confirmation response.
            print(f"{self.session_type} news publish error: {exc}")

        self.completed = True
        for child in self.children:
            child.disabled = True
        if self.message:
            await self.message.edit(view=self)
        news_note = ""
        if isinstance(news_result, dict):
            news_note = (
                f" Paddock: **{news_result.get('published', 0)} published"
                f" • {news_result.get('queued', 0)} queued"
                f" • {news_result.get('skipped', 0)} skipped**."
            )
        elif news_result is None:
            news_note = " Paddock: **gagal diproses; ledger tetap aman.**"
        await interaction.edit_original_response(content=(
            f"✅ {self.session_type.title()} tersimpan sebagai **{record_id}**. "
            f"{len(self.parsed.results)} driver/result masuk ke ledger.{news_note}"
        ))

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.danger)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_message("Import dibatalkan.", ephemeral=True)
        self.completed = True
        for child in self.children:
            child.disabled = True
        if self.message:
            await self.message.edit(view=self)





def _manual_roster_data(division: str) -> tuple[list[str], dict[str, str]]:
    """Build the manual-input roster from the same event roster used by race data."""
    known_drivers, _ = _load_event_roster(division)
    allowed = {name.casefold() for name in known_drivers}
    team_map: dict[str, str] = {}
    try:
        # Manual race input must use the same live Members Sheet source as the
        # event roster. get_all_members() may be backed by stale Supabase data.
        members = sheets.get_all_members_live()
    except Exception:
        members = []
    for member in members:
        name = str(member.get("name", "")).strip()
        team = str(member.get("team", "")).strip()
        key = name.casefold()
        if key not in allowed or not team:
            continue
        team_map.setdefault(key, team)
    return known_drivers, team_map


def _manual_row_complete(row: dict[str, str]) -> bool:
    driver = str(row.get("driver", "")).strip()
    pos = str(row.get("pos", "")).strip()
    status = str(row.get("status", "FINISHED")).strip().upper() or "FINISHED"
    if not driver:
        return False
    if status not in {"FINISHED", "DNF", "DNS", "DSQ"}:
        return False
    if status == "FINISHED" and not pos:
        return False
    if status == "FINISHED" and not str(row.get("time", "")).strip():
        return False
    return True


def _manual_validation_errors(view: "ManualRaceInputView") -> list[str]:
    errors: list[str] = []
    rows = view.parsed.results
    expected = {name.casefold() for name in view.known_drivers}
    actual = {str(row.get("driver", "")).strip().casefold() for row in rows if str(row.get("driver", "")).strip()}

    if len(rows) != len(expected):
        errors.append(f"Jumlah hasil {len(rows)} tidak sama dengan roster {len(expected)} driver.")
    missing = [name for name in view.known_drivers if name.casefold() not in actual]
    if missing:
        errors.append("Driver belum diisi: " + ", ".join(missing[:8]) + ".")
    if len(actual) != len([row for row in rows if str(row.get("driver", "")).strip()]):
        errors.append("Ada driver duplikat.")

    positions: dict[str, int] = {}
    for index, row in enumerate(rows, start=1):
        driver = str(row.get("driver", "")).strip()
        if not driver:
            errors.append(f"Baris {index}: driver belum dipilih.")
            continue
        status = str(row.get("status", "FINISHED")).strip().upper() or "FINISHED"
        if not str(row.get("team", "")).strip():
            errors.append(f"{driver}: team tidak ditemukan di roster.")
        if status in {"DNS", "DSQ"}:
            # DNS/DSQ did not take part in the race, so no race result fields
            # beyond the status are required.
            continue
        if view.session_type == "RACE" and status in {"DNF", "FINISHED"} and not str(row.get("grid", "")).strip():
            errors.append(f"{driver}: grid Qualification belum tersedia.")
        if status in {"DNS", "DSQ"}:
            pos = str(row.get("pos", "")).strip().upper()
            if pos and pos != "DNF" and not re.fullmatch(r"\d+", pos):
                errors.append(f"{driver}: posisi harus angka jika diisi untuk {status}.")
        else:
            if not str(row.get("pos", "")).strip():
                errors.append(f"{driver}: posisi belum diisi.")
            else:
                pos = str(row["pos"]).strip().upper()
                if pos != "DNF" and not re.fullmatch(r"\d+", pos):
                    errors.append(f"{driver}: posisi harus angka atau DNF.")
                if pos != "DNF":
                    if pos in positions:
                        errors.append(f"{driver}: posisi {pos} duplikat dengan baris {positions[pos]}.")
                    else:
                        positions[pos] = index
        grid = str(row.get("grid", "")).strip()
        if view.session_type == "QUALIFICATION":
            if not re.fullmatch(r"\d+", grid):
                errors.append(f"{driver}: grid harus angka.")
            else:
                grid_value = int(grid)
                if grid_value < 0 or grid_value > len(view.known_drivers):
                    errors.append(f"{driver}: grid harus 0-{len(view.known_drivers)}.")
        elif view.session_type == "RACE" and grid and not re.fullmatch(r"\d+", grid):
            errors.append(f"{driver}: grid Qualification tidak valid.")
        status = str(row.get("status", "FINISHED")).strip().upper() or "FINISHED"
        if status not in {"FINISHED", "DNF", "DNS", "DSQ"}:
            errors.append(f"{driver}: status harus FINISHED, DNF, DNS, atau DSQ.")
        if status == "DNF" and str(row.get("pos", "")).strip().upper() != "DNF":
            errors.append(f"{driver}: status DNF harus memakai posisi DNF.")
        if status in {"DNS", "DSQ"} and str(row.get("pos", "")).strip().upper() == "DNF":
            errors.append(f"{driver}: {status} tidak boleh memakai posisi DNF.")
        if status == "FINISHED" and not str(row.get("time", "")).strip():
            errors.append(f"{driver}: waktu finish belum diisi.")

    numeric_positions = sorted(int(pos) for pos in positions)
    if numeric_positions and numeric_positions != list(range(1, len(numeric_positions) + 1)):
        errors.append("Posisi finish tidak berurutan; harus membentuk klasifikasi 1..N tanpa gap.")

    if view.session_type == "RACE":
        if not view.parsed.fastest_lap_driver or not view.parsed.fastest_lap_time:
            errors.append("Race Meta: Fastest Lap belum lengkap.")
        if not view.parsed.driver_of_the_day:
            errors.append("Race Meta: Driver of the Day belum diisi.")

    return errors


def _manual_preview_embed(view: "ManualRaceInputView") -> discord.Embed:
    rows = view.parsed.results
    completed = sum(_manual_row_complete(row) for row in rows)
    description = (
        f"**Round:** {view.round_no} • **Division:** {view.division}\n"
        f"**Circuit:** {view.parsed.circuit}\n"
        f"**Progress:** **{completed}/{len(rows)} driver** sudah diisi"
    )
    if view.session_type == "RACE":
        description += (
            f"\n**Fastest Lap:** {view.parsed.fastest_lap_driver or '?'} — "
            f"{view.parsed.fastest_lap_time or '?'}"
            f"\n**Driver of the Day:** {view.parsed.driver_of_the_day or '?'}"
        )

    embed = discord.Embed(
        title=f"🏁 Manual {view.session_type.title()} Input • {view.parsed.circuit}",
        description=description,
    )
    for row in rows[:25]:
        driver = row.get("driver", "?")
        team = row.get("team", "?")
        pos = row.get("pos") or "—"
        grid = row.get("grid") or "—"
        timing = row.get("time") or "—"
        gap = row.get("gap") or "—"
        status = row.get("status") or "FINISHED"
        embed.add_field(
            name=f"{pos} • {driver}",
            value=f"#{row.get('driver_number', '—')} • {team} • G{grid} • {timing} • {gap} • {status}",
            inline=False,
        )
    errors = _manual_validation_errors(view)
    if errors:
        embed.add_field(
            name=f"⚠️ Yang masih perlu diisi ({len(errors)})",
            value="\n".join(f"• {item}" for item in errors[:12])[:1024],
            inline=False,
        )
    else:
        embed.add_field(
            name="✅ Siap diimport",
            value="Semua hasil sudah lengkap dan tervalidasi terhadap roster.",
            inline=False,
        )
    embed.set_footer(text="Pilih driver untuk mengisi/edit hasilnya.")
    return embed


class ManualResultModal(discord.ui.Modal, title="Input Hasil Driver"):
    position = discord.ui.TextInput(
        label="Posisi / Status",
        placeholder="Contoh: 1, DNF, DNS, DSQ",
        required=False,
        max_length=4,
    )
    grid = discord.ui.TextInput(
        label="Grid",
        placeholder="Kosongkan untuk DNS / DSQ",
        required=False,
        max_length=3,
    )
    time = discord.ui.TextInput(
        label="Time",
        placeholder="Kosongkan untuk DNS / DSQ",
        required=False,
        max_length=20,
    )
    gap = discord.ui.TextInput(
        label="Gap",
        placeholder="Kosongkan untuk DNS / DSQ",
        required=False,
        max_length=20,
    )

    def __init__(self, view: "ManualRaceInputView", row_index: int):
        super().__init__()
        self.input_view = view
        self.row_index = row_index
        row = view.parsed.results[row_index]
        if view.session_type == "RACE":
            self.remove_item(self.grid)
        else:
            self.grid.default = str(row.get("grid", ""))
        self.position.default = str(row.get("pos", ""))
        self.time.default = str(row.get("time", ""))
        self.gap.default = str(row.get("gap", ""))

    async def on_submit(self, interaction: discord.Interaction):
        row = self.input_view.parsed.results[self.row_index]
        position = str(self.position.value).strip().upper()
        grid = str(self.grid.value).strip() if self.input_view.session_type == "QUALIFICATION" else str(row.get("grid", "")).strip()
        raw_time = str(self.time.value).strip()
        raw_gap = str(self.gap.value).strip()

        status = "FINISHED"
        if position in {"DNF", "DNS", "DSQ"}:
            status = position
            position = "" if position in {"DNS", "DSQ"} else "DNF"

        if position and position != "DNF" and not re.fullmatch(r"\d+", position):
            await interaction.response.send_message("❌ Posisi harus angka, DNF, DNS, atau DSQ.", ephemeral=True)
            return
        if self.input_view.session_type == "QUALIFICATION" and status not in {"DNS", "DSQ"}:
            if not re.fullmatch(r"\d+", grid):
                await interaction.response.send_message("❌ Grid harus angka.", ephemeral=True)
                return
            grid_value = int(grid)
            if grid_value < 0 or grid_value > len(self.input_view.known_drivers):
                await interaction.response.send_message(
                    f"❌ Grid harus berada di antara 0 dan {len(self.input_view.known_drivers)}.",
                    ephemeral=True,
                )
                return
        if position == "DNF" and status == "FINISHED":
            status = "DNF"
        if status not in {"FINISHED", "DNF", "DNS", "DSQ"}:
            await interaction.response.send_message("❌ Status hanya FINISHED, DNF, DNS, atau DSQ.", ephemeral=True)
            return
        if status in {"DNS", "DSQ"}:
            position = ""
            grid = ""
            raw_time = ""
            raw_gap = ""
        elif status == "DNS" and position == "DNF":
            position = ""

        normalized_time = _normalize_time(raw_time) if raw_time else ""
        if raw_time and not normalized_time:
            await interaction.response.send_message("❌ Format Time tidak valid. Contoh 1:32.865.", ephemeral=True)
            return
        normalized_gap = _normalize_gap(raw_gap) if raw_gap else ""
        if raw_gap and not normalized_gap:
            await interaction.response.send_message("❌ Format Gap tidak valid. Contoh +0.639 atau +2 Laps.", ephemeral=True)
            return
        if status == "FINISHED" and not normalized_time:
            await interaction.response.send_message("❌ Driver FINISHED wajib punya Time.", ephemeral=True)
            return

        row["pos"] = position
        row["driver_number"] = ""
        row["grid"] = grid
        row["time"] = normalized_time
        row["gap"] = normalized_gap
        row["status"] = status
        await interaction.response.send_message(f"✅ {row['driver']} diperbarui.", ephemeral=True)
        await self.input_view.refresh_message()


class ManualRaceMetaModal(discord.ui.Modal, title="Race Meta"):
    fastest_driver = discord.ui.TextInput(label="Fastest Lap Driver", required=True, max_length=100)
    fastest_time = discord.ui.TextInput(label="Fastest Lap Time", placeholder="Contoh: 1:41.516", required=True, max_length=20)
    dotd = discord.ui.TextInput(label="Driver of the Day", required=True, max_length=100)

    def __init__(self, view: "ManualRaceInputView"):
        super().__init__()
        self.input_view = view
        self.fastest_driver.default = view.parsed.fastest_lap_driver
        self.fastest_time.default = view.parsed.fastest_lap_time
        self.dotd.default = view.parsed.driver_of_the_day

    async def on_submit(self, interaction: discord.Interaction):
        values = {
            "fastest_lap_driver": str(self.fastest_driver.value).strip(),
            "fastest_lap_time": str(self.fastest_time.value).strip(),
            "driver_of_the_day": str(self.dotd.value).strip(),
        }
        for field in ("fastest_lap_driver", "driver_of_the_day"):
            canonical = _canonicalize(values[field], self.input_view.known_drivers, threshold=0.94)
            if not canonical:
                await interaction.response.send_message(
                    f"❌ Driver {values[field]} tidak ditemukan di roster {self.input_view.division}.",
                    ephemeral=True,
                )
                return
            values[field] = canonical
        normalized = _normalize_time(values["fastest_lap_time"])
        if not normalized:
            await interaction.response.send_message("❌ Format waktu Fastest Lap tidak valid.", ephemeral=True)
            return
        values["fastest_lap_time"] = normalized
        for field, value in values.items():
            setattr(self.input_view.parsed, field, value)
        await interaction.response.send_message("✅ Race Meta diperbarui. Pole diambil dari P1 Qualification.", ephemeral=True)
        await self.input_view.refresh_message()


class ManualDriverSelect(discord.ui.Select):
    def __init__(self, view: "ManualRaceInputView"):
        self.input_view = view
        super().__init__(placeholder="🏎️ Pilih driver untuk input/edit hasil", options=[], row=0)
        self.refresh()

    def refresh(self):
        options = []
        for index, row in enumerate(self.input_view.parsed.results):
            driver = str(row.get("driver", "")).strip()
            status = "✓" if _manual_row_complete(row) else "…"
            options.append(
                discord.SelectOption(
                    label=f"{status} {driver}"[:100],
                    value=str(index),
                    description=str(row.get("team", "") or "Team tidak ditemukan")[:100],
                )
            )
        self.options = options
        self.disabled = not options

    async def callback(self, interaction: discord.Interaction):
        row_index = int(self.values[0])
        await interaction.response.send_modal(ManualResultModal(self.input_view, row_index))


class ManualRaceInputView(discord.ui.View):
    def __init__(
        self,
        owner_id: int,
        guild_id: str,
        round_no: str,
        division: str,
        session_type: str,
        circuit: str,
        known_drivers: list[str],
        team_map: dict[str, str],
    ):
        super().__init__(timeout=900)
        self.owner_id = owner_id
        self.guild_id = guild_id
        self.round_no = str(round_no)
        self.division = division
        self.session_type = session_type
        self.known_drivers = known_drivers
        self.team_map = team_map
        self.parsed = ParsedRace(
            circuit=circuit,
            fastest_lap_driver="",
            fastest_lap_time="",
            pole_driver="",
            pole_time="",
            driver_of_the_day="",
            results=[
                {
                    "pos": "",
                    "driver_number": "",
                    "driver": driver,
                    "team": team_map.get(driver.casefold(), ""),
                    "grid": "",
                    "time": "",
                    "gap": "",
                    "status": "FINISHED",
                }
                for driver in known_drivers
            ],
            warnings=[],
        )
        self.message: discord.Message | discord.InteractionMessage | None = None
        self.saving = False
        self.completed = False
        self.driver_select = ManualDriverSelect(self)
        self.add_item(self.driver_select)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Input ini hanya bisa diisi oleh admin yang membukanya.", ephemeral=True)
            return False
        return True

    async def refresh_message(self):
        self.driver_select.refresh()
        if self.message:
            await self.message.edit(embed=_manual_preview_embed(self), view=self)

    @discord.ui.button(label="Race Meta", style=discord.ButtonStyle.secondary, row=1)
    async def race_meta(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.session_type != "RACE":
            await interaction.response.send_message("Meta hanya tersedia untuk Race.", ephemeral=True)
            return
        await interaction.response.send_modal(ManualRaceMetaModal(self))

    @discord.ui.button(label="Confirm Import", style=discord.ButtonStyle.success, row=1)
    async def confirm_manual(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.saving or self.completed:
            await interaction.response.send_message("⚠️ Import ini sedang diproses atau sudah selesai.", ephemeral=True)
            return
        errors = _manual_validation_errors(self)
        if errors:
            await interaction.response.send_message(
                "❌ Belum lengkap:\n" + "\n".join(f"• {item}" for item in errors[:15]),
                ephemeral=True,
            )
            return

        self.saving = True
        for child in self.children:
            child.disabled = True
        await interaction.response.send_message("⏳ Menyimpan hasil ke ledger...", ephemeral=True)
        source_filename = "Manual input"
        import_hash = make_import_hash(
            f"manual:{uuid.uuid4().hex}:{self.guild_id}:{self.session_type}:{self.round_no}:{self.division}".encode()
        )
        try:
            if self.session_type == "RACE":
                record_id = await asyncio.to_thread(
                    save_race,
                    self.guild_id, self.round_no, self.parsed.circuit, self.division,
                    self.parsed.fastest_lap_driver, self.parsed.fastest_lap_time,
                    "", "",
                    self.parsed.driver_of_the_day, source_filename,
                    import_hash, self.parsed.results,
                )
            else:
                record_id = await asyncio.to_thread(
                    save_session,
                    self.guild_id, self.round_no, self.parsed.circuit, self.session_type,
                    self.division, source_filename, import_hash, self.parsed.results,
                    "", "", "", "",
                )
        except ValueError as exc:
            self.saving = False
            for child in self.children:
                child.disabled = False
            await interaction.edit_original_response(content=f"❌ {exc}")
            return
        except Exception as exc:
            self.saving = False
            for child in self.children:
                child.disabled = False
            print(f"Manual {self.session_type} save error: {exc}")
            await interaction.edit_original_response(content="❌ Gagal menyimpan hasil. Cek log bot.")
            return

        try:
            await asyncio.to_thread(_sync_market_race_scores, self.guild_id)
        except Exception as exc:
            print(f"Market Value manual {self.session_type} sync error: {exc}")

        news_result = None
        try:
            if self.session_type == "RACE":
                news_result = await publish_race_news(
                    interaction.client,
                    self.guild_id,
                    record_id,
                    fallback_race={
                        "race_id": record_id,
                        "round": self.round_no,
                        "circuit": self.parsed.circuit,
                        "pole_driver": self.parsed.pole_driver,
                        "fastest_lap_driver": self.parsed.fastest_lap_driver,
                        "driver_of_the_day": self.parsed.driver_of_the_day,
                    },
                    fallback_rows=self.parsed.results,
                )
            else:
                news_result = await publish_session_news(
                    interaction.client,
                    self.guild_id,
                    record_id,
                    fallback_session={
                        "session_id": record_id,
                        "session_type": self.session_type,
                        "round": self.round_no,
                        "division": self.division,
                        "circuit": self.parsed.circuit,
                        "fastest_lap_driver": getattr(self.parsed, "fastest_lap_driver", ""),
                        "fastest_lap_time": getattr(self.parsed, "fastest_lap_time", ""),
                    },
                    fallback_rows=self.parsed.results,
                )
        except Exception as exc:
            print(f"Manual {self.session_type} news publish error: {exc}")

        self.completed = True
        self.saving = False
        for child in self.children:
            child.disabled = True
        await self.refresh_message()
        news_note = ""
        if isinstance(news_result, dict):
            news_note = (
                f" Paddock: **{news_result.get('published', 0)} published"
                f" • {news_result.get('queued', 0)} queued"
                f" • {news_result.get('skipped', 0)} skipped**."
            )
        elif news_result is None:
            news_note = " Paddock: **gagal diproses; ledger tetap aman.**"
        await interaction.edit_original_response(
            content=(
                f"✅ {self.session_type.title()} tersimpan sebagai **{record_id}**. "
                f"{len(self.parsed.results)} driver/result masuk ke ledger.{news_note}"
            )
        )

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.danger, row=1)
    async def cancel_manual(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_message("Input dibatalkan.", ephemeral=True)
        for child in self.children:
            child.disabled = True
        await self.refresh_message()


def _qualification_grid_map(guild_id: str, round_no: str, division: str) -> dict[str, str]:
    """Return driver -> Qualification grid for the exact event/division."""
    season = sheets.get_development_config().get("season", 1)
    qual = find_session_by_event(guild_id, season, round_no, "QUALIFICATION", division)
    if not qual:
        raise ValueError(
            f"Qualification Round {round_no} ({division}) belum diimport. "
            "Import Qualification dulu sebelum Race."
        )
    rows = get_session_results(qual["session_id"])
    grids = {}
    for row in rows:
        driver = str(row.get("driver", "")).strip()
        grid = str(row.get("grid", "")).strip()
        if driver and grid:
            grids[driver.casefold()] = grid
    return grids


async def _start_manual_input(
    interaction: discord.Interaction,
    division: app_commands.Choice[str],
    round_no: int,
    session_type: str,
):
    await interaction.response.defer(ephemeral=True)
    try:
        known_drivers, team_map = await asyncio.to_thread(_manual_roster_data, division.value)
        if not known_drivers:
            raise ValueError(f"Roster {division.value} kosong.")
        calendar = await asyncio.to_thread(sheets.get_calendar, str(interaction.guild_id))
        selected_round = str(round_no)
        match = next((item for item in calendar if str(item["round"]) == selected_round), None)
        if not match:
            raise ValueError(f"Round {selected_round} tidak ada di Calendar.")
        cfg = await asyncio.to_thread(sheets.get_guild_config, str(interaction.guild_id))
        current_round = str(cfg.get("current_round", "")).strip() if cfg else ""
        if not current_round:
            raise ValueError("Calendar Current belum dikonfigurasi.")
        if selected_round != current_round:
            raise ValueError(
                f"Input hanya boleh untuk Calendar Current (Round {current_round}), bukan Round {selected_round}."
            )
        grid_map = (
            await asyncio.to_thread(
                _qualification_grid_map,
                str(interaction.guild_id),
                selected_round,
                division.value,
            )
            if session_type == "RACE"
            else {}
        )
        missing_grid = [
            driver for driver in known_drivers
            if driver.casefold() not in grid_map
        ]
        if session_type == "RACE" and missing_grid:
            raise ValueError(
                "Grid Qualification belum tersedia untuk: " + ", ".join(missing_grid[:8])
            )

        view = ManualRaceInputView(
            interaction.user.id,
            str(interaction.guild_id),
            selected_round,
            division.value,
            session_type,
            match["circuit"],
            known_drivers,
            team_map,
        )
        if session_type == "RACE":
            for row in view.parsed.results:
                row["grid"] = grid_map.get(str(row.get("driver", "")).casefold(), "")
        message = await interaction.edit_original_response(
            content=None,
            embed=_manual_preview_embed(view),
            view=view,
        )
        view.message = message
    except Exception as exc:
        print(f"Manual {session_type} setup error: {exc}")
        await interaction.edit_original_response(content=f"❌ Gagal menyiapkan input manual: {exc}")


class RaceResults(commands.GroupCog, name="race"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        super().__init__()

    @app_commands.command(name="reset", description="Reset race result yang sudah tersimpan.")
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(race_id="Race ID dari hasil import, contoh R20260925163000-ABC123")
    async def reset_result(self, interaction: discord.Interaction, race_id: str):
        race_id = race_id.strip()
        if not race_id:
            await interaction.response.send_message("❌ Race ID wajib diisi.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        try:
            summary = await asyncio.to_thread(
                delete_race,
                race_id,
                str(interaction.guild_id),
            )
            deliveries = await asyncio.to_thread(delete_race_news, str(interaction.guild_id), race_id)
            await retract_race_news(interaction.client, deliveries)
        except ValueError as exc:
            await interaction.followup.send(f"❌ {exc}", ephemeral=True)
            return
        except Exception as exc:
            print(f"Race result reset error: {exc}")
            await interaction.followup.send(
                "❌ Gagal reset race result. Cek log bot.",
                ephemeral=True,
            )
            return

        try:
            await asyncio.to_thread(_sync_market_race_scores, str(interaction.guild_id))
        except Exception as exc:
            print(f"Market Value race-score sync error after race reset: {exc}")

        calendar_note = (
            "Calendar Current dikembalikan ke round tersebut."
            if summary["calendar_rolled_back"]
            else "Calendar Current tidak diubah."
        )
        await interaction.followup.send(
            f"🗑️ Race **{summary['race_id']}** berhasil di-reset.\n"
            f"• Round: **{summary['round']}**\n"
            f"• Circuit: **{summary['circuit'] or '-'}**\n"
            f"• Division: **{summary['division'] or '-'}**\n"
            f"• {summary['results_deleted']} result row dihapus\n"
            f"• Metadata race dihapus\n"
            f"• {calendar_note}",
            ephemeral=True,
        )

    async def _import_session(self, interaction, division, round_no, screenshot, session_type):
        await interaction.response.send_message("⏳ Memproses screenshot...", ephemeral=True)
        if not (screenshot.content_type or "").lower().startswith("image/"):
            await interaction.edit_original_response(content="❌ File harus berupa gambar.")
            return
        try:
            image_bytes = await screenshot.read()
            known_drivers, known_teams = await asyncio.to_thread(_load_event_roster, division.value)
            parsed = await asyncio.to_thread(
                parse_race_image,
                image_bytes,
                known_drivers,
                known_teams,
                session_type=session_type,
            )
        except Exception as exc:
            import traceback
            print(
                f"{session_type} parser error: {type(exc).__name__}: {exc} "
                f"(file={screenshot.filename}, division={division.value}, round={round_no})"
            )
            traceback.print_exc()
            await interaction.edit_original_response(
                content="❌ Screenshot tidak bisa diproses. Parser gagal membaca struktur tabel; "
                        "detail error sudah dicatat di log bot."
            )
            return
        guild_id = str(interaction.guild_id)
        import_hash = make_import_hash(image_bytes)
        duplicate = await asyncio.to_thread(find_session_by_hash, import_hash)
        if duplicate:
            await interaction.edit_original_response(content=f"⚠️ Screenshot ini sudah pernah diimport sebagai **{duplicate['session_id']}**.")
            return
        calendar = await asyncio.to_thread(sheets.get_calendar, guild_id)
        selected_round = str(round_no)
        match = next((item for item in calendar if str(item["round"]) == selected_round), None)
        if not match:
            await interaction.edit_original_response(content=f"❌ Round {selected_round} tidak ada di Calendar.")
            return
        parsed.circuit = match["circuit"]
        if session_type == "RACE":
            grid_map = await asyncio.to_thread(
                _qualification_grid_map,
                guild_id,
                selected_round,
                division.value,
            )
            missing_grid = [
                driver for driver in known_drivers
                if driver.casefold() not in grid_map
            ]
            if missing_grid:
                await interaction.edit_original_response(
                    content="❌ Grid Qualification belum tersedia untuk: " + ", ".join(missing_grid[:8])
                )
                return
            for row in parsed.results:
                row["grid"] = grid_map.get(str(row.get("driver", "")).casefold(), "")
        view = RaceImportView(interaction.user.id, guild_id, screenshot.filename, import_hash, parsed, selected_round, known_drivers, division.value, session_type=session_type)
        message = await interaction.edit_original_response(content=None, embed=_preview_embed(parsed, selected_round, division.value, view), view=view)
        view.message = message

    @app_commands.command(name="reset-session", description="Reset qualification atau sprint yang sudah diimport.")
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(session_id="ID session")
    async def reset_session(self, interaction, session_id: str):
        await interaction.response.defer(ephemeral=True)
        try:
            summary = await asyncio.to_thread(delete_session, session_id.strip(), str(interaction.guild_id))
            deliveries = await asyncio.to_thread(delete_session_news, str(interaction.guild_id), session_id.strip())
            await retract_race_news(interaction.client, deliveries)
        except ValueError as exc:
            await interaction.followup.send(f"❌ {exc}", ephemeral=True)
            return
        except Exception as exc:
            print(f"Session reset error: {exc}")
            await interaction.followup.send("❌ Gagal reset session. Cek log bot.", ephemeral=True)
            return

        # Resetting any session changes the championship/performance snapshot.
        if str(summary.get("session_type", "")).upper() in {"QUALIFICATION", "SPRINT", "RACE"}:
            try:
                await asyncio.to_thread(_sync_market_race_scores, str(interaction.guild_id))
            except Exception as exc:
                print(f"Market Value session-score sync error after reset: {exc}")

        await interaction.followup.send(
            f"🗑️ **{summary['session_type'].title()}** `{summary['session_id']}` berhasil di-reset.\n"
            f"• Round: **{summary['round']}**\n"
            f"• {summary['results_deleted']} result row dihapus\n"
            f"• Metadata session dihapus",
            ephemeral=True,
        )

    @app_commands.command(name="qual", description="Input hasil qualification secara manual.")
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(division="Divisi", round_no="Round")
    @app_commands.choices(division=[app_commands.Choice(name="Premio", value="Premio"), app_commands.Choice(name="Zwei", value="Zwei")])
    async def import_qualification(self, interaction: discord.Interaction, division: app_commands.Choice[str], round_no: app_commands.Range[int, 1, 99]):
        await _start_manual_input(interaction, division, round_no, "QUALIFICATION")

    @app_commands.command(name="sprint", description="Input hasil sprint secara manual.")
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(division="Divisi", round_no="Round")
    @app_commands.choices(division=[app_commands.Choice(name="Premio", value="Premio"), app_commands.Choice(name="Zwei", value="Zwei")])
    async def import_sprint(self, interaction: discord.Interaction, division: app_commands.Choice[str], round_no: app_commands.Range[int, 1, 99]):
        await _start_manual_input(interaction, division, round_no, "SPRINT")

    @app_commands.command(name="import", description="Input hasil race secara manual.")
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(division="Divisi race", round_no="Round/putaran race")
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
    ):
        await _start_manual_input(interaction, division, round_no, "RACE")



async def setup(bot: commands.Bot):
    await bot.add_cog(RaceResults(bot))