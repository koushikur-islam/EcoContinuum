#!/usr/bin/env python3
"""Generate node-pinned Deployments and the matching topology file.

EcoContinuum sets a replica count per (worker, CPU configuration), and
Kubernetes offers no way to say "three replicas on that node". So each pair
gets its own Deployment, pinned with a node selector and scaled to zero when
unused. The replica count of that Deployment *is* the solver's variable.

One replica is a whole pipeline: gateway, analysis and transcode in a single
pod talking over localhost. That matters for the model -- the profiles record
serving capacity and energy *per replica*, so a replica has to be a complete,
independently schedulable unit of service. Splitting the roles into separate
Deployments would make a replica a fraction of a pipeline and the profile
numbers would no longer mean anything.

The topology file is written from the same data as the manifests, so the
Deployment names, node names and ports cannot drift apart. That mismatch is
the failure preflight spends most of its effort looking for.

Usage:
  python3 scripts/generate_manifests.py \\
      --profiles config/profiles/video-pipeline.seed.json \\
      --out deploy/k3s/generated
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from ecocontinuum.profiles import ProfileStore  # noqa: E402

# Node addresses reachable from the client VM, from deploy/k3s/topology.env.
NODE_ADDRESS = {
    "eco-worker-tacc": "10.52.0.201",
    "eco-worker-tacc-2": "10.52.1.47",
    "eco-worker-uc": "192.5.86.242",
    "eco-worker-uc-2": "10.140.81.129",
}
KUBE_CONTEXT = {"tacc": "eco-tacc", "uc": "eco-uc"}
IMAGE = "ecocontinuum/video-pipeline:0.1.0"
SERVICE_LABEL = "video-pipeline"
SHARED_NODEPORT = 30200
NAMESPACE = "ecocontinuum"
BASE_NODEPORT = 30100

# Taken from workloads/continuum-video/k8s/workload.yaml, which is the
# configuration the characterization actually measured. Deriving these from
# the profile's cpu_request_millicores instead was wrong: that field is an
# assumed value, and using it capped the pod at 2 cores against the 14 the
# measured deployment could burst to, so every transcode hit the client
# timeout.
#
# requests drive scheduling and are what the solver fits against worker
# capacity; limits allow the burst the pipeline needs to meet its intent.
ROLE_SPLIT = {
    "gateway":   {"port": 8080, "request_cpu_m": 250,  "limit_cpu_m": 2000,
                  "request_mem_mi": 256, "limit_mem_mi": 1024},
    "analysis":  {"port": 8081, "request_cpu_m": 1000, "limit_cpu_m": 4000,
                  "request_mem_mi": 512, "limit_mem_mi": 2048},
    "transcode": {"port": 8082, "request_cpu_m": 2000, "limit_cpu_m": 8000,
                  "request_mem_mi": 512, "limit_mem_mi": 2048},
}
#: What one replica requests in total. The profile store must agree with this
#: or the solver will fit the wrong number of replicas onto a worker.
POD_REQUEST_CPU_M = sum(r["request_cpu_m"] for r in ROLE_SPLIT.values())
POD_REQUEST_MEM_MI = sum(r["request_mem_mi"] for r in ROLE_SPLIT.values())


def deployment(name: str, worker: str) -> dict:
    containers = []
    for role, share in ROLE_SPLIT.items():
        env = [{"name": "SERVICE_ROLE", "value": role},
               {"name": "PORT", "value": str(share["port"])}]
        if role == "transcode":
            env.append({"name": "FFMPEG_THREADS", "value": "2"})
        if role == "gateway":
            env += [
                {"name": "ANALYSIS_URL",
                 "value": f"http://127.0.0.1:{ROLE_SPLIT['analysis']['port']}/process"},
                {"name": "TRANSCODE_URL",
                 "value": f"http://127.0.0.1:{ROLE_SPLIT['transcode']['port']}/process"},
            ]
        container = {
            "name": role,
            "image": IMAGE,
            "imagePullPolicy": "Never",
            "env": env,
            # The image binds 8080; each role needs its own port in a shared
            # network namespace, so the bind address is overridden here.
            "command": ["gunicorn", "--workers", "1", "--threads", "4",
                        "--timeout", "180",
                        "--bind", f"0.0.0.0:{share['port']}", "app.service:app"],
            "ports": [{"name": role[:15], "containerPort": share["port"]}],
            "resources": {
                "requests": {"cpu": f"{share['request_cpu_m']}m",
                             "memory": f"{share['request_mem_mi']}Mi"},
                "limits": {"cpu": f"{share['limit_cpu_m']}m",
                           "memory": f"{share['limit_mem_mi']}Mi"},
            },
        }
        if role == "gateway":
            container["readinessProbe"] = {
                "httpGet": {"path": "/healthz", "port": share["port"]},
                "initialDelaySeconds": 3, "periodSeconds": 3,
            }
        containers.append(container)

    return {
        "apiVersion": "apps/v1", "kind": "Deployment",
        "metadata": {"name": name, "namespace": NAMESPACE,
                     "labels": {"app": name,
                                "ecocontinuum.io/component": "workload"}},
        "spec": {
            # Zero until the controller scales it. The initial placement is
            # applied by reset_placement.py, not baked into the manifest.
            "replicas": 0,
            "selector": {"matchLabels": {"app": name}},
            "template": {
                "metadata": {
                    "labels": {"app": name,
                               "ecocontinuum.io/service": SERVICE_LABEL},
                    "annotations": {"prometheus.io/scrape": "true",
                                    "prometheus.io/port": "8080",
                                    "prometheus.io/path": "/metrics"},
                },
                "spec": {
                    "nodeSelector": {"kubernetes.io/hostname": worker},
                    "containers": containers,
                },
            },
        },
    }


def shared_service(service_id: str, node_port: int) -> dict:
    """One Service across every pinned Deployment of this service.

    Kubernetes balances evenly over all ready pods regardless of node, which
    is exactly the optimal split when the candidate workers are identical --
    as the two TACC workers are. That makes Envoy unnecessary for a
    single-site run: the solver still chooses replica counts and placement,
    and uniform routing over identical replicas is what its own objective
    would pick anyway.

    Weighted routing is only required once workers differ enough that the
    split itself carries carbon, which is the cross-site case.
    """
    return {
        "apiVersion": "v1", "kind": "Service",
        "metadata": {"name": service_id, "namespace": NAMESPACE},
        "spec": {
            "type": "NodePort",
            "selector": {"ecocontinuum.io/service": service_id},
            "ports": [{"name": "http", "port": 8080,
                       "targetPort": ROLE_SPLIT["gateway"]["port"],
                       "nodePort": node_port}],
        },
    }


def service(name: str, node_port: int) -> dict:
    return {
        "apiVersion": "v1", "kind": "Service",
        "metadata": {"name": name, "namespace": NAMESPACE},
        "spec": {
            "type": "NodePort",
            "selector": {"app": name},
            "ports": [{"name": "http", "port": 8080,
                       "targetPort": ROLE_SPLIT["gateway"]["port"],
                       "nodePort": node_port}],
        },
    }


def manifest_list(items: list[dict]) -> str:
    """A v1 List as JSON.

    kubectl applies JSON as readily as YAML, and emitting JSON removes a
    hand-written serializer from the path between the profile store and the
    cluster. One fewer thing that can be subtly wrong.
    """
    return json.dumps(
        {"apiVersion": "v1", "kind": "List", "items": items}, indent=2
    ) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profiles", type=pathlib.Path, required=True)
    ap.add_argument("--out", type=pathlib.Path, default=ROOT / "deploy/k3s/generated")
    ap.add_argument("--topology-out", type=pathlib.Path,
                    default=ROOT / "config/backends.local.json")
    ap.add_argument("--service", default="video-pipeline")
    ap.add_argument("--initial-worker", default="eco-worker-tacc",
                    help="the single worker every arm starts on")
    ap.add_argument("--only-site", default=None,
                    help="restrict to one site, e.g. tacc. Removes every "
                         "cross-site dependency: no second kubeconfig, no "
                         "cross-site firewall rule, no Envoy.")
    args = ap.parse_args()

    profiles = ProfileStore.load(args.profiles)
    args.out.mkdir(parents=True, exist_ok=True)

    by_site: dict[str, list[str]] = {}
    deployments, backends, initial = [], [], []
    for index, (worker, cpu_config) in enumerate(profiles.pairs()):
        profile = profiles.config(worker, cpu_config)
        site = profiles.worker(worker).site
        if args.only_site and site != args.only_site:
            continue
        name = f"{args.service}-{worker}".replace("_", "-")
        node_port = BASE_NODEPORT + index
        docs = [deployment(name, worker), service(name, node_port)]
        by_site.setdefault(site, []).extend(docs)
        deployments.append({"worker": worker, "cpu_config": cpu_config,
                            "site": site, "name": name, "namespace": NAMESPACE})
        address = NODE_ADDRESS.get(worker)
        if address is None:
            print(f"WARNING: no address known for {worker}; edit the topology file",
                  file=sys.stderr)
            address = "CHANGE-ME"
        backends.append({"worker": worker, "cpu_config": cpu_config,
                         "address": address, "port": node_port})
        initial.append({"worker": worker, "cpu_config": cpu_config,
                        "replicas": 1 if worker == args.initial_worker else 0})

    namespace = {"apiVersion": "v1", "kind": "Namespace",
                 "metadata": {"name": NAMESPACE}}
    written = []
    for site, docs in by_site.items():
        extra = [shared_service(args.service, SHARED_NODEPORT)] if args.only_site else []
        path = args.out / f"{site}-workload.json"
        path.write_text(manifest_list([namespace] + docs + extra))
        written.append(path)

    topology = {
        "_comment": "Generated by scripts/generate_manifests.py. Regenerate "
                    "rather than hand-editing, so Deployment names, node names "
                    "and ports stay consistent with the manifests.",
        "service": args.service,
        "listener_port": 10000,
        "shared_nodeport": SHARED_NODEPORT,
        "single_site": args.only_site,
        "contexts": {s: KUBE_CONTEXT.get(s, f"eco-{s}") for s in by_site},
        "deployments": deployments,
        "backends": backends,
        "initial_replicas": initial,
    }
    args.topology_out.write_text(json.dumps(topology, indent=2) + "\n")

    def shown(path: pathlib.Path) -> str:
        try:
            return str(path.relative_to(ROOT))
        except ValueError:
            return str(path)

    mismatch = [
        f"{w}/{c}: profile says {profiles.config(w, c).cpu_request_millicores:.0f}m"
        f"/{profiles.config(w, c).memory_request_mib:.0f}Mi, manifests request "
        f"{POD_REQUEST_CPU_M}m/{POD_REQUEST_MEM_MI}Mi"
        for w, c in profiles.pairs()
        if abs(profiles.config(w, c).cpu_request_millicores - POD_REQUEST_CPU_M) > 1
    ]
    if mismatch:
        print("\nWARNING: the profile store disagrees with the manifests. The "
              "solver fits replicas onto workers using the profile's figures, "
              "so they must match what Kubernetes actually reserves:",
              file=sys.stderr)
        for line in mismatch:
            print(f"  {line}", file=sys.stderr)
        print("  Fix with: python3 scripts/build_seed_profiles.py\n", file=sys.stderr)

    for path in written:
        print(f"manifests  {shown(path)}")
    print(f"topology   {shown(args.topology_out)}")
    print(f"\n{len(deployments)} deployments, initial placement: "
          f"{args.initial_worker} x1, all others 0")
    if args.only_site:
        print(f"single-site ({args.only_site}): shared Service "
              f"{args.service} on NodePort {SHARED_NODEPORT}; no Envoy needed")
    print("\nApply per site, each against its own cluster:")
    for site, path in zip(by_site, written):
        print(f"  kubectl --context {KUBE_CONTEXT.get(site, 'eco-' + site)} "
              f"apply -f {shown(path)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
