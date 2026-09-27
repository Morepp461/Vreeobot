from __future__ import annotations

import json
import time
from typing import Any

import gspread

import sheets
from config import SPREADSHEET_ID

SCORING_SHEET = "SeasonScoring"
SCORING_HEADER = [
    "Season",
    "Grand Prix Points",
    "Sprint Points",
    "Fastest Lap Bonus",
    "Pole Bonus",
]

DEFAULT_GP_POINTS = [25, 18, 15, 12, 10, 8, 6, 4, 2, 1]
DEFAULT_SPRINT_POINTS = [8, 7, 6, 5, 4, 3, 2, 1]
# Pole bonus is fixed by the league rules: P1 in Qualification earns 2 points.
DEFAULT_POLE_BONUS = 2
_SCORING_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_SCORING_CACHE_TTL = 60.0

# Team Championship penalties are division-specific and do not alter driver points.
TEAM_CHAMPIONSHIP_PENALTIES = {
    "premio": {
        "scuderiruy ferraruy pranac raci": -40,
        "aethelgard racing team": -40,
    },
    "zwei": {
        "scuderiruy ferraruy pranac raci": -40,
        "aethelgard racing team": -40,
    },
}


def _sheet():
    sh = sheets.get_client().open_by_key(SPREADSHEET_ID)
    try:
        ws = sh.worksheet(SCORING_SHEET)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=SCORING_SHEET, rows=1000, cols=len(SCORING_HEADER) + 2)
        ws.append_row(SCORING_HEADER)
    if ws.col_count < len(SCORING_HEADER):
        ws.resize(cols=len(SCORING_HEADER))
    if len(ws.row_values(1)) < len(SCORING_HEADER):
        ws.update("A1", [SCORING_HEADER])
    return ws


def _parse_points(raw: str, fallback: list[int]) -> list[int]:
    try:
        value = json.loads(raw)
        if isinstance(value, list):
            return [int(x) for x in value if str(x).strip()][:50]
    except (TypeError, ValueError, json.JSONDecodeError):
        pass
    return list(fallback)


def get_scoring(season: int | str) -> dict[str, Any]:
    season_key = str(int(float(season)))
    now = time.monotonic()
    cached = _SCORING_CACHE.get(season_key)
    if cached and now - cached[0] < _SCORING_CACHE_TTL:
        return dict(cached[1])
    ws = _sheet()
    for row in ws.get_all_values()[1:]:
        if row and str(row[0]).strip() == season_key:
            gp = _parse_points(row[1] if len(row) > 1 else "", DEFAULT_GP_POINTS)
            sprint = _parse_points(row[2] if len(row) > 2 else "", DEFAULT_SPRINT_POINTS)
            try:
                fastest = int(float(row[3])) if len(row) > 3 and row[3] != "" else 0
            except ValueError:
                fastest = 0
            try:
                pole = int(float(row[4])) if len(row) > 4 and row[4] != "" else DEFAULT_POLE_BONUS
            except ValueError:
                pole = DEFAULT_POLE_BONUS
            # Legacy SeasonScoring rows stored pole as 0. Pole is a fixed
            # league rule: P1 in Qualification earns 2 Championship points.
            if pole == 0:
                pole = DEFAULT_POLE_BONUS
            scoring = {
                "season": int(season_key),
                "gp_points": gp,
                "sprint_points": sprint,
                "fastest_lap_bonus": fastest,
                "pole_bonus": pole,
                "source": "custom",
            }
            _SCORING_CACHE[season_key] = (now, scoring)
            return dict(scoring)

    # First access creates a visible season configuration using the current
    # F1 baseline, while keeping the scoring data editable per season.
    ws.append_row([
        season_key,
        json.dumps(DEFAULT_GP_POINTS),
        json.dumps(DEFAULT_SPRINT_POINTS),
        "0",
        str(DEFAULT_POLE_BONUS),
    ])
    scoring = {
        "season": int(season_key),
        "gp_points": list(DEFAULT_GP_POINTS),
        "sprint_points": list(DEFAULT_SPRINT_POINTS),
        "fastest_lap_bonus": 0,
        "pole_bonus": DEFAULT_POLE_BONUS,
        "source": "default",
    }
    _SCORING_CACHE[season_key] = (now, scoring)
    return dict(scoring)


def set_scoring(
    season: int,
    gp_points: list[int],
    sprint_points: list[int] | None = None,
    fastest_lap_bonus: int = 0,
    pole_bonus: int = DEFAULT_POLE_BONUS,
) -> dict[str, Any]:
    if season < 1:
        raise ValueError("Season harus >= 1.")
    if not gp_points or any(int(x) < 0 for x in gp_points):
        raise ValueError("Grand Prix points tidak valid.")
    sprint_points = sprint_points if sprint_points is not None else DEFAULT_SPRINT_POINTS
    if any(int(x) < 0 for x in sprint_points):
        raise ValueError("Sprint points tidak valid.")
    if fastest_lap_bonus < 0 or pole_bonus < 0:
        raise ValueError("Bonus points tidak boleh negatif.")

    ws = _sheet()
    _SCORING_CACHE.pop(str(season), None)
    payload = [
        str(season),
        json.dumps([int(x) for x in gp_points]),
        json.dumps([int(x) for x in sprint_points]),
        str(int(fastest_lap_bonus)),
        str(int(pole_bonus)),
    ]
    for idx, row in enumerate(ws.get_all_values()[1:], start=2):
        if row and str(row[0]).strip() == str(season):
            ws.update(f"A{idx}:E{idx}", [payload])
            return get_scoring(season)
    ws.append_row(payload)
    return get_scoring(season)


def points_for_position(position: int | None, points_table: list[int]) -> int:
    if position is None or position < 1 or position > len(points_table):
        return 0
    return int(points_table[position - 1])


def race_points(row: dict[str, Any], race: dict[str, Any], scoring: dict[str, Any]) -> int:
    position = _int(row.get("pos"))
    status = str(row.get("status", "")).strip().upper()
    if position is None or position < 1:
        return 0
    if status in {"DNF", "DNS", "DSQ", "DQ", "DISQUALIFIED"}:
        return 0
    return points_for_position(position, scoring["gp_points"])


def _int(value: Any) -> int | None:
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None
