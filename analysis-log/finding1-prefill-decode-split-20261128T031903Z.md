# Finding 1: prefill against decode in cold calls

Generated 20261128T031903Z (UTC). Source: all `runs/llm-motivation-*/raw/nodes-*-sequential.json`.
Every call is included; none excluded. Cold is `prompt_eval_duration >= 0.1` s.

Total calls read: 40; cold: 23.

| Prompt tokens | Calls | Prefill (s) | Decode (s) | Prefill share | Out tokens |
|---|---|---|---|---|---|
| 1114 | 9 | 0.57 | 0.96 | 37% | 69 |
| 10048 | 9 | 7.06 | 1.34 | 84% | 90 |
| 29906 | 5 | 31.64 | 1.33 | 96% | 80 |

## Reading

Decode time is near-flat across prompt sizes because the answer length is fixed by the
task, not by the prompt. Prefill grows with context, so it takes over the call: the cost
of an LLM escalation is set by how much continuum state the prompt carries, not by how
long the answer is. This is the mechanism behind panel (b): energy per call tracks prompt
tokens.

Plotted as panel (c) of `reports/figures/finding1-llm-cost.pdf`.
