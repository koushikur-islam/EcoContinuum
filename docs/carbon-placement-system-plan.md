# EcoContinuum: carbon-aware placement with LLM-based assurance

Working design, 25 November 2026. This plan keeps IntentContinuum's existing
LLM call behavior as the first baseline. It does not implement the controller
or claim a new algorithm has been evaluated.

## Research question and contribution to test

Can a carbon-aware placement layer reduce estimated operational carbon for
checkpointable video jobs while maintaining response-time QoS when an existing
LLM-based controller handles violations?

The proposed course-project contribution is the design and measured evaluation
of a carbon-aware layer around an LLM-based assurance loop on heterogeneous,
geographically distributed nodes. It includes a common segmented workload,
per-node energy profiling, regional grid signals, deadline-aware placement,
and a controller/worker carbon accounting boundary. A carbon-greedy placement
rule on its own is an established baseline, not a claim of algorithmic novelty.
Whether the combined system advances prior work and warrants a conference
submission depends on the implementation, comparisons, and results.

## Reference implementation

The authors' public repository is <https://github.com/disnetlab/IntentContinuum>.
The local, unmodified checkout is `third_party/IntentContinuum` at commit
`9b8351eaab0c449b29887b2b43c0073339efbeda`. The anonymous link in the earlier
paper version now points to a different project. The released code combines
Kubernetes/K3s placement and scaling, Prometheus monitoring, ONOS network
context, and a GPT-4o call that asks for both a cause and corrective actions.
It is not a drop-in Docker worker service for segmented FFmpeg jobs. Its
configuration is tied to its original environment and its scripts can apply
real changes; inspect and adapt the environment before execution. No license
file was found in the checkout; verify permissions before redistributing code.

The goal is to preserve the reference LLM's input, model, decision logic, and
original triggering/cooldown behavior for the faithful comparison. Reproducing
it unchanged requires its Kubernetes, monitoring, network, and workload
interfaces. If we use adapters, change the prompt/backend, or use local Qwen,
label the result an adaptation and document exactly what changed. Qwen cannot
be described as the unmodified GPT-4o baseline. The first placement experiment
can be built and tested independently while that integration is investigated.

## Scope and control path

1. Accept a video job, its segment manifest, and a response-time objective.
   Initially run one segment at a time per job; different jobs may run
   concurrently. A completed segment is the safe boundary for the next one.
2. At each boundary, collect worker health, free capacity, queue estimates,
   profiled segment energy and duration, and a cached grid intensity for each
   site. The planner considers only reachable workers with available input and
   a predicted completion time within the applicable deadline.
3. For each eligible worker, estimate remaining segment energy times its site
   intensity, plus any non-overlapping handoff cost that is within the chosen
   measurement boundary. Choose the lowest predicted carbon; resolve ties
   deterministically. This is the **carbon-greedy baseline**, not by itself a
   novel algorithm. A lower intensity alone does not mean a lower-emission node.
4. Dispatch the segment and record its outcome. At a detected QoS violation,
   invoke the existing assurance controller according to its original event
   and cooldown rules. The LLM's supported corrective action takes precedence
   over optional carbon placement, subject to an explicit action validator.
   Record actions and results; a recommendation is not proof of recovery.
5. If no candidate meets the deadline, report that no feasible placement was
   found and follow a documented QoS-first fallback, such as the predicted
   fastest reachable worker. If data is missing or stale, do not invent a
   carbon value; record the reason and use the documented fallback. Predictions
   do not guarantee that the deadline is met.

The LLM is not called just to compare numeric carbon scores in this first
version. The carbon layer does not suppress assurance calls. An external
call-or-skip policy is a possible later comparison, not the first baseline.
Avoid two independent controllers changing the same job at once: the wrapper
must serialize actions and define precedence at the segment boundary.

## Workload and inputs

Use a reproducible FFmpeg input and fixed codec settings. Prepare independently
decodable segments with a manifest identifying input, completed work, and
outputs; check for missing or duplicate segments and validate the assembled
output. Handing the next segment to a new worker is not live migration.
Use the same image and settings on all workers and record their IDs.

For the first experiment, pre-stage the same input at each site and report that
pre-staging and wide-area network electricity are outside the measured
boundary. A small manifest transfer does not measure full video transfer.
If actual input/state transfer is later evaluated, record bytes, elapsed time,
source and destination energy, and storage behavior; avoid double counting.

Establish a response-time target through a separate profiling experiment, then
fix it across policies. For a segment, measure request arrival through
completion, including queueing and container startup. Use the saved synthetic
Poisson, bursty, and Gaussian-shaped arrival inputs; report rates and seeds.
These arrivals do not represent measured production traffic.

## Electricity Maps integration

Electricity Maps documents the v5 endpoint
`GET /v5/carbon-intensity/actuals/latest` and accepts either a zone or latitude
and longitude, with an `auth-token` header. Map each site to a confirmed grid
zone using site coordinates and the API's returned zone; do not assume a zone
solely from a city name. TACC's controller and workers use the same regional
grid signal if they resolve to the same zone; UC workers likewise. NCAR is
active and mapped to its regional proxy, but its workload energy profile still
requires calibration. A node's energy profile is
independent from the regional signal, so nodes in one zone can still have
different predicted carbon.

The API value is a regional proxy, not a direct facility measurement. Record
the returned value, zone, units, data timestamp, update timestamp, granularity,
estimation flag, emission-factor type, and flow-tracing setting. Choose and
document a consistent direct or lifecycle factor; if lifecycle factors are
used, distinguish supply-chain-inclusive electricity intensity from the IT
hardware's embodied carbon. Cache by zone and configure a freshness threshold.
Handle empty, stale, unavailable, unauthorized, and rate-limited responses.

Eligible academic users can request access using an institutional email;
coverage and account permissions must be verified. Keep the token and any
licensed data out of public artifacts. API access has not been verified and no
live values or specific Chameleon zone identifiers have been established.

## Measurements and comparisons

Compare fixed-site placements, fastest-feasible placement, and carbon-greedy
placement, all under the same assurance behavior. A separate no-assurance
diagnostic can show what assurance costs but is not a replacement for a
QoS-preserving baseline. Report job completion, response-time distribution,
deadline misses, successful and failed corrections, worker changes, decision
latency, and LLM-call count. Use matched inputs, initial conditions, saved
arrival traces, policy order randomization, and repeated runs.

Measure non-overlapping controller and worker CPU-package/DRAM energy windows;
sample local GPU board power separately and document integration and sampling
overhead. IPMI/DCMI is a whole-node cross-check, not a component to add to the
same RAPL/GPU window. Keep raw and idle-adjusted views separate. The measurement
is selected IT domains, not complete facility or network energy.

For local Qwen, measure host and GPU domains during the full experiment,
including model load and warm idle residency. Hosted GPT-4o inference runs
outside our measured nodes: its remote energy cannot be measured from our
controller. Report latency, tokens, and local overhead; any remote emissions
must be an explicitly sourced estimate or stated as outside the boundary. Do
not compare incomplete local and hosted carbon as if both were fully measured.

Run a live-signal demonstration separately from a matched replay comparison.
For replay, assign the same recorded intensity sequence to corresponding
logical times and combine it with measured energy. Label this as a
trace-based carbon estimate, not actual emissions at each physical run time.
If available, calculate a separate estimate using the real run timestamps.

## First milestones

1. Profile a common video segment on each worker and validate its output.
2. Verify site-to-zone mapping and collect one authenticated carbon response per
   available site. Store access credentials outside the repository.
3. Implement deterministic fixed-site and carbon-greedy decisions with explicit
   feasibility and fallback logging; run a matched two-site demonstration.
4. Determine the smallest practical environment for the unmodified
   IntentContinuum baseline and test its interface without assuming the current
   Docker deployment is already compatible.
5. Integrate QoS assurance with serialized action ownership, then evaluate
   repeated, matched workloads and report controller and worker measurements.

Sources: [IntentContinuum repository](https://github.com/disnetlab/IntentContinuum),
[Electricity Maps latest carbon intensity API](https://app.electricitymaps.com/docs/reference/sustainability/carbon-intensity/actuals/latest),
[academic access](https://help.electricitymaps.com/en/articles/13168512-academic-data-access-and-availability).
