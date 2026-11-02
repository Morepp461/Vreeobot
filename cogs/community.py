from __future__ import annotations

import asyncio
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import discord
from discord import app_commands
from discord.ext import commands, tasks

from admin_checks import require_admin

import sheets

WIB = ZoneInfo("Asia/Jakarta")
MAX_WIKI_CONTENT = 4000
MAX_WIKI_RESULTS = 10


def _slugify(value: str) -> str:
    value = re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-")
    return value[:80] or "entry"


def _gid(interaction: discord.Interaction) -> str:
    return str(interaction.guild_id)


async def _wiki_rows(guild_id: str, limit: int = 100) -> list[dict]:
    rows = await asyncio.to_thread(
        sheets.supabase_select,
        "community_wiki",
        f"?guild_id=eq.{guild_id}&order=updated_at.desc&limit={limit}",
    )
    return rows if isinstance(rows, list) else []


async def _find_wiki(guild_id: str, slug: str) -> dict | None:
    rows = await asyncio.to_thread(
        sheets.supabase_select,
        "community_wiki",
        f"?guild_id=eq.{guild_id}&slug=eq.{slug}&limit=1",
    )
    return rows[0] if isinstance(rows, list) and rows else None


def _tags(raw: str) -> list[str]:
    return [x.strip().casefold() for x in raw.split(",") if x.strip()][:10]


def _wiki_embed(row: dict) -> discord.Embed:
    embed = discord.Embed(
        title=str(row.get("title") or "Wiki"),
        description=str(row.get("content") or ""),
        color=discord.Color.blurple(),
    )
    embed.add_field(name="Kategori", value=str(row.get("category") or "General"), inline=True)
    embed.add_field(name="Slug", value=f"`{row.get('slug', '')}`", inline=True)
    if row.get("tags"):
        embed.add_field(name="Tags", value=", ".join(f"`{x}`" for x in row["tags"]), inline=False)
    return embed


class WikiGroup(commands.GroupCog, name="wiki"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        super().__init__()

    @app_commands.command(name="add", description="Tambah artikel ke Server Wiki")
    @require_admin(manage_guild=True)
    async def add(self, interaction: discord.Interaction, title: str, content: str, category: str = "General", tags: str = ""):
        if len(title.strip()) < 2 or len(content.strip()) < 2:
            await interaction.response.send_message("Judul dan isi terlalu pendek.", ephemeral=True)
            return
        if len(content) > MAX_WIKI_CONTENT:
            await interaction.response.send_message(f"Isi maksimal {MAX_WIKI_CONTENT} karakter.", ephemeral=True)
            return
        guild_id = _gid(interaction)
        slug = _slugify(title)
        if await _find_wiki(guild_id, slug):
            await interaction.response.send_message(f"Slug `{slug}` sudah ada. Pakai judul lain.", ephemeral=True)
            return
        ok = await asyncio.to_thread(
            sheets.supabase_upsert,
            "community_wiki",
            [{
                "guild_id": guild_id, "slug": slug, "title": title.strip(), "content": content.strip(),
                "category": category.strip()[:80] or "General", "tags": _tags(tags),
                "created_by": str(interaction.user.id), "updated_by": str(interaction.user.id),
            }],
            "guild_id,slug",
        )
        await interaction.response.send_message(f"Wiki `{slug}` {'berhasil dibuat' if ok else 'gagal disimpan'}.", ephemeral=True)

    @app_commands.command(name="edit", description="Edit artikel Server Wiki")
    @require_admin(manage_guild=True)
    async def edit(self, interaction: discord.Interaction, slug: str, content: str, category: str = "General", tags: str = ""):
        if len(content) > MAX_WIKI_CONTENT:
            await interaction.response.send_message(f"Isi maksimal {MAX_WIKI_CONTENT} karakter.", ephemeral=True)
            return
        guild_id = _gid(interaction)
        row = await _find_wiki(guild_id, _slugify(slug))
        if not row:
            await interaction.response.send_message("Artikel gak ketemu.", ephemeral=True)
            return
        ok = await asyncio.to_thread(
            sheets.supabase_upsert,
            "community_wiki",
            [{
                "guild_id": guild_id, "slug": row["slug"], "title": row["title"], "content": content.strip(),
                "category": category.strip()[:80] or "General", "tags": _tags(tags),
                "created_by": row.get("created_by") or str(interaction.user.id), "updated_by": str(interaction.user.id),
            }],
            "guild_id,slug",
        )
        await interaction.response.send_message("Artikel di-update." if ok else "Gagal update artikel.", ephemeral=True)

    @app_commands.command(name="delete", description="Hapus artikel Server Wiki")
    @require_admin(manage_guild=True)
    async def delete(self, interaction: discord.Interaction, slug: str):
        guild_id = _gid(interaction)
        slug = _slugify(slug)
        if not await _find_wiki(guild_id, slug):
            await interaction.response.send_message("Artikel gak ketemu.", ephemeral=True)
            return
        ok = await asyncio.to_thread(
            sheets.supabase_delete,
            "community_wiki",
            f"?guild_id=eq.{guild_id}&slug=eq.{slug}",
        )
        await interaction.response.send_message("Artikel dihapus." if ok else "Gagal menghapus artikel.", ephemeral=True)

    @app_commands.command(name="view", description="Baca artikel Server Wiki")
    async def view(self, interaction: discord.Interaction, slug: str):
        row = await _find_wiki(_gid(interaction), _slugify(slug))
        await interaction.response.send_message(embed=_wiki_embed(row)) if row else await interaction.response.send_message("Artikel gak ketemu.", ephemeral=True)

    @app_commands.command(name="search", description="Cari artikel Server Wiki")
    async def search(self, interaction: discord.Interaction, query: str):
        q = query.strip().casefold()
        rows = await _wiki_rows(_gid(interaction))
        matches = [r for r in rows if q in str(r.get("title","")).casefold() or q in str(r.get("content","")).casefold() or q in str(r.get("category","")).casefold() or any(q in str(t).casefold() for t in (r.get("tags") or []))][:MAX_WIKI_RESULTS]
        if not matches:
            await interaction.response.send_message("Gak ada artikel yang cocok.", ephemeral=True)
            return
        embed = discord.Embed(title="Server Wiki", color=discord.Color.blurple())
        embed.description = "\n".join(f"• `{r['slug']}` — **{r['title']}** · {r.get('category','General')}" for r in matches)
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="list", description="Lihat daftar artikel Server Wiki")
    async def list_entries(self, interaction: discord.Interaction):
        rows = await _wiki_rows(_gid(interaction), 25)
        if not rows:
            await interaction.response.send_message("Wiki masih kosong.", ephemeral=True)
            return
        embed = discord.Embed(title="Server Wiki", color=discord.Color.blurple())
        embed.description = "\n".join(f"• `{r['slug']}` — **{r['title']}** · {r.get('category','General')}" for r in rows)
        await interaction.response.send_message(embed=embed)


class ActivityGroup(commands.GroupCog, name="activity"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._pending = defaultdict(lambda: {"messages": 0, "users": Counter(), "channels": Counter()})
        self._loaded_days: set[tuple[str, str]] = set()
        self._daily_state: dict[tuple[str, str], dict] = {}
        self._flush_lock = asyncio.Lock()
        super().__init__()
        self._digest_loop.start()

    def cog_unload(self):
        self._digest_loop.cancel()

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if not message.guild or message.author.bot:
            return
        key = (str(message.guild.id), datetime.now(WIB).date().isoformat())
        b = self._pending[key]
        b["messages"] += 1
        b["users"][str(message.author.id)] += 1
        b["channels"][str(message.channel.id)] += 1
        if sum(x["messages"] for x in self._pending.values()) >= 100:
            asyncio.create_task(self._flush_pending())

    async def _flush_pending(self):
        async with self._flush_lock:
            if not self._pending:
                return
            pending, self._pending = self._pending, defaultdict(lambda: {"messages": 0, "users": Counter(), "channels": Counter()})
            for (guild_id, day), bucket in pending.items():
                key = (guild_id, day)
                if key not in self._loaded_days:
                    rows = await asyncio.to_thread(
                        sheets.supabase_select,
                        "community_activity_daily",
                        f"?guild_id=eq.{guild_id}&day=eq.{day}&limit=1",
                    )
                    existing = rows[0] if isinstance(rows, list) and rows else {}
                    self._daily_state[key] = {
                        "message_count": int(existing.get("message_count") or 0),
                        "user_counts": Counter(
                            {str(k): int(v) for k, v in (existing.get("user_counts") or {}).items()}
                        ),
                        "channel_counts": Counter(
                            {str(k): int(v) for k, v in (existing.get("channel_counts") or {}).items()}
                        ),
                    }
                    self._loaded_days.add(key)

                state = self._daily_state[key]
                state["message_count"] += bucket["messages"]
                state["user_counts"].update(bucket["users"])
                state["channel_counts"].update(bucket["channels"])

                await asyncio.to_thread(
                    sheets.supabase_upsert,
                    "community_activity_daily",
                    [{
                        "guild_id": guild_id,
                        "day": day,
                        "message_count": state["message_count"],
                        "user_counts": dict(state["user_counts"]),
                        "channel_counts": dict(state["channel_counts"]),
                    }],
                    "guild_id,day",
                )

    async def _build_digest(self, guild_id: str, days: int = 7) -> discord.Embed:
        # Digest always covers the most recently completed Monday-Saturday period (WIB).
        today = datetime.now(WIB).date()
        this_monday = today - timedelta(days=today.weekday())
        period_monday = this_monday if today.weekday() == 6 else this_monday - timedelta(days=7)
        start_day = period_monday
        end_day = period_monday + timedelta(days=5)
        previous_end = start_day - timedelta(days=1)
        previous_start = previous_end - timedelta(days=5)

        async def load_period(start, end):
            rows = await asyncio.to_thread(
                sheets.supabase_select,
                "community_activity_daily",
                f"?guild_id=eq.{guild_id}&day=gte.{start.isoformat()}&day=lte.{end.isoformat()}&order=day.asc",
            )
            rows = rows if isinstance(rows, list) else []
            total, users, channels, daily = 0, Counter(), Counter(), Counter()
            for row in rows:
                count = int(row.get("message_count") or 0)
                total += count
                daily[str(row.get("day"))] += count
                users.update({str(k): int(v) for k, v in (row.get("user_counts") or {}).items()})
                channels.update({str(k): int(v) for k, v in (row.get("channel_counts") or {}).items()})
            return total, users, channels, daily

        total, users, channels, daily = await load_period(start_day, end_day)
        previous_total, _, _, _ = await load_period(previous_start, previous_end)
        guild = self.bot.get_guild(int(guild_id))
        eligible = []
        cutoff = datetime.combine(end_day, datetime.max.time(), tzinfo=WIB) - timedelta(days=7)
        if guild:
            try:
                await guild.chunk(cache=True)
            except (discord.HTTPException, discord.Forbidden):
                pass
            for member in guild.members:
                if member.bot or not member.joined_at:
                    continue
                joined = member.joined_at
                if joined.tzinfo is None:
                    joined = joined.replace(tzinfo=WIB)
                else:
                    joined = joined.astimezone(WIB)
                if joined <= cutoff:
                    eligible.append(member)

        historical_rows = await asyncio.to_thread(
            sheets.supabase_select,
            "community_activity_daily",
            f"?guild_id=eq.{guild_id}&order=message_count.desc&limit=1",
        )
        historical_peak = historical_rows[0] if isinstance(historical_rows, list) and historical_rows else {}
        historical_peak_count = int(historical_peak.get("message_count") or 0)
        historical_peak_day = str(historical_peak.get("day") or "")

        inactive = sorted(
            eligible,
            key=lambda member: (
                users.get(str(member.id), 0),
                member.joined_at or datetime.max.replace(tzinfo=WIB),
                member.id,
            ),
        )[:5]

        embed = discord.Embed(
            title="VREEOBOT | WEEKLY SERVER DIGEST",
            description=f"Periode {start_day.strftime('%d %b')} – {end_day.strftime('%d %b %Y')} (Senin–Sabtu, WIB)",
            color=discord.Color.gold(),
        )
        embed.add_field(name="Total Messages", value=f"**{total:,}**", inline=True)
        embed.add_field(name="Active Members", value=f"**{len(users):,}**", inline=True)
        new_members = sum(
            1 for member in (guild.members if guild else [])
            if member.joined_at and start_day <= member.joined_at.astimezone(WIB).date() <= end_day
        )
        embed.add_field(name="New Members", value=f"**{new_members:,}**", inline=True)
        embed.add_field(
            name="Top 5 Most Active Members",
            value="\n".join(f"{i}. <@{uid}> — {count:,} pesan" for i, (uid, count) in enumerate(users.most_common(5), 1)) or "Belum ada data",
            inline=False,
        )
        embed.add_field(
            name="Top 5 Inactive Members",
            value="\n".join(f"{i}. ||{member.mention}|| — {users.get(str(member.id), 0):,} pesan" for i, member in enumerate(inactive, 1)) or "Tidak ada anggota yang memenuhi syarat",
            inline=False,
        )
        highlights = []
        if daily:
            peak_day, peak_day_count = max(daily.items(), key=lambda item: item[1])
            peak_date = datetime.fromisoformat(peak_day).date()
            highlights.append(f"**Hari tersibuk:** {peak_date.strftime('%A, %d %b')} — {peak_day_count:,} pesan")
        if channels:
            channel_id, channel_count = channels.most_common(1)[0]
            highlights.append(f"**Channel teraktif:** <#{channel_id}> — {channel_count:,} pesan")
        if users:
            top_uid, top_count = users.most_common(1)[0]
            highlights.append(f"**Member paling berkontribusi:** <@{top_uid}> — {top_count:,} pesan")
            achievers = sum(1 for count in users.values() if count >= 100)
            if achievers:
                highlights.append(f"**Pencapaian:** {achievers} member mencapai 100+ pesan minggu ini")
        milestones = [n for n in (100, 250, 500, 1000, 2500, 5000, 10000) if total >= n]
        if milestones:
            highlights.append(f"**Milestone aktivitas:** {max(milestones):,} pesan dalam satu minggu")
        if daily:
            current_peak = max(daily.values())
            if current_peak > historical_peak_count or (current_peak == historical_peak_count and historical_peak_day in daily):
                highlights.append(f"**Rekor:** {current_peak:,} pesan dalam sehari (rekor tertinggi tercatat)")
            previous_daily_avg = previous_total / 6
            spikes = [(day, count) for day, count in daily.items()
                      if count >= 20 and previous_daily_avg > 0 and count >= previous_daily_avg * 1.5]
            if spikes:
                spike_day, spike_count = max(spikes, key=lambda item: item[1])
                highlights.append(
                    f"**Lonjakan aktivitas:** { {'Monday': 'Senin', 'Tuesday': 'Selasa', 'Wednesday': 'Rabu', 'Thursday': 'Kamis', 'Friday': 'Jumat', 'Saturday': 'Sabtu', 'Sunday': 'Minggu'}[datetime.fromisoformat(spike_day).strftime('%A')] } "
                    f"mencapai {spike_count:,} pesan (≥50% di atas rata-rata minggu sebelumnya)"
                )
        embed.add_field(
            name="Weekly Highlights",
            value="\n".join(highlights) if highlights else "Belum ada milestone atau highlight yang bisa diverifikasi dari data.",
            inline=False,
        )
        delta = total - previous_total
        if previous_total:
            percent = (delta / previous_total) * 100
            comparison = f"{'+' if delta >= 0 else ''}{delta:,} pesan ({percent:+.1f}%) dibanding minggu sebelumnya"
        else:
            comparison = "Belum ada data pembanding minggu sebelumnya"
        milestone_rows = await asyncio.to_thread(
            sheets.supabase_select,
            "community_milestone_history",
            f"?guild_id=eq.{guild_id}&period_key=eq.{start_day.isoformat()}&order=achieved_at.asc&limit=30",
        )
        milestone_rows = milestone_rows if isinstance(milestone_rows, list) else []
        achievement_lines = []
        for item in milestone_rows:
            uid = str(item.get("user_id") or "0")
            if uid == "0":
                achievement_lines.append(f"🏆 **{item.get('milestone_name', 'Server milestone')}**")
            else:
                achievement_lines.append(f"• <@{uid}> — **{item.get('milestone_name', 'Achievement')}**")
        if achievement_lines:
            achievement_text = "\n".join(achievement_lines[:15])
            embed.add_field(name="Milestones & Member Achievements",
                            value=achievement_text[:1024], inline=False)

        record_rows = await asyncio.to_thread(
            sheets.supabase_select,
            "community_records",
            f"?guild_id=eq.{guild_id}&order=record_value.desc&limit=6",
        )
        record_rows = record_rows if isinstance(record_rows, list) else []
        record_labels = {
            "highest_daily_messages": "Pesan terbanyak dalam sehari",
            "highest_weekly_messages": "Pesan terbanyak dalam seminggu",
            "most_active_channel": "Channel paling aktif",
            "most_active_member_weekly": "Member paling aktif dalam seminggu",
            "longest_active_streak": "Streak aktif terpanjang",
        }
        record_lines = []
        for item in record_rows:
            key = str(item.get("record_key") or "")
            label = record_labels.get(key)
            if not label:
                continue
            value = int(item.get("record_value") or 0)
            holder = str(item.get("holder_id") or "")
            suffix = f" — <#{holder}>" if key == "most_active_channel" and holder else (f" — <@{holder}>" if holder else "")
            record_lines.append(f"• **{label}:** {value:,}{suffix}")
        if record_lines:
            embed.add_field(name="All-Time Records", value="\\n".join(record_lines), inline=False)

        embed.add_field(name="Weekly Comparison", value=comparison, inline=False)
        embed.set_footer(text="Inactive dihitung dari pesan teks; syarat bergabung minimal 7 hari pada akhir periode.")
        return embed

    async def _digest_loop_body(self):
        await self._flush_pending()
        settings = await asyncio.to_thread(
            sheets.supabase_select,
            "community_settings",
            "?activity_enabled=eq.true&limit=100",
        )
        if not isinstance(settings, list):
            return
        now = datetime.now(WIB)
        for cfg in settings:
            if int(cfg.get("activity_weekday", 1)) != now.weekday() or now.hour < int(cfg.get("activity_hour", 9)) or not cfg.get("activity_channel_id"):
                continue
            key = f"{now.isocalendar().year}-W{now.isocalendar().week:02d}"
            if cfg.get("last_digest_key") == key:
                continue
            guild = self.bot.get_guild(int(cfg["guild_id"]))
            channel = guild.get_channel(int(cfg["activity_channel_id"])) if guild else None
            if not isinstance(channel, discord.TextChannel):
                continue
            try:
                await channel.send(embed=await self._build_digest(str(guild.id)))
                await asyncio.to_thread(
                    sheets.supabase_upsert,
                    "community_settings",
                    [{**cfg, "last_digest_key": key}],
                    "guild_id",
                )
            except (discord.Forbidden, discord.HTTPException):
                pass

    @tasks.loop(minutes=1)
    async def _digest_loop(self):
        try:
            await self._digest_loop_body()
        except Exception as exc:
            print(f"Community activity loop error: {exc}")

    @_digest_loop.before_loop
    async def _before_digest_loop(self):
        await self.bot.wait_until_ready()

    @app_commands.command(name="show", description="Lihat statistik aktivitas server 7 hari terakhir")
    async def show(self, interaction: discord.Interaction):
        await self._flush_pending()
        await interaction.response.send_message(embed=await self._build_digest(_gid(interaction)))

    @app_commands.command(name="setup", description="Set channel dan jadwal digest aktivitas otomatis")
    @require_admin(manage_guild=True)
    async def setup(self, interaction: discord.Interaction, channel: discord.TextChannel, weekday: app_commands.Range[int,0,6] = 1, hour: app_commands.Range[int,0,23] = 9):
        ok = await asyncio.to_thread(
            sheets.supabase_upsert,
            "community_settings",
            [{
                "guild_id": _gid(interaction), "activity_channel_id": str(channel.id), "activity_enabled": True,
                "activity_weekday": weekday, "activity_hour": hour, "last_digest_key": None,
            }],
            "guild_id",
        )
        days = ["Senin","Selasa","Rabu","Kamis","Jumat","Sabtu","Minggu"]
        await interaction.response.send_message(f"Activity digest {'diaktifkan' if ok else 'gagal disimpan'} di {channel.mention}, setiap {days[weekday]} jam {hour:02d}:00 WIB.", ephemeral=True)

    @app_commands.command(name="off", description="Matikan digest aktivitas otomatis")
    @require_admin(manage_guild=True)
    async def off(self, interaction: discord.Interaction):
        ok = await asyncio.to_thread(
            sheets.supabase_upsert,
            "community_settings",
            [{"guild_id": _gid(interaction), "activity_enabled": False}],
            "guild_id",
        )
        await interaction.response.send_message("Activity digest dimatikan." if ok else "Gagal mematikan activity digest.", ephemeral=True)


class DigestGroup(commands.GroupCog, name="digest"):
    def __init__(self, bot: commands.Bot, activity: ActivityGroup):
        self.bot = bot
        self.activity = activity
        super().__init__()

    @app_commands.command(name="setup", description="Atur channel Weekly Server Digest")
    @require_admin(manage_guild=True)
    async def setup_digest(self, interaction: discord.Interaction, channel: discord.TextChannel):
        ok = await asyncio.to_thread(
            sheets.supabase_upsert,
            "community_settings",
            [{
                "guild_id": _gid(interaction),
                "activity_channel_id": str(channel.id),
                "activity_enabled": True,
                "activity_weekday": 6,
                "activity_hour": 6,
                "last_digest_key": None,
            }],
            "guild_id",
        )
        message = (
            f"Weekly Digest aktif di {channel.mention}. Publikasi otomatis setiap Minggu pukul 06.00 WIB; "
            "data dihitung dari Senin sampai Sabtu."
            if ok else "Gagal menyimpan konfigurasi Weekly Digest."
        )
        await interaction.response.send_message(message, ephemeral=True)

    @app_commands.command(name="preview", description="Lihat preview Weekly Server Digest")
    @require_admin(manage_guild=True)
    async def preview_digest(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        await self.activity._flush_pending()
        await interaction.followup.send(embed=await self.activity._build_digest(_gid(interaction)), ephemeral=True)

    @app_commands.command(name="status", description="Lihat konfigurasi Weekly Server Digest")
    @require_admin(manage_guild=True)
    async def status_digest(self, interaction: discord.Interaction):
        rows = await asyncio.to_thread(
            sheets.supabase_select,
            "community_settings",
            f"?guild_id=eq.{_gid(interaction)}&limit=1",
        )
        cfg = rows[0] if isinstance(rows, list) and rows else {}
        channel_id = cfg.get("activity_channel_id")
        channel = interaction.guild.get_channel(int(channel_id)) if channel_id and interaction.guild else None
        enabled = bool(cfg.get("activity_enabled"))
        embed = discord.Embed(title="Weekly Digest Status", color=discord.Color.green() if enabled else discord.Color.red())
        embed.add_field(name="Status", value="Aktif" if enabled else "Nonaktif", inline=True)
        embed.add_field(name="Channel", value=channel.mention if channel else "Belum diatur / tidak ditemukan", inline=True)
        embed.add_field(name="Jadwal", value="Minggu, 06.00 WIB", inline=True)
        embed.add_field(name="Periode", value="Senin–Sabtu", inline=True)
        await interaction.response.send_message(embed=embed, ephemeral=True)


class DashboardView(discord.ui.View):
    def __init__(self, activity: ActivityGroup):
        super().__init__(timeout=300)
        self.activity_cog = activity

    @discord.ui.button(label="Wiki Terbaru", style=discord.ButtonStyle.primary, emoji="📚")
    async def wiki(self, interaction: discord.Interaction, button: discord.ui.Button):
        rows = await _wiki_rows(_gid(interaction), 5)
        if not rows:
            await interaction.response.send_message("Wiki masih kosong.", ephemeral=True)
            return
        embed = discord.Embed(title="Wiki Terbaru", color=discord.Color.blurple())
        embed.description = "\n".join(f"• `{r['slug']}` — **{r['title']}**" for r in rows)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @discord.ui.button(label="Activity 7 Hari", style=discord.ButtonStyle.success, emoji="📊")
    async def activity(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.activity_cog._flush_pending()
        await interaction.response.send_message(embed=await self.activity_cog._build_digest(_gid(interaction)), ephemeral=True)


class CommunityDashboard(commands.Cog):
    def __init__(self, bot: commands.Bot, activity: ActivityGroup):
        self.bot = bot
        self.activity = activity

    @app_commands.command(name="dashboard", description="Buka dashboard interaktif Vreeo Assistant")
    async def dashboard(self, interaction: discord.Interaction):
        embed = discord.Embed(title="VREEO ASSISTANT", description="Pusat command member Vreeobot. Command admin tidak ditampilkan di sini.", color=discord.Color.blurple())
        embed.add_field(name="📚 Community", value="`/dashboard`\n`/wiki view` • `/wiki search` • `/wiki list`\n`/activity show`", inline=False)
        embed.add_field(name="🏁 Race & Championship", value="`/race-analytics driver` • `team`\n`/race-analytics compare-driver` • `compare-team`\n`/race-analytics ranking` • `dashboard`\n`/race-analytics records` • `period`\n`/race-analytics timeline` • `race`\n`/race-analytics standings` • `championship`\n`/leaderboard` • `/championship-chance`\n`/weekend` • `/hall`", inline=False)
        embed.add_field(name="💰 Market & Development", value="`/market profile` • `top` • `rules` • `overview`\n`/development`\n`/recruit post` • `/recruit seeking`", inline=False)
        embed.add_field(name="📅 Schedule & Notifications", value="`/calendar list` • `current` • `next`\n`/notify subscribe` • `unsubscribe` • `status`", inline=False)
        embed.add_field(name="🛠️ Member Tools", value="`/license generate` • `/spy scout`\n`/ticket category-list` • `/ticket add` • `remove` • `close`", inline=False)
        embed.set_footer(text="Gunakan autocomplete Discord untuk melihat parameter setiap command.")
        await interaction.response.send_message(embed=embed, view=DashboardView(self.activity))


async def setup(bot: commands.Bot):
    await bot.add_cog(WikiGroup(bot))
    activity = ActivityGroup(bot)
    await bot.add_cog(activity)
    await bot.add_cog(DigestGroup(bot, activity))
    await bot.add_cog(CommunityDashboard(bot, activity))