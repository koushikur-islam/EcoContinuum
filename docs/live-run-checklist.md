# Running the live experiment

## Where each process runs

This matters more than it looks. Two of the reported results are measured
from the host the controller runs on.

| Process | Host | Why there |
| --- | --- | --- |
| Controller (`run_ecocontinuum.py`) | `eco-tacc-controller` | Decision energy and standing power are read from that host's RAPL and GPU counters. Run it anywhere else and those numbers silently become the characterized constants instead of measurements. |
| Ollama + Qwen2.5-3B | `eco-tacc-controller` | The LLM's energy is part of the controller's energy, and only counts if it is drawn on the measured host. |
| Envoy + load generator | client VM | The intent is a response time the client observes, so latency is measured where the requests originate. |
| Your laptop | nowhere | No route to the cluster-private Prometheus addresses, and no RAPL. Use it to drive over SSH. |

`preflight.py` warns when it cannot read RAPL, which is how you catch having
started the controller on the wrong host.

To check configuration from the laptop without running an experiment, tunnel
first:

```
ssh -L 9090:10.52.0.180:9090 -L 9091:10.140.81.65:9090 cc@129.114.109.244
python3 scripts/preflight.py --site tacc=http://127.0.0.1:9090 \
    --site uc=http://127.0.0.1:9091 ...
```

The RAPL warning is expected there and harmless; it is not harmless during a
real run.

`preflight.py` checks every dependency and refuses the run rather than
failing partway through a lease.

## Once, before the first run

**1. Topology.** Copy and fill in from `deploy/k3s/topology.env`:

```
cp config/backends.example.json config/backends.local.json
```

Set, per (worker, CPU configuration): the Deployment `name` and `namespace`,
the site, the Envoy backend `address` and `port` (the NodePort reachable from
the client VM), the kubeconfig `contexts` per site, and `initial_replicas` --
the placement every arm starts from.

Worker names must equal the Kubernetes node names exactly:
`eco-worker-tacc`, `eco-worker-tacc-2`, `eco-worker-uc`, `eco-worker-uc-2`.
Preflight compares them against what Prometheus reports and fails on a
mismatch, because a profile naming a node the cluster does not have makes
every actuation fail silently.

**2. Deployments.** One per (worker, CPU configuration), pinned with a node
selector and scaled to zero when unused. That is the only way a per-node
replica count is directly settable.

**3. Scrape the load generator.** On each site's Prometheus:

```yaml
- job_name: loadgen
  static_configs:
    - targets: ['<client-vm>:9095']
```

**4. Envoy on the client VM.**

```
python3 scripts/bootstrap_envoy.py --backends config/backends.local.json
envoy -c deploy/envoy/bootstrap.json &
```

**5. Model on the controller node.**

```
ollama pull qwen2.5:3b
```

## Every run

```
bash scripts/run_experiment.sh
```

That runs preflight, then the coverage arm and the always arm over the same
seeded ramp, resetting the placement between them, then the metrics report.
Override anything through the environment:

```
DURATION=900 RAMP="--linear 1 16 8 110" SEED=7 TAG=ramp-b \
  bash scripts/run_experiment.sh
```

## What makes the comparison valid

* **Same arrivals.** Both arms replay the same seed, so the request schedule
  is identical and a difference between them is the gate.
* **Same starting placement.** `reset_placement.py` runs before each arm, so
  the second does not inherit the first's scale-out.
* **Open-loop load.** Departures follow the schedule and do not wait on
  replies. A closed-loop generator throttles itself as the service slows,
  and the overload being measured never appears.
* **One variable.** Detector, telemetry, solver, constraints, ledger and
  energy accounting are shared; `--gate` is the only difference.

## What the always arm is, and is not

`--gate always` escalates every violation while keeping the bounded prompt and
still solving with CP-SAT. It isolates the gate. It is **not**
IntentContinuum-style, which also sends full continuum state and lets the
model choose the concrete action. Since prompt size drives escalation cost
(Finding 1), this arm understates the cost of always escalating. That is the
conservative direction, and the paper should say so.

## Before quoting carbon

`pod_startup_joules` is 0.0 in the seed profile because startup calibration
has not been run. Until it is, reconfiguration carbon is a floor rather than
an estimate and re-placement is under-penalized, which the re-placement
margin partly compensates for. Decision time, LLM cost, assurance and
standing power do not depend on it.

## If a run dies partway

Nothing is lost. Records are flushed per line, so every completed tick and
recovery is already on disk. Point the analyzer at whatever exists:

```
python3 scripts/analyze_recovery_runs.py runs/<whatever ran>
```
