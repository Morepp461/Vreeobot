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
    milestone_stats,
    rank_drivers,
    season_records_after_race,
    race_record_events,
)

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
        len(row) >= 3
        and row[0] == guild_id
        and row[1] == race_id
        and row[2] == story_type
        for row in _sheet().get_all_values()[1:]
    )


def _mark(guild_id, race_id, story_type):
    import sheets

    _sheet().append_row(
        [
            guild_id,
            race_id,
            story_type,
            datetime.now(sheets.WIB).strftime("%Y-%m-%d %H:%M:%S"),
        ]
    )


def delete_race_news(guild_id, race_id):
    ws = _sheet()
    rows = ws.get_all_values()
    for idx in range(len(rows) - 1, 0, -1):
        row = rows[idx]
        if len(row) >= 2 and row[0] == guild_id and row[1] == race_id:
            ws.delete_rows(idx + 1)


def _rows(results, race_id):
    rows = [row for row in results if row["race_id"] == race_id]
    return sorted(
        rows,
        key=lambda row: int(row["pos"]) if str(row.get("pos")).isdigit() else 9999,
    )


def _article(headline: str, lead: str, body: list[str], facts: list[str]) -> str:
    sections = [
        f"**{MEDIA_NAME}**",
        f"**{headline}**",
        "",
        lead,
    ]
    if body:
        sections.extend(["", "\n\n".join(body)])
    if facts:
        sections.extend(["", "**FAKTA UTAMA**", "\n".join(f"• {fact}" for fact in facts)])
    sections.extend(["", "— Vreeo Paddock"])
    return "\n".join(sections)


def _sendable_chunks(text: str, limit: int = 1900) -> list[str]:
    if len(text) <= limit:
        return [text]

    chunks: list[str] = []
    current = ""
    for paragraph in text.split("\n\n"):
        candidate = f"{current}\n\n{paragraph}".strip()
        if len(candidate) <= limit:
            current = candidate
            continue
        if current:
            chunks.append(current)
        current = paragraph

    if current:
        chunks.append(current)

    return chunks


def build_race_news(guild_id, race_id):
    races = get_all_races(guild_id)
    results = get_all_results(guild_id)
    race = next((item for item in races if item["race_id"] == race_id), None)
    if not race:
        return []

    rows = _rows(results, race_id)
    winner = next((row for row in rows if row.get("pos") == "1"), None)
    podium = [
        row
        for row in rows
        if str(row.get("pos")).isdigit() and int(row["pos"]) <= 3
    ]

    podium_text = " • ".join(
        f"P{row['pos']} {row.get('driver', '—')}" for row in podium
    )
    round_label = f"Ronde {race['round']}"

    winner_name = winner.get("driver", "—") if winner else "—"
    lead = (
        f"{round_label} {race['circuit']} telah selesai. "
        f"{winner_name} keluar sebagai pemenang setelah menyelesaikan balapan "
        f"dengan hasil yang tercatat di Race Result Vreeobot."
    )

    race_body = [
        (
            f"Balapan {round_label} berlangsung di {race['circuit']}. "
            f"Posisi tiga besar ditempati oleh {podium_text or 'belum tersedia'}."
        ),
        (
            f"Posisi pole diraih {race.get('pole_driver') or 'belum tercatat'} "
            f"dengan waktu {race.get('pole_time') or 'belum tercatat'}. "
            f"Catatan fastest lap menjadi milik "
            f"{race.get('fastest_lap_driver') or 'belum tercatat'} "
            f"dengan waktu {race.get('fastest_lap_time') or 'belum tercatat'}."
        ),
        (
            f"Driver of the Day: {race.get('driver_of_the_day') or 'belum tercatat'}. "
            "Seluruh informasi di atas mengikuti data hasil balapan yang tersimpan."
        ),
    ]

    stories = [
        (
            "race_result",
            f"{winner_name.upper()} MENANG DI {str(race['circuit']).upper()}",
            _article(
                f"{winner_name} Menang di {race['circuit']}",
                lead,
                race_body,
                [
                    f"Pemenang: {winner_name}",
                    f"Podium: {podium_text or 'belum tersedia'}",
                    f"Pole: {race.get('pole_driver') or 'belum tercatat'} — {race.get('pole_time') or '—'}",
                    f"Fastest lap: {race.get('fastest_lap_driver') or 'belum tercatat'} — {race.get('fastest_lap_time') or '—'}",
                    f"Driver of the Day: {race.get('driver_of_the_day') or 'belum tercatat'}",
                ],
            ),
        )
    ]

    record_events = race_record_events(results, races, race_id)
    milestone_events = season_records_after_race(results, races, race_id)
    if record_events or milestone_events:
        items = [f"{event['name']} menetapkan {event['label']}" for event in record_events]
        items += [f"{event['name']} mencapai milestone {event['label']}" for event in milestone_events]
        stories.append(
            (
                "record_achievement",
                f"RECORD DAN MILESTONE DI {str(race['circuit']).upper()}",
                _article(
                    f"Record dan Milestone Baru di {race['circuit']}",
                    f"Hasil {round_label} menghasilkan catatan baru yang dapat diverifikasi dari Race Result.",
                    [". ".join(items) + "."],
                    [f"{event['type']}: {event['name']} — {event['label']}" for event in record_events + milestone_events],
                ),
            )
        )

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
        stories.append(
            (
                "rivalry",
                f"{h2h['a'].upper()} VS {h2h['b'].upper()}: H2H DIPERBARUI",
                _article(
                    f"{h2h['a']} vs {h2h['b']}: H2H Terbaru",
                    (
                        f"Hasil {round_label} menambah catatan pertemuan "
                        f"{h2h['a']} dan {h2h['b']} menjadi {total} balapan bersama."
                    ),
                    [
                        (
                            f"Dalam catatan head-to-head, {h2h['a']} mengungguli "
                            f"{h2h['b']} sebanyak {h2h['a_wins']} kali, sementara "
                            f"{h2h['b']} unggul {h2h['b_wins']} kali. "
                            f"{h2h['ties']} balapan berakhir dengan hasil imbang."
                        ),
                        (
                            "Tracker menggunakan posisi finis yang tersimpan pada "
                            "Race Result dan diperbarui setiap kali hasil balapan baru masuk."
                        ),
                    ],
                    [
                        f"Pertemuan: {total} balapan",
                        f"{h2h['a']}: {h2h['a_wins']} kemenangan H2H",
                        f"{h2h['b']}: {h2h['b_wins']} kemenangan H2H",
                        f"Imbang: {h2h['ties']}",
                    ],
                ),
            )
        )

    return stories


async def publish_race_news(bot, guild_id, race_id):
    cfg = await asyncio.to_thread(get_paddock_config, guild_id)
    outputs = [item["channel_id"] for item in cfg["output_channels"]]
    if not outputs:
        return {"published": 0, "skipped": 0}

    published = 0
    skipped = 0
    for story_type, _headline, article in await asyncio.to_thread(build_race_news, guild_id, race_id):
        if await asyncio.to_thread(_published, guild_id, race_id, story_type):
            skipped += 1
            continue

        current_count = await asyncio.to_thread(get_article_count_today, guild_id)
        if current_count >= await asyncio.to_thread(get_daily_article_limit):
            break

        embed = discord.Embed(
            title=_headline[:256],
            description=article[:4096],
            color=discord.Color.red(),
        )
        embed.set_footer(text="Vreeo Paddock • Artikel berbasis Race Result")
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
