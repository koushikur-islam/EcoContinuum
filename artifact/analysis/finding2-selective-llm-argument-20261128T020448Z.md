# Finding 2: the selective-LLM argument, grounded in IntentContinuum's own taxonomy

Generated: 2026-11-28T02:04:48.948114+00:00
Source: https://github.com/disnetlab/IntentContinuum (detailed_prompt.txt, Compute.py, config.py), retrieved 2026-11-28

The violation space is taken from prior work, not invented here. That removes
the circularity of choosing both the profiles and the cases used to test them.

## IntentContinuum's taxonomy against EcoContinuum's profiles

| IntentContinuum reason | Scope | EcoContinuum profile | Coverage |
| --- | --- | --- | --- |
| `high_cpu_utilization_on_pods` | pod | cpu_saturation | **covered** |
| `high_cpu_utilization_on_nodes` | node | worker_capacity_loss | **partial** |
| `high_mem_utilization_on_pods` | pod | -- | **uncovered** |
| `high_mem_utilization_on_nodes` | node | worker_capacity_loss | **partial** |
| `traffic_congestion_on_switches` | network | -- | **uncovered** |
| `Unknown_Reason` | any | -- | **uncovered** |

Fully covered 1/6, partially covered 2/6, uncovered 3/6.

## Reused actuation

| Action | IntentContinuum function | EcoContinuum CA | Reused |
| --- | --- | --- | --- |
| replicas | `update_deployment_replicas` | scale_out | yes |
| cpu_limit | `update_deployment_resources` | cpu_resize | yes |
| memory_limit | `update_deployment_resources` | -- | no |
| placement | `update_deployment_node_selector` | replacement | yes |
| traffic_path | `Network.py (ONOS)` | -- | no |

EcoContinuum reuses 3 of 5 actuation paths, all through `patch_namespaced_deployment`, so the comparison is not confounded by a
different actuation mechanism.

## What EcoContinuum adds

- **replica_shortfall**: Request rate above the profiled serving capacity of the current replicas. IntentContinuum's action set can increase replicas, but its reason taxonomy has no category for a capacity shortfall; a replica increase is reachable only through a utilization reason. EcoContinuum names the cause directly and derives it from measured serving capacity.

## The selective-LLM argument

IntentContinuum invokes GPT-4o for every violation, across all six reasons.
EcoContinuum's profiles resolve the compute-side causes deterministically and
escalate the rest. The argument therefore rests on three measurable claims:

1. **The covered causes are the ones that recur.** `high_cpu_utilization_on_pods`
   and replica shortfall are ordinary load conditions, whereas memory exhaustion,
   switch congestion, and `Unknown_Reason` are rarer. If the common causes are
   covered, most calls are avoided even though only 1 of 6 categories is fully covered.
2. **Escalation is conservative.** Unobserved telemetry and unmatched evidence both
   yield 'uncovered', so an out-of-scope cause is never silently misdiagnosed.
   `traffic_congestion_on_switches` and pod memory exhaustion must escalate.
3. **An avoided call has a measured price.** From Finding 1, a cold-prefill call
   costs 1.60 s at 10 context entries, 8.99 s at 100, and 34.02 s at 300, with
   229 J to 5921 J of controller energy. Caching does not remove it: at 300 entries
   with 33.5% of tokens cached, prefill was still 31.6 s.

Claim 1 is the one still to be measured, and it is the experiment to run. Claims 2
and 3 are already established, by the matcher's tests and by Finding 1.

## Revised violation corpus

The corpus is now IntentContinuum's six reasons plus EcoContinuum's replica
shortfall, rather than a set we chose. Expected outcomes are fixed in advance:

| # | Injected cause | Expected result |
| --- | --- | --- |
| 1 | request rate above profiled capacity | covered: replica_shortfall |
| 2 | pod CPU limit constrained at fixed load | covered: cpu_saturation |
| 3 | hosting worker stopped | covered: worker_capacity_loss |
| 4 | node CPU pressure from a co-located stressor | partial: covered only if the worker is oversubscribed |
| 5 | pod memory pressure | uncovered: escalate |
| 6 | network delay on shared ingress | uncovered: escalate, then unresolved |
| 7 | unknown or compound cause | uncovered: escalate |

Cases 4 to 7 are expected to defeat the profiles. A result covering all seven
would indicate a corpus problem rather than success.
