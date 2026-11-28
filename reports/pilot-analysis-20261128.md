# Three-site pilot analysis

Run: `runs/service-characterization-pilot-20261127`
Analyzed: 2026-11-28
Regenerate with:

```
python3 scripts/analyze_site_characterization.py \
  runs/service-characterization-pilot-20261127 \
  --json-out runs/service-characterization-pilot-20261127/analysis/site-comparison.json
```

## What ran

One Poisson case (1 request/s, seed 41) on the video pipeline at all three
sites, in the same 21-second wall-clock window (2026-11-28 01:13:43 UTC).
14 requests per site, 100% success everywhere. Energy is top-level
processor-package RAPL above a 30-second measured idle baseline.

NCAR is an AMD EPYC 4545P and exposes only `package-0` and `core` domains;
the Intel nodes expose `package-0`, `package-1`, and `dram`. The pilot
harmonizes this by excluding DRAM on every site. That is the right call, but
it must be stated in the paper: our worker energy is package-only, so it
understates the Intel nodes slightly relative to a package+DRAM boundary.

## Results

| Site | P95 latency | J/request | Busy W above idle | Idle W | gCO2e/kWh | mgCO2e/request |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| NCAR | 0.338 s | 7.07 | 31.1 | 46.1 | 428.27 | 0.841 |
| UC | 0.939 s | 27.42 | 35.5 | 29.8 | 314.73 | 2.397 |
| TACC | 0.782 s | 22.80 | 33.0 | 52.9 | 378.94 | 2.400 |

## Finding A: the dirtiest grid is the lowest-carbon site

NCAR has the highest grid carbon intensity of the three sites (428 vs 379 and
315 gCO2e/kWh) and still emits 2.85x less carbon per request than either
other site. This is a stronger and cleaner statement of the paper's current
Finding 3 than the existing TACC/UC comparison, and the margin is large
enough to survive repetition.

Replace the current Finding 3 evidence with this once the measurement is
repeated properly.

## Finding B: the energy gap comes from service time, not power draw

Incremental power while serving is nearly identical across the three
heterogeneous sites: 31.1, 33.0, and 35.5 W above idle, a 14% spread. Service
time varies 3.4x: 0.227, 0.691, and 0.773 s mean pipeline time. Energy per
request is their product and reproduces the measured value exactly on all
three sites.

Two consequences:

1. For this workload, worker energy per request is well modeled as
   `busy_power_above_idle x service_time`. The CP-SAT profile can carry one
   busy-power constant and one service-time curve per worker and CPU
   configuration instead of an independent energy curve. This should be
   verified at higher load before relying on it.
2. The carbon ranking is driven mainly by per-core speed, moderated by grid
   intensity. Hardware generation is therefore a first-order variable: the
   AMD node is Zen 5 while the Xeon Gold 6240R and 6126 are 2019 and 2017
   parts. The paper must present this as measured heterogeneity, not as a
   vendor claim.

## Finding C: the TACC/UC ranking swap is real but unusable

Ranking by P95 latency gives NCAR, TACC, UC. Ranking by carbon per request
gives NCAR, UC, TACC. TACC and UC therefore swap between the QoS-optimal and
carbon-optimal order, which is exactly the divergence the design argues for.

But their carbon difference is 0.1% (2.400 vs 2.397 mgCO2e), far inside run
to run noise. Do not claim this divergence from this data. Either show it at a
load where completion rates differ, or rest the argument on Finding A.

## Finding D: idle baselines are inconsistent across identical nodes

Package idle power, measured in the same 30-second window:

| Node | Hardware | Package idle W | DRAM W | Used in pilot |
| --- | --- | ---: | ---: | --- |
| eco-worker-uc | Xeon Gold 6126 (2x12c) | 87.35 | 12.21 | no |
| eco-controller | Xeon E5-2670 v3 (2x12c) | 82.21 | 13.12 | no |
| eco-worker-tacc-2 | Xeon Gold 6240R (2x24c) | 76.47 | 13.74 | no |
| eco-worker-tacc | Xeon Gold 6240R (2x24c) | 53.01 | 4.41 | yes |
| eco-worker-ncar | AMD EPYC 4545P (16c) | 47.28 | 0.00 | yes |
| eco-worker-uc-2 | Xeon Gold 6126 (2x12c) | 29.89 | 1.15 | yes |

The two TACC workers are the same hardware and differ 1.44x. The two UC
workers are the same hardware and differ 2.92x. DRAM power tracks the same
pattern, which points to residual activity rather than power-management
settings: a genuinely idle node should not draw 12 W of DRAM power. The
controller's high idle is expected, since the Qwen model stays resident.

The pilot happened to select the lowest-idle worker at TACC and at UC, which
is the conservative choice, because an inflated idle baseline would deflate
the reported incremental energy. Finding A therefore survives: if anything,
NCAR's advantage over the Intel nodes is understated, since NCAR's idle is
the cleanest of the three measured.

Before the characterization run, confirm what is running on every node during
the idle window and re-measure. Per-worker profiles are an input to CP-SAT,
so an artifact here propagates into every placement decision.

## Finding E: the AMD/Intel energy boundary is not like-for-like

NCAR is an AMD EPYC 4545P; the other workers are Intel Xeons. Package RAPL
does not mean the same thing on the two vendors, so the cross-site energy
comparison needs qualification. The confound has two parts with very
different severity.

### Part 1: the excluded DRAM term is small and boundable

Measured DRAM power above idle on the Intel workers is +0.97 W (TACC) and
+0.75 W (UC) during service. AMD exposes no DRAM domain, so NCAR's DIMM power
is unknown, but there is no reason to expect it to be an order of magnitude
larger.

For NCAR to lose its carbon lead, it would need +13.1 J/request of hidden
energy, which over its 0.227 s service time is **+58 W** sustained: 1.9x its
entire measured busy power. Assuming NCAR's unmeasured DRAM equals the largest
Intel value, or 3x it:

| Assumed NCAR DRAM above idle | mgCO2e/request | Still ahead by |
| ---: | ---: | ---: |
| +4.4 W | 0.960 | 2.50x |
| +10.0 W | 1.111 | 2.16x |
| +15.0 W | 1.246 | 1.92x |

The DRAM asymmetry alone cannot overturn Finding A.

### Part 2: the package domains cover different silicon

This is the real problem. On NCAR the core domain rises only +0.64 W under
load while the package rises +3.33 W, so 81% of its dynamic response comes
from non-core silicon: the IO die, Infinity Fabric, and memory controller.
The Intel nodes never exported a core domain, so the same decomposition is
not available for them, and their package covers a different arrangement of
uncore and mesh.

NCAR also idles at 47.28 W package while its cores draw 1.55 W. Roughly 46 W
of non-core idle power on a 16-core part is high. Subtracting idle removes any
static offset, but it does not prove the two vendors scale their dynamic
reporting comparably.

Conclusion: **package-RAPL joules are not directly comparable across vendors**
and the paper must not present them as if they were.

### What survives the confound

Service time is measured with a clock, not a meter. NCAR completes the same
pipeline 3.04x faster than TACC and 3.41x faster than UC. Busy power above
idle is within 14% across all three sites. The energy gap is therefore mostly
"finishes sooner," which no difference in RAPL semantics can manufacture.

### The fix: whole-node DCMI as the primary cross-site metric

IPMI/DCMI reports whole-node power at one boundary for every vendor, including
DRAM, fans, and PSU losses. It was verified active on all five Intel nodes on
2026-11-25 (`runs/setup-20261125/logs/*-check.log`). **It is unverified on
eco-worker-ncar**, which was added two days later.

Plan:

1. Verify DCMI on the AMD node first. This gates the cross-site comparison.
2. If it works, report whole-node energy as the primary cross-site number and
   keep RAPL as a within-vendor component breakdown.
3. DCMI samples at about 1 Hz, which is too coarse for a single 0.2-0.8 s
   request but adequate over a ten-minute window with many requests. This is a
   further reason to use the longer measurement windows already planned.
4. If DCMI does not work on the AMD node, report NCAR's energy separately with
   the boundary stated, and rest the cross-site claim on service time plus a
   bounded-energy argument rather than on a single joules figure.

## Issues to fix before the characterization run

0. **Verify DCMI on eco-worker-ncar** (Finding E). This gates every
   cross-vendor energy claim and should be the first command run.
1. **Carbon intensity is 49.5 hours stale.** The stored observations are from
   2026-11-25T23:45Z; the pilot ran 2026-11-28T01:13Z. Every carbon number
   above is a snapshot conversion, not a time-aligned measurement. Collect
   intensity concurrently with each run window. The analyzer now warns when
   the gap exceeds one hour.
2. **No driver script was saved.** The pilot ran from
   `/tmp/ecocontinuum-characterization-pilot-20261127/` and nothing in
   `scripts/` reproduces it. Commit the driver before the full run.
3. **Sample size is pilot-grade.** 14 requests, one 20-second window, one seed,
   one load level, one arrival pattern. No confidence intervals are possible.
4. **Idle baselines are inconsistent across identical nodes** (Finding D).
   Audit what runs on each node and re-measure idle before profiling.
5. **One worker per site was measured.** `eco-worker-tacc` and
   `eco-worker-uc-2` were selected. The second worker at each site is
   unprofiled, and the CP-SAT model needs a profile per worker.

## What this changes in the paper

- Finding 3 becomes stronger and should be re-stated around NCAR.
- Section II needs a third site in the workload-carbon figure.
- The methodology must state the package-only energy boundary and why.
- The claim that energy per request decomposes into busy power times service
  time is new, supports the profile design, and is worth one sentence in the
  design section if it holds at higher load.
