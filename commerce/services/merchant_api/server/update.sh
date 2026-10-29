#!/usr/bin/env bash
# Bring the school server up to date from a git bundle dropped at ~/oioo/oioo.bundle (the repo is
# private, so the laptop ships the branch as a bundle instead of the server pulling from GitLab).
# Laptop side: git bundle create oioo.bundle commerce/a/rehearsal, scp it to ~/oioo/, then run this.
# Pulls the branch, installs any changed packages, keeps the data (orders/features) and restarts.
# Pass --fresh-data to rebuild the six stores' demo data as well.
set -euo pipefail
main() {  # read the whole script before running: the cp below replaces this very file
ROOT=~/oioo
export PATH="$HOME/.local/bin:$PATH" PYTHONUTF8=1 PYTHONIOENCODING=utf-8
cd "$ROOT/app"
# fetch + reset, not pull: the server never edits the checkout, and a rewritten branch (the
# 2026-10-18 history clean-up for the policy gate) must not be merged into its old self
git fetch -q "$ROOT/oioo.bundle" commerce/a/rehearsal
git reset -q --hard FETCH_HEAD
echo "code: $(git log --oneline -1)"
uv pip install -q --index-strategy unsafe-best-match --python "$ROOT/venv/bin/python" -r commerce/requirements-lock.txt
cp commerce/services/merchant_api/server/run.sh commerce/services/merchant_api/server/update.sh commerce/services/merchant_api/server/watchdog.sh "$ROOT/" && chmod +x "$ROOT"/run.sh "$ROOT"/update.sh "$ROOT"/watchdog.sh
if [ "${1:-}" = "--fresh-data" ]; then
  for w in stores gateway; do tmux kill-window -t "oioo:$w" 2>/dev/null || true; done  # the tunnel window stays: same public address
  sleep 1
  for n in 1 2 3 4 5 6; do
    rm -f commerce/deploy/var/merchant_$n/orders.sqlite* commerce/deploy/var/merchant_$n/features.sqlite* commerce/deploy/var/merchant_$n/media/menu-*.jpg \
      commerce/deploy/var/merchant_$n/media/logo.svg  # the store's mark is copied again for its (new) key
  done
  "$ROOT/venv/bin/python" -m commerce.services.merchant_api.restaurant_dataset --stores 6 --now today | tail -6
fi
exec "$ROOT/run.sh"
}
main "$@"
