from __future__ import annotations
import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo
import discord
from discord.ext import commands, tasks
import attendance_store as store

WIB = ZoneInfo("Asia/Jakarta")

def payload(member, role_ids):
    matching = [r for r in member.roles if str(r.id) in role_ids]
    return {"discord_user_id": str(member.id), "nickname": member.display_name,
            "username": member.name if member.discriminator == "0" else member.name + "#" + member.discriminator,
            "role_name": ", ".join(r.name for r in matching) or "-",
            "role_ids": [str(r.id) for r in matching], "role_names": [r.name for r in matching]}

class AbsenView(discord.ui.View):
    def __init__(self, event_id):
        super().__init__(timeout=None)
        self.event_id = event_id
        self.checkin.custom_id = "attendance_checkin:" + event_id

    @discord.ui.button(label="Absen Klik Disini ye", style=discord.ButtonStyle.success)
    async def checkin(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=False)
        if not isinstance(interaction.user, discord.Member):
            await interaction.followup.send("Absensi hanya tersedia di server.", ephemeral=True)
            return
        try:
            result = await asyncio.to_thread(store.checkin, self.event_id, payload(interaction.user, []))
        except Exception as exc:
            await interaction.followup.send("Gagal menyimpan absensi: " + str(exc)[:300], ephemeral=True)
            return
        text = {"success": "Absen Berhasil Cuyyy.", "duplicate": "Lu udah absen bjir, ngapain absen lagi.",
                "closed": "Lu telat Ngen....", "not_eligible": "Mau ngapain ikut absen juga? Lu tuh ga diajak akwksowkoakeok."}
        if result == "closed":
            for item in self.children:
                item.disabled = True
            try:
                await interaction.message.edit(view=self)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                pass
        await interaction.followup.send(text.get(result, "Absen gagal njir, coba ulangi klik absen 1 menit lagi."), ephemeral=True)

class Absen(commands.Cog):
    def __init__(self, bot): self.bot = bot

    async def cog_load(self):
        try:
            for event in await asyncio.to_thread(store.open_events):
                self.bot.add_view(AbsenView(event["id"]))
        except Exception as exc: print("ABSEN VIEW RESTORE FAILED:", exc)
        self.close_expired.start()

    def cog_unload(self): self.close_expired.cancel()

    @tasks.loop(seconds=30)
    async def close_expired(self):
        try:
            closed = await asyncio.to_thread(store.close_expired)
            for event in closed:
                guild = self.bot.get_guild(int(event["guild_id"]))
                channel = guild.get_channel(int(event["channel_id"])) if guild else None
                if channel and event.get("message_id"):
                    try:
                        message = await channel.fetch_message(int(event["message_id"]))
                        await message.edit(view=None)
                    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                        pass
        except Exception as exc: print("ABSEN AUTO-CLOSE FAILED:", exc)

    @close_expired.before_loop
    async def before_close_expired(self): await self.bot.wait_until_ready()

async def setup(bot): await bot.add_cog(Absen(bot))
