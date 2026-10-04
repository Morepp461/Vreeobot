from __future__ import annotations
import asyncio, json, random, uuid
import discord
from discord import app_commands
from discord.ext import commands
import sheets

PRIZES={1:1000,2:2000,3:5000,4:10000,5:25000,6:50000,7:100000,8:250000,9:500000,10:1000000,11:2500000,12:5000000,13:10000000,14:25000000,15:50000000,16:100000000,17:250000000,18:500000000,19:750000000,20:1000000000}
CHECKPOINTS={5,10,15}
LABEL={"f1":"🏎️ F1","motogp":"🏍️ MotoGP","football":"⚽ Sepak Bola","lore":"📜 Lore"}
FACTS={
"f1":[("Lewis Hamilton","7","world drivers' championships","Michael Schumacher|Ayrton Senna|Alain Prost"),("Michael Schumacher","7","world drivers' championships","Lewis Hamilton|Sebastian Vettel|Alain Prost"),("Sebastian Vettel","4","world drivers' championships","Max Verstappen|Fernando Alonso|Alain Prost"),("Max Verstappen","4","world drivers' championships","Lewis Hamilton|Sebastian Vettel|Fernando Alonso"),("Alain Prost","4","world drivers' championships","Ayrton Senna|Niki Lauda|Nigel Mansell"),("Ayrton Senna","3","world drivers' championships","Alain Prost|Niki Lauda|Nelson Piquet"),("Juan Manuel Fangio","5","world drivers' championships","Jim Clark|Jackie Stewart|Alain Prost"),("Jackie Stewart","3","world drivers' championships","Ayrton Senna|Niki Lauda|Nigel Mansell"),("Niki Lauda","3","world drivers' championships","James Hunt|Alain Prost|Jackie Stewart"),("Fernando Alonso","2","world drivers' championships","Lewis Hamilton|Sebastian Vettel|Max Verstappen"),("Ferrari","most","constructors' championships","McLaren|Williams|Mercedes"),("McLaren","10","constructors' championships through 2025","Ferrari|Williams|Red Bull Racing"),("Williams","9","constructors' championships","Ferrari|McLaren|Mercedes"),("Mercedes","8 consecutive","constructors' championships from 2014 through 2021","Ferrari|McLaren|Red Bull Racing"),("Red Bull Racing","6","constructors' championships through 2025","Ferrari|Mercedes|Williams"),("Lando Norris","2025","F1 drivers' championship season","Oscar Piastri|Max Verstappen|Charles Leclerc"),("Oscar Piastri","7","F1 race wins in 2025","Lando Norris|George Russell|Charles Leclerc"),("1950","first","Formula One World Championship season","1949|1951|1952"),("24","number of Grands Prix in the 2025 season","F1 2025 season","20|22|26"),("Monaco","street circuit","Monaco Grand Prix","Monza|Silverstone|Suzuka"),("Monza","Italian Grand Prix","F1 circuit","Monaco|Silverstone|Suzuka"),("Silverstone","British Grand Prix","F1 circuit","Monaco|Monza|Suzuka"),("Suzuka","Japanese Grand Prix","F1 circuit","Monaco|Monza|Silverstone"),("Spa-Francorchamps","Belgian Grand Prix","F1 circuit","Monaco|Monza|Silverstone"),("Cadillac","2026","new F1 team season","2025|2027|2024")],
"motogp":[("Marc Marquez","7","MotoGP premier-class world championships","Valentino Rossi|Jorge Lorenzo|Casey Stoner"),("Valentino Rossi","7","MotoGP premier-class world championships","Marc Marquez|Jorge Lorenzo|Casey Stoner"),("Jorge Lorenzo","3","MotoGP premier-class world championships","Marc Marquez|Valentino Rossi|Casey Stoner"),("Casey Stoner","2","MotoGP premier-class world championships","Dani Pedrosa|Jorge Lorenzo|Valentino Rossi"),("Francesco Bagnaia","2","MotoGP premier-class world championships through 2025","Marc Marquez|Valentino Rossi|Jorge Lorenzo"),("Fabio Quartararo","1","MotoGP premier-class world championship","Joan Mir|Francesco Bagnaia|Jorge Lorenzo"),("Joan Mir","1","MotoGP premier-class world championship","Fabio Quartararo|Francesco Bagnaia|Marc Marquez"),("Nicky Hayden","1","MotoGP premier-class world championship","Colin Edwards|Casey Stoner|Valentino Rossi"),("Kenny Roberts","1","500cc premier-class world championship","Wayne Rainey|Kevin Schwantz|Freddie Spencer"),("Freddie Spencer","2","500cc premier-class world championships","Kenny Roberts|Wayne Rainey|Eddie Lawson"),("Wayne Rainey","3","500cc premier-class world championships","Kenny Roberts|Freddie Spencer|Kevin Schwantz"),("Kevin Schwantz","1","500cc premier-class world championship","Wayne Rainey|Kenny Roberts|Eddie Lawson"),("Eddie Lawson","4","500cc premier-class world championships","Wayne Rainey|Freddie Spencer|Kevin Schwantz"),("Giacomo Agostini","8","500cc premier-class world championships","Valentino Rossi|Marc Marquez|Mike Hailwood"),("Mike Hailwood","4","500cc premier-class world championships","Giacomo Agostini|Phil Read|Valentino Rossi"),("Ducati","2022","first MotoGP riders' championship year with Bagnaia","2020|2021|2023"),("Yamaha","2004","year Valentino Rossi won his first title with Yamaha","2003|2005|2006"),("Suzuki","2020","year Joan Mir won the MotoGP title","2019|2021|2022"),("Mugello","Italy","MotoGP circuit","Jerez|Assen|Sepang"),("Assen","Netherlands","MotoGP circuit","Mugello|Jerez|Sepang"),("Sepang","Malaysia","MotoGP circuit","Assen|Mugello|Jerez"),("Mandalika","Indonesia","MotoGP circuit","Sepang|Assen|Mugello"),("Motegi","Japan","MotoGP circuit","Mandalika|Sepang|Jerez"),("1949","year the motorcycle World Championship was formed","World Championship history","1947|1948|1950"),("Circuit of the Americas","Austin, Texas","MotoGP circuit","Jerez|Mugello|Sepang")],
"football":[("Brazil","5","FIFA World Cup titles","Germany|Italy|Argentina"),("Germany","4","FIFA World Cup titles","Brazil|Italy|Argentina"),("Italy","4","FIFA World Cup titles","Brazil|Germany|Argentina"),("Argentina","3","FIFA World Cup titles","Brazil|Germany|France"),("France","2","FIFA World Cup titles","Brazil|Argentina|Spain"),("Uruguay","2","FIFA World Cup titles","Brazil|Argentina|Germany"),("Spain","1","FIFA World Cup title","Brazil|France|Argentina"),("England","1","FIFA World Cup title","France|Spain|Germany"),("Lionel Messi","2022","FIFA World Cup won with Argentina","2014|2018|2026"),("Pele","3","FIFA World Cup titles as a player","2|4|5"),("Diego Maradona","1986","FIFA World Cup won with Argentina","1978|1982|1990"),("Zinedine Zidane","1998","FIFA World Cup won with France","1994|2002|2006"),("Ronaldo Nazario","2002","FIFA World Cup won with Brazil","1998|2006|2010"),("Just Fontaine","13","goals at the 1958 FIFA World Cup","9|11|15"),("1930","first","FIFA World Cup tournament","1926|1934|1938"),("1958","Brazil's first","FIFA World Cup title","1950|1954|1962"),("1970","Brazil's third","FIFA World Cup title","1966|1974|1978"),("2014","Germany's fourth","FIFA World Cup title","2010|2018|2022"),("2022","Argentina's third","FIFA World Cup title","2018|2020|2024"),("90 minutes","standard regulation time","football match excluding added time","60 minutes|80 minutes|120 minutes"),("11","players per team at kickoff","football match","9|10|12"),("red card","player dismissal","football disciplinary cards","yellow card|blue card|green card"),("yellow card","caution","football disciplinary cards","red card|blue card|white card"),("penalty kick","restart for certain fouls inside the defending penalty area","football restarts","corner kick|throw-in|goal kick"),("offside","attacking-position rule","football laws","handball|advantage|corner kick")]}

SOURCE={"f1":"https://www.formula1.com/","motogp":"https://www.motogp.com/","football":"https://www.fifa.com/"}
def gid(i): return str(i.guild_id)
def opts(a,d): return [a]+d.split("|")[:3]
def seed_rows(cat):
    ts=["Dalam konteks {c}, apa jawaban yang tepat untuk {e}?","Berapa nilai yang terkait dengan {e} untuk {c}?","Fakta {a} pada topik {c} merujuk kepada siapa/apa?","Pasangan fakta mana yang benar untuk {c}?","Manakah pernyataan yang tepat tentang {e} dalam {c}?","Jika topiknya {c}, fakta mana yang cocok dengan {e}?","Siapa/apa yang memiliki fakta {a} dalam {c}?","Manakah pasangan yang sesuai dengan topik {c}?"]
    out=[]
    for e,a,c,d in FACTS[cat]:
        for n,t in enumerate(ts):
            oo=opts(a,d)
            if n in (2,6): oo=[e]+d.split("|")[:3]
            if n in (3,7): oo=[f"{e} — {a}"]+[f"{x} — {a}" for x in d.split("|")[:3]]
            correct_text=oo[0]
            random.shuffle(oo)
            out.append({"category":cat,"level":1,"question":t.format(e=e,a=a,c=c),"options":oo,"correct_index":oo.index(correct_text),"explanation":f"Jawaban benar: {e} / {a}, sesuai konteks {c}.","source_url":SOURCE[cat],"enabled":True})
    random.Random({"f1":1,"motogp":2,"football":3}[cat]).shuffle(out)
    for n,r in enumerate(out): r["level"]=n//10+1
    return out
async def sbget(t,q):
    r=await asyncio.to_thread(sheets.supabase_select,t,q); return r if isinstance(r,list) else []
async def sbup(t,rows,key): return bool(await asyncio.to_thread(sheets.supabase_upsert,t,rows,key))
async def ensure_seed():
    # Sports require 10 enabled questions per level. Lore has no minimum count and
    # is intentionally allowed to be a small, server-specific pool.
    for cat in ("f1","motogp","football"):
        rows=await sbget("millionaire_questions",f"?category=eq.{cat}&guild_id=is.null&enabled=eq.true&select=id,level&limit=1000")
        counts={n:0 for n in range(1,21)}
        for row in rows:
            try:
                level=int(row.get("level",0))
            except (TypeError,ValueError):
                continue
            if 1 <= level <= 20:
                counts[level]+=1
        missing={level:10-count for level,count in counts.items() if count<10}
        if missing:
            candidates=seed_rows(cat)
            additions=[]
            by_level={n:[] for n in range(1,21)}
            for row in candidates:
                by_level[row["level"]].append(row)
            for level,need in missing.items():
                additions.extend(by_level[level][:need])
            if additions:
                ok=await sbup("millionaire_questions",additions,"id")
                print(f"MILLIONAIRE SEED {cat}: added={len(additions)} upsert_ok={ok}")
                if not ok:
                    raise RuntimeError(f"Millionaire seed write failed for {cat}")
            rows=await sbget("millionaire_questions",f"?category=eq.{cat}&guild_id=is.null&enabled=eq.true&select=id,level&limit=1000")
            counts={n:0 for n in range(1,21)}
            for row in rows:
                try:
                    level=int(row.get("level",0))
                except (TypeError,ValueError):
                    continue
                if 1 <= level <= 20:
                    counts[level]+=1
        bad=[level for level,count in counts.items() if count<10]
        if bad:
            raise RuntimeError(f"Millionaire question bank incomplete for {cat}; levels below 10: {bad}")
    lore=await sbget("millionaire_questions","?category=eq.lore&enabled=eq.true&select=id&limit=1")
    if not lore:
        raise RuntimeError("Millionaire lore question bank is empty")

class QSelect(discord.ui.Select):
    def __init__(self,v,hidden):
        self.v=v
        super().__init__(placeholder="Pilih jawaban...",options=[discord.SelectOption(label=f"{chr(65+i)}. {str(x)[:95]}",value=str(i)) for i,x in enumerate(v.q["options"]) if i not in hidden],custom_id=f"vreeo:mil:q:{v.run['id']}")
    async def callback(self,i): await self.v.answer(i,int(self.values[0]))
class MilView(discord.ui.View):
    def __init__(self,cog,run,q,hidden=None):
        super().__init__(timeout=600); self.cog=cog; self.run=run; self.q=q; self.hidden=hidden or set(); self.done=False
        self.add_item(QSelect(self,self.hidden))
        lives=self.run.get("lifelines") or {}
        for label,key in [("50:50","fifty_fifty"),("💡 Saran","hint"),("🔄 Ganti Soal","switch")]:
            button=Life(self,label,key); button.disabled=not bool(lives.get(key)); self.add_item(button)
    async def on_timeout(self):
        async with self.cog.lock_for(self.run["id"]):
            if self.done:return
            self.done=True
            r=await self.cog.run(self.run["id"])
            if r and r.get("status")=="active":
                cp=int(r.get("checkpoint_level") or 0)
                await self.cog.finish(r,"abandoned",int(r.get("current_level") or 1),PRIZES.get(cp,0),cp)
    async def interaction_check(self,i):
        if str(i.user.id)!=str(self.run["user_id"]): await i.response.send_message("Ini game orang lain. Jangan nyontek.",ephemeral=True); return False
        return True
    async def answer(self,i,idx):
        lock=self.cog.lock_for(self.run["id"])
        await lock.acquire()
        try:
            if self.done:return
            self.done=True
            l=int(self.run["current_level"]); c=int(self.q["correct_index"])
            if idx==c:
                if l==20:
                    await self.cog.finish(self.run,"won",20,PRIZES[20],15)
                    await i.response.edit_message(embed=self.cog.result(self.q,True,PRIZES[20],20),view=None)
                    return
                cp=l if l in CHECKPOINTS else int(self.run["checkpoint_level"])
                await self.cog.move(self.run,l+1,PRIZES[l],cp)
                nr=await self.cog.run(self.run["id"]); nq=await self.cog.pick(nr)
                if not nq:
                    await self.cog.finish(nr,"abandoned",l,PRIZES[l],cp)
                    await i.response.edit_message(embed=self.cog.result(self.q,True,PRIZES[l],l),view=None)
                    return
                await self.cog.show(i,nr,nq)
            else:
                cp=int(self.run["checkpoint_level"]); p=PRIZES.get(cp,0)
                await self.cog.finish(self.run,"lost",l,p,cp)
                await i.response.edit_message(embed=self.cog.result(self.q,False,p,l),view=None)
        finally:
            lock.release()

class Life(discord.ui.Button):
    def __init__(self,v,label,key):
        self.v=v; self.key=key; super().__init__(label=label,style=discord.ButtonStyle.secondary,custom_id=f"vreeo:mil:{key}:{v.run['id']}")
    async def callback(self,i):
        lock=self.v.cog.lock_for(self.v.run["id"])
        await lock.acquire()
        try:
            if self.v.done:return
            lives=self.v.run.get("lifelines") or {}
            if not lives.get(self.key):
                await i.response.send_message("Bantuan ini sudah dipakai.",ephemeral=True)
                return
            lives=dict(lives); lives[self.key]=False
            await self.v.cog.setlife(self.v.run["id"],lives); self.v.run["lifelines"]=lives
            if self.key=="fifty_fifty":
                c=int(self.v.q["correct_index"]); w=[x for x in range(len(self.v.q["options"])) if x!=c]
                h=set(random.sample(w,min(2,len(w))))
                await i.response.edit_message(view=MilView(self.v.cog,self.v.run,self.v.q,h)); return
            if self.key=="switch":
                nq=await self.v.cog.pick(self.v.run,True)
                if not nq:
                    lives[self.key]=True
                    await self.v.cog.setlife(self.v.run["id"],lives); self.v.run["lifelines"]=lives
                    await i.response.send_message("Belum ada soal pengganti.",ephemeral=True); return
                await self.v.cog.show(i,self.v.run,nq); return
            c=self.v.q["options"][int(self.v.q["correct_index"])]
            await i.response.send_message(f"💡 Saran: fokus pada kata kunci utama. Opsi yang paling spesifik terhadap konteks adalah {c[:60]}.",ephemeral=True)
        finally:
            lock.release()


class MillionaireModeSelect(discord.ui.Select):
    def __init__(self,cog):
        self.cog=cog
        super().__init__(placeholder="Pilih mode Millionaire...",options=[discord.SelectOption(label="Campuran",value="mixed",description="F1 + MotoGP + sepak bola + Lore random (tanpa minimum)"),discord.SelectOption(label="F1",value="f1",description="Khusus F1"),discord.SelectOption(label="MotoGP",value="motogp",description="Khusus MotoGP"),discord.SelectOption(label="Sepak Bola",value="football",description="Khusus sepak bola")],custom_id="vreeo:mil:mode")
    async def callback(self,interaction):
        await self.cog.start_run(interaction,self.values[0],True)

class MillionaireModeView(discord.ui.View):
    def __init__(self,cog):
        super().__init__(timeout=180); self.add_item(MillionaireModeSelect(cog))

class Millionaire(commands.GroupCog,name="millionaire"):
    def __init__(self,bot):
        self.bot=bot
        self._locks={}
        super().__init__()

    def lock_for(self,rid):
        return self._locks.setdefault(str(rid),asyncio.Lock())

    async def cog_load(self):
        await ensure_seed()
        # Discord views are not persistent across a process restart. Any old
        # active run therefore cannot be resumed safely and must be settled.
        active=await sbget("millionaire_runs","?status=eq.active&select=id,current_level,checkpoint_level&limit=1000")
        for r in active:
            cp=int(r.get("checkpoint_level") or 0)
            await self.finish(r,"abandoned",int(r.get("current_level") or 1),PRIZES.get(cp,0),cp)
        print("MILLIONAIRE QUESTION BANK READY")
    async def run(self,rid):
        x=await sbget("millionaire_runs",f"?id=eq.{rid}&limit=1"); return x[0] if x else None
    async def active(self,g,u):
        x=await sbget("millionaire_runs",f"?guild_id=eq.{g}&user_id=eq.{u}&status=eq.active&limit=1"); return x[0] if x else None
    async def pick(self,r,exclude=False):
        l=int(r["current_level"]); used=r.get("used_question_ids") or []
        if isinstance(used,str):
            try: used=json.loads(used)
            except: used=[]
        if exclude and r.get("current_question_id"): used=list(used)+[str(r["current_question_id"])]
        plan=r.get("category_plan") or []
        if isinstance(plan,str):
            try: plan=json.loads(plan)
            except: plan=[]
        cats=[plan[l-1]] if r["mode"]=="mixed" and len(plan)>=l else ([r["mode"]] if r["mode"]!="mixed" else ["f1","motogp","football","lore"])
        for cat in cats:
            if cat=="lore":
                gf=f"&guild_id=eq.{r['guild_id']}"
            else:
                gf=f"&or=(guild_id.is.null,guild_id.eq.{r['guild_id']})"
            level_filter="" if cat=="lore" else f"&level=eq.{l}"
            rows=await sbget("millionaire_questions",f"?category=eq.{cat}{level_filter}&enabled=eq.true{gf}&select=*")
            history=await sbget("millionaire_question_history",f"?guild_id=eq.{r['guild_id']}&user_id=eq.{r['user_id']}&level=eq.{l}&select=question_id&limit=1000")
            seen={str(x.get("question_id")) for x in history}
            blocked={str(y) for y in used}
            rows=[x for x in rows if str(x["id"]) not in seen and str(x["id"]) not in blocked]
            if rows:return random.choice(rows)
            rows=[x for x in rows if str(x["id"]) not in blocked]
            if rows:return random.choice(rows)
        return None
    async def show(self,i,r,q):
        await self.setq(r["id"],q["id"]); r=await self.run(r["id"]) or r; await i.response.edit_message(embed=self.embed(r,q),view=MilView(self,r,q))
    async def setq(self,rid,qid):
        r=await self.run(rid)
        if r:
            used=r.get("used_question_ids") or []
            if isinstance(used,str):
                try: used=json.loads(used)
                except: used=[]
            if qid not in used: used.append(qid)
            r["current_question_id"]=qid; r["used_question_ids"]=used
            await sbup("millionaire_runs",[r],"id")
            await sbup("millionaire_question_history",[{"guild_id":str(r["guild_id"]),"user_id":str(r["user_id"]),"level":int(r["current_level"]),"question_id":str(qid)}],"guild_id,user_id,level,question_id")
    async def move(self,r,l,p,cp):
        r=await self.run(r["id"]);r["current_level"]=l;r["current_prize"]=p;r["checkpoint_level"]=cp;await sbup("millionaire_runs",[r],"id")
    async def setlife(self,rid,l):
        r=await self.run(rid);r["lifelines"]=l;await sbup("millionaire_runs",[r],"id")
    async def finish(self,r,status,l,p,cp):
        r=await self.run(r["id"]);r.update(status=status,current_level=l,current_prize=p,checkpoint_level=cp);await sbup("millionaire_runs",[r],"id")
    def embed(self,r,q):
        l=int(r["current_level"]);return discord.Embed(title=f"💰 Be a Millionaire • Level {l}/20",description=f"**Hadiah:** Rp{PRIZES[l]:,}".replace(",",".")+f"\n\n{q['question']}").set_footer(text=f"Checkpoint: {r.get('checkpoint_level',0)} • {LABEL.get(q['category'],q['category'])}")
    def result(self,q,ok,p,l):
        if ok and l==20:return discord.Embed(title="🏆 Rp1.000.000.000!",description="Semua 20 level berhasil dilewati.")
        if ok:return discord.Embed(title="✅ Benar!",description=f"Naik ke level berikutnya. Hadiah saat ini Rp{p:,}.".replace(",","."))
        return discord.Embed(title="❌ Jawaban salah",description=f"**Jawaban benar:** {q['options'][int(q['correct_index'])]}\n**Hadiah akhir:** Rp{p:,}\n\n{q.get('explanation','')}".replace(",","."))
    async def start_run(self,i,mode,from_fun=False):
        try:
            await ensure_seed()
        except Exception:
            await i.response.send_message("Bank soal Millionaire belum siap. Game dibatalkan.",ephemeral=True)
            return
        g=gid(i); u=str(i.user.id)
        if await self.active(g,u):
            await i.response.send_message("Kamu masih punya game Millionaire aktif.",ephemeral=True); return
        plan=["lore","lore","f1","motogp","football"]+random.choices(["f1","motogp","football","lore"],k=15) if mode=="mixed" else [mode]*20
        random.shuffle(plan)
        r={"guild_id":g,"user_id":u,"mode":mode,"current_level":1,"checkpoint_level":0,"current_prize":0,"status":"active","lifelines":{"fifty_fifty":True,"hint":True,"switch":True},"used_question_ids":[],"category_plan":plan}
        if not await sbup("millionaire_runs",[r],"id"):
            await i.response.send_message("Gagal membuat game.",ephemeral=True); return
        r=await self.active(g,u); q=await self.pick(r)
        if not q:
            await self.finish(r,"abandoned",1,0,0)
            await i.response.send_message("Bank soal belum memenuhi kebutuhan game ini.",ephemeral=True); return
        await self.setq(r["id"],q["id"])
        if from_fun: await i.response.edit_message(embed=self.embed(r,q),view=MilView(self,r,q))
        else: await i.response.send_message(embed=self.embed(r,q),view=MilView(self,r,q))

    @app_commands.command(name="play",description="Mulai Be a Millionaire")
    @app_commands.choices(mode=[app_commands.Choice(name="Campuran",value="mixed"),app_commands.Choice(name="F1",value="f1"),app_commands.Choice(name="MotoGP",value="motogp"),app_commands.Choice(name="Sepak Bola",value="football")])
    async def play(self,i,mode: app_commands.Choice[str]):
        await self.start_run(i,mode.value,False)
    @app_commands.command(name="leaderboard",description="Leaderboard Be a Millionaire")
    async def leaderboard(self,i):
        rows=await sbget("millionaire_runs",f"?guild_id=eq.{gid(i)}&status=eq.won&select=user_id,current_level,current_prize&order=current_prize.desc,current_level.desc&limit=10")
        if not rows:await i.response.send_message("Belum ada pemenang.");return
        await i.response.send_message(embed=discord.Embed(title="🏆 Be a Millionaire Leaderboard",description="\n".join(f"**{n}.** <@{r['user_id']}> • Level {r['current_level']} • Rp{int(r['current_prize']):,}".replace(",",".") for n,r in enumerate(rows,1))))
    @app_commands.command(name="stats",description="Statistik Millionaire kamu")
    async def stats(self,i):
        rows=await sbget("millionaire_runs",f"?guild_id=eq.{gid(i)}&user_id=eq.{i.user.id}&select=status,current_level,current_prize")
        if not rows:await i.response.send_message("Belum ada statistik.",ephemeral=True);return
        await i.response.send_message(f"🏆 Stats\nGame: {len(rows)}\nMenang: {sum(x.get('status')=='won' for x in rows)}\nLevel tertinggi: {max(int(x['current_level']) for x in rows)}\nHadiah tertinggi: Rp{max(int(x['current_prize']) for x in rows):,}".replace(",","."),ephemeral=True)
    @app_commands.command(name="question-add",description="Admin: tambah pertanyaan")
    @app_commands.checks.has_permissions(manage_guild=True)
    @app_commands.choices(category=[app_commands.Choice(name="F1",value="f1"),app_commands.Choice(name="MotoGP",value="motogp"),app_commands.Choice(name="Sepak Bola",value="football"),app_commands.Choice(name="Lore",value="lore")])
    async def question_add(self,i,category,level:app_commands.Range[int,1,20],question:str,option_a:str,option_b:str,option_c:str,option_d:str,correct:app_commands.Range[int,1,4],explanation:str="",source_url:str=""):
        oo=[option_a.strip(),option_b.strip(),option_c.strip(),option_d.strip()]
        if any(not x for x in oo) or len({x.casefold() for x in oo})<4:await i.response.send_message("4 opsi wajib terisi dan harus berbeda.",ephemeral=True);return
        if not 5 <= len(question.strip()) <= 500:
            await i.response.send_message("Pertanyaan harus 5-500 karakter.",ephemeral=True); return
        # Admin-created questions are server-scoped. The built-in sports bank
        # remains global and protected from one server changing another server's data.
        question_guild=gid(i)
        r={"guild_id":question_guild,"category":category.value,"level":level,"question":question.strip(),"options":oo,"correct_index":correct-1,"explanation":explanation.strip(),"source_url":source_url.strip() or None,"enabled":True,"created_by":str(i.user.id),"updated_by":str(i.user.id)}
        await i.response.send_message("Pertanyaan ditambahkan." if await sbup("millionaire_questions",[r],"id") else "Gagal menambah.",ephemeral=True)
    @app_commands.command(name="question-edit",description="Admin: edit pertanyaan")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def question_edit(self,i,question_id:str,question:str="",option_a:str="",option_b:str="",option_c:str="",option_d:str="",correct:int=0,explanation:str="",source_url:str=""):
        try:
            qid=str(uuid.UUID(question_id.strip()))
        except ValueError:
            await i.response.send_message("ID pertanyaan harus UUID yang valid.",ephemeral=True); return
        rows=await sbget("millionaire_questions",f"?id=eq.{qid}&limit=1")
        if not rows:await i.response.send_message("ID pertanyaan tidak ditemukan.",ephemeral=True);return
        r=rows[0]
        if not r.get("guild_id") or str(r["guild_id"])!=gid(i):
            await i.response.send_message("Soal global bawaan tidak bisa diedit dari admin server. Edit hanya soal buatan server ini.",ephemeral=True); return
        if question:r["question"]=question.strip()
        if any((option_a,option_b,option_c,option_d)):
            oo=r["options"];v=[option_a,option_b,option_c,option_d];oo=[v[n].strip() or oo[n] for n in range(4)]
            if any(not x for x in oo) or len({x.casefold() for x in oo})<4:await i.response.send_message("Opsi harus terisi dan berbeda.",ephemeral=True);return
            r["options"]=oo
        if correct:
            if correct not in (1,2,3,4):await i.response.send_message("Jawaban benar harus angka 1-4.",ephemeral=True);return
            r["correct_index"]=correct-1
        if explanation is not None:r["explanation"]=explanation.strip()
        if source_url is not None:r["source_url"]=source_url.strip() or None
        r["updated_by"]=str(i.user.id)
        await i.response.send_message("Pertanyaan di-update." if await sbup("millionaire_questions",[r],"id") else "Gagal update.",ephemeral=True)
    @app_commands.command(name="question-delete",description="Admin: hapus pertanyaan")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def question_delete(self,i,question_id:str):
        try:
            qid=str(uuid.UUID(question_id.strip()))
        except ValueError:
            await i.response.send_message("ID pertanyaan harus UUID yang valid.",ephemeral=True); return
        rows=await sbget("millionaire_questions",f"?id=eq.{qid}&limit=1")
        if not rows:await i.response.send_message("ID pertanyaan tidak ditemukan.",ephemeral=True);return
        if not rows[0].get("guild_id") or str(rows[0]["guild_id"])!=gid(i):
            await i.response.send_message("Soal global bawaan tidak bisa dihapus dari admin server. Hapus hanya soal buatan server ini.",ephemeral=True); return
        ok=await asyncio.to_thread(sheets.supabase_delete,"millionaire_questions",f"?id=eq.{qid}")
        await i.response.send_message("Pertanyaan dihapus." if ok else "Gagal menghapus.",ephemeral=True)
    @app_commands.command(name="question-list",description="Admin: jumlah soal per level")
    @app_commands.checks.has_permissions(manage_guild=True)
    @app_commands.choices(category=[app_commands.Choice(name="F1",value="f1"),app_commands.Choice(name="MotoGP",value="motogp"),app_commands.Choice(name="Sepak Bola",value="football"),app_commands.Choice(name="Lore",value="lore")])
    async def question_list(self,i,category):
        gf=f"&guild_id=eq.{gid(i)}" if category.value=="lore" else f"&or=(guild_id.is.null,guild_id.eq.{gid(i)})";rows=await sbget("millionaire_questions",f"?category=eq.{category.value}{gf}&select=level,id&order=level,id&limit=1000");c={x:0 for x in range(1,21)}
        for r in rows:c[int(r["level"])]+=1
        await i.response.send_message(f"📚 {LABEL[category.value]}\n"+" • ".join(f"{x:02d}:{c[x]}" for x in range(1,21)),ephemeral=True)
async def setup(bot):await bot.add_cog(Millionaire(bot))
