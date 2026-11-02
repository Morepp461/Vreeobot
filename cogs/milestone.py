from __future__ import annotations

import asyncio
import io
import re
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import discord
from discord import app_commands
from discord.ext import commands, tasks

import sheets
from PIL import Image, ImageDraw, ImageFont, ImageOps

WIB = ZoneInfo("Asia/Jakarta")
WEEKLY_STAR = ((20, "Rising Spark"), (50, "Active Star"), (100, "Shining Star"), (250, "Elite Star"), (500, "Legendary Star"), (750, "Supernova"))
LIFETIME_STAR = ((500, "Lifetime Initiate"), (1000, "Lifetime Contributor"), (2500, "Lifetime Achiever"), (5000, "Lifetime Veteran"), (10000, "Lifetime Champion"), (25000, "Lifetime Icon"), (50000, "Lifetime Legend"))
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
        super().__init__()
        self._worker.start()

    def cog_unload(self):
        self._worker.cancel()

    async def _select(self, table: str, query: str):
        rows = await asyncio.to_thread(sheets.supabase_select, table, query)
        return rows if isinstance(rows, list) else []

    async def _upsert(self, table: str, rows: list[dict], conflict: str):
        return await asyncio.to_thread(sheets.supabase_upsert, table, rows, conflict)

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
    async def on_member_join(self, member: discord.Member):
        if not member.bot:
            await self._member_event(member.guild.id, member.id, "join")

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        if not member.bot:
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
                    "community_member_activity_daily",
                    f"?guild_id=eq.{guild_id}&day=eq.{day}&user_id=eq.{user_id}&limit=1")
                row = rows[0] if rows else {}
                channels = Counter({str(k): int(v) for k, v in (row.get("channel_counts") or {}).items()})
                channels.update(channel_counts["channels"])
                hours = Counter({str(k): int(v) for k, v in (row.get("hour_counts") or {}).items()})
                hours.update(channel_counts["hours"])
                await self._upsert("community_member_activity_daily", [{
                    "guild_id": guild_id, "day": day, "user_id": user_id,
                    "message_count": int(row.get("message_count") or 0) + sum(channel_counts["channels"].values()),
                    "hour_counts": dict(hours), "channel_counts": dict(channels),
                }], "guild_id,day,user_id")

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
        if await self._history_exists(guild_id, user_id, key, period_key):
            return
        cfg = await self._settings(guild_id)
        reward_role_id = cfg.get("reward_role_id")
        minimum = int(cfg.get("reward_minimum") or 500)
        reward = False
        role_failure = None
        if key.startswith("lifetime_") and member and reward_role_id and progress >= minimum:
            role = guild.get_role(int(reward_role_id))
            me = guild.me
            if role is None:
                role_failure = f"Reward role ID {reward_role_id} tidak ditemukan."
            elif role in member.roles:
                reward = False
            elif not me or not me.guild_permissions.manage_roles:
                role_failure = "Bot tidak memiliki permission Manage Roles."
            elif role >= me.top_role:
                role_failure = "Posisi reward role sama/lebih tinggi dari role tertinggi bot."
            else:
                try:
                    await member.add_roles(role, reason=f"Lifetime milestone: {name}")
                    reward = True
                except discord.HTTPException as exc:
                    role_failure = f"Discord API {type(exc).__name__}: {str(exc)[:400]}"
            if role_failure:
                await self._notify_admin_role_failure(guild, member, name, str(reward_role_id), role_failure)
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
                    granted_role = guild.get_role(int(reward_role_id)) if reward and reward_role_id else None
                    card = await self._build_lifetime_card(member, name, progress, target,
                                                           granted_role.name if granted_role else None)
                    await channel.send(text, file=discord.File(card, filename="lifetime-achievement.png"),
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
        notice = (f"⚠️ Vreeobot: Lifetime reward role gagal diberikan\n"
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
        """Draw a restrained, tier-specific vector emblem; no external image assets."""
        palettes = [
            ((190, 196, 204), (91, 101, 113)),
            ((166, 203, 226), (73, 117, 145)),
            ((135, 190, 174), (63, 112, 96)),
            ((201, 157, 104), (126, 83, 48)),
            ((226, 190, 105), (145, 105, 43)),
            ((190, 174, 226), (105, 87, 151)),
            ((239, 207, 132), (157, 117, 49)),
        ]
        accent, shadow = palettes[max(0, min(tier, 6))]
        thin = 4
        if tier == 0:  # Spark
            draw.line((cx - 24, cy, cx + 24, cy), fill=accent, width=thin)
            draw.line((cx, cy - 24, cx, cy + 24), fill=accent, width=thin)
            draw.line((cx - 16, cy - 16, cx + 16, cy + 16), fill=shadow, width=3)
            draw.line((cx - 16, cy + 16, cx + 16, cy - 16), fill=shadow, width=3)
            draw.ellipse((cx - 6, cy - 6, cx + 6, cy + 6), fill=accent)
        elif tier == 1:  # Star
            points = []
            import math
            for i in range(10):
                angle = -math.pi / 2 + i * math.pi / 5
                radius = 31 if i % 2 == 0 else 14
                points.append((cx + int(math.cos(angle) * radius),
                               cy + int(math.sin(angle) * radius)))
            draw.line(points + [points[0]], fill=accent, width=thin, joint="curve")
            draw.ellipse((cx - 4, cy - 4, cx + 4, cy + 4), fill=accent)
        elif tier == 2:  # Shield
            points = [(cx - 29, cy - 27), (cx + 29, cy - 27),
                      (cx + 25, cy + 10), (cx, cy + 34),
                      (cx - 25, cy + 10), (cx - 29, cy - 27)]
            draw.line(points, fill=accent, width=5, joint="curve")
            draw.line((cx - 13, cy, cx - 2, cy + 12, cx + 16, cy - 10),
                      fill=accent, width=4, joint="curve")
        elif tier == 3:  # Laurel
            import math
            for side in (-1, 1):
                for i in range(5):
                    y = cy - 24 + i * 12
                    x = cx + side * (18 + i * 2)
                    draw.ellipse((x - 8, y - 5, x + 8, y + 5),
                                 outline=accent, width=3)
                draw.arc((cx - 38, cy - 34, cx + 38, cy + 42),
                         205 if side == -1 else 335,
                         315 if side == -1 else 65, fill=shadow, width=3)
            draw.line((cx, cy - 12, cx, cy + 25), fill=accent, width=3)
        elif tier == 4:  # Trophy
            draw.arc((cx - 23, cy - 25, cx + 23, cy + 17),
                     0, 180, fill=accent, width=5)
            draw.line((cx - 23, cy - 4, cx - 23, cy + 9,
                       cx + 23, cy + 9, cx + 23, cy - 4),
                      fill=accent, width=5, joint="curve")
            draw.arc((cx - 39, cy - 20, cx - 12, cy + 10),
                     270, 90, fill=accent, width=4)
            draw.arc((cx + 12, cy - 20, cx + 39, cy + 10),
                     90, 270, fill=accent, width=4)
            draw.line((cx, cy + 10, cx, cy + 28), fill=accent, width=5)
            draw.line((cx - 18, cy + 30, cx + 18, cy + 30), fill=accent, width=5)
            draw.line((cx - 12, cy + 22, cx + 12, cy + 22), fill=shadow, width=3)
        elif tier == 5:  # Celestial icon
            import math
            for radius in (15, 29, 40):
                draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius),
                             outline=shadow if radius != 29 else accent, width=2)
            for i in range(8):
                angle = i * math.pi / 4
                x1, y1 = cx + int(math.cos(angle) * 17), cy + int(math.sin(angle) * 17)
                x2, y2 = cx + int(math.cos(angle) * 38), cy + int(math.sin(angle) * 38)
                draw.line((x1, y1, x2, y2), fill=accent, width=3)
            draw.ellipse((cx - 6, cy - 6, cx + 6, cy + 6), fill=accent)
        else:  # Crown — most elaborate, still restrained
            crown = [(cx - 37, cy + 20), (cx - 31, cy - 20),
                     (cx - 12, cy - 4), (cx, cy - 31),
                     (cx + 12, cy - 4), (cx + 31, cy - 20),
                     (cx + 37, cy + 20), (cx - 37, cy + 20)]
            draw.line(crown, fill=accent, width=5, joint="curve")
            draw.line((cx - 32, cy + 29, cx + 32, cy + 29), fill=accent, width=5)
            for x in (cx - 31, cx, cx + 31):
                draw.ellipse((x - 4, cy - 35 if x == cx else cy - 24,
                              x + 4, cy - 27 if x == cx else cy - 16), fill=accent)
            draw.rectangle((cx - 24, cy + 3, cx + 24, cy + 11),
                           outline=shadow, width=2)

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
        }
        tier = tier_by_name.get(milestone, 0)
        # Each tier has its own deep background, not merely a different accent.
        palettes = [
            ((22, 29, 39), (190, 201, 215), (91, 108, 128)),       # graphite / silver
            ((13, 29, 49), (139, 190, 232), (48, 104, 151)),       # midnight navy / blue
            ((15, 39, 34), (133, 207, 174), (48, 119, 91)),        # forest / emerald
            ((34, 22, 48), (196, 160, 231), (112, 76, 151)),       # aubergine / violet
            ((43, 32, 19), (236, 198, 116), (151, 105, 43)),       # bronze / gold
            ((20, 22, 55), (190, 180, 255), (91, 83, 174)),        # cosmic indigo
            ((30, 17, 24), (242, 190, 164), (161, 70, 83)),        # obsidian / crimson
        ]
        background, accent, shadow = palettes[tier]
        image = Image.new("RGB", (width, height), background)
        draw = ImageDraw.Draw(image)

        # Subtle tier-tinted architectural texture: restrained diagonal lines,
        # fine grid, and layered corner geometry. Keep the center quiet for the avatar.
        for offset in range(-height, width, 42):
            draw.line((offset, 0, offset + height, height),
                      fill=tuple(max(0, int(c * 0.16)) for c in accent), width=1)
        for x in range(70, width, 90):
            draw.line((x, 105, x, 570),
                      fill=tuple(max(0, int(c * 0.075)) for c in accent), width=1)
        for y in range(110, 571, 72):
            draw.line((70, y, 1130, y),
                      fill=tuple(max(0, int(c * 0.075)) for c in accent), width=1)

        # A distinct tier treatment through frame weight and ornament density.
        draw.rounded_rectangle((22, 22, 1178, 653), radius=22,
                               outline=shadow, width=3 if tier >= 4 else 2)
        draw.rounded_rectangle((34, 34, 1166, 641), radius=17,
                               outline=tuple(int(c * 0.42) for c in accent), width=1)
        draw.line((86, 91, 1114, 91), fill=shadow, width=2)
        draw.line((86, 584, 1114, 584), fill=shadow, width=2)

        # Progressively richer corner insignia; never add visual noise to the focal area.
        corner_levels = tier + 1
        for level in range(corner_levels):
            inset = 48 + level * 10
            length = 22 if tier < 3 else 30
            width_line = 2 if tier < 4 else 3
            draw.line((inset, 48, inset + length, 48), fill=accent, width=width_line)
            draw.line((48, inset, 48, inset + length), fill=accent, width=width_line)
            draw.line((width - inset - length, height - 48,
                       width - inset, height - 48), fill=accent, width=width_line)
            draw.line((width - 48, height - inset - length,
                       width - 48, height - inset), fill=accent, width=width_line)

        try:
            regular = ImageFont.truetype("DejaVuSans.ttf", 27)
            bold = ImageFont.truetype("DejaVuSans-Bold.ttf", 39)
            hero = ImageFont.truetype("DejaVuSans-Bold.ttf", 49)
            small = ImageFont.truetype("DejaVuSans.ttf", 20)
            micro = ImageFont.truetype("DejaVuSans-Bold.ttf", 16)
        except OSError:
            regular = bold = hero = small = micro = ImageFont.load_default()

        def centered(label, y, font, fill):
            bounds = draw.textbbox((0, 0), label, font=font)
            draw.text(((width - (bounds[2] - bounds[0])) / 2, y),
                      label, font=font, fill=fill)

        # Brand and tier emblem
        centered("Vreeo.Id  /  COMMUNITY ACHIEVEMENT", 52, small, accent)
        self._draw_lifetime_emblem(draw, tier, width // 2, 153)

        # Avatar remains the primary focal point.
        try:
            raw = await member.display_avatar.replace(size=256, static_format="png").read()
            avatar = Image.open(io.BytesIO(raw)).convert("RGBA")
            avatar = ImageOps.fit(avatar, (176, 176))
            mask = Image.new("L", (176, 176), 0)
            ImageDraw.Draw(mask).ellipse((0, 0, 175, 175), fill=255)
            image.paste(avatar, (512, 205), mask)
        except Exception as exc:
            print(f"Milestone avatar render failed user={member.id}: {exc}")
        draw.ellipse((502, 195, 698, 391), outline=accent, width=6 if tier >= 5 else 5)
        draw.ellipse((494, 187, 706, 399), outline=shadow, width=3 if tier >= 4 else 2)

        # Discord account username, deliberately not server nickname/display_name.
        username = f"@{member.name}"[:32]
        centered(username, 410, hero, (247, 246, 242))
        centered(milestone.upper(), 474, bold, accent)
        centered(f"{progress:,} / {target:,} MESSAGES", 530, regular, (220, 222, 229))
        if reward_role_name:
            centered(f"REWARD ROLE UNLOCKED: {reward_role_name[:32]}", 596, small, accent)
        else:
            centered("RECOGNIZED FOR YOUR CONTRIBUTION", 596, small, (174, 180, 193))

        # Higher tiers receive a restrained prestige marker count.
        for index in range(tier + 1):
            x = width // 2 - (tier * 13) + index * 26
            draw.ellipse((x - 3, 630, x + 3, 636), fill=accent)

        output = io.BytesIO()
        image.save(output, format="PNG", optimize=True)
        output.seek(0)
        return output

    async def _member_metrics(self, guild_id: str, user_id: str, start: date, end: date):
        rows = await self._select(
            "community_member_activity_daily",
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
        all_rows = await self._select("community_member_activity_daily",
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
                "community_member_activity_daily",
                f"?guild_id=eq.{guild.id}&day=gte.{week_start.isoformat()}&day=lte.{min(day, week_end).isoformat()}")
            previous_rows = await self._select(
                "community_member_activity_daily",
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
                await channel.send(content, allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))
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
                await self._snapshot_members(guild, today)
                await self._retry_announcements(guild)
                activity_rows = await self._select(
                    "community_member_activity_daily",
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

    @app_commands.command(name="setup", description="Atur channel, reward role, target dan pesan milestone")
    @app_commands.default_permissions(administrator=True)
    async def setup(self, interaction: discord.Interaction,
                    announcement_channel: discord.TextChannel | None = None,
                    reward_role: discord.Role | None = None,
                    reward_minimum: app_commands.Range[int, 1, 1000000] | None = None,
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
        if reward_role is not None:
            if interaction.guild.me and reward_role >= interaction.guild.me.top_role:
                await interaction.response.send_message("Role reward harus berada di bawah role tertinggi bot.", ephemeral=True)
                return
            payload["reward_role_id"] = str(reward_role.id)
        if reward_minimum is not None:
            payload["reward_minimum"] = int(reward_minimum)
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

    @app_commands.command(name="status", description="Lihat konfigurasi milestone")
    async def status(self, interaction: discord.Interaction):
        if not interaction.guild:
            return
        cfg = await self._settings(str(interaction.guild.id))
        channel = f"<#{cfg['announcement_channel_id']}>" if cfg.get("announcement_channel_id") else "Belum diatur"
        role = f"<@&{cfg['reward_role_id']}>" if cfg.get("reward_role_id") else "Belum diatur"
        thresholds = {**DEFAULT_SERVER_THRESHOLDS, **DEFAULT_THRESHOLDS,
                      **(cfg.get("thresholds") or {})}
        text = "\n".join(f"• {k}: {int(v):,}" for k, v in thresholds.items())
        if cfg.get("pending_thresholds"):
            text += "\nPerubahan berikutnya aktif: " + str(cfg.get("thresholds_effective_week"))
        embed = discord.Embed(title="Milestone Settings", color=discord.Color.gold())
        embed.add_field(name="Announcement Channel", value=channel, inline=False)
        embed.add_field(name="Reward Role", value=role, inline=True)
        embed.add_field(name="Minimum Reward", value=f"{int(cfg.get('reward_minimum') or 500):,} pesan", inline=True)
        embed.add_field(name="Member Milestones", value=text or "Default", inline=False)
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

    @app_commands.command(name="preview-card", description="Preview desain kartu Lifetime Community Star")
    @app_commands.describe(tier="Pilih tier kartu yang ingin dilihat")
    @app_commands.choices(tier=[
        app_commands.Choice(name="Lifetime Initiate", value="Lifetime Initiate"),
        app_commands.Choice(name="Lifetime Contributor", value="Lifetime Contributor"),
        app_commands.Choice(name="Lifetime Achiever", value="Lifetime Achiever"),
        app_commands.Choice(name="Lifetime Veteran", value="Lifetime Veteran"),
        app_commands.Choice(name="Lifetime Champion", value="Lifetime Champion"),
        app_commands.Choice(name="Lifetime Icon", value="Lifetime Icon"),
        app_commands.Choice(name="Lifetime Legend", value="Lifetime Legend"),
    ])
    async def preview_card(self, interaction: discord.Interaction, tier: str):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                "Command ini hanya bisa digunakan di dalam server.", ephemeral=True)
            return
        targets = {name: count for count, name in LIFETIME_STAR}
        target = targets.get(tier)
        if target is None:
            await interaction.response.send_message("Tier kartu tidak valid.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            card = await self._build_lifetime_card(
                interaction.user, tier, target, target, None)
            await interaction.followup.send(
                content=f"**Preview desain — {tier}**\\nContoh ini memakai avatar dan username lu. Tidak ada reward role yang diberikan.",
                file=discord.File(card, filename="community-star-preview.png"),
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none())
        except Exception as exc:
            print(f"Milestone card preview failed guild={interaction.guild.id}: {type(exc).__name__}: {exc}")
            await interaction.followup.send(
                "Preview kartu gagal dibuat. Cek log bot untuk detailnya.", ephemeral=True)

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
