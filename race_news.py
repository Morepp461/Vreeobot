from __future__ import annotations
import asyncio
from datetime import datetime
from itertools import combinations
from typing import Any
import discord
from paddock_data import get_paddock_config
from paddock_graphics import render_paddock_news
from race_analytics_data import get_all_races, get_all_results, head_to_head, milestone_stats, rank_drivers

NEWS_SHEET = "RaceNewsLog"
NEWS_HEADER = ["Guild ID", "Race ID", "Story Type", "Published At"]

def _sheet():
    import gspread, sheets
    from config import SPREADSHEET_ID
    sh = sheets.get_client().open_by_key(SPREADSHEET_ID)
    try: ws = sh.worksheet(NEWS_SHEET)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=NEWS_SHEET, rows=1000, cols=4); ws.append_row(NEWS_HEADER)
    if len(ws.row_values(1)) < 4: ws.update("A1", [NEWS_HEADER])
    return ws

def _published(guild_id, race_id, story_type):
    return any(len(r)>=3 and r[0]==guild_id and r[1]==race_id and r[2]==story_type for r in _sheet().get_all_values()[1:])

def _mark(guild_id, race_id, story_type):
    import sheets
    _sheet().append_row([guild_id, race_id, story_type, datetime.now(sheets.WIB).strftime("%Y-%m-%d %H:%M:%S")])

def delete_race_news(guild_id, race_id):
    ws = _sheet()
    for idx in range(len(ws.get_all_values())-1, 0, -1):
        row=ws.get_all_values()[idx]
        if len(row)>=2 and row[0]==guild_id and row[1]==race_id: ws.delete_rows(idx+1)

def _rows(results, race_id):
    rows=[r for r in results if r["race_id"]==race_id]
    return sorted(rows, key=lambda r:int(r["pos"]) if str(r.get("pos")).isdigit() else 9999)

def build_race_news(guild_id, race_id):
    races=get_all_races(guild_id); results=get_all_results(guild_id)
    race=next((r for r in races if r["race_id"]==race_id),None)
    if not race: return []
    rows=_rows(results,race_id)
    winner=next((r for r in rows if r.get("pos")=="1"),None)
    podium=[r for r in rows if str(r.get("pos")).isdigit() and int(r["pos"])<=3]
    podium_text=" • ".join(f"P{r['pos']} {r.get('driver','—')}" for r in podium)
    stories=[("race_result",f"RACE RESULT • R{race['round']} {race['circuit']}",
        f"**WHAT:** Race Result R{race['round']} selesai dan hasil telah masuk ke ledger.\n**WINNER:** {winner.get('driver','—') if winner else '—'}\n**PODIUM:** {podium_text or '—'}\n**POLE:** {race.get('pole_driver') or '—'} • {race.get('pole_time') or '—'}\n**FASTEST LAP:** {race.get('fastest_lap_driver') or '—'} • {race.get('fastest_lap_time') or '—'}\n**DRIVER OF THE DAY:** {race.get('driver_of_the_day') or '—'}")]
    ranked=rank_drivers(results,races)
    latest_names={str(r.get("driver","")).casefold() for r in rows}
    candidates=[s for s in ranked if s["name"].casefold() in latest_names]
    if candidates:
        c=max(candidates,key=lambda s:(s["wins"],s["podiums"],s["fastest_laps"],s["dotd"]))
        ms=milestone_stats(c)
        records=[]
        if c["wins"]==max(s["wins"] for s in ranked) and c["wins"]: records.append(f"total kemenangan tertinggi saat ini ({c['wins']})")
        if c["podiums"]==max(s["podiums"] for s in ranked) and c["podiums"]: records.append(f"total podium tertinggi saat ini ({c['podiums']})")
        if ms: records.append("milestone: "+", ".join(ms[-2:]))
        if records:
            stories.append(("record_achievement",f"RECORD & ACHIEVEMENT • {c['name']}",
                f"**WHAT:** Hasil R{race['round']} memperbarui catatan performa {c['name']}.\n**RESULT:** {c['wins']} win • {c['podiums']} podium • {c['fastest_laps']} fastest lap • {c['dotd']} DOTD.\n**UPDATE:** {'; '.join(records)}.\n**NOTE:** Statistik dihitung dari Race Result tersimpan."))
    names=[r["driver"] for r in rows if r.get("driver")]
    best=None
    for a,b in combinations(names,2):
        h=head_to_head(results,a,b); total=h["a_wins"]+h["b_wins"]+h["ties"]
        if total>=3:
            score=(abs(h["a_wins"]-h["b_wins"]),-total)
            if best is None or score<best[0]: best=(score,h,total)
    if best:
        _,h,total=best
        stories.append(("rivalry",f"RIVALRY TRACKER • {h['a']} vs {h['b']}",
            f"**WHAT:** Head-to-head update setelah R{race['round']}.\n**MATCHUPS:** {total} race bersama.\n**H2H:** {h['a']} **{h['a_wins']}** — {h['b_wins']} **{h['b']}** • Tie **{h['ties']}**.\n**NOTE:** Tracker hanya memakai posisi finish yang tersimpan."))
    return stories

async def publish_race_news(bot, guild_id, race_id):
    cfg=await asyncio.to_thread(get_paddock_config,guild_id)
    outputs=[x["channel_id"] for x in cfg["output_channels"]]
    if not outputs: return {"published":0,"skipped":0}
    published=skipped=0
    for story_type,title,body in await asyncio.to_thread(build_race_news,guild_id,race_id):
        if await asyncio.to_thread(_published,guild_id,race_id,story_type):
            skipped+=1; continue
        graphic=await asyncio.to_thread(render_paddock_news,title,body,"RACE RESULT","",None)
        sent=False
        for cid in outputs:
            ch=bot.get_channel(int(cid))
            if ch is None: continue
            try:
                await ch.send(file=discord.File(graphic,filename=f"vree-race-{story_type}.png"),allowed_mentions=discord.AllowedMentions.none())
                sent=True
            except (discord.Forbidden,discord.HTTPException) as exc:
                print(f"Race news output error in channel {cid}: {exc}")
        if sent:
            await asyncio.to_thread(_mark,guild_id,race_id,story_type); published+=1
    return {"published":published,"skipped":skipped}
