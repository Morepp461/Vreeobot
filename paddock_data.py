from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any

import gspread

import sheets
from config import SPREADSHEET_ID

PADDOCK_CONFIG_SHEET = "PaddockConfig"
PADDOCK_SOCIAL_SHEET = "PaddockSocial"
PADDOCK_STORY_SHEET = "PaddockStories"
SPY_STATE_SHEET = "SpyState"

PADDOCK_CONFIG_HEADER = ["Guild ID", "FIA Channel ID", "News Channel ID"]
PADDOCK_SOCIAL_HEADER = ["Guild ID", "Team", "Channel ID"]
PADDOCK_STORY_HEADER = [
    "Story ID", "Guild ID", "Source Type", "Source Channel ID", "Source Message ID",
    "Team", "Title", "Body", "Has Image", "Status", "Created At", "Published At",
]
SPY_STATE_HEADER = ["User ID", "Next Available", "Cooldown Days", "Last Target"]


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


def get_paddock_config(guild_id: str) -> dict[str, str]:
    ws = _sheet(PADDOCK_CONFIG_SHEET, PADDOCK_CONFIG_HEADER)
    for row in ws.get_all_values()[1:]:
        if row and row[0] == guild_id:
            return {
                "guild_id": guild_id,
                "fia_channel_id": row[1] if len(row) > 1 else "",
                "news_channel_id": row[2] if len(row) > 2 else "",
            }
    return {"guild_id": guild_id, "fia_channel_id": "", "news_channel_id": ""}


def upsert_paddock_config(guild_id: str, **fields: str):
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


def get_social_channels(guild_id: str) -> list[dict[str, str]]:
    ws = _sheet(PADDOCK_SOCIAL_SHEET, PADDOCK_SOCIAL_HEADER)
    result = []
    for row in ws.get_all_values()[1:]:
        if len(row) >= 3 and row[0] == guild_id and row[1] and row[2]:
            result.append({"team": row[1].strip(), "channel_id": row[2].strip()})
    return result


def upsert_social_channel(guild_id: str, team: str, channel_id: str):
    ws = _sheet(PADDOCK_SOCIAL_SHEET, PADDOCK_SOCIAL_HEADER)
    records = ws.get_all_values()
    for idx, row in enumerate(records[1:], start=2):
        if len(row) >= 2 and row[0] == guild_id and row[1].strip().casefold() == team.strip().casefold():
            ws.update_cell(idx, 3, str(channel_id))
            return
    ws.append_row([guild_id, team.strip(), str(channel_id)])


def remove_social_channel(guild_id: str, team: str) -> bool:
    ws = _sheet(PADDOCK_SOCIAL_SHEET, PADDOCK_SOCIAL_HEADER)
    for idx, row in enumerate(ws.get_all_values()[1:], start=2):
        if len(row) >= 2 and row[0] == guild_id and row[1].strip().casefold() == team.strip().casefold():
            ws.delete_rows(idx)
            return True
    return False


def get_social_team_by_channel(guild_id: str, channel_id: str) -> str | None:
    for item in get_social_channels(guild_id):
        if item["channel_id"] == str(channel_id):
            return item["team"]
    return None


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
            return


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
    for row in ws.get_all_values()[1:]:
        if row and row[0] == str(user_id):
            return {
                "user_id": row[0],
                "next_available": row[1] if len(row) > 1 else "",
                "cooldown_days": row[2] if len(row) > 2 else "",
                "last_target": row[3] if len(row) > 3 else "",
            }
    return {"user_id": str(user_id), "next_available": "", "cooldown_days": "", "last_target": ""}


def set_spy_state(user_id: str, next_available: str, cooldown_days: int, last_target: str):
    ws = _sheet(SPY_STATE_SHEET, SPY_STATE_HEADER)
    for idx, row in enumerate(ws.get_all_values()[1:], start=2):
        if row and row[0] == str(user_id):
            ws.update(f"B{idx}:D{idx}", [[next_available, str(cooldown_days), last_target]])
            return
    ws.append_row([str(user_id), next_available, str(cooldown_days), last_target])
