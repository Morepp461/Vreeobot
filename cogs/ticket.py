from __future__ import annotations

import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import discord
from discord import app_commands
from discord.ext import commands

import sheets

WIB = ZoneInfo("Asia/Jakarta")

TICKET_SELECT_CUSTOM_ID = "ticket_category_select"
NONE_VALUE = "__none__"
PLACEHOLDER_VALUE = "__placeholder__"


def _emoji_or_none(raw: str | None):
    return raw if raw else None


class TicketCategorySelect(discord.ui.Select):
    def __init__(self, categories: list[dict] | None):
        categories = categories or []
        if categories:
            options = [
                discord.SelectOption(
                    label=cat["name"][:100],
                    value=cat["name"][:100],
                    emoji=_emoji_or_none(cat.get("emoji")),
                )
                for cat in categories[:25]
            ]
        else:
            # Cuma placeholder biar View valid pas registrasi persistent di startup;
            # panel beneran selalu di-generate ulang dengan kategori asli lewat /ticket panel.
            options = [discord.SelectOption(label="Belum ada kategori", value=PLACEHOLDER_VALUE)]

        super().__init__(
            placeholder="Pilih kategori tiket...",
            min_values=1,
            max_values=1,
            options=options,
            custom_id=TICKET_SELECT_CUSTOM_ID,
        )

    async def callback(self, interaction: discord.Interaction):
        category = self.values[0]
        if category in (NONE_VALUE, PLACEHOLDER_VALUE):
            await interaction.response.send_message(
                "Panel ini belum siap / belum ada kategori. Hubungi admin buat `/ticket panel` ulang.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = interaction.guild
        guild_id = str(guild.id)

        # Reset tampilan dropdown di pesan panel biar gak ada kategori yang "nyantol"
        # keliatan ke-checklist dari pemilihan sebelumnya (kalau dibiarin, sebagian
        # client Discord nganggep milih kategori yang sama = gak ada perubahan, jadi
        # interaksinya gak kekirim ulang ke bot -> kelihatan kayak "macet").
        try:
            fresh_categories = await asyncio.to_thread(sheets.get_ticket_categories, guild_id)
            await interaction.message.edit(view=TicketPanelView(fresh_categories))
        except Exception:
            pass  # gagal reset select gpp, gak fatal buat proses bikin tiket di bawah

        cfg = await asyncio.to_thread(sheets.get_ticket_config, guild_id)
        if not cfg or not cfg.get("channel_id"):
            await interaction.followup.send("Channel tiket belum di-setup admin.", ephemeral=True)
            return

        channel = guild.get_channel(int(cfg["channel_id"]))
        if channel is None:
            await interaction.followup.send("Channel tiket gak ketemu (mungkin udah dihapus/dipindah).", ephemeral=True)
            return

        role_ids = await asyncio.to_thread(sheets.get_ticket_category_roles, guild_id, category)
        roles = [role for rid in role_ids if (role := guild.get_role(int(rid))) is not None]

        thread_name = f"🎫-{category}-{interaction.user.display_name}"[:100]
        thread = None
        fallback_note = ""
        try:
            thread = await channel.create_thread(
                name=thread_name,
                type=discord.ChannelType.private_thread,
                invitable=False,
                reason=f"Tiket '{category}' dibuka oleh {interaction.user}",
            )
        except discord.Forbidden:
            try:
                thread = await channel.create_thread(
                    name=thread_name,
                    type=discord.ChannelType.public_thread,
                    reason=f"Tiket '{category}' dibuka oleh {interaction.user} (fallback: private thread gak diizinkan)",
                )
                fallback_note = "\n⚠️ Bot gak punya izin bikin private thread, jadi ini thread publik (semua member channel bisa lihat)."
            except Exception as e:
                await interaction.followup.send(f"Gagal bikin thread tiket: `{e}`", ephemeral=True)
                return
        except Exception as e:
            await interaction.followup.send(f"Gagal bikin thread tiket: `{e}`", ephemeral=True)
            return

        try:
            await thread.add_user(interaction.user)
        except Exception:
            pass

        added_ids = {interaction.user.id}
        for role in roles:
            for member in role.members:
                if member.bot or member.id in added_ids:
                    continue
                try:
                    await thread.add_user(member)
                    added_ids.add(member.id)
                except Exception:
                    pass  # lanjut ke member berikutnya walau 1-2 gagal ditambahin

        role_mentions = " ".join(r.mention for r in roles) if roles else None

        embed = discord.Embed(
            title=f"🎫 Tiket: {category}",
            description=(
                f"Dibuka oleh {interaction.user.mention}.\n"
                f"Staff terkait: {role_mentions or 'belum ada role yang di-assign ke kategori ini'}\n\n"
                "Jelasin kebutuhan kamu di sini, staff bakal bantu secepatnya.\n"
                "Tiket ini bisa ditutup pakai `/ticket close` di dalam thread ini."
            ),
            color=discord.Color.blurple(),
            timestamp=datetime.now(WIB),
        )
        await thread.send(
            content=role_mentions,
            embed=embed,
            allowed_mentions=discord.AllowedMentions(roles=True),
        )

        await asyncio.to_thread(
            sheets.log_ticket_open,
            guild_id, str(thread.id), category,
            str(interaction.user.id), str(interaction.user),
        )

        await interaction.followup.send(f"Tiket kamu udah dibuat: {thread.mention} ✅{fallback_note}", ephemeral=True)


class TicketPanelView(discord.ui.View):
    def __init__(self, categories: list[dict] | None = None):
        super().__init__(timeout=None)
        self.add_item(TicketCategorySelect(categories))


class Ticket(commands.GroupCog, name="ticket"):
    """Sistem tiket berbasis thread, lewat /ticket ..."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        super().__init__()

    async def cog_load(self):
        # Registrasi persistent view generik (cuma buat routing interaksi custom_id
        # setelah bot restart). Isi dropdown yang beneran dikirim ulang tiap /ticket panel.
        self.bot.add_view(TicketPanelView(None))

    # ---------- Setup channel ----------

    @app_commands.command(name="set-channel", description="KHUSUS ADMIN. Channel tempat semua thread tiket dibuat")
    @app_commands.checks.has_permissions(administrator=True)
    async def set_channel(self, interaction: discord.Interaction, channel: discord.TextChannel):
        await interaction.response.defer(ephemeral=True, thinking=False)
        await asyncio.to_thread(sheets.upsert_ticket_config, str(interaction.guild_id), channel_id=channel.id)
        await interaction.followup.send(
            f"Channel tiket di-set ke {channel.mention} ✅\nSelanjutnya jalanin `/ticket panel` di sini kalau belum.",
            ephemeral=True,
        )

    # ---------- Kategori ----------

    @app_commands.command(name="category-add", description="KHUSUS ADMIN. Tambah/update kategori tiket")
    @app_commands.describe(nama="Nama kategori, contoh: Development", emoji="Emoji buat kategori ini (opsional)")
    @app_commands.checks.has_permissions(administrator=True)
    async def category_add(self, interaction: discord.Interaction, nama: str, emoji: str = ""):
        await interaction.response.defer(ephemeral=True, thinking=False)
        await asyncio.to_thread(sheets.upsert_ticket_category, str(interaction.guild_id), nama, emoji)
        await interaction.followup.send(
            f"Kategori **{nama}** {emoji} disimpan. Jalanin `/ticket panel` lagi biar dropdown ke-update ✅",
            ephemeral=True,
        )

    @app_commands.command(name="category-remove", description="KHUSUS ADMIN. Hapus kategori tiket")
    @app_commands.checks.has_permissions(administrator=True)
    async def category_remove(self, interaction: discord.Interaction, nama: str):
        await interaction.response.defer(ephemeral=True, thinking=False)
        removed = await asyncio.to_thread(sheets.remove_ticket_category, str(interaction.guild_id), nama)
        if removed:
            await interaction.followup.send(
                f"Kategori **{nama}** dihapus. Jalanin `/ticket panel` lagi biar dropdown ke-update ✅", ephemeral=True
            )
        else:
            await interaction.followup.send(f"Kategori **{nama}** gak ketemu.", ephemeral=True)

    @app_commands.command(name="category-list", description="Lihat semua kategori tiket & role yang di-assign")
    async def category_list(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=False)
        guild_id = str(interaction.guild_id)
        categories = await asyncio.to_thread(sheets.get_ticket_categories, guild_id)
        if not categories:
            await interaction.followup.send("Belum ada kategori tiket. Mulai dari `/ticket category-add`.", ephemeral=True)
            return

        lines = []
        for cat in categories:
            role_ids = await asyncio.to_thread(sheets.get_ticket_category_roles, guild_id, cat["name"])
            role_mentions = ", ".join(f"<@&{rid}>" for rid in role_ids) if role_ids else "—"
            emoji_prefix = f"{cat['emoji']} " if cat["emoji"] else ""
            lines.append(f"{emoji_prefix}**{cat['name']}** — {role_mentions}")

        await interaction.followup.send("\n".join(lines), ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    # ---------- Role per kategori ----------

    @app_commands.command(name="role-add", description="KHUSUS ADMIN. Role yang otomatis ditambahin ke thread buat kategori ini")
    @app_commands.checks.has_permissions(administrator=True)
    async def role_add(self, interaction: discord.Interaction, kategori: str, role: discord.Role):
        await interaction.response.defer(ephemeral=True, thinking=False)
        guild_id = str(interaction.guild_id)
        categories = await asyncio.to_thread(sheets.get_ticket_categories, guild_id)
        if not any(c["name"].strip().lower() == kategori.strip().lower() for c in categories):
            await interaction.followup.send(
                f"Kategori **{kategori}** belum terdaftar. Bikin dulu pakai `/ticket category-add`.", ephemeral=True
            )
            return
        await asyncio.to_thread(sheets.add_ticket_category_role, guild_id, kategori, str(role.id))
        await interaction.followup.send(f"{role.mention} ditambahin ke kategori **{kategori}** ✅", ephemeral=True)

    @app_commands.command(name="role-remove", description="KHUSUS ADMIN. Lepas role dari kategori tiket")
    @app_commands.checks.has_permissions(administrator=True)
    async def role_remove(self, interaction: discord.Interaction, kategori: str, role: discord.Role):
        await interaction.response.defer(ephemeral=True, thinking=False)
        removed = await asyncio.to_thread(
            sheets.remove_ticket_category_role, str(interaction.guild_id), kategori, str(role.id)
        )
        if removed:
            await interaction.followup.send(f"{role.mention} dilepas dari kategori **{kategori}** ✅", ephemeral=True)
        else:
            await interaction.followup.send("Kombinasi kategori/role itu gak ketemu.", ephemeral=True)

    # ---------- Panel & penutupan tiket ----------

    @app_commands.command(name="panel", description="KHUSUS ADMIN. Post/refresh dropdown pembuka tiket ke channel tiket")
    @app_commands.checks.has_permissions(administrator=True)
    async def panel(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=False)
        guild_id = str(interaction.guild_id)
        cfg = await asyncio.to_thread(sheets.get_ticket_config, guild_id)
        if not cfg or not cfg.get("channel_id"):
            await interaction.followup.send("Set channel tiket dulu pakai `/ticket set-channel`.", ephemeral=True)
            return
        channel = interaction.guild.get_channel(int(cfg["channel_id"]))
        if channel is None:
            await interaction.followup.send("Channel tiket gak ketemu (mungkin udah dihapus/dipindah).", ephemeral=True)
            return

        categories = await asyncio.to_thread(sheets.get_ticket_categories, guild_id)
        if not categories:
            await interaction.followup.send("Tambahin minimal 1 kategori dulu pakai `/ticket category-add`.", ephemeral=True)
            return

        embed = discord.Embed(
            title="🎫 Buka Tiket",
            description="Pilih kategori di bawah buat buka tiket baru (thread privat sama staff terkait).",
            color=discord.Color.blurple(),
        )
        await channel.send(embed=embed, view=TicketPanelView(categories))
        await interaction.followup.send(f"Panel tiket diposting ke {channel.mention} ✅", ephemeral=True)

    # ---------- Tambah/keluarin partisipan tiket ----------

    async def _validate_ticket_thread(self, interaction: discord.Interaction) -> discord.Thread | None:
        """Return thread kalau ini beneran thread tiket & user manggil dari dalamnya, else None (udah reply error)."""
        channel = interaction.channel
        if not isinstance(channel, discord.Thread):
            await interaction.response.send_message("Command ini cuma bisa dipake di dalam thread tiket.", ephemeral=True)
            return None

        cfg = await asyncio.to_thread(sheets.get_ticket_config, str(interaction.guild_id))
        if not cfg or str(channel.parent_id) != str(cfg.get("channel_id")):
            await interaction.response.send_message("Command ini cuma bisa dipake di dalam thread tiket.", ephemeral=True)
            return None

        return channel

    @app_commands.command(name="add", description="Tambahin member lain ke tiket ini (jalanin di dalam thread tiket)")
    @app_commands.describe(member="Member yang mau ditambahin ke thread tiket ini")
    async def add_member(self, interaction: discord.Interaction, member: discord.Member):
        channel = await self._validate_ticket_thread(interaction)
        if channel is None:
            return

        thread_members = await channel.fetch_members()
        if not any(tm.id == interaction.user.id for tm in thread_members):
            await interaction.response.send_message("Kamu bukan bagian dari tiket ini.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=False, thinking=False)
        try:
            await channel.add_user(member)
        except discord.Forbidden:
            await interaction.followup.send("Bot gak punya izin buat nambahin member ke thread ini.")
            return
        except Exception as e:
            await interaction.followup.send(f"Gagal nambahin {member.mention}: `{e}`")
            return

        await interaction.followup.send(f"{member.mention} ditambahin ke tiket ini oleh {interaction.user.mention} ✅")

    @app_commands.command(name="remove", description="Keluarin member dari tiket ini (jalanin di dalam thread tiket)")
    @app_commands.describe(member="Member yang mau dikeluarin dari thread tiket ini")
    async def remove_member(self, interaction: discord.Interaction, member: discord.Member):
        channel = await self._validate_ticket_thread(interaction)
        if channel is None:
            return

        thread_members = await channel.fetch_members()
        if not any(tm.id == interaction.user.id for tm in thread_members):
            await interaction.response.send_message("Kamu bukan bagian dari tiket ini.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=False, thinking=False)
        try:
            await channel.remove_user(member)
        except discord.Forbidden:
            await interaction.followup.send("Bot gak punya izin buat ngeluarin member dari thread ini.")
            return
        except Exception as e:
            await interaction.followup.send(f"Gagal ngeluarin {member.mention}: `{e}`")
            return

        await interaction.followup.send(f"{member.mention} dikeluarin dari tiket ini oleh {interaction.user.mention}.")

    @app_commands.command(name="close", description="Tutup tiket ini (jalanin di dalam thread tiket)")
    async def close(self, interaction: discord.Interaction):
        channel = interaction.channel
        if not isinstance(channel, discord.Thread):
            await interaction.response.send_message("Command ini cuma bisa dipake di dalam thread tiket.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=False, thinking=False)
        await asyncio.to_thread(
            sheets.log_ticket_close,
            str(interaction.guild_id), str(channel.id),
            str(interaction.user.id), str(interaction.user),
        )
        await interaction.followup.send(f"Tiket ditutup oleh {interaction.user.mention}. Thread di-archive & lock. 🔒")
        await channel.edit(archived=True, locked=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(Ticket(bot))
