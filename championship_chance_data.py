from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import gspread
import sheets
from config import SPREADSHEET_ID

CHANCE_SHEET = "ChampionshipChance"
CHANCE_HEADER = ["Guild ID", "Season", "Remaining Rounds", "Remaining Sprints", "Updated At", "Updated By"]


def _sheet(create: bool = True):
    sh = sheets.get_client().open_by_key(SPREADSHEET_ID)
    try:
        ws = sh.worksheet(CHANCE_SHEET)
    except gspread.WorksheetNotFound:
        if not create:
            return None
        ws = sh.add_worksheet(title=CHANCE_SHEET, rows=1000, cols=len(CHANCE_HEADER) + 2)
        ws.append_row(CHANCE_HEADER)
        return ws
    if ws.col_count < len(CHANCE_HEADER):
        ws.resize(cols=len(CHANCE_HEADER))
    if len(ws.row_values(1)) < len(CHANCE_HEADER):
        ws.update("A1", [CHANCE_HEADER])
    return ws


def get_config(guild_id: str, season: int) -> dict[str, Any] | None:
    ws = _sheet(create=False)
    if ws is None:
        return None
    for row in ws.get_all_values()[1:]:
        if len(row) >= 4 and row[0].strip() == str(guild_id) and row[1].strip() == str(int(season)):
            return {
                "guild_id": str(guild_id),
                "season": int(season),
                "remaining_rounds": int(row[2]),
                "remaining_sprints": int(row[3]),
                "updated_at": row[4] if len(row) > 4 else "",
                "updated_by": row[5] if len(row) > 5 else "",
            }
    return None


def set_config(guild_id: str, season: int, remaining_rounds: int, remaining_sprints: int, updated_by: str) -> dict[str, Any]:
    if remaining_rounds < 0 or remaining_sprints < 0:
        raise ValueError("Sisa round/sprint tidak boleh negatif.")
    if remaining_sprints > remaining_rounds:
        raise ValueError("Jumlah Sprint tidak boleh melebihi jumlah round.")
    ws = _sheet()
    payload = [
        str(guild_id), str(int(season)), str(int(remaining_rounds)), str(int(remaining_sprints)),
        datetime.now(timezone.utc).isoformat(timespec="seconds"), str(updated_by),
    ]
    for idx, row in enumerate(ws.get_all_values()[1:], start=2):
        if len(row) >= 2 and row[0].strip() == str(guild_id) and row[1].strip() == str(int(season)):
            ws.update(f"A{idx}:F{idx}", [payload])
            return get_config(guild_id, season) or {}
    ws.append_row(payload)
    return get_config(guild_id, season) or {}
