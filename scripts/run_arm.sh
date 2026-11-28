#!/usr/bin/env bash
# Run one experiment arm, single site, from one terminal.
#
#   bash scripts/run_arm.sh coverage
#   bash scripts/run_arm.sh always
#
# Resets the placement, starts the load generator, waits for the detection
# window to fill, runs the controller, then stops the load. Both arms replay
# the same seed, so the arrivals are identical and the only difference is
# the gate.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
export KUBECONFIG="${KUBECONFIG:-$HOME/.kube/config}"
PY=".venv/bin/python"

GATE="${1:-coverage}"
LABEL="${2:-$GATE-$(date -u +%H%M%S)}"
SERVICE="${SERVICE:-video-pipeline}"
NS="${NS:-ecocontinuum}"
THRESHOLD="${THRESHOLD:-1.0}"
NODE_IP="${NODE_IP:-10.52.0.180}"
PROM="${PROM:-http://$NODE_IP:30090}"
RAMP="${RAMP:---linear 1 12 6 100}"
SEED="${SEED:-42}"
WARMUP="${WARMUP:-40}"
DURATION="${DURATION:-500}"

say() { printf '\n\033[1m== %s\033[0m\n' "$*"; }

say "reset placement"
# Every arm starts from the same deployment, or the second inherits the
# first arm's scale-out and the comparison means nothing.
$PY - <<'PY' | while read -r dep n; do
    kubectl -n "${NS:-ecocontinuum}" scale deploy "$dep" --replicas="$n" >/dev/null 2>&1 \
        && echo "   $dep -> $n"
done
import json, pathlib
t = json.loads(pathlib.Path("config/backends.local.json").read_text())
want = {(i["worker"], i["cpu_config"]): i["replicas"] for i in t["initial_replicas"]}
for d in t["deployments"]:
    print(d["name"], want.get((d["worker"], d["cpu_config"]), 0))
PY
sleep 10

say "load generator ($GATE arm, seed $SEED)"
$PY scripts/run_loadgen.py --url "http://$NODE_IP:30200/process" \
    --service "$SERVICE" $RAMP --seed "$SEED" --label "load-$LABEL" &
LOAD_PID=$!
trap 'kill "$LOAD_PID" 2>/dev/null' EXIT
echo "   pid $LOAD_PID; warming the detection window for ${WARMUP}s"
sleep "$WARMUP"

say "controller: --gate $GATE"
$PY scripts/run_ecocontinuum.py --gate "$GATE" \
    --service "$SERVICE" --threshold "$THRESHOLD" \
    --site "tacc=$PROM" \
    --profiles config/profiles/video-pipeline.seed.json \
    --backends config/backends.local.json \
    --duration "$DURATION" --label "$LABEL"

say "stopping the load generator"
kill "$LOAD_PID" 2>/dev/null
wait "$LOAD_PID" 2>/dev/null
trap - EXIT

say "done"
echo "controller run : runs/*${LABEL}*"
echo "load run       : runs/*load-${LABEL}*"
echo
echo "When both arms are finished:"
echo "  $PY scripts/analyze_recovery_runs.py runs/*coverage* runs/*always*"
