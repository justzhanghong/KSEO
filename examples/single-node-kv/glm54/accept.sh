#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
export PYTHONPATH="$PWD/src"
exec 9>accept.lock
flock -n 9 || exit 73
stage() {
    date -Is
    echo "run $*"
    bench/bin/python -u "$@"
}
while [[ -r /proc/$(cat formal.pid)/stat ]]; do
    test "$(awk '{print $3}' /proc/$(cat formal.pid)/stat)" = Z && break
    sleep 30
done
test -s results/slo-104/summary.json
test -s results/slo-140/summary.json
stage audit.py
stage stability.py decode
stage -c "from campaign import observe;from pathlib import Path;p=Path('replay-initial');p.mkdir(exist_ok=True);observe(p,'warm-state')"
bash soak.sh
stage campaign.py agentx-smoke
stage campaign.py agentx
stage fixed.py cache
stage fixed.py matrix
stage audit.py
date -Is
