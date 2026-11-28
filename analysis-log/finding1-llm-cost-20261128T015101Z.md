# Finding 1 analysis: LLM control cost vs context

Generated: 2026-11-28T01:51:01.926862+00:00
Policy: every recorded call is included; no run or call is excluded.

## Runs and idle baselines

| Run | Loaded-idle W | Unloaded-idle W | Difference W |
| --- | ---: | ---: | ---: |
| llm-motivation-20261126T030943Z | 156.10 | 152.75 | +3.35 |
| llm-motivation-20261126T054056Z | 156.45 | 153.27 | +3.18 |

## Every inference case, both runs

| Run | Case | Nodes | Conc | Calls | PromptTok | Mean lat s | P95 lat s | Min | Max | J/call above loaded idle |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 030943Z | nodes-10-sequential | 10 | 1 | 8 | 1103 | 1.21 | 1.58 | 0.94 | 1.81 | 153 |
| 030943Z | nodes-100-sequential | 100 | 1 | 8 | 9956 | 2.08 | 5.93 | 1.11 | 8.38 | 309 |
| 030943Z | nodes-100-concurrency-4 | 100 | 4 | 8 | 9956 | 7.31 | 11.51 | 4.32 | 11.89 | 291 |
| 030943Z | nodes-100-concurrency-8 | 100 | 8 | 8 | 9956 | 5.22 | 8.79 | 1.25 | 9.18 | 119 |
| 030943Z | nodes-300-sequential | 300 | 1 | 4 | 29663 | 9.24 | 28.13 | 1.31 | 32.84 | 1433 |
| 054056Z | nodes-10-sequential | 10 | 1 | 8 | 1115 | 1.58 | 1.81 | 1.36 | 1.83 | 229 |
| 054056Z | nodes-100-sequential | 100 | 1 | 8 | 10060 | 9.07 | 9.50 | 8.59 | 9.54 | 1524 |
| 054056Z | nodes-100-concurrency-4 | 100 | 4 | 8 | 10060 | 10.94 | 15.31 | 9.10 | 16.11 | 372 |
| 054056Z | nodes-100-concurrency-8 | 100 | 8 | 8 | 10060 | 9.92 | 16.79 | 1.72 | 17.29 | 193 |
| 054056Z | nodes-300-sequential | 300 | 1 | 4 | 29967 | 34.32 | 34.83 | 33.13 | 34.86 | 5921 |

## Reproducibility: same condition, two independent runs

| Nodes | Run A mean lat | Run B mean lat | Ratio | Run A J/call | Run B J/call | Ratio |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 10 | 1.21 | 1.58 | 1.31x | 153 | 229 | 1.49x |
| 100 | 2.08 | 9.07 | 4.36x | 309 | 1524 | 4.93x |
| 300 | 9.24 | 34.32 | 3.72x | 1433 | 5921 | 4.13x |

## Pooled effect of context size (sequential, both runs combined)

| Nodes | Calls pooled | Prompt tokens | Mean lat s | P95 lat s | Mean J/call |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 10 | 16 | 1109 | 1.39 | 1.81 | 191 |
| 100 | 16 | 10008 | 5.57 | 9.46 | 917 |
| 300 | 8 | 29815 | 21.78 | 34.79 | 3677 |

Effect size 10 -> 300 entries: latency 15.6x, energy 19.2x, prompt tokens 26.9x

## Completeness

- Inference cases found: 10 across 2 runs
- Total calls recorded and included: 72
- Cases where recorded calls != declared requests: 0
- Calls not ending with done_reason 'stop': 0
- Models: ['qwen2.5:3b']
