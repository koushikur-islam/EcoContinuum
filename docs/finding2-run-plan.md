# Finding 2 run plan: controller capacity under violation load

The harness is validated (`analysis-log/finding2-controller-scale-20261128T022159Z.md`,
figure `reports/figures/finding2-controller-scale-validation.png`). What follows
is the real measurement. Run it on the TACC controller, where Ollama and the
GPUs are.

## Before the first run

1. Confirm Ollama is serving and the model is resident:
   `curl -s localhost:11434/api/tags | jq '.models[].name'`
2. Confirm RAPL and GPU counters are readable by the user running the script:
   `scripts/check_node_tools.sh`
3. Nothing else should be running on the controller. The energy measurement
   covers the whole node.

## Runs

Six rates, two policies, three seeds. Real LLM calls, energy measured.

```bash
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
OUT=runs/controller-scale-$STAMP
for SEED in 41 42 43; do
  for RATE in 2 4 6 8 10 12; do
    for POLICY in always-llm gated; do
      python3 scripts/run_controller_scale.py \
        --policy "$POLICY" --rate "$RATE" --duration 600 \
        --pattern poisson --seed "$SEED" \
        --context-entries 100 --solver-seconds 0.5 \
        --out "$OUT"
      sleep 30   # let the controller settle between runs
    done
  done
done
python3 scripts/analyze_controller_scale.py "$OUT" \
  --figure reports/figures/finding2-controller-scale.png
```

Rates bracket the predicted saturation point of 6.7 violations/min for
always-llm (`analysis-log/finding2-controller-capacity-*.md`), so the curve
should show always-llm diverging between 6 and 8 while gated stays flat.

Budget: 36 runs x 10 min plus settle time, about 7 hours. Split across
sessions if needed; the output directory accumulates.

## Coverage sensitivity

The capacity gain is proportional to coverage, so vary it explicitly rather
than assuming one value:

```bash
for C in 0.2 0.4 0.6 0.8; do
  python3 scripts/run_controller_scale.py --policy gated --rate 8 \
    --duration 600 --coverable-fraction "$C" --seed 41 --out "$OUT-coverage"
done
```

## What must be reported

- Every violation, including those still queued when the run ends. The
  analyzer already counts them under "left in queue at end of run".
- Classification errors with their ground-truth and matched cause.
- That the solver path is a stub with a fixed 0.5 s service time, so its cost
  is a bound rather than a measurement.
- Measured controller energy per run, from the whole-node RAPL plus GPU
  series the harness records.

## Threats to this result

1. **The solver stub.** A real CP-SAT solve may exceed 0.5 s on large
   instances, which would narrow the gap. Replace the stub as soon as the
   model exists and rerun at one rate to check.
2. **Synthetic violation telemetry.** `make_violation` generates state
   consistent with each ground-truth cause. It does not prove the profiles
   work on real telemetry; the injection experiment does that.
3. **The coverable fraction is an input, not an observation.** The paper must
   present capacity as a function of coverage, not quote a single number.
4. **Serial controller.** The harness processes one decision at a time. If the
   real controller batches or runs concurrent LLM calls, capacity changes;
   Finding 1 already shows concurrency trades energy for tail latency.
