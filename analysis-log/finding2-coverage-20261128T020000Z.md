# Finding 2: RCA coverage and accuracy

Generated: 2026-11-28T02:00:00.840302+00:00
Corpus: `runs/finding2-dryrun-20261128/violations`, 6 violations
Policy: every record is scored. None is excluded.

| Record | Ground truth | Matched | Correct | Telemetry | Evidence |
| --- | --- | --- | --- | --- | --- |
| 01-replica-shortfall.json | replica_shortfall | replica_shortfall | yes | complete | request rate 9.00/s exceeds profiled capacity 4.00/s over 1  |
| 02-cpu-saturation.json | cpu_saturation | cpu_saturation | yes | complete | 1 of 1 replicas at or above 90% of their CPU allocation (max |
| 03-worker-capacity-loss.json | worker_capacity_loss | worker_capacity_loss | yes | complete | hosting worker eco-worker-tacc is unavailable |
| 04-membw-contention.json | none | uncovered | yes | complete | no profile matched the observed evidence |
| 05-ingress-delay.json | none | uncovered | yes | complete | no profile matched the observed evidence |
| 06-missing-telemetry.json | replica_shortfall | uncovered | NO | request_rate | no profile matched the observed evidence |

## Summary

- Violations scored: 6
- Covered by a profile: 3 (50%)
- Escalated to the LLM: 3 (50%)
- Classified correctly against ground truth: 5/6 (83%)
- Records with incomplete telemetry: 1

### Misclassifications (all reported)

- `06-missing-telemetry.json`: truth replica_shortfall, matched uncovered -- no profile matched the observed evidence

## Avoided LLM cost

Using Finding 1 cold-prefill cost of 8.99 s and 1524 J per call:
- LLM calls avoided: 3
- Decision latency avoided: 27.0 s
- Controller energy avoided: 4.57 kJ

Coverage is a property of this corpus, not of violations in general.
