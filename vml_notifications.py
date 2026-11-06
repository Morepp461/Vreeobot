from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import re
import uuid
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import discord
from aiohttp import web

import sheets


SITE_URL = os.getenv("VML_SITE_URL", "https://vreeo-monoposto-league.vercel.app").rstrip("/")
WEBHOOK_SECRET = os.getenv("VML_WEBHOOK_SECRET", "").strip()
DISPATCH_URL = os.getenv("VML_DISPATCH_URL", "https://vreeo-monoposto-league.vercel.app/api/discord/dispatch").strip()
DISPATCH_SECRET = os.getenv("VML_DISPATCH_SECRET", "").strip()
_DISPATCH_POLLER_TASK: asyncio.Task | None = None

CHANNELS = {
    "announcements": int(os.getenv("VML_ANNOUNCEMENT_CHANNEL_ID", "1567973586906386543")),
    "schedule": int(os.getenv("VML_SCHEDULE_CHANNEL_ID", "1567973931976102038")),
    "results": int(os.getenv("VML_RESULTS_CHANNEL_ID", "1567974229079498844")),
    "logs": int(os.getenv("VML_SYSTEM_LOGS_CHANNEL_ID", "1567974493777829968")),
}

PUBLIC_EVENT_CHANNELS = {
    "driver_registered": "announcements",
    "playoff_event_closed": "announcements",
    "playoff_bracket_published": "announcements",
    "champion_crowned": "announcements",
    "schedule_updated": "schedule",
    "match_rescheduled": "schedule",
    "match_result_confirmed": "results",
    "playoff_result_confirmed": "results",
    "round_completed": "results",
}

PUBLIC_EVENT_HREFS = {
    "driver_registered": "/driver-list",
    "playoff_event_closed": "/playoff-bracket",
    "playoff_bracket_published": "/playoff-bracket",
    "champion_crowned": "/standings",
    "schedule_updated": "/schedule",
    "match_rescheduled": "/schedule",
    "match_result_confirmed": "/standings",
    "playoff_result_confirmed": "/playoff-bracket",
    "round_completed": "/standings",
}


def _vml_link_view(href: str) -> discord.ui.View:
    # Only allow same-site relative paths; event payloads must never supply arbitrary URLs.
    safe_href = href if href.startswith("/") and not href.startswith("//") else "/dashboard"
    view = discord.ui.View(timeout=None)
    view.add_item(
        discord.ui.Button(
            label="Buka di VML",
            style=discord.ButtonStyle.link,
            url=f"{SITE_URL}{safe_href}",
        )
    )
    return view

UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _db_request(method: str, table: str, payload=None, query: str = "", prefer: str | None = None):
    return sheets._supabase_request(method, table, payload, query=query, prefer=prefer)


async def _update_delivery(
    event_id: str,
    status: str,
    *,
    target: str | None = None,
    error: str | None = None,
    sent: bool = False,
) -> None:
    payload = {
        "status": status,
        "target": target,
        "last_error": error[:1000] if error else None,
        "updated_at": _utc_now().isoformat(),
    }
    if sent:
        payload["sent_at"] = _utc_now().isoformat()
    await asyncio.to_thread(
        _db_request,
        "PATCH",
        "discord_delivery_log",
        payload,
        query=f"?event_id=eq.{quote(event_id, safe='')}",
        prefer="return=minimal",
    )


async def _claim_delivery(event_id: str, event_type: str) -> str:
    now = _utc_now()
    row = {
        "event_id": event_id,
        "event_type": event_type,
        "status": "processing",
        "attempts": 1,
        "created_at": now.isoformat(),
        "updated_at": now.isoformat(),
    }
    inserted = await asyncio.to_thread(
        _db_request,
        "POST",
        "discord_delivery_log",
        [row],
        query="?on_conflict=event_id",
        prefer="resolution=ignore-duplicates,return=representation",
    )
    if isinstance(inserted, list) and inserted:
        return "claimed"
    if inserted is None:
        raise RuntimeError("Could not claim delivery event in Supabase")

    existing = await asyncio.to_thread(
        sheets.supabase_select,
        "discord_delivery_log",
        f"?event_id=eq.{quote(event_id, safe='')}&select=status,attempts,updated_at&limit=1",
    )
    if not isinstance(existing, list) or not existing:
        raise RuntimeError("Delivery event could not be read after duplicate claim")

    current = existing[0]
    status = str(current.get("status") or "")
    attempts = int(current.get("attempts") or 0)

    if status in {"sent", "skipped"}:
        return status

    if attempts >= 5:
        await _update_delivery(event_id, "skipped", error="Retry limit reached; manual review required.")
        return "skipped"

    if status == "failed":
        patch = await asyncio.to_thread(
            _db_request,
            "PATCH",
            "discord_delivery_log",
            {"status": "processing", "attempts": attempts + 1, "updated_at": now.isoformat(), "last_error": None},
            query=f"?event_id=eq.{quote(event_id, safe='')}&status=eq.failed&attempts=lt.5",
            prefer="return=representation",
        )
        if isinstance(patch, list) and patch:
            return "claimed"

    if status == "processing":
        stale_before = (now - timedelta(seconds=75)).isoformat()
        patch = await asyncio.to_thread(
            _db_request,
            "PATCH",
            "discord_delivery_log",
            {"status": "processing", "attempts": attempts + 1, "updated_at": now.isoformat()},
            query=(
                f"?event_id=eq.{quote(event_id, safe='')}"
                f"&status=eq.processing&attempts=lt.5&updated_at=lt.{quote(stale_before, safe='')}"
            ),
            prefer="return=representation",
        )
        if isinstance(patch, list) and patch:
            return "claimed"

    return "in_progress"


async def _get_channel(bot: discord.Client, channel_id: int):
    channel = bot.get_channel(channel_id)
    if channel is None:
        channel = await bot.fetch_channel(channel_id)
    return channel


async def _system_log(bot: discord.Client, title: str, description: str, *, color: int = 0x64748B) -> None:
    try:
        channel = await _get_channel(bot, CHANNELS["logs"])
        embed = discord.Embed(title=title[:250], description=description[:3500], color=color)
        embed.set_footer(text="VML Discord Integration")
        await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
    except Exception as exc:
        print(f"VML SYSTEM LOG DELIVERY FAILED: {type(exc).__name__}: {exc}")


async def _profile_names(profile_ids: list[str]) -> dict[str, str]:
    valid_ids = list(dict.fromkeys(x for x in profile_ids if UUID_RE.fullmatch(str(x or ""))))
    if not valid_ids:
        return {}
    joined = ",".join(valid_ids)
    rows = await asyncio.to_thread(
        sheets.supabase_select,
        "profiles",
        f"?id=in.({quote(joined, safe=',')})&select=id,display_name&limit=32",
    )
    if not isinstance(rows, list):
        return {}
    return {
        str(row.get("id")): str(row.get("display_name") or "Driver")
        for row in rows
        if row.get("id")
    }


async def _season_name(season_id: str | None) -> str:
    if not season_id or not UUID_RE.fullmatch(str(season_id)):
        return "VML"
    rows = await asyncio.to_thread(
        sheets.supabase_select,
        "seasons",
        f"?id=eq.{quote(season_id, safe='')}&select=name&limit=1",
    )
    if isinstance(rows, list) and rows:
        return str(rows[0].get("name") or "VML")
    return "VML"


async def _public_embed(event_type: str, data: dict) -> discord.Embed:
    color = 0xB42332
    title = "Vreeo Monoposto League"
    description = "Informasi terbaru dari VML."

    if event_type == "driver_registered":
        title = "Driver Baru Terdaftar"
        description = f"**{data.get('display_name') or 'Driver baru'}** telah terdaftar di VML."

    elif event_type == "schedule_updated":
        season_id = str(data.get("season_id") or "")
        season = str(data.get("season_name") or await _season_name(season_id))
        matches = data.get("matches")
        if not isinstance(matches, list):
            matches = []
        lines = []
        truncated = False
        for match in matches:
            if not isinstance(match, dict):
                continue
            scheduled_at = str(match.get("scheduled_at") or "")
            if scheduled_at:
                try:
                    parsed = datetime.fromisoformat(scheduled_at.replace("Z", "+00:00"))
                    if parsed.tzinfo is None:
                        parsed = parsed.replace(tzinfo=timezone.utc)
                    time_label = parsed.astimezone(timezone(timedelta(hours=7))).strftime(
                        "%d %b %Y, %H:%M WIB"
                    )
                except ValueError:
                    time_label = "Waktu TBA"
            else:
                time_label = "Waktu TBA"
            if str(match.get("status") or "") == "cancelled":
                time_label = "DIBATALKAN"
            line = (
                f"R{int(match.get('round') or match.get('round_number') or 0):02d} · "
                f"M{int(match.get('match') or match.get('match_number') or 0):02d} | "
                f"{time_label} | {match.get('circuit') or 'Circuit TBA'}\n"
                f"{match.get('home_driver_name') or 'Driver'} vs "
                f"{match.get('away_driver_name') or 'Driver'}"
            )
            candidate = "\n".join(lines + [line])
            if len(candidate) > 3500:
                truncated = True
                break
            lines.append(line)
        title = "Jadwal Lengkap Pertandingan"
        driver_count = int(data.get("drivers") or 0)
        match_count = int(data.get("matches_created") or len(matches))
        description = f"**{season}** · {driver_count} driver · {match_count} pertandingan"
        if lines:
            description += "\n\n" + "\n\n".join(lines)
        else:
            description += "\n\nJadwal lengkap tersedia di VML."
        if truncated:
            description += "\n\n… Jadwal lainnya dapat dilihat di website VML."

    elif event_type == "match_rescheduled":
        title = "Jadwal Pertandingan Berubah"
        description = (
            f"Round {data.get('round', '?')} · Match {data.get('match', '?')}\n"
            f"{data.get('home_driver_name') or 'Driver'} vs "
            f"{data.get('away_driver_name') or 'Driver'}\n"
            f"Waktu baru: {data.get('scheduled_at') or 'Periksa jadwal VML'}\n"
            f"Circuit: {data.get('circuit') or 'TBA'}"
        )

    elif event_type == "match_result_confirmed":
        home_name = str(data.get("home_driver_name") or "Driver")
        away_name = str(data.get("away_driver_name") or "Driver")
        winner_name = str(data.get("winner_name") or "TBD")
        title = "Hasil Pertandingan Resmi"
        description = (
            f"Round {data.get('round', '?')} · Match {data.get('match', '?')}\n"
            f"**{home_name} "
            f"{data.get('home_game_wins', 0)}–{data.get('away_game_wins', 0)} "
            f"{away_name}**\n"
            f"Pemenang: **{winner_name}**"
        )

    elif event_type == "playoff_result_confirmed":
        a_name = str(data.get("player_a_name") or "Driver")
        b_name = str(data.get("player_b_name") or "Driver")
        winner_name = str(data.get("winner_name") or "TBD")
        title = "Hasil Playoff Resmi"
        description = (
            f"**{data.get('match_code') or 'Playoff'} · {data.get('round') or 'Round'}**\n"
            f"{a_name} "
            f"{data.get('player_a_game_wins', 0)}–{data.get('player_b_game_wins', 0)} "
            f"{b_name}\n"
            f"Pemenang: **{winner_name}**"
        )

    elif event_type == "round_completed":
        season = await _season_name(str(data.get("season_id") or ""))
        title = "Round Selesai"
        description = (
            f"**{season} · Round {data.get('round', '?')}**\n"
            f"Seluruh {data.get('matches_completed', 0)} pertandingan telah selesai."
        )

    elif event_type == "champion_crowned":
        names = await _profile_names([str(data.get("champion_id") or "")])
        champion = names.get(str(data.get("champion_id") or ""), "Champion")
        season = await _season_name(str(data.get("season_id") or ""))
        title = "VML Champion Crowned"
        description = f"**{champion}** resmi menjadi juara {season}. 🏆"

    elif event_type == "playoff_bracket_published":
        season = str(data.get("season_name") or "VML")[:120]
        template = str(data.get("template_name") or "Custom Bracket")[:100]
        qualifiers = data.get("qualifiers")
        match_count = data.get("match_count")
        title = "Official Playoff Bracket Published"
        details = [f"Format: **{template}**"]
        if qualifiers not in (None, ""):
            details.append(f"Qualifiers: **{qualifiers} driver**")
        if match_count not in (None, ""):
            details.append(f"Bagan: **{match_count} pertandingan**")
        description = (
            f"Bracket playoff untuk **{season}** telah resmi dipublikasikan oleh Admin.\n\n"
            + " · ".join(details)
            + "\n\nBagan sudah dapat dilihat oleh seluruh member melalui website VML."
        )

    elif event_type == "playoff_event_closed":
        title = "Playoff Resmi Ditutup"
        description = (
            f"**{data.get('season_name') or 'VML'}**\n"
            "Rangkaian playoff telah ditutup. Terima kasih kepada seluruh peserta."
        )

    embed = discord.Embed(title=title, description=description, color=color)
    embed.set_footer(text="VREEO MONOPOSTO LEAGUE")
    href = PUBLIC_EVENT_HREFS.get(event_type, "/dashboard")
    embed.url = f"{SITE_URL}{href}"
    return embed


async def _send_public_event(bot: discord.Client, event_type: str, data: dict) -> str:
    channel_key = PUBLIC_EVENT_CHANNELS[event_type]
    channel = await _get_channel(bot, CHANNELS[channel_key])
    embed = await _public_embed(event_type, data)
    href = PUBLIC_EVENT_HREFS.get(event_type, "/dashboard")

    content = None
    allowed_mentions = discord.AllowedMentions.none()
    if event_type in {"schedule_updated", "match_rescheduled"}:
        guild = getattr(channel, "guild", None)
        roster_role = next(
            (
                role for role in getattr(guild, "roles", [])
                if role.name.strip().casefold() == "roster"
            ),
            None,
        )
        if roster_role is not None:
            content = roster_role.mention
            allowed_mentions = discord.AllowedMentions(
                roles=[roster_role],
                users=False,
                everyone=False,
            )
        else:
            await _system_log(
                bot,
                "Role Roster tidak ditemukan",
                "Notifikasi jadwal VML dikirim tanpa mention karena role bernama Roster tidak ditemukan di server tujuan.",
                color=0xD97706,
            )

    await channel.send(
        content=content,
        embed=embed,
        view=_vml_link_view(href),
        allowed_mentions=allowed_mentions,
    )
    return f"#{channel_key}"


async def _send_member_notification(bot: discord.Client, data: dict) -> str | None:
    user_id = str(data.get("recipient_user_id") or "")
    if not UUID_RE.fullmatch(user_id):
        raise ValueError("Personal notification is missing a valid VML user ID")

    # VML resolves the Discord OAuth identity in its own database and sends
    # the verified snowflake inside the signed webhook. Vreeobot must not
    # query VML member data from its separate Supabase project.
    discord_id = str(data.get("recipient_discord_id") or "")
    if not discord_id.isdigit() or not 16 <= len(discord_id) <= 22:
        return None

    user = await bot.fetch_user(int(discord_id))
    title = str(data.get("title") or "Notifikasi VWorld")[:250]
    body = str(data.get("body") or "Ada aktivitas baru di akun VML.")[:3500]
    embed = discord.Embed(title=title, description=body, color=0xB42332)
    category = str(data.get("category") or "VML").replace("_", " ").title()
    embed.set_author(name=f"VML · {category}")
    href = str(data.get("href") or "")
    if not (href.startswith("/") and not href.startswith("//")):
        href = "/dashboard"
    embed.url = SITE_URL + href
    embed.set_footer(text="Notifikasi personal VML · VWorld")
    await user.send(
        embed=embed,
        view=_vml_link_view(href),
        allowed_mentions=discord.AllowedMentions.none(),
    )
    return f"DM:{discord_id}"




async def _manage_event_driver_role(
    bot: discord.Client, data: dict, *, add: bool
) -> str | None:
    discord_id = str(data.get("discord_id") or "")
    role_value = str(data.get("role_id") or "")
    if not discord_id.isdigit() or not 16 <= len(discord_id) <= 22:
        raise ValueError("Event driver role event has no valid Discord member ID")
    if not role_value.isdigit():
        raise ValueError("Event driver role event has no valid role ID")
    role_id = int(role_value)

    for guild in bot.guilds:
        role = guild.get_role(role_id)
        if role is None:
            continue
        bot_member = guild.me
        if bot_member is None or not bot_member.guild_permissions.manage_roles:
            raise PermissionError(f"Vreeobot lacks Manage Roles in guild {guild.id}")
        if role >= bot_member.top_role:
            raise PermissionError(f"Driver role {role_id} is not below Vreeobot's highest role")
        try:
            member = await guild.fetch_member(int(discord_id))
        except discord.NotFound:
            return None
        if add:
            if role in member.roles:
                return f"{guild.name} (role already assigned)"
            await member.add_roles(role, reason="VML event registration approved")
            return f"{guild.name} (role assigned)"
        if role not in member.roles:
            return f"{guild.name} (role already absent)"
        await member.remove_roles(role, reason="VML event completed")
        return f"{guild.name} (role removed)"
    return None


async def handle_vml_webhook(bot: discord.Client, request: web.Request) -> web.Response:
    if not WEBHOOK_SECRET:
        return web.json_response({"error": "VML webhook secret is not configured"}, status=503)

    raw_body = await request.read()
    supplied_signature = request.headers.get("x-vml-signature", "").strip().lower()
    expected_signature = hmac.new(
        WEBHOOK_SECRET.encode("utf-8"),
        raw_body,
        hashlib.sha256,
    ).hexdigest()

    if not supplied_signature or not hmac.compare_digest(supplied_signature, expected_signature):
        return web.json_response({"error": "Invalid signature"}, status=401)

    try:
        envelope = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return web.json_response({"error": "Invalid JSON body"}, status=400)

    if not isinstance(envelope, dict) or envelope.get("source") != "vml-league-manager":
        return web.json_response({"error": "Invalid event envelope"}, status=400)

    event_type = str(envelope.get("event") or "").strip()
    if not event_type or request.headers.get("x-vml-event") != event_type:
        return web.json_response({"error": "Event header mismatch"}, status=400)

    try:
        event_id = str(uuid.UUID(str(envelope.get("event_id") or "")))
    except (ValueError, TypeError, AttributeError):
        return web.json_response({"error": "Invalid event ID"}, status=400)

    data = envelope.get("data")
    if not isinstance(data, dict):
        return web.json_response({"error": "Invalid event data"}, status=400)

    try:
        claim = await _claim_delivery(event_id, event_type)
        if claim in {"sent", "skipped"}:
            return web.json_response({"ok": True, "duplicate": True, "status": claim})
        if claim == "in_progress":
            return web.json_response({"error": "Event is already being processed"}, status=409)

        if event_type == "member_notification_created":
            target = await _send_member_notification(bot, data)
            if target is None:
                await _update_delivery(
                    event_id,
                    "skipped",
                    error="Recipient has no unique, verified Discord OAuth identity.",
                )
                await _system_log(
                    bot,
                    "Personal DM dilewati",
                    f"Event: {event_id}\nJenis: {event_type}\nAlasan: akun Discord belum terhubung atau identitas tidak valid.",
                )
                return web.json_response({"ok": True, "status": "skipped", "reason": "discord_not_linked"})

        elif event_type in {"event_driver_role_add", "event_driver_role_remove"}:
            target = await _manage_event_driver_role(
                bot,
                data,
                add=event_type == "event_driver_role_add",
            )
            if target is None:
                await _update_delivery(
                    event_id,
                    "skipped",
                    error="The Discord member or configured driver role was not found in the bot's guilds.",
                )
                await _system_log(
                    bot,
                    "Discord Driver Role dilewati",
                    f"Event: {event_id}\nJenis: {event_type}\nDiscord ID: {data.get('discord_id') or 'missing'}\nRole ID: {data.get('role_id') or 'missing'}",
                )
                return web.json_response({"ok": True, "status": "skipped", "reason": "member_or_role_not_found"})

        elif event_type == "standings_changed":
            await _update_delivery(
                event_id,
                "skipped",
                error="Standings updates are consolidated into result announcements.",
            )
            return web.json_response({"ok": True, "status": "skipped", "reason": "consolidated_event"})

        elif event_type in PUBLIC_EVENT_CHANNELS:
            target = await _send_public_event(bot, event_type, data)

        else:
            await _update_delivery(event_id, "skipped", error="Unsupported VML event type.")
            await _system_log(
                bot,
                "Event VML tidak dikenali",
                f"Event: {event_id}\nJenis: {event_type}",
            )
            return web.json_response({"ok": True, "status": "skipped", "reason": "unsupported_event"})

        await _update_delivery(event_id, "sent", target=target, sent=True)
        await _system_log(
            bot,
            "Notifikasi VML terkirim",
            f"Event: {event_id}\nJenis: {event_type}\nTujuan: {target}",
            color=0x16803C,
        )
        return web.json_response({"ok": True, "status": "sent", "target": target})

    except Exception as exc:
        reason = f"{type(exc).__name__}: {exc}"
        try:
            await _update_delivery(event_id, "failed", error=reason)
        except Exception as db_exc:
            print(f"VML DELIVERY LOG UPDATE FAILED: {type(db_exc).__name__}: {db_exc}")
        await _system_log(
            bot,
            "Pengiriman notifikasi VML gagal",
            f"Event: {event_id}\nJenis: {event_type}\nError: {reason[:1200]}",
            color=0xB42332,
        )
        print(f"VML WEBHOOK FAILED [{event_id}] {reason}")
        return web.json_response({"error": "Notification delivery failed"}, status=503)


def _post_dispatch() -> tuple[int, str]:
    request = Request(
        DISPATCH_URL,
        data=b"",
        headers={"x-vml-dispatch-secret": DISPATCH_SECRET},
        method="POST",
    )
    try:
        with urlopen(request, timeout=20) as response:
            return response.status, response.read().decode("utf-8", errors="replace")
    except HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", errors="replace")
    except URLError as exc:
        raise RuntimeError(str(exc)) from exc


async def _dispatch_poller(bot: discord.Client) -> None:
    await bot.wait_until_ready()
    if not DISPATCH_SECRET:
        print("VML DISPATCH POLLER DISABLED: VML_DISPATCH_SECRET is not configured.")
        return

    print(f"VML DISPATCH POLLER STARTED: url_configured={bool(DISPATCH_URL)}, secret_configured=True, interval_seconds=30")
    while not bot.is_closed():
        try:
            status, body = await asyncio.to_thread(_post_dispatch)
            if status >= 400:
                print(f"VML DISPATCH POLLER HTTP {status}: {body[:500]}")
            else:
                try:
                    result = json.loads(body)
                except json.JSONDecodeError:
                    result = {}
                processed = int(result.get("processed") or 0)
                delivered = int(result.get("delivered") or 0)
                failed = int(result.get("failed") or 0)
                print(
                    "VML DISPATCH POLLER HEARTBEAT: "
                    f"http={status}, processed={processed}, delivered={delivered}, failed={failed}"
                )
                if not isinstance(result, dict) or "processed" not in result:
                    print("VML DISPATCH POLLER WARNING: dispatcher returned HTTP success without a processed field.")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"VML DISPATCH POLLER ERROR: {type(exc).__name__}: {exc}")

        await asyncio.sleep(30)


def start_vml_dispatch_poller(bot: discord.Client) -> None:
    global _DISPATCH_POLLER_TASK
    if _DISPATCH_POLLER_TASK is None or _DISPATCH_POLLER_TASK.done():
        _DISPATCH_POLLER_TASK = asyncio.create_task(_dispatch_poller(bot))
