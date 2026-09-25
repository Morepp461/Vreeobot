from __future__ import annotations

import asyncio
import random
from datetime import datetime

import discord
from discord.ext import commands, tasks
from discord import app_commands

import sheets
from paddock_data import (
    add_story,
    get_paddock_config,
    get_published_count_today,
    get_queued_stories,
    get_social_channels,
    get_social_team_by_channel,
    mark_story_published,
    upsert_paddock_config,
    upsert_social_channel,
)
from paddock_graphics import render_paddock_news


class PaddockNews(commands.GroupCog, name="paddock"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.daily_targets: dict[str, tuple[str, int]] = {}
        super().__init__()

    async def cog_load(self):
        self.publisher.start()

    def cog_unload(self):
        self.publisher.cancel()

    def _article_from_message(self, message: discord.Message, source_type: str, team: str | None):
        content = (message.content or "").strip()
        has_image = any(
            (a.content_type or "").startswith("image/")
            for a in message.attachments
        )
        if source_type == "FIA":
            title = "FIA RILIS PENGUMUMAN BARU"
            body = content or "FIA baru saja merilis pengumuman resmi terkait jalannya kejuaraan."
            if has_image:
                body += " Pengumuman ini juga dilengkapi materi visual dari FIA."
            return title, body

        display_team = team or message.author.display_name
        if content:
            title = f"UPDATE BARU DARI {display_team.upper()}"
            body = f"{display_team} membagikan update baru di Vreeo Pedia.\n\n{content}"
        else:
            title = f"TEASER BARU DARI {display_team.upper()}"
            body = (
                f"{display_team} baru saja mengunggah materi baru di Vreeo Pedia. "
                "Detail lengkapnya belum dijelaskan di postingan tersebut."
            )
        if has_image:
            body += " Postingan ini menyertakan materi visual dari tim."
        return title, body

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.guild is None or message.author.bot:
            return
        guild_id = str(message.guild.id)
        cfg = await asyncio.to_thread(get_paddock_config, guild_id)
        if not cfg["fia_channel_id"] and not cfg["news_channel_id"]:
            return

        source_type = None
        team = None
        if cfg["fia_channel_id"] == str(message.channel.id):
            source_type = "FIA"
        else:
            team = await asyncio.to_thread(get_social_team_by_channel, guild_id, str(message.channel.id))
            if team:
                source_type = "VREEO PEDIA"
        if not source_type:
            return

        title, body = self._article_from_message(message, source_type, team)
        story_id = await asyncio.to_thread(
            add_story,
            guild_id,
            source_type,
            str(message.channel.id),
            str(message.id),
            team or "",
            title,
            body,
            any((a.content_type or "").startswith("image/") for a in message.attachments),
        )
        # Source events are queued first; the publisher spaces them through the day.

    async def _try_publish(self, guild_id: str, story_id: str | None = None, immediate: bool = False):
        cfg = await asyncio.to_thread(get_paddock_config, guild_id)
        if not cfg["news_channel_id"]:
            return
        count = await asyncio.to_thread(get_published_count_today, guild_id)
        if not immediate:
            target = self.daily_targets.get(guild_id)
            if target is None or target[0] != datetime.now(sheets.WIB).strftime("%Y-%m-%d"):
                target = (datetime.now(sheets.WIB).strftime("%Y-%m-%d"), random.randint(2, 4))
                self.daily_targets[guild_id] = target
            if count >= target[1]:
                return

        stories = await asyncio.to_thread(get_queued_stories, guild_id, 10)
        if story_id:
            stories = [s for s in stories if s["story_id"] == story_id] or stories
        if not stories:
            return
        story = stories[0]
        channel = self.bot.get_channel(int(cfg["news_channel_id"]))
        if channel is None:
            return

        image_bytes = None
        source_channel = self.bot.get_channel(int(story["source_channel_id"]))
        if source_channel:
            try:
                source_message = await source_channel.fetch_message(int(story["source_message_id"]))
                attachment = next(
                    (a for a in source_message.attachments if (a.content_type or "").startswith("image/")),
                    None,
                )
                if attachment:
                    image_bytes = await attachment.read()
            except (discord.HTTPException, ValueError):
                image_bytes = None

        graphic = await asyncio.to_thread(
            render_paddock_news,
            story["title"],
            story["body"],
            story["source_type"],
            story["team"],
            image_bytes,
        )
        await channel.send(
            file=discord.File(graphic, filename="vree-paddock.png"),
            allowed_mentions=discord.AllowedMentions.none(),
        )
        await asyncio.to_thread(mark_story_published, story["story_id"])

    @tasks.loop(minutes=20)
    async def publisher(self):
        await self.bot.wait_until_ready()
        for guild in self.bot.guilds:
            try:
                await self._try_publish(str(guild.id))
            except Exception as exc:
                print(f"Paddock publisher error in guild {guild.id}: {exc}")

    @publisher.before_loop
    async def before_publisher(self):
        await self.bot.wait_until_ready()

    @app_commands.command(name="set-fia", description="Admin: set channel FIA Announcement.")
    @app_commands.checks.has_permissions(administrator=True)
    async def set_fia(self, interaction: discord.Interaction, channel: discord.TextChannel):
        await interaction.response.defer(ephemeral=True)
        await asyncio.to_thread(upsert_paddock_config, str(interaction.guild_id), fia_channel_id=str(channel.id))
        await interaction.followup.send(f"FIA Announcement: {channel.mention} ✅", ephemeral=True)

    @app_commands.command(name="set-news", description="Admin: set channel Vree Paddock.")
    @app_commands.checks.has_permissions(administrator=True)
    async def set_news(self, interaction: discord.Interaction, channel: discord.TextChannel):
        await interaction.response.defer(ephemeral=True)
        await asyncio.to_thread(upsert_paddock_config, str(interaction.guild_id), news_channel_id=str(channel.id))
        await interaction.followup.send(f"Vree Paddock: {channel.mention} ✅", ephemeral=True)

    @app_commands.command(name="set-team-social", description="Admin: hubungkan post Forum Vreeo Pedia dengan team.")
    @app_commands.checks.has_permissions(administrator=True)
    async def set_team_social(
        self,
        interaction: discord.Interaction,
        team: str,
        post: discord.Thread,
    ):
        await interaction.response.defer(ephemeral=True)
        if not isinstance(post.parent, discord.ForumChannel):
            await interaction.followup.send("Post Vreeo Pedia harus berasal dari Forum Channel.", ephemeral=True)
            return
        targets = await asyncio.to_thread(sheets.get_admin_development_targets)
        team_map = {x.casefold(): x for x in targets["teams"]}
        canonical = team_map.get(team.strip().casefold())
        if not canonical:
            await interaction.followup.send("Nama team tidak ditemukan di Development Members.", ephemeral=True)
            return
        await asyncio.to_thread(
            upsert_social_channel,
            str(interaction.guild_id),
            canonical,
            str(post.id),
        )
        await interaction.followup.send(
            f"Vreeo Pedia **{canonical}** → {post.mention} ✅",
            ephemeral=True,
        )

    @app_commands.command(name="status", description="Admin: lihat konfigurasi Paddock News.")
    @app_commands.checks.has_permissions(administrator=True)
    async def status(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        guild_id = str(interaction.guild_id)
        cfg = await asyncio.to_thread(get_paddock_config, guild_id)
        social = await asyncio.to_thread(get_social_channels, guild_id)
        fia = f"<#{cfg['fia_channel_id']}>" if cfg["fia_channel_id"] else "belum di-set"
        news = f"<#{cfg['news_channel_id']}>" if cfg["news_channel_id"] else "belum di-set"
        socials = "\n".join(f"• {x['team']}: <#{x['channel_id']}> (post)" for x in social) or "belum ada"
        await interaction.followup.send(
            f"**Vree Paddock Configuration**\nFIA: {fia}\nNews: {news}\n**Vreeo Pedia:**\n{socials}",
            ephemeral=True,
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(PaddockNews(bot))
