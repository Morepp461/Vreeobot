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

# Allow the runner to import VreeoBot modules from the repository root.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from collections import Counter
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import sheets
from race_results_data import RACE_META_HEADER, RACE_RESULTS_HEADER
from race_sessions_data import SESSION_META_HEADER, SESSION_RESULTS_HEADER
from championship_data import SCORING_HEADER
from premium_data import (
    HISTORY_SHEET, AUDIT_SHEET, ARCHIVE_SHEET, HALL_SHEET,
    HISTORY_HEADER, AUDIT_HEADER, ARCHIVE_HEADER, HALL_HEADER,
)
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


def _excel_datetime(value):
    """Convert Google Sheets unformatted Excel serial dates to ISO timestamps."""
    n = num(value)
    if n is None or not 20000 <= n <= 100000:
        return None
    return (datetime(1899, 12, 30) + timedelta(days=n)).isoformat()


def timestamp_value(value):
    if value in (None, ""):
        return None
    converted = _excel_datetime(value)
    return converted if converted is not None else clean(value)


def date_value(value):
    if value in (None, ""):
        return None
    n = num(value)
    if n is not None and 20000 <= n <= 100000:
        return (datetime(1899, 12, 30) + timedelta(days=int(n))).date().isoformat()
    return clean(value)


def time_value(value):
    if value in (None, ""):
        return None
    n = num(value)
    if n is not None and 0 <= n < 1:
        seconds = round(n * 86400) % 86400
        return (datetime(2000, 1, 1) + timedelta(seconds=seconds)).time().isoformat()
    return clean(value)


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

    def count(self, table):
        req = Request(f"{self.base}/{table}?select=*", method="GET",
                      headers={"apikey": self.key, "Authorization": f"Bearer {self.key}"})
        try:
            with urlopen(req, timeout=60) as response:
                return len(json.loads(response.read().decode("utf-8")))
        except (HTTPError, URLError, ValueError) as exc:
            raise RuntimeError(f"Supabase {table} count failed: {exc}") from exc

    def rows(self, table):
        req = Request(self.base + '/' + table + '?select=*', method='GET', headers={'apikey': self.key, 'Authorization': 'Bearer ' + self.key})
        try:
            with urlopen(req, timeout=60) as response:
                return json.loads(response.read().decode('utf-8'))
        except (HTTPError, URLError, ValueError) as exc:
            raise RuntimeError(f'Supabase {table} read failed: {exc}') from exc

    def insert(self, table, data):
        if not data:
            return 0
        total = 0
        for start in range(0, len(data), 250):
            chunk = data[start:start + 250]
            req = Request(self.base + '/' + table, data=json.dumps(chunk, ensure_ascii=False).encode('utf-8'), method='POST', headers={'apikey': self.key, 'Authorization': 'Bearer ' + self.key, 'Content-Type': 'application/json', 'Prefer': 'return=minimal'})
            try:
                with urlopen(req, timeout=60) as response:
                    response.read()
            except HTTPError as exc:
                body = exc.read().decode('utf-8', errors='replace')
                raise RuntimeError(f'Supabase {table} HTTP {exc.code}: {body[:1000]}') from exc
            except URLError as exc:
                raise RuntimeError(f'Supabase {table} network error: {exc}') from exc
            total += len(chunk)
        return total

    def upsert(self, table, data, conflict):
        if not data:
            return 0
        total = 0
        for start in range(0, len(data), 250):
            chunk = data[start:start + 250]
            payload = json.dumps(chunk, ensure_ascii=False).encode("utf-8")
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
            total += len(chunk)
        return total


def sheet_records(spreadsheet_id, sheet_name, skip=1):
    ws = sheets.get_client().open_by_key(spreadsheet_id).worksheet(sheet_name)
    return rows(ws, skip)


def _batch_values(spreadsheet, sheet_names):
    """Fetch many worksheets with one Sheets API values.batchGet request."""
    titles = {ws.title for ws in spreadsheet.worksheets()}
    names = [name for name in sheet_names if name in titles]
    if not names:
        return {}
    ranges = ["'" + name.replace("'", "''") + "'!A:ZZ" for name in names]
    response = spreadsheet.values_batch_get(
        ranges,
        params={"valueRenderOption": "UNFORMATTED_VALUE"},
    )
    result = {}
    for name, value_range in zip(names, response.get("valueRanges", [])):
        result[name] = value_range.get("values", [])
    for name in names:
        result.setdefault(name, [])
    return result


def source_snapshot():
    """Read all migration-relevant Sheets with batched API calls."""
    main_id = sheets.SPREADSHEET_ID
    dev_id = sheets.DEVELOPMENT_SPREADSHEET_ID
    members_id = sheets.MEMBERS_SPREADSHEET_ID
    license_id = sheets.LICENSE_SPREADSHEET_ID
    market_id = sheets.MARKET_SPREADSHEET_ID

    client = sheets.get_client()
    main = client.open_by_key(main_id)
    dev = client.open_by_key(dev_id)
    members_book = client.open_by_key(members_id)
    license_book = client.open_by_key(license_id)
    market_book = client.open_by_key(market_id)

    main_names = [
        ABSEN_SHEET_NAME, CONFIG_SHEET_NAME, AUTOREACT_SHEET_NAME,
        CALENDAR_SHEET_NAME, HIGHLIGHT_SHEET_NAME, TICKET_CONFIG_SHEET_NAME,
        TICKET_CATEGORY_SHEET_NAME, TICKET_ROLE_SHEET_NAME, TICKET_LOG_SHEET_NAME,
        DEVELOPMENT_CONFIG_SHEET_NAME, "RaceMeta", "RaceResults",
        "RaceSessionMeta", "RaceSessionResults", "SeasonScoring",
        "RaceNewsLog", "RaceNewsQueue", "PaddockConfig", "PaddockChannels",
        "PaddockStories", "SpyState",
    ]
    main_values = _batch_values(main, main_names)
    dev_values = _batch_values(dev, [ws.title for ws in dev.worksheets()])
    member_values = _batch_values(members_book, [MEMBERS_SHEET_NAME])
    license_values = _batch_values(license_book, [LICENSE_SHEET_NAME])
    market_values = _batch_values(market_book, [MARKET_SHEET_NAME])

    snap = {
        "members": member_values.get(MEMBERS_SHEET_NAME, []),
        "license": license_values.get(LICENSE_SHEET_NAME, [])[2:],
        "market": market_values.get(MARKET_SHEET_NAME, [])[6:],
        "development_config": main_values.get(DEVELOPMENT_CONFIG_SHEET_NAME, [])[1:],
        "development_sheets": dev_values,
        "main": {},
        "raw_sources": [],
    }

    for name in main_names:
        values = main_values.get(name, [])
        snap["main"][name] = values[1:]
        snap["raw_sources"].append(("main", name, values))

    for name, values in dev_values.items():
        snap["raw_sources"].append(("development", name, values))

    snap["raw_sources"].extend([
        ("members", MEMBERS_SHEET_NAME, member_values.get(MEMBERS_SHEET_NAME, [])),
        ("license", LICENSE_SHEET_NAME, license_values.get(LICENSE_SHEET_NAME, [])),
        ("market", MARKET_SHEET_NAME, market_values.get(MARKET_SHEET_NAME, [])),
    ])

    return snap



def row_dict(row, headers):
    return {str(h).strip().casefold(): (row[i] if i < len(row) else "") for i,h in enumerate(headers)}

def pick(d,*names):
    for name in names:
        v=d.get(str(name).strip().casefold())
        if v not in (None,""): return v
    return ""

def _season_id(season_ids, season, current):
    s=int_or_none(season) or current
    return s, season_ids.setdefault(s,stable_uuid("season",str(s)))

def build_extended_payload(snapshot,payload):
    seasons={int(x["season_number"]):x["id"] for x in payload["seasons"]}
    current=max(seasons) if seasons else 1
    members={x["name"].casefold():x for x in payload["members"] if x.get("name")}
    drivers={x["driver_key"].casefold():x for x in payload["drivers"]}
    def main_rows(name,headers):
        return [row_dict(r,headers) for r in snapshot["main"].get(name,[]) if any(clean(v) for v in r)]
    def dev_rows(name,headers):
        return [row_dict(r,headers) for r in snapshot["development_sheets"].get(name,[])[1:] if any(clean(v) for v in r)]

    payload["absences"]=[]
    for d in main_rows(ABSEN_SHEET_NAME,["Guild ID","Absen Day","Tanggal","Waktu","Nickname","Username","User ID","Role"]):
        payload["absences"].append({"guild_id":clean(pick(d,"Guild ID")),"absen_day":clean(pick(d,"Absen Day")),"attendance_date":date_value(pick(d,"Tanggal")),
            "attendance_time":time_value(pick(d,"Waktu")),"nickname":clean(pick(d,"Nickname")),"username":clean(pick(d,"Username")),
            "discord_user_id":clean(pick(d,"User ID")),"role_name":clean(pick(d,"Role"))})

    payload["guild_configs"]=[]
    for d in main_rows(CONFIG_SHEET_NAME,["Guild ID","Absen Channel ID","Target Role ID","Reminder Hour","Reminder Minute","Reminder Enabled","Absen Message","Current Round","Highlight Channel ID","Onboarding Enabled","Onboarding Message"]):
        gid=clean(pick(d,"Guild ID"))
        if gid: payload["guild_configs"].append({"guild_id":gid,"absen_channel_id":clean(pick(d,"Absen Channel ID")),"target_role_id":clean(pick(d,"Target Role ID")),
            "reminder_hour":int_or_none(pick(d,"Reminder Hour")),"reminder_minute":int_or_none(pick(d,"Reminder Minute")),"reminder_enabled":bool_value(pick(d,"Reminder Enabled")),
            "absen_message":clean(pick(d,"Absen Message")),"current_round":int_or_none(pick(d,"Current Round")),"highlight_channel_id":clean(pick(d,"Highlight Channel ID")),
            "onboarding_enabled":bool_value(pick(d,"Onboarding Enabled")),"onboarding_message":clean(pick(d,"Onboarding Message"))})

    payload["autoreact_configs"]=[{"guild_id":clean(pick(d,"Guild ID")),"channel_id":clean(pick(d,"Channel ID")),
        "emojis":[x for x in clean(pick(d,"Emojis")).split("|") if x]} for d in main_rows(AUTOREACT_SHEET_NAME,["Guild ID","Channel ID","Emojis"])
        if clean(pick(d,"Guild ID")) and clean(pick(d,"Channel ID"))]
    payload["calendar"]=[{"guild_id":clean(pick(d,"Guild ID")),"round":int_or_none(pick(d,"Round")) or 0,"circuit":clean(pick(d,"Circuit"))}
        for d in main_rows(CALENDAR_SHEET_NAME,["Guild ID","Round","Circuit"]) if clean(pick(d,"Guild ID"))]
    payload["highlight_configs"]=[{"guild_id":clean(pick(d,"Guild ID")),"channel_id":clean(pick(d,"Channel ID")),"threshold":int_or_none(pick(d,"Threshold")) or 0}
        for d in main_rows(HIGHLIGHT_SHEET_NAME,["Guild ID","Channel ID","Threshold"]) if clean(pick(d,"Guild ID"))]

    payload["ticket_configs"]=[{"guild_id":clean(pick(d,"Guild ID")),"ticket_channel_id":clean(pick(d,"Ticket Channel ID"))}
        for d in main_rows(TICKET_CONFIG_SHEET_NAME,["Guild ID","Ticket Channel ID"]) if clean(pick(d,"Guild ID"))]
    payload["ticket_categories"]=[{"guild_id":clean(pick(d,"Guild ID")),"category":clean(pick(d,"Category")),"emoji":clean(pick(d,"Emoji"))}
        for d in main_rows(TICKET_CATEGORY_SHEET_NAME,["Guild ID","Category","Emoji"]) if clean(pick(d,"Guild ID"))]
    payload["ticket_category_roles"]=[{"guild_id":clean(pick(d,"Guild ID")),"category":clean(pick(d,"Category")),"role_id":clean(pick(d,"Role ID"))}
        for d in main_rows(TICKET_ROLE_SHEET_NAME,["Guild ID","Category","Role ID"]) if clean(pick(d,"Guild ID"))]
    payload["ticket_logs"]=[{"guild_id":clean(pick(d,"Guild ID")),"thread_id":clean(pick(d,"Thread ID")),"category":clean(pick(d,"Category")),
        "opened_by_id":clean(pick(d,"Opened By ID")),"opened_by":clean(pick(d,"Opened By")),"opened_at":timestamp_value(pick(d,"Opened At")),
        "closed_by_id":clean(pick(d,"Closed By ID")),"closed_by":clean(pick(d,"Closed By")),"closed_at":timestamp_value(pick(d,"Closed At"))}
        for d in main_rows(TICKET_LOG_SHEET_NAME,["Guild ID","Thread ID","Category","Opened By ID","Opened By","Opened At","Closed By ID","Closed By","Closed At"])
        if clean(pick(d,"Guild ID"))]

    payload["guild_seasons"]=[]
    seen_gs=set()
    for race in payload["races"]:
        key=(race["guild_id"],race["season_id"])
        if key not in seen_gs:
            seen_gs.add(key)
            payload["guild_seasons"].append({"guild_id":race["guild_id"],"season_id":race["season_id"],"current_round":race["round"]})

    payload["market_rules"]=[]
    in_rules=False
    for r in snapshot["market"]:
        label=clean(r[0]) if r else ""
        if label.upper()=="SCORING RULES":
            in_rules=True
            continue
        if label.upper()=="MARKET VALUE OVERVIEW":
            break
        if in_rules and label:
            payload["market_rules"].append({"label":label,"description":clean(r[1] if len(r)>1 else ""),
                "sort_order":len(payload["market_rules"])+1})

    payload["season_scoring"]=[]
    for d in main_rows("SeasonScoring",SCORING_HEADER):
        _,sid=_season_id(seasons,pick(d,"Season"),current)
        payload["season_scoring"].append({"season_id":sid,"grand_prix_points":parse_jsonish(pick(d,"Grand Prix Points"),[]),
            "sprint_points":parse_jsonish(pick(d,"Sprint Points"),[]),"fastest_lap_bonus":int_or_none(pick(d,"Fastest Lap Bonus")) if pick(d,"Fastest Lap Bonus") not in (None,"") else 0,"pole_bonus":int_or_none(pick(d,"Pole Bonus")) if pick(d,"Pole Bonus") not in (None,"") else 2})

    payload["development_configs"]=[]
    for r in snapshot["development_config"]:
        d=row_dict(r,["Season","Balancing Open","Current Period","Team Cap","Driver Cap"]); _,sid=_season_id(seasons,pick(d,"Season"),current)
        payload["development_configs"].append({"season_id":sid,"balancing_open":bool_value(pick(d,"Balancing Open")),"current_period":int_or_none(pick(d,"Current Period")) or 0,
            "team_cap":num(pick(d,"Team Cap")) or 0,"driver_cap":num(pick(d,"Driver Cap")) or 0})

    payload["development_targets"]=[]
    payload["development_skills"]=[]
    support = {DEVELOPMENT_CONFIG_SHEET_NAME.casefold(),"leaderboard","developmenthistory","developmentauditlog","seasonarchive","halloffame"}
    for title,raw in snapshot["development_sheets"].items():
        key=title.strip().casefold()
        if key in support or not raw:
            continue
        member=members.get(key,{})
        target_type="driver" if key in members else "team"
        target_id=stable_uuid("development-target",f"{current}:{key}")
        overall=num(raw[4][11]) if len(raw)>=5 and len(raw[4])>11 else None
        dev_point=num(raw[2][4]) if len(raw)>2 and len(raw[2])>4 else 0
        used=num(raw[2][6]) if len(raw)>2 and len(raw[2])>6 else 0
        payload["development_targets"].append({
            "id":target_id,"season_id":seasons[current],"target_type":target_type,
            "target_key":key,"target_name":title.strip(),"division":None,
            "team_name":clean(member.get("team_name")) or (title.strip() if target_type=="team" else None),
            "dev_points":dev_point,"used_points":used,
            "overall_skill":overall,"raw_snapshot":{"sheet":title,"rows":raw}
        })
        if target_type=="driver":
            for source_row,row in enumerate(raw[4:12],start=5):
                if len(row)>=11 and clean(row[0]):
                    payload["development_skills"].append({
                        "target_id":target_id,"skill_name":clean(row[0]),
                        "category":None,"initial_value":num(row[1]),
                        "final_value":num(row[10]),"source_row":source_row
                    })

    payload["licenses"]=[]
    for r in snapshot["license"]:
        d=row_dict(r,["Nickname","Absen","Poster","Klasemen","WDC","Total Poin","Lisensi"]); drv=drivers.get(clean(pick(d,"Nickname")).casefold())
        if drv: payload["licenses"].append({"driver_id":drv["id"],"license_tier":clean(pick(d,"Lisensi")),"points":num(pick(d,"Total Poin")),"raw_snapshot":d})

    payload["market_profiles"]=[]
    for r in snapshot["market"]:
        if not r or not clean(r[0]) or clean(r[0]).upper()=="SCORING RULES" or clean(r[1] if len(r)>1 else "").casefold()!="driver": continue
        drv=drivers.get(clean(r[0]).casefold())
        if drv: payload["market_profiles"].append({"driver_id":drv["id"],"license_tier":clean(r[2] if len(r)>2 else ""),"contract":clean(r[3] if len(r)>3 else ""),
            "performance":num(r[4] if len(r)>4 else ""),"overall_skill":num(r[5] if len(r)>5 else ""),"achievement":num(r[6] if len(r)>6 else ""),
            "activity":num(r[7] if len(r)>7 else ""),"license_score":num(r[8] if len(r)>8 else ""),"contract_score":num(r[9] if len(r)>9 else ""),
            "mv_score":num(r[10] if len(r)>10 else ""),"market_value":num(r[11] if len(r)>11 else ""),"previous_market_value":num(r[12] if len(r)>12 else ""),
            "mv_change":num(r[13] if len(r)>13 else ""),"mv_adjustment":num(r[14] if len(r)>14 else "") or 0,"raw_snapshot":r})

    payload["development_history"]=[]
    for d in dev_rows(HISTORY_SHEET,HISTORY_HEADER):
        _,sid=_season_id(seasons,pick(d,"Season"),current)
        payload["development_history"].append({"season_id":sid,"period":int_or_none(pick(d,"Period")) or 0,"event_timestamp":timestamp_value(pick(d,"Timestamp")),
            "scope":clean(pick(d,"Scope")),"target":clean(pick(d,"Target")),"category":clean(pick(d,"Category")),"item":clean(pick(d,"Item")),
            "amount":num(pick(d,"Amount")),"before_value":num(pick(d,"Before")),"after_value":num(pick(d,"After")),"user_id":clean(pick(d,"User ID")),"user_name":clean(pick(d,"User"))})
    payload["development_audit_log"]=[{"event_timestamp":timestamp_value(pick(d,"Timestamp")),"action":clean(pick(d,"Action")),"actor_id":clean(pick(d,"Actor ID")),
        "actor_name":clean(pick(d,"Actor")),"scope":clean(pick(d,"Scope")),"target":clean(pick(d,"Target")),"details":{"raw":clean(pick(d,"Details"))}}
        for d in dev_rows(AUDIT_SHEET,AUDIT_HEADER)]
    payload["season_archive"]=[]
    for d in dev_rows(ARCHIVE_SHEET,ARCHIVE_HEADER):
        _,sid=_season_id(seasons,pick(d,"Season"),current)
        payload["season_archive"].append({"season_id":sid,"archived_at":timestamp_value(pick(d,"Archived At")),"record_type":clean(pick(d,"Type")),"rank":int_or_none(pick(d,"Rank")),
            "team_name":clean(pick(d,"Team")),"driver_name":clean(pick(d,"Driver")),"total_upgrade":num(pick(d,"Total Upgrade"))})
    payload["hall_of_fame"]=[]
    for d in dev_rows(HALL_SHEET,HALL_HEADER):
        _,sid=_season_id(seasons,pick(d,"Season"),current)
        payload["hall_of_fame"].append({"season_id":sid,"record_type":clean(pick(d,"Type")),"rank":int_or_none(pick(d,"Rank")),"team_name":clean(pick(d,"Team")),
            "driver_name":clean(pick(d,"Driver")),"total_upgrade":num(pick(d,"Total Upgrade")),"source":clean(pick(d,"Source")),"recorded_at":timestamp_value(pick(d,"Recorded At"))})

    payload["paddock_configs"]=[{"guild_id":clean(pick(d,"Guild ID")),"fia_channel_id":clean(pick(d,"FIA Channel ID")),"news_channel_id":clean(pick(d,"News Channel ID"))}
        for d in main_rows("PaddockConfig",PADDOCK_CONFIG_HEADER) if clean(pick(d,"Guild ID"))]
    payload["paddock_channels"]=[{"guild_id":clean(pick(d,"Guild ID")),"channel_id":clean(pick(d,"Channel ID")),"direction":clean(pick(d,"Direction")),"label":clean(pick(d,"Label")),"enabled":bool_value(pick(d,"Enabled"))}
        for d in main_rows("PaddockChannels",PADDOCK_CHANNEL_HEADER) if clean(pick(d,"Guild ID"))]
    payload["paddock_stories"]=[]
    for d in main_rows("PaddockStories",PADDOCK_STORY_HEADER):
        payload["paddock_stories"].append({"story_id":clean(pick(d,"Story ID")),"guild_id":clean(pick(d,"Guild ID")),"source_type":clean(pick(d,"Source Type")),
            "source_channel_id":clean(pick(d,"Source Channel ID")),"source_message_id":clean(pick(d,"Source Message ID")),"team_name":clean(pick(d,"Team")),"title":clean(pick(d,"Title")),
            "body":clean(pick(d,"Body")),"has_image":bool_value(pick(d,"Has Image")),"status":clean(pick(d,"Status")),"created_at":timestamp_value(pick(d,"Created At")),"published_at":timestamp_value(pick(d,"Published At"))})

    payload["race_news_logs"]=[]
    for d in main_rows("RaceNewsLog",["Guild ID","Race ID","Story Type","Published At","Message IDs","Channel IDs"]):
        payload["race_news_logs"].append({"guild_id":clean(pick(d,"Guild ID")),"race_id":clean(pick(d,"Race ID")) or None,"session_id":None,
            "story_type":clean(pick(d,"Story Type")),"published_at":timestamp_value(pick(d,"Published At")),"message_ids":parse_jsonish(pick(d,"Message IDs"),[]),"channel_ids":parse_jsonish(pick(d,"Channel IDs"),[])})
    payload["race_news_queue"]=[]
    for d in main_rows("RaceNewsQueue",["Guild ID","Source ID","Story Type","Article JSON","Queued At"]):
        payload["race_news_queue"].append({"guild_id":clean(pick(d,"Guild ID")),"source_id":clean(pick(d,"Source ID")),"story_type":clean(pick(d,"Story Type")),
            "article":parse_jsonish(pick(d,"Article JSON"),{}),"queued_at":timestamp_value(pick(d,"Queued At"))})

    payload["spy_states"]=[{"user_id":clean(pick(d,"User ID")),"next_available":clean(pick(d,"Next Available")) or None,"cooldown_days":int_or_none(pick(d,"Cooldown Days")),
        "last_target":clean(pick(d,"Last Target")),"daily_count":int_or_none(pick(d,"Daily Count")) or 0,"count_date":clean(pick(d,"Count Date")) or None}
        for d in main_rows("SpyState",SPY_STATE_HEADER)]

    payload["source_snapshots"]=[]
    for workbook,sheet,values in snapshot.get("raw_sources",[]):
        for row_no,row in enumerate(values[1:],2):
            if row and any(clean(v) for v in row):
                payload["source_snapshots"].append({"workbook_key":workbook,"sheet_name":sheet,"row_number":row_no,"row_data":row,"source_key":f"{workbook}:{sheet}:{row_no}"})
    return payload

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

    # Infer current division from the same team-block algorithm used by the bot,
    # using the already-captured Development + Members snapshots (no extra Sheets reads).
    active_driver_members = {
        name: member for name, member in member_by_name.items()
        if clean(member.get("status")).casefold() in {"", "active"}
        and ("driver" in clean(member.get("category")).casefold()
             or "driver" in clean(member.get("role")).casefold())
    }
    team_titles = {key for key in teams}
    premio_names = set()
    zwei_names = set()
    for title, raw in snapshot["development_sheets"].items():
        team_key = title.strip().casefold()
        if team_key not in team_titles:
            continue
        # The Development workbook uses a team sheet followed by its driver sheets.
        ordered_titles = list(snapshot["development_sheets"].keys())
        index = ordered_titles.index(title)
        block = []
        for next_title in ordered_titles[index + 1:]:
            next_key = next_title.strip().casefold()
            if next_key in team_titles:
                break
            member = active_driver_members.get(next_key)
            if member:
                block.append(member)
            if len(block) >= 4:
                break
        if len(block) >= 4:
            premio_names.update(m["name"].strip().casefold() for m in block[:2])
            zwei_names.update(m["name"].strip().casefold() for m in block[2:4])
        else:
            zwei_names.update(m["name"].strip().casefold() for m in block)
    for key, driver in drivers.items():
        if key in premio_names:
            driver["division"] = "Premio"
        elif key in zwei_names:
            driver["division"] = "Zwei"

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
        season = int_or_none(row[13]) if len(row) > 13 else current_season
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
            "source_filename": clean(row[9]), "import_hash": clean(row[10]), "imported_at": timestamp_value(row[11]),
        })

    for row in snapshot["main"].get("RaceResults", []):
        if len(row) < 14 or not clean(row[0]):
            continue
        season = int_or_none(row[14]) if len(row) > 14 else current_season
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
        if len(row) < 13 or not clean(row[0]):
            continue
        season = int_or_none(row[13]) if len(row) > 13 else current_season
        season = season or current_season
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
            "import_hash": clean(row[11]), "imported_at": timestamp_value(row[12]),
        })
    for row in snapshot["main"].get("RaceSessionResults", []):
        if len(row) < 15 or not clean(row[0]):
            continue
        season = int_or_none(row[15]) if len(row) > 15 else current_season
        season = season or current_season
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
    race_meta = payload["raw_counts"]["race_meta"]
    if race_meta and not payload["races"]:
        errors.append("RaceMeta terbaca tetapi race transform menghasilkan 0 record.")
    raw_race_results = payload["raw_counts"]["race_results"]
    if raw_race_results and not payload["race_results"]:
        errors.append("RaceResults terbaca tetapi race-result transform menghasilkan 0 record.")
    raw_session_results = payload["raw_counts"]["session_results"]
    if raw_session_results and not payload["session_results"]:
        errors.append("RaceSessionResults terbaca tetapi session-result transform menghasilkan 0 record.")
    if payload["development_targets"] and not payload["development_skills"]:
        errors.append("Development sheets terbaca tetapi skill rows tidak berhasil ditransform.")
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
        ("guild_seasons", "guild_id,season_id"),
        ("guild_configs", "guild_id"),
        ("autoreact_configs", "guild_id,channel_id"),
        ("calendar", "guild_id,round"),
        ("highlight_configs", "channel_id"),
        ("ticket_configs", "guild_id"),
        ("ticket_categories", "guild_id,category"),
        ("ticket_category_roles", "guild_id,category,role_id"),
        ("paddock_configs", "guild_id"),
        ("paddock_channels", "guild_id,channel_id,direction"),
        ("paddock_stories", "story_id"),
        ("spy_states", "user_id"),
        ("races", "race_id"),
        ("race_results", "race_id,driver_key"),
        ("sessions", "session_id"),
        ("session_results", "session_id,driver_key"),
        ("season_scoring", "season_id"),
        ("development_configs", "season_id"),
        ("development_targets", "id"),
        ("development_skills", "target_id,skill_name"),
        ("licenses", "driver_id"),
        ("market_profiles", "driver_id"),
        ("market_rules", "label"),
        ("race_news_logs", "id"),
        ("race_news_queue", "id"),
        ("absences", "id"),
        ("ticket_logs", "id"),
        ("development_history", "id"),
        ("development_audit_log", "id"),
        ("season_archive", "id"),
        ("hall_of_fame", "id"),
        ("source_snapshots", "workbook_key,sheet_name,row_number"),
    ]
    append_only = {
        'race_news_logs', 'race_news_queue', 'absences', 'ticket_logs',
        'development_history', 'development_audit_log', 'season_archive', 'hall_of_fame',
    }

    total = 0
    for table, conflict in order:
        if table in append_only:
            continue
        n = sb.upsert(table, payload[table], conflict)
        print(f'[APPLY] {table}: {n}')
        total += n

    for table in append_only:
        source_rows = payload[table]
        if not source_rows:
            print(f'[RECONCILE] {table}: 0 source rows')
            continue
        if table == 'ticket_logs':
            n = sb.upsert(table, source_rows, 'guild_id,thread_id')
            print(f'[RECONCILE] {table}: {n}')
            total += n
            continue
        existing_rows = sb.rows(table)
        def canon(row):
            return json.dumps({k: v for k, v in row.items() if k != 'id'}, ensure_ascii=False, sort_keys=True, default=str)
        existing_keys = {canon(row) for row in existing_rows}
        missing = [row for row in source_rows if canon(row) not in existing_keys]
        n = sb.insert(table, missing)
        print(f'[RECONCILE] {table}: {n} new / {len(source_rows)} source')
        total += n

    return total


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="Write transformed core data to Supabase.")
    parser.add_argument("--snapshot", help="Write source snapshot/transform report to this JSON path.")
    args = parser.parse_args()
    if os.getenv("MIGRATION_APPLY", "").strip().lower() in {"1", "true", "yes"}:
        args.apply = True

    # Apply mode is intentionally controlled by the Railway service command.
    print("Reading Google Sheets...")
    snapshot = source_snapshot()
    payload = build_payload(snapshot)
    payload = build_extended_payload(snapshot, payload)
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
