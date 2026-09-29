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
    get_last_published_article,
    get_published_story_types_today,
)


class PaddockNews(commands.GroupCog, name="paddock"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.daily_targets: dict[str, tuple[str, int]] = {}
        self._publish_locks: dict[str, asyncio.Lock] = {}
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
        content = " ".join((message.content or "").split()).strip()
        has_image = any((a.content_type or "").startswith("image/") for a in message.attachments)
        if not content and not has_image:
            return None, None
        if content and len(content) < 100 and not has_image:
            return None, None
        import re
        sentences = [
            s.strip(" -•")
            for s in re.split(r"(?<=[.!?])\s+", content)
            if s.strip(" -•")
        ]
        label = source_label.strip() or "PADDOCK SOURCE"
        subject = team or message.author.display_name
        stamp = message.created_at.astimezone(sheets.WIB).strftime("%d %B %Y, %H:%M WIB")
        mode = message.id % 4

        if sentences:
            lead_fact = sentences[0].rstrip(".!?")
            detail_facts = sentences[1:4]
            category = "TEAM UPDATE" if team else (
                "OFFICIAL UPDATE" if any(token in label.casefold() for token in ("fia", "official", "announcement"))
                else "PADDOCK NEWS"
            )

            headlines = [
                f"{subject} Bawa Pembaruan Terbaru",
                f"Pembaruan {subject} Jadi Sorotan",
                f"{subject}: Informasi Terbaru dari Paddock",
                f"Update Terbaru dari {subject}",
            ]
            leads = [
                f"{subject} menerbitkan pembaruan melalui {label}. Materi tersebut menyoroti {lead_fact.lower()}.",
                f"Informasi terbaru dari {subject} berfokus pada {lead_fact.lower()}, menurut materi yang dipublikasikan melalui {label}.",
                f"{label} memuat pembaruan dari {subject} dengan fokus pada {lead_fact.lower()}.",
                f"Materi terbaru {subject} mencatat {lead_fact.lower()} dan dipublikasikan pada {stamp}.",
            ]
            bodies = [
                [f"Rincian yang tersedia menyebutkan: {fact}" for fact in detail_facts],
                [f"Selain poin utama tersebut, materi sumber mencantumkan {fact.lower()}." for fact in detail_facts],
                [f"Informasi pendukung yang tersedia: {fact}" for fact in detail_facts],
                [f"Catatan tambahan dari materi sumber: {fact}" for fact in detail_facts],
            ]
            body = [leads[mode]]
            body.extend(item for item in bodies[mode] if item)
            body.append(f"Sumber: {label} • dipublikasikan {stamp}.")
            return headlines[mode][:256], "\n\n".join(body)[:1800]

        title = f"{subject} membagikan materi visual"
        body = (
            f"{subject} mempublikasikan materi visual melalui {label}. "
            f"Tidak ada keterangan tekstual yang cukup untuk membangun klaim tambahan; "
            f"materi dicatat sebagai informasi visual pada {stamp}."
        )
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
        story_id = await asyncio.to_thread(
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
        # Curated source channels are news inputs, so publish the new article
        # immediately instead of waiting for the 20-minute queue poll.
        try:
            await self._try_publish(guild_id, story_id=story_id, immediate=True)
        except Exception as exc:
            print(f"Paddock immediate publish error in guild {guild_id}: {exc}")

    async def _try_publish(
        self,
        guild_id: str,
        story_id: str | None = None,
        immediate: bool = False,
    ):
        lock = self._publish_locks.setdefault(guild_id, asyncio.Lock())
        async with lock:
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

            # Manual/source-triggered publication is immediate by design. The
            # normal background worker still applies the shared cooldown.
            if not immediate:
                last = await asyncio.to_thread(get_last_published_article, guild_id)
                if last and last.get("published_at"):
                    try:
                        from datetime import datetime
                        import sheets
                        from race_news import get_news_queue_length, _news_cooldown_minutes
                        published_at = datetime.strptime(
                            last["published_at"], "%Y-%m-%d %H:%M:%S"
                        ).replace(tzinfo=sheets.WIB)
                        planned_total = count + len(stories) + await asyncio.to_thread(
                            get_news_queue_length, guild_id
                        )
                        cooldown = _news_cooldown_minutes(planned_total)
                        elapsed = (datetime.now(sheets.WIB) - published_at).total_seconds()
                        if elapsed < cooldown * 60:
                            return
                    except (TypeError, ValueError):
                        pass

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
        await interaction.response.send_message("⏳ Menyimpan konfigurasi Paddock...", ephemeral=True)
        added = await asyncio.to_thread(
            add_paddock_channel,
            str(interaction.guild_id),
            str(channel.id),
            "SOURCE",
            label,
        )
        await interaction.edit_original_response(content=(
            f"Source Paddock ditambahkan: {channel.mention} • label: **{label}** ✅"
            if added else
            f"Source {channel.mention} sudah terdaftar. ❌"
        ))

    @app_commands.command(name="remove-source", description="Hapus channel sumber Paddock.")
    @app_commands.checks.has_permissions(administrator=True)
    async def remove_source(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel | discord.ForumChannel,
    ):
        await interaction.response.send_message("⏳ Mengubah konfigurasi Paddock...", ephemeral=True)
        removed = await asyncio.to_thread(
            remove_paddock_channel,
            str(interaction.guild_id),
            str(channel.id),
            "SOURCE",
        )
        await interaction.edit_original_response(content=(
            f"{'Source dihapus' if removed else 'Source tidak ditemukan'}: {channel.mention}"
        ))

    @app_commands.command(name="add-output", description="Tambah channel output Paddock.")
    @app_commands.checks.has_permissions(administrator=True)
    async def add_output(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
    ):
        await interaction.response.send_message("⏳ Menyimpan konfigurasi Paddock...", ephemeral=True)
        added = await asyncio.to_thread(
            add_paddock_channel,
            str(interaction.guild_id),
            str(channel.id),
            "OUTPUT",
            "Vreeo Paddock",
        )
        await interaction.edit_original_response(content=(
            f"Output Paddock ditambahkan: {channel.mention} ✅"
            if added else
            f"Output {channel.mention} sudah terdaftar. ❌"
        ))

    @app_commands.command(name="remove-output", description="Hapus channel output Paddock.")
    @app_commands.checks.has_permissions(administrator=True)
    async def remove_output(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
    ):
        await interaction.response.send_message("⏳ Mengubah konfigurasi Paddock...", ephemeral=True)
        removed = await asyncio.to_thread(
            remove_paddock_channel,
            str(interaction.guild_id),
            str(channel.id),
            "OUTPUT",
        )
        await interaction.edit_original_response(content=(
            f"{'Output dihapus' if removed else 'Output tidak ditemukan'}: {channel.mention}"
        ))

    @app_commands.command(name="status", description="Lihat konfigurasi Paddock News.")
    @app_commands.checks.has_permissions(administrator=True)
    async def status(self, interaction: discord.Interaction):
        await interaction.response.send_message("⏳ Membaca status Paddock...", ephemeral=True)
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
        last = await asyncio.to_thread(get_last_published_article, guild_id)
        types = await asyncio.to_thread(get_published_story_types_today, guild_id)
        legacy_queue = await asyncio.to_thread(get_queued_stories, guild_id, 50)
        try:
            from race_news import get_news_queue_items
            race_queue = await asyncio.to_thread(get_news_queue_items, guild_id)
        except Exception:
            race_queue = []
        queue_lines = [
            f"• {item['source_type']} • {item['title'] or item['story_id']}"
            for item in legacy_queue
        ]
        queue_lines.extend(
            f"• {item['story_type']} • Race {item['race_id']} • {item['title']}"
            for item in race_queue
        )
        queue_text = "\\n".join(queue_lines[:25]) if queue_lines else "Kosong"
        publisher_state = "ACTIVE" if self.publisher.is_running() else "STOPPED"
        last_text = (
            f"{last['type']} • {last['title']} • {last['published_at']}"
            if last else "Belum ada artikel"
        )
        types_text = ", ".join(types) if types else "Belum ada"
        await interaction.edit_original_response(content=(
            f"**VREEO PADDOCK STATUS**\n\n"
            f"**Sources:**\n{sources}\n\n"
            f"**Outputs:**\n{outputs}\n\n"
            f"**Publisher:** **{publisher_state}**\n"
            f"**Artikel hari ini:** **{count}/{limit}**\n"
            f"**Sisa quota:** **{remaining}**\n"
            f"**Artikel terakhir:** {last_text}\n"
            f"**Jenis artikel hari ini:** {types_text}\n"
            f"**Antrean / Queue:** **{len(queue_lines)}**\n{queue_text}\n\n"
            f"Presentation: Discord Embed • tanpa graphic image. "
            f"Forum starter post: Team Owner / Principal."
        ))


    @app_commands.command(
        name="backfill-race",
        description="Generate missing Paddock stories for an existing race.",
    )
    @app_commands.checks.has_permissions(administrator=True)
    async def backfill_race(
        self,
        interaction: discord.Interaction,
        race_id: str,
    ):
        await interaction.response.defer(ephemeral=True)
        guild_id = str(interaction.guild_id)
        try:
            from race_news import publish_race_news

            result = await publish_race_news(
                self.bot,
                guild_id,
                str(race_id).strip(),
            )
        except Exception as exc:
            print(f"Paddock race backfill error for {race_id}: {exc}")
            await interaction.edit_original_response(
                content=f"Backfill Paddock gagal: {exc}"
            )
            return

        await interaction.edit_original_response(
            content=(
                f"Backfill Paddock selesai untuk race `{race_id}`. "
                f"Published: **{result.get('published', 0)}** • "
                f"Queued: **{result.get('queued', 0)}** • "
                f"Skipped: **{result.get('skipped', 0)}**."
            )
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(PaddockNews(bot))
