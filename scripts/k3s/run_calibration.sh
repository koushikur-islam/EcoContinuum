#!/usr/bin/env bash
# Run the same short arrival trace against both site-local clusters and retain
# request results plus the matching Prometheus energy-counter window.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=/dev/null
source "$REPO_ROOT/deploy/k3s/topology.env"

RUN_ID="${1:-$(date -u +%Y%m%dT%H%M%SZ)}"
OUTPUT="$REPO_ROOT/runs/k3s-calibration-$RUN_ID"
TRACE="$OUTPUT/inputs/poisson.jsonl"
mkdir -p "$OUTPUT/inputs" "$OUTPUT/raw" "$OUTPUT/logs" "$OUTPUT/analysis"

python3 "$REPO_ROOT/scripts/generate_arrivals.py" \
    --pattern poisson \
    --duration-seconds 30 \
    --mean-rate 0.2 \
    --services 4 \
    --seed 42 \
    --output "$TRACE"

run_site() {
    local site="$1"
    local server="$2"
    local endpoint="$3"
    local remote_dir="/tmp/ecocontinuum-calibration-$RUN_ID"
    local started ended prometheus_pod

    ssh "$server" "mkdir -p '$remote_dir'"
    scp "$TRACE" "$server:$remote_dir/trace.jsonl"
    scp "$REPO_ROOT/workloads/continuum-video/loadgen/replay_trace.py" \
        "$server:$remote_dir/replay_trace.py"

    started="$(date -u +%s)"
    ssh "$server" "python3 '$remote_dir/replay_trace.py' \
        --trace '$remote_dir/trace.jsonl' \
        --endpoint '$endpoint' \
        --output '$remote_dir/requests.jsonl' \
        --max-inflight 16 \
        --clip-seconds 3 \
        --analysis-frames 12 \
        --preset veryfast" \
        > "$OUTPUT/logs/$site-loadgen.log" 2>&1
    ended="$(date -u +%s)"

    scp "$server:$remote_dir/requests.jsonl" "$OUTPUT/raw/$site-requests.jsonl"
    prometheus_pod="$(ssh "$server" \
        "sudo k3s kubectl -n ecocontinuum-monitoring get pod -l app=prometheus -o jsonpath='{.items[0].metadata.name}'")"
    ssh "$server" "sudo k3s kubectl -n ecocontinuum-monitoring exec '$prometheus_pod' -- \
        wget -qO- 'http://127.0.0.1:9090/api/v1/query_range?query=ecocontinuum_rapl_energy_joules_total&start=$((started - 10))&end=$((ended + 10))&step=5'" \
        > "$OUTPUT/raw/$site-energy.json"
    ssh "$server" 'sudo k3s kubectl get pods -A -o wide' \
        > "$OUTPUT/logs/$site-pods.txt"
    ssh "$server" "rm -rf '$remote_dir'"
}

run_site tacc "$TACC_SERVER" "http://10.52.0.201:30080/process"
run_site uc "$UC_SERVER" "http://10.140.81.65:30080/process"

python3 "$REPO_ROOT/scripts/k3s/summarize_calibration.py" \
    --run-dir "$OUTPUT" > "$OUTPUT/analysis/summary.json"
printf '%s\n' "$OUTPUT"
