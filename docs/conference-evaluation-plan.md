# EcoContinuum: conference-oriented research and evaluation plan

Working scope, 25 November 2026. This is a proposal and experiment plan, not a
claim that the complete controller has been implemented, that a baseline has
failed, or that the proposed system is novel throughout the literature.

## Question and system boundary

Can selective LLM-based recovery and carbon-aware corrective placement reduce
the operational carbon of a service assurance system while maintaining QoS
recovery under changing load?

The system handles detected response-time violations for containerized video
processing services on heterogeneous workers. It records controller and worker
energy. The initial deployment is one controller and four workers at TACC and
UC; a third site may be added when its lease is active. It is not a production
edge fleet or a large physical cluster. Multiple service instances and incident
requests on these nodes do not count as additional physical nodes.

The controller has two potential levers:

1. Handle a known, well-defined violation without invoking the LLM. Escalate an
   unsupported, ambiguous, infeasible, or unresolved violation to the LLM.
   Always monitor for recovery and record failures.
2. For a supported action with multiple feasible targets, select a target that
   is predicted to meet the response-time requirement and has lower estimated
   carbon over the same planning horizon. Include resource availability and
   relevant action and startup work; avoid counting any energy twice.

The LLM retains root-cause analysis and corrective-action generation. Validate
its proposed action before execution. A recommendation is not proof that the
incident is fixed. The initial design does not rewrite an LLM-selected target
to make its answer carbon-aware. The carbon-aware action selector therefore
applies to the lightweight path; its scope must be stated in the paper.

The gate does not predict LLM payback. Its decision is based on whether a
supported lightweight action is appropriate, not on an assertion that an LLM
call can or cannot repay its own carbon cost. Define the supported rules,
required evidence, timeouts, escalation, and recovery criteria before testing.
Do not call a hand-written rule a calibrated confidence model.

## Prior work and candidate contribution

- [IntentContinuum](https://arxiv.org/html/2504.04429) uses GPT-4o for both
  diagnosis and corrective recommendations in its assurance loop. We have not
  measured its cloud model's energy or shown that its controller collapses.
- [RLSA](https://sc26.supercomputing.org/proceedings/workshops/workshop_pages/ws_worksp128.html)
  learns to choose an LLM bid or a surrogate bid in multi-agent workflow
  scheduling. Selective LLM use in scheduling is not itself new. Its problem,
  action, and evaluation differ from running-service recovery, but it remains
  close related work. Its large multi-site FABRIC evaluation uses a mock bidder;
  it also contains separate real-LLM experiments.
- [CarbonEdge](https://arxiv.org/html/2502.14076v2) already optimizes
  carbon-aware placement subject to latency and capacity, including a batched
  OR-Tools implementation. A solver or carbon-aware placement alone is not a
  novel claim.
- [CASCA](https://arxiv.org/abs/2602.12875) supports carbon-aware SLO management
  and evaluates service reconfiguration. Joint sustainability and QoS for
  service management are not new on their own.
- [Eco-FinOps](https://www.frontiersin.org/journals/artificial-intelligence/articles/10.3389/frai.2026.1861514/full)
  combines deterministic diagnosis with an optional language-model remediation
  component for a different cloud-resource waste problem. It is another reason
  not to claim that hybrid sustainability-aware management is unprecedented.

The candidate systems contribution is an integrated, measured recovery loop:
handling supported violations with QoS-constrained, carbon-aware actions,
retaining LLM diagnosis and action generation for other incidents, and
evaluating controller and service carbon together under load. If multiple
simultaneous incidents compete for limited worker capacity, the action selector
may plan them jointly. A constraint solver is one implementation option; whether
joint planning improves outcomes over simpler rules is an empirical question.
This positioning requires a broader prior-art review before submission.

## Existing evidence and what is missing

- `runs/20261125T235236Z-f57db96c/` contains three successful randomized
  synthetic FFmpeg profiles per active worker. The same 30-second synthetic
  video input was encoded as fast as possible, with output discarded; elapsed
  wall time was about 6–7 seconds. These are CPU-package and DRAM measurements
  for the whole host, including idle and Docker startup, not per-container
  energy or a real end-to-end service.
- The run has time-aligned Electricity Maps regional carbon estimates in its
  local, private-carbon directory. Those estimates cover the measured worker
  domains only, not the controller, network, or facility. They are not evidence
  of actual scheduling savings. Check the provider's terms before sharing data
  or derived artifacts.
- `runs/setup-20261125/logs/controller-inference-smoke.log` records a successful
  Qwen 2.5 3B GPU smoke test. It does not contain an RCA/CA workload or an
  inference energy comparison.
- The new runtime assurance loop, shared load driver, optimizer, action
  validator, and end-to-end evaluation are not yet implemented. The released
  IntentContinuum software is not a drop-in Docker/FFmpeg controller.

## Baselines and attribution

1. **Always-LLM:** call the LLM for every eligible incident.
2. **QoS fast path + LLM:** handle supported incidents with a QoS-oriented rule;
   send other incidents to the same LLM. This isolates the gate's effect
   relative to Always-LLM, subject to the policies' different trajectories.
3. **EcoContinuum:** use the same gate and LLM, but choose among feasible fast
   actions using estimated carbon. Comparing with policy 2 tests the placement
   choice on the fast path.
4. **Optimizer only:** use the same carbon-aware lightweight recovery without
   LLM escalation; count unsupported and unresolved incidents. This tests
   whether the LLM adds value.
5. **QoS-oriented non-LLM baseline:** a strong rule or compatible autoscaler,
   using available telemetry and the same supported action space. This tests
   whether the whole LLM-based design is needed.

Use the same model, prompt, serving configuration, incident detector,
deduplication, action validation, and candidate action definitions across the
controlled LLM comparisons. Policies start with the same external workload,
fault schedule, carbon trace, and initial conditions; their telemetry and
incidents may diverge once actions are applied. Compare runs and outcomes,
not just call counts.

A local Qwen implementation is an **IntentContinuum-inspired adaptation**, not
the unmodified GPT-4o system. If the authors' original implementation is run,
identify what is faithfully reproduced. Hosted GPT-4o's inference energy is
outside our testbed measurement boundary; do not present it as measured local
carbon. An initial LLM-free fast path cannot by itself establish the value of
LLM RCA/CA: include incidents beyond the lightweight rules and compare observed
actions and recoveries.

Because carbon-aware correction is currently confined to the fast path, this
baseline set is not a full gate-by-placement factorial design. Do not claim an
independent placement treatment on Always-LLM incidents unless a separately
defined placement intervention is actually applied there and its impact on the
reference action is disclosed.

## Experiments

### 1. Characterize the LLM controller

Use representative, documented RCA-and-action prompts rather than a short
`OK` smoke test. Measure fixed warm-model and cold-model conditions; use
sequential and concurrent requests, and a genuinely supported batched serving
configuration if available. Record input/output tokens, load time, queue time,
inference time, failures, host CPU/DRAM energy, GPU-board power samples, and
idle residency over non-overlapping intervals. Compare identical, documented
windows with and without requests. Vary request rate relative to measured
throughput. This determines whether avoided calls yield measurable energy or
carbon savings under each serving setup; linear per-call extrapolation is not
evidence of real large-scale emissions.

### 2. Establish recovery and placement behavior

Implement one real containerized video service and a fixed response-time SLO.
Start with a controllable overload case where a documented action can fix the
problem, and an ambiguous case requiring richer diagnostic information. Define
injection, ground truth, available actions, monitoring intervals, and recovery
verification in advance. Show whether both the rule and LLM identify and fix
the supported cause, and whether the LLM actually helps on the other cause.
Measure data/input availability, restart or transfer time, and target capacity.
Do not call a segment-boundary restart live migration.

For each supported alternative, estimate comparable action-plus-service carbon
over a documented horizon using the worker energy profiles and regional grid
signals. Validate predicted response times and carbon against observed
outcomes. Include a fastest-feasible or QoS-oriented placement baseline and a
carbon-aware non-LLM baseline. One site is not assumed cleaner at all times.

### 3. Run matched multi-service experiments

Replay the same seeded service-arrival and fault-injection inputs under each
policy, with repeated runs and policy order varied. Evaluate low load, near
the measured controller capacity, overload, and bursts. Poisson, bursty, and
Gaussian-shaped arrival rates are synthetic scenarios, not production traces;
they do not directly specify the detected violation rate. Measure actual
detected and coalesced incidents, queue depth, throughput, calls, rejected or
timed-out actions, and recovery outcomes. Report the number of physical nodes,
logical services, and load separately.

Use real application and controller runs for end-to-end claims. If larger
logical scales use trace replay or simulation, label that separately and
validate the model against measured serving and workload behavior. If testing
strong or weak scaling, state what is held fixed and what is increased; an
arrival-rate sweep alone is a load test.

## Measurements and success criteria

Primary outcomes: selected-domain operational carbon across controller and
workers over a defined experiment period; fraction of incidents recovered by a
fixed time; response-time SLO violation rate or duration; and time from
violation detection to verified recovery. Report unrecovered or timed-out
incidents rather than excluding them from recovery-time summaries. Also report
end-to-end service throughput, controller queue and decision latency, action
counts, and LLM calls.

Use a common accounting boundary across policies. Integrate GPU-board power
over the full period and add non-overlapping CPU-package and DRAM energy; do
not add whole-node IPMI/DCMI on top of its components. Include model residency,
monitoring, and action work in the measured intervals. Convert energy using the
timestamped regional intensity of each measured node's location, aligned to
the measurement time; report raw energy separately. Node energy is host-level,
not a per-container or per-request meter. Include queue draining or report it
separately. Do not infer energy saved by multiplying call count by a single
sample when requests overlap or the model remains loaded.

The main boundary is measured IT domains and a regional grid-intensity proxy;
it excludes network-provider electricity, facility PUE, and embodied hardware
carbon. Report transfer bytes and delay. Source/target work is counted if
captured in host measurements. Record missing telemetry and API data instead
of treating them as zero.

Choose the acceptable QoS degradation and recovery window before comparing
policies. A credible positive outcome requires lower total estimated carbon
under the same offered work, alongside recovery and SLO outcomes that satisfy
that stated requirement. Report trade-offs and uncertainty if it does not.
Investigate the incremental effects of gating and fast-path placement, rather
than declaring success solely because LLM calls fall.

## Immediate implementation order

1. Specify a representative incident, supported action and recovery criterion;
   build the smallest reproducible service and event record.
2. Measure the local model and worker domains over matched idle and inference
   windows using the existing controller and its actual serving configuration.
3. Implement one correct lightweight action, the matching LLM fallback, and
   an action validator; verify recovery and retain failed runs.
4. Add a QoS-feasible carbon-aware target choice and compare it with the
   QoS-oriented action on the same saved scenario inputs.
5. Add repeated multi-service loads, then expand to other serving modes and the
   third site only when available. Pin software/model versions and preserve
   configurations, raw observations, event logs, and analysis code.

The first four-worker prototype can provide a defensible course evaluation.
Conference readiness depends on the results, stronger baselines, demonstrated
LLM value, realistic workloads, serving conditions, and broader related work.
