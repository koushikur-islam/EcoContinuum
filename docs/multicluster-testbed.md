# Multi-cluster testbed

EcoContinuum uses one K3s cluster per physical Chameleon site. The TACC
cluster has a dedicated GPU controller and two CPU workers. The UC cluster has
one server/worker and one agent. NCAR has one schedulable server/worker. The
three clusters do not stretch a Kubernetes pod network across unrelated
private site networks.

The pinned topology is in `deploy/k3s/topology.env`. Kubeconfig files, cluster
tokens and API credentials are not committed. `scripts/k3s/install_multicluster.sh`
installs K3s v1.37.2+k3s1. The TACC controller is tainted so that workload pods
do not interfere with local LLM measurements; the UC server remains schedulable
because that site has only two nodes.

Chameleon bare-metal sites do not enforce OpenStack security groups. Their
supported images run `firewalld` on each host. Before installing K3s,
`scripts/k3s/configure_firewall.sh` adds source-restricted host rules for TCP
6443, UDP 8472, TCP 10250 and TCP 30080. TACC accepts these ports only from
`10.52.0.0/22`; UC accepts them only from `10.140.80.0/22`. Do not replace
these source ranges with public access. The script also trusts the default K3s
pod (`10.42.0.0/16`) and service (`10.43.0.0/16`) networks, as required when
K3s runs with `firewalld` enabled. NCAR uses `172.20.0.0/24`; its Kubernetes
API and workload endpoint additionally accept source-restricted connections
from the TACC controller for cross-site orchestration and request routing.

The NCAR AMD EPYC host exposes cumulative package and core energy through the
Linux powercap/RAPL interface, but it does not expose a DRAM domain. NCAR
measurements therefore use package energy only and must not be described as
CPU-package-plus-DRAM energy or compared with that wider Intel boundary
without reporting the domain difference.

The initial workload is a three-service video pipeline. Its gateway invokes a
real OpenCV analysis stage and an FFmpeg H.264 transcode in parallel, then
records end-to-end completion. The same fixed 12-second video is pre-staged in
the image for matched runs. This initial setup therefore measures computation,
queueing and orchestration, but not wide-area video transfer.

Every service exposes Prometheus request counts and latency histograms. A small
RAPL exporter publishes cumulative host hardware-domain counters from
the backing powercap sysfs tree. These counters are node-level CPU package and DRAM data,
not per-pod energy. They must not be added to overlapping DCMI whole-node
measurements. The regional Electricity Maps observation remains a separate
time-varying input; carbon is computed later by aligning an energy interval to
the grid-region intensity for that site.

## Deployment

From the repository root, with the documented SSH aliases available:

```sh
bash scripts/k3s/configure_firewall.sh
bash scripts/k3s/install_multicluster.sh
bash scripts/k3s/build_and_deploy.sh
bash scripts/k3s/capture_cluster_state.sh
bash scripts/k3s/run_calibration.sh
```

For a direct smoke request from each site's server:

```sh
ssh eco-tacc-controller 'curl -sS -X POST http://10.52.0.201:30080/process -H "Content-Type: application/json" -d '\''{"request_id":"smoke-tacc","clip_seconds":3,"analysis_frames":12,"preset":"veryfast"}'\'''
ssh eco-worker-uc 'curl -sS -X POST http://10.140.81.65:30080/process -H "Content-Type: application/json" -d '\''{"request_id":"smoke-uc","clip_seconds":3,"analysis_frames":12,"preset":"veryfast"}'\'''
ssh eco-worker-ncar 'curl -sS -X POST http://172.20.0.164:30080/process -H "Content-Type: application/json" -d '\''{"request_id":"smoke-ncar","clip_seconds":3,"analysis_frames":12,"preset":"veryfast"}'\'''
```

Replay a saved arrival trace from a machine that can reach a selected gateway:

```sh
python3 workloads/continuum-video/loadgen/replay_trace.py \
  --trace data/traces/examples/poisson-seed42.jsonl \
  --endpoint http://WORKER_ADDRESS:30080/process \
  --output runs/TRACE_RUN/raw/requests.jsonl
```

For experiments, generate short calibration traces before using the ten-minute
examples. Record the target cluster, source location, workload parameters,
K3s version, image IDs, grid observations and full request results. Prometheus
is cluster-local; use a temporary SSH port forward when inspecting it instead
of exposing it publicly.
