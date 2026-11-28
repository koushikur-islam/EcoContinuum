# EcoContinuum final project: initial plan

This is a working plan for the final course project. The existing midterm
prototype, report, and measurements are retained. The new experiment is not yet
implemented or measured, and the design choices below can be revised after
checking the available Chameleon resources and project deadline.

## Research question

Can a controller use fewer LLM calls to address runtime QoS violations in
edge–cloud video processing while reducing operational carbon and preserving
service quality?

The answer can be positive or negative. In particular, fewer calls do not by
themselves establish lower total carbon or successful QoS recovery.

## Relationship to GateLLM

[GateLLM](https://www.researchgate.net/publication/406916788_Learning_When_to_Reason_Gating_LLM_Inference_for_Cost-Efficient_Serverless_Function_Scheduling_at_Scale)
routes serverless placement requests between a rule-based fast path and an LLM
using a learned classifier. The paper describes offline labels, online
adaptation, and an Azure-trace-driven simulation. It already studies LLM call
cost, decision time, job completion time, and SLO violations. A two-path gate
or QoS evaluation alone is therefore not a new contribution.

EcoContinuum's proposed *course-project extension* is to study a bounded QoS
recovery loop for checkpointable video jobs on geographically distributed
workers, and measure controller plus worker energy and estimated operational
carbon under different arrival patterns and model-serving conditions. This is
an application and measurement difference to investigate, not a claim of
literature-wide novelty. The initial rule-based gate is **inspired by**, not a
reproduction of, GateLLM's learned gate. A learned gate is an optional later
extension only if suitable labeled data and time are available.

GateLLM's abstract reports a 2.1% completion-time degradation, while its
results section reports 2.3%. We will cite its reported setup and use our own
measurements rather than treating its results as independently verified.

## Control path and scope

- **Workload:** independent, segmented FFmpeg jobs sharing the controller and
  execution workers. A segment boundary is an application checkpoint, not
  transparent live migration.
- **QoS:** a segment's end-to-end response time from its request arrival to its
  completion, including queueing and startup. Set a fixed deadline after a
  separate profiling run and use the same deadline across policies. Report
  failed and unfinished jobs separately rather than excluding them silently.
- **Event:** a segment exceeds its deadline. The controller collects the
  relevant worker and job state and considers an action for the next segment.
  Recovery is evaluated from subsequent observed service behavior, not merely
  from a valid recommendation.
- **Fast path:** a documented rule proposes an action for supported, observable
  conditions. The rule must use the same available information as the LLM and
  must be allowed to report an unresolved violation.
- **LLM path:** a fixed Qwen model receives the context of an eligible
  violation and recommends a cause and a supported corrective action. The
  controller validates reachability, capacity, checkpoint and deadline
  feasibility before acting. Invalid, timed-out, or unsupported outputs are
  recorded as unresolved; the LLM is not assumed to be correct.
- **Selective path:** use a valid fast-path action when the rule can handle an
  event; otherwise invoke the LLM. This initial routing rule does not estimate
  carbon payback, train a model, or claim calibrated confidence.

Controlled CPU contention and transfer delay are candidate scenarios. Their
final definitions, available actions, and ground truth must be established on
the actual testbed before comparison. A placement-only job with a numerical
carbon score is not enough to show that the LLM adds value.

## Policies and evaluation

All policies see the same workload inputs, arrivals, violation definition,
candidate workers, action set, and validation rules. For policies using an
LLM, the model, serving settings, and prompt are identical.

1. **Fast only:** use the deterministic rule; report unsupported cases.
2. **Always LLM:** call the LLM for every eligible violation.
3. **Selective:** use the fast rule when applicable and the same LLM otherwise.

The main measurements are total observed controller and worker energy and
estimated operational carbon, request completion and deadline-miss rates,
and QoS recovery. Also report decision latency (including p95), LLM calls,
invalid or rejected actions, action and handoff counts, and results separated
by violation type. Compare the LLM's actions and observed outcomes with the
fast path on repeatable matched scenarios; the LLM is not a ground-truth
oracle. Record how often the selected actions differ and whether that
difference changes the outcome.

Run the same saved arrival trace for every policy. The supplied generator
creates constant-rate Poisson, periodic bursts, or Gaussian-shaped arrival
rates with the same *expected* average rate; actual event counts vary. These
are synthetic arrivals, not a production trace or evidence of system scale.
Sweep arrival rate, number of services, and available workers; report the
observed queueing, throughput, failures, and response times. Increase workers
with fixed total work for a strong-scaling study, and increase work and workers
together for a weak-scaling study, only if the available infrastructure
supports those experiments. A request-rate sweep alone is a load test.

Repeat configurations with multiple seeds and runs, vary policy order, and
record uncertainty or the spread. Evaluate warm and cold model starts and
model residency separately when feasible. Do not claim batching or GPU-serving
results without actually measuring or clearly labeling a separate simulation.

## Measurement boundaries

- Measure non-overlapping host-level RAPL windows over the full experiment on
  controller and worker nodes, where available. Package and DRAM counters do
  not cover the complete machine and are not per-container meters. Record the
  available domains and measurement failures rather than substituting zero.
- Record raw energy as the primary observed value and separately report a
  documented idle-adjusted view. Model loading, warm idle residency, gate
  work, worker execution, and handoff work inside the measured windows count
  once. Do not add overlapping per-request RAPL windows or charge handoff
  energy a second time when already included in worker totals.
- Convert energy to carbon using a documented, timestamped Electricity Maps
  grid-region proxy for each site's location. Chameleon provides nodes and
  energy readings, not the grid-intensity values. Align energy and intensity
  in time; use a common recorded trace for policy comparisons. Record coverage
  and source limitations, and keep API credentials outside the repository.
- The main accounting covers measured IT domains. It does not claim to measure
  the network's electricity or full facility energy. Report handoff time and
  bytes; account for source/target work already captured by the node meters.

## First implementation milestones

1. Generate and preserve synthetic arrival traces with their seed and
   parameters. **Started:** `scripts/generate_arrivals.py`.
2. Establish which nodes, runtime versions, energy counters, and model-serving
   modes are available. Profile FFmpeg and define one defensible QoS deadline.
3. Implement a shared event/decision record, fast-only baseline, LLM path,
   selective route, and deterministic validator. Exercise them locally before
   deploying to the leased nodes.
4. Run matched real testbed trials, collect non-overlapping energy windows and
   outcomes, and analyze both carbon and QoS. Expand the load and serving
   experiments only after a correct end-to-end trial.

For reproducibility, retain the trace, seed, policy, model and image versions,
node specifications, time windows, experiment configuration, and raw result
files for every run. The final report should explain the design and experimental
pipeline, compare the policies, and report limitations and unexpected outcomes.
