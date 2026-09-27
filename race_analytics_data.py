from __future__ import annotations

from collections import defaultdict
import time
from urllib.parse import quote
from typing import Any

import sheets

from race_results_data import _sheet, RACE_META_HEADER, RACE_RESULTS_HEADER
from championship_data import get_scoring, race_points, points_for_position, TEAM_CHAMPIONSHIP_PENALTIES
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


_ANALYTICS_SNAPSHOT_CACHE: dict[str, tuple[float, tuple[list[dict[str, Any]], list[dict[str, Any]]]]] = {}
_ANALYTICS_CACHE_TTL = 120.0


def _season_key(value: Any) -> int:
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return 1


def invalidate_analytics_cache(guild_id: str | None = None):
    if guild_id is None:
        _ANALYTICS_SNAPSHOT_CACHE.clear()
        return
    prefix = f"{str(guild_id)}:"
    for key in list(_ANALYTICS_SNAPSHOT_CACHE):
        if key.startswith(prefix):
            _ANALYTICS_SNAPSHOT_CACHE.pop(key, None)


def _current_season() -> int:
    if sheets.supabase_read_enabled():
        rows = sheets.supabase_select("seasons", "?select=season_number&order=season_number.desc&limit=1")
        if isinstance(rows, list) and rows:
            return _season_key(rows[0].get("season_number"))
    return _season_key(sheets.get_development_config().get("season", 1))


def get_analytics_snapshot(guild_id: str, season: int | str | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    season_key = _season_key(season if season is not None else _current_season())
    key = f"{str(guild_id)}:{season_key}"
    cached = _ANALYTICS_SNAPSHOT_CACHE.get(key)
    now = time.monotonic()
    if cached and now - cached[0] < _ANALYTICS_CACHE_TTL:
        races, results = cached[1]
        return list(races), list(results)

    all_races = get_all_races(str(guild_id))
    all_results = get_all_results(str(guild_id))
    races = [r for r in all_races if _season_key(r.get("season")) == season_key]
    race_ids = {str(r.get("race_id", "")) for r in races}
    results = [
        r for r in all_results
        if _season_key(r.get("season")) == season_key and str(r.get("race_id", "")) in race_ids
    ]
    snapshot = (races, results)
    _ANALYTICS_SNAPSHOT_CACHE[key] = (now, snapshot)
    return list(races), list(results)


def get_all_races(guild_id: str) -> list[dict[str, Any]]:
    if sheets.supabase_read_enabled():
        gid = quote(str(guild_id), safe="")
        rows_sb = sheets.supabase_select(
            "races",
            f"?guild_id=eq.{gid}&select=race_id,guild_id,round,circuit,fastest_lap_driver_id,fastest_lap_time,pole_driver_id,pole_time,driver_of_the_day_id,source_filename,import_hash,imported_at,division,season_id&order=round.asc"
        )
        if isinstance(rows_sb, list):
            drivers = sheets.supabase_select("drivers", "?select=id,current_name,driver_key")
            names = {}
            for d in drivers if isinstance(drivers, list) else []:
                name = d.get("current_name") or d.get("driver_key") or ""
                if d.get("id"):
                    names[str(d["id"])] = name
            seasons = sheets.supabase_select("seasons", "?select=id,season_number")
            season_names = {str(s.get("id")): s.get("season_number") for s in seasons if isinstance(seasons, list) and s.get("id")}
            rows = []
            for row in rows_sb:
                rows.append({
                    "race_id": row.get("race_id", ""), "guild_id": row.get("guild_id", ""),
                    "round": row.get("round", ""), "circuit": row.get("circuit", ""),
                    "fastest_lap_driver": names.get(str(row.get("fastest_lap_driver_id")), ""),
                    "fastest_lap_time": row.get("fastest_lap_time", ""),
                    "pole_driver": names.get(str(row.get("pole_driver_id")), ""),
                    "pole_time": row.get("pole_time", ""),
                    "driver_of_the_day": names.get(str(row.get("driver_of_the_day_id")), ""),
                    "source_filename": row.get("source_filename", ""), "import_hash": row.get("import_hash", ""),
                    "imported_at": row.get("imported_at", ""), "division": row.get("division", ""),
                    "season": season_names.get(str(row.get("season_id")), ""),
                })
            return rows

    ws = _sheet("RaceMeta", RACE_META_HEADER)
    rows: list[dict[str, Any]] = []
    for row in ws.get_all_values()[1:]:
        if len(row) < 4 or str(row[1]) != str(guild_id):
            continue
        rows.append({
            "race_id": row[0], "guild_id": row[1], "round": row[2], "circuit": row[3],
            "fastest_lap_driver": row[4] if len(row) > 4 else "", "fastest_lap_time": row[5] if len(row) > 5 else "",
            "pole_driver": row[6] if len(row) > 6 else "", "pole_time": row[7] if len(row) > 7 else "",
            "driver_of_the_day": row[8] if len(row) > 8 else "", "source_filename": row[9] if len(row) > 9 else "",
            "import_hash": row[10] if len(row) > 10 else "", "imported_at": row[11] if len(row) > 11 else "",
            "division": row[12] if len(row) > 12 else "", "season": row[13] if len(row) > 13 else "",
        })
    rows.sort(key=lambda r: (_int(r["round"]) if _int(r["round"]) is not None else 9999, str(r["round"])))
    return rows


def get_all_results(guild_id: str) -> list[dict[str, Any]]:
    if sheets.supabase_read_enabled():
        gid = quote(str(guild_id), safe="")
        rows_sb = sheets.supabase_select(
            "race_results",
            f"?guild_id=eq.{gid}&select=race_id,guild_id,round,circuit,pos,driver_number,driver_name,team_name,grid,time,gap,status,division,season_id&order=id.asc"
        )
        if isinstance(rows_sb, list):
            seasons = sheets.supabase_select("seasons", "?select=id,season_number")
            season_names = {str(s.get("id")): s.get("season_number") for s in seasons if isinstance(seasons, list) and s.get("id")}
            return [{
                "race_id": r.get("race_id", ""), "guild_id": r.get("guild_id", ""), "round": r.get("round", ""),
                "circuit": r.get("circuit", ""), "pos": r.get("pos"), "driver_number": r.get("driver_number", ""),
                "driver": r.get("driver_name", ""), "team": r.get("team_name", ""), "grid": r.get("grid"),
                "time": r.get("time", ""), "gap": r.get("gap", ""), "status": r.get("status", ""),
                "division": r.get("division", ""), "season": season_names.get(str(r.get("season_id")), ""),
            } for r in rows_sb]

    ws = _sheet("RaceResults", RACE_RESULTS_HEADER)
    rows: list[dict[str, Any]] = []
    for row in ws.get_all_values()[1:]:
        if len(row) < 8 or str(row[1]) != str(guild_id):
            continue
        rows.append({
            "race_id": row[0], "guild_id": row[1], "round": row[2], "circuit": row[3],
            "pos": row[4], "driver_number": row[5], "driver": row[6], "team": row[7],
            "grid": row[8] if len(row) > 8 else "", "time": row[9] if len(row) > 9 else "",
            "gap": row[10] if len(row) > 10 else "", "status": row[11] if len(row) > 11 else "",
            "division": row[13] if len(row) > 13 else (row[12] if len(row) > 12 else ""),
            "season": row[14] if len(row) > 14 else "",
        })
    return rows


def race_position(row: dict[str, Any]) -> int | None:
    return _int(row.get("pos"))


def race_grid(row: dict[str, Any]) -> int | None:
    return _int(row.get("grid"))


def is_finished(row: dict[str, Any]) -> bool:
    return str(row.get("status", "")).strip().upper() in {"", "FINISHED"}


def is_classified(row: dict[str, Any]) -> bool:
    """Whether a result counts as a valid finish/podium for analytics."""
    return is_finished(row)


def is_started(row: dict[str, Any]) -> bool:
    """DNS did not start; DNF/DSQ/FINISHED did."""
    return str(row.get("status", "")).strip().upper() != "DNS"


def filter_race_division(
    races: list[dict[str, Any]],
    results: list[dict[str, Any]],
    division: str | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Filter the Race analytics dataset without mixing Premio and Zwei."""
    key = str(division or "").strip().casefold()
    if key not in {"premio", "zwei"}:
        return races, results
    race_ids = {
        str(r["race_id"])
        for r in races
        if str(r.get("division", "")).strip().casefold() == key
    }
    return (
        [r for r in races if str(r.get("race_id")) in race_ids],
        [r for r in results if str(r.get("race_id")) in race_ids and str(r.get("division", "")).strip().casefold() == key],
    )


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
    classified_rows = [r for r in rows if is_classified(r)]
    positions = [race_position(r) for r in classified_rows]
    positions = [p for p in positions if p is not None]
    grids = [race_grid(r) for r in classified_rows]
    grids = [g for g in grids if g is not None]
    gains = [g - p for r in classified_rows if (g := race_grid(r)) is not None and (p := race_position(r)) is not None]
    return {
        "name": find_driver(results, name) or name,
        "starts": sum(is_started(r) for r in rows),
        "wins": sum(p == 1 for p in positions),
        "podiums": sum(p <= 3 for p in positions),
        "top5": sum(p <= 5 for p in positions),
        "best_finish": min(positions) if positions else None,
        "avg_finish": sum(positions) / len(positions) if positions else None,
        "avg_grid": sum(grids) / len(grids) if grids else None,
        "avg_grid_gain": sum(gains) / len(gains) if gains else None,
        "dnf": sum(str(r.get("status", "")).strip().upper() == "DNF" for r in rows),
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
    classified_rows = [r for r in rows if is_classified(r)]
    positions = [race_position(r) for r in classified_rows]
    positions = [p for p in positions if p is not None]
    wins = sum(p == 1 for p in positions)
    podiums = sum(p <= 3 for p in positions)
    return {
        "name": find_team(results, name) or name,
        "starts": sum(is_started(r) for r in rows),
        "wins": wins,
        "podiums": podiums,
        "top5": sum(p <= 5 for p in positions),
        "best_finish": min(positions) if positions else None,
        "avg_finish": sum(positions) / len(positions) if positions else None,
        "dnf": sum(str(r.get("status", "")).strip().upper() == "DNF" for r in rows),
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



def rivalry_profile(
    results: list[dict[str, Any]],
    races: list[dict[str, Any]],
    guild_id: str,
    driver_a: str,
    driver_b: str,
    season: int | str,
) -> dict[str, Any]:
    """Build a data-only rivalry profile.

    Race, qualifying, and sprint battles remain separate. Championship points
    are intentionally combined because Sprint contributes to the same season
    championship, while race-only records/statistics stay race-only.
    """
    a = find_driver(results, driver_a) or driver_a
    b = find_driver(results, driver_b) or driver_b
    ak, bk = _key(a), _key(b)

    ordered_races = sorted(
        races,
        key=lambda r: (_int(r.get("round")) if _int(r.get("round")) is not None else 9999, str(r.get("round"))),
    )

    def pair_battle(rows: list[dict[str, Any]], id_field: str) -> dict[str, Any]:
        meetings = []
        by_id: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
        for row in rows:
            rid = str(row.get(id_field, row.get("race_id", "")))
            name = _key(row.get("driver", ""))
            if name in {ak, bk}:
                by_id[rid][name] = row
        for rid, pair in by_id.items():
            ar, br = pair.get(ak), pair.get(bk)
            if not ar or not br:
                continue
            ap, bp = _int(ar.get("pos")), _int(br.get("pos"))
            if ap is None or bp is None or not is_classified(ar) or not is_classified(br):
                continue
            winner = a if ap < bp else b if bp < ap else "Tie"
            meetings.append({
                "id": rid,
                "round": _int(ar.get("round")),
                "circuit": str(ar.get("circuit", "")),
                "a_pos": ap,
                "b_pos": bp,
                "winner": winner,
                "margin": abs(ap - bp),
            })
        meetings.sort(key=lambda x: x["round"] if x["round"] is not None else 9999)
        return {
            "meetings": meetings,
            "a_wins": sum(x["winner"] == a for x in meetings),
            "b_wins": sum(x["winner"] == b for x in meetings),
            "ties": sum(x["winner"] == "Tie" for x in meetings),
        }

    race = pair_battle(results, "race_id")
    sprint_rows, qualifying_rows = [], []
    for session in get_sessions(guild_id):
        if _season_key(session.get("season")) != _season_key(season):
            continue
        session_rows = get_session_results(session["session_id"])
        session_type = str(session.get("session_type", "")).upper()
        if session_type == "SPRINT":
            sprint_rows.extend(session_rows)
        elif session_type == "QUALIFICATION":
            qualifying_rows.extend(session_rows)

    sprint = pair_battle(sprint_rows, "session_id")
    qualifying = pair_battle(qualifying_rows, "session_id")

    def streak(battle: dict[str, Any]) -> dict[str, Any]:
        meetings = battle["meetings"]
        if not meetings:
            return {"driver": None, "length": 0}
        current = meetings[-1]["winner"]
        if current == "Tie":
            return {"driver": None, "length": 0}
        length = 0
        for item in reversed(meetings):
            if item["winner"] != current:
                break
            length += 1
        return {"driver": current, "length": length}

    def last_n(battle: dict[str, Any], n: int = 5) -> dict[str, int]:
        recent = battle["meetings"][-n:]
        return {
            a: sum(x["winner"] == a for x in recent),
            b: sum(x["winner"] == b for x in recent),
            "Tie": sum(x["winner"] == "Tie" for x in recent),
        }

    close_races = [x for x in race["meetings"] if x["margin"] <= 1]

    same_team = cross_team = 0
    for meeting in race["meetings"]:
        pair_rows = [r for r in results if str(r.get("race_id", "")) == str(meeting["id"])]
        ar = next((r for r in pair_rows if _key(r.get("driver", "")) == ak), None)
        br = next((r for r in pair_rows if _key(r.get("driver", "")) == bk), None)
        if ar and br:
            if _key(ar.get("team", "")) and _key(ar.get("team", "")) == _key(br.get("team", "")):
                same_team += 1
            else:
                cross_team += 1

    latest_race_round = max((_int(r.get("round")) for r in ordered_races if _int(r.get("round")) is not None), default=None)
    last_meeting_round = race["meetings"][-1]["round"] if race["meetings"] else None
    if len(race["meetings"]) < 3:
        activity = "EMERGING"
    elif last_meeting_round is not None and last_meeting_round == latest_race_round:
        activity = "ACTIVE"
    else:
        activity = "INACTIVE"
    relationship = "TEAMMATES" if same_team > cross_team else "CROSS-TEAM"

    def race_driver_stat(name: str) -> dict[str, Any]:
        rows = driver_rows(results, name)
        classified_rows = [r for r in rows if is_classified(r)]
        positions = [_int(r.get("pos")) for r in classified_rows]
        positions = [p for p in positions if p is not None]
        return {
            "wins": sum(p == 1 for p in positions),
            "podiums": sum(p <= 3 for p in positions),
            "dnf": sum(str(r.get("status", "")).strip().upper() == "DNF" for r in rows),
            "starts": sum(is_started(r) for r in rows),
            "avg_finish": driver_stats(results, name)["avg_finish"],
        }

    sa, sb = race_driver_stat(a), race_driver_stat(b)
    pole_a = pole_b = 0
    for session in get_sessions(guild_id, "QUALIFICATION"):
        if _season_key(session.get("season")) != _season_key(season):
            continue
        pole_row = next(
            (
                row for row in get_session_results(session["session_id"])
                if _int(row.get("pos")) == 1
                and str(row.get("status", "")).strip().upper() not in {"DNF", "DNS", "DSQ", "DQ", "DISQUALIFIED"}
            ),
            None,
        )
        if pole_row:
            pole_name = _key(pole_row.get("driver", ""))
            if pole_name == ak:
                pole_a += 1
            elif pole_name == bk:
                pole_b += 1
    fl_a = sum(_key(r.get("fastest_lap_driver", "")) == ak for r in races)
    fl_b = sum(_key(r.get("fastest_lap_driver", "")) == bk for r in races)
    dotd_a = sum(_key(r.get("driver_of_the_day", "")) == ak for r in races)
    dotd_b = sum(_key(r.get("driver_of_the_day", "")) == bk for r in races)

    standings = championship_standings(results, races, season)
    standing_map = {x["name"].casefold(): x for x in standings["drivers"]}
    ca = standing_map.get(ak, {"points": 0})
    cb = standing_map.get(bk, {"points": 0})

    recent = last_n(race, 5)
    overall_leader = a if race["a_wins"] > race["b_wins"] else b if race["b_wins"] > race["a_wins"] else None
    recent_leader = a if recent[a] > recent[b] else b if recent[b] > recent[a] else None
    trend = "balanced"
    if overall_leader and recent_leader and overall_leader != recent_leader:
        trend = "shifting"
    elif recent_leader:
        trend = "toward_a" if recent_leader == a else "toward_b"

    return {
        "a": a, "b": b, "meetings": len(race["meetings"]),
        "race": race, "qualifying": qualifying, "sprint": sprint,
        "last5_race": recent, "last5_qualifying": last_n(qualifying, 5),
        "last5_sprint": last_n(sprint, 5),
        "race_streak": streak(race), "qualifying_streak": streak(qualifying),
        "sprint_streak": streak(sprint),
        "close_races": len(close_races),
        "close_rate": (len(close_races) / len(race["meetings"]) * 100) if race["meetings"] else 0,
        "same_team_meetings": same_team,
        "cross_team_meetings": cross_team,
        "relationship": relationship,
        "activity": activity,
        "race_stats": {a: sa, b: sb},
        "poles": {a: pole_a, b: pole_b},
        "fastest_laps": {a: fl_a, b: fl_b},
        "dotd": {a: dotd_a, b: dotd_b},
        "championship": {
            a: int(ca.get("points", 0)), b: int(cb.get("points", 0)),
            "gap": abs(int(ca.get("points", 0)) - int(cb.get("points", 0))),
        },
        "trend": trend, "races": race["meetings"],
    }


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
    season_key = _season_key(season)
    scoring = get_scoring(season_key)
    races = [r for r in races if _season_key(r.get("season")) == season_key]
    race_ids = {str(r.get("race_id", "")) for r in races}
    results = [
        r for r in results
        if _season_key(r.get("season")) == season_key
        and str(r.get("race_id", "")) in race_ids
    ]
    race_map = {str(r["race_id"]): r for r in races}
    drivers: dict[str, dict[str, Any]] = {}
    teams: dict[str, dict[str, Any]] = {}

    def ensure(driver, team=""):
        d = drivers.setdefault(driver.casefold(), {
            "name": driver, "points": 0, "wins": 0, "podiums": 0,
            "sprint_wins": 0, "finishes": {}, "starts": 0,
        })
        if team:
            teams.setdefault(team.casefold(), {
                "name": team, "points": 0, "wins": 0, "podiums": 0,
                "sprint_wins": 0, "finishes": {}, "starts": 0,
            })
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
        if pos is not None and pos > 0 and is_classified(row):
            d["starts"] += 1
            d["finishes"][pos] = d["finishes"].get(pos, 0) + 1
            d["wins"] += pos == 1
            d["podiums"] += pos <= 3
        if team:
            t = teams[team.casefold()]
            t["points"] += pts
            if pos is not None and pos > 0 and is_classified(row):
                t["starts"] += 1
                t["finishes"][pos] = t["finishes"].get(pos, 0) + 1
                t["wins"] += pos == 1
                t["podiums"] += pos <= 3

    race_keys = {
        (str(r.get("round", "")), str(r.get("division", "")).strip().casefold())
        for r in races
    }
    guild_ids = {
        str(r.get("guild_id", ""))
        for r in races
        if r.get("guild_id")
    }

    for guild_id in guild_ids:
        for session in get_sessions(guild_id, "SPRINT"):
            if _season_key(session.get("season")) != season_key:
                continue
            session_key = (
                str(session.get("round", "")),
                str(session.get("division", "")).strip().casefold(),
            )
            if session_key not in race_keys:
                continue
            for row in get_session_results(session["session_id"]):
                driver = str(row.get("driver", "")).strip()
                team = str(row.get("team", "")).strip()
                pos = _int(row.get("pos"))
                status = str(row.get("status", "")).strip().upper()
                if not driver:
                    continue
                d = ensure(driver, team)
                pts = 0 if status in {"DNF", "DNS", "DSQ", "DQ", "DISQUALIFIED"} else points_for_position(pos, scoring["sprint_points"])
                d["points"] += pts
                if pos == 1 and status not in {"DNF", "DNS", "DSQ", "DQ", "DISQUALIFIED"}:
                    d["sprint_wins"] += 1
                if team:
                    teams[team.casefold()]["points"] += pts
                    if pos == 1 and status not in {"DNF", "DNS", "DSQ", "DQ", "DISQUALIFIED"}:
                        teams[team.casefold()]["sprint_wins"] += 1

        # Pole is derived exactly once from P1 of Qualification.
        for session in get_sessions(guild_id, "QUALIFICATION"):
            if _season_key(session.get("season")) != season_key:
                continue
            session_key = (
                str(session.get("round", "")),
                str(session.get("division", "")).strip().casefold(),
            )
            if session_key not in race_keys:
                continue
            pole_row = next(
                (
                    row for row in get_session_results(session["session_id"])
                    if _int(row.get("pos")) == 1
                    and str(row.get("status", "")).strip().upper() not in {"DNF", "DNS", "DSQ", "DQ", "DISQUALIFIED"}
                ),
                None,
            )
            if not pole_row:
                continue
            pole_driver = str(pole_row.get("driver", "")).strip()
            pole_team = str(pole_row.get("team", "")).strip()
            if not pole_driver:
                continue
            d = ensure(pole_driver, pole_team)
            d["points"] += int(scoring["pole_bonus"])
            if pole_team:
                teams[pole_team.casefold()]["points"] += int(scoring["pole_bonus"])

    # Apply explicit team championship penalties per division represented
    # by the filtered race set. Driver championship points remain untouched.
    divisions = {
        str(r.get("division", "")).strip().casefold()
        for r in races
        if str(r.get("division", "")).strip()
    }
    for division in divisions:
        for team_key, penalty in TEAM_CHAMPIONSHIP_PENALTIES.get(division, {}).items():
            team = teams.get(team_key)
            if team:
                team["points"] += int(penalty)

    def sort_key(item):
        finish_key = tuple(-item["finishes"].get(pos, 0) for pos in range(1, 51))
        return (-item["points"], finish_key, -item["starts"], item["name"].casefold())

    return {
        "drivers": sorted(drivers.values(), key=sort_key),
        "teams": sorted(teams.values(), key=sort_key),
        "scoring": scoring,
    }


def market_value_scores(
    results: list[dict[str, Any]],
    races: list[dict[str, Any]],
    season: int | str,
) -> tuple[dict[str, float], dict[str, float]]:
    """Return Market Value Performance and decayed Achievement scores.

    Performance remains the driver's current Championship total. Achievement
    starts from +5/+3/+1 podium and +1 DOTD scoring, then applies the
    round-based decay schedule below.
    """
    standings = championship_standings(results, races, season)
    performance = {
        _key(row["name"]): float(row["points"])
        for row in standings["drivers"]
    }
    achievement: dict[str, float] = defaultdict(float)
    ordered = sorted(
        races,
        key=lambda r: (_int(r.get("round")) if _int(r.get("round")) is not None else 9999, str(r.get("round"))),
    )

    # Achievement value decays by completed season round, not by raw race rows.
    # Premio and Zwei can share a round, so both divisions age together.
    round_keys: list[str] = []
    seen_rounds: set[str] = set()
    for race in ordered:
        round_key = str(race.get("round", "")).strip()
        if round_key not in seen_rounds:
            seen_rounds.add(round_key)
            round_keys.append(round_key)
    round_index = {round_key: index for index, round_key in enumerate(round_keys)}
    latest_round_index = len(round_keys) - 1

    def achievement_decay(age: int) -> float:
        if age <= 2:
            return 1.0
        if age <= 4:
            return 0.75
        if age <= 6:
            return 0.50
        if age <= 8:
            return 0.25
        return 0.0

    achievement_base = {1: 5.0, 2: 3.0, 3: 1.0}

    for race in ordered:
        race_id = str(race.get("race_id", ""))
        round_key = str(race.get("round", "")).strip()
        race_index = round_index.get(round_key, latest_round_index)
        age = max(0, latest_round_index - race_index)
        decay = achievement_decay(age)

        if decay <= 0:
            continue

        for row in results:
            if str(row.get("race_id", "")) != race_id:
                continue
            driver = str(row.get("driver", "")).strip()
            pos = _int(row.get("pos"))
            if not driver or pos not in (1, 2, 3) or not is_classified(row):
                continue
            achievement[_key(driver)] += achievement_base[pos] * decay

        dotd = str(race.get("driver_of_the_day", "")).strip()
        if dotd:
            achievement[_key(dotd)] += 1.0 * decay

    return performance, dict(achievement)


def market_value_adjustments(
    results: list[dict[str, Any]],
    races: list[dict[str, Any]],
    season: int | str,
) -> dict[str, float]:
    """Return bounded negative MV-score adjustments from recent race form.

    The six-factor sheet weights stay intact. This modifier handles the
    downward-only signals that cannot be represented by cumulative points:
    recent-form/consistency deterioration, repeated DNF, and championship
    rank loss. A single bad race gets a grace period.
    """
    season_key = _season_key(season)
    season_races = [r for r in races if _season_key(r.get("season")) == season_key]
    season_ids = {str(r.get("race_id", "")) for r in season_races}
    season_results = [
        r for r in results
        if _season_key(r.get("season")) == season_key
        and str(r.get("race_id", "")) in season_ids
    ]
    ordered = sorted(
        season_races,
        key=lambda r: (_int(r.get("round")) if _int(r.get("round")) is not None else 9999, str(r.get("round"))),
    )
    if not ordered:
        return {}

    adjustments: dict[str, float] = defaultdict(float)
    latest_round = str(ordered[-1].get("round", "")).strip()
    current_races = [r for r in ordered if str(r.get("round", "")).strip() == latest_round]
    current_ids = {str(r.get("race_id", "")) for r in current_races}
    current_results = [r for r in season_results if str(r.get("race_id", "")) in current_ids]
    current_names = {_key(r.get("driver", "")) for r in current_results if str(r.get("driver", "")).strip()}
    if not current_names:
        return {}

    current_standings = championship_standings(season_results, ordered, season)["drivers"]
    current_rank = {str(row["name"]).casefold(): i + 1 for i, row in enumerate(current_standings)}

    # Premio and Zwei share a round. The pre-update snapshot must therefore
    # exclude the entire latest round, not whichever division happens to sort last.
    before_races = [r for r in ordered if str(r.get("round", "")).strip() != latest_round]
    before_ids = {str(r.get("race_id", "")) for r in before_races}
    before_results = [r for r in season_results if str(r.get("race_id", "")) in before_ids]
    before_rank_rows = championship_standings(before_results, before_races, season)["drivers"]
    before_rank = {str(row["name"]).casefold(): i + 1 for i, row in enumerate(before_rank_rows)}

    for name_key in current_names:
        rows = [
            r for r in results
            if _key(r.get("driver", "")) == name_key
            and str(r.get("race_id", "")) in {str(x.get("race_id", "")) for x in ordered}
        ]
        rows.sort(key=lambda r: _int(r.get("round")) if _int(r.get("round")) is not None else 9999)
        dnf_rows = [r for r in rows[-3:] if str(r.get("status", "")).strip().upper() == "DNF"]
        # One isolated DNF is the grace-period case; repeated DNF starts the penalty.
        if len(dnf_rows) >= 2:
            adjustments[name_key] -= min(1.5, 0.75 * (len(dnf_rows) - 1))

        if len(rows) >= 6:
            previous = [_int(r.get("pos")) for r in rows[-6:-3]]
            recent = [_int(r.get("pos")) for r in rows[-3:]]
            previous = [p for p in previous if p is not None and p > 0]
            recent = [p for p in recent if p is not None and p > 0]
            if len(previous) >= 2 and len(recent) >= 2:
                previous_avg = sum(previous) / len(previous)
                recent_avg = sum(recent) / len(recent)
                deterioration = recent_avg - previous_avg
                if deterioration >= 2:
                    adjustments[name_key] -= min(2.5, deterioration * 0.5)

        old = before_rank.get(name_key)
        new = current_rank.get(name_key)
        if old is not None and new is not None and new - old >= 2:
            adjustments[name_key] -= min(2.0, (new - old) * 0.5)

    return {key: value for key, value in adjustments.items() if value < 0}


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
        "wins": "wins record",
        "podiums": "podiums record",
        "fastest_laps": "fastest lap record",
        "dotd": "Driver of the Day record",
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
    target_race = ordered[target_idx]
    season = _season_key(target_race.get("season"))
    before_rank = championship_standings(before, before_races, season)
    current_rank = championship_standings(current, ordered[:target_idx + 1], season)
    before_driver = {x["name"].casefold(): x for x in before_rank["drivers"]}
    latest_names = {
        str(r.get("driver", "")).strip().casefold()
        for r in results
        if r.get("race_id") == race_id and r.get("driver")
    }
    events = []
    for item in current_rank["drivers"]:
        if item["name"].casefold() not in latest_names:
            continue
        prev = before_driver.get(item["name"].casefold(), {})
        # Only emit a record/milestone if the latest race crosses a concrete threshold.
        current_stats = enrich_driver_stats(driver_stats(current, item["name"]), ordered[:target_idx + 1])
        previous_stats = enrich_driver_stats(driver_stats(before, item["name"]), before_races)
        for field, label, thresholds in (
            ("wins", "wins", (1, 5, 10, 25, 50)),
            ("podiums", "podiums", (1, 5, 10, 25, 50)),
            ("starts", "starts", (1, 5, 10, 25, 50)),
            ("fastest_laps", "fastest laps", (1, 5, 10, 25, 50)),
            ("dotd", "Driver of the Day", (1, 5, 10, 25, 50)),
        ):
            old = int(previous_stats.get(field, prev.get(field, 0)) or 0)
            new = int(current_stats.get(field, item.get(field, 0)) or 0)
            crossed = [t for t in thresholds if old < t <= new]
            for threshold in crossed:
                events.append({
                    "type": "milestone",
                    "name": item["name"],
                    "label": f"{threshold} {label}",
                    "value": new,
                })
    return events


def race_rivalry_events(results: list[dict[str, Any]], races: list[dict[str, Any]], race_id: str) -> list[dict[str, Any]]:
    """Return evidence-backed rivalry moments from one race."""
    rows = [r for r in results if str(r.get("race_id", "")) == str(race_id)]
    valid = [r for r in rows if _int(r.get("pos")) is not None and str(r.get("driver", "")).strip()]
    events = []
    for i, left in enumerate(valid):
        for right in valid[i + 1:]:
            lp, rp = _int(left.get("pos")), _int(right.get("pos"))
            if lp is None or rp is None or abs(lp - rp) > 1:
                continue
            a, b = str(left["driver"]).strip(), str(right["driver"]).strip()
            meetings = 0
            for race in races:
                rid = str(race.get("race_id", ""))
                pair = [r for r in results if str(r.get("race_id", "")) == rid and _key(r.get("driver", "")) in {_key(a), _key(b)}]
                names = {_key(r.get("driver", "")) for r in pair}
                if {_key(a), _key(b)} <= names:
                    ar = next((r for r in pair if _key(r.get("driver", "")) == _key(a)), None)
                    br = next((r for r in pair if _key(r.get("driver", "")) == _key(b)), None)
                    if _int(ar.get("pos")) is not None and _int(br.get("pos")) is not None:
                        meetings += 1
            if meetings >= 3:
                events.append({"type": "rivalry", "name": f"{a} vs {b}", "label": f"close finish P{lp}–P{rp} • {meetings} race meetings"})
    return events
