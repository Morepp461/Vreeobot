from __future__ import annotations
import asyncio
import json
import os
import time
from urllib.parse import quote
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

import discord
from discord import app_commands
from discord.ext import commands
import sheets


def gid(i: discord.Interaction) -> str:
    return str(i.guild_id)


async def ai_text(instructions: str, prompt: str) -> str:
    key = os.getenv("GROQ_API_KEY", "").strip()
    if not key:
        raise RuntimeError("GROQ_API_KEY belum diset.")

    primary = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b").strip() or "openai/gpt-oss-120b"
    fallback_env = os.getenv("GROQ_FALLBACK_MODELS", "openai/gpt-oss-20b")
    models = []
    for model in [primary, *fallback_env.split(",")]:
        model = model.strip()
        if model and model not in models:
            models.append(model)

    last_error = None
    for model_index, model in enumerate(models):
        payload = json.dumps({
            "model": model,
            "messages": [
                {"role": "system", "content": instructions[:12000]},
                {"role": "user", "content": prompt[:20000]},
            ],
            "reasoning_effort": "low",
            "max_completion_tokens": 2500,
            "temperature": 0.7,
        }).encode()

        for attempt in range(2):
            req = Request(
                "https://api.groq.com/openai/v1/chat/completions",
                data=payload,
                method="POST",
                headers={
                    "Authorization": f"Bearer {key}",
                    "Content-Type": "application/json",
                    "User-Agent": "Vreeobot/1.0",
                },
            )

            def call():
                try:
                    with urlopen(req, timeout=10) as response:
                        return response.status, json.loads(response.read().decode())
                except HTTPError as exc:
                    body = exc.read().decode(errors="replace")
                    return exc.code, body
                except TimeoutError as exc:
                    raise RuntimeError("Groq request timeout (10 detik).") from exc
                except URLError as exc:
                    raise RuntimeError(f"Groq network error: {exc.reason}") from exc

            try:
                status, data = await asyncio.to_thread(call)
            except RuntimeError as exc:
                last_error = f"Groq {model}: {exc}"
                if attempt == 0:
                    await asyncio.sleep(0.6 * (2 ** model_index))
                    continue
                break

            if status == 200:
                try:
                    answer = str(data["choices"][0]["message"].get("content") or "").strip()[:4000]
                except (KeyError, IndexError, TypeError):
                    answer = ""
                if answer:
                    return answer
                raise RuntimeError("Groq mengembalikan respons tanpa teks.")

            detail = ""
            if isinstance(data, str):
                try:
                    parsed = json.loads(data)
                    if isinstance(parsed, dict):
                        err = parsed.get("error")
                        if isinstance(err, dict):
                            detail = str(err.get("message") or err.get("code") or "").strip()
                        elif err:
                            detail = str(err).strip()
                except (json.JSONDecodeError, TypeError):
                    detail = data.strip()
            detail = " ".join(detail.split())[:500]
            last_error = f"Groq {model}: HTTP {status}" + (f" — {detail}" if detail else "")
            retryable = status in {429, 500, 502, 503, 504}
            if not retryable:
                # 403 can be model/project/account access related. Try the next model,
                # but keep the provider's actual error so the user can diagnose the key/account.
                if status == 403:
                    break
                if status in {400, 401, 404}:
                    raise RuntimeError(last_error)
                raise RuntimeError(last_error)

            if attempt == 0:
                await asyncio.sleep(0.6 * (2 ** model_index))

    raise RuntimeError(
        f"Semua model Groq sementara tidak tersedia ({last_error}). Coba lagi beberapa saat lagi."
    )

async def wiki_context(guild_id: str) -> str:
    rows = await asyncio.to_thread(
        sheets.supabase_select, "community_wiki",
        f"?guild_id=eq.{guild_id}&order=updated_at.desc&limit=12"
    )
    rows = rows if isinstance(rows, list) else []
    return "\n".join(
        f"[{r.get('category','General')}] {r.get('title','')}: {r.get('content','')}"
        for r in rows
    )[:12000]



async def db_select(table: str, query: str) -> list[dict]:
    rows = await asyncio.to_thread(sheets.supabase_select, table, query)
    return rows if isinstance(rows, list) else []


async def database_context(guild_id: str, sources: list[str]) -> str:
    source_set = {str(x).casefold() for x in sources}
    if "database" in source_set:
        # "database" means the complete user-facing Vreeobot database,
        # explicitly excluding every Development table.
        full_db = await full_vreeobot_context(guild_id)
        if full_db:
            chunks.append("[VREEOBOT DATABASE - ALL NON-DEVELOPMENT DATA]\\n" + full_db)
        source_set.discard("database")
    chunks: list[str] = []

    async def add(label: str, table: str, query: str, limit_chars: int = 7000):
        rows = await db_select(table, query)
        if rows:
            chunks.append(f"\n[{label}]\n{json.dumps(rows, ensure_ascii=False, default=str)[:limit_chars]}")

    if "race" in source_set:
        await add("RACE DATA", "races", f"?guild_id=eq.{guild_id}&order=round.desc&limit=20", 5000)
        await add("RACE RESULTS", "race_results", f"?guild_id=eq.{guild_id}&order=round.desc,pos.asc&limit=120", 9000)
        await add("SESSION RESULTS / SPRINT", "session_results", f"?guild_id=eq.{guild_id}&order=round.desc,pos.asc&limit=120", 9000)

    if "standings" in source_set:
        await add("SEASON SCORING CONFIG", "season_scoring", "?order=season_id.desc&limit=5", 5000)
        await add("CHAMPIONSHIP RACE RESULTS", "race_results", f"?guild_id=eq.{guild_id}&order=round.asc,pos.asc&limit=200", 12000)
        await add("CHAMPIONSHIP SPRINT RESULTS", "session_results", f"?guild_id=eq.{guild_id}&session_type=ilike.*sprint*&order=round.asc,pos.asc&limit=200", 12000)

    if "driver" in source_set:
        await add("DRIVERS", "drivers", "?order=current_name.asc&limit=100", 7000)
        await add("DRIVER LICENSES", "licenses", "?order=updated_at.desc&limit=100", 7000)

    if "team" in source_set:
        await add("TEAMS", "teams", "?order=name.asc&limit=100", 5000)

    if "market" in source_set:
        await add("MARKET PROFILES", "market_profiles", "?order=updated_at.desc&limit=100", 9000)
        await add("MARKET UPDATES", "market_updates", "?order=created_at.desc&limit=100", 7000)

    if "development" in source_set:
        await add("DEVELOPMENT TARGETS", "development_targets", "?order=updated_at.desc&limit=100", 9000)
        await add("DEVELOPMENT HISTORY", "development_history", "?order=event_timestamp.desc&limit=120", 10000)
        await add("DEVELOPMENT CONFIG", "development_configs", "?order=updated_at.desc&limit=10", 5000)

    if "season" in source_set:
        await add("SEASONS", "seasons", "?order=created_at.desc&limit=10", 4000)
        await add("SEASON ARCHIVE", "season_archive", "?order=archived_at.desc&limit=100", 8000)
        await add("HALL OF FAME", "hall_of_fame", "?order=recorded_at.desc&limit=100", 8000)

    if "attendance" in source_set:
        await add("ATTENDANCE", "absences", f"?guild_id=eq.{guild_id}&order=attendance_date.desc,attendance_time.desc&limit=150", 10000)

    return "\n".join(chunks)[:30000]


VREEOBOT_DATABASE_SOURCES = {
    # Guild-scoped operational data.
    "guilds": "?guild_id=eq.{guild_id}&limit=5",
    "members": "?order=updated_at.desc&limit=100",
    "guild_seasons": "?guild_id=eq.{guild_id}&limit=10",
    "races": "?guild_id=eq.{guild_id}&order=round.desc&limit=30",
    "race_results": "?guild_id=eq.{guild_id}&order=round.desc,pos.asc&limit=200",
    "sessions": "?guild_id=eq.{guild_id}&order=round.desc&limit=100",
    "session_results": "?guild_id=eq.{guild_id}&order=round.desc,pos.asc&limit=250",
    "absences": "?guild_id=eq.{guild_id}&order=attendance_date.desc,attendance_time.desc&limit=150",
    "calendar": "?guild_id=eq.{guild_id}&order=event_date.asc&limit=100",
    "community_wiki": "?guild_id=eq.{guild_id}&order=updated_at.desc&limit=100",
    "community_activity_daily": "?guild_id=eq.{guild_id}&order=activity_date.desc&limit=100",
    "community_settings": "?guild_id=eq.{guild_id}&limit=5",
    "autoreact_configs": "?guild_id=eq.{guild_id}&limit=50",
    "highlight_configs": "?guild_id=eq.{guild_id}&limit=50",
    "ticket_configs": "?guild_id=eq.{guild_id}&limit=10",
    "ticket_categories": "?guild_id=eq.{guild_id}&limit=50",
    "ticket_category_roles": "?guild_id=eq.{guild_id}&limit=100",
    "ticket_logs": "?guild_id=eq.{guild_id}&order=created_at.desc&limit=100",
    "paddock_configs": "?guild_id=eq.{guild_id}&limit=10",
    "paddock_channels": "?guild_id=eq.{guild_id}&limit=50",
    "paddock_stories": "?guild_id=eq.{guild_id}&order=created_at.desc&limit=100",
    "race_news_logs": "?guild_id=eq.{guild_id}&order=created_at.desc&limit=100",
    "race_news_queue": "?guild_id=eq.{guild_id}&order=created_at.desc&limit=50",
    "notification_preferences": "?guild_id=eq.{guild_id}&limit=20",
    "community_settings": "?guild_id=eq.{guild_id}&limit=5",
    "automod_rules": "?guild_id=eq.{guild_id}&limit=50",
    "custom_commands": "?guild_id=eq.{guild_id}&limit=50",
    "welcome_configs": "?guild_id=eq.{guild_id}&limit=10",
    "custom_embeds": "?guild_id=eq.{guild_id}&limit=50",
    "polls": "?guild_id=eq.{guild_id}&order=created_at.desc&limit=50",
    "poll_votes": "?limit=200",
    "ai_settings": "?guild_id=eq.{guild_id}&limit=5",
    "ai_agents": "?guild_id=eq.{guild_id}&limit=50",
    "dashboard_configs": "?guild_id=eq.{guild_id}&limit=5",
    "millionaire_questions": "?guild_id=eq.{guild_id}&enabled=eq.true&limit=100",
    "millionaire_question_history": "?guild_id=eq.{guild_id}&limit=100",
    "millionaire_runs": "?guild_id=eq.{guild_id}&order=started_at.desc&limit=50",
    # Global Vreeobot data. Development_* is intentionally absent.
    "seasons": "?order=season_number.desc&limit=10",
    "teams": "?order=name.asc&limit=100",
    "drivers": "?order=current_name.asc&limit=100",
    "licenses": "?order=updated_at.desc&limit=100",
    "season_scoring": "?order=season_id.desc&limit=10",
    "season_archive": "?order=archived_at.desc&limit=100",
    "hall_of_fame": "?order=recorded_at.desc&limit=100",
    "market_profiles": "?order=updated_at.desc&limit=100",
    "market_updates": "?order=created_at.desc&limit=100",
    "market_rules": "?order=created_at.desc&limit=50",
}

# Tables intentionally excluded from AI context:
# development_configs, development_targets, development_skills,
# development_history, development_audit_log, migration_runs, source_snapshots.
# The last two are infrastructure/import internals rather than user-facing Vreeobot data.

def vreeobot_question(question: str) -> bool:
    q = question.casefold()
    terms = (
        "vreeobot", "server", "guild", "discord", "member", "driver", "pembalap",
        "team", "tim", "race", "balapan", "grand prix", "gp", "sprint", "qualifying",
        "quali", "standing", "klasemen", "poin", "point", "round", "championship",
        "juara", "market", "harga", "value", "lisensi", "license", "absence", "absen",
        "calendar", "jadwal", "wiki", "paddock", "news", "millionaire", "poll",
        "ticket", "attendance", "musim", "season"
    )
    return any(term in q for term in terms)

async def full_vreeobot_context(guild_id: str) -> str:
    chunks: list[str] = []
    for table, query_template in VREEOBOT_DATABASE_SOURCES.items():
        try:
            rows = await db_select(table, query_template.format(guild_id=guild_id))
        except Exception:
            continue
        if rows:
            chunks.append(f"\\n[{table.upper()}]\\n{json.dumps(rows, ensure_ascii=False, default=str)[:2500]}")
    return "\\n".join(chunks)[:30000]

async def agent_context(guild_id: str, knowledge: list[str]) -> str:
    sources = {str(x).casefold() for x in knowledge}
    parts: list[str] = []
    if "wiki" in sources:
        wiki = await wiki_context(guild_id)
        if wiki:
            parts.append("[SERVER KNOWLEDGE]\n" + wiki)
    db_sources = sources & {"database", "race", "standings", "driver", "team", "market", "development", "season", "attendance"}
    if db_sources:
        db = await database_context(guild_id, list(db_sources))
        if db:
            parts.append("[VREEOBOT DATABASE]\n" + db)
    return "\n\n".join(parts)[:34000]


class AIGroup(commands.GroupCog, name="ai"):
    def __init__(self, bot):
        self.bot = bot
        super().__init__()

    @app_commands.command(name="ask", description="AI Server Brain")
    async def ask(self, interaction: discord.Interaction, question: str):
        settings = await asyncio.to_thread(
            sheets.supabase_select, "ai_settings",
            f"?guild_id=eq.{gid(interaction)}&limit=1",
        )
        cfg = settings[0] if isinstance(settings, list) and settings else {}
        if not cfg.get("enabled", True) or not cfg.get("brain_enabled", True):
            await interaction.response.send_message("AI Server Brain sedang dimatikan oleh admin.", ephemeral=True)
            return
        await interaction.response.defer()
        try:
            context = await full_vreeobot_context(gid(interaction)) if vreeobot_question(question) else ""
            answer = await ai_text(
                "You are Vreeobot AI. Answer general questions normally from your own knowledge. "
                "When the question needs Vreeobot/server facts, use the supplied database context as the source of truth. "
                "The database context contains all relevant non-Development Vreeobot data available to the bot. "
                "Do not force server context onto unrelated questions. Do not invent Vreeobot facts. "
                "For general questions, answer directly without mentioning the database.",
                question + ("\\n\\nRelevant Vreeobot database context:\\n" + context if context else ""),
            )
            await interaction.followup.send(answer)
        except Exception as exc:
            await interaction.followup.send(f"AI Groq sementara tidak tersedia: {exc}", ephemeral=True)

    @app_commands.command(name="search", description="Cari knowledge server")
    async def search(self, interaction: discord.Interaction, query: str):
        rows = await asyncio.to_thread(
            sheets.supabase_select, "community_wiki",
            f"?guild_id=eq.{gid(interaction)}&order=updated_at.desc&limit=100"
        )
        rows = rows if isinstance(rows, list) else []
        qv = query.casefold()
        matches = [
            r for r in rows
            if qv in str(r.get("title","")).casefold()
            or qv in str(r.get("content","")).casefold()
            or qv in str(r.get("category","")).casefold()
        ]
        await interaction.response.send_message(
            "\n".join(f"- {r.get('slug')} — {r.get('title')}" for r in matches[:20])
            or "Gak ada knowledge yang cocok."
        )

    @app_commands.command(name="brain", description="Aktif/nonaktifkan AI Server Brain")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def brain(self, interaction: discord.Interaction, enabled: bool):
        row = {
            "guild_id": gid(interaction),
            "brain_enabled": enabled,
            "enabled": True,
            "updated_by": str(interaction.user.id),
        }
        ok = await asyncio.to_thread(sheets.supabase_upsert, "ai_settings", [row], "guild_id")
        await interaction.response.send_message(
            f"AI Server Brain {'aktif' if enabled else 'mati'}." if ok else "Gagal menyimpan.",
            ephemeral=True,
        )

    @app_commands.command(name="onboarding", description="Aktif/nonaktifkan AI Member Onboarding")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def onboarding(self, interaction: discord.Interaction, enabled: bool):
        row = {"guild_id": gid(interaction), "onboarding_enabled": enabled, "updated_by": str(interaction.user.id)}
        ok = await asyncio.to_thread(sheets.supabase_upsert, "ai_settings", [row], "guild_id")
        await interaction.response.send_message(
            f"AI onboarding {'aktif' if enabled else 'mati'}." if ok else "Gagal menyimpan.",
            ephemeral=True,
        )

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        rows = await asyncio.to_thread(
            sheets.supabase_select, "ai_settings",
            f"?guild_id=eq.{member.guild.id}&onboarding_enabled=eq.true&limit=1"
        )
        if not isinstance(rows, list) or not rows:
            return
        try:
            text = await ai_text(
                "Write a short friendly Discord welcome message. Do not invent server rules.",
                f"Welcome {member.display_name} to {member.guild.name}.",
            )
            await member.send(text[:1900])
        except Exception:
            pass


class AgentGroup(commands.GroupCog, name="agent"):
    def __init__(self, bot):
        self.bot = bot
        self.cooldowns: dict[tuple[str, int], float] = {}
        super().__init__()

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if not message.guild or message.author.bot or self.bot.user not in message.mentions:
            return
        rows = await asyncio.to_thread(
            sheets.supabase_select, "ai_agents",
            f"?guild_id=eq.{message.guild.id}&enabled=eq.true&trigger_mode=eq.mention&order=created_at.asc&limit=25"
        )
        now = time.monotonic()
        for agent in rows if isinstance(rows, list) else []:
            channels = {str(x) for x in (agent.get("channel_ids") or [])}
            if channels and str(message.channel.id) not in channels:
                continue
            key = (str(agent.get("id") or agent.get("name")), message.author.id)
            if now - self.cooldowns.get(key, 0) < 5:
                continue
            self.cooldowns[key] = now
            prompt = message.content.replace(self.bot.user.mention, "").strip()
            try:
                knowledge = [str(x).casefold() for x in (agent.get("knowledge") or [])]
                context = "" if "none" in knowledge else await agent_context(str(message.guild.id), knowledge)
                answer = await ai_text(
                    str(agent.get("instructions") or "") + "\n\n"
                    "Answer general/random questions normally. Use server context only when relevant to the question. "
                    "Never steer unrelated questions toward server topics. If context is irrelevant, ignore it.",
                    prompt + ("\n\nRelevant server context:\n" + context if context else ""),
                )
                await message.reply(answer[:1900], allowed_mentions=discord.AllowedMentions.none())
            except Exception:
                pass
            break

    @app_commands.command(name="create", description="Buat custom AI Agent")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def create(
        self, interaction: discord.Interaction, name: str, instructions: str,
        trigger_mode: str = "manual", actions: str = "reply",
        knowledge: str = "wiki", channel: discord.TextChannel | None = None,
    ):
        name = name.strip()
        if not 2 <= len(name) <= 60 or not instructions.strip():
            await interaction.response.send_message("Nama 2-60 karakter dan instructions wajib.", ephemeral=True)
            return
        if trigger_mode not in {"manual", "mention"}:
            await interaction.response.send_message("Trigger hanya manual atau mention.", ephemeral=True)
            return
        action_set = [x.strip().casefold() for x in actions.split(",") if x.strip()]
        allowed_actions = {"reply", "pin", "delete"}
        if not action_set or any(x not in allowed_actions for x in action_set):
            await interaction.response.send_message("Actions yang tersedia: reply,pin,delete.", ephemeral=True)
            return
        knowledge_sources = [x.strip().casefold() for x in knowledge.split(",") if x.strip()]
        allowed_knowledge = {"wiki", "database", "race", "standings", "driver", "team", "market", "development", "season", "attendance", "none"}
        if any(x not in allowed_knowledge for x in knowledge_sources):
            await interaction.response.send_message("Knowledge: wiki,database,race,standings,driver,team,market,development,season,attendance,none.", ephemeral=True)
            return
        if not knowledge_sources:
            knowledge_sources = ["none"]
        row = {
            "guild_id": gid(interaction), "name": name, "description": "",
            "instructions": instructions[:12000],
            "knowledge": list(dict.fromkeys(knowledge_sources)), "actions": action_set,
            "trigger_mode": trigger_mode,
            "channel_ids": [str(channel.id)] if channel else [],
            "enabled": True, "created_by": str(interaction.user.id),
        }
        ok = await asyncio.to_thread(sheets.supabase_upsert, "ai_agents", [row], "guild_id,name")
        await interaction.response.send_message(
            f"Agent {name} {'dibuat' if ok else 'gagal dibuat'}.", ephemeral=True
        )

    @app_commands.command(name="act", description="Jalankan action yang diizinkan agent pada pesan")
    @app_commands.checks.has_permissions(manage_messages=True)
    async def act(self, interaction: discord.Interaction, name: str, action: str, message_id: str):
        action = action.casefold().strip()
        rows = await asyncio.to_thread(
            sheets.supabase_select, "ai_agents",
            f"?guild_id=eq.{gid(interaction)}&name=eq.{quote(name.strip(), safe='')}&enabled=eq.true&limit=1"
        )
        if not isinstance(rows, list) or not rows:
            await interaction.response.send_message("Agent gak ketemu atau nonaktif.", ephemeral=True)
            return
        agent = rows[0]
        if action not in (agent.get("actions") or []):
            await interaction.response.send_message("Action tidak diizinkan agent ini.", ephemeral=True)
            return
        allowed_channels = {str(x) for x in (agent.get("channel_ids") or [])}
        if allowed_channels and str(interaction.channel_id) not in allowed_channels:
            await interaction.response.send_message("Agent tidak diizinkan bekerja di channel ini.", ephemeral=True)
            return
        try:
            message = await interaction.channel.fetch_message(int(message_id))
        except (ValueError, discord.NotFound, discord.Forbidden, discord.HTTPException):
            await interaction.response.send_message("Message ID invalid atau pesan gak bisa diakses.", ephemeral=True)
            return
        try:
            if action == "pin":
                await message.pin(reason=f"Agent {agent.get('name')}")
            elif action == "delete":
                await message.delete()
            elif action == "reply":
                knowledge = [str(x).casefold() for x in (agent.get("knowledge") or [])]
                context = "" if "none" in knowledge else await agent_context(gid(interaction), knowledge)
                answer = await ai_text(
                    str(agent.get("instructions") or "") + "\n\n"
                    "Answer general/random questions normally. Use server context only when relevant to the question. "
                    "Never steer unrelated questions toward server topics. If context is irrelevant, ignore it.",
                    message.content + ("\n\nRelevant server context:\n" + context if context else ""),
                )
                await message.reply(answer[:1900], allowed_mentions=discord.AllowedMentions.none())
        except Exception as exc:
            await interaction.response.send_message(f"Agent action gagal: {type(exc).__name__}.", ephemeral=True)
            return
        await interaction.response.send_message("Agent action selesai.", ephemeral=True)

    @app_commands.command(name="list", description="Lihat AI Agents")
    async def list_agents(self, interaction: discord.Interaction):
        rows = await asyncio.to_thread(
            sheets.supabase_select, "ai_agents",
            f"?guild_id=eq.{gid(interaction)}&order=name.asc"
        )
        rows = rows if isinstance(rows, list) else []
        await interaction.response.send_message(
            "\n".join(
                f"- {r.get('name')} — {r.get('trigger_mode')} — {'on' if r.get('enabled') else 'off'}"
                for r in rows[:25]
            ) or "Belum ada agent."
        )

    @app_commands.command(name="ask", description="Jalankan custom AI Agent")
    async def ask(self, interaction: discord.Interaction, name: str, prompt: str):
        await interaction.response.defer()
        rows = await asyncio.to_thread(
            sheets.supabase_select, "ai_agents",
            f"?guild_id=eq.{gid(interaction)}&name=eq.{quote(name.strip(), safe='')}&enabled=eq.true&limit=1"
        )
        if not isinstance(rows, list) or not rows:
            await interaction.followup.send("Agent gak ketemu atau nonaktif.", ephemeral=True)
            return
        agent = rows[0]
        try:
            knowledge = agent.get("knowledge") or []
            context = await agent_context(gid(interaction), knowledge)
            answer = await ai_text(
                str(agent.get("instructions") or "") + "\n\nYou may answer general/random questions from your own knowledge. For Vreeobot facts, trust only supplied context; if missing, say so.",
                prompt + ("\n\n" + context if context else ""),
            )
            await interaction.followup.send(answer)
        except Exception as exc:
            await interaction.followup.send(f"AI Groq sementara tidak tersedia: {exc}", ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(AIGroup(bot))
    await bot.add_cog(AgentGroup(bot))
