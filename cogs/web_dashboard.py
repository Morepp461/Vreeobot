from __future__ import annotations
import asyncio
import hashlib
import html
import os
import secrets
from urllib.parse import quote
import aiohttp
from aiohttp import web
import discord
from discord import app_commands
from discord.ext import commands
import sheets

def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()

def _safe_color(value: str) -> str:
    value = value.strip()
    if len(value) == 7 and value.startswith("#"):
        try:
            int(value[1:], 16)
            return value
        except ValueError:
            pass
    return "#5865F2"

class DashboardGroup(commands.GroupCog, name="webdashboard"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.host = os.getenv("DASHBOARD_HOST", "0.0.0.0")
        try:
            self.port = int(os.getenv("PORT", os.getenv("DASHBOARD_PORT", "8080")))
        except ValueError:
            self.port = 8080
        self.runner = None
        self.site = None
        super().__init__()

    async def cog_load(self):
        self.app = web.Application()
        self.app.router.add_get("/dashboard/{guild_id}", self.web_dashboard)
        self.app.router.add_get("/health", self.health)
        self.runner = web.AppRunner(self.app, access_log=None)
        await self.runner.setup()
        self.site = web.TCPSite(self.runner, self.host, self.port)
        try:
            await self.site.start()
            print(f"Web dashboard listening on {self.host}:{self.port}")
        except (OSError, ValueError) as exc:
            print(f"Web dashboard disabled: {exc}")
            await self.runner.cleanup()
            self.runner = None
            self.site = None

    def cog_unload(self):
        if self.runner:
            asyncio.create_task(self.runner.cleanup())

    async def health(self, request):
        return web.json_response({"ok": True, "service": "vreeobot"})

    async def web_dashboard(self, request):
        guild_id = request.match_info["guild_id"]
        token = request.query.get("token", "")
        if not token:
            return web.Response(status=401, text="Missing dashboard token.")
        rows = await asyncio.to_thread(
            sheets.supabase_select, "dashboard_configs",
            f"?guild_id=eq.{quote(guild_id, safe='')}&enabled=eq.true&limit=1"
        )
        if not isinstance(rows, list) or not rows:
            return web.Response(status=404, text="Dashboard not configured.")
        cfg = rows[0]
        if not secrets.compare_digest(_hash(token), str(cfg.get("access_token_hash") or "")):
            return web.Response(status=403, text="Invalid dashboard token.")
        widgets = cfg.get("widgets") or ["wiki", "activity", "commands"]
        widgets = [str(x).casefold() for x in widgets] if isinstance(widgets, list) else ["wiki", "activity", "commands"]
        wiki = []
        activity_rows = []
        if "wiki" in widgets:
            wiki = await asyncio.to_thread(
                sheets.supabase_select, "community_wiki",
                f"?guild_id=eq.{quote(guild_id, safe='')}&order=updated_at.desc&limit=8"
            )
            wiki = wiki if isinstance(wiki, list) else []
        if "activity" in widgets:
            from datetime import datetime, timedelta
            from zoneinfo import ZoneInfo
            today = datetime.now(ZoneInfo("Asia/Jakarta")).date()
            start = today - timedelta(days=6)
            activity_rows = await asyncio.to_thread(
                sheets.supabase_select, "community_activity_daily",
                f"?guild_id=eq.{quote(guild_id, safe='')}&day=gte.{start.isoformat()}&day=lte.{today.isoformat()}&order=day.asc",
            )
            activity_rows = activity_rows if isinstance(activity_rows, list) else []
        commands_text = "/dashboard • /wiki view • /wiki search • /activity show • /race-analytics-dashboard"
        wiki_html = "".join(
            f"<p><b>{html.escape(str(x.get('title') or ''))}</b><br>{html.escape(str(x.get('content') or '')[:500])}</p>"
            for x in wiki
        ) or "<p>Belum ada wiki.</p>"
        activity_total = sum(int(x.get("message_count") or 0) for x in activity_rows)
        activity_html = f"<p><b>{activity_total:,}</b> messages dalam 7 hari terakhir.</p>"
        title = html.escape(str(cfg.get("title") or "Vreeobot Dashboard"))
        description = html.escape(str(cfg.get("description") or ""))
        accent = _safe_color(str(cfg.get("accent") or ""))
        widget_html = ""
        if "wiki" in widgets:
            widget_html += f'<div class="card"><h2>Server Knowledge</h2>{wiki_html}</div>'
        if "activity" in widgets:
            widget_html += f'<div class="card"><h2>Activity</h2>{activity_html}</div>'
        if "commands" in widgets:
            widget_html += f'<div class="card"><h2>Commands</h2><p>{html.escape(commands_text)}</p></div>'

        body = f"""<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title>
<style>
body{{font-family:system-ui;background:#111827;color:#f9fafb;margin:0}}
main{{max-width:1000px;margin:auto;padding:32px}}
.card{{background:#1f2937;border-radius:16px;padding:20px;margin:16px 0}}
.accent{{border-left:5px solid {accent}}}
</style></head><body><main>
<div class="card accent"><h1>{title}</h1><p>{description}</p></div>
{widget_html}
</main></body></html>"""
        return web.Response(text=body, content_type="text/html")

    @app_commands.command(name="web-setup", description="Buat/config Web Dashboard")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def web_setup(self, interaction: discord.Interaction, title: str = "Vreeobot Dashboard", description: str = "", accent: str = "#5865F2", widgets: str = "wiki,activity,commands"):
        token = secrets.token_urlsafe(32)
        selected_widgets = [x.strip().casefold() for x in widgets.split(",") if x.strip()]
        allowed_widgets = {"wiki", "activity", "commands"}
        if not selected_widgets or any(x not in allowed_widgets for x in selected_widgets):
            await interaction.response.send_message("Widgets hanya: wiki,activity,commands.", ephemeral=True)
            return
        row = {
            "guild_id": str(interaction.guild_id),
            "title": title[:120], "description": description[:500],
            "accent": _safe_color(accent), "widgets": list(dict.fromkeys(selected_widgets)),
            "access_token_hash": _hash(token), "enabled": True,
            "updated_by": str(interaction.user.id),
        }
        ok = await asyncio.to_thread(sheets.supabase_upsert, "dashboard_configs", [row], "guild_id")
        if not ok:
            await interaction.response.send_message("Gagal menyimpan dashboard.", ephemeral=True)
            return
        await interaction.response.send_message(
            ("Dashboard aktif. URL: https://" + os.getenv("RAILWAY_PUBLIC_DOMAIN", "worker-production-d487.up.railway.app") + "/dashboard/"
            f"{interaction.guild_id}?token={token}. Simpan token ini; setup ulang akan menggantinya."),
            ephemeral=True,
        )

async def setup(bot: commands.Bot):
    await bot.add_cog(DashboardGroup(bot))
