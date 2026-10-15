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
export PYTHONUTF8=1 PYTHONIOENCODING=utf-8
PY="$ROOT/venv/bin/python"

tmux kill-session -t oioo 2>/dev/null || true
sleep 1
tmux new-session -d -s oioo -n stores "cd $ROOT/app && $PY -m commerce.services.merchant_api.serve_demo --merchants 6 2>&1 | tee $ROOT/stores.log"
tmux new-window -t oioo -n gateway "cd $ROOT/app && $PY -m commerce.services.merchant_api.gateway --port 8100 2>&1 | tee $ROOT/gateway.log"

for i in $(seq 1 60); do
  up=0
  for p in 8101 8102 8103 8104 8105 8106; do
    curl -s -m 2 -o /dev/null http://127.0.0.1:$p/healthz && up=$((up + 1))
  done
  if [ "$up" -eq 6 ]; then
    echo "stores up (${i}x3s), gateway http://127.0.0.1:8100/"
    exit 0
  fi
  sleep 3
done
echo "stores did not all come up; see $ROOT/stores.log" >&2
exit 1
