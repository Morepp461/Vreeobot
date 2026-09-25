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
    find_team,
    get_all_races,
    get_all_results,
    head_to_head,
    latest_week_rows,
    milestone_stats,
    rank_drivers,
    rank_teams,
    team_names,
    team_stats,
    championship_standings,
    period_rows,
    season_records_after_race,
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

    group = app_commands.Group(
        name="race-analytics",
        description="Analytics dan profile yang bersumber dari Race Result.",
    )

    async def _load(self, guild_id: str):
        return await asyncio.to_thread(
            lambda: (get_all_races(guild_id), get_all_results(guild_id))
        )

    @group.command(name="driver", description="Driver Career/Profile/Form/Achievement Card.")
    @app_commands.describe(driver="Nama driver persis seperti di Race Result.")
    async def driver(self, interaction: discord.Interaction, driver: str):
        await interaction.response.defer()
        races, results = await self._load(str(interaction.guild_id))
        canonical = find_driver(results, driver)
        if not canonical:
            await interaction.followup.send("❌ Driver belum punya Race Result.", ephemeral=True)
            return
        stats = enrich_driver_stats(driver_stats(results, canonical), races)
        recent_ids = [r["race_id"] for r in races[-5:]]
        recent = [r for r in results if r["race_id"] in recent_ids and r["driver"].casefold() == canonical.casefold()]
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

        embed = discord.Embed(
            title=f"🏎️ Driver Career Card • {canonical}",
            description="Race Result derived profile — data berubah otomatis mengikuti hasil race yang tersimpan.",
            color=discord.Color.blurple(),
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
    @app_commands.describe(team="Nama team persis seperti di Race Result.")
    async def team(self, interaction: discord.Interaction, team: str):
        await interaction.response.defer()
        races, results = await self._load(str(interaction.guild_id))
        canonical = find_team(results, team)
        if not canonical:
            await interaction.followup.send("❌ Team belum punya Race Result.", ephemeral=True)
            return
        stats = team_stats(results, canonical)
        embed = discord.Embed(
            title=f"🏁 Team Profile Card • {canonical}",
            description="Race Result derived team profile.",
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

    @group.command(name="compare-driver", description="Driver Comparison + H2H + Rivalry Tracker.")
    @app_commands.describe(driver_a="Driver pertama.", driver_b="Driver kedua.")
    async def compare_driver(self, interaction: discord.Interaction, driver_a: str, driver_b: str):
        await interaction.response.defer()
        races, results = await self._load(str(interaction.guild_id))
        a = find_driver(results, driver_a)
        b = find_driver(results, driver_b)
        if not a or not b or a.casefold() == b.casefold():
            await interaction.followup.send("❌ Kedua driver harus berbeda dan punya Race Result.", ephemeral=True)
            return
        sa = enrich_driver_stats(driver_stats(results, a), races)
        sb = enrich_driver_stats(driver_stats(results, b), races)
        h2h = head_to_head(results, a, b)
        embed = discord.Embed(title=f"⚔️ Driver Comparison • {a} vs {b}", color=discord.Color.orange())
        embed.add_field(
            name=a,
            value=(
                f"Wins **{sa['wins']}**\nPodiums **{sa['podiums']}**\n"
                f"Avg Finish **{_fmt(sa['avg_finish'])}**\nGrid Gain **{_fmt(sa['avg_grid_gain'])}**\n"
                f"FL **{sa['fastest_laps']}** • DOTD **{sa['dotd']}**"
            ),
            inline=True,
        )
        embed.add_field(
            name=b,
            value=(
                f"Wins **{sb['wins']}**\nPodiums **{sb['podiums']}**\n"
                f"Avg Finish **{_fmt(sb['avg_finish'])}**\nGrid Gain **{_fmt(sb['avg_grid_gain'])}**\n"
                f"FL **{sb['fastest_laps']}** • DOTD **{sb['dotd']}**"
            ),
            inline=True,
        )
        embed.add_field(
            name="Head-to-Head",
            value=f"**{a}: {h2h['a_wins']}** race\n**{b}: {h2h['b_wins']}** race\nTie: **{h2h['ties']}**",
            inline=False,
        )
        await interaction.followup.send(embed=embed)

    @group.command(name="compare-team", description="Team Comparison + Team vs Team Tracker.")
    @app_commands.describe(team_a="Team pertama.", team_b="Team kedua.")
    async def compare_team(self, interaction: discord.Interaction, team_a: str, team_b: str):
        await interaction.response.defer()
        _, results = await self._load(str(interaction.guild_id))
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

    @group.command(name="ranking", description="Driver/Team Power Ranking berbasis performa race.")
    async def ranking(self, interaction: discord.Interaction):
        await interaction.response.defer()
        races, results = await self._load(str(interaction.guild_id))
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
            title="📊 Race Performance Power Ranking",
            description="Ranking ini dihitung ulang dari Race Result; bukan championship points.",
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
        season = await asyncio.to_thread(lambda: sheets.get_development_config().get("season", 1))
        championship = await asyncio.to_thread(championship_standings, results, races, season)
        drivers, teams = championship["drivers"], championship["teams"]
        latest = races[-1]
        latest_rows = [r for r in results if r["race_id"] == latest["race_id"]]
        embed = discord.Embed(title=f"📈 Season Performance Dashboard • S{season}",
                              description=f"**{len(races)} race** imported • Latest: **{_race_label(latest)}**",
                              color=discord.Color.blurple())
        embed.add_field(name="Championship Snapshot",
                        value=f"Driver leader: **{drivers[0]['name']} — {drivers[0]['points']} pts**\nTeam leader: **{teams[0]['name']} — {teams[0]['points']} pts**",
                        inline=True)
        embed.add_field(name="Latest Race",
                        value=f"Winner: **{next((r['driver'] for r in latest_rows if r.get('pos') == '1'), '—')}**\nPole: **{latest.get('pole_driver') or '—'}**\nFastest Lap: **{latest.get('fastest_lap_driver') or '—'}**\nDOTD: **{latest.get('driver_of_the_day') or '—'}**",
                        inline=True)
        periods = period_rows(results, races, season, 5)
        trend = [f"P{p['number']}: **{p['drivers'][0]['name']}** {p['drivers'][0]['points']} pts" for p in periods[-3:] if p["drivers"]]
        embed.add_field(name="Recent Period Trend", value=_field_lines(trend), inline=False)
        embed.add_field(name="Coverage",
                        value=f"Drivers: **{len(driver_names(results))}** • Teams: **{len(team_names(results))}** • Result rows: **{len(results)}**",
                        inline=False)
        await interaction.followup.send(embed=embed)

    @group.command(name="records", description="Record Breaker + Milestone tracker.")
    async def records(self, interaction: discord.Interaction):
        await interaction.response.defer()
        races, results = await self._load(str(interaction.guild_id))
        ranked = rank_drivers(results, races)
        teams = rank_teams(results)
        if not ranked:
            await interaction.followup.send("Belum ada Race Result.", ephemeral=True)
            return
        latest = races[-1]
        events = season_records_after_race(results, races, latest["race_id"])
        if not events:
            await interaction.followup.send("Belum ada record/milestone baru yang terpicu pada race terbaru.", ephemeral=True)
            return
        lines = [f"• **{event['name']}** mencapai **{event['label']}**." for event in events]
        best_gain = max(
            ((r["grid"], r["pos"], r["driver"], r["round"]) for r in results if str(r.get("grid")).isdigit() and str(r.get("pos")).isdigit()),
            key=lambda x: int(x[0]) - int(x[1]),
            default=None,
        )
        if best_gain:
            lines.append(f"• **Biggest Grid Gain:** {best_gain[2]} — +{int(best_gain[0]) - int(best_gain[1])} (R{best_gain[3]})")
        embed = discord.Embed(title="🏆 Record Breaker Alert", description=_field_lines(lines), color=discord.Color.gold())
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
            events = season_records_after_race(results, races, race["race_id"])
            labels = [e["label"] for e in events]
            lines.append(f"**R{race['round']} • {race['circuit']}**\nWinner **{winner}** • Pole {race.get('pole_driver') or '—'} • FL {race.get('fastest_lap_driver') or '—'} • DOTD {race.get('driver_of_the_day') or '—'}" + (f"\nMilestone: {', '.join(labels)}" if labels else ""))
        embed = discord.Embed(title=f"🧭 Season Timeline • S{season}", description=_field_lines(lines), color=discord.Color.dark_blue())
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
        classification = [f"**P{row.get('pos','—')}** {row.get('driver','—')} — {row.get('team','—')} • G{row.get('grid','—')} • {row.get('time') or row.get('gap') or '—'} • {row.get('status') or 'FINISHED'}" for row in rows]
        embed = discord.Embed(title=f"🏁 Race Result Card • R{race['round']} {race['circuit']}", description=_field_lines(classification), color=discord.Color.red())
        embed.add_field(name="Pole", value=f"{race.get('pole_driver') or '—'} • {race.get('pole_time') or '—'}", inline=True)
        embed.add_field(name="Fastest Lap", value=f"{race.get('fastest_lap_driver') or '—'} • {race.get('fastest_lap_time') or '—'}", inline=True)
        embed.add_field(name="Driver of the Day", value=race.get("driver_of_the_day") or "—", inline=True)
        embed.add_field(name="Classification", value=f"{len(rows)} result rows • full imported classification", inline=False)
        embed.set_footer(text=f"Race ID: {race['race_id']} • Division: {race.get('division') or '—'}")
        await interaction.followup.send(embed=embed)

    @group.command(name="standings", description="Race Performance Standings tanpa mengarang championship points.")
    async def standings(self, interaction: discord.Interaction):
        await interaction.response.defer()
        races, results = await self._load(str(interaction.guild_id))
        ranked = rank_drivers(results, races)
        if not ranked:
            await interaction.followup.send("Belum ada Race Result.", ephemeral=True)
            return
        lines = [
            f"**{i}. {s['name']}** — Avg P{_fmt(s['avg_finish'])} • {s['wins']}W • {s['podiums']} podium"
            for i, s in enumerate(ranked, 1)
        ]
        embed = discord.Embed(
            title="🏆 Race Performance Standings",
            description=_field_lines(lines),
            color=discord.Color.gold(),
        )
        embed.set_footer(text="Ini bukan Championship/WDC points table. Point system akan disambungkan setelah rule points tersedia.")
        await interaction.followup.send(embed=embed)


    @group.command(name="championship", description="Klasemen Championship Driver dan Team berbasis points season.")
    async def championship(self, interaction: discord.Interaction):
        await interaction.response.defer()
        races, results = await self._load(str(interaction.guild_id))
        if not results:
            await interaction.followup.send("Belum ada Race Result.", ephemeral=True)
            return
        season = await asyncio.to_thread(lambda: sheets.get_development_config().get("season", 1))
        standings = await asyncio.to_thread(championship_standings, results, races, season)
        drivers = standings["drivers"]
        teams = standings["teams"]
        embed = discord.Embed(
            title=f"🏆 Championship Standings • Season {season}",
            description="Points dihitung dari Race Result menggunakan konfigurasi SeasonScoring.",
            color=discord.Color.gold(),
        )
        d_lines = [
            f"**{i}. {x['name']}** — **{x['points']} pts** • {x['wins']}W • {x['podiums']}P"
            for i, x in enumerate(drivers[:15], 1)
        ]
        t_lines = [
            f"**{i}. {x['name']}** — **{x['points']} pts** • {x['wins']}W • {x['podiums']}P"
            for i, x in enumerate(teams[:15], 1)
        ]
        embed.add_field(name="Drivers Championship", value=_field_lines(d_lines), inline=False)
        embed.add_field(name="Teams Championship", value=_field_lines(t_lines), inline=False)
        scoring = standings["scoring"]
        embed.set_footer(text=f"GP points: {scoring['gp_points']} • Sprint table configurable • FL bonus: {scoring['fastest_lap_bonus']}")
        await interaction.followup.send(embed=embed)


async def setup(bot: commands.Bot):
    await bot.add_cog(RaceAnalytics(bot))
