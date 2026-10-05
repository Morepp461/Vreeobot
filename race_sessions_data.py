from __future__ import annotations
import uuid
import threading
from datetime import datetime
import time
from urllib.parse import quote
from typing import Any
import gspread
import sheets
from config import SPREADSHEET_ID

SESSION_META_SHEET="RaceSessionMeta"
SESSION_RESULTS_SHEET="RaceSessionResults"
SESSION_META_HEADER=["Session ID","Guild ID","Round","Circuit","Session Type","Division","Fastest Lap Driver","Fastest Lap Time","Pole Driver","Pole Time","Source Filename","Import Hash","Imported At","Season"]
SESSION_RESULTS_HEADER=["Session ID","Guild ID","Round","Circuit","Session Type","Division","Pos","Driver Number","Driver","Team","Grid","Time","Gap","Status","Tyres","Season"]

_SESSION_WRITE_LOCK = threading.Lock()

# Analytics commands can request the same session data many times (dashboard,
# records, period, championship). Cache the read-only snapshots and invalidate
# them whenever a session is written/deleted.
_SESSION_META_CACHE: dict[str, list[dict[str, Any]]] = {}
_SESSION_META_CACHE_TS: dict[str, float] = {}
_SESSION_RESULTS_CACHE: dict[str, list[dict[str, Any]]] = {}
_SESSION_RESULTS_CACHE_TS: dict[str, float] = {}
_SESSION_RESULTS_SNAPSHOT: dict[str, list[dict[str, Any]]] | None = None
_SESSION_RESULTS_SNAPSHOT_TS = 0.0
# Raw metadata is shared by duplicate/event checks during imports. Keeping a
# short-lived snapshot prevents the same worksheet from being read twice in
# one save operation (and by concurrent commands).
_SESSION_META_SNAPSHOT: list[list[Any]] | None = None
_SESSION_META_SNAPSHOT_TS = 0.0
_SESSION_CACHE_TTL = 120.0
_SESSION_RAW_CACHE_TTL = 15.0

def _sheet(name, header):
    sh=sheets.get_client().open_by_key(SPREADSHEET_ID)
    try: ws=sh.worksheet(name)
    except gspread.WorksheetNotFound:
        ws=sh.add_worksheet(title=name,rows=2000,cols=len(header)+2); ws.append_row(header); return ws
    if ws.col_count<len(header): ws.resize(cols=len(header))
    if len(ws.row_values(1))<len(header): ws.update("A1",[header])
    return ws

def _invalidate_session_cache(guild_id: str, session_id: str | None = None):
    guild_key = str(guild_id)
    _SESSION_META_CACHE.pop(guild_key, None)
    _SESSION_META_CACHE_TS.pop(guild_key, None)
    if session_id:
        _SESSION_RESULTS_CACHE.pop(str(session_id), None)
        _SESSION_RESULTS_CACHE_TS.pop(str(session_id), None)
    else:
        _SESSION_RESULTS_CACHE.clear()
        _SESSION_RESULTS_CACHE_TS.clear()
    global _SESSION_RESULTS_SNAPSHOT, _SESSION_RESULTS_SNAPSHOT_TS
    _SESSION_RESULTS_SNAPSHOT = None
    _SESSION_RESULTS_SNAPSHOT_TS = 0.0
    global _SESSION_META_SNAPSHOT, _SESSION_META_SNAPSHOT_TS
    _SESSION_META_SNAPSHOT = None
    _SESSION_META_SNAPSHOT_TS = 0.0

def _session_meta_records() -> list[list[Any]]:
    """Return a short-lived snapshot of RaceSessionMeta."""
    global _SESSION_META_SNAPSHOT, _SESSION_META_SNAPSHOT_TS
    now = time.monotonic()
    if (
        _SESSION_META_SNAPSHOT is not None
        and now - _SESSION_META_SNAPSHOT_TS < _SESSION_RAW_CACHE_TTL
    ):
        return _SESSION_META_SNAPSHOT

    records = sheets.get_all_values_with_retry(
        _sheet(SESSION_META_SHEET, SESSION_META_HEADER)
    )
    _SESSION_META_SNAPSHOT = records
    _SESSION_META_SNAPSHOT_TS = now
    return records


def find_session_by_hash(import_hash):
    for row in _session_meta_records()[1:]:
        if len(row) > 11:
            stored_hash = row[11]
        elif len(row) > 7:
            stored_hash = row[7]
        else:
            stored_hash = ""
        if stored_hash == import_hash:
            return {
                "session_id": row[0],
                "round": row[2],
                "circuit": row[3],
                "session_type": row[4],
                "division": row[5] if len(row) > 5 else "",
                "season": row[13] if len(row) > 13 else "",
            }
    return None


def find_session_by_event(guild_id, season, round_no, session_type, division):
    season_key = str(int(float(season)))
    session_key = str(session_type).strip().upper()
    division_key = str(division).strip().casefold()
    for row in _sheet(SESSION_META_SHEET,SESSION_META_HEADER).get_all_values()[1:]:
        if len(row) < 14:
            continue
        if (
            str(row[1]).strip() == str(guild_id).strip()
            and str(row[2]).strip() == str(round_no).strip()
            and str(row[4]).strip().upper() == session_key
            and str(row[5]).strip().casefold() == division_key
            and str(row[13]).strip() == season_key
        ):
            return {"session_id": row[0], "round": row[2], "session_type": row[4], "division": row[5], "season": row[13]}
    return None

def save_session(guild_id,round_no,circuit,session_type,division,source_filename,import_hash,results,fastest_lap_driver="",fastest_lap_time="",pole_driver="",pole_time=""):
    if session_type not in {"QUALIFICATION","SPRINT"}:
        raise ValueError("Session type tidak valid.")
    season = int(float(sheets.get_development_config().get("season", 1)))
    cfg = sheets.get_guild_config(guild_id)
    current_round = str(cfg.get("current_round", "")).strip() if cfg else ""
    if not current_round:
        raise ValueError("Calendar Current belum dikonfigurasi.")
    if str(round_no).strip() != current_round:
        raise ValueError(
            f"Session hanya boleh disimpan untuk Calendar Current (Round {current_round}), bukan Round {round_no}."
        )

    if session_type == "QUALIFICATION":
        pole_row = next(
            (item for item in results if str(item.get("pos", "")).strip() == "1"),
            None,
        )
        if pole_row:
            pole_driver = str(pole_row.get("driver", "")).strip()
            pole_time = str(pole_row.get("time", "")).strip()
        else:
            pole_driver = ""
            pole_time = ""

    with _SESSION_WRITE_LOCK:
        if find_session_by_hash(import_hash):
            raise ValueError("Session ini sudah pernah diimport.")
        existing_event = find_session_by_event(guild_id, season, round_no, session_type, division)
        if existing_event:
            raise ValueError(
                f"{session_type.title()} {division} Round {round_no} Season {season} sudah tersimpan sebagai {existing_event['session_id']}."
            )

        sid=f"{session_type[:3]}{datetime.now(sheets.WIB).strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6].upper()}"
        now=datetime.now(sheets.WIB).strftime("%Y-%m-%d %H:%M:%S")
        meta_ws=_sheet(SESSION_META_SHEET,SESSION_META_HEADER)
        result_ws=_sheet(SESSION_RESULTS_SHEET,SESSION_RESULTS_HEADER)
        # Reuse the metadata snapshot populated by the duplicate checks above.
        meta_records=_session_meta_records()
        result_records=sheets.get_all_values_with_retry(result_ws)
        meta_row=len(meta_records)+1
        result_row=len(result_records)+1
        if meta_row > meta_ws.row_count:
            meta_ws.resize(rows=meta_row + 100)
        if results:
            result_end_row = result_row + len(results) - 1
            if result_end_row > result_ws.row_count:
                result_ws.resize(rows=result_end_row + 100)
        rows=[[
            sid,guild_id,round_no,circuit,session_type,division,
            r.get("pos",""),r.get("driver_number",""),r.get("driver",""),r.get("team",""),
            r.get("grid",""),r.get("time",""),r.get("gap",""),r.get("status",""),r.get("tyres",""),str(season)
        ] for r in results]
        data=[{
            "range": f"'{SESSION_META_SHEET}'!A{meta_row}:N{meta_row}",
            "values": [[
                sid,guild_id,round_no,circuit,session_type,division,
                fastest_lap_driver,fastest_lap_time,pole_driver,pole_time,
                source_filename,import_hash,now,str(season)
            ]],
        }]
        if rows:
            data.append({
                "range": f"'{SESSION_RESULTS_SHEET}'!A{result_row}:P{result_row + len(rows) - 1}",
                "values": rows,
            })
        sheets.get_client().open_by_key(SPREADSHEET_ID).values_batch_update({
            "valueInputOption": "USER_ENTERED",
            "data": data,
        })
        # Shadow-write the already validated session into Supabase. Sheets remains authoritative.
        season_rows = sheets.supabase_select(
            "seasons",
            f"?season_number=eq.{season}&select=id&limit=1",
        )
        season_id = season_rows[0].get("id") if isinstance(season_rows, list) and season_rows else None
        supabase_session = {
            "session_id": sid,
            "guild_id": guild_id,
            "season_id": season_id,
            "round": int(float(round_no)),
            "circuit": circuit,
            "session_type": session_type,
            "division": division,
            "fastest_lap_driver_id": sheets.supabase_stable_uuid("driver", fastest_lap_driver) if fastest_lap_driver else None,
            "fastest_lap_time": fastest_lap_time,
            "pole_driver_id": sheets.supabase_stable_uuid("driver", pole_driver) if pole_driver else None,
            "pole_time": pole_time,
            "source_filename": source_filename,
            "import_hash": import_hash,
            "imported_at": now,
        }
        sheets.supabase_upsert("sessions", [supabase_session], "session_id")
        supabase_results = []
        for result in results:
            driver_name = str(result.get("driver", "")).strip()
            team_name = str(result.get("team", "")).strip()
            supabase_results.append({
                "session_id": sid,
                "guild_id": guild_id,
                "round": int(float(round_no)),
                "circuit": circuit,
                "session_type": session_type,
                "division": division,
                "pos": int(result["pos"]) if str(result.get("pos", "")).strip().isdigit() else None,
                "driver_number": str(result.get("driver_number", "")),
                "driver_id": sheets.supabase_stable_uuid("driver", driver_name) if driver_name else None,
                "driver_name": driver_name,
                "team_id": sheets.supabase_stable_uuid("team", team_name) if team_name else None,
                "team_name": team_name,
                "grid": int(result["grid"]) if str(result.get("grid", "")).strip().isdigit() else None,
                "time": str(result.get("time", "")),
                "gap": str(result.get("gap", "")),
                "status": str(result.get("status", "")),
                "tyres": str(result.get("tyres", "")),
                "driver_key": driver_name.casefold(),
            })
        sheets.supabase_replace("session_results", "session_id", sid, supabase_results)

    _invalidate_session_cache(guild_id,sid)
    try:
        from race_analytics_data import invalidate_analytics_cache
        invalidate_analytics_cache(guild_id)
    except Exception:
        pass
    return sid

def get_sessions(guild_id,session_type=None):
    guild_key = str(guild_id)
    now = time.monotonic()
    if sheets.supabase_read_enabled():
        gid = quote(guild_key, safe="")
        rows_sb = sheets.supabase_select(
            "sessions",
            f"?guild_id=eq.{gid}&select=session_id,guild_id,round,circuit,session_type,division,fastest_lap_driver_id,fastest_lap_time,pole_driver_id,pole_time,source_filename,import_hash,imported_at,season_id&order=round.asc"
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
            out = [{
                "session_id": r.get("session_id", ""), "guild_id": r.get("guild_id", ""),
                "round": r.get("round", ""), "circuit": r.get("circuit", ""),
                "session_type": r.get("session_type", ""), "division": r.get("division", ""),
                "fastest_lap_driver": names.get(str(r.get("fastest_lap_driver_id")), ""),
                "fastest_lap_time": r.get("fastest_lap_time", ""),
                "pole_driver": names.get(str(r.get("pole_driver_id")), ""),
                "pole_time": r.get("pole_time", ""), "source_filename": r.get("source_filename", ""),
                "import_hash": r.get("import_hash", ""), "imported_at": r.get("imported_at", ""),
                "season": season_names.get(str(r.get("season_id")), ""),
            } for r in rows_sb]
            if session_type:
                return [item for item in out if item.get("session_type") == session_type]
            return out
    if guild_key not in _SESSION_META_CACHE or now - _SESSION_META_CACHE_TS.get(guild_key, 0.0) >= _SESSION_CACHE_TTL:
        out=[]
        for row in _sheet(SESSION_META_SHEET,SESSION_META_HEADER).get_all_values()[1:]:
            if len(row)<6 or row[1]!=guild_key: continue
            if len(row) >= 14:
                out.append({"session_id":row[0],"guild_id":row[1],"round":row[2],"circuit":row[3],"session_type":row[4],"division":row[5],"fastest_lap_driver":row[6],"fastest_lap_time":row[7],"pole_driver":row[8],"pole_time":row[9],"source_filename":row[10],"import_hash":row[11],"imported_at":row[12],"season":row[13]})
            else:
                out.append({"session_id":row[0],"guild_id":row[1],"round":row[2],"circuit":row[3],"session_type":row[4],"division":row[5],"fastest_lap_driver":"","fastest_lap_time":"","pole_driver":"","pole_time":"","source_filename":row[6] if len(row)>6 else "","import_hash":row[7] if len(row)>7 else "","imported_at":row[8] if len(row)>8 else "","season":row[13] if len(row)>13 else ""})
        _SESSION_META_CACHE[guild_key] = out
        _SESSION_META_CACHE_TS[guild_key] = now
    out = _SESSION_META_CACHE[guild_key]
    if session_type:
        return [item for item in out if item.get("session_type") == session_type]
    return list(out)

def get_session_results(session_id):
    session_key = str(session_id)
    now = time.monotonic()
    if sheets.supabase_read_enabled():
        sid = quote(session_key, safe="")
        rows_sb = sheets.supabase_select(
            "session_results",
            f"?session_id=eq.{sid}&select=session_id,guild_id,round,circuit,session_type,division,pos,driver_number,driver_name,team_name,grid,time,gap,status,season_id,id&order=id.asc"
        )
        if isinstance(rows_sb, list):
            seasons = sheets.supabase_select("seasons", "?select=id,season_number")
            season_names = {str(s.get("id")): s.get("season_number") for s in seasons if isinstance(seasons, list) and s.get("id")}
            return [{
                "session_id": r.get("session_id", ""), "guild_id": r.get("guild_id", ""),
                "round": r.get("round", ""), "circuit": r.get("circuit", ""),
                "session_type": r.get("session_type", ""), "division": r.get("division", ""),
                "pos": r.get("pos"), "driver_number": r.get("driver_number", ""),
                "driver": r.get("driver_name", ""), "team": r.get("team_name", ""),
                "grid": r.get("grid"), "time": r.get("time", ""), "gap": r.get("gap", ""),
                "status": r.get("status", ""), "season": season_names.get(str(r.get("season_id")), ""),
            } for r in rows_sb]
    cached = _SESSION_RESULTS_CACHE.get(session_key)
    if cached is not None and now - _SESSION_RESULTS_CACHE_TS.get(session_key, 0.0) < _SESSION_CACHE_TTL:
        return list(cached)

    global _SESSION_RESULTS_SNAPSHOT, _SESSION_RESULTS_SNAPSHOT_TS
    if _SESSION_RESULTS_SNAPSHOT is None or now - _SESSION_RESULTS_SNAPSHOT_TS >= _SESSION_CACHE_TTL:
        grouped: dict[str, list[dict[str, Any]]] = {}
        for row in _sheet(SESSION_RESULTS_SHEET,SESSION_RESULTS_HEADER).get_all_values()[1:]:
            if not row:
                continue
            item = {
                "session_id":row[0],"guild_id":row[1],"round":row[2],"circuit":row[3],
                "session_type":row[4],"division":row[5],"pos":row[6],"driver_number":row[7],
                "driver":row[8],"team":row[9],"grid":row[10],"time":row[11],"gap":row[12],
                "status":row[13],"season":row[15] if len(row)>15 else "",
            }
            grouped.setdefault(str(row[0]), []).append(item)
        _SESSION_RESULTS_SNAPSHOT = grouped
        _SESSION_RESULTS_SNAPSHOT_TS = now

    out = _SESSION_RESULTS_SNAPSHOT.get(session_key, [])
    _SESSION_RESULTS_CACHE[session_key] = out
    _SESSION_RESULTS_CACHE_TS[session_key] = now
    return list(out)

def delete_session(session_id,guild_id):
    session=next((x for x in get_sessions(guild_id) if x["session_id"]==session_id),None)
    if not session: raise ValueError(f"Session ID {session_id} tidak ditemukan.")
    if str(session.get("session_type", "")).upper() == "QUALIFICATION":
        from race_results_data import find_race_by_event
        season = session.get("season") or 1
        if find_race_by_event(guild_id, season, session["round"], session["division"]):
            raise ValueError("Qualification tidak boleh direset sebelum Race pada event/divisi tersebut direset.")
    rw=_sheet(SESSION_RESULTS_SHEET,SESSION_RESULTS_HEADER); rows=rw.get_all_values(); deleted=0
    for idx in range(len(rows),1,-1):
        if rows[idx-1] and rows[idx-1][0]==session_id: rw.delete_rows(idx); deleted+=1
    mw=_sheet(SESSION_META_SHEET,SESSION_META_HEADER); rows=mw.get_all_values(); meta=0
    for idx in range(len(rows),1,-1):
        if rows[idx-1] and rows[idx-1][0]==session_id: mw.delete_rows(idx); meta+=1
    _invalidate_session_cache(guild_id, session_id)
    try:
        from race_analytics_data import invalidate_analytics_cache
        invalidate_analytics_cache(guild_id)
    except Exception:
        pass
    # Keep the Supabase shadow aligned with an explicit Sheets deletion.
    sheets.supabase_delete("session_results", f"?session_id=eq.{session_id}")
    sheets.supabase_delete("sessions", f"?session_id=eq.{session_id}")

    return {"session_id":session_id,"session_type":session["session_type"],"round":session["round"],"results_deleted":deleted,"meta_deleted":meta}
