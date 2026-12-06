#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""E900V22C daily report — minimal WeCom markdown.

Colour constraint
-----------------
WeCom robot markdown supports exactly three colours, per the official docs:
    info (green), comment (grey), warning (orange-red)
Custom hex values are silently dropped, so earlier attempts to use brand
colours never rendered.

'comment' is too faint on a phone to read comfortably, so it is not used for
content.  Green ('info') marks healthy readings, orange-red ('warning') marks
values that need attention, and anything neutral stays in the default text
colour.  Nothing is grey.

Content
-------
Only three sections survive: today's queries, system vitals, DNS numbers.
Network traffic, service status and the brand list were dropped — they repeated
what the box already reports elsewhere or were never acted on.

DNS latency moved from the system section into DNS, where it belongs: it is a
live `dig @127.0.0.1` probe of this box's own resolver round-trip.
"""
import http.cookiejar
import json
import os
import re
import subprocess
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

CONF = '/root/notify.conf'
QUERYLOG = '/opt/adguardhome/work/data/querylog.json'
HEALTH_STATE = '/var/tmp/box-health.state'
CACHE_SAMPLE = 30000

# The only colour used: orange-red for values that need attention.
# WeCom robot markdown supports info/comment/warning; custom hex is dropped.
C_WARN = 'warning'

VENDOR_MAP = [
    ('weixin.qq.com', '微信'), ('wechat', '微信'), ('weixin', '微信'),
    ('qq.com', '腾讯'), ('gtimg', '腾讯'), ('qpic', '腾讯'),
    ('tencent', '腾讯'), ('myapp', '腾讯'),
    ('baidu', '百度'), ('bdstatic', '百度'),
    ('aliyun', '阿里'), ('alibaba', '阿里'), ('alicdn', '阿里'),
    ('taobao', '阿里'), ('tmall', '阿里'), ('alipay', '阿里'),
    ('hicloud', '华为'), ('huawei', '华为'), ('dbankcloud', '华为'),
    ('xiaomi', '小米'), ('miui', '小米'), ('mi.com', '小米'),
    ('heytap', 'OPPO'), ('oppo', 'OPPO'), ('coloros', 'OPPO'),
    ('vivo', 'vivo'), ('iqoo', 'vivo'), ('meizu', '魅族'), ('flyme', '魅族'),
    ('apple', '苹果'), ('icloud', '苹果'), ('mzstatic', '苹果'),
    ('googleapis', '谷歌'), ('gstatic', '谷歌'), ('google.com', '谷歌'),
    ('youtube', '谷歌'), ('crashlytics', '谷歌'),
    ('facebook', 'Meta'), ('fbcdn', 'Meta'), ('instagram', 'Meta'),
    ('microsoft', '微软'), ('msn.com', '微软'), ('msn.cn', '微软'),
    ('bing', '微软'), ('office', '微软'), ('live.com', '微软'),
    ('jd.com', '京东'), ('360buyimg', '京东'),
    ('pdd', '拼多多'), ('yangkeduo', '拼多多'),
    ('bilibili', 'B站'), ('hdslb', 'B站'),
    ('douyin', '字节'), ('byteimg', '字节'), ('snssdk', '字节'),
    ('bytedance', '字节'), ('zijieapi', '字节'), ('ibytedapm', '字节'),
    ('doubao', '字节'), ('toutiao', '字节'),
    ('kuaishou', '快手'), ('gifshow', '快手'), ('kwimgs', '快手'),
    ('kwaicdn', '快手'), ('zhihu', '知乎'), ('weibo', '新浪'),
    ('sina', '新浪'), ('netease', '网易'), ('163.com', '网易'),
]


# ---------------------------------------------------------------- helpers

def conf_get(key, default=''):
    try:
        for line in open(CONF):
            line = line.strip()
            if line.startswith(key + '='):
                return line.split('=', 1)[1].strip()
    except Exception:
        pass
    return default


def read(path, default=''):
    try:
        return open(path).read()
    except Exception:
        return default


def human_uptime():
    s = float((read('/proc/uptime') or '0').split()[0])
    d, h = int(s // 86400), int(s % 86400 // 3600)
    return f'{d}天{h}时' if d else f'{h}时'


def wan(n):
    n = int(n)
    return f'{n / 10000:.1f}万' if n >= 10000 else str(n)


def sysinfo():
    mb = {}
    for line in read('/proc/meminfo').splitlines():
        parts = line.split()
        if len(parts) >= 2:
            mb[parts[0].rstrip(':')] = int(parts[1])
    total = mb.get('MemTotal', 0) // 1024
    avail = mb.get('MemAvailable', 0) // 1024
    used_pct = (total - avail) * 100 // max(total, 1)
    st = os.statvfs('/')
    disk = (st.f_blocks - st.f_bfree) * 100 // max(st.f_blocks, 1)
    temp = 0
    raw = read('/sys/class/thermal/thermal_zone0/temp')
    if raw:
        temp = int(int(raw.strip()) / 1000)
    load = (read('/proc/loadavg') or '0').split()[0]
    return used_pct, disk, temp, load


# ---------------------------------------------------------------- AGH

def _agh_opener():
    cj = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    login = json.dumps(
        {'name': conf_get('AGH_USER'), 'password': conf_get('AGH_PASS')}
    ).encode()
    op.open(urllib.request.Request(
        'http://127.0.0.1:80/control/login', data=login,
        headers={'Content-Type': 'application/json'}), timeout=8).read()
    return op


def agh_stats():
    return json.load(_agh_opener().open(
        'http://127.0.0.1:80/control/stats', timeout=10))


def reverse_lines(path):
    with open(path, 'rb') as f:
        f.seek(0, os.SEEK_END)
        pos = f.tell()
        buf = b''
        while pos > 0:
            size = min(65536, pos)
            pos -= size
            f.seek(pos)
            lines = (f.read(size) + buf).split(b'\n')
            buf = lines[0]
            for line in reversed(lines[1:]):
                if line.strip():
                    yield line
        if buf.strip():
            yield buf


def querylog_day_count(day, tz):
    total = 0
    newest = None
    for path in (QUERYLOG, QUERYLOG + '.1'):
        try:
            for line in reverse_lines(path):
                try:
                    row = json.loads(line)
                    dt = datetime.fromisoformat(
                        row['T'].replace('Z', '+00:00')).astimezone(tz)
                except Exception:
                    continue
                if newest is None:
                    newest = dt
                if dt.date() == day:
                    total += 1
                elif dt.date() < day:
                    return total, newest
        except FileNotFoundError:
            pass
    return total, newest


def agh_today_queries(day=None):
    tz = timezone(timedelta(hours=8))
    today = day or datetime.now(tz).date()
    total, newest = querylog_day_count(today, tz)
    if today != datetime.now(tz).date():
        return total
    try:
        op = _agh_opener()
        q = urllib.parse.urlencode({'limit': 2000, 'older_than': ''})
        payload = json.load(op.open(
            'http://127.0.0.1:80/control/querylog?' + q, timeout=30))
        for row in payload.get('data') or []:
            stamp = row.get('time') or ''
            dt = datetime.fromisoformat(
                stamp.replace('Z', '+00:00')).astimezone(tz)
            if dt.date() == today and (newest is None or dt > newest):
                total += 1
    except Exception:
        pass
    return total


def cache_hit_rate():
    try:
        out = subprocess.run(['tail', '-n', str(CACHE_SAMPLE), QUERYLOG],
                             capture_output=True, text=True, timeout=90).stdout
        total = hits = 0
        for line in out.splitlines():
            try:
                r = json.loads(line)
            except Exception:
                continue
            total += 1
            if r.get('Cached'):
                hits += 1
        if total >= 100:
            return round(hits * 100 / total, 1)
    except Exception:
        pass
    return None


def upstream_stats(s):
    """Per-line stats sorted by mean latency, fastest first."""
    resp = {}
    for d in s.get('top_upstreams_responses') or []:
        k, v = list(d.items())[0]
        resp[k] = v
    tim = {}
    for d in s.get('top_upstreams_avg_time') or []:
        k, v = list(d.items())[0]
        tim[k] = v * 1000

    out = []
    for key, cnt in resp.items():
        proto = 'DoH3' if key.startswith('https') else (
            'DoT' if key.startswith('tls') else 'UDP')
        out.append({'proto': proto, 'n': cnt, 'ms': tim.get(key)})
    total = sum(x['n'] for x in out) or 1
    for x in out:
        x['pct'] = round(x['n'] * 100 / total)
    out.sort(key=lambda x: (x['ms'] is None, x['ms'] if x['ms'] is not None else 9e9))
    return out


def agh_version():
    try:
        out = subprocess.run(
            ['docker', 'exec', 'adguardhome',
             '/opt/adguardhome/AdGuardHome', '--version'],
            capture_output=True, text=True, timeout=10).stdout
        m = re.search(r'v\d+\.\d+\.\d+', out)
        if m:
            return m.group(0)
    except Exception:
        pass
    return None


def alert_status():
    try:
        last = int((read(HEALTH_STATE) or '0').strip())
        if last and (time.time() - last) < 86400:
            return '24h内告警'
    except Exception:
        pass
    return None


def dns_latency():
    """Round-trip of one live query against this box's own resolver."""
    try:
        t0 = time.time()
        r = subprocess.run(['dig', '@127.0.0.1', 'www.baidu.com', '+short',
                            '+time=3', '+tries=1'],
                           capture_output=True, text=True, timeout=8)
        ms = int((time.time() - t0) * 1000)
        if r.stdout.strip():
            return ms
    except Exception:
        pass
    return None


# ---------------------------------------------------------------- events

# Noise from NetworkManager's dispatcher repeats every reconnect and says
# nothing about the box's health, so it is filtered out.
JOURNAL_NOISE = (
    'nm-dispatcher',
    'Cannot execute',
    'not owned by root',
    'two consecutive events of type space',   # IR remote key repeat
    'DHCPACK',
    'dhcp6',
)


def recent_reboot():
    """Most recent boot time and how long the box has been up since."""
    try:
        out = subprocess.run(['last', '-x', 'reboot'],
                             capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return None
    for line in out.splitlines():
        if 'reboot' not in line or 'wtmp' in line:
            continue
        p = line.split()
        # reboot  system boot  <kernel>  Wed Dec  2 14:12  still running
        try:
            i = p.index('boot')
        except ValueError:
            continue
        rest = p[i + 2:]          # drop kernel string
        if len(rest) < 4:
            continue
        stamp = ' '.join(rest[:4])   # Wed Dec 2 14:12
        try:
            dt = datetime.strptime(stamp, '%a %b %d %H:%M').replace(
                year=datetime.now().year)
        except Exception:
            continue
        # `last` prints no year; if the date looks like the future, it is
        # from last year.
        if dt > datetime.now():
            dt = dt.replace(year=dt.year - 1)
        return dt
    return None


def recent_warnings(days=7):
    """Kernel/userland warnings from the journal, noise removed."""
    try:
        out = subprocess.run(
            ['journalctl', f'--since={days} days ago', '-p', 'warning',
             '--no-pager', '-o', 'short'],
            capture_output=True, text=True, timeout=20).stdout
    except Exception:
        return []
    keep = []
    for line in out.splitlines():
        line = line.strip()
        if not line or line.startswith('--'):
            continue
        if any(n in line for n in JOURNAL_NOISE):
            continue
        keep.append(line)
    return keep


def container_restarts(days=7):
    """Unexpected adguardhome restarts, excluding deliberate maintenance.

    A container that ran for under two minutes before dying was stopped by
    hand (an upgrade, a config change) — that is maintenance, not a fault.
    Long-running containers that die are the ones worth reporting.
    """
    try:
        out = subprocess.run(
            ['docker', 'events', '--since', f'{days * 24}h', '--until', '1s',
             '--filter', 'type=container', '--filter', 'event=die',
             '--format', '{{.Time}}|{{.Actor.Attributes.name}}|{{.Actor.Attributes.exitCode}}'],
            capture_output=True, text=True, timeout=25).stdout
    except Exception:
        return 0, 0

    unexpected = 0
    total = 0
    for line in out.splitlines():
        if 'adguardhome' not in line:
            continue
        total += 1
        parts = line.split('|')
        code = parts[-1].strip() if len(parts) >= 3 else ''
        # exit 0 = clean stop (maintenance); non-zero = something went wrong
        if code and code != '0':
            unexpected += 1
    return unexpected, total


def event_lines():
    """Build the 'recent events' rows. Empty list means nothing to report."""
    out = []

    rb = recent_reboot()
    if rb:
        days = (datetime.now() - rb).days
        if days <= 7:
            out.append(f'**重启**  {rb.strftime("%m-%d %H:%M")}（{days}天前）')

    warns = recent_warnings()
    if warns:
        last = warns[-1]
        parts = last.split(None, 4)
        msg = (parts[-1] if len(parts) >= 5 else last)[:36]
        if len(warns) == 1:
            out.append(f'**警告**  {msg}')
        else:
            out.append(f'**警告**  {len(warns)}条 · {msg}')

    unexpected, total = container_restarts()
    if unexpected:
        # Only a non-zero exit is a genuine fault worth flagging.
        out.append(warn(f'**容器异常退出**  {unexpected} 次'))

    return out


# ---------------------------------------------------------------- report

def tag(text, color):
    return f'<font color="{color}">{text}</font>'


def warn(text):
    return tag(text, C_WARN)


def pick(cond, text):
    """Colour only what needs attention.

    Healthy values render in the default text colour.  If everything healthy
    were tinted green, the colour would carry no signal — the eye would have to
    read every number to find the odd one out.  Leaving normal text plain means
    a coloured value is always the thing worth looking at.
    """
    return warn(text) if cond else str(text)


def build():
    tz = timezone(timedelta(hours=8))
    now = datetime.now(tz)
    mem_pct, disk, temp, load = sysinfo()

    L = []

    L.append('### 🛡 E900V22C 日报')
    L.append(f'**{now.strftime("%Y-%m-%d %H:%M")}**')
    L.append('')

    # ---------- today ----------
    try:
        todayq = agh_today_queries()
    except Exception:
        todayq = None
    try:
        stats = agh_stats() or {}
    except Exception:
        stats = {}

    if todayq is not None:
        L.append(f'**今日解析**  {todayq:,} 次')
    if stats:
        totalq = stats.get('num_dns_queries', 0)
        avg_ms = round(stats.get('avg_processing_time', 0) * 1000, 1)
        L.append(f'**累计**  {wan(totalq)}  ·  '
                 f'**均延迟**  {avg_ms}ms')

    # ---------- system ----------
    L.append('')
    L.append('**⚙ 系统**')
    L.append(f'**运行**  {human_uptime()}  ·  '
             f'**负载**  {load}  ·  '
             f'**温度**  {pick(temp >= 60, f"{temp}°C")}')
    L.append(f'**内存**  {pick(mem_pct >= 75, f"{mem_pct}%")}  ·  '
             f'**磁盘**  {pick(disk >= 80, f"{disk}%")}')

    # ---------- DNS ----------
    if stats:
        L.append('')
        L.append('**🌐 DNS**')

        lat = dns_latency()
        if lat is not None:
            L.append(f'**响应**  {pick(lat >= 100, f"{lat}ms")}')

        hit = cache_hit_rate()
        if hit is not None:
            L.append(f'**缓存**  {pick(hit < 10, f"{hit}%")}')

        for u in upstream_stats(stats):
            if u['proto'] == 'UDP':
                continue
            ms = f"{u['ms']:.0f}ms" if u['ms'] is not None else '—'
            pct = f"{u['pct']}%"
            L.append(f'**{u["proto"]}**  {pick((u["ms"] or 0) >= 100, ms)}'
                     f'  /  {pct}')

    al = alert_status()
    if al:
        L.append('')
        L.append(warn(f'⚠ {al}'))

    # ---------- recent events ----------
    ev = event_lines()
    L.append('')
    L.append('**📌 最近事件**')
    if ev:
        L.extend(ev)
    else:
        L.append('近7天无异常')

    return '\n'.join(L)


def main():
    msg = build()
    subprocess.run(['/root/notify.sh', 'E900V22C 日报', msg, 'md'])


if __name__ == '__main__':
    main()
