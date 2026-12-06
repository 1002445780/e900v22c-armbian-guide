#!/bin/sh
# usage: notify.sh "title" "content" [md]
#   default: WeCom text message
#   md:      WeCom markdown message (better mobile rendering)
TITLE="$1"; CONTENT="$2"; MODE="$3"
python3 - "$TITLE" "$CONTENT" "$MODE" <<'PYEOF'
import json, sys, urllib.request

title, content, mode = sys.argv[1], sys.argv[2], (sys.argv[3] if len(sys.argv) > 3 else '')
conf = {}
for line in open('/root/notify.conf'):
    line = line.strip()
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        conf[k.strip()] = v.strip()

wurl = conf.get('WEBHOOK_URL', '')
if not wurl:
    print('WEBHOOK_URL empty, not sent')
    sys.exit(0)

if mode == 'md':
    payload = {'msgtype': 'markdown', 'markdown': {'content': content}}
else:
    payload = {'msgtype': 'text', 'text': {'content': title + '\n' + content}}

data = json.dumps(payload).encode()
req = urllib.request.Request(wurl, data=data, headers={'Content-Type': 'application/json'})
try:
    resp = urllib.request.urlopen(req, timeout=10).read().decode()
    print('webhook resp:', resp[:150])
except Exception as e:
    print('webhook failed:', e)
PYEOF
