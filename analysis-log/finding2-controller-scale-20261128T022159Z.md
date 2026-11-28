# Finding 2: controller capacity under violation load

Generated: 2026-11-28T02:21:59.321711+00:00
Runs: `/tmp/f2sweep`, 8 runs

**Harness validation run: the LLM is mocked with a fixed sleep.**
Numbers show that the pipeline works, not a measured result.

The solver path is a stub with a fixed service time. Its cost is a
bound, not a measurement, until CP-SAT lands.

## Per run

| Rate /min | Policy | Generated | Completed | LLM calls | Wait mean s | Wait p95 s | Errors |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 20 | always-llm | 23 | 23 | 23 | 0.16 | 0.80 | 0 |
| 20 | gated | 23 | 23 | 8 | 0.07 | 0.40 | 0 |
| 40 | always-llm | 18 | 18 | 18 | 0.29 | 1.18 | 0 |
| 40 | gated | 18 | 18 | 6 | 0.08 | 0.54 | 0 |
| 60 | always-llm | 27 | 27 | 27 | 1.01 | 2.58 | 0 |
| 60 | gated | 27 | 27 | 10 | 0.10 | 0.72 | 0 |
| 80 | always-llm | 33 | 33 | 33 | 3.35 | 6.07 | 0 |
| 80 | gated | 33 | 33 | 12 | 0.23 | 0.94 | 0 |

## Gated versus always-llm

| Rate /min | Wait mean always | Wait mean gated | Reduction | LLM calls avoided |
| ---: | ---: | ---: | ---: | ---: |
| 20 | 0.16 | 0.07 | 2.2x | 15 |
| 40 | 0.29 | 0.08 | 3.6x | 12 |
| 60 | 1.01 | 0.10 | 9.9x | 17 |
| 80 | 3.35 | 0.23 | 14.3x | 21 |

## Completeness

- Violations generated: 202
- Violations completed: 202
- Left in queue at end of run: 0
- Classification errors: 0
