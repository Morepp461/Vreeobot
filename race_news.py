from __future__ import annotations

import asyncio
import json
from urllib.parse import quote
import urllib.parse
from datetime import datetime
from itertools import combinations

import discord

from paddock_data import (
    get_paddock_config,
    get_article_count_today,
    get_daily_article_limit,
    get_last_published_article,
)
from race_analytics_data import (
    get_all_races,
    get_all_results,
    get_analytics_snapshot,
    filter_race_division,
    head_to_head,
    rivalry_profile,
    race_record_events,
    season_records_after_race,
    championship_standings,
)
from race_sessions_data import get_sessions, get_session_results

NEWS_SHEET = "RaceNewsLog"
NEWS_HEADER = ["Guild ID", "Race ID", "Story Type", "Published At", "Message IDs", "Channel IDs"]
MEDIA_NAME = "VREEO PADDOCK"


def _key(value: str) -> str:
    return str(value or "").strip().casefold()


def _race_order_key(race: dict) -> tuple[int, float, int, str]:
    imported = str(race.get("imported_at", "") or "").strip()
    if imported:
        try:
            normalized = imported.replace("Z", "+00:00")
            return (0, datetime.fromisoformat(normalized).timestamp(), _int(race.get("round")) or 9999, str(race.get("race_id", "")))
        except (TypeError, ValueError, OverflowError):
            pass
    return (1, 0.0, _int(race.get("round")) or 9999, str(race.get("race_id", "")))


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
    # During Supabase read cutover, do not spend a Google Sheets read just to
    # check the duplicate-news guard.
    import sheets
    if sheets.supabase_read_enabled():
        query = (
            f"?guild_id=eq.{quote(str(guild_id), safe='')}"
            f"&race_id=eq.{urllib.parse.quote(str(race_id), safe='')}"
            f"&story_type=eq.{urllib.parse.quote(str(story_type), safe='')}"
            "&select=id,message_ids,channel_ids&limit=20"
        )
        sb = sheets.supabase_select("race_news_logs", query)
        if isinstance(sb, list):
            return any(
                bool(row.get("message_ids")) and bool(row.get("channel_ids"))
                for row in sb
            )

    return any(
        len(row) >= 3 and row[0] == guild_id and row[1] == race_id and row[2] == story_type
        for row in _sheet().get_all_values()[1:]
    )


def _mark(guild_id, race_id, story_type, deliveries=None):
    import sheets
    deliveries = deliveries or []
    message_ids = [str(message_id) for _, message_id in deliveries]
    channel_ids = [str(channel_id) for channel_id, _ in deliveries]
    published_at = datetime.now(sheets.WIB).isoformat()
    if sheets.supabase_read_enabled():
        sheets.supabase_upsert(
            "race_news_logs",
            [{
                "guild_id": str(guild_id),
                "race_id": str(race_id),
                "session_id": str(race_id),
                "story_type": str(story_type),
                "published_at": published_at,
                "message_ids": message_ids,
                "channel_ids": channel_ids,
            }],
            "id",
        )
        try:
            from paddock_data import invalidate_publication_caches
            invalidate_publication_caches(str(guild_id))
        except Exception:
            pass
        return

    _sheet().append_row([
        guild_id,
        race_id,
        story_type,
        datetime.now(sheets.WIB).strftime("%Y-%m-%d %H:%M:%S"),
        ",".join(message_ids),
        ",".join(channel_ids),
    ])
    try:
        from paddock_data import invalidate_publication_caches
        invalidate_publication_caches(str(guild_id))
    except Exception:
        pass


def delete_race_news(guild_id, race_id):
    ws = _sheet()
    rows = ws.get_all_values()
    deliveries = []
    for idx in range(len(rows) - 1, 0, -1):
        row = rows[idx]
        if len(row) >= 2 and row[0] == guild_id and row[1] == race_id:
            if len(row) >= 6 and row[4] and row[5]:
                for channel_id, message_id in zip(row[5].split(","), row[4].split(",")):
                    if channel_id.strip() and message_id.strip():
                        deliveries.append((channel_id.strip(), message_id.strip()))
            ws.delete_rows(idx + 1)

    qws = _queue_sheet()
    qrows = qws.get_all_values()
    for idx in range(len(qrows) - 1, 0, -1):
        if len(qrows[idx]) >= 2 and qrows[idx][0] == guild_id and qrows[idx][1] == race_id:
            qws.delete_rows(idx + 1)
    return deliveries


async def retract_race_news(bot, deliveries):
    for channel_id, message_id in deliveries or []:
        channel = bot.get_channel(int(channel_id))
        if channel is None:
            try:
                channel = await bot.fetch_channel(int(channel_id))
            except (discord.NotFound, discord.Forbidden, discord.HTTPException, ValueError) as exc:
                print(f"Race news channel fetch error for {channel_id}: {exc}")
                continue
        try:
            message = await channel.fetch_message(int(message_id))
            await message.delete()
        except (discord.NotFound, discord.Forbidden, discord.HTTPException, ValueError) as exc:
            print(f"Race news retract error for {channel_id}/{message_id}: {exc}")


def delete_session_news(guild_id, session_id):
    return delete_race_news(guild_id, session_id)


def _int(value):
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def _rows(results, race_id):
    rows = [row for row in results if row["race_id"] == race_id]
    return sorted(rows, key=lambda row: int(row["pos"]) if str(row.get("pos")).isdigit() else 9999)

def _session_rows(session_id):
    rows = get_session_results(session_id)
    return sorted(rows, key=lambda row: int(row["pos"]) if str(row.get("pos")).isdigit() else 9999)


def _gap_seconds(value: str) -> float | None:
    raw = str(value or "").strip().replace(",", ".")
    if not raw or raw in {"-:--.---", "+-:--.---", "+0.000"}:
        return None
    raw = raw.lstrip("+")
    try:
        if ":" in raw:
            parts = raw.split(":")
            return float(parts[0]) * 60 + float(parts[1])
        return float(raw)
    except ValueError:
        return None


def _session_article(session, rows):
    """Build a data-driven session report with multiple narrative branches."""
    session_type = str(session.get("session_type", "")).upper()
    label = "Qualifying" if session_type == "QUALIFICATION" else "Sprint"
    winner = next((row for row in rows if _int(row.get("pos")) == 1), None)
    second = next((row for row in rows if _int(row.get("pos")) == 2), None)
    third = next((row for row in rows if _int(row.get("pos")) == 3), None)
    winner_name = str(winner.get("driver", "—") if winner else "—").strip()
    podium_rows = [x for x in (winner, second, third) if x]
    podium = [str(x.get("driver", "—")).strip() for x in podium_rows]
    division = str(session.get("division") or "—").strip()
    round_no = session.get("round", "?")
    circuit = str(session.get("circuit") or "Race Weekend").strip()

    if label == "Qualifying":
        pole_time = str(winner.get("time", "—") if winner else "—").strip()
        gap = _gap_seconds(second.get("gap", "")) if second else None
        pole_team = str(winner.get("team", "")).strip() if winner else ""
        second_team = str(second.get("team", "")).strip() if second else ""
        same_team_top2 = bool(pole_team and second_team and pole_team.casefold() == second_team.casefold())

        if same_team_top2:
            headline = f"{pole_team} Amankan Baris Terdepan di {circuit}"
            lead = f"{winner_name} mengambil pole untuk {pole_team}, sementara {second.get('driver', '—')} mengunci P2. Dua posisi teratas Qualifying R{round_no} datang dari tim yang sama."
        elif gap is not None and gap <= 0.150:
            headline = f"{winner_name} Rebut Pole dengan Margin Tipis di {circuit}"
            lead = f"Pole Qualifying R{round_no} ditentukan hanya oleh {gap:.3f} detik: {winner_name} berada di depan {second.get('driver', '—')}."
        elif gap is not None and gap >= 1.000:
            headline = f"{winner_name} Buka Jarak Besar di Qualifying {circuit}"
            lead = f"{winner_name} memimpin Qualifying R{round_no} dengan jarak {gap:.3f} detik dari P2, {second.get('driver', '—')}."
        elif gap is not None:
            headline = f"{winner_name} Kuasai Pole di {circuit}"
            lead = f"{winner_name} menutup Qualifying R{round_no} sebagai P1 dengan keunggulan {gap:.3f} detik atas {second.get('driver', '—')}."
        else:
            headline = f"{winner_name} Pegang Pole di {circuit}"
            lead = f"{winner_name} memimpin hasil Qualifying R{round_no}; pole time tercatat {pole_time}."

        body = [
            f"Urutan teratas: **P1 {winner_name} • P2 {second.get('driver', '—') if second else '—'} • P3 {third.get('driver', '—') if third else '—'}**.",
            f"Pole time: **{pole_time}**.",
        ]
        if gap is not None:
            body.append(f"Jarak P1–P2: **{gap:.3f} detik**.")
        if same_team_top2:
            body.append(f"Baris depan dikuasai **{pole_team}**.")
        body.append("Pole menjadi basis bonus 2 poin Championship sesuai aturan scoring.")
        facts = [
            f"Pole: {winner_name}",
            f"Pole time: {pole_time}",
            f"P2: {second.get('driver', '—') if second else '—'}",
            f"Gap P1-P2: {second.get('gap', '—') if second else '—'}",
            f"Divisi: {division}",
        ]
    else:
        grid = _int(winner.get("grid")) if winner else None
        fastest = str(session.get("fastest_lap_driver") or "—").strip()
        fastest_time = str(session.get("fastest_lap_time") or "").strip()
        close = _gap_seconds(second.get("gap", "")) if second else None
        dnf_count = sum(1 for row in rows if str(row.get("status", "")).strip().upper() in {"DNF", "DSQ", "DNS", "DQ", "DISQUALIFIED"})
        podium_team_counts = {}
        for row in podium_rows:
            team = str(row.get("team", "")).strip()
            if team:
                podium_team_counts[team] = podium_team_counts.get(team, 0) + 1
        double_podium_team = next((team for team, count in podium_team_counts.items() if count >= 2), None)
        gain = grid - 1 if grid is not None else None

        if gain is not None and gain >= 5:
            headline = f"{winner_name} Naik {gain} Posisi untuk Menang di Sprint"
            lead = f"{winner_name} mengubah start P{grid} menjadi kemenangan pada Sprint R{round_no} di {circuit}. Pergerakan bersihnya mencapai +{gain} posisi."
        elif close is not None and close <= 0.500:
            headline = f"{winner_name} Menang dalam Sprint yang Diputus Tipis"
            lead = f"{winner_name} finis P1 di {circuit}; P2 hanya berjarak {close:.3f} detik pada Sprint R{round_no}."
        elif fastest.casefold() == winner_name.casefold() and fastest != "—":
            headline = f"{winner_name} Sapu Kemenangan dan Fastest Lap"
            lead = f"{winner_name} tidak hanya memimpin Sprint R{round_no}, tetapi juga tercatat sebagai pemegang fastest lap."
        elif double_podium_team:
            headline = f"{winner_name} Menang saat {double_podium_team} Amankan Double Podium"
            lead = f"{winner_name} memimpin Sprint R{round_no}, sementara {double_podium_team} menempatkan dua driver di tiga besar."
        elif dnf_count >= 2:
            headline = f"{winner_name} Menang dalam Sprint dengan {dnf_count} Hasil Non-Finis"
            lead = f"{winner_name} mengambil P1 di {circuit} dalam Sprint R{round_no}; ledger mencatat {dnf_count} hasil berstatus non-finis."
        else:
            headline = f"{winner_name} Ambil P1 di Sprint {circuit}"
            lead = f"{winner_name} memimpin Sprint R{round_no} di {circuit}, diikuti {second.get('driver', '—') if second else '—'} dan {third.get('driver', '—') if third else '—'}."

        body = [f"Podium Sprint: **P1 {winner_name} • P2 {second.get('driver', '—') if second else '—'} • P3 {third.get('driver', '—') if third else '—'}**."]
        if grid is not None:
            body.append(f"Start pemenang: **P{grid} → P1**.")
        if close is not None:
            body.append(f"Gap P1–P2: **{close:.3f} detik**.")
        body.append(f"Fastest lap: **{fastest}**" + (f" ({fastest_time})." if fastest_time else "."))
        if double_podium_team:
            body.append(f"Double podium: **{double_podium_team}**.")
        if dnf_count:
            body.append(f"Non-finish/DSQ/DNS tercatat: **{dnf_count}**.")
        facts = [
            f"Pemenang: {winner_name}",
            f"Grid → Finish: P{grid if grid is not None else '—'} → P1",
            f"Podium: {' • '.join(podium) or '—'}",
            f"Fastest lap: {fastest}",
            f"Divisi: {division}",
        ]

    return _article(headline, lead, body, facts, f"{label.upper()} REPORT")


def _session_highlight(session, rows):
    if str(session.get("session_type", "")).upper() != "SPRINT":
        return None
    gains = []
    for row in rows:
        grid, pos = _int(row.get("grid")), _int(row.get("pos"))
        if grid is not None and pos is not None and grid > pos:
            gains.append((grid - pos, row.get("driver", "—"), grid, pos))
    if not gains:
        return None
    gains.sort(key=lambda item: (-item[0], item[1].casefold()))
    gain, driver, grid, pos = gains[0]
    if gain < 3:
        return None
    return _article(
        f"{driver} Jadi Pencuri Spotlight: +{gain} Posisi",
        f"{driver} membuat pergerakan terbesar di Sprint, dari P{grid} ke P{pos}.",
        [
            f"Perubahan posisi bersih: **+{gain}**.",
            "Sorotan ini dihitung langsung dari kolom Grid dan Pos pada hasil Sprint.",
            "Tidak ada penilaian subjektif yang ditambahkan ke statistik.",
        ],
        [f"Driver: {driver}", f"Grid: P{grid}", f"Finish: P{pos}", f"Gain: +{gain}"],
        "SPRINT SPOTLIGHT",
    )



def build_session_news(guild_id, session_id):
    sessions = get_sessions(guild_id)
    session = next((item for item in sessions if item["session_id"] == session_id), None)
    if not session:
        return []
    rows = _session_rows(session_id)
    if not rows:
        return []

    stories = [("session_result", _session_article(session, rows))]
    session_type = str(session.get("session_type", "")).upper()

    if session_type == "QUALIFICATION":
        second = next((row for row in rows if _int(row.get("pos")) == 2), None)
        third = next((row for row in rows if _int(row.get("pos")) == 3), None)
        if second and third:
            gap23 = _gap_seconds(third.get("gap", ""))
            if gap23 is not None and gap23 <= 0.500:
                stories.append(("qualifying_battle", _article(
                    f"Pertarungan P2–P3 Cuma {gap23:.3f} Detik",
                    f"{second.get('driver', '—')} bertahan di P2, hanya {gap23:.3f} detik di depan {third.get('driver', '—')}.",
                    [f"P2: **{second.get('driver', '—')}**.", f"P3: **{third.get('driver', '—')}**.", f"Gap: **{gap23:.3f} detik**."],
                    [f"P2: {second.get('driver', '—')}", f"P3: {third.get('driver', '—')}", f"Gap: {gap23:.3f}s"],
                    "QUALIFYING BATTLE",
                )))
    elif session_type == "SPRINT":
        highlight = _session_highlight(session, rows)
        if highlight:
            stories.append(("session_highlight", highlight))
        else:
            second = next((row for row in rows if _int(row.get("pos")) == 2), None)
            if second:
                gap = _gap_seconds(second.get("gap", ""))
                if gap is not None and gap <= 1.000:
                    winner = next((row for row in rows if _int(row.get("pos")) == 1), None)
                    stories.append(("sprint_close_finish", _article(
                        f"{winner.get('driver', '—') if winner else 'P1'} Menang dengan Margin {gap:.3f} Detik",
                        f"Selisih antara P1 dan P2 pada Sprint R{session.get('round', '?')} hanya {gap:.3f} detik.",
                        [f"P1: **{winner.get('driver', '—') if winner else '—'}**.", f"P2: **{second.get('driver', '—')}**.", f"Margin: **{gap:.3f} detik**."],
                        [f"Gap P1-P2: {gap:.3f}s"],
                        "SPRINT CLOSE FINISH",
                    )))
    return stories


async def _resolve_output_channel(bot, channel_id):
    channel = bot.get_channel(int(channel_id))
    if channel is not None:
        return channel
    try:
        return await bot.fetch_channel(int(channel_id))
    except (discord.NotFound, discord.Forbidden, discord.HTTPException, ValueError) as exc:
        print(f"News output channel fetch error for {channel_id}: {exc}")
        return None


NEWS_QUEUE_SHEET = "RaceNewsQueue"
NEWS_QUEUE_HEADER = ["Guild ID", "Source ID", "Story Type", "Article JSON", "Queued At"]
_NEWS_WORKERS: dict[str, asyncio.Task] = {}


def _queue_sheet():
    import gspread
    import sheets
    from config import SPREADSHEET_ID
    sh = sheets.get_client().open_by_key(SPREADSHEET_ID)
    try:
        ws = sh.worksheet(NEWS_QUEUE_SHEET)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=NEWS_QUEUE_SHEET, rows=2000, cols=len(NEWS_QUEUE_HEADER))
        ws.append_row(NEWS_QUEUE_HEADER)
        return ws
    if len(ws.row_values(1)) < len(NEWS_QUEUE_HEADER):
        ws.update("A1", [NEWS_QUEUE_HEADER])
    return ws


def _queued_items(guild_id: str) -> list[tuple[str, str, dict, int]]:
    rows = _queue_sheet().get_all_values()
    out = []
    for idx, row in enumerate(rows[1:], start=2):
        if len(row) < 4 or row[0] != str(guild_id):
            continue
        try:
            article = json.loads(row[3])
        except (TypeError, ValueError):
            continue
        out.append((row[1], row[2], article, idx))
    return out


def _remove_queued_row(row_index: int):
    _queue_sheet().delete_rows(row_index)
_MIN_NEWS_COOLDOWN_MINUTES = 5


def _news_cooldown_minutes(planned_total: int) -> int:
    """Fixed five-minute gap between consecutive Paddock articles."""
    return _MIN_NEWS_COOLDOWN_MINUTES


def _queue_news(guild_id: str, source_id: str, stories: list[tuple[str, dict]]) -> int:
    queue = _queued_items(guild_id)
    existing = {(item[0], item[1]) for item in queue}
    daily_limit = get_daily_article_limit()
    current_count = get_article_count_today(guild_id)
    available = max(0, daily_limit - current_count - len(queue))
    ws = _queue_sheet()
    added = 0
    import sheets
    queued_at = datetime.now(sheets.WIB).strftime("%Y-%m-%d %H:%M:%S")
    for story_type, article in stories:
        if added >= available:
            break
        key = (source_id, story_type)
        if key in existing or _published(guild_id, source_id, story_type):
            continue
        ws.append_row([
            guild_id,
            source_id,
            story_type,
            json.dumps(article, ensure_ascii=False),
            queued_at,
        ])
        existing.add(key)
        added += 1
    return added


def _last_published_at(guild_id: str) -> datetime | None:
    latest = get_last_published_article(guild_id)
    if not latest or not latest.get("published_at"):
        return None
    try:
        import sheets
        return datetime.strptime(
            latest["published_at"], "%Y-%m-%d %H:%M:%S"
        ).replace(tzinfo=sheets.WIB)
    except (TypeError, ValueError):
        return None


async def _news_worker(bot, guild_id: str):
    """Drain the durable Google Sheets queue without dying on transient errors."""
    try:
        while True:
            try:
                queue = await asyncio.to_thread(_queued_items, guild_id)
                if not queue:
                    return

                current_count = await asyncio.to_thread(get_article_count_today, guild_id)
                daily_limit = await asyncio.to_thread(get_daily_article_limit)
                if current_count >= daily_limit:
                    await asyncio.sleep(60)
                    continue

                last = await asyncio.to_thread(_last_published_at, guild_id)
                if last is not None:
                    import sheets
                    planned_total = current_count + len(queue)
                    cooldown = _news_cooldown_minutes(planned_total)
                    elapsed = (datetime.now(sheets.WIB) - last).total_seconds()
                    remaining = cooldown * 60 - elapsed
                    if remaining > 0:
                        await asyncio.sleep(min(remaining, 300))
                        continue

                source_id, story_type, article, row_index = queue[0]
                if await asyncio.to_thread(_published, guild_id, source_id, story_type):
                    await asyncio.to_thread(_remove_queued_row, row_index)
                    continue

                cfg = await asyncio.to_thread(get_paddock_config, guild_id)
                outputs = [item["channel_id"] for item in cfg["output_channels"]]
                if not outputs:
                    return

                embed = _embed(article)
                deliveries = []
                for channel_id in outputs:
                    channel = await _resolve_output_channel(bot, channel_id)
                    if channel is None:
                        continue
                    try:
                        message = await channel.send(
                            embed=embed,
                            allowed_mentions=discord.AllowedMentions.none(),
                        )
                        deliveries.append((channel_id, message.id))
                    except (discord.Forbidden, discord.HTTPException) as exc:
                        print(f"News output error in channel {channel_id}: {exc}")

                if deliveries:
                    await asyncio.to_thread(_mark, guild_id, source_id, story_type, deliveries)
                    await asyncio.to_thread(_remove_queued_row, row_index)
                else:
                    await asyncio.sleep(60)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # A transient Sheets/Supabase/Discord failure must not kill
                # the worker permanently. The next iteration retries the
                # same queued story instead of abandoning the queue.
                print(
                    f"News worker iteration error for guild {guild_id} "
                    f"(queue retained): {type(exc).__name__}: {exc}"
                )
                await asyncio.sleep(60)
    except asyncio.CancelledError:
        raise
    finally:
        _NEWS_WORKERS.pop(guild_id, None)

def get_news_queue_items(guild_id: str) -> list[dict[str, str]]:
    """Return queued race-news items for Paddock status/diagnostics."""
    return [
        {
            "race_id": str(source_id),
            "story_type": str(story_type),
            "title": str(article.get("headline") or article.get("title") or story_type),
        }
        for source_id, story_type, article, _ in _queued_items(guild_id)
    ]


def get_news_queue_length(guild_id: str) -> int:
    return len(_queued_items(guild_id))


def _schedule_article(guild_id: str):
    import sheets
    rounds = sheets.get_calendar(str(guild_id))
    if not rounds:
        return None
    cfg = sheets.get_guild_config(str(guild_id)) or {}
    current = str(cfg.get("current_round") or "").strip()
    current_idx = next((i for i, item in enumerate(rounds) if str(item.get("round")) == current), -1)
    upcoming = rounds[current_idx:current_idx + 4] if current_idx >= 0 else rounds[:4]
    lines = [f"Round {item['round']}: **{item['circuit']}**" for item in upcoming]
    current_item = rounds[current_idx] if current_idx >= 0 else rounds[0]
    next_item = rounds[current_idx + 1] if current_idx >= 0 and current_idx + 1 < len(rounds) else None
    lead = f"Jadwal terkini menempatkan **Round {current_item['round']}: {current_item['circuit']}** sebagai round aktif."
    if next_item:
        lines.append(f"Berikutnya: Round {next_item['round']}: **{next_item['circuit']}**")
    article = _article(
        "Jadwal Race Terbaru Vreeo",
        lead,
        lines,
        [f"Current round: {current or '—'}", f"Total round: {len(rounds)}", f"Next: {next_item['circuit'] if next_item else '—'}"],
        "SCHEDULE UPDATE",
    )
    import hashlib
    schedule_key = hashlib.sha1((str(current) + "|" + "|".join(f"{r['round']}:{r['circuit']}" for r in rounds)).encode()).hexdigest()[:12]
    return f"CALENDAR-{schedule_key}", article


async def publish_schedule_news(bot, guild_id: str):
    """Queue the current calendar as a paced Paddock article after schedule changes."""
    item = await asyncio.to_thread(_schedule_article, str(guild_id))
    if not item:
        return {"published": 0, "queued": 0, "skipped": 0}
    source_id, article = item
    added = await asyncio.to_thread(_queue_news, str(guild_id), source_id, [("schedule_update", article)])
    if added:
        _start_news_worker(bot, str(guild_id))
    return {"published": 0, "queued": added, "skipped": 1 - added}


def _market_refresh_article() -> dict | None:
    rows = _market_rows()
    changed = [row for row in rows if row["change"] not in (None, 0) and row["market_value"] is not None]
    changed.sort(key=lambda row: abs(row["change"]), reverse=True)
    if not changed:
        return _article(
            "Market Value Berhasil Diperbarui",
            "Data Performance dan Achievement sudah disinkronkan ke Market Value.",
            ["Tidak ada perubahan Market Value terukur pada pembaruan ini."],
            [f"Driver tersinkron: {len(rows)}"],
            "MARKET UPDATE",
        )
    top = changed[:5]
    body = [
        f"**{row['name']}**: "
        f"{('¢p {:,.0f}'.format(row['previous_mv']) if row['previous_mv'] is not None else '—')} → "
        f"¢p {row['market_value']:,.0f} ({row['change']:+,.0f})."
        for row in top
    ]
    return _article(
        "Market Value Diperbarui",
        f"Resync Market menghasilkan {len(changed)} perubahan Market Value yang terdeteksi.",
        body,
        [f"Perubahan terdeteksi: {len(changed)}", f"Driver terbaca: {len(rows)}"],
        "MARKET UPDATE",
    )


async def publish_market_refresh_news(bot, guild_id: str):
    """Publish a fresh Market update after an explicit resync operation."""
    article = await asyncio.to_thread(_market_refresh_article)
    if not article:
        return {"published": 0, "queued": 0, "skipped": 0}
    import sheets
    source_id = f"MARKET-RESYNC-{datetime.now(sheets.WIB).strftime('%Y%m%d%H%M%S%f')}"
    added = await asyncio.to_thread(_queue_news, str(guild_id), source_id, [("market_resync", article)])
    if added:
        _start_news_worker(bot, str(guild_id))
    return {"published": 0, "queued": added, "skipped": 1 - added}


async def resume_news_workers(bot) -> None:
    rows = await asyncio.to_thread(lambda: _queue_sheet().get_all_values())
    guild_ids = {item[0] for item in rows[1:] if item and item[0]}
    for guild_id in guild_ids:
        _start_news_worker(bot, guild_id)


def _start_news_worker(bot, guild_id: str):
    worker = _NEWS_WORKERS.get(guild_id)
    if worker is None or worker.done():
        _NEWS_WORKERS[guild_id] = asyncio.create_task(_news_worker(bot, guild_id))


async def _publish_immediate_story(
    bot,
    guild_id,
    source_id,
    story_type,
    article,
    *,
    enforce_daily_limit: bool = True,
):
    """Publish a confirmed result immediately.

    The primary result report is a mandatory event notification, so callers
    can bypass the secondary-story daily quota while duplicate protection
    remains active. Secondary stories continue to respect the daily quota.
    """
    if _published(guild_id, source_id, story_type):
        return False
    if enforce_daily_limit:
        current_count = await asyncio.to_thread(get_article_count_today, guild_id)
        daily_limit = await asyncio.to_thread(get_daily_article_limit)
        if current_count >= daily_limit:
            return False
    cfg = await asyncio.to_thread(get_paddock_config, guild_id)
    outputs = [item["channel_id"] for item in cfg["output_channels"]]
    if not outputs:
        return False
    embed = _embed(article)
    deliveries = []
    for channel_id in outputs:
        channel = await _resolve_output_channel(bot, channel_id)
        if channel is None:
            continue
        try:
            message = await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
            deliveries.append((channel_id, message.id))
        except (discord.Forbidden, discord.HTTPException) as exc:
            print(f"Immediate news output error in channel {channel_id}: {exc}")
    if deliveries:
        await asyncio.to_thread(_mark, guild_id, source_id, story_type, deliveries)
    return bool(deliveries)


async def publish_session_news(
    bot,
    guild_id,
    session_id,
    fallback_session: dict | None = None,
    fallback_rows: list[dict] | None = None,
):
    cfg = await asyncio.to_thread(get_paddock_config, guild_id)
    if not cfg["output_channels"]:
        return {"published": 0, "queued": 0, "skipped": 0}

    try:
        stories = await asyncio.to_thread(build_session_news, guild_id, session_id)
    except Exception as exc:
        print(f"Session news builder error for {session_id}: {exc}")
        stories = []

    # The imported session is already committed to the ledger. If analytics
    # needs Sheets and is temporarily rate-limited, publish the confirmed
    # session result directly from the import payload.
    if not stories and fallback_session and fallback_rows:
        try:
            stories = [("session_result", _session_article(fallback_session, fallback_rows))]
        except Exception as exc:
            print(f"Session news fallback builder error for {session_id}: {exc}")

    if not stories:
        return {"published": 0, "queued": 0, "skipped": 0}

    # Confirmed Qualification/Sprint result is the priority update:
    # publish its main report immediately, independent of queue/cooldown.
    try:
        published = 1 if await _publish_immediate_story(
            bot, guild_id, session_id, stories[0][0], stories[0][1],
            enforce_daily_limit=True,
        ) else 0
    except Exception as exc:
        print(f"Immediate session news error: {exc}")
        published = 0
    queued_stories = stories[1:] if published else stories
    # Only the first confirmed result is immediate. Every following article,
    # including secondary session angles, goes through the five-minute queue.
    secondary_published = 0

    added = await asyncio.to_thread(_queue_news, guild_id, session_id, queued_stories)
    if added:
        _start_news_worker(bot, guild_id)
    skipped = max(0, len(queued_stories) - added)
    return {"published": published + secondary_published, "queued": added, "skipped": skipped}


def _article(headline: str, lead: str, body: list[str], facts: list[str], category: str) -> dict:
    return {
        "headline": headline,
        "lead": lead,
        "body": body,
        "facts": facts,
        "category": category,
    }


def _race_article(race, rows):
    """Write a race report around the actual shape of the result, not a fixed recap."""
    winner = next((row for row in rows if row.get("pos") == "1"), None)
    podium = [row for row in rows if str(row.get("pos")).isdigit() and int(row["pos"]) <= 3]
    winner_name = winner.get("driver", "—") if winner else "—"
    circuit = race["circuit"]
    round_no = race.get("round", "?")
    pole = race.get("pole_driver") or "—"
    fastest = race.get("fastest_lap_driver") or "—"
    dotd = race.get("driver_of_the_day") or "—"

    movements = []
    for row in rows:
        grid, pos = _int(row.get("grid")), _int(row.get("pos"))
        if grid is not None and pos is not None:
            movements.append((grid - pos, row.get("driver", "—"), grid, pos))
    biggest_gain = max(movements, default=(0, "—", 0, 0))
    biggest_loss = min(movements, default=(0, "—", 0, 0))

    close = []
    for row in rows:
        gap = _gap_seconds(row.get("gap", ""))
        pos = _int(row.get("pos"))
        if gap is not None and pos and pos > 1:
            close.append((gap, row.get("driver", "—"), pos))
    closest = min(close, default=None)

    winner_grid = _int(winner.get("grid")) if winner else None
    winner_story = []
    if winner_grid is not None and winner_grid > 1:
        winner_story.append(
            f"{winner_name} mengubah start P{winner_grid} menjadi P1, jadi kemenangan ini datang dari luar baris terdepan."
        )
    elif winner_name.casefold() == pole.casefold() and winner_name != "—":
        winner_story.append(
            f"{winner_name} mempertahankan posisi terdepan yang didapat lewat qualifying sampai garis finis."
        )
    else:
        winner_story.append(
            f"{winner_name} keluar dari R{round_no} sebagai nama terakhir yang tersisa di P1 setelah seluruh result dikunci."
        )

    if fastest != "—" and fastest.casefold() != winner_name.casefold():
        winner_story.append(
            f"Fastest lap justru menjadi milik {fastest}, sehingga dua indikator utama race ini terbagi antara pemenang dan pemburu lap tercepat."
        )
    if dotd != "—" and dotd.casefold() != winner_name.casefold():
        winner_story.append(
            f"Driver of the Day juga jatuh kepada {dotd}, memberi sorotan lain di luar P1."
        )

    if winner_name == pole:
        headline = f"{winner_name} Tahan Pole sampai P1 di {circuit}"
    elif biggest_gain[0] >= 5 and biggest_gain[1].casefold() != winner_name.casefold():
        headline = f"{winner_name} Menang, {biggest_gain[1]} Naik {biggest_gain[0]} Posisi"
    elif closest and closest[0] <= 1.0:
        headline = f"{winner_name} Menang saat Finis Dipisahkan {closest[0]:.3f} Detik"
    elif fastest != winner_name and fastest != "—":
        headline = f"{winner_name} Ambil P1, {fastest} Catat Fastest Lap"
    else:
        headline = f"{winner_name} Menutup R{round_no} di P1"

    podium_text = " • ".join(f"P{row['pos']} {row.get('driver', '—')}" for row in podium)
    body = winner_story
    if podium_text:
        body.append(f"Urutan podium yang tersimpan: **{podium_text}**.")
    if biggest_gain[0] > 0:
        body.append(
            f"Perubahan grid paling besar datang dari **{biggest_gain[1]}**, bergerak P{biggest_gain[2]} → P{biggest_gain[3]} "
            f"(**+{biggest_gain[0]}**)."
        )
    if biggest_loss[0] < 0:
        body.append(
            f"Di sisi sebaliknya, **{biggest_loss[1]}** kehilangan {abs(biggest_loss[0])} posisi dari P{biggest_loss[2]} ke P{biggest_loss[3]}."
        )
    if closest and closest[0] <= 1.0:
        body.append(
            f"Finis paling rapat yang terdeteksi adalah **{closest[0]:.3f} detik**, melibatkan {closest[1]} di P{closest[2]}."
        )

    facts = [
        f"Pemenang: {winner_name}",
        f"Podium: {podium_text or '—'}",
        f"Pole: {pole}",
        f"Fastest lap: {fastest}",
        f"DOTD: {dotd}",
    ]
    return _article(
        headline,
        f"R{round_no} di {circuit} punya cerita yang ditentukan oleh hubungan antara start, hasil akhir, dan performa lap yang tercatat.",
        body,
        facts,
        "RACE REPORT",
    )


def _market_rows():
    """Read only public Market Value fields; never touches Development cells."""
    import sheets
    try:
        ws = sheets.get_market_sheet()
        records = ws.get_all_values(value_render_option="UNFORMATTED_VALUE")
    except Exception:
        return []
    rows = []
    for row in records[6:]:
        if not row or not row[0]:
            continue
        name = str(row[0]).strip()
        if name.upper() == sheets.MARKET_DATA_END_MARKER:
            break
        if len(row) < 14 or str(row[1]).strip().casefold() != "driver":
            continue
        try:
            mv = float(row[11]) if row[11] not in ("", None) else None
            previous = float(row[12]) if row[12] not in ("", None) else None
            change = float(row[13]) if row[13] not in ("", None) else None
        except (TypeError, ValueError):
            continue
        rows.append({"name": name, "market_value": mv, "previous_mv": previous, "change": change})
    return rows


def _championship_snapshot(results, races):
    try:
        import sheets
        season = sheets.get_development_config().get("season", 1)
    except Exception:
        season = 1
    return championship_standings(results, races, season)


def _standings_before(results, races, race_id):
    ordered = sorted(
        races,
        key=_race_order_key,
    )
    target_idx = next((i for i, item in enumerate(ordered) if str(item.get("race_id")) == str(race_id)), -1)
    if target_idx <= 0:
        return {"drivers": [], "teams": [], "scoring": {}}
    before_races = ordered[:target_idx]
    before_ids = {str(r.get("race_id")) for r in before_races}
    before_results = [r for r in results if str(r.get("race_id")) in before_ids]
    return _championship_snapshot(before_results, before_races)


def _news_analytics_stories(guild_id, race, rows, results, races):
    """Generate evidence-backed, non-template secondary news angles."""
    stories = []
    round_no = race.get("round", "?")
    circuit = race.get("circuit", "Race Weekend")

    # 8/9 — Grid gain/loss.
    movements = []
    for row in rows:
        grid, pos = _int(row.get("grid")), _int(row.get("pos"))
        if grid is not None and pos is not None:
            movements.append((grid - pos, str(row.get("driver", "")).strip(), grid, pos))
    gains = sorted([x for x in movements if x[0] > 0], reverse=True)
    losses = sorted([x for x in movements if x[0] < 0])
    if gains and gains[0][0] >= 3:
        gain, name, grid, pos = gains[0]
        stories.append(("grid_gain", _article(
            f"{name} Lompat {gain} Posisi di {circuit}",
            f"Dari P{grid} ke P{pos}, {name} mencatat lonjakan grid terbesar pada R{round_no}.",
            [f"Start P{grid} menjadi finis P{pos}; {name} mengambil kembali {gain} posisi sepanjang race.",
             f"Selisih **{gain} posisi** adalah perpindahan terbesar di result kali ini.",
             f"Pergerakan ini menempatkan {name} sebagai salah satu perubahan posisi paling mencolok di R{round_no}."],
            [f"Driver: {name}", f"Gain: +{gain}", f"Grid: P{grid}", f"Finish: P{pos}"],
            "GRID GAIN",
        )))
    if losses and losses[0][0] <= -3:
        loss, name, grid, pos = losses[0]
        stories.append(("grid_loss", _article(
            f"{name} Terpental {abs(loss)} Posisi dari Grid",
            f"{name} berakhir di P{pos} setelah start P{grid}; ini penurunan terbesar di R{round_no}.",
            [f"{name} turun dari **P{grid} ke P{pos}**, kehilangan {abs(loss)} posisi dari grid awal.",
             f"Penurunan tersebut menjadi loss terbesar yang tercatat pada R{round_no}.",
             f"Result ini membuat {name} menjadi titik paling jelas di sisi negatif perubahan grid."],
            [f"Driver: {name}", f"Loss: {loss}", f"Grid: P{grid}", f"Finish: P{pos}"],
            "GRID LOSS",
        )))

    ordered_races = sorted(
        races,
        key=_race_order_key,
    )
    target_idx = next((i for i, item in enumerate(ordered_races) if str(item.get("race_id")) == str(race.get("race_id"))), -1)
    if target_idx >= 0:
        current_races = ordered_races[:target_idx + 1]
        current_ids = {str(r.get("race_id")) for r in current_races}
        current_results = [r for r in results if str(r.get("race_id")) in current_ids]
    else:
        current_races, current_results = races, results
    current = _championship_snapshot(current_results, current_races)
    before = _standings_before(results, races, str(race.get("race_id", "")))
    current_drivers = current["drivers"]
    before_drivers = before["drivers"]
    before_rank = {x["name"].casefold(): i + 1 for i, x in enumerate(before_drivers)}
    current_rank = {x["name"].casefold(): i + 1 for i, x in enumerate(current_drivers)}

    # 13 — Podium frequency, only after a fresh podium.
    latest_podium_names = {
        str(row.get("driver", "")).strip().casefold()
        for row in rows
        if (_int(row.get("pos")) or 99) <= 3 and str(row.get("driver", "")).strip()
    }
    freq_candidates = []
    for item in current_drivers:
        if item["name"].casefold() not in latest_podium_names:
            continue
        starts = int(item.get("starts", 0))
        podiums = int(item.get("podiums", 0))
        if starts >= 4:
            freq_candidates.append((podiums / starts, podiums, starts, item["name"]))
    if freq_candidates:
        freq, podiums, starts, name = max(freq_candidates, key=lambda x: (x[0], x[1], -x[2], x[3].casefold()))
        stories.append(("podium_frequency", _article(
            f"{name} Menjaga Podium Rate {freq * 100:.1f}%",
            f"Podium di R{round_no} membuat catatan {name} menjadi {podiums} podium dari {starts} start.",
            [f"Dengan podium terbaru, {name} sekarang punya **{podiums} podium dari {starts} start**.",
             f"Artinya sekitar **{freq * 100:.1f}%** dari start yang tercatat berakhir di tiga besar.",
             f"R{round_no} menambah satu hasil yang langsung mengubah catatan kumulatif tersebut."],
            [f"Driver: {name}", f"Podiums: {podiums}", f"Starts: {starts}", f"Rate: {freq * 100:.1f}%"],
            "PODIUM FREQUENCY",
        )))

    # 24 — Championship position progress.
    movers = []
    for name, rank in current_rank.items():
        old = before_rank.get(name)
        if old is not None and old - rank >= 2:
            movers.append((old - rank, name, old, rank))
    if movers:
        gain, name, old, new = max(movers, key=lambda x: (x[0], -x[3], x[1].casefold()))
        stories.append(("position_progress", _article(
            f"{name} Naik {gain} Tingkat di Klasemen",
            f"R{round_no} menggeser {name} dari P{old} ke P{new} Championship.",
            [f"Sebelum R{round_no}, {name} berada di **P{old}** championship.",
             f"Setelah poin race masuk, posisinya berubah menjadi **P{new}**.",
             f"Perpindahan {gain} tingkat ini berasal dari perubahan poin aktual, bukan proyeksi klasemen."],
            [f"Driver: {name}", f"Before: P{old}", f"After: P{new}", f"Gain: +{gain}"],
            "POSITION PROGRESS",
        )))

    # 25/26/27 — Points gap, championship swing, closest battle.
    if len(current_drivers) >= 2:
        leader, runner = current_drivers[0], current_drivers[1]
        current_gap = float(leader["points"]) - float(runner["points"])
        before_gap = None
        if len(before_drivers) >= 2:
            before_gap = float(before_drivers[0]["points"]) - float(before_drivers[1]["points"])
        if before_gap is not None and abs(current_gap - before_gap) >= 5:
            direction = "menyempit" if current_gap < before_gap else "melebar"
            stories.append(("championship_swing", _article(
                f"Gap Championship {direction.title()} {abs(current_gap - before_gap):g} Poin",
                f"Jarak {leader['name']}–{runner['name']} berubah dari {before_gap:g} menjadi {current_gap:g} poin setelah R{round_no}.",
                [f"Sebelum: **{before_gap:g} poin**.", f"Sekarang: **{current_gap:g} poin**.", f"Delta gap: **{current_gap - before_gap:+g} poin**."],
                [f"Leader: {leader['name']}", f"P2: {runner['name']}", f"Gap: {current_gap:g}"],
                "CHAMPIONSHIP SWING",
            )))

        adjacent = []
        for idx in range(len(current_drivers) - 1):
            left, right = current_drivers[idx], current_drivers[idx + 1]
            gap = float(left["points"]) - float(right["points"])
            adjacent.append((gap, idx + 1, left["name"], right["name"]))
        if adjacent:
            gap, rank, a, b = min(adjacent, key=lambda x: (x[0], x[1], x[2].casefold()))
            if gap <= 5:
                stories.append(("closest_championship_battle", _article(
                    f"{a} dan {b} Dipisahkan {gap:g} Poin",
                    f"Duel terdekat di klasemen kini terjadi di P{rank}–P{rank + 1} setelah R{round_no}.",
                    [f"{a}: **{current_drivers[rank - 1]['points']:g} poin**.", f"{b}: **{current_drivers[rank]['points']:g} poin**.", f"Margin: **{gap:g} poin**."],
                    [f"Positions: P{rank} & P{rank + 1}", f"Gap: {gap:g}", f"Pair: {a} vs {b}"],
                    "CLOSEST CHAMPIONSHIP BATTLE",
                )))

    # 28 — Recent average finish improvement.
    ordered_races = sorted(
        races,
        key=_race_order_key,
    )
    race_ids = [str(r.get("race_id")) for r in ordered_races]
    if len(race_ids) >= 6:
        recent_ids, prior_ids = set(race_ids[-3:]), set(race_ids[-6:-3])
        recent_rows = [r for r in results if str(r.get("race_id")) in recent_ids]
        prior_rows = [r for r in results if str(r.get("race_id")) in prior_ids]
        improvements = []
        for name in {str(r.get("driver", "")).strip() for r in recent_rows if str(r.get("driver", "")).strip()}:
            recent_pos = [_int(r.get("pos")) for r in recent_rows if _key(r.get("driver", "")) == _key(name) and _int(r.get("pos")) is not None]
            prior_pos = [_int(r.get("pos")) for r in prior_rows if _key(r.get("driver", "")) == _key(name) and _int(r.get("pos")) is not None]
            if len(recent_pos) >= 2 and len(prior_pos) >= 2:
                recent_avg, prior_avg = sum(recent_pos) / len(recent_pos), sum(prior_pos) / len(prior_pos)
                improvements.append((prior_avg - recent_avg, name, prior_avg, recent_avg))
        improvements = [x for x in improvements if x[0] >= 2]
        if improvements:
            delta, name, prior_avg, recent_avg = max(improvements, key=lambda x: (x[0], x[1].casefold()))
            stories.append(("most_improved", _article(
                f"{name} Sedang Menanjak",
                f"Rata-rata finisnya membaik dari P{prior_avg:.1f} ke P{recent_avg:.1f} pada dua blok tiga race terakhir.",
                [f"Rata-rata finish tiga race sebelumnya berada di **P{prior_avg:.1f}**.",
             f"Pada tiga race terbaru, angka itu berubah menjadi **P{recent_avg:.1f}**.",
             f"Perbedaannya **{delta:.1f} posisi per race**, menunjukkan arah perubahan yang konsisten di sample ini."],
                [f"Driver: {name}", f"Previous avg: {prior_avg:.1f}", f"Recent avg: {recent_avg:.1f}"],
                "MOST IMPROVED",
            )))

    # 29 — Team consistency.
    team_series = {}
    for team in {str(r.get("team", "")).strip() for r in results if str(r.get("team", "")).strip()}:
        positions = [_int(r.get("pos")) for r in results if _key(r.get("team", "")) == _key(team) and _int(r.get("pos")) is not None]
        if len(positions) >= 6:
            mean = sum(positions) / len(positions)
            spread = (sum((p - mean) ** 2 for p in positions) / len(positions)) ** 0.5
            team_series[team] = (spread, mean, len(positions))
    if team_series:
        team, (spread, mean, starts) = min(team_series.items(), key=lambda item: (item[1][0], item[1][1], item[0].casefold()))
        stories.append(("team_consistency", _article(
            f"{team} Paling Stabil di Finishing Order",
            f"{team} memiliki sebaran posisi finis paling rapat di antara tim dengan minimal enam result.",
            [f"Dari **{starts} result**, rata-rata posisi {team} adalah **P{mean:.2f}**.",
             f"Sebaran posisi berada di **{spread:.2f}** poin deviasi standar.",
             f"Ukuran ini menggambarkan seberapa rapat hasil finis tim tersebut di sample yang tersedia."],
            [f"Team: {team}", f"Spread: {spread:.2f}", f"Avg finish: P{mean:.2f}"],
            "TEAM CONSISTENCY",
        )))

    # 31/32/33/35/36 — Market Value.
    market = _market_rows()
    changed = [x for x in market if x["change"] is not None and x["change"] != 0 and x["market_value"] is not None and x["previous_mv"] is not None]
    if changed:
        biggest = max(changed, key=lambda x: (abs(x["change"]), x["name"].casefold()))
        direction = "naik" if biggest["change"] > 0 else "turun"
        stories.append(("market_biggest_mover", _article(
            f"{biggest['name']} Jadi Market Mover Terbesar",
            f"Market Value {biggest['name']} {direction} ¢p {abs(biggest['change']):,.0f} setelah pembaruan race.",
            [f"Previous MV: **¢p {biggest['previous_mv']:,.0f}**.", f"Current MV: **¢p {biggest['market_value']:,.0f}**.", f"Perubahan: **¢p {biggest['change']:+,.0f}**."],
            [f"Driver: {biggest['name']}", f"Change: ¢p {biggest['change']:+,.0f}", f"MV: ¢p {biggest['market_value']:,.0f}"],
            "BIGGEST MARKET MOVER",
        )))
        rising = sorted([x for x in changed if x["change"] > 0], key=lambda x: x["change"], reverse=True)
        falling = sorted([x for x in changed if x["change"] < 0], key=lambda x: x["change"])
        if rising:
            x = rising[0]
            stories.append(("market_value_change", _article(
                f"{x['name']} Naik di Market Value",
                f"Setelah R{round_no}, Market Value {x['name']} bertambah ¢p {x['change']:,.0f}.",
                [f"Previous: **¢p {x['previous_mv']:,.0f}**.", f"Now: **¢p {x['market_value']:,.0f}**.", f"Delta: **¢p {x['change']:+,.0f}**."],
                [f"Driver: {x['name']}", f"Change: +¢p {x['change']:,.0f}"],
                "MARKET VALUE CHANGE",
            )))
        if falling:
            x = falling[0]
            stories.append(("market_value_drop", _article(
                f"{x['name']} Kehilangan ¢p {abs(x['change']):,.0f}",
                f"Market Value {x['name']} turun menjadi ¢p {x['market_value']:,.0f} setelah update terbaru.",
                [f"Previous: **¢p {x['previous_mv']:,.0f}**.", f"Current: **¢p {x['market_value']:,.0f}**.", f"Delta: **¢p {x['change']:+,.0f}**."],
                [f"Driver: {x['name']}", f"Drop: ¢p {abs(x['change']):,.0f}"],
                "MARKET VALUE DROP ALERT",
            )))
        x = max(changed, key=lambda item: abs(item["change"]))
        trend = "RISING" if x["change"] > 0 else "FALLING"
        stories.append(("market_value_trend", _article(
            f"Trend MV: {x['name']} {trend}",
            f"Pergerakan terbaru menempatkan Market Value {x['name']} dalam tren {trend.lower()}.",
            [f"Previous → Current: **¢p {x['previous_mv']:,.0f} → ¢p {x['market_value']:,.0f}**.", f"Perubahan terakhir: **¢p {x['change']:+,.0f}**.", "Trend ini mendeskripsikan perubahan aktual, bukan prediksi."],
            [f"Driver: {x['name']}", f"Trend: {trend}", f"Delta: ¢p {x['change']:+,.0f}"],
            "MARKET VALUE TREND",
        )))
        milestones = []
        for x in changed:
            if x["previous_mv"] is None:
                continue
            old_bucket, new_bucket = int(x["previous_mv"] // 10000), int(x["market_value"] // 10000)
            if old_bucket != new_bucket:
                boundary = (new_bucket if x["change"] > 0 else old_bucket) * 10000
                milestones.append((x, boundary))
        if milestones:
            x, boundary = max(milestones, key=lambda item: abs(item[0]["change"]))
            verb = "Menembus" if x["change"] > 0 else "Melewati ke bawah"
            stories.append(("market_value_milestone", _article(
                f"{x['name']} {verb} ¢p {boundary:,.0f}",
                f"Market Value {x['name']} melewati batas ¢p {boundary:,.0f} pada update R{round_no}.",
                [f"Previous: **¢p {x['previous_mv']:,.0f}**.", f"Current: **¢p {x['market_value']:,.0f}**.", f"Delta: **¢p {x['change']:+,.0f}**."],
                [f"Driver: {x['name']}", f"Milestone: ¢p {boundary:,.0f}"],
                "MARKET VALUE MILESTONE",
            )))

    # 44 — Record Cabinet, distinct from individual record alerts.
    record_events = race_record_events(results, races, str(race.get("race_id", "")))
    by_driver = {}
    for event in record_events:
        by_driver.setdefault(event["name"].casefold(), []).append(event)
    for events in by_driver.values():
        if len(events) >= 2:
            name = events[0]["name"]
            categories = [event["label"].split(":")[0] for event in events]
            stories.append(("record_cabinet", _article(
                f"{name} Tambah {len(categories)} Isi ke Record Cabinet",
                f"R{round_no} membuat {name} menambah beberapa kategori record sekaligus.",
                [f"Record baru: **{' • '.join(categories)}**.", "Cabinet hanya menghitung record yang benar-benar terpecahkan pada race terbaru."],
                [f"Driver: {name}", f"New records: {len(categories)}"],
                "RECORD CABINET",
            )))
            break

    return stories


def build_race_news(guild_id, race_id):
    races, results = get_analytics_snapshot(guild_id)
    race = next((item for item in races if item["race_id"] == race_id), None)
    if not race:
        return []

    # Every race-news story is scoped to the race's division. Championship,
    # rivalry, record, achievement, and historical trend calculations must not
    # combine Premio and Zwei into one dataset.
    division = str(race.get("division", "")).strip().casefold()
    races, results = filter_race_division(races, results, division)
    race = next((item for item in races if str(item.get("race_id")) == str(race_id)), None)
    if not race:
        return []

    rows = _rows(results, race_id)

    # Pole is sourced once from Qualification P1; RaceMeta is legacy-only.
    if not race.get("pole_driver"):
        try:
            import sheets
            season = int(float(sheets.get_development_config().get("season", 1)))
            for session in get_sessions(guild_id, "QUALIFICATION"):
                try:
                    session_season = int(float(session.get("season") or 1))
                except (TypeError, ValueError):
                    session_season = 1
                if (
                    session_season != season
                    or str(session.get("round", "")) != str(race.get("round", ""))
                    or str(session.get("division", "")).strip().casefold() != str(race.get("division", "")).strip().casefold()
                ):
                    continue
                pole_row = next(
                    (
                        row for row in get_session_results(session["session_id"])
                        if _int(row.get("pos")) == 1
                        and str(row.get("status", "")).strip().upper() not in {"DNF", "DSQ", "DQ", "DISQUALIFIED"}
                    ),
                    None,
                )
                if pole_row:
                    race = dict(race)
                    race["pole_driver"] = str(pole_row.get("driver", "")).strip()
                    race["pole_time"] = str(pole_row.get("time", "")).strip()
                break
        except Exception:
            pass

    stories = [("race_result", _race_article(race, rows))]

    # Build a small set of evidence-backed secondary angles so the Paddock
    # does not publish the same generic race recap every round.
    winner = next((row for row in rows if _int(row.get("pos")) == 1), None)
    podium = [row for row in rows if _int(row.get("pos")) and _int(row.get("pos")) <= 3]
    if winner:
        winner_name = winner.get("driver", "—")
        pole = race.get("pole_driver") or ""
        grid = _int(winner.get("grid"))
        if pole and winner_name.casefold() != pole.casefold() and grid is not None and grid > 1:
            stories.append(("race_comeback", _article(
                f"{winner_name}: Menang dari Grid P{grid}",
                f"{winner_name} mengambil kemenangan setelah tidak start dari pole di {race['circuit']}.",
                [
                    f"Grid awal: **P{grid}** → finish **P1**.",
                    f"Pole race dicatat oleh **{pole}**.",
                    "Angle ini hanya diterbitkan ketika Grid dan Pole tersedia di data.",
                ],
                [f"Driver: {winner_name}", f"Start: P{grid}", "Finish: P1", f"Pole: {pole}"],
                "RACE COMEBACK",
            )))

        team_counts = {}
        for row in podium:
            team = str(row.get("team", "")).strip()
            if team:
                team_counts.setdefault(team, 0)
                team_counts[team] += 1
        double_team = next((team for team, count in team_counts.items() if count >= 2), None)
        if double_team:
            names = [row.get("driver", "—") for row in podium if str(row.get("team", "")).strip().casefold() == double_team.casefold()]
            stories.append(("team_double_podium", _article(
                f"{double_team} Kuasai {len(names)} Slot Podium",
                f"{double_team} menempatkan {len(names)} driver di tiga besar pada R{race['round']}.",
                [
                    f"Driver: **{' • '.join(names)}**.",
                    f"Posisi podium yang diraih: **{', '.join('P'+str(row.get('pos')) for row in podium if str(row.get('team','')).casefold() == double_team.casefold())}**.",
                ],
                [f"Team: {double_team}", f"Podium slots: {len(names)}"],
                "TEAM STORY",
            )))

    record_events = race_record_events(results, races, race_id)
    milestone_events = season_records_after_race(results, races, race_id)

    if record_events:
        for idx, event in enumerate(record_events):
            stories.append((f"record_{idx}", _article(
                f"REKOR PECAH: {event['name']}",
                f"{event['name']} sekarang memegang angka tertinggi yang tercatat untuk **{event['label'].split(':')[0]}** setelah R{race['round']}.",
                [
                    f"Catatan baru: **{event['label']}**.",
                    f"Angka **{event['value']}** melewati catatan sebelumnya; karena itu event ini tercatat sebagai perubahan rekor pada R{race['round']}.",
                ],
                [f"Driver: {event['name']}", f"Record: {event['label']}", f"Value: {event['value']}"],
                "RECORD BREAKER",
            )))

    if milestone_events:
        for idx, event in enumerate(milestone_events):
            stories.append((f"achievement_{idx}", _article(
                f"ACHIEVEMENT UNLOCKED: {event['name']}",
                f"{event['name']} melewati milestone **{event['label']}** setelah R{race['round']} di {race['circuit']}.",
                [
                    f"Milestone yang baru tercapai: **{event['label']}**.",
                    f"Threshold **{event['label']}** baru terlewati setelah hasil R{race['round']} masuk ke statistik season.",
                ],
                [f"Driver: {event['name']}", f"Milestone: {event['label']}", f"Value: {event['value']}"],
                "ACHIEVEMENT",
            )))

    # Rivalries are season-wide. A driver does not need to appear in the
    # current race to remain part of an established H2H story.
    names = sorted(
        {
            str(row.get("driver", "")).strip()
            for row in results
            if str(row.get("driver", "")).strip()
        },
        key=str.casefold,
    )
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
        try:
            import sheets
            season = sheets.get_development_config().get("season", 1)
            profile = rivalry_profile(results, races, guild_id, h2h["a"], h2h["b"], season)
            recent = profile["last5_race"]
            stories.append(("rivalry_profile", _article(
                f"Rivalry Profile: {profile['a']} vs {profile['b']}",
                f"R{race['round']} membawa duel ini ke {profile['meetings']} pertemuan race.",
                [
                    f"Race H2H: **{profile['race']['a_wins']}–{profile['race']['b_wins']}**, imbang {profile['race']['ties']}.",
                    f"5 race terakhir: **{profile['a']} {recent[profile['a']]}–{recent[profile['b']]} {profile['b']}**.",
                    f"Championship: **{profile['championship'][profile['a']]}–{profile['championship'][profile['b']]} poin**.",
                    f"Race streak: **{profile['race_streak']['driver'] or 'tidak ada'} ({profile['race_streak']['length']})**.",
                ],
                [f"Drivers: {profile['a']} vs {profile['b']}", f"Meetings: {profile['meetings']}", f"Close races: {profile['close_races']}", f"Activity: {profile['activity']}"],
                "RIVALRY PROFILE",
            )))
        except Exception:
            stories.append(("rivalry", _article(
                f"{h2h['a']} vs {h2h['b']}: H2H Terbaru",
                f"R{race['round']} menambah satu pertemuan pada duel {h2h['a']} vs {h2h['b']}.",
                [
                    f"Setelah **{total}** pertemuan lengkap, {h2h['a']} unggul **{h2h['a_wins']}** kali dan {h2h['b']} unggul **{h2h['b_wins']}** kali.",
                    f"Imbang: **{h2h['ties']}**.",
                ],
                [f"Meetings: {total}", f"{h2h['a']}: {h2h['a_wins']}", f"{h2h['b']}: {h2h['b_wins']}", f"Ties: {h2h['ties']}"],
                "RIVALRY",
            )))


    stories.extend(_news_analytics_stories(guild_id, race, rows, results, races))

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


async def publish_race_news(
    bot,
    guild_id,
    race_id,
    fallback_race: dict | None = None,
    fallback_rows: list[dict] | None = None,
):
    cfg = await asyncio.to_thread(get_paddock_config, guild_id)
    if not cfg["output_channels"]:
        return {"published": 0, "queued": 0, "skipped": 0}

    try:
        stories = await asyncio.to_thread(build_race_news, guild_id, race_id)
    except Exception as exc:
        print(f"Race news builder error for {race_id}: {exc}")
        stories = []

    # The race ledger is already committed before news publishing starts.
    # Keep Paddock independent: if analytics/Supabase data is temporarily
    # unavailable, publish the confirmed result from the import payload.
    if not stories and fallback_race and fallback_rows:
        try:
            stories = [("race_result", _race_article(fallback_race, fallback_rows))]
        except Exception as exc:
            print(f"Race news fallback builder error for {race_id}: {exc}")

    if not stories:
        return {"published": 0, "queued": 0, "skipped": 0}

    # Confirmed Race result is the priority update:
    # publish the main race report immediately, independent of queue/cooldown.
    try:
        published = 1 if await _publish_immediate_story(
            bot, guild_id, race_id, stories[0][0], stories[0][1],
            enforce_daily_limit=False,
        ) else 0
    except Exception as exc:
        print(f"Immediate race news error: {exc}")
        published = 0
    queued_stories = stories[1:] if published else stories
    # Only the first confirmed result is immediate. Every following article,
    # including achievements/records/rivalries, goes through the five-minute
    # durable queue so one article never lands immediately after another.
    secondary_published = 0

    added = await asyncio.to_thread(_queue_news, guild_id, race_id, queued_stories)
    if added:
        _start_news_worker(bot, guild_id)
    skipped = max(0, len(queued_stories) - added)
    return {"published": published + secondary_published, "queued": added, "skipped": skipped}