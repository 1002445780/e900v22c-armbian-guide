#!/usr/bin/env python3
# E900V22C enhanced daily report (runs 21:30 via /etc/cron.d/box-notify)
import json, os, subprocess, time, urllib.request, http.cookiejar
from datetime import datetime

CONF = '/root/notify.conf'
STATE = '/var/tmp/agh-daily.state'

def conf_get(key, default=''):
    try:
        for line in open(CONF):
            line = line.strip()
            if line.startswith(key + '='):
                return line.split('=', 1)[1].strip()
    except Exception:
        pass
    return default

def read(path, default=None):
    try:
        return open(path).read()
    except Exception:
        return default

def human_uptime():
    s = float((read('/proc/uptime') or '0').split()[0])
    d, h = int(s // 86400), int(s % 86400 // 3600)
    m = int(s % 3600 // 60)
    return f'{d}天{h}小时' if d else f'{h}小时{m}分'

def sysinfo():
    mb = {}
    for line in (read('/proc/meminfo') or '').splitlines():
        parts = line.split()
        if len(parts) >= 2:
            mb[parts[0].rstrip(':')] = int(parts[1])
    total = mb.get('MemTotal', 0) // 1024
    avail = mb.get('MemAvailable', 0) // 1024
    used = total - avail
    mem = f'{used}/{total}MB({used * 100 // max(total,1)}%)'
    st = os.statvfs('/')
    disk = f'{(st.f_blocks - st.f_bfree) * 100 // max(st.f_blocks,1)}%'
    temp = 0
    raw = read('/sys/class/thermal/thermal_zone0/temp')
    if raw:
        temp = int(int(raw.strip()) / 1000)
    load = ' '.join((read('/proc/loadavg') or '0 0 0').split()[:1])
    return mem, disk, temp, load

def net_delta():
    rx = tx = 0
    for line in (read('/proc/net/dev') or '').splitlines():
        if 'eth0' in line:
            parts = line.split(':')[1].split()
            rx, tx = int(parts[0]), int(parts[8])
    prev = {}
    txt = read(STATE) or ''
    for line in txt.splitlines():
        if '=' in line:
            k, v = line.split('=', 1)
            prev[k.strip()] = v.strip()
    out = ''
    try:
        if 'rx' in prev and prev['rx']:
            out = f"24h流量 ↓{(rx - int(prev['rx'])) // 1048576}MB ↑{(tx - int(prev['tx'])) // 1048576}MB"
    except Exception:
        pass
    try:
        with open(STATE, 'w') as f:
            f.write(f'rx={rx}\ntx={tx}\n')
    except Exception:
        pass
    return out

def agh_stats():
    user, pwd = conf_get('AGH_USER'), conf_get('AGH_PASS')
    cj = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    login = json.dumps({'name': user, 'password': pwd}).encode()
    op.open(urllib.request.Request('http://127.0.0.1:80/control/login', data=login,
            headers={'Content-Type': 'application/json'}), timeout=8).read()
    return json.load(op.open('http://127.0.0.1:80/control/stats', timeout=8))

def fmt_top(lst, n=3, with_count=False, cut=26):
    items = []
    for d in (lst or [])[:n]:
        for k, v in d.items():
            k = k if len(k) <= cut else k[:cut - 1] + '…'
            items.append(f'{k}({v})' if with_count else k)
    return '、'.join(items)

def agh_version():
    try:
        out = subprocess.run(['docker', 'exec', 'adguardhome', '/opt/adguardhome/AdGuardHome', '--version'],
                             capture_output=True, text=True, timeout=10).stdout
        for tok in out.split():
            if tok.startswith('v'):
                return tok
    except Exception:
        pass
    return '?'

def tailscale_online():
    try:
        out = subprocess.run(['tailscale', 'status'], capture_output=True, text=True, timeout=10).stdout
        lines = [l for l in out.splitlines() if l.strip()]
        return sum(1 for l in lines[1:] if 'offline' not in l)
    except Exception:
        return 0

def main():
    date = datetime.now().strftime('%Y-%m-%d')
    mem, disk, temp, load = sysinfo()
    net = net_delta()
    try:
        s = agh_stats()
    except Exception as e:
        s = {}
    qd = s.get('dns_queries') or []
    bf = s.get('blocked_filtering') or []
    tq, tb = (qd[-1] if qd else 0), (bf[-1] if bf else 0)
    yq, yb = (qd[-2] if len(qd) > 1 else 0), (bf[-2] if len(bf) > 1 else 0)
    rate = f'{tb * 100 // tq}%' if tq else '0%'
    totalq, totalb = s.get('num_dns_queries', 0), s.get('num_blocked_filtering', 0)
    trate = f'{totalb * 100 // totalq}%' if totalq else '0%'
    rates = ' '.join(str(round(b * 100 / q)) if q else '0'
                     for q, b in list(zip(qd, bf))[-7:])

    lines = []
    lines.append(f'【日报】E900V22C · {date}')
    lines.append('')
    sysline = f'🖥 运行{human_uptime()} · 温度{temp}°C · 负载{load}'
    lines.append(sysline)
    resline = f'💾 内存{mem} · 磁盘{disk}' + (f' · {net}' if net else '')
    lines.append(resline)
    lines.append('')
    if s:
        lines.append(f'🛡 AdGuard 今日: 查询 {tq:,} · 拦截 {tb:,} ({rate})')
        lines.append(f'   昨日: 查询 {yq:,} · 拦截 {yb:,}')
        lines.append(f'   累计: {totalq:,} 查询 / {totalb:,} 拦截 ({trate})')
        td = fmt_top(s.get('top_queried_domains'))
        if td:
            lines.append(f'   热门域名: {td}')
        tbl = fmt_top(s.get('top_blocked_domains'))
        if tbl:
            lines.append(f'   拦截TOP: {tbl}')
        tc = fmt_top(s.get('top_clients'), with_count=True, cut=40)
        if tc:
            lines.append(f'   活跃设备: {tc}')
        if rates:
            lines.append(f'   近7日拦截率: {rates}')
        lines.append('')
    lines.append(f"🛠 AGH {agh_version()} · Tailscale {tailscale_online()}台在线")

    msg = '\n'.join(lines)
    subprocess.run(['/root/notify.sh', f'[日报] 盒子状态摘要 {date}', msg])

if __name__ == '__main__':
    main()
