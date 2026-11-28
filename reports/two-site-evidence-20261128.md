# Two-site evidence (NCAR excluded)

Decision: NCAR is dropped for the course project. TACC and UC only. Both are
Intel, so DRAM can be included and the cross-vendor boundary problem of
Finding E disappears.

Primary run: `runs/service-motivation-20261126T054721Z`
Scope: worker CPU-package **and DRAM** RAPL, above measured idle.
Workers: `eco-worker-tacc`, `eco-worker-uc-2`.
Carbon: stored snapshot, TACC 378.94 and UC 314.73 gCO2e/kWh (not time aligned).

## What the data shows

Nine conditions: three arrival patterns x three offered rates.

| Case | TACC succ% | TACC P95 | TACC J/req | TACC mgCO2e | UC succ% | UC P95 | UC J/req | UC mgCO2e | Margin |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| bursty 0.2 | 100 | 0.67 | 15.56 | 1.638 | 100 | 0.78 | 35.45 | 3.099 | 1.89x |
| bursty 1.0 | 100 | 0.73 | 13.17 | 1.386 | 100 | 1.10 | 29.76 | 2.602 | 1.88x |
| bursty 4.0 | 89.3 | 9.52 | 12.28 | 1.292 | 64.9 | 20.15 | 19.72 | 1.724 | 1.33x |
| gaussian 0.2 | 100 | 0.67 | 10.91 | 1.149 | 100 | 0.83 | 31.25 | 2.732 | 2.38x |
| gaussian 1.0 | 100 | 0.68 | 12.10 | 1.274 | 100 | 0.93 | 36.23 | 3.167 | 2.49x |
| gaussian 4.0 | 91.3 | 4.03 | 12.44 | 1.309 | 56.3 | 10.53 | 23.34 | 2.041 | 1.56x |
| poisson 0.2 | 100 | 0.67 | 13.74 | 1.446 | 100 | 0.79 | 33.32 | 2.913 | 2.01x |
| poisson 1.0 | 100 | 0.68 | 12.43 | 1.308 | 100 | 0.99 | 30.81 | 2.694 | 2.06x |
| poisson 4.0 | 100 | 1.99 | 10.67 | 1.124 | 83.7 | 7.55 | 21.35 | 1.867 | 1.66x |

**Finding 3 holds, 9 cases out of 9.** UC's grid is 17% cleaner, and UC still
emits 1.33x to 2.49x more carbon per successful request in every condition,
because it spends 1.6x to 3.0x more energy per request. Grid intensity alone
picks the wrong site every time.

**QoS and carbon agree here, they do not conflict.** TACC is both faster and
lower-carbon in all nine cases. At 4 requests/s, UC also drops to 56-84%
completion while TACC holds 89-100%. So this data supports the claim that
carbon must be constrained by QoS, but it does **not** show a case where the
lowest-carbon feasible action differs from the fastest one. The paper should
not claim that divergence from this data. The CP-SAT objective is still
justified, because the two criteria could diverge, but the demonstration has
to come from the recovery experiments, where reconfiguration carbon and the
re-placement margin enter.

**Load shifts the margin, not the ranking.** The carbon margin narrows from
about 2.5x at 0.2-1.0 requests/s to 1.3-1.7x at 4 requests/s. TACC's 48 cores
absorb concurrency better than UC's 24.

## Reproducibility problem to fix

The 2026-11-28 pilot measured the same workload on the same workers and
disagrees:

| Run | Site | Idle W | Busy W absolute | Incremental W | J/req |
| --- | --- | ---: | ---: | ---: | ---: |
| motivation 11-26 | TACC | 46.87 | 59.3 | 12.4 | 12.43 |
| pilot 11-28 | TACC | 52.94 | 68.9 | 16.0 | 22.80 |
| motivation 11-26 | UC | 29.81 | 60.6 | 30.8 | 30.81 |
| pilot 11-28 | UC | 29.83 | 78.9 | 49.1 | 27.42 |

TACC's energy per request differs 1.8x between runs; UC reproduces within 10%.

Cause: incremental power is only 21-23% of TACC's total draw, so the result is
a small difference between two large numbers. A 1 W error in the idle baseline
moves TACC's J/request by 6-8%. TACC's idle drifted 6.1 W between the two runs,
which accounts for roughly half the discrepancy. UC's idle was stable to 0.02 W
and UC's result reproduced.

Consequences for the characterization run:

1. Measure idle immediately before and after every load window, and interleave
   rather than measuring one idle baseline per session.
2. Use longer windows at higher utilization. The pilot ran 14 requests at 48%
   utilization; the motivation run ran 30 at 63% and was more stable.
3. Repeat every condition with several seeds and report intervals. One run per
   condition cannot detect this class of error.
4. Report the idle baseline alongside every energy result so drift is visible.
5. Audit node activity before each idle window (`scripts/audit_node_idle.sh`).

## Carbon alignment

Both runs convert energy with a stored snapshot that is not time aligned with
the measurement window. Collect Electricity Maps intensity concurrently with
each run. `scripts/analyze_site_characterization.py` warns when the gap exceeds
one hour.

## What to claim in the paper

Supported now:
- Worker energy efficiency, not grid intensity, determines carbon per request
  across these two sites, in 9 of 9 conditions.
- Completion rate collapses at UC under 4 requests/s load, so carbon per
  successful request must be reported with completion rate.

Not supported yet:
- Any divergence between the QoS-optimal and carbon-optimal choice.
- Any absolute energy-per-request figure, until the idle-drift issue is fixed
  and conditions are repeated.
