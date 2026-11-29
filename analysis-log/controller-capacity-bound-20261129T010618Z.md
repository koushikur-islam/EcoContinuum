# Controller capacity bound

Generated: 2026-11-29T01:06:18.454974+00:00

Measured inputs: profile match 0.1 ms, model call 0.66 s, solve 4.6 ms at 4, 34.0 ms at 64, 295.8 ms at 512.

A service-time bound, not a run at that rate.

| Workers | Covered share | Gated decision s | Gated /min | Always-LLM /min | Headroom |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 4 | 27% | 0.484 | 124 | 90 | 1.37x |
| 4 | 50% | 0.335 | 179 | 90 | 1.99x |
| 4 | 75% | 0.170 | 354 | 90 | 3.92x |
| 4 | 90% | 0.071 | 849 | 90 | 9.40x |
| 64 | 27% | 0.514 | 117 | 86 | 1.35x |
| 64 | 50% | 0.364 | 165 | 86 | 1.91x |
| 64 | 75% | 0.199 | 301 | 86 | 3.49x |
| 64 | 90% | 0.100 | 599 | 86 | 6.93x |
| 512 | 27% | 0.776 | 77 | 63 | 1.23x |
| 512 | 50% | 0.626 | 96 | 63 | 1.53x |
| 512 | 75% | 0.461 | 130 | 63 | 2.07x |
| 512 | 90% | 0.362 | 166 | 63 | 2.64x |
