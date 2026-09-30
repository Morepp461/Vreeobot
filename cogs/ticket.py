from __future__ import annotations

import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import discord
from discord import app_commands
from discord.ext import commands

import sheets
from premium_data import record_development_event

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
            if category.strip().casefold() in {"team development", "driver development"}:
                await interaction.followup.send(
                    "Development ticket wajib private thread karena berisi data Development. "
                    "Bot tidak punya izin membuat private thread di channel ini.",
                    ephemeral=True,
                )
                return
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

        if category.strip().casefold() in {"team development", "driver development"}:
            context = await asyncio.to_thread(
                sheets.get_development_ticket_context,
                guild_id, str(thread.id), str(interaction.user.id),
            )
            if context:
                await thread.send(
                    embed=_development_embed(context["scope"], context["target"], context["development"]),
                    view=DevelopmentTicketView(),
                )
            else:
                await thread.send(
                    "⚠️ Screening Development gagal atau data member tidak memenuhi akses. "
                    "Tidak ada perubahan spreadsheet. Silakan input ulang/buka ticket yang benar."
                )

        await interaction.followup.send(f"Tiket kamu udah dibuat: {thread.mention} ✅{fallback_note}", ephemeral=True)


def _dev_fmt(value):
    if value is None:
        return "-"
    value = float(value)
    return str(int(value)) if value.is_integer() else f"{value:g}"


def _development_embed(scope: str, name: str, data: dict) -> discord.Embed:
    embed = discord.Embed(title="Development Screening", color=discord.Color.blue())
    if scope == "driver":
        embed.description = (
            f"**Driver:** {name}\n**Dev Point:** {_dev_fmt(data['dev_point'])}\n"
            f"**Used DDP:** {_dev_fmt(data['used_dp'])}\n**Available DDP:** {_dev_fmt(data['available_dp'])}"
        )
        items = data["skills"]
        title = "DRIVER SKILL"
    else:
        embed.description = (
            f"**Team:** {name}\n**Dev Point:** {_dev_fmt(data['dev_point'])}\n"
            f"**Used TDP:** {_dev_fmt(data['used_dp'])}\n**Available TDP:** {_dev_fmt(data['available_dp'])}"
        )
        items = data["parts"]
        title = "PREMIO"
    lines = ["**Item** | **Nilai Awal** | **Nilai Akhir**"]
    for item in items:
        lines.append(f"{item['name']} | {_dev_fmt(item['initial'])} | {_dev_fmt(item['final'])}")
    embed.add_field(name=title, value="\n".join(lines), inline=False)
    if scope == "team":
        lines = ["**Car Part** | **Nilai Awal** | **Nilai Akhir**"]
        for item in data["zwei_parts"]:
            lines.append(f"{item['name']} | {_dev_fmt(item['initial'])} | {_dev_fmt(item['final'])}")
        embed.add_field(name="ZWEI", value="\n".join(lines), inline=False)
    return embed


async def _dev_context(interaction):
    return await asyncio.to_thread(
        sheets.get_development_ticket_context,
        str(interaction.guild_id),
        str(interaction.channel_id),
        str(interaction.user.id),
    )


class DevelopmentPointModal(discord.ui.Modal, title="Request Dev Point"):
    def __init__(self, source_message: discord.Message | None = None):
        super().__init__()
        self.source_message = source_message

    amount = discord.ui.TextInput(label="Jumlah Dev Point", placeholder="Minimal 10", required=True, max_length=4)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=False, thinking=True)
        context = await _dev_context(interaction)
        if not context:
            await interaction.followup.send("Tiket/data tidak valid. Input ulang.", ephemeral=False)
            return
        try:
            amount = int(str(self.amount.value).strip())
        except ValueError:
            await interaction.followup.send("Jumlah Dev Point harus angka bulat. Input ulang.", ephemeral=False)
            return
        try:
            data = await asyncio.to_thread(sheets.add_development_points, context["target"], context["scope"], amount)
        except ValueError as e:
            await interaction.followup.send(f"{e} Input ulang.", ephemeral=False)
            return
        except Exception:
            await interaction.followup.send("Request gagal. Tidak ada perubahan yang dianggap berhasil. Input ulang.", ephemeral=False)
            return
        # The successful write already returns the authoritative updated DP totals.
        # Reuse the original screening context so we do not perform a second full
        # Development Sheet read and keep the Discord interaction responsive.
        development = dict(context["development"])
        development.update({
            "dev_point": data["dev_point"],
            "used_dp": data["used_dp"],
            "available_dp": data["available_dp"],
        })
        embed = _development_embed(
            context["scope"],
            context["target"],
            development,
        )
        try:
            if self.source_message is not None:
                await self.source_message.edit(
                    embed=embed,
                    view=DevelopmentTicketView(disable_dp=True),
                )
                # The modal interaction was deferred with thinking=True, so the
                # interaction itself must still receive a followup to clear the
                # Discord "thinking..." state after editing the screening message.
                await interaction.followup.send(
                    "Dev Point berhasil diproses dan screening sudah diperbarui.",
                    ephemeral=True,
                )
            else:
                await interaction.followup.send(embed=embed, ephemeral=False)
        except Exception:
            # The Dev Point write already succeeded. Keep the success visible even
            # if the original screening message can no longer be edited.
            await interaction.followup.send(
                embed=embed,
                ephemeral=False,
            )


class DevelopmentUpgradeModal(discord.ui.Modal):
    def __init__(self, session, item_name):
        super().__init__(title="Input Upgrade Point")
        self.session = session
        self.item_name = item_name
        self.points = discord.ui.TextInput(
            label=f"Upgrade untuk {item_name[:40]}",
            placeholder="Contoh: 5",
            required=True,
            max_length=3,
        )
        self.add_item(self.points)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=False, thinking=True)
        try:
            amount = int(str(self.points.value).strip())
            if amount <= 0:
                raise ValueError
        except ValueError:
            await interaction.followup.send(
                "Jumlah upgrade harus angka bulat positif. Input ulang.",
                ephemeral=False,
            )
            return

        key = self.item_name.strip().casefold()
        if key in {name.strip().casefold() for name, _ in self.session.pending}:
            await interaction.followup.send(
                f"**{self.item_name}** sudah ada di daftar sementara. Pilih part/skill lain.",
                ephemeral=False,
            )
            return

        self.session.pending.append((self.item_name, amount))
        self.session._refresh_select()
        total = sum(value for _, value in self.session.pending)
        lines = [f"• {name}: +{value}" for name, value in self.session.pending]
        await interaction.followup.send(
            f"**Draft upgrade:**\n"
            + "\n".join(lines)
            + f"\n\n**Total draft: {total} DP**\n"
            "Belum ditulis ke spreadsheet. Pilih item lain atau tekan **Selesai & Ajukan**.",
            view=self.session,
            ephemeral=False,
        )


class DevelopmentUpgradeSelect(discord.ui.Select):
    def __init__(self, session, items):
        self.session = session
        options = [
            discord.SelectOption(
                label=i["name"][:100],
                value=i["name"][:100],
            )
            for i in items
            if i["name"].strip().casefold()
            not in {name.strip().casefold() for name, _ in session.pending}
        ]
        if not options:
            options = [discord.SelectOption(label="Semua item sudah dipilih", value="__none__", default=True)]
        super().__init__(
            placeholder="Pilih part/skill berikutnya...",
            min_values=1,
            max_values=1,
            options=options,
        )

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.session.owner_id:
            await interaction.response.send_message(
                "Draft ini hanya bisa diubah oleh pemilik tiket.",
                ephemeral=False,
            )
            return
        if self.values[0] == "__none__":
            await interaction.response.send_message(
                "Semua item yang tersedia sudah dipilih.",
                ephemeral=False,
            )
            return
        await interaction.response.send_modal(
            DevelopmentUpgradeModal(self.session, self.values[0])
        )


class DevelopmentUpgradeEditSelect(discord.ui.Select):
    def __init__(self, session):
        self.session = session
        options = [
            discord.SelectOption(
                label=f"{name[:80]} (+{amount})",
                value=name[:100],
            )
            for name, amount in session.pending
        ]
        super().__init__(
            placeholder="Pilih part/skill yang mau diedit...",
            min_values=1,
            max_values=1,
            options=options,
        )

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.session.owner_id:
            await interaction.response.send_message(
                "Draft ini hanya bisa diubah oleh pemilik tiket.",
                ephemeral=False,
            )
            return
        self.view.selected_item = self.values[0]
        await interaction.response.send_message(
            f"**{self.values[0]}** dipilih. Sekarang pilih **Edit Nilai** atau **Hapus dari Draft**.",
            ephemeral=False,
        )


class DevelopmentUpgradeEditModal(discord.ui.Modal):
    def __init__(self, session, item_name):
        super().__init__(title="Edit Upgrade Point")
        self.session = session
        self.item_name = item_name
        current = next((value for name, value in session.pending if name.casefold() == item_name.casefold()), 0)
        self.points = discord.ui.TextInput(
            label=f"Upgrade untuk {item_name[:40]}",
            placeholder=f"Nilai sekarang: {current}",
            default=str(current),
            required=True,
            max_length=3,
        )
        self.add_item(self.points)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=False, thinking=True)
        try:
            amount = int(str(self.points.value).strip())
            if amount <= 0:
                raise ValueError
        except ValueError:
            await interaction.followup.send(
                "Jumlah upgrade harus angka bulat positif. Input ulang.",
                ephemeral=False,
            )
            return

        for index, (name, _) in enumerate(self.session.pending):
            if name.casefold() == self.item_name.casefold():
                self.session.pending[index] = (name, amount)
                break

        total = sum(value for _, value in self.session.pending)
        lines = [f"• {name}: +{value}" for name, value in self.session.pending]
        await interaction.followup.send(
            "**Draft upgrade diperbarui:**\n"
            + "\n".join(lines)
            + f"\n\n**Total draft: {total} DP**",
            view=self.session,
            ephemeral=False,
        )


class DevelopmentUpgradeEditView(discord.ui.View):
    def __init__(self, session):
        super().__init__(timeout=120)
        self.session = session
        self.selected_item = None
        self.add_item(DevelopmentUpgradeEditSelect(session))

    @discord.ui.button(label="Edit Nilai", style=discord.ButtonStyle.primary)
    async def edit_value(self, interaction: discord.Interaction, button):
        if interaction.user.id != self.session.owner_id:
            await interaction.response.send_message(
                "Draft ini hanya bisa diubah oleh pemilik tiket.",
                ephemeral=False,
            )
            return
        if not self.selected_item:
            await interaction.response.send_message(
                "Pilih dulu part/skill yang mau diedit.",
                ephemeral=False,
            )
            return
        await interaction.response.send_modal(
            DevelopmentUpgradeEditModal(self.session, self.selected_item)
        )

    @discord.ui.button(label="Hapus dari Draft", style=discord.ButtonStyle.danger)
    async def remove_item(self, interaction: discord.Interaction, button):
        if interaction.user.id != self.session.owner_id:
            await interaction.response.send_message(
                "Draft ini hanya bisa diubah oleh pemilik tiket.",
                ephemeral=False,
            )
            return
        if not self.selected_item:
            await interaction.response.send_message(
                "Pilih dulu part/skill yang mau dihapus.",
                ephemeral=False,
            )
            return

        key = self.selected_item.strip().casefold()
        original_len = len(self.session.pending)
        self.session.pending = [
            (name, amount)
            for name, amount in self.session.pending
            if name.strip().casefold() != key
        ]
        if len(self.session.pending) == original_len:
            await interaction.response.send_message(
                "Item itu sudah tidak ada di draft.",
                ephemeral=False,
            )
            return

        removed_name = self.selected_item
        self.selected_item = None
        self.session._refresh_select()
        total = sum(value for _, value in self.session.pending)
        lines = [f"• {name}: +{value}" for name, value in self.session.pending]

        await interaction.response.send_message(
            f"**{removed_name}** dihapus dari draft. Item tersebut sekarang bisa dipilih lagi.\n"
            + ("\n".join(lines) if lines else "Draft sekarang kosong.")
            + f"\n\n**Total draft: {total} DP**",
            view=self.session,
            ephemeral=False,
        )

class DevelopmentUpgradeSessionView(discord.ui.View):
    def __init__(self, scope, category, data, owner_id, source_message=None):
        super().__init__(timeout=300)
        self.scope = scope
        self.category = category
        self.data = data
        self.owner_id = int(owner_id)
        self.source_message = source_message
        self.pending: list[tuple[str, int]] = []
        self.submitting = False
        self.items = data["skills"] if scope == "driver" else (
            data["parts"] if category == "PREMIO" else data["zwei_parts"]
        )
        self._refresh_select()

    def _refresh_select(self):
        for child in list(self.children):
            if isinstance(child, DevelopmentUpgradeSelect):
                self.remove_item(child)
        available = [
            item for item in self.items
            if item["name"].strip().casefold()
            not in {name.strip().casefold() for name, _ in self.pending}
        ]
        if available:
            self.add_item(DevelopmentUpgradeSelect(self, available))
        else:
            self.add_item(
                discord.ui.Button(
                    label="Semua item sudah dipilih",
                    style=discord.ButtonStyle.secondary,
                    disabled=True,
                )
            )

    @discord.ui.button(label="Edit Upgrade", style=discord.ButtonStyle.primary, row=1)
    async def edit_upgrade(self, interaction: discord.Interaction, button):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Draft ini hanya bisa diubah oleh pemilik tiket.",
                ephemeral=False,
            )
            return
        if not self.pending:
            await interaction.response.send_message(
                "Belum ada upgrade yang dipilih untuk diedit.",
                ephemeral=False,
            )
            return
        await interaction.response.send_message(
            "Pilih part/skill yang ingin diedit. Total draft akan dihitung ulang otomatis.",
            view=DevelopmentUpgradeEditView(self),
            ephemeral=False,
        )

    @discord.ui.button(label="Selesai & Ajukan", style=discord.ButtonStyle.success)
    async def submit(self, interaction: discord.Interaction, button):
        if self.submitting:
            await interaction.response.send_message(
                "⏳ Draft ini sedang diproses. Tunggu hasilnya dulu.",
                ephemeral=False,
            )
            return
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Draft ini hanya bisa diajukan oleh pemilik tiket.",
                ephemeral=False,
            )
            return
        if not self.pending:
            await interaction.response.send_message(
                "Belum ada upgrade yang dipilih.",
                ephemeral=False,
            )
            return

        # Acknowledge by disabling this session immediately. This prevents repeated
        # clicks while the Google Sheets write is still running.
        self.submitting = True
        for child in self.children:
            child.disabled = True
        button.label = "⏳ Memproses..."
        await interaction.response.edit_message(view=self)
        context = await _dev_context(interaction)
        if not context or context["scope"] != self.scope:
            self.submitting = False
            for child in self.children:
                child.disabled = False
            button.label = "Selesai & Ajukan"
            await interaction.message.edit(view=self)
            await interaction.followup.send(
                "Tiket/data tidak valid. Input ulang.",
                ephemeral=False,
            )
            return

        try:
            data = await asyncio.to_thread(
                sheets.apply_development_upgrades,
                context["target"],
                self.scope,
                self.category,
                list(self.pending),
            )
        except ValueError as e:
            # Tidak ada write parsial: apply_development_upgrades memvalidasi seluruh draft
            # sebelum melakukan satu batch write.
            self.submitting = False
            for child in self.children:
                child.disabled = False
            button.label = "Selesai & Ajukan"
            await interaction.message.edit(view=self)
            await interaction.followup.send(f"{e} Draft tidak diterapkan. Input ulang.", ephemeral=False)
            return
        except Exception:
            self.submitting = False
            for child in self.children:
                child.disabled = False
            button.label = "Selesai & Ajukan"
            await interaction.message.edit(view=self)
            await interaction.followup.send(
                "Upgrade gagal. Draft tidak diterapkan. Input ulang.",
                ephemeral=False,
            )
            return

        try:
            await asyncio.to_thread(
                record_development_event,
                user_id=str(interaction.user.id),
                user_name=str(interaction.user),
                scope=context["scope"],
                target=context["target"],
                category=self.category,
                selections=list(self.pending),
                result=data,
            )
        except Exception:
            # The upgrade write already succeeded; logging must never make a valid
            # Development submission appear failed.
            pass

        self.stop()
        embed = _development_embed(context["scope"], context["target"], data)
        if self.source_message is not None:
            try:
                await self.source_message.edit(
                    embed=embed,
                    view=DevelopmentTicketView(),
                )
            except Exception:
                # The Sheet write already succeeded; a stale/deleted screening
                # message must never make the completed upgrade appear failed.
                pass
        await interaction.followup.send(
            embed=embed,
            ephemeral=False,
        )

    @discord.ui.button(label="Batal", style=discord.ButtonStyle.danger)
    async def cancel(self, interaction: discord.Interaction, button):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Draft ini hanya bisa dibatalkan oleh pemilik tiket.",
                ephemeral=False,
            )
            return
        self.stop()
        await interaction.response.send_message(
            "Draft upgrade dibatalkan. Tidak ada perubahan ke spreadsheet.",
            ephemeral=False,
        )


class DevelopmentTicketView(discord.ui.View):
    def __init__(self, disable_dp: bool = False):
        super().__init__(timeout=None)
        if disable_dp:
            for child in self.children:
                if getattr(child, "custom_id", None) == "devticket:dp":
                    child.disabled = True

    @discord.ui.button(label="Request Dev Point", style=discord.ButtonStyle.primary, custom_id="devticket:dp")
    async def request_dp(self, interaction, button):
        await interaction.response.send_modal(DevelopmentPointModal(interaction.message))

    @discord.ui.button(label="PREMIO", style=discord.ButtonStyle.secondary, custom_id="devticket:premio")
    async def premio(self, interaction, button):
        await interaction.response.defer(ephemeral=False, thinking=True)
        context = await _dev_context(interaction)
        if not context:
            await interaction.followup.send("Tiket/data tidak valid. Input ulang.", ephemeral=False)
            return
        if context["scope"] != "team":
            await interaction.followup.send("PREMIO hanya untuk Team Development.", ephemeral=False)
            return
        await interaction.followup.send(
            "Pilih car part yang mau di-upgrade:",
            view=DevelopmentUpgradeSessionView("team", "PREMIO", context["development"], interaction.user.id, interaction.message),
            ephemeral=False,
        )

    @discord.ui.button(label="ZWEI", style=discord.ButtonStyle.secondary, custom_id="devticket:zwei")
    async def zwei(self, interaction, button):
        await interaction.response.defer(ephemeral=False, thinking=True)
        context = await _dev_context(interaction)
        if not context:
            await interaction.followup.send("Tiket/data tidak valid. Input ulang.", ephemeral=False)
            return
        if context["scope"] != "team":
            await interaction.followup.send("ZWEI hanya untuk Team Development.", ephemeral=False)
            return
        await interaction.followup.send(
            "Pilih car part ZWEI yang mau di-upgrade:",
            view=DevelopmentUpgradeSessionView("team", "ZWEI", context["development"], interaction.user.id, interaction.message),
            ephemeral=False,
        )

    @discord.ui.button(label="Driver Skills", style=discord.ButtonStyle.secondary, custom_id="devticket:driver")
    async def driver(self, interaction, button):
        await interaction.response.defer(ephemeral=False, thinking=True)
        context = await _dev_context(interaction)
        if not context:
            await interaction.followup.send("Tiket/data tidak valid. Input ulang.", ephemeral=False)
            return
        if context["scope"] != "driver":
            await interaction.followup.send("Pilihan ini hanya untuk Driver Development.", ephemeral=False)
            return
        await interaction.followup.send(
            "Pilih driver skill yang mau di-upgrade:",
            view=DevelopmentUpgradeSessionView("driver", None, context["development"], interaction.user.id, interaction.message),
            ephemeral=False,
        )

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
        self.bot.add_view(DevelopmentTicketView())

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
