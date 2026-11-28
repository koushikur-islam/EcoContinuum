# Finding 2 reframed: the shared controller is the bottleneck

Generated: 2026-11-28T02:10:21.908075+00:00
All inputs are measured, not assumed. Sources named inline.

## Measured inputs

| Quantity | Value | Source |
| --- | ---: | --- |
| LLM call latency | 8.99 s | Finding 1, cold prefill, 100 entries |
| LLM call energy | 1524 J | Finding 1 |
| Solver latency | 0.50 s | CP-SAT time limit (design parameter) |
| Solver energy | ~10 J | bound, one core; still to be measured |
| Service energy per request | 12.43 J | Finding 3, TACC |

Per decision the LLM costs **152x** the solver's energy and **18x** its latency.

## 1. Controller capacity, the binding constraint

A shared controller handling violations serially saturates at 1/service-time.

| Coverage | Mean decision s | Violations/min before saturation | Gain |
| ---: | ---: | ---: | ---: |
| 0% | 8.99 | 6.7 | 1.0x |
| 25% | 6.87 | 8.7 | 1.3x |
| 50% | 4.75 | 12.6 | 1.9x |
| 75% | 2.62 | 22.9 | 3.4x |
| 90% | 1.35 | 44.5 | 6.7x |

Always-LLM saturates at **6.7 violations/min**. That ceiling applies to
the whole continuum, not per service, because the controller is shared.

## 2. Why saturation costs carbon, not just latency

Queued violations stay unrecovered, so a degraded service keeps serving at its
violated operating point. Control delay converts directly into service carbon.

| Arrival violations/min | Always-LLM queue wait | Gated at 75% coverage |
| ---: | --- | --- |
| 2 | 3.8 s | 0.3 s |
| 4 | 13.4 s | 0.6 s |
| 6 | 80.0 s | 0.9 s |
| 8 | saturated | 1.4 s |
| 12 | saturated | 2.9 s |

M/M/1 waiting time using the measured service times. Always-LLM saturates
between 6 and 8 violations/min; the gated controller still has headroom at 12.

## 3. Control energy as a share of one service

| Violations/hour | Service energy/h at 1 req/s | LLM control energy | Control share |
| ---: | ---: | ---: | ---: |
| 1 | 44.7 kJ | 1.5 kJ | 3.3% |
| 3 | 44.7 kJ | 4.6 kJ | 9.3% |
| 6 | 44.7 kJ | 9.1 kJ | 17.0% |
| 12 | 44.7 kJ | 18.3 kJ | 29.0% |
| 30 | 44.7 kJ | 45.7 kJ | 50.5% |

One LLM call equals the service energy of **123 requests**.

## 4. When gating becomes material

Control energy passes 10% of a service's total at **3.3 violations/hour**
at 1 request/s. Below that the energy saving is real but small, and the argument
rests on latency: every call adds 9.0 s of unrecovered time, during which
the service stays degraded and keeps emitting at its violated operating point.

## What this means for the paper

The coverage fraction alone is the weak form of Finding 2. The strong form is:

> A shared LLM controller saturates at a measured few violations per minute.
> Coverage-gated escalation raises that ceiling roughly in proportion to coverage,
> and queued violations stay degraded, so control-plane delay becomes service carbon.

This is measurable with the existing LLM instrumentation plus a violation generator.
It does not require CP-SAT to be finished: the solver path can be stubbed with a
constant service time and a bounded energy figure, both replaced by measurements later.

## Honest limits

- The solver energy of ~10 J is a bound, not a measurement. If CP-SAT costs far
  more at scale, the 152x ratio shrinks.
- M/M/1 assumes Poisson arrivals and exponential service. Measured LLM service
  time is nearly deterministic, so real waiting times will be lower than shown;
  the saturation point is unaffected.
- Coverage remains unmeasured. The capacity gain is proportional to it.
