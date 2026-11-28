# Problem motivation study

This study asks whether carbon-aware runtime assurance addresses a measurable
problem before evaluating EcoContinuum's recovery policy. It separates two
carbon sources: the LLM control path used for root-cause analysis and corrective
action, and the execution location selected for the managed service.

## What related systems account for

### IntentContinuum

IntentContinuum uses GPT-4o as the decision maker after a response-time
violation. Its released implementation collects cluster placement, CPU and
memory utilization, network topology and traffic, builds a combined prompt,
and asks GPT-4o for both the root cause and corrective actions. The paper's
scalability experiment reports 4,916 input tokens at 10 nodes and 38,552 at
600 nodes, with average GPT-4o response times between 12.45 and 14.50 seconds.
Some 700-node prompts fail because of the context limit.

The paper evaluates response time, intent satisfaction, resource utilization,
GPT latency, and token count. It does not report decision energy or carbon.
The released source contains no carbon or energy accounting in its control
loop. Energy efficiency is mentioned as a possible intent, but it is not part
of the reported runtime assurance evaluation.

### CarbonEdge

CarbonEdge accounts for workload energy, resource heterogeneity, regional
carbon intensity, and latency when placing edge applications. It reports
placement-computation time and memory overhead, but not the energy or carbon
of its control plane. More importantly for this project, CarbonEdge explicitly
does not automatically redeploy applications as workload or carbon intensity
changes, to preserve service continuity and keep computational overhead low.
It therefore establishes the value of carbon-aware placement but does not
study LLM-based violation recovery or carbon-aware runtime reconfiguration.

### LowCarb

LowCarb is an important exception and must not be described as overlooking
scheduler carbon. It includes DQN inference carbon in each function's carbon
footprint and amortizes DQN training carbon across function invocations.
Its scope is serverless function execution and keep-alive placement using a
small fixed-size DQN state, rather than large-context LLM root-cause analysis
and corrective action for running microservices.

### RLSA

RLSA already establishes that an LLM need not be called for every scheduling
bid. It learns a gate between an LLM bidder and a neural surrogate and optimizes
makespan, balance, and an inference-latency cost. Its reported metrics are
makespan, LLM calls per job, and fairness; it does not measure inference energy
or carbon, carbon-aware placement, or time-to-recover a runtime QoS violation.
EcoContinuum therefore cannot claim generic LLM gating as its novelty.

## Measured controller cost

We profiled local Qwen 2.5 3B on the two-P100 TACC controller. Measurements
include CPU-package and DRAM RAPL plus both GPUs. Loaded-idle power is removed
from inference energy. The prompt represents IntentContinuum-style response-time
RCA and corrective action and changes monitored node values for every request,
preventing exact-prefix caching from dominating the result.

| Runtime context | Mode | Mean latency | P95 latency | Incremental energy/decision |
| --- | ---: | ---: | ---: | ---: |
| 10 nodes, 1.1k input tokens | sequential | 1.58 s | 1.83 s | 229 J |
| 100 nodes, 10.1k input tokens | sequential | 9.07 s | 9.54 s | 1.52 kJ |
| 300 nodes, 30.0k input tokens | sequential | 34.32 s | 34.86 s | 5.92 kJ |
| 100 nodes, concurrency 4 | concurrent | 10.94 s | 16.11 s | 372 J |
| 100 nodes, concurrency 8 | concurrent | 9.92 s | 17.29 s | 193 J |

Keeping Qwen resident adds only 3.18 W on this server, or 0.076 kWh per day.
Thus, loaded-idle power is not the main issue in this deployment. Batching makes
each decision cheaper, but it increases tail decision latency. Fresh large
contexts create the largest energy and recovery-time cost.

## Measured service cost and load boundary

The same containerized OpenCV and FFmpeg pipeline was replayed at TACC and UC
under Poisson, Gaussian, and bursty arrivals. Worker energy includes CPU-package
and DRAM RAPL after removing the measured worker idle baseline.

At low and moderate load, every request succeeds. A successful request uses
10.7--15.6 J at TACC and 29.8--36.2 J at UC. At 4 requests/s, queueing becomes
visible. For bursty traffic, TACC completes 89.3% of requests with 9.52 s P95
latency, while UC completes 64.9% with 20.15 s P95 latency. These are conditions
under which a runtime assurance controller would receive clustered violations.

One sequential 10k-token LLM decision uses the measured energy of approximately
42--143 successful service requests. One 30k-token decision corresponds to
approximately 163--555 requests. With eight concurrent calls, the 10k-token
case falls to approximately 5--18 requests per decision, showing why serving
configuration must be part of the evaluation.

## Placement implication

UC uses more worker energy per successful request in every tested condition,
even though its idle power is lower. UC is lower-carbon only when its grid
carbon intensity is sufficiently below TACC's. For the measured load cases,
the crossover condition is

```text
CI_UC / CI_TACC < E_TACC / E_UC,
```

and the measured right-hand side ranges from 0.33 to 0.62. This demonstrates
why selecting the lowest-intensity region alone is insufficient: the runtime
load and worker efficiency change which site has lower operational carbon.

## What the study establishes

1. IntentContinuum-style LLM reasoning has measurable energy and a context-size
   dependent latency that can sit directly on the QoS recovery path.
2. Bursty application load creates clustered violations while concurrent LLM
   requests increase tail decision latency.
3. Batching and prompt caching materially reduce inference cost, so an honest
   system must model the serving configuration rather than assume a fixed cost.
4. Carbon-aware runtime placement requires both site carbon intensity and
   measured service energy; grid intensity alone can choose the wrong site.

## What is not yet established

These are single characterization runs on one LLM model and one application.
The LLM and service measurements cover different hardware domains: controller
CPU/DRAM plus GPUs versus worker CPU/DRAM. They are suitable for operational
accounting, but not for claiming model-only energy. The runs do not yet show
that an actual corrective action restores QoS, that a migration reduces net
carbon, or that EcoContinuum outperforms a baseline. Time-aligned Electricity
Maps observations must also be attached before reporting gCO2e results.

The next experiment should trigger controlled CPU and replica violations and
compare deterministic recovery, always-LLM recovery, and the hybrid path using
time-to-recovery, violation area, action validity, LLM calls, controller energy,
worker energy, and total operational carbon.

## Evidence locations

- Dynamic-context LLM run: `runs/llm-motivation-20261126T054056Z/`
- Matched service-load run: `runs/service-motivation-20261126T054721Z/`
- Cross-layer comparison: `runs/motivation-comparison-20261126T061000Z/`
- IntentContinuum artifact revision: `third_party/IntentContinuum/` at commit
  `9b8351eaab0c449b29887b2b43c0073339efbeda`

## Primary sources

- IntentContinuum paper: <https://arxiv.org/abs/2504.04429>
- IntentContinuum artifact: <https://github.com/disnetlab/IntentContinuum>
- CarbonEdge paper: <https://doi.org/10.1145/3731545.3731576>
- LowCarb paper: <https://doi.org/10.1109/HPCA68181.2026.11408586>
- RLSA proceedings entry: <https://sc26.supercomputing.org/proceedings/workshops/workshop_pages/ws_worksp128.html>

