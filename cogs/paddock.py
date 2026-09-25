from __future__ import annotations

import asyncio
from datetime import datetime

import discord
from discord.ext import commands, tasks
from discord import app_commands

import sheets
from paddock_data import (
    add_paddock_channel,
    add_story,
    get_paddock_config,
    get_article_count_today,
    get_daily_article_limit,
    get_queued_stories,
    mark_story_published,
    remove_paddock_channel,
)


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
        has_image = any((a.content_type or "").startswith("image/") for a in message.attachments)
        if not content and not has_image:
            return None, None
        if content and len(content) < 100 and not has_image:
            return None, None

        author_name = team or message.author.display_name
        label = source_label.strip() or "PADDOCK SOURCE"
        created_at = message.created_at.astimezone(sheets.WIB).strftime("%d %B %Y, %H:%M WIB")
        if content:
            sentences = [part.strip() for part in content.replace("\n", " ").split(".") if part.strip()]
            lead = sentences[0] + ("." if not sentences[0].endswith((".", "!", "?")) else "")
            detail = " ".join(sentences[1:]).strip()
            title = f"{author_name}: {lead[:88]}"
            body = lead
            if detail:
                body += f"\n\n{detail}"
            body += f"\n\nMateri ini dipublikasikan melalui {label} pada {created_at}."
        else:
            title = f"{author_name} membagikan materi visual"
            body = (
                f"{author_name} membagikan materi visual melalui {label}. "
                f"Sumber dipublikasikan pada {created_at}; konteks tambahan tidak ditambahkan "
                "karena tidak tercantum dalam materi sumber."
            )
        if has_image:
            body += "\n\nMateri sumber menyertakan visual."
        return title[:256], body[:1800]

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
        if not title or not body:
            return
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

        count = await asyncio.to_thread(get_article_count_today, guild_id)
        daily_limit = await asyncio.to_thread(get_daily_article_limit)
        if count >= daily_limit:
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

        sent_any = False
        embed = discord.Embed(
            title=story["title"][:256],
            description=story["body"][:4096],
            color=discord.Color.red(),
        )
        embed.add_field(name="Desk", value="VREEO PADDOCK", inline=True)
        embed.add_field(name="Sumber", value=story["source_type"][:1024], inline=True)
        embed.set_footer(text="Vreeo Paddock • Artikel disusun dari materi sumber")
        for channel in channels:
            try:
                await channel.send(
                    embed=embed,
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

        count = await asyncio.to_thread(get_article_count_today, guild_id)
        limit = await asyncio.to_thread(get_daily_article_limit)
        remaining = max(0, limit - count)
        await interaction.followup.send(
            f"**Vreeo Paddock Status**\n\n"
            f"**Sources:**\n{sources}\n\n"
            f"**Outputs:**\n{outputs}\n\n"
            f"**Publisher:** ACTIVE\n"
            f"**Artikel hari ini:** {count}/{limit}\n"
            f"**Sisa kuota:** {remaining}\n\n"
            f"Artikel memakai Discord Embed tanpa graphic image. Forum starter post hanya Team Owner / Principal.",
            ephemeral=True,
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(PaddockNews(bot))
