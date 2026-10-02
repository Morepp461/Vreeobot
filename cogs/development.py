import asyncio

import discord
from discord import app_commands
from discord.ext import commands

from sheets import (
    get_admin_development_targets,
    get_member_development_access,
    read_driver_development,
    read_team_development,
)


def _fmt(value):
    if value is None:
        return "-"
    if float(value).is_integer():
        return str(int(value))
    return f"{value:g}"


def _build_embed(scope: str, name: str, data: dict) -> discord.Embed:
    embed = discord.Embed(title="Development", color=discord.Color.blue())
    if scope == "driver":
        embed.description = f"**Driver:** {name}\n**Dev Point:** {_fmt(data['dev_point'])}\n**Used DDP:** {_fmt(data['used_dp'])}\n**Available DDP:** {_fmt(data['available_dp'])}"
        lines = ["**Driver Skill** | **Nilai Awal** | **Nilai Akhir**"]
        for item in data["skills"]:
            lines.append(f"{item['name']} | {_fmt(item['initial'])} | {_fmt(item['final'])}")
    else:
        embed.description = f"**Team:** {name}\n**Dev Point:** {_fmt(data['dev_point'])}\n**Used TDP:** {_fmt(data['used_dp'])}\n**Available TDP:** {_fmt(data['available_dp'])}"

        premio_remaining = max(0, (data["premio_cap"] or 0) - (data["premio_used"] or 0))
        zwei_remaining = max(0, (data["zwei_cap"] or 0) - (data["zwei_used"] or 0))
        premio_lines = [
            f"**Cap:** {_fmt(data['premio_cap'])} | **Used TDP:** {_fmt(data['premio_used'])} | **Cap Remaining:** {_fmt(premio_remaining)}",
            f"**Available TDP:** {_fmt(data['available_dp'])}",
            "",
            "**Car Part** | **Nilai Awal** | **Nilai Akhir**",
        ]
        for item in data["parts"]:
            premio_lines.append(f"{item['name']} | {_fmt(item['initial'])} | {_fmt(item['final'])}")
        embed.add_field(name="PREMIO", value="\n".join(premio_lines), inline=False)

        zwei_lines = [
            f"**Cap:** {_fmt(data['zwei_cap'])} | **Used TDP:** {_fmt(data['zwei_used'])} | **Cap Remaining:** {_fmt(zwei_remaining)}",
            f"**Available TDP:** {_fmt(data['available_dp'])}",
            "",
            "**Car Part** | **Nilai Awal** | **Nilai Akhir**",
        ]
        for item in data["zwei_parts"]:
            zwei_lines.append(f"{item['name']} | {_fmt(item['initial'])} | {_fmt(item['final'])}")
        embed.add_field(name="ZWEI", value="\n".join(zwei_lines), inline=False)
        return embed
    embed.add_field(name="Stats", value="\n".join(lines), inline=False)
    return embed


class AdminDevelopmentSelect(discord.ui.Select):
    def __init__(self, scope: str, names: list[str]):
        self.scope = scope
        options = [
            discord.SelectOption(label=name[:100], value=name)
            for name in names[:25]
        ]
        super().__init__(
            placeholder=f"Pilih {'team' if scope == 'team' else 'driver'}...",
            options=options,
        )

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer()
        if self.scope == "team":
            data = await asyncio.to_thread(read_team_development, self.values[0])
        else:
            data = await asyncio.to_thread(read_driver_development, self.values[0])
        await interaction.edit_original_response(
            embed=_build_embed(self.scope, self.values[0], data),
            view=self.view,
        )


class AdminDevelopmentView(discord.ui.View):
    def __init__(self, teams: list[str], drivers: list[str]):
        super().__init__(timeout=180)
        if teams:
            self.add_item(AdminDevelopmentSelect("team", teams))
        if drivers:
            self.add_item(AdminDevelopmentSelect("driver", drivers))


class Development(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="development", description="Lihat Development yang bisa kamu akses.")
    async def development(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)

        access = await asyncio.to_thread(
            get_member_development_access,
            str(interaction.user.id),
        )
        if not access:
            await interaction.followup.send(
                "Akun kamu belum punya akses Development.",
                ephemeral=True,
            )
            return

        member = access["member"]

        if access["scope"] == "admin":
            targets = access["targets"]
            if not targets["teams"] and not targets["drivers"]:
                await interaction.followup.send(
                    "Belum ada data Team/Driver Development.",
                    ephemeral=True,
                )
                return
            embed = discord.Embed(
                title="Development Admin",
                description="Pilih target Development dari dropdown di bawah.",
                color=discord.Color.blue(),
            )
            await interaction.followup.send(
                embed=embed,
                view=AdminDevelopmentView(targets["teams"], targets["drivers"]),
                ephemeral=True,
            )
            return

        data = access["development"]
        if access["scope"] == "driver":
            embed = _build_embed("driver", member["name"], data)
        else:
            embed = _build_embed("team", member["team"], data)

        await interaction.followup.send(embed=embed, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(Development(bot))
