from __future__ import annotations

import asyncio
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

import sheets
from championship_chance_data import get_config
from race_analytics_data import championship_standings, filter_race_division, get_analytics_snapshot

DIVISIONS = [
    app_commands.Choice(name="Premio", value="Premio"),
    app_commands.Choice(name="Zwei", value="Zwei"),
]


def _season_number() -> int:
    return max(1, int(float(sheets.get_development_config().get("season", 1))))


def _team_driver_counts(members: list[dict[str, Any]], results: list[dict[str, Any]], division: str | None) -> dict[str, int]:
    counts: dict[str, set[str]] = {}
    for m in members:
        status = str(m.get("status", "")).strip().casefold()
        cat = str(m.get("category", "")).strip().casefold()
        role = str(m.get("role", "")).strip().casefold()
        member_division = str(m.get("division", "")).strip().casefold()
        team = str(m.get("team", "")).strip()
        name = str(m.get("name", "")).strip()
        if division and member_division and member_division != division.strip().casefold():
            continue
        if status not in {"", "active"} or ("driver" not in cat and "driver" not in role) or not team or not name:
            continue
        counts.setdefault(team.casefold(), set()).add(name.casefold())
    for r in results:
        team, driver = str(r.get("team", "")).strip(), str(r.get("driver", "")).strip()
        if team and driver:
            counts.setdefault(team.casefold(), set()).add(driver.casefold())
    return {k: max(1, len(v)) for k, v in counts.items()}


def _future_cap(scoring: dict[str, Any], rounds: int, sprints: int, drivers: int = 1) -> int:
    gp = sorted((int(x) for x in scoring.get("gp_points", [])), reverse=True)
    sp = sorted((int(x) for x in scoring.get("sprint_points", [])), reverse=True)
    pole = int(scoring.get("pole_bonus", 0))
    race_cap = sum(gp[:drivers]) + (pole if gp else 0)
    sprint_cap = sum(sp[:drivers])
    return rounds * race_cap + sprints * sprint_cap


def _chance_rows(entries: list[dict[str, Any]], future: dict[str, int]) -> list[dict[str, Any]]:
    if not entries:
        return []

    leader = max(int(x.get("points", 0)) for x in entries)
    rows = []

    for item in entries:
        name = str(item.get("name", "Unknown"))
        key = name.casefold()
        points = int(item.get("points", 0))
        own_future = max(0, int(future.get(key, 0)))
        maximum = points + own_future

        opponent_max = max(
            (
                int(o.get("points", 0))
                + max(0, int(future.get(str(o.get("name", "")).casefold(), 0)))
                for o in entries
                if str(o.get("name", "")).casefold() != key
            ),
            default=-1,
        )

        # Exact mathematical states always override the index.
        if maximum < leader:
            chance, state = 0.0, "ELIMINATED"
        elif points > opponent_max:
            chance, state = 100.0, "CLINCHED"
        elif own_future <= 0:
            # No points remain: only the current leader can still win.
            chance = 100.0 if points == leader else 0.0
            state = "CLINCHED" if chance == 100.0 else "ELIMINATED"
        else:
            # No performance probabilities are assumed. This is a deterministic
            # mathematical index: points already secured / total personal ceiling.
            chance = 100.0 * points / maximum if maximum > 0 else 0.0
            chance = max(0.0, min(99.9, chance))
            state = "ALIVE"

        rows.append({
            "name": name,
            "points": points,
            "maximum": maximum,
            "chance": round(chance, 1),
            "state": state,
        })

    return sorted(rows, key=lambda x: (-x["chance"], -x["points"], x["name"].casefold()))


def _calculate(guild_id: str, season: int, rounds: int, sprints: int, division: str | None) -> dict[str, Any]:
    races, results = get_analytics_snapshot(guild_id, season)
    races, results = filter_race_division(races, results, division)
    standings = championship_standings(results, races, season)
    scoring = standings["scoring"]
    df = _future_cap(scoring, rounds, sprints, 1)
    driver_future = {str(x["name"]).casefold(): df for x in standings["drivers"]}

    counts = _team_driver_counts(sheets.get_all_members_live(), results, division)
    team_future = {
        str(x["name"]).casefold(): _future_cap(
            scoring, rounds, sprints, counts.get(str(x["name"]).casefold(), 1)
        )
        for x in standings["teams"]
    }
    return {
        "season": season, "division": division or "Semua", "rounds": rounds, "sprints": sprints,
        "scoring": scoring,
        "drivers": _chance_rows(standings["drivers"], driver_future),
        "teams": _chance_rows(standings["teams"], team_future),
    }


def _lines(rows: list[dict[str, Any]], limit: int = 15) -> str:
    marks = {"CLINCHED": "🏆", "ELIMINATED": "❌", "ALIVE": "•"}
    return "\n".join(
        f"{i}. **{x['name']}** — {x['chance']:.1f}% · {x['points']} pts · max {x['maximum']} {marks[x['state']]}"
        for i, x in enumerate(rows[:limit], 1)
    ) or "Belum ada data championship."


def _embed(data: dict[str, Any]) -> discord.Embed:
    scoring = data["scoring"]
    embed = discord.Embed(
        title=f"Championship Chance — S{data['season']} • {data['division']}",
        description=(
            f"Sisa **{data['rounds']} round** + **{data['sprints']} sprint**. "
            f"GP max P1: **{max(scoring.get('gp_points', []), default=0)}** + Pole **{scoring.get('pole_bonus', 0)}** · "
            f"Sprint max P1: **{max(scoring.get('sprint_points', []), default=0)}**.\n\n"
            "Persentase adalah **chance index matematis**, bukan probabilitas performa. "
            "100% hanya saat juara sudah terkunci; 0% saat sudah gugur secara matematis."
        ),
        color=discord.Color.gold(),
    )
    embed.add_field(name="WDC", value=_lines(data["drivers"]), inline=False)
    embed.add_field(name="WCC", value=_lines(data["teams"]), inline=False)
    return embed


class ChampionshipChance(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="championship-chance", description="Lihat indeks peluang matematis WDC dan WCC.")
    @app_commands.choices(division=DIVISIONS)
    @app_commands.describe(division="Opsional: batasi hasil ke satu division.")
    @app_commands.guild_only()
    async def championship_chance(self, interaction: discord.Interaction, division: app_commands.Choice[str] | None = None):
        await interaction.response.defer(thinking=True)
        guild_id, season = str(interaction.guild_id), await asyncio.to_thread(_season_number)
        cfg = await asyncio.to_thread(get_config, guild_id, season)
        if not cfg:
            await interaction.followup.send(
                "Admin belum mengatur sisa round dan Sprint untuk season ini.",
                ephemeral=True,
            )
            return
        divisions = [division.value] if division else ["Premio", "Zwei"]
        try:
            data_list = []
            for target_division in divisions:
                data_list.append(await asyncio.to_thread(
                    _calculate,
                    guild_id,
                    season,
                    cfg["remaining_rounds"],
                    cfg["remaining_sprints"],
                    target_division,
                ))
        except Exception as exc:
            await interaction.followup.send(
                f"Championship Chance gagal membaca data: {type(exc).__name__}: {exc}",
                ephemeral=True,
            )
            return
        await interaction.followup.send(embeds=[_embed(data) for data in data_list])


async def setup(bot: commands.Bot):
    await bot.add_cog(ChampionshipChance(bot))
