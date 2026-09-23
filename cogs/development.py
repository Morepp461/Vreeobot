import discord
from discord import app_commands
from discord.ext import commands

from sheets import get_member_development_access


def _fmt(value):
    if value is None:
        return "-"
    if float(value).is_integer():
        return str(int(value))
    return f"{value:g}"


class Development(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="development", description="Lihat Development yang bisa kamu akses.")
    async def development(self, interaction: discord.Interaction):
        access = get_member_development_access(str(interaction.user.id))
        if not access:
            await interaction.response.send_message(
                "Akun kamu belum punya akses Development.",
                ephemeral=True,
            )
            return

        member = access["member"]
        data = access["development"]
        embed = discord.Embed(title="Development", color=discord.Color.blue())

        if access["scope"] == "driver":
            embed.description = f"**Driver:** {member['name']}\n**Available DDP:** {_fmt(data['available_dp'])}"
            lines = ["**Driver Skill** | **Nilai Awal** | **Nilai Akhir**"]
            for item in data["skills"]:
                lines.append(f"{item['name']} | {_fmt(item['initial'])} | {_fmt(item['final'])}")
        else:
            embed.description = (
                f"**Team:** {member['team']}\n"
                f"**Available TDP:** {_fmt(data['available_dp'])}"
            )
            lines = ["**Car Part** | **Nilai Awal** | **Nilai Akhir**"]
            for item in data["parts"]:
                lines.append(f"{item['name']} | {_fmt(item['initial'])} | {_fmt(item['final'])}")

        embed.add_field(name="Stats", value="\n".join(lines), inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(Development(bot))
