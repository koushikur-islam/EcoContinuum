# First measured experiment

This is the initial midterm calibration, not a claim that the synthetic video
is a production trace. It establishes repeatable node energy, runtime, and
site differences before adding the controller service.

## Preconditions

On each worker, install Docker, `freeipmi-tools`, and the matching Linux
performance tools. Confirm the following both succeed:

```bash
sudo ipmi-dcmi --get-system-power-statistics
sudo perf stat -a -e power/energy-pkg/,power/energy-ram/ sleep 30
```

Copy this repository to `/home/cc/EcoContinuum` on both workers. Run all
measurements when no other user workload is present.

## Idle baselines

Run one five-minute idle window before each set of trials:

```bash
sudo bash scripts/measure_idle_window.sh --site cloud
sudo bash scripts/measure_idle_window.sh --site edge
```

The scripts write one directory per run under
`/home/cc/ecocontinuum-results`. Retain `metadata.txt`, `rapl.csv`,
`dcmi.csv`, and UTC timestamps. `rapl.csv` is CPU/memory-domain energy;
DCMI samples are a separate whole-node power observation.

## Video trials

The workload uses FFmpeg's deterministic `testsrc2` source. The input download
and Docker image pull happen before the measured interval, so they are not
accidentally reported as compute energy.

```bash
sudo bash scripts/run_video_trial.sh --site cloud --duration-seconds 300 --threads 8
sudo bash scripts/run_video_trial.sh --site edge --duration-seconds 300 --threads 8
```

Perform at least three trials per site. Alternate sites rather than running all
cloud trials first. Preserve the output directory from every successful and
failed run.

## Reporting

For each run, report elapsed wall-clock time, RAPL package joules, RAPL RAM
joules, DCMI samples, worker role, hardware metadata, container image digest,
and workload parameters. Calculate dynamic energy only after subtracting a
same-node, same-duration idle baseline; keep raw observed energy in the dataset
as well.

Do not call the two role labels a physical edge deployment merely because they
run at different sites. State that they are UC cloud-role and TACC edge-role
workers in a distributed Chameleon testbed.
