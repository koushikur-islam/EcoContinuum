# Finding 2 pre-registration

Registered: 2026-11-28T01:58:38Z
Matcher commit state: `src/ecocontinuum/rca.py`, SHA256 4b38d1dc925363b2
Tests: `tests/test_rca.py`, 8 passing.

This file fixes the profiles, the matching rules, and the violation corpus
**before** any Finding 2 data is collected, so that coverage cannot be tuned
to the result afterwards. Any later change to the rules must be recorded as a
new pre-registration file, with the old one kept.

## The claim under test

The draft states Finding 2 as "LLM invocation should depend on RCA coverage."
As written that is a design choice, not an empirical claim, and it cannot be
measured. The measurable claim is:

> On a violation corpus containing both supported and unsupported causes, the
> deterministic profiles classify supported violations correctly without an
> LLM call, and unsupported violations fall through to the LLM rather than
> being misclassified.

Three quantities will be reported:

1. **Coverage.** Fraction of violations matched by a profile. This is a
   property of the corpus, not of the world, and will be reported as such.
2. **RCA accuracy.** Matched profile versus injected ground-truth cause,
   including every misclassification.
3. **Avoided cost.** LLM calls avoided x measured per-call latency and energy
   from Finding 1.

## Fixed matching rules

Evaluated in this order, first match wins.

| Order | Profile | Matches when | Permits |
| --- | --- | --- | --- |
| 1 | worker_capacity_loss | a hosting worker is absent or unavailable, or is oversubscribed, or a replica is not ready while its worker is available | replacement |
| 2 | replica_shortfall | observed request rate exceeds the summed profiled serving capacity of the current replicas | scale-out, replacement |
| 3 | cpu_saturation | at least one replica is at or above 90% of its CPU allocation, after shortfall is ruled out | cpu-resize, scale-out, replacement |

Unobserved telemetry can never produce a match. A missing field yields
"uncovered" rather than a guess, so gaps in instrumentation appear as
escalations and not as silent misclassifications.

`CPU_SATURATION_RATIO` is fixed at 0.90 and will be varied only in the
sensitivity analysis, reported separately.

## Violation corpus

Five causes. The first three are supported by a profile; the last two are not
and must escalate. Each injection records ground truth, start, duration, and
the CAs that could resolve it.

| # | Injected cause | Ground truth | Expected | Mechanism |
| --- | --- | --- | --- | --- |
| 1 | request rate driven above profiled capacity | replica_shortfall | covered | raise offered load |
| 2 | replica CPU allocation constrained at fixed load | cpu_saturation | covered | lower the CPU limit |
| 3 | hosting worker stopped | worker_capacity_loss | covered | cordon and drain the worker |
| 4 | memory-bandwidth contention from a co-located stressor | none | uncovered | run a bandwidth stressor beside the replica |
| 5 | delay injected on the shared client-ingress path | none | uncovered | tc netem on ingress |

Case 4 is the designed near-miss: P95 exceeds the intent while the request
rate stays within profiled capacity, replica CPU stays below the saturation
ratio, and every worker is available. No rule matches, by construction, and
re-placement is still a valid corrective action. Case 5 is out of scope
entirely and should end as unresolved.

## Guard against circularity

Coverage is trivially tunable if the same person chooses both the profiles and
the corpus. Three mitigations apply:

1. The profiles and rules are fixed in this file, with a hash, before data
   collection.
2. The corpus includes two causes that are designed to defeat the profiles.
   A result showing 100% coverage would indicate a corpus problem, not success.
3. Violations arising naturally from a production-derived arrival trace are
   analyzed alongside the injected ones. Their causes are not chosen by us, so
   their coverage is an independent check.

The paper will not claim a coverage rate for real-world violations in general.

## Required telemetry, per violation

Without these fields a violation cannot be classified, and the matcher will
report it as uncovered. No existing run captures them.

- service id, intent threshold, observed P95 over the detection window
- offered request rate over the same window
- per replica: hosting worker, CPU configuration, mean CPU use divided by CPU
  allocation, ready flag
- per candidate worker: availability, free CPU in millicores, free memory in MiB
- profiled serving capacity per (worker, CPU configuration)
- CPU and memory requested per CPU configuration

## Success and failure conditions

- Finding 2 is **supported** if cases 1-3 are matched to their ground truth and
  cases 4-5 escalate, with misclassifications reported.
- Finding 2 is **weakened** if supported causes are missed, and the misses must
  be reported rather than fixed by relaxing the rules after the fact.
- Finding 2 should be **dropped** from the paper if the profiles cannot be
  stated independently of the corpus used to test them.
