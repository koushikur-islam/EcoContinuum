#!/usr/bin/env bash
# The short run: the two methods that need the model, plus the one that does
# not, over the same traces and the same window.
#
#   bash scripts/run_llm_arms.sh azure2019/invocations_per_function_md.anon.d01.csv
#
# Run this on the controller, where Ollama serves qwen2.5:3b. It checks that
# the model returns a usable answer before it runs anything, because an
# always-LLM method whose answers are all rejected records nothing and the
# report renders anyway.
#
# Five traces, one seed, three methods, and a window short enough to bound how
# many calls the always-LLM method can make: it escalates every violation, and
# a violation it does not repair recurs after each retry backoff. Set
# DURATION lower to go faster, SEED or TRACES to widen.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || exit 1
PY="${PY:-.venv/bin/python}"
DATASET="${1:-${DATASET:-}}"
SEED="${SEED:-42}"
DURATION="${DURATION:-1200}"
THRESHOLD="${THRESHOLD:-2.0}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT="${OUT:-artifact/analysis/llm-arms-$STAMP}"
LOG="analysis-log/llm-arms-$STAMP.log"
TRACES="${TRACES:-azure-steady-load azure-diurnal-load azure-bursty-load azure-bursty-worker_loss azure-bursty-latency_fault}"

say() { printf '\n== %s\n' "$*"; }
mkdir -p "$(dirname "$LOG")"

{
[ -x "$PY" ] || { echo "no interpreter at $PY (set PY=...)" >&2; exit 1; }
if [ -z "$DATASET" ] || [ ! -f "$DATASET" ]; then
    echo "give the path to invocations_per_function_md.anon.d01.csv" >&2
    exit 1
fi

say "does the model return a usable answer?"
if ! "$PY" - <<'PYCHECK'
import sys
sys.path.insert(0, "src")
from ecocontinuum import llm as m
try:
    client = m.OllamaClient(model="qwen2.5:3b")
    client.warm()
except Exception as exc:
    print(f"   unreachable: {type(exc).__name__}: {exc}", file=sys.stderr)
    raise SystemExit(1)
prompt = m.build_prompt(
    threshold_seconds=2.0,
    evidence="request rate 5.4/s exceeds profiled capacity 4.0/s over 1 replica",
    service_metrics={"service_id": "video-pipeline", "observed_p95_seconds": 2.6,
                     "request_rate_per_second": 5.4, "replica_count": 1},
    worker_metrics={"eco-worker-tacc": {"available": True,
                                        "free_cpu_millicores": 10750.0,
                                        "free_memory_mib": 28720.0}})
raw, metrics = client.complete(prompt)
print(f"   prompt {metrics['prompt_eval_count']} tok, output "
      f"{metrics['eval_count']} of {metrics['num_predict']} budget, "
      f"done_reason={metrics['done_reason']!r}, "
      f"{metrics['client_latency_seconds']:.2f}s")
try:
    r = m.validate(raw, metrics)
except m.TruncatedLLMResponse as exc:
    print(f"   TRUNCATED: {exc}", file=sys.stderr); raise SystemExit(2)
except m.InvalidLLMResponse as exc:
    print(f"   rejected: {exc}\n   raw: {raw[:200]}", file=sys.stderr)
    raise SystemExit(3)
print(f"   accepted: {r.root_cause!r} -> {[c.value for c in r.ca_types]}")
PYCHECK
then
    code=$?
    cat >&2 <<'MSG'

Nothing was run. The model must return a usable answer or the always-LLM
method records nothing.
  exit 1  unreachable:  ollama serve &   ollama pull qwen2.5:3b
  exit 2  truncated:    raise num_predict in src/ecocontinuum/llm.py
  exit 3  invalid:      the raw reply is printed above
MSG
    exit "$code"
fi

say "environment fidelity"
"$PY" scripts/calibrate_replay.py | tail -12 || exit 1

say "traces"
# Regenerated from the dataset, seeded, so these are the same arrivals the
# committed no-LLM runs used.
for f in "" worker_loss latency_fault; do
    if [ -z "$f" ]; then
        "$PY" scripts/make_azure_trace.py --dataset "$DATASET" \
            --seeds $SEED --skip-checksum >/dev/null || exit 1
    else
        "$PY" scripts/make_azure_trace.py --dataset "$DATASET" \
            --seeds $SEED --fault "$f" --skip-checksum >/dev/null || exit 1
    fi
done

RUNS=()
say "three methods, ${DURATION}s window, seed $SEED"
for t in $TRACES; do
    trace="traces/${t}-seed${SEED}.json"
    [ -f "$trace" ] || { echo "   missing $trace" >&2; continue; }
    for method in coverage always nollm; do
        case "$method" in
            coverage) flags="--gate coverage" ;;
            always)   flags="--gate always" ;;
            nollm)    flags="--gate coverage --no-llm" ;;
        esac
        lbl="arms-$STAMP-${t}-s${SEED}-${method}"
        if "$PY" scripts/run_replay.py $flags --threshold "$THRESHOLD" \
                --duration "$DURATION" --trace "$trace" --label "$lbl" \
                >"/tmp/$lbl.log" 2>&1; then
            RUNS+=("$(ls -dt runs/*"$lbl"* | head -1)")
            printf '   %-52s ok\n' "$t $method"
        else
            printf '   %-52s FAILED (/tmp/%s.log)\n' "$t $method" "$lbl"
        fi
    done
done

say "report"
mkdir -p "$OUT"
[ "${#RUNS[@]}" -gt 0 ] || { echo "no runs completed" >&2; exit 1; }
"$PY" scripts/report_evaluation.py "${RUNS[@]}" --out "$OUT/evaluation" || exit 1
cp artifact/analysis/replay-fidelity.json "$OUT/" 2>/dev/null

say "done"
echo "${#RUNS[@]} runs"
echo "report : $OUT/evaluation.md"
echo "log    : $LOG"
echo
echo "If the truncated column is non-zero, do not fill any table from this."
} 2>&1 | tee "$LOG"
