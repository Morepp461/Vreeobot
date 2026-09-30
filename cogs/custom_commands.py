from __future__ import annotations

import asyncio
import re
import time
from collections import defaultdict
from urllib.parse import quote

import discord
from discord import app_commands
from discord.ext import commands
import sheets

TTL = 30.0
TRIGGER_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


def q(value: str) -> str:
    return quote(str(value), safe="")


def gid(interaction: discord.Interaction) -> str:
    return str(interaction.guild_id)


class CustomCommandGroup(commands.GroupCog, name="customcmd"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.cache: dict[str, tuple[float, list[dict]]] = {}
        self.lock = asyncio.Lock()
        self.cooldowns: dict[tuple[int, str, int], float] = {}
        super().__init__()

    def invalidate(self, guild_id: str):
        self.cache.pop(guild_id, None)

    async def rules(self, guild_id: str) -> list[dict]:
        cached = self.cache.get(guild_id)
        if cached and time.monotonic() - cached[0] < TTL:
            return cached[1]
        async with self.lock:
            cached = self.cache.get(guild_id)
            if cached and time.monotonic() - cached[0] < TTL:
                return cached[1]
            rows = await asyncio.to_thread(
                sheets.supabase_select,
                "custom_commands",
                f"?guild_id=eq.{q(guild_id)}&enabled=eq.true&order=trigger.asc",
            )
            rows = rows if isinstance(rows, list) else []
            self.cache[guild_id] = (time.monotonic(), rows)
            return rows

    @staticmethod
    def render(template: str, message: discord.Message) -> str:
        replacements = {
            "{user}": message.author.mention,
            "{user_name}": message.author.display_name,
            "{user_id}": str(message.author.id),
            "{server}": message.guild.name,
            "{server_id}": str(message.guild.id),
            "{channel}": message.channel.mention,
            "{channel_id}": str(message.channel.id),
        }
        for key, value in replacements.items():
            template = template.replace(key, value)
        return template[:2000]

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if not message.guild or message.author.bot:
            return
        raw = message.content.strip()
        if not raw.startswith("!"):
            return
        parts = raw[1:].split(maxsplit=1)
        if not parts:
            return
        trigger = parts[0].casefold()
        for row in await self.rules(str(message.guild.id)):
            if str(row.get("trigger", "")).casefold() != trigger:
                continue
            channels = {str(x) for x in row.get("allowed_channel_ids", [])}
            roles = {str(x) for x in row.get("allowed_role_ids", [])}
            if channels and str(message.channel.id) not in channels:
                continue
            if roles and not roles.intersection(str(r.id) for r in getattr(message.author, "roles", [])):
                continue
            cooldown = int(row.get("cooldown_seconds") or 0)
            key = (message.guild.id, trigger, message.author.id)
            now = time.monotonic()
            if cooldown and now - self.cooldowns.get(key, 0) < cooldown:
                return
            if cooldown:
                self.cooldowns[key] = now
                if len(self.cooldowns) > 5000:
                    cutoff = now - 86400
                    self.cooldowns = {
                        item_key: timestamp
                        for item_key, timestamp in self.cooldowns.items()
                        if timestamp >= cutoff
                    }
            content = self.render(str(row.get("response") or ""), message)
            try:
                await message.channel.send(
                    content,
                    allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
                )
                if row.get("delete_trigger"):
                    try:
                        await message.delete()
                    except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                        pass
            except discord.HTTPException:
                pass
            return

    @app_commands.command(name="create", description="Buat custom command !trigger")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def create(
        self,
        interaction: discord.Interaction,
        trigger: str,
        response: str,
        cooldown_seconds: int = 0,
        delete_trigger: bool = False,
    ):
        trigger = trigger.casefold().strip()
        if not TRIGGER_RE.fullmatch(trigger) or trigger in {"help", "ping"}:
            await interaction.response.send_message("Trigger harus 1-64 karakter: huruf, angka, _ atau -.", ephemeral=True)
            return
        if not response.strip() or len(response) > 2000:
            await interaction.response.send_message("Response wajib 1-2000 karakter.", ephemeral=True)
            return
        cooldown_seconds = max(0, min(cooldown_seconds, 86400))
        row = {
            "guild_id": gid(interaction), "trigger": trigger, "response": response,
            "enabled": True, "delete_trigger": delete_trigger,
            "allowed_channel_ids": [], "allowed_role_ids": [],
            "cooldown_seconds": cooldown_seconds,
            "created_by": str(interaction.user.id), "updated_by": str(interaction.user.id),
        }
        ok = await asyncio.to_thread(sheets.supabase_upsert, "custom_commands", [row], "guild_id,trigger")
        self.invalidate(gid(interaction))
        await interaction.response.send_message(
            f"Custom command !{trigger} {'dibuat' if ok else 'gagal disimpan'}. Placeholder: {{user}}, {{user_name}}, {{server}}, {{channel}}.",
            ephemeral=True,
        )

    @app_commands.command(name="remove", description="Hapus custom command")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def remove(self, interaction: discord.Interaction, trigger: str):
        query = f"?guild_id=eq.{q(gid(interaction))}&trigger=eq.{q(trigger.casefold().strip())}"
        rows = await asyncio.to_thread(sheets.supabase_select, "custom_commands", query + "&limit=1")
        if not isinstance(rows, list) or not rows:
            await interaction.response.send_message("Custom command gak ketemu.", ephemeral=True)
            return
        ok = await asyncio.to_thread(sheets.supabase_delete, "custom_commands", query)
        self.invalidate(gid(interaction))
        await interaction.response.send_message("Custom command dihapus." if ok else "Gagal menghapus.", ephemeral=True)

    @app_commands.command(name="list", description="Lihat custom commands")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def list_commands(self, interaction: discord.Interaction):
        rows = await self.rules(gid(interaction))
        if not rows:
            await interaction.response.send_message("Belum ada custom command aktif.", ephemeral=True)
            return
        lines = [f"- !{r.get('trigger')}" for r in rows[:25]]
        if len(rows) > 25:
            lines.append(f"... {len(rows)-25} command lainnya.")
        await interaction.response.send_message("\n".join(lines), ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(CustomCommandGroup(bot))
