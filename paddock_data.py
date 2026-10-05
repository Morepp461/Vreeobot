from __future__ import annotations

import uuid
from datetime import datetime
import time
import urllib.parse
from typing import Any

import gspread

import sheets
from config import SPREADSHEET_ID

PADDOCK_CONFIG_SHEET = "PaddockConfig"
PADDOCK_CHANNEL_SHEET = "PaddockChannels"
PADDOCK_STORY_SHEET = "PaddockStories"
SPY_STATE_SHEET = "SpyState"

PADDOCK_CONFIG_HEADER = ["Guild ID", "FIA Channel ID", "News Channel ID"]
PADDOCK_CHANNEL_HEADER = ["Guild ID", "Channel ID", "Direction", "Label", "Enabled"]
PADDOCK_STORY_HEADER = [
    "Story ID", "Guild ID", "Source Type", "Source Channel ID", "Source Message ID",
    "Team", "Title", "Body", "Has Image", "Status", "Created At", "Published At",
]
SPY_STATE_HEADER = ["User ID", "Next Available", "Cooldown Days", "Last Target", "Daily Count", "Count Date"]


_PADDOCK_CONFIG_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_PADDOCK_CONFIG_TTL = 30.0
_PUBLICATION_COUNT_CACHE: dict[str, tuple[float, int]] = {}
_LAST_PUBLICATION_CACHE: dict[str, tuple[float, dict[str, str] | None]] = {}
_PUBLICATION_CACHE_TTL = 15.0

def _invalidate_paddock_config(guild_id: str) -> None:
    _PADDOCK_CONFIG_CACHE.pop(str(guild_id), None)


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


def get_paddock_config(guild_id: str) -> dict[str, Any]:
    """Return Paddock channel config, preferring Supabase when read cutover is enabled."""
    key = str(guild_id)
    cached = _PADDOCK_CONFIG_CACHE.get(key)
    now = time.monotonic()
    if cached and now - cached[0] < _PADDOCK_CONFIG_TTL:
        return cached[1]

    if sheets.supabase_read_enabled():
        sb = sheets.supabase_select(
            "paddock_channels",
            f"?guild_id=eq.{urllib.parse.quote(key, safe='')}&enabled=eq.true",
        )
        if isinstance(sb, list) and sb:
            channels = [
                {
                    "channel_id": str(row.get("channel_id", "")),
                    "direction": str(row.get("direction", "")).strip().upper(),
                    "label": str(row.get("label") or "").strip(),
                }
                for row in sb
                if row.get("channel_id") and str(row.get("direction", "")).strip().upper() in {"SOURCE", "OUTPUT"}
            ]
            result = {
                "guild_id": key,
                "source_channels": [item for item in channels if item["direction"] == "SOURCE"],
                "output_channels": [item for item in channels if item["direction"] == "OUTPUT"],
            }
            _PADDOCK_CONFIG_CACHE[key] = (now, result)
            return result
        legacy = sheets.supabase_select(
            "paddock_configs",
            f"?guild_id=eq.{sheets.urllib.parse.quote(key, safe='')}&limit=1",
        )
        if isinstance(legacy, list) and legacy:
            row = legacy[0]
            channels = []
            if row.get("fia_channel_id"):
                channels.append({"channel_id": str(row["fia_channel_id"]), "direction": "SOURCE", "label": "FIA"})
            if row.get("news_channel_id"):
                channels.append({"channel_id": str(row["news_channel_id"]), "direction": "OUTPUT", "label": "Vreeo Paddock"})
            result = {
                "guild_id": key,
                "source_channels": [item for item in channels if item["direction"] == "SOURCE"],
                "output_channels": [item for item in channels if item["direction"] == "OUTPUT"],
            }
            _PADDOCK_CONFIG_CACHE[key] = (now, result)
            return result

    ws = _sheet(PADDOCK_CHANNEL_SHEET, PADDOCK_CHANNEL_HEADER)
    rows = ws.get_all_values()[1:]
    channels: list[dict[str, str]] = []
    for row in rows:
        if len(row) < 3 or row[0] != key:
            continue
        enabled = row[4].strip().lower() if len(row) > 4 else "true"
        if enabled not in {"", "true", "1", "yes", "on"}:
            continue
        channels.append({
            "channel_id": row[1],
            "direction": row[2].strip().upper(),
            "label": row[3].strip() if len(row) > 3 else "",
        })

    if not channels:
        legacy = _sheet(PADDOCK_CONFIG_SHEET, PADDOCK_CONFIG_HEADER)
        for row in legacy.get_all_values()[1:]:
            if row and row[0] == key:
                if len(row) > 1 and row[1]:
                    channels.append({"channel_id": row[1], "direction": "SOURCE", "label": "FIA"})
                if len(row) > 2 and row[2]:
                    channels.append({"channel_id": row[2], "direction": "OUTPUT", "label": "Vreeo Paddock"})
                break

    result = {
        "guild_id": key,
        "source_channels": [item for item in channels if item["direction"] == "SOURCE"],
        "output_channels": [item for item in channels if item["direction"] == "OUTPUT"],
    }
    _PADDOCK_CONFIG_CACHE[key] = (now, result)
    return result


def add_paddock_channel(guild_id: str, channel_id: str, direction: str, label: str = "") -> bool:
    direction = direction.strip().upper()
    if direction not in {"SOURCE", "OUTPUT"}:
        raise ValueError("direction must be SOURCE or OUTPUT")

    ws = _sheet(PADDOCK_CHANNEL_SHEET, PADDOCK_CHANNEL_HEADER)
    records = ws.get_all_values()
    for row in records[1:]:
        if len(row) >= 3 and row[0] == guild_id and row[1] == str(channel_id) and row[2].strip().upper() == direction:
            return False

    ws.append_row([guild_id, str(channel_id), direction, label.strip(), "TRUE"])
    sheets.supabase_upsert(
        "paddock_channels",
        [{"guild_id": guild_id, "channel_id": str(channel_id), "direction": direction, "label": label.strip(), "enabled": True}],
        "guild_id,channel_id,direction",
    )
    _invalidate_paddock_config(guild_id)
    return True


def remove_paddock_channel(guild_id: str, channel_id: str, direction: str) -> bool:
    direction = direction.strip().upper()
    ws = _sheet(PADDOCK_CHANNEL_SHEET, PADDOCK_CHANNEL_HEADER)
    records = ws.get_all_values()
    for idx, row in enumerate(records[1:], start=2):
        if len(row) >= 3 and row[0] == guild_id and row[1] == str(channel_id) and row[2].strip().upper() == direction:
            ws.delete_rows(idx)
            sheets.supabase_delete(
                "paddock_channels",
                f"?guild_id=eq.{sheets.urllib.parse.quote(str(guild_id), safe='')}&channel_id=eq.{sheets.urllib.parse.quote(str(channel_id), safe='')}&direction=eq.{sheets.urllib.parse.quote(direction, safe='')}",
            )
            _invalidate_paddock_config(guild_id)
            return True
    return False


def upsert_paddock_config(guild_id: str, **fields: str):
    _invalidate_paddock_config(guild_id)
    # Kept for compatibility with older callers. New Paddock code uses
    # add_paddock_channel/remove_paddock_channel instead.
    ws = _sheet(PADDOCK_CONFIG_SHEET, PADDOCK_CONFIG_HEADER)
    records = ws.get_all_values()
    for idx, row in enumerate(records[1:], start=2):
        if row and row[0] == guild_id:
            if "fia_channel_id" in fields:
                ws.update_cell(idx, 2, str(fields["fia_channel_id"]))
            if "news_channel_id" in fields:
                ws.update_cell(idx, 3, str(fields["news_channel_id"]))
            return
    ws.append_row([
        guild_id,
        str(fields.get("fia_channel_id", "")),
        str(fields.get("news_channel_id", "")),
    ])


def add_story(
    guild_id: str,
    source_type: str,
    source_channel_id: str,
    source_message_id: str,
    team: str,
    title: str,
    body: str,
    has_image: bool,
) -> str:
    story_id = uuid.uuid4().hex[:12]
    ws = _sheet(PADDOCK_STORY_SHEET, PADDOCK_STORY_HEADER)
    ws.append_row([
        story_id,
        guild_id,
        source_type,
        str(source_channel_id),
        str(source_message_id),
        team,
        title,
        body,
        "TRUE" if has_image else "FALSE",
        "QUEUED",
        datetime.now(sheets.WIB).strftime("%Y-%m-%d %H:%M:%S"),
        "",
    ])
    return story_id


def get_queued_stories(guild_id: str, limit: int = 10) -> list[dict[str, Any]]:
    ws = _sheet(PADDOCK_STORY_SHEET, PADDOCK_STORY_HEADER)
    result = []
    for row in ws.get_all_values()[1:]:
        if len(row) < 10 or row[1] != guild_id or row[9].strip().upper() != "QUEUED":
            continue
        result.append({
            "story_id": row[0],
            "guild_id": row[1],
            "source_type": row[2],
            "source_channel_id": row[3],
            "source_message_id": row[4],
            "team": row[5],
            "title": row[6],
            "body": row[7],
            "has_image": row[8].strip().upper() == "TRUE",
            "created_at": row[10] if len(row) > 10 else "",
        })
    return result[:limit]


def mark_story_published(story_id: str):
    ws = _sheet(PADDOCK_STORY_SHEET, PADDOCK_STORY_HEADER)
    for idx, row in enumerate(ws.get_all_values()[1:], start=2):
        if row and row[0] == story_id:
            ws.update_cell(idx, 10, "PUBLISHED")
            ws.update_cell(idx, 12, datetime.now(sheets.WIB).strftime("%Y-%m-%d %H:%M:%S"))
            invalidate_publication_caches(str(row[1]) if len(row) > 1 else None)
            return



def invalidate_publication_caches(guild_id: str | None = None) -> None:
    if guild_id is None:
        _PUBLICATION_COUNT_CACHE.clear()
        _LAST_PUBLICATION_CACHE.clear()
        return
    key = str(guild_id)
    _PUBLICATION_COUNT_CACHE.pop(key, None)
    _LAST_PUBLICATION_CACHE.pop(key, None)


def get_article_count_today(guild_id: str) -> int:
    """Count all published Vreeo Paddock articles for the current WIB day."""
    key = str(guild_id)
    cached = _PUBLICATION_COUNT_CACHE.get(key)
    now = time.monotonic()
    if cached and now - cached[0] < _PUBLICATION_CACHE_TTL:
        return cached[1]

    today = datetime.now(sheets.WIB).strftime("%Y-%m-%d")

    # In Supabase read mode, avoid Sheets reads for the quota gate. The
    # migrated tables contain both legacy Paddock stories and race/session
    # news logs.
    if sheets.supabase_read_enabled():
        day_start = f"{today}T00:00:00+07:00"
        day_end = f"{today}T23:59:59.999999+07:00"
        q1 = (
            f"?guild_id=eq.{urllib.parse.quote(str(guild_id), safe='')}"
            f"&status=eq.PUBLISHED"
            f"&published_at=gte.{urllib.parse.quote(day_start, safe='')}"
            f"&published_at=lte.{urllib.parse.quote(day_end, safe='')}"
            "&select=story_id"
        )
        stories = sheets.supabase_select("paddock_stories", q1)
        q2 = (
            f"?guild_id=eq.{urllib.parse.quote(str(guild_id), safe='')}"
            f"&published_at=gte.{urllib.parse.quote(day_start, safe='')}"
            f"&published_at=lte.{urllib.parse.quote(day_end, safe='')}"
            "&select=id,message_ids,channel_ids"
        )
        news = sheets.supabase_select("race_news_logs", q2)
        if isinstance(stories, list) and isinstance(news, list):
            delivered_news = [
                row for row in news
                if row.get("message_ids") and row.get("channel_ids")
            ]
            return len(stories) + len(delivered_news)

    total = 0
    story_ws = _sheet(PADDOCK_STORY_SHEET, PADDOCK_STORY_HEADER)
    for row in story_ws.get_all_values()[1:]:
        if len(row) >= 12 and row[1] == guild_id and row[9].strip().upper() == "PUBLISHED" and row[11].startswith(today):
            total += 1
    try:
        news_ws = sheets.get_client().open_by_key(SPREADSHEET_ID).worksheet("RaceNewsLog")
        for row in news_ws.get_all_values()[1:]:
            if len(row) >= 4 and row[0] == guild_id and row[3].startswith(today):
                total += 1
    except gspread.WorksheetNotFound:
        pass
    _PUBLICATION_COUNT_CACHE[key] = (now, total)
    return total


def get_daily_article_limit() -> int:
    return 120


def get_last_published_article(guild_id: str) -> dict[str, str] | None:
    """Return the most recently published Paddock article across source and race news."""
    key = str(guild_id)
    cached = _LAST_PUBLICATION_CACHE.get(key)
    now = time.monotonic()
    if cached and now - cached[0] < _PUBLICATION_CACHE_TTL:
        return cached[1]

    today = datetime.now(sheets.WIB).strftime("%Y-%m-%d")
    latest = None

    if sheets.supabase_read_enabled():
        gid = urllib.parse.quote(str(guild_id), safe="")
        day_start = urllib.parse.quote(f"{today}T00:00:00+07:00", safe="")
        day_end = urllib.parse.quote(f"{today}T23:59:59.999999+07:00", safe="")
        stories = sheets.supabase_select(
            "paddock_stories",
            f"?guild_id=eq.{gid}&status=eq.PUBLISHED&published_at=gte.{day_start}&published_at=lte.{day_end}&select=title,source_type,published_at&order=published_at.desc&limit=1",
        )
        news = sheets.supabase_select(
            "race_news_logs",
            f"?guild_id=eq.{gid}&published_at=gte.{day_start}&published_at=lte.{day_end}&select=race_id,story_type,published_at,message_ids,channel_ids&order=published_at.desc&limit=20",
        )
        candidates = []
        if isinstance(stories, list):
            candidates.extend({
                "title": str(x.get("title") or ""),
                "type": str(x.get("source_type") or ""),
                "published_at": str(x.get("published_at") or ""),
            } for x in stories)
        if isinstance(news, list):
            candidates.extend({
                "title": f"Race {x.get('race_id', '')}",
                "type": str(x.get("story_type") or ""),
                "published_at": str(x.get("published_at") or ""),
            } for x in news if x.get("message_ids") and x.get("channel_ids"))
        if candidates:
            return max(candidates, key=lambda x: x.get("published_at", ""))

    story_ws = _sheet(PADDOCK_STORY_SHEET, PADDOCK_STORY_HEADER)
    for row in story_ws.get_all_values()[1:]:
        if len(row) >= 12 and row[1] == guild_id and row[9].strip().upper() == "PUBLISHED" and row[11]:
            candidate = {
                "title": row[6],
                "type": row[2],
                "published_at": row[11],
            }
            if latest is None or candidate["published_at"] > latest["published_at"]:
                latest = candidate
    try:
        news_ws = sheets.get_client().open_by_key(SPREADSHEET_ID).worksheet("RaceNewsLog")
        for row in news_ws.get_all_values()[1:]:
            if len(row) >= 4 and row[0] == guild_id and row[3]:
                candidate = {
                    "title": f"Race {row[1]}",
                    "type": row[2],
                    "published_at": row[3],
                }
                if latest is None or candidate["published_at"] > latest["published_at"]:
                    latest = candidate
    except gspread.WorksheetNotFound:
        pass
    _LAST_PUBLICATION_CACHE[key] = (now, latest)
    return latest


def get_published_story_types_today(guild_id: str) -> list[str]:
    today = datetime.now(sheets.WIB).strftime("%Y-%m-%d")
    types: set[str] = set()
    if sheets.supabase_read_enabled():
        gid = urllib.parse.quote(str(guild_id), safe="")
        day_start = urllib.parse.quote(f"{today}T00:00:00+07:00", safe="")
        day_end = urllib.parse.quote(f"{today}T23:59:59.999999+07:00", safe="")
        stories = sheets.supabase_select(
            "paddock_stories",
            f"?guild_id=eq.{gid}&status=eq.PUBLISHED&published_at=gte.{day_start}&published_at=lte.{day_end}&select=source_type",
        )
        news = sheets.supabase_select(
            "race_news_logs",
            f"?guild_id=eq.{gid}&published_at=gte.{day_start}&published_at=lte.{day_end}&select=story_type",
        )
        if isinstance(stories, list):
            types.update(str(x.get("source_type") or "") for x in stories if x.get("source_type"))
        if isinstance(news, list):
            types.update(str(x.get("story_type") or "") for x in news if x.get("story_type"))
        return sorted(types, key=str.casefold)

    story_ws = _sheet(PADDOCK_STORY_SHEET, PADDOCK_STORY_HEADER)
    for row in story_ws.get_all_values()[1:]:
        if len(row) >= 12 and row[1] == guild_id and row[9].strip().upper() == "PUBLISHED" and row[11].startswith(today):
            if row[2]:
                types.add(row[2])
    try:
        news_ws = sheets.get_client().open_by_key(SPREADSHEET_ID).worksheet("RaceNewsLog")
        for row in news_ws.get_all_values()[1:]:
            if len(row) >= 4 and row[0] == guild_id and row[3].startswith(today) and row[2]:
                types.add(row[2])
    except gspread.WorksheetNotFound:
        pass
    return sorted(types, key=str.casefold)


def get_published_count_today(guild_id: str) -> int:
    today = datetime.now(sheets.WIB).strftime("%Y-%m-%d")
    ws = _sheet(PADDOCK_STORY_SHEET, PADDOCK_STORY_HEADER)
    count = 0
    for row in ws.get_all_values()[1:]:
        if len(row) >= 12 and row[1] == guild_id and row[9].strip().upper() == "PUBLISHED":
            if row[11].startswith(today):
                count += 1
    return count


def get_spy_state(user_id: str) -> dict[str, str]:
    ws = _sheet(SPY_STATE_SHEET, SPY_STATE_HEADER)
    today = datetime.now(sheets.WIB).strftime("%Y-%m-%d")
    for row in ws.get_all_values()[1:]:
        if row and row[0] == str(user_id):
            count_date = row[5] if len(row) > 5 else ""
            daily_count = row[4] if len(row) > 4 else "0"
            if count_date != today:
                daily_count = "0"
                count_date = today
            return {
                "user_id": row[0],
                "next_available": row[1] if len(row) > 1 else "",
                "cooldown_days": row[2] if len(row) > 2 else "",
                "last_target": row[3] if len(row) > 3 else "",
                "daily_count": daily_count,
                "count_date": count_date,
            }
    return {
        "user_id": str(user_id),
        "next_available": "",
        "cooldown_days": "",
        "last_target": "",
        "daily_count": "0",
        "count_date": today,
    }


def set_spy_state(
    user_id: str,
    next_available: str,
    cooldown_days: int,
    last_target: str,
    daily_count: int | None = None,
    count_date: str | None = None,
):
    ws = _sheet(SPY_STATE_SHEET, SPY_STATE_HEADER)
    today = count_date or datetime.now(sheets.WIB).strftime("%Y-%m-%d")
    for idx, row in enumerate(ws.get_all_values()[1:], start=2):
        if row and row[0] == str(user_id):
            current_count = row[4] if len(row) > 4 else "0"
            if daily_count is None:
                daily_count = int(current_count or 0) if current_count.isdigit() else 0
            ws.update(f"B{idx}:F{idx}", [[
                next_available,
                str(cooldown_days),
                last_target,
                str(daily_count),
                today,
            ]])
            return
    ws.append_row([
        str(user_id),
        next_available,
        str(cooldown_days),
        last_target,
        str(daily_count or 0),
        today,
    ])
