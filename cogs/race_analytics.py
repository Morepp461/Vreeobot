from __future__ import annotations

import asyncio
from typing import Any

import discord
import sheets
from discord import app_commands
from discord.ext import commands

from race_analytics_data import (
    driver_names,
    driver_stats,
    enrich_driver_stats,
    find_driver,
    filter_race_division,
    find_team,
    get_all_races,
    get_all_results,
    get_analytics_snapshot,
    head_to_head,
    rivalry_profile,
    latest_week_rows,
    milestone_stats,
    rank_drivers,
    rank_teams,
    team_names,
    team_stats,
    championship_standings,
    period_rows,
    season_records_after_race,
    race_record_events,
    race_rivalry_events,
)


def _fmt(value: Any, digits: int = 1) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def _race_label(race: dict[str, Any]) -> str:
    return f"R{race.get('round', '?')} • {race.get('circuit', '?')}"


def _field_lines(items: list[str], empty: str = "—") -> str:
    return "\n".join(items) if items else empty


class RaceAnalytics(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._analytics_slot = asyncio.Semaphore(1)

    group = app_commands.Group(
        name="race-analytics",
        description="Analytics dan profile yang bersumber dari Race Result.",
    )

    async def _load(self, guild_id: str):
        await self._analytics_slot.acquire()
        task = asyncio.create_task(asyncio.to_thread(get_analytics_snapshot, guild_id))
        try:
            return await asyncio.wait_for(asyncio.shield(task), timeout=20.0)
        except asyncio.TimeoutError as exc:
            task.add_done_callback(lambda _: self._analytics_slot.release())
            raise RuntimeError(
                "Race Analytics terlalu lama membaca Race Result. Proses Sheets yang sedang berjalan dibiarkan selesai agar request berikutnya tidak menumpuk."
            ) from exc
        except asyncio.CancelledError:
            task.add_done_callback(lambda _: self._analytics_slot.release())
            raise
        except Exception:
            self._analytics_slot.release()
            raise
        else:
            self._analytics_slot.release()

    async def cog_app_command_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ):
        message = str(getattr(error, "original", error)) or "Terjadi error pada Race Analytics."
        if interaction.response.is_done():
            await interaction.followup.send(f"❌ {message}", ephemeral=True)
        else:
            await interaction.response.send_message(f"❌ {message}", ephemeral=True)

    @group.command(name="driver", description="Driver Career/Profile/Form/Market/Achievement Card.")
    @app_commands.describe(driver="Nama driver persis seperti di Race Result.")
    async def driver(self, interaction: discord.Interaction, driver: str):
        await interaction.response.defer()
        guild_id = str(interaction.guild_id)
        races, results = await self._load(guild_id)
        canonical = find_driver(results, driver)
        if not canonical:
            await interaction.followup.send("❌ Driver belum punya Race Result.", ephemeral=True)
            return

        member_data, market_data, license_data = await asyncio.gather(
            asyncio.to_thread(sheets.get_all_members_live),
            asyncio.to_thread(sheets.get_market_data, canonical),
            asyncio.to_thread(sheets.get_license_data, canonical),
            return_exceptions=True,
        )
        members = member_data if isinstance(member_data, list) else []
        market = market_data if isinstance(market_data, dict) else None
        license = license_data if isinstance(license_data, dict) else None
        member = next(
            (m for m in members if str(m.get("name", "")).strip().casefold() == canonical.casefold()),
            None,
        )
        division = str(member.get("division", "") if member else "").strip()
        if division.casefold() in {"premio", "zwei"}:
            races, results = filter_race_division(races, results, division)

        stats = enrich_driver_stats(driver_stats(results, canonical), races)
        recent_ids = {str(r["race_id"]) for r in races[-5:]}
        recent = [
            r for r in results
            if str(r.get("race_id")) in recent_ids
            and str(r.get("driver", "")).casefold() == canonical.casefold()
        ]
        recent.sort(key=lambda r: int(r["round"]) if str(r["round"]).isdigit() else 9999)
        form = []
        for row in recent:
            pos = row.get("pos") or "DNF"
            gain = ""
            try:
                gain = f" • grid +{int(row['grid']) - int(row['pos'])}" if row.get("grid") and row.get("pos") else ""
            except (TypeError, ValueError):
                pass
            form.append(f"R{row.get('round','?')}: P{pos}{gain}")

        try:
            season = (await asyncio.to_thread(sheets.get_development_config)).get("season", 1)
            standings = await asyncio.to_thread(championship_standings, results, races, season)
        except Exception:
            season = 1
            standings = {"drivers": [], "teams": []}
        driver_standing = next(
            (item for item in standings.get("drivers", []) if str(item.get("name", "")).casefold() == canonical.casefold()),
            None,
        )
        team_name = str(member.get("team", "") if member else "").strip()
        if not team_name and recent:
            team_name = str(recent[-1].get("team", "")).strip()

        embed = discord.Embed(
            title=f"🏎️ Driver Profile • {canonical}",
            description="Profile memakai Members, Market/License, dan Race Result yang sudah tersimpan.",
            color=discord.Color.blurple(),
        )
        embed.add_field(
            name="Identity",
            value=(
                f"Team: **{team_name or '—'}**\n"
                f"Division: **{division or '—'}**\n"
                f"Status: **{member.get('status', '—') if member else '—'}**"
            ),
            inline=True,
        )
        embed.add_field(
            name="Market / License",
            value=(
                f"Market Value: **{_fmt(sheets._parse_mv(market.get('market_value')) if market else None)}**\n"
                f"Performance: **{_fmt(market.get('performance')) if market else '—'}**\n"
                f"Achievement: **{_fmt(market.get('achievement')) if market else '—'}**\n"
                f"License: **{market.get('license_tier') if market else (license.get('lisensi') if license else '—')}**"
            ),
            inline=True,
        )
        embed.add_field(
            name="Championship",
            value=(
                f"Season: **S{season}**\n"
                f"Position: **P{(standings.get('drivers', []).index(driver_standing) + 1) if driver_standing in standings.get('drivers', []) else '—'}**\n"
                f"Points: **{driver_standing.get('points', 0) if driver_standing else 0}**"
            ),
            inline=True,
        )
        embed.add_field(
            name="Career",
            value=(
                f"Starts: **{stats['starts']}**\n"
                f"Wins: **{stats['wins']}** • Podiums: **{stats['podiums']}**\n"
                f"Top 5: **{stats['top5']}** • DNF: **{stats['dnf']}**\n"
                f"Best Finish: **P{stats['best_finish'] or '—'}**\n"
                f"Avg Finish: **{_fmt(stats['avg_finish'])}**"
            ),
            inline=True,
        )
        embed.add_field(
            name="Performance",
            value=(
                f"Avg Grid: **{_fmt(stats['avg_grid'])}**\n"
                f"Avg Grid Gain: **{_fmt(stats['avg_grid_gain'])}**\n"
                f"Fastest Lap: **{stats['fastest_laps']}**\n"
                f"Driver of the Day: **{stats['dotd']}**"
            ),
            inline=True,
        )
        embed.add_field(name="Form • Last 5", value=_field_lines(form), inline=False)
        milestones = milestone_stats(stats)
        embed.add_field(name="Achievement Showcase", value=_field_lines([f"• {x}" for x in milestones]), inline=False)
        await interaction.followup.send(embed=embed)

    @group.command(name="team", description="Team Profile/Form/Achievement Card.")
    @app_commands.describe(team="Nama team persis seperti di Race Result.", division="Divisi team yang dianalisis.")
    @app_commands.choices(division=[
        app_commands.Choice(name="Semua Divisi", value="ALL"),
        app_commands.Choice(name="Premio", value="Premio"),
        app_commands.Choice(name="Zwei", value="Zwei"),
    ])
    async def team(self, interaction: discord.Interaction, team: str, division: app_commands.Choice[str] | None = None):
        await interaction.response.defer()
        races, results = await self._load(str(interaction.guild_id))
        races, results = filter_race_division(races, results, division.value if division else None)
        canonical = find_team(results, team)
        if not canonical:
            await interaction.followup.send("❌ Team belum punya Race Result.", ephemeral=True)
            return
        stats = team_stats(results, canonical)
        division_label = division.value if division and division.value != "ALL" else "Semua Divisi"
        embed = discord.Embed(
            title=f"🏁 Team Profile Card • {canonical}",
            description=f"Race Result derived team profile • {division_label}.",
            color=discord.Color.dark_teal(),
        )
        embed.add_field(
            name="Career",
            value=(
                f"Race Starts: **{stats['starts']}**\n"
                f"Wins: **{stats['wins']}** • Podiums: **{stats['podiums']}**\n"
                f"Top 5: **{stats['top5']}** • DNF: **{stats['dnf']}**\n"
                f"Best Finish: **P{stats['best_finish'] or '—'}**\n"
                f"Avg Finish: **{_fmt(stats['avg_finish'])}**"
            ),
            inline=True,
        )
        embed.add_field(name="Drivers", value=_field_lines([f"• {x}" for x in stats["drivers"]]), inline=True)
        last_races = []
        for race in races[-5:]:
            rows = [r for r in results if r["race_id"] == race["race_id"] and r["team"].casefold() == canonical.casefold()]
            if rows:
                best = min((int(r["pos"]) for r in rows if str(r.get("pos", "")).isdigit()), default=None)
                last_races.append(f"R{race['round']}: P{best}" if best else f"R{race['round']}: —")
        embed.add_field(name="Form • Last 5", value=_field_lines(last_races), inline=False)
        await interaction.followup.send(embed=embed)

    @group.command(name="compare-driver", description="Driver Comparison + Rivalry Tracker lengkap.")
    @app_commands.describe(
        driver_a="Driver pertama.",
        driver_b="Driver kedua.",
        division="Opsional; batasi analytics ke satu division.",
    )
    @app_commands.choices(division=[
        app_commands.Choice(name="Premio", value="Premio"),
        app_commands.Choice(name="Zwei", value="Zwei"),
    ])
    async def compare_driver(
        self,
        interaction: discord.Interaction,
        driver_a: str,
        driver_b: str,
        division: app_commands.Choice[str] | None = None,
    ):
        await interaction.response.defer()
        guild_id = str(interaction.guild_id)
        races, results = await self._load(guild_id)
        members = await asyncio.to_thread(sheets.get_all_members_live)

        def member_division(name: str) -> str:
            item = next(
                (m for m in members if str(m.get("name", "")).strip().casefold() == name.casefold()),
                None,
            )
            return str(item.get("division", "") if item else "").strip().casefold()

        requested_division = division.value if division else ""
        a = find_driver(results, driver_a)
        b = find_driver(results, driver_b)
        if not a or not b or a.casefold() == b.casefold():
            await interaction.followup.send("❌ Kedua driver harus berbeda dan punya Race Result.", ephemeral=True)
            return

        div_a = member_division(a)
        div_b = member_division(b)
        if div_a in {"premio", "zwei"} and div_b in {"premio", "zwei"} and div_a != div_b:
            await interaction.followup.send(
                "❌ Driver berasal dari Division berbeda. Compare lintas division diblok supaya Championship/Rivalry tidak mencampur Premio dan Zwei.",
                ephemeral=True,
            )
            return

        effective_division = requested_division or (div_a.title() if div_a == div_b and div_a in {"premio", "zwei"} else "")
        races, results = filter_race_division(races, results, effective_division)
        a = find_driver(results, a)
        b = find_driver(results, b)
        if not a or not b:
            await interaction.followup.send("❌ Salah satu driver tidak memiliki data di Division yang dipilih.", ephemeral=True)
            return

        season = await asyncio.to_thread(_current_season)
        rivalry = await asyncio.to_thread(
            rivalry_profile, results, races, guild_id, a, b, season
        )
        race = rivalry["race"]
        qual = rivalry["qualifying"]
        sprint = rivalry["sprint"]
        rs_a, rs_b = rivalry["race_stats"][a], rivalry["race_stats"][b]
        ch_a, ch_b = rivalry["championship"][a], rivalry["championship"][b]

        def battle_line(data):
            return f"**{a}: {data['a_wins']}** • **{b}: {data['b_wins']}** • Tie: **{data['ties']}**"

        def streak_line(item):
            if not item["driver"] or not item["length"]:
                return "—"
            return f"{item['driver']} • {item['length']} berturut-turut"

        embed = discord.Embed(
            title=f"⚔️ Rivalry Tracker • {a} vs {b}",
            description=(
                f"Division: **{effective_division or 'data tersedia'}** • "
                f"**{rivalry['meetings']}** race bersama • "
                f"Race H2H: **{race['a_wins']}–{race['b_wins']}**"
                + (f" • **{race['ties']}** tie" if race["ties"] else "")
            ),
            color=discord.Color.orange(),
        )
        embed.add_field(
            name="📌 Rivalry Context",
            value=(
                f"Status: **{rivalry['activity']}** • {rivalry['relationship']}\n"
                f"Meetings: **{rivalry['meetings']}** • Teammate meetings: **{rivalry['same_team_meetings']}** • "
                f"Cross-team: **{rivalry['cross_team_meetings']}**\n"
                f"Latest race meeting: **R{rivalry['races'][-1]['round']}**" if rivalry["races"] else
                "Belum ada race bersama yang cukup untuk membentuk rivalry."
            ),
            inline=False,
        )
        embed.add_field(
            name="🏁 Race Battle",
            value=(
                f"H2H: {battle_line(race)}\n"
                f"Last 5: **{rivalry['last5_race'][a]}–{rivalry['last5_race'][b]}**\n"
                f"Streak: {streak_line(rivalry['race_streak'])}\n"
                f"Close finishes (≤1 pos): **{rivalry['close_races']}/{rivalry['meetings']}** "
                f"({rivalry['close_rate']:.0f}%)"
            ),
            inline=False,
        )
        embed.add_field(
            name="⏱️ Qualifying Battle",
            value=(
                f"H2H: {battle_line(qual)}\n"
                f"Last 5: **{rivalry['last5_qualifying'][a]}–{rivalry['last5_qualifying'][b]}**\n"
                f"Streak: {streak_line(rivalry['qualifying_streak'])}\n"
                f"Poles: **{rivalry['poles'][a]}–{rivalry['poles'][b]}**"
            ),
            inline=True,
        )
        embed.add_field(
            name="⚡ Sprint Battle",
            value=(
                f"H2H: {battle_line(sprint)}\n"
                f"Last 5: **{rivalry['last5_sprint'][a]}–{rivalry['last5_sprint'][b]}**\n"
                "Points tetap masuk Championship gabungan."
            ),
            inline=True,
        )
        embed.add_field(
            name="🏆 Championship",
            value=f"{a}: **{ch_a} pts**\n{b}: **{ch_b} pts**\nGap: **{rivalry['championship']['gap']} pts**",
            inline=True,
        )
        embed.add_field(
            name="📈 Race Performance",
            value=(
                f"{a}: {rs_a['wins']}W • {rs_a['podiums']}P • Avg P{_fmt(rs_a['avg_finish'])} • DNF {rs_a['dnf']}\n"
                f"{b}: {rs_b['wins']}W • {rs_b['podiums']}P • Avg P{_fmt(rs_b['avg_finish'])} • DNF {rs_b['dnf']}\n"
                f"Pole: **{rivalry['poles'][a]}–{rivalry['poles'][b]}** • "
                f"FL: **{rivalry['fastest_laps'][a]}–{rivalry['fastest_laps'][b]}** • "
                f"DOTD: **{rivalry['dotd'][a]}–{rivalry['dotd'][b]}**"
            ),
            inline=False,
        )
        trend_text = {
            "balanced": "Battle saat ini relatif seimbang.",
            "shifting": "Momentum 5 race terakhir berbeda dari H2H keseluruhan.",
            "toward_a": f"Momentum 5 race terakhir condong ke **{a}**.",
            "toward_b": f"Momentum 5 race terakhir condong ke **{b}**.",
        }[rivalry["trend"]]
        embed.add_field(name="🔄 Momentum", value=trend_text, inline=False)
        embed.set_footer(text="Race, Qualification, dan Sprint dianalisis terpisah; Championship memakai total Race + Sprint.")
        await interaction.followup.send(embed=embed)

    @group.command(name="compare-team", description="Bandingkan dua team berdasarkan Race Result.")
    @app_commands.describe(team_a="Team pertama.", team_b="Team kedua.", division="Opsional; batasi analytics ke satu division.")
    @app_commands.choices(division=[
        app_commands.Choice(name="Premio", value="Premio"),
        app_commands.Choice(name="Zwei", value="Zwei"),
    ])
    async def compare_team(
        self,
        interaction: discord.Interaction,
        team_a: str,
        team_b: str,
        division: app_commands.Choice[str] | None = None,
    ):
        await interaction.response.defer()
        races, results = await self._load(str(interaction.guild_id))
        requested_division = division.value if division else ""
        if not requested_division:
            members = await asyncio.to_thread(sheets.get_all_members_live)

            def team_divisions(team_name: str) -> set[str]:
                return {
                    str(m.get("division", "")).strip().casefold()
                    for m in members
                    if str(m.get("team", "")).strip().casefold() == team_name.casefold()
                    and str(m.get("division", "")).strip().casefold() in {"premio", "zwei"}
                }

            div_a = team_divisions(team_a)
            div_b = team_divisions(team_b)
            known = div_a | div_b
            if len(known) == 1:
                requested_division = next(iter(known)).title()
            elif len(known) > 1 and div_a and div_b and div_a.isdisjoint(div_b):
                await interaction.followup.send(
                    "❌ Kedua team berasal dari Division berbeda. Pilih Division secara eksplisit agar analytics tidak mencampur Premio dan Zwei.",
                    ephemeral=True,
                )
                return
        races, results = filter_race_division(races, results, requested_division)
        a = find_team(results, team_a)
        b = find_team(results, team_b)
        if not a or not b or a.casefold() == b.casefold():
            await interaction.followup.send("❌ Kedua team harus berbeda dan punya Race Result.", ephemeral=True)
            return

        sa, sb = team_stats(results, a), team_stats(results, b)
        season = await asyncio.to_thread(_current_season)
        standings = await asyncio.to_thread(championship_standings, results, races, season)
        ta = next((x for x in standings.get("teams", []) if str(x.get("name", "")).casefold() == a.casefold()), None)
        tb = next((x for x in standings.get("teams", []) if str(x.get("name", "")).casefold() == b.casefold()), None)

        embed = discord.Embed(
            title=f"🏁 Team Compare • {a} vs {b}",
            description=f"Division: **{requested_division or 'semua data yang dipilih'}**",
            color=discord.Color.dark_teal(),
        )
        embed.add_field(
            name="Championship",
            value=(
                f"{a}: **{ta.get('points', 0) if ta else 0} pts**\n"
                f"{b}: **{tb.get('points', 0) if tb else 0} pts**"
            ),
            inline=True,
        )
        embed.add_field(
            name="Race Record",
            value=(
                f"{a}: {sa['wins']}W • {sa['podiums']}P • Avg P{_fmt(sa['avg_finish'])} • DNF {sa['dnf']}\n"
                f"{b}: {sb['wins']}W • {sb['podiums']}P • Avg P{_fmt(sb['avg_finish'])} • DNF {sb['dnf']}"
            ),
            inline=True,
        )
        embed.add_field(
            name="Drivers",
            value=f"{a}: {', '.join(sa['drivers']) or '—'}\n{b}: {', '.join(sb['drivers']) or '—'}",
            inline=False,
        )
        await interaction.followup.send(embed=embed)

    @group.command(name="compare-team", description="Team Comparison + Team vs Team Tracker.")
    @app_commands.describe(team_a="Team pertama.", team_b="Team kedua.", division="Divisi team yang dianalisis.")
    @app_commands.choices(division=[
        app_commands.Choice(name="Semua Divisi", value="ALL"),
        app_commands.Choice(name="Premio", value="Premio"),
        app_commands.Choice(name="Zwei", value="Zwei"),
    ])
    async def compare_team(self, interaction: discord.Interaction, team_a: str, team_b: str, division: app_commands.Choice[str] | None = None):
        await interaction.response.defer()
        races, results = await self._load(str(interaction.guild_id))
        _, results = filter_race_division(races, results, division.value if division else None)
        a = find_team(results, team_a)
        b = find_team(results, team_b)
        if not a or not b or a.casefold() == b.casefold():
            await interaction.followup.send("❌ Kedua team harus berbeda dan punya Race Result.", ephemeral=True)
            return
        sa, sb = team_stats(results, a), team_stats(results, b)
        embed = discord.Embed(title=f"🤝 Team Comparison • {a} vs {b}", color=discord.Color.green())
        for name, stats in ((a, sa), (b, sb)):
            embed.add_field(
                name=name,
                value=(
                    f"Wins **{stats['wins']}** • Podiums **{stats['podiums']}**\n"
                    f"Top 5 **{stats['top5']}** • Avg Finish **{_fmt(stats['avg_finish'])}**\n"
                    f"Best Finish **P{stats['best_finish'] or '—'}** • DNF **{stats['dnf']}**"
                ),
                inline=True,
            )
        await interaction.followup.send(embed=embed)

    @group.command(name="ranking", description="Driver/Team Performance Ranking berbasis data race.")
    @app_commands.describe(division="Divisi ranking yang dianalisis.")
    @app_commands.choices(division=[
        app_commands.Choice(name="Semua Divisi", value="ALL"),
        app_commands.Choice(name="Premio", value="Premio"),
        app_commands.Choice(name="Zwei", value="Zwei"),
    ])
    async def ranking(self, interaction: discord.Interaction, division: app_commands.Choice[str] | None = None):
        await interaction.response.defer()
        races, results = await self._load(str(interaction.guild_id))
        races, results = filter_race_division(races, results, division.value if division else None)
        if not results:
            await interaction.followup.send("Belum ada Race Result.", ephemeral=True)
            return
        drivers = rank_drivers(results, races)[:10]
        teams = rank_teams(results)[:10]
        d_lines = [
            f"**{i}. {s['name']}** — avg P{_fmt(s['avg_finish'])}, {s['wins']}W, {s['podiums']}P"
            for i, s in enumerate(drivers, 1)
        ]
        t_lines = [
            f"**{i}. {s['name']}** — avg P{_fmt(s['avg_finish'])}, {s['wins']}W, {s['podiums']}P"
            for i, s in enumerate(teams, 1)
        ]
        embed = discord.Embed(
            title="📊 Race Performance Ranking",
            description="Urutan transparan dari Race Result: avg finish, wins, podiums, grid gain, fastest lap, dan DOTD. Ini bukan championship points.",
            color=discord.Color.gold(),
        )
        embed.add_field(name="Drivers", value=_field_lines(d_lines), inline=True)
        embed.add_field(name="Teams", value=_field_lines(t_lines), inline=True)
        await interaction.followup.send(embed=embed)

    @group.command(name="dashboard", description="Season Performance Dashboard dari seluruh Race Result.")
    async def dashboard(self, interaction: discord.Interaction):
        await interaction.response.defer()
        races, results = await self._load(str(interaction.guild_id))
        if not races or not results:
            await interaction.followup.send("Belum ada Race Result.", ephemeral=True)
            return
        season = max((int(float(str(r.get("season", 0)).strip())) for r in races if str(r.get("season", "")).strip()), default=1)
        latest = races[-1]
        latest_rows = [r for r in results if r["race_id"] == latest["race_id"]]
        ranked = rank_drivers(results, races)
        team_ranked = rank_teams(results)
        avg_finish = [s["avg_finish"] for s in ranked if s["avg_finish"] is not None]
        total_wins = sum(s["wins"] for s in ranked)
        total_podiums = sum(s["podiums"] for s in ranked)
        latest_winner = next((r["driver"] for r in latest_rows if r.get("pos") == "1"), "—")
        records = race_record_events(results, races, latest["race_id"])
        milestones = season_records_after_race(results, races, latest["race_id"])
        embed = discord.Embed(
            title=f"📈 Season Performance Dashboard • S{season}",
            description=f"**{len(races)} race** imported • Latest: **{_race_label(latest)}**",
            color=discord.Color.blurple(),
        )
        embed.add_field(
            name="Race Performance Snapshot",
            value=(
                f"Best avg finish: **{ranked[0]['name']} — P{_fmt(ranked[0]['avg_finish'])}**\n"
                f"Most wins: **{max(ranked, key=lambda x: x['wins'])['name']} — {max(s['wins'] for s in ranked)}**\n"
                f"Most podiums: **{max(ranked, key=lambda x: x['podiums'])['name']} — {max(s['podiums'] for s in ranked)}**\n"
                f"Team avg leader: **{team_ranked[0]['name']} — P{_fmt(team_ranked[0]['avg_finish'])}**" if team_ranked else "Team avg leader: **—**"
            ),
            inline=True,
        )
        embed.add_field(
            name="Latest Race",
            value=(
                f"Winner: **{latest_winner}**\n"
                f"Pole: **{latest.get('pole_driver') or '—'}**\n"
                f"Fastest Lap: **{latest.get('fastest_lap_driver') or '—'}**\n"
                f"DOTD: **{latest.get('driver_of_the_day') or '—'}**"
            ),
            inline=True,
        )
        embed.add_field(
            name="Season Totals",
            value=(
                f"Avg finish across ranked drivers: **P{_fmt(sum(avg_finish) / len(avg_finish) if avg_finish else None)}**\n"
                f"Driver wins: **{total_wins}** • Podiums: **{total_podiums}**\n"
                f"Drivers: **{len(driver_names(results))}** • Teams: **{len(team_names(results))}**"
            ),
            inline=False,
        )
        periods = period_rows(results, races, season, 5)
        trend = [
            f"P{p['number']}: **{p['drivers'][0]['name']}** • {p['drivers'][0]['points']} pts • {p['drivers'][0]['wins']}W/{p['drivers'][0]['podiums']}P"
            for p in periods[-3:] if p["drivers"]
        ]
        embed.add_field(name="Period Performance", value=_field_lines(trend), inline=False)
        event_lines = [f"🏆 {e['name']} — {e['label']}" for e in records]
        event_lines += [f"🎖️ {e['name']} — {e['label']}" for e in milestones]
        embed.add_field(name="Latest Milestones / Records", value=_field_lines(event_lines), inline=False)
        embed.set_footer(text="Performance dashboard • Championship/WDC points tidak ditampilkan di sini.")
        await interaction.followup.send(embed=embed)

    @group.command(name="records", description="Record Breaker + Achievement tracker dari race terbaru.")
    async def records(self, interaction: discord.Interaction):
        await interaction.response.defer()
        races, results = await self._load(str(interaction.guild_id))
        if not races or not results:
            await interaction.followup.send("Belum ada Race Result.", ephemeral=True)
            return
        latest = races[-1]
        records = race_record_events(results, races, latest["race_id"])
        milestones = season_records_after_race(results, races, latest["race_id"])
        if not records and not milestones:
            await interaction.followup.send("Race terbaru tidak memicu record atau milestone baru.", ephemeral=True)
            return
        lines = [f"🏆 **Record:** {e['name']} — {e['label']}" for e in records]
        lines += [f"🎖️ **Achievement:** {e['name']} mencapai {e['label']}" for e in milestones]
        embed = discord.Embed(title="🏆 Record & Achievement", description=_field_lines(lines), color=discord.Color.gold())
        await interaction.followup.send(embed=embed)

    @group.command(name="period", description="Driver/Team of the Period dari 5 race.")
    async def period(self, interaction: discord.Interaction):
        await interaction.response.defer()
        races, results = await self._load(str(interaction.guild_id))
        season = await asyncio.to_thread(lambda: sheets.get_development_config().get("season", 1))
        periods = period_rows(results, races, season, 5)
        if not periods:
            await interaction.followup.send("Belum ada Race Result.", ephemeral=True)
            return
        current = periods[-1]
        if not current["races"]:
            await interaction.followup.send("Period belum punya race.", ephemeral=True)
            return
        dr = current["drivers"]
        tm = current["teams"]
        embed = discord.Embed(title=f"🗓️ Race Performance Period {current['number']}", color=discord.Color.teal())
        embed.add_field(
            name="Driver of the Period",
            value=f"**{dr[0]['name']}**\n**{dr[0]['points']} pts** • {dr[0]['wins']}W • {dr[0]['podiums']} podium",
            inline=True,
        )
        embed.add_field(
            name="Team of the Period",
            value=f"**{tm[0]['name']}**\n**{tm[0]['points']} pts** • {tm[0]['wins']}W • {tm[0]['podiums']} podium",
            inline=True,
        )
        rounds = ", ".join(f"R{r['round']}" for r in current["races"])
        embed.add_field(name="Window", value=f"5 race per period • {rounds}", inline=False)
        await interaction.followup.send(embed=embed)

    @group.command(name="timeline", description="Season Performance Timeline.")
    async def timeline(self, interaction: discord.Interaction):
        await interaction.response.defer()
        races, results = await self._load(str(interaction.guild_id))
        if not races:
            await interaction.followup.send("Belum ada Race Result.", ephemeral=True)
            return
        season = await asyncio.to_thread(lambda: sheets.get_development_config().get("season", 1))
        lines = []
        for race in races:
            rows = [r for r in results if r["race_id"] == race["race_id"]]
            winner = next((r["driver"] for r in rows if r.get("pos") == "1"), "—")
            records = race_record_events(results, races, race["race_id"])
            milestones = season_records_after_race(results, races, race["race_id"])
            rivalries = race_rivalry_events(results, races, race["race_id"])
            events = [f"Record: {e['name']} ({e['label']})" for e in records]
            events += [f"Achievement: {e['name']} ({e['label']})" for e in milestones]
            events += [f"Rivalry: {e['name']} ({e['label']})" for e in rivalries[:2]]
            detail = (
                f"Winner **{winner}** • Pole **{race.get('pole_driver') or '—'}** • "
                f"FL **{race.get('fastest_lap_driver') or '—'}** • DOTD **{race.get('driver_of_the_day') or '—'}**"
            )
            if events:
                detail += "\n" + " • ".join(events)
            lines.append(f"**R{race['round']} • {race['circuit']}**\n{detail}")
        chunks, current, current_len = [], [], 0
        for line in lines:
            if current and current_len + len(line) + 2 > 1800:
                chunks.append(current)
                current, current_len = [], 0
            current.append(line)
            current_len += len(line) + 2
        if current:
            chunks.append(current)
        for idx, chunk in enumerate(chunks, 1):
            embed = discord.Embed(
                title=f"🧭 Season Timeline • S{season}" + (f" • {idx}/{len(chunks)}" if len(chunks) > 1 else ""),
                description=_field_lines(chunk),
                color=discord.Color.dark_blue(),
            )
            embed.set_footer(text="Race • Pole • Fastest Lap • DOTD • Record • Achievement • Rivalry bila datanya cukup")
            await interaction.followup.send(embed=embed)

    @group.command(name="race", description="Race Result Card lengkap untuk satu race.")
    @app_commands.describe(race_id="Race ID, contoh R20260924123456-ABC123.")
    async def race(self, interaction: discord.Interaction, race_id: str):
        await interaction.response.defer()
        races, results = await self._load(str(interaction.guild_id))
        race = next((r for r in races if r["race_id"].casefold() == race_id.casefold()), None)
        if not race:
            await interaction.followup.send("❌ Race ID tidak ditemukan.", ephemeral=True)
            return
        rows = [r for r in results if r["race_id"] == race["race_id"]]
        rows.sort(key=lambda r: int(r["pos"]) if str(r.get("pos")).isdigit() else 9999)
        classification = [
            f"**P{row.get('pos','—')}** {row.get('driver','—')} — {row.get('team','—')} • "
            f"G{row.get('grid','—')} • {row.get('time') or row.get('gap') or '—'} • "
            f"{row.get('status') or 'FINISHED'}"
            for row in rows
        ]
        chunks, current, current_len = [], [], 0
        for line in classification:
            if current and current_len + len(line) + 1 > 1800:
                chunks.append(current)
                current, current_len = [], 0
            current.append(line)
            current_len += len(line) + 1
        if current:
            chunks.append(current)
        for idx, chunk in enumerate(chunks or [["No classification data"]], 1):
            title = f"🏁 Race Result Card • R{race['round']} {race['circuit']}"
            if len(chunks) > 1:
                title += f" • {idx}/{len(chunks)}"
            embed = discord.Embed(title=title, description=_field_lines(chunk), color=discord.Color.red())
            if idx == 1:
                embed.add_field(name="Pole", value=f"{race.get('pole_driver') or '—'} • {race.get('pole_time') or '—'}", inline=True)
                embed.add_field(name="Fastest Lap", value=f"{race.get('fastest_lap_driver') or '—'} • {race.get('fastest_lap_time') or '—'}", inline=True)
                embed.add_field(name="Driver of the Day", value=race.get('driver_of_the_day') or '—', inline=True)
                embed.add_field(name="Race Summary", value=f"{len(rows)} result rows • Division: {race.get('division') or '—'}", inline=False)
            embed.set_footer(text=f"Race ID: {race['race_id']} • Full imported classification")
            await interaction.followup.send(embed=embed)

    @group.command(name="standings", description="Race Performance Standings tanpa mengarang championship points.")
    @app_commands.describe(division="Divisi standings yang dianalisis.")
    @app_commands.choices(division=[
        app_commands.Choice(name="Semua Divisi", value="ALL"),
        app_commands.Choice(name="Premio", value="Premio"),
        app_commands.Choice(name="Zwei", value="Zwei"),
    ])
    async def standings(self, interaction: discord.Interaction, division: app_commands.Choice[str] | None = None):
        await interaction.response.defer()
        races, results = await self._load(str(interaction.guild_id))
        races, results = filter_race_division(races, results, division.value if division else None)
        ranked = rank_drivers(results, races)
        if not ranked:
            await interaction.followup.send("Belum ada Race Result.", ephemeral=True)
            return
        lines = [
            f"**{i}. {s['name']}** — Avg P{_fmt(s['avg_finish'])} • "
            f"{s['wins']}W • {s['podiums']}P • Top 5 {s['top5']} • "
            f"Grid gain {_fmt(s['avg_grid_gain'])} • FL {s['fastest_laps']} • DOTD {s['dotd']} • DNF {s['dnf']}"
            for i, s in enumerate(ranked, 1)
        ]
        chunks, current, current_len = [], [], 0
        for line in lines:
            if current and current_len + len(line) + 1 > 1800:
                chunks.append(current)
                current, current_len = [], 0
            current.append(line)
            current_len += len(line) + 1
        if current:
            chunks.append(current)
        for idx, chunk in enumerate(chunks, 1):
            embed = discord.Embed(
                title="🏆 Race Performance Standings" + (f" • {idx}/{len(chunks)}" if len(chunks) > 1 else ""),
                description=_field_lines(chunk),
                color=discord.Color.gold(),
            )
            embed.set_footer(text="Performance-only standings • tidak menggunakan Championship/WDC points")
            await interaction.followup.send(embed=embed)

    @group.command(name="championship", description="Klasemen Championship Driver dan Team berbasis points season.")
    @app_commands.describe(division="Divisi championship yang dianalisis.")
    @app_commands.choices(division=[
        app_commands.Choice(name="Semua Divisi", value="ALL"),
        app_commands.Choice(name="Premio", value="Premio"),
        app_commands.Choice(name="Zwei", value="Zwei"),
    ])
    async def championship(self, interaction: discord.Interaction, division: app_commands.Choice[str] | None = None):
        await interaction.response.defer()
        races, results = await self._load(str(interaction.guild_id))
        races, results = filter_race_division(races, results, division.value if division else None)
        if not results:
            await interaction.followup.send("Belum ada Race Result.", ephemeral=True)
            return
        season = await asyncio.to_thread(lambda: sheets.get_development_config().get("season", 1))
        try:
            standings = await asyncio.wait_for(
                asyncio.to_thread(championship_standings, results, races, season),
                timeout=20.0,
            )
        except asyncio.TimeoutError:
            await interaction.followup.send(
                "❌ Championship terlalu lama membaca data. Request dihentikan agar tidak stuck.",
                ephemeral=True,
            )
            return
        drivers = standings["drivers"]
        teams = standings["teams"]
        division_label = division.value if division and division.value != "ALL" else "Semua Divisi"
        embed = discord.Embed(
            title=f"🏆 Championship Standings • Season {season} • {division_label}",
            description="Points dihitung dari Race Result menggunakan konfigurasi SeasonScoring.",
            color=discord.Color.gold(),
        )
        d_lines = [
            f"**{i}. {x['name']}** — **{x['points']} pts** • {x['wins']}W • {x['podiums']} Podium{'s' if x['podiums'] != 1 else ''} • {x['sprint_wins']}SW"
            for i, x in enumerate(drivers[:15], 1)
        ]
        t_lines = [
            f"**{i}. {x['name']}** — **{x['points']} pts** • {x['wins']}W • {x['podiums']} Podium{'s' if x['podiums'] != 1 else ''} • {x['sprint_wins']}SW"
            for i, x in enumerate(teams[:15], 1)
        ]
        embed.add_field(name="Drivers Championship", value=_field_lines(d_lines), inline=False)
        embed.add_field(name="Teams Championship", value=_field_lines(t_lines), inline=False)
        scoring = standings["scoring"]
        embed.set_footer(text=f"GP points: {scoring['gp_points']} • Sprint table configurable • Pole bonus: {scoring['pole_bonus']} • Fastest Lap: info only")
        await interaction.followup.send(embed=embed)


async def setup(bot: commands.Bot):
    await bot.add_cog(RaceAnalytics(bot))
