from __future__ import annotations

from datetime import datetime
from typing import Iterable
import threading

import sheets

HISTORY_SHEET = "DevelopmentHistory"
AUDIT_SHEET = "DevelopmentAuditLog"
ARCHIVE_SHEET = "SeasonArchive"
HALL_SHEET = "HallOfFame"

HISTORY_HEADER = [
    "Season", "Period", "Timestamp", "Scope", "Target", "Category",
    "Item", "Amount", "Before", "After", "User ID", "User",
]
AUDIT_HEADER = [
    "Timestamp", "Action", "Actor ID", "Actor", "Scope", "Target", "Details",
]
ARCHIVE_HEADER = [
    "Season", "Archived At", "Type", "Rank", "Team", "Driver", "Total Upgrade",
]
HALL_HEADER = [
    "Season", "Type", "Rank", "Team", "Driver", "Total Upgrade", "Source", "Recorded At",
]

_DEVELOPMENT_EVENT_LOCK = threading.Lock()


def _sb_season_map():
    rows = sheets.supabase_select("seasons", "?select=id,season_number") or []
    return {str(r.get("season_number")): r.get("id") for r in rows}


def _sb_season_numbers():
    rows = sheets.supabase_select("seasons", "?select=id,season_number") or []
    return {str(r.get("id")): str(r.get("season_number")) for r in rows}


def _sb_season_numbers():
    rows = sheets.supabase_select("seasons", "?select=id,season_number") or []
    return {str(r.get("id")): str(r.get("season_number")) for r in rows}


def _sb_read_table(table: str, season_number=None):
    if not sheets.supabase_read_enabled():
        return None
    season_map = _sb_season_map()
    sid = season_map.get(str(season_number)) if season_number is not None else None
    q = "?select=*"
    if sid:
        q += f"&season_id=eq.{sid}"
    q += "&order=id.asc"
    return sheets.supabase_select(table, q)


def _sb_replace_season(table: str, season_number: int, rows: list[dict]):
    season_map = _sb_season_map()
    sid = season_map.get(str(season_number))
    if not sid:
        return
    sheets.supabase_delete(table, f"?season_id=eq.{sid}")
    if rows:
        sheets.supabase_upsert(table, rows, "id")


def _sync_history_sheet():
    ws = _sheet(HISTORY_SHEET, HISTORY_HEADER)
    seasons = _sb_season_map()
    rows = []
    for r in ws.get_all_values()[1:]:
        if len(r) < 12 or str(r[0]).strip() not in seasons:
            continue
        rows.append({"season_id": seasons[str(r[0]).strip()], "period": int(r[1]) if str(r[1]).strip().isdigit() else 0,
            "event_timestamp": r[2] or None, "scope": r[3], "target": r[4], "category": r[5], "item": r[6],
            "amount": float(r[7]) if str(r[7]).strip() else 0, "before_value": float(r[8]) if str(r[8]).strip() else 0,
            "after_value": float(r[9]) if str(r[9]).strip() else 0, "user_id": r[10], "user_name": r[11]})
    for sid in set(x["season_id"] for x in rows):
        sheets.supabase_delete("development_history", f"?season_id=eq.{sid}")
    if rows: sheets.supabase_upsert("development_history", rows, "id")


def _sync_audit_sheet():
    ws = _sheet(AUDIT_SHEET, AUDIT_HEADER)
    rows = []
    for r in ws.get_all_values()[1:]:
        if len(r) >= 7:
            rows.append({"event_timestamp": r[0] or None, "action": r[1], "actor_id": r[2], "actor_name": r[3],
                         "scope": r[4], "target": r[5], "details": {"raw": r[6]}})
    sheets.supabase_delete("development_audit_log", "?id=not.is.null")
    if rows: sheets.supabase_upsert("development_audit_log", rows, "id")


def _sync_archive_sheet():
    ws = _sheet(ARCHIVE_SHEET, ARCHIVE_HEADER)
    seasons = _sb_season_map()
    rows = []
    for r in ws.get_all_values()[1:]:
        if len(r) >= 7 and str(r[0]).strip() in seasons:
            rows.append({"season_id": seasons[str(r[0]).strip()], "archived_at": r[1] or None, "record_type": r[2],
                         "rank": int(r[3]) if str(r[3]).strip().isdigit() else None, "team_name": r[4], "driver_name": r[5],
                         "total_upgrade": float(r[6]) if str(r[6]).strip() else 0})
    sheets.supabase_delete("season_archive", "?id=not.is.null")
    if rows: sheets.supabase_upsert("season_archive", rows, "id")


def _sync_hall_sheet():
    ws = _sheet(HALL_SHEET, HALL_HEADER)
    seasons = _sb_season_map()
    rows = []
    for r in ws.get_all_values()[1:]:
        if len(r) >= 8 and str(r[0]).strip() in seasons:
            rows.append({"season_id": seasons[str(r[0]).strip()], "record_type": r[1], "rank": int(r[2]) if str(r[2]).strip().isdigit() else None,
                         "team_name": r[3], "driver_name": r[4], "total_upgrade": float(r[5]) if str(r[5]).strip() else 0,
                         "source": r[6], "recorded_at": r[7] or None})
    sheets.supabase_delete("hall_of_fame", "?id=not.is.null")
    if rows: sheets.supabase_upsert("hall_of_fame", rows, "id")



def _sheet(name: str, header: list[str]):
    sh = sheets.get_development_spreadsheet()
    try:
        ws = sh.worksheet(name)
    except Exception:
        ws = sh.add_worksheet(title=name, rows=2000, cols=max(12, len(header)))
        ws.append_row(header)
        return ws
    existing = ws.row_values(1)
    if len(existing) < len(header):
        ws.update("A1", [header])
    return ws


def record_development_event(
    *,
    user_id: str,
    user_name: str,
    scope: str,
    target: str,
    category: str | None,
    selections: Iterable[tuple[str, int]],
    result: dict,
):
    cfg = sheets.get_development_config()
    timestamp = datetime.now(sheets.WIB).strftime("%Y-%m-%d %H:%M:%S")
    history = _sheet(HISTORY_SHEET, HISTORY_HEADER)
    audit = _sheet(AUDIT_SHEET, AUDIT_HEADER)

    if scope == "driver":
        lookup = {item["name"].strip().casefold(): item["final"] for item in result.get("skills", [])}
    elif category == "PREMIO":
        lookup = {item["name"].strip().casefold(): item["final"] for item in result.get("parts", [])}
    else:
        lookup = {item["name"].strip().casefold(): item["final"] for item in result.get("zwei_parts", [])}

    history_rows = []
    detail = []
    for name, amount in selections:
        after = lookup.get(name.strip().casefold())
        if after is None:
            continue
        after_num = float(after)
        before_num = after_num - int(amount)
        history_rows.append([
            str(cfg["season"]), str(cfg["period"]), timestamp, scope, target,
            category or "", name, str(int(amount)), str(before_num), str(after_num),
            str(user_id), user_name,
        ])
        detail.append(f"{name} +{int(amount)}")

    with _DEVELOPMENT_EVENT_LOCK:
        history_rows_existing = history.get_all_values()
        audit_rows_existing = audit.get_all_values()
        data = []

        if history_rows:
            history_start = len(history_rows_existing) + 1
            history_end = history_start + len(history_rows) - 1
            data.append({
                "range": f"'{HISTORY_SHEET}'!A{history_start}:L{history_end}",
                "values": history_rows,
            })

        audit_row = len(audit_rows_existing) + 1
        data.append({
            "range": f"'{AUDIT_SHEET}'!A{audit_row}:G{audit_row}",
            "values": [[
                timestamp, "DEVELOPMENT_UPGRADE", str(user_id), user_name,
                scope, target, "; ".join(detail),
            ]],
        })
        sheets.get_development_spreadsheet().values_batch_update({
            "valueInputOption": "USER_ENTERED",
            "data": data,
        })



def get_history_count() -> int:
    sb = _sb_read_table("development_history")
    if isinstance(sb, list):
        return len(sb)
    ws = _sheet(HISTORY_SHEET, HISTORY_HEADER)
    return max(0, len(ws.get_all_values()) - 1)


def get_development_history(target: str, limit: int = 12) -> list[dict]:
    sb = _sb_read_table("development_history")
    if isinstance(sb, list):
        season_numbers = _sb_season_numbers()
        key = target.strip().casefold()
        rows = [{"season": season_numbers.get(str(r.get("season_id")), ""), "period": str(r.get("period") or ""), "timestamp": str(r.get("event_timestamp") or ""), "scope": str(r.get("scope") or ""), "target": str(r.get("target") or ""), "category": str(r.get("category") or ""), "item": str(r.get("item") or ""), "amount": str(r.get("amount") or ""), "before": str(r.get("before_value") or ""), "after": str(r.get("after_value") or "")} for r in sb if str(r.get("target") or "").strip().casefold()==key]
        return rows[-limit:][::-1]
    ws = _sheet(HISTORY_SHEET, HISTORY_HEADER)
    records = ws.get_all_values()
    rows = []
    key = target.strip().casefold()
    for row in records[1:]:
        if len(row) < 12 or row[4].strip().casefold() != key:
            continue
        rows.append({
            "season": row[0], "period": row[1], "timestamp": row[2],
            "scope": row[3], "target": row[4], "category": row[5],
            "item": row[6], "amount": row[7], "before": row[8], "after": row[9],
        })
    return rows[-limit:][::-1]


def get_audit_log(limit: int = 16) -> list[dict]:
    sb = _sb_read_table("development_audit_log")
    if isinstance(sb, list):
        return [{"timestamp": str(r.get("event_timestamp") or ""), "action": str(r.get("action") or ""), "actor": str(r.get("actor_name") or ""), "scope": str(r.get("scope") or ""), "target": str(r.get("target") or ""), "details": str((r.get("details") or {}).get("raw") if isinstance(r.get("details"), dict) else r.get("details") or "")} for r in sb[-limit:][::-1]]
    ws = _sheet(AUDIT_SHEET, AUDIT_HEADER)
    records = ws.get_all_values()
    rows = []
    for row in records[1:]:
        if len(row) < 7:
            continue
        rows.append({
            "timestamp": row[0], "action": row[1], "actor": row[3],
            "scope": row[4], "target": row[5], "details": row[6],
        })
    return rows[-limit:][::-1]


def get_hall_of_fame(limit: int = 50) -> list[dict]:
    """Return Hall of Fame records for the premium Hall display."""
    sb = _sb_read_table("hall_of_fame")
    if isinstance(sb, list):
        season_numbers = _sb_season_numbers()
        return [{
            "season": season_numbers.get(str(r.get("season_id")), ""),
            "type": str(r.get("record_type") or ""),
            "rank": int(r.get("rank")) if r.get("rank") is not None else "",
            "team": str(r.get("team_name") or ""),
            "driver": str(r.get("driver_name") or ""),
            "total": float(r.get("total_upgrade") or 0),
            "source": str(r.get("source") or ""),
            "recorded_at": str(r.get("recorded_at") or ""),
        } for r in sb[-limit:][::-1]]
    ws = _sheet(HALL_SHEET, HALL_HEADER)
    records = ws.get_all_values()
    rows = []
    for row in records[1:]:
        if len(row) < 8:
            continue
        rows.append({
            "season": row[0],
            "type": row[1],
            "rank": row[2],
            "team": row[3],
            "driver": row[4],
            "total": row[5],
            "source": row[6],
            "recorded_at": row[7],
        })
    return rows[-limit:][::-1]


def _append_hall_rows(entries: list[dict], source: str):
    if not entries:
        return
    ws = _sheet(HALL_SHEET, HALL_HEADER)
    timestamp = datetime.now(sheets.WIB).strftime("%Y-%m-%d %H:%M:%S")
    existing = ws.get_all_values()
    existing_keys = {
        (str(r[0]).strip(), str(r[1]).strip().upper(), str(r[2]).strip(),
         str(r[3]).strip().casefold(), str(r[4]).strip().casefold())
        for r in existing[1:] if len(r) >= 5
    }
    rows = []
    for e in entries:
        key = (
            str(e["season"]), str(e["type"]).upper(), str(e["rank"]),
            str(e.get("team", "")).strip().casefold(),
            str(e.get("driver", "")).strip().casefold(),
        )
        if key in existing_keys:
            continue
        rows.append([
            str(e["season"]), str(e["type"]).upper(), str(e["rank"]),
            e.get("team", ""), e.get("driver", ""), str(e["total"]),
            source, timestamp,
        ])
        existing_keys.add(key)
    if rows:
        ws.append_rows(rows)
    try:
        _sync_hall_sheet()
    except Exception as exc:
        print(f"Supabase Hall of Fame shadow sync error: {exc}")


def add_hall_of_fame_entry(
    *,
    season: int,
    entry_type: str,
    rank: int,
    team: str,
    driver: str,
    total: float,
    actor: str,
):
    entry_type = entry_type.strip().upper()
    if entry_type not in {"TEAM", "DRIVER"}:
        raise ValueError("Type Hall of Fame harus TEAM atau DRIVER.")
    if season < 1:
        raise ValueError("Season harus >= 1.")
    if rank < 1:
        raise ValueError("Rank harus >= 1.")
    if total < 0:
        raise ValueError("Total Upgrade tidak boleh negatif.")
    if entry_type == "TEAM" and not team.strip():
        raise ValueError("Nama Team wajib diisi untuk entry TEAM.")
    if entry_type == "DRIVER" and (not driver.strip() or not team.strip()):
        raise ValueError("Team dan Driver wajib diisi untuk entry DRIVER.")

    _append_hall_rows([{
        "season": season, "type": entry_type, "rank": rank,
        "team": team.strip(), "driver": driver.strip(), "total": total,
    }], "MANUAL")
    audit = _sheet(AUDIT_SHEET, AUDIT_HEADER)
    audit.append_row([
        datetime.now(sheets.WIB).strftime("%Y-%m-%d %H:%M:%S"),
        "HALL_OF_FAME_INPUT", str(actor), actor, entry_type,
        team.strip() or driver.strip(),
        f"Season {season} • Rank {rank} • {total:g}",
    ])
    try:
        _sync_audit_sheet()
        _sync_hall_sheet()
    except Exception as exc:
        print(f"Supabase Hall of Fame shadow sync error: {exc}")


def archive_current_season() -> dict:
    cfg = sheets.get_development_config()
    archive = _sheet(ARCHIVE_SHEET, ARCHIVE_HEADER)
    hall = _sheet(HALL_SHEET, HALL_HEADER)
    existing_archive = archive.get_all_values()
    season_key = str(cfg["season"])
    if any(len(row) >= 3 and row[0].strip() == season_key for row in existing_archive[1:]):
        return {"season": cfg["season"], "teams": 0, "drivers": 0, "already_archived": True}

    data = sheets.get_leaderboard_data()
    timestamp = datetime.now(sheets.WIB).strftime("%Y-%m-%d %H:%M:%S")
    archive_rows = []
    hall_entries = []

    for rank, item in enumerate(data.get("teams", []), start=1):
        archive_rows.append([
            season_key, timestamp, "TEAM", str(rank),
            item["team"], "", str(item["total_upgrade"]),
        ])
        if rank == 1:
            hall_entries.append({
                "season": cfg["season"], "type": "TEAM", "rank": 1,
                "team": item["team"], "driver": "", "total": item["total_upgrade"],
            })

    for rank, item in enumerate(data.get("drivers", []), start=1):
        archive_rows.append([
            season_key, timestamp, "DRIVER", str(rank),
            item["team"], item["driver"], str(item["total_upgrade"]),
        ])
        if rank == 1:
            hall_entries.append({
                "season": cfg["season"], "type": "DRIVER", "rank": 1,
                "team": item["team"], "driver": item["driver"], "total": item["total_upgrade"],
            })

    existing_hall = hall.get_all_values()
    existing_keys = {
        (str(row[0]).strip(), str(row[1]).strip().upper(), str(row[2]).strip(),
         str(row[3]).strip().casefold(), str(row[4]).strip().casefold())
        for row in existing_hall[1:] if len(row) >= 5
    }
    hall_rows = []
    for entry in hall_entries:
        key = (
            str(entry["season"]), str(entry["type"]).upper(), str(entry["rank"]),
            str(entry.get("team", "")).strip().casefold(),
            str(entry.get("driver", "")).strip().casefold(),
        )
        if key in existing_keys:
            continue
        hall_rows.append([
            str(entry["season"]), str(entry["type"]).upper(), str(entry["rank"]),
            entry.get("team", ""), entry.get("driver", ""), str(entry["total"]),
            "AUTO_ARCHIVE", timestamp,
        ])

    values = []
    if archive_rows:
        start = len(existing_archive) + 1
        values.append({
            "range": f"'{ARCHIVE_SHEET}'!A{start}:G{start + len(archive_rows) - 1}",
            "values": archive_rows,
        })
    if hall_rows:
        start = len(existing_hall) + 1
        values.append({
            "range": f"'{HALL_SHEET}'!A{start}:H{start + len(hall_rows) - 1}",
            "values": hall_rows,
        })
    if values:
        sheets.get_development_spreadsheet().values_batch_update({
            "valueInputOption": "USER_ENTERED",
            "data": values,
        })
    try:
        _sync_archive_sheet()
        _sync_hall_sheet()
    except Exception as exc:
        print(f"Supabase archive shadow sync error: {exc}")
    return {
        "season": cfg["season"],
        "teams": len(data.get("teams", [])),
        "drivers": len(data.get("drivers", [])),
        "already_archived": False,
    }


def rollback_current_season_archive(season: int) -> None:
    season_key = str(season)
    archive = _sheet(ARCHIVE_SHEET, ARCHIVE_HEADER)
    hall = _sheet(HALL_SHEET, HALL_HEADER)
    archive_rows = archive.get_all_values()
    hall_rows = hall.get_all_values()
    delete_archive = [idx for idx, row in enumerate(archive_rows[1:], start=2) if row and str(row[0]).strip() == season_key]
    delete_hall = [
        idx for idx, row in enumerate(hall_rows[1:], start=2)
        if len(row) >= 7 and str(row[0]).strip() == season_key and str(row[6]).strip().upper() == "AUTO_ARCHIVE"
    ]
    for idx in reversed(delete_archive):
        archive.delete_rows(idx)
    for idx in reversed(delete_hall):
        hall.delete_rows(idx)
    try:
        _sync_archive_sheet()
        _sync_hall_sheet()
    except Exception as exc:
        print(f"Supabase archive rollback shadow sync error: {exc}")
