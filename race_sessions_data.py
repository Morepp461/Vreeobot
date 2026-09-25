from __future__ import annotations
import uuid
from datetime import datetime
from typing import Any
import gspread
import sheets
from config import SPREADSHEET_ID

SESSION_META_SHEET="RaceSessionMeta"
SESSION_RESULTS_SHEET="RaceSessionResults"
SESSION_META_HEADER=["Session ID","Guild ID","Round","Circuit","Session Type","Division","Fastest Lap Driver","Fastest Lap Time","Pole Driver","Pole Time","Source Filename","Import Hash","Imported At"]
SESSION_RESULTS_HEADER=["Session ID","Guild ID","Round","Circuit","Session Type","Division","Pos","Driver Number","Driver","Team","Grid","Time","Gap","Status","Tyres"]

# Analytics commands can request the same session data many times (dashboard,
# records, period, championship). Cache the read-only snapshots and invalidate
# them whenever a session is written/deleted.
_SESSION_META_CACHE: dict[str, list[dict[str, Any]]] = {}
_SESSION_RESULTS_CACHE: dict[str, list[dict[str, Any]]] = {}
_SESSION_RESULTS_SNAPSHOT: dict[str, list[dict[str, Any]]] | None = None

def _sheet(name, header):
    sh=sheets.get_client().open_by_key(SPREADSHEET_ID)
    try: ws=sh.worksheet(name)
    except gspread.WorksheetNotFound:
        ws=sh.add_worksheet(title=name,rows=2000,cols=len(header)+2); ws.append_row(header); return ws
    if ws.col_count<len(header): ws.resize(cols=len(header))
    if len(ws.row_values(1))<len(header): ws.update("A1",[header])
    return ws

def _invalidate_session_cache(guild_id: str, session_id: str | None = None):
    _SESSION_META_CACHE.pop(str(guild_id), None)
    if session_id:
        _SESSION_RESULTS_CACHE.pop(str(session_id), None)
    else:
        _SESSION_RESULTS_CACHE.clear()
    global _SESSION_RESULTS_SNAPSHOT
    _SESSION_RESULTS_SNAPSHOT = None

def find_session_by_hash(import_hash):
    for row in _sheet(SESSION_META_SHEET,SESSION_META_HEADER).get_all_values()[1:]:
        if len(row) > 11:
            stored_hash = row[11]
        elif len(row) > 7:
            stored_hash = row[7]
        else:
            stored_hash = ""
        if stored_hash == import_hash:
            return {"session_id":row[0],"round":row[2],"circuit":row[3],"session_type":row[4]}
    return None

def save_session(guild_id,round_no,circuit,session_type,division,source_filename,import_hash,results,fastest_lap_driver="",fastest_lap_time="",pole_driver="",pole_time=""):
    if session_type not in {"QUALIFICATION","SPRINT"}: raise ValueError("Session type tidak valid.")
    if find_session_by_hash(import_hash): raise ValueError("Screenshot session ini sudah pernah diimport.")
    sid=f"{session_type[:3]}{datetime.now(sheets.WIB).strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6].upper()}"
    now=datetime.now(sheets.WIB).strftime("%Y-%m-%d %H:%M:%S")
    _sheet(SESSION_META_SHEET,SESSION_META_HEADER).append_row([sid,guild_id,round_no,circuit,session_type,division,fastest_lap_driver,fastest_lap_time,pole_driver,pole_time,source_filename,import_hash,now])
    rows=[[sid,guild_id,round_no,circuit,session_type,division,r.get("pos",""),r.get("driver_number",""),r.get("driver",""),r.get("team",""),r.get("grid",""),r.get("time",""),r.get("gap",""),r.get("status",""),r.get("tyres","")] for r in results]
    if rows: _sheet(SESSION_RESULTS_SHEET,SESSION_RESULTS_HEADER).append_rows(rows)
    _invalidate_session_cache(guild_id, sid)
    try:
        from race_analytics_data import invalidate_analytics_cache
        invalidate_analytics_cache(guild_id)
    except Exception:
        pass
    return sid

def get_sessions(guild_id,session_type=None):
    guild_key = str(guild_id)
    if guild_key not in _SESSION_META_CACHE:
        out=[]
        for row in _sheet(SESSION_META_SHEET,SESSION_META_HEADER).get_all_values()[1:]:
            if len(row)<6 or row[1]!=guild_key: continue
            if len(row) >= 13:
                out.append({"session_id":row[0],"guild_id":row[1],"round":row[2],"circuit":row[3],"session_type":row[4],"division":row[5],"fastest_lap_driver":row[6],"fastest_lap_time":row[7],"pole_driver":row[8],"pole_time":row[9],"source_filename":row[10],"import_hash":row[11],"imported_at":row[12]})
            else:
                out.append({"session_id":row[0],"guild_id":row[1],"round":row[2],"circuit":row[3],"session_type":row[4],"division":row[5],"fastest_lap_driver":"","fastest_lap_time":"","pole_driver":"","pole_time":"","source_filename":row[6] if len(row)>6 else "","import_hash":row[7] if len(row)>7 else "","imported_at":row[8] if len(row)>8 else ""})
        _SESSION_META_CACHE[guild_key] = out
    out = _SESSION_META_CACHE[guild_key]
    if session_type:
        return [item for item in out if item.get("session_type") == session_type]
    return list(out)

def get_session_results(session_id):
    session_key = str(session_id)
    cached = _SESSION_RESULTS_CACHE.get(session_key)
    if cached is not None:
        return list(cached)

    global _SESSION_RESULTS_SNAPSHOT
    if _SESSION_RESULTS_SNAPSHOT is None:
        grouped: dict[str, list[dict[str, Any]]] = {}
        for row in _sheet(SESSION_RESULTS_SHEET,SESSION_RESULTS_HEADER).get_all_values()[1:]:
            if not row:
                continue
            item = {
                "session_id":row[0],"guild_id":row[1],"round":row[2],"circuit":row[3],
                "session_type":row[4],"division":row[5],"pos":row[6],"driver_number":row[7],
                "driver":row[8],"team":row[9],"grid":row[10],"time":row[11],"gap":row[12],
                "status":row[13],"tyres":row[14] if len(row)>14 else "",
            }
            grouped.setdefault(str(row[0]), []).append(item)
        _SESSION_RESULTS_SNAPSHOT = grouped

    out = _SESSION_RESULTS_SNAPSHOT.get(session_key, [])
    _SESSION_RESULTS_CACHE[session_key] = out
    return list(out)

def delete_session(session_id,guild_id):
    session=next((x for x in get_sessions(guild_id) if x["session_id"]==session_id),None)
    if not session: raise ValueError(f"Session ID {session_id} tidak ditemukan.")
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
    return {"session_id":session_id,"session_type":session["session_type"],"round":session["round"],"results_deleted":deleted,"meta_deleted":meta}
