import discord
from discord import app_commands
from discord.ext import commands

from sheets import get_leaderboard_data, is_admin_member


MAX_MESSAGE_LENGTH = 1900


def _fmt(value):
    if float(value).is_integer():
        return str(int(value))
    return f"{value:g}"


def _chunk_lines(lines: list[str], max_length: int = MAX_MESSAGE_LENGTH) -> list[str]:
    chunks = []
    current = ""

    for line in lines:
        if not current:
            current = line
            continue

        candidate = f"{current}\n{line}"
        if len(candidate) <= max_length:
            current = candidate
        else:
            chunks.append(current)
            current = line

    if current:
        chunks.append(current)

    return chunks


def _team_messages(rows: list[dict]) -> list[str]:
    lines = [
        "**🏆 TEAM LEADERBOARD — TOTAL UPGRADE**",
        "",
    ]
    for rank, item in enumerate(rows, start=1):
        lines.append(
            f"**{rank}.** {item['team']} — **{_fmt(item['total_upgrade'])}**"
        )
    return _chunk_lines(lines)


def _driver_messages(rows: list[dict]) -> list[str]:
    lines = [
        "**🏎️ DRIVER LEADERBOARD — TOTAL UPGRADE**",
        "",
    ]
    for rank, item in enumerate(rows, start=1):
        lines.append(
            f"**{rank}.** {item['driver']} — {item['team']} — **{_fmt(item['total_upgrade'])}**"
        )
    return _chunk_lines(lines)


class Leaderboard(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(
        name="leaderboard",
        description="Tampilkan leaderboard Team dan Driver.",
    )
    async def leaderboard(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)

        try:
            if not is_admin_member(str(interaction.user.id)):
                await interaction.followup.send(
                    "Khusus Admin yang bisa menjalankan /leaderboard.",
                    ephemeral=True,
                )
                return

            data = get_leaderboard_data()

            team_messages = _team_messages(data["teams"])
            driver_messages = _driver_messages(data["drivers"])

            if not data["teams"] and not data["drivers"]:
                await interaction.followup.send(
                    "Data Leaderboard kosong.",
                    ephemeral=True,
                )
                return

            first = True
            for message in team_messages:
                await interaction.followup.send(
                    message,
                    ephemeral=False,
                )
                first = False

            for message in driver_messages:
                await interaction.followup.send(
                    message,
                    ephemeral=False,
                )

        except Exception:
            await interaction.followup.send(
                "Gagal membaca data Leaderboard.",
                ephemeral=True,
            )


async def setup(bot: commands.Bot):
    await bot.add_cog(Leaderboard(bot))
