from __future__ import annotations

import asyncio
import random
from datetime import datetime

import discord
from discord.ext import commands, tasks
from discord import app_commands

import sheets
from paddock_data import (
    add_paddock_channel,
    add_story,
    get_paddock_config,
    get_published_count_today,
    get_queued_stories,
    mark_story_published,
    remove_paddock_channel,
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

    def _article_from_message(
        self,
        message: discord.Message,
        source_label: str,
        team: str | None,
    ):
        content = (message.content or "").strip()
        has_image = any(
            (a.content_type or "").startswith("image/")
            for a in message.attachments
        )

        # Teks hanya boleh masuk antrean berita jika minimal 100 karakter.
        # Postingan dengan gambar tetap bisa menjadi bahan berita walau tanpa teks.
        if not content and not has_image:
            return None, None
        if content and len(content) < 100 and not has_image:
            return None, None

        label = source_label.strip() or "PADDOCK SOURCE"
        author_name = team or message.author.display_name
        created_at = message.created_at.astimezone(sheets.WIB).strftime("%d %B %Y, %H:%M WIB")

        if content:
            title = f"UPDATE DARI {author_name.upper()}"
            what = content
        else:
            title = f"MATERI VISUAL DARI {author_name.upper()}"
            what = "Materi visual dibagikan sebagai bagian dari update sumber."

        # Susun berita dengan 5W1H tanpa mengarang fakta yang tidak ada di sumber.
        body = (
            f"**WHAT:** {what}\n"
            f"**WHO:** {author_name}\n"
            f"**WHEN:** {created_at}\n"
            f"**WHERE:** {label}\n"
            f"**WHY:** Tidak dijelaskan secara eksplisit dalam materi sumber.\n"
            f"**HOW:** Materi dibagikan melalui {label}."
        )
        if has_image:
            body += "\n\nPostingan menyertakan materi visual dari sumber."
        return title, body

    async def _resolve_source(self, message: discord.Message, cfg: dict):
        source_by_channel = {
            item["channel_id"]: item
            for item in cfg["source_channels"]
        }

        direct = source_by_channel.get(str(message.channel.id))
        if direct and not isinstance(message.channel, discord.Thread):
            return direct["label"], None

        # Forum source: Discord represents each forum post as a Thread.
        # Only the starter post is eligible, and only Team Owner / Principal
        # members are allowed to generate a Paddock story from it.
        if isinstance(message.channel, discord.Thread):
            parent = message.channel.parent
            parent_id = str(parent.id) if parent else str(message.channel.parent_id or "")
            configured = source_by_channel.get(parent_id)
            if not configured or message.id != message.channel.id:
                return None, None

            member = await asyncio.to_thread(
                sheets.get_member_by_discord_id,
                str(message.author.id),
            )
            if not member:
                return None, None

            status = member.get("status", "").strip().lower()
            if status not in {"", "active"}:
                return None, None

            role = member.get("role", "").strip().lower()
            category = member.get("category", "").strip().lower()

            # Forum starter posts are restricted to Team Owner / Principal.
            is_team_owner = role in {"owner", "team owner"} or category in {"team owner"}
            is_principal = role == "principal" or category == "principal"
            if not (is_team_owner or is_principal):
                return None, None

            team = member.get("team", "").strip() or None
            if not team:
                return None, None

            return configured["label"], team

        return None, None

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.guild is None or message.author.bot:
            return

        guild_id = str(message.guild.id)
        cfg = await asyncio.to_thread(get_paddock_config, guild_id)
        if not cfg["source_channels"] or not cfg["output_channels"]:
            return

        source_label, team = await self._resolve_source(message, cfg)
        if source_label is None:
            return

        title, body = self._article_from_message(message, source_label, team)
        await asyncio.to_thread(
            add_story,
            guild_id,
            source_label,
            str(message.channel.id),
            str(message.id),
            team or "",
            title,
            body,
            any((a.content_type or "").startswith("image/") for a in message.attachments),
        )

    async def _try_publish(
        self,
        guild_id: str,
        story_id: str | None = None,
        immediate: bool = False,
    ):
        cfg = await asyncio.to_thread(get_paddock_config, guild_id)
        output_ids = [item["channel_id"] for item in cfg["output_channels"]]
        if not output_ids:
            return

        count = await asyncio.to_thread(get_published_count_today, guild_id)
        if not immediate:
            target = self.daily_targets.get(guild_id)
            if target is None or target[0] != datetime.now(sheets.WIB).strftime("%Y-%m-%d"):
                target = (
                    datetime.now(sheets.WIB).strftime("%Y-%m-%d"),
                    random.randint(2, 4),
                )
                self.daily_targets[guild_id] = target
            if count >= target[1]:
                return

        stories = await asyncio.to_thread(get_queued_stories, guild_id, 10)
        if story_id:
            stories = [s for s in stories if s["story_id"] == story_id] or stories
        if not stories:
            return
        story = stories[0]

        channels: list[discord.abc.Messageable] = []
        for channel_id in output_ids:
            channel = self.bot.get_channel(int(channel_id))
            if channel is not None:
                channels.append(channel)
        if not channels:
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

        sent_any = False
        for channel in channels:
            try:
                await channel.send(
                    file=discord.File(graphic, filename="vree-paddock.png"),
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                sent_any = True
            except (discord.Forbidden, discord.HTTPException) as exc:
                print(f"Paddock output error in channel {getattr(channel, 'id', '?')}: {exc}")

        if sent_any:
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

    @app_commands.command(name="add-source", description="Tambah channel sumber Paddock.")
    @app_commands.checks.has_permissions(administrator=True)
    async def add_source(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel | discord.ForumChannel,
        label: str,
    ):
        await interaction.response.defer(ephemeral=True)
        added = await asyncio.to_thread(
            add_paddock_channel,
            str(interaction.guild_id),
            str(channel.id),
            "SOURCE",
            label,
        )
        if added:
            await interaction.followup.send(
                f"Source Paddock ditambahkan: {channel.mention} • label: **{label}** ✅",
                ephemeral=True,
            )
        else:
            await interaction.followup.send(
                f"Source {channel.mention} sudah terdaftar. ❌",
                ephemeral=True,
            )

    @app_commands.command(name="remove-source", description="Hapus channel sumber Paddock.")
    @app_commands.checks.has_permissions(administrator=True)
    async def remove_source(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel | discord.ForumChannel,
    ):
        await interaction.response.defer(ephemeral=True)
        removed = await asyncio.to_thread(
            remove_paddock_channel,
            str(interaction.guild_id),
            str(channel.id),
            "SOURCE",
        )
        await interaction.followup.send(
            f"{'Source dihapus' if removed else 'Source tidak ditemukan'}: {channel.mention}",
            ephemeral=True,
        )

    @app_commands.command(name="add-output", description="Tambah channel output Paddock.")
    @app_commands.checks.has_permissions(administrator=True)
    async def add_output(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
    ):
        await interaction.response.defer(ephemeral=True)
        added = await asyncio.to_thread(
            add_paddock_channel,
            str(interaction.guild_id),
            str(channel.id),
            "OUTPUT",
            "Vreeo Paddock",
        )
        if added:
            await interaction.followup.send(
                f"Output Paddock ditambahkan: {channel.mention} ✅",
                ephemeral=True,
            )
        else:
            await interaction.followup.send(
                f"Output {channel.mention} sudah terdaftar. ❌",
                ephemeral=True,
            )

    @app_commands.command(name="remove-output", description="Hapus channel output Paddock.")
    @app_commands.checks.has_permissions(administrator=True)
    async def remove_output(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
    ):
        await interaction.response.defer(ephemeral=True)
        removed = await asyncio.to_thread(
            remove_paddock_channel,
            str(interaction.guild_id),
            str(channel.id),
            "OUTPUT",
        )
        await interaction.followup.send(
            f"{'Output dihapus' if removed else 'Output tidak ditemukan'}: {channel.mention}",
            ephemeral=True,
        )

    @app_commands.command(name="status", description="Lihat konfigurasi Paddock News.")
    @app_commands.checks.has_permissions(administrator=True)
    async def status(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        guild_id = str(interaction.guild_id)
        cfg = await asyncio.to_thread(get_paddock_config, guild_id)

        sources = "\n".join(
            f"• <#{item['channel_id']}> — {item['label'] or 'PADDOCK SOURCE'}"
            for item in cfg["source_channels"]
        ) or "belum di-set"
        outputs = "\n".join(
            f"• <#{item['channel_id']}>"
            for item in cfg["output_channels"]
        ) or "belum di-set"

        await interaction.followup.send(
            f"**Vreeo Paddock Configuration**\n\n"
            f"**Sources:**\n{sources}\n\n"
            f"**Outputs:**\n{outputs}\n\n"
            f"Forum source diproses lewat starter post thread; hanya Team Owner / Principal yang diproses.",
            ephemeral=True,
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(PaddockNews(bot))
