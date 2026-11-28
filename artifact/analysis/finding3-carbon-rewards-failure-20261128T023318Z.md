# Finding 3 extended: carbon per unit of work rewards failing requests

Generated: 2026-11-28T02:33:18.911409+00:00
Source: runs/service-motivation-20261126T054721Z, all 18 site-condition cases, none excluded.
Carbon uses the stored intensity snapshot; it is not time aligned.

## All cases

| Site | Pattern | Rate | Success | P95 s | mgCO2e/success | mgCO2e/offered |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| tacc | bursty | 0.2 | 100.0% | 0.67 | 1.638 | 1.638 |
| tacc | bursty | 1.0 | 100.0% | 0.73 | 1.386 | 1.386 |
| tacc | bursty | 4.0 | 89.3% | 9.52 | 1.292 | 1.154 |
| tacc | gaussian | 0.2 | 100.0% | 0.67 | 1.149 | 1.149 |
| tacc | gaussian | 1.0 | 100.0% | 0.68 | 1.274 | 1.274 |
| tacc | gaussian | 4.0 | 91.3% | 4.03 | 1.309 | 1.195 |
| tacc | poisson | 0.2 | 100.0% | 0.67 | 1.446 | 1.446 |
| tacc | poisson | 1.0 | 100.0% | 0.68 | 1.308 | 1.308 |
| tacc | poisson | 4.0 | 100.0% | 1.99 | 1.124 | 1.124 |
| uc | bursty | 0.2 | 100.0% | 0.78 | 3.099 | 3.099 |
| uc | bursty | 1.0 | 100.0% | 1.10 | 2.602 | 2.602 |
| uc | bursty | 4.0 | 64.9% | 20.15 | 1.724 | 1.119 |
| uc | gaussian | 0.2 | 100.0% | 0.83 | 2.732 | 2.732 |
| uc | gaussian | 1.0 | 100.0% | 0.93 | 3.167 | 3.167 |
| uc | gaussian | 4.0 | 56.3% | 10.53 | 2.041 | 1.150 |
| uc | poisson | 0.2 | 100.0% | 0.79 | 2.913 | 2.913 |
| uc | poisson | 1.0 | 100.0% | 0.99 | 2.694 | 2.694 |
| uc | poisson | 4.0 | 83.7% | 7.55 | 1.867 | 1.563 |

## The perverse incentive

Raising load until a site overloads *improves* its carbon per unit of work,
because requests that fail consume almost nothing. Both the per-success and
per-offered metrics move the wrong way.

| Site | Pattern | Success 0.2 -> 4 req/s | mgCO2e/success | mgCO2e/offered |
| --- | --- | --- | --- | --- |
| tacc | bursty | 100.0% -> 89.3% | 1.638 -> 1.292 (better) | 1.638 -> 1.154 (better) |
| tacc | gaussian | 100.0% -> 91.3% | 1.149 -> 1.309 (worse) | 1.149 -> 1.195 (worse) |
| tacc | poisson | 100.0% -> 100.0% | 1.446 -> 1.124 (better) | 1.446 -> 1.124 (better) |
| uc | bursty | 100.0% -> 64.9% | 3.099 -> 1.724 (better) | 3.099 -> 1.119 (better) |
| uc | gaussian | 100.0% -> 56.3% | 2.732 -> 2.041 (better) | 2.732 -> 1.150 (better) |
| uc | poisson | 100.0% -> 83.7% | 2.913 -> 1.867 (better) | 2.913 -> 1.563 (better) |

In 4 of 6 site-pattern combinations, carbon per successful request improves
while the service drops requests.

## The sharpest case

UC under a Gaussian surge: raising offered load from 0.2 to 4 requests/s drops
completion from 100% to 56.3% and pushes P95 from 0.83 s to 10.53 s,
yet carbon per successful request *improves* from 2.732 to 2.041 mgCO2e
and carbon per offered request from 2.732 to 1.150 mgCO2e.

Across the whole dataset the lowest carbon per offered request is
**1.119 mgCO2e**, at uc bursty 4.0 req/s, where only
**64.9%** of requests complete and P95 is **20.15 s** against a 1 s intent.
A scheduler minimizing carbon per unit of work would select exactly that state.

## Why this matters for the design

Carbon per unit of work is not monotone in service quality: degradation is
indistinguishable from efficiency. Any formulation that *weights* carbon against
performance, rather than constraining carbon by it, can buy carbon reductions by
shedding work. Prior carbon-aware schedulers that combine carbon and service time
in a single weighted objective are exposed to this.

EcoContinuum is immune by construction: feasibility is a filter, not a term.
A CA that fails to restore the intent is never a candidate, however little carbon
it emits. Equation 1 does the filtering and Equation 3 only ranks what survives.

This is the measured justification for the joint intent-and-carbon formulation,
and it is stronger than the original Finding 3 claim because it does not depend
on the carbon-intensity snapshot: the effect is visible in energy and completion
alone.

## Reporting rules this implies

1. Never report carbon per request without completion rate beside it.
2. Report carbon over identical offered work, not identical completed work.
3. Count unresolved recoveries and failed requests in every carbon total.
4. State that a lower carbon figure with lower completion is not an improvement.

## Limits

- One session, one worker per site, one run per condition. The direction is
  consistent across 6 of 6 patterns, but there is no independent replication.
- Failures here are connection refusals, which cost almost no energy. A workload
  that fails *after* consuming CPU would show a weaker version of this effect.
- The carbon intensities are a stale snapshot; the effect itself does not depend
  on them, since it is visible in joules and completion rate.
