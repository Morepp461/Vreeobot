from __future__ import annotations

import asyncio
import random
import re
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import discord
from discord import app_commands
from discord.ext import commands
from admin_checks import require_admin

import sheets

def q(v: str) -> str:
    return quote(str(v), safe="")

def gid(i: discord.Interaction) -> str:
    return str(i.guild_id)

def render(text: str, member: discord.Member) -> str:
    replacements = {
        "{user}": member.mention,
        "{user_name}": member.display_name,
        "{server}": member.guild.name,
        "{member_count}": str(member.guild.member_count or 0),
    }
    for key, value in replacements.items():
        text = text.replace(key, value)
    return text[:2000]


class WelcomeGroup(commands.GroupCog, name="welcome"):
    """Single-command premium welcome configuration."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        super().__init__()

    @app_commands.command(name="set", description="Atur greeting premium Vreeobot")
    @require_admin(manage_guild=True)
    async def set_welcome(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        welcome_text: str,
        title: str,
        description: str,
        rules: discord.TextChannel | None = None,
        introduction: discord.TextChannel | None = None,
        general: discord.TextChannel | None = None,
        announcements: discord.TextChannel | None = None,
        game_roles: discord.TextChannel | None = None,
        events: discord.TextChannel | None = None,
        support: discord.TextChannel | None = None,
    ):
        if len(welcome_text) > 1800 or len(title) > 256 or len(description) > 3000:
            await interaction.response.send_message(
                "Batas: welcome text 1800 karakter, judul 256, deskripsi 3000.",
                ephemeral=True,
            )
            return
        if not isinstance(interaction.guild, discord.Guild):
            await interaction.response.send_message("Command ini hanya bisa dipakai di server.", ephemeral=True)
            return

        guide = []
        for label, target in (
            ("Rules", rules),
            ("Introduction", introduction),
            ("General", general),
            ("Announcements", announcements),
            ("Game Roles", game_roles),
            ("Events", events),
            ("Support", support),
        ):
            if target is not None:
                if target.guild.id != interaction.guild.id:
                    await interaction.response.send_message("Semua channel harus berasal dari server ini.", ephemeral=True)
                    return
                guide.append({"label": label, "channel_id": str(target.id)})

        row = {
            "guild_id": gid(interaction),
            "channel_id": str(channel.id),
            "message": welcome_text,
            "welcome_text": welcome_text,
            "embed_title": title,
            "embed_description": description,
            "guide_channels": guide,
            "dm_message": None,
            "role_ids": [],
            "enabled": True,
            "updated_by": str(interaction.user.id),
        }
        await interaction.response.defer(ephemeral=True, thinking=True)
        ok = await asyncio.to_thread(
            sheets.supabase_upsert, "welcome_configs", [row], "guild_id"
        )
        if not ok:
            await interaction.followup.send(
                "Gagal menyimpan konfigurasi. Pastikan koneksi Supabase dan migration welcome sudah aktif.",
                ephemeral=True,
            )
            return
        await interaction.followup.send(
            f"Welcome premium aktif di {channel.mention}. Banner acak dan informasi member menggunakan default Vreeobot.",
            ephemeral=True,
        )

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if member.bot:
            return
        try:
            rows = await asyncio.to_thread(
                sheets.supabase_select,
                "welcome_configs",
                f"?guild_id=eq.{q(member.guild.id)}&enabled=eq.true&limit=1",
            )
            if not isinstance(rows, list) or not rows:
                return
            cfg = rows[0]
            channel = member.guild.get_channel(int(cfg.get("channel_id") or 0))
            if not isinstance(channel, discord.TextChannel):
                return

            from welcome_banner import build_welcome_banner

            welcome_text = str(cfg.get("welcome_text") or cfg.get("message") or "Welcome {user} to {server}!")
            title = str(cfg.get("embed_title") or "Welcome to {server}!")
            description = str(cfg.get("embed_description") or "Please check the important channels below.")
            guide = cfg.get("guide_channels") or []
            if isinstance(guide, str):
                import json
                try:
                    guide = json.loads(guide)
                except (TypeError, ValueError):
                    guide = []

            guide_lines = []
            for item in guide[:7] if isinstance(guide, list) else []:
                if not isinstance(item, dict):
                    continue
                target = member.guild.get_channel(int(item.get("channel_id") or 0))
                if isinstance(target, discord.TextChannel):
                    guide_lines.append(f"**{str(item.get('label') or 'Info')[:40]}:** {target.mention}")

            description = render(description, member)
            if guide_lines:
                description = (description + "\n\n" + "\n".join(guide_lines))[:4096]

            embed = discord.Embed(
                title=render(title, member)[:256],
                description=description[:4096],
                color=discord.Color.from_rgb(205, 20, 45),
                timestamp=datetime.now(timezone.utc),
            )
            if member.guild.icon:
                embed.set_author(name=member.guild.name, icon_url=member.guild.icon.url)
            else:
                embed.set_author(name=member.guild.name)
            embed.set_thumbnail(url=member.display_avatar.url)
            embed.set_footer(text=f"Member #{member.guild.member_count or 0} • VREEO COMMUNITY")
            embed.add_field(name="Account Created", value=discord.utils.format_dt(member.created_at, style="D"), inline=True)
            if member.joined_at:
                embed.add_field(name="Joined Server", value=discord.utils.format_dt(member.joined_at, style="D"), inline=True)
            embed.add_field(name="Total Members", value=str(member.guild.member_count or 0), inline=True)

            content = render(welcome_text, member)
            try:
                avatar_bytes = await member.display_avatar.read()
            except (discord.HTTPException, OSError):
                avatar_bytes = None
            banner = await asyncio.to_thread(build_welcome_banner, member, avatar_bytes)
            if banner:
                file = discord.File(banner, filename="vreeo-welcome.png")
                embed.set_image(url="attachment://vreeo-welcome.png")
                await channel.send(
                    content=content,
                    embed=embed,
                    file=file,
                    allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
                )
            else:
                await channel.send(
                    content=content,
                    embed=embed,
                    allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
                )
        except Exception as exc:
            print(f"VREEO WELCOME ERROR guild={member.guild.id} member={member.id}: {type(exc).__name__}: {exc}")

class EmbedGroup(commands.GroupCog, name="embed"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        super().__init__()

    @app_commands.command(name="send", description="Kirim custom embed")
    @require_admin(manage_guild=True)
    async def send(
        self, interaction: discord.Interaction, channel: discord.TextChannel,
        title: str, description: str, color: str = "#5865F2",
        footer: str = "", image_url: str = ""
    ):
        if len(title) > 256 or len(description) > 4096:
            await interaction.response.send_message("Title maksimal 256 dan description 4096 karakter.", ephemeral=True)
            return
        try:
            value = int(color.lstrip("#"), 16)
            if not 0 <= value <= 0xFFFFFF:
                raise ValueError
        except ValueError:
            await interaction.response.send_message("Color harus hex seperti #5865F2.", ephemeral=True)
            return
        embed = discord.Embed(title=title, description=description, color=value)
        if footer:
            embed.set_footer(text=footer[:2048])
        if image_url:
            embed.set_image(url=image_url)
        try:
            await channel.send(embed=embed)
        except discord.HTTPException:
            await interaction.response.send_message("Discord menolak embed/URL tersebut.", ephemeral=True)
            return
        await interaction.response.send_message("Embed terkirim.", ephemeral=True)

    @app_commands.command(name="save", description="Simpan custom embed untuk dipakai lagi")
    @require_admin(manage_guild=True)
    async def save(
        self, interaction: discord.Interaction, name: str, title: str, description: str,
        color: str = "#5865F2", footer: str = "", image_url: str = "",
    ):
        if not 1 <= len(name.strip()) <= 80 or len(title) > 256 or len(description) > 4096:
            await interaction.response.send_message("Name 1-80, title maksimal 256, description 4096.", ephemeral=True)
            return
        try:
            value = int(color.lstrip("#"), 16)
            if not 0 <= value <= 0xFFFFFF:
                raise ValueError
        except ValueError:
            await interaction.response.send_message("Color harus hex seperti #5865F2.", ephemeral=True)
            return
        payload = {
            "title": title,
            "description": description,
            "color": f"#{value:06X}",
            "footer": footer[:2048],
            "image_url": image_url[:2000],
        }
        ok = await asyncio.to_thread(
            sheets.supabase_upsert,
            "custom_embeds",
            [{
                "guild_id": gid(interaction),
                "name": name.strip(),
                "payload": payload,
                "created_by": str(interaction.user.id),
                "updated_by": str(interaction.user.id),
            }],
            "guild_id,name",
        )
        await interaction.response.send_message("Embed tersimpan." if ok else "Gagal menyimpan embed.", ephemeral=True)

    @app_commands.command(name="send-saved", description="Kirim embed yang sudah disimpan")
    @require_admin(manage_guild=True)
    async def send_saved(self, interaction: discord.Interaction, channel: discord.TextChannel, name: str):
        rows = await asyncio.to_thread(
            sheets.supabase_select, "custom_embeds",
            f"?guild_id=eq.{gid(interaction)}&name=eq.{q(name.strip())}&limit=1"
        )
        if not isinstance(rows, list) or not rows:
            await interaction.response.send_message("Embed tidak ditemukan.", ephemeral=True)
            return
        payload = rows[0].get("payload") or {}
        try:
            value = int(str(payload.get("color", "#5865F2")).lstrip("#"), 16)
            embed = discord.Embed(
                title=str(payload.get("title", ""))[:256],
                description=str(payload.get("description", ""))[:4096],
                color=value,
            )
            footer = str(payload.get("footer", ""))
            image_url = str(payload.get("image_url", ""))
            if footer:
                embed.set_footer(text=footer[:2048])
            if image_url:
                embed.set_image(url=image_url)
            await channel.send(embed=embed)
        except (ValueError, discord.HTTPException):
            await interaction.response.send_message("Embed tersimpan tapi Discord menolak payload-nya.", ephemeral=True)
            return
        await interaction.response.send_message("Embed tersimpan dikirim.", ephemeral=True)
class PollAddModal(discord.ui.Modal, title="Tambah Jawaban Poll"):
    option = discord.ui.TextInput(label="Jawaban", max_length=100, required=True)

    def __init__(self, draft):
        super().__init__()
        self.draft = draft

    async def on_submit(self, interaction: discord.Interaction):
        value = self.option.value.strip()
        if not value or value.casefold() in {x.casefold() for x in self.draft["options"]}:
            await interaction.response.send_message("Jawaban kosong atau duplikat.", ephemeral=True)
            return
        self.draft["options"].append(value)
        await interaction.response.edit_message(embed=poll_draft_embed(self.draft), view=PollDraftView(self.draft))

def poll_draft_embed(draft):
    opts = draft["options"]
    shown = "\n".join(f"{i+1}. {x}" for i, x in enumerate(opts[:20])) or "Belum ada jawaban."
    if len(opts) > 20:
        shown += f"\n… +{len(opts)-20} lainnya"
    e = discord.Embed(title="Poll Builder", description=f"**{draft['question']}**\n\n{shown}")
    e.set_footer(text=f"{len(opts)} jawaban • {draft['poll_type']} • {'anonim' if draft['anonymous'] else 'publik'}")
    return e

class PollDraftView(discord.ui.View):
    def __init__(self, draft):
        super().__init__(timeout=900)
        self.draft = draft

    @discord.ui.button(label="Tambah Jawaban", style=discord.ButtonStyle.primary)
    async def add_option(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(PollAddModal(self.draft))

    @discord.ui.button(label="Hapus Terakhir", style=discord.ButtonStyle.secondary)
    async def remove_option(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.draft["options"]:
            self.draft["options"].pop()
        await interaction.response.edit_message(embed=poll_draft_embed(self.draft), view=self)

    @discord.ui.button(label="Publish", style=discord.ButtonStyle.success)
    async def publish(self, interaction: discord.Interaction, button: discord.ui.Button):
        if len(self.draft["options"]) < 2:
            await interaction.response.send_message("Minimal 2 jawaban.", ephemeral=True)
            return
        ends = datetime.now(timezone.utc) + timedelta(minutes=self.draft["minutes"]) if self.draft["minutes"] else None
        poll_id = str(uuid.uuid4())
        row = {
            "id": poll_id, "guild_id": str(interaction.guild_id), "channel_id": str(interaction.channel_id),
            "question": self.draft["question"], "options": self.draft["options"],
            "poll_type": self.draft["poll_type"],
            "anonymous": self.draft["anonymous"],
            "allowed_role_id": self.draft.get("role_id"),
            "results_public": self.draft.get("results_public", True),
            "ends_at": ends.isoformat() if ends else None,
            "created_by": str(interaction.user.id)
        }
        ok = await asyncio.to_thread(sheets.supabase_upsert, "polls", [row], "id")
        if not ok:
            await interaction.response.send_message("Poll gagal disimpan.", ephemeral=True)
            return
        rows = await asyncio.to_thread(sheets.supabase_select, "polls", f"?id=eq.{poll_id}&limit=1")
        if not isinstance(rows, list) or not rows:
            await interaction.response.send_message("Poll tersimpan tapi ID-nya tidak terbaca.", ephemeral=True)
            return
        poll = rows[0]
        msg = await interaction.channel.send(embed=poll_embed(poll, []), view=PollView(poll))
        await asyncio.to_thread(
            sheets.supabase_upsert, "polls",
            [{**poll, "message_id": str(msg.id)}], "id"
        )
        await interaction.response.edit_message(content="Poll published.", embed=poll_draft_embed(self.draft), view=None)

class PollView(discord.ui.View):
    def __init__(self, poll, page=0):
        super().__init__(timeout=None)
        self.poll = poll
        self.page = page
        options = poll.get("options") or []
        start = page * 25
        page_options = [
            discord.SelectOption(label=str(label)[:100], value=str(idx))
            for idx, label in list(enumerate(options[start:start + 25], start=start))
        ]
        if not poll.get("closed") and page_options:
            max_values = len(page_options) if poll.get("poll_type") == "multiple" else 1
            self.add_item(PollSelect(self, page_options, max_values, page))
        if not poll.get("closed") and start + 25 < len(options):
            self.add_item(PollPage(self, "next", page))
        if not poll.get("closed") and page > 0:
            self.add_item(PollPage(self, "prev", page))
        if not poll.get("closed"):
            self.add_item(PollCloseButton(self, page))


class PollSelect(discord.ui.Select):
    def __init__(self, parent, options, max_values, page):
        self.parent_view = parent
        super().__init__(
            placeholder="Pilih jawaban...",
            options=options,
            min_values=1,
            max_values=max_values,
            custom_id=f"vreeo:poll:{parent.poll['id']}:select:{page}",
        )

    async def callback(self, interaction: discord.Interaction):
        rows = await asyncio.to_thread(
            sheets.supabase_select,
            "polls",
            f"?id=eq.{q(self.parent_view.poll['id'])}&limit=1",
        )
        poll = rows[0] if isinstance(rows, list) and rows else None
        if not poll:
            await interaction.response.send_message("Poll sudah tidak tersedia.", ephemeral=True)
            return
        self.parent_view.poll = poll
        allowed_role_id = str(poll.get("allowed_role_id") or "")
        if allowed_role_id and not any(
            str(role.id) == allowed_role_id
            for role in getattr(interaction.user, "roles", [])
        ):
            await interaction.response.send_message(
                "Kamu tidak punya role yang diizinkan untuk poll ini.",
                ephemeral=True,
            )
            return
        if poll.get("closed"):
            await interaction.response.send_message("Poll sudah ditutup.", ephemeral=True)
            return
        ends_at = poll.get("ends_at")
        if ends_at:
            try:
                if datetime.fromisoformat(str(ends_at).replace("Z", "+00:00")) <= datetime.now(timezone.utc):
                    await interaction.response.send_message("Poll sudah berakhir.", ephemeral=True)
                    return
            except ValueError:
                pass
        try:
            indexes = [int(x) for x in self.values]
        except ValueError:
            await interaction.response.send_message("Pilihan invalid.", ephemeral=True)
            return
        existing = await asyncio.to_thread(
            sheets.supabase_select,
            "poll_votes",
            f"?poll_id=eq.{poll['id']}&user_id=eq.{interaction.user.id}"
        )
        existing = existing if isinstance(existing, list) else []
        existing_indexes = {
            int(row.get("option_index"))
            for row in existing
            if str(row.get("option_index", "")).strip().lstrip("-").isdigit()
        }
        if poll.get("poll_type") == "single":
            if existing_indexes:
                await interaction.response.send_message("Kamu sudah vote.", ephemeral=True)
                return
            await asyncio.to_thread(
                sheets.supabase_upsert,
                "poll_votes",
                [{"poll_id": poll["id"], "user_id": str(interaction.user.id), "option_index": indexes[0]}],
                "poll_id,user_id,option_index"
            )
        else:
            # Toggle individual choices so a multiple-choice vote can span pages.
            for idx in indexes:
                if idx in existing_indexes:
                    await asyncio.to_thread(
                        sheets.supabase_delete,
                        "poll_votes",
                        f"?poll_id=eq.{poll['id']}&user_id=eq.{interaction.user.id}&option_index=eq.{idx}"
                    )
                else:
                    await asyncio.to_thread(
                        sheets.supabase_upsert,
                        "poll_votes",
                        [{"poll_id": poll["id"], "user_id": str(interaction.user.id), "option_index": idx}],
                        "poll_id,user_id,option_index"
                    )
        votes = await asyncio.to_thread(
            sheets.supabase_select, "poll_votes", f"?poll_id=eq.{poll['id']}"
        )
        await interaction.response.edit_message(
            embed=poll_embed(poll, votes or []), view=self.parent_view
        )


class PollCloseButton(discord.ui.Button):
    def __init__(self, parent, page):
        self.parent_view = parent
        super().__init__(
            label="Close Poll",
            style=discord.ButtonStyle.danger,
            custom_id=f"vreeo:poll:{parent.poll['id']}:close:{page}",
        )

    async def callback(self, interaction: discord.Interaction):
        if not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message("Kamu tidak punya izin menutup poll.", ephemeral=True)
            return
        rows = await asyncio.to_thread(
            sheets.supabase_select,
            "polls",
            f"?id=eq.{q(self.parent_view.poll['id'])}&limit=1",
        )
        poll = rows[0] if isinstance(rows, list) and rows else None
        if not poll:
            await interaction.response.send_message("Poll sudah tidak tersedia.", ephemeral=True)
            return
        self.parent_view.poll = poll
        if poll.get("closed"):
            await interaction.response.send_message("Poll sudah ditutup.", ephemeral=True)
            return
        poll["closed"] = True
        ok = await asyncio.to_thread(
            sheets.supabase_upsert, "polls", [poll], "id"
        )
        if not ok:
            await interaction.response.send_message("Gagal menutup poll.", ephemeral=True)
            return
        votes = await asyncio.to_thread(
            sheets.supabase_select, "poll_votes", f"?poll_id=eq.{poll['id']}"
        )
        await interaction.response.edit_message(
            embed=poll_embed(poll, votes or []),
            view=None,
        )


class PollPage(discord.ui.Button):
    def __init__(self, parent, direction, page):
        self.parent_view = parent
        self.direction = direction
        super().__init__(
            label="Next" if direction == "next" else "Prev",
            style=discord.ButtonStyle.secondary,
            custom_id=f"vreeo:poll:{parent.poll['id']}:{direction}:{page}",
        )

    async def callback(self, interaction: discord.Interaction):
        page = self.parent_view.page + (1 if self.direction == "next" else -1)
        await interaction.response.edit_message(
            view=PollView(self.parent_view.poll, max(0, page))
        )


def poll_embed(poll, votes):
    counts = [0] * len(poll.get("options") or [])
    for v in votes:
        try:
            idx = int(v.get("option_index"))
            if 0 <= idx < len(counts):
                counts[idx] += 1
        except (TypeError, ValueError):
            pass
    total = sum(counts)
    lines = []
    if bool(poll.get("results_public", True)):
        for i, label in enumerate(poll.get("options") or []):
            pct = (counts[i] / total * 100) if total else 0
            lines.append(f"{i+1}. **{label}** — {counts[i]} ({pct:.0f}%)")
        suffix = f"\n\nTotal votes: **{total}**"
    else:
        lines = [f"{i+1}. **{label}**" for i, label in enumerate(poll.get("options") or [])]
        suffix = "\n\nHasil voting disembunyikan."
    return discord.Embed(
        title="Poll",
        description=f"**{poll.get('question')}**\n\n" + "\n".join(lines) + suffix
    )

class PollGroup(commands.GroupCog, name="poll"):
    def __init__(self, bot):
        self.bot = bot
        super().__init__()

    async def cog_load(self):
        offset = 0
        now = datetime.now(timezone.utc)
        while True:
            rows = await asyncio.to_thread(
                sheets.supabase_select,
                "polls",
                f"?closed=eq.false&message_id=not.is.null&select=*&limit=1000&offset={offset}",
            )
            if not isinstance(rows, list) or not rows:
                break
            for poll in rows:
                ends_at = poll.get("ends_at")
                if ends_at:
                    try:
                        if datetime.fromisoformat(str(ends_at).replace("Z", "+00:00")) <= now:
                            continue
                    except ValueError:
                        pass
                options = poll.get("options") or []
                pages = max(1, (len(options) + 24) // 25)
                for page in range(pages):
                    self.bot.add_view(PollView(poll, page))
            if len(rows) < 1000:
                break
            offset += 1000

    @app_commands.command(name="create", description="Buat poll dengan builder interaktif")
    @require_admin(manage_guild=True)
    @app_commands.choices(poll_type=[
        app_commands.Choice(name="Single choice", value="single"),
        app_commands.Choice(name="Multiple choice", value="multiple"),
    ])
    async def create(
        self, interaction: discord.Interaction, question: str,
        poll_type: app_commands.Choice[str], minutes: int = 0, anonymous: bool = False,
        role: discord.Role | None = None, results_public: bool = True
    ):
        if not 2 <= len(question.strip()) <= 300:
            await interaction.response.send_message("Question 2-300 karakter.", ephemeral=True)
            return
        draft = {
            "question": question.strip(),
            "poll_type": poll_type.value,
            "minutes": max(0, min(minutes, 10080)),
            "anonymous": anonymous,
            "role_id": str(role.id) if role else None,
            "results_public": results_public,
            "options": [],
        }
        await interaction.response.send_message(embed=poll_draft_embed(draft), view=PollDraftView(draft), ephemeral=True)

class GuessView(discord.ui.View):
    def __init__(self, members, answer_id):
        super().__init__(timeout=45)
        self.answer_id = answer_id
        options = [
            discord.SelectOption(label=m.display_name[:100], value=str(m.id))
            for m in members[:25]
        ]
        if options:
            self.add_item(GuessSelect(self, options))

class GuessSelect(discord.ui.Select):
    def __init__(self, view, options):
        self.guess_view = view
        super().__init__(placeholder="Tebak member...", options=options)

    async def callback(self, interaction):
        if int(self.values[0]) == self.guess_view.answer_id:
            await interaction.response.edit_message(
                content=f"Benar: <@{self.guess_view.answer_id}>",
                view=None,
            )
        else:
            await interaction.response.send_message("Salah.", ephemeral=True)


FUN_MODES = [
    ("lore", "📜 Lore", "Lore random tentang member"),
    ("guess", "🔎 Guess Member", "Tebak member dari clue"),
    ("roast", "🔥 Roast", "Roast ringan random"),
    ("compliment", "✨ Compliment", "Pujian random"),
    ("ship", "❤️ Ship", "Pasangkan dua member random"),
    ("duel", "⚔️ Duel", "Duel random antar member"),
    ("roulette", "🎲 Roulette", "Pilih member random"),
    ("sus", "🕵️ Sus Meter", "Seberapa sus hari ini"),
    ("iq", "🧠 Joke IQ", "IQ random untuk seru-seruan"),
    ("aura", "🌌 Aura", "Aura score random"),
    ("luck", "🍀 Luck", "Keberuntungan hari ini"),
    ("fortune", "🔮 Fortune", "Ramalan random"),
    ("achievement", "🏆 Achievement", "Achievement absurd"),
    ("title", "👑 Random Title", "Gelar random"),
    ("wanted", "🚨 Wanted", "Wanted poster versi teks"),
    ("character", "🎭 Character", "Protagonist/NPC/Villain"),
    ("alignment", "⚖️ Alignment", "Alignment random"),
    ("stats", "🧙 RPG Stats", "Stat RPG random"),
    ("prophecy", "☄️ Prophecy", "Ramalan absurd"),
    ("courtroom", "⚖️ Courtroom", "Sidang random"),
    ("millionaire", "💰 Be a Millionaire", "20 level quiz dengan hadiah virtual"),
]


def fun_members(interaction: discord.Interaction):
    return [
        m for m in interaction.guild.members
        if not m.bot
    ]


def fun_other_member(interaction: discord.Interaction, member: discord.Member):
    members = [m for m in fun_members(interaction) if m.id != member.id]
    return random.choice(members) if members else member


class FunMenuView(discord.ui.View):
    def __init__(self, bot):
        super().__init__(timeout=180)
        self.bot = bot
        self.add_item(FunMenuSelect(bot))

class FunMenuSelect(discord.ui.Select):
    def __init__(self, bot):
        self.bot = bot
        options = [
            discord.SelectOption(label=label, value=value, description=description[:100])
            for value, label, description in FUN_MODES
        ]
        super().__init__(
            placeholder="Pilih fun mode...",
            options=options,
            custom_id="vreeo:fun:menu",
        )

    async def callback(self, interaction: discord.Interaction):
        await handle_fun_mode(interaction, self.values[0])


async def handle_fun_mode(interaction: discord.Interaction, mode: str):
    member = interaction.user
    members = fun_members(interaction)

    if not members:
        await interaction.response.send_message(
            "Belum ada member yang bisa dipakai.",
            ephemeral=True,
        )
        return

    if mode == "millionaire":
        cog = interaction.client.get_cog("Millionaire") or interaction.client.get_cog("millionaire")
        if not cog:
            await interaction.response.send_message("Game Millionaire belum siap.", ephemeral=True)
            return
        from cogs.millionaire import MillionaireModeView
        await interaction.response.edit_message(
            content="💰 **Be a Millionaire**\nPilih mode permainan:",
            embed=None,
            view=MillionaireModeView(cog),
        )
        return

    if mode == "guess":
        if len(members) < 2:
            await interaction.response.send_message(
                "Butuh minimal 2 member.",
                ephemeral=True,
            )
            return
        answer = random.choice(members)
        pool = [m for m in members if m.id != answer.id]
        choices = [answer] + random.sample(pool, min(24, len(pool)))
        random.shuffle(choices)
        roles = [r.name for r in answer.roles if r.name != "@everyone"]
        clue = (
            f"Roles: {len(roles)} • "
            f"Joined: {answer.joined_at.strftime('%Y-%m-%d') if answer.joined_at else 'unknown'}"
        )
        await interaction.response.edit_message(
            content=f"**Guess the Member**\nClue: {clue}",
            view=GuessView(choices, answer.id),
        )
        return

    if mode == "lore":
        templates = [
            f"{member.display_name} awalnya cuma datang buat lihat-lihat. "
            "Tiga minggu kemudian, namanya sudah muncul di hampir setiap cerita server.",
            f"Menurut arsip yang tidak pernah ditemukan, {member.display_name} "
            "adalah orang pertama yang tahu kalau kekacauan hari ini akan terjadi.",
            f"{member.display_name} tidak mencari lore. Lore yang terus menemukan {member.display_name}.",
            f"Konon {member.display_name} punya satu aturan: jangan panik sebelum semua orang lain panik dulu.",
        ]
        text = random.choice(templates)

    elif mode == "roast":
        text = random.choice([
            f"{member.mention}, kalau niat bisa dijadikan resource, kamu sudah full inventory.",
            f"{member.mention} punya bakat luar biasa: online tanpa terlihat melakukan apa-apa.",
            f"Breaking news: {member.mention} kembali membuka Discord untuk alasan yang tidak diketahui.",
            f"{member.mention} bukan AFK. Dia cuma sedang menjalankan background process.",
        ])

    elif mode == "compliment":
        text = random.choice([
            f"{member.mention} hari ini punya +10 charisma tanpa perlu upgrade.",
            f"Kalau server punya MVP kategori vibes, {member.mention} masuk shortlist.",
            f"{member.mention} somehow berhasil bikin server terasa lebih hidup.",
            f"Stat teamwork {member.mention}: unexpectedly solid.",
        ])

    elif mode == "ship":
        other = fun_other_member(interaction, member)
        score = random.randint(1, 100)
        verdict = random.choice([
            "chemistry terdeteksi",
            "potensi chaos sangat tinggi",
            "masih perlu satu season lagi",
            "server belum siap melihat hasilnya",
        ])
        text = f"❤️ **Ship Scanner**\n{member.mention} × {other.mention}\n**{score}%** — {verdict}."

    elif mode == "duel":
        other = fun_other_member(interaction, member)
        a = random.randint(1, 100)
        b = random.randint(1, 100)
        if a == b:
            result = "DRAW. Keduanya terlalu absurd untuk dikalahkan."
        else:
            winner = member if a > b else other
            result = f"Winner: {winner.mention}"
        text = (
            f"⚔️ **Duel**\n{member.mention}: **{a}**\n"
            f"{other.mention}: **{b}**\n{result}"
        )

    elif mode == "roulette":
        target = random.choice(members)
        text = f"🎲 **Server Roulette**\nYang terpilih hari ini: {target.mention}"

    elif mode == "sus":
        score = random.randint(0, 100)
        verdict = (
            "aman" if score < 25 else
            "agak mencurigakan" if score < 50 else
            "sus" if score < 75 else
            "ALARM MERAH"
        )
        text = f"🕵️ **Sus Meter**\n{member.mention}: **{score}%** — {verdict}."

    elif mode == "iq":
        score = random.randint(70, 160)
        text = f"🧠 **Joke IQ Test**\n{member.mention}: **{score} IQ**\n*Hasil ini sepenuhnya buat seru-seruan.*"

    elif mode == "aura":
        score = random.randint(1, 100)
        aura = random.choice(["chaotic", "mysterious", "main character", "NPC premium", "legendary"])
        text = f"🌌 **Aura Scan**\n{member.mention}: **{score}/100**\nAura: **{aura}**"

    elif mode == "luck":
        score = random.randint(1, 100)
        text = f"🍀 **Luck Check**\n{member.mention} punya **{score}% luck** hari ini."

    elif mode == "fortune":
        text = f"🔮 **Fortune**\n{member.mention}: " + random.choice([
            "Hari ini kamu akan membuka Discord tepat saat sesuatu terjadi.",
            "Seseorang akan mention kamu ketika kamu sedang tidak siap.",
            "Keputusan random hari ini justru akan jadi cerita paling lucu.",
            "Jangan skip satu chat penting hari ini.",
        ])

    elif mode == "achievement":
        text = f"🏆 **Achievement Unlocked**\n{member.mention}\n" + random.choice([
            "**Professional Lurker** — berhasil online tanpa meninggalkan jejak.",
            "**Last Minute Hero** — muncul tepat ketika dibutuhkan.",
            "**Certified Yapper** — speech stat mencapai level berbahaya.",
            "**Server Veteran** — selamat dari terlalu banyak drama.",
        ])

    elif mode == "title":
        title = random.choice([
            "The Professional Yapper",
            "Lord of Last Minute",
            "Guardian of Random Chat",
            "Supreme Lurker",
            "Minister of Chaos",
            "The Unscheduled Main Character",
            "Certified Button Masher",
            "Grandmaster of AFK",
        ])
        text = f"👑 **Random Title**\n{member.mention} sekarang bergelar:\n**{title}**"

    elif mode == "wanted":
        crime = random.choice([
            "terlalu sering menghilang saat dibutuhkan",
            "menyebarkan chaos tanpa izin",
            "menyimpan lore server terlalu banyak",
            "terlihat online tetapi tidak menjawab",
        ])
        reward = random.randint(10, 999)
        text = (
            f"🚨 **WANTED**\n{member.mention}\n"
            f"Crime: {crime}\nReward: **{reward} internet points**"
        )

    elif mode == "character":
        role = random.choice([
            "Protagonist",
            "NPC yang ternyata penting",
            "Villain dengan alasan valid",
            "Side Character yang selalu mencuri scene",
            "Mysterious Stranger",
        ])
        text = f"🎭 **Character Roll**\n{member.mention} = **{role}**"

    elif mode == "alignment":
        alignment = random.choice([
            "Lawful Good", "Neutral Good", "Chaotic Good",
            "Lawful Neutral", "True Neutral", "Chaotic Neutral",
            "Lawful Evil", "Neutral Evil", "Chaotic Evil",
        ])
        text = f"⚖️ **Alignment Roll**\n{member.mention}: **{alignment}**"

    elif mode == "stats":
        stats = {
            "STR": random.randint(1, 20),
            "DEX": random.randint(1, 20),
            "INT": random.randint(1, 20),
            "CHA": random.randint(1, 20),
            "LUCK": random.randint(1, 20),
        }
        lines = [f"**{key}** {value}/20" for key, value in stats.items()]
        text = f"🧙 **RPG Stats — {member.display_name}**\n" + " • ".join(lines)

    elif mode == "prophecy":
        text = f"☄️ **Prophecy**\n{member.mention}: " + random.choice([
            "suatu hari akan menjadi penyebab semua orang pindah channel.",
            "akan menemukan sesuatu yang sebenarnya sudah ada di pinned message.",
            "akan online tepat sebelum kekacauan dimulai.",
            "akan mendapatkan lore baru tanpa pernah memintanya.",
        ])

    elif mode == "courtroom":
        crime = random.choice([
            "membaca chat tanpa membalas",
            "menghilang setelah bilang 'bentar'",
            "membawa terlalu banyak chaos ke server",
            "menjadi tersangka utama dalam kasus random",
        ])
        verdict = random.choice([
            "BEBAS karena kurang bukti.",
            "BERSALAH. Hukuman: disuruh touch grass.",
            "DITUNDA. Sidang berikutnya setelah bukti tambahan.",
            "BERSALAH, tapi hakim mengakui itu lucu.",
        ])
        text = (
            f"⚖️ **Vreeo Courtroom**\n"
            f"Terdakwa: {member.mention}\n"
            f"Tuduhan: {crime}\n"
            f"Verdict: **{verdict}**"
        )

    else:
        text = "Mode fun tidak dikenal."

    await interaction.response.edit_message(
        content=text,
        view=FunMenuView(interaction.client),
    )


class FunGroup(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="fun", description="Buka menu mini-game dan fun server")
    async def fun(self, interaction: discord.Interaction):
        embed = discord.Embed(
            title="🎮 Vreeo Fun",
            description="Pilih mini-game dari dropdown di bawah.",
        )
        await interaction.response.send_message(
            embed=embed,
            view=FunMenuView(self.bot),
        )



class PollAdminGroup(commands.GroupCog, name="polladmin"):
    def __init__(self, bot):
        self.bot = bot
        super().__init__()

    @app_commands.command(name="edit", description="Edit pengaturan dasar poll")
    @require_admin(manage_guild=True)
    async def edit(
        self,
        interaction: discord.Interaction,
        poll_id: str,
        question: str | None = None,
        results_public: bool | None = None,
    ):
        rows = await asyncio.to_thread(
            sheets.supabase_select,
            "polls",
            f"?id=eq.{q(poll_id.strip())}&guild_id=eq.{interaction.guild_id}&limit=1",
        )
        if not isinstance(rows, list) or not rows:
            await interaction.response.send_message("Poll gak ketemu.", ephemeral=True)
            return
        row = rows[0]
        if row.get("closed"):
            await interaction.response.send_message("Poll sudah ditutup.", ephemeral=True)
            return
        if question is not None:
            question = question.strip()
            if not 2 <= len(question) <= 300:
                await interaction.response.send_message("Question 2-300 karakter.", ephemeral=True)
                return
            row["question"] = question
        if results_public is not None:
            row["results_public"] = results_public
        ok = await asyncio.to_thread(sheets.supabase_upsert, "polls", [row], "id")
        if not ok:
            await interaction.response.send_message("Gagal mengubah poll.", ephemeral=True)
            return
        channel = interaction.guild.get_channel(int(row["channel_id"])) if row.get("channel_id") else None
        if isinstance(channel, discord.TextChannel) and row.get("message_id"):
            try:
                message = await channel.fetch_message(int(row["message_id"]))
                votes = await asyncio.to_thread(
                    sheets.supabase_select,
                    "poll_votes",
                    f"?poll_id=eq.{q(row['id'])}",
                )
                await message.edit(embed=poll_embed(row, votes or []), view=PollView(row))
            except (discord.NotFound, discord.Forbidden, discord.HTTPException, ValueError):
                pass
        await interaction.response.send_message("Poll di-update.", ephemeral=True)

    @app_commands.command(name="results", description="Lihat hasil poll")
    @require_admin(manage_guild=True)
    async def results(self, interaction: discord.Interaction, poll_id: str):
        rows = await asyncio.to_thread(
            sheets.supabase_select,
            "polls",
            f"?id=eq.{q(poll_id.strip())}&guild_id=eq.{interaction.guild_id}&limit=1",
        )
        if not isinstance(rows, list) or not rows:
            await interaction.response.send_message("Poll gak ketemu.", ephemeral=True)
            return
        row = rows[0]
        votes = await asyncio.to_thread(
            sheets.supabase_select,
            "poll_votes",
            f"?poll_id=eq.{q(row['id'])}",
        )
        await interaction.response.send_message(
            embed=poll_embed(row, votes or []),
            ephemeral=True,
        )

    @app_commands.command(name="close", description="Tutup poll aktif")
    @require_admin(manage_guild=True)
    async def close(self, interaction: discord.Interaction, poll_id: str):
        rows = await asyncio.to_thread(
            sheets.supabase_select,
            "polls",
            f"?id=eq.{q(poll_id.strip())}&guild_id=eq.{interaction.guild_id}&limit=1",
        )
        if not isinstance(rows, list) or not rows:
            await interaction.response.send_message("Poll gak ketemu.", ephemeral=True)
            return
        row = rows[0]
        if row.get("closed"):
            await interaction.response.send_message("Poll sudah ditutup.", ephemeral=True)
            return
        row["closed"] = True
        ok = await asyncio.to_thread(sheets.supabase_upsert, "polls", [row], "id")
        if not ok:
            await interaction.response.send_message("Gagal menutup poll.", ephemeral=True)
            return
        channel = interaction.guild.get_channel(int(row["channel_id"])) if row.get("channel_id") else None
        if isinstance(channel, discord.TextChannel) and row.get("message_id"):
            try:
                message = await channel.fetch_message(int(row["message_id"]))
                votes = await asyncio.to_thread(
                    sheets.supabase_select,
                    "poll_votes",
                    f"?poll_id=eq.{q(row['id'])}",
                )
                await message.edit(view=None, embed=poll_embed(row, votes or []))
            except (discord.NotFound, discord.Forbidden, discord.HTTPException, ValueError):
                pass
        await interaction.response.send_message("Poll ditutup.", ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(WelcomeGroup(bot))
    await bot.add_cog(EmbedGroup(bot))
    await bot.add_cog(PollGroup(bot))
    await bot.add_cog(PollAdminGroup(bot))
    await bot.add_cog(FunGroup(bot))
