from __future__ import annotations

import json
import os
import uuid
import urllib.parse
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
import re
import threading
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import gspread
from google.oauth2.service_account import Credentials
from google.oauth2.credentials import Credentials as UserCredentials
from google.auth.transport.requests import AuthorizedSession

from config import (
    SPREADSHEET_ID,
    GOOGLE_OAUTH_CLIENT_ID,
    GOOGLE_OAUTH_CLIENT_SECRET,
    GOOGLE_OAUTH_REFRESH_TOKEN,
    GOOGLE_SERVICE_ACCOUNT_JSON,
    GOOGLE_SERVICE_ACCOUNT_FILE,
    ABSEN_SHEET_NAME,
    CONFIG_SHEET_NAME,
    AUTOREACT_SHEET_NAME,
    CALENDAR_SHEET_NAME,
    HIGHLIGHT_SHEET_NAME,
    LICENSE_SPREADSHEET_ID,
    LICENSE_SHEET_NAME,
    MARKET_SPREADSHEET_ID,
    MARKET_SHEET_NAME,
    TICKET_CONFIG_SHEET_NAME,
    TICKET_CATEGORY_SHEET_NAME,
    TICKET_ROLE_SHEET_NAME,
    TICKET_LOG_SHEET_NAME,
    DEVELOPMENT_SPREADSHEET_ID,
    MEMBERS_SPREADSHEET_ID,
    MEMBERS_SHEET_NAME,
    DEVELOPMENT_CONFIG_SHEET_NAME,
)

WIB = ZoneInfo("Asia/Jakarta")

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

ABSEN_HEADER = ["Guild ID", "Absen Day", "Tanggal", "Waktu", "Nickname", "Username", "User ID", "Role"]
CONFIG_HEADER = [
    "Guild ID",
    "Absen Channel ID",
    "Target Role ID",
    "Reminder Hour",
    "Reminder Minute",
    "Reminder Enabled",
    "Absen Message",
    "Current Round",
    "Highlight Channel ID",
    "Onboarding Enabled",
    "Onboarding Message",
]

DEFAULT_MESSAGE = "Klik tombol di bawah untuk absen hari ini."
DEFAULT_ONBOARDING_MESSAGE = (
    "Selamat datang! Ini beberapa langkah biar kamu langsung kepake di server ini:\n\n"
    "1️⃣ **Absen** — klik tombol absen yang muncul tiap hari di channel absen.\n"
    "2️⃣ **Cari tim** — belum ada tim? Coba `/recruit seeking` buat post kalau kamu lagi nyari slot.\n"
    "3️⃣ **License card** — abis punya data poin, generate kartu lisensi kamu pakai `/license generate`.\n\n"
    "Selamat main! 🏁"
)

AUTOREACT_HEADER = ["Guild ID", "Channel ID", "Emojis"]
CALENDAR_HEADER = ["Guild ID", "Round", "Circuit"]
HIGHLIGHT_HEADER = ["Guild ID", "Channel ID", "Threshold"]

TICKET_CONFIG_HEADER = ["Guild ID", "Ticket Channel ID"]
TICKET_CATEGORY_HEADER = ["Guild ID", "Category", "Emoji"]
TICKET_ROLE_HEADER = ["Guild ID", "Category", "Role ID"]
DEVELOPMENT_CONFIG_HEADER = ["Season", "Balancing Open", "Current Period", "Team Cap", "Driver Cap"]

TICKET_LOG_HEADER = [
    "Guild ID", "Thread ID", "Category",
    "Opened By ID", "Opened By", "Opened At",
    "Closed By ID", "Closed By", "Closed At",
]

_SUPABASE_URL = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
_SUPABASE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
_SUPABASE_BASE = f"{_SUPABASE_URL}/rest/v1" if _SUPABASE_URL and _SUPABASE_KEY else ""
_SUPABASE_READ_MODE = os.getenv("SUPABASE_READ_MODE", "off").strip().lower()


def _supabase_request(method: str, table: str, payload=None, query: str = "", prefer: str | None = None):
    if not _SUPABASE_BASE:
        return None
    body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "apikey": _SUPABASE_KEY,
        "Authorization": f"Bearer {_SUPABASE_KEY}",
    }
    if body is not None:
        headers["Content-Type"] = "application/json"
    if prefer:
        headers["Prefer"] = prefer
    req = Request(f"{_SUPABASE_BASE}/{table}{query}", data=body, method=method, headers=headers)
    try:
        with urlopen(req, timeout=30) as response:
            raw = response.read()
            return json.loads(raw.decode("utf-8")) if raw else True
    except (HTTPError, URLError, ValueError) as exc:
        print(f"Supabase shadow sync failed for {table}: {exc}")
        return None


def supabase_upsert(table: str, rows: list[dict], conflict: str) -> bool:
    """Best-effort runtime shadow write. Google Sheets remains authoritative until cutover."""
    if not _SUPABASE_BASE or not rows:
        return False
    for start in range(0, len(rows), 250):
        chunk = rows[start:start + 250]
        result = _supabase_request(
            "POST", table, chunk,
            query=f"?on_conflict={conflict}",
            prefer="resolution=merge-duplicates,return=minimal",
        )
        if result is None and _SUPABASE_BASE:
            return False
    return True


def supabase_delete(table: str, query: str) -> bool:
    """Best-effort shadow delete. Caller keeps Google Sheets authoritative."""
    if not _SUPABASE_BASE:
        return False
    return _supabase_request("DELETE", table, query=query, prefer="return=minimal") is not None

def supabase_select(table: str, query: str = ""):
    if not _SUPABASE_BASE:
        return None
    return _supabase_request("GET", table, query=query)


def supabase_shadow_read_enabled() -> bool:
    return _SUPABASE_READ_MODE == "shadow"


def supabase_read_enabled() -> bool:
    return _SUPABASE_READ_MODE == "read"


def supabase_replace(table: str, parent_column: str, parent_value: str, rows: list[dict]) -> bool:
    """Replace one event's child rows in the shadow database."""
    if not _SUPABASE_BASE:
        return False
    if not supabase_delete(table, f"?{parent_column}=eq.{urllib.parse.quote(str(parent_value), safe='')}"):
        return False
    if not rows:
        return True
    for start in range(0, len(rows), 250):
        chunk = rows[start:start + 250]
        result = _supabase_request(
            "POST", table, chunk,
            prefer="return=minimal",
        )
        if result is None:
            return False
    return True


def supabase_stable_uuid(kind: str, key: str) -> str | None:
    """Resolve the real migrated UUID by its stable business key; never invent FK IDs."""
    value = str(key or "").strip()
    if not value or not _SUPABASE_BASE:
        return None
    table, column = (("drivers", "driver_key") if kind == "driver" else ("teams", "team_key"))
    lookup = _supabase_request(
        "GET",
        table,
        query=f"?{column}=eq.{urllib.parse.quote(value.casefold(), safe='')}&select=id&limit=1",
    )
    if isinstance(lookup, list) and lookup and lookup[0].get("id"):
        return str(lookup[0]["id"])
    return None


_client = None
_development_write_lock = threading.Lock()

# Short-lived read caches protect the race-import path from repeated Google
# Sheets reads. Writes invalidate the affected entries explicitly.
_READ_CACHE: dict[str, tuple[float, object]] = {}
_READ_CACHE_TTL = 15.0

# Market Value is read by multiple commands and also refreshed from the
# development workbook. Keep the expensive refresh short-lived and serialized
# so concurrent Discord commands do not fan out into dozens of Sheets reads.
_MARKET_SYNC_LOCK = threading.Lock()
_MARKET_SYNC_AT = 0.0
_MARKET_SYNC_TTL = 60.0
_MARKET_RECORD_CACHE: tuple[float, list[list]] | None = None
_MARKET_RECORD_TTL = 20.0


def _invalidate_market_cache() -> None:
    global _MARKET_RECORD_CACHE
    _MARKET_RECORD_CACHE = None


def _market_records() -> list[list]:
    """Read Market Value via the public Google Sheets visualization endpoint.

    The service-account Drive/Sheets API can list the workbook but currently
    returns 404 when resolving its file ID. The workbook is intentionally
    link-accessible, so use the published visualization read path as a
    read-only fallback for Market commands.
    """
    global _MARKET_RECORD_CACHE
    now = time.monotonic()
    if _MARKET_RECORD_CACHE and now - _MARKET_RECORD_CACHE[0] < _MARKET_RECORD_TTL:
        return _MARKET_RECORD_CACHE[1]

    file_id = str(MARKET_SPREADSHEET_ID or "").strip()
    sheet_name = urllib.parse.quote(str(MARKET_SHEET_NAME or "Market Value"), safe="")
    url = (
        f"https://docs.google.com/spreadsheets/d/{file_id}/gviz/tq"
        f"?tqx=out:csv&sheet={sheet_name}"
    )
    try:
        with urlopen(Request(url, headers={"User-Agent": "VreeoBot/1.0"}), timeout=15) as resp:
            raw = resp.read().decode("utf-8-sig")
        import csv
        records = list(csv.reader(raw.splitlines()))
        if not records:
            raise RuntimeError("Market Value Sheet returned empty data")
        _MARKET_RECORD_CACHE = (now, records)
        return records
    except Exception as exc:
        # Preserve the normal authenticated path as a fallback if Google changes
        # the public visualization behavior.
        print(f"[MarketDiag] gviz Market read failed: {type(exc).__name__}: {exc}", flush=True)
        ws = get_market_sheet()
        records = ws.get_all_values(value_render_option="UNFORMATTED_VALUE")
        _MARKET_RECORD_CACHE = (now, records)
        return records

def _cache_get(key: str):
    item = _READ_CACHE.get(key)
    if not item:
        return None
    if time.monotonic() - item[0] >= _READ_CACHE_TTL:
        _READ_CACHE.pop(key, None)
        return None
    return item[1]

def _cache_set(key: str, value):
    _READ_CACHE[key] = (time.monotonic(), value)
    return value

def _cache_invalidate(*keys: str):
    for key in keys:
        _READ_CACHE.pop(key, None)


def get_client():
    global _client
    if _client is not None:
        return _client

    if GOOGLE_OAUTH_REFRESH_TOKEN and GOOGLE_OAUTH_CLIENT_ID and GOOGLE_OAUTH_CLIENT_SECRET:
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
        print(f"[MarketDiag] Google service account: {info.get('client_email', '<missing>')}", flush=True)
        print(f"[MarketDiag] Market spreadsheet ID: {MARKET_SPREADSHEET_ID}", flush=True)
        creds = Credentials.from_service_account_info(info, scopes=SCOPES)
    else:
        creds = Credentials.from_service_account_file(GOOGLE_SERVICE_ACCOUNT_FILE, scopes=SCOPES)

    # Temporary Market access diagnostic: verify the same runtime credential can
    # resolve the target file through both Drive and Sheets APIs.
    try:
        session = AuthorizedSession(creds)
        file_id = str(MARKET_SPREADSHEET_ID or "").strip()
        drive_resp = session.get(
            f"https://www.googleapis.com/drive/v3/files/{file_id}",
            params={"fields": "id,name,mimeType,trashed,driveId"},
            timeout=15,
        )
        print(
            f"[MarketDiag] Drive files.get status={drive_resp.status_code} body={drive_resp.text[:500]}",
            flush=True,
        )
        sheets_resp = session.get(
            f"https://sheets.googleapis.com/v4/spreadsheets/{file_id}",
            params={"fields": "spreadsheetId,properties.title,sheets.properties.title"},
            timeout=15,
        )
        print(
            f"[MarketDiag] Sheets spreadsheets.get status={sheets_resp.status_code} body={sheets_resp.text[:500]}",
            flush=True,
        )
        values_resp = session.get(
            f"https://sheets.googleapis.com/v4/spreadsheets/{file_id}/values/{urllib.parse.quote(MARKET_SHEET_NAME, safe='')}!A1:O12",
            params={"valueRenderOption": "UNFORMATTED_VALUE"},
            timeout=15,
        )
        print(
            f"[MarketDiag] Sheets values.get status={values_resp.status_code} body={values_resp.text[:5000]}",
            flush=True,
        )
        list_resp = session.get(
            "https://www.googleapis.com/drive/v3/files",
            params={
                "q": "mimeType='application/vnd.google-apps.spreadsheet' and trashed=false",
                "pageSize": 20,
                "fields": "files(id,name,mimeType,driveId,owners(emailAddress),trashed,webViewLink,resourceKey)",
                "includeItemsFromAllDrives": "true",
                "supportsAllDrives": "true",
                "corpora": "allDrives",
            },
            timeout=15,
        )
        print(
            f"[MarketDiag] Drive files.list status={list_resp.status_code} body={list_resp.text[:4000]}",
            flush=True,
        )
        exact_list = session.get(
            "https://www.googleapis.com/drive/v3/files",
            params={
                "q": "name = 'New Fixxx Market_Value_System_Caleris_Masters_MARKET_VALUE_SCORE_REPAIRED' and mimeType = 'application/vnd.google-apps.spreadsheet' and trashed = false",
                "pageSize": 10,
                "fields": "files(id,name,mimeType,driveId,owners(emailAddress),trashed,webViewLink,resourceKey,permissions(id,type,emailAddress,role))",
                "includeItemsFromAllDrives": "true",
                "supportsAllDrives": "true",
                "corpora": "allDrives",
            },
            timeout=15,
        )
        print(
            f"[MarketDiag] Drive name-list status={exact_list.status_code} body={exact_list.text[:8000]}",
            flush=True,
        )
        target_json = exact_list.json() if exact_list.ok else {}
        target_files = [item for item in target_json.get("files", []) if item.get("id") == file_id]
        resource_key = target_files[0].get("resourceKey") if target_files else None
        print(f"[MarketDiag] TARGET_META from exact-list resource_key={resource_key!r} target_found={bool(target_files)}", flush=True)
        resource_header = f"{file_id}/{resource_key}" if resource_key else None
        market_headers = {"X-Goog-Drive-Resource-Keys": resource_header} if resource_header else {}
        market_get = session.get(
            f"https://www.googleapis.com/drive/v3/files/{file_id}",
            params={
                "fields": "id,name,mimeType,driveId,trashed,webViewLink,resourceKey",
                "supportsAllDrives": "true",
            },
            headers=market_headers,
            timeout=15,
        )
        print(
            f"[MarketDiag] Drive files.get+resourceKey status={market_get.status_code} resource_key={resource_key!r} body={market_get.text[:3000]}",
            flush=True,
        )
        market_values = session.get(
            f"https://sheets.googleapis.com/v4/spreadsheets/{file_id}/values/{urllib.parse.quote(MARKET_SHEET_NAME, safe='')}!A1:O12",
            params={"valueRenderOption": "UNFORMATTED_VALUE"},
            headers=market_headers,
            timeout=15,
        )
        print(
            f"[MarketDiag] Sheets values.get+resourceKey status={market_values.status_code} body={market_values.text[:3000]}",
            flush=True,
        )
        try:
            gviz_url = (
                f"https://docs.google.com/spreadsheets/d/{file_id}/gviz/tq"
                f"?tqx=out:csv&sheet={urllib.parse.quote(MARKET_SHEET_NAME, safe='')}"
            )
            with urlopen(Request(gviz_url, headers={"User-Agent": "VreeoBot/1.0"}), timeout=15) as gviz_resp:
                gviz_raw = gviz_resp.read().decode("utf-8-sig")
            print(
                f"[MarketDiag] gviz status=200 bytes={len(gviz_raw)} head={gviz_raw[:1000]!r}",
                flush=True,
            )
        except Exception as exc:
            print(f"[MarketDiag] gviz probe failed: {type(exc).__name__}: {exc}", flush=True)
        try:
            export_url = (
                f"https://docs.google.com/spreadsheets/d/{file_id}/export"
                f"?format=csv&sheet={urllib.parse.quote(MARKET_SHEET_NAME, safe='')}"
            )
            with urlopen(Request(export_url, headers={"User-Agent": "VreeoBot/1.0"}), timeout=15) as export_resp:
                export_raw = export_resp.read()
            print(
                f"[MarketDiag] public export status=200 bytes={len(export_raw)} head={export_raw[:300]!r}",
                flush=True,
            )
        except Exception as exc:
            print(f"[MarketDiag] public export probe failed: {type(exc).__name__}: {exc}", flush=True)
        # Target-only compatibility diagnostics.
        try:
            v2 = session.get(
                f"https://www.googleapis.com/drive/v2/files/{file_id}",
                params={"alt": "json", "fields": "id,title,mimeType,resourceKey,labels,modifiedDate"},
                timeout=15,
            )
            print(f"[MarketDiag] Drive v2 files.get status={v2.status_code} body={v2.text[:2500]}", flush=True)
        except Exception as v2_exc:
            print(f"[MarketDiag] Drive v2 probe failed: {type(v2_exc).__name__}: {v2_exc}", flush=True)
        try:
            perms = session.get(
                f"https://www.googleapis.com/drive/v3/files/{file_id}/permissions",
                params={"pageSize": 100, "supportsAllDrives": "true", "fields": "permissions(id,type,emailAddress,role,allowFileDiscovery,pendingOwner,expirationTime)"},
                timeout=15,
            )
            print(f"[MarketDiag] permissions.list status={perms.status_code} body={perms.text[:4000]}", flush=True)
        except Exception as perm_exc:
            print(f"[MarketDiag] permissions.list probe failed: {type(perm_exc).__name__}: {perm_exc}", flush=True)
        # Compare the same credential against configured spreadsheets.
        for probe_name, probe_id in {
            "MAIN": SPREADSHEET_ID,
            "MEMBERS": MEMBERS_SPREADSHEET_ID,
            "DEVELOPMENT": DEVELOPMENT_SPREADSHEET_ID,
        }.items():
            if not str(probe_id or "").strip() or str(probe_id).strip() == file_id:
                continue
            try:
                probe = session.get(
                    f"https://www.googleapis.com/drive/v3/files/{probe_id}",
                    params={"fields": "id,name,mimeType,driveId,trashed,webViewLink,resourceKey,capabilities"},
                    timeout=15,
                )
                print(f"[MarketDiag] PROBE {probe_name} drive.files.get status={probe.status_code} body={probe.text[:1800]}", flush=True)
                if probe.ok:
                    probe_sheets = session.get(
                        f"https://sheets.googleapis.com/v4/spreadsheets/{probe_id}",
                        params={"fields": "spreadsheetId,properties.title,sheets.properties.title"},
                        timeout=15,
                    )
                    print(f"[MarketDiag] PROBE {probe_name} sheets.get status={probe_sheets.status_code} body={probe_sheets.text[:1800]}", flush=True)
            except Exception as probe_exc:
                print(f"[MarketDiag] PROBE {probe_name} failed: {type(probe_exc).__name__}: {probe_exc}", flush=True)
    except Exception as exc:
        print(f"[MarketDiag] API access diagnostic failed: {type(exc).__name__}: {exc}", flush=True)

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

    # Sheet lama mungkin dibuat waktu header masih lebih pendek (kolom fisiknya
    # kekunci di jumlah lama) -> expand dulu kolomnya + lengkapin header baru
    # kalau ternyata kurang, biar gak APIError pas nulis ke kolom yang baru.
    if ws.col_count < len(header):
        ws.resize(cols=len(header))
    existing_header = ws.row_values(1)
    if len(existing_header) < len(header):
        ws.update(f"A1", [header])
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
    _cache_invalidate(f"absen:{guild_id}:{absen_day}")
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
    key = f"absen:{guild_id}:{absen_day}"
    cached = _cache_get(key)
    if cached is not None:
        return cached
    if _SUPABASE_READ_MODE == "read":
        q = f"?guild_id=eq.{urllib.parse.quote(str(guild_id), safe='')}&absen_day=eq.{urllib.parse.quote(str(absen_day), safe='')}&select=discord_user_id"
        sb = supabase_select("absences", q)
        if isinstance(sb, list):
            return _cache_set(key, {str(row.get("discord_user_id", "")) for row in sb if row.get("discord_user_id")})
    ws = get_absen_sheet()
    records = ws.get_all_values()
    result = set()
    for row in records[1:]:
        if len(row) >= 7 and row[0] == guild_id and row[1] == absen_day:
            result.add(row[6])
    return _cache_set(key, result)

def get_guild_config(guild_id: str) -> dict | None:
    key = f"guild_config:{guild_id}"
    cached = _cache_get(key)
    if cached is not None:
        return cached

    if _SUPABASE_READ_MODE == "read":
        sb = supabase_select(
            "guild_configs",
            f"?guild_id=eq.{urllib.parse.quote(str(guild_id), safe='')}&limit=1",
        )
        if isinstance(sb, list) and sb:
            row = sb[0]
            return _cache_set(key, {
                "row": 0,
                "guild_id": row.get("guild_id", ""),
                "channel_id": row.get("absen_channel_id") or "",
                "role_id": row.get("target_role_id") or "",
                "reminder_hour": "" if row.get("reminder_hour") is None else str(row["reminder_hour"]),
                "reminder_minute": "" if row.get("reminder_minute") is None else str(row["reminder_minute"]),
                "reminder_enabled": "TRUE" if row.get("reminder_enabled") else "FALSE",
                "absen_message": row.get("absen_message") or DEFAULT_MESSAGE,
                "current_round": "" if row.get("current_round") is None else str(row["current_round"]),
                "highlight_channel_id": row.get("highlight_channel_id") or "",
                "onboarding_enabled": "TRUE" if row.get("onboarding_enabled") else "FALSE",
                "onboarding_message": row.get("onboarding_message") or DEFAULT_ONBOARDING_MESSAGE,
            })
        print(f"Supabase guild_config missing/unavailable for {guild_id}; falling back to Sheets.")

    ws = get_config_sheet()
    records = ws.get_all_values()
    sheet_cfg = None
    for idx, row in enumerate(records[1:], start=2):
        if row and row[0] == guild_id:
            sheet_cfg = {
                "row": idx,
                "guild_id": row[0],
                "channel_id": row[1] if len(row) > 1 else "",
                "role_id": row[2] if len(row) > 2 else "",
                "reminder_hour": row[3] if len(row) > 3 else "",
                "reminder_minute": row[4] if len(row) > 4 else "",
                "reminder_enabled": row[5] if len(row) > 5 else "FALSE",
                "absen_message": row[6] if len(row) > 6 and row[6] else DEFAULT_MESSAGE,
                "current_round": row[7] if len(row) > 7 else "",
                "highlight_channel_id": row[8] if len(row) > 8 else "",
                "onboarding_enabled": row[9] if len(row) > 9 else "FALSE",
                "onboarding_message": row[10] if len(row) > 10 and row[10] else DEFAULT_ONBOARDING_MESSAGE,
            }
            break

    if _SUPABASE_READ_MODE == "shadow":
        sb = supabase_select(
            "guild_configs",
            f"?guild_id=eq.{urllib.parse.quote(str(guild_id), safe='')}&limit=1",
        )
        sb_cfg = sb[0] if isinstance(sb, list) and sb else None
        if sb_cfg and sheet_cfg:
            normalized = {
                "channel_id": sb_cfg.get("absen_channel_id") or "",
                "role_id": sb_cfg.get("target_role_id") or "",
                "reminder_hour": "" if sb_cfg.get("reminder_hour") is None else str(sb_cfg["reminder_hour"]),
                "reminder_minute": "" if sb_cfg.get("reminder_minute") is None else str(sb_cfg["reminder_minute"]),
                "reminder_enabled": "TRUE" if sb_cfg.get("reminder_enabled") else "FALSE",
                "absen_message": sb_cfg.get("absen_message") or DEFAULT_MESSAGE,
                "current_round": "" if sb_cfg.get("current_round") is None else str(sb_cfg["current_round"]),
                "highlight_channel_id": sb_cfg.get("highlight_channel_id") or "",
                "onboarding_enabled": "TRUE" if sb_cfg.get("onboarding_enabled") else "FALSE",
                "onboarding_message": sb_cfg.get("onboarding_message") or DEFAULT_ONBOARDING_MESSAGE,
            }
            mismatch = [k for k in normalized if str(sheet_cfg.get(k, "")) != str(normalized[k])]
            if mismatch:
                print(f"Supabase shadow mismatch guild_config {guild_id}: {mismatch}")
    return _cache_set(key, sheet_cfg)


def upsert_guild_config(guild_id: str, **fields):
    _cache_invalidate(f"guild_config:{guild_id}")
    ws = get_config_sheet()
    records = ws.get_all_values()
    cfg = None
    for idx, row in enumerate(records[1:], start=2):
        if row and row[0] == guild_id:
            cfg = {
                "row": idx,
                "guild_id": row[0],
                "channel_id": row[1] if len(row) > 1 else "",
                "role_id": row[2] if len(row) > 2 else "",
                "reminder_hour": row[3] if len(row) > 3 else "",
                "reminder_minute": row[4] if len(row) > 4 else "",
                "reminder_enabled": row[5] if len(row) > 5 else "FALSE",
                "absen_message": row[6] if len(row) > 6 and row[6] else DEFAULT_MESSAGE,
                "current_round": row[7] if len(row) > 7 else "",
                "highlight_channel_id": row[8] if len(row) > 8 else "",
                "onboarding_enabled": row[9] if len(row) > 9 else "FALSE",
                "onboarding_message": row[10] if len(row) > 10 and row[10] else DEFAULT_ONBOARDING_MESSAGE,
            }
            break
    if cfg is None:
        ws.append_row([guild_id, "", "", "", "", "FALSE", "", "", "", "FALSE", ""])
        records = ws.get_all_values()
        cfg = {
            "row": len(records),
            "guild_id": guild_id,
            "channel_id": "",
            "role_id": "",
            "reminder_hour": "",
            "reminder_minute": "",
            "reminder_enabled": "FALSE",
            "absen_message": DEFAULT_MESSAGE,
            "current_round": "",
            "highlight_channel_id": "",
            "onboarding_enabled": "FALSE",
            "onboarding_message": DEFAULT_ONBOARDING_MESSAGE,
        }

    col_map = {
        "channel_id": 2, "role_id": 3, "reminder_hour": 4, "reminder_minute": 5,
        "reminder_enabled": 6, "absen_message": 7, "current_round": 8,
        "highlight_channel_id": 9, "onboarding_enabled": 10, "onboarding_message": 11,
    }
    merged = dict(cfg)
    for key, value in fields.items():
        if key in col_map:
            ws.update_cell(cfg["row"], col_map[key], str(value))
            merged[key] = str(value)

    sheets_bool = lambda v: str(v).strip().upper() == "TRUE"
    sheets_int = lambda v: int(float(v)) if str(v).strip() else None
    sheets_payload = {
        "guild_id": guild_id,
        "absen_channel_id": merged.get("channel_id") or None,
        "target_role_id": merged.get("role_id") or None,
        "reminder_hour": sheets_int(merged.get("reminder_hour", "")),
        "reminder_minute": sheets_int(merged.get("reminder_minute", "")),
        "reminder_enabled": sheets_bool(merged.get("reminder_enabled", "FALSE")),
        "absen_message": merged.get("absen_message") or DEFAULT_MESSAGE,
        "current_round": sheets_int(merged.get("current_round", "")),
        "highlight_channel_id": merged.get("highlight_channel_id") or None,
        "onboarding_enabled": sheets_bool(merged.get("onboarding_enabled", "FALSE")),
        "onboarding_message": merged.get("onboarding_message") or DEFAULT_ONBOARDING_MESSAGE,
    }
    supabase_upsert("guild_configs", [sheets_payload], "guild_id")


# ---------- Auto-react per channel ----------

def get_autoreact_sheet():
    return _get_or_create_worksheet(AUTOREACT_SHEET_NAME, AUTOREACT_HEADER)


def get_all_autoreact_config() -> dict[str, dict[str, list[str]]]:
    """Return auto-react config with optional Supabase shadow/read validation."""
    key = "autoreact_config_all"
    cached = _cache_get(key)
    if cached is not None:
        return cached

    if _SUPABASE_READ_MODE == "read":
        sb = supabase_select("autoreact_configs")
        if isinstance(sb, list) and sb:
            sb_result: dict[str, dict[str, list[str]]] = {}
            for row in sb:
                emojis = row.get("emojis") or []
                if isinstance(emojis, str):
                    try:
                        emojis = json.loads(emojis)
                    except Exception:
                        emojis = [item for item in emojis.split("|") if item]
                sb_result.setdefault(str(row.get("guild_id", "")), {})[str(row.get("channel_id", ""))] = list(emojis)
            return _cache_set(key, sb_result)
        print("Supabase autoreact_configs missing/unavailable; falling back to Sheets.")

    ws = get_autoreact_sheet()
    records = ws.get_all_values()
    result: dict[str, dict[str, list[str]]] = {}
    for row in records[1:]:
        if len(row) < 3 or not row[2]:
            continue
        guild_id, channel_id, emojis_str = row[0], row[1], row[2]
        result.setdefault(guild_id, {})[channel_id] = emojis_str.split("|")

    if _SUPABASE_READ_MODE == "shadow":
        sb = supabase_select("autoreact_configs")
        sb_result: dict[str, dict[str, list[str]]] = {}
        if isinstance(sb, list):
            for row in sb:
                emojis = row.get("emojis") or []
                if isinstance(emojis, str):
                    try:
                        emojis = json.loads(emojis)
                    except Exception:
                        emojis = [item for item in emojis.split("|") if item]
                sb_result.setdefault(str(row.get("guild_id", "")), {})[str(row.get("channel_id", ""))] = list(emojis)
        if sb_result != result:
            print("Supabase shadow mismatch autoreact_configs")
    return _cache_set(key, result)


def upsert_autoreact_channel(guild_id: str, channel_id: str, emojis: list[str]):
    _cache_invalidate("autoreact_config_all")
    ws = get_autoreact_sheet()
    records = ws.get_all_values()
    emojis_str = "|".join(emojis)
    for idx, row in enumerate(records[1:], start=2):
        if len(row) >= 2 and row[0] == guild_id and row[1] == channel_id:
            ws.update_cell(idx, 3, emojis_str)
            supabase_upsert(
                "autoreact_configs",
                [{"guild_id": guild_id, "channel_id": channel_id, "emojis": emojis}],
                "guild_id,channel_id",
            )
            return
    ws.append_row([guild_id, channel_id, emojis_str])
    supabase_upsert(
        "autoreact_configs",
        [{"guild_id": guild_id, "channel_id": channel_id, "emojis": emojis}],
        "guild_id,channel_id",
    )


def remove_autoreact_channel(guild_id: str, channel_id: str):
    _cache_invalidate("autoreact_config_all")
    ws = get_autoreact_sheet()
    records = ws.get_all_values()
    for idx, row in enumerate(records[1:], start=2):
        if len(row) >= 2 and row[0] == guild_id and row[1] == channel_id:
            ws.delete_rows(idx)
            supabase_delete(
                "autoreact_configs",
                f"?guild_id=eq.{urllib.parse.quote(str(guild_id), safe='')}&channel_id=eq.{urllib.parse.quote(str(channel_id), safe='')}",
            )
            return



# ---------- Kalender race (round + sirkuit, diisi sekali per season) ----------

def get_calendar_sheet():
    return _get_or_create_worksheet(CALENDAR_SHEET_NAME, CALENDAR_HEADER)


def get_calendar(guild_id: str) -> list[dict]:
    """Return list [{'round': '1', 'circuit': 'Monaco'}, ...] urut berdasarkan Round (numerik)."""
    key = f"calendar:{guild_id}"
    cached = _cache_get(key)
    if cached is not None:
        return cached
    if _SUPABASE_READ_MODE == "read":
        gid = urllib.parse.quote(str(guild_id), safe="")
        sb = supabase_select("calendar", f"?guild_id=eq.{gid}&select=round,circuit&order=round.asc")
        if isinstance(sb, list):
            result = [
                {"round": str(row.get("round", "")), "circuit": row.get("circuit") or ""}
                for row in sb
            ]
            return _cache_set(key, result)
    ws = get_calendar_sheet()
    records = ws.get_all_values()
    result = []
    for row in records[1:]:
        if len(row) >= 3 and row[0] == guild_id:
            result.append({"round": row[1], "circuit": row[2]})
    try:
        result.sort(key=lambda r: int(r["round"]))
    except ValueError:
        pass
    return _cache_set(key, result)


def replace_calendar(guild_id: str, rounds: list[tuple[str, str]]):
    """Hapus kalender lama buat guild ini, ganti total sama list baru [(round, circuit), ...]."""
    ws = get_calendar_sheet()
    records = ws.get_all_values()
    rows_to_delete = [idx for idx, row in enumerate(records[1:], start=2) if row and row[0] == guild_id]
    for idx in reversed(rows_to_delete):
        ws.delete_rows(idx)
    new_rows = [[guild_id, r, c] for r, c in rounds]
    if new_rows:
        ws.append_rows(new_rows)
    _cache_invalidate(f"calendar:{guild_id}")
    supabase_delete("calendar", f"?guild_id=eq.{urllib.parse.quote(str(guild_id), safe='')}")
    if new_rows:
        supabase_upsert("calendar", [{"guild_id": guild_id, "round": str(r), "circuit": c} for r, c in rounds], "guild_id,round")


def update_calendar_circuit(guild_id: str, round_no: str, new_circuit: str) -> bool:
    """Edit nama sirkuit buat 1 round yang udah ada. Return False kalau round-nya gak ketemu."""
    ws = get_calendar_sheet()
    records = ws.get_all_values()
    for idx, row in enumerate(records[1:], start=2):
        if len(row) >= 2 and row[0] == guild_id and row[1] == round_no:
            ws.update_cell(idx, 3, new_circuit)
            _cache_invalidate(f"calendar:{guild_id}")
            supabase_upsert("calendar", [{"guild_id": guild_id, "round": str(round_no), "circuit": new_circuit}], "guild_id,round")
            return True
    return False


def add_calendar_round(guild_id: str, round_no: str, circuit: str):
    """Tambah 1 round baru, tanpa nyentuh round yang udah ada."""
    ws = get_calendar_sheet()
    ws.append_row([guild_id, round_no, circuit])


def advance_calendar_current(guild_id: str, completed_round: str) -> dict | None:
    """Advance current round only when the imported race matches the current calendar round."""
    rounds = get_calendar(guild_id)
    current_cfg = get_guild_config(guild_id)
    current = current_cfg.get("current_round") if current_cfg else ""
    if str(current) != str(completed_round):
        return None
    idx = next((i for i, item in enumerate(rounds) if str(item["round"]) == str(completed_round)), -1)
    if idx < 0 or idx + 1 >= len(rounds):
        return None
    next_round = rounds[idx + 1]
    upsert_guild_config(guild_id, current_round=next_round["round"])
    return next_round

def remove_calendar_round(guild_id: str, round_no: str) -> bool:
    """Hapus 1 round dari kalender. Return False kalau round-nya gak ketemu."""
    ws = get_calendar_sheet()
    records = ws.get_all_values()
    for idx, row in enumerate(records[1:], start=2):
        if len(row) >= 2 and row[0] == guild_id and row[1] == round_no:
            ws.delete_rows(idx)
            _cache_invalidate(f"calendar:{guild_id}")
            supabase_delete("calendar", f"?guild_id=eq.{urllib.parse.quote(str(guild_id), safe='')}&round=eq.{urllib.parse.quote(str(round_no), safe='')}")
            return True
    return False


# ---------- Highlight channel (repost otomatis kalau reaksi nyampe threshold) ----------

def get_highlight_sheet():
    return _get_or_create_worksheet(HIGHLIGHT_SHEET_NAME, HIGHLIGHT_HEADER)


def get_all_highlight_watch() -> dict[str, dict[str, int]]:
    """Return all highlight watches with a short shared read cache."""
    key = "highlight_watch_all"
    cached = _cache_get(key)
    if cached is not None:
        return cached
    if _SUPABASE_READ_MODE == "read":
        sb = supabase_select("highlight_configs", "?select=guild_id,channel_id,threshold")
        if isinstance(sb, list):
            result = {}
            for row in sb:
                try:
                    result.setdefault(str(row.get("guild_id", "")), {})[str(row.get("channel_id", ""))] = int(row.get("threshold"))
                except (TypeError, ValueError):
                    continue
            return _cache_set(key, result)
    ws = get_highlight_sheet()
    records = ws.get_all_values()
    result = {}
    for row in records[1:]:
        if len(row) < 3 or not row[2]:
            continue
        try:
            result.setdefault(row[0], {})[row[1]] = int(row[2])
        except ValueError:
            continue
    return _cache_set(key, result)

def upsert_highlight_watch(guild_id: str, channel_id: str, threshold: int):
    _cache_invalidate("highlight_watch_all")
    ws = get_highlight_sheet()
    records = ws.get_all_values()
    for idx, row in enumerate(records[1:], start=2):
        if len(row) >= 2 and row[0] == guild_id and row[1] == channel_id:
            ws.update_cell(idx, 3, str(threshold))
            supabase_upsert("highlight_configs", [{"guild_id": guild_id, "channel_id": channel_id, "threshold": int(threshold)}], "guild_id,channel_id")
            return
    ws.append_row([guild_id, channel_id, str(threshold)])
    supabase_upsert("highlight_configs", [{"guild_id": guild_id, "channel_id": channel_id, "threshold": int(threshold)}], "guild_id,channel_id")

def remove_highlight_watch(guild_id: str, channel_id: str):
    _cache_invalidate("highlight_watch_all")
    ws = get_highlight_sheet()
    records = ws.get_all_values()
    for idx, row in enumerate(records[1:], start=2):
        if len(row) >= 2 and row[0] == guild_id and row[1] == channel_id:
            ws.delete_rows(idx)
            supabase_delete("highlight_configs", f"?guild_id=eq.{urllib.parse.quote(str(guild_id), safe='')}&channel_id=eq.{urllib.parse.quote(str(channel_id), safe='')}")
            return

def get_license_sheet():
    sh = get_client().open_by_key(LICENSE_SPREADSHEET_ID)
    return sh.worksheet(LICENSE_SHEET_NAME)


def get_license_data(nickname: str) -> dict | None:
    """Cari 1 baris berdasarkan Nickname (case-insensitive)."""
    target = nickname.strip().casefold()
    if _SUPABASE_READ_MODE == "read":
        drivers = supabase_select("drivers", f"?current_name=ilike.{urllib.parse.quote(target, safe='')}&select=id,current_name&limit=1")
        if isinstance(drivers, list) and drivers:
            driver = drivers[0]
            rows = supabase_select("licenses", f"?driver_id=eq.{urllib.parse.quote(str(driver.get('id')), safe='')}&limit=1")
            if isinstance(rows, list) and rows:
                row = rows[0]
                raw_source = row.get("raw_snapshot") if isinstance(row.get("raw_snapshot"), dict) else {}
                raw = {str(k).strip().casefold(): v for k, v in raw_source.items()}
                return {
                    "nickname": raw.get("nickname") or driver.get("current_name") or nickname.strip(),
                    "absen": str(raw.get("absen", "")),
                    "poster": str(raw.get("poster", "")),
                    "klasemen": str(raw.get("klasemen", "")),
                    "wdc": str(raw.get("wdc", "")),
                    "total": str(raw.get("total poin", row.get("points", ""))),
                    "lisensi": str(raw.get("lisensi", row.get("license_tier", ""))),
                }
    ws = get_license_sheet()
    records = ws.get_all_values()
    def cell(row, i):
        return row[i].strip() if len(row) > i else ""
    for row in records[2:]:
        if not row or not row[0]:
            continue
        if row[0].strip().lower() == target:
            return {"nickname": row[0].strip(), "absen": cell(row,1), "poster": cell(row,2), "klasemen": cell(row,3), "wdc": cell(row,4), "total": cell(row,5), "lisensi": cell(row,6)}
    return None

def get_market_sheet():
    sh = get_client().open_by_key(MARKET_SPREADSHEET_ID)
    return sh.worksheet(MARKET_SHEET_NAME)


def _parse_mv(raw) -> float | None:
    """
    Terima angka mentah (dari UNFORMATTED_VALUE) ATAU string.
    Kalau masih string, dukung format Indonesia: titik = ribuan, koma = desimal
    (mis. "58.125" -> 58125, "58.125,5" -> 58125.5).
    """
    if raw is None or raw == "":
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    try:
        cleaned = str(raw).replace("¢", "").replace("p", "").strip()
        cleaned = cleaned.replace(".", "").replace(",", ".")
        return float(cleaned)
    except (ValueError, TypeError):
        return None


MARKET_DATA_END_MARKER = "SCORING RULES"
MARKET_OVERVIEW_MARKER = "MARKET VALUE OVERVIEW"


def _num_or_none(row, i):
    return row[i] if len(row) > i and row[i] != "" else None


def sync_market_overall_values() -> None:
    """Refresh Driver Overall Skill without hammering Sheets on every command."""
    global _MARKET_SYNC_AT
    now = time.monotonic()
    if now - _MARKET_SYNC_AT < _MARKET_SYNC_TTL:
        return
    if not _MARKET_SYNC_LOCK.acquire(blocking=False):
        # Another command is already doing the refresh. Its result is good
        # enough for this read; never queue a second 25-sheet fan-out.
        return
    try:
        now = time.monotonic()
        if now - _MARKET_SYNC_AT < _MARKET_SYNC_TTL:
            return
        market_ws = get_market_sheet()
        records = market_ws.get_all_values(value_render_option="UNFORMATTED_VALUE")
        dev_sh = get_development_spreadsheet()
        driver_sheets = {ws.title.strip().casefold(): ws for ws in dev_sh.worksheets()}

        updates = []
        for idx, row in enumerate(records[6:], start=7):
            if not row or not row[0]:
                continue
            if str(row[0]).strip().upper() == MARKET_DATA_END_MARKER:
                break
            role = str(row[1]).strip().casefold() if len(row) > 1 else ""
            if role != "driver":
                continue
            ws = driver_sheets.get(str(row[0]).strip().casefold())
            if not ws:
                continue
            try:
                value = ws.acell("L5", value_render_option="UNFORMATTED_VALUE").value
                overall = float(value) if value not in ("", None) else None
                if overall is not None:
                    updates.append((idx, overall))
            except Exception:
                continue

        for idx, overall in updates:
            market_ws.update_cell(idx, 6, overall)
        _MARKET_SYNC_AT = time.monotonic()
        _invalidate_market_cache()
    finally:
        _MARKET_SYNC_LOCK.release()


def _sync_market_race_scores_once(
    performance: dict[str, float],
    achievement: dict[str, float],
) -> None:
    """Write only Race Input-owned Market Value fields: E=Performance and G=Achievement."""
    ws = get_market_sheet()
    value_records = ws.get_all_values(value_render_option="UNFORMATTED_VALUE")

    updates: list[dict] = []
    for idx, row in enumerate(value_records[6:], start=7):
        if not row or not row[0]:
            continue
        if str(row[0]).strip().upper() == MARKET_DATA_END_MARKER:
            break
        if len(row) < 2 or str(row[1]).strip().casefold() != "driver":
            continue

        key = str(row[0]).strip().casefold()
        updates.append({"range": f"E{idx}", "values": [[performance.get(key, 0.0)]]})
        updates.append({"range": f"G{idx}", "values": [[achievement.get(key, 0.0)]]})

    if updates:
        ws.batch_update(updates)

    _invalidate_market_cache()


def sync_market_race_scores(
    performance: dict[str, float],
    achievement: dict[str, float],
) -> None:
    """Sync only E/G. Race Input never writes F/H/I/J/K/L/M/N/O."""
    last_error = None
    for attempt in range(4):
        try:
            _sync_market_race_scores_once(performance, achievement)
            return
        except Exception as exc:
            last_error = exc
            if attempt < 3:
                time.sleep(2 ** attempt)
    raise RuntimeError("Market Value race sync gagal setelah beberapa percobaan.") from last_error


def get_market_data(nickname: str) -> dict | None:
    """Read one Market Value profile directly from the live Market Value Sheet."""
    target = nickname.strip().casefold()
    records = _market_records()

    def cell(row, i):
        return str(row[i]).strip() if len(row) > i and row[i] != "" else ""

    for row in records[6:]:
        if not row or row[0] == "":
            continue
        first_cell = str(row[0]).strip()
        if first_cell.upper() == MARKET_DATA_END_MARKER:
            break
        if first_cell.casefold() == target:
            return {
                "nickname": first_cell,
                "role": cell(row, 1),
                "license_tier": cell(row, 2),
                "contract": cell(row, 3),
                "performance": _num_or_none(row, 4),
                "skill": _num_or_none(row, 5),
                "achievement": _num_or_none(row, 6),
                "activity": _num_or_none(row, 7),
                "license_score": _num_or_none(row, 8),
                "contract_score": _num_or_none(row, 9),
                "mv_score": _num_or_none(row, 10),
                "market_value": _num_or_none(row, 11),
                "previous_mv": _num_or_none(row, 12),
                "mv_change": _num_or_none(row, 13),
            }
    return None


def get_market_top(limit: int | None = None, role: str | None = None) -> list[dict]:
    """Return Market Value leaderboard directly from the live Market Value Sheet."""
    records = _market_records()
    rows = []
    role_target = role.strip().casefold() if role else None

    for row in records[6:]:
        if not row or row[0] == "":
            continue
        first_cell = str(row[0]).strip()
        if first_cell.upper() == MARKET_DATA_END_MARKER:
            break
        row_role = str(row[1]).strip() if len(row) > 1 and row[1] != "" else ""
        if role_target and row_role.casefold() != role_target:
            continue
        rows.append({
            "nickname": first_cell,
            "role": row_role,
            "market_value": _parse_mv(row[11]) if len(row) > 11 else None,
        })

    rows.sort(key=lambda r: (r["market_value"] is None, -(r["market_value"] or 0)))
    return rows if limit is None else rows[:limit]


def get_market_rules() -> list[tuple[str, str]]:
    """Read the Scoring Rules section directly from the live Market Value Sheet."""
    records = _market_records()
    rules = []
    in_section = False
    for row in records:
        if not row or row[0] == "":
            continue
        label = str(row[0]).strip()
        if label.upper() == MARKET_DATA_END_MARKER:
            in_section = True
            continue
        if label.upper() == MARKET_OVERVIEW_MARKER:
            break
        if in_section:
            rules.append((label, str(row[1]).strip() if len(row) > 1 and row[1] != "" else ""))
    return rules


def get_market_overview() -> list[tuple[str, object]]:
    """Baca section 'MARKET VALUE OVERVIEW' di spreadsheet (Metric | Value)."""
    records = _market_records()
    overview: list[tuple[str, object]] = []
    in_section = False
    for row in records:
        if not row or row[0] == "":
            continue
        label = str(row[0]).strip()
        if label.upper() == MARKET_OVERVIEW_MARKER:
            in_section = True
            continue
        if in_section:
            if label.lower() == "metric":  # skip baris header "Metric | Value"
                continue
            value = row[1] if len(row) > 1 and row[1] != "" else None
            overview.append((label, value))
    return overview


# ---------- Member + Development access ----------

MEMBERS_HEADER = ["Discord User ID", "Member ID", "Nama", "Role", "Team", "Kategori", "Status"]


def get_development_spreadsheet():
    return get_client().open_by_key(DEVELOPMENT_SPREADSHEET_ID)


def get_development_config_sheet():
    return _get_or_create_worksheet(DEVELOPMENT_CONFIG_SHEET_NAME, DEVELOPMENT_CONFIG_HEADER)


def get_development_config() -> dict:
    key = "development_config"
    cached = _cache_get(key)
    if cached is not None:
        return cached
    if _SUPABASE_READ_MODE == "read":
        seasons = supabase_select("seasons", "?select=id,season_number&order=season_number.desc&limit=1")
        if isinstance(seasons, list) and seasons:
            season_id = seasons[0].get("id")
            season_number = int(seasons[0].get("season_number") or 1)
            cfg = supabase_select(
                "development_configs",
                f"?season_id=eq.{urllib.parse.quote(str(season_id), safe='')}&limit=1",
            )
            if isinstance(cfg, list) and cfg:
                row = cfg[0]
                return _cache_set(key, {
                    "season": season_number,
                    "open": bool(row.get("balancing_open")),
                    "period": int(row.get("current_period") or 1),
                    "team_cap": float(row.get("team_cap") or 80),
                    "driver_cap": float(row.get("driver_cap") or 55),
                })
    ws = get_development_config_sheet()
    records = ws.get_all_values()
    if len(records) < 2 or len(records[1]) < 5:
        ws.update("A1:E2", [
            DEVELOPMENT_CONFIG_HEADER,
            ["1", "FALSE", "1", "80", "55"],
        ])
        records = ws.get_all_values()
    row = records[1]
    return _cache_set(key, {
        "season": int(_num(row[0]) or 1),
        "open": str(row[1]).strip().upper() == "TRUE",
        "period": int(_num(row[2]) or 1),
        "team_cap": _num(row[3]) or 80,
        "driver_cap": _num(row[4]) or 55,
    })

def set_development_config(**fields):
    _cache_invalidate("development_config")
    with _development_write_lock:
        ws = get_development_config_sheet()
        cfg = get_development_config()
        values = {
            "season": cfg["season"],
            "open": "TRUE" if cfg["open"] else "FALSE",
            "period": cfg["period"],
            "team_cap": cfg["team_cap"],
            "driver_cap": cfg["driver_cap"],
        }
        values.update(fields)

        if "team_cap" in fields or "driver_cap" in fields:
            teams, drivers = _season_target_sheet_names()
            if "team_cap" in fields:
                team_cap = float(values["team_cap"])
                for name in teams:
                    rows = get_development_sheet(name).get_all_values(value_render_option="UNFORMATTED_VALUE")
                    used = _num(rows[2][6]) if len(rows) > 2 and len(rows[2]) > 6 else None
                    if used is not None and used > team_cap:
                        raise ValueError(f"Team cap {team_cap:g} lebih kecil dari Used TDP {used:g} pada {name}.")
            if "driver_cap" in fields:
                driver_cap = float(values["driver_cap"])
                for name in drivers:
                    rows = get_development_sheet(name).get_all_values(value_render_option="UNFORMATTED_VALUE")
                    used = _num(rows[2][6]) if len(rows) > 2 and len(rows[2]) > 6 else None
                    if used is not None and used > driver_cap:
                        raise ValueError(f"Driver cap {driver_cap:g} lebih kecil dari Used DDP {used:g} pada {name}.")

        ws.update("A2:E2", [[
            str(values["season"]),
            str(values["open"]).upper() if isinstance(values["open"], str) else ("TRUE" if values["open"] else "FALSE"),
            str(values["period"]),
            str(values["team_cap"]),
            str(values["driver_cap"]),
        ]])
        seasons = supabase_select("seasons", "?select=id,season_number&order=season_number.desc&limit=1")
        if isinstance(seasons, list) and seasons:
            supabase_upsert("development_configs", [{
                "season_id": seasons[0].get("id"),
                "balancing_open": str(values["open"]).strip().upper() == "TRUE" if isinstance(values["open"], str) else bool(values["open"]),
                "current_period": int(_num(values["period"]) or 1),
                "team_cap": float(_num(values["team_cap"]) or 80),
                "driver_cap": float(_num(values["driver_cap"]) or 55),
            }], "season_id")


def get_members_sheet():
    sh = get_client().open_by_key(MEMBERS_SPREADSHEET_ID)
    try:
        return sh.worksheet(MEMBERS_SHEET_NAME)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=MEMBERS_SHEET_NAME, rows=1000, cols=len(MEMBERS_HEADER))
        ws.append_row(MEMBERS_HEADER)
        return ws


def get_member_by_discord_id(discord_user_id: str) -> dict | None:
    target_id = re.sub(r"\D", "", str(discord_user_id))
    if _SUPABASE_READ_MODE == "read" and target_id:
        sb = supabase_select(
            "members",
            f"?discord_user_id=eq.{urllib.parse.quote(target_id, safe='')}&limit=1",
        )
        if isinstance(sb, list) and sb:
            row = sb[0]
            return {
                "discord_user_id": target_id,
                "member_id": str(row.get("member_id") or ""),
                "name": str(row.get("name") or "").strip(),
                "role": str(row.get("role") or "").strip(),
                "team": str(row.get("team_name") or "").strip(),
                "category": str(row.get("category") or "").strip(),
                "status": str(row.get("status") or "").strip(),
            }
    ws = get_members_sheet()
    records = ws.get_all_values()
    target_id = re.sub(r"\D", "", str(discord_user_id))
    for row in records[1:]:
        if len(row) < 7:
            continue
        sheet_id = re.sub(r"\D", "", str(row[0]))
        if sheet_id == target_id and target_id:
            return {
                "discord_user_id": sheet_id,
                "member_id": row[1].strip(),
                "name": row[2].strip(),
                "role": row[3].strip(),
                "team": row[4].strip(),
                "category": row[5].strip(),
                "status": row[6].strip(),
            }
    return None

def get_race_roster(division: str) -> dict[str, list[str]]:
    """Return the event roster from the Development workbook's team-block layout."""
    division_key = str(division or "").strip().casefold()
    cache_key = f"race_roster:{division_key}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    members = get_all_members()
    active = [
        m for m in members
        if m.get("status", "").strip().casefold() in {"", "active"}
    ]
    driver_members = [
        m for m in active
        if "driver" in m.get("category", "").casefold()
        or "driver" in m.get("role", "").casefold()
    ]
    team_names = sorted(
        {m["team"].strip() for m in active if m.get("team", "").strip()},
        key=str.casefold,
    )
    all_driver_names = sorted(
        {m["name"].strip() for m in driver_members if m.get("name", "").strip()},
        key=str.casefold,
    )

    try:
        workbook = get_development_spreadsheet()
        worksheets = workbook.worksheets()
        driver_by_key = {
            m["name"].strip().casefold(): m
            for m in driver_members
            if m.get("name", "").strip()
        }
        premio_drivers: set[str] = set()
        zwei_drivers: set[str] = set()
        division_teams: set[str] = set()

        # Development workbook uses a team sheet followed by that team's
        # driver sheets. A normal team has four driver slots: first two are
        # Premio and next two are Zwei. A short block (currently Ardent GP has
        # one driver) belongs to Zwei instead of accidentally becoming Premio
        # merely because it is the first sheet after the team.
        team_titles = {name.casefold() for name in team_names}
        for index, ws in enumerate(worksheets):
            team = next(
                (name for name in team_names if name.casefold() == ws.title.strip().casefold()),
                None,
            )
            if not team:
                continue

            block_drivers = []
            for driver_ws in worksheets[index + 1:]:
                title_key = driver_ws.title.strip().casefold()
                if title_key in team_titles:
                    break
                member = driver_by_key.get(title_key)
                if member:
                    block_drivers.append(member)
                # Ignore non-driver/support sheets inside the block.
                if len(block_drivers) >= 4:
                    break

            if len(block_drivers) >= 4:
                premio_block = block_drivers[:2]
                zwei_block = block_drivers[2:4]
            else:
                # A team with fewer than four active driver sheets is a
                # Zwei-only block. This prevents a one-driver team such as
                # Ardent GP from leaking into Premio.
                premio_block = []
                zwei_block = block_drivers

            for member in premio_block:
                premio_drivers.add(member["name"])
            for member in zwei_block:
                zwei_drivers.add(member["name"])

            if division_key == "premio" and premio_block:
                division_teams.add(team)
            elif division_key == "zwei" and zwei_block:
                division_teams.add(team)

        if division_key == "premio":
            selected_drivers = premio_drivers
            selected_teams = division_teams
        elif division_key == "zwei":
            selected_drivers = zwei_drivers
            selected_teams = division_teams
        else:
            selected_drivers = set(all_driver_names)
            selected_teams = set(team_names)

        result = {
            "drivers": sorted(selected_drivers, key=str.casefold),
            "teams": sorted(selected_teams or set(team_names), key=str.casefold),
        }
        if division_key not in {"premio", "zwei"} or result["drivers"]:
            return _cache_set(cache_key, result)
    except Exception:
        pass

    # Never silently broaden a selected division to all active drivers. If a
    # previous roster exists it is safer than changing the division behind the
    # user's back; otherwise return an explicit empty roster.
    if division_key in {"premio", "zwei"}:
        return {"drivers": [], "teams": []}
    return _cache_set(cache_key, {"drivers": all_driver_names, "teams": team_names})


def get_all_members() -> list[dict]:
    key = "all_members"
    cached = _cache_get(key)
    if cached is not None:
        return cached
    if _SUPABASE_READ_MODE == "read":
        sb = supabase_select("members", "?select=discord_user_id,member_id,name,role,team_name,category,status")
        if isinstance(sb, list):
            result = [{
                "discord_user_id": re.sub(r"\D", "", str(row.get("discord_user_id") or "")),
                "member_id": str(row.get("member_id") or ""),
                "name": str(row.get("name") or "").strip(),
                "role": str(row.get("role") or "").strip(),
                "team": str(row.get("team_name") or "").strip(),
                "category": str(row.get("category") or "").strip(),
                "status": str(row.get("status") or "").strip(),
            } for row in sb if str(row.get("name") or "").strip()]
            return _cache_set(key, result)
    ws = get_members_sheet()
    result = []
    for row in ws.get_all_values()[1:]:
        if len(row) < 7 or not row[2].strip():
            continue
        result.append({
            "discord_user_id": re.sub(r"\D", "", str(row[0])),
            "member_id": row[1].strip(),
            "name": row[2].strip(),
            "role": row[3].strip(),
            "team": row[4].strip(),
            "category": row[5].strip(),
            "status": row[6].strip(),
        })
    return _cache_set(key, result)


def get_member_by_name(name: str) -> dict | None:
    target = name.strip().casefold()
    if _SUPABASE_READ_MODE == "read" and target:
        sb = supabase_select("members", "?select=discord_user_id,member_id,name,role,team_name,category,status")
        if isinstance(sb, list):
            for row in sb:
                if str(row.get("name") or "").strip().casefold() == target:
                    return {
                        "discord_user_id": re.sub(r"\D", "", str(row.get("discord_user_id") or "")),
                        "member_id": str(row.get("member_id") or ""),
                        "name": str(row.get("name") or "").strip(),
                        "role": str(row.get("role") or "").strip(),
                        "team": str(row.get("team_name") or "").strip(),
                        "category": str(row.get("category") or "").strip(),
                        "status": str(row.get("status") or "").strip(),
                    }
    ws = get_members_sheet()
    for row in ws.get_all_values()[1:]:
        if len(row) < 7 or not row[2].strip():
            continue
        if row[2].strip().casefold() == target:
            return {
                "discord_user_id": re.sub(r"\D", "", str(row[0])),
                "member_id": row[1].strip(),
                "name": row[2].strip(),
                "role": row[3].strip(),
                "team": row[4].strip(),
                "category": row[5].strip(),
                "status": row[6].strip(),
            }
    return None


def is_admin_member(discord_user_id: str) -> bool:
    """Backend check: hanya member aktif dengan Role/Kategori Admin yang boleh memakai command admin."""
    member = get_member_by_discord_id(discord_user_id)
    if not member or not _is_active_member(member):
        return False
    return (
        member["category"].strip().lower() == "admin"
        or member["role"].strip().lower() == "admin"
    )


def get_development_sheet(sheet_name: str):
    sh = get_development_spreadsheet()
    try:
        return sh.worksheet(sheet_name)
    except gspread.WorksheetNotFound:
        target = sheet_name.strip().casefold()
        for ws in sh.worksheets():
            if ws.title.strip().casefold() == target:
                return ws
        raise


def _num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def read_driver_development(sheet_name: str) -> dict:
    if _SUPABASE_READ_MODE == "read":
        key = f"development:driver:{sheet_name.strip().casefold()}"
        cached = _cache_get(key)
        if cached is not None:
            return cached
        rows = supabase_select("development_targets", f"?target_type=eq.driver&target_key=eq.{urllib.parse.quote(sheet_name.strip().casefold(), safe='')}&select=dev_points,used_points,overall_skill,raw_snapshot&limit=1")
        if isinstance(rows, list) and rows:
            r = rows[0]
            raw = r.get("raw_snapshot") if isinstance(r.get("raw_snapshot"), dict) else {}
            source_rows = raw.get("rows") if isinstance(raw.get("rows"), list) else []
            skills = []
            for row in source_rows[4:12]:
                if isinstance(row, list) and len(row) >= 11 and row[0]:
                    skills.append({"name": row[0], "initial": _num(row[1]), "final": _num(row[10])})
            dev_point = _num(r.get("dev_points")) or 0
            used = _num(r.get("used_points")) or 0
            return _cache_set(key, {"dev_point": dev_point, "available_dp": dev_point-used, "used_dp": used, "overall": _num(r.get("overall_skill")), "skills": skills})
    ws = get_development_sheet(sheet_name)
    rows = ws.get_all_values(value_render_option="UNFORMATTED_VALUE")
    dev_point = _num(rows[2][4]) if len(rows) > 2 and len(rows[2]) > 4 else 0
    used = _num(rows[2][6]) if len(rows) > 2 and len(rows[2]) > 6 else 0
    available = (dev_point or 0) - (used or 0)
    overall = _num(rows[4][11]) if len(rows) > 4 and len(rows[4]) > 11 else None
    skills = []
    for row in rows[4:12]:
        if len(row) >= 11 and row[0]:
            skills.append({"name": row[0], "initial": _num(row[1]), "final": _num(row[10])})
    return {"dev_point": dev_point or 0, "available_dp": available, "used_dp": used or 0, "overall": overall, "skills": skills}

def sync_driver_overall_to_market(nickname: str, overall: float | None) -> bool:
    """Sync Driver Sheet L5 (Overall Skill) into Market Value column F with retries."""
    if overall is None:
        return False
    target = nickname.strip().casefold()
    last_error = None
    for attempt in range(4):
        try:
            ws = get_market_sheet()
            records = ws.get_all_values(value_render_option="UNFORMATTED_VALUE")
            for idx, row in enumerate(records[6:], start=7):
                if not row or not row[0]:
                    continue
                if str(row[0]).strip().casefold() != target:
                    continue
                if len(row) < 6:
                    ws.resize(cols=max(ws.col_count, 6))
                # Setting the same cell to the same value is idempotent, so
                # transient Sheets failures can safely be retried.
                ws.update_cell(idx, 6, overall)
                global _MARKET_SYNC_AT
                _MARKET_SYNC_AT = 0.0
                _invalidate_market_cache()
                return True
            return False
        except Exception as exc:
            last_error = exc
            if attempt < 3:
                time.sleep(2 ** attempt)
    if last_error:
        print(f"Market Overall Skill sync failed after retries for {nickname}: {last_error}")
    return False


def read_team_development(sheet_name: str, include_all_zwei: bool = False) -> dict:
    if _SUPABASE_READ_MODE == "read":
        key = f"development:team:{sheet_name.strip().casefold()}:{include_all_zwei}"
        cached = _cache_get(key)
        if cached is not None:
            return cached
        rows = supabase_select("development_targets", f"?target_type=eq.team&target_key=eq.{urllib.parse.quote(sheet_name.strip().casefold(), safe='')}&select=dev_points,used_points,raw_snapshot&limit=1")
        if isinstance(rows, list) and rows:
            r = rows[0]
            raw = r.get("raw_snapshot") if isinstance(r.get("raw_snapshot"), dict) else {}
            source_rows = raw.get("rows") if isinstance(raw.get("rows"), list) else []
            parts = []
            for row in source_rows[6:22]:
                if isinstance(row, list) and len(row) >= 11 and row[0]:
                    parts.append({"name": row[0], "initial": _num(row[1]), "final": _num(row[10])})
            excluded_zwei = set() if (include_all_zwei or sheet_name.strip().casefold() == "ardent gp") else {"race pace","qualifying pace","engine power"}
            zwei_parts = []
            for row in source_rows[27:43]:
                if isinstance(row, list) and len(row) >= 11 and row[0] and row[0].strip().casefold() not in excluded_zwei:
                    zwei_parts.append({"name": row[0], "initial": _num(row[1]), "final": _num(row[10])})
            dev_point = _num(r.get("dev_points")) or 0
            used = _num(r.get("used_points")) or 0
            return _cache_set(key, {"dev_point": dev_point, "available_dp": dev_point-used, "used_dp": used, "parts": parts, "zwei_parts": zwei_parts})
    ws = get_development_sheet(sheet_name)
    rows = ws.get_all_values(value_render_option="UNFORMATTED_VALUE")
    dev_point = _num(rows[2][4]) if len(rows) > 2 and len(rows[2]) > 4 else 0
    used = _num(rows[2][6]) if len(rows) > 2 and len(rows[2]) > 6 else 0
    available = (dev_point or 0) - (used or 0)
    parts = []
    for row in rows[6:22]:
        if len(row) >= 11 and row[0]:
            parts.append({"name": row[0], "initial": _num(row[1]), "final": _num(row[10])})
    zwei_parts = []
    excluded_zwei = set() if (include_all_zwei or sheet_name.strip().casefold() == "ardent gp") else {"race pace","qualifying pace","engine power"}
    for row in rows[27:43]:
        if len(row) >= 11 and row[0] and row[0].strip().casefold() not in excluded_zwei:
            zwei_parts.append({"name": row[0], "initial": _num(row[1]), "final": _num(row[10])})
    return {"dev_point": dev_point or 0, "available_dp": available, "used_dp": used or 0, "parts": parts, "zwei_parts": zwei_parts}

def get_leaderboard_data() -> dict:
    """Baca seluruh data Leaderboard, lalu urutkan numerik terbesar -> terkecil."""
    ws = get_development_sheet("Leaderboard")
    rows = ws.get_all_values(value_render_option="UNFORMATTED_VALUE")

    team_rows = []
    driver_rows = []
    section = None

    for row in rows:
        label = str(row[0]).strip().upper() if row else ""
        if label.startswith("TEAM") and "TOTAL UPGRADE" in label:
            section = "team"
            continue
        if label.startswith("DRIVER") and "TOTAL UPGRADE" in label:
            section = "driver"
            continue

        if section == "team":
            if len(row) >= 3 and str(row[1]).strip():
                value = _num(row[2])
                if value is not None:
                    team_rows.append({
                        "team": str(row[1]).strip(),
                        "total_upgrade": value,
                    })
        elif section == "driver":
            if len(row) >= 4 and str(row[2]).strip():
                value = _num(row[3])
                if value is not None:
                    driver_rows.append({
                        "team": str(row[1]).strip(),
                        "driver": str(row[2]).strip(),
                        "total_upgrade": value,
                    })

    team_rows.sort(key=lambda item: item["total_upgrade"], reverse=True)
    driver_rows.sort(key=lambda item: item["total_upgrade"], reverse=True)

    return {"teams": team_rows, "drivers": driver_rows}


def _is_active_member(member: dict) -> bool:
    return member["status"].strip().lower() in {"active", ""}


def add_development_points(sheet_name: str, scope: str, amount: int) -> dict:
    if scope not in {"team", "driver"}:
        raise ValueError("Scope Development tidak valid.")
    if amount < 10:
        raise ValueError("Request Dev Point minimal 10.")
    if not get_development_config()["open"]:
        raise ValueError("Development/Balance sedang ditutup.")
    with _development_write_lock:
        cfg = get_development_config()
        if not cfg["open"]:
            raise ValueError("Development/Balance sedang ditutup.")
        ws = get_development_sheet(sheet_name)
        rows, dev_point, used = _development_sheet_snapshot(ws, scope)
        ws.update("E3", [[dev_point + amount]])
        return {
            "dev_point": dev_point + amount,
            "used_dp": used,
            "available_dp": dev_point + amount - used,
        }

def sync_market_race_scores(
    performance: dict[str, float],
    achievement: dict[str, float],
    adjustments: dict[str, float] | None = None,
) -> None:
    """Sync race-derived Market Value inputs with idempotent retries."""
    last_error = None
    for attempt in range(4):
        try:
            _sync_market_race_scores_once(performance, achievement, adjustments)
            return
        except Exception as exc:
            last_error = exc
            if attempt < 3:
                time.sleep(2 ** attempt)
    raise RuntimeError("Market Value race sync gagal setelah beberapa percobaan.") from last_error



def apply_development_upgrades(sheet_name: str, scope: str, category: str | None, selections: list[tuple[str, int]]) -> dict:
    if not selections:
        raise ValueError("Tidak ada upgrade yang dipilih.")
    with _development_write_lock:
        cfg = get_development_config()
        if not cfg["open"]:
            raise ValueError("Development/Balance sedang ditutup.")
        period = cfg["period"]
        if period < 1 or period > 7:
            raise ValueError("Periode balancing aktif tidak valid.")
        ws = get_development_sheet(sheet_name)
        rows, dev_point, used = _development_sheet_snapshot(ws, scope)
        available = dev_point - used
        total = sum(amount for _, amount in selections)
        if any(not isinstance(amount, int) or amount <= 0 for _, amount in selections):
            raise ValueError("Setiap upgrade harus berupa angka bulat positif.")
        if total > available:
            raise ValueError(f"Upgrade ditolak: total {total} DP melebihi Available {available} DP.")
        cap = cfg["team_cap"] if scope == "team" else cfg["driver_cap"]
        if used + total > cap:
            raise ValueError(f"Upgrade ditolak: Development Cap {cap} akan terlewati ({used + total}).")

        targets = _development_rows(rows, scope, category)
        by_name = {row[0].strip().casefold(): (idx, row) for idx, row in targets}
        normalized = {}
        for name, amount in selections:
            key = name.strip().casefold()
            if key not in by_name:
                raise ValueError(f"Item Development tidak valid: {name}.")
            normalized[key] = normalized.get(key, 0) + amount

        period_col = 2 + period  # C=3 for period 1, ... I=9 for period 7
        updates = []
        for key, amount in normalized.items():
            row_idx, row = by_name[key]
            current = _num(row[period_col - 1]) or 0
            final = _num(row[10])
            if final is None:
                raise ValueError(f"Nilai Akhir untuk {row[0]} tidak valid.")
            if final + amount > 100:
                raise ValueError(f"Upgrade {row[0]} ditolak: Nilai Akhir akan melebihi 100.")
            col_letter = chr(ord("A") + period_col - 1)
            updates.append({"range": f"{col_letter}{row_idx}", "values": [[current + amount]]})

        # Satu batch write: kalau salah satu range gagal, request tidak diterapkan parsial.
        sh = get_development_spreadsheet()
        sh.values_batch_update({
            "valueInputOption": "USER_ENTERED",
            "data": updates,
        })
        try:
            _shadow_sync_development_target(
                sheet_name,
                scope,
                ws.get_all_values(value_render_option="UNFORMATTED_VALUE"),
                dev_point,
                used + total,
            )
        except Exception as exc:
            print(f"Supabase Development shadow sync error for {sheet_name}: {exc}")
        if scope == "driver":
            try:
                # Do not depend on the cached/stale formula result in L5 immediately
                # after the batch write. The Driver Skill "Nilai Akhir" cells are the
                # source values for Overall Skill, so calculate the same arithmetic
                # average directly from the freshly written Development data.
                updated = read_driver_development(sheet_name)
                finals = [
                    _num(item.get("final"))
                    for item in updated.get("skills", [])
                ]
                finals = [value for value in finals if value is not None]
                overall = (sum(finals) / len(finals)) if finals else None
                if overall is not None:
                    synced = sync_driver_overall_to_market(sheet_name, overall)
                    if not synced:
                        raise RuntimeError(
                            f"Driver {sheet_name!r} tidak ditemukan di Market Value."
                        )
                    updated["overall"] = overall
                else:
                    raise RuntimeError(
                        f"Overall Skill tidak dapat dihitung dari Development {sheet_name!r}."
                    )
            except Exception as exc:
                # Development write remains authoritative; Market sync is a secondary bridge.
                print(f"Market Overall Skill sync error for {sheet_name}: {exc}")
        return read_driver_development(sheet_name) if scope == "driver" else read_team_development(sheet_name)


def _season_target_sheet_names():
    members = get_members_sheet().get_all_values()
    teams, drivers = set(), set()
    for row in members[1:]:
        if len(row) < 7 or not _is_active_member({
            "status": row[6],
        }):
            continue
        if row[4].strip():
            teams.add(row[4].strip())
        if row[5].strip().casefold() == "driver" or row[3].strip().casefold() == "driver":
            if row[2].strip():
                drivers.add(row[2].strip())
    return sorted(teams), sorted(drivers)


def close_development_season() -> dict:
    with _development_write_lock:
        cfg = get_development_config()
        if cfg["open"]:
            raise ValueError("Tutup Development/Balance terlebih dahulu sebelum /tutup season.")
        sh = get_development_spreadsheet()
        teams, drivers = _season_target_sheet_names()
        targets = [(name, "team") for name in teams] + [(name, "driver") for name in drivers]
        if not targets:
            raise ValueError("Tidak ada target Team/Driver Development.")
        prepared = []
        for name, scope in targets:
            ws = get_development_sheet(name)
            rows = ws.get_all_values(value_render_option="UNFORMATTED_VALUE")
            blocks = [(7, 22), (28, 43)] if scope == "team" else [(5, 12)]
            for start, end in blocks:
                if len(rows) < end or any(len(rows[r - 1]) < 11 or not rows[r - 1][0] for r in range(start, end + 1)):
                    raise ValueError(f"Struktur sheet Development tidak valid: {name}.")
            prepared.append((ws, scope, rows))

        data = []
        for ws, scope, rows in prepared:
            blocks = [(7, 22), (28, 43)] if scope == "team" else [(5, 12)]
            for start, end in blocks:
                for row_no in range(start, end + 1):
                    final_value = _num(rows[row_no - 1][10])
                    if final_value is None:
                        raise ValueError(f"Nilai Akhir tidak valid di {ws.title}!K{row_no}.")
                    data.append({"range": f"'{ws.title}'!B{row_no}", "values": [[final_value]]})
                # C:I are the seven balancing periods. J (Total Upgrade) stays as a formula and recalculates to 0.
                data.append({"range": f"'{ws.title}'!C{start}:I{end}", "values": [[0] * 7 for _ in range(end - start + 1)]})

        # Satu spreadsheet-level batch untuk seluruh season rollover.
        data.append({
            "range": f"'{DEVELOPMENT_CONFIG_SHEET_NAME}'!A2:E2",
            "values": [[
                str(cfg["season"] + 1), "FALSE", "1",
                str(cfg["team_cap"]), str(cfg["driver_cap"]),
            ]],
        })
        sh.values_batch_update({
            "valueInputOption": "USER_ENTERED",
            "data": data,
        })
        return {"season": cfg["season"] + 1, "teams": len(teams), "drivers": len(drivers)}

def get_member_development_access(discord_user_id: str) -> dict | None:
    """Resolve the Development view allowed for one active member."""
    member = get_member_by_discord_id(str(discord_user_id))
    if not member or not _is_active_member(member):
        return None

    category = member.get("category", "").strip().casefold()
    role = member.get("role", "").strip().casefold()

    if category == "admin" or role == "admin":
        return {
            "member": member,
            "scope": "admin",
            "targets": get_admin_development_targets(),
        }

    if category == "driver" or role == "driver":
        return {
            "member": member,
            "scope": "driver",
            "development": read_driver_development(member["name"]),
        }

    team_roles = {
        "team",
        "team owner",
        "principal",
        "owner",
    }
    if category in team_roles or role in team_roles:
        team = member.get("team", "").strip()
        if not team:
            return None
        return {
            "member": member,
            "scope": "team",
            "development": read_team_development(team),
        }

    return None


def get_admin_development_targets() -> dict:
    """Return all Development targets available to Admin."""
    members = get_all_members()
    teams=[]; drivers=[]; seen_teams=set(); seen_drivers=set()
    for member in members:
        if not _is_active_member(member): continue
        category=member.get("category","").strip().lower()
        role=member.get("role","").strip().lower()
        if category=="driver" or role=="driver":
            name=member.get("name","").strip()
            if name and name.casefold() not in seen_drivers:
                seen_drivers.add(name.casefold()); drivers.append(name)
        team=member.get("team","").strip()
        if team and (category in {"team","team owner","principal"} or role in {"owner","team owner","principal"} or category=="driver" or role=="driver"):
            key=team.casefold()
            if key not in seen_teams:
                seen_teams.add(key); teams.append(team)
    return {"teams":teams,"drivers":drivers}

def _development_rows(rows, scope: str, category: str | None = None, sheet_name: str | None = None):
    if scope == "driver":
        return [(idx, row) for idx, row in enumerate(rows[4:12], start=5) if len(row) >= 11 and row[0]]
    if category == "PREMIO":
        return [(idx, row) for idx, row in enumerate(rows[6:22], start=7) if len(row) >= 11 and row[0]]
    excluded = set() if (sheet_name or "").strip().casefold() == "ardent gp" else {
        "race pace", "qualifying pace", "engine power"
    }
    return [
        (idx, row) for idx, row in enumerate(rows[27:43], start=28)
        if len(row) >= 11 and row[0] and row[0].strip().casefold() not in excluded
    ]


def _development_sheet_snapshot(ws, scope: str):
    rows = ws.get_all_values(value_render_option="UNFORMATTED_VALUE")
    dev_point = _num(rows[2][4]) if len(rows) > 2 and len(rows[2]) > 4 else None
    used = _num(rows[2][6]) if len(rows) > 2 and len(rows[2]) > 6 else None
    if dev_point is None or used is None:
        raise ValueError("Struktur sheet Development tidak valid.")
    return rows, dev_point, used

def _shadow_sync_development_target(sheet_name: str, scope: str, rows: list[list], dev_point: float, used: float):
    """Mirror a completed Sheets Development write into the migrated shadow tables."""
    if not _SUPABASE_URL or not _SUPABASE_KEY:
        return
    seasons = supabase_select("seasons", "?select=id,season_number&order=season_number.desc&limit=1")
    if not isinstance(seasons, list) or not seasons:
        return
    season_id = seasons[0].get("id")
    key = sheet_name.strip().casefold()
    target_rows = supabase_select(
        "development_targets",
        f"?season_id=eq.{urllib.parse.quote(str(season_id), safe='')}&target_type=eq.{scope}&target_key=eq.{urllib.parse.quote(key, safe='')}&select=id,target_name,division,team_name,overall_skill&limit=1",
    )
    if not isinstance(target_rows, list) or not target_rows:
        return
    target = target_rows[0]
    target_id = target.get("id")
    overall = _num(rows[4][11]) if len(rows) > 4 and len(rows[4]) > 11 else None
    payload = {
        "id": target_id,
        "season_id": season_id,
        "target_type": scope,
        "target_key": key,
        "target_name": target.get("target_name") or sheet_name.strip(),
        "division": target.get("division"),
        "team_name": target.get("team_name"),
        "dev_points": dev_point,
        "used_points": used,
        "overall_skill": overall,
        "raw_snapshot": {"sheet": sheet_name.strip(), "rows": rows},
    }
    supabase_upsert("development_targets", [payload], "id")
    if scope == "driver":
        skills = []
        for source_row, row in enumerate(rows[4:12], start=5):
            if len(row) >= 11 and row[0]:
                skills.append({
                    "target_id": target_id,
                    "skill_name": str(row[0]).strip(),
                    "category": None,
                    "initial_value": _num(row[1]),
                    "final_value": _num(row[10]),
                    "source_row": source_row,
                })
        if skills:
            supabase_upsert("development_skills", skills, "target_id,skill_name")


# ---------- Sistem Tiket (thread-based) ----------

def get_ticket_config_sheet():
    return _get_or_create_worksheet(TICKET_CONFIG_SHEET_NAME, TICKET_CONFIG_HEADER)


def get_ticket_category_sheet():
    return _get_or_create_worksheet(TICKET_CATEGORY_SHEET_NAME, TICKET_CATEGORY_HEADER)


def get_ticket_role_sheet():
    return _get_or_create_worksheet(TICKET_ROLE_SHEET_NAME, TICKET_ROLE_HEADER)


def get_ticket_log_sheet():
    return _get_or_create_worksheet(TICKET_LOG_SHEET_NAME, TICKET_LOG_HEADER)


def get_ticket_config(guild_id: str) -> dict | None:
    if _SUPABASE_READ_MODE == "read":
        sb=supabase_select("ticket_configs", f"?guild_id=eq.{urllib.parse.quote(str(guild_id), safe='')}&limit=1")
        if isinstance(sb,list) and sb:
            return {"guild_id":str(sb[0].get("guild_id","")), "channel_id":str(sb[0].get("ticket_channel_id") or "")}
    ws=get_ticket_config_sheet(); records=ws.get_all_values()
    for row in records[1:]:
        if row and row[0]==guild_id: return {"guild_id":row[0],"channel_id":row[1] if len(row)>1 else ""}
    return None

def upsert_ticket_config(guild_id: str, **fields):
    ws = get_ticket_config_sheet()
    records = ws.get_all_values()
    channel_id = str(fields.get("channel_id", ""))
    for idx, row in enumerate(records[1:], start=2):
        if row and row[0] == guild_id:
            if "channel_id" in fields:
                ws.update_cell(idx, 2, channel_id)
            supabase_upsert("ticket_configs", [{"guild_id": guild_id, "ticket_channel_id": channel_id}], "guild_id")
            return
    ws.append_row([guild_id, channel_id])
    supabase_upsert("ticket_configs", [{"guild_id": guild_id, "ticket_channel_id": channel_id}], "guild_id")

def get_ticket_categories(guild_id: str) -> list[dict]:
    if _SUPABASE_READ_MODE == "read":
        sb=supabase_select("ticket_categories", f"?guild_id=eq.{urllib.parse.quote(str(guild_id), safe='')}&select=category,emoji")
        if isinstance(sb,list): return [{"name":str(r.get("category") or ""), "emoji":str(r.get("emoji") or "")} for r in sb if r.get("category")]
    ws=get_ticket_category_sheet(); records=ws.get_all_values(); result=[]
    for row in records[1:]:
        if len(row)>=2 and row[0]==guild_id and row[1]: result.append({"name":row[1],"emoji":row[2] if len(row)>2 else ""})
    return result

def upsert_ticket_category(guild_id: str, name: str, emoji: str = ""):
    ws = get_ticket_category_sheet()
    records = ws.get_all_values()
    clean_name = name.strip()
    for idx, row in enumerate(records[1:], start=2):
        if len(row) >= 2 and row[0] == guild_id and row[1].strip().lower() == clean_name.lower():
            ws.update_cell(idx, 3, emoji)
            supabase_upsert("ticket_categories", [{"guild_id": guild_id, "category": clean_name, "emoji": emoji}], "guild_id,category")
            return
    ws.append_row([guild_id, clean_name, emoji])
    supabase_upsert("ticket_categories", [{"guild_id": guild_id, "category": clean_name, "emoji": emoji}], "guild_id,category")

def remove_ticket_category(guild_id: str, name: str) -> bool:
    ws = get_ticket_category_sheet()
    records = ws.get_all_values()
    clean_name = name.strip()
    for idx, row in enumerate(records[1:], start=2):
        if len(row) >= 2 and row[0] == guild_id and row[1].strip().lower() == clean_name.lower():
            ws.delete_rows(idx)
            supabase_delete("ticket_categories", f"?guild_id=eq.{urllib.parse.quote(str(guild_id), safe='')}&category=eq.{urllib.parse.quote(clean_name, safe='')}")
            return True
    return False

def get_ticket_category_roles(guild_id: str, category: str) -> list[str]:
    if _SUPABASE_READ_MODE == "read":
        sb=supabase_select("ticket_category_roles", f"?guild_id=eq.{urllib.parse.quote(str(guild_id), safe='')}&category=ilike.{urllib.parse.quote(category.strip(), safe='')}&select=role_id")
        if isinstance(sb,list): return [str(r.get("role_id")) for r in sb if r.get("role_id")]
    ws=get_ticket_role_sheet(); records=ws.get_all_values(); result=[]
    for row in records[1:]:
        if len(row)>=3 and row[0]==guild_id and row[1].strip().lower()==category.strip().lower() and row[2]: result.append(row[2])
    return result

def add_ticket_category_role(guild_id: str, category: str, role_id: str):
    ws = get_ticket_role_sheet()
    clean_category = category.strip()
    records = ws.get_all_values()
    for row in records[1:]:
        if len(row) >= 3 and row[0] == guild_id and row[1].strip().lower() == clean_category.lower() and row[2] == role_id:
            return
    ws.append_row([guild_id, clean_category, role_id])
    supabase_upsert("ticket_category_roles", [{"guild_id": guild_id, "category": clean_category, "role_id": role_id}], "guild_id,category,role_id")

def remove_ticket_category_role(guild_id: str, category: str, role_id: str) -> bool:
    ws = get_ticket_role_sheet()
    clean_category = category.strip()
    records = ws.get_all_values()
    for idx, row in enumerate(records[1:], start=2):
        if len(row) >= 3 and row[0] == guild_id and row[1].strip().lower() == clean_category.lower() and row[2] == role_id:
            ws.delete_rows(idx)
            supabase_delete("ticket_category_roles", f"?guild_id=eq.{urllib.parse.quote(str(guild_id), safe='')}&category=eq.{urllib.parse.quote(clean_category, safe='')}&role_id=eq.{urllib.parse.quote(str(role_id), safe='')}")
            return True
    return False

def log_ticket_open(guild_id: str, thread_id: str, category: str, user_id: str, username: str):
    now = datetime.now(WIB)
    opened_at = now.strftime("%Y-%m-%d %H:%M:%S")
    ws = get_ticket_log_sheet()
    ws.append_row([guild_id, thread_id, category, user_id, username, opened_at, "", "", ""])
    supabase_upsert("ticket_logs", [{
        "guild_id": guild_id, "thread_id": thread_id, "category": category,
        "opened_by_id": user_id, "opened_by": username, "opened_at": opened_at,
        "closed_by_id": None, "closed_by": None, "closed_at": None,
    }], "guild_id,thread_id")

def get_ticket_log_entry(guild_id: str, thread_id: str) -> dict | None:
    if _SUPABASE_READ_MODE == "read":
        q=f"?guild_id=eq.{urllib.parse.quote(str(guild_id), safe='')}&thread_id=eq.{urllib.parse.quote(str(thread_id), safe='')}&limit=1"
        sb=supabase_select("ticket_logs", q)
        if isinstance(sb,list) and sb:
            r=sb[0]
            return {"guild_id":str(r.get("guild_id") or ""), "thread_id":str(r.get("thread_id") or ""), "category":str(r.get("category") or "").strip(), "opened_by_id":str(r.get("opened_by_id") or "").strip(), "opened_by":str(r.get("opened_by") or "").strip(), "opened_at":str(r.get("opened_at") or "").strip(), "closed_by_id":str(r.get("closed_by_id") or "").strip(), "closed_by":str(r.get("closed_by") or "").strip(), "closed_at":str(r.get("closed_at") or "").strip()}
    ws=get_ticket_log_sheet(); records=ws.get_all_values()
    for row in records[1:]:
        if len(row)>=6 and row[0]==guild_id and row[1]==thread_id:
            return {"guild_id":row[0],"thread_id":row[1],"category":row[2].strip(),"opened_by_id":row[3].strip(),"opened_by":row[4].strip(),"opened_at":row[5].strip(),"closed_by_id":row[6].strip() if len(row)>6 else "","closed_by":row[7].strip() if len(row)>7 else "","closed_at":row[8].strip() if len(row)>8 else ""}
    return None

def get_development_ticket_context(guild_id: str, thread_id: str, user_id: str) -> dict | None:
    ticket = get_ticket_log_entry(guild_id, thread_id)
    if not ticket:
        return None
    category = ticket["category"].strip().casefold()
    if category not in {"team development", "driver development"}:
        return None
    if ticket["opened_by_id"] != str(user_id):
        return None
    if ticket["closed_by_id"]:
        return None

    access = get_member_development_access(str(user_id))
    if not access or access["scope"] == "admin":
        return None
    if category == "team development" and access["scope"] != "team":
        return None
    if category == "driver development" and access["scope"] != "driver":
        return None

    return {
        "ticket": ticket,
        "scope": access["scope"],
        "member": access["member"],
        "target": access["member"]["team"] if access["scope"] == "team" else access["member"]["name"],
        "development": access["development"],
    }


def log_ticket_close(guild_id: str, thread_id: str, closed_by_id: str, closed_by_name: str):
    ws = get_ticket_log_sheet()
    records = ws.get_all_values()
    now = datetime.now(WIB)
    closed_at = now.strftime("%Y-%m-%d %H:%M:%S")
    for idx, row in enumerate(records[1:], start=2):
        if len(row) >= 2 and row[0] == guild_id and row[1] == thread_id and (len(row) < 7 or not row[6]):
            ws.update_cell(idx, 7, closed_by_id)
            ws.update_cell(idx, 8, closed_by_name)
            ws.update_cell(idx, 9, closed_at)
            supabase_upsert("ticket_logs", [{
                "guild_id": guild_id,
                "thread_id": thread_id,
                "closed_by_id": closed_by_id,
                "closed_by": closed_by_name,
                "closed_at": closed_at,
            }], "guild_id,thread_id")
            return