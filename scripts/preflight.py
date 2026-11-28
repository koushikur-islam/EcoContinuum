#!/usr/bin/env python3
"""Validate everything a live run depends on, before the run starts.

A measurement run holds a cluster lease and takes tens of minutes. Nearly
every way it fails is visible in advance: a metric that is not being scraped,
a node name in the profile store that does not match the node name Kubernetes
reports, a kubeconfig context that no longer resolves, an Envoy that never
loaded its clusters, a model that is not pulled. This script checks each of
those and refuses the run rather than discovering them eight minutes in.

Exit status is 0 only when every hard check passes. Warnings do not block.

Usage:
  python3 scripts/preflight.py \\
      --site tacc=http://10.52.0.180:9090 --site uc=http://10.140.81.65:9090 \\
      --profiles config/profiles/video-pipeline.seed.json \\
      --backends config/backends.local.json \\
      --service video-pipeline --threshold 1.0 \\
      --envoy-admin http://127.0.0.1:9901 \\
      --ollama http://127.0.0.1:11434 --model qwen2.5:3b
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from ecocontinuum.profiles import ProfileStore          # noqa: E402
from ecocontinuum.telemetry import PrometheusClient, PrometheusError  # noqa: E402

PASS, WARN, FAIL = "PASS", "WARN", "FAIL"


class Report:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, str]] = []

    def add(self, status: str, check: str, detail: str = "") -> None:
        self.rows.append((status, check, detail))
        marker = {PASS: "  ok ", WARN: " warn", FAIL: "FAIL "}[status]
        print(f"{marker}  {check}" + (f"  -- {detail}" if detail else ""))

    @property
    def failed(self) -> int:
        return sum(1 for s, _, _ in self.rows if s == FAIL)

    @property
    def warned(self) -> int:
        return sum(1 for s, _, _ in self.rows if s == WARN)


def get_json(url: str, timeout: int = 10) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return json.loads(response.read())


def check_prometheus(report: Report, clients: list[PrometheusClient],
                     service: str, profiles: ProfileStore) -> set[str]:
    """Prometheus is needed only for worker energy.

    Node, pod and capacity state now comes from the Kubernetes API, and P95
    and request rate come from the load generator directly, so a missing
    kube-state-metrics or cAdvisor no longer blocks a run.
    """
    for client in clients:
        try:
            client.query("up")
            report.add(PASS, f"[{client.site}] Prometheus reachable", client.base_url)
        except PrometheusError as exc:
            report.add(
                WARN, f"[{client.site}] Prometheus unreachable",
                f"{exc}. Worker energy will be missing; everything else works.",
            )
            continue
        try:
            rows = client.query("ecocontinuum_rapl_energy_joules_total")
        except PrometheusError as exc:
            report.add(WARN, f"[{client.site}] worker RAPL", str(exc)); continue
        if rows:
            nodes = sorted({r["metric"].get("node", "?") for r in rows})
            report.add(PASS, f"[{client.site}] worker RAPL",
                       f"{len(rows)} series across {nodes}")
        else:
            report.add(WARN, f"[{client.site}] worker RAPL",
                       "no series; service energy will not be measured")
    return set()


def check_loadgen(report: Report, url: str, service: str) -> None:
    """The load generator supplies P95 and request rate."""
    from ecocontinuum.promtext import HistogramScraper

    scraper = HistogramScraper(url=url, service=service)
    snapshot = scraper.scrape()
    if snapshot is None:
        report.add(WARN, "load generator",
                   f"{scraper.last_error}. Start run_loadgen.py before the "
                   "controller; until it is up the controller sees no P95.")
    elif not snapshot.buckets:
        report.add(WARN, "load generator",
                   f"reachable at {url} but no histogram for service "
                   f"'{service}' yet")
    else:
        report.add(PASS, "load generator",
                   f"{len(snapshot.buckets)} buckets, {snapshot.count:.0f} "
                   f"completions so far")


def check_cluster_state(report: Report, namespace: str, service: str,
                        context: str | None, kubeconfig: str | None) -> set[str]:
    """Workers, replicas and per-pod CPU, straight from the API."""
    from ecocontinuum.kubestate import KubernetesState

    state = KubernetesState(namespace=namespace, service_label=service,
                            context=context, kubeconfig=kubeconfig)
    try:
        workers = state.workers()
    except Exception as exc:  # noqa: BLE001
        report.add(FAIL, "Kubernetes API", str(exc)[:200])
        return set()
    if not workers:
        report.add(FAIL, "Kubernetes API", "no nodes returned")
        return set()
    ready = [w.name for w in workers if w.available]
    report.add(PASS, "Kubernetes nodes", f"{len(workers)} nodes, ready: {ready}")

    unknown = [w.name for w in workers if w.free_cpu_millicores is None]
    if unknown:
        report.add(FAIL, "node capacity", f"unreadable for {unknown}")
    else:
        report.add(PASS, "node capacity", ", ".join(
            f"{w.name}={w.free_cpu_millicores:.0f}m/{w.free_memory_mib:.0f}Mi free"
            for w in workers))

    replicas = state.replicas()
    if replicas:
        unmeasured = sum(1 for r in replicas if r.cpu_utilization_ratio is None)
        report.add(
            PASS if not unmeasured else WARN, "service replicas",
            f"{len(replicas)} running"
            + (f", {unmeasured} without a CPU sample from metrics-server"
               if unmeasured else ""))
    else:
        report.add(WARN, "service replicas",
                   f"none running in {namespace} with label "
                   f"ecocontinuum.io/service={service}")
    for err in state.errors:
        report.add(WARN, "cluster read", err[:160])
    return {w.name for w in workers}


def check_node_names(report: Report, profiles: ProfileStore,
                     kube_nodes: set[str]) -> None:
    """The commonest silent failure: profile worker names that no node has.

    The solver would place replicas on workers Kubernetes has never heard of
    and every actuation would fail, so this is a hard check.
    """
    if not kube_nodes:
        report.add(WARN, "node names", "no node list from Prometheus; cannot compare")
        return
    profile_nodes = set(profiles.worker_names())
    unknown = profile_nodes - kube_nodes
    unused = kube_nodes - profile_nodes
    if unknown:
        report.add(FAIL, "node names in the profile store",
                   f"not present in Kubernetes: {sorted(unknown)}; "
                   f"cluster reports {sorted(kube_nodes)}")
    else:
        report.add(PASS, "node names in the profile store",
                   f"all {len(profile_nodes)} match Kubernetes")
    if unused:
        report.add(WARN, "unprofiled nodes", f"no profile for: {sorted(unused)}")


def check_profiles(report: Report, profiles: ProfileStore, threshold: float) -> None:
    usable = [
        (w, c) for (w, c) in profiles.pairs()
        if profiles.config(w, c).serving_capacity(threshold) > 0
    ]
    if usable:
        detail = ", ".join(
            f"{w}/{c}={profiles.config(w, c).serving_capacity(threshold):g}/s"
            for w, c in usable
        )
        report.add(PASS, f"profiled capacity at T={threshold}s", detail)
    else:
        report.add(FAIL, f"profiled capacity at T={threshold}s",
                   "no (worker, CPU config) meets this intent at any profiled "
                   "rate, so every plan will be infeasible")
    if profiles.provenance:
        assumed = "assumed" in profiles.provenance or "0.0 because" in profiles.provenance
        report.add(WARN if assumed else PASS, "profile provenance",
                   "contains assumed or uncalibrated values" if assumed else "fully measured")


def check_kubernetes(report: Report, topology: dict, kubeconfig: str | None) -> None:
    try:
        from kubernetes import client as kclient, config as kconfig
    except ImportError:
        report.add(FAIL, "kubernetes client", "pip install kubernetes")
        return
    for site, context in topology.get("contexts", {}).items():
        try:
            api = kclient.AppsV1Api(
                api_client=kconfig.new_client_from_config(
                    config_file=kubeconfig, context=context)
            )
            api.list_namespaced_deployment(namespace="default", limit=1)
            report.add(PASS, f"[{site}] kube context", context)
        except Exception as exc:  # noqa: BLE001
            report.add(FAIL, f"[{site}] kube context {context}", str(exc)[:160])
            continue
        for dep in topology.get("deployments", []):
            if dep["site"] != site:
                continue
            try:
                scale = api.read_namespaced_deployment_scale(
                    dep["name"], dep.get("namespace", "default"))
                report.add(PASS, f"[{site}] deployment {dep['name']}",
                           f"replicas={scale.spec.replicas or 0}")
            except Exception as exc:  # noqa: BLE001
                report.add(FAIL, f"[{site}] deployment {dep['name']}", str(exc)[:160])


def check_envoy(report: Report, admin: str, topology: dict) -> None:
    try:
        with urllib.request.urlopen(f"{admin}/ready", timeout=5) as response:
            response.read()
        report.add(PASS, "Envoy admin", admin)
    except (urllib.error.URLError, OSError) as exc:
        report.add(FAIL, "Envoy admin", f"{admin}: {exc}")
        return
    try:
        payload = get_json(f"{admin}/clusters?format=json")
    except Exception as exc:  # noqa: BLE001
        report.add(WARN, "Envoy clusters", str(exc)[:120])
        return
    loaded = {c.get("name") for c in payload.get("cluster_statuses", [])}
    from ecocontinuum.routing import cluster_name
    expected = {cluster_name(b["worker"], b["cpu_config"])
                for b in topology.get("backends", [])}
    missing = expected - loaded
    if missing:
        report.add(FAIL, "Envoy clusters",
                   f"declared but not loaded: {sorted(missing)}; "
                   "did write_clusters() run and is Envoy watching that directory?")
    else:
        report.add(PASS, "Envoy clusters", f"{len(expected)} loaded")


def check_host(report: Report) -> None:
    """Is this host able to measure the controller's own energy?

    Decision energy and standing power are reported results. They are read
    from this host's RAPL and GPU counters, so running the controller
    anywhere but the controller node silently substitutes the characterized
    constants and the energy numbers stop being measurements.
    """
    from ecocontinuum.energy import discover_domains, read_gpu_watts, read_rapl_joules

    domains = [d for d in discover_domains() if not d.is_contained]
    # Discovery only proves the files exist. energy_uj is root-only on kernels
    # with the PLATYPUS mitigation, so the counter is read here for real.
    readable = [d for d in domains if d.readable]
    gpus = read_gpu_watts()
    if readable:
        report.add(PASS, "RAPL counters",
                   f"{len(readable)} readable: {sorted({d.name for d in readable})}")
    elif domains:
        report.add(FAIL, "RAPL counters",
                   f"{len(domains)} domains present but none readable by this user "
                   f"({sorted({d.name for d in domains})}). CPU and DRAM energy "
                   "would silently read 0 W. Fix with: sudo chmod a+r "
                   "/sys/class/powercap/intel-rapl/*/energy_uj "
                   "/sys/class/powercap/intel-rapl/*/*/energy_uj")
    else:
        report.add(WARN, "RAPL counters",
                   "no powercap interface here. Controller energy will fall back "
                   "to the characterized constants rather than being measured. "
                   "Run the controller on the controller node.")
    if gpus:
        report.add(PASS, "GPU power", f"{len(gpus)} GPU(s) via nvidia-smi")
    else:
        report.add(WARN, "GPU power",
                   "nvidia-smi reports nothing here; GPU energy will not be measured")


def check_ollama(report: Report, base: str, model: str) -> None:
    try:
        payload = get_json(f"{base.rstrip('/')}/api/tags", timeout=10)
    except Exception as exc:  # noqa: BLE001
        report.add(FAIL, "Ollama", f"{base}: {exc}")
        return
    names = {m.get("name", "") for m in payload.get("models", [])}
    if model in names or any(n.startswith(model) for n in names):
        report.add(PASS, "Ollama model", model)
    else:
        report.add(FAIL, "Ollama model",
                   f"{model} not pulled; have {sorted(names)}. Run: ollama pull {model}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--site", action="append", required=True, metavar="NAME=URL")
    ap.add_argument("--profiles", type=pathlib.Path, required=True)
    ap.add_argument("--backends", type=pathlib.Path, default=None)
    ap.add_argument("--service", required=True)
    ap.add_argument("--threshold", type=float, required=True)
    ap.add_argument("--envoy-admin", default=None)
    ap.add_argument("--ollama", default=None)
    ap.add_argument("--model", default="qwen2.5:3b")
    ap.add_argument("--kubeconfig", default=None)
    ap.add_argument("--loadgen", default="http://127.0.0.1:9095/metrics")
    ap.add_argument("--namespace", default="ecocontinuum")
    ap.add_argument("--kube-context", default=None)
    args = ap.parse_args()

    report = Report()
    print("EcoContinuum preflight\n" + "=" * 60)

    if not args.profiles.exists():
        report.add(FAIL, "profile store", f"{args.profiles} does not exist; "
                   "run scripts/build_seed_profiles.py")
        print("=" * 60)
        print("Not ready.")
        return 1
    try:
        profiles = ProfileStore.load(args.profiles)
    except ValueError as exc:
        report.add(FAIL, "profile store", str(exc))
        print("=" * 60)
        print("Not ready.")
        return 1
    clients = []
    for item in args.site:
        name, _, url = item.partition("=")
        clients.append(PrometheusClient(site=name.strip(), base_url=url.strip()))

    check_host(report)
    check_prometheus(report, clients, args.service, profiles)
    check_loadgen(report, args.loadgen, args.service)
    kube_nodes = check_cluster_state(report, args.namespace, args.service,
                                     args.kube_context, args.kubeconfig)
    check_node_names(report, profiles, kube_nodes)
    check_profiles(report, profiles, args.threshold)

    if args.backends and not args.backends.exists():
        report.add(FAIL, "topology file", f"{args.backends} does not exist. "
                   "Copy it: cp config/backends.example.json "
                   f"{args.backends} and fill in the node addresses, "
                   "Deployment names, kubeconfig contexts and initial_replicas.")
    elif args.backends:
        try:
            topology = json.loads(args.backends.read_text())
        except json.JSONDecodeError as exc:
            report.add(FAIL, "topology file", f"{args.backends} is not valid JSON: {exc}")
            topology = None
        if topology is not None:
            check_kubernetes(report, topology, args.kubeconfig)
            if args.envoy_admin:
                check_envoy(report, args.envoy_admin, topology)
    else:
        report.add(WARN, "topology", "--backends not given; skipping Kubernetes and Envoy")

    if args.ollama:
        check_ollama(report, args.ollama, args.model)
    else:
        report.add(WARN, "Ollama", "--ollama not given; skipping")

    print("=" * 60)
    print(f"{report.failed} failed, {report.warned} warnings, "
          f"{len(report.rows)} checks")
    if report.failed:
        print("\nNot ready. Fix the failures above before starting a run.")
        return 1
    print("\nReady.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
