# Finding 1 analysis: LLM control cost vs context

Generated: 2026-11-28T01:52:33.706118+00:00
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

## Prefill state: why the two runs appeared to disagree

A call is 'cold' when it paid full prompt prefill and 'warm' when the
server reused a cached prefix. Warm calls skip prefill entirely, so their
latency is independent of context size and they do not measure context cost.

| Entries | State | Calls | Mean lat s | Min | Max |
| ---: | --- | ---: | ---: | ---: | ---: |
| 10 | cold | 9 | 1.60 | 1.36 | 1.83 |
| 10 | warm | 7 | 1.12 | 0.94 | 1.16 |
| 100 | cold | 9 | 8.99 | 8.38 | 9.54 |
| 100 | warm | 7 | 1.18 | 1.11 | 1.38 |
| 300 | cold | 5 | 34.02 | 32.84 | 34.86 |
| 300 | warm | 3 | 1.37 | 1.31 | 1.40 |

Warm calls are flat across context size, so including them in a mean
understates context cost. Warm calls per condition: {10: 7, 100: 7, 300: 3}

## Cross-run agreement on cold-prefill calls

| Entries | Run A calls/mean | Run B calls/mean | Ratio |
| ---: | ---: | ---: | ---: |
| 10 | 1/1.81 | 8/1.58 | 1.15x |
| 100 | 1/8.38 | 8/9.07 | 1.08x |
| 300 | 1/32.84 | 4/34.32 | 1.04x |

Pooled cold-prefill effect 10 -> 300 entries: 21.2x latency (1.60s -> 34.02s)

## Does prompt caching rescue large context?

- 030943Z: 29663 prompt tokens, 0 cached (0.0%), prefill 31.51s
- 030943Z: 29663 prompt tokens, 0 cached (0.0%), prefill 0.05s
- 030943Z: 29663 prompt tokens, 0 cached (0.0%), prefill 0.05s
- 030943Z: 29663 prompt tokens, 0 cached (0.0%), prefill 0.05s
- 054056Z: 29967 prompt tokens, 10053 cached (33.5%), prefill 31.85s
- 054056Z: 29967 prompt tokens, 10053 cached (33.5%), prefill 31.60s
- 054056Z: 29967 prompt tokens, 10053 cached (33.5%), prefill 31.69s
- 054056Z: 29967 prompt tokens, 10053 cached (33.5%), prefill 31.57s

When context varies between violations the cache covers only the shared
prefix, so prefill cost remains, and caching does not remove the context penalty.

## Completeness

- Inference cases found: 10 across 2 runs
- Total calls recorded and included: 72
- Cases where recorded calls != declared requests: 0
- Calls not ending with done_reason 'stop': 0
- Models: ['qwen2.5:3b']
