# EcoContinuum project handoff

Updated: 2026-11-27

This file is the starting context for a new Codex chat. It records the current
research direction, measured evidence, limitations, testbed state, and the
next writing task. Read this file before changing the paper or running new
experiments. Older midterm material is historical context, not the current
design.

## Immediate task for the next chat

Do **not** rerun experiments or redesign figures yet. First finalize the heart
of the paper in the user's natural, direct writing style:

1. Characterization and Design Principles.
2. EcoContinuum System Design.
3. Implementation and Evaluation Methodology.

Keep the paper focused jointly on operational carbon and service performance.
Carbon is the sustainability objective; QoS recovery is the performance
requirement. NCAR is now active as the third site-local K3s cluster. The next
physical-testbed step is to profile its performance and package-energy boundary
before including it in comparative evaluation.

Suggested first prompt in the new chat:

> Read `PROJECT_HANDOFF.md`, inspect the current repository, and continue the
> EcoContinuum conference paper. First finalize Characterization and Design
> Principles, System Design, and Methodology. Do not rerun experiments or
> redesign figures yet.

## Current paper framing

EcoContinuum studies carbon-aware runtime assurance for geographically
distributed services. An IntentContinuum-style LLM performs root-cause
analysis (RCA) and corrective-action (CA) generation after a QoS violation.
Whole-context LLM reasoning consumes measurable energy, adds decision delay,
and can queue when many services violate their objectives. Corrective actions
also change where and how the service executes, so they affect future service
energy, carbon, and QoS.

EcoContinuum is a **solver-first controller with explicit LLM escalation**:

- Supported violations are mapped to a bounded set of corrective actions.
- A deterministic optimizer filters actions by QoS, capacity, reachability,
  and recovery constraints.
- Among QoS-feasible actions, it selects the action with the lowest estimated
  operational carbon over a defined recovery horizon.
- If the violation is unsupported or the feasible action set is empty, the
  controller invokes the LLM for RCA and CA generation.
- A deterministic validator checks an LLM recommendation before actuation.

This removes the circularity of the old midterm payback gate. EcoContinuum does
not predict whether an LLM recommendation will be worthwhile. It escalates
only when the supported action model cannot produce a feasible correction.

## Primary research question

> Can solver-first, LLM-assisted runtime assurance reduce total operational
> carbon while maintaining QoS recovery under dynamic service and violation
> loads?

The paper must evaluate carbon and performance together. It should not become
only an LLM-latency or scheduler-scalability paper.

## Core outcomes and terminology

Use these terms consistently:

- **Application-request arrivals:** requests sent to the managed service.
  These determine worker load, service latency, energy, and QoS.
- **Violation-event arrivals:** QoS violations delivered to the runtime
  controller across managed services. These determine controller queueing,
  LLM load, decision time, and recovery scalability.
- **Decision time:** violation detection to corrective-action selection.
- **Time to recovery:** violation detection to observed QoS restoration.
- **QoS degradation:** magnitude and duration of the SLO violation, preferably
  reported as the area above the normalized SLO threshold.
- **Operational energy:** measured controller, worker, and reconfiguration
  energy within non-overlapping boundaries.
- **Operational carbon:** measured energy multiplied by a timestamped regional
  grid-carbon-intensity proxy.

The main experimental outcomes are:

1. Total operational carbon, with controller, reconfiguration, and service
   components separated.
2. Total energy using the same component breakdown.
3. Decision time and controller queueing delay.
4. Time to recovery and recovery success within the deadline.
5. QoS degradation during recovery.
6. LLM calls per violation, invalid actions, and unresolved violations.

## Carbon and QoS formulation

The intended accounting boundary is

```text
C_total = C_controller + C_reconfiguration + C_service.
```

`C_service` includes service operation while waiting for recovery. This is the
link between control-plane performance and sustainability: delayed recovery
can leave a service overloaded, retrying, overprovisioned, or otherwise
energy-inefficient for longer.

For controller state `x`, let `A(x)` be the supported actions. The feasible set
contains only actions predicted to satisfy the response-time SLO, resource
capacity, reachability, and recovery-deadline constraints:

```text
A_feasible(x) = {a in A(x) : QoS, capacity, reachability, and recovery
                                  constraints hold}.
```

If the set is nonempty, select the minimum-carbon feasible action:

```text
a* = arg min C_total_hat(a), for a in A_feasible(x).
```

If no supported diagnosis exists or `A_feasible(x)` is empty, escalate to the
LLM. The LLM is retained for ambiguous and unsupported cases; it is not treated
as an oracle and cannot actuate directly.

## Current design principles

The characterization should lead directly to these principles:

1. **Bound the LLM context.** Raw whole-continuum state increases prompt size,
   decision energy, operational carbon, and decision time.
2. **Resolve supported violations without an LLM.** Deterministic diagnosis
   and optimization handle violations inside the supported model; the LLM is
   reserved for unsupported or infeasible cases.
3. **Treat QoS as a feasibility requirement.** Carbon reduction cannot justify
   an action that fails to restore service QoS within the recovery requirement.
4. **Minimize carbon among QoS-feasible actions.** Account jointly for worker
   energy, grid intensity, and reconfiguration rather than selecting the
   cleanest grid or fastest worker alone.
5. **Account for the complete recovery path.** Controller inference,
   reconfiguration, service execution, and service energy while waiting for
   recovery must not overlap or disappear from the ledger.
6. **Remain stable under violation bursts.** Bound concurrent LLM work, avoid
   overlapping recovery actions for one service, and expose queued, late, and
   unresolved violations.

These are design requirements motivated by the current data. The current data
do not yet prove EcoContinuum's end-to-end effectiveness.

## What has been measured

### LLM controller characterization

Run directory:

`runs/llm-motivation-20261126T054056Z/`

Summary:

`runs/llm-motivation-20261126T054056Z/analysis/summary.json`

The experiment used real Qwen2.5-3B inference through Ollama on the TACC
controller with two NVIDIA Tesla P100 GPUs. Energy includes CPU-package and
DRAM RAPL plus both GPUs. Inference energy is reported above measured
model-loaded idle.

The 10, 100, and 300 conditions are **synthetic continuum node-state entries
inside a real LLM prompt**, not physical Chameleon nodes. The generator is in
`scripts/profile_llm_control.py`. Use “continuum-state entries” or “synthetic
node-state context” in the paper, not “300 real nodes.”

| Context | Mean prompt tokens | Mean decision time | Marginal energy/call |
| --- | ---: | ---: | ---: |
| 10 entries | 1,115 | 1.58 s | 0.229 kJ |
| 100 entries | 10,060 | 9.07 s | 1.524 kJ |
| 300 entries | 29,967 | 34.32 s | 5.921 kJ |

At the recorded TACC intensity of 392.86 gCO2e/kWh, these correspond to about
0.025, 0.166, and 0.646 gCO2e per decision, or about 25, 166, and 646 gCO2e per
1,000 decisions. Treat this as snapshot-based carbon conversion: the stored
Electricity Maps observation was not exactly time-aligned with the LLM run.

The prompt representation uses about 100 tokens per node-state entry. A raw
10,000-entry snapshot is therefore roughly one million tokens. Its prompt size
can be calculated, but its latency and energy must be labelled as projected or
infeasible rather than measured unless actually processed.

Loaded versus unloaded model idle differed by only 3.18 W in one short
measurement. This is a deployment observation that requires repetition, not a
universal claim. One hundred-entry concurrent cases were also measured, but
“request concurrency” is a serving microbenchmark rather than the paper's main
scalability axis. Move it to a sensitivity study or appendix unless it becomes
necessary later.

### Managed-service characterization

Run directory:

`runs/service-motivation-20261126T054721Z/`

Summary:

`runs/service-motivation-20261126T054721Z/analysis/summary.json`

The same containerized OpenCV and FFmpeg video pipeline ran at TACC and UC.
The workload was tested at 0.2, 1, and 4 requests/s under three seeded arrival
processes:

- Constant-rate homogeneous Poisson.
- A Gaussian-shaped nonhomogeneous Poisson surge.
- Periodic burst-shaped nonhomogeneous Poisson arrivals.

The shapes have the same expected mean rate. They are synthetic application
arrivals, not production traces and not controller violation arrivals.

Observed incremental energy per successful request:

- TACC: approximately 10.67--15.56 J.
- UC: approximately 19.72--36.23 J.

At 4 requests/s:

- TACC completes 89.3--100% of requests across the three patterns.
- UC completes 56.3--83.7%.

UC had lower regional grid intensity in the recorded snapshot, but TACC used
substantially less worker energy and therefore had lower carbon per successful
request. This supports the claim that grid intensity alone is insufficient;
proper placement minimizes `energy x carbon intensity` subject to QoS.

The current service runs are short, with only 7--9 requests in some low-load
cases and one run per condition. They are calibration-quality evidence, not
conference-final statistical results.

### Cross-layer comparison

`runs/motivation-comparison-20261126T061000Z/analysis/energy-comparison.json`

This file compares controller inference energy with service-request energy.
Use it carefully because the measurement boundaries differ: controller
CPU/DRAM plus GPUs versus worker CPU/DRAM. It is useful for scale and
accounting motivation, not for claiming model-only or full-node energy.

## What the current evidence supports

The current measurements are sufficient to motivate and write these
observations:

1. IntentContinuum-style LLM control has measurable, context-dependent
   decision time, energy, and operational carbon.
2. Site, demand, and worker efficiency jointly affect service QoS, energy, and
   carbon.
3. A lower regional grid intensity does not necessarily produce lower service
   carbon.
4. Carbon optimization must be constrained by QoS; low carbon per successful
   request does not compensate for failed or late requests.

The current measurements do **not** establish:

- That solver-first recovery preserves Always-LLM recovery quality.
- That an LLM improves ambiguous cases.
- That a corrective action restores QoS.
- That migration or scaling reduces net carbon.
- That EcoContinuum reduces total carbon against a baseline.
- That the controller scales under real violation-event load.

## Required conference-level characterization

Do not manufacture visual variation. Conference-quality figures must come
from repeated measurements and controlled independent variables.

### 1. LLM assurance cost

Independent variables: continuum-state entries/prompt tokens, model size,
RCA-only versus CA-only versus joint RCA--CA prompt, and serving state.

Dependent variables: decision time, marginal energy, operational carbon,
throughput, valid-response rate, and context-window feasibility.

The main scalability axis should eventually be managed services, violation
arrival rate, controller queueing, or continuum-state size. Local “request
concurrency” should not be the headline axis.

### 2. Site energy--performance--carbon profile

Independent variables: TACC/UC/NCAR, workload, normalized offered load, and
carbon-intensity window.

Dependent variables: P95 service latency, throughput/success, energy per
successful request, and carbon per successful request.

Use steady Poisson load to build site profiles; do not cross every workload,
site, load, and arrival shape unnecessarily.

### 3. Runtime assurance under violation load

Independent variables: number of managed services, violation-event rate,
Poisson/Gaussian-surge/bursty/trace-driven arrivals, and the fraction of
supported versus ambiguous violations.

Dependent variables: controller queueing, decision time, time to recovery,
QoS degradation, recovery success, controller carbon, service carbon while
waiting, and LLM calls per resolved violation.

This integrated Always-LLM characterization is the missing submission-gate
result. It must show how control delay and inference energy translate into
both QoS and carbon under scale.

For final results, use multiple seeds and repetitions, randomized policy order,
longer or fixed-count request windows, and uncertainty intervals. The present
4--8 LLM calls and short service trials are insufficient for final inference.

## Required policy baselines

All policies must see the same saved workload and violation traces, candidate
actions, constraints, and validation rules.

1. **Always-LLM:** invokes the LLM for every eligible violation.
2. **Always-LLM with overload fallback:** uses the optimizer when the LLM queue
   is saturated or its decision deadline expires. This is a strong baseline;
   it sheds by controller load rather than by action-model coverage.
3. **Solver-only:** resolves supported violations and reports unsupported
   cases.
4. **QoS-only optimizer:** selects the fastest feasible corrective action.
5. **Carbon--QoS optimizer:** selects the lowest-carbon QoS-feasible action
   without LLM escalation.
6. **EcoContinuum:** carbon--QoS solver first; validated LLM escalation only
   when unsupported or infeasible.
7. **Offline oracle escalation:** reference bound that knows which cases
   require the LLM, if feasible to construct.

RLSA is close related work but not a direct replacement baseline: it learns
when decentralized scheduling bidders should invoke an LLM and optimizes
makespan, balance, and inference-latency cost. EcoContinuum must explicitly
contrast runtime QoS recovery, measured operational carbon, carbon-aware
corrective actions, and escalation on supported-model feasibility. Do not
claim generic LLM gating as novel.

## Testbed state

The active deployment currently has six Chameleon bare-metal nodes across
three sites:

- TACC: `eco-tacc-controller`, `eco-worker-tacc`, `eco-worker-tacc-2`.
- UC: `eco-worker-uc`, `eco-worker-uc-2`.
- NCAR: `eco-worker-ncar` (AMD EPYC 4545P, 16 cores, 60 GiB RAM).

The controller is co-located with the TACC workers. TACC is the experimental
edge/control site; UC and NCAR are remote
HPC/cloud-role sites. These are experimental roles, not claims that one
Chameleon facility is intrinsically “edge” or “cloud.”

Controller locality is a confounder for end-to-end latency. Report separately:

- Worker execution time.
- Controller decision and queueing time.
- Controller-to-worker communication.
- Corrective-action deployment time.
- End-to-end time to recovery.

The site mapping is in `config/site-mapping.json`:

- TACC -> Electricity Maps `US-TEX-ERCO`.
- UC -> `US-MIDA-PJM`.
- NCAR -> `US-NW-PSCO`.

These are coordinate-derived regional grid proxies, not facility-specific
power contracts. Chameleon provides compute nodes and energy counters;
Electricity Maps provides grid-carbon-intensity estimates.

K3s topology and procedures are documented in
`docs/multicluster-testbed.md`. TACC, UC, and NCAR are separate clusters; the
design does not stretch one pod network across sites. The workload is a
three-service video pipeline with a gateway, OpenCV analysis, and FFmpeg H.264
transcoding. Prometheus records request metrics, and a RAPL exporter exposes
node-level CPU-package and DRAM counters.

## Arrival-process implementation

`src/ecocontinuum/arrivals.py` implements reproducible seeded traces:

- Homogeneous Poisson.
- Gaussian-shaped nonhomogeneous Poisson.
- Periodic burst-shaped nonhomogeneous Poisson.

The nonstationary shapes are normalized to the same expected mean arrival rate.
For the paper, call them “Poisson,” “Gaussian-shaped surge,” and “periodic
bursty arrivals.” Add a production trace or a trace-driven scalability layer
later; do not describe the synthetic inputs as production data.

Trace-driven scale should calibrate a simulator or replay model with real
Chameleon distributions for LLM latency/energy, worker energy/performance,
network delay, and corrective-action duration. It is acceptable to simulate
10--10,000 services or logical resources when clearly distinguished from the
five/three-site physical deployment.

## Paper structure

Use a compact LowCarb/HolyDiver-style systems structure:

1. Introduction.
2. Characterization and Design Principles.
3. EcoContinuum Design.
4. Implementation and Evaluation Methodology.
5. Evaluation.
   - Effectiveness.
   - Reasons behind effectiveness.
   - Scalability under dynamic load.
   - Robustness and sensitivity.
6. Related Work.
7. Conclusion.

Current compact draft:

`reports/EcoContinuum_Compact_Draft.tex`

Compiled preview:

`reports/EcoContinuum_Compact_Draft.pdf`

Current compact motivation figures:

- `reports/figures/motivation-llm-controller-compact.pdf`
- `reports/figures/motivation-workload-carbon-compact.pdf`

These figures are preliminary. Do not redesign them until NCAR and repeated
measurements are available. The request-concurrency panel is not intended as
the final scalability result.

The current draft has unresolved citations because a complete
`references.bib` is not yet present. Required related work includes
IntentContinuum, Intent Engine, CarbonEdge, LowCarb, RLSA, GateLLM if cited,
and relevant sustainable LLM/agent orchestration work. Citation entries must
be verified from primary sources rather than invented.

## Intended final compact figures

1. **LLM assurance carbon and context scale:** prompt tokens, decision time,
   marginal energy/carbon, and context-window feasibility versus continuum
   state size.
2. **Three-site heterogeneity:** service time, energy, and carbon across TACC,
   UC, and NCAR for multiple workloads/carbon windows, marking performance- and
   carbon-optimal sites.
3. **Joint policy result:** columns for Poisson, Gaussian-shaped surge, and
   bursty violation arrivals; rows for P95 decision time, time to recovery,
   recovery success/QoS degradation, and total operational carbon.
4. **Scalability:** managed services or violation rate versus controller
   queueing, P95 recovery time, unresolved/late violations, LLM calls, and
   total carbon.
5. **Accounting/ablation:** controller, reconfiguration, and service-carbon
   breakdown plus solver coverage and escalation reasons.

Do not make the figures look variable by manipulating axes or inventing data.
Variation must come from heterogeneous hardware, workloads, carbon windows,
load, and policy behavior.

## Measurement rules that must not be lost

- Keep raw energy as the primary measured result; report idle-adjusted energy
  separately.
- Controller inference energy is measured above model-loaded idle. Also report
  full controller energy over each complete policy experiment.
- Do not add overlapping RAPL windows or count reconfiguration work twice.
- RAPL CPU-package and DRAM counters are not full-machine or per-container
  meters.
- GPU energy is measured separately on the controller.
- Do not mix RAPL and DCMI measurements into one total unless their domains and
  overlap are explicitly resolved.
- Align Electricity Maps data with energy intervals for final carbon results,
  or label a controlled replay/snapshot explicitly.
- Report unfinished, timed-out, invalid, and failed requests; do not silently
  exclude them from per-success results.
- Preserve exact traces, seeds, image/model versions, configuration, raw logs,
  and analysis outputs under `runs/`.

## Writing style and user preferences

- Use direct, natural academic language resembling the user's writing voice.
- Prefer “we,” “our system,” and concrete statements.
- Keep sentences short and logically connected.
- Avoid generic AI-written phrases, inflated novelty claims, and unnecessary
  formalization.
- Explain every term before using it, especially “LLM call,” “violation
  event,” “decision time,” and “time to recovery.”
- Use equations only when they make the mechanism easier to understand.
- Keep tables and figures compact and information-dense, following the visual
  approach of LowCarb and HolyDiver.
- Do not remove previously settled technical details merely to shorten text.
- Be explicit about what is measured, replayed, projected, simulated, or still
  planned.

## Reference papers available locally

- LowCarb:
  `/Users/koushikur/Downloads/LowCarb_Carbon-Aware_Scheduling_of_Serverless_Functions.pdf`
- HolyDiver:
  `/Users/koushikur/Downloads/HolyDiver_camera_ready (1).pdf`
- IntentContinuum:
  `/Users/koushikur/Documents/SDC Lab/MicroIntent/References/2504.04429v1.pdf`

The user wants the precision and compact design/evaluation presentation of
LowCarb and HolyDiver, while keeping the current EcoContinuum contribution and
natural writing tone.

## Repository cautions

- The worktree contains many user-created and untracked project files. Do not
  discard, reset, or overwrite unrelated work.
- Midterm materials are preserved under `archive/midterm/` and should remain
  separate from the final-project artifact.
- Do not expose API keys, kubeconfigs, cluster tokens, private carbon logs, or
  other credentials in committed files or paper artifacts.
- Older documents such as `docs/coursework-project-plan.md` still describe an
  earlier “fast path/selective” framing. Use this handoff and the current
  solver-first, feasibility-triggered escalation design as authoritative.

## Next-chat completion criterion

Before running the next experiment, the new chat should produce a coherent
paper core in which:

1. Every characterization observation maps to a design principle.
2. Every design principle maps to a mechanism in EcoContinuum.
3. Every mechanism maps to a baseline, metric, and planned experiment.
4. Carbon and QoS are evaluated jointly rather than in separate stories.
5. Current evidence and missing evidence are clearly distinguished.
