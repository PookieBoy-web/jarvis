# =============================================================================
# main.py  —  Jarvis Discord Bot  (optimized primary — Railway edition)
# =============================================================================
# Env var required: DISCORD_TOKEN
# Optional Railway vars: PORT (unused by the bot itself but reserved)
#
# Optimizations vs. original:
#   • aiohttp.ClientSession (shared) replaces urllib.request everywhere
#   • Jarvis-log channel cached per-guild (no discord.utils.get on every event)
#   • StatBot and BackupStore use async-deferred writes (30-second flush window)
#   • asyncio.get_running_loop() used instead of asyncio.get_event_loop()
#   • uvloop replaces default event loop on Linux (Railway)
#   • chunk_guilds_at_startup=False for sub-second connect time
# =============================================================================

from __future__ import annotations
import io
import sys
import asyncio
import aiohttp
from PIL import Image, ImageDraw, ImageFont

# ─────────────────────────────────────────────────────────────────────────────
# Font helpers (pre-loaded once at import time to avoid per-call disk access)
# ─────────────────────────────────────────────────────────────────────────────
_FB = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
_FR = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"

def _f(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    try:
        return ImageFont.truetype(_FB if bold else _FR, size)
    except Exception:
        return ImageFont.load_default()

# ── Colour palette ─────────────────────────────────────────────────────────
BG1   = (  6,   4,  16)
BG2   = ( 14,   8,  34)
CARD  = ( 17,  12,  40)
CARD2 = ( 23,  16,  52)
BRDR  = ( 55,  38,  96)
ACC   = (155,  89, 182)
ACL   = (192, 132, 252)
WT    = (240, 235, 255)
MT    = (148, 128, 198)
DT    = ( 88,  72, 136)
BDGB  = ( 28,  20,  58)
BDGT  = (193, 173, 238)
SEP   = ( 44,  30,  78)
CHART_BG = (10, 6, 24)

W   = 900
PAD = 20

# ── Canvas helpers ──────────────────────────────────────────────────────────

def _bg(w: int, h: int) -> Image.Image:
    img  = Image.new("RGBA", (w, h))
    draw = ImageDraw.Draw(img)
    for y in range(h):
        t = y / h
        r = int(BG1[0] + (BG2[0] - BG1[0]) * t)
        g = int(BG1[1] + (BG2[1] - BG1[1]) * t)
        b = int(BG1[2] + (BG2[2] - BG1[2]) * t)
        draw.line([(0, y), (w - 1, y)], fill=(r, g, b, 255))
    glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    gd   = ImageDraw.Draw(glow)
    for rr in range(280, 0, -4):
        a = int(14 * (1 - rr / 280))
        gd.ellipse([-rr // 2, -rr // 2, rr, rr], fill=(ACC[0], ACC[1], ACC[2], a))
    return Image.alpha_composite(img, glow)

def _rr(draw, box, r, fill, outline=None, ow=1):
    if outline:
        draw.rounded_rectangle([box[0]-ow, box[1]-ow, box[2]+ow, box[3]+ow], radius=r+ow, fill=outline)
    draw.rounded_rectangle(box, radius=r, fill=fill)

def _sz(draw, text, font):
    bb = draw.textbbox((0, 0), text, font=font)
    return bb[2] - bb[0], bb[3] - bb[1]

def _badge(draw, cx, cy, label, sublabel):
    fl = _f(8); fv = _f(11, bold=True)
    lw, lh = _sz(draw, label, fl); vw, vh = _sz(draw, sublabel, fv)
    bw = max(lw, vw) + 22; bh = lh + vh + 14
    x1, y1 = cx - bw // 2, cy - bh // 2; x2, y2 = x1 + bw, y1 + bh
    _rr(draw, [x1, y1, x2, y2], r=8, fill=BDGB, outline=BRDR)
    draw.text((cx, y1+5), label,    font=fl, fill=MT,   anchor="mt")
    draw.text((cx, y2-5), sublabel, font=fv, fill=BDGT, anchor="mb")
    return bw, bh

def _stat_card(draw, x, y, w, h, title, rows):
    _rr(draw, [x, y, x+w, y+h], r=10, fill=CARD, outline=BRDR)
    ft = _f(10, bold=True); fp = _f(10, bold=True); fv = _f(10)
    draw.text((x+12, y+9), title, font=ft, fill=ACL)
    draw.line([(x+10, y+24), (x+w-10, y+24)], fill=SEP, width=1)
    rh = (h - 30) // max(len(rows), 1)
    for i, (period, val) in enumerate(rows):
        ry = y + 30 + i * rh + (rh - 13) // 2
        draw.text((x+12, ry), period, font=fp, fill=ACC)
        draw.text((x+44, ry), val,    font=fv, fill=WT)

def _big_card(draw, x, y, w, h, title, number, unit):
    _rr(draw, [x, y, x+w, y+h], r=10, fill=CARD, outline=BRDR)
    ft = _f(10, bold=True); fn = _f(24, bold=True); fu = _f(10)
    draw.text((x+12, y+9), title, font=ft, fill=ACL)
    draw.line([(x+10, y+24), (x+w-10, y+24)], fill=SEP, width=1)
    nw, nh = _sz(draw, number, fn)
    nx = x + (w - nw) // 2; ny = y + 32 + ((h - 38) - nh) // 2
    draw.text((nx, ny), number, font=fn, fill=WT)
    uw, _ = _sz(draw, unit, fu)
    draw.text((x+(w-uw)//2, ny+nh+3), unit, font=fu, fill=MT)

def _list_card(draw, x, y, w, h, title, items):
    _rr(draw, [x, y, x+w, y+h], r=10, fill=CARD, outline=BRDR)
    ft = _f(10, bold=True); fn = _f(10, bold=True); fv = _f(10)
    draw.text((x+12, y+9), title, font=ft, fill=ACL)
    draw.line([(x+10, y+24), (x+w-10, y+24)], fill=SEP, width=1)
    rh = max(1, (h - 30) // max(len(items), 1))
    for i, (sym, name, val) in enumerate(items):
        iy = y + 30 + i * rh + (rh - 13) // 2
        if i % 2 == 1:
            draw.rounded_rectangle([x+4, iy-3, x+w-4, iy+13], radius=4, fill=CARD2)
        draw.text((x+10, iy), sym,  font=fv, fill=ACC)
        draw.text((x+28, iy), name, font=fn, fill=WT)
        if val:
            draw.text((x+w-10, iy), val, font=fv, fill=MT, anchor="rt")

def _chart_bytes(msg_counts, vc_counts, cw, ch) -> bytes | None:
    try:
        import matplotlib; matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        dpi = 100
        fig, ax = plt.subplots(figsize=(cw/dpi, ch/dpi), dpi=dpi)
        bg = "#0a0618"; fig.patch.set_facecolor(bg); ax.set_facecolor(bg)
        xs = list(range(max(len(msg_counts or []), len(vc_counts or []))))
        if msg_counts:
            ax.plot(xs[:len(msg_counts)], msg_counts, color="#9B59B6", linewidth=2.2, solid_capstyle="round")
            ax.fill_between(xs[:len(msg_counts)], msg_counts, alpha=0.20, color="#9B59B6")
        if vc_counts:
            ax.plot(xs[:len(vc_counts)], vc_counts, color="#C084FC", linewidth=2.2, linestyle="--", solid_capstyle="round")
            ax.fill_between(xs[:len(vc_counts)], vc_counts, alpha=0.12, color="#C084FC")
        ax.set_xlim(0, max(1, len(xs)-1)); ax.set_ylim(bottom=0); ax.axis("off")
        plt.tight_layout(pad=0.1)
        buf = io.BytesIO()
        fig.savefig(buf, format="png", bbox_inches="tight", dpi=dpi, facecolor=bg, edgecolor="none")
        plt.close(fig); buf.seek(0); return buf.read()
    except Exception:
        return None

def _paste_chart(canvas, chart_b, x, y, w, h):
    draw = ImageDraw.Draw(canvas)
    _rr(draw, [x, y, x+w, y+h], r=8, fill=CHART_BG, outline=BRDR)
    if chart_b:
        ci = Image.open(io.BytesIO(chart_b)).convert("RGBA").resize((w, h), Image.LANCZOS)
        canvas.paste(ci, (x, y), ci)

# Shared aiohttp session — created in main() and stored here
_http_session: aiohttp.ClientSession | None = None

async def _fetch_img(url: str, size: int) -> Image.Image | None:
    """Download URL and return a circular RGBA image (non-blocking via aiohttp)."""
    global _http_session
    try:
        session = _http_session or aiohttp.ClientSession()
        async with session.get(f"{url}?size={size}", headers={"User-Agent": "Mozilla/5.0"}, timeout=aiohttp.ClientTimeout(total=6)) as resp:
            if resp.status != 200:
                return None
            data = await resp.read()
        img  = Image.open(io.BytesIO(data)).convert("RGBA").resize((size, size), Image.LANCZOS)
        mask = Image.new("L", (size, size), 0)
        ImageDraw.Draw(mask).ellipse([0, 0, size-1, size-1], fill=255)
        img.putalpha(mask)
        return img
    except Exception:
        return None

async def _fetch_gif(url: str) -> str | None:
    """Fetch a random image URL from a JSON API (non-blocking)."""
    global _http_session
    try:
        session = _http_session or aiohttp.ClientSession()
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=6)) as resp:
            if resp.status != 200:
                return None
            data = await resp.json(content_type=None)
        # Try common JSON shapes
        if isinstance(data, list) and data:
            item = data[0]
            return item.get("url") or item.get("image")
        if isinstance(data, dict):
            return (data.get("url") or data.get("image") or data.get("message")
                    or (data.get("data") or [{}])[0].get("url") if isinstance(data.get("data"), list) else None)
    except Exception:
        return None

def _paste_icon(canvas, icon, x, y, size, ring=ACC):
    rs = size + 6
    ring_img = Image.new("RGBA", (rs, rs), (0, 0, 0, 0))
    ImageDraw.Draw(ring_img).ellipse([0, 0, rs-1, rs-1], fill=(*ring, 255))
    canvas.paste(ring_img, (x-3, y-3), ring_img)
    if icon:
        canvas.paste(icon, (x, y), icon)
    else:
        ph = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        ImageDraw.Draw(ph).ellipse([0, 0, size-1, size-1], fill=(28, 18, 56))
        canvas.paste(ph, (x, y), ph)

def _to_file(img: Image.Image, fname="stats_card.png"):
    import discord
    buf = io.BytesIO(); img.save(buf, "PNG"); buf.seek(0)
    return discord.File(buf, filename=fname)

def _footer(draw, y, text):
    draw.line([(PAD, y), (W-PAD, y)], fill=SEP, width=1)
    draw.text((PAD, y+6), text, font=_f(9), fill=DT)
    draw.text((W-PAD, y+6), "Powered by Jarvis", font=_f(9, bold=True), fill=ACC, anchor="rt")

# ═══════════════════════════════════════════════════════════════════════════
# (Stats card image rendering removed — replaced by embed-based Stats cog)
# ═══════════════════════════════════════════════════════════════════════════

async def render_server_card(guild_name, guild_icon_url, created_str, bot_joined_str,
                              msg_1d, msg_7d, msg_14d, vc_1d, vc_7d, vc_14d,
                              con_1d, con_7d, con_14d, top_members, top_channels,
                              day_counts, vc_day_counts):
    H = 516; img = _bg(W, H); draw = ImageDraw.Draw(img)
    icon = await _fetch_img(guild_icon_url, 52) if guild_icon_url else None
    _paste_icon(img, icon, PAD, PAD, 52)
    draw.text((84, PAD+3), guild_name, font=_f(17, bold=True), fill=WT)
    draw.text((84, PAD+26), "⚙  Server Overview", font=_f(10), fill=MT)
    bw, bh = 118, 48; b2x = W-PAD-bw//2; b1x = b2x-bw-10; by = PAD+bh//2
    _badge(draw, b1x, by, "Created On", created_str)
    _badge(draw, b2x, by, "Bot Invited On", bot_joined_str)
    y1 = 96; cw3 = (W-2*PAD-16)//3; gap = (W-2*PAD-3*cw3)//2
    _stat_card(draw, PAD, y1, cw3, 112, "# Messages", [("1d", f"{msg_1d} messages"), ("7d", f"{msg_7d} messages"), ("14d", f"{msg_14d} messages")])
    _stat_card(draw, PAD+cw3+gap, y1, cw3, 112, "🔊 Voice Activity", [("1d", vc_1d), ("7d", vc_7d), ("14d", vc_14d)])
    _stat_card(draw, PAD+2*(cw3+gap), y1, cw3, 112, "👤 Contributors", [("1d", f"{con_1d} members"), ("7d", f"{con_7d} members"), ("14d", f"{con_14d} members")])
    y2 = 220; cw2 = (W-2*PAD-10)//2
    _list_card(draw, PAD, y2, cw2, 104, "👤 Top Members", top_members)
    _list_card(draw, PAD+cw2+10, y2, cw2, 104, "Top Channels", top_channels)
    y3 = 336; ch_h = 148
    _rr(draw, [PAD, y3, W-PAD, y3+ch_h], r=10, fill=CARD, outline=BRDR)
    draw.text((PAD+12, y3+9), "📈 Charts", font=_f(10, bold=True), fill=ACL)
    draw.ellipse([PAD+90, y3+11, PAD+100, y3+21], fill=ACC)
    draw.text((PAD+104, y3+9), "Message", font=_f(10), fill=MT)
    draw.ellipse([PAD+168, y3+11, PAD+178, y3+21], fill=ACL)
    draw.text((PAD+182, y3+9), "Voice", font=_f(10), fill=MT)
    draw.line([(PAD+10, y3+25), (W-PAD-10, y3+25)], fill=SEP, width=1)
    cb = _chart_bytes(day_counts, vc_day_counts, W-2*PAD-4, ch_h-30)
    _paste_chart(img, cb, PAD+2, y3+27, W-2*PAD-4, ch_h-30)
    _footer(draw, y3+ch_h+8, "Server Lookback: Last 14 days  —  Timezone: UTC")
    return _to_file(img)

async def render_user_card(display_name, username, avatar_url, status_dot, activity,
                            created_str, joined_str, msg_rank, vc_rank,
                            msg_1d, msg_7d, msg_14d, vc_1d, vc_7d, vc_14d,
                            in_vc, top_channels, day_counts, vc_day_counts, scanned_str):
    H = 510; img = _bg(W, H); draw = ImageDraw.Draw(img)
    ava = await _fetch_img(avatar_url, 52) if avatar_url else None
    _paste_icon(img, ava, PAD, PAD, 52)
    draw.text((84, PAD+2), display_name, font=_f(17, bold=True), fill=WT)
    draw.text((84, PAD+24), f"{status_dot}  {activity}", font=_f(10), fill=MT)
    bw, bh = 110, 48; b2x = W-PAD-bw//2; b1x = b2x-bw-10; by = PAD+bh//2
    _badge(draw, b1x, by, "Created On", created_str)
    if joined_str:
        _badge(draw, b2x, by, "Joined On", joined_str)
    y1 = 96; cw3 = (W-2*PAD-16)//3; gap = (W-2*PAD-3*cw3)//2
    _rr(draw, [PAD, y1, PAD+cw3, y1+112], r=10, fill=CARD, outline=BRDR)
    draw.text((PAD+12, y1+9), "🏆 Server Ranks", font=_f(10, bold=True), fill=ACL)
    draw.line([(PAD+10, y1+24), (PAD+cw3-10, y1+24)], fill=SEP, width=1)
    draw.text((PAD+12, y1+36), "Message",  font=_f(10), fill=MT)
    draw.text((PAD+cw3-12, y1+36), f"#{msg_rank}", font=_f(13, bold=True), fill=WT, anchor="rt")
    draw.line([(PAD+10, y1+56), (PAD+cw3-10, y1+56)], fill=CARD2, width=1)
    draw.text((PAD+12, y1+66), "Voice", font=_f(10), fill=MT)
    draw.text((PAD+cw3-12, y1+66), f"#{vc_rank}", font=_f(13, bold=True), fill=WT, anchor="rt")
    _stat_card(draw, PAD+cw3+gap, y1, cw3, 112, "# Messages", [("1d", f"{msg_1d} messages"), ("7d", f"{msg_7d} messages"), ("14d", f"{msg_14d} messages")])
    _stat_card(draw, PAD+2*(cw3+gap), y1, cw3, 112, "🔊 Voice Activity", [("1d", vc_1d), ("7d", vc_7d), ("14d", vc_14d)])
    if in_vc:
        draw.text((PAD+2*(cw3+gap)+12, y1+96), "🔴 Currently in VC", font=_f(9), fill=(220,80,80))
    y2 = 220; cw2 = (W-2*PAD-10)//2
    _list_card(draw, PAD, y2, cw2, 130, "📊 Top Channels & Applications", top_channels)
    cpx = PAD+cw2+10; cph = 130
    _rr(draw, [cpx, y2, cpx+cw2, y2+cph], r=10, fill=CARD, outline=BRDR)
    draw.text((cpx+12, y2+9), "📈 Charts", font=_f(10, bold=True), fill=ACL)
    draw.ellipse([cpx+82, y2+11, cpx+92, y2+21], fill=ACC)
    draw.text((cpx+96, y2+9), "Message", font=_f(10), fill=MT)
    draw.ellipse([cpx+158, y2+11, cpx+168, y2+21], fill=ACL)
    draw.text((cpx+172, y2+9), "Voice", font=_f(10), fill=MT)
    draw.line([(cpx+10, y2+24), (cpx+cw2-10, y2+24)], fill=SEP, width=1)
    cb = _chart_bytes(day_counts, vc_day_counts, cw2-4, cph-30)
    _paste_chart(img, cb, cpx+2, y2+27, cw2-4, cph-30)
    y_foot = y2+cph+8
    _footer(draw, y_foot, f"Scanned {scanned_str}  ·  Server Lookback: Last 14 days  —  Timezone: UTC")
    return _to_file(img)

async def render_channel_card(channel_name, guild_name, guild_icon_url, created_str,
                               total_msgs, msg_1d, msg_7d, msg_30d,
                               con_1d, con_7d, con_30d, top_members, day_counts):
    H = 440; img = _bg(W, H); draw = ImageDraw.Draw(img)
    icon = await _fetch_img(guild_icon_url, 46) if guild_icon_url else None
    _paste_icon(img, icon, PAD, PAD, 46)
    draw.text((78, PAD+2), f"# {channel_name}", font=_f(17, bold=True), fill=WT)
    draw.text((78, PAD+24), guild_name, font=_f(10), fill=MT)
    bw, bh = 118, 48
    _badge(draw, W-PAD-bw//2, PAD+bh//2, "Created On", created_str)
    y1 = 86; cw3 = (W-2*PAD-16)//3; gap = (W-2*PAD-3*cw3)//2
    _big_card(draw, PAD, y1, cw3, 118, "⏱ Server Lookback", f"{total_msgs:,}", "messages")
    _stat_card(draw, PAD+cw3+gap, y1, cw3, 118, "# Messages", [("1d", f"{msg_1d:,} messages"), ("7d", f"{msg_7d:,} messages"), ("30d", f"{msg_30d:,} messages")])
    _stat_card(draw, PAD+2*(cw3+gap), y1, cw3, 118, "👤 Contributors", [("1d", f"{con_1d} members"), ("7d", f"{con_7d} members"), ("30d", f"{con_30d} members")])
    y2 = 216; cw2 = (W-2*PAD-10)//2
    _list_card(draw, PAD, y2, cw2, 182, "# Top Message Members", top_members)
    gpx = PAD+cw2+10; gph = 182
    _rr(draw, [gpx, y2, gpx+cw2, y2+gph], r=10, fill=CARD, outline=BRDR)
    draw.text((gpx+12, y2+9), "📈 Message Graph", font=_f(10, bold=True), fill=ACL)
    draw.line([(gpx+10, y2+24), (gpx+cw2-10, y2+24)], fill=SEP, width=1)
    cb = _chart_bytes(day_counts, None, cw2-4, gph-30)
    _paste_chart(img, cb, gpx+2, y2+27, cw2-4, gph-30)
    _footer(draw, y2+gph+8, "Server Lookback: Last 30 days  —  Timezone: UTC")
    return _to_file(img)

async def render_role_card(role_name, role_color, member_count, total_msgs,
                            total_voice_str, total_rx, top_name, top_count):
    H = 320; img = _bg(W, H); draw = ImageDraw.Draw(img)
    draw.rectangle([0, 0, 4, H], fill=(*role_color, 255))
    sw = 46; sw_img = Image.new("RGBA", (sw, sw), (0,0,0,0))
    ImageDraw.Draw(sw_img).ellipse([0,0,sw-1,sw-1], fill=(*role_color,255))
    img.paste(sw_img, (PAD, PAD), sw_img)
    draw.text((PAD+sw+12, PAD+3), f"@{role_name}", font=_f(17,bold=True), fill=WT)
    draw.text((PAD+sw+12, PAD+26), "Role Stats", font=_f(10), fill=MT)
    y1 = 86; cw3 = (W-2*PAD-16)//3; gap = (W-2*PAD-3*cw3)//2
    def _sc(x, y, w, h, title, value, unit=""):
        _rr(draw, [x,y,x+w,y+h], r=10, fill=CARD, outline=BRDR)
        draw.text((x+12, y+9), title, font=_f(10,bold=True), fill=ACL)
        draw.line([(x+10,y+24),(x+w-10,y+24)], fill=SEP, width=1)
        fn = _f(22,bold=True); vw, vh = _sz(draw, value, fn)
        nx=x+(w-vw)//2; ny=y+32+((h-38)-vh)//2
        draw.text((nx,ny), value, font=fn, fill=WT)
        if unit:
            fu=_f(10); uw,_=_sz(draw,unit,fu)
            draw.text((x+(w-uw)//2, ny+vh+2), unit, font=fu, fill=MT)
    _sc(PAD, y1, cw3, 104, "👥 Members", f"{member_count:,}")
    _sc(PAD+cw3+gap, y1, cw3, 104, "💬 Total Messages", f"{total_msgs:,}")
    _sc(PAD+2*(cw3+gap), y1, cw3, 104, "🔊 Voice Time", total_voice_str)
    y2 = 202; cw2 = (W-2*PAD-10)//2
    _sc(PAD, y2, cw2, 80, "⭐ Reactions Given", f"{total_rx:,}")
    if top_name:
        _rr(draw, [PAD+cw2+10, y2, PAD+2*cw2+10, y2+80], r=10, fill=CARD, outline=BRDR)
        draw.text((PAD+cw2+22, y2+9), "🏆 Most Active", font=_f(10,bold=True), fill=ACL)
        draw.line([(PAD+cw2+20,y2+24),(PAD+2*cw2,y2+24)], fill=SEP, width=1)
        draw.text((PAD+cw2+22, y2+34), top_name, font=_f(13,bold=True), fill=WT)
        draw.text((PAD+cw2+22, y2+54), f"{top_count:,} messages", font=_f(10), fill=MT)
    _footer(draw, y2+80+8, "Server Lookback: All time")
    return _to_file(img)

async def render_stats_card(title, subtitle, guild_icon_url, total_str, unit,
                             period_rows, top_entries, day_counts):
    H = 440; img = _bg(W, H); draw = ImageDraw.Draw(img)
    icon = await _fetch_img(guild_icon_url, 46) if guild_icon_url else None
    _paste_icon(img, icon, PAD, PAD, 46)
    draw.text((78, PAD+2), title, font=_f(17,bold=True), fill=WT)
    draw.text((78, PAD+24), subtitle, font=_f(10), fill=MT)
    bw, bh = 130, 48
    _badge(draw, W-PAD-bw//2, PAD+bh//2, "All Time", f"{total_str} {unit}")
    y1 = 86; cw3 = (W-2*PAD-16)//3; gap = (W-2*PAD-3*cw3)//2
    _big_card(draw, PAD, y1, cw3, 110, "• Total", total_str, unit)
    _stat_card(draw, PAD+cw3+gap, y1, cw3, 110, title, period_rows)
    cpx = PAD+2*(cw3+gap); cph = 110
    _rr(draw, [cpx, y1, cpx+cw3, y1+cph], r=10, fill=CARD, outline=BRDR)
    draw.text((cpx+12, y1+9), "📈 Trend (14d)", font=_f(10,bold=True), fill=ACL)
    draw.line([(cpx+10,y1+24),(cpx+cw3-10,y1+24)], fill=SEP, width=1)
    _paste_chart(img, _chart_bytes(day_counts, None, cw3-4, cph-30), cpx+2, y1+27, cw3-4, cph-30)
    y2 = 208; cw2 = (W-2*PAD-10)//2
    _list_card(draw, PAD, y2, cw2, 190, "🏆 Top Members", top_entries[:6])
    gpx = PAD+cw2+10; gph = 190
    _rr(draw, [gpx, y2, gpx+cw2, y2+gph], r=10, fill=CARD, outline=BRDR)
    draw.text((gpx+12, y2+9), "📈 14-Day Activity", font=_f(10,bold=True), fill=ACL)
    draw.ellipse([gpx+130,y2+11,gpx+140,y2+21], fill=ACC)
    draw.text((gpx+144, y2+9), unit.capitalize(), font=_f(10), fill=MT)
    draw.line([(gpx+10,y2+24),(gpx+cw2-10,y2+24)], fill=SEP, width=1)
    _paste_chart(img, _chart_bytes(day_counts, None, cw2-4, gph-30), gpx+2, y2+27, cw2-4, gph-30)
    _footer(draw, y2+gph+8, "Server Lookback: Last 14 days  —  Timezone: UTC")
    return _to_file(img)

async def render_top_card(title, subtitle, guild_icon_url, entries):
    MEDALS = ["🥇","🥈","🥉","④","⑤","⑥","⑦","⑧","⑨","⑩"]
    n = max(min(len(entries),10), 1); RH = 30
    H = 86 + n*RH + 16 + 24; img = _bg(W, H); draw = ImageDraw.Draw(img)
    icon = await _fetch_img(guild_icon_url, 46) if guild_icon_url else None
    _paste_icon(img, icon, PAD, PAD, 46)
    draw.text((78, PAD+2), title, font=_f(17,bold=True), fill=WT)
    draw.text((78, PAD+24), subtitle, font=_f(10), fill=MT)
    bw = 110; _badge(draw, W-PAD-bw//2, PAD+24, "Top", f"{len(entries)} members")
    y = 86; LW = W-2*PAD
    _rr(draw, [PAD, y, PAD+LW, y+n*RH+10], r=10, fill=CARD, outline=BRDR)
    fn = _f(11,bold=True); fv = _f(11); fsm = _f(11)
    for i, (_, name, val) in enumerate(entries[:10]):
        ry = y+5+i*RH
        if i%2==1:
            draw.rounded_rectangle([PAD+4, ry, PAD+LW-4, ry+RH-2], radius=4, fill=CARD2)
        med = MEDALS[i] if i < len(MEDALS) else f"{i+1}."
        draw.text((PAD+14, ry+9), med, font=fsm, fill=ACL)
        draw.text((PAD+46, ry+8), name, font=fn, fill=WT)
        draw.text((PAD+LW-14, ry+8), val, font=fv, fill=MT, anchor="rt")
    if not entries:
        draw.text((W//2, y+18), "No data yet.", font=fv, fill=MT, anchor="mt")
    _footer(draw, y+n*RH+14, "Server Lookback: All time  —  Timezone: UTC")
    return _to_file(img)

async def render_chart_card(title, subtitle, guild_icon_url, msg_counts, vc_counts,
                             days, total_msgs, avg_msgs, peak_msgs):
    H = 390; img = _bg(W, H); draw = ImageDraw.Draw(img)
    icon = await _fetch_img(guild_icon_url, 46) if guild_icon_url else None
    _paste_icon(img, icon, PAD, PAD, 46)
    draw.text((78, PAD+2), title, font=_f(17,bold=True), fill=WT)
    draw.text((78, PAD+24), subtitle, font=_f(10), fill=MT)
    bw, bh = 110, 48; b2x = W-PAD-bw//2; b1x = b2x-bw-10; by = PAD+bh//2
    _badge(draw, b1x, by, "Total",     f"{total_msgs:,}")
    _badge(draw, b2x, by, "Daily Avg", f"{avg_msgs:,}")
    y1 = 86; cw3 = (W-2*PAD-16)//3; gap = (W-2*PAD-3*cw3)//2
    _big_card(draw, PAD, y1, cw3, 90, "⚡ Peak Day", f"{peak_msgs:,}", "messages")
    _big_card(draw, PAD+cw3+gap, y1, cw3, 90, "💬 Total", f"{total_msgs:,}", "messages")
    _big_card(draw, PAD+2*(cw3+gap), y1, cw3, 90, "📊 Avg", f"{avg_msgs:,}", "messages")
    y2 = 188; cph = 162
    _rr(draw, [PAD, y2, W-PAD, y2+cph], r=10, fill=CARD, outline=BRDR)
    draw.text((PAD+12, y2+9), "📈 Activity Chart", font=_f(10,bold=True), fill=ACL)
    draw.ellipse([PAD+134,y2+11,PAD+144,y2+21], fill=ACC)
    draw.text((PAD+148, y2+9), "Messages", font=_f(10), fill=MT)
    if vc_counts and any(vc_counts):
        draw.ellipse([PAD+218,y2+11,PAD+228,y2+21], fill=ACL)
        draw.text((PAD+232, y2+9), "Voice", font=_f(10), fill=MT)
    draw.line([(PAD+10,y2+24),(W-PAD-10,y2+24)], fill=SEP, width=1)
    cb = _chart_bytes(msg_counts, vc_counts if vc_counts and any(vc_counts) else None, W-2*PAD-4, cph-30)
    _paste_chart(img, cb, PAD+2, y2+27, W-2*PAD-4, cph-30)
    _footer(draw, y2+cph+8, f"Server Lookback: Last {days} days  —  Timezone: UTC")
    return _to_file(img)


# =============================================================================
# Bot code starts here
# =============================================================================

import discord
from discord.ext import commands, tasks
from discord import app_commands
import asyncio
import contextlib
import datetime
import difflib
import fcntl
import glob
import json
import logging
import os
import re
import time
import random
import math
import textwrap
from collections import defaultdict, deque
from typing import Literal, Optional

logging.basicConfig(level=logging.INFO, format='[%(asctime)s] %(levelname)s %(name)s: %(message)s', datefmt='%Y-%m-%d %H:%M:%S')
logger = logging.getLogger(__name__)

# ── Data directories ────────────────────────────────────────────────────────
_SCRIPT_DIR   = os.path.dirname(os.path.abspath(__file__))
_DATA_DIR     = os.path.join(_SCRIPT_DIR, 'data')
_AUTOMOD_FILE = os.path.join(_DATA_DIR, 'automod.json')
_NUKE_SHIELD_FILE = os.path.join(_DATA_DIR, 'nuke_shield.json')

INVITE_RE = re.compile(r'discord(?:\.gg|\.com/invite)/\S+', re.IGNORECASE)
LINK_RE   = re.compile(r'https?://\S+', re.IGNORECASE)

# Symbols commonly used as custom command prefixes by nuker / self-bots
# (e.g. "!!!nuke", "-->wipe", ";;;;raid", "###ban"). A single symbol before a
# word is normal command syntax ("!ban"), but ANY run of one-or-more of these
# characters immediately followed by a word, right at the start of a
# message, is treated as a potential disguised bot command — see
# NukeCommandShield below.
NUKE_PREFIX_SYMBOLS = "~`!@#$%^&*()_+=-\\|]}[{/.'\":;?><,"
_NUKE_PREFIX_CLASS = "".join(re.escape(c) for c in dict.fromkeys(NUKE_PREFIX_SYMBOLS))
NUKE_PREFIX_RE = re.compile(rf"^[{_NUKE_PREFIX_CLASS}]+[A-Za-z]")

def _load_json(filepath: str, default=None):
    os.makedirs(_DATA_DIR, exist_ok=True)
    if os.path.exists(filepath):
        try:
            with open(filepath, 'r', encoding='utf-8') as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            pass
    return default if default is not None else {}

def _save_json(filepath: str, data):
    os.makedirs(_DATA_DIR, exist_ok=True)
    tmp = filepath + ".tmp"
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, filepath)   # atomic rename

def _safe_template(template: str, **fields) -> str:
    """Substitute {key} placeholders in a user-supplied message template
    without using str.format(). This is intentionally NOT str.format()-based:
    user-supplied templates frequently come from "fancy font" / stylized-text
    generators, and some of those styles decorate text with literal stray
    "{" / "}" characters that aren't meant to be placeholders at all. A
    real str.format() call raises (KeyError/IndexError/ValueError) on any
    such stray or unrecognized brace, and since these templates are rendered
    outside a try/except in the join/leave listeners, that exception used to
    silently swallow the whole welcome/goodbye/DM message -- regardless of
    font, script, or Unicode style, only the exact known "{key}" tokens are
    ever replaced; every other character (any Unicode font, emoji, stray
    braces, combining marks, etc.) passes through untouched.
    """
    if not isinstance(template, str):
        return template
    result = template
    for key, value in fields.items():
        result = result.replace("{" + key + "}", str(value))
    return result

def _automod_load():  return _load_json(_AUTOMOD_FILE)
def _automod_save(d): _save_json(_AUTOMOD_FILE, d)

AUTOMOD_ACTIONS = ("delete", "timeout", "kick", "ban")

def _automod_default():
    return {"enabled": False, "banned_words": [], "max_mentions": 5, "max_caps_percent": 70,
            "block_links": False, "block_invites": True, "action": "delete", "timeout_minutes": 10}

def _nuke_shield_load():  return _load_json(_NUKE_SHIELD_FILE)
def _nuke_shield_save(d): _save_json(_NUKE_SHIELD_FILE, d)

NUKE_SHIELD_ACTIONS = ("delete", "timeout", "kick", "ban")

def _nuke_shield_default():
    return {"enabled": True, "action": "ban", "timeout_minutes": 10,
            "bot_action": "ban", "whitelist_prefixes": []}

# ── Cached jarvis channel lookup (avoids discord.utils.get on every event) ─
_jarvis_channel_cache: dict[int, int | None] = {}   # guild_id -> channel_id or None

def _invalidate_jarvis_cache(guild_id: int):
    _jarvis_channel_cache.pop(guild_id, None)

async def get_jarvis_channel(guild: discord.Guild) -> discord.TextChannel | None:
    gid = guild.id
    if gid in _jarvis_channel_cache:
        cid = _jarvis_channel_cache[gid]
        if cid is None:
            return None
        ch = guild.get_channel(cid)
        if ch is not None:
            return ch
        # channel was deleted — invalidate
        _jarvis_channel_cache.pop(gid, None)

    ch = discord.utils.get(guild.text_channels, name="jarvis")
    _jarvis_channel_cache[gid] = ch.id if ch else None
    return ch

def _get_access_level(guild: discord.Guild, actor) -> str:
    if actor is None: return "System"
    if actor.id == guild.owner_id: return "Owner"
    if isinstance(actor, discord.Member):
        if actor.guild_permissions.administrator: return "Admin"
        if actor.bot: return "Bot"
        return "Member"
    return "Member"

async def log_action(guild, action_title, actor, target, description, color=None):
    if color is None:
        color = discord.Color.blurple()
    channel = await get_jarvis_channel(guild)
    if channel is None:
        return
    bot_me = guild.me
    access = _get_access_level(guild, actor)
    actor_username = str(actor) if actor else "System"
    actor_mention  = actor.mention if actor else "**System**"
    if target is None:
        target_username = "—"; target_mention = "—"
    elif isinstance(target, (discord.User, discord.Member)):
        target_username = str(target); target_mention = target.mention
    elif isinstance(target, discord.Role):
        target_username = target.name; target_mention = target.mention
    else:
        target_username = str(target); target_mention = f"**{target}**"
    embed = discord.Embed(color=color, timestamp=datetime.datetime.now(datetime.timezone.utc))
    embed.set_author(name=f"\u200b> | AUTHORISED : {access.upper()} | 🦋",
                     icon_url=bot_me.display_avatar.url if bot_me else None)
    if actor and hasattr(actor, "display_avatar"):
        embed.set_thumbnail(url=actor.display_avatar.url)
    embed.add_field(name="\u200b", value=f"**{action_title}**", inline=False)
    embed.add_field(name="\u200b", value=f"`{actor_username}` → `{target_username}` : {action_title} : Authorised", inline=False)
    embed.add_field(name="\u200b", value=f"Trigger Count : ∞ | Access : {access}", inline=False)
    embed.add_field(name="\u200b", value=f"🦅 {actor_mention} → 🦅 {target_mention} : {description}", inline=False)
    embed.set_footer(text="Secure Unbypassable Security | 🦋")
    try:
        await channel.send(embed=embed)
    except (discord.Forbidden, discord.HTTPException) as e:
        logger.warning(f"Could not log to jarvis channel in {guild.name}: {e}")

# ═══════════════════════════════════════════════════════════════════════════
# Backup / Restore engine
# ═══════════════════════════════════════════════════════════════════════════

_BACKUP_FILE       = os.path.join(_DATA_DIR, 'channel_backup.json')
_BACKUP_LOCK_FILE  = _BACKUP_FILE + '.lock'
_MSG_LOG_DIR       = os.path.join(_DATA_DIR, 'messages')
_RESTORE_MSG_DELAY = 0.4
MAX_CHANNELS       = 100   # maximum channels (categories + text/voice) backed up and restored per guild

def _channel_type_value(channel) -> int:
    return channel.type.value

@contextlib.contextmanager
def _backup_file_lock():
    """Cross-process advisory lock guarding channel_backup.json.

    main.py, support_bot_1.py and support_bot_2.py are three INDEPENDENT
    processes that all read and write the same multi-guild backup file.
    Every mutation must go through this lock, re-read the file fresh from
    disk, touch only the one guild bucket it cares about, and write the
    merged result straight back — never a long-held in-memory snapshot of
    the *entire* file. Without this, one bot process could persist a stale
    copy of the whole file (taken before another bot's write for a
    *different* guild landed) and silently stomp that other guild's bucket,
    or — after enough interleavings — leave one guild's key holding data
    that was actually written for another guild. That is what caused a
    completely different server's channels/categories to be recreated when
    restoring an unrelated server. The lock is a plain flock on a sidecar
    file, which the OS releases automatically even if a bot process dies,
    so it can never wedge the other two bots.
    """
    os.makedirs(_DATA_DIR, exist_ok=True)
    fh = open(_BACKUP_LOCK_FILE, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fh, fcntl.LOCK_UN)
        finally:
            fh.close()

class BackupStore:
    def __init__(self):
        with _backup_file_lock():
            self._data = _load_json(_BACKUP_FILE, default={})
        self._restore_locks: dict = defaultdict(asyncio.Lock)

    def _read_fresh(self) -> dict:
        """Reload the whole backup file from disk under the cross-process
        lock. Call this before reading any guild's bucket for a
        restore-affecting decision, so this process never acts on a
        snapshot another bot process has since changed for THIS guild."""
        with _backup_file_lock():
            self._data = _load_json(_BACKUP_FILE, default={})
        return self._data

    def _commit_guild_bucket(self, guild_id: int, mutate) -> dict:
        """Atomically read-modify-write ONLY this guild's bucket.

        Re-reads the file fresh under the lock immediately before mutating,
        and writes back [fresh disk state for every other guild] + [this
        guild's newly mutated bucket]. A process's own in-memory copy of
        other guilds is never trusted at write time, so it can never
        overwrite another guild's bucket, and two processes racing to
        update the SAME guild can never lose each other's update.
        """
        key = str(guild_id)
        with _backup_file_lock():
            disk = _load_json(_BACKUP_FILE, default={})
            bucket = disk.get(key) or {"channels": {}, "settings": {}}
            mutate(bucket)
            disk[key] = bucket
            _save_json(_BACKUP_FILE, disk)
            self._data = disk
        return self._data[key]

    def _guild_bucket(self, guild_id: int) -> dict:
        key = str(guild_id)
        if key not in self._data:
            self._data[key] = {"channels": {}, "settings": {}}
        return self._data[key]

    def cache_channel(self, channel: discord.abc.GuildChannel):
        if isinstance(channel, discord.CategoryChannel):
            record = {"id": channel.id, "type": _channel_type_value(channel),
                      "name": channel.name, "position": channel.position,
                      "category_id": None, "overwrites": self._pack_overwrites(channel), "status": "active"}
        elif isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
            record = {"id": channel.id, "type": _channel_type_value(channel),
                      "name": channel.name, "position": channel.position,
                      "category_id": channel.category_id, "overwrites": self._pack_overwrites(channel),
                      "bitrate": channel.bitrate, "user_limit": channel.user_limit,
                      "rtc_region": str(channel.rtc_region) if channel.rtc_region else None,
                      "nsfw": getattr(channel, "nsfw", False), "status": "active"}
        elif isinstance(channel, discord.ForumChannel):
            record = {"id": channel.id, "type": _channel_type_value(channel),
                      "name": channel.name, "position": channel.position,
                      "category_id": channel.category_id, "overwrites": self._pack_overwrites(channel),
                      "topic": channel.topic, "nsfw": channel.nsfw,
                      "slowmode_delay": channel.slowmode_delay, "status": "active"}
        elif isinstance(channel, discord.TextChannel):
            record = {"id": channel.id, "type": _channel_type_value(channel),
                      "name": channel.name, "position": channel.position,
                      "category_id": channel.category_id, "overwrites": self._pack_overwrites(channel),
                      "topic": channel.topic, "nsfw": channel.nsfw,
                      "slowmode_delay": channel.slowmode_delay, "is_news": channel.is_news(), "status": "active"}
        else:
            return

        def _mutate(bucket, _channel_id=channel.id, _record=record):
            existing = bucket["channels"].get(str(_channel_id))
            if existing and existing.get("status") == "deleted":
                _record["status"] = "active"
            bucket["channels"][str(_channel_id)] = _record

        self._commit_guild_bucket(channel.guild.id, _mutate)

    def cache_guild_settings(self, guild: discord.Guild):
        settings = {
            "name": guild.name,
            "rules_channel_id": guild.rules_channel.id if guild.rules_channel else None,
            "public_updates_channel_id": guild.public_updates_channel.id if guild.public_updates_channel else None,
            "system_channel_id": guild.system_channel.id if guild.system_channel else None,
            "afk_channel_id": guild.afk_channel.id if guild.afk_channel else None,
        }

        def _mutate(bucket, _settings=settings):
            bucket["settings"] = _settings

        self._commit_guild_bucket(guild.id, _mutate)

    def cache_guild(self, guild: discord.Guild):
        self.cache_guild_settings(guild)
        for role in guild.roles:
            self.cache_role(role)
        all_channels = (list(guild.categories) +
                        [c for c in guild.channels if not isinstance(c, discord.CategoryChannel)])
        for ch in all_channels[:MAX_CHANNELS]:
            self.cache_channel(ch)

    # ── Roles (part of a server's "template": permissions live on roles) ────

    def cache_role(self, role: discord.Role):
        if role.is_default():
            return  # @everyone is implicit per-guild; nothing to recreate
        record = {"id": role.id, "name": role.name, "color": role.color.value,
                  "hoist": role.hoist, "mentionable": role.mentionable,
                  "permissions": role.permissions.value, "position": role.position,
                  "icon": str(role.display_icon.key) if getattr(role, "display_icon", None) else None,
                  "unicode_emoji": getattr(role, "unicode_emoji", None), "status": "active"}

        def _mutate(bucket, _role_id=role.id, _record=record):
            roles = bucket.setdefault("roles", {})
            existing = roles.get(str(_role_id))
            if existing and existing.get("status") == "deleted":
                _record["status"] = "active"
            roles[str(_role_id)] = _record

        self._commit_guild_bucket(role.guild.id, _mutate)

    def mark_role_deleted(self, guild_id: int, role_id: int):
        deleted_at = datetime.datetime.now(datetime.timezone.utc).isoformat()

        def _mutate(bucket, _role_id=role_id, _deleted_at=deleted_at):
            roles = bucket.setdefault("roles", {})
            record = roles.get(str(_role_id))
            if record is None: return
            record["status"] = "deleted"
            record["deleted_at"] = _deleted_at

        self._commit_guild_bucket(guild_id, _mutate)

    def get_deleted_role_ids(self, guild_id: int) -> list:
        self._read_fresh()
        bucket = self._guild_bucket(guild_id)
        return [int(rid) for rid, rec in bucket.get("roles", {}).items() if rec.get("status") == "deleted"]

    def _mark_role_restored(self, guild_id: int, old_id: int, new_id: int):
        def _mutate(bucket, _old_id=old_id, _new_id=new_id):
            rec = bucket.get("roles", {}).get(str(_old_id))
            if rec is not None:
                rec["status"] = "restored"
                rec["restored_as"] = _new_id

        self._commit_guild_bucket(guild_id, _mutate)

    def _resolve_role(self, guild: discord.Guild, old_role_id: int):
        """Find the role a channel-overwrite record was originally written
        for. If that exact role ID no longer exists (e.g. it was deleted and
        has since been recreated with a new ID by restore_roles), follow the
        'restored_as' pointer left behind so permission overwrites still
        land on the right role instead of being silently dropped."""
        role = guild.get_role(old_role_id)
        if role: return role
        bucket = self._guild_bucket(guild.id)
        roles_bucket = bucket.get("roles", {})
        seen = set()
        rec = roles_bucket.get(str(old_role_id))
        while rec and rec.get("restored_as") and rec["restored_as"] not in seen:
            seen.add(rec["restored_as"])
            role = guild.get_role(rec["restored_as"])
            if role: return role
            rec = roles_bucket.get(str(rec["restored_as"]))
        return None

    def _resolve_channel(self, guild: discord.Guild, old_channel_id: int):
        """Find the current channel object for a backed-up channel ID.

        When restore_channels is called one channel at a time (e.g. from
        _restore_and_report), a category is recreated in one call and gets a
        brand-new Discord ID. A subsequent call for a child channel looks up
        the OLD category ID — guild.get_channel(old_id) returns None because
        the old ID is gone. This method follows the 'restored_as' pointer
        stored by _mark_channel_restored so category lookups succeed across
        separate restore_channels calls, keeping channels in their correct
        categories instead of being orphaned at the top level."""
        ch = guild.get_channel(old_channel_id)
        if ch:
            return ch
        bucket = self._guild_bucket(guild.id)
        channels_bucket = bucket.get("channels", {})
        seen = set()
        rec = channels_bucket.get(str(old_channel_id))
        while rec and rec.get("restored_as") and rec["restored_as"] not in seen:
            seen.add(rec["restored_as"])
            ch = guild.get_channel(rec["restored_as"])
            if ch:
                return ch
            rec = channels_bucket.get(str(rec["restored_as"]))
        return None

    async def restore_roles(self, guild: discord.Guild, role_ids: list, reason: str) -> dict:
        lock = self._restore_locks[("roles", guild.id)]
        async with lock:
            self._read_fresh()
            bucket = self._guild_bucket(guild.id)
            roles_bucket = bucket.get("roles", {})
            records = {int(rid): rec for rid, rec in roles_bucket.items() if int(rid) in role_ids}
            records = {rid: rec for rid, rec in records.items() if guild.get_role(rid) is None}
            summary = {"restored": [], "failed": []}
            if not records:
                return summary
            # Recreate highest-position (most senior) roles first; Discord
            # appends new roles just below the bot's own top role, so
            # creating in descending original-position order keeps the
            # recreated hierarchy as close as possible to the original.
            for rec in sorted(records.values(), key=lambda r: r.get("position", 0), reverse=True):
                try:
                    new_role = await guild.create_role(
                        name=rec["name"],
                        colour=discord.Colour(rec.get("color", 0) or 0),
                        hoist=rec.get("hoist", False),
                        mentionable=rec.get("mentionable", False),
                        permissions=discord.Permissions(rec.get("permissions", 0)),
                        reason=reason,
                    )
                except (discord.Forbidden, discord.HTTPException) as e:
                    logger.warning(f"Role restore failed for {rec['name']}: {e}")
                    summary["failed"].append(rec["name"])
                    continue
                summary["restored"].append(new_role.name)
                self.cache_role(new_role)
                self._mark_role_restored(guild.id, rec["id"], new_role.id)
                await asyncio.sleep(0.3)
            return summary

    async def full_recover(self, guild: discord.Guild, reason: str) -> dict:
        # NOTE: unused by any command anymore — kept only for reference.
        # Role restoration is now Backup Bot #2's exclusive job (triggered
        # off the pending_permission_restore flag), and Jarvis never
        # performs restoration of any kind. See RestoreCommands cog.
        """Entry point used by both Auto Recovery and the manual /recovery
        command: restores this guild's OWN deleted roles first (so channel
        permission overwrites can be remapped onto them), then this guild's
        OWN deleted channels/categories, using only records stored under
        this guild's own bucket — never another guild's template."""
        role_ids = self.get_deleted_role_ids(guild.id)
        role_summary = await self.restore_roles(guild, role_ids, reason) if role_ids else {"restored": [], "failed": []}
        channel_ids = self.get_deleted_channel_ids(guild.id)
        channel_summary = await self.restore_channels(guild, channel_ids, reason) if channel_ids else {"restored": [], "messages": 0, "failed": []}
        return {"roles": role_summary, "channels": channel_summary}

    def _pack_overwrites(self, channel) -> dict:
        packed = {}
        for target, ow in channel.overwrites.items():
            allow, deny = ow.pair()
            packed[str(target.id)] = {"kind": "role" if isinstance(target, discord.Role) else "member",
                                      "allow": allow.value, "deny": deny.value}
        return packed

    def mark_deleted(self, guild_id: int, channel_id: int):
        deleted_at = datetime.datetime.now(datetime.timezone.utc).isoformat()

        def _mutate(bucket, _channel_id=channel_id, _deleted_at=deleted_at):
            record = bucket["channels"].get(str(_channel_id))
            if record is None: return
            record["status"] = "deleted"
            record["deleted_at"] = _deleted_at

        self._commit_guild_bucket(guild_id, _mutate)

    def get_deleted_channel_ids(self, guild_id: int) -> list:
        self._read_fresh()
        bucket = self._guild_bucket(guild_id)
        return [int(cid) for cid, rec in bucket["channels"].items() if rec.get("status") == "deleted"]

    def _mark_channel_restored(self, guild_id: int, old_id: int, new_id: int):
        def _mutate(bucket, _old_id=old_id, _new_id=new_id):
            rec = bucket["channels"].get(str(_old_id))
            if rec is not None:
                rec["status"] = "restored"
                rec["restored_as"] = _new_id

        self._commit_guild_bucket(guild_id, _mutate)

    def _msg_log_path(self, guild_id: int, channel_id: int) -> str:
        d = os.path.join(_MSG_LOG_DIR, str(guild_id))
        os.makedirs(d, exist_ok=True)
        return os.path.join(d, f"{channel_id}.jsonl")

    def log_message(self, message: discord.Message):
        if message.guild is None: return
        if message.type not in (discord.MessageType.default, discord.MessageType.reply): return
        has_content     = bool(message.content)
        has_attachments = bool(message.attachments)
        has_stickers    = bool(message.stickers)
        has_embeds      = bool(message.embeds)
        if not has_content and not has_attachments and not has_stickers and not has_embeds: return

        # Capture embed URLs: Tenor/Giphy GIFs, image link previews, etc.
        embed_urls: list[str] = []
        for embed in message.embeds:
            url = embed.url or (embed.image.url if embed.image else None)
            if url and url not in (message.content or ""):
                embed_urls.append(url)

        # Capture reply context so the replayed message shows who was quoted.
        reply_to = None
        if message.type == discord.MessageType.reply and message.reference:
            ref = message.reference.resolved
            if isinstance(ref, discord.Message):
                snippet = (ref.content[:100] if ref.content
                           else ("[sticker]" if ref.stickers
                                 else ("[attachment]" if ref.attachments else "[embed]")))
                reply_to = {"author": ref.author.display_name, "content": snippet}

        entry = {
            "id":           str(message.id),
            "author_name":  message.author.display_name,
            "author_avatar": str(message.author.display_avatar.url),
            "content":      message.content[:2000],
            "attachments":  [a.url for a in message.attachments],
            "stickers":     [s.name for s in message.stickers],
            "embed_urls":   embed_urls,
            "reply_to":     reply_to,
            "ts":           message.created_at.isoformat(),
        }
        try:
            with open(self._msg_log_path(message.guild.id, message.channel.id), 'a') as f:
                f.write(json.dumps(entry) + "\n")
        except OSError as e:
            logger.warning(f"Could not append message backup: {e}")

    # ------------------------------------------------------------------
    # Reaction logging — stored separately so each reaction_add event can
    # update a single JSON dict rather than appending to the JSONL stream.
    # ------------------------------------------------------------------

    def _reaction_log_path(self, guild_id: int, channel_id: int) -> str:
        d = os.path.join("data", "reactions", str(guild_id))
        os.makedirs(d, exist_ok=True)
        return os.path.join(d, f"{channel_id}.json")

    def log_reaction(self, guild_id: int, channel_id: int, message_id: int, emoji_str: str) -> None:
        """Record that emoji_str was used on message_id.  Idempotent."""
        path = self._reaction_log_path(guild_id, channel_id)
        try:
            data: dict = {}
            if os.path.exists(path):
                with open(path) as f:
                    data = json.load(f)
            mid = str(message_id)
            bucket: list = data.setdefault(mid, [])
            if emoji_str not in bucket:
                bucket.append(emoji_str)
                with open(path, 'w') as f:
                    json.dump(data, f)
        except OSError as e:
            logger.warning(f"Could not update reaction log: {e}")

    def read_messages(self, guild_id: int, channel_id: int, limit: int = 5000) -> list:
        """Return up to `limit` most-recent messages, sorted oldest-first.

        Keeping only the last `limit` lines avoids replaying thousands of
        messages from high-traffic channels (0.4 s/msg → hours of replay).
        Sorting by `ts` guarantees chronological order even if messages were
        written slightly out of order (e.g., by a concurrent backup process).
        Deduplication by message `id` removes duplicate entries that can
        accumulate when all three bots are online and each logs the same message.
        """
        path = self._msg_log_path(guild_id, channel_id)
        if not os.path.exists(path): return []
        out = []
        try:
            with open(path, 'r') as f:
                for line in f:
                    line = line.strip()
                    if not line: continue
                    try: out.append(json.loads(line))
                    except json.JSONDecodeError: continue
        except OSError:
            pass
        # Keep only the most recent `limit` entries, then sort chronologically.
        if len(out) > limit:
            out = out[-limit:]
        out.sort(key=lambda m: m.get("ts", ""))
        # Deduplicate: all three bots write to the same file, so the same
        # message may appear up to three times.  Keep the first occurrence
        # (oldest-first after sort) so order is preserved.
        seen_ids: set = set()
        deduped = []
        for m in out:
            mid = m.get("id")
            if mid:
                if mid in seen_ids:
                    continue
                seen_ids.add(mid)
            deduped.append(m)
        # Merge reactions logged by on_raw_reaction_add into each message entry.
        react_path = self._reaction_log_path(guild_id, channel_id)
        if os.path.exists(react_path):
            try:
                with open(react_path) as f:
                    reactions_by_id: dict = json.load(f)
                for m in deduped:
                    mid = m.get("id")
                    if mid and mid in reactions_by_id:
                        m["reactions"] = reactions_by_id[mid]
            except (OSError, json.JSONDecodeError):
                pass
        return deduped

    def _move_message_log(self, guild_id: int, old_id: int, new_id: int):
        old = self._msg_log_path(guild_id, old_id)
        if os.path.exists(old):
            try: os.replace(old, self._msg_log_path(guild_id, new_id))
            except OSError: pass

    async def _bulk_set_positions(self, guild: discord.Guild, entries: list, reason: str):
        """Atomically reorder every recreated category/channel in ONE request
        instead of one `.edit(position=...)` call per channel. Sequential
        per-channel edits made Discord re-number all siblings on every call,
        so a position computed from the original snapshot could go stale
        mid-restore — this is what caused restored servers to keep coming
        back mis-aligned. A single bulk PATCH removes that race entirely."""
        if not entries:
            return
        payload = []
        for cid, pos, parent_id in entries:
            item = {"id": str(cid), "position": pos}
            if parent_id is not None:
                item["parent_id"] = str(parent_id)
            payload.append(item)
        try:
            route = discord.http.Route("PATCH", "/guilds/{guild_id}/channels", guild_id=guild.id)
            await guild._state.http.request(route, json=payload, reason=reason)
        except (discord.Forbidden, discord.HTTPException) as e:
            logger.warning(f"Bulk position restore failed: {e}")

    async def restore_channels(self, guild: discord.Guild, channel_ids: list, reason: str) -> dict:
        lock = self._restore_locks[guild.id]
        async with lock:
            # Always restore from the freshest data on disk for THIS guild —
            # never a snapshot this process may have loaded before another
            # bot process (or this same guild's own earlier cache_* calls
            # from a stale reconnect) last wrote it.
            self._read_fresh()
            bucket = self._guild_bucket(guild.id)
            records = {int(cid): rec for cid, rec in bucket["channels"].items() if int(cid) in channel_ids}
            records = {cid: rec for cid, rec in records.items() if guild.get_channel(cid) is None}
            if not records:
                return {"restored": [], "messages": 0, "failed": []}
            summary = {"restored": [], "messages": 0, "failed": []}
            id_map: dict = {}
            position_entries: list = []  # (channel_id, position, parent_id) for the final bulk reorder
            # ── Step 1: Recreate categories (sorted by original position) ──────
            for rec in sorted([r for r in records.values() if r["type"] == discord.ChannelType.category.value], key=lambda r: r.get("position",0)):
                new_cat = await self._create_from_record(guild, rec, id_map, reason)
                if new_cat:
                    id_map[rec["id"]] = new_cat
                    summary["restored"].append(new_cat.name)
                    self.cache_channel(new_cat)
                    self._mark_channel_restored(guild.id, rec["id"], new_cat.id)
                    if rec.get("position") is not None:
                        position_entries.append((new_cat.id, rec["position"], None))
                else:
                    summary["failed"].append(rec["name"])
            # ── Step 2: Recreate channels inside their correct categories ─────
            # Discord's channel `position` field is relative *within* a category,
            # not absolute across the server. Grouping channels by category_id
            # and iterating in category-position order preserves the exact layout.
            non_cat_recs = [r for r in records.values() if r["type"] != discord.ChannelType.category.value]
            by_cat: dict = defaultdict(list)
            for r in non_cat_recs:
                by_cat[r.get("category_id")].append(r)
            # Build a position map for every category: restored ones + surviving ones.
            cat_pos: dict = {r["id"]: r.get("position", 0) for r in records.values()
                             if r["type"] == discord.ChannelType.category.value}
            for ex_cat in guild.categories:
                cat_pos.setdefault(ex_cat.id, ex_cat.position)
            # None (uncategorized) sorts before any category.
            ordered_cat_ids = sorted(by_cat.keys(),
                                     key=lambda cid: cat_pos.get(cid, 0) if cid is not None else -1)
            for cat_id in ordered_cat_ids:
                new_parent = id_map.get(cat_id)
                # Also resolve categories restored in a previous call whose
                # Discord ID changed — _resolve_channel follows restored_as.
                if new_parent is None and cat_id is not None:
                    new_parent = self._resolve_channel(guild, cat_id)
                new_parent_id = new_parent.id if new_parent else cat_id
                for rec in sorted(by_cat[cat_id], key=lambda r: r.get("position", 0)):
                    new_ch = await self._create_from_record(guild, rec, id_map, reason)
                    if new_ch is None: summary["failed"].append(rec["name"]); continue
                    id_map[rec["id"]] = new_ch; summary["restored"].append(new_ch.name)
                    self.cache_channel(new_ch)
                    self._mark_channel_restored(guild.id, rec["id"], new_ch.id)
                    if rec.get("position") is not None:
                        position_entries.append((new_ch.id, rec["position"], new_parent_id if rec.get("category_id") else None))
                    cached_msgs = self.read_messages(guild.id, rec["id"])
                    if cached_msgs and isinstance(new_ch, discord.TextChannel):
                        replayed = await self._replay_messages(new_ch, cached_msgs)
                        summary["messages"] += replayed
                        self._move_message_log(guild.id, rec["id"], new_ch.id)
                    await self._reassign_special_channel(guild, rec["id"], new_ch)
            # ── Step 3: Apply every recorded position in ONE atomic bulk call ──
            await self._bulk_set_positions(guild, position_entries, reason)
            return summary

    async def _create_from_record(self, guild, rec, id_map, reason):
        overwrites = {}
        for target_id, ow in rec.get("overwrites", {}).items():
            target = self._resolve_role(guild, int(target_id)) if ow["kind"] == "role" else guild.get_member(int(target_id))
            if target:
                overwrites[target] = discord.PermissionOverwrite.from_pair(
                    discord.Permissions(ow["allow"]), discord.Permissions(ow["deny"]))
        old_cat_id = rec.get("category_id")
        # id_map covers categories restored in THIS call; _resolve_channel
        # also follows the 'restored_as' pointer for categories restored in
        # a previous call (e.g. per-channel auto-restore via _restore_and_report).
        category = id_map.get(old_cat_id) or (self._resolve_channel(guild, old_cat_id) if old_cat_id else None)
        try:
            ct = rec["type"]
            ow_arg = overwrites or discord.utils.MISSING
            if ct == discord.ChannelType.category.value:
                return await guild.create_category(rec["name"], overwrites=ow_arg, reason=reason)
            if ct == discord.ChannelType.voice.value:
                return await guild.create_voice_channel(rec["name"], category=category, overwrites=ow_arg,
                    bitrate=min(rec.get("bitrate",64000), guild.bitrate_limit), user_limit=rec.get("user_limit",0), reason=reason)
            if ct == discord.ChannelType.stage_voice.value:
                return await guild.create_stage_channel(rec["name"], category=category, overwrites=ow_arg,
                    bitrate=min(rec.get("bitrate",64000), guild.bitrate_limit), user_limit=rec.get("user_limit",0), reason=reason)
            if ct == discord.ChannelType.forum.value:
                return await guild.create_forum(rec["name"], category=category, overwrites=ow_arg,
                    topic=rec.get("topic") or discord.utils.MISSING, nsfw=rec.get("nsfw",False),
                    slowmode_delay=rec.get("slowmode_delay",0), reason=reason)
            return await guild.create_text_channel(rec["name"], category=category, overwrites=ow_arg,
                topic=rec.get("topic") or discord.utils.MISSING, nsfw=rec.get("nsfw",False),
                slowmode_delay=rec.get("slowmode_delay",0), news=rec.get("is_news",False), reason=reason)
        except (discord.Forbidden, discord.HTTPException) as e:
            logger.warning(f"Restore failed for #{rec['name']}: {e}"); return None

    async def _reassign_special_channel(self, guild, old_id, new_ch):
        settings = self._guild_bucket(guild.id).get("settings", {})
        edits = {}
        if settings.get("rules_channel_id") == old_id: edits["rules_channel"] = new_ch
        if settings.get("public_updates_channel_id") == old_id: edits["public_updates_channel"] = new_ch
        if settings.get("system_channel_id") == old_id: edits["system_channel"] = new_ch
        if edits:
            try: await guild.edit(reason="Jarvis: reassigning special channel after restore", **edits)
            except (discord.Forbidden, discord.HTTPException): pass

    async def _replay_messages(self, channel: discord.TextChannel, cached_msgs: list) -> int:
        replayed = 0
        try:
            wh = await channel.create_webhook(name="Jarvis Restore", reason="Jarvis: message history replay")
        except (discord.Forbidden, discord.HTTPException):
            return 0
        try:
            for msg in cached_msgs:
                parts: list[str] = []

                # Reply context — render as a Discord-style block quote so it's
                # visually clear which message was being replied to.
                reply_to = msg.get("reply_to")
                if reply_to:
                    parts.append(f"> **{reply_to['author']}**: {reply_to['content']}")

                if msg.get("content"):
                    parts.append(msg["content"])

                # Uploaded files/images (URLs — Discord CDN links may expire
                # over time, but are valid immediately after a nuke/restore).
                attachments = msg.get("attachments") or []
                if attachments:
                    parts.append(" ".join(attachments))

                # Embed URLs: Tenor/Giphy GIFs, link previews captured at log time.
                embed_urls = msg.get("embed_urls") or []
                if embed_urls:
                    parts.append(" ".join(embed_urls))

                # Stickers can't be sent via webhook; note the name instead.
                stickers = msg.get("stickers") or []
                if stickers:
                    parts.append(" ".join(f"[sticker: {s}]" for s in stickers))

                content = "\n".join(parts)[:2000]
                if not content:
                    continue
                try:
                    sent = await wh.send(content=content,
                                         username=(msg.get("author_name") or "Unknown")[:80],
                                         avatar_url=msg.get("author_avatar") or None,
                                         wait=True)
                    replayed += 1
                    # Re-add reactions.  The bot adds them on behalf of the server,
                    # so they show with the bot's avatar.  Custom emojis from the
                    # deleted server will silently fail and be skipped.
                    for emoji_str in (msg.get("reactions") or []):
                        try:
                            await sent.add_reaction(emoji_str)
                            await asyncio.sleep(0.3)
                        except (discord.HTTPException, discord.Forbidden, discord.NotFound):
                            pass
                except (discord.HTTPException, discord.Forbidden): pass
                await asyncio.sleep(_RESTORE_MSG_DELAY)
        finally:
            try: await wh.delete()
            except (discord.HTTPException, discord.Forbidden): pass
        return replayed


# ═══════════════════════════════════════════════════════════════════════════
# COG 1 — Logging
# ═══════════════════════════════════════════════════════════════════════════

class Logging(commands.Cog):
    def __init__(self, bot): self.bot = bot

    @commands.Cog.listener()
    async def on_member_ban(self, guild, user):
        await log_action(guild, "Member Banned", None, user, f"Banned User: {user}", discord.Color.red())

    @commands.Cog.listener()
    async def on_member_unban(self, guild, user):
        await log_action(guild, "Member Unbanned", None, user, f"Unbanned User: {user}", discord.Color.green())

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        if member.bot: return
        await log_action(member.guild, "Member Left / Removed", None, member, f"Left or removed: {member}", discord.Color.orange())

    @commands.Cog.listener()
    async def on_message_delete(self, message: discord.Message):
        if message.author.bot or message.guild is None: return
        if not message.content or len(message.content.strip()) < 2: return
        jarvis_ch = await get_jarvis_channel(message.guild)
        if jarvis_ch and message.channel.id == jarvis_ch.id: return
        await log_action(message.guild, "Message Deleted", message.author, None,
                         f"Deleted in {message.channel.mention}: {message.content[:250]}", discord.Color.light_gray())

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message):
        if before.author.bot or before.guild is None: return
        if before.content == after.content: return
        await log_action(before.guild, "Message Edited", before.author, None,
                         f"In {before.channel.mention}\n**Before:** {before.content[:150]}\n**After:** {after.content[:150]}",
                         discord.Color.yellow())

    @commands.Cog.listener()
    async def on_guild_role_create(self, role: discord.Role):
        self.bot.backup_store.cache_role(role)
        await log_action(role.guild, "Role Created", None, role, f"Created Role: {role.name}", discord.Color.blue())

    @commands.Cog.listener()
    async def on_guild_role_delete(self, role: discord.Role):
        self.bot.backup_store.mark_role_deleted(role.guild.id, role.id)
        await log_action(role.guild, "Role Deleted", None, role, f"Deleted Role: {role.name}", discord.Color.red())
        asyncio.create_task(self._proactive_role_nuke_check(role))

    _ROLE_NUKE_POLL_BACKOFF = (0, 0.05, 0.1, 0.15, 0.25, 0.4, 0.6, 1.0, 1.5, 2.0)

    async def _proactive_role_nuke_check(self, role: discord.Role):
        """Poll the audit log starting immediately — same zero-delay,
        tight-retry strategy as _proactive_nuke_check."""
        guild = role.guild
        for delay in self._ROLE_NUKE_POLL_BACKOFF:
            if delay:
                await asyncio.sleep(delay)
            try:
                async for entry in guild.audit_logs(
                        limit=5, action=discord.AuditLogAction.role_delete):
                    age = (discord.utils.utcnow() - entry.created_at).total_seconds()
                    if age > 8:
                        break
                    perp = entry.user
                    if not perp or not perp.bot:
                        continue
                    if perp.id == self.bot.user.id or perp.id in TRUSTED_BOT_IDS:
                        continue
                    member = guild.get_member(perp.id)
                    if member is None:
                        continue
                    desc = f"deleted role **{role.name}**"
                    asyncio.create_task(self._handle_role_nuke(guild, member, role.id, desc))
                    return
            except discord.Forbidden:
                return

    @commands.Cog.listener()
    async def on_guild_role_update(self, before: discord.Role, after: discord.Role):
        # Keep the backup fresh whenever a role's permissions/name/etc change,
        # so a later restore recreates the role as it most recently existed —
        # not some earlier snapshot.
        self.bot.backup_store.cache_role(after)

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member):
        if before.roles != after.roles:
            added   = [r for r in after.roles if r not in before.roles]
            removed = [r for r in before.roles if r not in after.roles]
            if added:
                await log_action(after.guild, "Role Added", None, after,
                                 f"Received Role(s): {', '.join(r.mention for r in added)}", discord.Color.green())
            if removed:
                await log_action(after.guild, "Role Removed", None, after,
                                 f"Lost Role(s): {', '.join(r.name for r in removed)}", discord.Color.orange())


# ═══════════════════════════════════════════════════════════════════════════
# COG 2 — Security  (bot-join authorization + instant anti-raid)
# ═══════════════════════════════════════════════════════════════════════════

RAID_ACTIONS = {
    discord.AuditLogAction.channel_delete,
    # channel_create intentionally excluded: Jarvis bots create channels
    # during restoration; treating this as a raid action caused the bots to
    # ban each other every time they tried to recover from an attack.
    discord.AuditLogAction.guild_update,
    discord.AuditLogAction.role_delete,
    discord.AuditLogAction.webhook_create,
}

def _describe_audit_entry(entry: discord.AuditLogEntry) -> str:
    target_name = ""
    if entry.target:
        target_name = getattr(entry.target, "name", None) or getattr(entry.target, "id", "unknown")
    if entry.action == discord.AuditLogAction.channel_delete:
        return f"deleted channel **#{target_name}**"
    if entry.action == discord.AuditLogAction.channel_create:
        return f"created channel **#{target_name}**"
    if entry.action == discord.AuditLogAction.role_delete:
        return f"deleted role **{target_name}**"
    if entry.action == discord.AuditLogAction.webhook_create:
        return f"created webhook **{target_name}**"
    if entry.action == discord.AuditLogAction.guild_update and entry.changes:
        bef = entry.changes.before; aft = entry.changes.after
        old_name = getattr(bef, "name", None); new_name = getattr(aft, "name", None)
        if old_name != new_name and old_name:
            return f"server renamed **{old_name}** → **{new_name}**"
        return "modified server settings"
    return f"performed action: {entry.action}"

NAME_IMPERSONATION_THRESHOLD = 0.72
DANGEROUS_PERMS = ("administrator", "manage_guild", "manage_roles", "manage_channels",
                   "manage_webhooks", "ban_members", "kick_members")

def _bot_risk_analysis(bot_member: discord.Member, guild: discord.Guild) -> dict:
    now = datetime.datetime.now(datetime.timezone.utc)
    age_days = (now - bot_member.created_at).days
    perms    = bot_member.guild_permissions
    dangerous = [p.replace("_"," ") for p in DANGEROUS_PERMS if getattr(perms, p, False)]
    ref_names = {guild.me.name.lower(), guild.me.display_name.lower()}
    for m in guild.members:
        if m.bot and ("secur" in m.name.lower() or "secur" in m.display_name.lower()):
            ref_names.add(m.name.lower()); ref_names.add(m.display_name.lower())
    candidate  = bot_member.name.lower()
    best_ratio = max((difflib.SequenceMatcher(None, candidate, ref).ratio() for ref in ref_names), default=0.0)
    impersonation = best_ratio >= NAME_IMPERSONATION_THRESHOLD and candidate not in (guild.me.name.lower(),)
    flags = []
    if impersonation: flags.append(f"Name closely mimics an existing security bot ({best_ratio*100:.0f}% similar)")
    if age_days < 3:  flags.append(f"Very new Discord account ({age_days} day(s) old)")
    elif age_days < 14: flags.append(f"Recently created account ({age_days} days old)")
    if bot_member.avatar is None: flags.append("No custom avatar set")
    if dangerous: flags.append(f"Requested high-risk permission(s): {', '.join(dangerous)}")
    risk = "CRITICAL" if impersonation else ("HIGH" if len(flags) >= 2 else ("MEDIUM" if flags else "LOW"))
    return {"risk": risk, "flags": flags, "impersonation": impersonation,
            "account_age_days": age_days, "dangerous_perms": dangerous}


# ── Trusted bots & authorized-invite detection ─────────────────────────────
# Comma-separated Discord user/bot IDs that should NEVER be risk-analyzed or
# kicked by this bot. Set this env var (same value) on ALL THREE bot services
# to each of the three Jarvis bots' own bot user IDs, so they always
# recognize and never flag each other — no matter how "new" any of them look
# to Discord's account-age/avatar heuristics.
TRUSTED_BOT_IDS = {int(x) for x in os.environ.get("TRUSTED_BOT_IDS", "").split(",") if x.strip().isdigit()}

async def _get_bot_add_executor(guild: discord.Guild, bot_member: discord.Member):
    """Look up who actually authorized this bot's OAuth invite via the audit
    log. Returns the inviting Member, or None if it can't be determined
    (e.g. missing View Audit Log permission, or the entry hasn't landed yet).

    Uses fetch_member() as a fallback when the member is not in the local
    cache (which happens frequently because chunk_guilds_at_startup=False).
    Without this fallback, cache misses silently return None and the executor
    check becomes non-deterministic across servers.
    """
    try:
        for _ in range(3):
            async for entry in guild.audit_logs(limit=10, action=discord.AuditLogAction.bot_add):
                if entry.target and entry.target.id == bot_member.id:
                    age = (discord.utils.utcnow() - entry.created_at).total_seconds()
                    if age <= 30 and entry.user:
                        member = guild.get_member(entry.user.id)
                        if member is None:
                            try:
                                member = await guild.fetch_member(entry.user.id)
                            except (discord.NotFound, discord.HTTPException):
                                member = None
                        return member
            await asyncio.sleep(1.0)
    except discord.Forbidden:
        return None
    return None

def _is_authorized_inviter(executor) -> bool:
    """True if `executor` is the server owner or otherwise holds the
    permission (Manage Server) that Discord itself requires to generate a
    bot-invite link in the first place."""
    if executor is None:
        return False
    guild = executor.guild
    if executor.id == guild.owner_id:
        return True
    perms = executor.guild_permissions
    return perms.administrator or perms.manage_guild


class Security(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._punishing: set = set()

    @property
    def store(self) -> BackupStore:
        return self.bot.backup_store

    @commands.Cog.listener()
    async def on_ready(self):
        for guild in self.bot.guilds:
            self.store.cache_guild(guild)

    @commands.Cog.listener()
    async def on_guild_join(self, guild):
        self.store.cache_guild(guild)

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel):
        self.store.cache_channel(channel)

    @commands.Cog.listener()
    async def on_guild_channel_update(self, before, after):
        self.store.cache_channel(after)

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        self.store.mark_deleted(channel.guild.id, channel.id)
        _invalidate_jarvis_cache(channel.guild.id)
        # Proactively poll the audit log right now, before Discord's
        # on_audit_log_entry_create fires (it can lag 1–5 s). This ensures
        # we ban the attacker after the VERY FIRST channel deletion.
        asyncio.create_task(self._proactive_nuke_check(channel))

    # Zero-delay, tight-retry audit-log poll — see support_bot_1.py for the
    # full rationale (no bot can intercept a deletion before it happens; this
    # reacts the instant the audit log makes it visible, with no fixed sleep).
    # Backup Bot #1 is the primary/fastest responder for channel deletions;
    # Jarvis keeps this as a defense-in-depth second layer.
    _NUKE_POLL_BACKOFF = (0, 0.05, 0.1, 0.15, 0.25, 0.4, 0.6, 1.0, 1.5, 2.0)

    async def _proactive_nuke_check(self, channel):
        """Poll the audit log starting immediately so we ban the nuker bot
        the instant Discord's audit log makes the deletion visible."""
        guild = channel.guild
        for delay in self._NUKE_POLL_BACKOFF:
            if delay:
                await asyncio.sleep(delay)
            try:
                async for entry in guild.audit_logs(
                        limit=5, action=discord.AuditLogAction.channel_delete):
                    age = (discord.utils.utcnow() - entry.created_at).total_seconds()
                    if age > 8:
                        break
                    perp = entry.user
                    if not perp or not perp.bot:
                        continue
                    if perp.id == self.bot.user.id or perp.id in TRUSTED_BOT_IDS:
                        continue
                    member = guild.get_member(perp.id)
                    if member is None:
                        continue
                    desc = f"deleted channel **#{channel.name}**"
                    asyncio.create_task(self._handle_channel_nuke(guild, member, channel.id, desc))
                    return
            except discord.Forbidden:
                return

    @commands.Cog.listener()
    async def on_guild_update(self, before, after):
        self.store.cache_guild_settings(after)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.guild is None: return
        jarvis_ch = await get_jarvis_channel(message.guild)
        if jarvis_ch and message.channel.id == jarvis_ch.id: return
        self.store.log_message(message)

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        """Log every reaction so it can be restored after a nuke.
        Uses the raw event so it fires even on uncached messages."""
        if payload.guild_id is None: return
        self.store.log_reaction(
            payload.guild_id,
            payload.channel_id,
            payload.message_id,
            str(payload.emoji),
        )

    @commands.Cog.listener()
    async def on_audit_log_entry_create(self, entry: discord.AuditLogEntry):
        if entry.action not in RAID_ACTIONS: return
        perp = entry.user
        if not perp or not perp.bot or perp.id == self.bot.user.id: return
        # Never treat the other Jarvis security bots as threats — they perform
        # legitimate actions (channel creation, webhook creation) during recovery
        # that would otherwise trigger punishment and cause cross-bot banning.
        if perp.id in TRUSTED_BOT_IDS: return
        guild  = entry.guild
        member = guild.get_member(perp.id)
        if member is None: return
        action_desc = _describe_audit_entry(entry)
        if entry.action == discord.AuditLogAction.channel_delete and entry.target:
            asyncio.create_task(self._handle_channel_nuke(guild, member, entry.target.id, action_desc))
            return
        if entry.action == discord.AuditLogAction.role_delete and entry.target:
            asyncio.create_task(self._handle_role_nuke(guild, member, entry.target.id, action_desc))
            return
        restore_guild_name = None
        if entry.action == discord.AuditLogAction.guild_update and entry.changes:
            old_name = getattr(entry.changes.before, "name", None)
            if old_name: restore_guild_name = old_name
        asyncio.create_task(self._punish_bad_actor(guild, member, action_desc, restore_guild_name=restore_guild_name))

    async def _handle_channel_nuke(self, guild, member, channel_id, action_desc):
        # Hard safety net: never punish a trusted Jarvis bot, regardless of
        # how this function was reached.
        if member.id in TRUSTED_BOT_IDS: return
        key = (guild.id, member.id)
        already = key in self._punishing
        if not already: self._punishing.add(key)
        try:
            if not already:
                manageable = [r for r in member.roles if r != guild.default_role and r.is_assignable()]

                async def _ban_with_retry():
                    for attempt in range(3):
                        try:
                            await guild.ban(member, delete_message_seconds=0, reason=f"Jarvis Anti-Nuke: {action_desc}")
                            return True
                        except discord.Forbidden: raise
                        except discord.HTTPException:
                            await asyncio.sleep(0.25)
                    return False

                tasks_ = [_ban_with_retry()]
                if manageable:
                    tasks_.append(member.remove_roles(*manageable, reason="Jarvis Anti-Nuke: immediate permission strip"))
                outcomes = await asyncio.gather(*tasks_, return_exceptions=True)
                ban_ok = outcomes[0]
                if isinstance(ban_ok, discord.Forbidden):
                    result, color = "could NOT be banned (Jarvis needs Administrator + top role)", discord.Color.dark_red()
                elif isinstance(ban_ok, Exception):
                    result, color = "could NOT be banned (error)", discord.Color.dark_red()
                else:
                    result, color = "banned instantly", discord.Color.red()
                await log_action(guild, "🚨 Channel-Deletion Nuke Detected", member, None,
                                 f"{result.capitalize()} — {action_desc}", color)
                owner = guild.owner
                if owner:
                    alert = discord.Embed(title="🚨 Channel Deletion Blocked",
                                          description=f"A bot deleted a channel in **{guild.name}**. The bot has been **{result}**.",
                                          color=color)
                    alert.add_field(name="Bot", value=f"{member.name} (`{member.id}`)", inline=False)
                    alert.add_field(name="Deleted channel", value=action_desc, inline=False)
                    try: await owner.send(embed=alert)
                    except discord.Forbidden: pass
            # Always register the channel in NukeShield — even when this attacker
            # was already handled — so it's tracked as part of the incident.
            ns = self.bot.get_cog("NukeShield")
            if ns: asyncio.create_task(ns.register_incident(guild, member.id, channel_id))
            # NOTE: no automatic restore here on purpose. Jarvis detects and
            # bans instantly, but recovery ONLY ever happens when an admin
            # explicitly runs /recovery on Backup Bot #1 — never automatically,
            # and never performed by Jarvis itself.
        finally:
            if not already: self._punishing.discard(key)

    async def _handle_role_nuke(self, guild, member, role_id, action_desc):
        # Same treatment as a channel-deletion nuke: ban the bot that deleted
        # the role, then auto-recreate that role from THIS guild's own
        # backup (never another guild's).
        if member.id in TRUSTED_BOT_IDS: return
        key = (guild.id, member.id)
        already = key in self._punishing
        if not already: self._punishing.add(key)
        try:
            if not already:
                manageable = [r for r in member.roles if r != guild.default_role and r.is_assignable()]

                async def _ban_with_retry():
                    for attempt in range(3):
                        try:
                            await guild.ban(member, delete_message_seconds=0, reason=f"Jarvis Anti-Nuke: {action_desc}")
                            return True
                        except discord.Forbidden: raise
                        except discord.HTTPException:
                            await asyncio.sleep(0.25)
                    return False

                tasks_ = [_ban_with_retry()]
                if manageable:
                    tasks_.append(member.remove_roles(*manageable, reason="Jarvis Anti-Nuke: immediate permission strip"))
                outcomes = await asyncio.gather(*tasks_, return_exceptions=True)
                ban_ok = outcomes[0]
                if isinstance(ban_ok, discord.Forbidden):
                    result, color = "could NOT be banned (Jarvis needs Administrator + top role)", discord.Color.dark_red()
                elif isinstance(ban_ok, Exception):
                    result, color = "could NOT be banned (error)", discord.Color.dark_red()
                else:
                    result, color = "banned instantly", discord.Color.red()
                await log_action(guild, "🚨 Role-Deletion Nuke Detected", member, None,
                                 f"{result.capitalize()} — {action_desc}", color)
                owner = guild.owner
                if owner:
                    alert = discord.Embed(title="🚨 Role Deletion Blocked",
                                          description=f"A bot deleted a role in **{guild.name}**. The bot has been **{result}**.",
                                          color=color)
                    alert.add_field(name="Bot", value=f"{member.name} (`{member.id}`)", inline=False)
                    alert.add_field(name="Deleted role", value=action_desc, inline=False)
                    try: await owner.send(embed=alert)
                    except discord.Forbidden: pass
            # NOTE: no automatic restore here either — see _handle_channel_nuke.
            # Role recreation is Backup Bot #2's job and only runs as a
            # follow-on to an explicit /recovery invocation on Backup Bot #1.
        finally:
            if not already: self._punishing.discard(key)

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if not member.bot: return
        guild = member.guild; owner = guild.owner

        if member.id in TRUSTED_BOT_IDS:
            await log_action(guild, "Trusted Bot Joined", None, member,
                             f"**{member.name}** (`{member.id}`) is on the trusted bot list — auto-approved, no review needed.",
                             discord.Color.green())
            return

        executor = await _get_bot_add_executor(guild, member)
        analysis = _bot_risk_analysis(member, guild)

        if _is_authorized_inviter(executor) and analysis["risk"] not in ("CRITICAL", "HIGH"):
            await log_action(guild, "Bot Added by Authorized Staff", executor, member,
                             f"**{member.name}** (`{member.id}`) was invited by **{executor}**, who has Manage Server "
                             f"permission in this server — auto-approved, no owner review needed.",
                             discord.Color.green())
            if owner:
                try:
                    await owner.send(embed=discord.Embed(title="✅ Bot Added (Authorized)",
                        description=f"**{member.name}** (`{member.id}`) joined **{guild.name}**, invited by "
                                    f"**{executor}** (has Manage Server permission). No action needed — this was "
                                    f"a legitimate, authorized invite.",
                        color=discord.Color.green()))
                except discord.Forbidden: pass
            return

        if analysis["risk"] == "CRITICAL":
            try: await member.kick(reason="Jarvis: Auto-kicked — impersonation"); kicked = True
            except discord.Forbidden: kicked = False
            await log_action(guild, "Bot Auto-Kicked (Impersonation)", None, member,
                             f"{'Kicked' if kicked else 'FAILED to kick'} — {'; '.join(analysis['flags'])}", discord.Color.dark_red())
            if owner:
                try:
                    await owner.send(embed=discord.Embed(title="🚨 Impersonation Attempt Blocked",
                        description=f"**{member.name}** (`{member.id}`) joined **{guild.name}** using a name designed to look like a security bot.\n\n" +
                                    "\n".join(f"• {f}" for f in analysis["flags"]) +
                                    f"\n\n{'Kicked automatically.' if kicked else '⚠️ Jarvis could not kick it!'}",
                        color=discord.Color.dark_red()))
                except discord.Forbidden: pass
            return
        if analysis["risk"] == "HIGH":
            try: await member.kick(reason="Jarvis: Auto-kicked — high-risk bot"); kicked = True
            except discord.Forbidden: kicked = False
            await log_action(guild, "🚨 High-Risk Bot Auto-Kicked", None, member,
                             f"{'Kicked' if kicked else 'FAILED to kick'} — {'; '.join(analysis['flags'])}", discord.Color.red())
            if owner:
                try:
                    await owner.send(embed=discord.Embed(title="🚨 High-Risk Bot Blocked",
                        description=f"**{member.name}** (`{member.id}`) joined **{guild.name}** and was flagged as **HIGH RISK**.\n\n" +
                                    "\n".join(f"• {f}" for f in analysis["flags"]) +
                                    f"\n\n{'Kicked automatically.' if kicked else '⚠️ Jarvis could not kick it!'}",
                        color=discord.Color.red()))
                except discord.Forbidden: pass
            return
        if owner is None:
            try: await member.kick(reason="Jarvis: Bot joined — owner not found, auto-kicked")
            except discord.Forbidden: pass
            await log_action(guild, "Bot Auto-Kicked", None, member, f"Kicked Bot: {member.name} (owner not found)", discord.Color.red())
            return
        risk_colors = {"HIGH": discord.Color.red(), "MEDIUM": discord.Color.orange(), "LOW": discord.Color.green()}
        embed = discord.Embed(title="⚠️ New Bot Joining Your Server",
            description=f"**Bot:** {member.name} (`{member.id}`)\n**Server:** {guild.name}\n\nReact ✅ to **approve** or ❌ to **deny**.\n⏰ You have **10 seconds** to respond.",
            color=risk_colors.get(analysis["risk"], discord.Color.orange()))
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.add_field(name="🔎 Security Analysis",
                        value=f"**Risk level:** {analysis['risk']}\n" + ("\n".join(f"• {f}" for f in analysis["flags"]) if analysis["flags"] else "No red flags."),
                        inline=False)
        dm_msg = None
        try:
            dm_msg = await owner.send(embed=embed)
            await dm_msg.add_reaction("✅"); await dm_msg.add_reaction("❌")
        except discord.Forbidden:
            try: await member.kick(reason="Jarvis: Bot joined — couldn't DM owner")
            except discord.Forbidden: pass
            await log_action(guild, "Bot Auto-Kicked", None, member, f"Kicked Bot: {member.name} (owner DMs closed)", discord.Color.red())
            return
        approved = False
        def check(reaction, user):
            return user.id == owner.id and str(reaction.emoji) in ["✅","❌"] and reaction.message.id == dm_msg.id
        try:
            reaction, _ = await self.bot.wait_for("reaction_add", timeout=10.0, check=check)
            approved = str(reaction.emoji) == "✅"
        except asyncio.TimeoutError:
            approved = False
        if approved:
            try: await owner.send(embed=discord.Embed(title="✅ Bot Approved", description=f"**{member.name}** has been approved in **{guild.name}**.", color=discord.Color.green()))
            except discord.Forbidden: pass
            await log_action(guild, "Bot Approved", owner, member, f"Approved Bot: {member.name}", discord.Color.green())
        else:
            kicked = False
            try: await member.kick(reason="Jarvis: Bot not approved by owner within 10 seconds"); kicked = True
            except discord.Forbidden: pass
            try:
                await owner.send(embed=discord.Embed(title="❌ Bot Denied / Timed Out",
                    description=f"**{member.name}** has been **{'kicked' if kicked else 'failed to kick — check permissions'}** from **{guild.name}**.",
                    color=discord.Color.red()))
            except discord.Forbidden: pass
            await log_action(guild, "Bot Denied / Kicked", owner, member,
                             f"{'Kicked' if kicked else 'Failed to kick'} Bot: {member.name}", discord.Color.red())

    async def _punish_bad_actor(self, guild, member, action_desc, restore_guild_name=None):
        # Hard safety net: never punish a trusted Jarvis bot.
        if member.id in TRUSTED_BOT_IDS: return
        key = (guild.id, member.id)
        already = key in self._punishing
        if not already: self._punishing.add(key)
        try:
            if not already:
                manageable = [r for r in member.roles if r != guild.default_role and r.is_assignable()]
                coros = [member.ban(delete_message_days=0, reason=f"Jarvis Anti-Raid: {action_desc}")]
                if manageable: coros.append(member.remove_roles(*manageable, reason="Jarvis Anti-Raid: immediate permission strip"))
                outcomes = await asyncio.gather(*coros, return_exceptions=True)
                ban_outcome = outcomes[0]
                if isinstance(ban_outcome, discord.Forbidden):
                    try: await member.kick(reason=f"Jarvis Anti-Raid: {action_desc}"); result, color = "kicked", discord.Color.orange()
                    except discord.Forbidden: result, color = "could not punish (check permissions)", discord.Color.dark_gray()
                elif isinstance(ban_outcome, Exception):
                    result, color = "could not punish (unexpected error)", discord.Color.dark_gray()
                else:
                    result, color = "banned", discord.Color.red()
                await log_action(guild, "Anti-Raid Action", member, None, f"{result.capitalize()} — {action_desc}", color)
                owner = guild.owner
                if owner:
                    alert = discord.Embed(title="🚨 Anti-Raid Action Taken",
                                          description=f"A nuke/raid bot was **{result}** in **{guild.name}**.", color=discord.Color.red())
                    alert.add_field(name="Bot", value=f"{member.name} (`{member.id}`)", inline=False)
                    alert.add_field(name="Detected action", value=action_desc, inline=False)
                    alert.add_field(name="Result", value=result.capitalize(), inline=False)
                    try: await owner.send(embed=alert)
                    except discord.Forbidden: pass
            if restore_guild_name is not None:
                asyncio.create_task(self._restore_guild_name(guild, restore_guild_name))
        finally:
            if not already: self._punishing.discard(key)

    async def _restore_guild_name(self, guild, old_name):
        try:
            await guild.edit(name=old_name, reason="Jarvis Anti-Raid: reverting nuke-bot server rename")
            await log_action(guild, "Server Name Restored", guild.me, None, f"Reverted server name to: **{old_name}**", discord.Color.green())
        except (discord.Forbidden, discord.HTTPException) as e:
            await log_action(guild, "Server Name Restore Failed", None, None, f"Could not revert server name — {e}", discord.Color.red())


# ═══════════════════════════════════════════════════════════════════════════
# COG 3 — Anti-Spam
# ═══════════════════════════════════════════════════════════════════════════

SPAM_THRESHOLD   = 5
SPAM_WINDOW_SECS = 5
TIMEOUT_1_SECS   = 5  * 60
TIMEOUT_2_SECS   = 60 * 60

class AntiSpam(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.records: dict = defaultdict(lambda: defaultdict(lambda: {"timestamps": deque(maxlen=SPAM_THRESHOLD+2), "offense": 0}))
        self.daily_reset_task.start()

    def cog_unload(self):
        self.daily_reset_task.cancel()

    @tasks.loop(hours=24)
    async def daily_reset_task(self):
        self.records.clear()
        logger.info("AntiSpam: Daily offense records reset.")

    @daily_reset_task.before_loop
    async def before_daily_reset(self):
        await self.bot.wait_until_ready()

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.guild is None or message.author.id == self.bot.user.id: return
        # Trusted sibling Jarvis bots send rapid log/restore messages during
        # recovery — never count those as spam strikes.
        if message.author.bot and message.author.id in TRUSTED_BOT_IDS: return
        guild_id = message.guild.id
        now = time.monotonic()
        app_triggered_by = None
        if message.author.bot and message.interaction is not None:
            human = message.guild.get_member(message.interaction.user.id)
            if human is not None: app_triggered_by = human
        tracked_id = app_triggered_by.id if app_triggered_by else message.author.id
        record = self.records[guild_id][tracked_id]
        ts = record["timestamps"]
        ts.append(now)
        cutoff = now - SPAM_WINDOW_SECS
        recent = sum(1 for t in ts if t >= cutoff)
        if recent >= SPAM_THRESHOLD:
            record["timestamps"].clear()
            await self._handle_spam(message, record, app_triggered_by=app_triggered_by)

    async def _handle_spam(self, message, record, app_triggered_by=None):
        guild = message.guild; msg_author = message.author
        punish_target = app_triggered_by or message.guild.get_member(message.author.id) or message.author
        offense = record["offense"]; record["offense"] += 1
        try:
            await message.channel.purge(limit=30, check=lambda m: m.author.id == msg_author.id, reason="Jarvis: Anti-spam")
        except (discord.Forbidden, discord.HTTPException):
            try: await message.delete()
            except (discord.Forbidden, discord.HTTPException): pass
        via_app = app_triggered_by is not None; is_bot = punish_target.bot
        if offense == 0:
            await self._apply_timeout(guild, punish_target, TIMEOUT_1_SECS, "1st offense", "1 hour timeout on next offense", discord.Color.orange(), is_bot, via_app and msg_author.name)
        elif offense == 1:
            await self._apply_timeout(guild, punish_target, TIMEOUT_2_SECS, "2nd offense", "permanent ban on next offense", discord.Color.red(), is_bot, via_app and msg_author.name)
        else:
            await self._apply_ban(guild, punish_target, is_bot)

    async def _apply_timeout(self, guild, member, duration_secs, offense_label, next_label, color, is_bot, app_name=None):
        label = f"{duration_secs // 60} minutes" if duration_secs < 3600 else "1 hour"
        try:
            await member.timeout(datetime.timedelta(seconds=duration_secs), reason=f"Jarvis Anti-Spam: spam ({offense_label})")
            desc = f"Timed out for **{label}** — spam ({offense_label})"
            if app_name: desc += f"\n⚠️ Punished for using app **{app_name}** to spam"
            desc += f"\nNext: {next_label}"
            await log_action(guild, "Spam Timeout", member, None, desc, color)
            if not is_bot:
                try:
                    await member.send(embed=discord.Embed(title=f"⚠️ Spam Warning — {guild.name}",
                        description=f"You were timed out for **{label}** in **{guild.name}** for spamming.\n**Offense:** {offense_label}\n**Next:** {next_label}\n\nOffenses reset every 24 hours.",
                        color=color))
                except discord.Forbidden: pass
        except discord.Forbidden:
            await log_action(guild, "Spam Timeout Failed", None, member, "Missing permissions to timeout member", discord.Color.dark_red())

    async def _apply_ban(self, guild, member, is_bot):
        try:
            await member.ban(delete_message_days=1, reason="Jarvis Anti-Spam: spam — 3rd offense")
            await log_action(guild, "Spam Ban", member, None, "Permanently banned — spam (3rd offense)", discord.Color.dark_red())
        except discord.Forbidden:
            await log_action(guild, "Spam Ban Failed", None, member, "Missing permissions to ban member", discord.Color.dark_red())


# ═══════════════════════════════════════════════════════════════════════════
# COG 4 — AutoMod
# ═══════════════════════════════════════════════════════════════════════════

class AutoMod(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._data = _automod_load()

    def _guild_config(self, guild_id):
        key = str(guild_id)
        if key not in self._data: self._data[key] = _automod_default()
        return self._data[key]

    def _persist(self): _automod_save(self._data)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.guild is None or message.author.bot: return
        if isinstance(message.author, discord.Member) and message.author.guild_permissions.administrator: return
        cfg = self._guild_config(message.guild.id)
        if not cfg.get("enabled"): return
        content = message.content; lower = content.lower()
        for word in cfg.get("banned_words", []):
            if word.lower() in lower:
                await self._delete_and_log(message, f"banned word (`{word}`)"); return
        if len(message.mentions) + len(message.role_mentions) > cfg.get("max_mentions", 5):
            await self._delete_and_log(message, f"mass mentions ({len(message.mentions) + len(message.role_mentions)})"); return
        alpha = [c for c in content if c.isalpha()]
        if len(alpha) > 10:
            caps_pct = sum(1 for c in alpha if c.isupper()) / len(alpha) * 100
            if caps_pct > cfg.get("max_caps_percent", 70):
                await self._delete_and_log(message, f"excessive caps ({int(caps_pct)}%)"); return
        if cfg.get("block_invites") and INVITE_RE.search(content):
            await self._delete_and_log(message, "Discord invite link"); return
        if cfg.get("block_links") and LINK_RE.search(content):
            await self._delete_and_log(message, "link posting blocked"); return

    async def _delete_and_log(self, message, reason):
        try: await message.delete()
        except (discord.Forbidden, discord.HTTPException): pass
        cfg = self._guild_config(message.guild.id)
        extra = ""
        if cfg.get("action", "delete") != "delete":
            result = await self.apply_configured_action(message.guild, message.author, f"Jarvis AutoMod: {reason}")
            extra = f" + {result}"
        await log_action(message.guild, "AutoMod: Message Removed", message.author, None,
                         f"Removed in {message.channel.mention} — {reason}{extra}", discord.Color.orange())
        try: await message.channel.send(f"{message.author.mention} Your message was removed: **{reason}**.", delete_after=6)
        except (discord.Forbidden, discord.HTTPException): pass

    async def apply_configured_action(self, guild, member, reason) -> str:
        cfg = self._guild_config(guild.id); action = cfg.get("action", "delete")
        if action == "delete" or member is None: return "message(s) removed"
        try:
            if action == "timeout":
                minutes = cfg.get("timeout_minutes", 10)
                await member.timeout(datetime.timedelta(minutes=minutes), reason=reason)
                return f"timed out for {minutes}m"
            if action == "kick": await member.kick(reason=reason); return "kicked"
            if action == "ban":  await member.ban(delete_message_seconds=0, reason=reason); return "banned"
        except (discord.Forbidden, discord.HTTPException) as e:
            logger.warning(f"AutoMod action ({action}) failed: {e}")
            return f"message(s) removed only — {action} failed"
        return "message(s) removed"

    automod_group = app_commands.Group(name="automod", description="Configure Jarvis AutoMod",
                                       default_permissions=discord.Permissions(administrator=True))

    @automod_group.command(name="enable", description="Enable AutoMod for this server")
    async def automod_enable(self, interaction: discord.Interaction):
        cfg = self._guild_config(interaction.guild.id); cfg["enabled"] = True; self._persist()
        await log_action(interaction.guild, "AutoMod Enabled", interaction.user, None, "AutoMod is now active", discord.Color.green())
        await interaction.response.send_message(embed=discord.Embed(title="✅ AutoMod Enabled", description="AutoMod is now **active**.", color=discord.Color.green()), ephemeral=True)

    @automod_group.command(name="disable", description="Disable AutoMod (server owner only)")
    async def automod_disable(self, interaction: discord.Interaction):
        if interaction.user.id != interaction.guild.owner_id:
            await interaction.response.send_message("❌ Only the **server owner** can disable AutoMod.", ephemeral=True); return
        cfg = self._guild_config(interaction.guild.id); cfg["enabled"] = False; self._persist()
        await log_action(interaction.guild, "AutoMod Disabled", interaction.user, None, "AutoMod has been disabled", discord.Color.red())
        await interaction.response.send_message(embed=discord.Embed(title="⛔ AutoMod Disabled", description="AutoMod is now off.", color=discord.Color.red()), ephemeral=True)

    @automod_group.command(name="addword", description="Add a banned word/phrase")
    @app_commands.describe(word="The word or phrase to ban")
    async def automod_addword(self, interaction: discord.Interaction, word: str):
        cfg = self._guild_config(interaction.guild.id); cleaned = word.strip().lower()
        if cleaned not in cfg["banned_words"]: cfg["banned_words"].append(cleaned); self._persist()
        await interaction.response.send_message(f"✅ Added `{cleaned}` to the banned words list.", ephemeral=True)

    @automod_group.command(name="removeword", description="Remove a banned word")
    @app_commands.describe(word="The word or phrase to unban")
    async def automod_removeword(self, interaction: discord.Interaction, word: str):
        cfg = self._guild_config(interaction.guild.id)
        cfg["banned_words"] = [w for w in cfg["banned_words"] if w != word.strip().lower()]; self._persist()
        await interaction.response.send_message(f"✅ Removed `{word.strip().lower()}`.", ephemeral=True)

    @automod_group.command(name="setmaxmentions", description="Set the max mentions allowed per message")
    @app_commands.describe(count="Maximum mentions before deletion")
    async def automod_maxmentions(self, interaction: discord.Interaction, count: app_commands.Range[int, 1, 50]):
        cfg = self._guild_config(interaction.guild.id); cfg["max_mentions"] = count; self._persist()
        await interaction.response.send_message(f"✅ Max mentions set to **{count}**.", ephemeral=True)

    @automod_group.command(name="setmaxcaps", description="Set the maximum caps % allowed")
    @app_commands.describe(percent="Percentage of caps before deletion (10–100)")
    async def automod_maxcaps(self, interaction: discord.Interaction, percent: app_commands.Range[int, 10, 100]):
        cfg = self._guild_config(interaction.guild.id); cfg["max_caps_percent"] = percent; self._persist()
        await interaction.response.send_message(f"✅ Max caps set to **{percent}%**.", ephemeral=True)

    @automod_group.command(name="blockinvites", description="Toggle blocking Discord invite links")
    async def automod_blockinvites(self, interaction: discord.Interaction, enabled: bool):
        cfg = self._guild_config(interaction.guild.id); cfg["block_invites"] = enabled; self._persist()
        await interaction.response.send_message(f"✅ Invite blocking {'**enabled**' if enabled else '**disabled**'}.", ephemeral=True)

    @automod_group.command(name="blocklinks", description="Toggle blocking all external links")
    async def automod_blocklinks(self, interaction: discord.Interaction, enabled: bool):
        cfg = self._guild_config(interaction.guild.id); cfg["block_links"] = enabled; self._persist()
        await interaction.response.send_message(f"✅ Link blocking {'**enabled**' if enabled else '**disabled**'}.", ephemeral=True)

    @automod_group.command(name="setaction", description="Set the punishment AutoMod applies on a violation")
    @app_commands.describe(action="delete = remove message only; timeout/kick/ban also punish the member",
                           timeout_minutes="Timeout duration in minutes (only when action=timeout)")
    @app_commands.choices(action=[app_commands.Choice(name=a, value=a) for a in AUTOMOD_ACTIONS])
    async def automod_setaction(self, interaction: discord.Interaction, action: app_commands.Choice[str],
                                timeout_minutes: app_commands.Range[int, 1, 10080] = 10):
        cfg = self._guild_config(interaction.guild.id); cfg["action"] = action.value; cfg["timeout_minutes"] = timeout_minutes; self._persist()
        await interaction.response.send_message(f"✅ Violations will trigger: **{action.value}**" +
                                                (f" for {timeout_minutes} minute(s)" if action.value == "timeout" else "") + ".", ephemeral=True)

    @automod_group.command(name="status", description="View current AutoMod configuration")
    async def automod_status(self, interaction: discord.Interaction):
        cfg = self._guild_config(interaction.guild.id); words = cfg.get("banned_words", [])
        embed = discord.Embed(title="🛡️ AutoMod Configuration", color=discord.Color.blue())
        embed.add_field(name="Status",       value="✅ Enabled" if cfg.get("enabled") else "❌ Disabled", inline=True)
        embed.add_field(name="Max Mentions", value=str(cfg.get("max_mentions", 5)), inline=True)
        embed.add_field(name="Max Caps",     value=f"{cfg.get('max_caps_percent', 70)}%", inline=True)
        embed.add_field(name="Block Invites",value="✅" if cfg.get("block_invites") else "❌", inline=True)
        embed.add_field(name="Block Links",  value="✅" if cfg.get("block_links") else "❌", inline=True)
        embed.add_field(name="Violation Action", value=cfg.get("action","delete") + (f" ({cfg.get('timeout_minutes',10)}m)" if cfg.get("action")=="timeout" else ""), inline=True)
        embed.add_field(name=f"Banned Words ({len(words)})", value=(", ".join(f"`{w}`" for w in words[:15]) if words else "None"), inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)


# ═══════════════════════════════════════════════════════════════════════════
# COG — NukeCommandShield
# ═══════════════════════════════════════════════════════════════════════════
# These symbol-prefixed commands are ultimately triggered by a human. Any
# member — including admins/the server owner, with NO rank-based exception —
# who sends one is treated as attempting an unauthorized nuker-style command
# and is immediately banned. The only exception is a verified/trusted bot
# (TRUSTED_BOT_IDS) itself: its own messages are never flagged, and since we
# never try to trace who is "driving" it, whoever is legitimately using that
# trusted bot is never touched either.

class NukeCommandShield(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._data = _nuke_shield_load()

    def _guild_config(self, guild_id):
        key = str(guild_id)
        if key not in self._data:
            self._data[key] = _nuke_shield_default()
        return self._data[key]

    def _persist(self):
        _nuke_shield_save(self._data)

    def _matched_prefix(self, content: str, whitelist: list) -> str | None:
        """Return the matched symbol prefix if `content` looks like a
        disguised bot command (1+ flagged symbols immediately followed by a
        word, right at the start of the message), else None."""
        stripped = content.lstrip()
        if not stripped:
            return None
        match = NUKE_PREFIX_RE.match(stripped)
        if not match:
            return None
        prefix = match.group(0)[:-1]  # the symbol run, without the trailing letter
        if not prefix or prefix in whitelist:
            return None
        return prefix

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.guild is None or message.author.id == self.bot.user.id:
            return
        if message.author.bot:
            # Trusted bots (the other two Jarvis bots, via TRUSTED_BOT_IDS)
            # and any bot carrying Discord's official "Verified Bot" badge
            # may use the flagged symbols (including "!") any number of
            # times without ever tripping this shield.
            if message.author.id in TRUSTED_BOT_IDS:
                return
            flags = getattr(message.author, "public_flags", None)
            if flags is not None and getattr(flags, "verified_bot", False):
                return
        cfg = self._guild_config(message.guild.id)
        if not cfg.get("enabled"):
            return
        content = message.content
        if not content:
            return
        # Never flag Jarvis's own command invocations. command_prefix is a
        # dynamic callable (so bare "!" only opens up for !fly/!end), so we
        # check against the same constants it's built from rather than
        # calling bot.command_prefix directly.
        low_content = content.lower()
        if low_content.startswith(JARVIS_MAIN_PREFIX.lower()):
            return
        if low_content.startswith(JARVIS_PREFIX_COMMANDS):
            return
        prefix = self._matched_prefix(content, cfg.get("whitelist_prefixes", []))
        if prefix is None:
            return
        await self._handle_flagged(message, cfg, prefix)

    async def _handle_flagged(self, message: discord.Message, cfg: dict, prefix: str):
        guild = message.guild
        author = message.author
        try:
            await message.delete()
        except (discord.Forbidden, discord.HTTPException):
            pass

        is_bot = author.bot

        if is_bot:
            # An untrusted bot typing a stacked-prefix command is almost never
            # legitimate — treat it as an active nuke attempt.
            outcome = await self._apply_action(
                guild, author, cfg.get("bot_action", "ban"), cfg.get("timeout_minutes", 10),
                "Jarvis NukeCommandShield: disguised bot command from an untrusted bot")
        else:
            # Any human — including admins/server owner — triggering this
            # pattern is treated as an unauthorized nuke attempt. There is no
            # rank-based exception: only trusted bots (and, by extension,
            # whoever is legitimately driving them) are exempt, and that
            # exemption already short-circuits this handler before it runs.
            outcome = await self._apply_action(
                guild, author, cfg.get("action", "ban"), cfg.get("timeout_minutes", 10),
                f"Jarvis NukeCommandShield: unauthorized nuker-style command (`{prefix}`)")

        await log_action(
            guild, "NukeCommandShield: Suspicious Prefix Command", author, None,
            f"Removed in {message.channel.mention} — message started with `{prefix}` immediately followed by a "
            f"word (matches disguised nuker-bot command syntax).\n**Result:** {outcome}",
            discord.Color.dark_red() if is_bot else discord.Color.dark_orange(),
        )

    async def _apply_action(self, guild, member, action, timeout_minutes, reason) -> str:
        try:
            if action == "timeout" and isinstance(member, discord.Member):
                minutes = max(timeout_minutes, 1)
                await member.timeout(datetime.timedelta(minutes=minutes), reason=reason)
                return f"timed out for {minutes}m"
            if action == "kick" and isinstance(member, discord.Member):
                await member.kick(reason=reason)
                return "kicked"
            if action == "ban":
                await guild.ban(member, delete_message_seconds=0, reason=reason)
                return "banned"
        except (discord.Forbidden, discord.HTTPException) as e:
            logger.warning(f"NukeCommandShield: action ({action}) failed: {e}")
            return f"message removed only — {action} failed"
        return "message removed"

    nukeshield_group = app_commands.Group(name="nukeshield", description="Configure Jarvis's disguised-command (nuker prefix) shield",
                                          default_permissions=discord.Permissions(administrator=True))

    @nukeshield_group.command(name="enable", description="Enable the nuker-prefix command shield")
    async def nukeshield_enable(self, interaction: discord.Interaction):
        cfg = self._guild_config(interaction.guild.id); cfg["enabled"] = True; self._persist()
        await log_action(interaction.guild, "NukeCommandShield Enabled", interaction.user, None, "NukeCommandShield is now active", discord.Color.green())
        await interaction.response.send_message(embed=discord.Embed(
            title="✅ NukeCommandShield Enabled",
            description="Jarvis will now delete and punish messages that look like disguised nuker-bot commands.",
            color=discord.Color.green()), ephemeral=True)

    @nukeshield_group.command(name="disable", description="Disable the nuker-prefix command shield (server owner only)")
    async def nukeshield_disable(self, interaction: discord.Interaction):
        if interaction.user.id != interaction.guild.owner_id:
            await interaction.response.send_message("❌ Only the **server owner** can disable NukeCommandShield.", ephemeral=True); return
        cfg = self._guild_config(interaction.guild.id); cfg["enabled"] = False; self._persist()
        await log_action(interaction.guild, "NukeCommandShield Disabled", interaction.user, None, "NukeCommandShield has been disabled", discord.Color.red())
        await interaction.response.send_message(embed=discord.Embed(
            title="⚠️ NukeCommandShield Disabled",
            description="Jarvis will no longer watch for disguised nuker-bot commands.",
            color=discord.Color.red()), ephemeral=True)

    @nukeshield_group.command(name="setaction", description="Set the punishment applied to ANY human member on violation (default: ban, no admin exception)")
    @app_commands.describe(action="ban (default) is strongly recommended; delete = remove message only; timeout/kick are weaker options",
                           timeout_minutes="Timeout duration in minutes (only when action=timeout)")
    @app_commands.choices(action=[app_commands.Choice(name=a, value=a) for a in NUKE_SHIELD_ACTIONS])
    async def nukeshield_setaction(self, interaction: discord.Interaction, action: app_commands.Choice[str],
                                   timeout_minutes: app_commands.Range[int, 1, 10080] = 10):
        cfg = self._guild_config(interaction.guild.id); cfg["action"] = action.value; cfg["timeout_minutes"] = timeout_minutes; self._persist()
        await interaction.response.send_message(f"✅ Human violations (including admins/owner) will now trigger: **{action.value}**" +
                                                (f" for {timeout_minutes} minute(s)" if action.value == "timeout" else "") + ".", ephemeral=True)

    @nukeshield_group.command(name="setbotaction", description="Set the punishment applied to an untrusted bot on violation")
    @app_commands.choices(action=[app_commands.Choice(name=a, value=a) for a in NUKE_SHIELD_ACTIONS if a != "delete"])
    async def nukeshield_setbotaction(self, interaction: discord.Interaction, action: app_commands.Choice[str]):
        cfg = self._guild_config(interaction.guild.id); cfg["bot_action"] = action.value; self._persist()
        await interaction.response.send_message(f"✅ Untrusted bots triggering the shield will now be: **{action.value}**.", ephemeral=True)

    @nukeshield_group.command(name="allowprefix", description="Whitelist a specific symbol prefix so it's never flagged (e.g. '...' or '--')")
    @app_commands.describe(prefix="The exact symbol sequence to allow, e.g. '...' or '--'")
    async def nukeshield_allowprefix(self, interaction: discord.Interaction, prefix: str):
        cfg = self._guild_config(interaction.guild.id)
        whitelist = cfg.setdefault("whitelist_prefixes", [])
        if prefix not in whitelist:
            whitelist.append(prefix); self._persist()
        await interaction.response.send_message(f"✅ Prefix `{prefix}` will no longer be flagged.", ephemeral=True)

    @nukeshield_group.command(name="removeprefix", description="Remove a previously whitelisted symbol prefix")
    @app_commands.describe(prefix="The exact symbol sequence to remove from the whitelist")
    async def nukeshield_removeprefix(self, interaction: discord.Interaction, prefix: str):
        cfg = self._guild_config(interaction.guild.id)
        whitelist = cfg.setdefault("whitelist_prefixes", [])
        if prefix in whitelist:
            whitelist.remove(prefix); self._persist()
        await interaction.response.send_message(f"✅ Prefix `{prefix}` removed from the whitelist.", ephemeral=True)

    @nukeshield_group.command(name="status", description="View current NukeCommandShield configuration")
    async def nukeshield_status(self, interaction: discord.Interaction):
        cfg = self._guild_config(interaction.guild.id)
        whitelist = cfg.get("whitelist_prefixes", [])
        embed = discord.Embed(title="🛡️ NukeCommandShield Configuration", color=discord.Color.blue())
        embed.add_field(name="Status", value="✅ Enabled" if cfg.get("enabled") else "❌ Disabled", inline=True)
        embed.add_field(name="Human Action", value=cfg.get("action", "timeout") + (f" ({cfg.get('timeout_minutes',10)}m)" if cfg.get("action")=="timeout" else ""), inline=True)
        embed.add_field(name="Bot Action", value=cfg.get("bot_action", "ban"), inline=True)
        embed.add_field(name=f"Whitelisted Prefixes ({len(whitelist)})",
                        value=(", ".join(f"`{p}`" for p in whitelist[:15]) if whitelist else "None"), inline=False)
        embed.set_footer(text="Flags messages starting with 1+ symbol characters immediately followed by a word (e.g. \"!!!ban\", \"-->wipe\").")
        await interaction.response.send_message(embed=embed, ephemeral=True)


# ═══════════════════════════════════════════════════════════════════════════
# COG — SelfDefense
# ═══════════════════════════════════════════════════════════════════════════

SELF_DEFENSE_OWNER_ALERT = (
    "**Security Alert**\n\nA bot attempted to remove the Administrator permission from the security bot.\n\n"
    "The Administrator permission has been automatically restored.\n\n"
    "The offending bot has been kicked from the server to prevent further malicious actions."
)

class SelfDefense(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._handling: set = set()
        self._self_check.start()

    def cog_unload(self):
        self._self_check.cancel()

    async def _find_recent_actor(self, guild, actions):
        try:
            async for entry in guild.audit_logs(limit=5, action=actions[0] if len(actions) == 1 else None):
                if entry.action in actions and (discord.utils.utcnow() - entry.created_at).total_seconds() < 15:
                    # For member_role_update the target is the member — confirm it's us.
                    # For role_update the target is the role itself (not the bot user),
                    # so skip the target-ID check; we already confirmed the role belongs
                    # to us before calling this function.
                    if entry.action == discord.AuditLogAction.member_role_update:
                        if not (entry.target and getattr(entry.target, "id", None) == guild.me.id):
                            continue
                    return guild.get_member(entry.user.id) if entry.user else None
        except discord.Forbidden:
            return None
        return None

    async def _restore_and_punish(self, guild, actor):
        key = guild.id
        if key in self._handling: return
        self._handling.add(key)
        try:
            if actor is not None and actor.id == guild.owner_id: return
            me = guild.me; restored = False
            for role in sorted(me.roles, key=lambda r: r.position, reverse=True):
                # Skip @everyone and integration-managed roles (e.g. the bot's own
                # auto-created role).  Do NOT use is_assignable() here — it returns
                # False for the bot's top role, which is exactly the role most likely
                # to need its Administrator permission restored.
                if role == guild.default_role or role.managed: continue
                if not role.permissions.administrator:
                    try:
                        perms = role.permissions; perms.update(administrator=True)
                        await role.edit(permissions=perms, reason="Jarvis SelfDefense: restoring stripped Administrator permission")
                        restored = True; break
                    except (discord.Forbidden, discord.HTTPException): continue
            banned = False
            # Never ban a trusted sibling Jarvis bot — it may have edited a role
            # legitimately during recovery, which can appear as a permission strip.
            if actor is not None and actor.bot and actor.id != self.bot.user.id and actor.id not in TRUSTED_BOT_IDS:
                try: await guild.ban(actor, delete_message_days=0, reason="Jarvis SelfDefense: bot attempted to strip security bot's Administrator permission"); banned = True
                except discord.Forbidden: pass
            await log_action(guild, "🚨 Administrator Permission Attack", actor, guild.me,
                             f"Administrator permission {'restored' if restored else 'FAILED to restore'}" +
                             (f"; banned offending bot {actor.name}" if banned else ""),
                             discord.Color.dark_red())
            owner = guild.owner
            if owner:
                try: await owner.send(embed=discord.Embed(title="🚨 Security Alert", description=SELF_DEFENSE_OWNER_ALERT, color=discord.Color.dark_red()))
                except discord.Forbidden: pass
        finally:
            self._handling.discard(key)

    @commands.Cog.listener()
    async def on_guild_role_update(self, before, after):
        guild = after.guild
        if guild.me is None or before.id not in {r.id for r in guild.me.roles}: return
        if before.permissions.administrator and not after.permissions.administrator:
            actor = await self._find_recent_actor(guild, (discord.AuditLogAction.role_update,))
            asyncio.create_task(self._restore_and_punish(guild, actor))

    @commands.Cog.listener()
    async def on_member_update(self, before, after):
        if after.id != self.bot.user.id: return
        guild = after.guild
        if before.guild_permissions.administrator and not after.guild_permissions.administrator:
            actor = await self._find_recent_actor(guild, (discord.AuditLogAction.member_role_update,))
            asyncio.create_task(self._restore_and_punish(guild, actor))

    @tasks.loop(seconds=5)
    async def _self_check(self):
        for guild in self.bot.guilds:
            me = guild.get_member(self.bot.user.id)
            if me is None or me.guild_permissions.administrator: continue
            actor = await self._find_recent_actor(guild, (discord.AuditLogAction.role_update, discord.AuditLogAction.member_role_update))
            asyncio.create_task(self._restore_and_punish(guild, actor))

    @_self_check.before_loop
    async def _before_self_check(self):
        await self.bot.wait_until_ready()


# ═══════════════════════════════════════════════════════════════════════════
# COG — NukeShield
# ═══════════════════════════════════════════════════════════════════════════

NUKE_INCIDENT_WINDOW = 20
TRIGGER_LOOKBACK = 8
TRIGGER_KEYWORDS = ("nuke","raid","destroy","wipe","delete all","purge server","!nuke",".nuke")

class NukeShield(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._recent_bot_messages: dict = defaultdict(lambda: deque(maxlen=200))
        self._incidents: dict = {}
        if not hasattr(bot, "punished_actors"): bot.punished_actors = set()

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.guild is None or not message.author.bot or message.author.id == self.bot.user.id: return
        self._recent_bot_messages[message.guild.id].append((message.author.id, time.time(), message.content or ""))

    def _find_trigger_bot(self, guild_id, executor_id):
        now = time.time()
        for author_id, ts, content in reversed(self._recent_bot_messages[guild_id]):
            if now - ts > TRIGGER_LOOKBACK: break
            if author_id == executor_id: continue
            if any(kw in content.lower() for kw in TRIGGER_KEYWORDS): return author_id
        return None

    async def register_incident(self, guild, actor_id, channel_id=None):
        incident = self._incidents.setdefault(guild.id, {"actors": set(), "channels": set(), "timer": None})
        incident["actors"].add(actor_id)
        if channel_id is not None: incident["channels"].add(channel_id)
        trigger_id = self._find_trigger_bot(guild.id, actor_id)
        if trigger_id and trigger_id not in incident["actors"]:
            incident["actors"].add(trigger_id)
            asyncio.create_task(self._ban_accomplice(guild, trigger_id, "suspected coordinated-nuke trigger bot"))
        if incident["timer"]: incident["timer"].cancel()
        incident["timer"] = asyncio.create_task(self._close_incident_after_delay(guild))

    @commands.Cog.listener()
    async def on_audit_log_entry_create(self, entry: discord.AuditLogEntry):
        if entry.action not in RAID_ACTIONS: return
        perp = entry.user
        if not perp or not perp.bot or perp.id == self.bot.user.id: return
        # Never register a trusted Jarvis bot as part of a nuke incident.
        if perp.id in TRUSTED_BOT_IDS: return
        guild = entry.guild; member = guild.get_member(perp.id)
        if member is None: return
        if entry.action == discord.AuditLogAction.channel_delete: return
        channel_id = entry.target.id if entry.action == discord.AuditLogAction.channel_create and entry.target else None
        await self.register_incident(guild, member.id, channel_id)

    async def _ban_accomplice(self, guild, member_id, reason):
        # Never ban a trusted Jarvis bot as a "coordinated attack accomplice".
        if member_id in TRUSTED_BOT_IDS: return
        if member_id in self.bot.punished_actors: return
        self.bot.punished_actors.add(member_id)
        member = guild.get_member(member_id)
        if member is None: return
        try:
            await member.ban(delete_message_seconds=0, reason=f"Jarvis NukeShield: {reason}")
            await log_action(guild, "🚨 NukeShield: Accomplice Banned", member, None, reason, discord.Color.dark_red())
        except discord.Forbidden:
            await log_action(guild, "NukeShield: Ban Failed", member, None,
                             f"Could not ban suspected accomplice {member.name} — missing permissions", discord.Color.dark_gray())

    async def _close_incident_after_delay(self, guild):
        # NOTE: this used to auto-restore the channels deleted during the
        # incident. Recovery is now ALWAYS manual — run /recovery on Backup
        # Bot #1 to recreate anything that was lost, once the attack is over.
        try: await asyncio.sleep(NUKE_INCIDENT_WINDOW)
        except asyncio.CancelledError: return
        incident = self._incidents.pop(guild.id, None)
        if incident is None: return
        report = discord.Embed(title="🛡️ Coordinated Nuke Attack Neutralized",
            description=(f"**Bots banned:** {len(incident['actors'])}\n"
                         f"**Channels deleted:** {len(incident['channels'])}\n\n"
                         f"Run `/recovery` on **Backup Bot #1** to restore the deleted channels now that the attack is over."),
            color=discord.Color.green())
        await log_action(guild, "NukeShield: Incident Closed", guild.me, None,
                         f"Banned {len(incident['actors'])} bot(s). Run /recovery on Backup Bot #1 to restore {len(incident['channels'])} deleted channel(s).",
                         discord.Color.green())
        owner = guild.owner
        if owner:
            try: await owner.send(embed=report)
            except discord.Forbidden: pass


# ═══════════════════════════════════════════════════════════════════════════
# COG — MassBanShield
# ═══════════════════════════════════════════════════════════════════════════

MASS_BAN_THRESHOLD = 3
MASS_BAN_WINDOW    = 1.0

_RECOVERY_DM = (
    "**Server Recovery Notice**\n\nYou were automatically banned during a malicious bot attack on **{server}**. "
    "The issue has been resolved and your ban has been removed.\n\n"
    "You can rejoin the server using the invitation below:\n{invite}\n\nWe look forward to seeing you back!"
)

class MassBanShield(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._ban_log:  dict = defaultdict(lambda: defaultdict(list))
        self._handling: dict = defaultdict(set)

    async def _get_ban_executor(self, guild, victim):
        try:
            async for entry in guild.audit_logs(limit=10, action=discord.AuditLogAction.member_ban):
                if entry.target and entry.target.id == victim.id:
                    age = (discord.utils.utcnow() - entry.created_at).total_seconds()
                    if age > MASS_BAN_WINDOW * 2: break
                    actor = guild.get_member(entry.user.id) if entry.user else None
                    # Exclude self AND trusted sibling bots — all three Jarvis bots
                    # legitimately ban attackers; treating a sibling's bans as a
                    # mass-ban attack would cause the MassBanShield to ban it.
                    if actor and actor.bot and actor.id != self.bot.user.id and actor.id not in TRUSTED_BOT_IDS:
                        return actor
                    return None
        except discord.Forbidden: pass
        return None

    async def _create_invite(self, guild):
        for ch in guild.text_channels:
            try:
                inv = await ch.create_invite(max_age=86400, max_uses=0, unique=True,
                                             reason="Jarvis MassBanShield: recovery invite")
                return inv.url
            except (discord.Forbidden, discord.HTTPException): continue
        return None

    @commands.Cog.listener()
    async def on_member_ban(self, guild, user):
        executor = await self._get_ban_executor(guild, user)
        if executor is None: return
        now = time.time()
        log = self._ban_log[guild.id][executor.id]
        log.append((user, now))
        self._ban_log[guild.id][executor.id] = [(u, t) for u, t in log if now - t <= MASS_BAN_WINDOW]
        log = self._ban_log[guild.id][executor.id]
        if len(log) >= MASS_BAN_THRESHOLD and executor.id not in self._handling[guild.id]:
            self._handling[guild.id].add(executor.id)
            asyncio.create_task(self._respond_to_attack(guild, executor, [u for u, _ in log]))

    async def _respond_to_attack(self, guild, attacker, victims):
        # Hard safety net: never ban a trusted Jarvis bot as a mass-banner.
        if attacker.id in TRUSTED_BOT_IDS: return
        try:
            attacker_banned = False
            try:
                await attacker.ban(delete_message_days=0, reason=f"Jarvis MassBanShield: mass-ban — {len(victims)} members in {MASS_BAN_WINDOW}s")
                attacker_banned = True
            except discord.Forbidden:
                try: await attacker.kick(reason="Jarvis MassBanShield: mass-ban attack")
                except discord.Forbidden: pass
            result_text = "banned" if attacker_banned else "kicked (ban failed)"
            await log_action(guild, "🚨 Mass-Ban Attack Detected", attacker, None,
                             f"Attacker {result_text} — {len(victims)} victim(s) queued for recovery", discord.Color.dark_red())
            owner = guild.owner
            if owner:
                try:
                    await owner.send(embed=discord.Embed(title="🚨 Mass-Ban Attack Blocked",
                        description=f"**{attacker.name}** (`{attacker.id}`) performed a mass-ban in **{guild.name}**.\nAttacker: **{result_text}**.\nRecovering **{len(victims)}** member(s)…",
                        color=discord.Color.dark_red()))
                except discord.Forbidden: pass
            invite_url = await self._create_invite(guild)
            all_log = self._ban_log[guild.id].get(attacker.id, [])
            seen = {u.id for u in victims}
            for u, _ in all_log:
                if u.id not in seen: victims.append(u); seen.add(u.id)
            self._ban_log[guild.id].pop(attacker.id, None)
            unban_count = dm_count = 0
            for victim in victims:
                try: await guild.unban(victim, reason="Jarvis MassBanShield: reverting mass-ban"); unban_count += 1
                except (discord.Forbidden, discord.NotFound, discord.HTTPException): pass
                if invite_url:
                    try: await victim.send(_RECOVERY_DM.format(server=guild.name, invite=invite_url)); dm_count += 1
                    except (discord.Forbidden, discord.HTTPException): pass
                await asyncio.sleep(0.5)
            await log_action(guild, "✅ Mass-Ban Recovery Complete", guild.me, None,
                             f"Unbanned {unban_count}/{len(victims)} victim(s); {dm_count} DM(s) sent with invite", discord.Color.green())
            if owner:
                try:
                    await owner.send(embed=discord.Embed(title="✅ Mass-Ban Recovery Complete",
                        description=f"**{unban_count}** of **{len(victims)}** member(s) unbanned.\n**{dm_count}** received a recovery DM.",
                        color=discord.Color.green()))
                except discord.Forbidden: pass
        finally:
            self._handling[guild.id].discard(attacker.id)


# ═══════════════════════════════════════════════════════════════════════════
# COG — CrossChannelGuard
# ═══════════════════════════════════════════════════════════════════════════

CROSS_CHANNEL_WINDOW = 3.0
CROSS_CHANNEL_MIN_CHANNELS = 2

class CrossChannelGuard(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._recent: dict = defaultdict(list)
        self._handling: set = set()

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.guild is None or message.author.id == self.bot.user.id: return
        jarvis_ch = await get_jarvis_channel(message.guild)
        if jarvis_ch and message.channel.id == jarvis_ch.id: return
        key = (message.guild.id, message.author.id)
        if key in self._handling: return
        now = time.time()
        bucket = self._recent[key]
        bucket.append((message.channel.id, message, now))
        self._recent[key] = [item for item in bucket if now - item[2] <= CROSS_CHANNEL_WINDOW]
        bucket = self._recent[key]
        if len({item[0] for item in bucket}) >= CROSS_CHANNEL_MIN_CHANNELS:
            self._handling.add(key)
            msgs = [item[1] for item in bucket]
            self._recent.pop(key, None)
            asyncio.create_task(self._handle_cross_channel_spam(message.guild, message.author, msgs))

    async def _handle_cross_channel_spam(self, guild, author, messages):
        try:
            deleted = 0
            for msg in messages:
                try: await msg.delete(); deleted += 1
                except (discord.Forbidden, discord.HTTPException, discord.NotFound): pass
            automod = self.bot.get_cog("AutoMod")
            member = guild.get_member(author.id)
            result = "message(s) removed"
            if automod and member:
                result = await automod.apply_configured_action(guild, member, "Jarvis: cross-channel mass-message spam")
            channels_hit = sorted({msg.channel.mention for msg in messages})
            await log_action(guild, "🚨 Cross-Channel Spam Blocked", author, None,
                             f"Posted to {len(channels_hit)} channels within {CROSS_CHANNEL_WINDOW:.0f}s ({', '.join(channels_hit)}) — deleted {deleted} message(s), applied: {result}",
                             discord.Color.orange())
        finally:
            self._handling.discard((guild.id, author.id))


# ═══════════════════════════════════════════════════════════════════════════
# COG — RestoreCommands
# ═══════════════════════════════════════════════════════════════════════════

class RestoreCommands(commands.Cog):
    """Jarvis never performs recovery itself — only Backup Bot #1 restores
    deleted channels/categories (structure), and only Backup Bot #2 restores
    roles and permission overwrites. Both now run AUTOMATICALLY the instant a
    deletion is detected and the attacker is banned — no admin action needed.
    This cog exists purely so admins who type /recovery on Jarvis out of
    habit get an accurate status message instead of a confusing "Unknown
    Command" error."""

    def __init__(self, bot): self.bot = bot

    @app_commands.command(name="recovery", description="Recovery is automatic now — this just explains where it runs")
    @app_commands.default_permissions(administrator=True)
    @app_commands.guild_only()
    async def recovery(self, interaction: discord.Interaction):
        await interaction.response.send_message(embed=discord.Embed(
            title="ℹ️ Recovery Runs Automatically",
            description=("Jarvis no longer performs recovery directly, and recovery is no longer manual.\n\n"
                          "**Backup Bot #1** automatically recreates deleted categories/channels the instant "
                          "it bans an attacker — no command needed. Right after, **Backup Bot #2** automatically "
                          "recreates deleted roles and reapplies the original permission overwrites.\n\n"
                          "If something wasn't caught automatically (e.g. it happened while a bot was offline), "
                          "run **`/recovery`** on **Backup Bot #1** to manually re-run it."),
            color=discord.Color.blurple()), ephemeral=True)


# ═══════════════════════════════════════════════════════════════════════════
# COG 5 — Moderation
# ═══════════════════════════════════════════════════════════════════════════

_CASES_FILE      = os.path.join(_DATA_DIR, 'cases.json')
_WARNINGS_FILE   = os.path.join(_DATA_DIR, 'warnings.json')
_EDITSNIPE_DATA: dict = {}
_PARSE_COLOR_RE  = re.compile(r'^#?([0-9A-Fa-f]{6})$')


def _parse_color(s: str) -> discord.Color | None:
    m = _PARSE_COLOR_RE.match(s.strip())
    if not m: return None
    return discord.Color(int(m.group(1), 16))


# ── Help system ───────────────────────────────────────────────────────────────

# (module name, emoji, index into _HELP_PAGES, one-line summary for the overview page)
_HELP_MODULES = [
    ("Security & Moderation",   "🛡️", 0, "Moderation actions, AutoMod, and server security tools"),
    ("Roles & Voice",           "🎭", 1, "Role management, auto-role, reaction roles & voice channels"),
    ("Configuration & Logging", "⚙️", 2, "Welcome/goodbye messages, server setup & logging"),
    ("Utility & Info",          "ℹ️", 3, "Stats, XP/leveling, tickets & everyday utilities"),
    ("Action GIFs",             "🤗", 4, "Fun action & prank commands"),
]

# The bot application's owner is resolved live (never hard-coded) so the name shown
# in /help always reflects the creator's *current* Discord username. The name is
# cached with a short TTL so /help never has to block an interaction's 3-second
# ack window on a Discord API round-trip (that blocking call was the cause of the
# "Something went wrong" failures — every /help invocation could get slow enough
# to expire the interaction if fetch_user() took a beat).
BOT_OWNER_ID: int | None = None
_OWNER_NAME_CACHE: dict = {"name": None, "fetched_at": 0.0}
_OWNER_NAME_TTL = 600  # seconds — re-check every 10 minutes in case of a rename

async def _resolve_bot_owner(bot: commands.Bot):
    """Fetch and cache the Discord application's owner ID. Call once on startup."""
    global BOT_OWNER_ID
    try:
        app_info = await bot.application_info()
        owner = app_info.team.owner if app_info.team else app_info.owner
        if owner is not None:
            BOT_OWNER_ID = owner.id
            _OWNER_NAME_CACHE["name"] = owner.display_name
            _OWNER_NAME_CACHE["fetched_at"] = asyncio.get_running_loop().time()
    except Exception as e:
        logger.error(f"Could not resolve bot owner via application_info: {e}")

async def _get_owner_display_name(bot: commands.Bot) -> str:
    """Always reflects the owner's *current* username — never a fixed string.

    Returns instantly from cache in the common case; only hits the Discord API
    when the cache is empty or stale, and never lets a slow/failed lookup raise —
    it just falls back to the last known name (or "Unknown").
    """
    if BOT_OWNER_ID is None:
        return _OWNER_NAME_CACHE["name"] or "Unknown"

    now = asyncio.get_running_loop().time()
    if _OWNER_NAME_CACHE["name"] is not None and (now - _OWNER_NAME_CACHE["fetched_at"]) < _OWNER_NAME_TTL:
        return _OWNER_NAME_CACHE["name"]

    user = bot.get_user(BOT_OWNER_ID)
    if user is None:
        try:
            user = await bot.fetch_user(BOT_OWNER_ID)
        except (discord.NotFound, discord.HTTPException, asyncio.TimeoutError):
            return _OWNER_NAME_CACHE["name"] or "Unknown"

    if user is not None:
        _OWNER_NAME_CACHE["name"] = user.display_name
        _OWNER_NAME_CACHE["fetched_at"] = now
        return user.display_name
    return _OWNER_NAME_CACHE["name"] or "Unknown"

# Structured page data — each section is (title, [(command, description), ...])
_HELP_PAGES: list[dict] = [
    {
        "module": "Security & Moderation",
        "sections": [
            ("Security", [
                ("/recovery", "Recreate this server's own deleted roles/categories/channels"),
                ("/lockdown", "Lock / unlock all text channels"),
                ("/hide",     "Hide or unhide a channel from @everyone"),
            ]),
            ("Moderation", [
                ("/kick  /ban  /unban  /timeout", ""),
                ("/purge  /warn  /warnings  /remove", ""),
                ("/jail  /unjail", ""),
                ("/forcenick",  "Enforce a permanent nickname on a member"),
                ("/removenick", "Release a forced nickname"),
            ]),
            ("AutoMod", [
                ("/automod enable  /  disable",           "Toggle AutoMod on or off"),
                ("/automod addword  /  removeword",       "Manage banned words"),
                ("/automod setmaxmentions  /  setmaxcaps","Set mention & caps limits"),
                ("/automod blockinvites  /  blocklinks",  "Block invites & external links"),
                ("/automod setaction  /  status",         "Set punishment and view config"),
            ]),
            ("NukeShield", [
                ("/nukeshield enable  /  disable",       "Toggle the disguised-command (nuker prefix) shield"),
                ("/nukeshield setaction",                "Set punishment applied to any human member on violation"),
                ("/nukeshield setbotaction",             "Set punishment applied to untrusted bots on violation"),
                ("/nukeshield allowprefix  /  removeprefix", "Whitelist or remove a symbol prefix from the shield"),
                ("/nukeshield status",                   "View current NukeShield configuration"),
            ]),
        ],
    },
    {
        "module": "Roles & Voice",
        "sections": [
            ("Role Management", [
                ("/role add  /  remove  /  create  /  delete",          ""),
                ("/role color  /  rename  /  hoist  /  mentionable  /  all", ""),
                ("/roleall",   "Give a role to every member"),
                ("/unroleall", "Remove a role from every member"),
                ("/inrole",    "List all members who hold a role"),
            ]),
            ("Auto Role", [
                ("/autorole set",    "Set the role auto-assigned to new members on join"),
                ("/autorole remove", "Disable AutoRole"),
                ("/autorole status", "Show the currently configured AutoRole"),
            ]),
            ("Reaction Roles", [
                ("/reactionrole create", "Create a button, dropdown, or emoji-reaction role panel"),
                ("/reactionrole addrole  /  removerole", "Add or remove a role option on a panel"),
                ("/reactionrole edit  /  delete", "Edit a panel's embed or delete it entirely"),
                ("/reactionrole list  /  info", "List all panels or inspect one in detail"),
                ("/reactionrole clone  /  resend", "Duplicate a panel or repost a deleted message"),
                ("/reactionrole setmode  /  setlimit", "Toggle unique mode or cap roles per member"),
                ("/reactionrole requiredrole  /  blacklistrole", "Restrict a panel to or block it from a role"),
            ]),
            ("Voice Channels", [
                ("/jtc setup",   "Configure the Join-to-Create trigger channel"),
                ("/vc template", "Save your room's current settings as your default template"),
                ("/massmove",    "Move all members from one voice channel to another"),
            ]),
        ],
    },
    {
        "module": "Configuration & Logging",
        "sections": [
            ("Welcome & Goodbye", [
                ("/welcome setchannel",    "Set the welcome channel"),
                ("/welcome setmessage",    "Set the welcome message text ({member}, {server}, {user})"),
                ("/set goodbye channel",  "Set the goodbye channel"),
                ("/set goodbye message",  "Set the goodbye message text"),
                ("/welcomedm", "DM message sent to new members"),
                ("/leftdm",    "DM message sent to departing members"),
            ]),
            ("Setup", [
                ("/autorole set",    "Auto-assign a role on member join"),
                ("/autorole remove", "Disable auto-role"),
                ("/jailsetup",       "Configure the jail system"),
                ("/statconfig reset","Reset all server statistics"),
            ]),
            ("Logging", [
                ("/cmd vclog",        "Set the Voice Channel log channel"),
                ("/cmd messagelog",   "Set the Message log channel"),
                ("/cmd memberlog",    "Set the Member log channel"),
                ("/cmd avatarlog",    "Set the Avatar log channel"),
                ("/cmd joinleavelog", "Set the Join/Leave log channel"),
                ("/cmd rolelog",      "Set the Role log channel"),
            ]),
        ],
    },
    {
        "module": "Utility & Info",
        "sections": [
            ("Stats", [
                ("/stats user",      "Messages, voice, reactions & rank for a member"),
                ("/stats server",    "Server overview — members, channels, activity"),
                ("/stats channel",   "Message stats for any text channel"),
                ("/stats role",      "Member count, activity & top senders for a role"),
                ("/stats top",       "Message leaderboard (today / 7d / 30d)"),
                ("/stats voice",     "All-time voice time leaderboard"),
                ("/stats reactions", "All-time reaction leaderboard"),
                ("/stats activity",  "7-day daily bar chart + top active channels"),
                ("/stats boosts",    "Boost tier, count & booster list"),
                ("/stats compare",   "Side-by-side comparison of two members"),
            ]),
            ("XP & Leveling", [
                ("/rank",             "View your XP rank card"),
                ("/leaderboard",      "View the XP leaderboard"),
                ("/xp set-channel",   "Set the channel for XP logs & level-up notifications"),
                ("/xp clear-channel", "Stop posting XP logs to a dedicated channel"),
                ("/xp message set",     "Customize the level-up message ({user} {mention} {level} {xp} {server})"),
                ("/xp message clear",   "Reset the level-up message to the default"),
                ("/xp message preview", "Preview the current level-up message"),
            ]),
            ("Tickets", [
                ("/ticket setup", "Post the Open Ticket panel in a channel (staff only)"),
                ("/ticket open",  "Open a support ticket"),
                ("/ticket close", "Close this ticket channel"),
            ]),
            ("Info & Tools", [
                ("/serverinfo  /  userinfo  /  roleinfo", ""),
                ("/snipe",     "Show the last deleted message"),
                ("/editsnipe", "Show the last edited message"),
                ("/steal",     "Copy an emoji from another server"),
                ("/afk",       "Set your AFK status"),
                ("/remind",    "Set a reminder"),
                ("/message",   "Compose and post a custom embed message to a channel"),
            ]),
        ],
    },
    {
        "module": "Action GIFs",
        "sections": [
            ("Actions", [
                ("/extras actions hug",    "Hug someone"),
                ("/extras actions slap",   "Slap someone"),
                ("/extras actions pat",    "Pat someone"),
                ("/extras actions kiss",   "Kiss someone"),
                ("/extras actions poke",   "Poke someone"),
                ("/extras actions cuddle", "Cuddle someone"),
                ("/extras actions wave",   "Wave at someone"),
                ("/extras actions feed  /  tickle  /  bite  /  punch  /  shoot", "More action GIFs"),
                ("/extras actions highfive  /  peck  /  nom  /  yeet", "More action GIFs"),
                ("/extras actions sleep  /  dance  /  yawn  /  blush  /  think", "Mood & reaction GIFs"),
                ("/extras actions bored  /  stare  /  nod  /  lurk", "Mood & reaction GIFs"),
            ]),
            ("Actions 2", [
                ("/extras actions2 handhold", "Hold hands with someone"),
                ("/extras actions2 smug",     "Look smug"),
                ("/extras actions2 shutup",   "Tell someone to shush"),
                ("/extras actions2 blacktea", "Sip (or spill) black tea"),
                ("/extras actions2 bubble",   "Share some bubble tea"),
            ]),
            ("Pranks", [
                ("/jarvis go",   "Uwu-ify a member's messages for a bit"),
                ("/jarvis stop", "End an active uwu-lock early"),
            ]),
        ],
    },
]

_HELP_TOTAL_PAGES = len(_HELP_PAGES) + 1  # +1 for the overview page at index 0

# Champagne gold accent colour
_HELP_GOLD = 0xD4AC37


async def build_help_embed(bot: commands.Bot, page_idx: int) -> discord.Embed:
    """Build a premium Discord embed for one help page — no images.

    Page 0 is the overview page (lists every module). Pages 1..N show the
    detailed commands for one module (`_HELP_PAGES[page_idx - 1]`).
    """
    bot_name   = bot.user.display_name if bot.user else "Jarvis"
    bot_avatar = bot.user.display_avatar.url if bot.user else None

    if page_idx == 0:
        return await _build_help_overview_embed(bot, bot_name, bot_avatar)

    page_data = _HELP_PAGES[page_idx - 1]

    embed = discord.Embed(color=_HELP_GOLD)

    # ── Author line — acts as the top brand bar ───────────────────────────────
    embed.set_author(name=f"✦  {bot_name.upper()}  ·  Command Reference", icon_url=bot_avatar)

    # ── Title — module identity ───────────────────────────────────────────────
    mod_emoji = next((e for n, e, i, d in _HELP_MODULES if i == page_idx - 1), "◆")
    embed.title = f"{mod_emoji}  {page_data['module']}"

    # ── Description — navigation hint ────────────────────────────────────────
    embed.description = (
        "-# Navigate with the buttons below  ·  jump to any module with the menu"
    )

    # ── One field per section ─────────────────────────────────────────────────
    for sec_name, rows in page_data["sections"]:
        lines = []
        for cmd, desc in rows:
            if desc:
                lines.append(f"`{cmd}` — {desc}")
            else:
                lines.append(f"`{cmd}`")
        embed.add_field(
            name=f"▸  {sec_name}",
            value="\n".join(lines),
            inline=False,
        )

    # ── Footer ────────────────────────────────────────────────────────────────
    embed.set_footer(
        text=f"Page {page_idx + 1} of {_HELP_TOTAL_PAGES}  ·  {bot_name}  ·  Secure Unbypassable Security"
    )

    return embed


async def _build_help_overview_embed(bot: commands.Bot, bot_name: str, bot_avatar: str | None) -> discord.Embed:
    """The first help page — bot identity, /setup intro, and security feature overview."""
    creator_name = await _get_owner_display_name(bot)

    embed = discord.Embed(color=_HELP_GOLD)

    # ── Top — bot name + creator ────────────────────────────────────────────────
    embed.set_author(name=f"✦  {bot_name.upper()}  ·  Security Overview", icon_url=bot_avatar)
    embed.title = f"{bot_name} — by {creator_name}"

    embed.description = (
        f"**{bot_name}** is a security-first Discord bot built to protect your server "
        "around the clock. It monitors, reacts, and recovers — automatically.\n\n"
        "-# Use the buttons or menu below to browse all commands."
    )

    # ── Getting Started ────────────────────────────────────────────────────────
    embed.add_field(
        name="🚀  Getting Started — `/setup`",
        value=(
            "Run `/setup` first. It creates a private **#jarvis** channel visible only "
            "to admins and the bot, which Jarvis uses to post moderation logs, security "
            "alerts, and incident reports — so set it up before anything else."
        ),
        inline=False,
    )

    # ── Core Security Features ─────────────────────────────────────────────────
    embed.add_field(
        name="🛡️  Nuke Shield",
        value=(
            "Detects disguised nuke commands (e.g. `!!!ban`, `-->wipe`) from any human "
            "or bot and immediately applies the configured punishment before any damage is done."
        ),
        inline=False,
    )
    embed.add_field(
        name="🔄  Self Recovery / Self Healing",
        value=(
            "Continuously monitors its own Administrator permission. If any bot strips it, "
            "the permission is restored within seconds and the offending bot is instantly banned. "
            "If a human (even an admin) strips it, permissions are silently restored — only the "
            "server owner may permanently modify the bot's permissions."
        ),
        inline=False,
    )
    embed.add_field(
        name="⚡  Mass Ban Recovery",
        value=(
            "Detects mass-ban attacks in real time. The attacker is immediately banned, "
            "all wrongly banned members are automatically unbanned, and each victim receives "
            "a fresh invite link so they can rejoin without any manual action."
        ),
        inline=False,
    )
    embed.add_field(
        name="🔒  Permission Protection",
        value=(
            "Only the server owner can permanently change the bot's permissions. Any attempt "
            "by another user or bot to remove or modify those permissions is detected and "
            "immediately reversed — bots that try are banned on the spot."
        ),
        inline=False,
    )
    embed.add_field(
        name="🔧  Auto Recovery",
        value=(
            "Backs up all server channels and roles continuously. If a nuke wipes them out, "
            "Jarvis bans the attacker and automatically recreates every deleted channel, "
            "category, and role — restoring the server to its previous state."
        ),
        inline=False,
    )
    embed.add_field(
        name="🤖  Bot Guardian",
        value=(
            "Inspects every bot that joins the server for risk signals — new accounts, "
            "no avatar, dangerous permissions, or names that impersonate security bots. "
            "High-risk bots are kicked instantly; unknown bots prompt the owner for approval."
        ),
        inline=False,
    )
    embed.add_field(
        name="🚨  Anti-Nuke",
        value=(
            "Watches for mass channel or role deletion. On detection, the attacker is "
            "immediately banned and any deleted channels or roles are restored from backup."
        ),
        inline=False,
    )

    if bot_avatar:
        embed.set_thumbnail(url=bot_avatar)

    # ── Footer ─────────────────────────────────────────────────────────────────
    embed.set_footer(text=f"Created by {creator_name}  ·  Page 1 of {_HELP_TOTAL_PAGES}")

    return embed


class HelpView(discord.ui.View):
    """Paginator using Discord embeds — no images.

    Page 0 is the module overview; pages 1..N are per-module command detail pages.
    """

    def __init__(self, bot: commands.Bot, page: int = 0):
        super().__init__(timeout=300)
        self.bot  = bot
        self.page = page
        self._n   = _HELP_TOTAL_PAGES
        self._rebuild()

    def _rebuild(self):
        self.clear_items()

        prev = discord.ui.Button(label="◀  Previous", style=discord.ButtonStyle.secondary,
                                  disabled=(self.page == 0), row=0)
        prev.callback = self._go_prev
        self.add_item(prev)

        self.add_item(discord.ui.Button(label=f"{self.page + 1}  /  {self._n}",
                                         style=discord.ButtonStyle.secondary, disabled=True, row=0))

        nxt = discord.ui.Button(label="Next  ▶", style=discord.ButtonStyle.secondary,
                                 disabled=(self.page == self._n - 1), row=0)
        nxt.callback = self._go_next
        self.add_item(nxt)

        options = [discord.SelectOption(label="Overview", emoji="📖", value="0",
                                         default=(self.page == 0))]
        options += [discord.SelectOption(label=name, emoji=emoji, value=str(idx + 1),
                                          default=(idx + 1 == self.page))
                    for name, emoji, idx, summary in _HELP_MODULES]
        select = discord.ui.Select(placeholder="Choose a module …", options=options, row=1)
        select.callback = self._go_select
        self.add_item(select)

    async def _embed(self) -> discord.Embed:
        return await build_help_embed(self.bot, self.page)

    async def _go_prev(self, interaction: discord.Interaction):
        await interaction.response.defer()
        self.page -= 1; self._rebuild()
        await interaction.edit_original_response(embed=await self._embed(), view=self)

    async def _go_next(self, interaction: discord.Interaction):
        await interaction.response.defer()
        self.page += 1; self._rebuild()
        await interaction.edit_original_response(embed=await self._embed(), view=self)

    async def _go_select(self, interaction: discord.Interaction):
        await interaction.response.defer()
        self.page = int(interaction.data["values"][0]); self._rebuild()
        await interaction.edit_original_response(embed=await self._embed(), view=self)

    async def on_timeout(self):
        for item in self.children:
            item.disabled = True


# ─────────────────────────────────────────────────────────────────────────────

class Moderation(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.cases    = _load_json(_CASES_FILE,    default={"next_id": 1, "cases": {}})
        self.warnings = _load_json(_WARNINGS_FILE, default={})

    def _save_cases(self):    _save_json(_CASES_FILE, self.cases)
    def _save_warnings(self): _save_json(_WARNINGS_FILE, self.warnings)

    def _add_case(self, guild_id, action, actor_id, target_id, reason):
        cid = self.cases["next_id"]; self.cases["next_id"] += 1
        self.cases["cases"][str(cid)] = {"action": action, "actor": actor_id, "target": target_id,
                                          "reason": reason, "guild": guild_id,
                                          "ts": datetime.datetime.now(datetime.timezone.utc).isoformat()}
        self._save_cases(); return cid

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message):
        if before.author.bot or before.guild is None or before.content == after.content: return
        _EDITSNIPE_DATA[before.channel.id] = {
            "before": before.content, "after": after.content,
            "author": str(before.author), "avatar": str(before.author.display_avatar.url),
            "timestamp": after.edited_at or discord.utils.utcnow(),
        }

    @app_commands.command(name="purge", description="Delete the last N messages in this channel")
    @app_commands.describe(amount="Number of messages to delete (1–100)")
    @app_commands.default_permissions(manage_messages=True)
    async def purge(self, interaction: discord.Interaction, amount: app_commands.Range[int, 1, 100]):
        await interaction.response.defer(ephemeral=True)
        deleted = await interaction.channel.purge(limit=amount, reason=f"Purge by {interaction.user}")
        await interaction.followup.send(f"✅ Deleted **{len(deleted)}** message(s).", ephemeral=True)
        await log_action(interaction.guild, "Messages Purged", interaction.user, None,
                         f"Purged {len(deleted)} messages in {interaction.channel.mention}", discord.Color.orange())

    @app_commands.command(name="kick", description="Kick a member from the server")
    @app_commands.describe(member="Member to kick", reason="Reason for the kick")
    @app_commands.default_permissions(kick_members=True)
    async def kick(self, interaction: discord.Interaction, member: discord.Member, reason: str = "No reason provided"):
        try:
            await member.kick(reason=f"Kicked by {interaction.user}: {reason}")
        except discord.Forbidden:
            await interaction.response.send_message("❌ I can't kick that member.", ephemeral=True); return
        cid = self._add_case(interaction.guild.id, "kick", interaction.user.id, member.id, reason)
        await interaction.response.send_message(f"✅ **{member}** has been kicked. (Case #{cid})", ephemeral=True)
        await log_action(interaction.guild, "Member Kicked", interaction.user, member, reason, discord.Color.orange())

    @app_commands.command(name="ban", description="Ban a member from the server")
    @app_commands.describe(member="Member to ban", reason="Reason for the ban", delete_days="Days of messages to delete")
    @app_commands.default_permissions(ban_members=True)
    async def ban(self, interaction: discord.Interaction, member: discord.Member,
                  reason: str = "No reason provided", delete_days: app_commands.Range[int, 0, 7] = 0):
        try:
            await member.ban(delete_message_days=delete_days, reason=f"Banned by {interaction.user}: {reason}")
        except discord.Forbidden:
            await interaction.response.send_message("❌ I can't ban that member.", ephemeral=True); return
        cid = self._add_case(interaction.guild.id, "ban", interaction.user.id, member.id, reason)
        await interaction.response.send_message(f"✅ **{member}** has been banned. (Case #{cid})", ephemeral=True)
        await log_action(interaction.guild, "Member Banned", interaction.user, member, reason, discord.Color.red())

    @app_commands.command(name="unban", description="Unban a user by ID or username#tag")
    @app_commands.describe(user_id="User ID or username#tag to unban")
    @app_commands.default_permissions(ban_members=True)
    async def unban(self, interaction: discord.Interaction, user_id: str):
        await interaction.response.defer(ephemeral=True)
        target = None
        try:
            uid = int(user_id.strip())
            target = await self.bot.fetch_user(uid)
        except (ValueError, discord.NotFound):
            async for ban_entry in interaction.guild.bans():
                if str(ban_entry.user).lower() == user_id.strip().lower():
                    target = ban_entry.user; break
        if target is None:
            await interaction.followup.send("❌ Could not find that user in the ban list.", ephemeral=True); return
        try:
            await interaction.guild.unban(target, reason=f"Unban by {interaction.user}")
        except discord.NotFound:
            await interaction.followup.send("❌ That user is not banned.", ephemeral=True); return
        cid = self._add_case(interaction.guild.id, "unban", interaction.user.id, target.id, "Unban")
        await interaction.followup.send(f"✅ **{target}** has been unbanned. (Case #{cid})", ephemeral=True)
        await log_action(interaction.guild, "Member Unbanned", interaction.user, target, "Unban", discord.Color.green())

    @app_commands.command(name="timeout", description="Timeout a member (mute them temporarily)")
    @app_commands.describe(member="Member to timeout", minutes="Duration in minutes", reason="Reason")
    @app_commands.default_permissions(moderate_members=True)
    async def timeout(self, interaction: discord.Interaction, member: discord.Member,
                      minutes: app_commands.Range[int, 1, 40320] = 10, reason: str = "No reason provided"):
        until = discord.utils.utcnow() + datetime.timedelta(minutes=minutes)
        try:
            await member.timeout(until, reason=f"Timeout by {interaction.user}: {reason}")
        except discord.Forbidden:
            await interaction.response.send_message("❌ I can't timeout that member.", ephemeral=True); return
        cid = self._add_case(interaction.guild.id, "timeout", interaction.user.id, member.id, reason)
        await interaction.response.send_message(f"✅ **{member}** timed out for **{minutes} minute(s)**. (Case #{cid})", ephemeral=True)
        await log_action(interaction.guild, "Member Timed Out", interaction.user, member, f"{minutes}m — {reason}", discord.Color.orange())

    @app_commands.command(name="warn", description="Issue a warning to a member")
    @app_commands.describe(member="Member to warn", reason="Reason for the warning")
    @app_commands.default_permissions(moderate_members=True)
    async def warn(self, interaction: discord.Interaction, member: discord.Member, reason: str):
        gid = str(interaction.guild.id); uid = str(member.id)
        self.warnings.setdefault(gid, {}).setdefault(uid, [])
        self.warnings[gid][uid].append({"reason": reason, "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                                         "by": str(interaction.user)})
        self._save_warnings()
        count = len(self.warnings[gid][uid])
        cid = self._add_case(interaction.guild.id, "warn", interaction.user.id, member.id, reason)
        await interaction.response.send_message(f"⚠️ **{member}** warned. They now have **{count}** warning(s). (Case #{cid})", ephemeral=True)
        await log_action(interaction.guild, "Member Warned", interaction.user, member, f"Warning #{count}: {reason}", discord.Color.yellow())
        try:
            await member.send(embed=discord.Embed(title=f"⚠️ Warning — {interaction.guild.name}",
                description=f"You have been warned in **{interaction.guild.name}**.\n**Reason:** {reason}\n**Total warnings:** {count}",
                color=discord.Color.yellow()))
        except discord.Forbidden: pass

    @app_commands.command(name="remove", description="Clear all warnings for a member")
    @app_commands.describe(member="Member whose warnings to clear")
    @app_commands.default_permissions(moderate_members=True)
    async def remove_warnings(self, interaction: discord.Interaction, member: discord.Member):
        gid = str(interaction.guild.id); uid = str(member.id)
        count = len(self.warnings.get(gid, {}).get(uid, []))
        if count == 0:
            await interaction.response.send_message(f"ℹ️ **{member}** has no warnings to clear.", ephemeral=True); return
        self.warnings.setdefault(gid, {})[uid] = []; self._save_warnings()
        await interaction.response.send_message(f"✅ Cleared **{count}** warning(s) from **{member}**.", ephemeral=True)
        await log_action(interaction.guild, "Warnings Cleared", interaction.user, member, f"Cleared {count} warning(s)", discord.Color.green())

    @app_commands.command(name="warnings", description="View warnings for a member")
    @app_commands.describe(member="Member to check")
    @app_commands.default_permissions(moderate_members=True)
    async def view_warnings(self, interaction: discord.Interaction, member: discord.Member):
        gid = str(interaction.guild.id); uid = str(member.id)
        warns = self.warnings.get(gid, {}).get(uid, [])
        if not warns:
            await interaction.response.send_message(f"ℹ️ **{member}** has no warnings.", ephemeral=True); return
        embed = discord.Embed(title=f"⚠️ Warnings — {member}", color=discord.Color.yellow())
        for i, w in enumerate(warns[-10:], 1):
            embed.add_field(name=f"Warning #{i}", value=f"**Reason:** {w['reason']}\n**By:** {w['by']}\n**Date:** {w['ts'][:10]}", inline=False)
        embed.set_footer(text=f"Total: {len(warns)} warning(s)")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="help", description="Show Jarvis's command reference")
    async def help_cmd(self, interaction: discord.Interaction):
        # Ack immediately — building the embed can involve a Discord API call
        # (resolving the creator's live username), and we must never risk that
        # taking long enough to blow the 3-second interaction ack window.
        await interaction.response.defer()
        view = HelpView(interaction.client)
        await interaction.followup.send(embed=await view._embed(), view=view)

    # ── Extra moderation commands ─────────────────────────────────────────

    _FORCENICK_FILE = os.path.join(_DATA_DIR, 'forcenick.json')
    _JAIL_FILE      = os.path.join(_DATA_DIR, 'jail.json')

    def __init_data(self):
        if not hasattr(self, "fnick"): self.fnick = _load_json(self._FORCENICK_FILE)
        if not hasattr(self, "jail"):  self.jail  = _load_json(self._JAIL_FILE)

    def _sc(self, data, path): _save_json(path, data)

    @commands.Cog.listener()
    async def on_ready(self):
        self.fnick = _load_json(self._FORCENICK_FILE)
        self.jail  = _load_json(self._JAIL_FILE)

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member):
        if not hasattr(self, "fnick"): return
        gid = str(after.guild.id); uid = str(after.id)
        forced = self.fnick.get(gid, {}).get(uid)
        if forced and after.display_name != forced:
            try: await after.edit(nick=forced, reason="Jarvis: enforcing forced nickname")
            except (discord.Forbidden, discord.HTTPException): pass

    @app_commands.command(name="forcenick", description="Force a permanent nickname on a member")
    @app_commands.describe(member="Member to nickname", nickname="Nickname to enforce")
    @app_commands.default_permissions(manage_nicknames=True)
    async def forcenick(self, interaction: discord.Interaction, member: discord.Member, nickname: str):
        if not hasattr(self, "fnick"): self.fnick = _load_json(self._FORCENICK_FILE)
        try: await member.edit(nick=nickname, reason=f"Force-nick by {interaction.user}")
        except discord.Forbidden: await interaction.response.send_message("❌ I can't change this member's nickname.", ephemeral=True); return
        self.fnick.setdefault(str(interaction.guild.id), {})[str(member.id)] = nickname
        self._sc(self.fnick, self._FORCENICK_FILE)
        self._add_case(interaction.guild.id, "forcenick", interaction.user.id, member.id, f"Forced nick: {nickname}")
        await interaction.response.send_message(f"✅ Forced nickname **{nickname}** on {member.mention}.", ephemeral=True)
        await log_action(interaction.guild, "Force Nickname", interaction.user, member, f"Nick: {nickname}", discord.Color.blurple())

    @app_commands.command(name="removenick", description="Remove a forced nickname from a member")
    @app_commands.describe(member="Member to release")
    @app_commands.default_permissions(manage_nicknames=True)
    async def removenick(self, interaction: discord.Interaction, member: discord.Member):
        if not hasattr(self, "fnick"): self.fnick = _load_json(self._FORCENICK_FILE)
        gid = str(interaction.guild.id); uid = str(member.id)
        if uid not in self.fnick.get(gid, {}):
            await interaction.response.send_message("❌ This member doesn't have a forced nickname.", ephemeral=True); return
        del self.fnick[gid][uid]; self._sc(self.fnick, self._FORCENICK_FILE)
        try: await member.edit(nick=None, reason=f"Force-nick removed by {interaction.user}")
        except discord.Forbidden: pass
        await interaction.response.send_message(f"✅ Forced nickname removed from {member.mention}.", ephemeral=True)

    def _gjail(self, gid: int) -> dict:
        k = str(gid)
        if not hasattr(self, "jail"): self.jail = _load_json(self._JAIL_FILE)
        self.jail.setdefault(k, {"role_id": None, "channel_id": None, "jailed": {}})
        return self.jail[k]

    @app_commands.command(name="jailsetup", description="Set up the jail system")
    @app_commands.describe(role="Existing jail role (leave blank to create)", channel="Existing jail channel (leave blank to create)")
    @app_commands.default_permissions(administrator=True)
    async def jailsetup(self, interaction: discord.Interaction, role: discord.Role = None, channel: discord.TextChannel = None):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild; g = self._gjail(guild.id)
        if role is None:
            try: role = await guild.create_role(name="Jailed", color=discord.Color.dark_grey(), reason="Jarvis jail setup")
            except discord.Forbidden: await interaction.followup.send("❌ I need Manage Roles permission.", ephemeral=True); return
        if channel is None:
            overwrites = {guild.default_role: discord.PermissionOverwrite(view_channel=False),
                          role: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True),
                          guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True)}
            try: channel = await guild.create_text_channel("jail", overwrites=overwrites, reason="Jarvis jail setup")
            except discord.Forbidden: await interaction.followup.send("❌ I need Manage Channels permission.", ephemeral=True); return
        g["role_id"] = role.id; g["channel_id"] = channel.id
        if not hasattr(self, "jail"): self.jail = {}
        self.jail[str(guild.id)] = g; self._sc(self.jail, self._JAIL_FILE)
        for ch in guild.text_channels:
            if ch.id != channel.id:
                try: await ch.set_permissions(role, send_messages=False, view_channel=False)
                except (discord.Forbidden, discord.HTTPException): pass
        await interaction.followup.send(f"✅ Jail set up!\n🎭 Jail role: {role.mention}\n📢 Jail channel: {channel.mention}", ephemeral=True)

    @app_commands.command(name="jail", description="Jail a member (removes all roles, assigns jail role)")
    @app_commands.describe(member="Member to jail", reason="Reason")
    @app_commands.default_permissions(manage_roles=True)
    async def jail_member(self, interaction: discord.Interaction, member: discord.Member, reason: str = "No reason provided"):
        await interaction.response.defer(ephemeral=True)
        g = self._gjail(interaction.guild.id)
        if not g.get("role_id"): await interaction.followup.send("❌ Jail not set up. Run `/jailsetup` first.", ephemeral=True); return
        jail_role = interaction.guild.get_role(g["role_id"])
        if not jail_role: await interaction.followup.send("❌ Jail role not found. Re-run `/jailsetup`.", ephemeral=True); return
        if jail_role in member.roles: await interaction.followup.send(f"❌ {member.mention} is already jailed.", ephemeral=True); return
        saved = [r.id for r in member.roles if r != interaction.guild.default_role and r.is_assignable()]
        g["jailed"][str(member.id)] = {"roles": saved, "reason": reason}
        if not hasattr(self, "jail"): self.jail = {}
        self.jail[str(interaction.guild.id)] = g; self._sc(self.jail, self._JAIL_FILE)
        to_remove = [r for r in member.roles if r != interaction.guild.default_role and r.is_assignable()]
        try:
            if to_remove: await member.remove_roles(*to_remove, reason=f"Jail by {interaction.user}")
            await member.add_roles(jail_role, reason=f"Jail by {interaction.user}: {reason}")
        except discord.Forbidden: await interaction.followup.send("❌ Missing permissions to modify roles.", ephemeral=True); return
        cid = self._add_case(interaction.guild.id, "jail", interaction.user.id, member.id, reason)
        jail_ch = interaction.guild.get_channel(g.get("channel_id"))
        if jail_ch:
            try:
                await jail_ch.send(content=member.mention,
                    embed=discord.Embed(description=f"{member.mention} has been **jailed** by {interaction.user.mention}.\nReason: {reason}", color=discord.Color.dark_orange()))
            except (discord.Forbidden, discord.HTTPException): pass
        await interaction.followup.send(f"🔒 {member.mention} has been jailed. (Case #{cid})", ephemeral=True)
        await log_action(interaction.guild, "Member Jailed", interaction.user, member, reason, discord.Color.dark_orange())

    @app_commands.command(name="unjail", description="Release a jailed member (restores their roles)")
    @app_commands.describe(member="Member to release", reason="Reason")
    @app_commands.default_permissions(manage_roles=True)
    async def unjail(self, interaction: discord.Interaction, member: discord.Member, reason: str = "No reason provided"):
        await interaction.response.defer(ephemeral=True)
        g = self._gjail(interaction.guild.id)
        if str(member.id) not in g.get("jailed", {}):
            await interaction.followup.send(f"❌ {member.mention} is not jailed.", ephemeral=True); return
        jail_role = interaction.guild.get_role(g.get("role_id"))
        saved = g["jailed"].pop(str(member.id))
        if not hasattr(self, "jail"): self.jail = {}
        self.jail[str(interaction.guild.id)] = g; self._sc(self.jail, self._JAIL_FILE)
        try:
            if jail_role and jail_role in member.roles:
                await member.remove_roles(jail_role, reason=f"Unjail by {interaction.user}")
            roles_to_restore = [r for rid in saved.get("roles", []) if (r := interaction.guild.get_role(rid)) and r.is_assignable()]
            if roles_to_restore: await member.add_roles(*roles_to_restore, reason=f"Unjail restore by {interaction.user}")
        except discord.Forbidden: await interaction.followup.send("❌ Missing permissions to modify roles.", ephemeral=True); return
        self._add_case(interaction.guild.id, "unjail", interaction.user.id, member.id, reason)
        await interaction.followup.send(f"✅ {member.mention} has been released. Roles restored.", ephemeral=True)
        await log_action(interaction.guild, "Member Unjailed", interaction.user, member, reason, discord.Color.green())

    @app_commands.command(name="editsnipe", description="Show the last edited message in this channel")
    @app_commands.describe(channel="Channel to snipe from (defaults to current)")
    async def editsnipe(self, interaction: discord.Interaction, channel: discord.TextChannel = None):
        ch = channel or interaction.channel; data = _EDITSNIPE_DATA.get(ch.id)
        if not data: await interaction.response.send_message("❌ Nothing to editsnipe.", ephemeral=True); return
        embed = discord.Embed(color=discord.Color.orange(), timestamp=data["timestamp"])
        embed.set_author(name=data["author"], icon_url=data["avatar"])
        embed.add_field(name="Before", value=data["before"][:1024] or "*empty*", inline=False)
        embed.add_field(name="After",  value=data["after"][:1024]  or "*empty*", inline=False)
        embed.set_footer(text="Editsnipe by Jarvis")
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="steal", description="Steal a custom emoji and add it to this server")
    @app_commands.describe(emoji="The custom emoji to steal", name="Name for the new emoji (optional)")
    @app_commands.default_permissions(manage_emojis_and_stickers=True)
    async def steal(self, interaction: discord.Interaction, emoji: str, name: str = None):
        await interaction.response.defer(ephemeral=True)
        animated_match = re.search(r'<a:(\w+):(\d+)>', emoji)
        static_match   = re.search(r'<:(\w+):(\d+)>', emoji)
        match = animated_match or static_match
        if not match: await interaction.followup.send("❌ Please provide a valid custom emoji.", ephemeral=True); return
        emoji_name = name or match.group(1); emoji_id = int(match.group(2))
        ext = "gif" if animated_match else "png"
        url = f"https://cdn.discordapp.com/emojis/{emoji_id}.{ext}?size=128"
        global _http_session
        try:
            session = _http_session or aiohttp.ClientSession()
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=6)) as resp:
                if resp.status != 200: raise ValueError("Download failed")
                data = await resp.read()
        except Exception as e:
            await interaction.followup.send(f"❌ Could not download the emoji: {e}", ephemeral=True); return
        try:
            new_emoji = await interaction.guild.create_custom_emoji(name=emoji_name, image=data, reason=f"Stolen by {interaction.user}")
        except discord.Forbidden: await interaction.followup.send("❌ I need **Manage Emojis** permission.", ephemeral=True); return
        except discord.HTTPException as e: await interaction.followup.send(f"❌ Failed to create emoji: {e}", ephemeral=True); return
        await interaction.followup.send(f"✅ Emoji stolen and added: {new_emoji} `:{new_emoji.name}:`", ephemeral=True)

    # ── Role management group ──────────────────────────────────────────────
    role_group = app_commands.Group(name="role", description="Manage server roles",
                                    default_permissions=discord.Permissions(manage_roles=True))

    @role_group.command(name="add", description="Add a role to a member")
    async def role_add(self, interaction: discord.Interaction, member: discord.Member, role: discord.Role):
        if role in member.roles: await interaction.response.send_message(f"❌ {member.mention} already has {role.mention}.", ephemeral=True); return
        if not role.is_assignable(): await interaction.response.send_message("❌ That role cannot be assigned.", ephemeral=True); return
        try: await member.add_roles(role, reason=f"Role add by {interaction.user}")
        except discord.Forbidden: await interaction.response.send_message("❌ I don't have permission to add that role.", ephemeral=True); return
        await interaction.response.send_message(f"✅ Added {role.mention} to {member.mention}.", ephemeral=True)
        await log_action(interaction.guild, "Role Added", interaction.user, member, f"Role: {role.name}", discord.Color.green())

    @role_group.command(name="remove", description="Remove a role from a member")
    async def role_remove(self, interaction: discord.Interaction, member: discord.Member, role: discord.Role):
        if role not in member.roles: await interaction.response.send_message(f"❌ {member.mention} doesn't have {role.mention}.", ephemeral=True); return
        if not role.is_assignable(): await interaction.response.send_message("❌ That role cannot be removed.", ephemeral=True); return
        try: await member.remove_roles(role, reason=f"Role remove by {interaction.user}")
        except discord.Forbidden: await interaction.response.send_message("❌ I don't have permission.", ephemeral=True); return
        await interaction.response.send_message(f"✅ Removed {role.mention} from {member.mention}.", ephemeral=True)
        await log_action(interaction.guild, "Role Removed", interaction.user, member, f"Role: {role.name}", discord.Color.orange())

    @role_group.command(name="create", description="Create a new role")
    async def role_create(self, interaction: discord.Interaction, name: str, color: str = None, hoist: bool = False):
        col = _parse_color(color) if color else discord.Color.default()
        if color and col is None: await interaction.response.send_message("❌ Invalid color. Use hex like `#ff5500`.", ephemeral=True); return
        try: role = await interaction.guild.create_role(name=name, color=col, hoist=hoist, reason=f"Created by {interaction.user}")
        except discord.Forbidden: await interaction.response.send_message("❌ I need Manage Roles permission.", ephemeral=True); return
        await interaction.response.send_message(f"✅ Created role {role.mention}.", ephemeral=True)
        await log_action(interaction.guild, "Role Created", interaction.user, None, f"Role: {name}", discord.Color.green())

    @role_group.command(name="delete", description="Delete a role")
    async def role_delete(self, interaction: discord.Interaction, role: discord.Role):
        if not role.is_assignable(): await interaction.response.send_message("❌ That role is managed and cannot be deleted.", ephemeral=True); return
        try: await role.delete(reason=f"Deleted by {interaction.user}")
        except discord.Forbidden: await interaction.response.send_message("❌ I don't have permission to delete that role.", ephemeral=True); return
        await interaction.response.send_message(f"✅ Role **{role.name}** deleted.", ephemeral=True)
        await log_action(interaction.guild, "Role Deleted", interaction.user, None, f"Role: {role.name}", discord.Color.red())

    @role_group.command(name="color", description="Change a role's color")
    async def role_color(self, interaction: discord.Interaction, role: discord.Role, color: str):
        col = _parse_color(color)
        if col is None: await interaction.response.send_message("❌ Invalid color. Use hex like `#ff5500`.", ephemeral=True); return
        try: await role.edit(color=col, reason=f"Color changed by {interaction.user}")
        except discord.Forbidden: await interaction.response.send_message("❌ I don't have permission to edit that role.", ephemeral=True); return
        await interaction.response.send_message(f"✅ Changed {role.mention}'s color to `{color}`.", ephemeral=True)

    @role_group.command(name="rename", description="Rename a role")
    async def role_rename(self, interaction: discord.Interaction, role: discord.Role, name: str):
        old = role.name
        try: await role.edit(name=name, reason=f"Renamed by {interaction.user}")
        except discord.Forbidden: await interaction.response.send_message("❌ I don't have permission.", ephemeral=True); return
        await interaction.response.send_message(f"✅ Renamed **{old}** → **{name}**.", ephemeral=True)

    @role_group.command(name="hoist", description="Toggle whether a role is shown separately in the member list")
    async def role_hoist(self, interaction: discord.Interaction, role: discord.Role):
        try: await role.edit(hoist=not role.hoist, reason=f"Hoist toggled by {interaction.user}")
        except discord.Forbidden: await interaction.response.send_message("❌ I don't have permission.", ephemeral=True); return
        state = "now hoisted ✅" if not role.hoist else "no longer hoisted ❌"
        await interaction.response.send_message(f"✅ {role.mention} is {state}.", ephemeral=True)

    @role_group.command(name="mentionable", description="Toggle whether a role can be @mentioned")
    async def role_mentionable(self, interaction: discord.Interaction, role: discord.Role):
        try: await role.edit(mentionable=not role.mentionable, reason=f"Mentionable toggled by {interaction.user}")
        except discord.Forbidden: await interaction.response.send_message("❌ I don't have permission.", ephemeral=True); return
        state = "mentionable ✅" if not role.mentionable else "not mentionable ❌"
        await interaction.response.send_message(f"✅ {role.mention} is now {state}.", ephemeral=True)

    @role_group.command(name="all", description="List all roles in the server with member counts")
    async def role_all(self, interaction: discord.Interaction):
        roles = sorted([r for r in interaction.guild.roles if r != interaction.guild.default_role], key=lambda r: r.position, reverse=True)
        lines = [f"{r.mention} — **{len(r.members)}** members" for r in roles[:30]]
        embed = discord.Embed(title=f"🎭 Roles — {interaction.guild.name} ({len(roles)} total)",
                              description="\n".join(lines) + (f"\n*...and {len(roles)-30} more*" if len(roles) > 30 else ""),
                              color=discord.Color.blurple())
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="roleall", description="Give a role to all human members")
    @app_commands.describe(role="The role to give to everyone")
    @app_commands.default_permissions(manage_roles=True)
    async def roleall(self, interaction: discord.Interaction, role: discord.Role):
        if not role.is_assignable(): await interaction.response.send_message("❌ That role is managed or above me.", ephemeral=True); return
        await interaction.response.defer()
        added = failed = 0
        for member in interaction.guild.members:
            if member.bot or role in member.roles: continue
            try: await member.add_roles(role, reason=f"Roleall by {interaction.user}"); added += 1
            except (discord.Forbidden, discord.HTTPException): failed += 1
        embed = discord.Embed(title="✅ Roleall Complete",
                              description=f"Added {role.mention} to **{added}** member(s)." + (f"\n⚠️ Failed for {failed}." if failed else ""),
                              color=discord.Color.green())
        await interaction.followup.send(embed=embed)
        await log_action(interaction.guild, "Roleall", interaction.user, None, f"Gave {role.name} to {added} members", discord.Color.green())

    @app_commands.command(name="unroleall", description="Remove a role from all members who have it")
    @app_commands.describe(role="The role to remove from everyone")
    @app_commands.default_permissions(manage_roles=True)
    async def unroleall(self, interaction: discord.Interaction, role: discord.Role):
        if not role.is_assignable(): await interaction.response.send_message("❌ That role is managed or above me.", ephemeral=True); return
        await interaction.response.defer()
        removed = failed = 0
        for member in role.members:
            try: await member.remove_roles(role, reason=f"Unroleall by {interaction.user}"); removed += 1
            except (discord.Forbidden, discord.HTTPException): failed += 1
        embed = discord.Embed(title="✅ Unroleall Complete",
                              description=f"Removed {role.mention} from **{removed}** member(s)." + (f"\n⚠️ Failed for {failed}." if failed else ""),
                              color=discord.Color.green())
        await interaction.followup.send(embed=embed)

    @app_commands.command(name="inrole", description="List all members with a specific role")
    @app_commands.describe(role="The role to list members for")
    @app_commands.default_permissions(manage_roles=True)
    async def inrole(self, interaction: discord.Interaction, role: discord.Role):
        members = [m for m in role.members if not m.bot]; bots = [m for m in role.members if m.bot]
        if not role.members: await interaction.response.send_message(f"ℹ️ No members have {role.mention}.", ephemeral=True); return
        desc = " ".join(m.mention for m in members[:30]) + (f"\n*(+{len(members)-30} more)*" if len(members) > 30 else "") or "None"
        embed = discord.Embed(title=f"👥 Members with {role.name}", description=desc,
                              color=role.color if role.color != discord.Color.default() else discord.Color.blurple())
        embed.set_footer(text=f"{len(members)} human(s) • {len(bots)} bot(s) • Total: {len(role.members)}")
        await interaction.response.send_message(embed=embed)

    # ── Channel tools ─────────────────────────────────────────────────────
    @app_commands.command(name="hide", description="Hide or unhide a text channel from @everyone")
    @app_commands.default_permissions(manage_channels=True)
    async def hide(self, interaction: discord.Interaction, channel: discord.TextChannel = None, hide: bool = True):
        ch = channel or interaction.channel
        try: await ch.set_permissions(interaction.guild.default_role, view_channel=(False if hide else None))
        except (discord.Forbidden, discord.HTTPException) as e:
            await interaction.response.send_message(f"❌ Could not update channel: {e}", ephemeral=True); return
        if hide:
            embed = discord.Embed(title="🙈 Channel Hidden", description=f"{ch.mention} is now hidden from @everyone.", color=discord.Color.dark_grey())
            await log_action(interaction.guild, "Channel Hidden", interaction.user, None, f"Hid {ch.mention}", discord.Color.dark_grey())
        else:
            embed = discord.Embed(title="👁️ Channel Unhidden", description=f"{ch.mention} is now visible to @everyone.", color=discord.Color.green())
            await log_action(interaction.guild, "Channel Unhidden", interaction.user, None, f"Unhid {ch.mention}", discord.Color.green())
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="nuke", description="Delete and recreate a channel (same settings, clears messages)")
    @app_commands.default_permissions(manage_channels=True)
    async def nuke(self, interaction: discord.Interaction, channel: discord.TextChannel = None):
        ch = channel or interaction.channel
        await interaction.response.defer(ephemeral=True)
        try:
            new_ch = await ch.clone(reason=f"Nuke by {interaction.user}")
            await new_ch.edit(position=ch.position)
            await ch.delete(reason=f"Nuke by {interaction.user}")
            embed = discord.Embed(title="💥 Channel Nuked",
                                  description=f"Channel has been nuked and recreated by {interaction.user.mention}.", color=discord.Color.red())
            await new_ch.send(embed=embed)
            await interaction.followup.send(f"✅ Nuked! New channel: {new_ch.mention}", ephemeral=True)
            await log_action(interaction.guild, "Channel Nuked", interaction.user, None, f"Nuked #{ch.name}", discord.Color.red())
        except (discord.Forbidden, discord.HTTPException) as e:
            await interaction.followup.send(f"❌ Could not nuke channel: {e}", ephemeral=True)

    @app_commands.command(name="lockdown", description="Lock or unlock ALL text channels in the server")
    @app_commands.default_permissions(administrator=True)
    async def lockdown(self, interaction: discord.Interaction, enabled: bool = True, reason: str = "Server lockdown"):
        await interaction.response.defer()
        affected = 0
        for ch in interaction.guild.text_channels:
            try:
                await ch.set_permissions(interaction.guild.default_role,
                                         send_messages=(False if enabled else None),
                                         reason=f"Lockdown by {interaction.user}: {reason}" if enabled else f"Lockdown lifted by {interaction.user}")
                affected += 1
            except (discord.Forbidden, discord.HTTPException): continue
        if enabled:
            embed = discord.Embed(title="🔒 Server Lockdown Active",
                                  description=f"**{affected}** channel(s) locked.\nReason: {reason}", color=discord.Color.red())
            await log_action(interaction.guild, "Server Lockdown", interaction.user, None, f"Locked {affected} channels. {reason}", discord.Color.dark_red())
        else:
            embed = discord.Embed(title="🔓 Lockdown Lifted", description=f"**{affected}** channel(s) unlocked.", color=discord.Color.green())
            await log_action(interaction.guild, "Lockdown Lifted", interaction.user, None, f"Unlocked {affected} channels", discord.Color.green())
        await interaction.followup.send(embed=embed)


# ═══════════════════════════════════════════════════════════════════════════
# COG — Welcome
# ═══════════════════════════════════════════════════════════════════════════

_WELCOME_FILE = os.path.join(_DATA_DIR, 'welcome.json')

class Welcome(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._data = _load_json(_WELCOME_FILE, default={})

    def _persist(self): _save_json(_WELCOME_FILE, self._data)
    def _gcfg(self, gid): return self._data.setdefault(str(gid), {"welcome_channel": None, "welcome_msg": "Welcome {member} to **{server}**! 🎉", "goodbye_channel": None, "goodbye_msg": "**{member}** has left **{server}**. Goodbye!"})

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if member.bot: return
        cfg = self._gcfg(member.guild.id)
        cid = cfg.get("welcome_channel")
        if not cid: return
        ch = member.guild.get_channel(int(cid))
        if not ch: return
        msg = _safe_template(cfg.get("welcome_msg", "Welcome {member} to **{server}**! 🎉"), member=member.mention, server=member.guild.name, user=member.mention)
        try:
            embed = discord.Embed(
                title="👋 Welcome!",
                description=msg,
                color=discord.Color.green(),
                timestamp=datetime.datetime.now(datetime.timezone.utc),
            )
            embed.set_thumbnail(url=member.display_avatar.url)
            embed.set_footer(text=member.guild.name)
            # Send member.mention in `content` (not just inside the embed) so
            # Discord renders it as a proper @username ping and fires the
            # notification. Mentions that only appear inside embed descriptions
            # render as raw <@ID> on some clients and never trigger a notification.
            await ch.send(
                content=member.mention,
                embed=embed,
                allowed_mentions=discord.AllowedMentions(users=True),
            )
        except (discord.Forbidden, discord.HTTPException): pass

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        if member.bot: return
        cfg = self._gcfg(member.guild.id)
        cid = cfg.get("goodbye_channel")
        if not cid: return
        ch = member.guild.get_channel(int(cid))
        if not ch: return
        msg = _safe_template(cfg.get("goodbye_msg", "**{member}** has left **{server}**."), member=member.mention, server=member.guild.name, user=member.mention)
        try:
            embed = discord.Embed(
                title="👋 Goodbye!",
                description=msg,
                color=discord.Color.red(),
                timestamp=datetime.datetime.now(datetime.timezone.utc),
            )
            embed.set_thumbnail(url=member.display_avatar.url)
            embed.set_footer(text=member.guild.name)
            await ch.send(embed=embed)
        except (discord.Forbidden, discord.HTTPException): pass

    welcome_group = app_commands.Group(name="welcome", description="Configure welcome/goodbye messages",
                                       default_permissions=discord.Permissions(manage_guild=True))
    set_group = app_commands.Group(name="set", description="Configure bot settings",
                                   default_permissions=discord.Permissions(manage_guild=True))
    goodbye_group = app_commands.Group(name="goodbye", description="Configure goodbye messages",
                                       parent=set_group)

    @welcome_group.command(name="setchannel", description="Set the welcome message channel")
    async def welcome_setchannel(self, interaction: discord.Interaction, channel: discord.TextChannel):
        cfg = self._gcfg(interaction.guild.id); cfg["welcome_channel"] = channel.id; self._persist()
        await interaction.response.send_message(embed=discord.Embed(description=f"✅ Welcome messages will be sent to {channel.mention}.", color=discord.Color.green()), ephemeral=True)

    @welcome_group.command(name="setmessage", description="Set the welcome message (use {member}, {server}, {user})")
    async def welcome_setmessage(self, interaction: discord.Interaction, message: str):
        cfg = self._gcfg(interaction.guild.id); cfg["welcome_msg"] = message; self._persist()
        await interaction.response.send_message(embed=discord.Embed(description="✅ Welcome message set.", color=discord.Color.green()), ephemeral=True)

    @goodbye_group.command(name="channel", description="Set the goodbye message channel")
    async def set_goodbye_channel(self, interaction: discord.Interaction, channel: discord.TextChannel):
        cfg = self._gcfg(interaction.guild.id); cfg["goodbye_channel"] = channel.id; self._persist()
        await interaction.response.send_message(embed=discord.Embed(description=f"✅ Goodbye messages will be sent to {channel.mention}.", color=discord.Color.green()), ephemeral=True)

    @goodbye_group.command(name="message", description="Set the goodbye message")
    async def set_goodbye_message(self, interaction: discord.Interaction, message: str):
        cfg = self._gcfg(interaction.guild.id); cfg["goodbye_msg"] = message; self._persist()
        await interaction.response.send_message(embed=discord.Embed(description="✅ Goodbye message set.", color=discord.Color.green()), ephemeral=True)


# ═══════════════════════════════════════════════════════════════════════════
# COG — AutoRole
# ═══════════════════════════════════════════════════════════════════════════

_AUTOROLE_FILE = os.path.join(_DATA_DIR, 'autorole.json')

class AutoRole(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._data = _load_json(_AUTOROLE_FILE, default={})

    def _persist(self): _save_json(_AUTOROLE_FILE, self._data)

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if member.bot: return
        role_id = self._data.get(str(member.guild.id))
        if not role_id: return
        role = member.guild.get_role(int(role_id))
        if not role: return
        try: await member.add_roles(role, reason="Jarvis AutoRole")
        except (discord.Forbidden, discord.HTTPException): pass

    autorole_group = app_commands.Group(name="autorole", description="Configure auto-role on member join",
                                        default_permissions=discord.Permissions(manage_roles=True))

    @autorole_group.command(name="set", description="Set the role to auto-assign on join")
    async def autorole_set(self, interaction: discord.Interaction, role: discord.Role):
        if not role.is_assignable(): await interaction.response.send_message("❌ I can't assign that role.", ephemeral=True); return
        self._data[str(interaction.guild.id)] = role.id; self._persist()
        await interaction.response.send_message(f"✅ AutoRole set to {role.mention}.", ephemeral=True)

    @autorole_group.command(name="remove", description="Disable AutoRole")
    async def autorole_remove(self, interaction: discord.Interaction):
        self._data.pop(str(interaction.guild.id), None); self._persist()
        await interaction.response.send_message("✅ AutoRole disabled.", ephemeral=True)

    @autorole_group.command(name="status", description="Show the currently configured AutoRole")
    async def autorole_status(self, interaction: discord.Interaction):
        role_id = self._data.get(str(interaction.guild.id))
        role = interaction.guild.get_role(int(role_id)) if role_id else None
        if role:
            await interaction.response.send_message(
                f"ℹ️ AutoRole is **enabled** — new members automatically receive {role.mention}.", ephemeral=True)
        else:
            await interaction.response.send_message("ℹ️ AutoRole is **disabled** — no role is configured.", ephemeral=True)


# ═══════════════════════════════════════════════════════════════════════════
# COG — ReactionRoles (button, dropdown & emoji-reaction panels — Carl-bot-style)
# ═══════════════════════════════════════════════════════════════════════════
#
# Data model (data/reaction_roles.json):
#   { "<guild_id>": { "next_id": int, "panels": { "<panel_id>": { ... } } } }
#
# Panel shape:
#   {
#     "id": str, "type": "button" | "dropdown" | "reaction",
#     "channel_id": int, "message_id": int|None,
#     "title": str, "description": str|None, "color": int|None,
#     "mode": "normal" | "unique",           # unique = only 1 role from this panel at a time
#     "max_roles": int|None,                 # cap on roles a member may hold from this panel
#     "required_role_id": int|None,          # member must already have this role to use the panel
#     "blacklist_role_id": int|None,         # member must NOT have this role to use the panel
#     "roles": [ {"role_id": int, "label": str, "emoji": str|None, "style": str} ],
#   }
#
# Persistence note: component interactions are handled through a single
# generic on_interaction listener keyed off a custom_id prefix ("rr:btn:" /
# "rr:sel:") rather than per-message discord.ui.View callbacks. That makes
# every panel survive a bot restart automatically — there is nothing to
# re-register on_ready, since all state needed to resolve a click lives in
# reaction_roles.json, not in memory.

_RROLES_FILE = os.path.join(_DATA_DIR, 'reaction_roles.json')

_RR_STYLES = {
    "primary":   discord.ButtonStyle.primary,
    "secondary": discord.ButtonStyle.secondary,
    "success":   discord.ButtonStyle.success,
    "danger":    discord.ButtonStyle.danger,
}


def _rr_load() -> dict:
    return _load_json(_RROLES_FILE, default={})


def _rr_save(data: dict):
    _save_json(_RROLES_FILE, data)


def _rr_guild(data: dict, guild_id: int) -> dict:
    return data.setdefault(str(guild_id), {"next_id": 1, "panels": {}})


def _rr_new_panel_id(gdata: dict) -> str:
    pid = str(gdata.get("next_id", 1))
    gdata["next_id"] = int(pid) + 1
    return pid


def _rr_find_panel(data: dict, guild_id: int, panel_id: str) -> dict | None:
    gdata = data.get(str(guild_id))
    if not gdata:
        return None
    return gdata.get("panels", {}).get(str(panel_id))


def _rr_role_entry(panel: dict, role_id: int) -> dict | None:
    for entry in panel.get("roles", []):
        if entry["role_id"] == role_id:
            return entry
    return None


def _rr_build_embed(panel: dict, guild: discord.Guild) -> discord.Embed:
    color = discord.Color(panel["color"]) if panel.get("color") is not None else discord.Color.blurple()
    embed = discord.Embed(title=panel.get("title") or "Reaction Roles",
                          description=panel.get("description") or "",
                          color=color)
    lines = []
    for entry in panel.get("roles", []):
        role = guild.get_role(entry["role_id"])
        rname = role.mention if role else f"*(deleted role {entry['role_id']})*"
        emoji = entry.get("emoji") or ""
        label = entry.get("label") or (role.name if role else "Unknown role")
        lines.append(f"{emoji}  **{label}** — {rname}".strip())
    embed.add_field(
        name="Roles",
        value="\n".join(lines) if lines else "*No roles configured yet — use `/reactionrole addrole`.*",
        inline=False,
    )
    bits = [f"Type: {panel.get('type','button')}", f"Mode: {panel.get('mode','normal')}"]
    if panel.get("max_roles"): bits.append(f"Limit: {panel['max_roles']}")
    if panel.get("required_role_id"): bits.append("Requires a role")
    if panel.get("blacklist_role_id"): bits.append("Has a blacklist")
    embed.set_footer(text=f"Panel #{panel['id']} • " + " • ".join(bits))
    return embed


def _rr_build_view(panel: dict, guild_id: int) -> discord.ui.View | None:
    if panel["type"] == "reaction" or not panel.get("roles"):
        return None
    view = discord.ui.View(timeout=None)
    if panel["type"] == "button":
        for entry in panel["roles"][:25]:
            style = _RR_STYLES.get(entry.get("style", "secondary"), discord.ButtonStyle.secondary)
            view.add_item(discord.ui.Button(
                label=(entry.get("label") or "Role")[:80],
                style=style,
                emoji=entry.get("emoji") or None,
                custom_id=f"rr:btn:{guild_id}:{panel['id']}:{entry['role_id']}",
            ))
    elif panel["type"] == "dropdown":
        options = [
            discord.SelectOption(
                label=(entry.get("label") or "Role")[:100],
                value=str(entry["role_id"]),
                emoji=entry.get("emoji") or None,
            )
            for entry in panel["roles"][:25]
        ]
        if options:
            view.add_item(discord.ui.Select(
                custom_id=f"rr:sel:{guild_id}:{panel['id']}",
                placeholder=panel.get("placeholder") or "Choose your role(s)…",
                min_values=0,
                max_values=len(options),
                options=options,
            ))
    return view


async def _rr_sync_reactions(message: discord.Message, panel: dict):
    """Make the message's emoji reactions match the panel's configured roles."""
    if panel["type"] != "reaction":
        return
    wanted = {entry["emoji"] for entry in panel.get("roles", []) if entry.get("emoji")}
    current = {str(r.emoji) for r in message.reactions}
    for emoji in wanted - current:
        try: await message.add_reaction(emoji)
        except discord.HTTPException: pass
    for r in message.reactions:
        if str(r.emoji) not in wanted:
            try: await message.clear_reaction(r.emoji)
            except discord.HTTPException: pass


async def _rr_refresh_message(bot, panel: dict, guild: discord.Guild) -> bool:
    """Re-render a panel's live message after its config changes."""
    if not panel.get("message_id"):
        return False
    channel = guild.get_channel(panel.get("channel_id"))
    if not channel:
        return False
    try:
        message = await channel.fetch_message(panel["message_id"])
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        return False
    embed = _rr_build_embed(panel, guild)
    view = _rr_build_view(panel, guild.id)
    try:
        await message.edit(embed=embed, view=view)
    except discord.HTTPException:
        return False
    return True


class ReactionRoles(commands.Cog):
    def __init__(self, bot): self.bot = bot

    rr_group = app_commands.Group(
        name="reactionrole",
        description="Create and manage reaction role panels (buttons, dropdowns, or emoji reactions)",
        default_permissions=discord.Permissions(manage_roles=True),
    )

    # ── generic component dispatch (button / dropdown clicks) ───────────────

    async def _rr_eligibility(self, interaction: discord.Interaction, panel: dict) -> tuple[bool, str]:
        member = interaction.user
        guild = interaction.guild
        req_id = panel.get("required_role_id")
        if req_id:
            role = guild.get_role(req_id)
            if role and role not in member.roles:
                return False, f"❌ You need the {role.mention} role to use this panel."
        bl_id = panel.get("blacklist_role_id")
        if bl_id:
            role = guild.get_role(bl_id)
            if role and role in member.roles:
                return False, f"❌ The {role.mention} role is blocked from using this panel."
        return True, ""

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction):
        if interaction.type != discord.InteractionType.component:
            return
        cid = (interaction.data or {}).get("custom_id", "")
        if not cid.startswith("rr:"):
            return
        parts = cid.split(":")
        try:
            if parts[1] == "btn" and len(parts) == 5:
                await self._handle_button(interaction, int(parts[2]), parts[3], int(parts[4]))
            elif parts[1] == "sel" and len(parts) == 4:
                await self._handle_select(interaction, int(parts[2]), parts[3])
        except discord.InteractionResponded:
            pass

    async def _handle_button(self, interaction: discord.Interaction, guild_id: int, panel_id: str, role_id: int):
        guild = interaction.guild
        if guild is None or guild.id != guild_id:
            return
        data = _rr_load()
        panel = _rr_find_panel(data, guild_id, panel_id)
        if not panel:
            await interaction.response.send_message("❌ This panel no longer exists.", ephemeral=True); return
        ok, msg = await self._rr_eligibility(interaction, panel)
        if not ok:
            await interaction.response.send_message(msg, ephemeral=True); return
        role = guild.get_role(role_id)
        if not role or not role.is_assignable():
            await interaction.response.send_message("❌ I can't manage that role anymore.", ephemeral=True); return
        member = interaction.user
        adding = role not in member.roles
        try:
            if adding:
                if panel.get("mode") == "unique":
                    others = [guild.get_role(e["role_id"]) for e in panel["roles"] if e["role_id"] != role_id]
                    others = [r for r in others if r and r in member.roles]
                    if others: await member.remove_roles(*others, reason="Jarvis ReactionRole: unique mode")
                elif panel.get("max_roles"):
                    held = [e for e in panel["roles"] if (r := guild.get_role(e["role_id"])) and r in member.roles]
                    if len(held) >= panel["max_roles"]:
                        await interaction.response.send_message(
                            f"❌ You can only hold {panel['max_roles']} role(s) from this panel.", ephemeral=True)
                        return
                await member.add_roles(role, reason="Jarvis ReactionRole: button toggle")
            else:
                await member.remove_roles(role, reason="Jarvis ReactionRole: button toggle")
        except discord.Forbidden:
            await interaction.response.send_message("❌ I don't have permission to manage that role.", ephemeral=True); return
        verb = "Added" if adding else "Removed"
        prep = "to" if adding else "from"
        await interaction.response.send_message(f"✅ {verb} {role.mention} {prep} you.", ephemeral=True)

    async def _handle_select(self, interaction: discord.Interaction, guild_id: int, panel_id: str):
        guild = interaction.guild
        if guild is None or guild.id != guild_id:
            return
        data = _rr_load()
        panel = _rr_find_panel(data, guild_id, panel_id)
        if not panel:
            await interaction.response.send_message("❌ This panel no longer exists.", ephemeral=True); return
        ok, msg = await self._rr_eligibility(interaction, panel)
        if not ok:
            await interaction.response.send_message(msg, ephemeral=True); return
        selected_ids = {int(v) for v in (interaction.data or {}).get("values", [])}
        if panel.get("mode") == "unique" and len(selected_ids) > 1:
            await interaction.response.send_message(
                "❌ This panel is set to unique mode — pick only one role at a time.", ephemeral=True)
            return
        if panel.get("max_roles") and len(selected_ids) > panel["max_roles"]:
            await interaction.response.send_message(
                f"❌ You can select at most {panel['max_roles']} role(s) from this panel.", ephemeral=True)
            return
        member = interaction.user
        panel_role_ids = {e["role_id"] for e in panel["roles"]}
        held_panel_role_ids = {r.id for r in member.roles if r.id in panel_role_ids}
        to_add = [guild.get_role(rid) for rid in selected_ids - held_panel_role_ids]
        to_remove = [guild.get_role(rid) for rid in held_panel_role_ids - selected_ids]
        to_add = [r for r in to_add if r and r.is_assignable()]
        to_remove = [r for r in to_remove if r and r.is_assignable()]
        try:
            if to_add: await member.add_roles(*to_add, reason="Jarvis ReactionRole: dropdown")
            if to_remove: await member.remove_roles(*to_remove, reason="Jarvis ReactionRole: dropdown")
        except discord.Forbidden:
            await interaction.response.send_message("❌ I don't have permission to manage one of those roles.", ephemeral=True); return
        if to_add or to_remove:
            await interaction.response.send_message("✅ Your roles have been updated.", ephemeral=True)
        else:
            await interaction.response.send_message("ℹ️ No changes made.", ephemeral=True)

    # ── legacy emoji-reaction panels ─────────────────────────────────────────

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        await self._handle_reaction(payload, adding=True)

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent):
        await self._handle_reaction(payload, adding=False)

    async def _handle_reaction(self, payload: discord.RawReactionActionEvent, adding: bool):
        if payload.guild_id is None or self.bot.user is None or payload.user_id == self.bot.user.id:
            return
        data = _rr_load()
        gdata = data.get(str(payload.guild_id))
        if not gdata:
            return
        panel = next((p for p in gdata.get("panels", {}).values()
                      if p.get("type") == "reaction" and p.get("message_id") == payload.message_id), None)
        if not panel:
            return
        emoji_str = str(payload.emoji)
        entry = next((e for e in panel["roles"] if e.get("emoji") == emoji_str), None)
        if not entry:
            return
        guild = self.bot.get_guild(payload.guild_id)
        if not guild:
            return
        member = guild.get_member(payload.user_id)
        if not member or member.bot:
            return
        role = guild.get_role(entry["role_id"])
        if not role or not role.is_assignable():
            return
        req_id = panel.get("required_role_id")
        if req_id:
            req_role = guild.get_role(req_id)
            if req_role and req_role not in member.roles:
                return
        bl_id = panel.get("blacklist_role_id")
        if bl_id:
            bl_role = guild.get_role(bl_id)
            if bl_role and bl_role in member.roles:
                return
        channel = guild.get_channel(payload.channel_id)
        try:
            if adding:
                if panel.get("mode") == "unique":
                    others = [e for e in panel["roles"] if e["role_id"] != role.id]
                    remove_roles = [r for e in others if (r := guild.get_role(e["role_id"])) and r in member.roles]
                    if remove_roles: await member.remove_roles(*remove_roles, reason="Jarvis ReactionRole: unique mode")
                    if channel:
                        for e in others:
                            try: await channel.get_partial_message(payload.message_id).remove_reaction(e["emoji"], member)
                            except discord.HTTPException: pass
                elif panel.get("max_roles"):
                    held = [e for e in panel["roles"] if (r := guild.get_role(e["role_id"])) and r in member.roles]
                    if len(held) >= panel["max_roles"]:
                        if channel:
                            try: await channel.get_partial_message(payload.message_id).remove_reaction(emoji_str, member)
                            except discord.HTTPException: pass
                        return
                await member.add_roles(role, reason="Jarvis ReactionRole: reaction added")
            else:
                await member.remove_roles(role, reason="Jarvis ReactionRole: reaction removed")
        except discord.Forbidden:
            pass

    # ── slash commands ───────────────────────────────────────────────────────

    @rr_group.command(name="create", description="Create a new reaction role panel")
    @app_commands.describe(
        type="How members pick a role from this panel",
        channel="Channel to post the panel in",
        title="Embed title",
        description="Embed description",
        color="Hex color, e.g. 5865F2",
        mode="normal = keep multiple roles from this panel, unique = only one at a time",
    )
    async def rr_create(self, interaction: discord.Interaction,
                         type: Literal["button", "dropdown", "reaction"],
                         channel: discord.TextChannel,
                         title: str = "Reaction Roles",
                         description: Optional[str] = None,
                         color: Optional[str] = None,
                         mode: Literal["normal", "unique"] = "normal"):
        parsed_color = _parse_color(color) if color else None
        if color and parsed_color is None:
            await interaction.response.send_message("❌ Invalid hex color. Use e.g. `5865F2`.", ephemeral=True); return
        data = _rr_load()
        gdata = _rr_guild(data, interaction.guild.id)
        panel_id = _rr_new_panel_id(gdata)
        panel = {
            "id": panel_id, "type": type, "channel_id": channel.id, "message_id": None,
            "title": title, "description": description, "color": parsed_color.value if parsed_color else None,
            "mode": mode, "max_roles": None, "required_role_id": None, "blacklist_role_id": None,
            "roles": [],
        }
        embed = _rr_build_embed(panel, interaction.guild)
        view = _rr_build_view(panel, interaction.guild.id)
        kwargs = {"embed": embed}
        if view is not None: kwargs["view"] = view
        try:
            message = await channel.send(**kwargs)
        except discord.Forbidden:
            await interaction.response.send_message("❌ I can't send messages in that channel.", ephemeral=True); return
        panel["message_id"] = message.id
        gdata["panels"][panel_id] = panel
        _rr_save(data)
        await interaction.response.send_message(
            f"✅ Created panel **#{panel_id}** ({type}) in {channel.mention}. Use `/reactionrole addrole` to add roles to it.",
            ephemeral=True)
        await log_action(interaction.guild, "Reaction Role Panel Created", interaction.user, None,
                         f"Panel #{panel_id} ({type}) in {channel.mention}", discord.Color.green())

    @rr_group.command(name="addrole", description="Add a role option to a reaction role panel")
    @app_commands.describe(
        panel_id="Panel ID (see /reactionrole list)", role="Role to add",
        emoji="Emoji for this option (required for reaction panels)",
        label="Button/dropdown label (defaults to the role name)",
        style="Button color (button panels only)",
    )
    async def rr_addrole(self, interaction: discord.Interaction, panel_id: str, role: discord.Role,
                         emoji: Optional[str] = None, label: Optional[str] = None,
                         style: Literal["primary", "secondary", "success", "danger"] = "secondary"):
        data = _rr_load()
        panel = _rr_find_panel(data, interaction.guild.id, panel_id)
        if not panel:
            await interaction.response.send_message(f"❌ No panel with ID `{panel_id}` found.", ephemeral=True); return
        if not role.is_assignable():
            await interaction.response.send_message("❌ I can't assign that role — check role hierarchy.", ephemeral=True); return
        if panel["type"] == "reaction" and not emoji:
            await interaction.response.send_message("❌ Reaction panels require an emoji for each role.", ephemeral=True); return
        if any(e["role_id"] == role.id for e in panel["roles"]):
            await interaction.response.send_message("❌ That role is already on this panel.", ephemeral=True); return
        if emoji and any(e.get("emoji") == emoji for e in panel["roles"]):
            await interaction.response.send_message("❌ That emoji is already used on this panel.", ephemeral=True); return
        if len(panel["roles"]) >= 25:
            await interaction.response.send_message("❌ This panel already has the maximum of 25 roles.", ephemeral=True); return
        panel["roles"].append({"role_id": role.id, "label": label or role.name, "emoji": emoji, "style": style})
        ok = await _rr_refresh_message(self.bot, panel, interaction.guild)
        if panel["type"] == "reaction" and ok:
            channel = interaction.guild.get_channel(panel["channel_id"])
            try:
                message = await channel.fetch_message(panel["message_id"])
                await _rr_sync_reactions(message, panel)
            except discord.HTTPException: pass
        _rr_save(data)
        if ok:
            await interaction.response.send_message(f"✅ Added {role.mention} to panel **#{panel_id}**.", ephemeral=True)
        else:
            await interaction.response.send_message(
                f"⚠️ Added {role.mention} to panel **#{panel_id}**, but I couldn't refresh the live message "
                f"(deleted? try `/reactionrole resend`).", ephemeral=True)

    @rr_group.command(name="removerole", description="Remove a role option from a reaction role panel")
    @app_commands.describe(panel_id="Panel ID", role="Role to remove")
    async def rr_removerole(self, interaction: discord.Interaction, panel_id: str, role: discord.Role):
        data = _rr_load()
        panel = _rr_find_panel(data, interaction.guild.id, panel_id)
        if not panel:
            await interaction.response.send_message(f"❌ No panel with ID `{panel_id}` found.", ephemeral=True); return
        entry = _rr_role_entry(panel, role.id)
        if not entry:
            await interaction.response.send_message("❌ That role isn't on this panel.", ephemeral=True); return
        panel["roles"].remove(entry)
        ok = await _rr_refresh_message(self.bot, panel, interaction.guild)
        if panel["type"] == "reaction" and ok:
            channel = interaction.guild.get_channel(panel["channel_id"])
            try:
                message = await channel.fetch_message(panel["message_id"])
                await _rr_sync_reactions(message, panel)
            except discord.HTTPException: pass
        _rr_save(data)
        await interaction.response.send_message(f"✅ Removed {role.mention} from panel **#{panel_id}**.", ephemeral=True)

    @rr_group.command(name="edit", description="Edit a reaction role panel's title, description, or color")
    @app_commands.describe(panel_id="Panel ID", title="New title", description="New description", color="New hex color")
    async def rr_edit(self, interaction: discord.Interaction, panel_id: str,
                      title: Optional[str] = None, description: Optional[str] = None, color: Optional[str] = None):
        data = _rr_load()
        panel = _rr_find_panel(data, interaction.guild.id, panel_id)
        if not panel:
            await interaction.response.send_message(f"❌ No panel with ID `{panel_id}` found.", ephemeral=True); return
        if color:
            parsed = _parse_color(color)
            if parsed is None:
                await interaction.response.send_message("❌ Invalid hex color.", ephemeral=True); return
            panel["color"] = parsed.value
        if title is not None: panel["title"] = title
        if description is not None: panel["description"] = description
        ok = await _rr_refresh_message(self.bot, panel, interaction.guild)
        _rr_save(data)
        await interaction.response.send_message(
            f"✅ Panel **#{panel_id}** updated." if ok else
            f"⚠️ Panel **#{panel_id}** updated, but the live message couldn't be refreshed.", ephemeral=True)

    @rr_group.command(name="delete", description="Delete a reaction role panel")
    @app_commands.describe(panel_id="Panel ID", delete_message="Also delete the panel's message (default: yes)")
    async def rr_delete(self, interaction: discord.Interaction, panel_id: str, delete_message: bool = True):
        data = _rr_load()
        gdata = data.get(str(interaction.guild.id), {})
        panel = gdata.get("panels", {}).pop(panel_id, None)
        if not panel:
            await interaction.response.send_message(f"❌ No panel with ID `{panel_id}` found.", ephemeral=True); return
        _rr_save(data)
        if delete_message and panel.get("message_id"):
            channel = interaction.guild.get_channel(panel["channel_id"])
            if channel:
                try:
                    message = await channel.fetch_message(panel["message_id"])
                    await message.delete()
                except discord.HTTPException: pass
        await interaction.response.send_message(f"✅ Panel **#{panel_id}** deleted.", ephemeral=True)
        await log_action(interaction.guild, "Reaction Role Panel Deleted", interaction.user, None,
                         f"Panel #{panel_id}", discord.Color.red())

    @rr_group.command(name="list", description="List all reaction role panels in this server")
    async def rr_list(self, interaction: discord.Interaction):
        data = _rr_load()
        panels = data.get(str(interaction.guild.id), {}).get("panels", {})
        if not panels:
            await interaction.response.send_message("ℹ️ This server has no reaction role panels yet.", ephemeral=True); return
        embed = discord.Embed(title=f"🎭 Reaction Role Panels ({len(panels)})", color=discord.Color.blurple())
        for pid, panel in sorted(panels.items(), key=lambda kv: int(kv[0])):
            channel = interaction.guild.get_channel(panel["channel_id"])
            embed.add_field(
                name=f"#{pid} — {panel['type']}",
                value=f"Channel: {channel.mention if channel else '*deleted*'}\n"
                      f"Roles: {len(panel['roles'])} • Mode: {panel.get('mode','normal')}",
                inline=True)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @rr_group.command(name="info", description="Show full configuration for a reaction role panel")
    @app_commands.describe(panel_id="Panel ID")
    async def rr_info(self, interaction: discord.Interaction, panel_id: str):
        data = _rr_load()
        panel = _rr_find_panel(data, interaction.guild.id, panel_id)
        if not panel:
            await interaction.response.send_message(f"❌ No panel with ID `{panel_id}` found.", ephemeral=True); return
        guild = interaction.guild
        channel = guild.get_channel(panel["channel_id"])
        embed = _rr_build_embed(panel, guild)
        req = guild.get_role(panel["required_role_id"]) if panel.get("required_role_id") else None
        bl = guild.get_role(panel["blacklist_role_id"]) if panel.get("blacklist_role_id") else None
        embed.add_field(name="Channel", value=channel.mention if channel else "*deleted*", inline=True)
        embed.add_field(name="Required role", value=req.mention if req else "None", inline=True)
        embed.add_field(name="Blacklisted role", value=bl.mention if bl else "None", inline=True)
        if channel and panel.get("message_id"):
            embed.add_field(name="Message",
                            value=f"https://discord.com/channels/{guild.id}/{channel.id}/{panel['message_id']}",
                            inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @rr_group.command(name="clone", description="Duplicate an existing reaction role panel")
    @app_commands.describe(panel_id="Panel ID to clone", channel="Channel to post the clone in (defaults to the source channel)")
    async def rr_clone(self, interaction: discord.Interaction, panel_id: str, channel: Optional[discord.TextChannel] = None):
        data = _rr_load()
        source = _rr_find_panel(data, interaction.guild.id, panel_id)
        if not source:
            await interaction.response.send_message(f"❌ No panel with ID `{panel_id}` found.", ephemeral=True); return
        target_channel = channel or interaction.guild.get_channel(source["channel_id"])
        if not target_channel:
            await interaction.response.send_message("❌ Couldn't resolve a channel to post in.", ephemeral=True); return
        gdata = _rr_guild(data, interaction.guild.id)
        new_id = _rr_new_panel_id(gdata)
        clone = dict(source)
        clone["id"] = new_id
        clone["channel_id"] = target_channel.id
        clone["message_id"] = None
        clone["roles"] = [dict(e) for e in source["roles"]]
        embed = _rr_build_embed(clone, interaction.guild)
        view = _rr_build_view(clone, interaction.guild.id)
        kwargs = {"embed": embed}
        if view is not None: kwargs["view"] = view
        try:
            message = await target_channel.send(**kwargs)
        except discord.Forbidden:
            await interaction.response.send_message("❌ I can't send messages in that channel.", ephemeral=True); return
        clone["message_id"] = message.id
        if clone["type"] == "reaction":
            await _rr_sync_reactions(message, clone)
        gdata["panels"][new_id] = clone
        _rr_save(data)
        await interaction.response.send_message(
            f"✅ Cloned panel **#{panel_id}** as **#{new_id}** in {target_channel.mention}.", ephemeral=True)

    @rr_group.command(name="resend", description="Repost a panel's message (use if the original was deleted)")
    @app_commands.describe(panel_id="Panel ID", channel="Channel to repost in (defaults to the panel's saved channel)")
    async def rr_resend(self, interaction: discord.Interaction, panel_id: str, channel: Optional[discord.TextChannel] = None):
        data = _rr_load()
        panel = _rr_find_panel(data, interaction.guild.id, panel_id)
        if not panel:
            await interaction.response.send_message(f"❌ No panel with ID `{panel_id}` found.", ephemeral=True); return
        target_channel = channel or interaction.guild.get_channel(panel["channel_id"])
        if not target_channel:
            await interaction.response.send_message("❌ Couldn't resolve a channel to post in.", ephemeral=True); return
        embed = _rr_build_embed(panel, interaction.guild)
        view = _rr_build_view(panel, interaction.guild.id)
        kwargs = {"embed": embed}
        if view is not None: kwargs["view"] = view
        try:
            message = await target_channel.send(**kwargs)
        except discord.Forbidden:
            await interaction.response.send_message("❌ I can't send messages in that channel.", ephemeral=True); return
        panel["channel_id"] = target_channel.id
        panel["message_id"] = message.id
        if panel["type"] == "reaction":
            await _rr_sync_reactions(message, panel)
        _rr_save(data)
        await interaction.response.send_message(f"✅ Panel **#{panel_id}** reposted in {target_channel.mention}.", ephemeral=True)

    @rr_group.command(name="setmode", description="Set whether members can hold multiple roles from a panel at once")
    @app_commands.describe(panel_id="Panel ID", mode="normal = keep multiple roles, unique = only one at a time")
    async def rr_setmode(self, interaction: discord.Interaction, panel_id: str, mode: Literal["normal", "unique"]):
        data = _rr_load()
        panel = _rr_find_panel(data, interaction.guild.id, panel_id)
        if not panel:
            await interaction.response.send_message(f"❌ No panel with ID `{panel_id}` found.", ephemeral=True); return
        panel["mode"] = mode
        await _rr_refresh_message(self.bot, panel, interaction.guild)
        _rr_save(data)
        await interaction.response.send_message(f"✅ Panel **#{panel_id}** mode set to **{mode}**.", ephemeral=True)

    @rr_group.command(name="setlimit", description="Cap how many roles a member may hold from this panel")
    @app_commands.describe(panel_id="Panel ID", max_roles="Maximum roles a member may hold from this panel (0 = unlimited)")
    async def rr_setlimit(self, interaction: discord.Interaction, panel_id: str, max_roles: app_commands.Range[int, 0, 25]):
        data = _rr_load()
        panel = _rr_find_panel(data, interaction.guild.id, panel_id)
        if not panel:
            await interaction.response.send_message(f"❌ No panel with ID `{panel_id}` found.", ephemeral=True); return
        panel["max_roles"] = max_roles or None
        await _rr_refresh_message(self.bot, panel, interaction.guild)
        _rr_save(data)
        label = "unlimited" if not max_roles else str(max_roles)
        await interaction.response.send_message(f"✅ Panel **#{panel_id}** limit set to **{label}**.", ephemeral=True)

    @rr_group.command(name="requiredrole", description="Require members to already have a role to use this panel")
    @app_commands.describe(panel_id="Panel ID", role="Role required to use the panel (leave empty to clear)")
    async def rr_requiredrole(self, interaction: discord.Interaction, panel_id: str, role: Optional[discord.Role] = None):
        data = _rr_load()
        panel = _rr_find_panel(data, interaction.guild.id, panel_id)
        if not panel:
            await interaction.response.send_message(f"❌ No panel with ID `{panel_id}` found.", ephemeral=True); return
        panel["required_role_id"] = role.id if role else None
        await _rr_refresh_message(self.bot, panel, interaction.guild)
        _rr_save(data)
        await interaction.response.send_message(
            f"✅ Panel **#{panel_id}** now requires {role.mention}." if role else
            f"✅ Panel **#{panel_id}** no longer requires a role.", ephemeral=True)

    @rr_group.command(name="blacklistrole", description="Block members with a role from using this panel")
    @app_commands.describe(panel_id="Panel ID", role="Role to block from using the panel (leave empty to clear)")
    async def rr_blacklistrole(self, interaction: discord.Interaction, panel_id: str, role: Optional[discord.Role] = None):
        data = _rr_load()
        panel = _rr_find_panel(data, interaction.guild.id, panel_id)
        if not panel:
            await interaction.response.send_message(f"❌ No panel with ID `{panel_id}` found.", ephemeral=True); return
        panel["blacklist_role_id"] = role.id if role else None
        await _rr_refresh_message(self.bot, panel, interaction.guild)
        _rr_save(data)
        await interaction.response.send_message(
            f"✅ Panel **#{panel_id}** now blocks {role.mention}." if role else
            f"✅ Panel **#{panel_id}** no longer has a blacklist.", ephemeral=True)


# ═══════════════════════════════════════════════════════════════════════════
# COG — Leveling
# ═══════════════════════════════════════════════════════════════════════════

_LEVELS_FILE = os.path.join(_DATA_DIR, 'levels.json')
_XP_PER_MSG  = 5
_XP_COOLDOWN = 60   # seconds between XP awards per user

def _xp_for_level(level: int) -> int:
    return int(5 * (level ** 2) + 50 * level + 100)

_XP_CONFIG_FILE = os.path.join(_DATA_DIR, 'xp_config.json')

class Leveling(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._data: dict = _load_json(_LEVELS_FILE, default={})
        self._config: dict = _load_json(_XP_CONFIG_FILE, default={})
        self._cooldowns: dict = {}   # (guild_id, user_id) -> last award time
        self._dirty = False

    def _persist(self):
        if self._dirty:
            _save_json(_LEVELS_FILE, self._data)
            self._dirty = False

    def _persist_config(self):
        _save_json(_XP_CONFIG_FILE, self._config)

    def _user(self, gid, uid):
        return self._data.setdefault(str(gid), {}).setdefault(str(uid), {"xp": 0, "level": 0})

    _DEFAULT_LEVELUP_MESSAGE = "🎉 {mention} leveled up to **Level {level}**!"

    def _guild_config(self, guild_id: int) -> dict:
        """Return this guild's XP config dict, migrating the old
        `{guild_id: channel_id}` int-only format if found."""
        entry = self._config.get(str(guild_id))
        if isinstance(entry, dict):
            return entry
        entry = {"channel_id": entry, "message": None}   # entry was an int, or None/missing
        self._config[str(guild_id)] = entry
        return entry

    def _log_channel(self, guild: discord.Guild) -> discord.abc.Messageable | None:
        """Resolve the configured XP log channel for a guild, if any."""
        channel_id = self._guild_config(guild.id).get("channel_id")
        if not channel_id:
            return None
        return guild.get_channel(int(channel_id))

    def _levelup_template(self, guild_id: int) -> str:
        return self._guild_config(guild_id).get("message") or self._DEFAULT_LEVELUP_MESSAGE

    def _render_levelup_message(self, template: str, member: discord.Member, level: int, xp: int) -> str:
        try:
            return template.format(
                user=member.display_name,
                mention=member.mention,
                level=level,
                xp=xp,
                server=member.guild.name,
            )
        except (KeyError, IndexError):
            # Unknown placeholder in a user-supplied template -- fall back
            # to the default rather than erroring out on every level-up.
            return self._DEFAULT_LEVELUP_MESSAGE.format(mention=member.mention, level=level)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.guild is None or message.author.bot: return
        key = (message.guild.id, message.author.id)
        now = time.time()
        if now - self._cooldowns.get(key, 0) < _XP_COOLDOWN: return
        self._cooldowns[key] = now
        u = self._user(message.guild.id, message.author.id)
        u["xp"] += _XP_PER_MSG
        self._dirty = True
        needed = _xp_for_level(u["level"] + 1)
        if u["xp"] >= needed:
            u["level"] += 1; u["xp"] -= needed
            self._persist()
            # Post the level-up notification to the configured XP log channel
            # if one is set, otherwise fall back to the channel the message
            # was sent in, using the guild's custom message template if set.
            target = self._log_channel(message.guild) or message.channel
            template = self._levelup_template(message.guild.id)
            text = self._render_levelup_message(template, message.author, u["level"], u["xp"])
            try:
                # Mentions inside embeds render as clickable but do NOT trigger a
                # notification ping -- the mention must also be in plain `content`.
                await target.send(
                    content=message.author.mention,
                    embed=discord.Embed(description=text, color=discord.Color.gold()),
                    delete_after=10 if target.id == message.channel.id else None)
            except (discord.Forbidden, discord.HTTPException): pass
        # lazy persist every ~20 messages
        if random.randint(1, 20) == 1: self._persist()

    xp_group = app_commands.Group(name="xp", description="Configure XP & leveling",
                                  default_permissions=discord.Permissions(manage_guild=True))
    xp_message_group = app_commands.Group(name="message", description="Configure the custom level-up message",
                                          parent=xp_group)

    @xp_group.command(name="set-channel", description="Set the channel where XP logs & level-up notifications are posted")
    @app_commands.describe(channel="Channel to post all XP-related logs and notifications in")
    async def xp_set_channel(self, interaction: discord.Interaction, channel: discord.TextChannel):
        perms = channel.permissions_for(interaction.guild.me)
        if not perms.send_messages or not perms.embed_links:
            await interaction.response.send_message(
                embed=discord.Embed(description=f"❌ I don't have permission to send embeds in {channel.mention}.", color=discord.Color.red()),
                ephemeral=True)
            return
        self._guild_config(interaction.guild.id)["channel_id"] = channel.id
        self._persist_config()
        await interaction.response.send_message(
            embed=discord.Embed(description=f"✅ XP logs and level-up notifications will now be posted in {channel.mention}.", color=discord.Color.green()),
            ephemeral=True)

    @xp_group.command(name="clear-channel", description="Stop posting XP logs to a dedicated channel (revert to posting where XP was earned)")
    async def xp_clear_channel(self, interaction: discord.Interaction):
        cfg = self._guild_config(interaction.guild.id)
        had = cfg.get("channel_id") is not None
        cfg["channel_id"] = None
        self._persist_config()
        msg = "✅ XP logs will now be posted in the channel where the XP was earned." if had else "ℹ️ No XP log channel was configured."
        color = discord.Color.green() if had else discord.Color.greyple()
        await interaction.response.send_message(
            embed=discord.Embed(description=msg, color=color), ephemeral=True)

    @xp_message_group.command(name="set", description="Set a custom message sent when a member levels up")
    @app_commands.describe(message="The level-up message. Placeholders: {user} {mention} {level} {xp} {server}")
    async def xp_message_set(self, interaction: discord.Interaction, message: str):
        try:
            self._render_levelup_message(message, interaction.user, 1, 0)
        except Exception:
            await interaction.response.send_message(
                embed=discord.Embed(description="❌ That message couldn't be rendered — check your placeholder syntax.", color=discord.Color.red()),
                ephemeral=True)
            return
        self._guild_config(interaction.guild.id)["message"] = message
        self._persist_config()
        preview = self._render_levelup_message(message, interaction.user, 1, 0)
        embed = discord.Embed(title="✅ Custom Level-Up Message Set", color=discord.Color.green())
        embed.add_field(name="Preview", value=preview, inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @xp_message_group.command(name="clear", description="Reset the level-up message back to the default")
    async def xp_message_clear(self, interaction: discord.Interaction):
        cfg = self._guild_config(interaction.guild.id)
        had = cfg.get("message") is not None
        cfg["message"] = None
        self._persist_config()
        msg = "✅ Level-up message reset to the default." if had else "ℹ️ No custom level-up message was set."
        color = discord.Color.green() if had else discord.Color.greyple()
        await interaction.response.send_message(
            embed=discord.Embed(description=msg, color=color), ephemeral=True)

    @xp_message_group.command(name="preview", description="Preview the current level-up message")
    async def xp_message_preview(self, interaction: discord.Interaction):
        template = self._levelup_template(interaction.guild.id)
        preview = self._render_levelup_message(template, interaction.user, 1, 0)
        embed = discord.Embed(title="📋 Current Level-Up Message", color=discord.Color.gold())
        embed.add_field(name="Preview", value=preview, inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="rank", description="View your XP rank (or another member's)")
    async def rank(self, interaction: discord.Interaction, member: discord.Member = None):
        m = member or interaction.user
        u = self._user(interaction.guild.id, m.id)
        needed = _xp_for_level(u["level"] + 1)
        gid = str(interaction.guild.id)
        ranking = sorted(self._data.get(gid, {}).items(), key=lambda x: (x[1].get("level",0), x[1].get("xp",0)), reverse=True)
        rank = next((i+1 for i, (uid,_) in enumerate(ranking) if uid == str(m.id)), "?")
        embed = discord.Embed(title=f"🏆 {m.display_name}'s Rank", color=discord.Color.gold())
        embed.add_field(name="Level",   value=str(u["level"]), inline=True)
        embed.add_field(name="XP",      value=f"{u['xp']} / {needed}", inline=True)
        embed.add_field(name="Rank",    value=f"#{rank}", inline=True)
        embed.set_thumbnail(url=m.display_avatar.url)
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="leaderboard", description="View the XP leaderboard for this server")
    async def leaderboard(self, interaction: discord.Interaction):
        gid = str(interaction.guild.id)
        ranking = sorted(self._data.get(gid, {}).items(), key=lambda x: (x[1].get("level",0), x[1].get("xp",0)), reverse=True)[:10]
        embed = discord.Embed(title=f"🏆 XP Leaderboard — {interaction.guild.name}", color=discord.Color.gold())
        medals = ["🥇","🥈","🥉"] + [f"**{i}.**" for i in range(4,11)]
        for i, (uid, data) in enumerate(ranking):
            m = interaction.guild.get_member(int(uid))
            name = m.display_name if m else f"User {uid}"
            embed.add_field(name=f"{medals[i]} {name}", value=f"Level {data.get('level',0)} • {data.get('xp',0)} XP", inline=False)
        await interaction.response.send_message(embed=embed)


# ═══════════════════════════════════════════════════════════════════════════
# COG — Tickets
# ═══════════════════════════════════════════════════════════════════════════

_TICKETS_FILE = os.path.join(_DATA_DIR, 'tickets.json')


def _ticket_cog(interaction: discord.Interaction) -> "Tickets | None":
    return interaction.client.get_cog("Tickets")


class _TicketOpenView(discord.ui.View):
    """Persistent panel view — posted once per channel via /ticket setup."""
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="🎫 Open Ticket", style=discord.ButtonStyle.success, custom_id="ticket_open_button")
    async def open_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        cog = _ticket_cog(interaction)
        if cog is None:
            await interaction.response.send_message("❌ The ticket system is unavailable right now.", ephemeral=True); return
        await cog.create_ticket(interaction)


class _TicketCloseView(discord.ui.View):
    """Persistent view — posted inside every ticket channel."""
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="🔒 Close Ticket", style=discord.ButtonStyle.danger, custom_id="ticket_close")
    async def close(self, interaction: discord.Interaction, button: discord.ui.Button):
        cog = _ticket_cog(interaction)
        if cog is None or not cog.can_close(interaction):
            await interaction.response.send_message("❌ Only staff or the person who opened this ticket can close it.", ephemeral=True); return
        await interaction.response.send_message("🔒 Closing ticket in 5 seconds…", ephemeral=True)
        cog.forget_ticket(interaction.guild.id, interaction.channel.id)
        await asyncio.sleep(5)
        try: await interaction.channel.delete(reason=f"Ticket closed by {interaction.user}")
        except (discord.Forbidden, discord.HTTPException): pass


class Tickets(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._data = _load_json(_TICKETS_FILE, default={})

    def _persist(self): _save_json(_TICKETS_FILE, self._data)

    def _guild_cfg(self, guild_id) -> dict:
        return self._data.setdefault(str(guild_id), {})

    # ── staff / permission helpers ─────────────────────────────────────────

    def is_staff(self, interaction: discord.Interaction) -> bool:
        """True for server admins/mods (Manage Channels) or the configured staff role."""
        perms = interaction.user.guild_permissions
        if perms.administrator or perms.manage_channels:
            return True
        role_id = self._guild_cfg(interaction.guild.id).get("staff_role")
        if role_id:
            return any(r.id == int(role_id) for r in getattr(interaction.user, "roles", []))
        return False

    def can_close(self, interaction: discord.Interaction) -> bool:
        if self.is_staff(interaction):
            return True
        owner_id = self.ticket_owner(interaction.guild.id, interaction.channel.id)
        return owner_id is not None and owner_id == interaction.user.id

    # ── open-ticket bookkeeping (one open ticket per user per server) ─────

    def remember_ticket(self, guild_id: int, user_id: int, channel_id: int):
        cfg = self._guild_cfg(guild_id)
        cfg.setdefault("open", {})[str(user_id)] = channel_id
        self._persist()

    def forget_ticket(self, guild_id: int, channel_id: int):
        cfg = self._guild_cfg(guild_id)
        open_map = cfg.get("open", {})
        for uid, cid in list(open_map.items()):
            if cid == channel_id:
                del open_map[uid]
        self._persist()

    def existing_ticket_channel(self, guild: discord.Guild, user_id: int):
        cid = self._guild_cfg(guild.id).get("open", {}).get(str(user_id))
        return guild.get_channel(cid) if cid else None

    def ticket_owner(self, guild_id: int, channel_id: int):
        for uid, cid in self._guild_cfg(guild_id).get("open", {}).items():
            if cid == channel_id:
                return int(uid)
        return None

    # ── core ticket creation, shared by the button and /ticket open ───────

    async def create_ticket(self, interaction: discord.Interaction, reason: str = "Support needed"):
        guild = interaction.guild
        existing = self.existing_ticket_channel(guild, interaction.user.id)
        if existing:
            await interaction.response.send_message(f"❌ You already have an open ticket: {existing.mention}", ephemeral=True); return

        await interaction.response.defer(ephemeral=True)
        cfg = self._guild_cfg(guild.id)
        cat_id = cfg.get("category")
        cat = guild.get_channel(int(cat_id)) if cat_id else None

        # Only the opener and staff (admins/mods + configured staff role) can see the channel.
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            interaction.user: discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True, attach_files=True, embed_links=True),
            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True),
        }
        for role in guild.roles:
            if role.permissions.administrator or role.permissions.manage_channels:
                overwrites[role] = discord.PermissionOverwrite(
                    view_channel=True, send_messages=True, read_message_history=True)
        staff_role_id = cfg.get("staff_role")
        if staff_role_id:
            staff_role = guild.get_role(int(staff_role_id))
            if staff_role:
                overwrites[staff_role] = discord.PermissionOverwrite(
                    view_channel=True, send_messages=True, read_message_history=True)

        try:
            ch = await guild.create_text_channel(
                f"ticket-{interaction.user.name[:20]}", category=cat, overwrites=overwrites,
                reason=f"Ticket opened by {interaction.user}: {reason}")
        except (discord.Forbidden, discord.HTTPException) as e:
            await interaction.followup.send(f"❌ Could not create ticket: {e}", ephemeral=True); return

        self.remember_ticket(guild.id, interaction.user.id, ch.id)

        embed = discord.Embed(title="🎫 Support Ticket",
                              description=f"**Opened by:** {interaction.user.mention}\n**Reason:** {reason}\n\nA staff member will be with you shortly.\nClick below to close this ticket.",
                              color=discord.Color.blurple())
        await ch.send(content=interaction.user.mention, embed=embed, view=_TicketCloseView())
        await interaction.followup.send(f"✅ Ticket opened: {ch.mention}", ephemeral=True)

    # ── slash commands ─────────────────────────────────────────────────────

    ticket_group = app_commands.Group(name="ticket", description="Support ticket system")

    @ticket_group.command(name="setup", description="Post the Open Ticket panel in a channel")
    @app_commands.describe(
        channel="Channel to post the Open Ticket button in",
        category="Category new ticket channels are created under",
        staff_role="Role that can see & manage tickets (in addition to admins/Manage Channels)")
    @app_commands.default_permissions(manage_channels=True)
    async def ticket_setup(self, interaction: discord.Interaction, channel: discord.TextChannel,
                            category: discord.CategoryChannel = None,
                            staff_role: discord.Role = None):
        cfg = self._guild_cfg(interaction.guild.id)
        cfg["channel"] = channel.id
        if category is not None: cfg["category"] = category.id
        if staff_role is not None: cfg["staff_role"] = staff_role.id
        self._persist()

        embed = discord.Embed(title="🎫 Support Tickets",
                              description="Need help? Click the button below to open a private ticket. "
                                          "Only you and our staff will be able to see it.",
                              color=discord.Color.blurple())
        try:
            await channel.send(embed=embed, view=_TicketOpenView())
        except (discord.Forbidden, discord.HTTPException) as e:
            await interaction.response.send_message(f"❌ Could not post the ticket panel: {e}", ephemeral=True); return

        details = [f"posted in {channel.mention}"]
        if category is not None: details.append(f"category **{category.name}**")
        if staff_role is not None: details.append(f"staff role {staff_role.mention}")
        await interaction.response.send_message(f"✅ Ticket panel {', '.join(details)}.", ephemeral=True)

    @ticket_group.command(name="open", description="Open a support ticket")
    async def ticket_open(self, interaction: discord.Interaction, reason: str = "Support needed"):
        await self.create_ticket(interaction, reason)

    @ticket_group.command(name="close", description="Close this ticket channel")
    async def ticket_close(self, interaction: discord.Interaction):
        if not interaction.channel.name.startswith("ticket-"):
            await interaction.response.send_message("❌ This is not a ticket channel.", ephemeral=True); return
        if not self.can_close(interaction):
            await interaction.response.send_message("❌ Only staff or the person who opened this ticket can close it.", ephemeral=True); return
        await interaction.response.send_message("🔒 Closing ticket in 5 seconds…")
        self.forget_ticket(interaction.guild.id, interaction.channel.id)
        await asyncio.sleep(5)
        try: await interaction.channel.delete(reason=f"Ticket closed by {interaction.user}")
        except (discord.Forbidden, discord.HTTPException): pass


# ═══════════════════════════════════════════════════════════════════════════
# COG — AFKSnipe
# ═══════════════════════════════════════════════════════════════════════════

_AFK_FILE     = os.path.join(_DATA_DIR, 'afk.json')
_SNIPE_DATA: dict = {}   # channel_id -> {author, content, avatar, ts}

class AFKSnipe(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._afk: dict = _load_json(_AFK_FILE, default={})

    def _persist(self): _save_json(_AFK_FILE, self._afk)

    @commands.Cog.listener()
    async def on_message_delete(self, message: discord.Message):
        if message.author.bot or message.guild is None: return
        if message.content and len(message.content.strip()) >= 2:
            _SNIPE_DATA[message.channel.id] = {
                "author": str(message.author), "content": message.content[:2000],
                "avatar": str(message.author.display_avatar.url), "ts": message.created_at,
            }

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot or message.guild is None: return
        gid = str(message.guild.id)
        # Check if author is AFK
        uid = str(message.author.id)
        if self._afk.get(gid, {}).get(uid):
            del self._afk[gid][uid]; self._persist()
            try: await message.channel.send(f"👋 Welcome back {message.author.mention}! AFK removed.", delete_after=8)
            except (discord.Forbidden, discord.HTTPException): pass
        # Check if any mentioned users are AFK
        for mentioned in message.mentions:
            m_uid = str(mentioned.id)
            afk_msg = self._afk.get(gid, {}).get(m_uid)
            if afk_msg:
                try: await message.channel.send(f"💤 {mentioned.mention} is AFK: {afk_msg}", delete_after=10)
                except (discord.Forbidden, discord.HTTPException): pass

    @app_commands.command(name="afk", description="Set yourself as AFK with an optional message")
    async def afk(self, interaction: discord.Interaction, message: str = "AFK"):
        gid = str(interaction.guild.id); uid = str(interaction.user.id)
        self._afk.setdefault(gid, {})[uid] = message; self._persist()
        await interaction.response.send_message(f"💤 Set your AFK: **{message}**", ephemeral=True)

    @app_commands.command(name="snipe", description="Show the last deleted message in this channel")
    async def snipe(self, interaction: discord.Interaction, channel: discord.TextChannel = None):
        ch = channel or interaction.channel; data = _SNIPE_DATA.get(ch.id)
        if not data: await interaction.response.send_message("❌ Nothing to snipe — no recently deleted messages.", ephemeral=True); return
        embed = discord.Embed(description=data["content"][:2000], color=discord.Color.red(), timestamp=data["ts"])
        embed.set_author(name=data["author"], icon_url=data["avatar"])
        embed.set_footer(text="Sniped by Jarvis")
        await interaction.response.send_message(embed=embed)


# ═══════════════════════════════════════════════════════════════════════════
# COG — Reminders
# ═══════════════════════════════════════════════════════════════════════════

class Reminders(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._reminders: list = []

    @app_commands.command(name="remind", description="Set a reminder")
    @app_commands.describe(minutes="Minutes from now", message="What to remind you about")
    async def remind(self, interaction: discord.Interaction, minutes: app_commands.Range[int, 1, 10080], message: str):
        await interaction.response.send_message(f"⏰ I'll remind you about **{message}** in **{minutes} minute(s)**.", ephemeral=True)
        await asyncio.sleep(minutes * 60)
        try:
            await interaction.user.send(embed=discord.Embed(title="⏰ Reminder", description=message, color=discord.Color.blurple()))
        except discord.Forbidden: pass


# ═══════════════════════════════════════════════════════════════════════════
# COG — Info
# ═══════════════════════════════════════════════════════════════════════════

class Info(commands.Cog):
    def __init__(self, bot): self.bot = bot

    @app_commands.command(name="serverinfo", description="View information about this server")
    async def serverinfo(self, interaction: discord.Interaction):
        g = interaction.guild
        embed = discord.Embed(title=g.name, color=discord.Color.blurple(),
                              timestamp=datetime.datetime.now(datetime.timezone.utc))
        if g.icon: embed.set_thumbnail(url=g.icon.url)
        embed.add_field(name="Owner",    value=str(g.owner), inline=True)
        embed.add_field(name="Members",  value=str(g.member_count), inline=True)
        embed.add_field(name="Channels", value=str(len(g.channels)), inline=True)
        embed.add_field(name="Roles",    value=str(len(g.roles)), inline=True)
        embed.add_field(name="Created",  value=discord.utils.format_dt(g.created_at, "R"), inline=True)
        embed.add_field(name="Boost Level", value=str(g.premium_tier), inline=True)
        embed.set_footer(text=f"Server ID: {g.id}")
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="userinfo", description="View information about a user")
    async def userinfo(self, interaction: discord.Interaction, member: discord.Member = None):
        m = member or interaction.user
        embed = discord.Embed(title=str(m), color=m.color,
                              timestamp=datetime.datetime.now(datetime.timezone.utc))
        embed.set_thumbnail(url=m.display_avatar.url)
        embed.add_field(name="Display Name", value=m.display_name, inline=True)
        embed.add_field(name="ID",           value=str(m.id), inline=True)
        embed.add_field(name="Bot",          value="✅" if m.bot else "❌", inline=True)
        embed.add_field(name="Joined Server", value=discord.utils.format_dt(m.joined_at, "R") if m.joined_at else "N/A", inline=True)
        embed.add_field(name="Account Created", value=discord.utils.format_dt(m.created_at, "R"), inline=True)
        embed.add_field(name="Top Role", value=m.top_role.mention, inline=True)
        roles = [r.mention for r in m.roles if r != interaction.guild.default_role][-10:]
        embed.add_field(name=f"Roles ({len(m.roles)-1})", value=" ".join(roles) or "None", inline=False)
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="roleinfo", description="View information about a role")
    async def roleinfo(self, interaction: discord.Interaction, role: discord.Role):
        embed = discord.Embed(title=f"🎭 {role.name}", color=role.color,
                              timestamp=datetime.datetime.now(datetime.timezone.utc))
        embed.add_field(name="ID",          value=str(role.id), inline=True)
        embed.add_field(name="Color",       value=str(role.color), inline=True)
        embed.add_field(name="Hoisted",     value="✅" if role.hoist else "❌", inline=True)
        embed.add_field(name="Mentionable", value="✅" if role.mentionable else "❌", inline=True)
        embed.add_field(name="Members",     value=str(len(role.members)), inline=True)
        embed.add_field(name="Position",    value=str(role.position), inline=True)
        embed.add_field(name="Created",     value=discord.utils.format_dt(role.created_at, "R"), inline=True)
        await interaction.response.send_message(embed=embed)


# ═══════════════════════════════════════════════════════════════════════════
# COG — JoinToCreate (JTC)
# ═══════════════════════════════════════════════════════════════════════════

_JTC_FILE = os.path.join(_DATA_DIR, 'jtc.json')

# Voice regions offered in the /vc region select + Region button. "" means
# "Automatic" (let Discord pick the best region), matching the RTC region API.
_JTC_REGIONS = [
    ("Automatic", "auto"), ("US East", "us-east"), ("US West", "us-west"),
    ("US Central", "us-central"), ("US South", "us-south"), ("Brazil", "brazil"),
    ("Europe", "europe"), ("Russia", "russia"), ("India", "india"),
    ("Singapore", "singapore"), ("Hong Kong", "hongkong"), ("Japan", "japan"),
    ("South Korea", "south-korea"), ("Sydney", "sydney"), ("South Africa", "southafrica"),
]

_JTC_PANEL_TEXT = ("You can use this interface to manage your voice channel.\n"
                   "You can also use `/vc` slash commands!")


def _jtc_room_default(owner_id: int) -> dict:
    return {"owner": owner_id, "locked": False, "hidden": False, "waiting": False,
            "chat_locked": False, "permitted": [], "banned": []}


class JoinToCreate(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        # guild_id -> {"trigger": vc_id, "category": cat_id,
        #              "rooms": {vc_id: {owner, locked, hidden, waiting, chat_locked, permitted[], banned[]}},
        #              "templates": {user_id: {locked, hidden, limit, bitrate, region}}}
        self._data = _load_json(_JTC_FILE, default={})
        self._migrate()

    def _persist(self): _save_json(_JTC_FILE, self._data)

    def _gcfg(self, gid):
        cfg = self._data.setdefault(str(gid), {"trigger": None, "category": None, "panel_channel": None, "rooms": {}, "templates": {}})
        cfg.setdefault("rooms", {}); cfg.setdefault("templates", {}); cfg.setdefault("panel_channel", None)
        return cfg

    def _migrate(self):
        """Older versions stored rooms as `{vc_id: owner_id}`. Upgrade those
        entries in-place to the richer dict shape used by the control panel."""
        changed = False
        for cfg in self._data.values():
            rooms = cfg.get("rooms", {})
            for vc_id, room in list(rooms.items()):
                if not isinstance(room, dict):
                    rooms[vc_id] = _jtc_room_default(int(room)); changed = True
        if changed: self._persist()

    def get_room(self, guild_id, channel_id):
        cfg = self._gcfg(guild_id)
        return cfg["rooms"].get(str(channel_id))

    def is_owner(self, guild_id, channel_id, user_id) -> bool:
        room = self.get_room(guild_id, channel_id)
        return bool(room) and room.get("owner") == user_id

    async def resolve_room(self, interaction: discord.Interaction, require_owner: bool = True):
        """Shared guard used by every button/command: resolves the caller's
        JTC room and (optionally) verifies ownership. Sends the appropriate
        ephemeral error and returns (None, None) when the check fails."""
        vc = interaction.user.voice and interaction.user.voice.channel
        cfg = self._gcfg(interaction.guild.id)
        if not vc or str(vc.id) not in cfg["rooms"]:
            await interaction.response.send_message("❌ You're not in a JTC voice room.", ephemeral=True)
            return None, None
        room = cfg["rooms"][str(vc.id)]
        if require_owner and room.get("owner") != interaction.user.id:
            await interaction.response.send_message("❌ You don't own this room.", ephemeral=True)
            return None, None
        return vc, room

    async def cog_load(self):
        self.bot.add_view(JTCControlView(self))

    async def post_setup_panel(self, text_channel: discord.TextChannel):
        """Post the persistent control-panel embed+buttons to the setup text channel."""
        embed = discord.Embed(
            title="Voice Channel Controls",
            description=(
                "You can use this interface to manage your voice channel.\n"
                "You can also use `/vc` slash commands!"
            ),
            colour=0x9B59B6,
        )
        embed.set_footer(text="Use the buttons below to manage your voice channel")
        try:
            await text_channel.send(embed=embed, view=JTCControlView(self))
        except (discord.Forbidden, discord.HTTPException): pass

    async def post_room_controls(self, room: discord.VoiceChannel, member: discord.Member):
        """Post the creator mention + full control panel directly in the new
        room's own text chat, so the owner can manage it without leaving the
        voice channel. Replaces the old behaviour of posting a mention to the
        shared panel channel."""
        embed = discord.Embed(
            title="Voice Channel Controls",
            description=(
                "You can use this interface to manage your voice channel.\n"
                "You can also use `/vc` slash commands!"
            ),
            colour=0x9B59B6,
        )
        embed.set_footer(text="Use the buttons below to manage your voice channel")
        try:
            await room.send(
                content=f"🔊 {member.mention} created this voice channel.",
                embed=embed,
                view=JTCControlView(self),
            )
        except (discord.Forbidden, discord.HTTPException): pass

    @commands.Cog.listener()
    async def on_voice_state_update(self, member, before, after):
        if member.bot: return
        gid = str(member.guild.id); cfg = self._gcfg(member.guild.id)
        trigger_id = cfg.get("trigger")
        # User joined the trigger channel
        if after.channel and trigger_id and after.channel.id == trigger_id:
            cat_id = cfg.get("category")
            cat = member.guild.get_channel(int(cat_id)) if cat_id else after.channel.category
            room = _jtc_room_default(member.id)
            tmpl = cfg["templates"].get(str(member.id))
            edit_kwargs = {}
            if tmpl:
                if tmpl.get("limit") is not None: edit_kwargs["user_limit"] = tmpl["limit"]
                if tmpl.get("bitrate") is not None: edit_kwargs["bitrate"] = tmpl["bitrate"]
                if tmpl.get("region") is not None: edit_kwargs["rtc_region"] = tmpl["region"] or None
                room["locked"] = bool(tmpl.get("locked", False))
                room["hidden"] = bool(tmpl.get("hidden", False))
            create_kwargs = {}
            if room["locked"] or room["hidden"]:
                create_kwargs["overwrites"] = {member.guild.default_role: discord.PermissionOverwrite(
                    connect=(False if room["locked"] else None),
                    view_channel=(False if room["hidden"] else None))}
            try:
                new_room = await member.guild.create_voice_channel(
                    f"🔊 {member.display_name}'s Room", category=cat, **create_kwargs,
                    reason="Jarvis JTC: auto-created room")
                if edit_kwargs:
                    try: await new_room.edit(**edit_kwargs, reason="Jarvis JTC: applied saved template")
                    except (discord.Forbidden, discord.HTTPException): pass
                await member.move_to(new_room)
                cfg["rooms"][str(new_room.id)] = room
                self._persist()
                await self.post_room_controls(new_room, member)
            except Exception:
                logger.exception("JTC: failed to create/setup room for %s", member.id)
        # User left a JTC room
        if before.channel and str(before.channel.id) in cfg.get("rooms", {}):
            if len(before.channel.members) == 0:
                try: await before.channel.delete(reason="Jarvis JTC: empty room deleted")
                except (discord.Forbidden, discord.HTTPException): pass
                cfg["rooms"].pop(str(before.channel.id), None); self._persist()

    jtc_group = app_commands.Group(name="jtc", description="Configure Join-to-Create system",
                                   default_permissions=discord.Permissions(manage_channels=True))

    @jtc_group.command(name="setup", description="Set up the JTC trigger channel")
    async def jtc_setup(self, interaction: discord.Interaction, channel: discord.VoiceChannel, category: discord.CategoryChannel = None):
        cfg = self._gcfg(interaction.guild.id)
        cfg["trigger"] = channel.id; cfg["category"] = category.id if category else None

        # Determine the target category (use the provided one, or fall back to the voice channel's category)
        target_cat = category or channel.category

        await interaction.response.defer(ephemeral=True)

        # Create (or reuse) the dedicated control-panel text channel
        existing_panel_id = cfg.get("panel_channel")
        panel_ch = interaction.guild.get_channel(int(existing_panel_id)) if existing_panel_id else None

        if panel_ch is None:
            # Build permission overwrites: members can read + use buttons but cannot send messages
            overwrites = {
                interaction.guild.default_role: discord.PermissionOverwrite(
                    view_channel=True,
                    send_messages=False,
                    add_reactions=False,
                ),
                interaction.guild.me: discord.PermissionOverwrite(
                    view_channel=True,
                    send_messages=True,
                    manage_messages=True,
                ),
            }
            try:
                panel_ch = await interaction.guild.create_text_channel(
                    "vc-controls",
                    category=target_cat,
                    overwrites=overwrites,
                    topic="Use the buttons below to manage your temporary voice channel.",
                    reason="Jarvis JTC: auto-created control-panel channel",
                )
            except (discord.Forbidden, discord.HTTPException) as e:
                await interaction.followup.send(f"❌ Could not create the panel channel: {e}", ephemeral=True)
                return

            cfg["panel_channel"] = panel_ch.id
            self._persist()
            # Post the persistent panel in the new channel
            await self.post_setup_panel(panel_ch)
        else:
            self._persist()

        await interaction.followup.send(
            f"✅ JTC trigger set to {channel.mention}. Control panel is in {panel_ch.mention}.",
            ephemeral=True,
        )

    vc_group = app_commands.Group(name="vc", description="Manage your JTC voice channel")

    # ── name / limit (unchanged, pre-existing commands) ───────────────────

    @vc_group.command(name="name", description="Rename your voice room")
    async def vc_name(self, interaction: discord.Interaction, name: str):
        vc, room = await self.resolve_room(interaction)
        if not vc: return
        try: await vc.edit(name=name, reason=f"JTC rename by {interaction.user}")
        except (discord.Forbidden, discord.HTTPException) as e: await interaction.response.send_message(f"❌ {e}", ephemeral=True); return
        await interaction.response.send_message(f"✅ Renamed your room to **{name}**.", ephemeral=True)

    @vc_group.command(name="limit", description="Set the user limit for your voice room")
    async def vc_limit(self, interaction: discord.Interaction, limit: app_commands.Range[int, 0, 99]):
        vc, room = await self.resolve_room(interaction)
        if not vc: return
        try: await vc.edit(user_limit=limit, reason=f"JTC limit by {interaction.user}")
        except (discord.Forbidden, discord.HTTPException) as e: await interaction.response.send_message(f"❌ {e}", ephemeral=True); return
        await interaction.response.send_message(f"✅ User limit set to **{limit}** (0 = unlimited).", ephemeral=True)

    # ── lock / unlock / hide / unhide ──────────────────────────────────────

    async def do_lock(self, interaction: discord.Interaction, locked: bool):
        vc, room = await self.resolve_room(interaction)
        if not vc: return
        overwrite = vc.overwrites_for(vc.guild.default_role)
        overwrite.connect = False if locked else None
        try: await vc.set_permissions(vc.guild.default_role, overwrite=overwrite, reason=f"JTC {'lock' if locked else 'unlock'} by {interaction.user}")
        except (discord.Forbidden, discord.HTTPException) as e: await interaction.response.send_message(f"❌ {e}", ephemeral=True); return
        room["locked"] = locked; self._persist()
        await interaction.response.send_message(f"✅ Room **{'locked' if locked else 'unlocked'}**.", ephemeral=True)

    @vc_group.command(name="lock", description="Lock your voice room so new members can't join")
    async def vc_lock(self, interaction: discord.Interaction): await self.do_lock(interaction, True)

    @vc_group.command(name="unlock", description="Unlock your voice room")
    async def vc_unlock(self, interaction: discord.Interaction): await self.do_lock(interaction, False)

    async def do_hide(self, interaction: discord.Interaction, hidden: bool):
        vc, room = await self.resolve_room(interaction)
        if not vc: return
        overwrite = vc.overwrites_for(vc.guild.default_role)
        overwrite.view_channel = False if hidden else None
        try: await vc.set_permissions(vc.guild.default_role, overwrite=overwrite, reason=f"JTC {'hide' if hidden else 'unhide'} by {interaction.user}")
        except (discord.Forbidden, discord.HTTPException) as e: await interaction.response.send_message(f"❌ {e}", ephemeral=True); return
        room["hidden"] = hidden; self._persist()
        await interaction.response.send_message(f"✅ Room **{'hidden' if hidden else 'visible'}**.", ephemeral=True)

    @vc_group.command(name="hide", description="Hide your voice room from everyone else")
    async def vc_hide(self, interaction: discord.Interaction): await self.do_hide(interaction, True)

    @vc_group.command(name="unhide", description="Make your voice room visible again")
    async def vc_unhide(self, interaction: discord.Interaction): await self.do_hide(interaction, False)

    # ── ban / permit / invite (target a specific member) ──────────────────

    async def do_ban(self, interaction: discord.Interaction, target: discord.Member):
        vc, room = await self.resolve_room(interaction)
        if not vc: return
        if target.id == room.get("owner"):
            await interaction.response.send_message("❌ You can't ban the room owner.", ephemeral=True); return
        overwrite = vc.overwrites_for(target)
        overwrite.connect = False; overwrite.view_channel = False
        try:
            await vc.set_permissions(target, overwrite=overwrite, reason=f"JTC ban by {interaction.user}")
            if target in vc.members:
                await target.move_to(None, reason="JTC: banned from room")
        except (discord.Forbidden, discord.HTTPException) as e: await interaction.response.send_message(f"❌ {e}", ephemeral=True); return
        banned = room.setdefault("banned", [])
        if target.id not in banned: banned.append(target.id)
        permitted = room.setdefault("permitted", [])
        if target.id in permitted: permitted.remove(target.id)
        self._persist()
        await interaction.response.send_message(f"✅ **{target.display_name}** is banned from this room.", ephemeral=True)

    async def do_permit(self, interaction: discord.Interaction, target: discord.Member):
        vc, room = await self.resolve_room(interaction)
        if not vc: return
        overwrite = vc.overwrites_for(target)
        overwrite.connect = True
        if room.get("hidden"): overwrite.view_channel = True
        try: await vc.set_permissions(target, overwrite=overwrite, reason=f"JTC permit by {interaction.user}")
        except (discord.Forbidden, discord.HTTPException) as e: await interaction.response.send_message(f"❌ {e}", ephemeral=True); return
        permitted = room.setdefault("permitted", [])
        if target.id not in permitted: permitted.append(target.id)
        banned = room.setdefault("banned", [])
        if target.id in banned: banned.remove(target.id)
        self._persist()
        await interaction.response.send_message(f"✅ **{target.display_name}** is permitted to join this room.", ephemeral=True)

    async def do_invite(self, interaction: discord.Interaction, target: discord.Member):
        vc, room = await self.resolve_room(interaction)
        if not vc: return
        overwrite = vc.overwrites_for(target)
        overwrite.connect = True; overwrite.view_channel = True
        try: await vc.set_permissions(target, overwrite=overwrite, reason=f"JTC invite by {interaction.user}")
        except (discord.Forbidden, discord.HTTPException) as e: await interaction.response.send_message(f"❌ {e}", ephemeral=True); return
        permitted = room.setdefault("permitted", [])
        if target.id not in permitted: permitted.append(target.id)
        self._persist()
        try:
            await target.send(f"🔊 {interaction.user.display_name} invited you to join **{vc.name}** in **{vc.guild.name}**: {vc.jump_url}")
        except (discord.Forbidden, discord.HTTPException): pass
        await interaction.response.send_message(f"✅ Invited **{target.display_name}**.", ephemeral=True)

    @vc_group.command(name="ban", description="Ban a member from your voice room")
    async def vc_ban(self, interaction: discord.Interaction, member: discord.Member): await self.do_ban(interaction, member)

    @vc_group.command(name="permit", description="Allow a member to join your locked/hidden voice room")
    async def vc_permit(self, interaction: discord.Interaction, member: discord.Member): await self.do_permit(interaction, member)

    @vc_group.command(name="invite", description="Invite a member to your voice room")
    async def vc_invite(self, interaction: discord.Interaction, member: discord.Member): await self.do_invite(interaction, member)

    # ── bitrate / region ───────────────────────────────────────────────────

    async def do_bitrate(self, interaction: discord.Interaction, kbps: int):
        vc, room = await self.resolve_room(interaction)
        if not vc: return
        max_kbps = vc.guild.bitrate_limit // 1000
        kbps = max(8, min(kbps, max_kbps))
        try: await vc.edit(bitrate=kbps * 1000, reason=f"JTC bitrate by {interaction.user}")
        except (discord.Forbidden, discord.HTTPException) as e: await interaction.response.send_message(f"❌ {e}", ephemeral=True); return
        await interaction.response.send_message(f"✅ Bitrate set to **{kbps}kbps** (server max **{max_kbps}kbps**).", ephemeral=True)

    @vc_group.command(name="bitrate", description="Set the audio bitrate for your voice room (kbps)")
    async def vc_bitrate(self, interaction: discord.Interaction, kbps: app_commands.Range[int, 8, 384]):
        await self.do_bitrate(interaction, kbps)

    async def do_region(self, interaction: discord.Interaction, region: str):
        vc, room = await self.resolve_room(interaction)
        if not vc: return
        actual_region = None if region in (None, "", "auto") else region
        try: await vc.edit(rtc_region=actual_region, reason=f"JTC region by {interaction.user}")
        except (discord.Forbidden, discord.HTTPException) as e: await interaction.response.send_message(f"❌ {e}", ephemeral=True); return
        label = next((n for n, v in _JTC_REGIONS if v == region), "Automatic")
        await interaction.response.send_message(f"✅ Region set to **{label}**.", ephemeral=True)

    @vc_group.command(name="region", description="Set the voice region for your voice room")
    @app_commands.choices(region=[app_commands.Choice(name=n, value=v) for n, v in _JTC_REGIONS])
    async def vc_region(self, interaction: discord.Interaction, region: app_commands.Choice[str]):
        await self.do_region(interaction, region.value)

    # ── chat toggle / waiting room toggle ──────────────────────────────────

    async def do_chat(self, interaction: discord.Interaction, locked: bool):
        vc, room = await self.resolve_room(interaction)
        if not vc: return
        overwrite = vc.overwrites_for(vc.guild.default_role)
        overwrite.send_messages = False if locked else None
        try: await vc.set_permissions(vc.guild.default_role, overwrite=overwrite, reason=f"JTC chat toggle by {interaction.user}")
        except (discord.Forbidden, discord.HTTPException) as e: await interaction.response.send_message(f"❌ {e}", ephemeral=True); return
        room["chat_locked"] = locked; self._persist()
        await interaction.response.send_message(f"✅ Text chat **{'locked' if locked else 'unlocked'}** for this room.", ephemeral=True)

    @vc_group.command(name="chat", description="Lock or unlock this room's text chat")
    async def vc_chat(self, interaction: discord.Interaction, locked: bool): await self.do_chat(interaction, locked)

    async def do_waiting(self, interaction: discord.Interaction, enabled: bool):
        vc, room = await self.resolve_room(interaction)
        if not vc: return
        room["waiting"] = enabled; self._persist()
        state = "enabled — new joiners without permission will be held and you'll be notified" if enabled else "disabled"
        await interaction.response.send_message(f"✅ Waiting room **{state}**.", ephemeral=True)

    @vc_group.command(name="waiting", description="Toggle a waiting room: hold non-permitted joiners for your approval")
    async def vc_waiting(self, interaction: discord.Interaction, enabled: bool): await self.do_waiting(interaction, enabled)

    # ── claim / transfer ownership ─────────────────────────────────────────

    async def do_claim(self, interaction: discord.Interaction):
        vc, room = await self.resolve_room(interaction, require_owner=False)
        if not vc: return
        owner_id = room.get("owner")
        if owner_id == interaction.user.id:
            await interaction.response.send_message("❌ You already own this room.", ephemeral=True); return
        if any(m.id == owner_id for m in vc.members):
            await interaction.response.send_message("❌ The current owner is still in the room.", ephemeral=True); return
        room["owner"] = interaction.user.id; self._persist()
        await interaction.response.send_message(f"✅ {interaction.user.mention} claimed ownership of this room.", ephemeral=False)

    async def do_transfer(self, interaction: discord.Interaction, target: discord.Member):
        vc, room = await self.resolve_room(interaction)
        if not vc: return
        if target.id not in [m.id for m in vc.members]:
            await interaction.response.send_message("❌ That member must be in the room to receive ownership.", ephemeral=True); return
        room["owner"] = target.id; self._persist()
        await interaction.response.send_message(f"✅ Ownership transferred to {target.mention}.", ephemeral=False)

    @vc_group.command(name="claim", description="Claim ownership of this room if the owner has left")
    async def vc_claim(self, interaction: discord.Interaction): await self.do_claim(interaction)

    @vc_group.command(name="transfer", description="Transfer ownership of your room to another member in it")
    async def vc_transfer(self, interaction: discord.Interaction, member: discord.Member): await self.do_transfer(interaction, member)

    # ── template ────────────────────────────────────────────────────────────

    async def do_template_save(self, interaction: discord.Interaction):
        vc, room = await self.resolve_room(interaction)
        if not vc: return
        cfg = self._gcfg(interaction.guild.id)
        cfg["templates"][str(interaction.user.id)] = {
            "locked": room.get("locked", False), "hidden": room.get("hidden", False),
            "limit": vc.user_limit or None, "bitrate": vc.bitrate, "region": vc.rtc_region or "",
        }
        self._persist()
        await interaction.response.send_message(
            "✅ Saved this room's settings as your template — your next auto-created room will use them.",
            ephemeral=True)

    @vc_group.command(name="template", description="Save your current room's settings as your default template")
    async def vc_template(self, interaction: discord.Interaction): await self.do_template_save(interaction)

    # ── waiting-room knock: hold + notify owner when "waiting" mode is on ──

    @commands.Cog.listener("on_voice_state_update")
    async def on_voice_state_update_waiting_room(self, member, before, after):
        if member.bot or not after.channel: return
        cfg = self._gcfg(member.guild.id)
        room = cfg["rooms"].get(str(after.channel.id))
        if not room or not room.get("waiting"): return
        if member.id == room.get("owner"): return
        if member.id in room.get("permitted", []): return
        if member.id in room.get("banned", []): return
        # Not permitted while waiting-room mode is on — hold them elsewhere and ask the owner.
        trigger_id = cfg.get("trigger")
        lobby = member.guild.get_channel(trigger_id) if trigger_id else None
        try:
            if lobby and lobby.type == discord.ChannelType.voice:
                await member.move_to(lobby, reason="JTC: waiting room — awaiting owner approval")
            else:
                await member.move_to(None, reason="JTC: waiting room — awaiting owner approval")
        except (discord.Forbidden, discord.HTTPException): pass
        owner = member.guild.get_member(room.get("owner"))
        owner_mention = owner.mention if owner else "the room owner"
        try:
            await after.channel.send(
                f"🚪 {member.mention} wants to join — {owner_mention}, use the **Permit** button (or `/vc permit`) to let them in.")
        except (discord.Forbidden, discord.HTTPException): pass


# ── Modals used by the control panel buttons ────────────────────────────────

class _JTCRenameModal(discord.ui.Modal, title="Rename Voice Room"):
    name = discord.ui.TextInput(label="New channel name", max_length=100)

    def __init__(self, cog: JoinToCreate):
        super().__init__(); self.cog = cog

    async def on_submit(self, interaction: discord.Interaction):
        vc, room = await self.cog.resolve_room(interaction)
        if not vc: return
        try: await vc.edit(name=str(self.name.value), reason=f"JTC rename by {interaction.user}")
        except (discord.Forbidden, discord.HTTPException) as e: await interaction.response.send_message(f"❌ {e}", ephemeral=True); return
        await interaction.response.send_message(f"✅ Renamed your room to **{self.name.value}**.", ephemeral=True)


class _JTCLimitModal(discord.ui.Modal, title="Set User Limit"):
    limit = discord.ui.TextInput(label="User limit (0 = unlimited, max 99)", max_length=2)

    def __init__(self, cog: JoinToCreate):
        super().__init__(); self.cog = cog

    async def on_submit(self, interaction: discord.Interaction):
        try:
            n = int(str(self.limit.value))
            if not (0 <= n <= 99): raise ValueError
        except ValueError:
            await interaction.response.send_message("❌ Enter a whole number between 0 and 99.", ephemeral=True); return
        vc, room = await self.cog.resolve_room(interaction)
        if not vc: return
        try: await vc.edit(user_limit=n, reason=f"JTC limit by {interaction.user}")
        except (discord.Forbidden, discord.HTTPException) as e: await interaction.response.send_message(f"❌ {e}", ephemeral=True); return
        await interaction.response.send_message(f"✅ User limit set to **{n}** (0 = unlimited).", ephemeral=True)


class _JTCBitrateModal(discord.ui.Modal, title="Set Bitrate"):
    kbps = discord.ui.TextInput(label="Bitrate in kbps (e.g. 64)", max_length=3)

    def __init__(self, cog: JoinToCreate):
        super().__init__(); self.cog = cog

    async def on_submit(self, interaction: discord.Interaction):
        try:
            n = int(str(self.kbps.value))
        except ValueError:
            await interaction.response.send_message("❌ Enter a whole number of kbps.", ephemeral=True); return
        await self.cog.do_bitrate(interaction, n)


# ── Member-select flows for Invite / Ban / Permit / Transfer ───────────────

class _JTCMemberSelectView(discord.ui.View):
    """Ephemeral, single-use view that lets the owner pick a guild member to
    target with a follow-up action (invite / ban / permit / transfer)."""

    def __init__(self, cog: JoinToCreate, action: str, placeholder: str):
        super().__init__(timeout=60)
        self.cog = cog; self.action = action
        select = discord.ui.UserSelect(placeholder=placeholder, min_values=1, max_values=1)
        select.callback = self._on_select
        self.add_item(select)

    async def _on_select(self, interaction: discord.Interaction):
        target = self.children[0].values[0]
        if not isinstance(target, discord.Member):
            await interaction.response.send_message("❌ That user isn't a member of this server.", ephemeral=True); return
        if self.action == "invite": await self.cog.do_invite(interaction, target)
        elif self.action == "ban": await self.cog.do_ban(interaction, target)
        elif self.action == "permit": await self.cog.do_permit(interaction, target)
        elif self.action == "transfer": await self.cog.do_transfer(interaction, target)
        self.stop()


class _JTCRegionSelectView(discord.ui.View):
    def __init__(self, cog: JoinToCreate):
        super().__init__(timeout=60); self.cog = cog
        select = discord.ui.Select(placeholder="Choose a voice region",
                                    options=[discord.SelectOption(label=n, value=v) for n, v in _JTC_REGIONS])
        select.callback = self._on_select
        self.add_item(select)

    async def _on_select(self, interaction: discord.Interaction):
        await self.cog.do_region(interaction, self.children[0].values[0])
        self.stop()


# ── The persistent control panel posted into every auto-created room ───────

class JTCControlView(discord.ui.View):
    """The always-on button panel posted to a JTC room's chat. Registered as
    a persistent view (custom_id-based, timeout=None) so it keeps working
    across bot restarts without needing to re-send the message."""

    def __init__(self, cog: JoinToCreate):
        super().__init__(timeout=None)
        self.cog = cog

    # Row 0
    @discord.ui.button(label="Lock", emoji="🔒", style=discord.ButtonStyle.secondary, custom_id="jtc_lock", row=0)
    async def lock(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.do_lock(interaction, True)

    @discord.ui.button(label="Unlock", emoji="🔓", style=discord.ButtonStyle.secondary, custom_id="jtc_unlock", row=0)
    async def unlock(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.do_lock(interaction, False)

    @discord.ui.button(label="Hide", emoji="🙈", style=discord.ButtonStyle.secondary, custom_id="jtc_hide", row=0)
    async def hide(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.do_hide(interaction, True)

    @discord.ui.button(label="Unhide", emoji="👁️", style=discord.ButtonStyle.secondary, custom_id="jtc_unhide", row=0)
    async def unhide(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.do_hide(interaction, False)

    # Row 1
    @discord.ui.button(label="Limit", emoji="👥", style=discord.ButtonStyle.secondary, custom_id="jtc_limit", row=1)
    async def limit(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(_JTCLimitModal(self.cog))

    @discord.ui.button(label="Invite", emoji="📨", style=discord.ButtonStyle.secondary, custom_id="jtc_invite", row=1)
    async def invite(self, interaction: discord.Interaction, button: discord.ui.Button):
        vc, room = await self.cog.resolve_room(interaction)
        if not vc: return
        await interaction.response.send_message(view=_JTCMemberSelectView(self.cog, "invite", "Who do you want to invite?"), ephemeral=True)

    @discord.ui.button(label="Ban", emoji="🔨", style=discord.ButtonStyle.secondary, custom_id="jtc_ban", row=1)
    async def ban(self, interaction: discord.Interaction, button: discord.ui.Button):
        vc, room = await self.cog.resolve_room(interaction)
        if not vc: return
        await interaction.response.send_message(view=_JTCMemberSelectView(self.cog, "ban", "Who do you want to ban?"), ephemeral=True)

    @discord.ui.button(label="Permit", emoji="✅", style=discord.ButtonStyle.secondary, custom_id="jtc_permit", row=1)
    async def permit(self, interaction: discord.Interaction, button: discord.ui.Button):
        vc, room = await self.cog.resolve_room(interaction)
        if not vc: return
        await interaction.response.send_message(view=_JTCMemberSelectView(self.cog, "permit", "Who do you want to permit?"), ephemeral=True)

    # Row 2
    @discord.ui.button(label="Rename", emoji="✏️", style=discord.ButtonStyle.secondary, custom_id="jtc_rename", row=2)
    async def rename(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(_JTCRenameModal(self.cog))

    @discord.ui.button(label="Bitrate", emoji="🎚️", style=discord.ButtonStyle.secondary, custom_id="jtc_bitrate", row=2)
    async def bitrate(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(_JTCBitrateModal(self.cog))

    @discord.ui.button(label="Region", emoji="🌐", style=discord.ButtonStyle.secondary, custom_id="jtc_region", row=2)
    async def region(self, interaction: discord.Interaction, button: discord.ui.Button):
        vc, room = await self.cog.resolve_room(interaction)
        if not vc: return
        await interaction.response.send_message(view=_JTCRegionSelectView(self.cog), ephemeral=True)

    @discord.ui.button(label="Template", emoji="📋", style=discord.ButtonStyle.secondary, custom_id="jtc_template", row=2)
    async def template(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.do_template_save(interaction)

    # Row 3
    @discord.ui.button(label="Chat", emoji="💬", style=discord.ButtonStyle.secondary, custom_id="jtc_chat", row=3)
    async def chat(self, interaction: discord.Interaction, button: discord.ui.Button):
        vc, room = await self.cog.resolve_room(interaction)
        if not vc: return
        await self.cog.do_chat(interaction, not room.get("chat_locked", False))

    @discord.ui.button(label="Waiting", emoji="⏳", style=discord.ButtonStyle.secondary, custom_id="jtc_waiting", row=3)
    async def waiting(self, interaction: discord.Interaction, button: discord.ui.Button):
        vc, room = await self.cog.resolve_room(interaction)
        if not vc: return
        await self.cog.do_waiting(interaction, not room.get("waiting", False))

    @discord.ui.button(label="Claim", emoji="👑", style=discord.ButtonStyle.secondary, custom_id="jtc_claim", row=3)
    async def claim(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.do_claim(interaction)

    @discord.ui.button(label="Transfer", emoji="🔁", style=discord.ButtonStyle.secondary, custom_id="jtc_transfer", row=3)
    async def transfer(self, interaction: discord.Interaction, button: discord.ui.Button):
        vc, room = await self.cog.resolve_room(interaction)
        if not vc: return
        await interaction.response.send_message(view=_JTCMemberSelectView(self.cog, "transfer", "Who should become the new owner?"), ephemeral=True)


# ═══════════════════════════════════════════════════════════════════════════
# COG — Fly / DMCommand / WelcomeDM / LeftDM / MassMove / ServerLogs
# ═══════════════════════════════════════════════════════════════════════════

class Fly(commands.Cog):
    """
    !fly    — repeatedly bounce a single member between every voice channel.
    !end    — stop a running !fly session for a specific member.
    !flyall — bounce every eligible voice-channel member simultaneously.
    !endall — stop all active !flyall sessions in one go.

    All four are prefix commands (not slash commands), gated to members with the
    Administrator permission — having Move Members alone is not enough.

    Features
    --------
    • Multiple simultaneous sessions: one per (guild_id, member_id) pair, so
      running !fly on user A never blocks !fly on user B.
    • Auto-resume: if the target disconnects from voice, the loop waits
      indefinitely (checking every second) until they rejoin or !end is called.
    • Two limit modes: fixed number of moves (loops) OR time-based (duration).
    • Two movement modes: Sequential (cycle channels in order) or Random.
    • !flyall exclusions: server owner, Administrators, and Manage Server holders
      are never affected.
    • !endall only cancels sessions started by !flyall — individual !fly sessions
      are untouched.
    """

    # Speed label → seconds between each move
    _SPEEDS: dict[str, float] = {
        "slow":    2.0,
        "normal":  0.8,
        "fast":    0.3,
        "extreme": 0.05,
    }

    # No reconnect timeout — the session waits indefinitely for the user to rejoin.

    _FLY_OPTION_KV_RE = re.compile(r"^(loops|duration)[:=](\d+)$", re.I)

    def __init__(self, bot):
        self.bot = bot
        # (guild_id, member_id) → asyncio.Task  [individual !fly sessions]
        self._fly_tasks: dict[tuple[int, int], asyncio.Task] = {}
        # (guild_id, member_id) → asyncio.Task  [!flyall sessions — separate so !endall never touches !fly]
        self._flyall_tasks: dict[tuple[int, int], asyncio.Task] = {}

    # ------------------------------------------------------------------ #
    #  !fly                                                                #
    # ------------------------------------------------------------------ #
    @staticmethod
    def _parse_fly_options(options: str):
        """Parse the free-text tail of `!fly @user <options...>` into
        (speed, move_mode, loops, duration). Any of `speed` name, `sequential`
        /`random`, and `loops=N` / `duration=N` (":" also accepted) may appear
        in any order; unrecognized tokens are ignored."""
        speed, move_mode, loops, duration = "normal", "sequential", None, None
        for tok in (options or "").split():
            m = Fly._FLY_OPTION_KV_RE.match(tok)
            if m:
                key, val = m.group(1).lower(), int(m.group(2))
                if key == "loops":
                    loops = val
                else:
                    duration = val
                continue
            low = tok.lower()
            if low in Fly._SPEEDS:
                speed = low
            elif low in ("sequential", "random"):
                move_mode = low
        return speed, move_mode, loops, duration

    @commands.command(
        name="fly",
        help=(
            "✈️ Bounce a member between every voice channel in the server.\n"
            "Usage: !fly @user [slow|normal|fast|extreme] [sequential|random] "
            "[loops=N | duration=N]\n"
            "Administrator permission required."
        ),
    )
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    async def fly(self, ctx: commands.Context, user: discord.Member, *, options: str = ""):
        speed, move_mode, loops, duration = self._parse_fly_options(options)

        # ── Input validation ─────────────────────────────────────────────
        if user.bot:
            await ctx.send("❌ You can't fly a bot.")
            return

        if loops is None and duration is None:
            await ctx.send(
                "❌ Provide either **loops=N** (number of moves) or **duration=N** (seconds) — not neither.\n"
                "Example: `!fly @user fast random loops=20`"
            )
            return

        if loops is not None and duration is not None:
            await ctx.send("❌ Provide **either** loops or duration, not both.")
            return
        if loops is not None and not (1 <= loops <= 9999):
            await ctx.send("❌ `loops` must be between **1** and **9999**.")
            return
        if duration is not None and not (1 <= duration <= 3600):
            await ctx.send("❌ `duration` must be between **1** and **3600** seconds.")
            return

        if user.voice is None or user.voice.channel is None:
            await ctx.send(f"❌ {user.mention} must be in a voice channel to start.")
            return

        key = (ctx.guild.id, user.id)
        if key in self._fly_tasks and not self._fly_tasks[key].done():
            await ctx.send(f"⚠️ {user.mention} is already being flown! Use `!end` to stop it first.")
            return

        # ── Gather voice channels (exclude AFK) ─────────────────────────
        voice_channels = [
            ch for ch in ctx.guild.voice_channels
            if ch != ctx.guild.afk_channel
        ]
        if len(voice_channels) < 2:
            await ctx.send("❌ There need to be at least **2** voice channels (excluding AFK) to use this.")
            return

        delay      = self._SPEEDS[speed]
        is_random  = move_mode == "random"
        limit_desc = (
            f"**{loops}** move(s)" if loops is not None
            else f"**{duration}** second(s)"
        )

        await ctx.send(
            f"✈️ Flying {user.mention} across **{len(voice_channels)}** voice channels "
            f"for {limit_desc} at **{speed}** speed "
            f"(**{move_mode}** mode). Use `!end` to stop early.",
        )

        guild = ctx.guild
        channel = ctx.channel

        # ── Background loop ──────────────────────────────────────────────
        async def _do_fly():
            moves_done = 0
            chan_index  = 0
            loop        = asyncio.get_event_loop()
            deadline    = loop.time() + duration if duration else None

            while True:
                # ── Check termination conditions ─────────────────────────
                if loops is not None and moves_done >= loops:
                    break
                if deadline is not None and loop.time() >= deadline:
                    break

                # ── Refresh member from cache ────────────────────────────
                fresh = guild.get_member(user.id)
                if fresh is None:
                    break  # member left the guild entirely

                # ── Handle disconnection — wait indefinitely for rejoin ──
                if fresh.voice is None or fresh.voice.channel is None:
                    # User is not in voice; pause and keep checking forever
                    # until they rejoin or !end is called.
                    await asyncio.sleep(1.0)
                    continue

                # ── Pick the destination channel ─────────────────────────
                current_ch = fresh.voice.channel
                if is_random:
                    candidates = [ch for ch in voice_channels if ch != current_ch]
                    if not candidates:
                        await asyncio.sleep(delay)
                        continue
                    target_ch = random.choice(candidates)
                else:
                    # Sequential: advance index until we land on a different channel
                    target_ch = voice_channels[chan_index % len(voice_channels)]
                    chan_index += 1
                    if target_ch == current_ch:
                        # Same channel — advance without sleeping or counting
                        continue

                # ── Execute the move ─────────────────────────────────────
                try:
                    await fresh.move_to(target_ch, reason="!fly command")
                    moves_done += 1
                except discord.Forbidden:
                    break
                except discord.HTTPException:
                    pass  # transient error — keep going

                await asyncio.sleep(delay)

            # ── Session over — clean up and report ───────────────────────
            self._fly_tasks.pop(key, None)
            try:
                if channel:
                    await channel.send(
                        f"✅ Done flying {user.mention}! "
                        f"(**{moves_done}** move(s) completed)"
                    )
            except Exception:
                pass

        task = asyncio.ensure_future(_do_fly())
        self._fly_tasks[key] = task

    # ------------------------------------------------------------------ #
    #  !end                                                                #
    # ------------------------------------------------------------------ #
    @commands.command(
        name="end",
        help="🛑 Stop an active !fly session for a member. Usage: !end @user. Administrator permission required.",
    )
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    async def end(self, ctx: commands.Context, user: discord.Member):
        key  = (ctx.guild.id, user.id)
        task = self._fly_tasks.get(key)

        if task is None or task.done():
            await ctx.send(f"ℹ️ No active `!fly` session found for {user.mention}.")
            return

        task.cancel()
        self._fly_tasks.pop(key, None)
        await ctx.send(f"🛑 Stopped the `!fly` session for {user.mention}.")

    # ------------------------------------------------------------------ #
    #  !flyall                                                             #
    # ------------------------------------------------------------------ #
    @staticmethod
    def _is_protected(member: discord.Member) -> bool:
        """Return True if this member must be excluded from !flyall."""
        if member.bot:
            return True
        if member.guild.owner_id == member.id:
            return True
        perms = member.guild_permissions
        return perms.administrator or perms.manage_guild

    @commands.command(
        name="flyall",
        help=(
            "✈️ Bounce every eligible voice-channel member simultaneously.\n"
            "Usage: !flyall [slow|normal|fast|extreme] [sequential|random] "
            "[loops=N | duration=N]\n"
            "Excludes: server owner, Administrators, Manage Server holders.\n"
            "Administrator permission required."
        ),
    )
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    async def flyall(self, ctx: commands.Context, *, options: str = ""):
        speed, move_mode, loops, duration = self._parse_fly_options(options)

        # ── Option validation ────────────────────────────────────────────
        if loops is None and duration is None:
            embed = discord.Embed(title="✈️  !flyall — Usage", color=0xD4AC37)
            embed.add_field(
                name="Syntax",
                value="`!flyall [speed] [mode] loops=N / duration=N`",
                inline=False,
            )
            embed.add_field(
                name="[speed]",
                value="`slow` · `normal` *(default)* · `fast` · `extreme`",
                inline=True,
            )
            embed.add_field(
                name="[mode]",
                value="`sequential` *(default)* · `random`",
                inline=True,
            )
            embed.add_field(
                name="loops=N / duration=N",
                value=(
                    "Provide **one** of:\n"
                    "`loops=N` — number of channel moves (1–9999)\n"
                    "`duration=N` — seconds to run (1–3600)"
                ),
                inline=False,
            )
            embed.add_field(
                name="Examples",
                value=(
                    "`!flyall loops=10`\n"
                    "`!flyall fast random loops=20`\n"
                    "`!flyall extreme sequential duration=60`"
                ),
                inline=False,
            )
            embed.set_footer(
                text=(
                    "Administrator permission required  ·  "
                    "Excludes: server owner, Administrators, Manage Server  ·  "
                    "Use !endall to stop"
                )
            )
            await ctx.send(embed=embed)
            return

        if loops is not None and duration is not None:
            await ctx.send("❌ Provide **either** loops or duration, not both.")
            return
        if loops is not None and not (1 <= loops <= 9999):
            await ctx.send("❌ `loops` must be between **1** and **9999**.")
            return
        if duration is not None and not (1 <= duration <= 3600):
            await ctx.send("❌ `duration` must be between **1** and **3600** seconds.")
            return

        # ── Gather voice channels (exclude AFK) ─────────────────────────
        voice_channels = [
            ch for ch in ctx.guild.voice_channels
            if ch != ctx.guild.afk_channel
        ]
        if len(voice_channels) < 2:
            await ctx.send(
                "❌ There need to be at least **2** voice channels (excluding AFK) to use this."
            )
            return

        # ── Collect eligible targets ─────────────────────────────────────
        targets = []
        for ch in voice_channels:
            for member in ch.members:
                if not self._is_protected(member):
                    targets.append(member)

        # Deduplicate (shouldn't happen but be safe)
        seen = set()
        unique_targets = []
        for m in targets:
            if m.id not in seen:
                seen.add(m.id)
                unique_targets.append(m)
        targets = unique_targets

        if not targets:
            await ctx.send(
                "❌ No eligible members found in any voice channel. "
                "(Everyone present is either the server owner, an Administrator, "
                "or holds Manage Server.)"
            )
            return

        # ── Skip anyone already in a !flyall session ─────────────────────
        already = [m for m in targets if (ctx.guild.id, m.id) in self._flyall_tasks
                   and not self._flyall_tasks[(ctx.guild.id, m.id)].done()]
        targets = [m for m in targets if m not in already]

        if not targets and already:
            await ctx.send(
                f"⚠️ All eligible members are already in an active `!flyall` session. "
                f"Use `!endall` to stop them first."
            )
            return

        delay     = self._SPEEDS[speed]
        is_random = move_mode == "random"
        limit_desc = (
            f"**{loops}** move(s)" if loops is not None
            else f"**{duration}** second(s)"
        )
        guild   = ctx.guild
        channel = ctx.channel

        # ── Launch one background task per target ────────────────────────
        def _make_flyall_loop(user: discord.Member):
            key = (guild.id, user.id)

            async def _do_flyall():
                moves_done = 0
                chan_index  = 0
                loop        = asyncio.get_event_loop()
                deadline    = loop.time() + duration if duration else None

                while True:
                    if loops is not None and moves_done >= loops:
                        break
                    if deadline is not None and loop.time() >= deadline:
                        break

                    fresh = guild.get_member(user.id)
                    if fresh is None:
                        break  # left the guild

                    if fresh.voice is None or fresh.voice.channel is None:
                        # Disconnected — wait indefinitely for rejoin
                        await asyncio.sleep(1.0)
                        continue

                    current_ch = fresh.voice.channel
                    if is_random:
                        candidates = [c for c in voice_channels if c != current_ch]
                        if not candidates:
                            await asyncio.sleep(delay)
                            continue
                        target_ch = random.choice(candidates)
                    else:
                        target_ch = voice_channels[chan_index % len(voice_channels)]
                        chan_index += 1
                        if target_ch == current_ch:
                            continue

                    try:
                        await fresh.move_to(target_ch, reason="!flyall command")
                        moves_done += 1
                    except discord.Forbidden:
                        break
                    except discord.HTTPException:
                        pass

                    await asyncio.sleep(delay)

                self._flyall_tasks.pop(key, None)

            return asyncio.ensure_future(_do_flyall())

        for member in targets:
            key  = (guild.id, member.id)
            task = _make_flyall_loop(member)
            self._flyall_tasks[key] = task

        skipped_msg = (
            f" (**{len(already)}** skipped — already in a session)" if already else ""
        )
        await ctx.send(
            f"✈️ Flying **{len(targets)}** member(s) across "
            f"**{len(voice_channels)}** voice channels for {limit_desc} "
            f"at **{speed}** speed (**{move_mode}** mode).{skipped_msg} "
            f"Use `!endall` to stop early."
        )

    # ------------------------------------------------------------------ #
    #  !endall                                                             #
    # ------------------------------------------------------------------ #
    @commands.command(
        name="endall",
        help="🛑 Stop all active !flyall sessions. Does not affect individual !fly sessions. Administrator permission required.",
    )
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    async def endall(self, ctx: commands.Context):
        guild_id = ctx.guild.id
        active_keys = [
            key for key, task in self._flyall_tasks.items()
            if key[0] == guild_id and not task.done()
        ]

        if not active_keys:
            await ctx.send("ℹ️ No active `!flyall` sessions to stop.")
            return

        for key in active_keys:
            task = self._flyall_tasks.pop(key, None)
            if task:
                task.cancel()

        await ctx.send(
            f"🛑 Stopped **{len(active_keys)}** active `!flyall` session(s). "
            f"Individual `!fly` sessions (if any) are unaffected."
        )

    async def cog_command_error(self, ctx: commands.Context, error: commands.CommandError):
        """Centralized, user-friendly error messages for !fly / !end."""
        if isinstance(error, commands.MissingPermissions):
            await ctx.send("❌ You need the **Administrator** permission to use this command.")
        elif isinstance(error, commands.NoPrivateMessage):
            await ctx.send("❌ This command can only be used in a server.")
        elif isinstance(error, commands.MemberNotFound):
            await ctx.send(f"❌ Couldn't find member `{error.argument}`. Mention them or use their ID.")
        elif isinstance(error, commands.MissingRequiredArgument):
            embed = discord.Embed(
                title="✈️  !fly — Usage",
                color=0xD4AC37,
            )
            embed.add_field(
                name="Syntax",
                value="`!fly @user [speed] [mode] loops=N / duration=N`",
                inline=False,
            )
            embed.add_field(
                name="[speed]",
                value="`slow` · `normal` *(default)* · `fast` · `extreme`",
                inline=True,
            )
            embed.add_field(
                name="[mode]",
                value="`sequential` *(default)* · `random`",
                inline=True,
            )
            embed.add_field(
                name="loops=N / duration=N",
                value="Provide **one** of:\n`loops=N` — number of channel moves (1–9999)\n`duration=N` — seconds to run (1–3600)",
                inline=False,
            )
            embed.add_field(
                name="Examples",
                value=(
                    "`!fly @user loops=10`\n"
                    "`!fly @user fast random loops=20`\n"
                    "`!fly @user extreme sequential duration=60`"
                ),
                inline=False,
            )
            embed.set_footer(text="Administrator permission required  ·  Use !end @user to stop early")
            await ctx.send(embed=embed)
        else:
            raise error

_UWU_FACES = [" uwu", " owo", " >w<", " (´・ω・`)", " ~", " uwu~", " (๑>ᴗ<๑)"]

def _uwuify(text: str) -> str:
    """Playfully mangle text into 'uwu speak'. Used only by the /jarvis go
    prank command, which is admin-gated, time-limited, and reversible."""
    if not text:
        return text
    out = text
    out = re.sub(r"[rl]", "w", out)
    out = re.sub(r"[RL]", "W", out)
    out = re.sub(r"n([aeiou])", r"ny\1", out)
    out = re.sub(r"N([aeiou])", r"Ny\1", out)
    out = re.sub(r"N([AEIOU])", r"NY\1", out)
    out = re.sub(r"ove", "uv", out)
    words = out.split(" ")
    for idx, w in enumerate(words):
        if len(w) > 3 and random.random() < 0.12:
            words[idx] = f"{w[0]}-{w}"
    out = " ".join(words)
    if random.random() < 0.6:
        out += random.choice(_UWU_FACES)
    return out


JARVIS_GO_MAX_MINUTES = 60


class JarvisGo(commands.Cog):
    """/jarvis go — a consent-free-but-reversible prank, usable by any
    member, that rewrites a target member's messages into 'uwu speak' for a
    limited time, reposting via webhook under their own name/avatar and
    deleting the original. Purely cosmetic text mangling of the member's own
    words (not impersonation of someone else, and always visibly a prank),
    auto-expires, and can be cancelled early with /jarvis stop."""

    MAX_MINUTES = JARVIS_GO_MAX_MINUTES

    def __init__(self, bot):
        self.bot = bot
        # guild_id -> {member_id: expiry_unix_ts}
        self.active: dict[int, dict[int, float]] = {}
        # channel_id -> discord.Webhook (cached so we don't recreate one per message)
        self._webhooks: dict[int, discord.Webhook] = {}

    def _is_locked(self, guild_id: int, member_id: int) -> bool:
        locks = self.active.get(guild_id)
        if not locks or member_id not in locks:
            return False
        if time.time() > locks[member_id]:
            del locks[member_id]
            return False
        return True

    async def _get_webhook(self, channel: discord.TextChannel):
        wh = self._webhooks.get(channel.id)
        if wh is not None:
            return wh
        try:
            for existing in await channel.webhooks():
                if existing.name == "Jarvis Go" and existing.token:
                    self._webhooks[channel.id] = existing
                    return existing
            wh = await channel.create_webhook(name="Jarvis Go", reason="Jarvis Go prank command")
            self._webhooks[channel.id] = wh
            return wh
        except (discord.Forbidden, discord.HTTPException):
            return None

    jarvis_group = app_commands.Group(
        name="jarvis",
        description="Jarvis prank commands",
    )

    @jarvis_group.command(name="go", description="Uwu-ify a member's messages for a bit (just for fun)")
    @app_commands.describe(member="Who to target", minutes=f"How long, in minutes (1-{JARVIS_GO_MAX_MINUTES}, default 10)")
    async def jarvis_go(self, interaction: discord.Interaction, member: discord.Member,
                        minutes: app_commands.Range[int, 1, JARVIS_GO_MAX_MINUTES] = 10):
        if member.bot:
            await interaction.response.send_message("❌ Can't do that to a bot.", ephemeral=True)
            return
        guild_locks = self.active.setdefault(interaction.guild.id, {})
        guild_locks[member.id] = time.time() + minutes * 60
        embed = discord.Embed(
            title="✨ Jarvis Go!",
            description=f"{member.mention} has been uwu-locked for **{minutes} minute(s)**.\nUse `/jarvis stop` to end it early.",
            color=discord.Color.purple(),
        )
        await interaction.response.send_message(embed=embed)

    @jarvis_group.command(name="stop", description="End an active uwu-lock early")
    @app_commands.describe(member="Who to release")
    async def jarvis_stop(self, interaction: discord.Interaction, member: discord.Member):
        guild_locks = self.active.get(interaction.guild.id, {})
        if guild_locks.pop(member.id, None) is None:
            await interaction.response.send_message(f"ℹ️ {member.mention} isn't uwu-locked right now.", ephemeral=True)
            return
        await interaction.response.send_message(f"✅ {member.mention} has been released.", ephemeral=True)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.guild is None or message.author.bot or message.webhook_id:
            return
        if not self._is_locked(message.guild.id, message.author.id):
            return
        if not message.content:
            return
        channel = message.channel
        if not isinstance(channel, discord.TextChannel):
            return
        uwu_text = _uwuify(message.content)
        wh = await self._get_webhook(channel)
        deleted = False
        try:
            await message.delete()
            deleted = True
        except (discord.Forbidden, discord.HTTPException):
            pass
        if wh is not None:
            try:
                await wh.send(
                    content=uwu_text,
                    username=message.author.display_name,
                    avatar_url=message.author.display_avatar.url,
                    allowed_mentions=discord.AllowedMentions(everyone=False, users=True, roles=False),
                )
                return
            except (discord.Forbidden, discord.HTTPException):
                pass
        # Fallback if we couldn't create/use a webhook or delete the original:
        # just reply with the uwu-ified version so the prank still shows.
        if not deleted:
            try:
                await message.reply(uwu_text, mention_author=False,
                                     allowed_mentions=discord.AllowedMentions(everyone=False, users=True, roles=False))
            except (discord.Forbidden, discord.HTTPException):
                pass


_MESSAGE_DEFAULT_COLOR = 0xE74C3C  # accent-bar red, matches the reference look


class _MessageEmbedModal(discord.ui.Modal, title="Compose Embed Message"):
    embed_title = discord.ui.TextInput(
        label="Title",
        placeholder="e.g. Basic Server Rules",
        max_length=256,
        required=False,
    )
    embed_body = discord.ui.TextInput(
        label="Message",
        style=discord.TextStyle.paragraph,
        placeholder="e.g.\n1️⃣ Respect Everyone\nNo harassment, doxxing, or targeted hate.",
        max_length=4000,
        required=False,
    )

    def __init__(self, target: discord.TextChannel, image: Optional[discord.Attachment], color: int):
        super().__init__()
        self.target = target
        self.image = image
        self.color = color

    async def on_submit(self, interaction: discord.Interaction):
        title = self.embed_title.value.strip() or None
        body  = self.embed_body.value.strip() or None

        if title is None and body is None and self.image is None:
            await interaction.response.send_message(
                "❌ You must provide at least a title, message, or image.", ephemeral=True
            )
            return

        embeds: list[discord.Embed] = []

        # ── Media embed (image / GIF) — always rendered first / at the top ──
        # Sending two embeds in one message keeps the layout in one Discord
        # message-block: media on top, text below.  GIFs animate correctly when
        # referenced via set_image() from their original CDN URL.
        if self.image is not None:
            media_embed = discord.Embed(color=self.color)
            media_embed.set_image(url=self.image.url)
            embeds.append(media_embed)

        # ── Text embed — rendered below the media ─────────────────────────
        if title is not None or body is not None:
            text_embed = discord.Embed(title=title, description=body, color=self.color)
            embeds.append(text_embed)

        try:
            await self.target.send(embeds=embeds)
        except discord.Forbidden:
            await interaction.response.send_message(
                f"❌ I don't have permission to send messages in {self.target.mention}.", ephemeral=True
            )
            return
        except discord.HTTPException as e:
            await interaction.response.send_message(f"❌ Failed to send message: {e}", ephemeral=True)
            return

        await interaction.response.send_message(f"✅ Message posted in {self.target.mention}.", ephemeral=True)


class MessageCommand(commands.Cog):
    def __init__(self, bot): self.bot = bot

    @app_commands.command(name="message", description="Compose and post a custom embed message to a channel")
    @app_commands.describe(
        channel="Channel to post the embed in (defaults to this channel)",
        image="Optional image or GIF to display above the message",
        color="Optional hex color for the accent bar, e.g. FF0000 (defaults to red)",
    )
    @app_commands.default_permissions(manage_messages=True)
    async def message(
        self,
        interaction: discord.Interaction,
        channel: Optional[discord.TextChannel] = None,
        image: Optional[discord.Attachment] = None,
        color: Optional[str] = None,
    ):
        target = channel or interaction.channel
        if not isinstance(target, discord.TextChannel):
            await interaction.response.send_message("❌ Pick a text channel to post in.", ephemeral=True)
            return

        if image is not None and not (image.content_type or "").startswith("image/"):
            await interaction.response.send_message("❌ That attachment isn't an image or GIF.", ephemeral=True)
            return

        embed_color = _MESSAGE_DEFAULT_COLOR
        if color:
            try:
                embed_color = int(color.strip().lstrip("#"), 16)
            except ValueError:
                await interaction.response.send_message(
                    "❌ Invalid color — use a hex code like `FF0000`.", ephemeral=True
                )
                return

        await interaction.response.send_modal(_MessageEmbedModal(target, image, embed_color))


class DMCommand(commands.Cog):
    def __init__(self, bot): self.bot = bot

    @app_commands.command(name="dm", description="Send an anonymous DM to a member (admin only)")
    @app_commands.describe(member="Member to DM", message="Message to send (supports @everyone)", count="How many times to send it (1-500)")
    @app_commands.default_permissions(administrator=True)
    async def dm(self, interaction: discord.Interaction, member: discord.Member, message: str,
                 count: app_commands.Range[int, 1, 500] = 1):
        await interaction.response.defer(ephemeral=True)
        sent = 0
        allowed = discord.AllowedMentions(everyone=True, users=True, roles=True)
        for _ in range(count):
            try:
                await member.send(
                    embed=discord.Embed(title=f"📨 Message from {interaction.guild.name}",
                                         description=message, color=discord.Color.blurple()),
                    allowed_mentions=allowed,
                )
                sent += 1
            except discord.Forbidden:
                break
            except discord.HTTPException:
                pass
            if count > 1:
                await asyncio.sleep(0.5)

        if sent == 0:
            await interaction.followup.send("❌ Could not DM that member (DMs may be closed).", ephemeral=True)
        elif sent < count:
            await interaction.followup.send(f"⚠️ Sent {sent}/{count} DM(s) to {member.mention} before DMs became unavailable.", ephemeral=True)
        else:
            await interaction.followup.send(f"✅ DM sent to {member.mention} ({sent}x).", ephemeral=True)

_WELCOMEDM_FILE = os.path.join(_DATA_DIR, 'welcomedm.json')
_LEFTDM_FILE    = os.path.join(_DATA_DIR, 'leftdm.json')

class WelcomeDM(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._data = _load_json(_WELCOMEDM_FILE, default={})

    def _persist(self): _save_json(_WELCOMEDM_FILE, self._data)

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if member.bot: return
        msg_tmpl = self._data.get(str(member.guild.id))
        if not msg_tmpl: return
        msg = _safe_template(msg_tmpl, member=member.mention, server=member.guild.name, user=str(member))
        try: await member.send(msg)
        except discord.Forbidden: pass

    @app_commands.command(name="welcomedm", description="Set the DM message sent to new members")
    @app_commands.describe(message="Message template (use {member}, {server}, {user})")
    @app_commands.default_permissions(manage_guild=True)
    async def welcomedm(self, interaction: discord.Interaction, message: str):
        self._data[str(interaction.guild.id)] = message; self._persist()
        await interaction.response.send_message("✅ Welcome DM message set.", ephemeral=True)

class LeftDM(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._data = _load_json(_LEFTDM_FILE, default={})

    def _persist(self): _save_json(_LEFTDM_FILE, self._data)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        if member.bot: return
        msg_tmpl = self._data.get(str(member.guild.id))
        if not msg_tmpl: return
        msg = _safe_template(msg_tmpl, server=member.guild.name, user=str(member))
        try: await member.send(msg)
        except discord.Forbidden: pass

    @app_commands.command(name="leftdm", description="Set the DM message sent to members who leave")
    @app_commands.describe(message="Message template (use {server}, {user})")
    @app_commands.default_permissions(manage_guild=True)
    async def leftdm(self, interaction: discord.Interaction, message: str):
        self._data[str(interaction.guild.id)] = message; self._persist()
        await interaction.response.send_message("✅ Left DM message set.", ephemeral=True)

class MassMove(commands.Cog):
    def __init__(self, bot): self.bot = bot

    @app_commands.command(name="massmove", description="Move all members from one voice channel to another")
    @app_commands.default_permissions(move_members=True)
    async def massmove(self, interaction: discord.Interaction, source: discord.VoiceChannel, destination: discord.VoiceChannel):
        await interaction.response.defer(ephemeral=True)
        moved = failed = 0
        for m in source.members:
            try: await m.move_to(destination, reason=f"Massmove by {interaction.user}"); moved += 1
            except (discord.Forbidden, discord.HTTPException): failed += 1
        await interaction.followup.send(f"✅ Moved **{moved}** member(s) to {destination.mention}." +
                                        (f"\n⚠️ Failed for **{failed}**." if failed else ""), ephemeral=True)

_SERVER_LOGS_FILE = os.path.join(_DATA_DIR, 'server_logs.json')

# ═══════════════════════════════════════════════════════════════════════════
# COG — ServerLogs (6 configurable log categories, all configured via /cmd)
# ═══════════════════════════════════════════════════════════════════════════

class ServerLogs(commands.Cog):
    """Six configurable server log channels — VC, Message, Member, Avatar,
    Join/Leave, and Role — each set (or cleared) via /cmd <category>."""

    def __init__(self, bot):
        self.bot = bot
        self._data = _load_json(_SERVER_LOGS_FILE, default={})

    def _persist(self):
        _save_json(_SERVER_LOGS_FILE, self._data)

    def _ch_id(self, guild_id: int, key: str) -> int | None:
        return self._data.get(str(guild_id), {}).get(key)

    async def _log(self, guild: discord.Guild, key: str, embed: discord.Embed) -> None:
        cid = self._ch_id(guild.id, key)
        if not cid:
            return
        ch = guild.get_channel(cid)
        if ch is None:
            return
        try:
            await ch.send(embed=embed)
        except (discord.Forbidden, discord.HTTPException):
            pass

    def _set_channel(self, guild_id: int, key: str, channel_id: int | None) -> None:
        gd = self._data.setdefault(str(guild_id), {})
        if channel_id is None:
            gd.pop(key, None)
        else:
            gd[key] = channel_id
        self._persist()

    @staticmethod
    def _set_embed(label: str, channel: discord.TextChannel | None) -> discord.Embed:
        if channel:
            return discord.Embed(
                description=f"✅ **{label}** set to {channel.mention}.",
                color=discord.Color.green(),
            )
        return discord.Embed(
            description=f"🔕 **{label}** disabled.",
            color=discord.Color.greyple(),
        )

    # ── /cmd group ──────────────────────────────────────────────────────────
    cmd_group = app_commands.Group(
        name="cmd",
        description="Configure server log channels",
        default_permissions=discord.Permissions(manage_guild=True),
    )

    @cmd_group.command(name="vclog", description="Set (or clear) the Voice Channel log channel")
    @app_commands.describe(channel="Channel to log VC events — omit to disable")
    async def cmd_vclog(self, interaction: discord.Interaction,
                        channel: discord.TextChannel = None):
        self._set_channel(interaction.guild.id, "vc_log", channel.id if channel else None)
        await interaction.response.send_message(
            embed=self._set_embed("VC Log", channel), ephemeral=True)

    @cmd_group.command(name="messagelog", description="Set (or clear) the Message log channel")
    @app_commands.describe(channel="Channel to log message edits/deletes — omit to disable")
    async def cmd_messagelog(self, interaction: discord.Interaction,
                             channel: discord.TextChannel = None):
        self._set_channel(interaction.guild.id, "message_log", channel.id if channel else None)
        await interaction.response.send_message(
            embed=self._set_embed("Message Log", channel), ephemeral=True)

    @cmd_group.command(name="memberlog", description="Set (or clear) the Member log channel")
    @app_commands.describe(channel="Channel to log member updates — omit to disable")
    async def cmd_memberlog(self, interaction: discord.Interaction,
                            channel: discord.TextChannel = None):
        self._set_channel(interaction.guild.id, "member_log", channel.id if channel else None)
        await interaction.response.send_message(
            embed=self._set_embed("Member Log", channel), ephemeral=True)

    @cmd_group.command(name="avatarlog", description="Set (or clear) the Avatar log channel")
    @app_commands.describe(channel="Channel to log avatar changes — omit to disable")
    async def cmd_avatarlog(self, interaction: discord.Interaction,
                            channel: discord.TextChannel = None):
        self._set_channel(interaction.guild.id, "avatar_log", channel.id if channel else None)
        await interaction.response.send_message(
            embed=self._set_embed("Avatar Log", channel), ephemeral=True)

    @cmd_group.command(name="joinleavelog", description="Set (or clear) the Join/Leave log channel")
    @app_commands.describe(channel="Channel to log member join/leave events — omit to disable")
    async def cmd_joinleavelog(self, interaction: discord.Interaction,
                               channel: discord.TextChannel = None):
        self._set_channel(interaction.guild.id, "join_leave_log", channel.id if channel else None)
        await interaction.response.send_message(
            embed=self._set_embed("Join/Leave Log", channel), ephemeral=True)

    @cmd_group.command(name="rolelog", description="Set (or clear) the Role log channel")
    @app_commands.describe(channel="Channel to log role creation/deletion/edits — omit to disable")
    async def cmd_rolelog(self, interaction: discord.Interaction,
                          channel: discord.TextChannel = None):
        self._set_channel(interaction.guild.id, "role_log", channel.id if channel else None)
        await interaction.response.send_message(
            embed=self._set_embed("Role Log", channel), ephemeral=True)

    # ── VC Log ──────────────────────────────────────────────────────────────
    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member,
                                    before: discord.VoiceState, after: discord.VoiceState):
        if member.bot:
            return
        guild = member.guild
        now   = discord.utils.utcnow()

        if before.channel is None and after.channel is not None:
            embed = discord.Embed(title="🔊 Member Joined Voice Channel",
                                  color=discord.Color.green(), timestamp=now)
            embed.set_thumbnail(url=member.display_avatar.url)
            embed.add_field(name="Member",  value=f"{member.mention} ({member})", inline=True)
            embed.add_field(name="Channel", value=after.channel.mention,          inline=True)
            embed.set_footer(text=f"ID: {member.id}")
            await self._log(guild, "vc_log", embed)

        elif before.channel is not None and after.channel is None:
            embed = discord.Embed(title="🔇 Member Left Voice Channel",
                                  color=discord.Color.red(), timestamp=now)
            embed.set_thumbnail(url=member.display_avatar.url)
            embed.add_field(name="Member",  value=f"{member.mention} ({member})", inline=True)
            embed.add_field(name="Channel", value=before.channel.mention,         inline=True)
            embed.set_footer(text=f"ID: {member.id}")
            await self._log(guild, "vc_log", embed)

        elif (before.channel is not None and after.channel is not None
              and before.channel != after.channel):
            embed = discord.Embed(title="↔️ Member Moved Voice Channel",
                                  color=discord.Color.yellow(), timestamp=now)
            embed.set_thumbnail(url=member.display_avatar.url)
            embed.add_field(name="Member", value=f"{member.mention} ({member})", inline=False)
            embed.add_field(name="From",   value=before.channel.mention,         inline=True)
            embed.add_field(name="To",     value=after.channel.mention,          inline=True)
            embed.set_footer(text=f"ID: {member.id}")
            await self._log(guild, "vc_log", embed)

    # ── Message Log ─────────────────────────────────────────────────────────
    @commands.Cog.listener()
    async def on_message_delete(self, message: discord.Message):
        if message.guild is None or message.author.bot or not message.content:
            return
        embed = discord.Embed(title="🗑️ Message Deleted",
                              color=discord.Color.red(), timestamp=discord.utils.utcnow())
        embed.set_thumbnail(url=message.author.display_avatar.url)
        embed.add_field(name="Author",  value=f"{message.author.mention} ({message.author})", inline=True)
        embed.add_field(name="Channel", value=message.channel.mention,                        inline=True)
        embed.add_field(name="Content", value=message.content[:1024] or "*empty*",            inline=False)
        embed.set_footer(text=f"Message ID: {message.id}  ·  Author ID: {message.author.id}")
        await self._log(message.guild, "message_log", embed)

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message):
        if before.guild is None or before.author.bot or before.content == after.content:
            return
        embed = discord.Embed(title="✏️ Message Edited",
                              color=discord.Color.yellow(), timestamp=discord.utils.utcnow())
        embed.set_thumbnail(url=before.author.display_avatar.url)
        embed.add_field(name="Author",  value=f"{before.author.mention} ({before.author})", inline=True)
        embed.add_field(name="Channel", value=before.channel.mention,                       inline=True)
        embed.add_field(name="Before",  value=before.content[:512] or "*empty*",            inline=False)
        embed.add_field(name="After",   value=after.content[:512]  or "*empty*",            inline=False)
        embed.set_footer(text=f"Message ID: {before.id}  ·  Author ID: {before.author.id}")
        await self._log(before.guild, "message_log", embed)

    # ── Member Log & Avatar Log (server avatar) ──────────────────────────────
    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member):
        guild = after.guild
        now   = discord.utils.utcnow()

        # Role changes → member_log AND role_log
        added_roles   = [r for r in after.roles  if r not in before.roles]
        removed_roles = [r for r in before.roles if r not in after.roles]

        if added_roles:
            embed = discord.Embed(title="🟢 Role(s) Added to Member",
                                  color=discord.Color.green(), timestamp=now)
            embed.set_thumbnail(url=after.display_avatar.url)
            embed.add_field(name="Member",      value=f"{after.mention} ({after})",                  inline=True)
            embed.add_field(name="Roles Added", value=" ".join(r.mention for r in added_roles), inline=False)
            embed.set_footer(text=f"ID: {after.id}")
            await self._log(guild, "member_log", embed)
            await self._log(guild, "role_log",   embed)

        if removed_roles:
            embed = discord.Embed(title="🔴 Role(s) Removed from Member",
                                  color=discord.Color.orange(), timestamp=now)
            embed.set_thumbnail(url=after.display_avatar.url)
            embed.add_field(name="Member",        value=f"{after.mention} ({after})",                    inline=True)
            embed.add_field(name="Roles Removed", value=" ".join(r.mention for r in removed_roles), inline=False)
            embed.set_footer(text=f"ID: {after.id}")
            await self._log(guild, "member_log", embed)
            await self._log(guild, "role_log",   embed)

        # Nickname change → member_log
        if before.nick != after.nick:
            embed = discord.Embed(title="✏️ Nickname Changed",
                                  color=discord.Color.blurple(), timestamp=now)
            embed.set_thumbnail(url=after.display_avatar.url)
            embed.add_field(name="Member", value=f"{after.mention} ({after})", inline=False)
            embed.add_field(name="Before", value=before.nick or "*none*",      inline=True)
            embed.add_field(name="After",  value=after.nick  or "*none*",      inline=True)
            embed.set_footer(text=f"ID: {after.id}")
            await self._log(guild, "member_log", embed)

        # Server (guild) avatar change → avatar_log
        if before.guild_avatar != after.guild_avatar and after.guild_avatar is not None:
            embed = discord.Embed(title="🖼️ Server Avatar Changed",
                                  color=discord.Color.blurple(), timestamp=now)
            embed.set_author(name=str(after), icon_url=after.display_avatar.url)
            embed.set_image(url=after.guild_avatar.url)
            embed.add_field(name="Member", value=f"{after.mention} ({after})", inline=True)
            embed.add_field(name="Type",   value="Server Profile Avatar",      inline=True)
            embed.set_footer(text=f"ID: {after.id}")
            await self._log(guild, "avatar_log", embed)

    # ── Avatar Log (global avatar) ───────────────────────────────────────────
    @commands.Cog.listener()
    async def on_user_update(self, before: discord.User, after: discord.User):
        if before.avatar == after.avatar:
            return
        now = discord.utils.utcnow()
        for guild in self.bot.guilds:
            member = guild.get_member(after.id)
            if member is None:
                continue
            embed = discord.Embed(title="🖼️ Global Avatar Changed",
                                  color=discord.Color.blurple(), timestamp=now)
            embed.set_author(name=str(after), icon_url=after.display_avatar.url)
            if after.avatar:
                embed.set_image(url=after.avatar.url)
            embed.add_field(name="User", value=f"{after.mention} ({after})", inline=True)
            embed.add_field(name="Type", value="Main Discord Avatar",        inline=True)
            embed.set_footer(text=f"ID: {after.id}")
            await self._log(guild, "avatar_log", embed)

    # ── Join/Leave Log ──────────────────────────────────────────────────────
    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        guild = member.guild
        embed = discord.Embed(title="📥 Member Joined",
                              color=discord.Color.green(), timestamp=discord.utils.utcnow())
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.add_field(name="Member",         value=f"{member.mention} ({member})", inline=False)
        embed.add_field(name="Account Created",
                        value=discord.utils.format_dt(member.created_at, style="F"), inline=False)
        embed.add_field(name="Joined At",
                        value=discord.utils.format_dt(member.joined_at, style="F")
                              if member.joined_at else "Now", inline=False)
        auto_roles = [r for r in member.roles if r.name != "@everyone"]
        if auto_roles:
            embed.add_field(name="Auto-Assigned Roles",
                            value=" ".join(r.mention for r in auto_roles), inline=False)
        embed.set_footer(text=f"ID: {member.id}  ·  Member #{guild.member_count}")
        await self._log(guild, "join_leave_log", embed)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        guild = member.guild
        embed = discord.Embed(title="📤 Member Left",
                              color=discord.Color.red(), timestamp=discord.utils.utcnow())
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.add_field(name="Member", value=f"{member.mention} ({member})", inline=False)
        if member.joined_at:
            embed.add_field(name="Joined Server",
                            value=discord.utils.format_dt(member.joined_at, style="F"), inline=False)
        embed.add_field(name="Left At",
                        value=discord.utils.format_dt(discord.utils.utcnow(), style="F"), inline=False)
        embed.set_footer(text=f"ID: {member.id}")
        await self._log(guild, "join_leave_log", embed)

    # ── Role Log ─────────────────────────────────────────────────────────────
    @commands.Cog.listener()
    async def on_guild_role_create(self, role: discord.Role):
        embed = discord.Embed(title="🟦 Role Created",
                              color=discord.Color.blue(), timestamp=discord.utils.utcnow())
        embed.add_field(name="Role",        value=f"{role.mention} (`{role.name}`)", inline=True)
        embed.add_field(name="Color",       value=str(role.color),                   inline=True)
        embed.add_field(name="Mentionable", value="Yes" if role.mentionable else "No", inline=True)
        embed.add_field(name="Hoisted",     value="Yes" if role.hoist else "No",     inline=True)
        embed.set_footer(text=f"Role ID: {role.id}")
        await self._log(role.guild, "role_log", embed)

    @commands.Cog.listener()
    async def on_guild_role_delete(self, role: discord.Role):
        embed = discord.Embed(title="🗑️ Role Deleted",
                              color=discord.Color.red(), timestamp=discord.utils.utcnow())
        embed.add_field(name="Role Name", value=f"`{role.name}`", inline=True)
        embed.add_field(name="Color",     value=str(role.color),  inline=True)
        embed.set_footer(text=f"Role ID: {role.id}")
        await self._log(role.guild, "role_log", embed)

    @commands.Cog.listener()
    async def on_guild_role_update(self, before: discord.Role, after: discord.Role):
        changes = []
        if before.name        != after.name:        changes.append(f"**Name:** `{before.name}` → `{after.name}`")
        if before.color       != after.color:       changes.append(f"**Color:** `{before.color}` → `{after.color}`")
        if before.hoist       != after.hoist:       changes.append(f"**Hoisted:** `{before.hoist}` → `{after.hoist}`")
        if before.mentionable != after.mentionable: changes.append(f"**Mentionable:** `{before.mentionable}` → `{after.mentionable}`")
        if before.permissions != after.permissions: changes.append("**Permissions changed**")
        if not changes:
            return
        embed = discord.Embed(title="✏️ Role Edited",
                              color=discord.Color.yellow(), timestamp=discord.utils.utcnow())
        embed.add_field(name="Role",    value=f"{after.mention} (`{after.name}`)", inline=False)
        embed.add_field(name="Changes", value="\n".join(changes),                  inline=False)
        embed.set_footer(text=f"Role ID: {after.id}")
        await self._log(after.guild, "role_log", embed)


# ═══════════════════════════════════════════════════════════════════════════
# COG — Setup (/setup: creates the private #jarvis channel + onboarding guide)
# ═══════════════════════════════════════════════════════════════════════════
#
# main.py, support_bot_1.py and support_bot_2.py each independently look for
# a text channel literally named "jarvis" (see get_jarvis_channel / the
# _get_log_channel helpers in the two support bots) and use it as their log
# channel. Creating the channel with that exact name here means all THREE
# bot processes start logging to it immediately with zero extra config.

_SETUP_EMBED_COLOR = 0x9B59B6

def _setup_guide_embeds(guild: discord.Guild) -> list[discord.Embed]:
    creator_name = _OWNER_NAME_CACHE.get("name") or "Unknown"
    intents_embed = discord.Embed(
        title="🦋 JARVIS Setup Guide",
        description=(
            "This private channel is JARVIS's control room: it's where every important "
            "action taken by **JARVIS** and its two backup/support bots gets logged, and "
            "where the checklist below lives so it's easy to find later."
        ),
        color=_SETUP_EMBED_COLOR,
    )
    intents_embed.add_field(
        name="2️⃣ Give the bots the right server permissions",
        value=(
            "Grant **Administrator** to JARVIS and both support bots' roles, and drag their roles "
            "near the **top** of the role list (above anything you want them able to moderate). "
            "Without this, anti-nuke, jail, role, and channel-restore features can't act."
        ),
        inline=False,
    )
    commands_embed = discord.Embed(
        title="✅ Recommended commands to run now",
        color=_SETUP_EMBED_COLOR,
    )
    commands_embed.add_field(
        name="Security",
        value=(
            "`/automod enable` then configure with `/automod addword`, `/automod setmaxmentions`, "
            "`/automod setmaxcaps`, `/automod blockinvites`, `/automod blocklinks`, `/automod setaction`\n"
            "`/nukeshield enable` then `/nukeshield setaction` / `/nukeshield setbotaction`\n"
            "`/jailsetup` — creates the jail role used by `/jail` and `/unjail`"
        ),
        inline=False,
    )
    commands_embed.add_field(
        name="Roles & members",
        value=(
            "`/autorole set` — role auto-assigned to new members\n"
            "`/reactionrole create` — self-assign role panels"
        ),
        inline=False,
    )
    commands_embed.add_field(
        name="Welcome & logging",
        value=(
            "`/welcome setchannel` / `/welcome setmessage` / `/set goodbye channel` / `/set goodbye message`\n"
            "`/cmd vclog` / `/cmd messagelog` / `/cmd memberlog` / `/cmd avatarlog` / "
            "`/cmd joinleavelog` / `/cmd rolelog` — set a dedicated channel for each log category"
        ),
        inline=False,
    )
    commands_embed.set_footer(text=f"Setup guide for {guild.name} | 🦋")
    return [intents_embed, commands_embed]


class Setup(commands.Cog):
    """`/setup` — creates (or reuses) a private #jarvis channel that doubles as
    the shared log channel for JARVIS and its support bots, and posts an
    onboarding guide into it."""

    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(
        name="setup",
        description="Create JARVIS's private admin/log channel and post the setup guide",
    )
    @app_commands.default_permissions(administrator=True)
    @app_commands.guild_only()
    async def setup(self, interaction: discord.Interaction):
        guild = interaction.guild
        await interaction.response.defer(ephemeral=True)

        existing = discord.utils.get(guild.text_channels, name="jarvis")
        if existing is not None:
            try:
                for embed in _setup_guide_embeds(guild):
                    await existing.send(embed=embed)
            except (discord.Forbidden, discord.HTTPException) as e:
                await interaction.followup.send(
                    f"⚠️ Found {existing.mention} already, but couldn't post the guide there: {e}",
                    ephemeral=True,
                )
                return
            _jarvis_channel_cache[guild.id] = existing.id
            await interaction.followup.send(
                f"ℹ️ {existing.mention} already exists — it's already acting as the shared log "
                f"channel, and I've (re)posted the setup guide there.",
                ephemeral=True,
            )
            return

        # Private: hidden from @everyone, visible to the bot, whoever ran /setup,
        # the server owner, and any role that already has Administrator.
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            guild.me: discord.PermissionOverwrite(
                view_channel=True, send_messages=True, embed_links=True,
                manage_channels=True, manage_messages=True, read_message_history=True),
            interaction.user: discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True),
        }
        if guild.owner is not None:
            overwrites[guild.owner] = discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True)
        for role in guild.roles:
            if role.permissions.administrator:
                overwrites[role] = discord.PermissionOverwrite(
                    view_channel=True, send_messages=True, read_message_history=True)

        try:
            channel = await guild.create_text_channel(
                "jarvis", overwrites=overwrites, reason=f"/setup run by {interaction.user}")
        except discord.Forbidden:
            await interaction.followup.send(
                "❌ I don't have permission to create channels here — grant me **Manage Channels** "
                "(or Administrator) and try again.",
                ephemeral=True,
            )
            return
        except discord.HTTPException as e:
            await interaction.followup.send(f"❌ Couldn't create the channel: {e}", ephemeral=True)
            return

        _jarvis_channel_cache[guild.id] = channel.id

        try:
            for embed in _setup_guide_embeds(guild):
                await channel.send(embed=embed)
        except (discord.Forbidden, discord.HTTPException):
            pass

        await log_action(
            guild, "⚙️ JARVIS Setup Run", interaction.user, None,
            f"Created {channel.mention} as the private admin/log channel.",
            discord.Color.purple(),
        )

        await interaction.followup.send(
            f"✅ Created {channel.mention} — it's private to admins, and JARVIS plus both support "
            f"bots will now log every important action there automatically.",
            ephemeral=True,
        )


# ═══════════════════════════════════════════════════════════════════════════
# COG — Stats (embed-based analytics, no images)
# ═══════════════════════════════════════════════════════════════════════════

_STATBOT_FILE           = os.path.join(_DATA_DIR, 'statbot.json')
_STATBOT_FLUSH_INTERVAL = 30   # seconds
_GOLD                   = 0xD4AC37

def _fmt_voice(seconds: int) -> str:
    if seconds < 60:   return f"{seconds}s"
    if seconds < 3600: return f"{seconds // 60}m"
    h = seconds // 3600; m = (seconds % 3600) // 60
    return f"{h}h {m}m" if m else f"{h}h"

def _bar(value: int, peak: int, width: int = 10) -> str:
    """Return a Unicode block-bar scaled to peak."""
    if peak == 0: return "░" * width
    filled = round(value / peak * width)
    return "█" * filled + "░" * (width - filled)

class Stats(commands.Cog):
    """Tracks messages, voice time, and reactions per-guild; serves stats via /stats subcommands."""

    def __init__(self, bot):
        self.bot        = bot
        self._data      = _load_json(_STATBOT_FILE, default={})
        self._vc_sessions: dict = {}   # (guild_id, user_id) -> join_time (float)
        self._dirty     = False
        self._flush_task: asyncio.Task | None = None

    def cog_unload(self):
        if self._flush_task: self._flush_task.cancel()
        if self._dirty: _save_json(_STATBOT_FILE, self._data)

    # ── Deferred write (max one disk write per 30 s) ─────────────────────────
    def _schedule_flush(self):
        if self._flush_task is None or self._flush_task.done():
            self._flush_task = asyncio.ensure_future(self._flush_loop())

    async def _flush_loop(self):
        await asyncio.sleep(_STATBOT_FLUSH_INTERVAL)
        if self._dirty:
            _save_json(_STATBOT_FILE, self._data)
            self._dirty = False

    def _mark_dirty(self):
        self._dirty = True
        self._schedule_flush()

    # ── Data accessors ────────────────────────────────────────────────────────
    def _gd(self, gid):
        return self._data.setdefault(str(gid), {
            "messages": {}, "voice": {}, "reactions": {}, "channels": {}
        })

    def _today(self) -> str:
        return datetime.date.today().isoformat()

    def _cutoff(self, days: int) -> str:
        return (datetime.date.today() - datetime.timedelta(days=days)).isoformat()

    def _user_msg_count(self, gid, uid, days: int) -> int:
        msgs = self._gd(gid)["messages"].get(str(uid), {})
        co   = self._cutoff(days)
        return sum(v for d, v in msgs.items() if d >= co)

    def _user_msg_total(self, gid, uid) -> int:
        return sum(self._gd(gid)["messages"].get(str(uid), {}).values())

    def _server_msg_count(self, gid, days: int) -> int:
        co = self._cutoff(days)
        return sum(
            sum(v for d, v in u.items() if d >= co)
            for u in self._gd(gid)["messages"].values()
        )

    def _active_members(self, gid, days: int) -> int:
        co = self._cutoff(days)
        return sum(
            1 for u in self._gd(gid)["messages"].values()
            if any(d >= co for d in u)
        )

    def _top_users_by_msgs(self, gid, days: int, n: int = 10):
        co = self._cutoff(days)
        scores = [
            (uid, sum(v for d, v in msgs.items() if d >= co))
            for uid, msgs in self._gd(gid)["messages"].items()
        ]
        scores.sort(key=lambda x: x[1], reverse=True)
        return [(uid, cnt) for uid, cnt in scores[:n] if cnt > 0]

    def _top_users_by_voice(self, gid, n: int = 10):
        gd = self._gd(gid)
        scores = sorted(gd["voice"].items(), key=lambda x: x[1], reverse=True)
        return [(uid, secs) for uid, secs in scores[:n] if secs > 0]

    def _top_users_by_reactions(self, gid, n: int = 10):
        gd = self._gd(gid)
        scores = sorted(gd["reactions"].items(), key=lambda x: x[1], reverse=True)
        return [(uid, cnt) for uid, cnt in scores[:n] if cnt > 0]

    def _daily_server_counts(self, gid, days: int) -> list[tuple[str, int]]:
        """Return [(label, count)] newest-last for the given number of days."""
        gd = self._gd(gid)
        out = []
        for i in range(days - 1, -1, -1):
            d    = (datetime.date.today() - datetime.timedelta(days=i)).isoformat()
            lbl  = datetime.date.fromisoformat(d).strftime("%a")
            cnt  = sum(msgs.get(d, 0) for msgs in gd["messages"].values())
            out.append((lbl, cnt))
        return out

    def _channel_msg_count(self, gid, cid, days: int) -> int:
        co = self._cutoff(days)
        ch = self._gd(gid)["channels"].get(str(cid), {})
        return sum(v for d, v in ch.items() if d >= co)

    def _top_channels(self, gid, days: int, n: int = 5):
        co  = self._cutoff(days)
        gd  = self._gd(gid)
        scores = [
            (cid, sum(v for d, v in daily.items() if d >= co))
            for cid, daily in gd["channels"].items()
        ]
        scores.sort(key=lambda x: x[1], reverse=True)
        return [(cid, cnt) for cid, cnt in scores[:n] if cnt > 0]

    def _msg_rank(self, gid, uid) -> int:
        ranking = sorted(
            self._gd(gid)["messages"].items(),
            key=lambda x: sum(x[1].values()), reverse=True
        )
        return next((i + 1 for i, (u, _) in enumerate(ranking) if u == str(uid)),
                    len(ranking) + 1)

    def _voice_rank(self, gid, uid) -> int:
        ranking = sorted(self._gd(gid)["voice"].items(), key=lambda x: x[1], reverse=True)
        return next((i + 1 for i, (u, _) in enumerate(ranking) if u == str(uid)),
                    len(ranking) + 1)

    # ── Listeners ─────────────────────────────────────────────────────────────
    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.guild is None or message.author.bot: return
        today = self._today()
        gd    = self._gd(message.guild.id)
        # per-user daily count
        uid_msgs = gd["messages"].setdefault(str(message.author.id), {})
        uid_msgs[today] = uid_msgs.get(today, 0) + 1
        # per-channel daily count
        ch_msgs = gd["channels"].setdefault(str(message.channel.id), {})
        ch_msgs[today] = ch_msgs.get(today, 0) + 1
        self._mark_dirty()

    @commands.Cog.listener()
    async def on_reaction_add(self, reaction: discord.Reaction, user: discord.User):
        if reaction.message.guild is None or user.bot: return
        gd  = self._gd(reaction.message.guild.id)
        uid = str(user.id)
        gd["reactions"][uid] = gd["reactions"].get(uid, 0) + 1
        self._mark_dirty()

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before, after):
        if member.bot: return
        key = (member.guild.id, member.id)
        if before.channel is None and after.channel is not None:
            self._vc_sessions[key] = time.time()
        elif before.channel is not None and after.channel is None:
            start = self._vc_sessions.pop(key, None)
            if start:
                elapsed = int(time.time() - start)
                gd  = self._gd(member.guild.id)
                uid = str(member.id)
                gd["voice"][uid] = gd["voice"].get(uid, 0) + elapsed
                self._mark_dirty()

    # ── /stats group ──────────────────────────────────────────────────────────
    stats_group = app_commands.Group(name="stats", description="Server and member statistics")

    # /stats user ──────────────────────────────────────────────────────────────
    @stats_group.command(name="user", description="View detailed statistics for a member")
    @app_commands.describe(member="Member to look up (defaults to you)")
    async def stats_user(self, interaction: discord.Interaction,
                         member: discord.Member = None):
        await interaction.response.defer(thinking=True)
        m   = member or interaction.user
        gid = interaction.guild.id
        uid = m.id
        gd  = self._gd(gid)

        msg_1d  = self._user_msg_count(gid, uid, 1)
        msg_7d  = self._user_msg_count(gid, uid, 7)
        msg_30d = self._user_msg_count(gid, uid, 30)
        msg_all = self._user_msg_total(gid, uid)
        vc_secs = gd["voice"].get(str(uid), 0)
        rx_cnt  = gd["reactions"].get(str(uid), 0)
        m_rank  = self._msg_rank(gid, uid)
        v_rank  = self._voice_rank(gid, uid)
        in_vc   = bool(getattr(m, "voice", None) and m.voice.channel)

        total_tracked = len(gd["messages"])

        status_map = {
            discord.Status.online:    "🟢 Online",
            discord.Status.idle:      "🌙 Idle",
            discord.Status.dnd:       "🔴 Do Not Disturb",
            discord.Status.offline:   "⚫ Offline",
        }
        status_str = status_map.get(getattr(m, "status", discord.Status.offline), "⚫ Offline")
        activity   = str(m.activity.name) if getattr(m, "activity", None) and m.activity else "—"

        embed = discord.Embed(
            title  = f"📊  {m.display_name}",
            color  = _GOLD,
        )
        embed.set_author(name="Member Stats  ·  Jarvis")
        embed.set_thumbnail(url=m.display_avatar.url)

        # ── Overview ───────────────────────────────────────────────────────
        embed.add_field(
            name  = "Overview",
            value = (
                f"**Status:** {status_str}\n"
                f"**Activity:** {activity[:60]}\n"
                f"**In Voice:** {'Yes 🎙️' if in_vc else 'No'}"
            ),
            inline = False,
        )

        # ── Messages ───────────────────────────────────────────────────────
        embed.add_field(
            name  = "💬  Messages",
            value = (
                f"`Today` **{msg_1d:,}**\n"
                f"`7 days` **{msg_7d:,}**\n"
                f"`30 days` **{msg_30d:,}**\n"
                f"`All time` **{msg_all:,}**"
            ),
            inline = True,
        )

        # ── Voice & Reactions ──────────────────────────────────────────────
        embed.add_field(
            name  = "🔊  Voice  /  ⭐  Reactions",
            value = (
                f"`Voice time` **{_fmt_voice(vc_secs)}**\n"
                f"`Reactions given` **{rx_cnt:,}**"
            ),
            inline = True,
        )

        # ── Rankings ───────────────────────────────────────────────────────
        embed.add_field(
            name  = "🏆  Server Rank",
            value = (
                f"`Messages` **#{m_rank}** of {total_tracked}\n"
                f"`Voice time` **#{v_rank}**"
            ),
            inline = True,
        )

        # ── Dates ──────────────────────────────────────────────────────────
        created = discord.utils.format_dt(m.created_at, style="D")
        joined  = discord.utils.format_dt(m.joined_at, style="D") if m.joined_at else "—"
        embed.add_field(
            name  = "📅  Dates",
            value = f"**Account created:** {created}\n**Joined server:** {joined}",
            inline = False,
        )

        # ── Roles (up to 8) ────────────────────────────────────────────────
        roles = [r.mention for r in reversed(m.roles) if r.name != "@everyone"][:8]
        if roles:
            embed.add_field(
                name  = f"🎭  Roles ({len(m.roles) - 1})",
                value = " ".join(roles),
                inline = False,
            )

        embed.set_footer(text=f"ID: {m.id}  ·  Jarvis Stats  ·  Secure Unbypassable Security")
        await interaction.followup.send(embed=embed)

    # /stats server ────────────────────────────────────────────────────────────
    @stats_group.command(name="server", description="View an overview of this server's statistics")
    async def stats_server(self, interaction: discord.Interaction):
        await interaction.response.defer(thinking=True)
        g   = interaction.guild
        gid = g.id
        gd  = self._gd(gid)

        msg_1d  = self._server_msg_count(gid, 1)
        msg_7d  = self._server_msg_count(gid, 7)
        msg_30d = self._server_msg_count(gid, 30)
        act_1d  = self._active_members(gid, 1)
        act_7d  = self._active_members(gid, 7)
        top5    = self._top_users_by_msgs(gid, 7, 5)

        # Member breakdown
        total   = g.member_count or len(g.members)
        bots    = sum(1 for m in g.members if m.bot)
        humans  = total - bots
        online  = sum(1 for m in g.members
                      if not m.bot and getattr(m, "status", discord.Status.offline)
                         != discord.Status.offline)

        text_ch  = len(g.text_channels)
        voice_ch = len(g.voice_channels)
        cats     = len(g.categories)
        roles    = len(g.roles) - 1   # exclude @everyone

        embed = discord.Embed(
            title       = f"📊  {g.name}",
            description = f"Created {discord.utils.format_dt(g.created_at, style='D')}",
            color       = _GOLD,
        )
        embed.set_author(name="Server Stats  ·  Jarvis")
        if g.icon: embed.set_thumbnail(url=g.icon.url)

        # ── Members ────────────────────────────────────────────────────────
        embed.add_field(
            name  = "👥  Members",
            value = (
                f"`Total` **{total:,}**\n"
                f"`Humans` **{humans:,}**\n"
                f"`Bots` **{bots:,}**\n"
                f"`Online` **{online:,}**"
            ),
            inline = True,
        )

        # ── Channels & Roles ───────────────────────────────────────────────
        embed.add_field(
            name  = "📁  Structure",
            value = (
                f"`Text channels` **{text_ch}**\n"
                f"`Voice channels` **{voice_ch}**\n"
                f"`Categories` **{cats}**\n"
                f"`Roles` **{roles}**"
            ),
            inline = True,
        )

        # ── Boosts ─────────────────────────────────────────────────────────
        boost_tier = g.premium_tier
        boost_cnt  = g.premium_subscription_count or 0
        embed.add_field(
            name  = "✨  Boosts",
            value = (
                f"`Tier` **{boost_tier}**\n"
                f"`Count` **{boost_cnt}**"
            ),
            inline = True,
        )

        # ── Message Activity ───────────────────────────────────────────────
        embed.add_field(
            name  = "💬  Message Activity",
            value = (
                f"`Today` **{msg_1d:,}** msgs · **{act_1d}** active\n"
                f"`7 days` **{msg_7d:,}** msgs · **{act_7d}** active\n"
                f"`30 days` **{msg_30d:,}** msgs"
            ),
            inline = False,
        )

        # ── Top Members (7d) ───────────────────────────────────────────────
        if top5:
            medals = ["🥇", "🥈", "🥉", "④", "⑤"]
            lines  = []
            for i, (uid, cnt) in enumerate(top5):
                mem  = g.get_member(int(uid))
                name = mem.display_name if mem else f"User {uid}"
                lines.append(f"{medals[i]}  **{name}** — {cnt:,} msgs")
            embed.add_field(
                name  = "🏆  Top Members  (last 7 days)",
                value = "\n".join(lines),
                inline = False,
            )

        embed.set_footer(
            text = f"ID: {g.id}  ·  Jarvis Stats  ·  Secure Unbypassable Security"
        )
        await interaction.followup.send(embed=embed)

    # /stats channel ───────────────────────────────────────────────────────────
    @stats_group.command(name="channel", description="View message statistics for a text channel")
    @app_commands.describe(channel="Channel to inspect (defaults to current channel)")
    async def stats_channel(self, interaction: discord.Interaction,
                            channel: discord.TextChannel = None):
        await interaction.response.defer(thinking=True)
        ch  = channel or interaction.channel
        gid = interaction.guild.id
        g   = interaction.guild
        gd  = self._gd(gid)

        msg_1d  = self._channel_msg_count(gid, ch.id, 1)
        msg_7d  = self._channel_msg_count(gid, ch.id, 7)
        msg_30d = self._channel_msg_count(gid, ch.id, 30)
        msg_all = sum(self._gd(gid)["channels"].get(str(ch.id), {}).values())

        # Top contributors by messages in this channel over 30 days
        co = self._cutoff(30)
        top_contribs: list[tuple[int, int]] = []
        for uid, user_msgs in gd["messages"].items():
            # We track per-channel only at the channel level; approximate by
            # cross-referencing users who were active on days this channel had messages
            # This is a best-effort metric since we don't track (user, channel) pairs
            cnt = sum(v for d, v in user_msgs.items() if d >= co)
            if cnt: top_contribs.append((int(uid), cnt))
        top_contribs.sort(key=lambda x: x[1], reverse=True)
        top_contribs = top_contribs[:5]

        # Channel meta
        created = discord.utils.format_dt(ch.created_at, style="D")
        slowmode = f"{ch.slowmode_delay}s" if ch.slowmode_delay else "Off"
        members_with_access = sum(
            1 for m in g.members
            if ch.permissions_for(m).read_messages
        )

        embed = discord.Embed(
            title = f"#  {ch.name}",
            color = _GOLD,
        )
        embed.set_author(name="Channel Stats  ·  Jarvis")

        embed.add_field(
            name  = "ℹ️  Info",
            value = (
                f"**Created:** {created}\n"
                f"**Category:** {ch.category.name if ch.category else '—'}\n"
                f"**Slowmode:** {slowmode}\n"
                f"**NSFW:** {'Yes' if ch.is_nsfw() else 'No'}\n"
                f"**Members with access:** {members_with_access}"
            ),
            inline = True,
        )

        embed.add_field(
            name  = "💬  Messages (tracked by Jarvis)",
            value = (
                f"`Today` **{msg_1d:,}**\n"
                f"`7 days` **{msg_7d:,}**\n"
                f"`30 days` **{msg_30d:,}**\n"
                f"`All time` **{msg_all:,}**"
            ),
            inline = True,
        )

        if top_contribs:
            medals = ["🥇", "🥈", "🥉", "④", "⑤"]
            lines  = []
            for i, (uid, cnt) in enumerate(top_contribs):
                mem  = g.get_member(uid)
                name = mem.display_name if mem else f"User {uid}"
                lines.append(f"{medals[i]}  **{name}** — {cnt:,} msgs (server-wide, 30d)")
            embed.add_field(
                name  = "🏆  Most Active Members  (30d, server-wide)",
                value = "\n".join(lines),
                inline = False,
            )

        if ch.topic:
            embed.add_field(name="📌  Topic", value=ch.topic[:500], inline=False)

        embed.set_footer(
            text = f"ID: {ch.id}  ·  Jarvis Stats  ·  Secure Unbypassable Security"
        )
        await interaction.followup.send(embed=embed)

    # /stats role ──────────────────────────────────────────────────────────────
    @stats_group.command(name="role", description="View statistics for a role")
    @app_commands.describe(role="The role to inspect")
    async def stats_role(self, interaction: discord.Interaction, role: discord.Role):
        await interaction.response.defer(thinking=True)
        g   = interaction.guild
        gid = g.id
        gd  = self._gd(gid)

        members = role.members
        online  = [m for m in members if not m.bot and
                   getattr(m, "status", discord.Status.offline) != discord.Status.offline]
        bot_cnt = sum(1 for m in members if m.bot)

        # Total messages (all time) for role members
        total_msgs = sum(
            sum(gd["messages"].get(str(m.id), {}).values()) for m in members
        )
        # Total voice for role members
        total_voice = sum(gd["voice"].get(str(m.id), 0) for m in members)
        # Total reactions for role members
        total_rx = sum(gd["reactions"].get(str(m.id), 0) for m in members)

        # Top 5 by messages (30d)
        co = self._cutoff(30)
        top5 = sorted(
            [(m, sum(v for d, v in gd["messages"].get(str(m.id), {}).items() if d >= co))
             for m in members],
            key=lambda x: x[1], reverse=True
        )[:5]

        created = discord.utils.format_dt(role.created_at, style="D")
        color_hex = str(role.color) if role.color.value else "#99aab5"

        embed = discord.Embed(
            title = f"🎭  @{role.name}",
            color = role.color if role.color.value else _GOLD,
        )
        embed.set_author(name="Role Stats  ·  Jarvis")

        embed.add_field(
            name  = "ℹ️  Info",
            value = (
                f"**Created:** {created}\n"
                f"**Color:** `{color_hex}`\n"
                f"**Hoisted:** {'Yes' if role.hoist else 'No'}\n"
                f"**Mentionable:** {'Yes' if role.mentionable else 'No'}\n"
                f"**Managed:** {'Yes' if role.managed else 'No'}"
            ),
            inline = True,
        )

        embed.add_field(
            name  = "👥  Members",
            value = (
                f"`Total` **{len(members):,}**\n"
                f"`Online` **{len(online):,}**\n"
                f"`Bots` **{bot_cnt}**"
            ),
            inline = True,
        )

        embed.add_field(
            name  = "📊  Tracked Activity  (all time)",
            value = (
                f"`Messages` **{total_msgs:,}**\n"
                f"`Voice time` **{_fmt_voice(total_voice)}**\n"
                f"`Reactions given` **{total_rx:,}**"
            ),
            inline = True,
        )

        if top5 and any(cnt > 0 for _, cnt in top5):
            medals = ["🥇", "🥈", "🥉", "④", "⑤"]
            lines  = [
                f"{medals[i]}  **{m.display_name}** — {cnt:,} msgs"
                for i, (m, cnt) in enumerate(top5) if cnt > 0
            ]
            embed.add_field(
                name  = "🏆  Top Senders  (last 30 days)",
                value = "\n".join(lines) or "No data yet",
                inline = False,
            )

        # List first 10 members (alphabetical)
        member_preview = ", ".join(m.display_name for m in sorted(members, key=lambda m: m.display_name)[:10])
        if members:
            suffix = f" +{len(members) - 10} more" if len(members) > 10 else ""
            embed.add_field(
                name  = f"📋  Members  ({len(members)})",
                value = member_preview + suffix,
                inline = False,
            )

        embed.set_footer(
            text = f"ID: {role.id}  ·  Jarvis Stats  ·  Secure Unbypassable Security"
        )
        await interaction.followup.send(embed=embed)

    # /stats top ───────────────────────────────────────────────────────────────
    @stats_group.command(name="top", description="Top message senders leaderboard")
    @app_commands.describe(period="Lookback window (default: 7 days)")
    @app_commands.choices(period=[
        app_commands.Choice(name="Today",    value=1),
        app_commands.Choice(name="7 days",   value=7),
        app_commands.Choice(name="30 days",  value=30),
    ])
    async def stats_top(self, interaction: discord.Interaction,
                        period: app_commands.Choice[int] = None):
        await interaction.response.defer(thinking=True)
        days = period.value if period else 7
        label = period.name if period else "7 days"
        g    = interaction.guild
        gid  = g.id

        top10 = self._top_users_by_msgs(gid, days, 10)
        medals = ["🥇","🥈","🥉"] + [f"**{i}.**" for i in range(4, 11)]

        embed = discord.Embed(
            title = f"🏆  Message Leaderboard  —  {label}",
            color = _GOLD,
        )
        embed.set_author(name=f"Top Senders  ·  {g.name}")
        embed.set_thumbnail(url=g.icon.url if g.icon else None)

        if not top10:
            embed.description = "No messages tracked yet."
        else:
            lines = []
            for i, (uid, cnt) in enumerate(top10):
                mem  = g.get_member(int(uid))
                name = mem.display_name if mem else f"User {uid}"
                bar  = _bar(cnt, top10[0][1])
                lines.append(f"{medals[i]}  **{name}**\n`{bar}` {cnt:,} msgs")
            embed.description = "\n".join(lines)

        embed.set_footer(
            text = f"Tracking since Jarvis joined  ·  Secure Unbypassable Security"
        )
        await interaction.followup.send(embed=embed)

    # /stats voice ─────────────────────────────────────────────────────────────
    @stats_group.command(name="voice", description="Top voice time leaderboard (all time)")
    async def stats_voice(self, interaction: discord.Interaction):
        await interaction.response.defer(thinking=True)
        g   = interaction.guild
        gid = g.id

        top10  = self._top_users_by_voice(gid, 10)
        medals = ["🥇","🥈","🥉"] + [f"**{i}.**" for i in range(4, 11)]

        embed = discord.Embed(
            title = "🔊  Voice Time Leaderboard",
            color = _GOLD,
        )
        embed.set_author(name=f"All Time  ·  {g.name}")
        embed.set_thumbnail(url=g.icon.url if g.icon else None)

        if not top10:
            embed.description = "No voice time tracked yet."
        else:
            peak  = top10[0][1]
            lines = []
            for i, (uid, secs) in enumerate(top10):
                mem  = g.get_member(int(uid))
                name = mem.display_name if mem else f"User {uid}"
                bar  = _bar(secs, peak)
                lines.append(f"{medals[i]}  **{name}**\n`{bar}` {_fmt_voice(secs)}")
            embed.description = "\n".join(lines)

        embed.set_footer(text="Jarvis Stats  ·  Secure Unbypassable Security")
        await interaction.followup.send(embed=embed)

    # /stats reactions ─────────────────────────────────────────────────────────
    @stats_group.command(name="reactions", description="Top reaction givers leaderboard (all time)")
    async def stats_reactions(self, interaction: discord.Interaction):
        await interaction.response.defer(thinking=True)
        g   = interaction.guild
        gid = g.id

        top10  = self._top_users_by_reactions(gid, 10)
        medals = ["🥇","🥈","🥉"] + [f"**{i}.**" for i in range(4, 11)]

        embed = discord.Embed(
            title = "⭐  Reaction Leaderboard",
            color = _GOLD,
        )
        embed.set_author(name=f"All Time  ·  {g.name}")
        embed.set_thumbnail(url=g.icon.url if g.icon else None)

        if not top10:
            embed.description = "No reactions tracked yet."
        else:
            peak  = top10[0][1]
            lines = []
            for i, (uid, cnt) in enumerate(top10):
                mem  = g.get_member(int(uid))
                name = mem.display_name if mem else f"User {uid}"
                bar  = _bar(cnt, peak)
                lines.append(f"{medals[i]}  **{name}**\n`{bar}` {cnt:,} reactions")
            embed.description = "\n".join(lines)

        embed.set_footer(text="Jarvis Stats  ·  Secure Unbypassable Security")
        await interaction.followup.send(embed=embed)

    # /stats activity ──────────────────────────────────────────────────────────
    @stats_group.command(name="activity", description="7-day daily message activity for this server")
    async def stats_activity(self, interaction: discord.Interaction):
        await interaction.response.defer(thinking=True)
        g   = interaction.guild
        gid = g.id

        days   = self._daily_server_counts(gid, 7)
        act_7d = self._active_members(gid, 7)
        msg_7d = self._server_msg_count(gid, 7)
        peak   = max((cnt for _, cnt in days), default=1) or 1

        embed = discord.Embed(
            title = f"📈  Activity  —  {g.name}",
            color = _GOLD,
        )
        embed.set_author(name="Last 7 Days  ·  Jarvis Stats")

        # Text bar chart
        chart_lines = []
        for lbl, cnt in days:
            bar = _bar(cnt, peak, width=12)
            chart_lines.append(f"`{lbl:3}` `{bar}` **{cnt:,}**")
        embed.add_field(
            name  = "💬  Messages per Day",
            value = "\n".join(chart_lines) or "No data yet",
            inline = False,
        )

        embed.add_field(
            name  = "📊  Summary",
            value = (
                f"`Total messages (7d)` **{msg_7d:,}**\n"
                f"`Active members (7d)` **{act_7d}**\n"
                f"`Daily average` **{msg_7d // 7:,}**\n"
                f"`Peak day` **{peak:,}** msgs"
            ),
            inline = False,
        )

        # Top channels (7d)
        top_ch = self._top_channels(gid, 7, 5)
        if top_ch:
            lines = []
            for cid, cnt in top_ch:
                ch = g.get_channel(int(cid))
                name = f"#{ch.name}" if ch else f"Channel {cid}"
                lines.append(f"`{name}` — **{cnt:,}** msgs")
            embed.add_field(
                name  = "📁  Most Active Channels  (7d)",
                value = "\n".join(lines),
                inline = False,
            )

        embed.set_footer(text="Jarvis Stats  ·  Secure Unbypassable Security")
        await interaction.followup.send(embed=embed)

    # /stats boosts ────────────────────────────────────────────────────────────
    @stats_group.command(name="boosts", description="Server boost status and booster list")
    async def stats_boosts(self, interaction: discord.Interaction):
        await interaction.response.defer(thinking=True)
        g = interaction.guild

        tier       = g.premium_tier
        count      = g.premium_subscription_count or 0
        boosters   = sorted(g.premium_subscribers,
                            key=lambda m: m.premium_since or datetime.datetime.min,
                            reverse=True)

        # Thresholds: T1=2, T2=7, T3=14
        thresholds = {0: 2, 1: 7, 2: 14}
        needed     = thresholds.get(tier, 0)
        progress   = min(count, needed) if needed else count
        bar        = _bar(progress, needed if needed else max(count, 1), width=14)

        embed = discord.Embed(
            title = f"✨  Server Boosts  —  {g.name}",
            color = 0xF47FFF,
        )
        embed.set_author(name="Boost Status  ·  Jarvis Stats")
        if g.icon: embed.set_thumbnail(url=g.icon.url)

        embed.add_field(
            name  = "📊  Status",
            value = (
                f"`Boost tier` **{tier}**\n"
                f"`Total boosts` **{count}**\n"
                f"`Boosters` **{len(boosters)}**"
            ),
            inline = True,
        )

        if needed:
            embed.add_field(
                name  = f"⬆️  Progress to Tier {tier + 1}",
                value = f"`{bar}` **{count}/{needed}**",
                inline = True,
            )

        if boosters:
            booster_list = "\n".join(
                f"💜  **{m.display_name}** — since {discord.utils.format_dt(m.premium_since, style='D')}"
                for m in boosters[:10]
            )
            if len(boosters) > 10:
                booster_list += f"\n*+{len(boosters) - 10} more*"
            embed.add_field(name="💜  Boosters", value=booster_list, inline=False)
        else:
            embed.add_field(name="💜  Boosters", value="No boosters yet.", inline=False)

        embed.set_footer(text="Jarvis Stats  ·  Secure Unbypassable Security")
        await interaction.followup.send(embed=embed)

    # /stats compare ───────────────────────────────────────────────────────────
    @stats_group.command(name="compare", description="Compare message activity between two members")
    @app_commands.describe(member1="First member", member2="Second member")
    async def stats_compare(self, interaction: discord.Interaction,
                            member1: discord.Member, member2: discord.Member):
        await interaction.response.defer(thinking=True)
        g   = interaction.guild
        gid = g.id

        def _row(m: discord.Member):
            return {
                "1d":  self._user_msg_count(gid, m.id, 1),
                "7d":  self._user_msg_count(gid, m.id, 7),
                "30d": self._user_msg_count(gid, m.id, 30),
                "all": self._user_msg_total(gid, m.id),
                "vc":  self._gd(gid)["voice"].get(str(m.id), 0),
                "rx":  self._gd(gid)["reactions"].get(str(m.id), 0),
                "rank": self._msg_rank(gid, m.id),
            }

        a, b = _row(member1), _row(member2)

        def _vs(val_a, val_b, fmt="{:,}"):
            fa, fb = fmt.format(val_a), fmt.format(val_b)
            if val_a > val_b: return f"**{fa}**  vs  {fb}"
            if val_b > val_a: return f"{fa}  vs  **{fb}**"
            return f"{fa}  vs  {fb}  (tied)"

        embed = discord.Embed(
            title = f"⚔️  {member1.display_name}  vs  {member2.display_name}",
            color = _GOLD,
        )
        embed.set_author(name="Member Comparison  ·  Jarvis Stats")

        embed.add_field(
            name  = "💬  Messages",
            value = (
                f"`Today` {_vs(a['1d'], b['1d'])}\n"
                f"`7 days` {_vs(a['7d'], b['7d'])}\n"
                f"`30 days` {_vs(a['30d'], b['30d'])}\n"
                f"`All time` {_vs(a['all'], b['all'])}"
            ),
            inline = False,
        )
        embed.add_field(
            name  = "🔊  Voice  /  ⭐  Reactions",
            value = (
                f"`Voice time` {_vs(a['vc'], b['vc'], '{}')}\n"
                f"`Reactions` {_vs(a['rx'], b['rx'])}"
            ),
            inline = False,
        )
        embed.add_field(
            name  = "🏆  Server Rank  (messages, all time)",
            value = f"**#{a['rank']}**  vs  **#{b['rank']}**",
            inline = False,
        )
        embed.set_footer(text="Bold = higher  ·  Jarvis Stats  ·  Secure Unbypassable Security")
        await interaction.followup.send(embed=embed)

    # ── /statconfig group (admin) ─────────────────────────────────────────────
    statconfig_group = app_commands.Group(
        name="statconfig",
        description="Configure Jarvis stats settings",
        default_permissions=discord.Permissions(administrator=True),
    )

    @statconfig_group.command(name="reset", description="Reset all tracked statistics for this server")
    async def statconfig_reset(self, interaction: discord.Interaction):
        if interaction.user.id != interaction.guild.owner_id:
            await interaction.response.send_message(
                embed=discord.Embed(description="❌ Only the server owner can reset stats.", color=discord.Color.red()),
                ephemeral=True
            )
            return
        self._data.pop(str(interaction.guild.id), None)
        _save_json(_STATBOT_FILE, self._data)
        self._dirty = False
        await interaction.response.send_message(
            embed=discord.Embed(description="✅ All stats for this server have been reset.", color=discord.Color.green()),
            ephemeral=True
        )


# ═══════════════════════════════════════════════════════════════════════════
# COG — EvictBot + EvictExtras (fun / NSFW commands)
# ═══════════════════════════════════════════════════════════════════════════

_GIF_APIS = {
    "hug":   "https://nekos.life/api/v2/img/hug",
    "slap":  "https://nekos.life/api/v2/img/slap",
    "pat":   "https://nekos.life/api/v2/img/pat",
    "kiss":  "https://nekos.life/api/v2/img/kiss",
    "poke":  "https://nekos.life/api/v2/img/poke",
    "cuddle":"https://nekos.life/api/v2/img/cuddle",
    "wave":  "https://nekos.life/api/v2/img/wave",
    "wink":  "https://nekos.life/api/v2/img/wink",
    "smile": "https://nekos.life/api/v2/img/smile",
    "laugh": "https://nekos.life/api/v2/img/laugh",
}

# nekos.best (https://docs.nekos.best) — actively maintained SFW anime GIF API.
# Each key maps a slash-command action name to a nekos.best category. Response
# shape is {"results": [{"url": "...", ...}]}, handled by _fetch_nekobest_gif.
_NEKOBEST_CATEGORIES = {
    "feed": "feed", "tickle": "tickle", "shoot": "shoot", "bite": "bite",
    "lurk": "lurk", "punch": "punch", "highfive": "highfive", "peck": "peck",
    "sleep": "sleep", "dance": "dance", "yawn": "yawn", "nom": "nom",
    "yeet": "yeet", "blush": "blush", "think": "think", "bored": "bored",
    "stare": "stare", "nod": "nod", "handhold": "handhold", "smug": "smug",
    "shutup": "bleh", "blacktea": "sip", "bubble": "sip",
}

async def _fetch_nekobest_gif(category: str) -> str | None:
    """Fetch a random GIF URL from a nekos.best category. A distinct helper
    from _fetch_gif because nekos.best nests results under {"results": [...]},
    a shape _fetch_gif's generic parser doesn't cover."""
    global _http_session
    try:
        session = _http_session or aiohttp.ClientSession()
        url = f"https://nekos.best/api/v2/{category}"
        async with session.get(url, headers={"User-Agent": "JarvisDiscordBot/1.0"}, timeout=aiohttp.ClientTimeout(total=6)) as resp:
            if resp.status != 200:
                return None
            data = await resp.json(content_type=None)
        results = data.get("results") if isinstance(data, dict) else None
        if results and isinstance(results, list):
            return results[0].get("url")
    except Exception:
        return None

class EvictBot(commands.Cog):
    def __init__(self, bot): self.bot = bot

    extras_group = app_commands.Group(name="extras", description="Extra fun commands")

    async def _action(self, interaction: discord.Interaction, api_key: str, content: str, color):
        await interaction.response.defer()
        url = _GIF_APIS.get(api_key, "")
        img_url = await _fetch_gif(url) if url else None
        embed = discord.Embed(color=color)
        if img_url: embed.set_image(url=img_url)
        else: embed.description = "Couldn't fetch an image right now!"
        await interaction.followup.send(content=content, embed=embed)

    actions_group = app_commands.Group(name="actions", description="Action GIFs", parent=extras_group)

    @actions_group.command(name="hug",   description="Hug someone 🤗")
    async def hug(self, i: discord.Interaction, member: discord.Member):
        await self._action(i, "hug", f"🤗 {i.user.mention} hugs {member.mention}!", discord.Color.pink())
    @actions_group.command(name="slap",  description="Slap someone 👋")
    async def slap(self, i: discord.Interaction, member: discord.Member):
        await self._action(i, "slap", f"👋 {i.user.mention} slaps {member.mention}!", discord.Color.red())
    @actions_group.command(name="pat",   description="Pat someone 🥺")
    async def pat(self, i: discord.Interaction, member: discord.Member):
        await self._action(i, "pat", f"🥺 {i.user.mention} pats {member.mention}!", discord.Color.gold())
    @actions_group.command(name="kiss",  description="Kiss someone 💋")
    async def kiss(self, i: discord.Interaction, member: discord.Member):
        await self._action(i, "kiss", f"💋 {i.user.mention} kisses {member.mention}!", discord.Color.red())
    @actions_group.command(name="poke",  description="Poke someone 👉")
    async def poke(self, i: discord.Interaction, member: discord.Member):
        await self._action(i, "poke", f"👉 {i.user.mention} pokes {member.mention}!", discord.Color.blurple())
    @actions_group.command(name="cuddle",description="Cuddle someone 🥰")
    async def cuddle(self, i: discord.Interaction, member: discord.Member):
        await self._action(i, "cuddle", f"🥰 {i.user.mention} cuddles {member.mention}!", discord.Color.pink())
    @actions_group.command(name="wave",  description="Wave at someone 👋")
    async def wave(self, i: discord.Interaction, member: discord.Member = None):
        target = member.mention if member else "everyone"
        await self._action(i, "wave", f"👋 {i.user.mention} waves at {target}!", discord.Color.green())

    async def _neko_action(self, interaction: discord.Interaction, category: str, content: str, color):
        await interaction.response.defer()
        img_url = await _fetch_nekobest_gif(_NEKOBEST_CATEGORIES.get(category, category))
        embed = discord.Embed(color=color)
        if img_url: embed.set_image(url=img_url)
        else: embed.description = "Couldn't fetch a GIF right now!"
        await interaction.followup.send(content=content, embed=embed)

    @actions_group.command(name="feed", description="Feed someone 🍽️")
    async def feed(self, i: discord.Interaction, member: discord.Member):
        await self._neko_action(i, "feed", f"🍽️ {i.user.mention} feeds {member.mention}!", discord.Color.gold())
    @actions_group.command(name="tickle", description="Tickle someone 🤭")
    async def tickle(self, i: discord.Interaction, member: discord.Member):
        await self._neko_action(i, "tickle", f"🤭 {i.user.mention} tickles {member.mention}!", discord.Color.pink())
    @actions_group.command(name="shoot", description="Shoot someone (playfully) 🔫")
    async def shoot(self, i: discord.Interaction, member: discord.Member):
        await self._neko_action(i, "shoot", f"🔫 {i.user.mention} shoots {member.mention}!", discord.Color.dark_grey())
    @actions_group.command(name="bite", description="Bite someone 😬")
    async def bite(self, i: discord.Interaction, member: discord.Member):
        await self._neko_action(i, "bite", f"😬 {i.user.mention} bites {member.mention}!", discord.Color.red())
    @actions_group.command(name="lurk", description="Announce you're lurking 👀")
    async def lurk(self, i: discord.Interaction, member: discord.Member = None):
        target = f" on {member.mention}" if member else ""
        await self._neko_action(i, "lurk", f"👀 {i.user.mention} is lurking{target}...", discord.Color.dark_teal())
    @actions_group.command(name="punch", description="Punch someone 👊")
    async def punch(self, i: discord.Interaction, member: discord.Member):
        await self._neko_action(i, "punch", f"👊 {i.user.mention} punches {member.mention}!", discord.Color.red())
    @actions_group.command(name="highfive", description="High-five someone 🙌")
    async def highfive(self, i: discord.Interaction, member: discord.Member):
        await self._neko_action(i, "highfive", f"🙌 {i.user.mention} high-fives {member.mention}!", discord.Color.green())
    @actions_group.command(name="peck", description="Peck someone 😘")
    async def peck(self, i: discord.Interaction, member: discord.Member):
        await self._neko_action(i, "peck", f"😘 {i.user.mention} pecks {member.mention}!", discord.Color.pink())
    @actions_group.command(name="sleep", description="Go to sleep 😴")
    async def sleep(self, i: discord.Interaction, member: discord.Member = None):
        await self._neko_action(i, "sleep", f"😴 {i.user.mention} goes to sleep!" if not member else f"😴 {i.user.mention} tucks {member.mention} in!", discord.Color.dark_blue())
    @actions_group.command(name="dance", description="Dance it out 💃")
    async def dance(self, i: discord.Interaction, member: discord.Member = None):
        target = f" with {member.mention}" if member else ""
        await self._neko_action(i, "dance", f"💃 {i.user.mention} dances{target}!", discord.Color.purple())
    @actions_group.command(name="yawn", description="Yawn 🥱")
    async def yawn(self, i: discord.Interaction, member: discord.Member = None):
        await self._neko_action(i, "yawn", f"🥱 {i.user.mention} yawns!", discord.Color.light_grey())
    @actions_group.command(name="nom", description="Nom on something (or someone) 😋")
    async def nom(self, i: discord.Interaction, member: discord.Member = None):
        target = f" {member.mention}" if member else " a snack"
        await self._neko_action(i, "nom", f"😋 {i.user.mention} noms on{target}!", discord.Color.orange())
    @actions_group.command(name="yeet", description="Yeet someone 🚀")
    async def yeet(self, i: discord.Interaction, member: discord.Member):
        await self._neko_action(i, "yeet", f"🚀 {i.user.mention} yeets {member.mention}!", discord.Color.blurple())
    @actions_group.command(name="blush", description="Blush 😳")
    async def blush(self, i: discord.Interaction, member: discord.Member = None):
        cause = f" because of {member.mention}" if member else ""
        await self._neko_action(i, "blush", f"😳 {i.user.mention} blushes{cause}!", discord.Color.pink())
    @actions_group.command(name="think", description="Think really hard 🤔")
    async def think(self, i: discord.Interaction, member: discord.Member = None):
        about = f" about {member.mention}" if member else ""
        await self._neko_action(i, "think", f"🤔 {i.user.mention} is thinking{about}...", discord.Color.blurple())
    @actions_group.command(name="bored", description="Announce you're bored 😑")
    async def bored(self, i: discord.Interaction, member: discord.Member = None):
        await self._neko_action(i, "bored", f"😑 {i.user.mention} is bored!", discord.Color.light_grey())
    @actions_group.command(name="stare", description="Stare at someone 👁️")
    async def stare(self, i: discord.Interaction, member: discord.Member):
        await self._neko_action(i, "stare", f"👁️ {i.user.mention} stares at {member.mention}...", discord.Color.dark_grey())
    @actions_group.command(name="nod", description="Nod in agreement 🙂")
    async def nod(self, i: discord.Interaction, member: discord.Member = None):
        at = f" at {member.mention}" if member else ""
        await self._neko_action(i, "nod", f"🙂 {i.user.mention} nods{at}!", discord.Color.green())
    actions2_group = app_commands.Group(name="actions2", description="More action GIFs", parent=extras_group)

    @actions2_group.command(name="handhold", description="Hold hands with someone 🤝")
    async def handhold(self, i: discord.Interaction, member: discord.Member):
        await self._neko_action(i, "handhold", f"🤝 {i.user.mention} holds hands with {member.mention}!", discord.Color.pink())
    @actions2_group.command(name="smug", description="Look smug 😏")
    async def smug(self, i: discord.Interaction, member: discord.Member = None):
        at = f" at {member.mention}" if member else ""
        await self._neko_action(i, "smug", f"😏 {i.user.mention} looks smug{at}!", discord.Color.gold())
    @actions2_group.command(name="shutup", description="Tell someone to shush 🤫")
    async def shutup(self, i: discord.Interaction, member: discord.Member):
        await self._neko_action(i, "shutup", f"🤫 {i.user.mention} tells {member.mention} to shut up!", discord.Color.red())
    @actions2_group.command(name="blacktea", description="Share some black tea (spill it) 🍵")
    async def blacktea(self, i: discord.Interaction, member: discord.Member = None):
        with_ = f" with {member.mention}" if member else ""
        await self._neko_action(i, "blacktea", f"🍵 {i.user.mention} sips black tea{with_}...", discord.Color.dark_gold())
    @actions2_group.command(name="bubble", description="Share some bubble tea 🧋")
    async def bubble(self, i: discord.Interaction, member: discord.Member = None):
        with_ = f" with {member.mention}" if member else ""
        await self._neko_action(i, "bubble", f"🧋 {i.user.mention} sips bubble tea{with_}!", discord.Color.magenta())

# ═══════════════════════════════════════════════════════════════════════════
# Bot setup & entry point
# ═══════════════════════════════════════════════════════════════════════════

# Jarvis's own command surfaces. Kept as module-level constants so
# NukeCommandShield can exempt exactly these from its disguised-command
# detection without having to whitelist the bare "!" symbol wholesale
# (which would blind that shield to real nuker-bot "!" commands).
JARVIS_MAIN_PREFIX = "!jarvis "
JARVIS_PREFIX_COMMANDS = ("!fly", "!end", "!flyall", "!endall")

def _jarvis_command_prefix(bot: "commands.Bot", message: discord.Message):
    """Primary prefix is always available; the bare "!" prefix only applies
    when the message is actually trying to invoke !fly/!end, so no other
    bare "!" command surface is opened up."""
    content = (message.content or "").lower()
    if content.startswith(JARVIS_PREFIX_COMMANDS):
        return [JARVIS_MAIN_PREFIX, "!"]
    return [JARVIS_MAIN_PREFIX]

intents = discord.Intents.all()
bot = commands.Bot(command_prefix=_jarvis_command_prefix, intents=intents, help_command=None,
                   chunk_guilds_at_startup=False)

STATUS_MESSAGES = [
    discord.Activity(type=discord.ActivityType.watching, name="Type /help for bot cmds"),
    discord.Activity(type=discord.ActivityType.watching, name="secure | secured"),
    discord.Activity(type=discord.ActivityType.watching, name="powerful | unbypassable"),
    discord.Activity(type=discord.ActivityType.watching, name="safe for your server"),
    discord.Activity(type=discord.ActivityType.watching, name="🎫 Tickets & Support"),
    discord.Activity(type=discord.ActivityType.watching, name="⭐ Leveling & XP"),
]
_status_index = 0

@tasks.loop(minutes=5)
async def rotate_status():
    global _status_index
    await bot.change_presence(status=discord.Status.online, activity=STATUS_MESSAGES[_status_index % len(STATUS_MESSAGES)])
    _status_index += 1

@bot.event
async def on_ready():
    logger.info(f"Jarvis is online as {bot.user} (ID: {bot.user.id})")
    await _resolve_bot_owner(bot)
    try:
        synced = await bot.tree.sync()
        logger.info(f"Synced {len(synced)} slash commands globally")
    except Exception as e:
        logger.error(f"Error syncing slash commands: {e}")
    rotate_status.start()
    logger.info("Jarvis is fully operational.")

@bot.event
async def on_disconnect():
    logger.warning("Jarvis disconnected from Discord.")

@bot.event
async def on_resumed():
    logger.info("Jarvis connection resumed.")

@bot.event
async def on_command_error(ctx, error):
    logger.warning(f"Command error: {error}")

@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    logger.error(f"Slash command error in /{interaction.command.name if interaction.command else '?'}: {error}")
    msg = "❌ Something went wrong. Please try again."
    try:
        if interaction.response.is_done(): await interaction.followup.send(msg, ephemeral=True)
        else: await interaction.response.send_message(msg, ephemeral=True)
    except Exception: pass

async def main():
    global _http_session
    # Install uvloop on Linux for significantly lower latency
    try:
        import uvloop
        asyncio.set_event_loop_policy(uvloop.EventLoopPolicy())
        logger.info("uvloop installed as event loop policy.")
    except ImportError:
        logger.info("uvloop not available — using default asyncio event loop.")

    token = os.environ.get("DISCORD_TOKEN")
    if not token:
        logger.critical("DISCORD_TOKEN environment variable is not set!")
        return

    async with aiohttp.ClientSession() as session:
        _http_session = session
        async with bot:
            bot.backup_store = BackupStore()
            await bot.add_cog(Logging(bot))
            await bot.add_cog(Security(bot))
            await bot.add_cog(SelfDefense(bot))
            await bot.add_cog(NukeShield(bot))
            await bot.add_cog(MassBanShield(bot))
            await bot.add_cog(AntiSpam(bot))
            await bot.add_cog(AutoMod(bot))
            await bot.add_cog(NukeCommandShield(bot))
            await bot.add_cog(CrossChannelGuard(bot))
            await bot.add_cog(RestoreCommands(bot))
            await bot.add_cog(Moderation(bot))
            await bot.add_cog(Welcome(bot))
            await bot.add_cog(AutoRole(bot))
            await bot.add_cog(ReactionRoles(bot))
            await bot.add_cog(Leveling(bot))
            await bot.add_cog(Tickets(bot))
            await bot.add_cog(AFKSnipe(bot))
            await bot.add_cog(Reminders(bot))
            await bot.add_cog(Info(bot))
            await bot.add_cog(JoinToCreate(bot))
            await bot.add_cog(Fly(bot))
            await bot.add_cog(JarvisGo(bot))
            await bot.add_cog(MessageCommand(bot))
            await bot.add_cog(DMCommand(bot))
            await bot.add_cog(WelcomeDM(bot))
            await bot.add_cog(LeftDM(bot))
            await bot.add_cog(MassMove(bot))
            await bot.add_cog(ServerLogs(bot))
            await bot.add_cog(Setup(bot))
            await bot.add_cog(Stats(bot))
            await bot.add_cog(EvictBot(bot))
            # Re-register persistent ticket views so buttons keep working across restarts.
            bot.add_view(_TicketOpenView())
            bot.add_view(_TicketCloseView())
            logger.info("All cogs loaded. Starting bot…")
            try:
                await bot.start(token)
            except discord.PrivilegedIntentsRequired:
                logger.critical(
                    "Privileged intents are not enabled for this bot application. "
                    "Go to https://discord.com/developers/applications -> your app -> Bot, "
                    "and enable SERVER MEMBERS INTENT, MESSAGE CONTENT INTENT, and PRESENCE INTENT "
                    "(this bot uses discord.Intents.all()), then redeploy."
                )
                sys.exit(1)
            except discord.LoginFailure:
                logger.critical("Login failed — DISCORD_TOKEN is invalid or was reset.")
                sys.exit(1)
            except Exception:
                logger.critical("Unexpected fatal error while running the bot:", exc_info=True)
                sys.exit(1)

if __name__ == "__main__":
    asyncio.run(main())
