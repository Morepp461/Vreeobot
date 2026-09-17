from __future__ import annotations

import asyncio

import discord
from discord import app_commands
from discord.ext import commands, tasks

import sheets


def _parse_emojis(text: str) -> list[str]:
    """Emoji dipisah pakai spasi. Support unicode emoji & custom emoji server (<:nama:id>)."""
    return [e for e in text.split() if e]


class AutoReact(commands.GroupCog, name="autoreact"):
    """Atur auto-react emoji per channel, lewat /autoreact ..."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.cache: dict[str, dict[str, list[str]]] = {}
        super().__init__()

    async def cog_load(self):
        await self._refresh_cache()
        self.refresh_loop.start()

    def cog_unload(self):
        self.refresh_loop.cancel()

    async def _refresh_cache(self):
        try:
            self.cache = await asyncio.to_thread(sheets.get_all_autoreact_config)
        except Exception as e:
            print(f"Gagal refresh autoreact cache: {e}")

    @tasks.loop(minutes=5)
    async def refresh_loop(self):
        # Sinkron ulang tiap 5 menit, jaga-jaga kalau ada perubahan dari luar bot.
        await self._refresh_cache()

    @refresh_loop.before_loop
    async def before_refresh_loop(self):
        await self.bot.wait_until_ready()

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot or message.guild is None:
            return

        emojis = self.cache.get(str(message.guild.id), {}).get(str(message.channel.id))
        if not emojis:
            return

        for emoji in emojis:
            try:
                await message.add_reaction(emoji)
            except discord.HTTPException:
                # emoji gak valid / bot gak akses ke custom emoji itu / dll -> skip, lanjut aja
                continue

    @app_commands.command(name="set", description="Set daftar emoji auto-react di 1 channel (ganti yang lama, pisah spasi)")
    @app_commands.checks.has_permissions(administrator=True)
    async def set_channel(self, interaction: discord.Interaction, channel: discord.TextChannel, emojis: str):
        await interaction.response.defer(ephemeral=True, thinking=False)
        emoji_list = _parse_emojis(emojis)
        if not emoji_list:
            await interaction.followup.send("Gak ada emoji yang ke-detect di input itu.", ephemeral=True)
            return

        guild_id = str(interaction.guild_id)
        channel_id = str(channel.id)
        await asyncio.to_thread(sheets.upsert_autoreact_channel, guild_id, channel_id, emoji_list)
        self.cache.setdefault(guild_id, {})[channel_id] = emoji_list

        await interaction.followup.send(
            f"Auto-react di {channel.mention} di-set: {' '.join(emoji_list)} ✅", ephemeral=True
        )

    @app_commands.command(name="add-emoji", description="Tambah 1+ emoji ke channel yang udah ada auto-react-nya")
    @app_commands.checks.has_permissions(administrator=True)
    async def add_emoji(self, interaction: discord.Interaction, channel: discord.TextChannel, emoji: str):
        await interaction.response.defer(ephemeral=True, thinking=False)
        new_emoji = _parse_emojis(emoji)
        if not new_emoji:
            await interaction.followup.send("Emoji-nya gak valid.", ephemeral=True)
            return

        guild_id = str(interaction.guild_id)
        channel_id = str(channel.id)
        current = self.cache.get(guild_id, {}).get(channel_id, [])
        updated = current + [e for e in new_emoji if e not in current]

        await asyncio.to_thread(sheets.upsert_autoreact_channel, guild_id, channel_id, updated)
        self.cache.setdefault(guild_id, {})[channel_id] = updated

        await interaction.followup.send(
            f"Ditambahin ke {channel.mention}. Sekarang: {' '.join(updated)} ✅", ephemeral=True
        )

    @app_commands.command(name="remove-channel", description="Matiin auto-react di 1 channel")
    @app_commands.checks.has_permissions(administrator=True)
    async def remove_channel(self, interaction: discord.Interaction, channel: discord.TextChannel):
        await interaction.response.defer(ephemeral=True, thinking=False)
        guild_id = str(interaction.guild_id)
        channel_id = str(channel.id)

        await asyncio.to_thread(sheets.remove_autoreact_channel, guild_id, channel_id)
        self.cache.get(guild_id, {}).pop(channel_id, None)

        await interaction.followup.send(f"Auto-react di {channel.mention} dimatiin ✅", ephemeral=True)

    @app_commands.command(name="list", description="Lihat semua channel yang ada auto-react-nya")
    async def list_channels(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=False)
        cfg = self.cache.get(str(interaction.guild_id), {})
        if not cfg:
            await interaction.followup.send("Belum ada channel yang di-set auto-react.", ephemeral=True)
            return

        lines = [f"<#{channel_id}>: {' '.join(emojis)}" for channel_id, emojis in cfg.items()]
        await interaction.followup.send("**Auto-React Channels**\n" + "\n".join(lines), ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(AutoReact(bot))
