# EcoContinuum architecture

## Objective

Run the same containerized job/service request at either the cloud or edge
worker, make an explicit placement decision on the controller, and maintain a
reproducible per-invocation energy and carbon record.

LowCarb is the existing research scheduler we will adapt; it is not copied into
this repository and it is not treated as a deploy-as-is distributed system.
EcoContinuum supplies the two-site worker adapter, real measurement path,
site-specific carbon data, and experiment ledger around it.

This is a two-site experimental adaptation, not a reproduction of LowCarb's
40-node AWS evaluation and not a claim that EcoContinuum is the first system to
charge a scheduler's inference cost. The LowCarb paper already describes that
accounting; our experiment must measure what the released artifact and our
deployment actually do.

```mermaid
flowchart LR
    Client[Job / service request] --> Controller[Controller\npolicy + ledger]
    Controller -->|placement decision| Cloud[Cloud worker\nDocker job]
    Controller -->|placement decision| Edge[Edge worker\nDocker job]
    Cloud -->|status, timing, energy| Controller
    Edge -->|status, timing, energy| Controller
    CI[Per-site carbon traces] --> Controller
    Controller --> Results[Invocation ledger\nreproducible results]
```

## Scope for the first prototype

The controller is a separate machine. The cloud and edge machines are the two
initial execution actions. A request is a bounded, restartable containerized
execution; it is not a claim of transparent live migration of an arbitrary
long-running process.

The initial policy will be deterministic and explainable. It will use measured
or profiled energy, current per-site carbon intensity, availability, and a
latency/SLO constraint to choose cloud or edge. This establishes a trustworthy
data path before DQN training is introduced.

LowCarb integration comes after the data path works. Its DQN will be placed
behind the same policy interface, with exactly two actions (cloud and edge),
rather than treating the original artifact's AWS server-type actions as if they
were remote nodes.

## Measurements and units

Every completed invocation must retain the following separately:

| Category | Required fields |
| --- | --- |
| Identity | invocation ID, workload/image digest, selected site, policy version, Git revision |
| Timing | request, queue, cold start, execution, transfer, and completion timestamps |
| Energy | observed node joules, idle baseline joules, dynamic joules, network estimate if enabled |
| Carbon | per-site carbon intensity, operational carbon, optional embodied allocation, total carbon |
| Decision | candidate sites, input estimates, selected action, reason, and policy latency |

Energy is stored in joules internally and converted using `3,600,000 J = 1 kWh`.
Operational carbon is `dynamic_energy_kWh * carbon_intensity_gCO2e_per_kWh`.
The shared accounting functions deliberately keep idle subtraction and network
energy visible rather than hiding them in a single opaque total.

## Non-negotiable deployment rules

- Do not commit SSH keys, API tokens, private IP addresses, raw measurements,
  local DQN checkpoints, or the downloaded LowCarb artifact.
- Do not use the reference artifact's supplied Compose topology unchanged: its
  `localhost` worker assumptions are not valid across the controller and two
  remote nodes.
- Do not report host-wide RAPL/IPMI energy as a container measurement without
  recording the observation window and idle baseline.
- Do not enable DQN training until a repeatable baseline dataset exists.
- Every experiment run must record the Git revision and configuration snapshot.

## Build sequence

### Phase 1 - shared contracts and accounting

Create configuration templates, energy/carbon primitives, and local unit tests.
This is the current phase.

### Phase 2 - worker contract

Create one small authenticated worker service per execution node. It must expose
health, capability, invoke, and invocation-status endpoints; return truthful
failure states; and report lifecycle timing plus raw energy observations.

### Phase 3 - controller and baseline policy

Add a controller service that performs health checks, reserves capacity, chooses
between cloud and edge, dispatches work, and writes durable JSONL or SQLite
invocation records.

### Phase 4 - measured experiments

Connect the validated IPMI collection method, replay per-site carbon traces,
profile the selected workload on both sites, and run repeatable fixed-placement
and carbon-minimum baselines.

### Phase 5 - LowCarb policy integration

Adapt the published policy behind the controller interface. Persist its state,
actions, rewards, and model revision separately from measurement data. Compare
it fairly against the same workload, event stream, and energy accounting.

## Definition of done for Phase 1

- A developer can calculate idle-subtracted operational carbon from a recorded
  energy window without needing a live Chameleon node.
- Inputs and units are explicit and covered by unit tests.
- A no-secret site configuration template describes the controller, cloud, and
  edge roles.
- No deployment, external artifact copy, or DQN training is performed.
