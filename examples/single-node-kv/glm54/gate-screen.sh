#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
limit=$1
name=gate$limit
test ! -e max-inflight
test ! -e results/$name
curl -fsS http://127.0.0.1:18080/metrics >"$name-pre.prom"
! grep -E '^vllm:num_requests_(running|waiting)\{.*\} [1-9]' "$name-pre.prom" || exit 75
echo "$limit" >max-inflight.tmp
mv max-inflight.tmp max-inflight
cp max-inflight "$name-limit"
trap 'rm -f max-inflight' EXIT
date -Is
bench/bin/python fixed.py "$name" 140 "${2:-180}"
curl -fsS http://127.0.0.1:18080/metrics >"$name-after.prom"
bench/bin/python audit.py > "$name-audit.log"
date -Is
