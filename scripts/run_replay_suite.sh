#!/usr/bin/env bash
# The whole trace-driven evaluation, both arms, in one command.
#
#   bash scripts/run_replay_suite.sh
#
# No cluster, no Prometheus, no load generator. The controller is the real one
# and so is the model, so run this where Ollama has qwen2.5:3b: the decision
# times and the LLM's token counts are measurements, and the arms differ only
# in the escalation gate.
#
# Each trace is replayed by both arms under the same seed, so the arrivals are
# identical and the gate is the only difference. The whole suite is minutes,
# because the simulation costs nothing and the only real time spent is the
# model answering.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || exit 1
PY="${PY:-.venv/bin/python}"
SEEDS="${SEEDS:-42 43 44}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT="${OUT:-artifact/analysis/replay-suite-$STAMP}"

# Headline traces stay inside the regime the environment was validated on.
# bursty is listed last and separately: the fidelity table shows the model
# pessimistic by about 49% there, so it is sensitivity, not a headline.
HEADLINE=("ramp:" "step:" "diurnal:" "ramp:latency_fault" "step:worker_loss")
SENSITIVITY=("bursty:")

say() { printf '\n== %s\n' "$*"; }

if [ ! -x "$PY" ]; then echo "no interpreter at $PY (set PY=...)" >&2; exit 1; fi

say "checking the model is reachable"
# An always-LLM arm without a model is not a baseline: every escalation ends
# unresolved, the arm records no recoveries, and the comparison table still
# renders, which is worse than an error. Checked once, before any run.
if ! "$PY" - <<'PYCHECK' 2>/dev/null
import sys
sys.path.insert(0, "src")
from ecocontinuum.llm import OllamaClient
try:
    OllamaClient(model="qwen2.5:3b").warm()
except Exception as exc:
    print(f"   unreachable: {type(exc).__name__}", file=sys.stderr)
    raise SystemExit(1)
print("   qwen2.5:3b ready")
PYCHECK
then
    cat >&2 <<'MSG'

The model is not reachable, so the always-LLM arm cannot run and this suite
would produce a table with an empty baseline in it. Run this on a host where
Ollama is serving qwen2.5:3b:

    ollama serve &
    ollama pull qwen2.5:3b

To exercise the wiring without a model, run a single arm by hand with
--scripted-llm; that run is recorded as scripted and is not a result.
MSG
    exit 1
fi

say "fidelity of the environment model"
# Re-derived every time, because every arm's capacity comes out of this file
# and a stale fit would silently change the results.
"$PY" scripts/calibrate_replay.py || exit 1

say "generating traces"
for spec in "${HEADLINE[@]}" "${SENSITIVITY[@]}"; do
    profile="${spec%%:*}"; fault="${spec##*:}"
    for seed in $SEEDS; do
        if [ -n "$fault" ]; then
            "$PY" scripts/make_trace.py --profile "$profile" --fault "$fault" \
                --seed "$seed" >/dev/null || exit 1
        else
            "$PY" scripts/make_trace.py --profile "$profile" \
                --seed "$seed" >/dev/null || exit 1
        fi
    done
done
echo "   $(ls traces/*.json | wc -l) traces"

RUNS=()
run_one() {
    local trace="$1" gate="$2" label="$3"
    if "$PY" scripts/run_replay.py --gate "$gate" --trace "$trace" \
            --label "$label" >"/tmp/$label.log" 2>&1; then
        local dir
        dir="$(grep -o 'runs/[^ ]*' "/tmp/$label.log" | tail -1)"
        [ -z "$dir" ] && dir="$(ls -dt runs/*"$label"* | head -1)"
        RUNS+=("$dir")
        printf '   %-44s %s\n' "$label" "ok"
    else
        printf '   %-44s %s\n' "$label" "FAILED (see /tmp/$label.log)"
    fi
}

say "replaying both arms"
for spec in "${HEADLINE[@]}" "${SENSITIVITY[@]}"; do
    profile="${spec%%:*}"; fault="${spec##*:}"
    for seed in $SEEDS; do
        trace="traces/${profile}-${fault:-load}-seed${seed}.json"
        [ -f "$trace" ] || { echo "   missing $trace" >&2; continue; }
        for gate in coverage always; do
            run_one "$trace" "$gate" \
                "suite-$STAMP-${profile}-${fault:-load}-s${seed}-${gate}"
        done
    done
done

say "analysis"
mkdir -p "$OUT"
if [ "${#RUNS[@]}" -eq 0 ]; then
    echo "no runs completed" >&2
    exit 1
fi
"$PY" scripts/analyze_recovery_runs.py "${RUNS[@]}" --out "$OUT/summary.json"
cp artifact/analysis/replay-fidelity.json "$OUT/fidelity.json" 2>/dev/null

say "done"
echo "${#RUNS[@]} runs"
echo "analysis : $OUT/summary.json"
echo "fidelity : $OUT/fidelity.json"
echo
echo "The fidelity table belongs beside any number from these runs: it says"
echo "which of them the environment is validated for and which are"
echo "sensitivity only."
