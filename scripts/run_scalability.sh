#!/usr/bin/env bash
# Scalability of the decision path and of the control plane.
#
# Two axes, because "does it scale" is two questions:
#
#   1. continuum size   one decision, as the pool of workers grows
#   2. violation load   many decisions, as violations arrive faster than one
#                       controller can serve them
#
# Both use the production paths: the real gate with the bounded prompt, a real
# Ollama call when the gate escalates, and real CP-SAT. Nothing is mocked.
#
# Run on the controller, where Ollama is:
#   bash scripts/run_scalability.sh
#   RATES="30 60 90 120" DURATION=120 bash scripts/run_scalability.sh
set -euo pipefail
cd "$(dirname "$0")/.."

STAMP=$(date -u +%Y%m%dT%H%M%SZ)
OUT=artifact/analysis/scalability-$STAMP
LOG=analysis-log/scalability-$STAMP.log
mkdir -p "$OUT" analysis-log
exec > >(tee -a "$LOG") 2>&1

SIZES=${SIZES:-"4 8 16 32 64 128 256 512"}
REPLICAS=${REPLICAS:-"1 2 4 8"}
RATES=${RATES:-"30 60 90 120"}
DURATION=${DURATION:-120}
WORKERS=${WORKERS:-64}
COVERAGE=${COVERAGE:-0.273}
SEED=${SEED:-41}
MODEL=${MODEL:-qwen2.5:3b}

echo "== scalability suite $STAMP"
echo "   sizes=$SIZES replicas=$REPLICAS rates=$RATES duration=${DURATION}s"
echo "   control plane at $WORKERS workers, covered share $COVERAGE, model $MODEL"

echo
echo "== does the model answer at all"
python3 - <<'PY' || { echo "   the model is not answering; start Ollama before this suite"; exit 1; }
import sys, pathlib
sys.path.insert(0, "src")
from ecocontinuum import llm as llm_mod
raw, metrics = llm_mod.OllamaClient().complete(llm_mod.build_prompt(
    threshold_seconds=2.0, evidence="p95 5.0s over intent 2.0s, 1 replica at 0.95 CPU",
    service_metrics={"service_id": "video-pipeline", "observed_p95_seconds": 5.0,
                     "request_rate_per_second": 6.0, "replica_count": 1},
    worker_metrics={"eco-worker-tacc": {"available": True,
                                        "free_cpu_millicores": 10750.0,
                                        "free_memory_mib": 28720.0}}))
print(f"   prompt {metrics.get('prompt_eval_count')} tok, "
      f"done_reason={metrics.get('done_reason')!r}")
llm_mod.validate(raw, metrics)
PY

echo
echo "== axis 1: one decision, by continuum size"
python3 scripts/scale_decision_time.py \
  --sizes $SIZES --replica-counts $REPLICAS --repeats 15 --llm-repeats 5 \
  --model "$MODEL" --out "$OUT/scale-decision-time.json"
cp "$OUT/scale-decision-time.json" artifact/analysis/scale-decision-time.json

echo
echo "== axis 2: many decisions, by violation arrival rate"
for rate in $RATES; do
  for policy in gated always-llm; do
    echo "   rate ${rate}/min  $policy"
    python3 scripts/run_controller_scale.py \
      --policy "$policy" --rate "$rate" --duration "$DURATION" \
      --workers "$WORKERS" --coverable-fraction "$COVERAGE" \
      --seed "$SEED" --model "$MODEL" --out "$OUT/control-plane"
  done
done

echo
echo "== report"
python3 scripts/analyze_controller_scale.py "$OUT/control-plane" \
  --log-dir analysis-log

echo
echo "== done"
echo "runs   : $OUT"
echo "log    : $LOG"
