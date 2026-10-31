from __future__ import annotations
import json, os
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

BASE = os.getenv("SUPABASE_URL", "").strip().rstrip("/") + "/rest/v1"
KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
WIB = ZoneInfo("Asia/Jakarta")

class AttendanceError(RuntimeError): pass
class DuplicateAttendance(AttendanceError): pass

def req(method, table, payload=None, query="", prefer=None):
    if not BASE.startswith("https://") or not KEY:
        raise AttendanceError("SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY belum dikonfigurasi")
    body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode()
    headers = {"apikey": KEY, "Authorization": "Bearer " + KEY, "Accept": "application/json"}
    if body is not None: headers["Content-Type"] = "application/json"
    if prefer: headers["Prefer"] = prefer
    try:
        with urlopen(Request(BASE + "/" + table + query, data=body, method=method, headers=headers), timeout=25) as r:
            raw = r.read()
            return json.loads(raw.decode()) if raw else True
    except HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:400]
        if e.code == 409: raise DuplicateAttendance(detail) from e
        raise AttendanceError("Supabase HTTP " + str(e.code) + ": " + detail) from e
    except (URLError, TimeoutError, ValueError) as e:
        raise AttendanceError("Koneksi Supabase gagal: " + str(e)) from e

def rows(table, query):
    value = req("GET", table, query=query)
    return value if isinstance(value, list) else []

def upsert(table, payload, conflict):
    return req("POST", table, payload, query="?on_conflict=" + conflict,
               prefer="resolution=merge-duplicates,return=representation")

def ensure_guild(guild_id, name):
    upsert("guilds", {"guild_id": guild_id, "name": name}, "guild_id")

def config(guild_id):
    data = rows("guild_configs", "?guild_id=eq." + quote(guild_id) + "&select=*")
    return data[0] if data else {}

def save_config(guild_id, **values):
    upsert("guilds", {"guild_id": guild_id}, "guild_id")
    upsert("guild_configs", {"guild_id": guild_id, **values}, "guild_id")
    return config(guild_id)

def roles(guild_id):
    cfg = config(guild_id)
    return [str(x) for x in (cfg.get("target_role_ids") or [])]

def active_season(guild_id):
    found = rows("attendance_seasons", "?guild_id=eq." + quote(guild_id) + "&is_active=eq.true&select=*&limit=1")
    if found: return found[0]
    number = int(config(guild_id).get("attendance_season_number") or 1)
    made = req("POST", "attendance_seasons",
        {"guild_id": guild_id, "season_number": number, "name": "Season " + str(number), "is_active": True},
        prefer="return=representation")
    return made[0]

def create_event(guild_id, guild_name, channel_id, message, role_ids, members, closes_at, actor_id):
    ensure_guild(guild_id, guild_name)
    season = active_season(guild_id)
    made = req("POST", "attendance_events", {
        "guild_id": guild_id, "season_id": season["id"], "channel_id": channel_id,
        "message": message, "role_ids": role_ids, "created_by": actor_id,
        "closes_at": closes_at.astimezone(timezone.utc).isoformat(), "status": "OPEN"
    }, prefer="return=representation")
    event = made[0]
    snapshot = [{"event_id": event["id"], "discord_user_id": m["discord_user_id"],
        "nickname": m["nickname"], "username": m["username"],
        "role_ids": m["role_ids"], "role_names": m["role_names"]} for m in members]
    try:
        for i in range(0, len(snapshot), 200):
            req("POST", "attendance_event_members", snapshot[i:i+200], prefer="return=minimal")
    except Exception:
        req("DELETE", "attendance_events", query="?id=eq." + quote(event["id"]), prefer="return=minimal")
        raise
    return event

def set_message_id(event_id, message_id):
    req("PATCH", "attendance_events", {"message_id": message_id},
        query="?id=eq." + quote(event_id), prefer="return=minimal")

def open_events(guild_id=None):
    query = "?status=eq.OPEN&select=*"
    if guild_id: query += "&guild_id=eq." + quote(guild_id)
    return rows("attendance_events", query)

def event(event_id):
    found = rows("attendance_events", "?id=eq." + quote(event_id) + "&select=*&limit=1")
    return found[0] if found else None

def close_event(event_id):
    req("PATCH", "attendance_events", {"status": "CLOSED", "closed_at": datetime.now(timezone.utc).isoformat()},
        query="?id=eq." + quote(event_id) + "&status=eq.OPEN", prefer="return=minimal")

def delete_event(event_id):
    req("DELETE", "attendance_events", query="?id=eq." + quote(event_id), prefer="return=minimal")

def close_expired():
    now = datetime.now(timezone.utc)
    closed = []
    for item in open_events():
        try:
            closes = datetime.fromisoformat(item["closes_at"].replace("Z", "+00:00"))
            if closes <= now:
                close_event(item["id"])
                closed.append(item)
        except (KeyError, ValueError): continue
    return closed

def checkin(event_id, member):
    result = req("POST", "rpc/attendance_checkin", {
        "p_event_id": event_id,
        "p_discord_user_id": member["discord_user_id"],
        "p_nickname": member["nickname"],
        "p_username": member["username"]
    })
    if isinstance(result, list) and result:
        return str(result[0])
    return str(result)

def bundle(event_id):
    item = event(event_id)
    if not item: return None
    members = rows("attendance_event_members", "?event_id=eq." + quote(event_id) + "&select=*&order=nickname.asc")
    present = rows("absences", "?event_id=eq." + quote(event_id) + "&select=*&order=attendance_time.asc")
    return {"event": item, "members": members, "absences": present}

def list_events(guild_id, start=None, end=None, season_id=None):
    query = "?guild_id=eq." + quote(guild_id) + "&select=*&order=created_at.asc"
    if start: query += "&created_at=gte." + quote(start + "T00:00:00+07:00")
    if end: query += "&created_at=lte." + quote(end + "T23:59:59+07:00")
    if season_id: query += "&season_id=eq." + quote(season_id)
    return rows("attendance_events", query)

def upload_reminder_image(guild_id, content, content_type):
    if content_type not in ("image/png", "image/jpeg", "image/webp", "image/gif"):
        raise AttendanceError("Format gambar harus PNG, JPG, WEBP, atau GIF.")
    if not content or len(content) > 8 * 1024 * 1024:
        raise AttendanceError("Ukuran gambar maksimal 8 MB.")
    extension = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif"}[content_type]
    if not BASE.startswith("https://") or not KEY:
        raise AttendanceError("SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY belum dikonfigurasi")
    path = quote(str(guild_id) + "/reminder-banner." + extension, safe="/")
    url = BASE.rsplit("/rest/v1", 1)[0] + "/storage/v1/object/attendance-reminders/" + path
    headers = {
        "apikey": KEY, "Authorization": "Bearer " + KEY,
        "Content-Type": content_type, "x-upsert": "true",
        "Cache-Control": "3600"
    }
    try:
        with urlopen(Request(url, data=content, method="PUT", headers=headers), timeout=45) as response:
            if response.status not in (200, 201):
                raise AttendanceError("Upload gambar gagal (HTTP " + str(response.status) + ").")
        return BASE.rsplit("/rest/v1", 1)[0] + "/storage/v1/object/public/attendance-reminders/" + path
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise AttendanceError("Upload Supabase Storage gagal: " + detail) from exc
    except (URLError, TimeoutError) as exc:
        raise AttendanceError("Koneksi Supabase Storage gagal: " + str(exc)) from exc


def mark_reminder(event_id):
    req("PATCH", "attendance_events", {"reminder_sent": True},
        query="?id=eq." + quote(event_id) + "&reminder_sent=eq.false", prefer="return=minimal")

def reset_season(guild_id):
    season = active_season(guild_id)
    events = rows("attendance_events", "?season_id=eq." + quote(season["id"]) + "&select=id")
    present = rows("absences", "?season_id=eq." + quote(season["id"]) + "&select=id")
    req("DELETE", "attendance_seasons", query="?id=eq." + quote(season["id"]), prefer="return=minimal")
    cfg = config(guild_id)
    save_config(guild_id, attendance_season_number=int(cfg.get("attendance_season_number") or season["season_number"]) + 1)
    return {"season": season, "events": len(events), "absences": len(present)}
