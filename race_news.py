from __future__ import annotations

import asyncio
from datetime import datetime
from itertools import combinations

import discord

from paddock_data import get_paddock_config, get_article_count_today, get_daily_article_limit
from race_analytics_data import (
    get_all_races,
    get_all_results,
    head_to_head,
    race_record_events,
    season_records_after_race,
)
from race_sessions_data import get_sessions, get_session_results

NEWS_SHEET = "RaceNewsLog"
NEWS_HEADER = ["Guild ID", "Race ID", "Story Type", "Published At"]
MEDIA_NAME = "VREEO PADDOCK"


def _sheet():
    import gspread
    import sheets
    from config import SPREADSHEET_ID

    sh = sheets.get_client().open_by_key(SPREADSHEET_ID)
    try:
        ws = sh.worksheet(NEWS_SHEET)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=NEWS_SHEET, rows=1000, cols=4)
        ws.append_row(NEWS_HEADER)
    if len(ws.row_values(1)) < 4:
        ws.update("A1", [NEWS_HEADER])
    return ws


def _published(guild_id, race_id, story_type):
    return any(
        len(row) >= 3 and row[0] == guild_id and row[1] == race_id and row[2] == story_type
        for row in _sheet().get_all_values()[1:]
    )


def _mark(guild_id, race_id, story_type):
    import sheets
    _sheet().append_row([
        guild_id,
        race_id,
        story_type,
        datetime.now(sheets.WIB).strftime("%Y-%m-%d %H:%M:%S"),
    ])


def delete_race_news(guild_id, race_id):
    ws = _sheet()
    rows = ws.get_all_values()
    for idx in range(len(rows) - 1, 0, -1):
        if len(rows[idx]) >= 2 and rows[idx][0] == guild_id and rows[idx][1] == race_id:
            ws.delete_rows(idx + 1)


def _rows(results, race_id):
    rows = [row for row in results if row["race_id"] == race_id]
    return sorted(rows, key=lambda row: int(row["pos"]) if str(row.get("pos")).isdigit() else 9999)

def _session_rows(session_id):
    rows = get_session_results(session_id)
    return sorted(rows, key=lambda row: int(row["pos"]) if str(row.get("pos")).isdigit() else 9999)


def _session_article(session, rows):
    session_type = str(session.get("session_type", "")).upper()
    label = "Qualifying" if session_type == "QUALIFICATION" else "Sprint"
    winner = next((row for row in rows if str(row.get("pos")) == "1"), None)
    podium = [row for row in rows if str(row.get("pos")).isdigit() and int(row["pos"]) <= 3]
    winner_name = winner.get("driver", "—") if winner else "—"
    podium_text = " • ".join(f"P{row['pos']} {row.get('driver', '—')}" for row in podium)
    division = session.get("division") or "—"
    return _article(
        f"{label}: {winner_name} Kuasai {session.get('circuit') or 'Race Weekend'}",
        f"Hasil {label.lower()} R{session.get('round', '?')} divisi {division} tercatat otomatis dari input VreeoBot.",
        [
            f"Tiga besar: {podium_text or 'belum lengkap'}.",
            f"Grid/result yang tersimpan berisi {len(rows)} driver.",
        ],
        [
            f"P1: {winner_name}",
            f"Podium: {podium_text or '—'}",
            f"Divisi: {division}",
            f"Session: {label}",
        ],
        f"{label.upper()} REPORT",
    )


def _session_highlight(session, rows):
    session_type = str(session.get("session_type", "")).upper()
    if session_type != "SPRINT":
        return None
    gains = []
    for row in rows:
        try:
            grid = int(row.get("grid", ""))
            pos = int(row.get("pos", ""))
        except (TypeError, ValueError):
            continue
        if grid > pos:
            gains.append((grid - pos, row.get("driver", "—"), grid, pos))
    if not gains:
        return None
    gains.sort(reverse=True)
    gain, driver, grid, pos = gains[0]
    if gain < 3:
        return None
    return _article(
        f"Comeback Sprint: {driver} Naik {gain} Posisi",
        f"{driver} mencatat perpindahan posisi terbesar pada sprint R{session.get('round', '?')}.",
        [
            f"Driver tersebut finis P{pos} setelah start dari grid P{grid}.",
            "Sorotan ini hanya dibuat dari selisih Grid dan Pos yang terbaca di hasil sprint.",
        ],
        [
            f"Driver: {driver}",
            f"Grid: P{grid}",
            f"Finish: P{pos}",
            f"Gain: +{gain}",
        ],
        "SPRINT HIGHLIGHT",
    )


def build_session_news(guild_id, session_id):
    sessions = get_sessions(guild_id)
    session = next((item for item in sessions if item["session_id"] == session_id), None)
    if not session:
        return []
    rows = _session_rows(session_id)
    stories = [("session_result", _session_article(session, rows))]
    highlight = _session_highlight(session, rows)
    if highlight:
        stories.append(("session_highlight", highlight))
    return stories


async def publish_session_news(bot, guild_id, session_id):
    cfg = await asyncio.to_thread(get_paddock_config, guild_id)
    outputs = [item["channel_id"] for item in cfg["output_channels"]]
    if not outputs:
        return {"published": 0, "skipped": 0}

    published = 0
    skipped = 0
    for story_type, article in await asyncio.to_thread(build_session_news, guild_id, session_id):
        if await asyncio.to_thread(_published, guild_id, session_id, story_type):
            skipped += 1
            continue
        current_count = await asyncio.to_thread(get_article_count_today, guild_id)
        if current_count >= await asyncio.to_thread(get_daily_article_limit):
            break
        embed = _embed(article)
        sent = False
        for channel_id in outputs:
            channel = bot.get_channel(int(channel_id))
            if channel is None:
                continue
            try:
                await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
                sent = True
            except (discord.Forbidden, discord.HTTPException) as exc:
                print(f"Session news output error in channel {channel_id}: {exc}")
        if sent:
            await asyncio.to_thread(_mark, guild_id, session_id, story_type)
            published += 1
    return {"published": published, "skipped": skipped}


def delete_session_news(guild_id, session_id):
    delete_race_news(guild_id, session_id)


def _article(headline: str, lead: str, body: list[str], facts: list[str], category: str) -> dict:
    return {
        "headline": headline,
        "lead": lead,
        "body": body,
        "facts": facts,
        "category": category,
    }


def _race_article(race, rows):
    winner = next((row for row in rows if row.get("pos") == "1"), None)
    podium = [row for row in rows if str(row.get("pos")).isdigit() and int(row["pos"]) <= 3]
    winner_name = winner.get("driver", "—") if winner else "—"
    podium_text = " • ".join(f"P{row['pos']} {row.get('driver', '—')}" for row in podium)
    circuit = race["circuit"]
    round_label = f"Ronde {race['round']}"
    return _article(
        f"{winner_name} Menang di {circuit}",
        f"{winner_name} menjadi pemenang pada {round_label} di {circuit}, berdasarkan hasil race yang tersimpan di Vreeobot.",
        [
            f"Tiga besar ditempati {podium_text or 'belum lengkap'}. Hasil tersebut menjadi klasifikasi utama yang tercatat untuk balapan ini.",
            f"Pole position dicatat oleh {race.get('pole_driver') or 'belum tercatat'}"
            + (f" dengan waktu {race.get('pole_time')}." if race.get("pole_time") else "."),
            f"Fastest lap tercatat atas nama {race.get('fastest_lap_driver') or 'belum tercatat'}"
            + (f" ({race.get('fastest_lap_time')})." if race.get("fastest_lap_time") else "."),
        ],
        [
            f"Pemenang: {winner_name}",
            f"Podium: {podium_text or 'belum tersedia'}",
            f"Pole: {race.get('pole_driver') or '—'} — {race.get('pole_time') or '—'}",
            f"Fastest lap: {race.get('fastest_lap_driver') or '—'} — {race.get('fastest_lap_time') or '—'}",
            f"Driver of the Day: {race.get('driver_of_the_day') or '—'}",
        ],
        "RACE REPORT",
    )


def build_race_news(guild_id, race_id):
    races = get_all_races(guild_id)
    results = get_all_results(guild_id)
    race = next((item for item in races if item["race_id"] == race_id), None)
    if not race:
        return []

    rows = _rows(results, race_id)
    stories = []
    race_article = _race_article(race, rows)
    stories.append(("race_result", race_article))

    record_events = race_record_events(results, races, race_id)
    milestone_events = season_records_after_race(results, races, race_id)

    # Record and achievement are separate editorial events. Ordinary leaders
    # are never promoted to a record/achievement story.
    if record_events:
        facts = [f"{e['name']} — {e['label']}" for e in record_events]
        body = [
            "Data historis setelah balapan ini menunjukkan perubahan pada catatan tertinggi yang sebelumnya dimiliki di musim berjalan.",
            "Peristiwa hanya dicantumkan ketika angka setelah race benar-benar melewati rekor sebelumnya dan melibatkan pembalap pada race tersebut.",
        ]
        stories.append(("record", _article(
            f"Rekor Baru Tercatat di {race['circuit']}",
            f"{len(record_events)} catatan rekor baru terdeteksi setelah {race['circuit']}.",
            body,
            facts,
            "RECORD BREAKER",
        )))

    if milestone_events:
        facts = [f"{e['name']} — {e['label']}" for e in milestone_events]
        stories.append(("achievement", _article(
            f"Milestone Baru Setelah {race['circuit']}",
            f"Hasil {race['circuit']} membuat sejumlah pencapaian terukur melewati ambang milestone yang telah ditentukan.",
            [
                "Pencapaian di bawah berasal dari perubahan statistik akibat race ini; angka yang hanya menjadi pemimpin klasemen tidak otomatis dianggap achievement.",
            ],
            facts,
            "ACHIEVEMENT",
        )))

    names = [row["driver"] for row in rows if row.get("driver")]
    best = None
    for first, second in combinations(names, 2):
        h2h = head_to_head(results, first, second)
        total = h2h["a_wins"] + h2h["b_wins"] + h2h["ties"]
        if total >= 3:
            score = (abs(h2h["a_wins"] - h2h["b_wins"]), -total)
            if best is None or score < best[0]:
                best = (score, h2h, total)

    if best:
        _, h2h, total = best
        stories.append(("rivalry", _article(
            f"{h2h['a']} vs {h2h['b']}: H2H Terbaru",
            f"Hasil {race['round']} menambah satu pertemuan pada catatan head-to-head {h2h['a']} dan {h2h['b']}.",
            [
                f"Setelah {total} pertemuan yang memiliki hasil finis lengkap, {h2h['a']} unggul {h2h['a_wins']} kali dan {h2h['b']} unggul {h2h['b_wins']} kali.",
                f"{h2h['ties']} pertemuan tercatat imbang berdasarkan posisi finis.",
            ],
            [
                f"Pertemuan: {total} race",
                f"{h2h['a']}: {h2h['a_wins']} H2H",
                f"{h2h['b']}: {h2h['b_wins']} H2H",
                f"Imbang: {h2h['ties']}",
            ],
            "RIVALRY",
        )))

    return stories


def _embed(article: dict) -> discord.Embed:
    embed = discord.Embed(
        title=article["headline"][:256],
        description=article["lead"][:4096],
        color=discord.Color.red(),
    )
    embed.add_field(name="📰 " + article["category"], value="\n\n".join(article["body"])[:1024], inline=False)
    if article["facts"]:
        embed.add_field(name="📊 FAKTA UTAMA", value="\n".join(f"• {fact}" for fact in article["facts"])[:1024], inline=False)
    embed.add_field(name="Desk", value=MEDIA_NAME, inline=True)
    embed.set_footer(text="VREEO PADDOCK • Berbasis data terverifikasi")
    return embed


async def publish_race_news(bot, guild_id, race_id):
    cfg = await asyncio.to_thread(get_paddock_config, guild_id)
    outputs = [item["channel_id"] for item in cfg["output_channels"]]
    if not outputs:
        return {"published": 0, "skipped": 0}

    published = 0
    skipped = 0
    for story_type, article in await asyncio.to_thread(build_race_news, guild_id, race_id):
        if await asyncio.to_thread(_published, guild_id, race_id, story_type):
            skipped += 1
            continue
        current_count = await asyncio.to_thread(get_article_count_today, guild_id)
        if current_count >= await asyncio.to_thread(get_daily_article_limit):
            break

        embed = _embed(article)
        sent = False
        for channel_id in outputs:
            channel = bot.get_channel(int(channel_id))
            if channel is None:
                continue
            try:
                await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
                sent = True
            except (discord.Forbidden, discord.HTTPException) as exc:
                print(f"Race news output error in channel {channel_id}: {exc}")
        if sent:
            await asyncio.to_thread(_mark, guild_id, race_id, story_type)
            published += 1
    return {"published": published, "skipped": skipped}
