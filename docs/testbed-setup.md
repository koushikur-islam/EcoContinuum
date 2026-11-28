# Testbed setup

The active final-project setup uses one controller and five workers across
three Chameleon sites. NCAR contributes one schedulable K3s server/worker.
Store access details in a local SSH configuration, not in this repository.
Node availability and IP addresses change with leases.

`scripts/node_inventory.sh` collects hardware, operating-system and tool
information. `scripts/check_node_tools.sh` checks Docker and the available
host-level energy interfaces. Both can be run on a node as the SSH user with
passwordless sudo. The scripts do not measure per-container energy.

`scripts/install_worker_tools.sh` installs baseline Ubuntu worker dependencies,
including Docker, FFmpeg, FreeIPMI and performance tools matching the *running*
kernel. It assumes the matching Ubuntu package is still available and it is
not a locked dependency manifest. Always record actual installed versions and
verify the energy counters on each machine. The Docker group is not modified;
these checks use `sudo` for Docker and energy access.

The existing controller image contained NVIDIA open kernel modules that did not
support its Tesla P100 GPUs. The setup log records the switch to a proprietary
driver, along with the package configuration failure encountered during that
switch. GPU readiness must be checked with `nvidia-smi`, not assumed from the
image name. RAPL measures CPU package and DRAM domains, not GPU energy; GPU
power observations and their sampling interval must be recorded separately.
`scripts/sample_gpu_power.py` can save timestamped raw board-power samples;
it does not calculate energy or attribute power to a particular request. Its
actual sampling times include the duration of each `nvidia-smi` call and can
be longer than the requested interval. Do not add GPU power or RAPL energy to
an overlapping whole-node DCMI estimate: that would count components twice.

On the controller, the generic `perf` wrapper did not match the running kernel;
the installed `/usr/lib/linux-tools/6.8.0-151-generic/perf` was tested directly
against CPU-package and DRAM events. Do not assume this path works for another
kernel without checking. Ollama 0.40.18 and Qwen 2.5 3B were smoke-tested with
GPU inference. The shared initial FFmpeg image is documented in
`artifacts/images/README.md`.

Initial inventory and package/setup logs are under `runs/setup-20261125/`.
They document setup, not a workload evaluation. Package repositories can
change, and reproducing a complete artifact will require pinned images,
dependencies, model versions, and a validated experiment runner.
