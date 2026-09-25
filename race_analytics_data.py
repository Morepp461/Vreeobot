from __future__ import annotations

from collections import defaultdict
from typing import Any

from race_results_data import _sheet, RACE_META_HEADER, RACE_RESULTS_HEADER
from championship_data import get_scoring, race_points, points_for_position
from race_sessions_data import get_sessions, get_session_results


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


def championship_standings(results: list[dict[str, Any]], races: list[dict[str, Any]], season: int | str) -> dict[str, list[dict[str, Any]]]:
    scoring = get_scoring(season)
    race_map = {str(r["race_id"]): r for r in races}
    drivers: dict[str, dict[str, Any]] = {}
    teams: dict[str, dict[str, Any]] = {}

    def ensure(driver, team=""):
        d = drivers.setdefault(driver.casefold(), {"name": driver, "points": 0, "wins": 0, "podiums": 0, "finishes": {}, "starts": 0})
        if team:
            teams.setdefault(team.casefold(), {"name": team, "points": 0, "wins": 0, "podiums": 0, "finishes": {}, "starts": 0})
        return d

    for row in results:
        driver = str(row.get("driver", "")).strip()
        team = str(row.get("team", "")).strip()
        if not driver:
            continue
        d = ensure(driver, team)
        race = race_map.get(str(row.get("race_id", "")), row)
        pts = race_points(row, race, scoring)
        d["points"] += pts
        pos = _int(row.get("pos"))
        if pos is not None and pos > 0:
            d["starts"] += 1
            d["finishes"][pos] = d["finishes"].get(pos, 0) + 1
            d["wins"] += pos == 1
            d["podiums"] += pos <= 3
        if team:
            t = teams[team.casefold()]
            t["points"] += pts
            if pos is not None and pos > 0:
                t["starts"] += 1
                t["finishes"][pos] = t["finishes"].get(pos, 0) + 1
                t["wins"] += pos == 1
                t["podiums"] += pos <= 3

    # Sprint points are sourced from imported Sprint sessions. Qualification is
    # intentionally non-scoring, matching the configurable season scoring model.
    guild_ids = {str(r.get("guild_id", "")) for r in results if r.get("guild_id")}
    for guild_id in guild_ids:
        for session in get_sessions(guild_id, "SPRINT"):
            if not any(str(r.get("round")) == str(session["round"]) and str(r.get("division","")) == str(session["division"]) for r in races):
                continue
            for row in get_session_results(session["session_id"]):
                driver = str(row.get("driver", "")).strip()
                team = str(row.get("team", "")).strip()
                pos = _int(row.get("pos"))
                if not driver:
                    continue
                d = ensure(driver, team)
                pts = points_for_position(pos, scoring["sprint_points"])
                if str(row.get("status", "")).strip().upper() in {"DSQ","DQ","DISQUALIFIED"}:
                    pts = 0
                d["points"] += pts
                if team:
                    teams[team.casefold()]["points"] += pts

    def sort_key(item):
        finish_key = tuple(-item["finishes"].get(pos, 0) for pos in range(1, 51))
        return (-item["points"], finish_key, -item["starts"], item["name"].casefold())

    return {"drivers": sorted(drivers.values(), key=sort_key), "teams": sorted(teams.values(), key=sort_key), "scoring": scoring}



def race_record_events(results: list[dict[str, Any]], races: list[dict[str, Any]], race_id: str) -> list[dict[str, Any]]:
    ordered = sorted(races, key=lambda r: (_int(r.get("round")) if _int(r.get("round")) is not None else 9999, str(r.get("round"))))
    idx = next((i for i, r in enumerate(ordered) if r.get("race_id") == race_id), -1)
    if idx < 0:
        return []
    before_ids = {r["race_id"] for r in ordered[:idx]}
    current_ids = before_ids | {race_id}
    before_results = [r for r in results if r.get("race_id") in before_ids]
    current_results = [r for r in results if r.get("race_id") in current_ids]
    before_races = ordered[:idx]
    current_races = ordered[:idx + 1]

    def stats(rows: list[dict[str, Any]], raceset: list[dict[str, Any]]):
        return {
            "wins": {name: driver_stats(rows, name)["wins"] for name in driver_names(rows)},
            "podiums": {name: driver_stats(rows, name)["podiums"] for name in driver_names(rows)},
            "fastest_laps": {name: enrich_driver_stats(driver_stats(rows, name), raceset)["fastest_laps"] for name in driver_names(rows)},
            "dotd": {name: enrich_driver_stats(driver_stats(rows, name), raceset)["dotd"] for name in driver_names(rows)},
        }

    before = stats(before_results, before_races)
    current = stats(current_results, current_races)
    events = []
    labels = {
        "wins": "most wins",
        "podiums": "most podiums",
        "fastest_laps": "most fastest laps",
        "dotd": "most Driver of the Day awards",
    }
    latest_names = {str(r.get("driver", "")).casefold() for r in results if r.get("race_id") == race_id and r.get("driver")}
    for field, label in labels.items():
        old_max = max(before[field].values(), default=0)
        new_max = max(current[field].values(), default=0)
        if new_max <= old_max:
            continue
        leaders = [name for name, value in current[field].items() if value == new_max and name.casefold() in latest_names]
        for name in leaders:
            events.append({"type": "record", "name": name, "label": f"{label}: {new_max}", "value": new_max})
    return events


def period_rows(results: list[dict[str, Any]], races: list[dict[str, Any]], season: int | str, period_size: int = 5):
    ordered = sorted(races, key=lambda r: (_int(r.get("round")) if _int(r.get("round")) is not None else 9999, str(r.get("round"))))
    periods = []
    for start in range(0, len(ordered), period_size):
        chunk = ordered[start:start + period_size]
        ids = {r["race_id"] for r in chunk}
        chunk_results = [r for r in results if r.get("race_id") in ids]
        points = championship_standings(chunk_results, chunk, season)
        periods.append({
            "number": start // period_size + 1,
            "races": chunk,
            "drivers": points["drivers"],
            "teams": points["teams"],
        })
    return periods


def season_records_after_race(results: list[dict[str, Any]], races: list[dict[str, Any]], race_id: str) -> list[dict[str, Any]]:
    ordered = sorted(races, key=lambda r: (_int(r.get("round")) if _int(r.get("round")) is not None else 9999, str(r.get("round"))))
    target_idx = next((i for i, r in enumerate(ordered) if r.get("race_id") == race_id), -1)
    if target_idx < 0:
        return []
    before_races = ordered[:target_idx]
    before_ids = {r["race_id"] for r in before_races}
    before = [r for r in results if r.get("race_id") in before_ids]
    current_ids = {r["race_id"] for r in ordered[:target_idx + 1]}
    current = [r for r in results if r.get("race_id") in current_ids]
    season = 1
    try:
        import sheets as _sheets
        season = _sheets.get_development_config().get("season", 1)
    except Exception:
        pass
    before_rank = championship_standings(before, before_races, season)
    current_rank = championship_standings(current, ordered[:target_idx + 1], season)
    before_driver = {x["name"].casefold(): x for x in before_rank["drivers"]}
    events = []
    for item in current_rank["drivers"]:
        prev = before_driver.get(item["name"].casefold(), {})
        if item["points"] > prev.get("points", 0) and item["points"] > 0:
            # Only emit a record/milestone if the latest race crosses a concrete threshold.
            for field, label, thresholds in (
                ("wins", "wins", (1, 5, 10, 25, 50)),
                ("podiums", "podiums", (1, 5, 10, 25, 50)),
                ("starts", "starts", (1, 5, 10, 25, 50)),
            ):
                old = int(prev.get(field, 0))
                new = int(item.get(field, 0))
                crossed = [t for t in thresholds if old < t <= new]
                for threshold in crossed:
                    events.append({
                        "type": "milestone",
                        "name": item["name"],
                        "label": f"{threshold} {label}",
                        "value": new,
                    })
    return events
