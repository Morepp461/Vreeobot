from __future__ import annotations

import asyncio
from datetime import datetime
from itertools import combinations
from math import ceil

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
    queue = _NEWS_QUEUES.get(guild_id, [])
    if queue:
        _NEWS_QUEUES[guild_id] = [
            item for item in queue if item[0] != race_id
        ]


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
    session_type = str(session.get("session_type", "")).upper()
    label = "Qualifying" if session_type == "QUALIFICATION" else "Sprint"
    winner = next((row for row in rows if str(row.get("pos")) == "1"), None)
    second = next((row for row in rows if str(row.get("pos")) == "2"), None)
    third = next((row for row in rows if str(row.get("pos")) == "3"), None)
    winner_name = winner.get("driver", "—") if winner else "—"
    podium = [x.get("driver", "—") for x in (winner, second, third) if x]
    division = session.get("division") or "—"
    round_no = session.get("round", "?")
    circuit = session.get("circuit") or "Race Weekend"

    if label == "Qualifying":
        gap = _gap_seconds(second.get("gap", "")) if second else None
        if gap is not None:
            headline = f"{winner_name} Meraih Pole — Selisih {gap:.3f} Detik"
            lead = f"{winner_name} mengunci P1 di {circuit}; P2 tertinggal {gap:.3f} detik pada Qualifying R{round_no}."
        else:
            headline = f"{winner_name} Kunci Pole di {circuit}"
            lead = f"{winner_name} memimpin hasil Qualifying R{round_no} di {circuit}."
        body = [
            f"P1 **{winner_name}**, disusul {second.get('driver', '—') if second else '—'} dan {third.get('driver', '—') if third else '—'}.",
            f"Pole time: **{winner.get('time', '—') if winner else '—'}**.",
            "Pole ini menjadi basis bonus 2 poin Championship sesuai aturan scoring.",
        ]
        facts = [
            f"Pole: {winner_name}",
            f"Pole time: {winner.get('time', '—') if winner else '—'}",
            f"P2: {second.get('driver', '—') if second else '—'}",
            f"Gap P1-P2: {second.get('gap', '—') if second else '—'}",
            f"Divisi: {division}",
        ]
    else:
        grid = _int(winner.get("grid")) if winner else None
        finish = _int(winner.get("pos")) if winner else None
        gain = grid - finish if grid is not None and finish is not None else 0
        fastest = session.get("fastest_lap_driver") or "—"
        if gain >= 3:
            headline = f"{winner_name} Membalikkan Keadaan: +{gain} Posisi di Sprint"
            lead = f"{winner_name} menang di Sprint R{round_no} setelah start dari grid P{grid} dan finis P1."
        elif winner_name and winner_name == fastest:
            headline = f"{winner_name} Lengkap: Menang dan Fastest Lap"
            lead = f"{winner_name} memimpin Sprint R{round_no} sekaligus tercatat sebagai pemilik fastest lap."
        else:
            headline = f"{winner_name} Menang di Sprint {circuit}"
            lead = f"{winner_name} memimpin Sprint R{round_no} di {circuit}, dengan {len(rows)} hasil masuk ledger."
        body = [
            f"Podium Sprint: **P1 {winner_name} • P2 {second.get('driver', '—') if second else '—'} • P3 {third.get('driver', '—') if third else '—'}**.",
            f"Start P{grid if grid is not None else '—'} → finish P1 untuk {winner_name}.",
            f"Fastest lap: **{fastest}**" + (f" ({session.get('fastest_lap_time')})." if session.get("fastest_lap_time") else "."),
        ]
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
    stories = [("session_result", _session_article(session, rows))]
    highlight = _session_highlight(session, rows)
    if highlight:
        stories.append(("session_highlight", highlight))
    return stories


_NEWS_QUEUES: dict[str, list[tuple[str, str, dict]]] = {}
_NEWS_WORKERS: dict[str, asyncio.Task] = {}
_MIN_NEWS_COOLDOWN_MINUTES = 10
_DAILY_NEWS_WINDOW_MINUTES = 24 * 60


def _news_cooldown_minutes(planned_total: int) -> int:
    """Spread the planned daily queue across the day, never faster than 10m."""
    planned = max(1, min(int(planned_total), 40))
    return max(_MIN_NEWS_COOLDOWN_MINUTES, ceil(_DAILY_NEWS_WINDOW_MINUTES / planned))


def _queue_news(guild_id: str, source_id: str, stories: list[tuple[str, dict]]) -> int:
    queue = _NEWS_QUEUES.setdefault(guild_id, [])
    existing = {(source_id, story_type) for story_type, _, _ in queue}
    daily_limit = get_daily_article_limit()
    current_count = get_article_count_today(guild_id)
    available = max(0, daily_limit - current_count - len(queue))
    added = 0
    for story_type, article in stories:
        if added >= available:
            break
        key = (source_id, story_type)
        if key in existing or _published(guild_id, source_id, story_type):
            continue
        queue.append((source_id, story_type, article))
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
    try:
        while True:
            queue = _NEWS_QUEUES.get(guild_id, [])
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

            source_id, story_type, article = queue[0]
            cfg = await asyncio.to_thread(get_paddock_config, guild_id)
            outputs = [item["channel_id"] for item in cfg["output_channels"]]
            if not outputs:
                return

            embed = _embed(article)
            sent = False
            for channel_id in outputs:
                channel = bot.get_channel(int(channel_id))
                if channel is None:
                    continue
                try:
                    await channel.send(
                        embed=embed,
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
                    sent = True
                except (discord.Forbidden, discord.HTTPException) as exc:
                    print(f"News output error in channel {channel_id}: {exc}")

            if sent:
                await asyncio.to_thread(_mark, guild_id, source_id, story_type)
                queue.pop(0)
            else:
                await asyncio.sleep(60)
    except asyncio.CancelledError:
        raise
    finally:
        _NEWS_WORKERS.pop(guild_id, None)


def get_news_queue_length(guild_id: str) -> int:
    return len(_NEWS_QUEUES.get(guild_id, []))


def _start_news_worker(bot, guild_id: str):
    worker = _NEWS_WORKERS.get(guild_id)
    if worker is None or worker.done():
        _NEWS_WORKERS[guild_id] = asyncio.create_task(_news_worker(bot, guild_id))


async def publish_session_news(bot, guild_id, session_id):
    cfg = await asyncio.to_thread(get_paddock_config, guild_id)
    if not cfg["output_channels"]:
        return {"published": 0, "queued": 0, "skipped": 0}

    stories = await asyncio.to_thread(build_session_news, guild_id, session_id)
    added = await asyncio.to_thread(_queue_news, guild_id, session_id, stories)
    if added:
        _start_news_worker(bot, guild_id)
    skipped = max(0, len(stories) - added)
    return {"published": 0, "queued": added, "skipped": skipped}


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
    circuit = race["circuit"]
    round_no = race.get("round", "?")
    pole = race.get("pole_driver") or "—"
    fastest = race.get("fastest_lap_driver") or "—"
    dotd = race.get("driver_of_the_day") or "—"

    gainers = []
    for row in rows:
        grid, pos = _int(row.get("grid")), _int(row.get("pos"))
        if grid is not None and pos is not None:
            gainers.append((grid - pos, row.get("driver", "—"), grid, pos))
    biggest_gain = max(gainers, default=(0, "—", 0, 0))
    losers = [item for item in gainers if item[0] < 0]
    biggest_loss = min(losers, default=(0, "—", 0, 0))

    close = []
    for row in rows:
        gap = _gap_seconds(row.get("gap", ""))
        pos = _int(row.get("pos"))
        if gap is not None and pos and pos > 1:
            close.append((gap, row.get("driver", "—"), pos))
    closest = min(close, default=None)

    if winner_name == pole:
        headline = f"{winner_name} Convert Pole Jadi Kemenangan di {circuit}"
        lead = f"Pole berubah menjadi kemenangan untuk {winner_name} pada R{round_no}; start terdepan berhasil dikonversi menjadi P1."
    elif biggest_gain[0] >= 5:
        headline = f"{winner_name} Menang, {biggest_gain[1]} Mengamuk dari P{biggest_gain[2]}"
        lead = f"{winner_name} mengambil kemenangan di {circuit}, sementara {biggest_gain[1]} mencatat gain terbesar: +{biggest_gain[0]} posisi."
    elif closest and closest[0] <= 1.0:
        headline = f"{winner_name} Menang dalam Finis Ketat di {circuit}"
        lead = f"R{round_no} di {circuit} ditutup dengan margin {closest[0]:.3f} detik untuk {closest[1]} di P{closest[2]}."
    elif fastest != winner_name:
        headline = f"{winner_name} Menang, {fastest} Rebut Fastest Lap"
        lead = f"{winner_name} membawa P1 di {circuit}, tetapi fastest lap jatuh kepada {fastest}."
    else:
        headline = f"{winner_name} Menang di {circuit}"
        lead = f"{winner_name} keluar sebagai pemenang R{round_no} di {circuit}."

    podium_text = " • ".join(f"P{row['pos']} {row.get('driver', '—')}" for row in podium)
    body = [
        f"Podium: **{podium_text or 'belum lengkap'}**.",
        f"Pole: **{pole}** • Fastest Lap: **{fastest}** • DOTD: **{dotd}**.",
    ]
    if biggest_gain[0] > 0:
        body.append(f"Pergerakan terbesar ke depan: **{biggest_gain[1]} +{biggest_gain[0]}** (P{biggest_gain[2]} → P{biggest_gain[3]}).")
    if biggest_loss[0] < 0:
        body.append(f"Penurunan posisi terbesar: **{biggest_loss[1]} {biggest_loss[0]}**.")
    if closest and closest[0] <= 1.0:
        body.append(f"Margin finis paling rapat yang terbaca: **{closest[0]:.3f} detik**.")

    facts = [
        f"Pemenang: {winner_name}",
        f"Podium: {podium_text or '—'}",
        f"Pole: {pole}",
        f"Fastest lap: {fastest}",
        f"DOTD: {dotd}",
    ]
    return _article(headline, lead, body, facts, "RACE REPORT")



def build_race_news(guild_id, race_id):
    races, results = get_analytics_snapshot(guild_id)
    race = next((item for item in races if item["race_id"] == race_id), None)
    if not race:
        return []

    rows = _rows(results, race_id)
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
                    "Perubahan ini hanya dipublikasikan ketika statistik setelah race benar-benar melewati rekor sebelumnya.",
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
                    "Pencapaian hanya dipicu ketika angka sebelum race masih di bawah threshold dan hasil race membuatnya melewati threshold tersebut.",
                ],
                [f"Driver: {event['name']}", f"Milestone: {event['label']}", f"Value: {event['value']}"],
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
            f"R{race['round']} menambah satu pertemuan pada duel {h2h['a']} vs {h2h['b']}.",
            [
                f"Setelah **{total}** pertemuan lengkap, {h2h['a']} unggul **{h2h['a_wins']}** kali dan {h2h['b']} unggul **{h2h['b_wins']}** kali.",
                f"Imbang: **{h2h['ties']}**.",
            ],
            [f"Meetings: {total}", f"{h2h['a']}: {h2h['a_wins']}", f"{h2h['b']}: {h2h['b_wins']}", f"Ties: {h2h['ties']}"],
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
    if not cfg["output_channels"]:
        return {"published": 0, "queued": 0, "skipped": 0}

    stories = await asyncio.to_thread(build_race_news, guild_id, race_id)
    added = await asyncio.to_thread(_queue_news, guild_id, race_id, stories)
    if added:
        _start_news_worker(bot, guild_id)
    skipped = max(0, len(stories) - added)
    return {"published": 0, "queued": added, "skipped": skipped}
