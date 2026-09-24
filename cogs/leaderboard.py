import discord
from discord import app_commands
from discord.ext import commands

from sheets import get_leaderboard_data, is_admin_member


MAX_MESSAGE_LENGTH = 1900


def _fmt(value):
    if float(value).is_integer():
        return str(int(value))
    return f"{value:g}"


def _medal(rank: int) -> str:
    return {
        1: "🥇",
        2: "🥈",
        3: "🥉",
    }.get(rank, f"**{rank}.**")


def _standings_lines(rows: list[dict], kind: str) -> list[str]:
    lines = []

    for rank, item in enumerate(rows, start=1):
        medal = _medal(rank)
        total = _fmt(item["total_upgrade"])

        if kind == "team":
            lines.append(
                f"{medal}  **{item['team']}**  ·  **{total} UP**"
            )
        else:
            lines.append(
                f"{medal}  **{item['driver']}**  ·  {item['team']}  ·  **{total} UP**"
            )

    return lines


def _build_team_embed(rows: list[dict]) -> discord.Embed:
    embed = discord.Embed(
        title="🏆  DEVELOPMENT CHAMPIONSHIP",
        description="### 🏁 TEAM STANDINGS\\n\\n"
        + ("\\n".join(_standings_lines(rows, "team")) or "_Belum ada data team._"),
        color=discord.Color.gold(),
    )
    embed.set_footer(text=f"{len(rows)} team • Total Upgrade")
    return embed


def _build_driver_embed(rows: list[dict]) -> discord.Embed:
    embed = discord.Embed(
        title="🏎️  DRIVER STANDINGS",
        description="\\n".join(_standings_lines(rows, "driver"))
        or "_Belum ada data driver._",
        color=discord.Color.dark_grey(),
    )
    embed.set_footer(text=f"{len(rows)} driver • Total Upgrade")
    return embed


class Leaderboard(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(
        name="leaderboard",
        description="Tampilkan leaderboard Team dan Driver.",
    )
    async def leaderboard(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=False)

        try:
            if not is_admin_member(str(interaction.user.id)):
                await interaction.followup.send(
                    "Khusus Admin yang bisa menjalankan /leaderboard.",
                    ephemeral=True,
                )
                return

            data = get_leaderboard_data()

            if not data["teams"] and not data["drivers"]:
                await interaction.followup.send(
                    "Data Leaderboard kosong.",
                    ephemeral=True,
                )
                return

            await interaction.followup.send(
                embeds=[
                    _build_team_embed(data["teams"]),
                    _build_driver_embed(data["drivers"]),
                ],
                ephemeral=False,
            )

        except Exception:
            await interaction.followup.send(
                "Gagal membaca data Leaderboard.",
                ephemeral=True,
            )


async def setup(bot: commands.Bot):
    await bot.add_cog(Leaderboard(bot))
