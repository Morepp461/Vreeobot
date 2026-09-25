from __future__ import annotations

from collections import defaultdict
from typing import Any

from race_results_data import _sheet, RACE_META_HEADER, RACE_RESULTS_HEADER


def _num(value: Any) -> float | None:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _int(value: Any) -> int | None:
    number = _num(value)
    return int(number) if number is not None else None


def _key(value: str) -> str:
    return str(value or "").strip().casefold()


def get_all_races(guild_id: str) -> list[dict[str, Any]]:
    ws = _sheet("RaceMeta", RACE_META_HEADER)
    rows: list[dict[str, Any]] = []
    for row in ws.get_all_values()[1:]:
        if len(row) < 4 or str(row[1]) != str(guild_id):
            continue
        rows.append({
            "race_id": row[0],
            "guild_id": row[1],
            "round": row[2],
            "circuit": row[3],
            "fastest_lap_driver": row[4] if len(row) > 4 else "",
            "fastest_lap_time": row[5] if len(row) > 5 else "",
            "pole_driver": row[6] if len(row) > 6 else "",
            "pole_time": row[7] if len(row) > 7 else "",
            "driver_of_the_day": row[8] if len(row) > 8 else "",
            "source_filename": row[9] if len(row) > 9 else "",
            "import_hash": row[10] if len(row) > 10 else "",
            "imported_at": row[11] if len(row) > 11 else "",
            "division": row[12] if len(row) > 12 else "",
        })
    rows.sort(key=lambda r: (_int(r["round"]) if _int(r["round"]) is not None else 9999, str(r["round"])))
    return rows


def get_all_results(guild_id: str) -> list[dict[str, Any]]:
    ws = _sheet("RaceResults", RACE_RESULTS_HEADER)
    rows: list[dict[str, Any]] = []
    for row in ws.get_all_values()[1:]:
        if len(row) < 8 or str(row[1]) != str(guild_id):
            continue
        rows.append({
            "race_id": row[0],
            "guild_id": row[1],
            "round": row[2],
            "circuit": row[3],
            "pos": row[4],
            "driver_number": row[5],
            "driver": row[6],
            "team": row[7],
            "grid": row[8] if len(row) > 8 else "",
            "time": row[9] if len(row) > 9 else "",
            "gap": row[10] if len(row) > 10 else "",
            "status": row[11] if len(row) > 11 else "",
            "tyres": row[12] if len(row) > 12 else "",
            "division": row[13] if len(row) > 13 else "",
        })
    return rows


def race_position(row: dict[str, Any]) -> int | None:
    return _int(row.get("pos"))


def race_grid(row: dict[str, Any]) -> int | None:
    return _int(row.get("grid"))


def is_finished(row: dict[str, Any]) -> bool:
    return str(row.get("status", "")).strip().upper() in {"", "FINISHED"}


def driver_names(results: list[dict[str, Any]]) -> list[str]:
    names = {}
    for row in results:
        name = str(row.get("driver", "")).strip()
        if name:
            names.setdefault(_key(name), name)
    return sorted(names.values(), key=str.casefold)


def team_names(results: list[dict[str, Any]]) -> list[str]:
    names = {}
    for row in results:
        name = str(row.get("team", "")).strip()
        if name:
            names.setdefault(_key(name), name)
    return sorted(names.values(), key=str.casefold)


def find_driver(results: list[dict[str, Any]], name: str) -> str | None:
    target = _key(name)
    for item in driver_names(results):
        if _key(item) == target:
            return item
    return None


def find_team(results: list[dict[str, Any]], name: str) -> str | None:
    target = _key(name)
    for item in team_names(results):
        if _key(item) == target:
            return item
    return None


def driver_rows(results: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    target = _key(name)
    return [r for r in results if _key(str(r.get("driver", ""))) == target]


def team_rows(results: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    target = _key(name)
    return [r for r in results if _key(str(r.get("team", ""))) == target]


def driver_stats(results: list[dict[str, Any]], name: str) -> dict[str, Any]:
    rows = driver_rows(results, name)
    positions = [race_position(r) for r in rows]
    positions = [p for p in positions if p is not None]
    grids = [race_grid(r) for r in rows]
    grids = [g for g in grids if g is not None]
    gains = [g - p for r in rows if (g := race_grid(r)) is not None and (p := race_position(r)) is not None]
    return {
        "name": find_driver(results, name) or name,
        "starts": len(rows),
        "wins": sum(p == 1 for p in positions),
        "podiums": sum(p <= 3 for p in positions),
        "top5": sum(p <= 5 for p in positions),
        "best_finish": min(positions) if positions else None,
        "avg_finish": sum(positions) / len(positions) if positions else None,
        "avg_grid": sum(grids) / len(grids) if grids else None,
        "avg_grid_gain": sum(gains) / len(gains) if gains else None,
        "dnf": sum(not is_finished(r) for r in rows),
        "fastest_laps": 0,
        "dotd": 0,
        "races": sorted({str(r.get("race_id", "")) for r in rows if r.get("race_id")}),
    }


def enrich_driver_stats(stats: dict[str, Any], races: list[dict[str, Any]]) -> dict[str, Any]:
    name = _key(stats["name"])
    stats["fastest_laps"] = sum(_key(r.get("fastest_lap_driver", "")) == name for r in races)
    stats["dotd"] = sum(_key(r.get("driver_of_the_day", "")) == name for r in races)
    return stats


def team_stats(results: list[dict[str, Any]], name: str) -> dict[str, Any]:
    rows = team_rows(results, name)
    positions = [race_position(r) for r in rows]
    positions = [p for p in positions if p is not None]
    wins = sum(p == 1 for p in positions)
    podiums = sum(p <= 3 for p in positions)
    return {
        "name": find_team(results, name) or name,
        "starts": len(rows),
        "wins": wins,
        "podiums": podiums,
        "top5": sum(p <= 5 for p in positions),
        "best_finish": min(positions) if positions else None,
        "avg_finish": sum(positions) / len(positions) if positions else None,
        "dnf": sum(not is_finished(r) for r in rows),
        "drivers": sorted({str(r.get("driver", "")).strip() for r in rows if str(r.get("driver", "")).strip()}, key=str.casefold),
    }


def head_to_head(results: list[dict[str, Any]], driver_a: str, driver_b: str) -> dict[str, Any]:
    a = find_driver(results, driver_a) or driver_a
    b = find_driver(results, driver_b) or driver_b
    races: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    for row in results:
        race_id = str(row.get("race_id", ""))
        if _key(row.get("driver", "")) in {_key(a), _key(b)}:
            races[race_id][_key(row.get("driver", ""))] = row
    a_wins = b_wins = ties = 0
    details = []
    for race_id, pair in races.items():
        ar = pair.get(_key(a))
        br = pair.get(_key(b))
        if not ar or not br:
            continue
        ap, bp = race_position(ar), race_position(br)
        if ap is None or bp is None:
            continue
        if ap < bp:
            a_wins += 1
            winner = a
        elif bp < ap:
            b_wins += 1
            winner = b
        else:
            ties += 1
            winner = "Tie"
        details.append((str(ar.get("round", "")), str(ar.get("circuit", "")), ap, bp, winner))
    details.sort(key=lambda x: _int(x[0]) if _int(x[0]) is not None else 9999)
    return {"a": a, "b": b, "a_wins": a_wins, "b_wins": b_wins, "ties": ties, "details": details}


def rank_drivers(results: list[dict[str, Any]], races: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for name in driver_names(results):
        s = enrich_driver_stats(driver_stats(results, name), races)
        if s["starts"]:
            out.append(s)
    return sorted(out, key=lambda s: (
        s["avg_finish"] if s["avg_finish"] is not None else 999,
        -s["wins"], -s["podiums"], -(s["avg_grid_gain"] or -999),
        -s["fastest_laps"], -s["dotd"],
    ))


def rank_teams(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for name in team_names(results):
        s = team_stats(results, name)
        if s["starts"]:
            out.append(s)
    return sorted(out, key=lambda s: (
        s["avg_finish"] if s["avg_finish"] is not None else 999,
        -s["wins"], -s["podiums"], -(s["top5"]),
    ))


def latest_week_rows(results: list[dict[str, Any]], races: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if not races:
        return [], []
    from datetime import datetime, timedelta
    latest = max((r.get("imported_at", "") for r in races), default="")
    try:
        latest_dt = datetime.strptime(latest, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return [], []
    cutoff = latest_dt - timedelta(days=7)
    race_ids = set()
    for race in races:
        try:
            dt = datetime.strptime(race.get("imported_at", ""), "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        if cutoff <= dt <= latest_dt:
            race_ids.add(race["race_id"])
    return [r for r in results if r.get("race_id") in race_ids], [r for r in races if r.get("race_id") in race_ids]


def milestone_stats(stats: dict[str, Any]) -> list[str]:
    milestones = []
    for field, label in [
        ("starts", "start"),
        ("wins", "win"),
        ("podiums", "podium"),
        ("fastest_laps", "fastest lap"),
        ("dotd", "Driver of the Day"),
    ]:
        value = int(stats.get(field) or 0)
        for threshold in (1, 5, 10, 25, 50):
            if value >= threshold:
                milestones.append(f"{threshold} {label}")
    return milestones
