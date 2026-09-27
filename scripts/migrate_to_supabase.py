#!/usr/bin/env python3
"""VreeoBot Google Sheets -> Supabase migration runner.

Default mode is DRY RUN. Use --apply only from a controlled environment with
the same Google credentials/config used by VreeoBot and a Supabase service-role key.
The runner is intentionally one-way: it only reads Google Sheets and upserts Supabase.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from collections import Counter
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import sheets
from race_results_data import RACE_META_HEADER, RACE_RESULTS_HEADER
from race_sessions_data import SESSION_META_HEADER, SESSION_RESULTS_HEADER
from championship_data import SCORING_HEADER
from premium_data import HISTORY_HEADER, AUDIT_HEADER, ARCHIVE_HEADER, HALL_HEADER
from paddock_data import PADDOCK_CONFIG_HEADER, PADDOCK_CHANNEL_HEADER, PADDOCK_STORY_HEADER, SPY_STATE_HEADER
from config import (
    ABSEN_SHEET_NAME, CONFIG_SHEET_NAME, AUTOREACT_SHEET_NAME, CALENDAR_SHEET_NAME,
    HIGHLIGHT_SHEET_NAME, LICENSE_SHEET_NAME, MARKET_SHEET_NAME,
    TICKET_CONFIG_SHEET_NAME, TICKET_CATEGORY_SHEET_NAME, TICKET_ROLE_SHEET_NAME,
    TICKET_LOG_SHEET_NAME, MEMBERS_SHEET_NAME, DEVELOPMENT_CONFIG_SHEET_NAME,
)


UUID_NAMESPACE = uuid.UUID("4a7c9f54-5db0-4c34-8b6d-f6b4b7f4f1d8")


def stable_uuid(kind: str, key: str) -> str:
    return str(uuid.uuid5(UUID_NAMESPACE, f"{kind}:{key.strip().casefold()}"))


def clean(value) -> str:
    return str(value or "").strip()


def num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def int_or_none(value):
    n = num(value)
    return int(n) if n is not None else None


def bool_value(value):
    return clean(value).upper() in {"TRUE", "1", "YES", "Y"}


def parse_jsonish(value, fallback=None):
    if value in (None, ""):
        return fallback
    try:
        return json.loads(value)
    except (TypeError, ValueError, json.JSONDecodeError):
        return fallback


def rows(ws, skip=1):
    return ws.get_all_values(value_render_option="UNFORMATTED_VALUE")[skip:]


class SupabaseREST:
    def __init__(self):
        self.url = clean(os.getenv("SUPABASE_URL")).rstrip("/")
        self.key = clean(os.getenv("SUPABASE_SERVICE_ROLE_KEY"))
        if not self.url or not self.key:
            raise RuntimeError("SUPABASE_URL dan SUPABASE_SERVICE_ROLE_KEY wajib di-set.")
        self.base = f"{self.url}/rest/v1"

    def upsert(self, table, data, conflict):
        if not data:
            return 0
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        req = Request(
            f"{self.base}/{table}?on_conflict={conflict}",
            data=payload,
            method="POST",
            headers={
                "apikey": self.key,
                "Authorization": f"Bearer {self.key}",
                "Content-Type": "application/json",
                "Prefer": "resolution=merge-duplicates,return=minimal",
            },
        )
        try:
            with urlopen(req, timeout=60) as response:
                response.read()
        except HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Supabase {table} HTTP {exc.code}: {body[:1000]}") from exc
        except URLError as exc:
            raise RuntimeError(f"Supabase {table} network error: {exc}") from exc
        return len(data)


def sheet_records(spreadsheet_id, sheet_name, skip=1):
    ws = sheets.get_client().open_by_key(spreadsheet_id).worksheet(sheet_name)
    return rows(ws, skip)


def source_snapshot():
    """Read all migration-relevant Sheets into memory once."""
    main_id = sheets.SPREADSHEET_ID
    dev_id = sheets.DEVELOPMENT_SPREADSHEET_ID
    members_id = sheets.MEMBERS_SPREADSHEET_ID
    license_id = sheets.LICENSE_SPREADSHEET_ID
    market_id = sheets.MARKET_SPREADSHEET_ID

    main = sheets.get_client().open_by_key(main_id)
    dev = sheets.get_development_spreadsheet()
    members = sheets.get_members_sheet()
    license_ws = sheets.get_license_sheet()
    market_ws = sheets.get_market_sheet()

    def main_rows(name, skip=1):
        return rows(main.worksheet(name), skip)

    snap = {
        "members": rows(members),
        "license": rows(license_ws, 2),
        "market": rows(market_ws, 6),
        "development_config": rows(dev.worksheet(DEVELOPMENT_CONFIG_SHEET_NAME)),
        "development_sheets": {},
        "main": {},
    }

    main_names = [
        ABSEN_SHEET_NAME, CONFIG_SHEET_NAME, AUTOREACT_SHEET_NAME,
        CALENDAR_SHEET_NAME, HIGHLIGHT_SHEET_NAME, TICKET_CONFIG_SHEET_NAME,
        TICKET_CATEGORY_SHEET_NAME, TICKET_ROLE_SHEET_NAME, TICKET_LOG_SHEET_NAME,
        "RaceMeta", "RaceResults", "RaceSessionMeta", "RaceSessionResults",
        "SeasonScoring", "RaceNewsLog", "RaceNewsQueue",
        "PaddockConfig", "PaddockChannels", "PaddockStories", "SpyState",
    ]
    for name in main_names:
        try:
            snap["main"][name] = main_rows(name)
        except Exception:
            snap["main"][name] = []

    for ws in dev.worksheets():
        try:
            snap["development_sheets"][ws.title] = ws.get_all_values(value_render_option="UNFORMATTED_VALUE")
        except Exception:
            snap["development_sheets"][ws.title] = []

    return snap


def build_payload(snapshot):
    members = []
    teams = {}
    drivers = {}
    guilds = {}
    seasons = {}
    season_ids = {}

    for row in snapshot["members"]:
        if len(row) < 7 or not clean(row[2]):
            continue
        discord_id = "".join(ch for ch in clean(row[0]) if ch.isdigit())
        member_id = clean(row[1])
        name = clean(row[2])
        team = clean(row[4])
        if team:
            key = team.casefold()
            teams.setdefault(key, {"id": stable_uuid("team", key), "team_key": key, "name": team, "active": clean(row[6]).casefold() != "inactive"})
        members.append({
            "discord_user_id": discord_id,
            "member_id": member_id,
            "name": name,
            "role": clean(row[3]),
            "team_name": team,
            "category": clean(row[5]),
            "status": clean(row[6]),
        })

    cfg_rows = snapshot["development_config"]
    current_season = int_or_none(cfg_rows[0][0]) if cfg_rows and cfg_rows[0] else 1
    for row in snapshot["development_config"]:
        if row and int_or_none(row[0]) is not None:
            s = int_or_none(row[0])
            sid = stable_uuid("season", str(s))
            seasons[s] = {"id": sid, "season_number": s}
            season_ids[s] = sid
    seasons.setdefault(current_season, {"id": stable_uuid("season", str(current_season)), "season_number": current_season})
    season_ids.setdefault(current_season, stable_uuid("season", str(current_season)))

    member_by_name = {m["name"].casefold(): m for m in members if m["name"]}
    team_by_name = {k: v for k, v in teams.items()}

    # Development sheets are the durable roster source. Store every non-support
    # driver/team sheet as a target; exact skill rows are retained in raw_snapshot.
    support = {DEVELOPMENT_CONFIG_SHEET_NAME.casefold(), "leaderboard", "developmenthistory", "developmentauditlog", "seasonarchive", "halloffame"}
    for title, raw in snapshot["development_sheets"].items():
        key = title.strip().casefold()
        if key in support or not raw:
            continue
        target_type = "team"
        if key in member_by_name:
            target_type = "driver"
        if target_type == "team":
            teams.setdefault(key, {"id": stable_uuid("team", key), "team_key": key, "name": title.strip(), "active": True})

    for name, member in member_by_name.items():
        team = clean(member.get("team"))
        team_id = team_by_name.get(team.casefold(), {}).get("id") if team else None
        drivers[name] = {
            "id": stable_uuid("driver", name),
            "driver_key": name,
            "current_name": member["name"],
            "discord_user_id": member["discord_user_id"] or None,
            "team_id": team_id,
            "division": None,
            "active": clean(member["status"]).casefold() not in {"inactive", "retired"},
        }

    # Infer current division from the same roster algorithm the bot uses.
    for division in ("premio", "zwei"):
        roster = sheets.get_race_roster(division)
        for driver_name in roster.get("drivers", []):
            d = drivers.get(driver_name.casefold())
            if d:
                d["division"] = division.title()

    # Guild IDs are collected from every operational table that carries one.
    guild_ids = set()
    for table_rows in snapshot["main"].values():
        for row in table_rows:
            if row and clean(row[0]) and clean(row[0]).isdigit():
                # Not every first column is a guild ID; only add when a table's
                # documented first column is Guild ID.
                guild_ids.add(clean(row[0]))
    for m in members:
        # Members spreadsheet is not guild-scoped; do not fabricate guild links.
        pass

    races = []
    race_results = []
    for row in snapshot["main"].get("RaceMeta", []):
        if len(row) < 13 or not clean(row[0]):
            continue
        season = int_or_none(row[14]) if len(row) > 14 else current_season
        sid = season_ids.setdefault(season, stable_uuid("season", str(season)))
        gid = clean(row[1])
        guilds.setdefault(gid, {"guild_id": gid, "name": None})
        division = clean(row[12]) if len(row) > 12 else ""
        races.append({
            "race_id": clean(row[0]), "guild_id": gid, "season_id": sid,
            "round": int_or_none(row[2]) or 0, "circuit": clean(row[3]), "division": division,
            "fastest_lap_driver_id": stable_uuid("driver", clean(row[4])) if clean(row[4]) else None,
            "fastest_lap_time": clean(row[5]), "pole_driver_id": stable_uuid("driver", clean(row[6])) if clean(row[6]) else None,
            "pole_time": clean(row[7]), "driver_of_the_day_id": stable_uuid("driver", clean(row[8])) if clean(row[8]) else None,
            "source_filename": clean(row[9]), "import_hash": clean(row[10]), "imported_at": clean(row[11]) or None,
        })

    for row in snapshot["main"].get("RaceResults", []):
        if len(row) < 15 or not clean(row[0]):
            continue
        season = int_or_none(row[15]) if len(row) > 15 else current_season
        sid = season_ids.setdefault(season, stable_uuid("season", str(season)))
        driver = clean(row[6])
        team = clean(row[7])
        team_id = team_by_name.get(team.casefold(), {}).get("id") if team else None
        race_results.append({
            "race_id": clean(row[0]), "guild_id": clean(row[1]), "season_id": sid,
            "round": int_or_none(row[2]) or 0, "circuit": clean(row[3]), "pos": int_or_none(row[4]),
            "driver_number": clean(row[5]), "driver_id": stable_uuid("driver", driver) if driver else None,
            "driver_name": driver, "team_id": team_id, "team_name": team,
            "grid": int_or_none(row[8]), "time": clean(row[9]), "gap": clean(row[10]),
            "status": clean(row[11]) or "FINISHED", "tyres": clean(row[12]),
            "division": clean(row[13]) if len(row) > 13 else "",
            "driver_key": driver.casefold(),
        })

    sessions = []
    session_results = []
    for row in snapshot["main"].get("RaceSessionMeta", []):
        if len(row) < 14 or not clean(row[0]):
            continue
        season = int_or_none(row[13]) or current_season
        sid = season_ids.setdefault(season, stable_uuid("season", str(season)))
        gid = clean(row[1])
        guilds.setdefault(gid, {"guild_id": gid, "name": None})
        sessions.append({
            "session_id": clean(row[0]), "guild_id": gid, "season_id": sid,
            "round": int_or_none(row[2]) or 0, "circuit": clean(row[3]),
            "session_type": clean(row[4]), "division": clean(row[5]),
            "fastest_lap_driver_id": stable_uuid("driver", clean(row[6])) if clean(row[6]) else None,
            "fastest_lap_time": clean(row[7]),
            "pole_driver_id": stable_uuid("driver", clean(row[8])) if clean(row[8]) else None,
            "pole_time": clean(row[9]), "source_filename": clean(row[10]),
            "import_hash": clean(row[11]), "imported_at": clean(row[12]) or None,
        })
    for row in snapshot["main"].get("RaceSessionResults", []):
        if len(row) < 15 or not clean(row[0]):
            continue
        season = int_or_none(row[15]) or current_season
        sid = season_ids.setdefault(season, stable_uuid("season", str(season)))
        driver = clean(row[8]); team = clean(row[9])
        session_results.append({
            "session_id": clean(row[0]), "guild_id": clean(row[1]), "season_id": sid,
            "round": int_or_none(row[2]) or 0, "circuit": clean(row[3]),
            "session_type": clean(row[4]), "division": clean(row[5]),
            "pos": int_or_none(row[6]), "driver_number": clean(row[7]),
            "driver_id": stable_uuid("driver", driver) if driver else None,
            "driver_name": driver, "driver_key": driver.casefold(),
            "team_id": team_by_name.get(team.casefold(), {}).get("id") if team else None,
            "team_name": team, "grid": int_or_none(row[10]), "time": clean(row[11]),
            "gap": clean(row[12]), "status": clean(row[13]), "tyres": clean(row[14]),
        })

    payload = {
        "guilds": list(guilds.values()),
        "seasons": list(seasons.values()),
        "members": members,
        "teams": list(teams.values()),
        "drivers": list(drivers.values()),
        "races": races,
        "race_results": race_results,
        "sessions": sessions,
        "session_results": session_results,
        "raw_counts": {
            "members": len(snapshot["members"]),
            "dev_sheets": len(snapshot["development_sheets"]),
            "race_meta": len(snapshot["main"].get("RaceMeta", [])),
            "race_results": len(snapshot["main"].get("RaceResults", [])),
            "session_meta": len(snapshot["main"].get("RaceSessionMeta", [])),
            "session_results": len(snapshot["main"].get("RaceSessionResults", [])),
            "market_rows": len(snapshot["market"]),
            "license_rows": len(snapshot["license"]),
        },
    }
    return payload


def validate(payload):
    errors = []
    counts = Counter()
    for key, items in payload.items():
        if isinstance(items, list):
            counts[key] = len(items)
    member_ids = [x["discord_user_id"] for x in payload["members"] if x["discord_user_id"]]
    if len(member_ids) != len(set(member_ids)):
        errors.append("Members memiliki duplicate Discord User ID.")
    race_ids = [x["race_id"] for x in payload["races"]]
    if len(race_ids) != len(set(race_ids)):
        errors.append("RaceMeta memiliki duplicate Race ID.")
    session_meta = payload["raw_counts"]["session_meta"]
    if session_meta and not payload["sessions"]:
        errors.append("SessionMeta terbaca tetapi session transform menghasilkan 0 record.")
    for r in payload["race_results"]:
        if r["race_id"] not in set(race_ids):
            errors.append(f"RaceResults orphan Race ID: {r['race_id']}")
            break
    return errors, counts


def write_core(sb, payload):
    order = [
        ("seasons", "id"),
        ("guilds", "guild_id"),
        ("members", "discord_user_id"),
        ("teams", "id"),
        ("drivers", "id"),
        ("races", "race_id"),
        ("race_results", "race_id,driver_key"),
        ("sessions", "session_id"),
        ("session_results", "session_id,driver_key"),
    ]
    total = 0
    for table, conflict in order:
        n = sb.upsert(table, payload[table], conflict)
        print(f"[APPLY] {table}: {n}")
        total += n
    return total


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="Write transformed core data to Supabase.")
    parser.add_argument("--snapshot", help="Write source snapshot/transform report to this JSON path.")
    args = parser.parse_args()

    print("Reading Google Sheets...")
    snapshot = source_snapshot()
    payload = build_payload(snapshot)
    errors, counts = validate(payload)

    print(json.dumps({"raw_counts": payload["raw_counts"], "target_counts": counts, "errors": errors}, indent=2, ensure_ascii=False))
    if args.snapshot:
        with open(args.snapshot, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        print(f"Snapshot written: {args.snapshot}")

    if errors:
        raise SystemExit("Migration validation failed; no Supabase writes performed.")

    if not args.apply:
        print("DRY RUN: no Supabase writes.")
        return

    sb = SupabaseREST()
    write_core(sb, payload)
    print("Core migration batch completed.")


if __name__ == "__main__":
    main()
