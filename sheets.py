from __future__ import annotations

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import gspread
from google.oauth2.service_account import Credentials
from google.oauth2.credentials import Credentials as UserCredentials

from config import (
    SPREADSHEET_ID,
    GOOGLE_OAUTH_CLIENT_ID,
    GOOGLE_OAUTH_CLIENT_SECRET,
    GOOGLE_OAUTH_REFRESH_TOKEN,
    GOOGLE_SERVICE_ACCOUNT_JSON,
    GOOGLE_SERVICE_ACCOUNT_FILE,
    ABSEN_SHEET_NAME,
    CONFIG_SHEET_NAME,
)

WIB = ZoneInfo("Asia/Jakarta")

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

ABSEN_HEADER = ["Guild ID", "Absen Day", "Tanggal", "Waktu", "Nickname", "Username", "User ID", "Role"]
CONFIG_HEADER = ["Guild ID", "Absen Channel ID", "Target Role ID", "Reminder Hour", "Reminder Minute", "Reminder Enabled"]

_client = None


def get_client():
    global _client
    if _client is not None:
        return _client

    if GOOGLE_OAUTH_REFRESH_TOKEN and GOOGLE_OAUTH_CLIENT_ID and GOOGLE_OAUTH_CLIENT_SECRET:
        # Auth pakai akun Google pribadi (lihat get_refresh_token.py)
        creds = UserCredentials(
            None,
            refresh_token=GOOGLE_OAUTH_REFRESH_TOKEN,
            token_uri="https://oauth2.googleapis.com/token",
            client_id=GOOGLE_OAUTH_CLIENT_ID,
            client_secret=GOOGLE_OAUTH_CLIENT_SECRET,
            scopes=SCOPES,
        )
    elif GOOGLE_SERVICE_ACCOUNT_JSON:
        info = json.loads(GOOGLE_SERVICE_ACCOUNT_JSON)
        creds = Credentials.from_service_account_info(info, scopes=SCOPES)
    else:
        creds = Credentials.from_service_account_file(GOOGLE_SERVICE_ACCOUNT_FILE, scopes=SCOPES)

    _client = gspread.authorize(creds)
    return _client


def _get_or_create_worksheet(name: str, header: list[str]):
    sh = get_client().open_by_key(SPREADSHEET_ID)
    try:
        ws = sh.worksheet(name)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=name, rows=1000, cols=len(header) + 2)
        ws.append_row(header)
    return ws


def get_absen_sheet():
    return _get_or_create_worksheet(ABSEN_SHEET_NAME, ABSEN_HEADER)


def get_config_sheet():
    return _get_or_create_worksheet(CONFIG_SHEET_NAME, CONFIG_HEADER)


def current_absen_day(now: datetime | None = None) -> str:
    """
    'Hari absen' dimulai jam 06:00 WIB dan berlaku 24 jam.
    Kalau sekarang masih sebelum jam 6 pagi, dianggap masih bagian dari hari absen kemarin.
    """
    now = now or datetime.now(WIB)
    day = now if now.hour >= 6 else now - timedelta(days=1)
    return day.strftime("%Y-%m-%d")


def already_absen(guild_id: str, user_id: str, absen_day: str) -> bool:
    ws = get_absen_sheet()
    records = ws.get_all_values()
    for row in records[1:]:
        if len(row) >= 7 and row[0] == guild_id and row[1] == absen_day and row[6] == user_id:
            return True
    return False


def record_absen(guild_id: str, absen_day: str, nickname: str, username: str, user_id: str, role_name: str):
    now = datetime.now(WIB)
    ws = get_absen_sheet()
    ws.append_row([
        guild_id,
        absen_day,
        now.strftime("%Y-%m-%d"),
        now.strftime("%H:%M:%S"),
        nickname,
        username,
        user_id,
        role_name,
    ])


def get_absen_user_ids(guild_id: str, absen_day: str) -> set[str]:
    ws = get_absen_sheet()
    records = ws.get_all_values()
    result = set()
    for row in records[1:]:
        if len(row) >= 7 and row[0] == guild_id and row[1] == absen_day:
            result.add(row[6])
    return result


# ---------- Config per server (guild) ----------

def get_guild_config(guild_id: str) -> dict | None:
    ws = get_config_sheet()
    records = ws.get_all_values()
    for idx, row in enumerate(records[1:], start=2):
        if row and row[0] == guild_id:
            return {
                "row": idx,
                "guild_id": row[0],
                "channel_id": row[1] if len(row) > 1 else "",
                "role_id": row[2] if len(row) > 2 else "",
                "reminder_hour": row[3] if len(row) > 3 else "",
                "reminder_minute": row[4] if len(row) > 4 else "",
                "reminder_enabled": row[5] if len(row) > 5 else "FALSE",
            }
    return None


def upsert_guild_config(guild_id: str, **fields):
    ws = get_config_sheet()
    cfg = get_guild_config(guild_id)
    if cfg is None:
        ws.append_row([guild_id, "", "", "", "", "FALSE"])
        cfg = get_guild_config(guild_id)

    col_map = {
        "channel_id": 2,
        "role_id": 3,
        "reminder_hour": 4,
        "reminder_minute": 5,
        "reminder_enabled": 6,
    }
    for key, value in fields.items():
        if key in col_map:
            ws.update_cell(cfg["row"], col_map[key], str(value))
