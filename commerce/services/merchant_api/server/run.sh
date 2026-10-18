#!/usr/bin/env bash
# Start (or restart) the six demo stores and the one-address gateway on the school server, inside a
# tmux session named "oioo" so they outlive the SSH login. Layout: ~/oioo/app (the repo checkout),
# ~/oioo/venv (Python 3.12 + commerce/requirements-lock.txt), ~/oioo/env (MERCHANT_SECRET=...).
#   ~/oioo/run.sh            restart everything
#   tmux attach -t oioo      watch the logs (Ctrl+B D to leave)
set -euo pipefail
ROOT=~/oioo
cd "$ROOT/app"
set -a; . "$ROOT/env"; set +a
# the tunnel makes this address public: no access code, no start (B review on !49, fail closed)
: "${GATEWAY_ACCESS_CODE:?GATEWAY_ACCESS_CODE must be set in ~/oioo/env}"
export PYTHONUTF8=1 PYTHONIOENCODING=utf-8
PY="$ROOT/venv/bin/python"

# The tunnel window is left alone (restarting it would change the public address); stores and
# gateway are replaced. A missing session (first start, after a reboot) is created tunnel first.
# --no-autoupdate: on Linux cloudflared updates itself and then exits, which took the demo down on
# 2026-10-16; the loop brings a tunnel back if it ever stops (the address then changes, see tunnel.log)
TUNNEL="while true; do $HOME/bin/cloudflared tunnel --no-autoupdate --url http://127.0.0.1:8100 2>&1 | tee -a $ROOT/tunnel.log; sleep 5; done"
if ! tmux has-session -t oioo 2>/dev/null; then
  rm -f "$ROOT/tunnel.log"
  tmux new-session -d -s oioo -n tunnel "$TUNNEL"
fi
for w in stores gateway; do tmux kill-window -t "oioo:$w" 2>/dev/null || true; done
sleep 1
# a tmux window runs in the tmux server's environment, not this script's: each window loads the
# env file itself (MERCHANT_SECRET, GATEWAY_ACCESS_CODE), so no secret shows up in a command line
ENV_LOAD="set -a; . $ROOT/env; set +a"
tmux new-window -t oioo -n stores "$ENV_LOAD; cd $ROOT/app && $PY -m commerce.services.merchant_api.serve_demo --merchants 6 2>&1 | tee $ROOT/stores.log"
tmux new-window -t oioo -n gateway "$ENV_LOAD; cd $ROOT/app && $PY -m commerce.services.merchant_api.gateway --port 8100 --require-access-code 2>&1 | tee $ROOT/gateway.log"
if ! tmux list-windows -t oioo -F '#W' | grep -qx tunnel; then
  rm -f "$ROOT/tunnel.log"
  tmux new-window -t oioo -n tunnel "$TUNNEL"
fi

for i in $(seq 1 60); do
  up=0
  for p in 8101 8102 8103 8104 8105 8106; do
    curl -s -m 2 -o /dev/null http://127.0.0.1:$p/healthz && up=$((up + 1))
  done
  if [ "$up" -eq 6 ]; then
    echo "stores up (${i}x3s), gateway http://127.0.0.1:8100/"
    for j in $(seq 1 15); do
      url=$(grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' "$ROOT/tunnel.log" 2>/dev/null | tail -1)
      [ -n "$url" ] && break
      sleep 2
    done
    echo "public address: ${url:-not up yet, see $ROOT/tunnel.log}"
    exit 0
  fi
  sleep 3
done
echo "stores did not all come up; see $ROOT/stores.log" >&2
exit 1
