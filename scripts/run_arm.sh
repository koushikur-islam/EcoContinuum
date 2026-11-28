#!/usr/bin/env bash
# Run one experiment arm, single site, from one terminal.
#
#   bash scripts/run_arm.sh coverage
#   bash scripts/run_arm.sh always
#
# Resets the placement, starts the load generator, waits for the detection
# window to fill, runs the controller, then stops the load. Both arms replay
# the same seed, so the arrivals are identical and the only difference between
# them is the escalation gate.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || exit 1
export KUBECONFIG="${KUBECONFIG:-$HOME/.kube/config}"
PY="${PY:-.venv/bin/python}"

GATE="${1:-coverage}"
LABEL="${2:-$GATE-$(date -u +%H%M%S)}"
SERVICE="${SERVICE:-video-pipeline}"
NS="${NS:-ecocontinuum}"
TOPOLOGY="${TOPOLOGY:-config/backends.local.json}"
PROFILES="${PROFILES:-config/profiles/video-pipeline.seed.json}"
THRESHOLD="${THRESHOLD:-1.0}"
NODE_IP="${NODE_IP:-10.52.0.180}"
PROM="${PROM:-http://$NODE_IP:30090}"
TARGET="${TARGET:-http://$NODE_IP:30200/process}"
SEED="${SEED:-42}"
WARMUP="${WARMUP:-40}"
DURATION="${DURATION:-500}"

say() { printf '\n== %s\n' "$*"; }

if [ ! -x "$PY" ]; then
    echo "no interpreter at $PY (set PY=/path/to/python)" >&2
    exit 1
fi

say "reset placement"
# Both arms have to start from the same deployment, or the second one inherits
# whatever the first one scaled out and the comparison measures nothing.
PLAN="$("$PY" scripts/print_initial_placement.py "$TOPOLOGY")" || exit 1
while read -r deployment replicas; do
    [ -n "$deployment" ] || continue
    if timeout 30 kubectl -n "$NS" scale "deploy/$deployment" \
            --replicas="$replicas" --request-timeout=20s >/dev/null 2>&1; then
        echo "   $deployment -> $replicas"
    else
        echo "   $deployment -> $replicas (scale failed)" >&2
    fi
done <<< "$PLAN"
sleep 10

say "load generator (seed $SEED)"
"$PY" scripts/run_loadgen.py \
    --url "$TARGET" \
    --service "$SERVICE" \
    --linear 1 12 6 100 \
    --seed "$SEED" \
    --label "load-$LABEL" &
LOAD_PID=$!
trap 'kill "$LOAD_PID" 2>/dev/null' EXIT INT TERM
echo "   pid $LOAD_PID; filling the detection window for ${WARMUP}s"
sleep "$WARMUP"

if ! kill -0 "$LOAD_PID" 2>/dev/null; then
    echo "the load generator exited during warm-up; nothing to control" >&2
    exit 1
fi

say "controller: --gate $GATE"
"$PY" scripts/run_ecocontinuum.py \
    --gate "$GATE" \
    --service "$SERVICE" \
    --threshold "$THRESHOLD" \
    --site "tacc=$PROM" \
    --profiles "$PROFILES" \
    --backends "$TOPOLOGY" \
    --duration "$DURATION" \
    --label "$LABEL"
STATUS=$?

say "stopping the load generator"
kill "$LOAD_PID" 2>/dev/null
wait "$LOAD_PID" 2>/dev/null
trap - EXIT INT TERM

say "done (controller exit $STATUS)"
echo "controller run : runs/*${LABEL}*"
echo "load run       : runs/*load-${LABEL}*"
echo
echo "Once both arms are finished:"
echo "  $PY scripts/analyze_recovery_runs.py runs/*coverage* runs/*always*"
exit "$STATUS"
