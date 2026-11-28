# EcoContinuum evaluation

51 runs over 18 trace(s), 3 seed(s) per arm. LLM: none.

Each cell is the median across seeds, with the range in brackets. Decision, gate and solve times, token counts and controller power are **measured**. Time to recovery, time above intent, completion and service energy come from the **environment model**; see the fidelity table for the error on each regime.

## Decision latency and escalation (measured)

The gate is a profile match or an LLM call; the solve is CP-SAT. Decision time is their sum, which is what a violation waits for.

| trace | fault | arm | runs | violations | escalated | gate p50 profile (s) | gate p50 LLM (s) | solve p50 (s) | decision p95 (s) |
|---|---|---|---|---|---|---|---|---|---|
| azure-bursty | - | Profile-only | 3 | 5 [5, 8] | 0% [0%, 0%] | 0.0000 [0.0000, 0.0000] | - | 0.0025 [0.0022, 0.0025] | 0.01 [0.00, 0.01] |
| azure-bursty-latency_fault | latency_fault | Profile-only | 3 | 15 [13, 17] | 0% [0%, 0%] | 0.0000 [0.0000, 0.0000] | - | 0.0022 [0.0021, 0.0022] | 0.01 [0.00, 0.01] |
| azure-bursty-worker_loss | worker_loss | Profile-only | 3 | 54 [40, 55] | 0% [0%, 0%] | 0.0000 [0.0000, 0.0000] | - | 0.0085 [0.0044, 0.0136] | 0.02 [0.00, 0.02] |
| azure-diurnal | - | Profile-only | 3 | 2 [1, 2] | 0% [0%, 0%] | 0.0000 [0.0000, 0.0000] | - | 0.0049 [0.0034, 0.0049] | 0.00 [0.00, 0.00] |
| azure-diurnal-latency_fault | latency_fault | Profile-only | 2 | 12 [12, 12] | 0% [0%, 0%] | 0.0000 [0.0000, 0.0000] | - | 0.0075 [0.0050, 0.0099] | 0.01 [0.01, 0.01] |
| azure-diurnal-worker_loss | worker_loss | Profile-only | 3 | 2 [1, 2] | 0% [0%, 0%] | 0.0000 [0.0000, 0.0000] | - | 0.0050 [0.0044, 0.0050] | 0.01 [0.00, 0.01] |
| azure-steady | - | Profile-only | 3 | 3 [3, 4] | 0% [0%, 0%] | 0.0000 [0.0000, 0.0000] | - | - | 0.00 [0.00, 0.00] |
| azure-steady-latency_fault | latency_fault | Profile-only | 2 | 12 [12, 13] | 0% [0%, 0%] | 0.0000 [0.0000, 0.0000] | - | - | 0.00 [0.00, 0.00] |
| azure-steady-worker_loss | worker_loss | Profile-only | 3 | 2 [2, 3] | 0% [0%, 0%] | 0.0001 [0.0000, 0.0001] | - | - | 0.00 [0.00, 0.00] |
| azurepoisson-bursty | - | Profile-only | 3 | 0 [0, 0] | 0% [0%, 0%] | - | - | - | - |
| azurepoisson-bursty-latency_fault | latency_fault | Profile-only | 2 | 9 [9, 9] | 0% [0%, 0%] | 0.0000 [0.0000, 0.0000] | - | - | 0.00 [0.00, 0.00] |
| azurepoisson-bursty-worker_loss | worker_loss | Profile-only | 3 | 0 [0, 0] | 0% [0%, 0%] | - | - | - | - |
| azurepoisson-diurnal | - | Profile-only | 3 | 0 [0, 0] | 0% [0%, 0%] | - | - | - | - |
| azurepoisson-diurnal-latency_fault | latency_fault | Profile-only | 3 | 9 [9, 9] | 0% [0%, 0%] | 0.0000 [0.0000, 0.0000] | - | - | 0.00 [0.00, 0.00] |
| azurepoisson-diurnal-worker_loss | worker_loss | Profile-only | 3 | 0 [0, 0] | 0% [0%, 0%] | - | - | - | - |
| azurepoisson-steady | - | Profile-only | 3 | 1 [1, 3] | 0% [0%, 0%] | 0.0001 [0.0000, 0.0002] | - | - | 0.00 [0.00, 0.00] |
| azurepoisson-steady-latency_fault | latency_fault | Profile-only | 3 | 10 [10, 11] | 0% [0%, 0%] | 0.0000 [0.0000, 0.0000] | - | - | 0.00 [0.00, 0.00] |
| azurepoisson-steady-worker_loss | worker_loss | Profile-only | 3 | 1 [1, 2] | 0% [0%, 0%] | 0.0001 [0.0000, 0.0001] | - | - | 0.00 [0.00, 0.00] |

## Decision quality

`no action` is the solver answering that the current deployment already satisfies every constraint it knows about, so the cause is outside what a corrective action reaches. `no plan` is a proof that none exists within the operator limits. `LLM rejected` is the share of escalations whose answer failed validation, and `of which truncated` the share that failed only because generation hit the output-token budget. Recovery time and time above intent are modeled.

| trace | fault | arm | recovered | no action | no plan | unresolved | LLM rejected | of which truncated | recovery p50 (s) | time above intent |
|---|---|---|---|---|---|---|---|---|---|---|
| azure-bursty | - | Profile-only | 20% [12%, 20%] | 20% [12%, 20%] | 0% [0%, 0%] | 60% [60%, 75%] | 0% [0%, 0%] | 0% [0%, 0%] | 50 [50, 75] | 1.1% [1.1%, 2.0%] |
| azure-bursty-latency_fault | latency_fault | Profile-only | 7% [6%, 8%] | 7% [6%, 8%] | 0% [0%, 0%] | 87% [85%, 88%] | 0% [0%, 0%] | 0% [0%, 0%] | 50 [50, 75] | 4.2% [4.2%, 5.0%] |
| azure-bursty-worker_loss | worker_loss | Profile-only | 6% [5%, 8%] | 11% [5%, 13%] | 0% [0%, 0%] | 84% [81%, 88%] | 0% [0%, 0%] | 0% [0%, 0%] | 75 [60, 75] | 14.3% [8.0%, 14.9%] |
| azure-diurnal | - | Profile-only | 50% [50%, 100%] | 0% [0%, 0%] | 0% [0%, 0%] | 50% [0%, 50%] | 0% [0%, 0%] | 0% [0%, 0%] | 70 [70, 90] | 0.2% [0.0%, 0.4%] |
| azure-diurnal-latency_fault | latency_fault | Profile-only | 8% [8%, 8%] | 0% [0%, 0%] | 0% [0%, 0%] | 92% [92%, 92%] | 0% [0%, 0%] | 0% [0%, 0%] | 80 [70, 90] | 3.3% [3.2%, 3.4%] |
| azure-diurnal-worker_loss | worker_loss | Profile-only | 50% [50%, 100%] | 0% [0%, 0%] | 0% [0%, 0%] | 50% [0%, 50%] | 0% [0%, 0%] | 0% [0%, 0%] | 70 [70, 90] | 0.2% [0.0%, 0.4%] |
| azure-steady | - | Profile-only | 0% [0%, 0%] | 0% [0%, 0%] | 0% [0%, 0%] | 100% [100%, 100%] | 0% [0%, 0%] | 0% [0%, 0%] | - | 0.4% [0.4%, 0.5%] |
| azure-steady-latency_fault | latency_fault | Profile-only | 0% [0%, 0%] | 0% [0%, 0%] | 0% [0%, 0%] | 100% [100%, 100%] | 0% [0%, 0%] | 0% [0%, 0%] | - | 3.4% [3.3%, 3.4%] |
| azure-steady-worker_loss | worker_loss | Profile-only | 0% [0%, 0%] | 0% [0%, 0%] | 0% [0%, 0%] | 100% [100%, 100%] | 0% [0%, 0%] | 0% [0%, 0%] | - | 0.3% [0.3%, 0.4%] |
| azurepoisson-bursty | - | Profile-only | 0% [0%, 0%] | 0% [0%, 0%] | 0% [0%, 0%] | 0% [0%, 0%] | 0% [0%, 0%] | 0% [0%, 0%] | - | 0.0% [0.0%, 0.0%] |
| azurepoisson-bursty-latency_fault | latency_fault | Profile-only | 0% [0%, 0%] | 0% [0%, 0%] | 0% [0%, 0%] | 100% [100%, 100%] | 0% [0%, 0%] | 0% [0%, 0%] | - | 2.9% [2.9%, 2.9%] |
| azurepoisson-bursty-worker_loss | worker_loss | Profile-only | 0% [0%, 0%] | 0% [0%, 0%] | 0% [0%, 0%] | 0% [0%, 0%] | 0% [0%, 0%] | 0% [0%, 0%] | - | 0.0% [0.0%, 0.0%] |
| azurepoisson-diurnal | - | Profile-only | 0% [0%, 0%] | 0% [0%, 0%] | 0% [0%, 0%] | 0% [0%, 0%] | 0% [0%, 0%] | 0% [0%, 0%] | - | 0.0% [0.0%, 0.0%] |
| azurepoisson-diurnal-latency_fault | latency_fault | Profile-only | 0% [0%, 0%] | 0% [0%, 0%] | 0% [0%, 0%] | 100% [100%, 100%] | 0% [0%, 0%] | 0% [0%, 0%] | - | 2.9% [2.9%, 2.9%] |
| azurepoisson-diurnal-worker_loss | worker_loss | Profile-only | 0% [0%, 0%] | 0% [0%, 0%] | 0% [0%, 0%] | 0% [0%, 0%] | 0% [0%, 0%] | 0% [0%, 0%] | - | 0.0% [0.0%, 0.0%] |
| azurepoisson-steady | - | Profile-only | 0% [0%, 0%] | 0% [0%, 0%] | 0% [0%, 0%] | 100% [100%, 100%] | 0% [0%, 0%] | 0% [0%, 0%] | - | 0.1% [0.1%, 0.4%] |
| azurepoisson-steady-latency_fault | latency_fault | Profile-only | 0% [0%, 0%] | 0% [0%, 0%] | 0% [0%, 0%] | 100% [100%, 100%] | 0% [0%, 0%] | 0% [0%, 0%] | - | 3.1% [3.1%, 3.2%] |
| azurepoisson-steady-worker_loss | worker_loss | Profile-only | 0% [0%, 0%] | 0% [0%, 0%] | 0% [0%, 0%] | 100% [100%, 100%] | 0% [0%, 0%] | 0% [0%, 0%] | - | 0.1% [0.1%, 0.3%] |

## Carbon (gCO2e)

Decision carbon is charged per solve and per LLM call from the measured energy of each. Standing is the controller's own power across the run, identical in both arms. Service carbon is the run's own, at each worker's zone intensity. Read the saving against the decision term, which is the only one the gate acts on; the total's denominator is dominated by standing power at a low violation rate, which is the subject of Finding 2 rather than a property of the gate.

| trace | fault | arm | viol/min | decision | decision per viol. | standing | service | total |
|---|---|---|---|---|---|---|---|---|
| azure-bursty | - | Profile-only | 0.014 [0.014, 0.022] | 0.0026 [0.0026, 0.0042] | 0.0005 [0.0005, 0.0005] | 355.71 [355.71, 355.71] | 34.30 [34.27, 34.41] | 390.01 [389.98, 390.13] |
| azure-bursty-latency_fault | latency_fault | Profile-only | 0.042 [0.036, 0.047] | 0.0079 [0.0068, 0.0089] | 0.0005 [0.0005, 0.0005] | 355.71 [355.71, 355.71] | 34.30 [34.27, 34.41] | 390.01 [389.99, 390.13] |
| azure-bursty-worker_loss | worker_loss | Profile-only | 0.150 [0.111, 0.153] | 0.0284 [0.0211, 0.0289] | 0.0005 [0.0005, 0.0005] | 355.71 [355.71, 355.71] | 34.34 [34.23, 36.36] | 390.09 [389.97, 392.10] |
| azure-diurnal | - | Profile-only | 0.006 [0.003, 0.006] | 0.0011 [0.0005, 0.0011] | 0.0005 [0.0005, 0.0005] | 355.71 [355.71, 355.71] | 38.37 [38.17, 38.37] | 394.08 [393.88, 394.08] |
| azure-diurnal-latency_fault | latency_fault | Profile-only | 0.033 [0.033, 0.033] | 0.0063 [0.0063, 0.0063] | 0.0005 [0.0005, 0.0005] | 355.71 [355.71, 355.71] | 38.27 [38.17, 38.37] | 393.99 [393.88, 394.09] |
| azure-diurnal-worker_loss | worker_loss | Profile-only | 0.006 [0.003, 0.006] | 0.0011 [0.0005, 0.0011] | 0.0005 [0.0005, 0.0005] | 355.71 [355.71, 355.71] | 38.37 [38.17, 38.37] | 394.08 [393.88, 394.08] |
| azure-steady | - | Profile-only | 0.008 [0.008, 0.011] | 0.0016 [0.0016, 0.0021] | 0.0005 [0.0005, 0.0005] | 355.71 [355.71, 355.71] | 60.50 [60.50, 60.51] | 416.22 [416.22, 416.22] |
| azure-steady-latency_fault | latency_fault | Profile-only | 0.035 [0.033, 0.036] | 0.0066 [0.0063, 0.0068] | 0.0005 [0.0005, 0.0005] | 355.71 [355.71, 355.71] | 60.50 [60.50, 60.51] | 416.22 [416.22, 416.22] |
| azure-steady-worker_loss | worker_loss | Profile-only | 0.006 [0.006, 0.008] | 0.0011 [0.0011, 0.0016] | 0.0005 [0.0005, 0.0005] | 355.71 [355.71, 355.71] | 58.76 [58.76, 58.76] | 414.47 [414.47, 414.47] |
| azurepoisson-bursty | - | Profile-only | 0.000 [0.000, 0.000] | 0.0000 [0.0000, 0.0000] | 0.0000 [0.0000, 0.0000] | 355.71 [355.71, 355.71] | 34.40 [34.36, 34.61] | 390.11 [390.07, 390.32] |
| azurepoisson-bursty-latency_fault | latency_fault | Profile-only | 0.025 [0.025, 0.025] | 0.0047 [0.0047, 0.0047] | 0.0005 [0.0005, 0.0005] | 355.71 [355.71, 355.71] | 34.49 [34.36, 34.61] | 390.20 [390.07, 390.33] |
| azurepoisson-bursty-worker_loss | worker_loss | Profile-only | 0.000 [0.000, 0.000] | 0.0000 [0.0000, 0.0000] | 0.0000 [0.0000, 0.0000] | 355.71 [355.71, 355.71] | 33.48 [33.35, 33.65] | 389.20 [389.06, 389.36] |
| azurepoisson-diurnal | - | Profile-only | 0.000 [0.000, 0.000] | 0.0000 [0.0000, 0.0000] | 0.0000 [0.0000, 0.0000] | 355.71 [355.71, 355.71] | 38.25 [38.22, 38.48] | 393.96 [393.93, 394.19] |
| azurepoisson-diurnal-latency_fault | latency_fault | Profile-only | 0.025 [0.025, 0.025] | 0.0047 [0.0047, 0.0047] | 0.0005 [0.0005, 0.0005] | 355.71 [355.71, 355.71] | 38.25 [38.22, 38.48] | 393.97 [393.94, 394.20] |
| azurepoisson-diurnal-worker_loss | worker_loss | Profile-only | 0.000 [0.000, 0.000] | 0.0000 [0.0000, 0.0000] | 0.0000 [0.0000, 0.0000] | 355.71 [355.71, 355.71] | 37.21 [37.16, 37.40] | 392.92 [392.87, 393.12] |
| azurepoisson-steady | - | Profile-only | 0.003 [0.003, 0.008] | 0.0005 [0.0005, 0.0016] | 0.0005 [0.0005, 0.0005] | 355.71 [355.71, 355.71] | 60.08 [59.71, 60.62] | 415.80 [415.42, 416.33] |
| azurepoisson-steady-latency_fault | latency_fault | Profile-only | 0.028 [0.028, 0.031] | 0.0053 [0.0053, 0.0058] | 0.0005 [0.0005, 0.0005] | 355.71 [355.71, 355.71] | 60.08 [59.71, 60.62] | 415.80 [415.43, 416.34] |
| azurepoisson-steady-worker_loss | worker_loss | Profile-only | 0.003 [0.003, 0.006] | 0.0005 [0.0005, 0.0011] | 0.0005 [0.0005, 0.0005] | 355.71 [355.71, 355.71] | 58.44 [57.94, 58.98] | 414.15 [413.66, 414.69] |

## Service impact (modeled)

| trace | fault | arm | offered | timed out | completion ratio | pods started |
|---|---|---|---|---|---|---|
| azure-bursty | - | Profile-only | 26373 [26373, 26373] | 0.58% [0.24%, 0.66%] | 99.42% [99.34%, 99.76%] | 1 [1, 1] |
| azure-bursty-latency_fault | latency_fault | Profile-only | 26373 [26373, 26373] | 0.58% [0.24%, 0.66%] | 99.42% [99.34%, 99.76%] | 1 [1, 1] |
| azure-bursty-worker_loss | worker_loss | Profile-only | 26373 [26373, 26373] | 0.66% [0.47%, 0.80%] | 99.34% [99.20%, 99.53%] | 3 [3, 3] |
| azure-diurnal | - | Profile-only | 29337 [29337, 29337] | 0.00% [0.00%, 0.54%] | 99.99% [99.46%, 99.99%] | 1 [1, 1] |
| azure-diurnal-latency_fault | latency_fault | Profile-only | 29337 [29337, 29337] | 0.27% [0.00%, 0.54%] | 99.73% [99.46%, 99.99%] | 1 [1, 1] |
| azure-diurnal-worker_loss | worker_loss | Profile-only | 29337 [29337, 29337] | 0.00% [0.00%, 0.54%] | 99.99% [99.46%, 99.99%] | 1 [1, 1] |
| azure-steady | - | Profile-only | 46262 [46262, 46262] | 0.00% [0.00%, 0.00%] | 100.00% [99.99%, 100.00%] | 0 [0, 0] |
| azure-steady-latency_fault | latency_fault | Profile-only | 46262 [46262, 46262] | 0.00% [0.00%, 0.00%] | 100.00% [99.99%, 100.00%] | 0 [0, 0] |
| azure-steady-worker_loss | worker_loss | Profile-only | 46262 [46262, 46262] | 0.00% [0.00%, 0.00%] | 97.11% [97.11%, 97.12%] | 0 [0, 0] |
| azurepoisson-bursty | - | Profile-only | 26299 [26269, 26464] | 0.00% [0.00%, 0.00%] | 100.00% [100.00%, 100.00%] | 0 [0, 0] |
| azurepoisson-bursty-latency_fault | latency_fault | Profile-only | 26366 [26269, 26464] | 0.00% [0.00%, 0.00%] | 100.00% [100.00%, 100.00%] | 0 [0, 0] |
| azurepoisson-bursty-worker_loss | worker_loss | Profile-only | 26299 [26269, 26464] | 0.00% [0.00%, 0.00%] | 97.22% [97.06%, 97.35%] | 0 [0, 0] |
| azurepoisson-diurnal | - | Profile-only | 29250 [29224, 29423] | 0.00% [0.00%, 0.00%] | 100.00% [99.99%, 100.00%] | 0 [0, 0] |
| azurepoisson-diurnal-latency_fault | latency_fault | Profile-only | 29250 [29224, 29423] | 0.00% [0.00%, 0.00%] | 100.00% [99.99%, 100.00%] | 0 [0, 0] |
| azurepoisson-diurnal-worker_loss | worker_loss | Profile-only | 29250 [29224, 29423] | 0.00% [0.00%, 0.00%] | 97.21% [97.20%, 97.27%] | 0 [0, 0] |
| azurepoisson-steady | - | Profile-only | 45940 [45654, 46350] | 0.00% [0.00%, 0.00%] | 100.00% [100.00%, 100.00%] | 0 [0, 0] |
| azurepoisson-steady-latency_fault | latency_fault | Profile-only | 45940 [45654, 46350] | 0.00% [0.00%, 0.00%] | 100.00% [100.00%, 100.00%] | 0 [0, 0] |
| azurepoisson-steady-worker_loss | worker_loss | Profile-only | 45940 [45654, 46350] | 0.00% [0.00%, 0.00%] | 97.26% [97.04%, 97.29%] | 0 [0, 0] |

## Violation recovery time, by coverage (modeled)

Recovery time runs from detection to the intent being restored and held, so it includes the decision latency that preceded the action. Only recovered violations contribute.

| trace | fault | arm | n cov/unc | covered p50 | covered p95 | uncovered p50 | uncovered p95 |
|---|---|---|---|---|---|---|---|
| azure-bursty | - | Profile-only | 3/0 | 50 [50, 75] | 50 [50, 75] | - | - |
| azure-bursty-latency_fault | latency_fault | Profile-only | 3/0 | 50 [50, 75] | 50 [50, 75] | - | - |
| azure-bursty-worker_loss | worker_loss | Profile-only | 9/0 | 75 [60, 75] | 95 [95, 95] | - | - |
| azure-diurnal | - | Profile-only | 3/0 | 70 [70, 90] | 70 [70, 90] | - | - |
| azure-diurnal-latency_fault | latency_fault | Profile-only | 2/0 | 80 [70, 90] | 80 [70, 90] | - | - |
| azure-diurnal-worker_loss | worker_loss | Profile-only | 3/0 | 70 [70, 90] | 70 [70, 90] | - | - |
| azure-steady | - | Profile-only | 0/0 | - | - | - | - |
| azure-steady-latency_fault | latency_fault | Profile-only | 0/0 | - | - | - | - |
| azure-steady-worker_loss | worker_loss | Profile-only | 0/0 | - | - | - | - |
| azurepoisson-bursty | - | Profile-only | 0/0 | - | - | - | - |
| azurepoisson-bursty-latency_fault | latency_fault | Profile-only | 0/0 | - | - | - | - |
| azurepoisson-bursty-worker_loss | worker_loss | Profile-only | 0/0 | - | - | - | - |
| azurepoisson-diurnal | - | Profile-only | 0/0 | - | - | - | - |
| azurepoisson-diurnal-latency_fault | latency_fault | Profile-only | 0/0 | - | - | - | - |
| azurepoisson-diurnal-worker_loss | worker_loss | Profile-only | 0/0 | - | - | - | - |
| azurepoisson-steady | - | Profile-only | 0/0 | - | - | - | - |
| azurepoisson-steady-latency_fault | latency_fault | Profile-only | 0/0 | - | - | - | - |
| azurepoisson-steady-worker_loss | worker_loss | Profile-only | 0/0 | - | - | - | - |

