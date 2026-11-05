from __future__ import annotations

import asyncio
import hashlib
import html
import os
import secrets
from datetime import datetime, timedelta
from urllib.parse import quote

from aiohttp import web
import discord
from discord import app_commands
from discord.ext import commands

from admin_checks import require_admin

import sheets
from vml_notifications import handle_vml_webhook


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


def _cookie_name(guild_id: str) -> str:
    return "vreeo_dash_" + hashlib.sha256(str(guild_id).encode()).hexdigest()[:20]


def _esc(value) -> str:
    return html.escape(str(value or ""))


def _dashboard_url(request: web.Request, guild_id: str, token: str | None = None) -> str:
    base = f"{request.scheme}://{request.host}/dashboard/__GUILD_ID__"
    return base + (f"?token={quote(token, safe='')}" if token else "")


def _security_headers(response: web.Response) -> web.Response:
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    return response


def _login_page(guild_id: str, error: str = "") -> str:
    message = f'<div class="error">{_esc(error)}</div>' if error else ""
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Vreeobot Dashboard — Sign in</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;min-height:100vh;display:grid;place-items:center;font-family:Inter,ui-sans-serif,system-ui,-apple-system,sans-serif;background:#080b14;color:#f8fafc}}
.shell{{width:min(460px,92vw);padding:34px;border:1px solid #20283a;border-radius:24px;background:linear-gradient(145deg,#111827,#0d1220);box-shadow:0 24px 80px #0008}}
.logo{{width:46px;height:46px;border-radius:14px;display:grid;place-items:center;background:#5865f2;font-weight:900;font-size:20px;box-shadow:0 10px 30px #5865f255}}
h1{{margin:20px 0 8px;font-size:30px}}p{{color:#94a3b8;line-height:1.6}}label{{display:block;margin:22px 0 8px;font-size:13px;color:#cbd5e1;font-weight:700}}
input{{width:100%;padding:14px 15px;border:1px solid #334155;border-radius:12px;background:#0b1020;color:#fff;outline:none}}
input:focus{{border-color:#818cf8;box-shadow:0 0 0 3px #6366f133}}button{{width:100%;margin-top:14px;padding:14px;border:0;border-radius:12px;background:#5865f2;color:#fff;font-weight:800;cursor:pointer}}
.error{{margin-top:16px;padding:12px;border-radius:10px;background:#451a1a;color:#fca5a5;border:1px solid #7f1d1d;font-size:14px}}
small{{display:block;margin-top:18px;color:#64748b;line-height:1.5}}
</style></head><body><main class="shell">
<div class="logo">V</div><h1>Vreeobot Dashboard</h1>
<p>Masukkan dashboard token yang diberikan saat <b>/webdashboard web-setup</b>.</p>
<form method="post" action="/dashboard/{_esc(guild_id)}/login">
<label for="token">Dashboard token</label><input id="token" name="token" type="password" autocomplete="off" required>
<button type="submit">Open Dashboard</button>{message}
</form>
<small>Token disimpan sebagai cookie HTTP-only setelah validasi. Token tidak ditampilkan kembali di dashboard.</small>
</main></body></html>"""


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
        self.app = web.Application(client_max_size=1024 * 1024)
        self.app.router.add_get("/dashboard/{guild_id}", self.web_dashboard)
        self.app.router.add_post("/dashboard/{guild_id}/login", self.login)
        self.app.router.add_post("/dashboard/{guild_id}/logout", self.logout)
        self.app.router.add_get("/health", self.health)
        self.app.router.add_post("/webhooks/vml", self.vml_webhook)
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
        return _security_headers(web.json_response({"ok": True, "service": "vreeobot"}))

    async def vml_webhook(self, request):
        return await handle_vml_webhook(self.bot, request)

    async def _config(self, guild_id: str):
        rows = await asyncio.to_thread(
            sheets.supabase_select,
            "dashboard_configs",
            f"?guild_id=eq.{quote(guild_id, safe='')}&enabled=eq.true&limit=1",
        )
        return rows[0] if isinstance(rows, list) and rows else None

    async def _authenticate(self, request, cfg: dict) -> bool:
        supplied = request.query.get("token", "")
        cookie = request.cookies.get(_cookie_name(request.match_info["guild_id"]), "")
        candidate = supplied or cookie
        return bool(candidate) and secrets.compare_digest(
            _hash(candidate), str(cfg.get("access_token_hash") or "")
        )

    async def login(self, request):
        guild_id = request.match_info["guild_id"]
        cfg = await self._config(guild_id)
        if not cfg:
            return _security_headers(web.Response(status=404, text="Dashboard not configured."))
        try:
            data = await request.post()
        except Exception:
            data = {}
        token = str(data.get("token") or "").strip()
        if not token or not secrets.compare_digest(_hash(token), str(cfg.get("access_token_hash") or "")):
            response = web.Response(text=_login_page(guild_id, "Token tidak valid."), content_type="text/html", status=401)
            return _security_headers(response)
        response = web.HTTPFound(f"/dashboard/{quote(guild_id, safe='')}")
        response.set_cookie(
            _cookie_name(guild_id), token, max_age=60 * 60 * 24 * 7,
            httponly=True, secure=request.scheme == "https", samesite="Lax",
            path=f"/dashboard/{guild_id}",
        )
        return response

    async def logout(self, request):
        guild_id = request.match_info["guild_id"]
        response = web.HTTPFound(f"/dashboard/{quote(guild_id, safe='')}")
        response.del_cookie(_cookie_name(guild_id), path=f"/dashboard/__GUILD_ID__")
        return response

    async def web_dashboard(self, request):
        guild_id = request.match_info["guild_id"]
        cfg = await self._config(guild_id)
        if not cfg:
            return _security_headers(web.Response(status=404, text="Dashboard not configured."))

        if not await self._authenticate(request, cfg):
            response = web.Response(text=_login_page(guild_id), content_type="text/html", status=401)
            return _security_headers(response)

        widgets = cfg.get("widgets") or ["wiki", "activity", "commands"]
        if not isinstance(widgets, list):
            widgets = ["wiki", "activity", "commands"]
        widgets = [str(x).casefold() for x in widgets]

        wiki = []
        activity_rows = []
        if "wiki" in widgets:
            wiki = await asyncio.to_thread(
                sheets.supabase_select,
                "community_wiki",
                f"?guild_id=eq.{quote(guild_id, safe='')}&order=updated_at.desc&limit=50",
            )
            wiki = wiki if isinstance(wiki, list) else []

        if "activity" in widgets:
            today = datetime.now().astimezone().date()
            start = today - timedelta(days=29)
            activity_rows = await asyncio.to_thread(
                sheets.supabase_select,
                "community_activity_daily",
                f"?guild_id=eq.{quote(guild_id, safe='')}&day=gte.{start.isoformat()}&day=lte.{today.isoformat()}&order=day.asc",
            )
            activity_rows = activity_rows if isinstance(activity_rows, list) else []

        title = _esc(cfg.get("title") or "Vreeobot Dashboard")
        description = _esc(cfg.get("description") or "Server command center")
        accent = _safe_color(str(cfg.get("accent") or ""))
        wiki_count = len(wiki)
        message_total = sum(int(x.get("message_count") or 0) for x in activity_rows)
        user_total = sum(int(x.get("unique_users") or 0) for x in activity_rows)
        peak = max((int(x.get("message_count") or 0) for x in activity_rows), default=0)
        discord_url = f"https://discord.com/channels/{quote(guild_id, safe='')}"

        wiki_cards = []
        for item in wiki:
            wiki_cards.append(
                f'<article class="wiki-item" data-search="{_esc((item.get("title") or "") + " " + (item.get("content") or ""))}">'
                f'<div class="eyebrow">WIKI</div><h3>{_esc(item.get("title"))}</h3>'
                f'<p>{_esc(str(item.get("content") or "")[:650])}</p></article>'
            )
        wiki_html = "".join(wiki_cards) or '<div class="empty">Belum ada artikel wiki.</div>'

        max_bar = max(peak, 1)
        activity_bars = []
        for item in activity_rows[-14:]:
            day = _esc(item.get("day"))
            count = int(item.get("message_count") or 0)
            width = max(3, round((count / max_bar) * 100))
            activity_bars.append(
                f'<div class="bar-row"><span>{day[5:]}</span><div class="bar-track"><i style="width:{width}%"></i></div><b>{count:,}</b></div>'
            )
        activity_html = "".join(activity_bars) or '<div class="empty">Belum ada data aktivitas.</div>'

        command_groups = [
            ("General", ["/calendar list", "/calendar current", "/dashboard", "/wiki view", "/wiki search"]),
            ("Community", ["/activity show", "/recruit seeking", "/recruit post", "/poll create"]),
            ("Analytics", ["/race-analytics-dashboard", "/race-analytics-record", "/compare-team", "/race-analytics driver"]),
            ("Development", ["/market overview", "/market driver", "/leaderboard"]),
        ]
        command_html = "".join(
            f'<section class="cmd-group"><h3>{_esc(group)}</h3><div class="cmd-grid">'
            + "".join(f'<button class="cmd" data-copy="{_esc(cmd)}"><code>{_esc(cmd)}</code><span>Copy</span></button>' for cmd in cmds)
            + "</div></section>"
            for group, cmds in command_groups
        )

        widget_sections = ""
        if "wiki" in widgets:
            widget_sections += f"""
<section id="wiki" class="panel">
<div class="panel-head"><div><div class="eyebrow">KNOWLEDGE BASE</div><h2>Server Knowledge</h2></div>
<input id="wiki-search" class="search" placeholder="Search wiki..." aria-label="Search wiki"></div>
<div id="wiki-list" class="wiki-grid">{wiki_html}</div>
</section>"""
        if "activity" in widgets:
            widget_sections += f"""
<section id="activity" class="panel">
<div class="panel-head"><div><div class="eyebrow">COMMUNITY</div><h2>Activity</h2></div><span class="pill">30 days</span></div>
<div class="stats"><div><b>__MESSAGE_TOTAL__</b><span>Messages</span></div><div><b>{user_total:,}</b><span>User activity</span></div><div><b>{peak:,}</b><span>Peak day</span></div></div>
<div class="chart">{activity_html}</div>
</section>"""
        if "commands" in widgets:
            widget_sections += f"""
<section id="commands" class="panel">
<div class="panel-head"><div><div class="eyebrow">COMMAND CENTER</div><h2>Command Directory</h2></div></div>
<p class="muted">Klik command untuk menyalinnya, lalu jalankan di Discord.</p>{command_html}
</section>"""

        nav_links = "".join(f'<a href="#{w}">{_esc(w.title())}</a>' for w in ["wiki", "activity", "commands"] if w in widgets)

        body = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="__ACCENT__">
<title>__TITLE__</title>
<style>
:root{{--accent:__ACCENT__;--bg:#070a12;--panel:#101622;--panel2:#0c111c;--line:#202a3b;--text:#f8fafc;--muted:#8d9ab0;--shadow:0 20px 60px #0007}}
*{{box-sizing:border-box;scroll-behavior:smooth}}body{{margin:0;background:radial-gradient(circle at 70% -10%,color-mix(in srgb,var(--accent) 18%,transparent),transparent 35%),var(--bg);color:var(--text);font-family:Inter,ui-sans-serif,system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}}
a{{color:inherit;text-decoration:none}}button,input{{font:inherit}}.layout{{display:flex;min-height:100vh}}
.sidebar{{position:sticky;top:0;width:250px;height:100vh;padding:24px 16px;border-right:1px solid var(--line);background:#090d16e8;backdrop-filter:blur(18px)}}
.brand{{display:flex;gap:12px;align-items:center;padding:8px 10px 24px}.brand-icon{{width:40px;height:40px;border-radius:13px;display:grid;place-items:center;background:var(--accent);font-weight:900}}.brand b{{font-size:16px}}.brand span{{display:block;color:var(--muted);font-size:11px;margin-top:3px}}
.nav{{display:grid;gap:6px}}.nav a{{padding:11px 12px;border-radius:10px;color:#aab5c7;font-size:14px}}.nav a:hover,.nav a.active{{background:#ffffff08;color:#fff}}.sidebar-bottom{{position:absolute;left:16px;right:16px;bottom:20px}}.logout{{width:100%;padding:10px;border:1px solid var(--line);border-radius:10px;background:transparent;color:#aab5c7;cursor:pointer}}
main{{width:min(1250px,100%);margin:0 auto;padding:34px 34px 80px}}.top{{display:flex;justify-content:space-between;gap:20px;align-items:flex-start;margin-bottom:28px}}.eyebrow{{font-size:11px;letter-spacing:.13em;color:var(--accent);font-weight:900}}h1{{font-size:clamp(30px,5vw,52px);line-height:1.02;margin:8px 0 12px;letter-spacing:-.04em}}h2{{font-size:23px;margin:5px 0}}h3{{margin:7px 0 8px}}.muted,.wiki-item p{{color:var(--muted);line-height:1.65}}.open-discord{{padding:11px 15px;border:1px solid #ffffff18;border-radius:12px;background:#ffffff08;white-space:nowrap;font-weight:800}}.hero{{padding:28px;border:1px solid var(--line);border-radius:22px;background:linear-gradient(135deg,#ffffff08,#ffffff02);box-shadow:var(--shadow);margin-bottom:18px}}
.grid{{display:grid;grid-template-columns:repeat(12,1fr);gap:18px}}.panel{{grid-column:span 12;border:1px solid var(--line);border-radius:20px;background:var(--panel);padding:22px;box-shadow:0 10px 40px #0003;margin-top:18px}}.panel-head{{display:flex;align-items:center;justify-content:space-between;gap:16px;margin-bottom:18px}}.pill{{padding:7px 10px;border-radius:999px;background:#ffffff08;color:var(--muted);font-size:12px}}
.stats{{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin-bottom:22px}}.stats div{{padding:17px;border-radius:14px;background:var(--panel2);border:1px solid var(--line)}}.stats b{{display:block;font-size:25px}}.stats span{{color:var(--muted);font-size:12px}}
.chart{{display:grid;gap:9px}}.bar-row{{display:grid;grid-template-columns:45px 1fr 55px;gap:10px;align-items:center;font-size:11px;color:var(--muted)}}.bar-track{{height:10px;border-radius:99px;background:#ffffff07;overflow:hidden}}.bar-track i{{display:block;height:100%;border-radius:99px;background:var(--accent)}}
.search{{width:min(300px,45vw);padding:10px 12px;border-radius:10px;border:1px solid var(--line);background:var(--panel2);color:#fff;outline:none}}.wiki-grid{{display:grid;grid-template-columns:repeat(2,1fr);gap:12px}}.wiki-item{{padding:17px;border:1px solid var(--line);border-radius:14px;background:var(--panel2)}}.wiki-item p{{margin:0;font-size:13px}}.empty{{padding:28px;color:var(--muted);text-align:center;border:1px dashed var(--line);border-radius:14px}}
.cmd-group{{margin:18px 0}}.cmd-group h3{{font-size:13px;color:#cbd5e1}}.cmd-grid{{display:grid;grid-template-columns:repeat(2,1fr);gap:8px}}.cmd{{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:12px 13px;border:1px solid var(--line);background:var(--panel2);border-radius:10px;color:#e2e8f0;cursor:pointer;text-align:left}}.cmd:hover{{border-color:#ffffff2b;transform:translateY(-1px)}}.cmd span{{font-size:10px;color:var(--muted)}}code{{font-family:"SFMono-Regular",Consolas,monospace}}
.toast{{position:fixed;right:20px;bottom:20px;padding:12px 15px;background:#f8fafc;color:#0b1020;border-radius:12px;font-weight:800;box-shadow:var(--shadow);opacity:0;transform:translateY(10px);pointer-events:none;transition:.2s}}.toast.show{{opacity:1;transform:none}}
@media(max-width:850px){{.sidebar{{display:none}}main{{padding:24px 16px 60px}}.top{{display:block}}.open-discord{{display:inline-block;margin-top:16px}}.wiki-grid,.cmd-grid,.stats{{grid-template-columns:1fr}}.panel{{padding:17px}}.search{{width:100%}}.panel-head{{align-items:stretch;flex-direction:column}}}}
</style></head>
<body><div class="layout">
<aside class="sidebar"><div class="brand"><div class="brand-icon">V</div><div><b>Vreeobot</b><span>Server Dashboard</span></div></div>
<nav class="nav"><a href="#home" class="active">Overview</a>
__NAV_LINKS__
</nav><div class="sidebar-bottom"><form method="post" action="/dashboard/{_esc(guild_id)}/logout"><button class="logout" type="submit">Sign out</button></form></div></aside>
<main><section id="home" class="hero"><div class="top"><div><div class="eyebrow">VREEOBOT / SERVER CONTROL</div><h1>__TITLE__</h1><p class="muted">__DESCRIPTION__</p></div><a class="open-discord" href="__DISCORD_URL__" target="_blank" rel="noopener">Open Discord ↗</a></div>
<div class="stats"><div><b>__WIKI_COUNT__</b><span>Knowledge entries</span></div><div><b>__MESSAGE_TOTAL__</b><span>Messages / 30 days</span></div><div><b>Online</b><span>Dashboard service</span></div></div></section>
<div class="grid">__WIDGET_SECTIONS__</div></main></div>
<div id="toast" class="toast">Copied</div>
<script>
(function(){{
const toast=document.getElementById("toast");
document.querySelectorAll("[data-copy]").forEach(b=>b.addEventListener("click",async()=>{{
try{{await navigator.clipboard.writeText(b.dataset.copy);toast.textContent="Copied: "+b.dataset.copy;toast.classList.add("show");setTimeout(()=>toast.classList.remove("show"),1400)}}catch(e){{toast.textContent="Copy gagal";toast.classList.add("show");setTimeout(()=>toast.classList.remove("show"),1400)}}}}));
const search=document.getElementById("wiki-search");
if(search)search.addEventListener("input",()=>{{
const q=search.value.toLowerCase().trim();
document.querySelectorAll(".wiki-item").forEach(x=>x.style.display=x.dataset.search.toLowerCase().includes(q)?"":"none");
}});
const links=document.querySelectorAll(".nav a");
const sections=[...links].map(a=>document.getElementById(a.getAttribute("href").slice(1))).filter(Boolean);
const obs=new IntersectionObserver(entries=>entries.forEach(e=>{{if(e.isIntersecting){{links.forEach(a=>a.classList.toggle("active",a.getAttribute("href")==="#"+e.target.id))}}}}),{{rootMargin:"-35% 0px -55%"}});
sections.forEach(s=>obs.observe(s));
}})();
</script></body></html>"""
        body = (body.replace("__ACCENT__", accent).replace("__TITLE__", title).replace("__DESCRIPTION__", description).replace("__GUILD_ID__", _esc(guild_id)).replace("__WIKI_COUNT__", f"{wiki_count:,}").replace("__MESSAGE_TOTAL__", f"{message_total:,}").replace("__WIDGET_SECTIONS__", widget_sections).replace("__DISCORD_URL__", discord_url).replace("__NAV_LINKS__", nav_links))
        response = web.Response(text=body, content_type="text/html")
        return _security_headers(response)

    @app_commands.command(name="web-setup", description="Buat/config Web Dashboard")
    @require_admin(manage_guild=True)
    async def web_setup(
        self,
        interaction: discord.Interaction,
        title: str = "Vreeobot Dashboard",
        description: str = "",
        accent: str = "#5865F2",
        widgets: str = "wiki,activity,commands",
    ):
        token = secrets.token_urlsafe(32)
        selected_widgets = [x.strip().casefold() for x in widgets.split(",") if x.strip()]
        allowed_widgets = {"wiki", "activity", "commands"}
        if not selected_widgets or any(x not in allowed_widgets for x in selected_widgets):
            await interaction.response.send_message("Widgets hanya: wiki,activity,commands.", ephemeral=True)
            return
        row = {
            "guild_id": str(interaction.guild_id),
            "title": title[:120],
            "description": description[:500],
            "accent": _safe_color(accent),
            "widgets": list(dict.fromkeys(selected_widgets)),
            "access_token_hash": _hash(token),
            "enabled": True,
            "updated_by": str(interaction.user.id),
        }
        ok = await asyncio.to_thread(sheets.supabase_upsert, "dashboard_configs", [row], "guild_id")
        if not ok:
            await interaction.response.send_message("Gagal menyimpan dashboard.", ephemeral=True)
            return
        domain = os.getenv("RAILWAY_PUBLIC_DOMAIN", "worker-production-d487.up.railway.app")
        url = f"https://{domain}/dashboard/{interaction.guild_id}?token={quote(token, safe='')}"
        await interaction.response.send_message(
            f"Dashboard aktif. Buka link ini untuk login:\n{url}\nToken akan tersimpan sebagai cookie setelah login. Setup ulang akan mengganti token.",
            ephemeral=True,
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(DashboardGroup(bot))
