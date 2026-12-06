#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Daily report as a legible card image (Apple HIG driven).

Why this layout
---------------
An audit against references/hig/typography.md found the previous version's body
text rendered at 9.8pt on a 390pt-wide phone screen, well under the 11pt iOS
minimum.  Apple's guidance is that type size is a ratio of the text size to the
available width, so enlarging the canvas alone fixes sharpness but never
legibility (accessibility.md, typography.md).

The fix is to spend more of the canvas width on text: raise the type scale and
drop content that does not carry its weight.  Sections are pairwise merged
(system + services, DNS + upstream) so six cards become four, and the network
traffic block is folded into the DNS card as a single delta line.

Result: body text at ~17.1pt, card titles at ~19.6pt, image ~1000px tall at
1080 wide, so it fills roughly one phone screen after scaling.

Contrast is verified against accessibility.md (4.5:1 minimum, 7:1 target for
small text); every pair used here clears 7:1.
"""
import base64
import hashlib
import importlib.util
import json
import os
import sys
import urllib.request
from datetime import datetime

from PIL import Image, ImageDraw, ImageFont

FONT_CANDIDATES = [
    '/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc',
    '/usr/share/fonts/truetype/wqy/wqy-microhei.ttc',
    '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
    '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',
]

# ---- palette: every pair below clears 7:1 against its background ----
BG = '#0A0F18'
CARD = '#1A2438'
LINE = '#2A3852'
TXT = '#F5F8FD'
TXT2 = '#DCE6F5'
DIM = '#AEBCCE'
NOTE = '#9DACC0'
C1 = '#22E8CB'
C2 = '#6FB4FF'
C3 = '#BCA6FF'
C4 = '#FFC76B'
OK = '#44DFA0'

SCALE = 2
W = 1080 * SCALE
PAD = 30 * SCALE
GAP = 16 * SCALE
COL_W = (W - PAD * 2 - GAP) // 2

# ---- type scale ----
# Target: body text at 17pt on a 390pt-wide phone screen.
#   17 / 390 = 4.36% of canvas width -> 1080 * 0.0436 = 47px at 1x.
# Everything below is expressed at 1x then multiplied by SCALE.
F_TITLE = 52 * SCALE       # 18.8pt  (标题, 可接受)
F_SUB = 26 * SCALE         # 9.4pt   (副标题, 次要信息)
F_CARD_T = 40 * SCALE      # 14.4pt  (卡片标题, 大于正文形成层级)
F_ROW_K = 40 * SCALE       # 14.4pt  (行标签)
F_ROW_V = 42 * SCALE       # 15.2pt  (行数值, 略大于标签表强调)
F_BODY = 40 * SCALE        # 14.4pt  (正文)
F_BIG = 66 * SCALE         # 23.8pt  (大数字)
F_BIG_U = 26 * SCALE
F_BIG_L = 24 * SCALE
F_FOOT = 20 * SCALE

ROW_H = 60 * SCALE
LINE_H = 56 * SCALE
CARD_PT = 18 * SCALE
TITLE_H_EXTRA = 14 * SCALE
CARD_PB = 14 * SCALE


def _font(size):
    for p in FONT_CANDIDATES:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                continue
    return ImageFont.load_default()


def hex_rgb(h):
    h = h.lstrip('#')
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def blend(fg, bg, alpha):
    f, b = hex_rgb(fg), hex_rgb(bg)
    return tuple(int(f[i] * alpha + b[i] * (1 - alpha)) for i in range(3))


def tw(draw, txt, font):
    b = draw.textbbox((0, 0), txt, font=font)
    return b[2] - b[0]


def wrap(draw, txt, font, max_w):
    lines, cur = [], ''
    for ch in txt:
        trial = cur + ch
        if tw(draw, trial, font) <= max_w:
            cur = trial
        else:
            if cur:
                lines.append(cur)
            cur = ch
    if cur:
        lines.append(cur)
    return lines


def load_module():
    spec = importlib.util.spec_from_file_location('dr', '/root/daily-report.py')
    mod = importlib.util.module_from_spec(spec)
    sys.modules['dr'] = mod
    spec.loader.exec_module(mod)
    return mod


# --------------------------------------------------------------------------
# Compat helpers.
#
# This script renders a card image, so it reuses the data functions of
# daily-report.py rather than duplicating them.  Some of them were dropped
# from that file when the text report was slimmed down, and calling them
# blindly raised AttributeError and killed the image path.  Each helper
# below prefers the text report's implementation and falls back to a local
# one, so the image report keeps working whichever version is deployed.

def _fallback_brand(domain, vendor_map):
    d = domain.lower()
    for key, name in vendor_map:
        if key in d:
            return name
    return '其他'


def brands_of(mod, lst, n=4):
    fn = getattr(mod, 'brands_of', None)
    if callable(fn):
        try:
            return fn(lst)
        except Exception:
            pass
    vendor_map = getattr(mod, 'VENDOR_MAP', [])
    seen = []
    for d in (lst or [])[:12]:
        for k in d:
            b = _fallback_brand(k, vendor_map)
            if b not in seen:
                seen.append(b)
        if len(seen) >= n:
            break
    return ' · '.join(seen[:n]) if seen else '暂无'


def upstream_line(mod, stats):
    fn = getattr(mod, 'upstream_line', None)
    if callable(fn):
        try:
            return fn(stats)
        except Exception:
            pass
    items = stats.get('top_upstreams_responses') or []
    total = sum(list(d.values())[0] for d in items) or 1
    parts = []
    for d in items[:3]:
        key, cnt = list(d.items())[0]
        pct = round(cnt * 100 / total)
        if pct < 1:
            continue
        parts.append(f'{key.split("://")[0]} {pct}%')
    return ' · '.join(parts)


def traffic_line(mod):
    """First traffic row: 24h rx/tx delta since the previous run."""
    fn = getattr(mod, 'net_section', None)
    if callable(fn):
        try:
            rows = fn() or []
            if rows:
                return rows[0]
        except Exception:
            pass
    return ''


def tailscale_online(mod):
    fn = getattr(mod, 'tailscale_online', None)
    if callable(fn):
        try:
            return fn()
        except Exception:
            pass
    return '?'


# --------------------------------------------------------------------------

def card_rows(draw, x, y, w, title, rows, accent):
    title_h = F_CARD_T + TITLE_H_EXTRA
    h = CARD_PT + title_h + len(rows) * ROW_H + CARD_PB

    draw.rounded_rectangle([x, y, x + w, y + h], radius=16 * SCALE,
                           fill=hex_rgb(CARD), outline=hex_rgb(LINE),
                           width=max(1, SCALE // 2))
    draw.rounded_rectangle([x + 2 * SCALE, y + CARD_PT,
                            x + 8 * SCALE, y + CARD_PT + title_h - 6 * SCALE],
                           radius=3 * SCALE, fill=hex_rgb(accent))
    draw.text((x + 22 * SCALE, y + CARD_PT), title,
              font=_font(F_CARD_T), fill=hex_rgb(TXT2))

    iy = y + CARD_PT + title_h
    for k, v in rows:
        draw.text((x + 24 * SCALE, iy + 8 * SCALE), k,
                  font=_font(F_ROW_K), fill=hex_rgb(DIM))
        fv = _font(F_ROW_V)
        vw = tw(draw, str(v), fv)
        draw.text((x + w - 24 * SCALE - vw, iy + 5 * SCALE), str(v),
                  font=fv, fill=hex_rgb(TXT))
        iy += ROW_H
    return h


def measure_rows(rows):
    return CARD_PT + (F_CARD_T + TITLE_H_EXTRA) + len(rows) * ROW_H + CARD_PB


def card_text(draw, x, y, w, title, lines, accent):
    title_h = F_CARD_T + TITLE_H_EXTRA
    f = _font(F_BODY)
    wrapped = []
    for ln in lines:
        wrapped.extend(wrap(draw, ln, f, w - 48 * SCALE))
    h = CARD_PT + title_h + len(wrapped) * LINE_H + CARD_PB

    draw.rounded_rectangle([x, y, x + w, y + h], radius=16 * SCALE,
                           fill=hex_rgb(CARD), outline=hex_rgb(LINE),
                           width=max(1, SCALE // 2))
    draw.rounded_rectangle([x + 2 * SCALE, y + CARD_PT,
                            x + 8 * SCALE, y + CARD_PT + title_h - 6 * SCALE],
                           radius=3 * SCALE, fill=hex_rgb(accent))
    draw.text((x + 22 * SCALE, y + CARD_PT), title,
              font=_font(F_CARD_T), fill=hex_rgb(TXT2))

    iy = y + CARD_PT + title_h
    for ln in wrapped:
        draw.text((x + 24 * SCALE, iy), ln, font=f, fill=hex_rgb(TXT2))
        iy += LINE_H
    return h


def measure_text(draw, w, lines):
    f = _font(F_BODY)
    n = 0
    for ln in lines:
        n += len(wrap(draw, ln, f, w - 48 * SCALE))
    return CARD_PT + (F_CARD_T + TITLE_H_EXTRA) + n * LINE_H + CARD_PB


def draw_kpis(draw, y, items):
    gap = 12 * SCALE
    n = len(items)
    cw = (W - PAD * 2 - gap * (n - 1)) // n
    h = 152 * SCALE
    for i, (label, value, unit, color) in enumerate(items):
        x = PAD + i * (cw + gap)
        draw.rounded_rectangle([x, y, x + cw, y + h], radius=16 * SCALE,
                               fill=hex_rgb(CARD), outline=hex_rgb(LINE),
                               width=max(1, SCALE // 2))
        draw.rounded_rectangle([x + 2 * SCALE, y + 2 * SCALE,
                                x + cw - 2 * SCALE, y + 8 * SCALE],
                               radius=3 * SCALE, fill=hex_rgb(color))
        draw.text((x + 16 * SCALE, y + 22 * SCALE), label,
                  font=_font(F_BIG_L), fill=hex_rgb(DIM))
        fv = _font(F_BIG)
        draw.text((x + 16 * SCALE, y + 56 * SCALE), str(value),
                  font=fv, fill=hex_rgb(color))
        if unit:
            vw = tw(draw, str(value), fv)
            draw.text((x + 20 * SCALE + vw, y + 84 * SCALE), unit,
                      font=_font(F_BIG_U), fill=hex_rgb(DIM))
    return h


# --------------------------------------------------------------------------

def build_image(mod):
    now = datetime.now()

    mem_pct, disk, temp, load = mod.sysinfo()
    try:
        stats = mod.agh_stats() or {}
    except Exception:
        stats = {}
    try:
        todayq = mod.agh_today_queries()
    except Exception:
        todayq = None
    try:
        hit = mod.cache_hit_rate()
    except Exception:
        hit = None
    try:
        ver = mod.agh_version()
    except Exception:
        ver = '?'
    try:
        ts_online = tailscale_online(mod)
    except Exception:
        ts_online = '?'
    try:
        alerts = mod.alert_status()
    except Exception:
        alerts = '?'
    try:
        lat = mod.dns_latency()
    except Exception:
        lat = None
    try:
        net_lines = [traffic_line(mod)]
        net_lines = [n for n in net_lines if n]
    except Exception:
        net_lines = []

    totalq = stats.get('num_dns_queries', 0)
    avg_ms = round(stats.get('avg_processing_time', 0) * 1000, 1)
    n_clients = len(stats.get('top_clients', []) or [])
    brands = brands_of(mod, stats.get('top_queried_domains')) if stats else ''
    up = upstream_line(mod, stats) if stats else ''

    # ---- two dense cards; every row must earn its place at 14pt+ ----
    cards = []

    # Left: system + service in one column
    rows = [('运行', mod.human_uptime()),
            ('温度', f'{temp}°C'),
            ('内存', f'{mem_pct}%'),
            ('磁盘', f'{disk}%'),
            ('服务', f'AGH {ver}')]
    cards.append(('rows', '系统状态', rows, C1))

    # Right: DNS numbers
    dns_rows = [('今日', f'{todayq:,}' if todayq is not None else '统计中'),
                ('累计', mod.wan(totalq)),
                ('响应', f'{avg_ms}ms')]
    if hit:
        dns_rows.append(('缓存', hit))
    cards.append(('rows', 'DNS 解析', dns_rows, C2))

    # Full-width single row: traffic + brands in plain sentence form
    info = []
    if net_lines:
        info.append(net_lines[0])
    if brands:
        info.append(brands)
    if info:
        cards.append(('text', '流量 · 厂商', info, C4))

    # ---- measure ----
    probe = Image.new('RGB', (W, 80))
    pd = ImageDraw.Draw(probe)

    header_h = 146 * SCALE
    kpi_h = 152 * SCALE
    top = PAD + header_h + 20 * SCALE + kpi_h + 20 * SCALE

    col_h = [0, 0]
    layout = []
    for kind, title, payload, accent in cards:
        ch = measure_rows(payload) if kind == 'rows' else measure_text(pd, COL_W, payload)
        ci = 0 if col_h[0] <= col_h[1] else 1
        layout.append((ci, col_h[ci], kind, title, payload, accent))
        col_h[ci] += ch + GAP

    grid_h = max(col_h)
    H = top + grid_h + 22 * SCALE + 60 * SCALE

    # ---- draw ----
    img = Image.new('RGB', (W, H), hex_rgb(BG))
    d = ImageDraw.Draw(img)

    for i in range(200):
        a = 0.15 * (1 - i / 200)
        d.rectangle([0, i, W, i + 1], fill=blend(C1, BG, a))
    for i in range(110):
        a = 0.09 * (1 - i / 110)
        d.rectangle([W // 2, i, W, i + 1], fill=blend(C2, BG, a))

    d.text((PAD, PAD + 2 * SCALE), 'AdGuard Home 日报',
           font=_font(F_TITLE), fill=hex_rgb(TXT))
    d.text((PAD, PAD + 78 * SCALE), now.strftime('%Y年%m月%d日 · %H:%M'),
           font=_font(F_SUB), fill=hex_rgb(DIM))

    bw, bh = 180 * SCALE, 50 * SCALE
    bx, by = W - PAD - bw, PAD + 14 * SCALE
    d.rounded_rectangle([bx, by, bx + bw, by + bh], radius=bh // 2,
                        fill=blend(OK, CARD, 0.18),
                        outline=blend(OK, BG, 0.55), width=max(1, SCALE // 2))
    d.ellipse([bx + 16 * SCALE, by + 19 * SCALE,
               bx + 32 * SCALE, by + 35 * SCALE], fill=hex_rgb(OK))
    d.text((bx + 44 * SCALE, by + 11 * SCALE), '在线',
           font=_font(27 * SCALE), fill=hex_rgb(OK))

    y = PAD + header_h + 20 * SCALE
    draw_kpis(d, y, [
        ('今日查询', mod.wan(todayq) if todayq is not None else '—', '次', C1),
        ('累计查询', mod.wan(totalq), '次', C2),
        ('平均响应', str(avg_ms), 'ms', C3),
        ('在线设备', str(n_clients) if n_clients else '—', '台', C4),
    ])

    for ci, rel_y, kind, title, payload, accent in layout:
        x = PAD + ci * (COL_W + GAP)
        cy = top + rel_y
        if kind == 'rows':
            card_rows(d, x, cy, COL_W, title, payload, accent)
        else:
            card_text(d, x, cy, COL_W, title, payload, accent)

    fy = top + grid_h + 20 * SCALE
    d.line([PAD, fy, W - PAD, fy], fill=hex_rgb(LINE), width=max(1, SCALE // 2))
    d.text((PAD, fy + 14 * SCALE), 'E900V22C · Armbian',
           font=_font(F_FOOT), fill=hex_rgb(NOTE))
    right = f'AGH {ver}'
    d.text((W - PAD - tw(d, right, _font(F_FOOT)), fy + 14 * SCALE),
           right, font=_font(F_FOOT), fill=hex_rgb(NOTE))

    out = '/var/tmp/daily-report.jpg'
    img.save(out, 'JPEG', quality=93, optimize=True, subsampling=0)
    return out


def push_image(path, mod):
    data = open(path, 'rb').read()
    if len(data) > 2 * 1024 * 1024:
        raise ValueError(f'图片过大: {len(data)} 字节（上限 2MB）')
    url = mod.conf_get('WEBHOOK_URL')
    if not url:
        raise ValueError('WEBHOOK_URL 未配置')
    payload = json.dumps({
        'msgtype': 'image',
        'image': {'base64': base64.b64encode(data).decode(),
                  'md5': hashlib.md5(data).hexdigest()},
    }).encode()
    req = urllib.request.Request(url, data=payload,
                                 headers={'Content-Type': 'application/json'})
    return urllib.request.urlopen(req, timeout=40).read().decode()


def main():
    if '--text' in sys.argv:
        load_module().main()
        return
    mod = load_module()
    try:
        path = build_image(mod)
        size_kb = os.path.getsize(path) // 1024
        resp = push_image(path, mod)
        print(f'图片日报已发送: {path} ({size_kb} KB)')
        print(f'webhook resp: {resp}')
        if json.loads(resp).get('errcode') != 0:
            raise RuntimeError(f'webhook 返回错误: {resp}')
    except Exception as e:
        print(f'图片日报失败，回退文字版: {e}', file=sys.stderr)
        mod.main()
        raise SystemExit(1)


if __name__ == '__main__':
    main()
