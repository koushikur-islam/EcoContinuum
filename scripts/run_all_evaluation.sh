#!/usr/bin/env bash
# Everything the evaluation section needs, in one pass.
set -uo pipefail
cd "$HOME/EcoContinuum" || exit 1
PY=.venv/bin/python
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
LOG="$HOME/EcoContinuum/analysis-log/evaluation-$STAMP.log"
mkdir -p "$(dirname "$LOG")"
AZURE_URL="https://github.com/Azure/AzurePublicDataset/releases/download/dataset-functions-2019/azurefunctions_dataset2019_azurefunctions-dataset2019.tar.xz"

step() { printf '\n########## %s  %s\n' "$(date -u +%H:%M:%SZ)" "$*"; }

{
step "git pull"
git pull --ff-only || exit 1
git log --oneline -1

step "test suite"
PYTHONPATH=src $PY -m pytest -q || exit 1

step "Azure Functions dataset"
DATASET="$PWD/azure2019/invocations_per_function_md.anon.d01.csv"
if [ ! -f "$DATASET" ]; then
    mkdir -p azure2019
    curl -fL -o /tmp/functions2019.tar.xz "$AZURE_URL" || exit 1
    tar -xJf /tmp/functions2019.tar.xz -C azure2019 \
        invocations_per_function_md.anon.d01.csv || exit 1
fi
ls -la "$DATASET"

step "evaluation: Azure arrivals, both methods, 3 seeds"
bash scripts/run_evaluation.sh "$DATASET"

step "controlled arrival patterns: Gaussian surge, periodic burst, step"
for p in gaussian bursty step; do
    for s in 42 43 44; do
        $PY scripts/make_trace.py --profile "$p" --seed "$s" >/dev/null || continue
        for g in coverage always; do
            lbl="pat-$STAMP-$p-s$s-$g"
            if $PY scripts/run_replay.py --gate "$g" --threshold 2.0 \
                    --trace "traces/$p-load-seed$s.json" \
                    --label "$lbl" >"/tmp/$lbl.log" 2>&1; then
                printf '   %-40s ok\n' "$p seed$s $g"
            else
                printf '   %-40s FAILED (/tmp/%s.log)\n' "$p seed$s $g" "$lbl"
            fi
        done
    done
done

step "decision latency as the continuum grows"
PYTHONPATH=src $PY scripts/scale_decision_time.py

step "combined report"
OUT="artifact/analysis/evaluation-final-$STAMP"
mkdir -p "$OUT"
PYTHONPATH=src $PY scripts/report_evaluation.py \
    runs/*eval-* runs/*pat-* --out "$OUT/evaluation"
for f in artifact/analysis/replay-fidelity.json \
         artifact/analysis/scale-decision-time.json \
         traces/azure-selection.json; do
    cp "$f" "$OUT/" 2>/dev/null
done

step "done"
echo "report    : $OUT/evaluation.md"
echo "per-run   : $OUT/evaluation.json"
echo "fidelity  : $OUT/replay-fidelity.json"
echo "scaling   : $OUT/scale-decision-time.json"
echo "trace prov: $OUT/azure-selection.json"
echo "log       : $LOG"
} 2>&1 | tee "$LOG"
