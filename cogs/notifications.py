from __future__ import annotations

import asyncio
import hashlib
from datetime import datetime

import discord
from discord import app_commands
from discord.ext import commands, tasks

import sheets
from race_analytics_data import championship_standings, filter_race_division, get_all_races, get_all_results


CATEGORIES = {
    "race": ("race_results", "Race Result"),
    "championship": ("championship", "Championship"),
    "market": ("market", "Market Value"),
    "paddock": ("paddock", "Vreeo Paddock"),
    "schedule": ("schedule", "Jadwal"),
}


def _category_column(category: str) -> str:
    key = str(category or "").strip().casefold()
    if key not in CATEGORIES:
        raise ValueError("Kategori notification tidak dikenal.")
    return CATEGORIES[key][0]


def _category_label(category: str) -> str:
    key = str(category or "").strip().casefold()
    if key not in CATEGORIES:
        return "Unknown"
    return CATEGORIES[key][1]


def _market_key(rows: list[dict]) -> str:
    payload = "|".join(
        f"{row.get('nickname','')}:{row.get('market_value')}:{row.get('mv_change')}"
        for row in rows
    )
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


def _schedule_key(calendar: list[dict], current_round: str) -> str:
    payload = str(current_round or "") + "|" + "|".join(
        f"{row.get('round','')}:{row.get('circuit','')}" for row in calendar
    )
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


class Notifications(commands.Cog):
    """Personal DM subscriptions built on the existing Vreeo data sources."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        super().__init__()

    notify = app_commands.Group(
        name="notify",
        description="Atur notifikasi pribadi Vreeo.",
    )

    async def _get_row(self, guild_id: str, user_id: str) -> dict:
        rows = await asyncio.to_thread(
            sheets.supabase_select,
            "notification_preferences",
            f"?guild_id=eq.{guild_id}&user_id=eq.{user_id}&limit=1",
        )
        return rows[0] if isinstance(rows, list) and rows else {
            "guild_id": guild_id,
            "user_id": user_id,
            "race_results": False,
            "championship": False,
            "market": False,
            "paddock": False,
            "schedule": False,
            "last_race_key": None,
            "last_market_key": None,
            "last_paddock_key": None,
            "last_schedule_key": None,
        }

    async def _current_state(self, guild_id: str, needed: set[str] | None = None) -> dict[str, str]:
        needed = needed or set(CATEGORIES)
        state = {"race": "", "market": "", "paddock": "", "schedule": ""}

        if {"race", "championship"} & needed:
            races = await asyncio.to_thread(get_all_races, guild_id)
            latest_race = races[-1] if races else {}
            if latest_race:
                state["race"] = f"{latest_race.get('race_id','')}|{latest_race.get('imported_at','')}"

        if "market" in needed:
            market_rows = await asyncio.to_thread(sheets.get_market_top, 100, None)
            state["market"] = _market_key(market_rows)

        if "schedule" in needed:
            calendar, cfg = await asyncio.gather(
                asyncio.to_thread(sheets.get_calendar, guild_id),
                asyncio.to_thread(sheets.get_guild_config, guild_id),
            )
            current_round = str(cfg.get("current_round", "") if cfg else "")
            state["schedule"] = _schedule_key(calendar, current_round)

        if "paddock" in needed:
            stories, news_logs = await asyncio.to_thread(
                lambda: (
                    sheets.supabase_select(
                        "paddock_stories",
                        f"?guild_id=eq.{guild_id}&published_at=not.is.null&select=story_id,published_at,title&order=published_at.desc&limit=1",
                    ),
                    sheets.supabase_select(
                        "race_news_logs",
                        f"?guild_id=eq.{guild_id}&select=id,published_at,story_type&order=id.desc&limit=1",
                    ),
                )
            )
            story = stories[0] if isinstance(stories, list) and stories else None
            news = news_logs[0] if isinstance(news_logs, list) and news_logs else None
            candidates = []
            if story and story.get("published_at"):
                candidates.append((
                    str(story.get("published_at")),
                    f"story:{story.get('story_id')}|{story.get('published_at')}",
                ))
            if news and news.get("published_at"):
                candidates.append((
                    str(news.get("published_at")),
                    f"race-news:{news.get('id')}|{news.get('published_at')}",
                ))
            state["paddock"] = max(candidates, key=lambda item: item[0])[1] if candidates else ""

        return state

    async def _upsert(self, row: dict):
        await asyncio.to_thread(
            sheets.supabase_upsert,
            "notification_preferences",
            [row],
            "guild_id,user_id",
        )

    @notify.command(name="subscribe", description="Aktifkan satu jenis notifikasi DM.")
    @app_commands.describe(category="Jenis notifikasi.")
    @app_commands.choices(category=[
        app_commands.Choice(name="Race Result", value="race"),
        app_commands.Choice(name="Championship", value="championship"),
        app_commands.Choice(name="Market Value", value="market"),
        app_commands.Choice(name="Vreeo Paddock", value="paddock"),
        app_commands.Choice(name="Jadwal", value="schedule"),
    ])
    async def subscribe(self, interaction: discord.Interaction, category: app_commands.Choice[str]):
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild_id = str(interaction.guild_id)
        user_id = str(interaction.user.id)
        try:
            row = await self._get_row(guild_id, user_id)
            state = await self._current_state(guild_id, {category.value})
            column = _category_column(category.value)
            row[column] = True
            if category.value in {"race", "championship"}:
                row["last_race_key"] = state["race"]
            elif category.value == "market":
                row["last_market_key"] = state["market"]
            elif category.value == "paddock":
                row["last_paddock_key"] = state["paddock"]
            elif category.value == "schedule":
                row["last_schedule_key"] = state["schedule"]
            row["updated_at"] = datetime.now(sheets.WIB).isoformat()
            await self._upsert(row)
        except Exception as exc:
            await interaction.followup.send(
                f"Notifikasi gagal diaktifkan: {type(exc).__name__}: {exc}",
                ephemeral=True,
            )
            return
        await interaction.followup.send(
            f"Notifikasi **{_category_label(category.value)}** aktif. Event lama tidak akan dikirim; mulai event berikutnya.",
            ephemeral=True,
        )

    @notify.command(name="unsubscribe", description="Matikan satu jenis notifikasi DM.")
    @app_commands.describe(category="Jenis notifikasi.")
    @app_commands.choices(category=[
        app_commands.Choice(name="Race Result", value="race"),
        app_commands.Choice(name="Championship", value="championship"),
        app_commands.Choice(name="Market Value", value="market"),
        app_commands.Choice(name="Vreeo Paddock", value="paddock"),
        app_commands.Choice(name="Jadwal", value="schedule"),
    ])
    async def unsubscribe(self, interaction: discord.Interaction, category: app_commands.Choice[str]):
        await interaction.response.defer(ephemeral=True, thinking=False)
        row = await self._get_row(str(interaction.guild_id), str(interaction.user.id))
        row[_category_column(category.value)] = False
        row["updated_at"] = datetime.now(sheets.WIB).isoformat()
        await self._upsert(row)
        await interaction.followup.send(
            f"Notifikasi **{_category_label(category.value)}** dimatikan.",
            ephemeral=True,
        )

    @notify.command(name="status", description="Lihat semua notifikasi pribadi.")
    async def status(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        row = await self._get_row(str(interaction.guild_id), str(interaction.user.id))
        lines = []
        for key, (_, label) in CATEGORIES.items():
            lines.append(f"{'ON' if row.get(_category_column(key)) else 'OFF'} • {label}")
        await interaction.response.send_message("\n".join(lines), ephemeral=True)

    async def _race_notification(self, row: dict, member: dict, race: dict, races: list[dict], results: list[dict], include_race: bool = True) -> str | None:
        driver = str(member.get("name", "")).strip()
        if not driver:
            return None
        division = str(member.get("division", "")).strip()
        scoped_races, scoped_results = filter_race_division(races, results, division)
        if not scoped_races:
            return None
        current_results = [r for r in scoped_results if str(r.get("race_id")) == str(race.get("race_id"))]
        result = next(
            (r for r in current_results if str(r.get("driver", "")).casefold() == driver.casefold()),
            None,
        )
        if not result:
            return None

        lines = []
        if include_race:
            lines.extend([
                f"R{race.get('round','?')} {race.get('circuit','?')} • {division or 'Division tidak tercatat'}",
                f"**{driver}** finish: **P{result.get('pos') or 'DNF'}** • Grid: **{result.get('grid') or '—'}**",
                f"Status: **{result.get('status') or 'FINISHED'}**",
            ])
        if row.get("championship"):
            try:
                season = (await asyncio.to_thread(sheets.get_development_config)).get("season", 1)
                standings = await asyncio.to_thread(championship_standings, scoped_results, scoped_races, season)
                item = next(
                    (x for x in standings.get("drivers", []) if str(x.get("name","")).casefold() == driver.casefold()),
                    None,
                )
                if item:
                    lines.append(f"Championship S{season}: **{item.get('points', 0)} pts**")
            except Exception:
                pass
        return "\n".join(lines)

    @tasks.loop(minutes=1)
    async def notification_loop(self):
        await self.bot.wait_until_ready()
        for guild in self.bot.guilds:
            guild_id = str(guild.id)
            try:
                rows = await asyncio.to_thread(
                    sheets.supabase_select,
                    "notification_preferences",
                    f"?guild_id=eq.{guild_id}&select=*",
                )
                if not isinstance(rows, list) or not rows:
                    continue
                needed = {
                    key
                    for key, (column, _) in CATEGORIES.items()
                    if any(bool(row.get(column)) for row in rows)
                }
                state = await self._current_state(guild_id, needed)
                races, results = ([], [])
                member_map = {}
                if {"race", "championship"} & needed:
                    races, results = await asyncio.to_thread(
                        lambda: (get_all_races(guild_id), get_all_results(guild_id))
                    )
                    members = await asyncio.to_thread(sheets.get_all_members_live)
                    member_map = {
                        str(m.get("discord_user_id")): m
                        for m in members
                        if m.get("discord_user_id")
                    }

                for row in rows:
                    active_categories = {
                        key for key, (column, _) in CATEGORIES.items() if row.get(column)
                    }
                    if not active_categories:
                        continue

                    user = self.bot.get_user(int(row["user_id"]))
                    if user is None:
                        try:
                            user = await self.bot.fetch_user(int(row["user_id"]))
                        except (ValueError, discord.HTTPException):
                            continue

                    changed = []
                    updates = dict(row)
                    member = member_map.get(str(row["user_id"]))
                    user_races = races
                    if member:
                        division = str(member.get("division", "")).strip().casefold()
                        if division in {"premio", "zwei"}:
                            user_races = [
                                race for race in races
                                if str(race.get("division", "")).strip().casefold() == division
                            ]
                    latest_race = user_races[-1] if user_races else None
                    race_key = (
                        f"{latest_race.get('race_id','')}|{latest_race.get('imported_at','')}"
                        if latest_race else ""
                    )
                    if latest_race and member and {"race", "championship"} & active_categories and race_key and race_key != row.get("last_race_key"):
                        text = await self._race_notification(
                            row,
                            member,
                            latest_race,
                            races,
                            results,
                            include_race="race" in active_categories,
                        )
                        if text:
                            changed.append(("Race Result" if "race" in active_categories else "Championship", text))
                        updates["last_race_key"] = race_key

                    if row.get("market") and state["market"] and state["market"] != row.get("last_market_key"):
                        changed.append(("Market Value", "Market Value mengalami pembaruan. Cek /market profile untuk melihat nilai terbaru."))
                        updates["last_market_key"] = state["market"]

                    if row.get("schedule") and state["schedule"] and state["schedule"] != row.get("last_schedule_key"):
                        changed.append(("Jadwal", "Jadwal Vreeo berubah. Cek calendar terbaru di server."))
                        updates["last_schedule_key"] = state["schedule"]

                    if row.get("paddock") and state["paddock"] and state["paddock"] != row.get("last_paddock_key"):
                        changed.append(("Paddock", "Ada artikel baru di Vreeo Paddock."))
                        updates["last_paddock_key"] = state["paddock"]

                    if not changed:
                        continue
                    try:
                        for label, body in changed:
                            await user.send(f"**Vreeo Notification • {label}**\n{body}")
                        updates["updated_at"] = datetime.now(sheets.WIB).isoformat()
                        await self._upsert(updates)
                    except discord.Forbidden:
                        updates["updated_at"] = datetime.now(sheets.WIB).isoformat()
                        await self._upsert(updates)
                    except discord.HTTPException as exc:
                        print(f"Notification DM failed for {row.get('user_id')}: {exc}")
            except Exception as exc:
                print(f"Notification loop error in guild {guild_id}: {exc}")

    async def cog_load(self):
        self.notification_loop.start()

    def cog_unload(self):
        self.notification_loop.cancel()


async def setup(bot: commands.Bot):
    await bot.add_cog(Notifications(bot))
