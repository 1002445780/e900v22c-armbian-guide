#!/bin/sh
# E900V22C health check (v2) - runs every 5 min via /etc/cron.d/box-notify
# v2 additions: unexpected-reboot detection, DNS latency, WAN-vs-DNS separation,
#               container health, NTP sync, network errors, eMMC write volume
. /root/notify.conf
STATE=/var/tmp/box-health.state
BOOT_STATE=/var/tmp/box-bootver.state
LAT_STATE=/var/tmp/box-dns-lat.state
DISK_STATE=/var/tmp/box-diskio.state
issues=''

notify() { /root/notify.sh "$1" "$2"; }
add() { issues="$issues
- $1"; }

# ---------- 0. unexpected reboot detection (run once per boot) ----------
BOOT_ID=$(cat /proc/sys/kernel/random/boot_id 2>/dev/null)
last_boot=$(cat "$BOOT_STATE" 2>/dev/null || echo "")
if [ "$BOOT_ID" != "$last_boot" ]; then
  if [ -n "$last_boot" ]; then
    # a new boot happened since last check -> was it planned?
    planned=$(journalctl -u monthly-reboot.service --since "-10 min" --no-pager 2>/dev/null | grep -c "Monthly scheduled reboot\|Started\|Starting" || echo 0)
    prev_shutdown=$(last -x shutdown 2>/dev/null | head -1 | awk '{print $5" "$6" "$7" "$8}')
    if [ "$planned" -eq 0 ]; then
      # verify: was the previous shutdown recorded as a clean shutdown?
      clean=$(journalctl -b -1 --no-pager 2>/dev/null | tail -3 | grep -c "Reached target.*Shutdown\|systemd-shutdown" || echo 0)
      notify "[提示] 盒子意外重启" "检测到一次非计划重启（上次记录：${prev_shutdown:-未知}）。服务已自动恢复，如频繁发生请检查电源/插排。"
    fi
  fi
  echo "$BOOT_ID" > "$BOOT_STATE"
fi

# ---------- 1. container running + healthy ----------
docker ps --format '{{.Names}}' 2>/dev/null | grep -qx adguardhome || add "AdGuard Home 容器未运行"
# healthcheck presence: only complain when a healthcheck exists and reports unhealthy
h=$(docker inspect adguardhome --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' 2>/dev/null)
[ "$h" = "unhealthy" ] && add "AdGuard Home 容器不健康(state=unhealthy)"

# ---------- 2. local DNS resolution + latency ----------
t0=$(date +%s%N)
if ! dig @127.0.0.1 www.baidu.com +time=3 +tries=1 +short 2>/dev/null | grep -q .; then
  add "本地 DNS 解析失败（AdGuard 53 端口异常）"
  # separation: is it the box or the WAN?
  if curl -s -o /dev/null -m 5 -w '' https://223.5.5.5/ 2>/dev/null || timeout 5 ping -c1 -W4 223.5.5.5 >/dev/null 2>&1; then
    add "  → 外网连通正常，问题在盒子 DNS 服务本身"
  else
    add "  → 外网也不通，可能是光猫/宽带故障"
  fi
else
  t1=$(date +%s%N)
  lat_ms=$(( (t1 - t0) / 1000000 ))
  prev_lat=$(cat "$LAT_STATE" 2>/dev/null || echo 0)
  # only alert on sustained slowness (>=3 consecutive slow samples) to avoid noise
  if [ "$lat_ms" -ge 200 ]; then
    slow_count=0
    [ -f "${LAT_STATE}.cnt" ] && slow_count=$(cat "${LAT_STATE}.cnt")
    slow_count=$((slow_count + 1))
    echo "$slow_count" > "${LAT_STATE}.cnt"
    [ "$slow_count" -ge 3 ] && add "DNS 解析变慢: ${lat_ms}ms（连续 ${slow_count} 次，上游线路可能异常）"
  else
    echo 0 > "${LAT_STATE}.cnt"
  fi
  echo "$lat_ms" > "$LAT_STATE"
fi

# ---------- 3. WAN reachability (independent of DNS) ----------
if ! timeout 8 ping -c 2 -W 4 223.5.5.5 >/dev/null 2>&1; then
  add "外网 ICMP 不通（223.5.5.5），检查光猫/宽带"
fi

# ---------- 4. temperature / load / disk / memory (original) ----------
tempc=0
[ -r /sys/class/thermal/thermal_zone0/temp ] && tempc=$(( $(cat /sys/class/thermal/thermal_zone0/temp) / 1000 ))
[ "$tempc" -ge "$TEMP_MAX" ] && add "CPU 温度过高: ${tempc}C"
load=$(cut -d' ' -f2 /proc/loadavg)
heavy=$(awk -v l="$load" -v m="$LOAD_MAX" 'BEGIN{print (l>m)?1:0}')
[ "$heavy" = 1 ] && add "负载过高: $load"
usep=$(df / | tail -1 | awk '{print $5}' | tr -d '%')
[ "$usep" -ge "$DISK_MAX" ] && add "根分区使用率 ${usep}%"
avail=$(free -m | awk '/^Mem/{print $7}')
[ "$avail" -le "$MEM_MIN" ] && add "可用内存仅 ${avail}MB"

# ---------- 5. NTP sync ----------
if command -v timedatectl >/dev/null 2>&1; then
  sync=$(timedatectl show -p NTPSynchronized --value 2>/dev/null)
  [ "$sync" != "yes" ] && add "系统时间未与 NTP 同步（日志时间会漂移）"
fi

# ---------- 6. hardware network errors only ----------
# Column layout after stripping "eth0:": 1 bytes, 2 packets, 3 errs, 4 drop,
# 9 tx_bytes, 10 tx_packets, 11 tx_errs, 12 tx_dropped.
# Only errs counters indicate a hardware/link fault.  dropped counts grow when
# the socket buffer fills under a query burst, which is normal for a DNS box
# and produced false alarms (2026-11-19).  Dropped is tracked but not alerted.
eth_vals=$(awk '/^[[:space:]]*eth0:/ {sub(/^[^:]*:[[:space:]]*/, ""); printf "%d %d %d %d", $3, $4, $11, $12}' /proc/net/dev 2>/dev/null)
if [ -n "$eth_vals" ]; then
  set -- $eth_vals
  rx_errs=$1; rx_drop=$2; tx_errs=$3; tx_drop=$4
  hw_err=$((rx_errs + tx_errs))
  drop_tot=$((rx_drop + tx_drop))

  prev_err=$(cat "$DISK_STATE.err" 2>/dev/null || echo "$hw_err")
  prev_drop=$(cat "${DISK_STATE}.drop" 2>/dev/null || echo "$drop_tot")

  hw_delta=$((hw_err - prev_err))
  drop_delta=$((drop_tot - prev_drop))
  # A reboot or link reset restarts the counters at zero.
  [ "$hw_delta" -lt 0 ] && hw_delta=0
  [ "$drop_delta" -lt 0 ] && drop_delta=0

  [ "$hw_delta" -ge 1 ] && add "网口硬件错误 +${hw_delta}（rx=${rx_errs} tx=${tx_errs}，需查网线/交换机）"

  echo "$hw_err" > "$DISK_STATE.err"
  echo "$drop_tot" > "${DISK_STATE}.drop"
fi

# ---------- 7. eMMC write volume (for wear tracking, sampled hourly) ----------
cur_write=$(awk '/mmcblk2 / {print $10}' /proc/diskstats 2>/dev/null)
prev_write=$(cat "$DISK_STATE.wr" 2>/dev/null || echo "$cur_write")
if [ -n "$cur_write" ] && [ -n "$prev_write" ]; then
  wr_mb=$(( (cur_write - prev_write) * 512 / 1048576 / 12 ))   # sectors->MB, /12 => 5min->1h
  echo "$wr_mb" > "$DISK_STATE.wr_rate"
fi
echo "$cur_write" > "$DISK_STATE.wr"

# ---------- report ----------
now=$(date +%s)
last=0
[ -f "$STATE" ] && last=$(cat "$STATE" 2>/dev/null || echo 0)
if [ -n "$issues" ]; then
  if [ $((now - last)) -ge 1800 ]; then
    /root/notify.sh "[告警] E900V22C 盒子异常" "检测到问题:$(printf '%b' "$issues")（检查时间 $(date '+%H:%M')）"
    echo "$now" > "$STATE"
  fi
else
  if [ "$last" != "0" ] && [ $((now - last)) -le 3600 ]; then
    /root/notify.sh "[恢复] E900V22C 盒子恢复正常" "所有检查项通过。时间 $(date '+%H:%M')"
  fi
  echo 0 > "$STATE"
fi
