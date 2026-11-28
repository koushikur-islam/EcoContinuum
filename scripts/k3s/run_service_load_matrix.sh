#!/usr/bin/env bash
# Characterize one pinned worker per site under matched steady Poisson load.
# Request generators run outside the selected worker's energy boundary. TACC
# and NCAR use the TACC controller; UC uses its server while the workload is
# pinned to the UC agent. Internal pipeline time is the cross-site QoS metric.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=/dev/null
source "$REPO_ROOT/deploy/k3s/topology.env"

RUN_ID="${1:-$(date -u +%Y%m%dT%H%M%SZ)}"
OUTPUT="$REPO_ROOT/runs/service-characterization-$RUN_ID"
REMOTE_DIR="/tmp/ecocontinuum-characterization-$RUN_ID"
DURATION_SECONDS="${DURATION_SECONDS:-90}"
IDLE_SECONDS="${IDLE_SECONDS:-60}"
COOLDOWN_SECONDS="${COOLDOWN_SECONDS:-15}"
read -r -a RATES <<< "${RATES:-0.5 1.0 2.0 4.0}"
read -r -a SEEDS <<< "${SEEDS:-41 42 43}"

SITES=(tacc uc ncar)
SERVERS=("$TACC_SERVER" "$UC_SERVER" "$NCAR_SERVER")
WORKERS=(eco-worker-tacc eco-worker-uc-2 eco-worker-ncar)
ENDPOINTS=(
    "http://10.52.0.201:30080/process"
    "http://$UC_SERVER_IP:30080/process"
    "http://$NCAR_SERVER_PUBLIC_IP:30080/process"
)
LOAD_HOSTS=("$TACC_SERVER" "$UC_SERVER" "$TACC_SERVER")
DEPLOYMENTS=(video-analysis video-transcode video-gateway)

mkdir -p "$OUTPUT/inputs" "$OUTPUT/raw" "$OUTPUT/logs" "$OUTPUT/analysis"

prometheus_query() {
    local server="$1" query="$2" started="$3" ended="$4"
    local prometheus_pod
    prometheus_pod="$(ssh "$server" \
        "sudo k3s kubectl -n ecocontinuum-monitoring get pod -l app=prometheus -o jsonpath='{.items[0].metadata.name}'")"
    ssh "$server" "sudo k3s kubectl -n ecocontinuum-monitoring exec '$prometheus_pod' -- \
        wget -qO- 'http://127.0.0.1:9090/api/v1/query_range?query=$query&start=$((started - 10))&end=$((ended + 10))&step=5'"
}

pin_workload() {
    local server="$1" worker="$2" deployment
    for deployment in "${DEPLOYMENTS[@]}"; do
        ssh "$server" "sudo k3s kubectl -n ecocontinuum patch deployment '$deployment' --type merge -p \
            '{\"spec\":{\"template\":{\"spec\":{\"nodeSelector\":{\"kubernetes.io/hostname\":\"$worker\"}}}}}' >/dev/null"
        ssh "$server" "sudo k3s kubectl -n ecocontinuum rollout status deployment/'$deployment' --timeout=240s"
    done
}

capture_idle() {
    local started ended index site server
    started="$(date -u +%s)"
    sleep "$IDLE_SECONDS"
    ended="$(date -u +%s)"
    sleep 6
    for index in "${!SITES[@]}"; do
        site="${SITES[$index]}"
        server="${SERVERS[$index]}"
        prometheus_query "$server" ecocontinuum_rapl_energy_joules_total "$started" "$ended" \
            > "$OUTPUT/raw/$site-idle-energy.json"
        prometheus_query "$server" ecocontinuum_rapl_max_energy_range_joules "$started" "$ended" \
            > "$OUTPUT/raw/$site-rapl-ranges.json"
        printf '{"site":"%s","started_unix_seconds":%s,"ended_unix_seconds":%s}\n' \
            "$site" "$started" "$ended" > "$OUTPUT/raw/$site-idle-window.json"
    done
}

run_case() {
    local rate="$1" seed="$2" tag name trace started ended index site server endpoint load_host pid
    local failed=0
    local -a pids=()
    tag="${rate//./p}"
    name="poisson-rate-$tag-seed-$seed"
    trace="$OUTPUT/inputs/$name.jsonl"

    python3 "$REPO_ROOT/scripts/generate_arrivals.py" \
        --pattern poisson --duration-seconds "$DURATION_SECONDS" --mean-rate "$rate" \
        --services 1 --seed "$seed" --output "$trace" \
        > "$OUTPUT/logs/$name-trace.log"
    scp "$trace" "$TACC_SERVER:$REMOTE_DIR/$name.jsonl"
    scp "$trace" "$UC_SERVER:$REMOTE_DIR/$name.jsonl"

    started="$(date -u +%s)"
    for index in "${!SITES[@]}"; do
        site="${SITES[$index]}"
        endpoint="${ENDPOINTS[$index]}"
        load_host="${LOAD_HOSTS[$index]}"
        ssh "$load_host" "python3 '$REMOTE_DIR/replay_trace.py' \
            --trace '$REMOTE_DIR/$name.jsonl' --endpoint '$endpoint' \
            --output '$REMOTE_DIR/$site-$name-requests.jsonl' --max-inflight 128 \
            --timeout-seconds 120 --clip-seconds 3 --analysis-frames 12 --preset veryfast" \
            > "$OUTPUT/logs/$site-$name-loadgen.log" 2>&1 &
        pids+=("$!")
    done
    for pid in "${pids[@]}"; do
        if ! wait "$pid"; then
            failed=1
        fi
    done
    ended="$(date -u +%s)"
    if [[ "$failed" -ne 0 ]]; then
        printf 'A load generator failed for %s; retaining logs and stopping.\n' "$name" >&2
        return 1
    fi
    sleep 6

    for index in "${!SITES[@]}"; do
        site="${SITES[$index]}"
        server="${SERVERS[$index]}"
        load_host="${LOAD_HOSTS[$index]}"
        scp "$load_host:$REMOTE_DIR/$site-$name-requests.jsonl" \
            "$OUTPUT/raw/$site-$name-requests.jsonl"
        prometheus_query "$server" ecocontinuum_rapl_energy_joules_total "$started" "$ended" \
            > "$OUTPUT/raw/$site-$name-energy.json"
        printf '{"site":"%s","pattern":"poisson","rate_per_second":%s,"seed":%s,"started_unix_seconds":%s,"ended_unix_seconds":%s}\n' \
            "$site" "$rate" "$seed" "$started" "$ended" \
            > "$OUTPUT/raw/$site-$name-window.json"
    done
    sleep "$COOLDOWN_SECONDS"
}

for index in "${!SITES[@]}"; do
    pin_workload "${SERVERS[$index]}" "${WORKERS[$index]}"
done

ssh "$TACC_SERVER" "rm -rf '$REMOTE_DIR' && mkdir -p '$REMOTE_DIR'"
ssh "$UC_SERVER" "rm -rf '$REMOTE_DIR' && mkdir -p '$REMOTE_DIR'"
scp "$REPO_ROOT/workloads/continuum-video/loadgen/replay_trace.py" \
    "$TACC_SERVER:$REMOTE_DIR/replay_trace.py"
scp "$REPO_ROOT/workloads/continuum-video/loadgen/replay_trace.py" \
    "$UC_SERVER:$REMOTE_DIR/replay_trace.py"

# Warm all three application paths before establishing the loaded-idle baseline.
for index in "${!SITES[@]}"; do
    ssh "${LOAD_HOSTS[$index]}" "curl --fail --silent --show-error --max-time 120 -X POST '${ENDPOINTS[$index]}' \
        -H 'Content-Type: application/json' \
        -d '{\"request_id\":\"warm-$RUN_ID\",\"clip_seconds\":3,\"analysis_frames\":12,\"preset\":\"veryfast\"}' >/dev/null"
done
sleep 15
capture_idle

# Interleave offered rates across seeds to reduce monotonic time bias.
for seed in "${SEEDS[@]}"; do
    if (( seed % 2 == 0 )); then
        for ((index=${#RATES[@]}-1; index>=0; index--)); do
            run_case "${RATES[$index]}" "$seed"
        done
    else
        for rate in "${RATES[@]}"; do
            run_case "$rate" "$seed"
        done
    fi
done

ssh "$TACC_SERVER" "rm -rf '$REMOTE_DIR'"
ssh "$UC_SERVER" "rm -rf '$REMOTE_DIR'"
python3 "$REPO_ROOT/scripts/k3s/summarize_service_motivation.py" \
    --raw-dir "$OUTPUT/raw" > "$OUTPUT/analysis/summary.json"
printf '%s\n' "$OUTPUT"
