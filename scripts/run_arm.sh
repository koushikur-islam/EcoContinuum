#!/usr/bin/env bash
# Run one experiment arm, single site, from one terminal.
#
#   bash scripts/run_arm.sh coverage
#   bash scripts/run_arm.sh always
#
# Repeats the arm REPS times. Each repetition resets the placement, starts the
# load generator, waits for the detection window to fill, runs the controller,
# then stops the load. Both arms replay the same seeds, so the arrivals are
# identical and the only difference between them is the escalation gate.
#
# Why the defaults are what they are, from config/profiles/video-pipeline.seed.json
# (one replica, alone on a 14-core TACC worker, measured p95 0.675 s at 0.2
# req/s, 0.681 s at 1 req/s, 1.995 s at 4 req/s):
#
#   THRESHOLD=2.0   Profiled capacity is the highest measured rate meeting the
#                   intent, so T must sit above a measured p95 or capacity
#                   collapses. At T=1.0 one replica is worth 1 req/s and two
#                   are worth 2 req/s: every violation above 2 req/s is then
#                   provably infeasible and the run measures nothing but
#                   no_plan. At T=2.0 one replica is worth the measured 4
#                   req/s and two are worth 8 req/s, which is a band wide
#                   enough to violate in, recover in, and verify in.
#
#   1 -> 7 req/s    Violation begins near 4.2 req/s and two replicas hold to
#                   8 req/s, so the ramp stays inside the band where recovery
#                   is possible instead of running past the ceiling.
#
#   1 replica per   The profile was measured with one replica alone on the
#   worker          node. Four replicas fit the node's CPU but were never
#                   characterized, and the solver would otherwise stack three
#                   on one worker and claim 12 req/s of capacity that no
#                   measurement supports.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || exit 1
export KUBECONFIG="${KUBECONFIG:-$HOME/.kube/config}"
PY="${PY:-.venv/bin/python}"

GATE="${1:-coverage}"
STAMP="${2:-$(date -u +%Y%m%dT%H%M%SZ)}"
REPS="${REPS:-5}"
SERVICE="${SERVICE:-video-pipeline}"
NS="${NS:-ecocontinuum}"
TOPOLOGY="${TOPOLOGY:-config/backends.local.json}"
PROFILES="${PROFILES:-config/profiles/video-pipeline.seed.json}"
THRESHOLD="${THRESHOLD:-2.0}"
NODE_IP="${NODE_IP:-10.52.0.180}"
PROM="${PROM:-http://$NODE_IP:30090}"
TARGET="${TARGET:-http://$NODE_IP:30200/process}"
RAMP_LOW="${RAMP_LOW:-1}"
RAMP_HIGH="${RAMP_HIGH:-7}"
RAMP_STAGES="${RAMP_STAGES:-4}"
RAMP_STAGE_SECONDS="${RAMP_STAGE_SECONDS:-75}"
MAX_REPLICAS="${MAX_REPLICAS:-2}"
MAX_REPLICAS_PER_WORKER="${MAX_REPLICAS_PER_WORKER:-1}"
WARMUP="${WARMUP:-40}"
DURATION="${DURATION:-260}"

say() { printf '\n== %s\n' "$*"; }

if [ ! -x "$PY" ]; then
    echo "no interpreter at $PY (set PY=/path/to/python)" >&2
    exit 1
fi

printf 'arm=%s reps=%s T=%ss ramp=%s..%s req/s over %sx%ss replicas<=%s (%s per worker)\n' \
    "$GATE" "$REPS" "$THRESHOLD" "$RAMP_LOW" "$RAMP_HIGH" \
    "$RAMP_STAGES" "$RAMP_STAGE_SECONDS" "$MAX_REPLICAS" "$MAX_REPLICAS_PER_WORKER"

FAILED=0
for rep in $(seq 1 "$REPS"); do
    LABEL="$GATE-$STAMP-r$rep"
    # Each repetition replays its own seed, and repetition i of both arms uses
    # the same one, so the arms are compared on identical arrival sequences.
    SEED=$((42 + rep))

    say "[$rep/$REPS] reset placement"
    # A repetition has to start from the same deployment as every other, or it
    # inherits the previous one's scale-out and never violates.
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
    sleep 15

    say "[$rep/$REPS] load generator (seed $SEED)"
    "$PY" scripts/run_loadgen.py \
        --url "$TARGET" \
        --service "$SERVICE" \
        --linear "$RAMP_LOW" "$RAMP_HIGH" "$RAMP_STAGES" "$RAMP_STAGE_SECONDS" \
        --seed "$SEED" \
        --label "load-$LABEL" &
    LOAD_PID=$!
    trap 'kill "$LOAD_PID" 2>/dev/null' EXIT INT TERM
    echo "   pid $LOAD_PID; filling the detection window for ${WARMUP}s"
    sleep "$WARMUP"

    if ! kill -0 "$LOAD_PID" 2>/dev/null; then
        echo "the load generator exited during warm-up; nothing to control" >&2
        FAILED=1
        break
    fi

    say "[$rep/$REPS] controller: --gate $GATE"
    "$PY" scripts/run_ecocontinuum.py \
        --gate "$GATE" \
        --service "$SERVICE" \
        --threshold "$THRESHOLD" \
        --site "tacc=$PROM" \
        --profiles "$PROFILES" \
        --backends "$TOPOLOGY" \
        --max-replicas "$MAX_REPLICAS" \
        --max-replicas-per-worker "$MAX_REPLICAS_PER_WORKER" \
        --duration "$DURATION" \
        --label "$LABEL"
    STATUS=$?
    [ "$STATUS" -eq 0 ] || FAILED=1

    kill "$LOAD_PID" 2>/dev/null
    wait "$LOAD_PID" 2>/dev/null
    trap - EXIT INT TERM
    echo "   repetition $rep finished (controller exit $STATUS)"
done

say "arm $GATE done"
echo "controller runs : runs/*$GATE-$STAMP*"
echo "load runs       : runs/*load-$GATE-$STAMP*"
echo
echo "Once both arms are finished:"
echo "  $PY scripts/analyze_recovery_runs.py runs/*coverage* runs/*always*"
exit "$FAILED"
