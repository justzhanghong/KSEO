#!/usr/bin/env bash
set -euo pipefail

base=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
run=${1:?需指定候选日志根目录}
test "$run" = "$(cat "$base/deployment/current-candidate")"
case "$run" in "$base/runs/"*) ;; *) exit 64 ;; esac
stage="$run/api-baseline"
mkdir "$stage"
exec > "$stage/watch.log" 2>&1

compose() { docker compose --project-directory "$run" -f "$run/compose.json" "$@"; }
readiness() {
    { test -s "$run/pool/resize-2048/provider-ready.json" || test -s "$run/pool/state/provider.ready.json"; } &&
    curl --fail -sS --max-time 4 http://127.0.0.1:19181/health >"$stage/worker-a-health.json" &&
    curl --fail -sS --max-time 4 http://127.0.0.1:19183/health >"$stage/worker-b-health.json" &&
    curl --fail -sS --max-time 4 http://127.0.0.1:19182/v1/models >"$stage/models.json" &&
    python3 - "$stage" <<'PYREADY'
import json,sys
from pathlib import Path
d=Path(sys.argv[1])
name="deepseek-ai/DeepSeek-V4.1-Flash-1214"
models=json.loads((d/"models.json").read_text())
assert name in {m["id"] for m in models["data"]}
for role in ("worker-a","worker-b"):
    health=json.loads((d/(role+"-health.json")).read_text())
    assert health["status"].lower() == "ready" and health["endpoints"]
PYREADY
}
start=$SECONDS
while ! readiness 2>/dev/null; do
    compose ps -a --format '{{.Service}} {{.State}}' |
        awk '$1 ~ /^(worker-|provider|frontend)/ && $2=="exited"{exit 1}'
    test "$((SECONDS - start))" -lt 7200
    sleep 15
done
date -Is > "$stage/api-started-at"
echo "Both real workers registered; running pinned API baseline."
for spec in 'worker-a 19181' 'worker-b 19183'; do
    role=${spec% *}
    port=${spec#* }
    curl --fail -sS --max-time 6 "http://127.0.0.1:$port/metrics" > "$stage/$role.before.prom"
    worker=$(python3 - "$stage/$role.before.prom" <<'PYID'
from collections import Counter
import re,sys
with open(sys.argv[1]) as infile:
    ids=re.findall(r'worker_id="([0-9a-f]+)"', infile.read())
print(int(Counter(ids).most_common(1)[0][0],16))
PYID
)
    printf '%s\n' "$worker" > "$stage/$role.id"
    python3 "$base/validation/api_probe.py" --worker-id "$worker" --out "$stage/$role" >"$stage/$role.log" 2>&1 &
    printf '%s\n' "$!" > "$stage/$role.pid"
done
result=0
for spec in 'worker-a 19181' 'worker-b 19183'; do
    role=${spec% *}
    port=${spec#* }
    wait "$(cat "$stage/$role.pid")" || result=1
    curl --fail -sS --max-time 5 "http://127.0.0.1:$port/metrics" > "$stage/$role.after.prom"
    cat "$stage/$role.log"
done
date -Is > "$stage/api-ended-at"
printf '%s\n' "$result" > "$stage/api-exit"
exit "$result"
