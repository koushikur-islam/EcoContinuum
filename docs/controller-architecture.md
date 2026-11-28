# EcoContinuum controller: architecture and status

One violation in, one corrective action out, one ledger entry either way.

```
 every tick (5 s)
   telemetry.snapshot ─▶ detector.observe ─▶ VIOLATION?
                                               │
   ViolationState ─▶ escalation.select_ca_types ─▶ solver.solve ─▶ revalidate ─▶ actuation.apply
                      │ profile match: no LLM       │ CP-SAT             │             │
                      │ uncovered: Qwen2.5-3B       │ intent-feasible    │ fresh       │ Kubernetes
                      └─────────────┬───────────────┘ lowest carbon      │ state       │ or dry run
                                    └──────────────────────────────────────────┴──▶ ledger + runstore
```

## Modules

| Module | Responsibility | Depends on |
| --- | --- | --- |
| `rca.py` | Three deterministic profiles, evaluated in fixed order, first match wins | — |
| `profiles.py` | Measured serving capacity and energy per request, per (worker, CPU config) | — |
| `carbon.py` | Energy-to-carbon conversion; EWMA-smoothed grid intensity per zone | — |
| `llm.py` | Bounded-context prompt, response validation, scripted client for offline runs | `rca` |
| `escalation.py` | The gate: profile first, LLM only when uncovered | `rca`, `llm` |
| `solver.py` | CP-SAT model: Equations 1-4 | `profiles`, `rca` |
| `actuation.py` | Applying a plan; dry-run and Kubernetes backends | `solver` |
| `ledger.py` | Decision, reconfiguration and service carbon per recovery | — |
| `controller.py` | Algorithm 1, start to finish | all of the above |
| `telemetry.py` | Prometheus per site to `ViolationState`; worker energy | `rca` |
| `detector.py` | Sliding-window P95, two-window rule, settling | — |
| `energy.py` | Controller RAPL and GPU sampling, wrap-safe | — |
| `runstore.py` | Timestamped append-only run directories | — |
| `routing.py` | Envoy weighted routing over file-based xDS | — |
| `loadgen.py` | Open-loop ramping load, client-side latency, Prometheus export | — |
| `loop.py` | The closed loop: tick, detect, recover, verify, record | all of the above |

Dependencies run one way. Nothing below `controller.py` knows a controller
exists, so each layer is testable on its own, and the whole path runs without
a cluster or a GPU through `DryRunBackend` and `ScriptedLLM`.

## Running it

```
bash artifact/environment/setup.sh      # creates .venv, installs ortools
source .venv/bin/activate
python3 -m pytest tests -q
python3 scripts/demo_recovery.py        # single recovery, no cluster needed
```

Against a deployed service, both arms are the same binary and differ by one
flag:

```
python3 scripts/run_ecocontinuum.py --gate coverage \
    --service hotel-reservation --threshold 0.5 \
    --site tacc=http://<tacc-prom>:9090 --site uc=http://<uc-prom>:9090 \
    --profiles config/profiles/<service>.json \
    --duration 600 --label ramp-1

python3 scripts/run_ecocontinuum.py --gate always  ...   # Always-LLM arm
python3 scripts/analyze_recovery_runs.py runs/*ramp-1* runs/*always*
```

Each run writes `runs/<timestamp>-<label>-<id>/` holding `manifest.json` (config,
git revision, whether the tree was dirty), `observations.jsonl` (every detector
tick), `decisions.jsonl` (every recovery, successful or not), `energy.jsonl`,
`ledger.jsonl`, `summary.json` and `events.log`. Lines are flushed as they are
written, so a run killed partway keeps everything up to that moment.

## What is measured

| Metric | Where it comes from |
| --- | --- |
| Decision time, by path | `decisions.jsonl`, `decision_seconds` with `path` |
| Time to recovery | `recovery_seconds` on recoveries that restored the intent |
| Carbon | decision / reconfiguration / service, plus standing, in `summary.json` |
| Assurance | detector signals in `observations.jsonl`; outcome counts in `decisions.jsonl` |
| LLM cost | `llm_called`, prompt and output tokens per recovery |

`analyze_recovery_runs.py` reports carbon per *recovered* violation and always
beside the unresolved rate. Carbon per offered request is deliberately not
reported: it rewards a controller that drops work, which is the failure mode
Finding 3 documents.

`scripts/build_seed_profiles.py` regenerates the profile store from the
measured sweep. Every value in it is read from the run files.

## Design decisions worth knowing

**The gate reads coverage, nothing else.** Not controller load, not carbon
intensity, not a confidence score. For any violation the reason the LLM was or
was not called is a profile match, which the matcher records with its evidence
and with why each earlier profile was rejected.

**Unobserved is not zero.** A telemetry field that was never measured is
`None`, and `None` can never produce a profile match, so missing telemetry
surfaces as uncovered rather than as a confident misclassification. The
controller refuses to solve when the request rate is unobserved, instead of
treating the service as idle.

**Rejected LLM responses are charged.** The inference ran, so its energy is in
the ledger even though the recovery ends unresolved. The response is rejected
whole rather than repaired; repairing it would make the escalation path look
more capable than it is.

**CA types are read off the diff.** The model's Booleans gate what may change;
they can remain set when the chosen plan does not use them. What the plan
actually did is derived by comparing the target deployment with the current
one.

**Integer encoding.** CP-SAT is an integer solver, so rates are carried in
milli-requests per second and carbon in micrograms. Both are far finer than
the measurement error in the profiles they come from. Reported carbon is
recomputed from the chosen values in floating point, so the published number
does not depend on the encoding.

## Calibrated, and not yet

| Quantity | Status |
| --- | --- |
| Serving capacity and energy per request | Measured, two sites, Poisson arrivals |
| Worker idle power | Measured |
| Controller standing power, LLM call energy | Measured (Findings 1 and 2) |
| `pod_startup_joules` | **Not measured**, currently 0.0 |
| `cpu_request_millicores`, `memory_request_mib` | **Assumed**; the sweep ran one deployment configuration |
| Second CPU configuration | **Not profiled**, so CPU resize cannot be exercised against the seed file |
| Live Kubernetes actuation | Implemented across sites; **not yet exercised against the real clusters** |
| Envoy weighted routing | Implemented over file-based xDS; **not yet run against a real Envoy** |

Two consequences follow from the first gap and are worth stating plainly. With
startup energy at 0 J, re-placement appears free, so the re-placement margin
is the only thing preventing the solver from trading replicas between
equivalent workers; the demo sets a placeholder margin of 0.05 gCO2e for that
reason. And reconfiguration carbon in the ledger is a floor, not an estimate,
until that calibration runs.

## Scope

The controller does not provision workers, schedule network flows, resize
memory, scale in, or reduce CPU. Memory is a placement constraint. Carbon
variation influences which CA is chosen but never triggers a recovery.


## Running an experiment

Two processes. The load generator creates the violations; the controller
recovers from them. They meet at Prometheus.

**1. Envoy on the client VM.** Write the bootstrap once, then start Envoy:

```python
import json, pathlib
from ecocontinuum.routing import Backend, EnvoyFileRouter
r = EnvoyFileRouter([...], config_dir="deploy/envoy")
r.write_clusters()
pathlib.Path("deploy/envoy/bootstrap.json").write_text(
    json.dumps(r.bootstrap_config(), indent=2))
```

```
envoy -c deploy/envoy/bootstrap.json
```

Envoy watches `deploy/envoy/`, so the controller changes routing weights by
rewriting `lds.json`; no restart, no dropped connections. Files are renamed
into place, so Envoy never reads a partial config.

**2. Scrape the load generator.** Add to the Prometheus scrape config:

```yaml
- job_name: loadgen
  static_configs:
    - targets: ['<client-vm>:9095']
```

**3. Start the ramp.** The intent is what the client observes, so latency is
measured there:

```
python3 scripts/run_loadgen.py \
    --url http://127.0.0.1:10000/process --service video-pipeline \
    --linear 1 12 6 60 --label ramp-1
```

The ramp is open loop: departures follow a seeded schedule and do not wait on
replies. A closed-loop generator would throttle itself as the service slowed
and the overload being measured would never appear.

**4. Run each arm over the same ramp.** Both arms replay the same seed, so the
arrivals are identical and the difference is the gate:

```
python3 scripts/run_ecocontinuum.py --gate coverage \
    --service video-pipeline --threshold 1.0 \
    --site tacc=http://<tacc-prom>:9090 --site uc=http://<uc-prom>:9090 \
    --profiles config/profiles/video-pipeline.seed.json \
    --backends config/backends.local.json \
    --duration 600 --label coverage-ramp1

python3 scripts/run_ecocontinuum.py --gate always ... --label always-ramp1
python3 scripts/analyze_recovery_runs.py runs/*coverage-ramp1* runs/*always-ramp1*
```

Add `--dry-run` to exercise the whole loop, routing weights included, without
writing to any cluster.

Copy `config/backends.example.json` to `config/backends.local.json` and fill in
the node addresses and kubeconfig contexts; the `.local.json` form is
gitignored because it carries cluster addresses.
