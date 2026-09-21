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
    def __init__(self, team: str, role: str, contact: discord.Member):
        super().__init__(timeout=None)
        self.team = team
        self.role = role
        self.contact = contact

    @discord.ui.button(label="📩 Apply", style=discord.ButtonStyle.success, custom_id="recruit_apply_button")
    async def apply(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(ApplyModal(self.team, self.role, self.contact))


class Recruit(commands.GroupCog, name="recruit"):
    """Post lowongan tim, lewat /recruit post"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        super().__init__()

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
        embed.set_footer(text=f"Kontak: {contact.display_name} • Diposting oleh {interaction.user.display_name}")
        if logo is not None:
            embed.set_thumbnail(url=logo.url)

        # Catatan: tombol ini butuh instance View baru tiap bot restart supaya
        # tetap kepencet dengan benar (custom_id sama tapi data team/role/contact
        # disimpan di memori bot, bukan persistent). Kalau bot restart pas ada
        # lowongan lama masih kebuka, tombolnya bisa gak jalan sampai di-post ulang.
        view = RecruitView(team, role, contact)

        if interaction.response.is_done():
            # udah kepake buat kirim pesan warning warna invalid -> pakai followup
            await interaction.followup.send(embed=embed, view=view)
        else:
            await interaction.response.send_message(embed=embed, view=view)


async def setup(bot: commands.Bot):
    await bot.add_cog(Recruit(bot))
