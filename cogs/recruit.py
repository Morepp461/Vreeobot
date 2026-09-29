from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands


class ApplyModal(discord.ui.Modal, title="Apply ke Tim"):
    def __init__(self, team: str, role: str, contact: discord.Member):
        super().__init__()
        self.team = team
        self.role = role
        self.contact = contact

    nickname = discord.ui.TextInput(label="Nickname kamu", max_length=100)
    experience = discord.ui.TextInput(
        label="Pengalaman / kenapa cocok", style=discord.TextStyle.paragraph, max_length=500, required=False
    )

    async def on_submit(self, interaction: discord.Interaction):
        embed = discord.Embed(
            title=f"📩 Lamaran baru buat {self.team}",
            description=f"Role: **{self.role}**",
            color=discord.Color.blue(),
        )
        embed.add_field(name="Nickname", value=str(self.nickname), inline=False)
        if self.experience.value:
            embed.add_field(name="Pengalaman", value=str(self.experience), inline=False)
        embed.set_footer(text=f"Dari: {interaction.user} ({interaction.user.id})")

        try:
            await self.contact.send(embed=embed)
            await interaction.response.send_message(
                f"Lamaran kamu buat **{self.team}** udah dikirim ke {self.contact.mention} ✅", ephemeral=True
            )
        except discord.Forbidden:
            await interaction.response.send_message(
                "Lamaran gagal dikirim (DM kontak tim-nya ketutup). Coba hubungi mereka langsung ya.",
                ephemeral=True,
            )


class RecruitView(discord.ui.View):
    """Persistent Apply button; post data is reconstructed from the message."""
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="📩 Apply", style=discord.ButtonStyle.success, custom_id="recruit_apply_button")
    async def apply(self, interaction: discord.Interaction, button: discord.ui.Button):
        message = interaction.message
        embed = message.embeds[0] if message and message.embeds else None
        if embed is None:
            await interaction.response.send_message(
                "Data lowongan tidak ditemukan. Coba minta posting ulang lowongannya.",
                ephemeral=True,
            )
            return

        title = str(embed.title or "")
        prefix = "🏁 "
        marker = " lagi buka lowongan: "
        if not title.startswith(prefix) or marker not in title:
            await interaction.response.send_message(
                "Format lowongan tidak dikenali. Coba minta posting ulang lowongannya.",
                ephemeral=True,
            )
            return
        raw = title[len(prefix):]
        team, role = raw.split(marker, 1)
        team = team.strip()
        role = role.strip()

        contact = None
        footer = str(embed.footer.text or "")
        id_marker = "ID:"
        if id_marker in footer:
            try:
                contact_id = int(footer.rsplit(id_marker, 1)[1].strip())
                contact = interaction.guild.get_member(contact_id) if interaction.guild else None
                if contact is None and interaction.client:
                    contact = interaction.client.get_user(contact_id)
            except (TypeError, ValueError):
                contact = None

        if contact is None and interaction.guild:
            name_marker = "Kontak:"
            if name_marker in footer:
                display = footer.split(name_marker, 1)[1].split(" • ", 1)[0].strip()
                matches = [member for member in interaction.guild.members if member.display_name == display]
                if len(matches) == 1:
                    contact = matches[0]

        if contact is None:
            await interaction.response.send_message(
                "Kontak lowongan tidak bisa ditemukan. Coba minta posting ulang lowongannya.",
                ephemeral=True,
            )
            return

        await interaction.response.send_modal(ApplyModal(team, role, contact))


class ContactSeekingModal(discord.ui.Modal, title="Tawarkan Slot Tim"):
    def __init__(self, seeker: discord.Member):
        super().__init__()
        self.seeker = seeker

    team = discord.ui.TextInput(label="Nama tim kamu", max_length=100)
    offer = discord.ui.TextInput(
        label="Tawaran / role yang tersedia", style=discord.TextStyle.paragraph, max_length=500
    )

    async def on_submit(self, interaction: discord.Interaction):
        embed = discord.Embed(
            title=f"📬 Ada tim yang tertarik sama kamu!",
            description=f"Tim: **{self.team}**",
            color=discord.Color.green(),
        )
        embed.add_field(name="Tawaran", value=str(self.offer), inline=False)
        embed.set_footer(text=f"Dari: {interaction.user} ({interaction.user.id})")

        try:
            await self.seeker.send(embed=embed)
            await interaction.response.send_message(
                f"Tawaran kamu buat **{self.team}** udah dikirim ke {self.seeker.mention} ✅", ephemeral=True
            )
        except discord.Forbidden:
            await interaction.response.send_message(
                "Gagal kirim (DM orangnya ketutup). Coba hubungi langsung ya.", ephemeral=True
            )


class SeekingView(discord.ui.View):
    """Persistent offer button; seeker is resolved from the post metadata."""
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="📬 Tawarkan Slot Tim", style=discord.ButtonStyle.success, custom_id="recruit_offer_button")
    async def offer_slot(self, interaction: discord.Interaction, button: discord.ui.Button):
        message = interaction.message
        embed = message.embeds[0] if message and message.embeds else None
        if embed is None:
            await interaction.response.send_message(
                "Data pencari tim tidak ditemukan. Coba minta posting ulang.",
                ephemeral=True,
            )
            return

        seeker = None
        footer = str(embed.footer.text or "")
        id_marker = "ID:"
        if id_marker in footer:
            try:
                seeker_id = int(footer.rsplit(id_marker, 1)[1].strip())
                seeker = interaction.guild.get_member(seeker_id) if interaction.guild else None
                if seeker is None and interaction.client:
                    seeker = interaction.client.get_user(seeker_id)
            except (TypeError, ValueError):
                seeker = None

        if seeker is None and interaction.guild:
            title = str(embed.title or "")
            marker = " lagi nyari tim"
            if marker in title:
                display = title.split(marker, 1)[0].removeprefix("🙋").strip()
                matches = [member for member in interaction.guild.members if member.display_name == display]
                if len(matches) == 1:
                    seeker = matches[0]

        if seeker is None:
            await interaction.response.send_message(
                "Pencari tim tidak bisa ditemukan. Coba minta posting ulang.",
                ephemeral=True,
            )
            return
        if interaction.user.id == seeker.id:
            await interaction.response.send_message("Gak bisa nawarin slot ke diri sendiri.", ephemeral=True)
            return
        await interaction.response.send_modal(ContactSeekingModal(seeker))


class Recruit(commands.GroupCog, name="recruit"):
    """Post lowongan/cari tim, lewat /recruit post atau /recruit seeking"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        super().__init__()

    async def cog_load(self):
        # Recruit buttons must continue working after bot restarts.
        self.bot.add_view(RecruitView())
        self.bot.add_view(SeekingView())

    @app_commands.command(name="post", description="Post lowongan buat tim, ada tombol Apply")
    @app_commands.describe(
        team="Nama tim",
        role="Role/posisi yang dicari (misal: Driver, Reserve Driver, Engineer)",
        description="Deskripsi lowongan (syarat, benefit, dll)",
        contact="Member yang bakal nerima lamaran (biasanya team principal/manager)",
        logo="(Opsional) Logo tim, ditampilin di pojok embed",
        color="(Opsional) Warna embed, format hex misal FF5733 atau #FF5733. Default oranye.",
    )
    async def post(
        self,
        interaction: discord.Interaction,
        team: str,
        role: str,
        description: str,
        contact: discord.Member,
        logo: discord.Attachment = None,
        color: str = None,
    ):
        embed_color = discord.Color.orange()
        if color:
            hex_str = color.strip().lstrip("#")
            try:
                embed_color = discord.Color(int(hex_str, 16))
            except ValueError:
                await interaction.response.send_message(
                    f"Warna `{color}` gak valid, harus format hex (misal `FF5733`). "
                    "Lowongan tetap diposting pakai warna default.",
                    ephemeral=True,
                )

        embed = discord.Embed(
            title=f"🏁 {team} lagi buka lowongan: {role}",
            description=description,
            color=embed_color,
        )
        embed.set_footer(text=f"Kontak: {contact.display_name} • ID: {contact.id} • Diposting oleh {interaction.user.display_name}")
        if logo is not None:
            embed.set_thumbnail(url=logo.url)

        # Catatan: tombol ini butuh instance View baru tiap bot restart supaya
        # tetap kepencet dengan benar (custom_id sama tapi data team/role/contact
        # disimpan di memori bot, bukan persistent). Kalau bot restart pas ada
        # lowongan lama masih kebuka, tombolnya bisa gak jalan sampai di-post ulang.
        view = RecruitView()

        if interaction.response.is_done():
            # udah kepake buat kirim pesan warning warna invalid -> pakai followup
            await interaction.followup.send(embed=embed, view=view)
        else:
            await interaction.response.send_message(embed=embed, view=view)

    @app_commands.command(name="seeking", description="Kebalikan dari /recruit post: kamu yang lagi nyari tim, bukan tim yang nyari kamu")
    @app_commands.describe(
        role="Role yang kamu cari (misal: Driver, Reserve Driver)",
        experience="Ceritain pengalaman/latar belakang kamu",
        availability="(Opsional) Ketersediaan waktu (misal: weekend aja, fleksibel, dll)",
        color="(Opsional) Warna embed, format hex misal 00B2FF. Default biru.",
    )
    async def seeking(
        self,
        interaction: discord.Interaction,
        role: str,
        experience: str,
        availability: str = None,
        color: str = None,
    ):
        embed_color = discord.Color.blue()
        if color:
            hex_str = color.strip().lstrip("#")
            try:
                embed_color = discord.Color(int(hex_str, 16))
            except ValueError:
                await interaction.response.send_message(
                    f"Warna `{color}` gak valid, harus format hex (misal `00B2FF`). "
                    "Tetap diposting pakai warna default.",
                    ephemeral=True,
                )

        embed = discord.Embed(
            title=f"🙋 {interaction.user.display_name} lagi nyari tim",
            description=f"Nyari role: **{role}**",
            color=embed_color,
        )
        embed.add_field(name="Pengalaman", value=experience, inline=False)
        if availability:
            embed.add_field(name="Ketersediaan", value=availability, inline=False)
        embed.set_thumbnail(url=interaction.user.display_avatar.url)
        embed.set_footer(text="Tim yang minat bisa klik tombol di bawah buat nawarin slot")

        # Catatan sama kayak /recruit post: tombolnya butuh bot tetap nyala
        # (data seeker disimpen di memori, bukan persistent).
        embed.set_footer(text=f"Pencari: {interaction.user.display_name} • ID: {interaction.user.id}")
        view = SeekingView()

        if interaction.response.is_done():
            await interaction.followup.send(embed=embed, view=view)
        else:
            await interaction.response.send_message(embed=embed, view=view)


async def setup(bot: commands.Bot):
    await bot.add_cog(Recruit(bot))
