#!/usr/bin/env bash
# The evaluation: both arms, real Azure arrivals, one command.
#
#   bash scripts/run_evaluation.sh /path/to/invocations_per_function_md.anon.d01.csv
#
# Run it where Ollama serves qwen2.5:3b. Decision times, token counts and
# controller power are measurements; response time, time to recovery and
# service energy come from the environment model, whose error per regime this
# script re-derives before anything else.
#
# What it covers, and why each piece is there:
#
#   azure-steady / -diurnal / -bursty   Real per-minute invocation counts from
#                                       three Azure functions, one per
#                                       burstiness class, selected by a stated
#                                       rule over 46,412 candidates.
#   azurepoisson-*                      Rate-matched homogeneous Poisson. Same
#                                       mean rate, same duration, no structure,
#                                       so burstiness is isolated from load.
#   worker_loss                         A covered cause that is not shortfall,
#                                       so re-placement is exercised.
#   latency_fault                       A rise with no capacity signature. No
#                                       profile covers it, so the gate must
#                                       escalate; without it the escalation
#                                       path is never tested on real arrivals.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || exit 1
PY="${PY:-.venv/bin/python}"
DATASET="${1:-${DATASET:-}}"
SEEDS="${SEEDS:-42 43 44}"
THRESHOLD="${THRESHOLD:-2.0}"
# Every class gets the load comparison; faults are injected into two of them.
# The full cross product is 108 runs and most of the extra cells repeat a
# question already answered, so the default is the set that answers each
# question once. Widen with FAULT_CLASSES="steady diurnal bursty".
CLASSES="${CLASSES:-steady diurnal bursty}"
FAULT_CLASSES="${FAULT_CLASSES:-steady bursty}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT="${OUT:-artifact/analysis/evaluation-$STAMP}"

say() { printf '\n== %s\n' "$*"; }

[ -x "$PY" ] || { echo "no interpreter at $PY (set PY=...)" >&2; exit 1; }
if [ -z "$DATASET" ] || [ ! -f "$DATASET" ]; then
    cat >&2 <<'MSG'
Give the path to the Azure Functions 2019 invocation counts, for example:

    curl -L -o functions2019.tar.xz \
      https://github.com/Azure/AzurePublicDataset/releases/download/dataset-functions-2019/azurefunctions_dataset2019_azurefunctions-dataset2019.tar.xz
    mkdir -p azure2019 && tar -xJf functions2019.tar.xz -C azure2019 \
      invocations_per_function_md.anon.d01.csv
    bash scripts/run_evaluation.sh azure2019/invocations_per_function_md.anon.d01.csv

The dataset is released with Shahrad et al., "Serverless in the Wild",
USENIX ATC 2020: https://github.com/Azure/AzurePublicDataset
MSG
    exit 1
fi

say "checking the model answers, not just that it is up"
# Reachability is not enough. A 48-run evaluation was once lost to an output
# budget of 256 tokens: every answer was cut off mid-JSON and rejected, the
# always-LLM baseline recovered nothing, and nothing in the run said why. One
# real diagnostic call now runs first, and the suite refuses to start if the
# answer is truncated.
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
                                        "free_memory_mib": 28720.0}},
)
raw, metrics = client.complete(prompt)
print(f"   prompt {metrics['prompt_eval_count']} tok, output "
      f"{metrics['eval_count']} tok of {metrics['num_predict']} budget, "
      f"done_reason={metrics['done_reason']!r}, "
      f"{metrics['client_latency_seconds']:.2f}s")
try:
    response = m.validate(raw, metrics)
except m.TruncatedLLMResponse as exc:
    print(f"   TRUNCATED: {exc}", file=sys.stderr)
    raise SystemExit(2)
except m.InvalidLLMResponse as exc:
    print(f"   rejected: {exc}", file=sys.stderr)
    print(f"   raw: {raw[:200]}", file=sys.stderr)
    raise SystemExit(3)
print(f"   accepted: root_cause={response.root_cause!r} "
      f"ca_types={[c.value for c in response.ca_types]}")
PYCHECK
then
    status=$?
    cat >&2 <<'MSG'

The model did not return a usable answer, so the always-LLM baseline would
record nothing and the evaluation would be meaningless. Nothing has been run.

  exit 1  the model is unreachable: start it with
            ollama serve &  and  ollama pull qwen2.5:3b
  exit 2  the answer was truncated at the output budget: raise num_predict in
            src/ecocontinuum/llm.py, or constrain the reply with a JSON schema
  exit 3  the answer was well formed but failed validation; the raw text is
            printed above
MSG
    exit "$status"
fi

say "fidelity of the environment model"
# Re-derived every time: the environment's capacity comes out of this file, so
# a stale fit would quietly change every number below it.
"$PY" scripts/calibrate_replay.py || exit 1

say "building traces from the Azure Functions dataset"
for fault in "" worker_loss latency_fault; do
    if [ -z "$fault" ]; then
        "$PY" scripts/make_azure_trace.py --dataset "$DATASET" \
            --seeds $SEEDS >/dev/null || exit 1
    else
        "$PY" scripts/make_azure_trace.py --dataset "$DATASET" \
            --seeds $SEEDS --fault "$fault" >/dev/null || exit 1
    fi
done
"$PY" scripts/make_azure_trace.py --dataset "$DATASET" --seeds $SEEDS --survey

RUNS=()
replay() {
    local trace="$1" gate="$2" label="$3"
    if "$PY" scripts/run_replay.py --gate "$gate" --trace "$trace" \
            --threshold "$THRESHOLD" --label "$label" >"/tmp/$label.log" 2>&1; then
        RUNS+=("$(ls -dt runs/*"$label"* | head -1)")
        printf '   %-62s ok\n' "$label"
    else
        printf '   %-62s FAILED (/tmp/%s.log)\n' "$label" "$label"
    fi
}

# Load alone, every class, real arrivals against their rate-matched Poisson
# twin. This is the burstiness comparison, so both shapes are needed.
say "replaying both arms on load alone (intent T=${THRESHOLD}s)"
for class in $CLASSES; do
    for shape in azure azurepoisson; do
        for seed in $SEEDS; do
            trace="traces/${shape}-${class}-load-seed${seed}.json"
            [ -f "$trace" ] || continue
            for gate in coverage always; do
                replay "$trace" "$gate" \
                    "eval-$STAMP-${shape}-${class}-load-s${seed}-${gate}"
            done
        done
    done
done

# Faults, on the real arrivals only. A fault's point is which root cause the
# matcher is shown, and that does not depend on having a Poisson twin, so the
# twin is skipped here rather than doubling the run count for nothing.
say "replaying both arms with injected faults"
for class in $FAULT_CLASSES; do
    for fault in worker_loss latency_fault; do
        for seed in $SEEDS; do
            trace="traces/azure-${class}-${fault}-seed${seed}.json"
            [ -f "$trace" ] || continue
            for gate in coverage always; do
                replay "$trace" "$gate" \
                    "eval-$STAMP-azure-${class}-${fault}-s${seed}-${gate}"
            done
        done
    done
done

say "report"
mkdir -p "$OUT"
if [ "${#RUNS[@]}" -eq 0 ]; then echo "no runs completed" >&2; exit 1; fi
"$PY" scripts/report_evaluation.py "${RUNS[@]}" --out "$OUT/evaluation" || exit 1
cp artifact/analysis/replay-fidelity.json "$OUT/fidelity.json" 2>/dev/null

say "done"
echo "${#RUNS[@]} runs"
echo "report   : $OUT/evaluation.md"
echo "per-run  : $OUT/evaluation.json"
echo "fidelity : $OUT/fidelity.json"
