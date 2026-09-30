from __future__ import annotations
import asyncio
import regex as re
import time
from urllib.parse import quote
from collections import defaultdict
from datetime import timedelta

import discord
from discord import app_commands
from discord.ext import commands
import sheets

TRIGGERS = {"keyword", "regex", "invite", "mention_spam"}
ACTIONS = {"delete", "warn", "timeout", "kick", "ban"}
TTL = 30.0

def gid(i: discord.Interaction) -> str:
    return str(i.guild_id)

def q(value: str) -> str:
    return quote(str(value), safe="")

class AutoModGroup(commands.GroupCog, name="automod"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.cache: dict[str, tuple[float, list[dict]]] = {}
        self.lock = asyncio.Lock()
        self.mentions: dict[tuple[int, int], list[float]] = defaultdict(list)
        super().__init__()

    def invalidate(self, guild_id: str):
        self.cache.pop(guild_id, None)

    async def rules(self, guild_id: str) -> list[dict]:
        now = time.monotonic()
        cached = self.cache.get(guild_id)
        if cached and now - cached[0] < TTL:
            return cached[1]
        async with self.lock:
            cached = self.cache.get(guild_id)
            if cached and time.monotonic() - cached[0] < TTL:
                return cached[1]
            rows = await asyncio.to_thread(
                sheets.supabase_select,
                "automod_rules",
                f"?guild_id=eq.{q(guild_id)}&enabled=eq.true&order=name.asc",
            )
            rows = rows if isinstance(rows, list) else []
            self.cache[guild_id] = (time.monotonic(), rows)
            return rows

    @staticmethod
    def excluded(message: discord.Message, rule: dict) -> bool:
        if message.author.guild_permissions.administrator or message.author.guild_permissions.manage_guild:
            return True
        scoped = {str(x) for x in rule.get("channel_ids", [])}
        if scoped and str(message.channel.id) not in scoped:
            return True
        if str(message.channel.id) in {str(x) for x in rule.get("channel_exemptions", [])}:
            return True
        role_ids = {str(r.id) for r in message.author.roles}
        return bool(role_ids.intersection(str(x) for x in rule.get("role_exemptions", [])))

    def matched(self, message: discord.Message, rule: dict) -> bool:
        trigger = rule.get("trigger_type")
        content = message.content or ""
        pattern = str(rule.get("pattern") or "")
        if trigger == "keyword":
            return any(x.strip().casefold() in content.casefold() for x in pattern.split(",") if x.strip())
        if trigger == "regex":
            try:
                return bool(re.search(pattern, content, re.I | re.M, timeout=0.02))
            except (re.error, TimeoutError):
                return False
        if trigger == "invite":
            return bool(re.search(r"(?:discord\.gg|discord\.com/invite)/[A-Za-z0-9-]+", content, re.I))
        return False

    async def mention_spam(self, message: discord.Message) -> bool:
        key = (message.guild.id, message.author.id)
        now = time.monotonic()
        history = [t for t in self.mentions[key] if now - t <= 8]
        history.append(now)
        self.mentions[key] = history[-12:]
        if len(self.mentions) > 5000:
            self.mentions = defaultdict(
                list,
                {
                    item_key: timestamps
                    for item_key, timestamps in self.mentions.items()
                    if timestamps and now - timestamps[-1] <= 8
                },
            )
        return len(message.mentions) >= 5 or len(history) >= 8

    async def act(self, message: discord.Message, rule: dict):
        action = str(rule.get("action") or "delete")
        if action == "delete":
            try:
                await message.delete()
            except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                pass
        try:
            if action == "warn":
                await message.channel.send(
                    f"{message.author.mention}, pesan kamu terdeteksi AutoMod: {rule.get('name', '')}.",
                    delete_after=8,
                )
            elif action == "timeout" and isinstance(message.author, discord.Member):
                seconds = max(1, min(int(rule.get("duration_seconds") or 600), 2419200))
                await message.author.timeout(timedelta(seconds=seconds), reason=f"AutoMod: {rule.get('name', '')}")
            elif action == "kick" and isinstance(message.author, discord.Member):
                await message.author.kick(reason=f"AutoMod: {rule.get('name', '')}")
            elif action == "ban" and isinstance(message.author, discord.Member):
                await message.author.ban(reason=f"AutoMod: {rule.get('name', '')}", delete_message_seconds=0)
        except (discord.Forbidden, discord.HTTPException):
            pass

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if not message.guild or message.author.bot or not isinstance(message.author, discord.Member):
            return
        for rule in await self.rules(str(message.guild.id)):
            if self.excluded(message, rule):
                continue
            hit = await self.mention_spam(message) if rule.get("trigger_type") == "mention_spam" else self.matched(message, rule)
            if hit:
                await self.act(message, rule)
                break

    @app_commands.command(name="add", description="Tambah AutoMod rule tanpa batas jumlah")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def add(
        self,
        interaction: discord.Interaction,
        name: str,
        trigger: str,
        pattern: str,
        action: str = "delete",
        duration_seconds: int = 600,
        channel: discord.TextChannel | None = None,
    ):
        trigger, action, name, pattern = trigger.casefold().strip(), action.casefold().strip(), name.strip(), pattern.strip()
        if not name or len(name) > 80 or trigger not in TRIGGERS or action not in ACTIONS or len(pattern) > 500:
            await interaction.response.send_message("Input invalid. Trigger: keyword/regex/invite/mention_spam. Action: delete/warn/timeout/kick/ban.", ephemeral=True)
            return
        if trigger == "mention_spam":
            pattern = ""
        if trigger == "regex":
            try:
                re.compile(pattern)
            except re.error as exc:
                await interaction.response.send_message(f"Regex invalid: {exc}", ephemeral=True)
                return
        duration_seconds = max(1, min(duration_seconds, 2419200)) if action == "timeout" else None
        row = {
            "guild_id": gid(interaction), "name": name, "enabled": True,
            "trigger_type": trigger, "pattern": pattern, "action": action,
            "duration_seconds": duration_seconds, "channel_ids": [str(channel.id)] if channel else [],
            "role_exemptions": [], "channel_exemptions": [],
            "created_by": str(interaction.user.id), "updated_by": str(interaction.user.id),
        }
        ok = await asyncio.to_thread(sheets.supabase_upsert, "automod_rules", [row], "guild_id,name")
        self.invalidate(gid(interaction))
        await interaction.response.send_message(f"AutoMod {name} {'dibuat' if ok else 'gagal disimpan'}.", ephemeral=True)

    @app_commands.command(name="remove", description="Hapus AutoMod rule")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def remove(self, interaction: discord.Interaction, name: str):
        query = f"?guild_id=eq.{q(gid(interaction))}&name=eq.{q(name.strip())}"
        rows = await asyncio.to_thread(sheets.supabase_select, "automod_rules", query + "&limit=1")
        if not isinstance(rows, list) or not rows:
            await interaction.response.send_message("Rule gak ketemu.", ephemeral=True)
            return
        ok = await asyncio.to_thread(sheets.supabase_delete, "automod_rules", query)
        self.invalidate(gid(interaction))
        await interaction.response.send_message("Rule dihapus." if ok else "Gagal menghapus rule.", ephemeral=True)

    @app_commands.command(name="list", description="Lihat AutoMod rules aktif")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def list_rules(self, interaction: discord.Interaction):
        rows = await self.rules(gid(interaction))
        if not rows:
            await interaction.response.send_message("Belum ada AutoMod rule aktif.", ephemeral=True)
            return
        lines = [f"- {r.get('name')} — {r.get('trigger_type')} -> {r.get('action')}" for r in rows[:25]]
        if len(rows) > 25:
            lines.append(f"... {len(rows)-25} rule lainnya.")
        await interaction.response.send_message("\n".join(lines), ephemeral=True)

    @app_commands.command(name="toggle", description="Aktif/nonaktifkan AutoMod rule")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def toggle(self, interaction: discord.Interaction, name: str, enabled: bool):
        query = f"?guild_id=eq.{q(gid(interaction))}&name=eq.{q(name.strip())}"
        rows = await asyncio.to_thread(sheets.supabase_select, "automod_rules", query + "&limit=1")
        if not isinstance(rows, list) or not rows:
            await interaction.response.send_message("Rule gak ketemu.", ephemeral=True)
            return
        row = rows[0]
        row["enabled"], row["updated_by"] = enabled, str(interaction.user.id)
        ok = await asyncio.to_thread(sheets.supabase_upsert, "automod_rules", [row], "guild_id,name")
        self.invalidate(gid(interaction))
        await interaction.response.send_message(f"Rule {name} {'diaktifkan' if enabled else 'dinonaktifkan'}." if ok else "Gagal update rule.", ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(AutoModGroup(bot))
