#!/usr/bin/env python3
# E900V22C daily report v5 - mobile-friendly WeCom markdown
# Runs 21:30 via /etc/cron.d/box-notify
# v5: adds cache-hit-rate estimate (timing-based) to DNS section
import json, os, subprocess, time, urllib.request, http.cookiejar
from datetime import datetime

CONF = '/root/notify.conf'
STATE = '/var/tmp/agh-daily.state'      # last-run interface counters (rx=, tx=)
NET_HIST = '/var/tmp/net-daily.state'   # one line per day: YYYY-MM-DD rx_mb tx_mb
HEALTH_STATE = '/var/tmp/box-health.state'
QUERYLOG = '/opt/adguardhome/work/data/querylog.json'
CACHE_SAMPLE = 30000                    # records sampled for cache-hit estimate

VENDOR_MAP = [
    ('weixin.qq.com', '微信'), ('wechat', '微信'),
    ('weixin', '微信'), ('qq.com', '腾讯'), ('gtimg', '腾讯'), ('qpic', '腾讯'),
    ('tencent', '腾讯'), ('myapp', '腾讯'),
    ('baidu', '百度'), ('bdstatic', '百度'),
    ('aliyun', '阿里'), ('alibaba', '阿里'), ('alicdn', '阿里'),
    ('taobao', '阿里'), ('tmall', '阿里'), ('alipay', '阿里'),
    ('hicloud', '华为'), ('huawei', '华为'), ('dbankcloud', '华为'),
    ('xiaomi', '小米'), ('miui', '小米'), ('mi.com', '小米'),
    ('heytap', 'OPPO'), ('oppo', 'OPPO'), ('coloros', 'OPPO'),
    ('vivo', 'vivo'), ('iqoo', 'vivo'),
    ('meizu', '魅族'), ('flyme', '魅族'),
    ('apple', '苹果'), ('icloud', '苹果'), ('mzstatic', '苹果'),
    ('googleapis', '谷歌'), ('gstatic', '谷歌'), ('google.com', '谷歌'),
    ('youtube', '谷歌'), ('crashlytics', '谷歌'),
    ('facebook', 'Meta'), ('fbcdn', 'Meta'), ('instagram', 'Meta'), ('whatsapp', 'Meta'),
    ('microsoft', '微软'), ('msn.com', '微软'), ('bing', '微软'),
    ('office', '微软'), ('live.com', '微软'), ('windowsupdate', '微软'),
    ('netflix', 'Netflix'), ('cloudflare', 'Cloudflare'), ('akamai', 'CDN'),
    ('jd.com', '京东'), ('360buyimg', '京东'),
    ('pdd', '拼多多'), ('yangkeduo', '拼多多'),
    ('bilibili', 'B站'), ('hdslb', 'B站'),
    ('douyin', '字节'), ('byteimg', '字节'), ('snssdk', '字节'), ('bytedance', '字节'),
    ('kuaishou', '快手'), ('gifshow', '快手'),
    ('zhihu', '知乎'), ('weibo', '新浪'), ('sina', '新浪'),
    ('netease', '网易'), ('163.com', '网易'),
    ('umeng', '友盟'), ('bugly', '腾讯'),
]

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

def fmt_mb(mb):
    mb = int(mb)
    if mb >= 1024:
        return f'{mb / 1024:.1f}G'
    return f'{mb}M'

def human_uptime():
    s = float((read('/proc/uptime') or '0').split()[0])
    d, h = int(s // 86400), int(s % 86400 // 3600)
    return f'{d}天{h}h' if d else f'{h}小时'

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

def net_section():
    rx = tx = 0
    for line in read('/proc/net/dev').splitlines():
        if 'eth0' in line:
            p = line.split(':')[1].split()
            rx, tx = int(p[0]), int(p[8])

    prev = {}
    for line in read(STATE).splitlines():
        if '=' in line:
            k, v = line.split('=', 1)
            prev[k.strip()] = v.strip()

    delta = None
    try:
        if prev.get('rx'):
            delta = ((rx - int(prev['rx'])) // 1048576, (tx - int(prev['tx'])) // 1048576)
    except Exception:
        pass
    try:
        open(STATE, 'w').write(f'rx={rx}\ntx={tx}\n')
    except Exception:
        pass

    hist = []
    for line in read(NET_HIST).splitlines():
        parts = line.split()
        if len(parts) == 3:
            try:
                hist.append((parts[0], int(parts[1]), int(parts[2])))
            except Exception:
                pass
    today = datetime.now().strftime('%Y-%m-%d')
    if delta:
        hist = [h for h in hist if h[0] != today]
        hist.append((today, delta[0], delta[1]))
    hist = hist[-7:]
    try:
        open(NET_HIST, 'w').write('\n'.join(f'{d} {r} {t}' for d, r, t in hist) + '\n')
    except Exception:
        pass

    lines = []
    if delta:
        lines.append(f'近24h ↓{fmt_mb(delta[0])} ↑{fmt_mb(delta[1])}')
    if hist:
        wrx = sum(h[1] for h in hist)
        wtx = sum(h[2] for h in hist)
        days = len(hist)
        lines.append(f'近{days}日 ↓{fmt_mb(wrx)} ↑{fmt_mb(wtx)}')
        if days >= 2:
            lines.append(f'日均 ↓{fmt_mb(wrx // days)} ↑{fmt_mb(wtx // days)}')
    return lines

def agh_stats():
    cj = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    login = json.dumps({'name': conf_get('AGH_USER'), 'password': conf_get('AGH_PASS')}).encode()
    op.open(urllib.request.Request('http://127.0.0.1:80/control/login', data=login,
            headers={'Content-Type': 'application/json'}), timeout=8).read()
    return json.load(op.open('http://127.0.0.1:80/control/stats', timeout=8))

def cache_hit_rate():
    """Estimate cache-hit ratio from timing: answers <5ms are served from cache."""
    try:
        buf = []
        with open(QUERYLOG) as f:
            for line in f:
                buf.append(line)
                if len(buf) > CACHE_SAMPLE:
                    buf.pop(0)
        total = hits = 0
        for line in buf:
            try:
                r = json.loads(line)
            except Exception:
                continue
            e = r.get('Elapsed')
            if e is None:
                continue
            total += 1
            if e / 1e6 < 5:
                hits += 1
        if total:
            return f'{hits * 100 // total}%'
    except Exception:
        pass
    return None

def brand(domain):
    d = domain.lower()
    for key, name in VENDOR_MAP:
        if key in d:
            return name
    return '其他'

def brands_of(lst, n=4):
    seen = []
    for d in (lst or [])[:12]:
        for k in d:
            b = brand(k)
            if b not in seen:
                seen.append(b)
        if len(seen) >= n:
            break
    return ' · '.join(seen[:n]) if seen else '暂无'

def upstream_line(s):
    items = s.get('top_upstreams_responses') or []
    total = sum(list(d.values())[0] for d in items) or 1
    parts = []
    for d in items[:3]:
        key, cnt = list(d.items())[0]
        pct = round(cnt * 100 / total)
        if pct < 1:
            continue
        label = key.split('://')[0] if '://' in key else 'IP'
        parts.append(f'{label} {pct}%')
    avg = s.get('avg_processing_time') or 0
    if avg:
        parts.append(f'平均{round(avg * 1000)}ms')
    return ' · '.join(parts)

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

def alert_status():
    try:
        last = int((read(HEALTH_STATE) or '0').strip())
        if last and (time.time() - last) < 86400:
            return '⚠️ 24h内有告警'
    except Exception:
        pass
    return '✅ 无异常告警'

def wan(n):
    n = int(n)
    return f'{n / 10000:.1f}万' if n >= 10000 else str(n)

def main():
    now = datetime.now()
    date = now.strftime('%m月%d日')
    mem_pct, disk, temp, load = sysinfo()

    L = []
    L.append('## 📊 E900V22C 日报')
    L.append(f'<font color="comment">{date} · {now.strftime("%H:%M")}</font>')
    L.append('**🖥 系统**')
    L.append(f'运行{human_uptime()} · 温度{temp}°C · 负载{load}')
    L.append(f'内存{mem_pct}% · 磁盘{disk}%')

    net_lines = net_section()
    if net_lines:
        L.append('**📶 网络流量**')
        L.extend(net_lines)

    try:
        s = agh_stats()
    except Exception:
        s = {}
    if s:
        qd = s.get('dns_queries') or []
        tq = qd[-1] if qd else 0
        totalq = s.get('num_dns_queries', 0)
        L.append('**🌐 DNS 查询**')
        L.append(f'今日 {tq:,} 次 · 累计 {wan(totalq)}')
        tv = brands_of(s.get('top_queried_domains'))
        if tv:
            L.append(f'热门厂商: {tv}')
        hit = cache_hit_rate()
        if hit:
            L.append(f'缓存命中率 ≈ {hit}（估算）')
        up = upstream_line(s)
        if up:
            L.append('**🔗 上游线路**')
            L.append(up)

    L.append('**🛠 服务健康**')
    L.append(f'AGH {agh_version()} · {alert_status()}')
    L.append(f'Tailscale {tailscale_online()} 台在线')

    msg = '\n'.join(L)
    subprocess.run(['/root/notify.sh', 'E900V22C 日报', msg, 'md'])

if __name__ == '__main__':
    main()