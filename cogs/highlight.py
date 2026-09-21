from __future__ import annotations

import asyncio

import discord
from discord import app_commands
from discord.ext import commands

import sheets


class Highlight(commands.GroupCog, name="highlight"):
    """Auto-repost pesan populer ke channel highlight, lewat /highlight ..."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.watch_cache: dict[str, dict[str, int]] = {}
        self.posted_message_ids: set[int] = set()  # cegah repost dobel (reset kalau bot restart)
        super().__init__()

    async def cog_load(self):
        await self._refresh_cache()

    async def _refresh_cache(self):
        try:
            self.watch_cache = await asyncio.to_thread(sheets.get_all_highlight_watch)
        except Exception as e:
            print(f"Gagal refresh highlight cache: {e}")

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        if payload.guild_id is None:
            return

        guild_id, channel_id = str(payload.guild_id), str(payload.channel_id)
        threshold = self.watch_cache.get(guild_id, {}).get(channel_id)
        if threshold is None:
            return
        if payload.message_id in self.posted_message_ids:
            return

        guild = self.bot.get_guild(payload.guild_id)
        if guild is None:
            return
        channel = guild.get_channel(payload.channel_id)
        if channel is None:
            return

        try:
            message = await channel.fetch_message(payload.message_id)
        except discord.HTTPException:
            return

        total_reactions = sum(r.count for r in message.reactions)
        if total_reactions < threshold:
            return

        cfg = await asyncio.to_thread(sheets.get_guild_config, guild_id)
        highlight_channel_id = cfg.get("highlight_channel_id") if cfg else ""
        if not highlight_channel_id:
            return
        target_channel = guild.get_channel(int(highlight_channel_id))
        if target_channel is None:
            return

        self.posted_message_ids.add(payload.message_id)

        top_emoji = max(message.reactions, key=lambda r: r.count)
        embed = discord.Embed(
            description=message.content or "*(gak ada teks, cek attachment/link di bawah)*",
            color=discord.Color.gold(),
        )
        embed.set_author(
            name=message.author.display_name,
            icon_url=message.author.display_avatar.url if message.author.display_avatar else None,
        )
        embed.add_field(name="Reaksi", value=f"{top_emoji.emoji} x{total_reactions}", inline=True)
        embed.add_field(name="Sumber", value=f"[Lompat ke pesan]({message.jump_url})", inline=True)
        if message.attachments and message.attachments[0].content_type and message.attachments[0].content_type.startswith("image/"):
            embed.set_image(url=message.attachments[0].url)
        embed.set_footer(text=f"#{message.channel.name}")

        try:
            await target_channel.send(embed=embed)
        except discord.HTTPException:
            pass

    @app_commands.command(name="set-channel", description="Set channel tujuan repost highlight")
    @app_commands.checks.has_permissions(administrator=True)
    async def set_channel(self, interaction: discord.Interaction, channel: discord.TextChannel):
        await interaction.response.defer(ephemeral=True, thinking=False)
        await asyncio.to_thread(sheets.upsert_guild_config, str(interaction.guild_id), highlight_channel_id=channel.id)
        await interaction.followup.send(f"Channel highlight di-set ke {channel.mention} ✅", ephemeral=True)

    @app_commands.command(name="watch", description="Pantau 1 channel: pesan yang reaksinya nyampe threshold otomatis di-repost")
    @app_commands.checks.has_permissions(administrator=True)
    async def watch(self, interaction: discord.Interaction, channel: discord.TextChannel, threshold: app_commands.Range[int, 1, 100] = 5):
        await interaction.response.defer(ephemeral=True, thinking=False)
        guild_id = str(interaction.guild_id)
        await asyncio.to_thread(sheets.upsert_highlight_watch, guild_id, str(channel.id), threshold)
        self.watch_cache.setdefault(guild_id, {})[str(channel.id)] = threshold
        await interaction.followup.send(
            f"{channel.mention} sekarang dipantau, minimal **{threshold} reaksi** buat auto-repost ✅", ephemeral=True
        )

    @app_commands.command(name="unwatch", description="Berhenti pantau 1 channel")
    @app_commands.checks.has_permissions(administrator=True)
    async def unwatch(self, interaction: discord.Interaction, channel: discord.TextChannel):
        await interaction.response.defer(ephemeral=True, thinking=False)
        guild_id = str(interaction.guild_id)
        await asyncio.to_thread(sheets.remove_highlight_watch, guild_id, str(channel.id))
        self.watch_cache.get(guild_id, {}).pop(str(channel.id), None)
        await interaction.followup.send(f"Berhenti pantau {channel.mention} ✅", ephemeral=True)

    @app_commands.command(name="list", description="Lihat channel yang lagi dipantau + threshold-nya")
    async def list_watch(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=False)
        guild_id = str(interaction.guild_id)
        watched = self.watch_cache.get(guild_id, {})
        cfg = await asyncio.to_thread(sheets.get_guild_config, guild_id)
        target = f"<#{cfg['highlight_channel_id']}>" if cfg and cfg.get("highlight_channel_id") else "belum di-set"

        if not watched:
            await interaction.followup.send(f"Channel tujuan: {target}\nBelum ada channel yang dipantau.", ephemeral=True)
            return

        lines = [f"<#{cid}>: min {th} reaksi" for cid, th in watched.items()]
        await interaction.followup.send(
            f"Channel tujuan highlight: {target}\n**Dipantau:**\n" + "\n".join(lines), ephemeral=True
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(Highlight(bot))
