# Artifact and experiment records

The goal is a reviewer-runnable artifact with enough information to understand
the setup, reproduce supported experiments, and inspect the recorded evidence.
The repository includes a verified two-site deployment and calibration runner.
The final policy experiment runner remains under development. This document
sets the record-keeping convention; a successful calibration does not establish
the paper's evaluation claims.

## What a run must retain

Use a separate directory in `runs/` for every attempt, including failed and
interrupted runs. Never overwrite a previous run. For each attempt preserve:

- `metadata.json`: unique run ID, UTC creation time, Git revision and dirty
  status, Python/platform version, configuration hash, and run status.
- `config.json`: the exact non-secret configuration used, including policy,
  workload, seed, arrival trace, workers, model/serving settings, and deadline
  when those apply. Record image digests and model versions, not just tags.
- `inputs/`: trace and carbon-input snapshots, or checksums and permanent
  references if licensing or size prevents redistribution. Record source,
  region, units, time coverage, and access restrictions for carbon data.
- `raw/`: timestamped per-node energy observations and domains, events,
  decisions, job outcomes, and transfer measurements, including failures.
  Retain raw observations separately from idle-adjusted values and analysis.
- `logs/`: controller, workers, model server, workload, and collection logs;
  include error messages and startup/shutdown timestamps where available.
- `analysis/`: derived tables and figures, with the command and code version
  used to create them.

Use UTC timestamps and document units and missing values. Keep measurement
windows non-overlapping when adding node energy, and do not add controller or
handoff energy twice. A policy's per-job result is not automatically a
container-level energy measurement. Maintain a separate record of hardware,
OS, GPU, energy-counter availability, network setup, and software versions.

Initialize a record from a prepared, non-secret JSON configuration:

```sh
python3 scripts/init_run.py --config config/experiment.example.json
```

This creates a directory and records the configuration and local provenance;
it does **not** execute or monitor an experiment, collect logs, change status,
or copy inputs. Future runners must do those things and preserve failed runs.
Only use the example configuration for a dry run; it does not describe an
actual testbed deployment.

The following command runs the same short Poisson trace at TACC and UC and
retains request results, pod inventories, and matching raw Prometheus RAPL
windows:

```sh
bash scripts/k3s/run_calibration.sh
```

Its summary is a health and calibration result. It must not be substituted for
repeated, randomized policy experiments.

## Sharing and review

Do not put credentials, tokens, private keys, or sensitive addresses in
configs, traces, or logs. Review files before publication. Keep raw data and
logs in the run directory locally; they are not blanket-ignored by Git. Large
datasets, model weights, and restricted Electricity Maps data may require a
separate licensed archive or repository release with checksums and access
instructions. Do not assume Git hosting accepts arbitrary file sizes or that
third-party traces may be redistributed.

As the project develops, document setup commands, pinned dependencies and
container digests, access requirements, estimated runtime, hardware and energy
measurement limitations, a small smoke test, and commands mapping results to
the figures and tables. If GPU or Chameleon access is necessary, say so and
provide any feasible smaller local test. Those instructions must be verified
on an independent checkout before claiming artifact reproducibility.
