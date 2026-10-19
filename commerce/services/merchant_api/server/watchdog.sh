#!/usr/bin/env bash
# Run from cron every 5 minutes: if the gateway does not answer, start everything again with run.sh
# (stores, gateway and, when its window is gone, the tunnel). Writes the public address it finds to
# ~/oioo/public_url so a changed address is easy to read.
#   */5 * * * * ~/oioo/watchdog.sh >> ~/oioo/watchdog.log 2>&1
ROOT=~/oioo
if ! curl -s -m 5 -o /dev/null http://127.0.0.1:8100/stores; then
  echo "$(date '+%F %T') gateway down, restarting"
  "$ROOT/run.sh"
fi
grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' "$ROOT/tunnel.log" 2>/dev/null | tail -1 > "$ROOT/public_url.tmp" && mv "$ROOT/public_url.tmp" "$ROOT/public_url"
