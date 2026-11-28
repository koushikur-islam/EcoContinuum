# EcoContinuum

EcoContinuum is a research prototype for studying LLM-assisted QoS recovery
across geographically distributed workers. The current final-project plan
compares a rule-based path, an always-LLM path, and a selective path, measuring
recovery, latency, energy, and estimated operational carbon. The repository
now includes a two-site K3s deployment, an instrumented video pipeline, and an
exact synthetic-trace replayer. The runtime assurance controller and policy
evaluation remain under development.

The original midterm materials are preserved in
[`archive/midterm/`](archive/midterm/README.md). The current research scope and
evaluation plan are in [the project plan](docs/coursework-project-plan.md).

## Repository layout

| Path | Purpose |
| --- | --- |
| `src/ecocontinuum/` | Shared Python code; currently arrival generation and carbon helpers. |
| `scripts/` | Command-line tools for preparing inputs and experiment records. |
| `config/` | Example experiment configurations; keep credentials and local settings out of version control. |
| `data/traces/examples/` | Saved synthetic arrival examples, not measured testbed results. |
| `runs/` | One directory per experiment, containing its configuration, metadata, data, and logs. |
| `docs/` | Project scope, experiment procedure, and artifact records. |
| `tests/` | Local tests for implemented code. |
| `archive/midterm/` | Snapshot of the earlier report, prototype, and local files. |

See [the artifact and run guide](docs/artifact-guide.md) before collecting data.
The guide describes what must be saved and what is still planned; a directory
layout alone does not establish reproducibility or an accepted artifact.
The [Electricity Maps guide](docs/electricity-maps.md) explains academic access,
the regional carbon-intensity collectors, and the current coordinate-derived
site mappings. These are grid proxies, not verified facility-specific signals.
The [worker-profiling guide](docs/worker-profiling.md) describes the initial
FFmpeg energy measurements and their limits.
The [multi-cluster guide](docs/multicluster-testbed.md) describes the K3s
topology, workload, monitoring boundary and deployment procedure.
The [problem motivation study](docs/problem-motivation-study.md) records the
literature boundary and the initial controller-versus-service measurements.

## Local checks

The existing tools use the Python standard library. From the repository root:

```sh
PYTHONPATH=src python3 -m unittest discover -s tests
python3 scripts/generate_arrivals.py --help
python3 scripts/init_run.py --help
```

No testbed, API key, or model download is needed for these checks. Do not use
the old midterm deployment scripts for the new topology without reviewing and
adapting them.
