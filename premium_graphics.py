from __future__ import annotations

import io
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

FONT_DIR = Path(__file__).resolve().parent / "assets" / "fonts"
W = 1600
TEXT = (241, 245, 249, 255)
MUTED = (154, 169, 185, 255)
CYAN = (73, 224, 214, 255)
VIOLET = (151, 112, 255, 255)
PINK = (244, 92, 169, 255)
NAVY = (7, 12, 25, 255)
PANEL = (12, 20, 37, 232)
PANEL2 = (18, 28, 48, 236)
LINE = (116, 139, 168, 85)
STROKE = 1


def font(size: int, bold: bool = False):
    names = ["Philosopher-BoldItalic.ttf", "Philosopher-Regular.ttf"] if bold else ["Philosopher-Regular.ttf", "Philosopher-BoldItalic.ttf"]
    for name in names:
        path = FONT_DIR / name
        if path.exists():
            return ImageFont.truetype(str(path), size)
    return ImageFont.load_default()


F_TITLE = font(62, True)
F_SUB = font(24, True)
F_SECTION = font(30, True)
F_HEAD = font(20, True)
F_BODY = font(24)
F_BODY_B = font(25, True)
F_SMALL = font(18)
F_BIG = font(42, True)
F_TINY = font(15, True)


def sharp(draw, xy, text, f, fill=TEXT):
    draw.text(xy, str(text), font=f, fill=fill, stroke_width=STROKE, stroke_fill=fill)


def fit(draw, text, f, width):
    text = str(text)
    if draw.textbbox((0, 0), text, font=f)[2] <= width:
        return text
    while text and draw.textbbox((0, 0), text + "…", font=f)[2] > width:
        text = text[:-1]
    return (text.rstrip() + "…") if text else "…"


def bg(height: int, accent=CYAN, second=VIOLET):
    im = Image.new("RGBA", (W, height), NAVY)
    d = ImageDraw.Draw(im, "RGBA")
    for y in range(height):
        t = y / max(1, height - 1)
        d.line((0, y, W, y), fill=(6 + int(5*t), 11 + int(8*t), 24 + int(12*t), 255))
    glow = Image.new("RGBA", (W, height), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow, "RGBA")
    gd.ellipse((-260, -260, 650, 700), fill=accent[:3] + (48,))
    gd.ellipse((1050, 120, 1860, 930), fill=second[:3] + (42,))
    gd.ellipse((420, height-360, 1250, height+300), fill=PINK[:3] + (18,))
    glow = glow.filter(ImageFilter.GaussianBlur(100))
    im = Image.alpha_composite(im, glow)
    d = ImageDraw.Draw(im, "RGBA")

    # abstract racing ribbon
    pts = []
    for i in range(240):
        t = i / 239 * 6.3
        pts.append((120 + i*5.6 + 80*math.sin(t), height*0.55 + 160*math.sin(t*1.25)))
    d.line(pts, fill=(220, 235, 248, 24), width=72, joint="curve")
    d.line(pts, fill=(3, 7, 15, 210), width=56, joint="curve")
    d.line(pts, fill=accent[:3] + (80,), width=2, joint="curve")

    for i in range(10):
        x = i * 190 - 250
        d.line((x, 0, x-420, height), fill=second[:3] + (16,), width=9)

    overlay = Image.new("RGBA", (W, height), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay, "RGBA")
    od.rounded_rectangle((54, 30, W-54, height-34), 30, fill=(3, 7, 16, 88), outline=(255,255,255,22), width=2)
    return Image.alpha_composite(im, overlay)


def header(draw, title, subtitle, accent=CYAN):
    sharp(draw, (82, 62), title, F_TITLE, TEXT)
    sharp(draw, (86, 139), subtitle, F_SUB, accent)
    draw.line((82, 184, W-82, 184), fill=LINE, width=2)
    draw.rectangle((82, 184, 330, 188), fill=accent)


def save(im):
    out = io.BytesIO()
    im.convert("RGB").save(out, "PNG", optimize=True)
    out.seek(0)
    return out


def round_label(value) -> str:
    try:
        return f"{int(float(value)):02d}"
    except (TypeError, ValueError):
        return str(value).strip()[:4] or "—"


def render_calendar(rounds, current=""):
    cols, card_w, card_h = 5, 278, 202
    rows = max(1, math.ceil(min(len(rounds), 25) / cols))
    h = 270 + rows * (card_h + 18) + 80
    im = bg(h, CYAN, VIOLET)
    d = ImageDraw.Draw(im, "RGBA")
    header(d, "SEASON RACE CALENDAR", "25-ROUND CHAMPIONSHIP SCHEDULE", CYAN)
    rounds = rounds[:25]
    for i in range(25):
        x = 82 + (i % cols) * (card_w + 18)
        y = 218 + (i // cols) * (card_h + 18)
        if i >= len(rounds):
            d.rounded_rectangle((x,y,x+card_w,y+card_h), 18, fill=(8,14,27,130), outline=(70,88,115,35), width=1)
            sharp(d,(x+22,y+24),"—",F_BIG,(75,92,115,150))
            continue
        r = rounds[i]
        active = str(r["round"]) == str(current)
        fill = (18, 37, 54, 245) if active else PANEL
        outline = CYAN if active else LINE
        d.rounded_rectangle((x,y,x+card_w,y+card_h),18,fill=fill,outline=outline,width=2)
        sharp(d,(x+20,y+18),f"ROUND {int(float(r['round'])):02d}",F_HEAD,CYAN if active else MUTED)
        sharp(d,(x+20,y+60),fit(d,r["circuit"],F_BODY_B,card_w-40),F_BODY_B,TEXT)
        sharp(d,(x+20,y+108),"GRAND PRIX",F_TINY,MUTED)
        if active:
            sharp(d,(x+20,y+138),"CURRENT ROUND",F_SMALL,PINK)
        else:
            sharp(d,(x+20,y+138),"CHAMPIONSHIP",F_SMALL,(112,130,153,255))
    sharp(d,(82,h-44),"VREEOBOT  •  RACE OPERATIONS  •  SEASON CALENDAR",F_TINY,MUTED)
    return save(im)


def render_race_center(current, nxt):
    h=930
    im=bg(h,PINK,CYAN)
    d=ImageDraw.Draw(im,"RGBA")
    header(d,"RACE WEEKEND CENTER","LIVE CHAMPIONSHIP OPERATIONS",PINK)
    cards=[("CURRENT ROUND",current),( "NEXT ROUND",nxt)]
    for i,(label,item) in enumerate(cards):
        x=82+i*735
        d.rounded_rectangle((x,235,x+690,735),26,fill=PANEL,outline=(244,92,169,80) if i==0 else (73,224,214,70),width=2)
        sharp(d,(x+34,270),label,F_HEAD,PINK if i==0 else CYAN)
        if item:
            sharp(d,(x+34,335),f"ROUND {int(float(item['round'])):02d}",F_BIG,TEXT)
            sharp(d,(x+34,410),fit(d,item["circuit"],F_TITLE,610),F_TITLE,TEXT)
            sharp(d,(x+36,505),"GRAND PRIX • CHAMPIONSHIP",F_SMALL,MUTED)
            d.line((x+34,570,x+650,570),fill=LINE,width=2)
            sharp(d,(x+34,606),"STATUS",F_TINY,MUTED)
            sharp(d,(x+34,638),"ON THE GRID" if i==0 else "UP NEXT",F_BODY_B,PINK if i==0 else CYAN)
        else:
            sharp(d,(x+34,360),"NO DATA",F_BIG,MUTED)
            sharp(d,(x+34,440),"Set the season calendar first.",F_BODY,MUTED)
    sharp(d,(82,820),"VREEOBOT  •  RACE CONTROL  •  LIVE FROM CALENDAR DATA",F_TINY,MUTED)
    return save(im)


def render_profile(member, dev, leaderboard=None):
    h=1100
    im=bg(h,VIOLET,CYAN)
    d=ImageDraw.Draw(im,"RGBA")
    name=member["name"] if member["category"].strip().lower()=="driver" else member["team"]
    subtitle="DRIVER PROFILE" if member["category"].strip().lower()=="driver" else "TEAM PROFILE"
    header(d,name.upper(),"VREEOBOT • "+subtitle,VIOLET)
    d.rounded_rectangle((82,225,1518,430),26,fill=PANEL,outline=(151,112,255,70),width=2)
    sharp(d,(118,260),"AVAILABLE",F_TINY,MUTED)
    unit="DDP" if member["category"].strip().lower()=="driver" else "TDP"
    sharp(d,(118,300),f"{dev['available_dp']:g} {unit}",F_BIG,VIOLET)
    sharp(d,(560,260),"DEV POINT",F_TINY,MUTED)
    sharp(d,(560,300),f"{dev['dev_point']:g}",F_BIG,TEXT)
    sharp(d,(900,260),"USED",F_TINY,MUTED)
    sharp(d,(900,300),f"{dev['used_dp']:g}",F_BIG,PINK)
    d.rounded_rectangle((82,465,1518,955),26,fill=PANEL,outline=LINE,width=2)
    if "skills" in dev:
        items=dev["skills"]
        sharp(d,(118,505),"DRIVER SKILLS",F_SECTION,VIOLET)
    else:
        items=dev["parts"]
        sharp(d,(118,505),"PREMIO CAR DEVELOPMENT",F_SECTION,VIOLET)
    for i,item in enumerate(items[:8]):
        col=i//4; row=i%4
        x=118+col*690; y=570+row*88
        sharp(d,(x,y),fit(d,item["name"],F_BODY,410),F_BODY,TEXT)
        sharp(d,(x+470,y),f"{item['initial']:g}",F_SMALL,MUTED)
        sharp(d,(x+555,y),f"→ {item['final']:g}",F_BODY_B,CYAN)
        d.line((x,y+43,x+620,y+43),fill=LINE,width=1)
    sharp(d,(82,1030),"VREEOBOT  •  DEVELOPMENT PROFILE",F_TINY,MUTED)
    return save(im)


def render_history(target, rows):
    h=1160
    im=bg(h,VIOLET,PINK)
    d=ImageDraw.Draw(im,"RGBA")
    header(d,"DEVELOPMENT HISTORY",fit(d,target.upper(),F_SUB,950),VIOLET)
    d.rounded_rectangle((82,225,1518,1010),26,fill=PANEL,outline=LINE,width=2)
    sharp(d,(120,265),"SEASON",F_HEAD,MUTED)
    sharp(d,(270,265),"PERIOD",F_HEAD,MUTED)
    sharp(d,(385,265),"ITEM",F_HEAD,MUTED)
    sharp(d,(1020,265),"CHANGE",F_HEAD,MUTED)
    sharp(d,(1225,265),"VALUE",F_HEAD,MUTED)
    for i,row in enumerate(rows[:12]):
        y=315+i*55
        if i%2==0: d.rectangle((102,y-7,1498,y+45),fill=PANEL2)
        sharp(d,(120,y),row["season"],F_SMALL,MUTED)
        sharp(d,(270,y),f"P{row['period']}",F_SMALL,VIOLET)
        sharp(d,(385,y),fit(d,row["item"],F_BODY,590),F_BODY,TEXT)
        sharp(d,(1020,y),f"+{row['amount']}",F_BODY_B,PINK)
        sharp(d,(1225,y),f"{row['before']} → {row['after']}",F_SMALL,CYAN)
    if not rows: sharp(d,(120,360),"Belum ada riwayat upgrade yang tercatat.",F_BODY,MUTED)
    sharp(d,(82,1080),"VREEOBOT  •  DEVELOPMENT LEDGER",F_TINY,MUTED)
    return save(im)


def render_hall(rows):
    h=1080
    im=bg(h,(244,190,58,255),VIOLET)
    d=ImageDraw.Draw(im,"RGBA")
    header(d,"HALL OF FAME","SEASON ARCHIVE • CHAMPIONSHIP RECORDS",(244,190,58,255))
    teams=[r for r in rows if r["type"]=="TEAM" and r["rank"]==1]
    drivers=[r for r in rows if r["type"]=="DRIVER" and r["rank"]==1]
    for x,title,data,accent in [(82,"TEAM CHAMPIONS",teams,(244,190,58,255)),(810,"DRIVER CHAMPIONS",drivers,CYAN)]:
        d.rounded_rectangle((x,225,x+708,900),26,fill=PANEL,outline=accent[:3]+(80,),width=2)
        sharp(d,(x+32,262),title,F_SECTION,accent)
        for i,row in enumerate(data[-7:][::-1]):
            y=335+i*76
            sharp(d,(x+32,y),f"S{row['season']}",F_HEAD,MUTED)
            label=row["team"] if row["type"]=="TEAM" else row["driver"]
            sharp(d,(x+150,y),fit(d,label,F_BODY_B,410),F_BODY_B,TEXT)
            sharp(d,(x+580,y),f"{row['total']:g}",F_SMALL,accent)
    if not teams and not drivers:
        sharp(d,(120,360),"Belum ada season yang diarsipkan.",F_BODY,MUTED)
    sharp(d,(82,1000),"VREEOBOT  •  ARCHIVE VAULT",F_TINY,MUTED)
    return save(im)


def render_control(cfg, calendar_count, history_count, audit_count):
    h=900
    im=bg(h,CYAN,PINK)
    d=ImageDraw.Draw(im,"RGBA")
    header(d,"FIA CONTROL CENTER","SEASON OPERATIONS • ADMIN VIEW",CYAN)
    cards=[
        ("SEASON",str(cfg["season"]),VIOLET),("BALANCING","OPEN" if cfg["open"] else "CLOSED",CYAN),
        ("PERIOD",str(cfg["period"]),PINK),("TEAM CAP",f"{cfg['team_cap']:g} TDP",VIOLET),
        ("DRIVER CAP",f"{cfg['driver_cap']:g} DDP",CYAN),("CALENDAR",f"{calendar_count} ROUNDS",PINK),
    ]
    for i,(label,value,accent) in enumerate(cards):
        x=82+(i%3)*495; y=225+(i//3)*260
        d.rounded_rectangle((x,y,x+455,y+220),24,fill=PANEL,outline=accent[:3]+(75,),width=2)
        sharp(d,(x+28,y+30),label,F_HEAD,MUTED)
        sharp(d,(x+28,y+82),value,F_BIG,accent)
    sharp(d,(82,760),f"HISTORY ENTRIES  {history_count}   •   AUDIT EVENTS  {audit_count}",F_SMALL,MUTED)
    return save(im)


def render_audit(rows):
    h=1220
    im=bg(h,PINK,VIOLET)
    d=ImageDraw.Draw(im,"RGBA")
    header(d,"DEVELOPMENT AUDIT","SECURITY & CHANGE TRACE",PINK)
    d.rounded_rectangle((82,225,1518,1070),26,fill=PANEL,outline=LINE,width=2)
    for i,row in enumerate(rows[:16]):
        y=270+i*48
        if i%2==0: d.rectangle((102,y-6,1498,y+38),fill=PANEL2)
        sharp(d,(120,y),row["timestamp"][5:16],F_TINY,MUTED)
        sharp(d,(290,y),fit(d,row["actor"],F_SMALL,230),F_SMALL,TEXT)
        sharp(d,(545,y),fit(d,row["target"],F_SMALL,270),F_SMALL,CYAN)
        sharp(d,(840,y),fit(d,row["action"],F_TINY,230),F_TINY,PINK)
        sharp(d,(1090,y),fit(d,row["details"],F_SMALL,380),F_SMALL,TEXT)
    if not rows: sharp(d,(120,360),"Belum ada event audit.",F_BODY,MUTED)
    sharp(d,(82,1150),"VREEOBOT  •  AUDIT TRAIL",F_TINY,MUTED)
    return save(im)
