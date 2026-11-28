#!/usr/bin/env bash
# Run the EcoContinuum comparison end to end: preflight, both arms over the
# same seeded ramp, then the metrics report.
#
# Both arms see identical arrivals (same seed) and start from the same
# placement (reset between them), so the only difference is the gate.
#
#   bash scripts/run_experiment.sh
#
# Override anything through the environment, for example:
#   DURATION=900 RAMP="--linear 1 16 8 110" bash scripts/run_experiment.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PY="${PY:-python3}"
# k3s ships kubectl as a wrapper that ignores ~/.kube/config unless this is
# set, and the python client follows the same variable.
export KUBECONFIG="${KUBECONFIG:-$HOME/.kube/config}"

# --- what to run ------------------------------------------------------------
SERVICE="${SERVICE:-video-pipeline}"
THRESHOLD="${THRESHOLD:-1.0}"
DURATION="${DURATION:-600}"
SEED="${SEED:-42}"
RAMP="${RAMP:---linear 1 12 6 100}"
TAG="${TAG:-$(date -u +%Y%m%dT%H%M%SZ)}"

# --- where things are -------------------------------------------------------
PROFILES="${PROFILES:-config/profiles/video-pipeline.seed.json}"
BACKENDS="${BACKENDS:-config/backends.local.json}"
SITES="${SITES:---site tacc=http://10.52.0.180:9090 --site uc=http://10.140.81.65:9090}"
TARGET_URL="${TARGET_URL:-http://127.0.0.1:10000/process}"
ENVOY_ADMIN="${ENVOY_ADMIN:-http://127.0.0.1:9901}"
ENVOY_DIR="${ENVOY_DIR:-deploy/envoy}"
OLLAMA="${OLLAMA:-http://127.0.0.1:11434}"
MODEL="${MODEL:-qwen2.5:3b}"
METRICS_PORT="${METRICS_PORT:-9095}"
COOLDOWN="${COOLDOWN:-60}"

say() { printf '\n\033[1m== %s\033[0m\n' "$*"; }

say "preflight"
$PY scripts/preflight.py \
    $SITES --profiles "$PROFILES" --backends "$BACKENDS" \
    --service "$SERVICE" --threshold "$THRESHOLD" \
    --envoy-admin "$ENVOY_ADMIN" --ollama "$OLLAMA" --model "$MODEL"

run_arm() {
    local gate="$1"
    local label="${gate}-${TAG}"

    say "reset placement before the ${gate} arm"
    $PY scripts/reset_placement.py --backends "$BACKENDS" \
        --service "$SERVICE" --envoy-config-dir "$ENVOY_DIR"

    say "arm: ${gate}  (${DURATION}s, seed ${SEED})"
    # The generator runs for the whole arm and is stopped with it. Same seed
    # in both arms, so the arrivals are identical.
    $PY scripts/run_loadgen.py \
        --url "$TARGET_URL" --service "$SERVICE" $RAMP \
        --seed "$SEED" --metrics-port "$METRICS_PORT" \
        --label "load-${label}" &
    local load_pid=$!
    # Let one detection window fill before the controller starts, so its first
    # tick sees a real P95 instead of an empty histogram.
    sleep 35

    $PY scripts/run_ecocontinuum.py --gate "$gate" \
        --service "$SERVICE" --threshold "$THRESHOLD" $SITES \
        --profiles "$PROFILES" --backends "$BACKENDS" \
        --envoy-config-dir "$ENVOY_DIR" --envoy-admin "$ENVOY_ADMIN" \
        --ollama "$OLLAMA/api/generate" --model "$MODEL" \
        --duration "$DURATION" --label "$label"

    wait "$load_pid" 2>/dev/null || true
    say "arm ${gate} complete"
}

run_arm coverage
say "cooldown ${COOLDOWN}s so the second arm starts from a settled cluster"
sleep "$COOLDOWN"
run_arm always

say "metrics"
$PY scripts/analyze_recovery_runs.py \
    runs/*coverage-"$TAG"* runs/*always-"$TAG"*

say "done"
echo "Controller runs : runs/*coverage-${TAG}*  runs/*always-${TAG}*"
echo "Load runs       : runs/*load-coverage-${TAG}*  runs/*load-always-${TAG}*"
