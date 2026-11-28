#!/usr/bin/env bash
# Characterize the carbon-relevant cost and queueing behavior of an
# IntentContinuum-style local LLM decision path on the TACC controller.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUN_ID="${1:-$(date -u +%Y%m%dT%H%M%SZ)}"
OUTPUT="$REPO_ROOT/runs/llm-motivation-$RUN_ID"
REMOTE_DIR="/tmp/ecocontinuum-llm-motivation-$RUN_ID"
mkdir -p "$OUTPUT/raw" "$OUTPUT/analysis" "$OUTPUT/logs"

scp "$REPO_ROOT/scripts/profile_llm_control.py" \
    "eco-tacc-controller:$REMOTE_DIR-profile.py"
ssh eco-tacc-controller "mkdir -p '$REMOTE_DIR' && mv '$REMOTE_DIR-profile.py' '$REMOTE_DIR/profile.py'"

run_case() {
    local name="$1"
    shift
    ssh eco-tacc-controller "sudo python3 '$REMOTE_DIR/profile.py' $* \
        --model qwen2.5:3b --output '$REMOTE_DIR/$name.json' \
        && sudo chmod 0644 '$REMOTE_DIR/$name.json'" \
        > "$OUTPUT/logs/$name.log" 2>&1
    scp "eco-tacc-controller:$REMOTE_DIR/$name.json" "$OUTPUT/raw/$name.json"
}

run_case unloaded-idle --mode unloaded-idle --duration-seconds 30
run_case loaded-idle --mode loaded-idle --duration-seconds 30
run_case nodes-10-sequential --mode inference --node-count 10 --requests 8 --concurrency 1
run_case nodes-100-sequential --mode inference --node-count 100 --requests 8 --concurrency 1
run_case nodes-300-sequential --mode inference --node-count 300 --requests 4 --concurrency 1
run_case nodes-100-concurrency-4 --mode inference --node-count 100 --requests 8 --concurrency 4
run_case nodes-100-concurrency-8 --mode inference --node-count 100 --requests 8 --concurrency 8

python3 "$REPO_ROOT/scripts/summarize_llm_motivation.py" \
    --raw-dir "$OUTPUT/raw" > "$OUTPUT/analysis/summary.json"
ssh eco-tacc-controller "rm -rf '$REMOTE_DIR'"
printf '%s\n' "$OUTPUT"
