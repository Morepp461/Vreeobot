import asyncio

import discord
from discord import app_commands
from discord.ext import commands

import sheets
from premium_data import archive_current_season


class Tutup(commands.GroupCog, name="tutup"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        super().__init__()

    @app_commands.command(name="season", description="Admin: tutup season dan rollover nilai Development.")
    async def season(self, interaction: discord.Interaction):
        allowed = await asyncio.to_thread(sheets.is_admin_member, str(interaction.user.id))
        if not allowed:
            await interaction.response.send_message("Khusus Admin.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        try:
            cfg = await asyncio.to_thread(sheets.get_development_config)
            if cfg["open"]:
                await interaction.followup.send(
                    "Tutup Development/Balance terlebih dahulu sebelum /tutup season.",
                    ephemeral=True,
                )
                return

            # Archive the season before rollover. If archiving fails, the rollover
            # is aborted so historical records are never silently lost.
            await asyncio.to_thread(archive_current_season)
            result = await asyncio.to_thread(sheets.close_development_season)
        except ValueError as e:
            await interaction.followup.send(str(e), ephemeral=True)
            return
        except Exception:
            await interaction.followup.send(
                "Rollover season gagal. Tidak ada perubahan yang boleh dianggap berhasil.",
                ephemeral=True,
            )
            return

        await interaction.followup.send(
            f"Season berhasil ditutup dan di-rollover. Season aktif berikutnya: **{result['season']}**. "
            f"Team: {result['teams']}, Driver: {result['drivers']}. Development tetap CLOSED. 🔒",
            ephemeral=True,
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(Tutup(bot))
