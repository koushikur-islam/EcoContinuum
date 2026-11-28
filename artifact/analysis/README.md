# Analysis log

Every analysis run writes a timestamped pair of files here:

- `<finding>-<UTC timestamp>.md`   human-readable log
- `<finding>-<UTC timestamp>.json` machine-readable record

Rules:

- No run, case, or call is ever excluded. Where data is split, it is split on
  a **measured covariate** (for example prefill state) and every bucket is
  reported with its count.
- Files are append-only in practice: never overwrite or delete an earlier log.
  Re-running an analyzer produces a new timestamp.
- Each log states the policy it followed and the completeness counts.

Analyzers:

| Script | Covers |
| --- | --- |
| `scripts/analyze_finding1_llm_cost.py` | Finding 1, LLM control cost vs context |
| `scripts/analyze_site_characterization.py` | Finding 3, site energy and carbon |
| `scripts/audit_node_idle.sh` | node activity before idle measurement |
| `scripts/verify_ncar_power_boundary.sh` | AMD/Intel energy boundary (NCAR, now dropped) |
