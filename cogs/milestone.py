from __future__ import annotations

import asyncio
import calendar
import io
import re
from uuid import uuid4
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import discord
from discord import app_commands
from discord.ext import commands, tasks

import sheets
from PIL import Image, ImageDraw, ImageFont, ImageOps

WIB = ZoneInfo("Asia/Jakarta")
OG_TENURE_TIERS = ((3, "OG Member I"), (4, "OG Member II"), (5, "OG Member III"), (6, "OG Member IV"), (7, "OG Member V"), (8, "OG Member VI"), (9, "OG Member VII"), (10, "OG Member VIII"), (11, "OG Member IX"), (12, "OG Member X"), (24, "OG Member XI"), (36, "OG Member XII"), (37, "OG Member XIII"))
FOUNDING_CUTOFF = date(2026, 7, 1)
WEEKLY_STAR = ((20, "Rising Spark"), (50, "Active Star"), (100, "Shining Star"), (250, "Elite Star"), (500, "Legendary Star"), (750, "Supernova"))
LIFETIME_STAR = ((500, "Lifetime Initiate"), (1000, "Lifetime Contributor"), (2500, "Lifetime Achiever"), (5000, "Lifetime Veteran"), (10000, "Lifetime Champion"), (25000, "Lifetime Icon"), (50000, "Lifetime Legend"), (500000, "Lifetime Mythic"), (1000000, "Lifetime Eternal"))
DEFAULT_THRESHOLDS = {str(n): n for n, _ in WEEKLY_STAR}
WEEKLY_THRESHOLDS = (1000, 2500, 5000, 10000, 25000, 50000)
DEFAULT_SERVER_THRESHOLDS = {f"weekly_{n}": n for n in WEEKLY_THRESHOLDS}
DEFAULT_SERVER_THRESHOLDS.update({"daily_1000": 1000, "growth_10": 10, "channel_100": 100})
CHOICES = [app_commands.Choice(name=f"Weekly {name} ({n:,} pesan/minggu)", value=f"weekly_{n}") for n, name in WEEKLY_STAR]
CHOICES += [app_commands.Choice(name=f"Lifetime {name} ({n:,} pesan total)", value=f"lifetime_{n}") for n, name in LIFETIME_STAR]
CHOICES += [app_commands.Choice(name=f"Server {n:,} pesan/minggu", value=f"weekly_{n}")
            for n in WEEKLY_THRESHOLDS]
CHOICES += [
    app_commands.Choice(name="Daily Surge (pesan/hari)", value="daily_1000"),
    app_commands.Choice(name="Community Growth (member baru)", value="growth_10"),
    app_commands.Choice(name="Channel Revival (pesan/channel)", value="channel_100"),
]


def _week_key(day: date) -> str:
    monday = day - timedelta(days=day.weekday())
    return monday.isoformat()


def _activity_week_key(day: date) -> str:
    # The milestone worker closes a week on Saturday; Sunday is the boundary day.
    if day.weekday() == 6:
        day -= timedelta(days=1)
    return _week_key(day)


def _activity_week_start(day: date) -> date:
    if day.weekday() == 6:
        return day - timedelta(days=6)
    return day - timedelta(days=day.weekday())


def _period(day: date) -> tuple[date, date]:
    start = day - timedelta(days=day.weekday())
    return start, start + timedelta(days=5)


def _render_message(template: str, member: discord.Member, name: str,
                    target: int, progress: int, week: str) -> str:
    values = {
        "{member}": member.mention, "{member_name}": discord.utils.escape_markdown(member.display_name),
        "{milestone}": name, "{target}": f"{target:,}", "{progress}": f"{progress:,}",
        "{week}": week,
    }
    for key, value in values.items():
        template = template.replace(key, value)
    return template[:2000]


def _safe_custom_emojis(guild: discord.Guild, template: str) -> str:
    def replace(match: re.Match) -> str:
        emoji_id = int(match.group(3))
        return match.group(0) if guild.get_emoji(emoji_id) else "🏆"
    return re.sub(r"<(a?):([A-Za-z0-9_]+):(\d+)>", replace, template)


class MilestoneGroup(commands.GroupCog, name="milestone"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._pending = defaultdict(lambda: {"channels": Counter(), "hours": Counter()})
        self._lock = asyncio.Lock()
        self._last_evaluated: dict[tuple[str, str, str], int] = {}
        self._voice_reconcile_lock = asyncio.Lock()
        self._last_voice_eval: dict[int, datetime] = {}
        self._role_sync_done: set[int] = set()
        super().__init__()
        self._worker.start()

    def cog_unload(self):
        self._worker.cancel()

    async def _select(self, table: str, query: str):
        rows = await asyncio.to_thread(sheets.supabase_select, table, query)
        return rows if isinstance(rows, list) else []

    async def _upsert(self, table: str, rows: list[dict], conflict: str):
        return await asyncio.to_thread(sheets.supabase_upsert, table, rows, conflict)

    async def _delete(self, table: str, query: str):
        return await asyncio.to_thread(sheets.supabase_delete, table, query)

    @staticmethod
    def _add_months(value: date, months: int) -> date:
        idx = value.month - 1 + months
        year, month = value.year + idx // 12, idx % 12 + 1
        return date(year, month, min(value.day, calendar.monthrange(year, month)[1]))

    async def _ensure_milestone_roles(self, guild: discord.Guild):
        me = guild.me
        if not me or not me.guild_permissions.manage_roles:
            print(f"Milestone role bootstrap skipped guild={guild.id}: Manage Roles unavailable")
            return
        cfg = await self._settings(str(guild.id))
        lifetime = dict(cfg.get("lifetime_role_ids") or {})
        general = dict(cfg.get("milestone_role_ids") or {})
        # Move legacy bonus rewards out of Lifetime tiers into independent combined rewards.
        for lifetime_key, reward_key, reward_name in (
            ("lifetime_10000", "staff_role", "staff"),
            ("lifetime_500000", "moderator_role", "moderator"),
        ):
            configured = lifetime.get(lifetime_key) or []
            if isinstance(configured, (str, int)):
                configured = [configured]
            retained = []
            migrated = general.get(reward_key) or []
            if isinstance(migrated, (str, int)):
                migrated = [migrated]
            for role_id in configured:
                role = guild.get_role(int(role_id))
                canonical_name = "lifetime champion" if lifetime_key == "lifetime_10000" else "lifetime mythic"
                if role and role.name.casefold() not in {canonical_name}:
                    # The only legacy extras on these two tiers were Staff and Moderator.
                    migrated.append(str(role.id))
                else:
                    retained.append(str(role_id))
            if len(retained) != len(configured):
                lifetime[lifetime_key] = list(dict.fromkeys(retained))
                general[reward_key] = list(dict.fromkeys(migrated))
        definitions = [(f"lifetime_{n}", name, lifetime) for n, name in LIFETIME_STAR]
        definitions += [(f"activity_days_{n}", name, general) for n, name in ((7,"Activity: First Week"),(30,"Activity: One Month"),(90,"Activity: Three Months"),(180,"Activity: Half Year"),(365,"Activity: One Year"))]
        definitions += [(f"voice_hours_{n}", name, general) for n, name in ((5,"Voice Presence I"),(25,"Voice Presence II"),(100,"Voice Presence III"),(250,"Voice Presence IV"),(500,"Voice Presence V"))]
        definitions += [(f"og_months_{n}", name, general) for n, name in OG_TENURE_TIERS]
        definitions.append(("founding_member", "Founding Member", general))
        existing = {r.name.casefold(): r for r in guild.roles}
        changed_lifetime = changed_general = False
        for key, name, target in definitions:
            ids = target.get(key) or []
            if isinstance(ids, (str, int)): ids = [ids]
            valid_ids = [str(rid) for rid in ids if guild.get_role(int(rid))]
            canonical = next((guild.get_role(int(rid)) for rid in valid_ids
                              if guild.get_role(int(rid)).name.casefold() == name.casefold()), None)
            if canonical:
                if valid_ids != [str(rid) for rid in ids]:
                    target[key] = valid_ids
                    if target is lifetime: changed_lifetime = True
                    else: changed_general = True
                continue
            role = existing.get(name.casefold())
            if role is None:
                try:
                    role = await guild.create_role(name=name, mentionable=False, hoist=False, reason="Bootstrap milestone reward roles")
                    existing[name.casefold()] = role
                except discord.HTTPException as exc:
                    print(f"Milestone role creation failed guild={guild.id} role={name}: {type(exc).__name__}: {exc}")
                    continue
            target[key] = list(dict.fromkeys(valid_ids + [str(role.id)]))
            if target is lifetime: changed_lifetime = True
            else: changed_general = True
        if lifetime != (cfg.get("lifetime_role_ids") or {}):
            changed_lifetime = True
        if general != (cfg.get("milestone_role_ids") or {}):
            changed_general = True
        if changed_lifetime: cfg["lifetime_role_ids"] = lifetime
        if changed_general: cfg["milestone_role_ids"] = general
        if changed_lifetime or changed_general:
            await self._upsert("community_milestone_settings", [cfg], "guild_id")

    async def _settings(self, guild_id: str) -> dict:
        rows = await self._select("community_milestone_settings",
                                  f"?guild_id=eq.{guild_id}&limit=1")
        if rows:
            return rows[0]
        cfg = {"guild_id": guild_id, "reward_minimum": 500,
               "thresholds": DEFAULT_THRESHOLDS, "milestone_messages": {}}
        await self._upsert("community_milestone_settings", [cfg], "guild_id")
        return cfg

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if not message.guild or message.author.bot or message.webhook_id:
            return
        if not isinstance(message.author, discord.Member):
            return
        now = datetime.now(WIB)
        key = (str(message.guild.id), now.date().isoformat(), str(message.author.id))
        self._pending[key]["channels"][str(message.channel.id)] += 1
        self._pending[key]["hours"][str(now.hour)] += 1
        if sum(sum(counter.values()) for bucket in self._pending.values() for counter in bucket.values()) >= 30:
            asyncio.create_task(self._flush())

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member,
                                    before: discord.VoiceState, after: discord.VoiceState):
        if member.bot:
            return
        afk_id = member.guild.afk_channel.id if member.guild.afk_channel else None
        before_active = bool(before.channel and before.channel.id != afk_id)
        after_active = bool(after.channel and after.channel.id != afk_id)
        if before_active == after_active:
            return
        event_type = "voice_start" if after_active else "voice_end"
        await self._upsert("community_member_events", [{
            "guild_id": str(member.guild.id), "user_id": str(member.id),
            "event_type": event_type, "occurred_at": datetime.now(WIB).isoformat(),
        }], "guild_id,user_id,event_type,occurred_at")
        if event_type == "voice_end":
            await self._delete("community_member_events",
                f"?guild_id=eq.{member.guild.id}&user_id=eq.{member.id}&event_type=eq.voice_heartbeat")

    @commands.Cog.listener()
    async def on_ready(self):
        await self._reconcile_voice_sessions()

    async def _voice_events(self, guild_id: int):
        collected, offset = [], 0
        while True:
            page = await self._select(
                "community_member_events",
                f"?guild_id=eq.{guild_id}&event_type=in.(voice_start,voice_heartbeat,voice_end)&order=occurred_at.asc,id.asc&limit=1000&offset={offset}"
            )
            collected.extend(page)
            if len(page) < 1000:
                break
            offset += 1000
        return collected

    @staticmethod
    def _parse_voice_time(value: str | None) -> datetime | None:
        if not value:
            return None
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            return parsed.astimezone(WIB) if parsed.tzinfo else parsed.replace(tzinfo=WIB)
        except (TypeError, ValueError):
            return None

    async def _reconcile_voice_sessions(self):
        async with self._voice_reconcile_lock:
            now = datetime.now(WIB)
            for guild in self.bot.guilds:
                events = await self._voice_events(guild.id)
                active = {}
                for event in events:
                    uid = str(event.get("user_id") or "")
                    stamp = self._parse_voice_time(event.get("occurred_at"))
                    if not uid or not stamp:
                        continue
                    kind = event.get("event_type")
                    if kind == "voice_start":
                        active[uid] = {"started": stamp, "last_seen": stamp}
                    elif kind == "voice_heartbeat" and uid in active:
                        active[uid]["last_seen"] = stamp
                    elif kind == "voice_end":
                        active.pop(uid, None)
                for uid, session in list(active.items()):
                    member = guild.get_member(int(uid))
                    afk_id = guild.afk_channel.id if guild.afk_channel else None
                    connected = bool(member and not member.bot and member.voice
                                     and member.voice.channel
                                     and member.voice.channel.id != afk_id)
                    if connected:
                        continue
                    end_at = max(session["last_seen"],
                                  session["started"] + timedelta(microseconds=1))
                    await self._upsert("community_member_events", [{
                        "guild_id": str(guild.id), "user_id": uid,
                        "event_type": "voice_end", "occurred_at": end_at.isoformat(),
                    }], "guild_id,user_id,event_type,occurred_at")
                    await self._delete("community_member_events",
                        f"?guild_id=eq.{guild.id}&user_id=eq.{uid}&event_type=eq.voice_heartbeat")
                for member in guild.members:
                    afk_id = guild.afk_channel.id if guild.afk_channel else None
                    if member.bot or not member.voice or not member.voice.channel:
                        continue
                    if member.voice.channel.id == afk_id:
                        continue
                    if str(member.id) not in active:
                        await self._upsert("community_member_events", [{
                            "guild_id": str(guild.id), "user_id": str(member.id),
                            "event_type": "voice_start", "occurred_at": now.isoformat(),
                        }], "guild_id,user_id,event_type,occurred_at")

    async def _heartbeat_voice_sessions(self, guild: discord.Guild):
        now = datetime.now(WIB).isoformat()
        afk_id = guild.afk_channel.id if guild.afk_channel else None
        rows = []
        for member in guild.members:
            if member.bot or not member.voice or not member.voice.channel:
                continue
            if member.voice.channel.id == afk_id:
                continue
            rows.append({
                "guild_id": str(guild.id), "user_id": str(member.id),
                "event_type": "voice_heartbeat", "occurred_at": now,
            })
        # Replace heartbeat snapshots only for members still connected. A missed
        # disconnect event therefore retains its last_seen marker for safe recovery.
        for start in range(0, len(rows), 100):
            batch = rows[start:start + 100]
            active_ids = ",".join(row["user_id"] for row in batch)
            deleted = await self._delete("community_member_events",
                f"?guild_id=eq.{guild.id}&user_id=in.({active_ids})&event_type=eq.voice_heartbeat")
            if deleted:
                await self._upsert("community_member_events", batch,
                                   "guild_id,user_id,event_type,occurred_at")

    async def _voice_totals(self, guild: discord.Guild):
        events = await self._voice_events(guild.id)
        now = datetime.now(WIB)
        sessions = {}
        totals = Counter()
        for event in events:
            uid = str(event.get("user_id") or "")
            stamp = self._parse_voice_time(event.get("occurred_at"))
            if not uid or not stamp:
                continue
            kind = event.get("event_type")
            if kind == "voice_start":
                sessions[uid] = [stamp, stamp]
            elif kind == "voice_heartbeat" and uid in sessions:
                sessions[uid][1] = stamp
            elif kind == "voice_end" and uid in sessions:
                started, _last_seen = sessions.pop(uid)
                totals[uid] += max(0, int((stamp - started).total_seconds()))
        afk_id = guild.afk_channel.id if guild.afk_channel else None
        for uid, (started, last_seen) in sessions.items():
            member = guild.get_member(int(uid))
            connected = bool(member and not member.bot and member.voice
                             and member.voice.channel
                             and member.voice.channel.id != afk_id)
            end_at = now if connected else last_seen
            totals[uid] += max(0, int((end_at - started).total_seconds()))
        return totals

    async def _sync_existing_member_rewards(self, guild: discord.Guild):
        if guild.id in self._role_sync_done:
            return
        offset = 0
        while True:
            rows = await self._select("community_milestone_history",
                f"?guild_id=eq.{guild.id}&order=achieved_at.asc&limit=1000&offset={offset}")
            for row in rows:
                key = str(row.get("milestone_key") or "")
                if not (key.startswith("lifetime_") or key.startswith("activity_days_")
                        or key.startswith("voice_hours_") or key.startswith("og_months_")
                        or key == "founding_member"):
                    continue
                uid = str(row.get("user_id") or "0")
                member = guild.get_member(int(uid)) if uid.isdigit() and uid != "0" else None
                if member and not member.bot:
                    await self._award(guild, member, key, str(row.get("milestone_name") or key),
                        str(row.get("period_key") or "lifetime"), int(row.get("progress") or 0),
                        int(row.get("target") or 0), row.get("metadata") or {})
            if len(rows) < 1000:
                break
            offset += 1000
        # Clean up legacy duplicate tier roles so each progression family keeps its highest tier only.
        tier_families = (
            [f"Lifetime {label}" for label in ("Initiate","Contributor","Achiever","Veteran","Champion","Icon","Legend","Mythic","Eternal")],
            ["Activity: First Week","Activity: One Month","Activity: Three Months","Activity: Half Year","Activity: One Year"],
            ["Voice Presence I","Voice Presence II","Voice Presence III","Voice Presence IV","Voice Presence V"],
            [name for _, name in OG_TENURE_TIERS],
        )
        for member in guild.members:
            if member.bot:
                continue
            for names in tier_families:
                held = [role for role in member.roles if role.name in names]
                if len(held) < 2:
                    continue
                try:
                    member = await guild.fetch_member(member.id)
                except discord.HTTPException:
                    pass
                held = [role for role in member.roles if role.name in names]
                if len(held) < 2:
                    continue
                highest = max(names.index(role.name) for role in held)
                outdated = [role for role in held if names.index(role.name) < highest]
                if outdated:
                    try:
                        await member.remove_roles(*outdated, reason="Milestone tier role cleanup")
                    except discord.HTTPException as exc:
                        print(f"Milestone tier cleanup failed guild={guild.id} member={member.id}: {exc}")
        self._role_sync_done.add(guild.id)

    async def _grant_permanent_combined_role(self, guild: discord.Guild,
                                              member: discord.Member, key: str, label: str):
        cfg = await self._settings(str(guild.id))
        configured = (cfg.get("milestone_role_ids") or {}).get(key) or []
        if isinstance(configured, (str, int)):
            configured = [configured]
        roles = [guild.get_role(int(role_id)) for role_id in configured]
        missing = [role_id for role_id, role in zip(configured, roles) if role is None]
        pending = [role for role in roles if role and role not in member.roles]
        if not pending:
            return
        me = guild.me
        reason = None
        if missing:
            reason = "Role ID tidak ditemukan: " + ", ".join(map(str, missing))
        elif not me or not me.guild_permissions.manage_roles:
            reason = "Bot tidak memiliki permission Manage Roles."
        elif any(role >= me.top_role for role in pending):
            reason = "Role reward sama/lebih tinggi dari role tertinggi bot."
        else:
            try:
                await member.add_roles(*pending, reason=f"Combined milestone reward: {label}")
                return
            except discord.HTTPException as exc:
                reason = f"Discord API {type(exc).__name__}: {str(exc)[:400]}"
        await self._notify_admin_role_failure(guild, member, label,
            ", ".join(map(str, configured)), reason or "Unknown role assignment error")

    async def _evaluate_combined_role_rewards(self, guild: discord.Guild):
        rows, offset = [], 0
        while True:
            page = await self._select("community_milestone_activity_daily",
                f"?guild_id=eq.{guild.id}&order=day.asc&limit=1000&offset={offset}")
            rows.extend(page)
            if len(page) < 1000:
                break
            offset += 1000
        totals, active_days = Counter(), defaultdict(set)
        for row in rows:
            uid = str(row.get("user_id") or "")
            count = int(row.get("message_count") or 0)
            if uid and count > 0:
                totals[uid] += count
                active_days[uid].add(str(row.get("day")))
        today = datetime.now(WIB).date()
        for member in guild.members:
            if member.bot or not member.joined_at:
                continue
            uid = str(member.id)
            joined = member.joined_at.astimezone(WIB).date() if member.joined_at.tzinfo else member.joined_at.date()
            lifetime, days = totals.get(uid, 0), len(active_days.get(uid, set()))
            if lifetime >= 10000 and days >= 180 and today >= self._add_months(joined, 9):
                await self._grant_permanent_combined_role(guild, member, "staff_role", "Staff")
            if lifetime >= 50000 and days >= 365 and today >= self._add_months(joined, 12):
                await self._grant_permanent_combined_role(guild, member, "moderator_role", "Moderator")

    async def _evaluate_tenure_milestones(self, guild: discord.Guild):
        today = datetime.now(WIB).date()
        for member in guild.members:
            if member.bot or not member.joined_at: continue
            joined = member.joined_at.astimezone(WIB).date() if member.joined_at.tzinfo else member.joined_at.date()
            if joined < FOUNDING_CUTOFF:
                await self._award(guild, member, "founding_member", "Founding Member", "founding", 1, 1,
                                  {"joined_at": joined.isoformat()})
            achieved = None
            for months, name in OG_TENURE_TIERS:
                eligible = today > self._add_months(joined, 36) if months == 37 else today >= self._add_months(joined, months)
                if eligible: achieved = (months, name)
            if achieved:
                months, name = achieved
                await self._award(guild, member, f"og_months_{months}", name, "tenure", months, months,
                                  {"joined_at": joined.isoformat()})

    async def _evaluate_voice_milestones(self, guild: discord.Guild):
        totals = await self._voice_totals(guild)
        for uid, seconds in totals.items():
            member = guild.get_member(int(uid))
            if not member or member.bot:
                continue
            hours = seconds // 3600
            for target, name in ((5, "Voice Presence I"), (25, "Voice Presence II"),
                                 (100, "Voice Presence III"), (250, "Voice Presence IV"),
                                 (500, "Voice Presence V")):
                if hours >= target:
                    await self._award(guild, member, f"voice_hours_{target}", name,
                                      "lifetime", hours, target)

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if not member.bot:
            await self._member_event(member.guild.id, member.id, "join")

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        if member.bot:
            return
        guild_id, user_id = str(member.guild.id), str(member.id)
        # Prevent queued message batches from recreating progress after deletion.
        async with self._lock:
            for pending_key in list(self._pending):
                if pending_key[0] == guild_id and pending_key[2] == user_id:
                    self._pending.pop(pending_key, None)
        await self._delete("community_milestone_activity_daily",
            f"?guild_id=eq.{guild_id}&user_id=eq.{user_id}")
        await self._delete("community_milestone_history",
            f"?guild_id=eq.{guild_id}&user_id=eq.{user_id}")
        await self._delete("community_records",
            f"?guild_id=eq.{guild_id}&holder_id=eq.{user_id}&record_key=in.(most_active_member_weekly,longest_active_streak)")
        await self._delete("community_member_events",
            f"?guild_id=eq.{guild_id}&user_id=eq.{user_id}&event_type=in.(voice_start,voice_heartbeat,voice_end)")
        self._last_evaluated = {
            marker: value for marker, value in self._last_evaluated.items()
            if marker[0] != guild_id or marker[2] != user_id
        }
        await self._member_event(member.guild.id, member.id, "leave")

    async def _member_event(self, guild_id: int, user_id: int, event: str):
        await self._upsert("community_member_events", [{
            "guild_id": str(guild_id), "user_id": str(user_id), "event_type": event,
            "occurred_at": datetime.now(WIB).isoformat(),
        }], "guild_id,user_id,event_type,occurred_at")

    async def _flush(self):
        async with self._lock:
            if not self._pending:
                return
            pending, self._pending = self._pending, defaultdict(lambda: {"channels": Counter(), "hours": Counter()})
            for (guild_id, day, user_id), channel_counts in pending.items():
                rows = await self._select(
                    "community_milestone_activity_daily",
                    f"?guild_id=eq.{guild_id}&day=eq.{day}&user_id=eq.{user_id}&limit=1")
                row = rows[0] if rows else {}
                channels = Counter({str(k): int(v) for k, v in (row.get("channel_counts") or {}).items()})
                channels.update(channel_counts["channels"])
                hours = Counter({str(k): int(v) for k, v in (row.get("hour_counts") or {}).items()})
                hours.update(channel_counts["hours"])
                increment = sum(channel_counts["channels"].values())
                updated_row = {
                    "guild_id": guild_id, "day": day, "user_id": user_id,
                    "message_count": int(row.get("message_count") or 0) + increment,
                    "hour_counts": dict(hours), "channel_counts": dict(channels),
                }
                # Preserve the long-lived /activity dataset independently from resettable milestone progress.
                legacy_rows = await self._select(
                    "community_member_activity_daily",
                    f"?guild_id=eq.{guild_id}&day=eq.{day}&user_id=eq.{user_id}&limit=1")
                legacy = legacy_rows[0] if legacy_rows else {}
                legacy_channels = Counter({str(k): int(v) for k, v in (legacy.get("channel_counts") or {}).items()})
                legacy_channels.update(channel_counts["channels"])
                legacy_hours = Counter({str(k): int(v) for k, v in (legacy.get("hour_counts") or {}).items()})
                legacy_hours.update(channel_counts["hours"])
                legacy_row = {
                    "guild_id": guild_id, "day": day, "user_id": user_id,
                    "message_count": int(legacy.get("message_count") or 0) + increment,
                    "hour_counts": dict(legacy_hours), "channel_counts": dict(legacy_channels),
                }
                await self._upsert("community_member_activity_daily", [legacy_row], "guild_id,day,user_id")
                await self._upsert("community_milestone_activity_daily", [updated_row], "guild_id,day,user_id")

    async def _history_exists(self, guild_id: str, user_id: str | None,
                              key: str, period_key: str) -> bool:
        uid = "null" if user_id is None else f"eq.{user_id}"
        rows = await self._select(
            "community_milestone_history",
            f"?guild_id=eq.{guild_id}&user_id=eq.{user_id}&milestone_key=eq.{key}&period_key=eq.{period_key}&limit=1")
        return bool(rows)

    async def _award(self, guild: discord.Guild, member: discord.Member | None,
                     key: str, name: str, period_key: str, progress: int,
                     target: int, metadata: dict | None = None):
        guild_id = str(guild.id)
        user_id = str(member.id) if member else "0"
        cfg = None
        reward = False
        role_failure = None
        reward_keys = (key.startswith("lifetime_") or key in
            {*(f"activity_days_{n}" for n in (7,30,90,180,365)),
             *(f"voice_hours_{n}" for n in (5,25,100,250,500)),
             *(f"og_months_{n}" for n,_ in OG_TENURE_TIERS), "founding_member"})
        roles = []
        if member and reward_keys:
            cfg = await self._settings(guild_id)
            role_map = (cfg.get("lifetime_role_ids") or {}) if key.startswith("lifetime_") else (cfg.get("milestone_role_ids") or {})
            configured_ids = role_map.get(key) or []
            if isinstance(configured_ids, (str, int)): configured_ids = [configured_ids]
            configured_roles = [guild.get_role(int(rid)) for rid in configured_ids]
            missing = [rid for rid, role in zip(configured_ids, configured_roles) if role is None]
            roles = [role for role in configured_roles if role and role not in member.roles]
            me = guild.me
            if missing: role_failure = "Role ID tidak ditemukan: " + ", ".join(map(str, missing))
            assignment_ok = not roles
            if roles and (not me or not me.guild_permissions.manage_roles):
                role_failure = "Bot tidak memiliki permission Manage Roles."
            elif roles and any(role >= me.top_role for role in roles):
                role_failure = "Salah satu role reward sama/lebih tinggi dari role tertinggi bot."
            elif roles:
                try:
                    await member.add_roles(*roles, reason=f"Milestone reward: {name}")
                    assignment_ok = True
                except discord.HTTPException as exc:
                    role_failure = f"Discord API {type(exc).__name__}: {str(exc)[:400]}"
            reward = bool(configured_ids) and not missing and assignment_ok
            family = None
            tiers = None
            if key.startswith("lifetime_"):
                family, tiers = "lifetime", [(f"lifetime_{n}", f"Lifetime {label}") for n, label in
                    ((500,"Initiate"),(1000,"Contributor"),(2500,"Achiever"),(5000,"Veteran"),
                     (10000,"Champion"),(25000,"Icon"),(50000,"Legend"),(500000,"Mythic"),(1000000,"Eternal"))]
            elif key.startswith("activity_days_"):
                family, tiers = "activity", [(f"activity_days_{n}", label) for n, label in
                    ((7,"Activity: First Week"),(30,"Activity: One Month"),(90,"Activity: Three Months"),
                     (180,"Activity: Half Year"),(365,"Activity: One Year"))]
            elif key.startswith("voice_hours_"):
                family, tiers = "voice", [(f"voice_hours_{n}", label) for n, label in
                    ((5,"Voice Presence I"),(25,"Voice Presence II"),(100,"Voice Presence III"),
                     (250,"Voice Presence IV"),(500,"Voice Presence V"))]
            elif key.startswith("og_months_"):
                family, tiers = "og", [(f"og_months_{n}", label) for n, label in OG_TENURE_TIERS]
            if family and reward:
                current_index = next((i for i, (tier_key, _) in enumerate(tiers) if tier_key == key), None)
                if current_index is not None:
                    current_name = tiers[current_index][1].casefold()
                    higher_names = {label.casefold() for _, label in tiers[current_index + 1:]}
                    higher_present = any(role.name.casefold() in higher_names for role in member.roles)
                    current_present = any(role and role.name.casefold() == current_name for role in configured_roles)
                    if not higher_present and current_present:
                        previous_names = {label.casefold() for _, label in tiers[:current_index]}
                        previous_roles = [role for role in member.roles if role.name.casefold() in previous_names]
                        if previous_roles and me and me.guild_permissions.manage_roles:
                            try:
                                await member.remove_roles(*previous_roles, reason=f"Milestone progression: {name}")
                            except discord.HTTPException as exc:
                                print(f"Milestone previous role removal failed guild={guild.id} member={member.id}: {exc}")
            if role_failure:
                await self._notify_admin_role_failure(guild, member, name, ", ".join(map(str, configured_ids)), role_failure)
        existing_history = await self._select(
            "community_milestone_history",
            f"?guild_id=eq.{guild_id}&user_id=eq.{user_id}&milestone_key=eq.{key}&period_key=eq.{period_key}&limit=1")
        if existing_history:
            existing = existing_history[0]
            if reward and not existing.get("reward_role_granted"):
                existing["reward_role_granted"] = True
                await self._upsert("community_milestone_history", [existing],
                                   "guild_id,user_id,milestone_key,period_key")
            return
        if cfg is None:
            cfg = await self._settings(guild_id)
        row = {
            "guild_id": guild_id, "user_id": user_id, "milestone_key": key,
            "milestone_name": name, "period_key": period_key,
            "progress": progress, "target": target,
            "reward_role_granted": reward, "metadata": metadata or {},
        }
        await self._upsert("community_milestone_history", [row],
                           "guild_id,user_id,milestone_key,period_key")
        channel_id = cfg.get("announcement_channel_id")
        channel = guild.get_channel(int(channel_id)) if channel_id else None
        if isinstance(channel, (discord.TextChannel, discord.Thread)):
            template = (cfg.get("milestone_messages") or {}).get(key) or cfg.get("custom_message")
            if not template:
                template = "🏆 **{milestone} tercapai!**\nSelamat {member}! Progress: **{progress}** dari **{target}**.\nPeriode: {week}"
            text = _render_message(template, member, name, target, progress, period_key) if member else template.replace("{member}", "server").replace("{member_name}", "server").replace("{milestone}", name).replace("{progress}", f"{progress:,}").replace("{target}", f"{target:,}").replace("{week}", period_key)
            try:
                if member and key.startswith("lifetime_"):
                    granted_role_names = [role.name for role in roles] if reward else []
                    granted_role_label = ", ".join(granted_role_names)[:34] or None
                    card = await self._build_lifetime_card(
                        member, name, progress, target, granted_role_label
                    )
                    await channel.send(text, file=discord.File(card, filename="lifetime-achievement.png"),
                        allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))
                elif member and (key.startswith("weekly_") or key in {
                    "consistency", "night_owl", "early_bird", "social_butterfly",
                    "comeback", "rising_star"
                }):
                    card = await self._build_weekly_card(member, name, progress, target)
                    await channel.send(text, file=discord.File(card, filename="weekly-milestone.png"),
                        allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))
                elif member and key.startswith("og_months_"):
                    card = await self._build_og_tenure_card(member, name, int(key.rsplit("_",1)[1]))
                    await channel.send(text, file=discord.File(card, filename="og-member-milestone.png"),
                        allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))
                elif member and key == "founding_member":
                    card = await self._build_legacy_special_card(member, "Founding Member")
                    await channel.send(text, file=discord.File(card, filename="founding-member.png"),
                        allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))
                elif member and key.startswith("activity_days_"):
                    card = await self._build_new_milestone_card(member, "activity", name, progress, target)
                    await channel.send(text, file=discord.File(card, filename="activity-milestone.png"),
                        allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))
                elif member and key.startswith("voice_hours_"):
                    card = await self._build_new_milestone_card(member, "voice", name, progress, target)
                    await channel.send(text, file=discord.File(card, filename="voice-milestone.png"),
                        allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))
                elif member and key.startswith("special_"):
                    reason = (metadata or {}).get("reason")
                    card = await self._build_new_milestone_card(member, "special", name, progress, target, reason)
                    await channel.send(text, file=discord.File(card, filename="special-milestone.png"),
                        allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))
                else:
                    await channel.send(text, allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))
                await self._upsert("community_milestone_history", [{
                    **row, "announcement_sent": True
                }], "guild_id,user_id,milestone_key,period_key")
            except discord.HTTPException:
                pass

    async def _notify_admin_role_failure(self, guild: discord.Guild, member: discord.Member,
                                          milestone: str, role_id: str, reason: str):
        admin_ids = {guild.owner_id} if guild.owner_id else set()
        admin_ids.update(m.id for m in guild.members if m.guild_permissions.administrator)
        notice = (f"⚠️ Vreeobot: Milestone reward role gagal diberikan\n"
                  f"Server: {guild.name} ({guild.id})\n"
                  f"Member: {member} ({member.id})\nMilestone: {milestone}\n"
                  f"Reward role: {role_id}\nPenyebab: {reason}\n"
                  f"Waktu: {datetime.now(WIB).strftime('%d-%m-%Y %H:%M:%S WIB')}")
        for admin_id in admin_ids:
            admin = self.bot.get_user(admin_id)
            if admin is None:
                try:
                    admin = await self.bot.fetch_user(admin_id)
                except discord.HTTPException:
                    continue
            try:
                await admin.send(notice)
            except discord.HTTPException as exc:
                print(f"Milestone admin DM failed guild={guild.id} admin={admin_id}: {exc}")

    def _draw_lifetime_emblem(self, draw: ImageDraw.ImageDraw, tier: int,
                              cx: int, cy: int):
        """Draw a restrained, tier-specific vector emblem."""
        import math
        palettes = [
            ((190, 196, 204), (91, 101, 113)),
            ((166, 203, 226), (73, 117, 145)),
            ((135, 190, 174), (63, 112, 96)),
            ((201, 157, 104), (126, 83, 48)),
            ((226, 190, 105), (145, 105, 43)),
            ((190, 174, 226), (105, 87, 151)),
            ((239, 207, 132), (157, 117, 49)),
            ((205, 181, 255), (111, 62, 190)),
            ((248, 229, 185), (181, 145, 78)),
        ]
        accent, shadow = palettes[max(0, min(tier, 8))]
        if tier == 0:
            draw.line((cx - 24, cy, cx + 24, cy), fill=accent, width=4)
            draw.line((cx, cy - 24, cx, cy + 24), fill=accent, width=4)
            draw.line((cx - 16, cy - 16, cx + 16, cy + 16), fill=shadow, width=3)
            draw.line((cx - 16, cy + 16, cx + 16, cy - 16), fill=shadow, width=3)
            draw.ellipse((cx - 6, cy - 6, cx + 6, cy + 6), fill=accent)
        elif tier == 1:
            points = []
            for i in range(10):
                angle = -math.pi / 2 + i * math.pi / 5
                radius = 31 if i % 2 == 0 else 14
                points.append((cx + int(math.cos(angle) * radius),
                               cy + int(math.sin(angle) * radius)))
            draw.line(points + [points[0]], fill=accent, width=4, joint="curve")
            draw.ellipse((cx - 4, cy - 4, cx + 4, cy + 4), fill=accent)
        elif tier == 2:
            points = [(cx - 29, cy - 27), (cx + 29, cy - 27),
                      (cx + 25, cy + 10), (cx, cy + 34),
                      (cx - 25, cy + 10), (cx - 29, cy - 27)]
            draw.line(points, fill=accent, width=5, joint="curve")
            draw.line((cx - 13, cy, cx - 2, cy + 12, cx + 16, cy - 10),
                      fill=accent, width=4, joint="curve")
        elif tier == 3:
            for side in (-1, 1):
                for i in range(5):
                    y = cy - 24 + i * 12
                    x = cx + side * (18 + i * 2)
                    draw.ellipse((x - 8, y - 5, x + 8, y + 5), outline=accent, width=3)
                draw.arc((cx - 38, cy - 34, cx + 38, cy + 42),
                         205 if side == -1 else 335,
                         315 if side == -1 else 65, fill=shadow, width=3)
            draw.line((cx, cy - 12, cx, cy + 25), fill=accent, width=3)
        elif tier == 4:  # Preserve the approved Champion trophy.
            draw.arc((cx - 23, cy - 25, cx + 23, cy + 17), 0, 180, fill=accent, width=5)
            draw.line((cx - 23, cy - 4, cx - 23, cy + 9,
                       cx + 23, cy + 9, cx + 23, cy - 4),
                      fill=accent, width=5, joint="curve")
            draw.arc((cx - 39, cy - 20, cx - 12, cy + 10), 270, 90, fill=accent, width=4)
            draw.arc((cx + 12, cy - 20, cx + 39, cy + 10), 90, 270, fill=accent, width=4)
            draw.line((cx, cy + 10, cx, cy + 28), fill=accent, width=5)
            draw.line((cx - 18, cy + 30, cx + 18, cy + 30), fill=accent, width=5)
            draw.line((cx - 12, cy + 22, cx + 12, cy + 22), fill=shadow, width=3)
        elif tier == 5:  # Icon: faceted compass rose with a central star.
            for radius in (39, 31):
                draw.regular_polygon((cx, cy, radius), 8, rotation=22.5,
                                     outline=shadow if radius == 39 else accent, width=2)
            for i in range(8):
                angle = -math.pi / 2 + i * math.pi / 4
                outer = 35 if i % 2 == 0 else 25
                inner = 7
                draw.polygon([
                    (cx + int(math.cos(angle) * outer), cy + int(math.sin(angle) * outer)),
                    (cx + int(math.cos(angle + 0.22) * inner), cy + int(math.sin(angle + 0.22) * inner)),
                    (cx + int(math.cos(angle - 0.22) * inner), cy + int(math.sin(angle - 0.22) * inner)),
                ], fill=accent if i % 2 == 0 else shadow)
            draw.ellipse((cx - 7, cy - 7, cx + 7, cy + 7), fill=accent)
            for angle in (0, math.pi / 2, math.pi, 3 * math.pi / 2):
                x, y = cx + int(math.cos(angle) * 46), cy + int(math.sin(angle) * 46)
                draw.ellipse((x - 3, y - 3, x + 3, y + 3), fill=accent)
        elif tier == 6:  # Preserve the approved Legend emblem.
            shield = [(cx - 34, cy - 28), (cx + 34, cy - 28),
                      (cx + 29, cy + 12), (cx, cy + 38),
                      (cx - 29, cy + 12), (cx - 34, cy - 28)]
            draw.line(shield, fill=accent, width=4, joint="curve")
            crown = [(cx - 20, cy - 9), (cx - 17, cy - 25), (cx - 6, cy - 15),
                     (cx, cy - 31), (cx + 6, cy - 15), (cx + 17, cy - 25),
                     (cx + 20, cy - 9), (cx - 20, cy - 9)]
            draw.line(crown, fill=accent, width=3, joint="curve")
            draw.line((cx - 17, cy - 5, cx + 17, cy - 5), fill=shadow, width=3)
            draw.polygon([(cx, cy + 2), (cx + 10, cy + 12),
                          (cx, cy + 25), (cx - 10, cy + 12)], outline=accent)
            for side in (-1, 1):
                for i in range(4):
                    x = cx + side * (37 + i * 5)
                    y = cy + 19 - i * 13
                    draw.ellipse((x - 4, y - 7, x + 4, y + 7), outline=shadow, width=2)
        elif tier == 7:
            draw.regular_polygon((cx,cy,42),8,rotation=22.5,outline=accent,width=4)
            draw.regular_polygon((cx,cy,28),8,rotation=0,outline=shadow,width=3)
            for angle in range(0,360,45):
                rad=math.radians(angle)
                draw.line((cx+int(math.cos(rad)*12),cy+int(math.sin(rad)*12),cx+int(math.cos(rad)*37),cy+int(math.sin(rad)*37)),fill=accent,width=3)
        else:
            draw.arc((cx-42,cy-25,cx+5,cy+25),300,60,fill=accent,width=5)
            draw.arc((cx-5,cy-25,cx+42,cy+25),120,240,fill=accent,width=5)
            draw.line((cx-25,cy-16,cx+25,cy+16),fill=shadow,width=3)

    def _draw_lifetime_texture(self, draw: ImageDraw.ImageDraw, tier: int,
                                width: int, height: int, accent: tuple[int, int, int],
                                shadow: tuple[int, int, int]):
        """Give every lifetime tier a distinct engraved background language."""
        muted = tuple(max(0, int(channel * 0.22)) for channel in accent)
        if tier == 0:
            for y in range(8, height, 9):
                draw.line((0, y, width, y), fill=muted, width=1)
            for x in range(0, width, 83):
                draw.line((x, 0, x + 110, height), fill=tuple(int(c * 0.55) for c in muted), width=1)
            for y in range(110, 570, 90):
                draw.line((70, y, 250, y), fill=shadow, width=2)
                draw.line((950, y, 1130, y), fill=shadow, width=2)
        elif tier == 1:
            for side in (0, 1):
                ox = 65 if side == 0 else width - 65
                direction = 1 if side == 0 else -1
                for index in range(7):
                    y = 125 + index * 65
                    x2 = ox + direction * (95 + (index % 3) * 35)
                    draw.line((ox, y, x2, y, x2, y + 24), fill=muted, width=2)
                    draw.ellipse((x2 - 4, y + 20, x2 + 4, y + 28), outline=accent, width=2)
            for x in range(100, width - 80, 180):
                draw.line((x, 95, x + 34, 112, x + 68, 95), fill=shadow, width=2)
        elif tier == 2:
            for inset in (0, 18, 36, 54):
                points = [(width // 2 - 410 + inset, 115 + inset),
                          (width // 2 + 410 - inset, 115 + inset),
                          (width // 2 + 350 - inset, 480 - inset),
                          (width // 2, 590 - inset),
                          (width // 2 - 350 + inset, 480 - inset),
                          (width // 2 - 410 + inset, 115 + inset)]
                draw.line(points, fill=muted if inset else shadow, width=2, joint="curve")
            for side in (-1, 1):
                for step in range(5):
                    x = width // 2 + side * (390 - step * 48)
                    draw.line((x, 150 + step * 35, x - side * 28, 190 + step * 35),
                              fill=muted, width=2)
        elif tier == 3:
            for side in (-1, 1):
                points = []
                for index in range(8):
                    x = width // 2 + side * (390 - index * 20)
                    y = 510 - index * 48
                    points.append((x, y))
                    draw.ellipse((x - 23, y - 10, x + 23, y + 10), outline=muted, width=2)
                draw.line(points, fill=shadow, width=3)
            for y in (130, 170, 210):
                draw.arc((65, y, 230, y + 150), 205, 330, fill=muted, width=2)
                draw.arc((width - 230, y, width - 65, y + 150), 210, 335, fill=muted, width=2)
        elif tier == 4:  # Preserve approved Champion background.
            for radius in (190, 235, 280, 325, 370):
                draw.ellipse((width // 2 - radius, height // 2 - radius,
                              width // 2 + radius, height // 2 + radius),
                             outline=muted if radius % 2 else shadow, width=2)
            for side in (-1, 1):
                x = width // 2 + side * 430
                draw.polygon([(x, 95), (x + side * 70, 155),
                              (x + side * 40, 310), (x, 270)],
                             outline=shadow, fill=None)
                draw.line((x, 95, x + side * 70, 155, x + side * 40, 310),
                          fill=muted, width=3)
        elif tier == 5:  # Icon: precision cartography and constellation nodes.
            for inset in (0, 28, 56):
                draw.rounded_rectangle((95 + inset, 86 + inset,
                                        width - 95 - inset, height - 86 - inset),
                                       radius=90 - inset, outline=muted, width=2)
            center = (width // 2, height // 2)
            for angle in range(0, 360, 30):
                import math
                rad = math.radians(angle)
                x1 = center[0] + int(math.cos(rad) * 250)
                y1 = center[1] + int(math.sin(rad) * 190)
                x2 = center[0] + int(math.cos(rad) * 470)
                y2 = center[1] + int(math.sin(rad) * 290)
                draw.line((x1, y1, x2, y2), fill=muted, width=2)
                draw.ellipse((x2 - 5, y2 - 5, x2 + 5, y2 + 5), fill=accent)
            draw.ellipse((width // 2 - 270, height // 2 - 210,
                          width // 2 + 270, height // 2 + 210),
                         outline=shadow, width=2)
        elif tier == 6:  # Preserve the approved Legend texture.
            draw.polygon([(width // 2, 55), (width // 2 + 455, 180),
                          (width // 2 + 390, 535), (width // 2, 620),
                          (width // 2 - 390, 535), (width // 2 - 455, 180)],
                         outline=shadow)
            for inset in (24, 48, 72):
                draw.line((width // 2 - 455 + inset, 180 + inset,
                           width // 2 + 455 - inset, 180 + inset,
                           width // 2 + 390 - inset, 535 - inset,
                           width // 2, 620 - inset,
                           width // 2 - 390 + inset, 535 - inset,
                           width // 2 - 455 + inset, 180 + inset),
                          fill=muted, width=2, joint="curve")
            for side in (-1, 1):
                for index in range(7):
                    x = width // 2 + side * (350 + index * 17)
                    y = 500 - index * 48
                    draw.ellipse((x - 20, y - 9, x + 20, y + 9),
                                 outline=muted, width=2)
            for x in range(180, width - 160, 70):
                draw.line((x, 95, x, 125), fill=shadow, width=2)
        elif tier == 7:
            for inset in (0,34,68,102):
                draw.polygon([(width//2,72+inset),(width-72-inset,height//2),(width//2,height-72-inset),(72+inset,height//2)],outline=muted)
            for x in range(170,width-150,95): draw.line((x,110,width-x,565),fill=shadow,width=2)
        else:
            for radius in (190,245,300,355,410):
                draw.ellipse((width//2-radius,height//2-int(radius*.58),width//2+radius,height//2+int(radius*.58)),outline=muted,width=2)
            for y in (112,145,530,563): draw.line((95,y,1105,y),fill=shadow,width=2)

    async def _build_weekly_card(self, member: discord.Member, milestone: str,
                                 progress: int, target: int):
        """Render a game-themed Weekly Milestone card, visually separate from Lifetime."""
        width, height = 1200, 675
        tiers = {
            "Rising Spark": (0, (8, 18, 39), (69, 190, 255), "ARCADE / LEVEL 01"),
            "Active Star": (1, (10, 28, 43), (72, 245, 204), "NEON CIRCUIT / LEVEL 02"),
            "Shining Star": (2, (22, 17, 54), (174, 124, 255), "CYBER GRID / LEVEL 03"),
            "Elite Star": (3, (43, 17, 22), (255, 112, 74), "INFERNO RUN / LEVEL 04"),
            "Legendary Star": (4, (32, 24, 12), (255, 207, 91), "COSMIC RAID / LEVEL 05"),
            "Supernova": (5, (12, 10, 31), (255, 239, 170), "FINAL BOSS / LEVEL 06"),
            "Consistency Award": (6, (13, 30, 42), (104, 226, 190), "DAILY LOGIN / STREAK QUEST"),
            "Night Owl": (7, (8, 13, 39), (150, 177, 255), "MIDNIGHT WATCH / NOCTURNAL QUEST"),
            "Early Bird": (8, (43, 24, 15), (255, 190, 92), "DAWN PATROL / SUNRISE QUEST"),
            "Social Butterfly": (9, (35, 18, 48), (255, 143, 208), "SOCIAL GARDEN / EXPLORER QUEST"),
            "Comeback Award": (10, (24, 24, 31), (255, 135, 92), "SECOND WIND / COMEBACK QUEST"),
            "Rising Star": (11, (12, 22, 52), (255, 220, 130), "SHOOTING STAR / ELITE QUEST"),
        }
        tier, background, accent, stage = tiers.get(
            milestone, (0, (8, 18, 39), (69, 190, 255), "ARCADE / LEVEL 01"))
        image = Image.new("RGB", (width, height), background)
        draw = ImageDraw.Draw(image)

        # Layered game-style atmosphere with a distinct visual motif per tier.
        for y in range(height):
            factor = y / max(1, height - 1)
            glow = tuple(min(255, int(background[i] * (1-factor) +
                                      (accent[i] * 0.12) * factor)) for i in range(3))
            draw.line((0, y, width, y), fill=glow)
        if tier == 0:  # Pixel arcade
            for x in range(70, width, 48):
                for y in range(100, height, 48):
                    if ((x // 48) + (y // 48)) % 3 == 0:
                        draw.rectangle((x, y, x+7, y+7), fill=accent)
            for x, y in ((150,170),(1030,150),(190,500),(1000,490)):
                draw.rectangle((x,y,x+28,y+28), outline=accent, width=4)
                draw.rectangle((x+9,y+9,x+19,y+19), fill=accent)
        elif tier == 1:  # Neon circuit board
            for x in range(90, width, 180):
                draw.line((x, 110, x, 210), fill=accent, width=3)
                draw.line((x, 210, x+70, 250), fill=accent, width=3)
                draw.ellipse((x-6,104,x+6,116), fill=accent)
            for y in (430, 490, 550):
                draw.line((70,y,250,y), fill=accent, width=2)
                draw.line((950,y,1130,y), fill=accent, width=2)
        elif tier == 2:  # Cyber grid and scan rings
            for x in range(-300, width+300, 70):
                draw.line((x, 90, x+250, 610), fill=accent, width=1)
            for y in range(130, 610, 65):
                draw.line((70,y,1130,y), fill=(72,55,116), width=1)
            for radius in (220, 270, 320):
                draw.arc((600-radius,280-radius,600+radius,280+radius),
                         205, 335, fill=accent, width=3)
        elif tier == 3:  # Inferno speed lanes
            for offset in range(-500, 1500, 95):
                draw.line((offset, 610, offset+390, 65), fill=(112,42,38), width=4)
            for x, y in ((120,180),(1040,160),(160,490),(1040,500)):
                draw.polygon(((x,y-30),(x+18,y),(x,y+30),(x-18,y)),
                             outline=accent, fill=(75,25,25))
        elif tier == 4:  # Cosmic raid orbits
            for radius in (185, 245, 310):
                draw.ellipse((600-radius,280-radius,600+radius,280+radius),
                             outline=(115,83,35), width=3)
            for x,y in ((130,160),(1060,180),(170,510),(1030,500)):
                draw.ellipse((x-12,y-12,x+12,y+12), fill=accent)
                draw.ellipse((x-28,y-28,x+28,y+28), outline=accent, width=2)
        elif tier == 5:  # Supernova final boss
            import math
            for angle in range(0, 360, 12):
                radians = math.radians(angle)
                x1 = 600 + int(255 * math.cos(radians))
                y1 = 280 + int(255 * math.sin(radians))
                x2 = 600 + int(570 * math.cos(radians))
                y2 = 280 + int(570 * math.sin(radians))
                draw.line((x1,y1,x2,y2), fill=(105,83,53), width=2)
            for radius in (285, 300, 315):
                draw.ellipse((600-radius,280-radius,600+radius,280+radius),
                             outline=accent, width=2)
        elif tier == 6:  # Consistency: weekly calendar and connected check marks
            for x in (190, 440, 690, 940):
                draw.rounded_rectangle((x,165,x+145,365), radius=18,
                                       outline=accent, width=5)
                draw.line((x+18,215,x+127,215), fill=accent, width=4)
                draw.line((x+35,255,x+60,280), fill=accent, width=7)
                draw.line((x+60,280,x+112,235), fill=accent, width=7)
            draw.line((160,430,1040,430), fill=(48,105,105), width=3)
            for x in range(190, 1040, 110):
                draw.ellipse((x-5,425,x+5,435), fill=accent)
        elif tier == 7:  # Night Owl: moonlit sky, stars, owl silhouette and eyes
            import math
            for radius in (105, 145, 185):
                draw.arc((600-radius,150-radius,600+radius,150+radius),
                         205, 335, fill=(72,91,153), width=3)
            draw.ellipse((900,105,1010,215), fill=(237,224,177))
            draw.ellipse((930,85,1030,185), fill=background)
            for x,y,r in ((130,125,5),(260,205,4),(420,115,6),(790,125,4),
                          (1080,280,5),(180,420,4),(1010,470,4),(850,350,3)):
                draw.ellipse((x-r,y-r,x+r,y+r), fill=(220,230,255))
            # Owl body, feather tufts, wings, face discs, eyes and beak.
            draw.polygon(((485,270),(510,205),(555,245),(600,220),(645,245),
                          (690,205),(715,270),(700,420),(600,485),(500,420)),
                         fill=(31,43,75), outline=accent)
            draw.ellipse((475,255,610,390), fill=(53,68,105), outline=accent, width=4)
            draw.ellipse((590,255,725,390), fill=(53,68,105), outline=accent, width=4)
            for x in (545,655):
                draw.ellipse((x-30,290,x+30,350), fill=(235,220,164))
                draw.ellipse((x-12,302,x+12,338), fill=(12,17,32))
                draw.ellipse((x-5,306,x+2,313), fill=(255,255,255))
            draw.polygon(((600,345),(582,375),(618,375)), fill=(255,180,94))
            draw.polygon(((545,430),(565,485),(585,440)), fill=accent)
            draw.polygon(((615,440),(635,485),(655,430)), fill=accent)
        elif tier == 8:  # Early Bird: sunrise over layered mountain landscape
            draw.ellipse((465,145,735,415), fill=(255,190,92), outline=(255,225,160), width=7)
            for layer, color in (((0,430,1200,675),(87,91,112)),
                                 ((0,485,1200,675),(51,83,103)),
                                 ((0,545,1200,675),(29,65,77))):
                draw.rectangle(layer, fill=color)
            draw.polygon(((0,485),(180,285),(340,470),(520,250),(760,485),
                          (930,300),(1200,500),(1200,675),(0,675)), fill=(65,83,105))
            draw.polygon(((0,530),(220,390),(400,535),(650,365),(900,535),
                          (1060,410),(1200,520),(1200,675),(0,675)), fill=(39,76,88))
            for y in (445,465,485):
                draw.line((80,y,1120,y), fill=(255,190,92), width=3)
            for x,y in ((180,160),(1020,190),(260,235),(920,270)):
                draw.line((x-20,y,x+20,y), fill=accent, width=3)
        elif tier == 9:  # Social Butterfly: garden blooms and paired butterflies
            for x,y,r in ((180,180,54),(1010,170,64),(220,470,48),(980,475,55)):
                draw.ellipse((x-r,y-r,x+r,y+r), outline=(126,73,142), width=3)
                for angle in range(0,360,60):
                    import math
                    px=x+int(r*.72*math.cos(math.radians(angle)))
                    py=y+int(r*.72*math.sin(math.radians(angle)))
                    draw.ellipse((px-13,py-13,px+13,py+13), fill=(105,62,126))
                draw.ellipse((x-9,y-9,x+9,y+9), fill=accent)
            for x,y,scale in ((370,245,1.0),(820,420,.8),(880,245,.65)):
                draw.ellipse((x-48*scale,y-35*scale,x-4*scale,y+12*scale),
                             fill=accent, outline=(255,220,245), width=2)
                draw.ellipse((x+4*scale,y-35*scale,x+48*scale,y+12*scale),
                             fill=(177,120,255), outline=(255,220,245), width=2)
                draw.ellipse((x-8*scale,y-25*scale,x+8*scale,y+25*scale),
                             fill=(35,18,48))
                draw.arc((x-40*scale,y-75*scale,x+5*scale,y-5*scale),
                         180,300,fill=accent,width=2)
                draw.arc((x-5*scale,y-75*scale,x+40*scale,y-5*scale),
                         240,360,fill=accent,width=2)
        elif tier == 10:  # Comeback: phoenix rising through broken chains
            for x in range(120,1080,120):
                draw.arc((x-55,175,x+55,285), 10, 170, fill=(112,73,62), width=5)
                draw.arc((x-55,390,x+55,500), 190, 350, fill=(112,73,62), width=5)
            draw.polygon(((600,150),(545,270),(455,225),(500,350),(405,420),
                          (545,410),(600,545),(655,410),(795,420),(700,350),
                          (745,225),(655,270)), fill=accent, outline=(255,215,175))
            draw.ellipse((565,300,635,390), fill=(255,226,171))
            draw.polygon(((590,385),(550,500),(600,465),(650,500),(610,385)), fill=(255,105,75))
        elif tier == 11:  # Rising Star: shooting star over a constellation horizon
            for x,y in ((180,150),(340,245),(510,120),(850,170),(1020,310),
                        (260,470),(940,500)):
                draw.ellipse((x-5,y-5,x+5,y+5), fill=(255,240,190))
            draw.line((260,190,510,120,850,170,1020,310), fill=(100,135,200), width=2)
            draw.polygon(((475,245),(570,260),(630,210),(615,300),(690,355),
                          (590,350),(530,420),(535,330)), fill=accent)
            draw.line((180,420,450,330,600,300), fill=(117,151,218), width=5)

        # HUD frame, corner brackets, and arcade-style status labels.
        draw.rounded_rectangle((22,22,1178,653), radius=24,
                               outline=accent, width=4)
        draw.rounded_rectangle((38,38,1162,637), radius=18,
                               outline=tuple(int(c*0.48) for c in accent), width=2)
        for x,y,sx,sy in ((58,58,1,1),(1142,58,-1,1),
                          (58,617,1,-1),(1142,617,-1,-1)):
            draw.line((x,y,x+sx*42,y), fill=accent, width=5)
            draw.line((x,y,x,y+sy*42), fill=accent, width=5)

        try:
            micro = ImageFont.truetype("DejaVuSans-Bold.ttf", 16)
            small = ImageFont.truetype("DejaVuSans.ttf", 20)
            side = ImageFont.truetype("DejaVuSans-Bold.ttf", 31)
            hero = ImageFont.truetype("DejaVuSans-Bold.ttf", 39)
            title = ImageFont.truetype("DejaVuSans-Bold.ttf", 45)
        except OSError:
            micro = small = side = hero = title = ImageFont.load_default()

        def centered(label, y, font, fill):
            bounds = draw.textbbox((0,0), label, font=font)
            draw.text(((width-(bounds[2]-bounds[0]))/2,y), label,
                      font=font, fill=fill)

        centered("VREEO.ID  //  WEEKLY QUEST SYSTEM", 54, micro, accent)
        # Required split wordmark: WEEKLY left, MILESTONE right of the avatar.
        left_box = draw.textbbox((0,0), "WEEKLY", font=side)
        right_box = draw.textbbox((0,0), "MILESTONE", font=side)
        draw.text((365-(left_box[2]-left_box[0])/2, 260), "WEEKLY",
                  font=side, fill=accent)
        draw.text((835-(right_box[2]-right_box[0])/2, 260), "MILESTONE",
                  font=side, fill=accent)

        try:
            raw = await member.display_avatar.replace(size=256, static_format="png").read()
            avatar = Image.open(io.BytesIO(raw)).convert("RGBA")
            avatar = ImageOps.fit(avatar, (166,166))
            mask = Image.new("L", (166,166), 0)
            ImageDraw.Draw(mask).ellipse((0,0,165,165), fill=255)
            image.paste(avatar, (517,198), mask)
        except Exception as exc:
            print(f"Weekly milestone avatar render failed user={member.id}: {exc}")
        draw.ellipse((507,188,693,374), outline=accent, width=7)
        draw.ellipse((498,179,702,383), outline=(235,235,245), width=2)

        username = f"@{member.name}"[:32]
        centered(username, 397, hero, (248,248,255))
        centered(milestone.upper(), 450, title, accent)
        metric_labels = {
            "Consistency Award": "ACTIVE DAYS IN A ROW",
            "Night Owl": "MESSAGES BETWEEN 00:00–04:59",
            "Early Bird": "MESSAGES BETWEEN 05:00–07:59",
            "Social Butterfly": "UNIQUE CHANNELS VISITED",
            "Comeback Award": "CURRENT WEEK MESSAGE COUNT",
            "Rising Star": "WEEKLY MESSAGE GROWTH",
        }
        metric_label = metric_labels.get(milestone, "MESSAGES THIS WEEK")
        centered(f"{progress:,} / {target:,} {metric_label}", 512, small,
                 (225,230,245))
        centered(stage, 574, micro, accent)
        centered("WEEKLY COMMUNITY CHALLENGE  •  KEEP PLAYING, KEEP CONTRIBUTING",
                 610, micro, (205,210,225))

        output = io.BytesIO()
        image.save(output, format="PNG", optimize=True)
        output.seek(0)
        return output

    async def _build_lifetime_card(self, member: discord.Member, milestone: str,
                                   progress: int, target: int, reward_role_name: str | None):
        width, height = 1200, 675
        tier_by_name = {
            "Lifetime Initiate": 0,
            "Lifetime Contributor": 1,
            "Lifetime Achiever": 2,
            "Lifetime Veteran": 3,
            "Lifetime Champion": 4,
            "Lifetime Icon": 5,
            "Lifetime Legend": 6,
            "Lifetime Mythic": 7,
            "Lifetime Eternal": 8,
        }
        tier = tier_by_name.get(milestone, 0)
        palettes = [
            ((22, 29, 39), (190, 201, 215), (91, 108, 128)),
            ((13, 29, 49), (139, 190, 232), (48, 104, 151)),
            ((15, 39, 34), (133, 207, 174), (48, 119, 91)),
            ((34, 22, 48), (196, 160, 231), (112, 76, 151)),
            ((43, 32, 19), (236, 198, 116), (151, 105, 43)),
            ((20, 22, 55), (190, 180, 255), (91, 83, 174)),
            ((30, 17, 24), (242, 190, 164), (161, 70, 83)),
            ((8, 7, 17), (205, 181, 255), (111, 62, 190)),
            ((12, 12, 16), (248, 229, 185), (181, 145, 78)),
        ]
        background, accent, shadow = palettes[tier]
        image = Image.new("RGB", (width, height), background)
        draw = ImageDraw.Draw(image)
        if tier in (7, 8):
            top=(5,5,12) if tier==7 else (8,9,13)
            if tier == 7:
                stops=((0.0,(5,5,12)),(0.58,(28,12,49)),(1.0,(67,25,105)))
            else:
                stops=((0.0,(8,9,13)),(0.52,(104,78,43)),(1.0,(236,232,222)))
            for y in range(height):
                ratio=y/max(1,height-1)
                left,right=(stops[0],stops[1]) if ratio<=stops[1][0] else (stops[1],stops[2])
                local=(ratio-left[0])/(right[0]-left[0])
                color=tuple(int(left[1][i]*(1-local)+right[1][i]*local) for i in range(3))
                draw.line((0,y,width,y),fill=color)
        self._draw_lifetime_texture(draw, tier, width, height, accent, shadow)

        # Tier-specific framing: higher tiers gain more precise, ceremonial detailing.
        draw.rounded_rectangle((22, 22, 1178, 653), radius=22,
                               outline=shadow, width=3 if tier >= 4 else 2)
        draw.rounded_rectangle((34, 34, 1166, 641), radius=17,
                               outline=tuple(int(c * 0.42) for c in accent), width=1)
        if tier >= 4:
            draw.line((72, 84, 1128, 84), fill=accent, width=2)
            draw.line((72, 626, 1128, 626), fill=accent, width=2)
        else:
            draw.line((86, 91, 1114, 91), fill=shadow, width=2)
            draw.line((86, 584, 1114, 584), fill=shadow, width=2)

        try:
            regular = ImageFont.truetype("DejaVuSans.ttf", 24)
            bold = ImageFont.truetype("DejaVuSans-Bold.ttf", 36)
            hero = ImageFont.truetype("DejaVuSans-Bold.ttf", 45)
            small = ImageFont.truetype("DejaVuSans.ttf", 19)
            micro = ImageFont.truetype("DejaVuSans-Bold.ttf", 15)
            tier_title = ImageFont.truetype("DejaVuSans-Bold.ttf", 44 if tier >= 7 else 36)
        except OSError:
            regular = bold = hero = small = micro = tier_title = ImageFont.load_default()

        def centered(label, y, font, fill):
            bounds = draw.textbbox((0, 0), label, font=font)
            draw.text(((width - (bounds[2] - bounds[0])) / 2, y),
                      label, font=font, fill=fill)

        # Recognition copy is independent from activity metrics shown in the Discord announcement.
        import random
        recognition = {
            0: [
                "Your journey is just beginning; keep discovering what you can become.",
                "Every familiar face was once new here; keep finding your place.",
                "Let this first achievement fuel the curiosity to explore further.",
                "Keep showing up, keep learning, and let your confidence grow.",
                "A meaningful beginning deserves an even more ambitious next chapter.",
                "Stay involved and keep building the momentum that brought you here.",
                "There is so much more ahead; keep making this community your own.",
                "Let every new connection inspire you to reach a little further.",
                "Your story here is taking shape; keep giving it room to grow.",
                "Keep bringing your energy; the next chapter is yours to create.",
            ],
            1: [
                "Your presence is growing; keep reaching beyond what feels familiar.",
                "You are finding your rhythm; keep moving toward greater achievements.",
                "Let your growing contribution inspire an even bolder ambition.",
                "Keep sharing your ideas; your next chapter can be even stronger.",
                "Consistency creates momentum; keep turning yours into something remarkable.",
                "You are becoming part of our foundation; keep building upward.",
                "There is more potential ahead; keep challenging yourself to discover it.",
                "Your effort is taking root; give it space to flourish.",
                "Keep raising your own standards; your journey has room to grow.",
                "A stronger contribution starts with the choice to keep going.",
            ],
            2: [
                "Your commitment is taking shape; keep reaching for a greater impact.",
                "You have built meaningful momentum; keep setting your sights higher.",
                "Your contribution matters; let it inspire your next ambition.",
                "Keep turning dedication into distinction; there is more ahead.",
                "You are becoming a valued presence; keep growing with purpose.",
                "Let this achievement remind you how far commitment can carry you.",
                "Your progress is clear; keep exploring what your potential can become.",
                "Keep contributing with purpose; your next chapter awaits.",
                "You have found your stride; keep moving toward new challenges.",
                "Build on this momentum and keep discovering new ways to contribute.",
            ],
            3: [
                "Your dedication has earned respect; keep inspiring those around you.",
                "You have become a steady force; keep shaping what comes next.",
                "Your commitment stands out; let your next chapter be stronger.",
                "A respected presence, with new opportunities still waiting ahead.",
                "You have made your mark; keep leading through your example.",
                "Your influence is growing; keep setting a standard worth following.",
                "Let your experience become inspiration for the people beside you.",
                "You bring consistency and character; keep building on both.",
                "Your contribution has weight; keep using it to move us forward.",
                "You have earned recognition; keep making your presence meaningful.",
            ],
            4: [
                "An exceptional presence, recognised for the value you bring.",
                "You have earned your place among this community's finest.",
                "A distinguished contributor whose presence makes a lasting difference.",
                "Your dedication reflects the very best of this community.",
                "A remarkable achievement, backed by genuine commitment.",
                "Your contribution carries the confidence of someone who belongs here.",
                "You represent excellence through consistency, character, and meaningful effort.",
                "A respected name, recognised for raising the standard around you.",
                "Your commitment has become an example others can look toward.",
                "You have reached an exceptional standing through genuine contribution.",
            ],
            5: [
                "Your influence reaches beyond participation and helps define our community.",
                "A rare presence whose impact continues to elevate everyone around you.",
                "You represent the spirit, strength, and ambition of this community.",
                "Your contribution has become part of the culture we are proud to share.",
                "An outstanding figure whose influence leaves a lasting impression.",
                "Your standards inspire others and strengthen the community we build together.",
                "You stand among the people whose presence shapes our identity.",
                "A remarkable contributor, respected for both influence and integrity.",
                "Your legacy is taking form through the example you set.",
                "You embody the ambition and character that move this community forward.",
            ],
            6: [
                "You stand among our finest contributors and help shape this community's legacy.",
                "You are a true cornerstone whose dedication sets a standard for others.",
                "Your impact shows what exceptional contribution looks like.",
                "You are a top contributor whose presence helps define this community.",
                "Your commitment has become part of our story and identity.",
                "You have helped shape this community through lasting dedication.",
                "Your example represents the very best of our community.",
                "You are one of the contributors whose influence will be remembered.",
                "Your dedication has helped build a community others are proud to join.",
                "You have earned the respect reserved for our most valued contributors.",
            ],
            7: [
                "You are no longer just part of this community. You have become part of its legacy.",
                "Your dedication has reached a level few could ever imagine. Your presence speaks louder than words.",
                "Beyond loyalty, beyond contribution. You have become one of the pillars of this community.",
                "Time has turned your commitment into something extraordinary. Your legacy will not be easily forgotten.",
                "Not everyone can reach this height. You earned your place through unwavering dedication.",
            ],
            8: [
                "Some members leave memories. Others build legacies. You have become a part of this community's history.",
                "Your dedication has stood the test of time. Your contribution will remain long after the moments have passed.",
                "You gave more than your time. You gave half a lifetime to building this community.",
                "An achievement beyond recognition. A legacy beyond measurement. You are truly one of a kind.",
                "A million moments, countless contributions, and an unwavering commitment. Your legacy is eternal.",
            ],
        }
        # Older tiers retain their existing 100 curated combinations.
        recognition_extensions = {
            0: [
                "Keep your curiosity alive and see where it leads.",
                "There are new people, ideas, and experiences waiting for you.",
                "Give yourself room to learn, connect, and grow.",
                "The next achievement begins with the effort you make today.",
                "Stay involved and let your confidence build naturally.",
                "Keep exploring; your best contribution may still be ahead.",
                "Bring your own perspective and let it develop over time.",
                "Make every new opportunity a reason to keep moving forward.",
                "Your next chapter starts whenever you choose to take part.",
                "Keep aiming higher while enjoying the journey along the way.",
            ],
            1: [
                "Keep your momentum alive and reach for what comes next.",
                "Let each new experience strengthen your confidence.",
                "There is always another way to make a meaningful difference.",
                "Keep learning from the people and ideas around you.",
                "Give your ambition room to grow beyond familiar ground.",
                "Stay curious and keep building something you can be proud of.",
                "Your next goal is an opportunity to discover more of your potential.",
                "Keep turning positive habits into lasting contribution.",
                "Take what you have learned and use it to go further.",
                "The next step is yours to make.",
            ],
            2: [
                "Keep challenging yourself and expanding your influence.",
                "Let your next achievement reflect the potential you are building.",
                "There is still more room to grow and contribute.",
                "Keep setting meaningful goals and pursuing them with purpose.",
                "Use this momentum to reach beyond your comfort zone.",
                "Your next chapter can make an even greater difference.",
                "Keep showing others what commitment can achieve.",
                "Stay ambitious; your contribution can reach even further.",
                "Build on what you have started and keep moving forward.",
                "Keep growing into the contributor you know you can be.",
            ],
            3: [
                "Keep setting the pace through the example you leave behind.",
                "There is always another opportunity to make a difference.",
                "Let your next chapter inspire the people who follow.",
                "Keep bringing the character and consistency people recognise.",
                "Your influence can open doors for others as well.",
                "Continue turning respect into positive action.",
                "Keep challenging yourself without losing what makes you valued.",
                "Your example can help shape what this community becomes.",
                "Stay committed to the standards you have helped establish.",
                "Keep building a legacy defined by meaningful contribution.",
            ],
            4: [
                "Your example continues to encourage the people around you.",
                "The respect you have earned speaks through your contribution.",
                "You help make this community stronger and more ambitious.",
                "Your presence is a standard worth celebrating.",
                "Keep inspiring excellence through the way you take part.",
                "This recognition reflects the value you bring to others.",
                "Your contribution is woven into the character of this community.",
                "You have become a benchmark for meaningful involvement.",
                "Your influence gives this achievement its distinction.",
                "The community is better because you are part of it.",
            ],
            5: [
                "Your example continues to inspire the people who build alongside you.",
                "The community is stronger because of the standard you help set.",
                "Your presence gives others something meaningful to aspire toward.",
                "You help turn shared ambition into a lasting culture.",
                "Your influence is felt in the people and ideas you uplift.",
                "This distinction reflects the depth of your contribution.",
                "You have helped create something larger than individual achievement.",
                "Your example gives this community another reason to aim higher.",
                "The mark you leave is measured in the people you inspire.",
                "Your place here is defined by the difference you make.",
            ],
            6: [
                "Your example will continue to guide the community we build.",
                "Your influence has helped make this place what it is today.",
                "You have given this community something worth carrying forward.",
                "Your dedication has set a standard for everyone who follows.",
                "The legacy you help create belongs to all of us.",
                "Your contribution has made a difference that reaches far beyond yourself.",
                "You have helped turn a group of members into a community.",
                "Your commitment deserves lasting recognition from us all.",
                "You are part of the reason this community continues to thrive.",
                "We are proud to recognise the example you have set.",
            ],
        }
        if tier >= 7:
            personal_line = random.choice(recognition[tier])
        else:
            personal_line = random.choice([
                f"{opening} {ending}" + (" Thank you." if tier == 6 else "")
                for opening in recognition[tier]
                for ending in recognition_extensions[tier]
            ])


        # Brand and tier emblem.
        centered("Vreeo.Id  /  COMMUNITY ACHIEVEMENT", 48, small, accent)
        self._draw_lifetime_emblem(draw, tier, width // 2, 143)

        # New-tier halo is drawn behind the avatar, never over the face.
        if tier in (7,8):
            halo=(190,143,255) if tier==7 else (255,232,183)
            for radius,factor in ((116,.30),(108,.48),(100,.72)):
                color=tuple(int(ch*factor) for ch in halo)
                draw.ellipse((600-radius,281-radius,600+radius,281+radius),outline=color,width=7)
        try:
            raw = await member.display_avatar.replace(size=256, static_format="png").read()
            avatar = Image.open(io.BytesIO(raw)).convert("RGBA")
            avatar = ImageOps.fit(avatar, (166, 166))
            mask = Image.new("L", (166, 166), 0)
            ImageDraw.Draw(mask).ellipse((0, 0, 165, 165), fill=255)
            image.paste(avatar, (517, 198), mask)
        except Exception as exc:
            print(f"Milestone avatar render failed user={member.id}: {exc}")
        draw.ellipse((507, 188, 693, 374), outline=accent, width=6 if tier >= 5 else 5)
        draw.ellipse((499, 180, 701, 382), outline=shadow, width=3 if tier >= 4 else 2)

        # Discord account username, never the server nickname.
        username = f"@{member.name}"[:32]
        centered(username, 389, hero, (247, 246, 242))
        centered(milestone.upper(), 440 if tier >= 7 else 445, tier_title, accent)
        centered(f"{progress:,} / {target:,} MESSAGES", 495, regular, (220, 222, 229))

        # Fit recognition into a fixed two-line area without colliding with the footer.
        max_width = 1020
        font = small
        while font.size > 14 and draw.textbbox((0, 0), personal_line, font=font)[2] > max_width * 2:
            font = ImageFont.truetype("DejaVuSans.ttf", font.size - 1)
        lines, line = [], ""
        for word in personal_line.split():
            candidate = f"{line} {word}".strip()
            if draw.textbbox((0, 0), candidate, font=font)[2] <= max_width:
                line = candidate
            else:
                if line:
                    lines.append(line)
                line = word
        if line:
            lines.append(line)
        if len(lines) > 2:
            # Prefer a slightly smaller font over dropping meaningful copy.
            font = ImageFont.truetype("DejaVuSans.ttf", 15)
            lines, line = [], ""
            for word in personal_line.split():
                candidate = f"{line} {word}".strip()
                if draw.textbbox((0, 0), candidate, font=font)[2] <= max_width:
                    line = candidate
                else:
                    if line:
                        lines.append(line)
                    line = word
            if line:
                lines.append(line)
        for index, line_text in enumerate(lines[:2]):
            bounds = draw.textbbox((0, 0), line_text, font=font)
            draw.text(((width - (bounds[2] - bounds[0])) / 2, 548 + index * 24),
                      line_text, font=font, fill=(226, 229, 236))

        if reward_role_name:
            centered(f"REWARD ROLE UNLOCKED: {reward_role_name[:34]}", 614, micro, accent)
        else:
            centered("LIFETIME COMMUNITY HONOUR", 614, micro, shadow)

        output = io.BytesIO()
        image.save(output, format="PNG", optimize=True)
        output.seek(0)
        return output

    async def _member_metrics(self, guild_id: str, user_id: str, start: date, end: date):
        rows = await self._select(
            "community_milestone_activity_daily",
            f"?guild_id=eq.{guild_id}&user_id=eq.{user_id}&day=gte.{start.isoformat()}&day=lte.{end.isoformat()}&order=day.asc")
        total = sum(int(r.get("message_count") or 0) for r in rows)
        days = {str(r.get("day")) for r in rows if int(r.get("message_count") or 0) > 0}
        hours, channels = Counter(), Counter()
        for r in rows:
            hours.update({str(k): int(v) for k, v in (r.get("hour_counts") or {}).items()})
            channels.update({str(k): int(v) for k, v in (r.get("channel_counts") or {}).items()})
        return total, days, hours, channels

    async def _evaluate_member(self, guild: discord.Guild, member: discord.Member,
                               day: date, week_start: date, week_end: date):
        total, active_days, hours, channels = await self._member_metrics(
            str(guild.id), str(member.id), week_start, min(day, week_end))
        await self._update_record(str(guild.id), "most_active_member_weekly",
                                  total, str(member.id), week_start.isoformat(),
                                  {"member_name": member.display_name})
        all_rows = await self._select("community_milestone_activity_daily",
            f"?guild_id=eq.{guild.id}&user_id=eq.{member.id}&order=day.asc")
        streak = best_streak = 0
        previous_day = None
        for item in all_rows:
            active_day = date.fromisoformat(str(item.get("day")))
            if int(item.get("message_count") or 0) <= 0:
                continue
            streak = streak + 1 if previous_day and active_day == previous_day + timedelta(days=1) else 1
            best_streak = max(best_streak, streak)
            previous_day = active_day
        await self._update_record(str(guild.id), "longest_active_streak",
                                  best_streak, str(member.id), day.isoformat(),
                                  {"member_name": member.display_name})
        cfg = await self._settings(str(guild.id))
        thresholds = cfg.get("thresholds") or DEFAULT_THRESHOLDS
        effective = cfg.get("thresholds_effective_week")
        pending = cfg.get("pending_thresholds")
        if effective and pending and week_start >= date.fromisoformat(str(effective)):
            thresholds = pending
        week = week_start.isoformat()
        for base_target, name in WEEKLY_STAR:
            target = int(thresholds.get(f"weekly_{base_target}", base_target))
            if target > 0 and total >= target:
                await self._award(guild, member, f"weekly_{base_target}", name, week, total, target)
        active_day_total = len({str(item.get("day")) for item in all_rows
                                if int(item.get("message_count") or 0) > 0})
        for target, name in ((7, "Activity: First Week"), (30, "Activity: One Month"),
                             (90, "Activity: Three Months"), (180, "Activity: Half Year"),
                             (365, "Activity: One Year")):
            if active_day_total >= target:
                await self._award(guild, member, f"activity_days_{target}", name,
                                  "lifetime", active_day_total, target)
        lifetime_total = sum(int(item.get("message_count") or 0) for item in all_rows)
        for base_target, name in LIFETIME_STAR:
            target = int(thresholds.get(f"lifetime_{base_target}", base_target))
            if target > 0 and lifetime_total >= target:
                await self._award(guild, member, f"lifetime_{base_target}", name,
                                  "lifetime", lifetime_total, target)
        if all((week_start + timedelta(days=i)).isoformat() in active_days for i in range(6)):
            await self._award(guild, member, "consistency", "Consistency Award", week, len(active_days), 6)
        night = sum(v for h, v in hours.items() if 0 <= int(h) < 5)
        early = sum(v for h, v in hours.items() if 5 <= int(h) < 8)
        if night >= 25:
            await self._award(guild, member, "night_owl", "Night Owl", week, night, 25)
        if early >= 25:
            await self._award(guild, member, "early_bird", "Early Bird", week, early, 25)
        if len(channels) >= 5:
            await self._award(guild, member, "social_butterfly", "Social Butterfly", week, len(channels), 5)
        prev_start, prev_end = week_start - timedelta(days=7), week_start - timedelta(days=2)
        previous, _, _, _ = await self._member_metrics(str(guild.id), str(member.id), prev_start, prev_end)
        if previous >= 20 and total >= previous * 2 and total - previous >= 50:
            await self._award(guild, member, "comeback", "Comeback Award", week, total, previous * 2,
                              {"previous_week": previous})
        if day.weekday() == 6 and total >= 50 and total > previous:
            current_rows = await self._select(
                "community_milestone_activity_daily",
                f"?guild_id=eq.{guild.id}&day=gte.{week_start.isoformat()}&day=lte.{min(day, week_end).isoformat()}")
            previous_rows = await self._select(
                "community_milestone_activity_daily",
                f"?guild_id=eq.{guild.id}&day=gte.{prev_start.isoformat()}&day=lte.{prev_end.isoformat()}")
            current_totals, previous_totals = Counter(), Counter()
            for row in current_rows:
                current_totals[str(row.get("user_id"))] += int(row.get("message_count") or 0)
            for row in previous_rows:
                previous_totals[str(row.get("user_id"))] += int(row.get("message_count") or 0)
            deltas = {uid: count - previous_totals.get(uid, 0)
                      for uid, count in current_totals.items() if count >= 50}
            best_delta = max(deltas.values()) if deltas else 0
            if best_delta >= 50 and deltas.get(str(member.id)) == best_delta:
                await self._award(guild, member, "rising_star", "Rising Star", week,
                                  total, best_delta, {"previous_week": previous})

    async def _update_record(self, guild_id: str, key: str, value: int,
                             holder_id: str | None, period_key: str, metadata: dict | None = None):
        rows = await self._select("community_records",
                                  f"?guild_id=eq.{guild_id}&record_key=eq.{key}&limit=1")
        old = int(rows[0].get("record_value") or 0) if rows else -1
        if value > old:
            await self._upsert("community_records", [{
                "guild_id": guild_id, "record_key": key, "record_value": value,
                "holder_id": holder_id, "period_key": period_key,
                "metadata": metadata or {},
            }], "guild_id,record_key")

    async def _evaluate_server(self, guild: discord.Guild, day: date, start: date, end: date):
        guild_id = str(guild.id)
        rows = await self._select("community_activity_daily",
            f"?guild_id=eq.{guild_id}&day=gte.{start.isoformat()}&day=lte.{min(day, end).isoformat()}&order=day.asc")
        total = sum(int(r.get("message_count") or 0) for r in rows)
        week = start.isoformat()
        cfg = await self._settings(guild_id)
        thresholds = {**DEFAULT_SERVER_THRESHOLDS, **(cfg.get("thresholds") or {})}
        effective = cfg.get("thresholds_effective_week")
        pending = cfg.get("pending_thresholds")
        if effective and pending and start >= date.fromisoformat(str(effective)):
            thresholds = {**DEFAULT_SERVER_THRESHOLDS, **pending}
        for key, default in DEFAULT_SERVER_THRESHOLDS.items():
            if not key.startswith("weekly_"):
                continue
            target = int(thresholds.get(key, default))
            if target > 0 and total >= target:
                await self._award(guild, None, f"server_{key}",
                                  f"Server Weekly Milestone {target:,}", week, total, target)
        target_day = min(day, end)
        daily_row = next((r for r in rows if str(r.get("day")) == target_day.isoformat()), None)
        daily_target = int(thresholds.get("daily_1000", 1000))
        if daily_row and daily_target > 0 and int(daily_row.get("message_count") or 0) >= daily_target:
            await self._award(guild, None, "daily_surge_1000", f"Daily Surge: {daily_target:,} pesan",
                              target_day.isoformat(), int(daily_row["message_count"]), daily_target)
        for daily_record in rows:
            await self._update_record(guild_id, "highest_daily_messages",
                int(daily_record.get("message_count") or 0), None, str(daily_record.get("day")))
        await self._update_record(guild_id, "highest_weekly_messages", total, None, week)

        channel_totals = Counter()
        for row in rows:
            channel_totals.update({str(k): int(v) for k, v in (row.get("channel_counts") or {}).items()})
        if channel_totals:
            channel_id, count = channel_totals.most_common(1)[0]
            await self._update_record(guild_id, "most_active_channel", count, channel_id, week)
        previous_start = start - timedelta(days=7)
        previous_end = start - timedelta(days=2)
        previous_rows = await self._select("community_activity_daily",
            f"?guild_id=eq.{guild_id}&day=gte.{previous_start.isoformat()}&day=lte.{previous_end.isoformat()}")
        previous_channels = Counter()
        for row in previous_rows:
            previous_channels.update({str(k): int(v) for k, v in (row.get("channel_counts") or {}).items()})
        for channel_id, count in channel_totals.items():
            channel_target = int(thresholds.get("channel_100", 100))
            if count >= channel_target and previous_channels.get(channel_id, 0) == 0:
                await self._award(guild, None, f"channel_revival_{channel_id}",
                    "Channel Revival", week, count, channel_target, {"channel_id": channel_id})

        joins = await self._select("community_member_events",
            f"?guild_id=eq.{guild_id}&event_type=eq.join&occurred_at=gte.{start.isoformat()}T00:00:00%2B07:00&occurred_at=lte.{min(day, end).isoformat()}T23:59:59%2B07:00")
        growth_target = int(thresholds.get("growth_10", 10))
        if growth_target > 0 and len(joins) >= growth_target:
            await self._award(guild, None, "community_growth_10",
                f"Community Growth (+{growth_target} members)", week, len(joins), growth_target)

    async def _build_legacy_special_card(self, member: discord.Member, milestone: str,
                                         reason: str | None = None):
        """Render the two legacy honours as bespoke, high-prestige certificate cards."""
        import math

        width, height = 1200, 675
        founding = milestone.casefold() == "founding member"
        if founding:
            stops = [(7, 18, 37), (13, 38, 65), (27, 67, 91), (104, 119, 127), (218, 190, 132)]
            accent, secondary = (238, 211, 151), (126, 164, 184)
            overline, title, subtitle = "THE FOUNDING CIRCLE", "FOUNDING MEMBER", "PRESENT AT THE BEGINNING"
            motif = "architectural"
        else:
            stops = [(13, 13, 17), (35, 29, 27), (91, 54, 36), (161, 105, 57), (235, 203, 133)]
            accent, secondary = (248, 218, 157), (191, 126, 72)
            overline, title, subtitle = "THE ORIGINAL GENERATION", "OG MEMBER", "THERE FROM THE EARLY DAYS"
            motif = "seal"

        image = Image.new("RGB", (width, height))
        pixels = image.load()
        for y in range(height):
            t = y / (height - 1)
            scaled = t * (len(stops) - 1)
            idx = min(int(scaled), len(stops) - 2)
            local = scaled - idx
            base = tuple(int(stops[idx][c] * (1-local) + stops[idx+1][c] * local) for c in range(3))
            for x in range(width):
                vignette = max(0, 1 - (((x-width/2)/(width*.72))**2 + ((y-height/2)/(height*.85))**2))
                sheen = int(13 * vignette + 4 * math.sin((x+y)/190))
                pixels[x, y] = tuple(max(0, min(255, channel + sheen)) for channel in base)

        draw = ImageDraw.Draw(image, "RGBA")
        # Fine-grain guilloche lines and a restrained metallic double frame.
        for inset in range(34, 86, 8):
            draw.rounded_rectangle((inset, inset*.72, width-inset, height-inset*.72),
                                   radius=34, outline=(*accent, 30 if inset % 16 else 58), width=2)
        draw.rounded_rectangle((27, 25, 1173, 650), radius=28, outline=(*accent, 225), width=3)
        draw.rounded_rectangle((38, 36, 1162, 639), radius=23, outline=(*secondary, 105), width=1)

        if motif == "seal":
            # Interlocking radial seal, sunburst engraving and corner flourishes.
            cx, cy = 600, 325
            for radius in (230, 214, 198, 182, 165):
                draw.ellipse((cx-radius, cy-radius, cx+radius, cy+radius),
                             outline=(*accent, 25 if radius % 2 else 48), width=2)
            for angle in range(0, 360, 5):
                rad = math.radians(angle)
                r1, r2 = (176, 226) if angle % 15 == 0 else (190, 214)
                draw.line((cx+math.cos(rad)*r1, cy+math.sin(rad)*r1,
                           cx+math.cos(rad)*r2, cy+math.sin(rad)*r2),
                          fill=(*accent, 45 if angle % 15 == 0 else 22), width=2)
            for side in (-1, 1):
                ox = 92 if side < 0 else width-92
                for offset in range(0, 5):
                    draw.arc((ox-40-offset*5, 130-offset*5, ox+40+offset*5, 210+offset*5),
                             205, 335, fill=(*secondary, 100), width=2)
        else:
            # Architectural blueprint: perspective lines, columns and measured geometry.
            for x in range(90, 1111, 34):
                draw.line((x, 72, x, 603), fill=(*secondary, 25), width=1)
            for y in range(90, 600, 34):
                draw.line((65, y, 1135, y), fill=(*secondary, 22), width=1)
            for side in (-1, 1):
                x = 245 if side < 0 else 955
                draw.polygon([(x-44, 155), (x+44, 155), (x+30, 510), (x-30, 510)],
                             outline=(*accent, 85))
                for offset in (-22, 0, 22):
                    draw.line((x+offset, 175, x+offset*.72, 490),
                              fill=(*secondary, 70), width=2)
                draw.line((x-58, 145, x+58, 145), fill=(*accent, 130), width=4)
                draw.line((x-48, 520, x+48, 520), fill=(*accent, 130), width=4)
            for inset in (0, 22, 44):
                draw.polygon([(600, 92+inset), (790-inset, 325),
                              (600, 558-inset), (410+inset, 325)],
                             outline=(*accent, 48), width=2)

        try:
            small = ImageFont.truetype("DejaVuSans.ttf", 18)
            micro = ImageFont.truetype("DejaVuSans-Bold.ttf", 15)
            title_font = ImageFont.truetype("DejaVuSerif-Bold.ttf", 57 if founding else 66)
            name_font = ImageFont.truetype("DejaVuSans-Bold.ttf", 31)
            sub_font = ImageFont.truetype("DejaVuSerif.ttf", 20)
        except OSError:
            small = micro = title_font = name_font = sub_font = ImageFont.load_default()

        def centered(text, y, font, fill):
            box = draw.textbbox((0, 0), text, font=font)
            draw.text(((width-(box[2]-box[0]))/2, y), text, font=font, fill=fill)

        # A layered medallion with a distinct centre mark for each honour.
        cx, cy = 600, 188
        for radius, alpha, line_width in ((76, 55, 2), (67, 125, 3), (56, 225, 2)):
            draw.ellipse((cx-radius, cy-radius, cx+radius, cy+radius),
                         outline=(*accent, alpha), width=line_width)
        if founding:
            # Foundation stone / three pillars beneath a rising star.
            draw.polygon([(600, 133), (612, 158), (640, 162), (620, 181),
                          (625, 207), (600, 194), (575, 207), (580, 181),
                          (560, 162), (588, 158)], outline=(*accent, 245), width=3)
            for x in (580, 600, 620):
                draw.rectangle((x-5, 211, x+5, 226), outline=(*accent, 210), width=2)
            draw.line((566, 231, 634, 231), fill=(*accent, 235), width=3)
        else:
            # Roman numeral I / original seal.
            draw.ellipse((cx-43, cy-43, cx+43, cy+43), outline=(*secondary, 220), width=2)
            draw.line((600, 151, 600, 218), fill=(*accent, 250), width=8)
            draw.line((584, 160, 616, 160), fill=(*accent, 250), width=5)
            draw.line((585, 222, 615, 222), fill=(*accent, 250), width=5)

        centered("VREEO.ID  •  HONOURS ARCHIVE", 57, micro, accent)
        centered(overline, 278, small, secondary)
        centered(title, 316, title_font, accent)
        centered(subtitle, 394, sub_font, (239, 231, 211))
        try:
            raw = await member.display_avatar.replace(size=256, static_format="png").read()
            avatar = ImageOps.fit(Image.open(io.BytesIO(raw)).convert("RGBA"), (92, 92))
            mask = Image.new("L", (92, 92), 0)
            ImageDraw.Draw(mask).ellipse((0, 0, 91, 91), fill=255)
            image.paste(avatar, (554, 438), mask)
            draw = ImageDraw.Draw(image, "RGBA")
        except Exception as exc:
            print(f"Special honour avatar render failed user={member.id}: {type(exc).__name__}: {exc}")
        draw.ellipse((548, 432, 652, 536), outline=(*accent, 235), width=3)
        username = f"@{member.name}"[:30]
        centered(username, 548, name_font, (250, 247, 238))
        note = (reason or ("A founding presence whose place in our story is permanent."
                           if founding else "One of the originals who helped shape our early days."))
        words, line = [], ""
        for word in note.split():
            candidate = f"{line} {word}".strip()
            if draw.textbbox((0, 0), candidate, font=small)[2] <= 920:
                line = candidate
            else:
                if line:
                    words.append(line)
                line = word
        if line:
            words.append(line)
        for i, line_text in enumerate(words[:2]):
            centered(line_text, 594+i*23, small, (229, 224, 211))
        output = io.BytesIO()
        image.save(output, format="PNG", optimize=True)
        output.seek(0)
        return output

    async def _build_og_tenure_card(self, member: discord.Member, milestone: str, months: int):
        import math
        tier = next((i for i,(m,_) in enumerate(OG_TENURE_TIERS) if m == months), 0)
        width,height=1200,675
        palettes=[((18,28,42),(126,166,190),(66,104,132)),((15,37,55),(142,190,207),(62,128,151)),((24,31,58),(161,174,224),(85,99,164)),((35,25,58),(190,157,224),(119,82,161)),((42,25,45),(220,157,183),(151,76,117)),((46,29,34),(230,177,127),(157,94,58)),((38,37,23),(226,202,126),(151,123,55)),((25,43,32),(164,211,145),(76,137,87)),((17,44,48),(135,210,198),(49,135,132)),((17,32,58),(155,197,242),(70,120,181)),((28,24,58),(190,177,255),(112,83,183)),((37,20,45),(235,190,145),(166,105,68)),((9,10,17),(255,226,166),(194,142,65))]
        bg,accent,shadow=palettes[tier]
        image=Image.new("RGB",(width,height),bg); draw=ImageDraw.Draw(image,"RGBA")
        # Pattern family and density escalate independently at each level.
        for layer in range(tier+1):
            alpha=max(18,82-layer*4)
            if tier<3:
                for x in range(-675,1200,95-tier*8):
                    draw.line((x,0,x+675,675),fill=(*accent,alpha),width=1+tier//2)
            elif tier<6:
                for r in range(70+layer*9,560,max(28,58-tier*4)):
                    draw.ellipse((600-r,337-r*.55,600+r,337+r*.55),outline=(*accent,alpha),width=1+tier//3)
                for a in range(0,360,max(3,18-tier*2)):
                    q=math.radians(a); draw.line((600+150*math.cos(q),337+85*math.sin(q),600+560*math.cos(q),337+310*math.sin(q)),fill=(*shadow,alpha//2),width=1)
            elif tier<9:
                for x in range(60,1140,max(24,72-tier*5)): draw.line((x,70,x,605),fill=(*accent,alpha),width=1)
                for y in range(70,610,max(24,62-tier*4)): draw.line((60,y,1140,y),fill=(*shadow,alpha),width=1)
                for inset in range(layer*4,280,32):
                    draw.polygon([(600,75+inset),(1100-inset,337),(600,600-inset),(100+inset,337)],outline=(*accent,alpha),width=2)
            else:
                for r in range(90+layer*8,600,max(16,44-tier)):
                    draw.ellipse((600-r,337-r*.62,600+r,337+r*.62),outline=(*accent,alpha),width=2)
                for a in range(0,360,max(2,12-tier//2)):
                    q=math.radians(a); draw.line((600+70*math.cos(q),337+42*math.sin(q),600+620*math.cos(q),337+340*math.sin(q)),fill=(*accent,alpha),width=1+tier//10)
                for x in range(70,1140,28): draw.line((x,90,x+(x%3)*15,585),fill=(*shadow,alpha//2),width=1)
        cx,cy=600,205
        for ring in range(1,tier+3):
            r=34+ring*9; draw.ellipse((cx-r,cy-r,cx+r,cy+r),outline=(*accent,max(35,225-ring*9)),width=2+tier//9)
        pts=[]
        for i in range(2*(tier+5)):
            a=-math.pi/2+i*math.pi/(tier+5); r=48 if i%2==0 else 23
            pts.append((cx+math.cos(a)*r,cy+math.sin(a)*r))
        draw.polygon(pts,outline=(*accent,245),width=3)
        for i in range(tier*2+3):
            a=2*math.pi*i/(tier*2+3); x=cx+math.cos(a)*(85+tier*2); y=cy+math.sin(a)*(85+tier*2); r=2+tier//4
            draw.ellipse((x-r,y-r,x+r,y+r),fill=(*accent,230))
        draw.rounded_rectangle((22,22,1178,653),radius=22,outline=(*accent,235),width=3+tier//4)
        draw.rounded_rectangle((38,38,1162,637),radius=18,outline=(*shadow,180),width=1+tier//5)
        try:
            micro=ImageFont.truetype("DejaVuSans-Bold.ttf",16); title=ImageFont.truetype("DejaVuSerif-Bold.ttf",52 if tier<9 else 60)
            namefont=ImageFont.truetype("DejaVuSans-Bold.ttf",34); small=ImageFont.truetype("DejaVuSans.ttf",19)
        except OSError: micro=title=namefont=small=ImageFont.load_default()
        def centered(text,y,font,fill):
            b=draw.textbbox((0,0),text,font=font); draw.text(((width-(b[2]-b[0]))/2,y),text,font=font,fill=fill)
        centered("VREEO.ID  /  ORIGINAL GENERATION",54,micro,accent)
        centered(f"OG MEMBER  •  LEVEL {tier+1:02d}",294,micro,accent); centered(milestone.upper(),326,title,accent)
        try:
            raw=await member.display_avatar.replace(size=256,static_format="png").read()
            avatar=ImageOps.fit(Image.open(io.BytesIO(raw)).convert("RGBA"),(112,112))
            mask=Image.new("L",(112,112),0); ImageDraw.Draw(mask).ellipse((0,0,111,111),fill=255)
            image.paste(avatar,(544,426),mask); draw=ImageDraw.Draw(image,"RGBA")
        except Exception as exc: print(f"OG milestone avatar failed user={member.id}: {type(exc).__name__}: {exc}")
        draw.ellipse((536,418,664,546),outline=(*accent,240),width=3+tier//4)
        centered(f"@{member.name}"[:30],555,namefont,(248,247,242))
        tenure="MORE THAN THREE YEARS" if months==37 else (f"{months} MONTHS" if months<12 else f"{months//12} YEAR{'S' if months>=24 else ''}")
        centered(tenure,604,small,accent)
        out=io.BytesIO(); image.save(out,format="PNG",optimize=True); out.seek(0); return out

    async def _build_new_milestone_card(self, member: discord.Member, category: str,
                                        milestone: str, progress: int, target: int,
                                        reason: str | None = None):
        if category == "special" and milestone.casefold() in {"og member", "founding member"}:
            return await self._build_legacy_special_card(member, milestone, reason)

        width, height = 1200, 675
        activity = [
            ([(9,24,43),(12,76,102),(32,143,150),(173,222,194)], "rings", "A first week of showing up, one day at a time."),
            ([(12,31,58),(24,92,132),(55,166,174),(205,225,190)], "diagonal", "Thirty active days. Your presence is becoming a habit."),
            ([(22,19,56),(58,49,132),(119,93,190),(225,190,151)], "orbit", "Ninety days of consistency have left a mark."),
            ([(39,18,50),(111,39,112),(191,74,128),(247,183,130)], "contour", "Half a year of activity. You help give this place its rhythm."),
            ([(12,35,39),(29,102,78),(105,164,91),(224,207,130)], "grid", "A full year of active days. This is lasting commitment."),
        ]
        voice = [
            ([(12,25,45),(26,72,112),(50,136,178),(151,215,223)], "wave", "Five hours shared in voice. The conversation has begun."),
            ([(20,24,55),(43,67,135),(83,124,190),(183,194,231)], "hex", "Twenty-five hours together. You are part of the atmosphere."),
            ([(34,20,52),(94,42,119),(164,78,162),(231,166,194)], "pulse", "One hundred hours of conversation and company."),
            ([(39,24,28),(132,49,66),(199,105,89),(242,192,142)], "equalizer", "Two hundred and fifty hours present. A familiar voice."),
            ([(19,34,31),(37,104,77),(123,165,91),(226,213,144)], "radial", "Five hundred hours. Your presence has become part of our story."),
        ]
        special = ([(31,18,48),(82,38,102),(160,81,126),(232,177,137)], "special",
                   reason or "A recognition awarded by the community administrators.")
        if category == "activity":
            index = [7,30,90,180,365].index(target)
            stops, pattern, copy = activity[index]
            label = "ACTIVITY MILESTONE"
            metric = f"{progress:,} ACTIVE DAYS / {target:,}"
        elif category == "voice":
            index = [5,25,100,250,500].index(target)
            stops, pattern, copy = voice[index]
            label = "VOICE MILESTONE"
            metric = f"{progress:,} HOURS / {target:,}"
        else:
            seed = sum(ord(ch) for ch in milestone)
            base = special[0]
            stops = [tuple(max(0,min(255,c + ((seed >> (i*3)) & 15)-7)) for c in color)
                     for i,color in enumerate(base)]
            pattern = ("diamond", "spiral", "starfield", "chevrons", "ribbons", "sunburst", "crosshatch")[seed % 7]
            copy = reason or special[2]
            label = "SPECIAL RECOGNITION"
            metric = "ADMINISTRATOR AWARDED"
        image = Image.new("RGB", (width, height))
        pixels = image.load()
        for y in range(height):
            t = y / (height - 1)
            scaled = t * (len(stops) - 1)
            idx = min(int(scaled), len(stops) - 2)
            local = scaled - idx
            color = tuple(int(stops[idx][ch] * (1-local) + stops[idx+1][ch] * local)
                          for ch in range(3))
            for x in range(width):
                shade = int(7 * (1 - abs(x / (width-1) - .5) * 1.6))
                pixels[x,y] = tuple(min(255, channel + shade) for channel in color)
        draw = ImageDraw.Draw(image, "RGBA")
        accent = tuple(min(255, c + 50) for c in stops[-1])
        muted = tuple(min(255, c + 22) for c in stops[1])
        if pattern == "rings":
            for r in range(80, 560, 48):
                draw.ellipse((600-r,330-r,600+r,330+r), outline=(*accent,75), width=3)
        elif pattern == "diagonal":
            for offset in range(-900,1500,65):
                draw.line((offset,0,offset+675,675), fill=(*accent,58), width=3)
        elif pattern == "orbit":
            for r in range(100,560,55):
                draw.ellipse((600-r,330-r*.58,600+r,330+r*.58), outline=(*accent,72), width=3)
            draw.ellipse((105,105,1095,565), outline=(*muted,70), width=2)
        elif pattern == "contour":
            for r in range(30,650,34):
                draw.arc((600-r,330-r*.62,600+r,330+r*.62), 195,345, fill=(*accent,65), width=3)
                draw.arc((600-r,330-r*.62,600+r,330+r*.62), 15,165, fill=(*muted,55), width=3)
        elif pattern == "grid":
            for x in range(60,1200,70): draw.line((x,90,x,585),fill=(*accent,40),width=2)
            for y in range(90,600,55): draw.line((60,y,1140,y),fill=(*accent,40),width=2)
        elif pattern == "wave":
            import math
            for offset in range(0,675,36):
                points=[(x,330+offset+int(25*math.sin(x/55+offset/30))) for x in range(0,1200,8)]
                draw.line(points,fill=(*accent,62),width=3)
        elif pattern == "hex":
            import math
            for row in range(7):
                for col in range(13):
                    cx=65+col*90+(row%2)*45; cy=90+row*82
                    pts=[(cx+int(25*math.cos(math.pi*k/3)),cy+int(25*math.sin(math.pi*k/3))) for k in range(6)]
                    draw.polygon(pts,outline=(*accent,60))
        elif pattern == "pulse":
            import math
            for r in range(90,540,55):
                pts=[(600+int(r*math.cos(t/10)),330+int(r*.42*math.sin(t/10)+12*math.sin(t/2))) for t in range(0,630)]
                draw.line(pts,fill=(*accent,70),width=3)
        elif pattern == "equalizer":
            import math
            for x in range(90,1150,34):
                h=45+int(125*abs(math.sin(x/70))*abs(math.cos(x/43)))
                draw.rounded_rectangle((x,330-h,x+15,330+h),radius=7,outline=(*accent,95),width=3)
        elif pattern == "radial":
            import math
            for angle in range(0,360,8):
                rad=math.radians(angle)
                draw.line((600+int(95*math.cos(rad)),330+int(95*math.sin(rad)),
                           600+int(520*math.cos(rad)),330+int(260*math.sin(rad))),
                          fill=(*accent,58),width=2)
            for r in (80,150,220): draw.ellipse((600-r,330-r*.5,600+r,330+r*.5),outline=(*muted,65),width=2)
        elif pattern == "diamond":
            for inset in range(0,460,38):
                draw.polygon([(600,65+inset),(1135-inset,330),(600,610-inset),(65+inset,330)],
                             outline=(*accent,70))
        elif pattern == "spiral":
            import math
            pts=[]
            for step in range(0,2200):
                angle=step/45
                radius=8+step*.22
                pts.append((600+int(radius*math.cos(angle)),330+int(radius*.55*math.sin(angle))))
            draw.line(pts,fill=(*accent,85),width=4)
        elif pattern == "starfield":
            for x in range(75,1150,90):
                for y in range(75,620,78):
                    size=2+((x*7+y*3)%7)
                    draw.ellipse((x-size,y-size,x+size,y+size),outline=(*accent,100),width=2)
        elif pattern == "chevrons":
            for y in range(100,610,58):
                pts=[]
                for x in range(40,1200,45):
                    pts.append((x,y+(24 if (x//45)%2 else 0)))
                draw.line(pts,fill=(*accent,70),width=4)
        elif pattern == "ribbons":
            import math
            for offset in range(-180,700,48):
                pts=[(x,offset+int(75*math.sin(x/95+offset/80))) for x in range(0,1200,8)]
                draw.line(pts,fill=(*accent,72),width=3)
        elif pattern == "sunburst":
            import math
            for angle in range(0,360,12):
                rad=math.radians(angle)
                draw.line((600,330,600+int(620*math.cos(rad)),330+int(310*math.sin(rad))),
                          fill=(*accent,65),width=3)
            draw.ellipse((500,230,700,430),outline=(*muted,90),width=4)
        elif pattern == "crosshatch":
            for offset in range(-900,1500,52):
                draw.line((offset,80,offset+520,600),fill=(*accent,62),width=2)
                draw.line((offset,600,offset+520,80),fill=(*muted,48),width=2)
        draw.rounded_rectangle((24,24,1176,651),radius=24,outline=(*accent,210),width=3)
        try:
            small=ImageFont.truetype("DejaVuSans.ttf",22)
            title=ImageFont.truetype("DejaVuSans-Bold.ttf",46)
            name_font=ImageFont.truetype("DejaVuSans-Bold.ttf",36)
            micro=ImageFont.truetype("DejaVuSans-Bold.ttf",17)
        except OSError:
            small=title=name_font=micro=ImageFont.load_default()
        def centered(text, y, font, fill):
            box=draw.textbbox((0,0),text,font=font)
            draw.text(((width-(box[2]-box[0]))/2,y),text,font=font,fill=fill)
        centered("VREEO.ID  /  COMMUNITY RECOGNITION",62,micro,accent)
        try:
            raw=await member.display_avatar.replace(size=256,static_format="png").read()
            avatar=ImageOps.fit(Image.open(io.BytesIO(raw)).convert("RGBA"),(150,150))
            mask=Image.new("L",(150,150),0); ImageDraw.Draw(mask).ellipse((0,0,149,149),fill=255)
            image.paste(avatar,(525,145),mask)
            draw=ImageDraw.Draw(image,"RGBA")
        except Exception as exc:
            print(f"Milestone avatar render failed user={member.id}: {type(exc).__name__}: {exc}")
        draw.ellipse((515,135,685,305),outline=(*accent,230),width=5)
        centered(f"@{member.name}"[:30],326,name_font,(248,247,243))
        centered(milestone.upper()[:38],385,title,accent)
        centered(metric,455,small,(235,236,241))
        copy_lines, line = [], ""
        for word in copy.split():
            candidate = f"{line} {word}".strip()
            if draw.textbbox((0,0),candidate,font=small)[2] <= 1000:
                line = candidate
            else:
                if line:
                    copy_lines.append(line)
                line = word
        if line:
            copy_lines.append(line)
        for index, copy_line in enumerate(copy_lines[:2]):
            centered(copy_line,515+index*27,small,(232,232,238))
        centered(label,610,micro,accent)
        output=io.BytesIO(); image.save(output,format="PNG",optimize=True); output.seek(0)
        return output

    async def _retry_announcements(self, guild: discord.Guild):
        rows = await self._select("community_milestone_history",
            f"?guild_id=eq.{guild.id}&announcement_sent=eq.false&order=achieved_at.asc&limit=25")
        cfg = await self._settings(str(guild.id))
        channel_id = cfg.get("announcement_channel_id")
        channel = guild.get_channel(int(channel_id)) if channel_id else None
        if not isinstance(channel, (discord.TextChannel, discord.Thread)):
            return
        for row in rows:
            user_id = str(row.get("user_id") or "0")
            member = guild.get_member(int(user_id)) if user_id != "0" else None
            template = (cfg.get("milestone_messages") or {}).get(str(row.get("milestone_key"))) or cfg.get("custom_message")
            if not template:
                template = "🏆 **{milestone} tercapai!**\\nSelamat {member}! Progress: **{progress}** dari **{target}**.\\nPeriode: {week}"
            template = _safe_custom_emojis(guild, template)
            if member:
                content = _render_message(template, member, str(row.get("milestone_name")),
                    int(row.get("target") or 0), int(row.get("progress") or 0), str(row.get("period_key")))
            else:
                content = template.replace("{member}", "server").replace("{member_name}", "server").replace("{milestone}", str(row.get("milestone_name"))).replace("{progress}", f"{int(row.get('progress') or 0):,}").replace("{target}", f"{int(row.get('target') or 0):,}").replace("{week}", str(row.get("period_key")))
            try:
                key = str(row.get("milestone_key") or "")
                target = int(row.get("target") or 0)
                progress = int(row.get("progress") or 0)
                file = None
                if member and (key.startswith("weekly_") or key in {
                    "consistency", "night_owl", "early_bird", "social_butterfly",
                    "comeback", "rising_star"
                }):
                    card = await self._build_weekly_card(
                        member, str(row.get("milestone_name")), progress, target)
                    file = discord.File(card, filename="weekly-milestone.png")
                elif member and key.startswith("og_months_"):
                    card = await self._build_og_tenure_card(member, str(row.get("milestone_name")), int(key.rsplit("_",1)[1]))
                    file = discord.File(card, filename="og-member-milestone.png")
                elif member and key == "founding_member":
                    card = await self._build_legacy_special_card(member, "Founding Member")
                    file = discord.File(card, filename="founding-member.png")
                elif member and key.startswith("activity_days_"):
                    card = await self._build_new_milestone_card(member, "activity",
                        str(row.get("milestone_name")), progress, target)
                    file = discord.File(card, filename="activity-milestone.png")
                elif member and key.startswith("voice_hours_"):
                    card = await self._build_new_milestone_card(member, "voice",
                        str(row.get("milestone_name")), progress, target)
                    file = discord.File(card, filename="voice-milestone.png")
                elif member and key.startswith("special_"):
                    reason = (row.get("metadata") or {}).get("reason")
                    card = await self._build_new_milestone_card(member, "special",
                        str(row.get("milestone_name")), progress, target, reason)
                    file = discord.File(card, filename="special-milestone.png")
                await channel.send(content, file=file,
                    allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))
                row["announcement_sent"] = True
                await self._upsert("community_milestone_history", [row],
                    "guild_id,user_id,milestone_key,period_key")
            except discord.HTTPException:
                break

    async def _snapshot_members(self, guild: discord.Guild, today: date):
        await self._upsert("community_member_snapshots", [{
            "guild_id": str(guild.id), "snapshot_day": today.isoformat(),
            "member_count": guild.member_count or len(guild.members),
        }], "guild_id,snapshot_day")

    @tasks.loop(minutes=1)
    async def _worker(self):
        try:
            await self._flush()
            today = datetime.now(WIB).date()
            if today.weekday() == 6:
                start, end = today - timedelta(days=6), today - timedelta(days=1)
            else:
                start, end = _period(today)
            for guild in self.bot.guilds:
                await self._ensure_milestone_roles(guild)
                await self._sync_existing_member_rewards(guild)
                await self._evaluate_tenure_milestones(guild)
                await self._evaluate_combined_role_rewards(guild)
                await self._heartbeat_voice_sessions(guild)
                await self._snapshot_members(guild, today)
                await self._retry_announcements(guild)
                last_voice_eval = self._last_voice_eval.get(guild.id)
                if not last_voice_eval or datetime.now(WIB) - last_voice_eval >= timedelta(minutes=5):
                    await self._evaluate_voice_milestones(guild)
                    self._last_voice_eval[guild.id] = datetime.now(WIB)
                activity_rows = await self._select(
                    "community_milestone_activity_daily",
                    f"?guild_id=eq.{guild.id}&day=gte.{start.isoformat()}&day=lte.{min(today, end).isoformat()}")
                member_totals = Counter()
                for row in activity_rows:
                    member_totals[str(row.get("user_id"))] += int(row.get("message_count") or 0)
                for user_id, current_total in member_totals.items():
                    marker = (str(guild.id), start.isoformat(), user_id)
                    if today.weekday() != 6 and self._last_evaluated.get(marker) == current_total:
                        continue
                    member = guild.get_member(int(user_id))
                    if member and not member.bot:
                        await self._evaluate_member(guild, member, today, start, end)
                        self._last_evaluated[marker] = current_total
                await self._evaluate_server(guild, today, start, end)
        except Exception as exc:
            print(f"Milestone worker error: {type(exc).__name__}: {exc}")

    @_worker.before_loop
    async def _before_worker(self):
        await self.bot.wait_until_ready()

    @app_commands.command(name="setup", description="Atur channel, role per tier Lifetime, target dan pesan milestone")
    @app_commands.default_permissions(administrator=True)
    async def setup(self, interaction: discord.Interaction,
                    announcement_channel: discord.TextChannel | None = None,
                    lifetime_initiate_role: discord.Role | None = None,
                    lifetime_contributor_role: discord.Role | None = None,
                    lifetime_achiever_role: discord.Role | None = None,
                    lifetime_veteran_role: discord.Role | None = None,
                    lifetime_champion_role: discord.Role | None = None,
                    staff_role: discord.Role | None = None,
                    lifetime_icon_role: discord.Role | None = None,
                    lifetime_legend_role: discord.Role | None = None,
                    lifetime_mythic_role: discord.Role | None = None,
                    moderator_role: discord.Role | None = None,
                    lifetime_eternal_role: discord.Role | None = None,
                    threshold: str | None = None,
                    threshold_value: app_commands.Range[int, 1, 10000000] | None = None,
                    custom_message: str | None = None):
        if not interaction.guild or not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message("Khusus administrator server.", ephemeral=True)
            return
        cfg = await self._settings(str(interaction.guild.id))
        payload = dict(cfg)
        if announcement_channel is not None:
            payload["announcement_channel_id"] = str(announcement_channel.id)
        tier_roles = {
            "lifetime_500": [lifetime_initiate_role],
            "lifetime_1000": [lifetime_contributor_role],
            "lifetime_2500": [lifetime_achiever_role],
            "lifetime_5000": [lifetime_veteran_role],
            "lifetime_10000": [lifetime_champion_role],
            "lifetime_25000": [lifetime_icon_role],
            "lifetime_50000": [lifetime_legend_role],
            "lifetime_500000": [lifetime_mythic_role],
            "lifetime_1000000": [lifetime_eternal_role],
        }
        selected_combined_roles = [role for role in (staff_role, moderator_role) if role is not None]
        if any(role is not None for roles in tier_roles.values() for role in roles) or selected_combined_roles:
            me = interaction.guild.me
            selected_roles = [role for roles in tier_roles.values() for role in roles if role is not None]
            selected_roles.extend(selected_combined_roles)
            if not me or not me.guild_permissions.manage_roles:
                await interaction.response.send_message("Vreeobot membutuhkan permission Manage Roles.", ephemeral=True)
                return
            invalid = [role.name for role in selected_roles if role >= me.top_role]
            if invalid:
                await interaction.response.send_message(
                    "Semua role reward harus berada di bawah role tertinggi Vreeobot: " + ", ".join(invalid),
                    ephemeral=True)
                return
            role_map = dict(payload.get("lifetime_role_ids") or {})
            for milestone_key, roles in tier_roles.items():
                supplied = [str(role.id) for role in roles if role is not None]
                if supplied:
                    role_map[milestone_key] = supplied
            payload["lifetime_role_ids"] = role_map
        if selected_combined_roles:
            combined_map = dict(payload.get("milestone_role_ids") or {})
            if staff_role is not None:
                combined_map["staff_role"] = [str(staff_role.id)]
            if moderator_role is not None:
                combined_map["moderator_role"] = [str(moderator_role.id)]
            payload["milestone_role_ids"] = combined_map
        if threshold is not None and threshold_value is not None:
            values = {**DEFAULT_SERVER_THRESHOLDS, **DEFAULT_THRESHOLDS,
                      **(payload.get("pending_thresholds") or payload.get("thresholds") or {})}
            values[threshold] = int(threshold_value)
            next_monday = datetime.now(WIB).date()
            next_monday = next_monday + timedelta(days=(7 - next_monday.weekday()))
            payload["pending_thresholds"] = values
            payload["thresholds_effective_week"] = next_monday.isoformat()
        elif threshold is not None or threshold_value is not None:
            await interaction.response.send_message("Isi threshold dan threshold_value bersamaan.", ephemeral=True)
            return
        if custom_message is not None:
            if len(custom_message) > 1800:
                await interaction.response.send_message("Custom message maksimal 1.800 karakter.", ephemeral=True)
                return
            emoji_ids = re.findall(r"<a?:[A-Za-z0-9_]+:(\d+)>", custom_message)
            missing = [emoji_id for emoji_id in emoji_ids if interaction.guild.get_emoji(int(emoji_id)) is None]
            if missing:
                await interaction.response.send_message("Custom emoji tidak ditemukan di server ini atau bot tidak dapat mengaksesnya.", ephemeral=True)
                return
            payload["custom_message"] = custom_message
        await self._upsert("community_milestone_settings", [payload], "guild_id")
        await interaction.response.send_message("Konfigurasi milestone berhasil disimpan.", ephemeral=True)

    @setup.autocomplete("threshold")
    async def threshold_autocomplete(self, interaction: discord.Interaction, current: str):
        return [c for c in CHOICES if current.casefold() in c.name.casefold() or current in c.value][:25]

    @app_commands.command(name="create-roles", description="Buat otomatis semua role Lifetime yang belum ada")
    @app_commands.default_permissions(administrator=True)
    async def create_roles(self, interaction: discord.Interaction):
        if not interaction.guild or not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message("Khusus administrator server.", ephemeral=True)
            return
        guild = interaction.guild
        me = guild.me
        if not me or not me.guild_permissions.manage_roles:
            await interaction.response.send_message("Vreeobot membutuhkan permission Manage Roles.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        cfg = await self._settings(str(guild.id))
        role_map = dict(cfg.get("lifetime_role_ids") or {})
        existing_by_name = {role.name.casefold(): role for role in guild.roles}
        created, reused, failed = [], [], []
        for count, tier_name in LIFETIME_STAR:
            key = f"lifetime_{count}"
            current_ids = role_map.get(key) or []
            if isinstance(current_ids, (str, int)):
                current_ids = [current_ids]
            valid_roles = [guild.get_role(int(role_id)) for role_id in current_ids]
            valid_roles = [role for role in valid_roles if role is not None]
            if valid_roles:
                continue
            role = existing_by_name.get(tier_name.casefold())
            if role is None:
                try:
                    role = await guild.create_role(
                        name=tier_name, mentionable=False, hoist=False,
                        reason="Create missing Vreeobot Lifetime milestone role")
                    created.append(tier_name)
                    existing_by_name[tier_name.casefold()] = role
                except discord.HTTPException as exc:
                    failed.append(f"{tier_name}: {type(exc).__name__}")
                    continue
            else:
                reused.append(tier_name)
            role_map[key] = [str(role.id)]
        cfg["lifetime_role_ids"] = role_map
        await self._upsert("community_milestone_settings", [cfg], "guild_id")
        lines = []
        if created:
            lines.append("Dibuat: " + ", ".join(created))
        if reused:
            lines.append("Role yang sudah ada dan dipakai: " + ", ".join(reused))
        if failed:
            lines.append("Gagal: " + "; ".join(failed))
        if not lines:
            lines.append("Semua role Lifetime sudah terkonfigurasi.")
        lines.append("Role Staff, Junior Moderator, dan Moderator tidak dibuat otomatis. Atur sendiri lewat /milestone setup.")
        await interaction.followup.send("\n".join(lines), ephemeral=True)

    @app_commands.command(name="special-award", description="Berikan Special Milestone secara manual")
    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(member="Member penerima", milestone_name="Nama penghargaan",
                           reason="Alasan atau deskripsi penghargaan")
    async def special_award(self, interaction: discord.Interaction,
                            member: discord.Member,
                            milestone_name: app_commands.Range[str, 3, 80],
                            reason: app_commands.Range[str, 3, 300]):
        if not interaction.guild or not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message("Khusus administrator server.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        safe_name = discord.utils.escape_markdown(milestone_name.strip())
        safe_reason = discord.utils.escape_markdown(reason.strip())
        key = f"special_{member.id}_{uuid4().hex[:12]}"
        await self._award(interaction.guild, member, key, safe_name, "manual", 1, 1,
                          {"reason": safe_reason, "awarded_by": str(interaction.user.id)})
        await interaction.followup.send(
            f"Special Milestone **{safe_name}** diberikan kepada {member.mention}.",
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @special_award.autocomplete("milestone_name")
    async def special_award_name_autocomplete(self, interaction: discord.Interaction, current: str):
        names = ("Founding Member",)
        query = current.casefold().strip()
        return [app_commands.Choice(name=name, value=name)
                for name in names if not query or query in name.casefold()]

    @app_commands.command(name="status", description="Lihat konfigurasi milestone")
    async def status(self, interaction: discord.Interaction):
        if not interaction.guild:
            return
        cfg = await self._settings(str(interaction.guild.id))
        channel = f"<#{cfg['announcement_channel_id']}>" if cfg.get("announcement_channel_id") else "Belum diatur"
        role_map = cfg.get("lifetime_role_ids") or {}
        role_labels = {
            "lifetime_500": "Initiate", "lifetime_1000": "Contributor",
            "lifetime_2500": "Achiever", "lifetime_5000": "Veteran",
            "lifetime_10000": "Champion", "lifetime_25000": "Icon",
            "lifetime_50000": "Legend",
            "lifetime_500000": "Mythic", "lifetime_1000000": "Eternal",
        }
        role_lines = []
        for key, label in role_labels.items():
            ids = role_map.get(key) or []
            if isinstance(ids, (str, int)):
                ids = [ids]
            role_lines.append(f"• {label}: " + (", ".join(f"<@&{rid}>" for rid in ids) if ids else "Belum diatur"))
        thresholds = {**DEFAULT_SERVER_THRESHOLDS, **DEFAULT_THRESHOLDS,
                      **(cfg.get("thresholds") or {})}
        text = "\n".join([f"Announcement: {channel}", "Lifetime roles:", *role_lines,
                             "Thresholds:", *[f"• {k}: {int(v):,}" for k, v in thresholds.items()]])
        if cfg.get("pending_thresholds"):
            text += "\nPerubahan berikutnya aktif: " + str(cfg.get("thresholds_effective_week"))
        embed = discord.Embed(title="Milestone Settings", color=discord.Color.gold())
        embed.add_field(name="Announcement Channel", value=channel, inline=False)
        combined_roles = cfg.get("milestone_role_ids") or {}
        staff_ids = combined_roles.get("staff_role") or []
        moderator_ids = combined_roles.get("moderator_role") or []
        if isinstance(staff_ids, (str, int)): staff_ids = [staff_ids]
        if isinstance(moderator_ids, (str, int)): moderator_ids = [moderator_ids]
        text += "\nCombined rewards:\n• Staff: " + (", ".join(f"<@&{rid}>" for rid in staff_ids) or "Belum diatur")
        text += "\n• Moderator: " + (", ".join(f"<@&{rid}>" for rid in moderator_ids) or "Belum diatur")
        embed.add_field(name="Lifetime & Combined Role Rewards", value=text[:4000] or "Belum diatur", inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="preview", description="Preview pesan milestone")
    async def preview(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        cfg = await self._settings(str(interaction.guild.id))
        template = cfg.get("custom_message") or "🏆 **{milestone} tercapai!**\nSelamat {member}! Progress: **{progress}** dari **{target}**.\nPeriode: {week}"
        template = _safe_custom_emojis(interaction.guild, template)
        await interaction.response.send_message(
            _render_message(template, interaction.user, "Community Star", 500, 500, _week_key(datetime.now(WIB).date())),
            ephemeral=True, allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))

    @app_commands.command(name="preview-card", description="Preview desain kartu Weekly atau Lifetime Milestone")
    @app_commands.describe(tier="Pilih tier kartu yang ingin dilihat")
    @app_commands.choices(tier=[
        app_commands.Choice(name="Weekly — Rising Spark", value="Rising Spark"),
        app_commands.Choice(name="Weekly — Active Star", value="Active Star"),
        app_commands.Choice(name="Weekly — Shining Star", value="Shining Star"),
        app_commands.Choice(name="Weekly — Elite Star", value="Elite Star"),
        app_commands.Choice(name="Weekly — Legendary Star", value="Legendary Star"),
        app_commands.Choice(name="Weekly — Supernova", value="Supernova"),
        app_commands.Choice(name="Weekly — Consistency Award", value="Consistency Award"),
        app_commands.Choice(name="Weekly — Night Owl", value="Night Owl"),
        app_commands.Choice(name="Weekly — Early Bird", value="Early Bird"),
        app_commands.Choice(name="Weekly — Social Butterfly", value="Social Butterfly"),
        app_commands.Choice(name="Weekly — Comeback Award", value="Comeback Award"),
        app_commands.Choice(name="Weekly — Rising Star", value="Rising Star"),
        app_commands.Choice(name="Lifetime Initiate", value="Lifetime Initiate"),
        app_commands.Choice(name="Lifetime Contributor", value="Lifetime Contributor"),
        app_commands.Choice(name="Lifetime Achiever", value="Lifetime Achiever"),
        app_commands.Choice(name="Lifetime Veteran", value="Lifetime Veteran"),
        app_commands.Choice(name="Lifetime Champion", value="Lifetime Champion"),
        app_commands.Choice(name="Lifetime Icon", value="Lifetime Icon"),
        app_commands.Choice(name="Lifetime Legend", value="Lifetime Legend"),
        app_commands.Choice(name="Lifetime Mythic", value="Lifetime Mythic"),
        app_commands.Choice(name="Lifetime Eternal", value="Lifetime Eternal"),
    ])
    async def preview_card(self, interaction: discord.Interaction, tier: str):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                "Command ini hanya bisa digunakan di dalam server.", ephemeral=True)
            return
        targets = {name: count for count, name in (*WEEKLY_STAR, *LIFETIME_STAR)}
        targets.update({
            "Consistency Award": 6, "Night Owl": 25, "Early Bird": 25,
            "Social Butterfly": 5, "Comeback Award": 50, "Rising Star": 50,
        })
        target = targets.get(tier)
        if target is None:
            await interaction.response.send_message("Tier kartu tidak valid.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            if tier in {name for _, name in WEEKLY_STAR} or tier in {
                "Consistency Award", "Night Owl", "Early Bird", "Social Butterfly",
                "Comeback Award", "Rising Star"
            }:
                card = await self._build_weekly_card(interaction.user, tier, target, target)
                filename = "weekly-milestone-preview.png"
            else:
                card = await self._build_lifetime_card(
                    interaction.user, tier, target, target, None)
                filename = "lifetime-milestone-preview.png"
            await interaction.followup.send(
                content=f"**Preview desain — {tier}**\\nContoh ini memakai avatar dan username lu. Tidak ada reward role yang diberikan.",
                file=discord.File(card, filename=filename),
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none())
        except Exception as exc:
            print(f"Milestone card preview failed guild={interaction.guild.id}: {type(exc).__name__}: {exc}")
            await interaction.followup.send(
                "Preview kartu gagal dibuat. Cek log bot untuk detailnya.", ephemeral=True)

    @app_commands.command(name="voice-check", description="Lihat total jam voice dan milestone berikutnya")
    async def voice_check(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("Command ini hanya bisa digunakan di server.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        totals = await self._voice_totals(interaction.guild)
        hours = totals.get(str(interaction.user.id), 0) // 3600
        tiers = (5, 25, 100, 250, 500)
        next_tier = next((target for target in tiers if hours < target), None)
        detail = (f"**Total:** {hours:,} jam\n**Berikutnya:** {next_tier:,} jam — kurang {next_tier-hours:,} jam"
                  if next_tier else f"**Total:** {hours:,} jam\n**Semua Voice Milestone tercapai**")
        await interaction.followup.send(detail, ephemeral=True)

    @app_commands.command(name="check", description="Lihat progress Weekly dan Lifetime milestone kamu")
    async def check(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("Command ini hanya bisa digunakan di dalam server.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        today = datetime.now(WIB).date()
        week_start = _activity_week_start(today)
        rows = await self._select("community_milestone_activity_daily", f"?guild_id=eq.{interaction.guild.id}&user_id=eq.{interaction.user.id}&order=day.asc&limit=10000")
        weekly_history = Counter()
        lifetime_total = 0
        for row in rows:
            count = int(row.get("message_count") or 0)
            if count > 0:
                activity_day = date.fromisoformat(str(row.get("day")))
                weekly_history[_activity_week_key(activity_day)] += count
                lifetime_total += count
        current_week = weekly_history.get(week_start.isoformat(), 0)
        cfg = await self._settings(str(interaction.guild.id))
        configured = cfg.get("thresholds") or {}
        effective = cfg.get("thresholds_effective_week")
        pending = cfg.get("pending_thresholds")
        if effective and pending and week_start >= date.fromisoformat(str(effective)):
            configured = pending
        weekly_tiers = tuple((int(configured.get(f"weekly_{n}", n)), name) for n, name in WEEKLY_STAR)
        lifetime_tiers = tuple((int(configured.get(f"lifetime_{n}", n)), name) for n, name in LIFETIME_STAR)
        def progress_line(tiers, value):
            achieved = [name for threshold, name in tiers if threshold > 0 and value >= threshold]
            next_tier = next(((threshold, name) for threshold, name in tiers if threshold > 0 and value < threshold), None)
            highest = achieved[-1] if achieved else "Belum mencapai tier"
            if next_tier:
                return f"**Tier:** {highest}\n**Progress:** {value:,} pesan\n**Berikutnya:** {next_tier[1]} — kurang **{next_tier[0]-value:,} pesan**"
            return f"**Tier:** {highest}\n**Progress:** {value:,} pesan\n**Berikutnya:** Tier maksimum tercapai"
        embed = discord.Embed(title="Milestone Progress", color=discord.Color.gold())
        embed.set_author(name=interaction.user.display_name, icon_url=interaction.user.display_avatar.url)
        embed.add_field(name="Weekly", value=progress_line(weekly_tiers, current_week), inline=False)
        embed.add_field(name="Lifetime", value=progress_line(lifetime_tiers, lifetime_total), inline=False)
        active_days = sum(1 for row in rows if int(row.get("message_count") or 0) > 0)
        activity_targets = (7, 30, 90, 180, 365)
        next_activity = next((target for target in activity_targets if active_days < target), None)
        activity_text = (f"**Total:** {active_days:,} hari aktif\n**Berikutnya:** {next_activity} hari — kurang {next_activity-active_days} hari"
                         if next_activity else f"**Total:** {active_days:,} hari aktif\n**Semua Activity Milestone tercapai**")
        embed.add_field(name="Activity", value=activity_text, inline=False)
        history_lines = []
        for week, count in sorted(weekly_history.items(), reverse=True)[:8]:
            start = date.fromisoformat(week)
            history_lines.append(f"• {start.strftime('%d %b %Y')} – {(start+timedelta(days=5)).strftime('%d %b')}: **{count:,} pesan**")
        embed.add_field(name="Riwayat Weekly (8 minggu terakhir)", value="\n".join(history_lines) or "Belum ada data aktivitas.", inline=False)
        await interaction.followup.send(embed=embed, ephemeral=True)

    members = app_commands.Group(name="members", description="Daftar member berdasarkan tier milestone")

    @members.command(name="list", description="Daftar member yang mencapai setiap tier milestone")
    async def members_list(self, interaction: discord.Interaction):
        if not interaction.guild:
            await interaction.response.send_message("Command ini hanya bisa digunakan di dalam server.", ephemeral=True)
            return
        await interaction.response.defer(thinking=True)
        rows = await self._select("community_milestone_activity_daily", f"?guild_id=eq.{interaction.guild.id}&order=day.asc&limit=10000")
        today = datetime.now(WIB).date()
        week_start = _activity_week_start(today)
        weekly_totals, lifetime_totals = Counter(), Counter()
        for row in rows:
            uid = str(row.get("user_id")); count = int(row.get("message_count") or 0)
            lifetime_totals[uid] += count
            if _activity_week_key(date.fromisoformat(str(row.get("day")))) == week_start.isoformat():
                weekly_totals[uid] += count
        cfg = await self._settings(str(interaction.guild.id))
        configured = cfg.get("thresholds") or {}
        effective = cfg.get("thresholds_effective_week")
        pending = cfg.get("pending_thresholds")
        if effective and pending and week_start >= date.fromisoformat(str(effective)):
            configured = pending
        blocks = []
        for label, tiers, totals, prefix in (("WEEKLY — MINGGU INI", WEEKLY_STAR, weekly_totals, "weekly"), ("LIFETIME — TOTAL", LIFETIME_STAR, lifetime_totals, "lifetime")):
            blocks.append(f"**{label}**")
            for threshold, name in tiers:
                target = int(configured.get(f"{prefix}_{threshold}", threshold))
                names = []
                for uid, total in totals.items():
                    member = interaction.guild.get_member(int(uid))
                    if member and not member.bot and target > 0 and total >= target:
                        names.append(discord.utils.escape_markdown(member.display_name))
                names.sort(key=str.casefold)
                header = f"**{name} ({target:,})**"
                if not names:
                    blocks.append(header + "\nBelum ada member")
                else:
                    segment = ""
                    for member_name in names:
                        candidate = (segment + ", " + member_name).strip(", ")
                        if len(candidate) > 1500 and segment:
                            blocks.append(header + "\n" + segment)
                            header = f"**{name} ({target:,}) — lanjut**"
                            segment = member_name
                        else:
                            segment = candidate
                    if segment:
                        blocks.append(header + "\n" + segment)
        pages, current = [], ""
        for block in blocks:
            if current and len(current)+len(block)+2 > 1800:
                pages.append(current); current = block
            else:
                current = (current+"\n\n"+block).strip()
        if current: pages.append(current)
        for index, page in enumerate(pages, 1):
            await interaction.followup.send(f"**Milestone Members — {index}/{len(pages)}**\n{page}", allowed_mentions=discord.AllowedMentions.none())
    @app_commands.command(name="history", description="Lihat riwayat milestone member")
    async def history(self, interaction: discord.Interaction, member: discord.Member | None = None):
        if not interaction.guild:
            return
        target = member or interaction.user
        rows = await self._select("community_milestone_history",
            f"?guild_id=eq.{interaction.guild.id}&user_id=eq.{target.id}&order=achieved_at.desc&limit=10")
        lines = [f"• **{r.get('milestone_name')}** — {r.get('period_key')}" for r in rows]
        await interaction.response.send_message("\n".join(lines) or "Belum ada riwayat.", ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(MilestoneGroup(bot))
