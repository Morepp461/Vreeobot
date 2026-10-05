from __future__ import annotations

import hashlib
import uuid
import threading
import time
from datetime import datetime
from typing import Any
from urllib.parse import quote

import gspread

import sheets
from championship_data import get_scoring
from config import SPREADSHEET_ID

RACE_META_SHEET = "RaceMeta"
RACE_RESULTS_SHEET = "RaceResults"

RACE_META_HEADER = [
    "Race ID",
    "Guild ID",
    "Round",
    "Circuit",
    "Fastest Lap Driver",
    "Fastest Lap Time",
    "Pole Driver",
    "Pole Time",
    "Driver of the Day",
    "Source Filename",
    "Import Hash",
    "Imported At",
    "Division",
    "Season",
]

RACE_RESULTS_HEADER = [
    "Race ID",
    "Guild ID",
    "Round",
    "Circuit",
    "Pos",
    "Driver Number",
    "Driver",
    "Team",
    "Grid",
    "Time",
    "Gap",
    "Status",
    "Tyres",
    "Division",
    "Season",
]

_RACE_WRITE_LOCK = threading.Lock()

# Duplicate/event checks often run back-to-back during an import. Share one
# short-lived metadata snapshot so those checks do not issue two identical
# Google Sheets reads.
_RACE_META_SNAPSHOT: list[list[Any]] | None = None
_RACE_META_SNAPSHOT_TS = 0.0
_RACE_RAW_CACHE_TTL = 15.0


def _race_meta_records() -> list[list[Any]]:
    global _RACE_META_SNAPSHOT, _RACE_META_SNAPSHOT_TS
    now = time.monotonic()
    if (
        _RACE_META_SNAPSHOT is not None
        and now - _RACE_META_SNAPSHOT_TS < _RACE_RAW_CACHE_TTL
    ):
        return _RACE_META_SNAPSHOT

    records = sheets.get_all_values_with_retry(
        _sheet(RACE_META_SHEET, RACE_META_HEADER)
    )
    _RACE_META_SNAPSHOT = records
    _RACE_META_SNAPSHOT_TS = now
    return records


def _invalidate_race_meta_cache() -> None:
    global _RACE_META_SNAPSHOT, _RACE_META_SNAPSHOT_TS
    _RACE_META_SNAPSHOT = None
    _RACE_META_SNAPSHOT_TS = 0.0


def _sheet(name: str, header: list[str]):
    sh = sheets.get_client().open_by_key(SPREADSHEET_ID)
    try:
        ws = sh.worksheet(name)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=name, rows=1000, cols=len(header) + 2)
        ws.append_row(header)
        return ws
    if ws.col_count < len(header):
        ws.resize(cols=len(header))
    if len(ws.row_values(1)) < len(header):
        ws.update("A1", [header])
    return ws


def make_import_hash(image_bytes: bytes) -> str:
    return hashlib.sha256(image_bytes).hexdigest()


def find_race_by_hash(import_hash: str) -> dict[str, str] | None:
    if sheets.supabase_read_enabled():
        rows = sheets.supabase_select("races", f"?import_hash=eq.{quote(str(import_hash), safe='')}&select=race_id,guild_id,round,circuit,division,season_id&limit=1")
        if isinstance(rows, list) and rows:
            r = rows[0]
            seasons = sheets.supabase_select("seasons", "?select=id,season_number") or []
            season_map = {str(x.get("id")): x.get("season_number") for x in seasons}
            return {"race_id": str(r.get("race_id") or ""), "guild_id": str(r.get("guild_id") or ""), "round": str(r.get("round") or ""), "circuit": str(r.get("circuit") or ""), "division": str(r.get("division") or ""), "season": str(season_map.get(str(r.get("season_id"))) or "")}
    ws = _sheet(RACE_META_SHEET, RACE_META_HEADER)
    for row in _race_meta_records()[1:]:
        if len(row) > 10 and row[10] == import_hash:
            return {
                "race_id": row[0],
                "guild_id": row[1],
                "round": row[2],
                "circuit": row[3],
                "division": row[12] if len(row) > 12 else "",
                "season": row[13] if len(row) > 13 else "",
            }
    return None


def find_race_by_event(guild_id: str, season: int | str, round_no: str, division: str) -> dict[str, str] | None:
    season_key = str(int(float(season)))
    division_key = str(division).strip().casefold()
    if sheets.supabase_read_enabled():
        seasons = sheets.supabase_select("seasons", "?select=id,season_number") or []
        sid = next((str(x.get("id")) for x in seasons if str(x.get("season_number")) == season_key), "")
        if sid:
            rows = sheets.supabase_select("races", f"?guild_id=eq.{quote(str(guild_id), safe='')}&season_id=eq.{quote(sid, safe='')}&round=eq.{quote(str(round_no), safe='')}&division=ilike.{quote(division_key, safe='')}&select=race_id,round,circuit,division,season_id&limit=1")
            if isinstance(rows, list) and rows:
                r = rows[0]
                return {"race_id": str(r.get("race_id") or ""), "round": str(r.get("round") or ""), "circuit": str(r.get("circuit") or ""), "division": str(r.get("division") or ""), "season": season_key}
    ws = _sheet(RACE_META_SHEET, RACE_META_HEADER)
    for row in _race_meta_records()[1:]:
        if len(row) < 14:
            continue
        if (
            str(row[1]).strip() == str(guild_id).strip()
            and str(row[2]).strip() == str(round_no).strip()
            and str(row[12]).strip().casefold() == division_key
            and str(row[13]).strip() == season_key
        ):
            return {"race_id": row[0], "round": row[2], "circuit": row[3], "division": row[12], "season": row[13]}
    return None


def save_race(
    guild_id: str,
    round_no: str,
    circuit: str,
    division: str,
    fastest_lap_driver: str,
    fastest_lap_time: str,
    pole_driver: str,
    pole_time: str,
    driver_of_the_day: str,
    source_filename: str,
    import_hash: str,
    results: list[dict[str, Any]],
) -> str:
    season = int(float(sheets.get_development_config().get("season", 1)))
    get_scoring(season)

    cfg = sheets.get_guild_config(guild_id)
    current_round = str(cfg.get("current_round", "")).strip() if cfg else ""
    if not current_round:
        raise ValueError("Calendar Current belum dikonfigurasi.")
    if str(round_no).strip() != current_round:
        raise ValueError(
            f"Race hanya boleh disimpan untuk Calendar Current (Round {current_round}), bukan Round {round_no}."
        )

    with _RACE_WRITE_LOCK:
        existing = find_race_by_hash(import_hash)
        if existing:
            raise ValueError(f"Race ini sudah pernah diimport sebagai {existing['race_id']}.")
        existing_event = find_race_by_event(guild_id, season, round_no, division)
        if existing_event:
            raise ValueError(
                f"Race {division} Round {round_no} Season {season} sudah tersimpan sebagai {existing_event['race_id']}."
            )

        # Qualification is mandatory for an event; Sprint remains optional.
        from race_sessions_data import find_session_by_event
        qualification = find_session_by_event(guild_id, season, round_no, "QUALIFICATION", division)
        if not qualification:
            raise ValueError(
                f"Qualification {division} Round {round_no} Season {season} belum tersimpan. "
                "Input Qualification terlebih dahulu sebelum Race."
            )

        race_id = f"R{datetime.now(sheets.WIB).strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6].upper()}"
        now = datetime.now(sheets.WIB).strftime("%Y-%m-%d %H:%M:%S")
        meta_ws = _sheet(RACE_META_SHEET, RACE_META_HEADER)
        result_ws = _sheet(RACE_RESULTS_SHEET, RACE_RESULTS_HEADER)

        # Reuse the metadata snapshot populated by the duplicate checks.
        meta_records = _race_meta_records()
        result_records = sheets.get_all_values_with_retry(result_ws)
        meta_row = len(meta_records) + 1
        result_row = len(result_records) + 1

        if meta_row > meta_ws.row_count:
            meta_ws.resize(rows=meta_row + 100)
        if results:
            result_end_row = result_row + len(results) - 1
            if result_end_row > result_ws.row_count:
                result_ws.resize(rows=result_end_row + 100)

        rows = [[
            race_id, guild_id, round_no, circuit, result.get("pos", ""), result.get("driver_number", ""),
            result.get("driver", ""), result.get("team", ""), result.get("grid", ""), result.get("time", ""),
            result.get("gap", ""), result.get("status", ""), result.get("tyres", ""), division, str(season),
        ] for result in results]

        data = [{
            "range": f"'{RACE_META_SHEET}'!A{meta_row}:N{meta_row}",
            "values": [[
                race_id, guild_id, round_no, circuit, fastest_lap_driver, fastest_lap_time,
                pole_driver, pole_time, driver_of_the_day, source_filename, import_hash, now, division, str(season),
            ]],
        }]
        if rows:
            data.append({
                "range": f"'{RACE_RESULTS_SHEET}'!A{result_row}:O{result_row + len(rows) - 1}",
                "values": rows,
            })
        sheets.get_client().open_by_key(SPREADSHEET_ID).values_batch_update({
            "valueInputOption": "USER_ENTERED",
            "data": data,
        })

        # Shadow-write the already validated event into Supabase. Sheets remains authoritative.
        season_rows = sheets.supabase_select(
            "seasons",
            f"?season_number=eq.{season}&select=id&limit=1",
        )
        season_id = season_rows[0].get("id") if isinstance(season_rows, list) and season_rows else None
        supabase_race = {
            "race_id": race_id,
            "guild_id": guild_id,
            "season_id": season_id,
            "round": int(float(round_no)),
            "circuit": circuit,
            "division": division,
            "fastest_lap_driver_id": sheets.supabase_stable_uuid("driver", fastest_lap_driver) if fastest_lap_driver else None,
            "fastest_lap_time": fastest_lap_time,
            "pole_driver_id": sheets.supabase_stable_uuid("driver", pole_driver) if pole_driver else None,
            "pole_time": pole_time,
            "driver_of_the_day_id": sheets.supabase_stable_uuid("driver", driver_of_the_day) if driver_of_the_day else None,
            "source_filename": source_filename,
            "import_hash": import_hash,
            "imported_at": now,
        }
        sheets.supabase_upsert("races", [supabase_race], "race_id")
        supabase_results = []
        for result in results:
            driver_name = str(result.get("driver", "")).strip()
            team_name = str(result.get("team", "")).strip()
            supabase_results.append({
                "race_id": race_id,
                "guild_id": guild_id,
                "round": int(float(round_no)),
                "circuit": circuit,
                "pos": int(result["pos"]) if str(result.get("pos", "")).strip().isdigit() else None,
                "driver_number": str(result.get("driver_number", "")),
                "driver_id": sheets.supabase_stable_uuid("driver", driver_name) if driver_name else None,
                "driver_name": driver_name,
                "team_id": sheets.supabase_stable_uuid("team", team_name) if team_name else None,
                "team_name": team_name,
                "grid": int(result["grid"]) if str(result.get("grid", "")).strip().isdigit() else None,
                "time": str(result.get("time", "")),
                "gap": str(result.get("gap", "")),
                "status": str(result.get("status", "")),
                "tyres": str(result.get("tyres", "")),
                "division": division,
                "driver_key": driver_name.casefold(),
            })
        sheets.supabase_replace("race_results", "race_id", race_id, supabase_results)

        existing_divisions = {
            str(row[12]).strip().casefold()
            for row in meta_records[1:]
            if len(row) >= 13
            and str(row[1]).strip() == str(guild_id).strip()
            and str(row[2]).strip() == str(round_no).strip()
            and str(row[13]).strip() == str(season)
        }
        existing_divisions.add(str(division).strip().casefold())
        if {"premio", "zwei"}.issubset(existing_divisions):
            sheets.advance_calendar_current(guild_id, round_no)

    _invalidate_race_meta_cache()
    try:
        from race_analytics_data import invalidate_analytics_cache
        invalidate_analytics_cache(guild_id)
    except Exception:
        pass
    return race_id



def delete_race(race_id: str, guild_id: str) -> dict[str, Any]:
    """Delete one imported race and its result rows. Returns deletion summary."""
    race = get_race(race_id)
    if not race:
        raise ValueError(f"Race ID {race_id} tidak ditemukan.")
    if str(race.get("guild_id", "")) != str(guild_id):
        raise ValueError("Race tersebut bukan milik server ini.")

    meta_ws = _sheet(RACE_META_SHEET, RACE_META_HEADER)
    result_ws = _sheet(RACE_RESULTS_SHEET, RACE_RESULTS_HEADER)

    result_records = result_ws.get_all_values()
    result_deleted = 0
    for idx in range(len(result_records), 1, -1):
        row = result_records[idx - 1]
        if row and row[0] == race_id:
            result_ws.delete_rows(idx)
            result_deleted += 1

    meta_records = meta_ws.get_all_values()
    meta_deleted = 0
    for idx in range(len(meta_records), 1, -1):
        row = meta_records[idx - 1]
        if row and row[0] == race_id:
            meta_ws.delete_rows(idx)
            meta_deleted += 1

    # If this race had advanced Calendar Current, roll it back only when
    # there is no later imported race in this guild.
    calendar = sheets.get_calendar(guild_id)
    current_cfg = sheets.get_guild_config(guild_id)
    current_round = str(current_cfg.get("current_round", "")) if current_cfg else ""
    completed_round = str(race.get("round", ""))
    ordered_rounds = [str(item["round"]) for item in calendar]
    try:
        completed_idx = ordered_rounds.index(completed_round)
    except ValueError:
        completed_idx = -1

    later_import_exists = False
    same_round_import_exists = False
    for row in meta_ws.get_all_values()[1:]:
        if len(row) > 2 and row[1] == str(guild_id):
            row_round = str(row[2])
            if row_round == completed_round:
                same_round_import_exists = True
                continue
            try:
                if completed_idx >= 0 and ordered_rounds.index(row_round) > completed_idx:
                    later_import_exists = True
                    break
            except ValueError:
                continue

    calendar_rolled_back = False
    if (
        completed_idx >= 0
        and completed_idx + 1 < len(ordered_rounds)
        and current_round == ordered_rounds[completed_idx + 1]
        and not later_import_exists
        and not same_round_import_exists
    ):
        sheets.upsert_guild_config(guild_id, current_round=completed_round)
        calendar_rolled_back = True

    try:
        from race_analytics_data import invalidate_analytics_cache
        invalidate_analytics_cache(guild_id)
    except Exception:
        pass

    _invalidate_race_meta_cache()
    # Keep the Supabase shadow aligned with an explicit Sheets deletion.
    sheets.supabase_delete("race_results", f"?race_id=eq.{race_id}")
    sheets.supabase_delete("races", f"?race_id=eq.{race_id}")

    return {
        "race_id": race_id,
        "round": completed_round,
        "circuit": race.get("circuit", ""),
        "division": race.get("division", ""),
        "results_deleted": result_deleted,
        "meta_deleted": meta_deleted,
        "calendar_rolled_back": calendar_rolled_back,
    }

def get_race(race_id: str) -> dict[str, Any] | None:
    if sheets.supabase_read_enabled():
        rows = sheets.supabase_select("races", f"?race_id=eq.{quote(str(race_id), safe='')}&select=race_id,guild_id,round,circuit,fastest_lap_driver_id,fastest_lap_time,pole_driver_id,pole_time,driver_of_the_day_id,source_filename,import_hash,imported_at,division,season_id&limit=1")
        if isinstance(rows, list) and rows:
            r = rows[0]
            seasons = sheets.supabase_select("seasons", "?select=id,season_number") or []
            season_map = {str(x.get("id")): x.get("season_number") for x in seasons}
            drivers = sheets.supabase_select("drivers", "?select=id,current_name") or []
            driver_map = {str(x.get("id")): x.get("current_name") for x in drivers}
            return {"race_id": str(r.get("race_id") or ""), "guild_id": str(r.get("guild_id") or ""), "round": str(r.get("round") or ""), "circuit": str(r.get("circuit") or ""), "fastest_lap_driver": driver_map.get(str(r.get("fastest_lap_driver_id")), ""), "fastest_lap_time": str(r.get("fastest_lap_time") or ""), "pole_driver": driver_map.get(str(r.get("pole_driver_id")), ""), "pole_time": str(r.get("pole_time") or ""), "driver_of_the_day": driver_map.get(str(r.get("driver_of_the_day_id")), ""), "source_filename": str(r.get("source_filename") or ""), "import_hash": str(r.get("import_hash") or ""), "imported_at": str(r.get("imported_at") or ""), "division": str(r.get("division") or ""), "season": str(season_map.get(str(r.get("season_id"))) or "")}
    ws = _sheet(RACE_META_SHEET, RACE_META_HEADER)
    for row in _race_meta_records()[1:]
        if row and row[0] == race_id:
            return {
                "race_id": row[0],
                "guild_id": row[1],
                "round": row[2],
                "circuit": row[3],
                "fastest_lap_driver": row[4],
                "fastest_lap_time": row[5],
                "pole_driver": row[6],
                "pole_time": row[7],
                "driver_of_the_day": row[8],
                "source_filename": row[9],
                "import_hash": row[10],
                "imported_at": row[11] if len(row) > 11 else "",
                "division": row[12] if len(row) > 12 else "",
                "season": row[13] if len(row) > 13 else "",
            }
    return None


def get_race_results(race_id: str) -> list[dict[str, str]]:
    if sheets.supabase_read_enabled():
        rows = sheets.supabase_select("race_results", f"?race_id=eq.{quote(str(race_id), safe='')}&select=race_id,guild_id,round,circuit,pos,driver_number,driver_name,team_name,grid,time,gap,status,tyres,division,season_id&order=pos.asc")
        if isinstance(rows, list):
            seasons = sheets.supabase_select("seasons", "?select=id,season_number") or []
            season_map = {str(x.get("id")): x.get("season_number") for x in seasons}
            season = str(season_map.get(str(rows[0].get("season_id"))) or "") if rows else ""
            return [{"race_id": str(r.get("race_id") or ""), "guild_id": str(r.get("guild_id") or ""), "round": str(r.get("round") or ""), "circuit": str(r.get("circuit") or ""), "pos": str(r.get("pos") or ""), "driver_number": str(r.get("driver_number") or ""), "driver": str(r.get("driver_name") or ""), "team": str(r.get("team_name") or ""), "grid": str(r.get("grid") or ""), "time": str(r.get("time") or ""), "gap": str(r.get("gap") or ""), "status": str(r.get("status") or ""), "tyres": str(r.get("tyres") or ""), "division": str(r.get("division") or ""), "season": season} for r in rows]
    ws = _sheet(RACE_RESULTS_SHEET, RACE_RESULTS_HEADER)
    result = []
    for row in ws.get_all_values()[1:]:
        if not row or row[0] != race_id:
            continue
        result.append({
            "race_id": row[0],
            "guild_id": row[1],
            "round": row[2],
            "circuit": row[3],
            "pos": row[4],
            "driver_number": row[5],
            "driver": row[6],
            "team": row[7],
            "grid": row[8],
            "time": row[9],
            "gap": row[10],
            "status": row[11],
            "division": row[13] if len(row) > 13 else (row[12] if len(row) > 12 else ""),
            "season": row[14] if len(row) > 14 else "",
        })
    return result
