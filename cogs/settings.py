from __future__ import annotations
import asyncio, io
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import discord
from discord import app_commands
from discord.ext import commands
from openpyxl import Workbook
from admin_checks import require_admin
import attendance_store as store
from cogs.absen import AbsenView, payload

WIB = ZoneInfo("Asia/Jakarta")

def parse_date(value):
    try: return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError as exc: raise ValueError("Format tanggal wajib YYYY-MM-DD.") from exc

def current_members(guild, role_ids):
    roles = [guild.get_role(int(x)) for x in role_ids]
    found = {}
    for role in filter(None, roles):
        for member in role.members:
            if not member.bot: found[str(member.id)] = payload(member, role_ids)
    return found

def bundles(events):
    return [b for e in events if (b := store.bundle(e["id"]))]

def workbook(data):
    wb = Workbook()
    summary = wb.active; summary.title = "Summary"
    summary.append(["Event", "Dibuat", "Ditutup", "Target", "Hadir", "Tidak Hadir", "Persentase"])
    yes = wb.create_sheet("Hadir"); yes.append(["Event", "Discord ID", "Nickname", "Username", "Waktu", "Role"])
    no = wb.create_sheet("Tidak Hadir"); no.append(["Event", "Discord ID", "Nickname", "Username", "Role"])
    raw = wb.create_sheet("Raw Data"); raw.append(["Event ID", "Season ID", "Guild ID", "Discord ID", "Nickname", "Username", "Tanggal", "Waktu", "Role"])
    for b in data:
        e, members, checkins = b["event"], b["members"], b["absences"]
        checked = {str(x["discord_user_id"]): x for x in checkins}
        title = e.get("message") or e["id"]
        total, count = len(members), len(checked)
        summary.append([title, e.get("created_at"), e.get("closes_at"), total, count, total-count, round(count/total*100, 2) if total else 0])
        for m in members:
            uid = str(m["discord_user_id"]); hit = checked.get(uid)
            role = ", ".join(m.get("role_names") or [])
            if hit:
                yes.append([title, uid, m.get("nickname"), m.get("username"), hit.get("attendance_time"), hit.get("role_name")])
                raw.append([e["id"], e["season_id"], e["guild_id"], uid, m.get("nickname"), m.get("username"), hit.get("attendance_date"), hit.get("attendance_time"), hit.get("role_name")])
            else: no.append([title, uid, m.get("nickname"), m.get("username"), role])
    for sheet in wb.worksheets:
        sheet.freeze_panes = "A2"; sheet.auto_filter.ref = sheet.dimensions
        for col in sheet.columns:
            sheet.column_dimensions[col[0].column_letter].width = min(max(max(len(str(c.value or "")) for c in col)+2, 12), 42)
    out = io.BytesIO(); wb.save(out); out.seek(0); return out

class ResetView(discord.ui.View):
    def __init__(self, guild_id): super().__init__(timeout=60); self.guild_id = guild_id
    @discord.ui.button(label="Hapus permanen", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction, button):
        await interaction.response.defer(ephemeral=True)
        for item in self.children: item.disabled = True
        try:
            await interaction.message.edit(view=self)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            pass
        try:
            result = await asyncio.to_thread(store.reset_season, self.guild_id)
            await interaction.followup.send("Season " + result["season"]["name"] + " dihapus permanen. " +
                str(result["events"]) + " event dan " + str(result["absences"]) +
                " record kehadiran dihapus. Season baru dibuat saat event berikutnya diposting.", ephemeral=True)
        except Exception as exc: await interaction.followup.send("Reset gagal: " + str(exc)[:300], ephemeral=True)
        self.stop()
    @discord.ui.button(label="Batal", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction, button):
        await interaction.response.edit_message(content="Reset dibatalkan.", view=None); self.stop()

class Settings(commands.GroupCog, name="absen"):
    data = app_commands.Group(name="data", description="Pengelolaan data absensi")
    role = app_commands.Group(name="role", description="Pengaturan role target")
    def __init__(self, bot): self.bot = bot; super().__init__()

    @app_commands.command(name="post", description="Posting absensi event secara manual")
    @require_admin(administrator=True)
    async def post(self, interaction, channel: discord.TextChannel,
                   jam_tutup: app_commands.Range[int,0,23], menit_tutup: app_commands.Range[int,0,59]=0,
                   pesan: str | None=None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = interaction.guild
        ids = await asyncio.to_thread(store.roles, str(guild.id))
        roles = [guild.get_role(int(x)) for x in ids]
        roles = [r for r in roles if r]
        if not roles: await interaction.followup.send("Atur role dulu dengan /absen role add.", ephemeral=True); return
        members = current_members(guild, ids)
        if not members: await interaction.followup.send("Role target tidak memiliki member non-bot.", ephemeral=True); return
        now = datetime.now(WIB); closes = now.replace(hour=jam_tutup, minute=menit_tutup, second=0, microsecond=0)
        if closes <= now: closes += timedelta(days=1)
        cfg = await asyncio.to_thread(store.config, str(guild.id))
        message = (pesan or cfg.get("absen_message") or "Silakan check-in sebelum waktu penutupan.").strip()
        event = None
        posted = None
        try:
            event = await asyncio.to_thread(store.create_event, str(guild.id), guild.name, str(channel.id),
                message, ids, list(members.values()), closes, str(interaction.user.id))
            embed = discord.Embed(title="ABSENSI EVENT", description=message, color=discord.Color.green())
            embed.add_field(name="Ditutup", value=closes.strftime("%d-%m-%Y %H:%M WIB"))
            embed.add_field(name="Target", value=str(len(members)) + " member")
            view = AbsenView(event["id"])
            posted = await channel.send(content=" ".join(r.mention for r in roles), embed=embed, view=view,
                allowed_mentions=discord.AllowedMentions(roles=roles, users=False, everyone=False))
            await asyncio.to_thread(store.set_message_id, event["id"], str(posted.id)); self.bot.add_view(view)
        except Exception as exc:
            if posted:
                try: await posted.delete()
                except discord.HTTPException: pass
            if event:
                try: await asyncio.to_thread(store.delete_event, event["id"])
                except Exception: pass
            await interaction.followup.send("Gagal membuat absensi: " + str(exc)[:300], ephemeral=True); return
        await interaction.followup.send("Absensi diposting di " + channel.mention + ". Ditutup " +
            closes.strftime("%d-%m-%Y %H:%M WIB") + ". Target " + str(len(members)) + " member.", ephemeral=True)

    @role.command(name="add", description="Tambahkan role target absensi")
    @require_admin(administrator=True)
    async def role_add(self, interaction, role: discord.Role):
        await interaction.response.defer(ephemeral=True)
        ids = await asyncio.to_thread(store.roles, str(interaction.guild_id))
        if str(role.id) not in ids: ids.append(str(role.id))
        await asyncio.to_thread(store.save_config, str(interaction.guild_id), target_role_ids=ids)
        await interaction.followup.send("Role " + role.mention + " ditambahkan.", ephemeral=True)

    @role.command(name="remove", description="Hapus role target absensi")
    @require_admin(administrator=True)
    async def role_remove(self, interaction, role: discord.Role):
        await interaction.response.defer(ephemeral=True)
        ids = [x for x in await asyncio.to_thread(store.roles, str(interaction.guild_id)) if x != str(role.id)]
        await asyncio.to_thread(store.save_config, str(interaction.guild_id), target_role_ids=ids)
        await interaction.followup.send("Role " + role.mention + " dihapus.", ephemeral=True)

    @app_commands.command(name="message", description="Atur pesan default absensi")
    @require_admin(administrator=True)
    async def message(self, interaction, pesan: str):
        await interaction.response.defer(ephemeral=True)
        await asyncio.to_thread(store.save_config, str(interaction.guild_id), absen_message=pesan)
        await interaction.followup.send("Pesan default diperbarui.", ephemeral=True)

    @app_commands.command(name="reminder", description="Atur waktu reminder event")
    @require_admin(administrator=True)
    async def reminder(self, interaction, jam: app_commands.Range[int,0,23], menit: app_commands.Range[int,0,59]=0,
                       gambar: discord.Attachment | None=None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            updates = {"reminder_hour": jam, "reminder_minute": menit, "reminder_enabled": True}
            if gambar is not None:
                content_type = (gambar.content_type or "").split(";")[0].lower()
                if content_type not in ("image/png", "image/jpeg", "image/webp", "image/gif"):
                    await interaction.followup.send("File harus berupa gambar PNG, JPG, WEBP, atau GIF.", ephemeral=True)
                    return
                if gambar.size > 8 * 1024 * 1024:
                    await interaction.followup.send("Ukuran gambar maksimal 8 MB.", ephemeral=True)
                    return
                image_bytes = await gambar.read()
                image_url = await asyncio.to_thread(store.upload_reminder_image, str(interaction.guild_id), image_bytes, content_type)
                updates["reminder_image_url"] = image_url
            await asyncio.to_thread(store.save_config, str(interaction.guild_id), **updates)
            cfg = await asyncio.to_thread(store.config, str(interaction.guild_id))
            has_image = bool(cfg.get("reminder_image_url"))
            suffix = " Banner tersimpan." if gambar is not None else (" Banner sebelumnya tetap digunakan." if has_image else " Belum ada banner; unggah gambar lewat parameter gambar.")
            await interaction.followup.send("Reminder aktif pukul %02d:%02d WIB.%s" % (jam, menit, suffix), ephemeral=True)
        except Exception as exc:
            await interaction.followup.send("Gagal mengatur reminder: " + str(exc)[:300], ephemeral=True)

    @app_commands.command(name="reminder-off", description="Matikan reminder absensi")
    @require_admin(administrator=True)
    async def reminder_off(self, interaction):
        await interaction.response.defer(ephemeral=True)
        await asyncio.to_thread(store.save_config, str(interaction.guild_id), reminder_enabled=False)
        await interaction.followup.send("Reminder absensi dimatikan.", ephemeral=True)

    @app_commands.command(name="status", description="Lihat status absensi")
    async def status(self, interaction):
        await interaction.response.defer(ephemeral=True)
        events = await asyncio.to_thread(store.open_events, str(interaction.guild_id))
        ids = await asyncio.to_thread(store.roles, str(interaction.guild_id))
        cfg = await asyncio.to_thread(store.config, str(interaction.guild_id))
        lines = ["Event aktif: " + (str(len(events)))]
        for e in events:
            closes = datetime.fromisoformat(e["closes_at"].replace("Z","+00:00"))
            lines.append("• " + (e.get("message") or e["id"][:8]) + " — tutup <t:" + str(int(closes.timestamp())) + ":R>")
        lines += ["Role: " + (", ".join("<@&"+x+">" for x in ids) or "belum diatur"),
                  "Reminder: " + (("%02d:%02d WIB" % (cfg.get("reminder_hour") or 0, cfg.get("reminder_minute") or 0)) if cfg.get("reminder_enabled") else "nonaktif")]
        await interaction.followup.send("\n".join(lines), ephemeral=True)

    @app_commands.command(name="recap", description="Rekap beberapa hari berdasarkan rentang tanggal")
    @require_admin(administrator=True)
    async def recap(self, interaction, mulai: str, sampai: str):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            start, end = parse_date(mulai), parse_date(sampai)
            if end < start: raise ValueError("Tanggal akhir sebelum tanggal awal.")
            events = await asyncio.to_thread(store.list_events, str(interaction.guild_id), start.isoformat(), end.isoformat())
            data = await asyncio.to_thread(bundles, events)
        except Exception as exc: await interaction.followup.send("Rekap gagal: " + str(exc)[:300], ephemeral=True); return
        if not data: await interaction.followup.send("Tidak ada event pada rentang tanggal tersebut.", ephemeral=True); return
        slots = attended = 0
        unique_members = set()
        lines = ["REKAP ABSENSI " + mulai + " s.d. " + sampai]
        for b in data:
            e, ms, hits = b["event"], b["members"], b["absences"]
            present = {str(x["discord_user_id"]) for x in hits}; slots += len(ms); attended += len(present)
            unique_members.update(str(m["discord_user_id"]) for m in ms)
            pct = round(len(present) / len(ms) * 100) if ms else 0
            lines.append("\n" + (e.get("message") or e["id"][:8]) + ": " + str(len(present)) + "/" + str(len(ms)) + " hadir (" + str(pct) + "%)")
            lines.append("Hadir: " + (", ".join(m["nickname"] for m in ms if str(m["discord_user_id"]) in present) or "-"))
            lines.append("Belum: " + (", ".join(m["nickname"] for m in ms if str(m["discord_user_id"]) not in present) or "-"))
        lines.insert(1, "Member unik: " + str(len(unique_members)) + " | Total slot hadir: " + str(attended) + "/" + str(slots))
        output = "\n".join(lines)
        for i in range(0, len(output), 1850): await interaction.followup.send(output[i:i+1850], ephemeral=True)

    @app_commands.command(name="streak", description="Total hadir dan streak seluruh member role target")
    @require_admin(administrator=True)
    async def streak(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        ids = await asyncio.to_thread(store.roles, str(interaction.guild_id))
        current = current_members(interaction.guild, ids)
        events = await asyncio.to_thread(store.list_events, str(interaction.guild_id))
        data = await asyncio.to_thread(bundles, events)
        stats = {uid: [0,0] for uid in current}
        for b in data:
            if b["event"]["status"] != "CLOSED": continue
            eligible = {str(m["discord_user_id"]) for m in b["members"]}
            present = {str(m["discord_user_id"]) for m in b["absences"]}
            for uid in stats:
                if uid in eligible:
                    if uid in present: stats[uid][0] += 1; stats[uid][1] += 1
                    else: stats[uid][1] = 0
        ordered = sorted(stats.items(), key=lambda x: (x[1][0],x[1][1]), reverse=True)
        lines = ["MEMBER | TOTAL HADIR | STREAK"]
        lines += [current[uid]["nickname"] + " | " + str(v[0]) + " | " + str(v[1]) for uid,v in ordered]
        text = "\n".join(lines) or "Tidak ada member role target."
        for i in range(0, len(text), 1850): await interaction.followup.send(text[i:i+1850], ephemeral=True)

    @app_commands.command(name="export", description="Ekspor data absensi ke Excel")
    @require_admin(administrator=True)
    async def export(self, interaction, mulai: str, sampai: str):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            start, end = parse_date(mulai), parse_date(sampai)
            if end < start: raise ValueError("Tanggal akhir sebelum tanggal awal.")
            events = await asyncio.to_thread(store.list_events, str(interaction.guild_id), start.isoformat(), end.isoformat())
            data = await asyncio.to_thread(bundles, events)
            if not data: await interaction.followup.send("Tidak ada data pada rentang tanggal tersebut.", ephemeral=True); return
            output = await asyncio.to_thread(workbook, data)
            await interaction.followup.send(file=discord.File(output, filename="absen-" + mulai + "-" + sampai + ".xlsx"), ephemeral=True)
        except Exception as exc: await interaction.followup.send("Export gagal: " + str(exc)[:300], ephemeral=True)

    @data.command(name="reset", description="Hapus permanen data season absensi aktif")
    @require_admin(administrator=True)
    async def data_reset(self, interaction):
        await interaction.response.defer(ephemeral=True)
        season = await asyncio.to_thread(store.active_season, str(interaction.guild_id))
        events = await asyncio.to_thread(store.list_events, str(interaction.guild_id), season_id=season["id"])
        data = await asyncio.to_thread(bundles, events)
        count = sum(len(x["absences"]) for x in data)
        await interaction.followup.send(
            "RESET PERMANEN\nSeason: " + season["name"] + "\nEvent: " + str(len(events)) +
            "\nRecord hadir: " + str(count) + "\nSemua data event, snapshot, dan check-in season ini akan dihapus. Lanjutkan?",
            view=ResetView(str(interaction.guild_id)), ephemeral=True)

async def setup(bot): await bot.add_cog(Settings(bot))
