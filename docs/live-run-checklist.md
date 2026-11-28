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

## Running the evaluation without a cluster

The trace-driven harness is the default way to produce evaluation numbers.
One command, on a host where Ollama serves qwen2.5:3b:

```
bash scripts/run_replay_suite.sh
```

It re-derives the environment's fidelity, generates the traces, replays both
arms over every trace and seed, and writes the analysis. A 12-minute trace
replays in about a second, so the only real time spent is the model
answering, and the arms differ in nothing but the escalation gate.

**What is measured and what is modeled.** Decision time, the LLM's token
counts, controller power and the coupling between them are measurements: the
solver and the model really run, and the loop's clock absorbs the real time
they take, so a decision that costs three seconds leaves the violation unfixed
for three seconds. Response time, time to recovery and service energy are
modeled. `artifact/analysis/replay-fidelity.json` says how far the model is
from the cluster on the runs it was not fitted on: about 1% below saturation
and at sustained saturation, and pessimistic by about half when a burst
arrives at an already-saturated worker. Headline numbers come from the traces
inside the validated regime; the bursty trace is sensitivity and carries that
table beside it.

**The environment does not share the solver's model**, by construction:
nothing in `replay.py` reads a `ConfigProfile`. Built from the profile, every
plan the solver proved optimal would have been feasible by construction and
the evaluation would have restated an assumption instead of testing one. Five
controller defects turned up in the first afternoon of replaying, each of them
present in the live runs and invisible there.

**What still needs the cluster.** The fidelity check above is what converts
this from simulation to validated simulation, and it rests on the
characterization runs already in `artifact/data/service/`. A handful of live
runs comparing measured recovery time against the model's would extend it to
the recovery path, which the current table does not cover. Until then, time to
recovery is a modeled quantity and should be reported as one.

## Why the run is configured the way it is

`scripts/run_arm.sh` carries these defaults. They are derived from
`config/profiles/video-pipeline.seed.json`, not chosen for convenience, and
changing one without re-deriving the others invalidates the run.

The profile holds three measured points for one replica alone on a 14-core
TACC worker: p95 0.675 s at 0.2 req/s, 0.681 s at 1 req/s, 1.995 s at 4
req/s, all at completion ratio 1.0.

**T = 2.0 s.** `ConfigProfile.serving_capacity` returns the highest *measured*
rate whose p95 meets the intent; it does not interpolate. So the intent
selects which sample counts as capacity, and a tight intent discards the
useful ones. At T = 1.0 s a replica is worth 1 req/s and the two workers
together are worth 2 req/s, so every violation above 2 req/s is provably
infeasible and the run records nothing but `no_plan`. At T = 2.0 s a replica
is worth the measured 4 req/s and the pair is worth 8 req/s, which leaves a
band wide enough to violate in, recover in and verify in. T = 2.0 s is about
three times the unloaded p95, so a violation means real queueing rather than
tail jitter.

**Ramp 1 → 7 req/s, four stages of 75 s.** Violation begins near 4.2 req/s
and two replicas hold to 8 req/s, so the ramp climbs into the recoverable
band and stops short of the ceiling. The first two stages are quiet by
design: they establish that the controller does not act on a healthy service.

**One replica per worker.** The profile was measured with a single replica
alone on the node. Four replicas fit the node's CPU request but were never
characterized, and left at the default cap the solver stacks three on one
worker and claims 12 req/s of capacity that no measurement supports.
Constraining placement to one replica per worker keeps every replica in the
condition it was profiled in, at the cost of making scale-out from one
worker to two the only corrective action the single site can exercise.

**Five repetitions per arm.** A run produces one violation and therefore one
recovery, so decision time, recovery time and carbon need repetitions rather
than a longer run. Repetition *i* of both arms replays seed 42 + *i*, so the
two arms see identical arrival sequences.

## Why a node can be missing from the solver's options

Every node in the cluster appears in the worker set, the k3s server included.
Only a profiled worker reaches the solver: it needs the zone, the idle power
and the per-replica capacity, and only a worker named in the topology has a
Deployment pinned to it to actuate. The loop drops anything else and writes
one line to `events.log` naming it, so the omission is in the record.

## If a run dies partway

Nothing is lost. Records are flushed per line, so every completed tick and
recovery is already on disk. Point the analyzer at whatever exists:

```
python3 scripts/analyze_recovery_runs.py runs/<whatever ran>
```
