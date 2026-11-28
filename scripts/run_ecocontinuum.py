#!/usr/bin/env python3
"""Run EcoContinuum as a closed-loop controller against a deployed service.

The same binary runs both arms. `--gate coverage` is EcoContinuum; `--gate
always` escalates every violation. Everything else -- detector, telemetry,
solver, constraints, ledger, energy accounting -- is identical, so the
difference between two runs is the gate and nothing else.

Every run writes its own directory under runs/ holding the configuration, the
git revision, every detector tick, every recovery including the ones that
failed, the energy windows and the ledger.

Example, one arm:

    python3 scripts/run_ecocontinuum.py \\
        --gate coverage \\
        --service hotel-reservation --threshold 0.5 \\
        --site tacc=http://10.0.0.1:9090 --site uc=http://10.0.1.1:9090 \\
        --profiles config/profiles/video-pipeline.seed.json \\
        --duration 600 --label ramp-1

Add --dry-run to exercise the full loop without writing to Kubernetes.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from ecocontinuum import escalation                                   # noqa: E402
from ecocontinuum.actuation import (                                  # noqa: E402
    DeploymentRef, DryRunBackend, KubernetesBackend,
)
from ecocontinuum.carbon import CarbonModel                           # noqa: E402
from ecocontinuum.controller import Controller, ControllerConfig      # noqa: E402
from ecocontinuum.detector import DetectorConfig                      # noqa: E402
from ecocontinuum.energy import EnergySampler                         # noqa: E402
from ecocontinuum.llm import OllamaClient                             # noqa: E402
from ecocontinuum.loop import ControlLoop, LoopConfig                 # noqa: E402
from ecocontinuum.kubestate import KubernetesState                    # noqa: E402
from ecocontinuum.profiles import ProfileStore                        # noqa: E402
from ecocontinuum.promtext import HistogramScraper                    # noqa: E402
from ecocontinuum.routing import Backend, EnvoyFileRouter, NullRouter  # noqa: E402
from ecocontinuum.runstore import RunStore                            # noqa: E402
from ecocontinuum.solver import OperatorLimits                        # noqa: E402
from ecocontinuum.telemetry import (                                  # noqa: E402
    DirectTelemetry, PrometheusClient,
)

# Measured on the controller during characterization. Used to charge decision
# carbon when the live energy sampler is unavailable; when it is available the
# measured window supersedes these.
CONTROLLER_IDLE_W = 156.45
LLM_CALL_JOULES = 1524.0
SOLVE_JOULES = 5.0


def parse_site(value: str) -> tuple[str, str]:
    if "=" not in value:
        raise argparse.ArgumentTypeError("expected site=url, e.g. tacc=http://host:9090")
    name, url = value.split("=", 1)
    return name.strip(), url.strip()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--gate", choices=[m.value for m in escalation.Mode],
                    default=escalation.Mode.COVERAGE.value,
                    help="coverage = EcoContinuum; always = Always-LLM arm")
    ap.add_argument("--service", required=True)
    ap.add_argument("--threshold", type=float, required=True, help="P95 intent, seconds")
    ap.add_argument("--site", action="append", type=parse_site, required=True,
                    metavar="NAME=URL", help="repeatable: one Prometheus per site")
    ap.add_argument("--profiles", type=pathlib.Path, required=True)
    ap.add_argument("--duration", type=float, default=600.0)
    ap.add_argument("--tick", type=float, default=5.0)
    ap.add_argument("--window", type=int, default=30)
    ap.add_argument("--settle", type=float, default=20.0)
    ap.add_argument("--retry-backoff", type=float, default=60.0,
                    help="seconds to wait after an attempt that did not "
                         "restore the intent before attempting again")
    ap.add_argument("--horizon", type=float, default=300.0)
    ap.add_argument("--solver-time-limit", type=float, default=0.5)
    ap.add_argument("--replacement-margin", type=float, default=0.05,
                    help="gCO2e a re-placement must repay; see the calibration note")
    ap.add_argument("--max-replicas", type=int, default=8)
    ap.add_argument("--max-replicas-per-worker", type=int, default=4)
    ap.add_argument("--model", default="qwen2.5:3b")
    ap.add_argument("--ollama", default="http://127.0.0.1:11434/api/generate")
    ap.add_argument("--intensity", action="append", default=[], metavar="ZONE=GCO2E",
                    help="repeatable: starting grid intensity per zone")
    ap.add_argument("--controller-zone", default="US-TEX-ERCO")
    ap.add_argument("--dry-run", action="store_true",
                    help="run the full loop but do not write to Kubernetes")
    ap.add_argument("--backends", type=pathlib.Path, default=None,
                    help="JSON describing Deployments, Envoy backends and "
                         "kubeconfig contexts; required unless --dry-run")
    ap.add_argument("--envoy-config-dir", type=pathlib.Path,
                    default=ROOT / "deploy/envoy",
                    help="directory Envoy watches for cds.json and lds.json")
    ap.add_argument("--envoy-admin", default="http://127.0.0.1:9901")
    ap.add_argument("--kubeconfig", default=None)
    ap.add_argument("--loadgen", default="http://127.0.0.1:9095/metrics",
                    help="the load generator's metrics endpoint; P95 and "
                         "request rate are read from here directly")
    ap.add_argument("--namespace", default="ecocontinuum")
    ap.add_argument("--kube-context", default=None,
                    help="kubeconfig context for the cluster holding the service")
    ap.add_argument("--label", default="")
    ap.add_argument("--runs-dir", type=pathlib.Path, default=ROOT / "runs")
    args = ap.parse_args()

    profiles = ProfileStore.load(args.profiles)

    intensities = {}
    for item in args.intensity:
        zone, _, value = item.partition("=")
        intensities[zone.strip()] = float(value)
    if not intensities:
        intensities = {"US-TEX-ERCO": 378.94, "US-MIDA-PJM": 314.73}
    missing = {profiles.worker(w).zone for w in profiles.worker_names()} - set(intensities)
    if missing:
        ap.error(f"no carbon intensity given for zone(s): {sorted(missing)}")

    config = {
        "gate": args.gate,
        "service": args.service,
        "threshold_seconds": args.threshold,
        "sites": dict(args.site),
        "profiles": str(args.profiles),
        "profiles_provenance": profiles.provenance,
        "duration_seconds": args.duration,
        "tick_seconds": args.tick,
        "window_seconds": args.window,
        "settle_seconds": args.settle,
        "retry_backoff_seconds": args.retry_backoff,
        "max_replicas_total": args.max_replicas,
        "max_replicas_per_worker": args.max_replicas_per_worker,
        "horizon_seconds": args.horizon,
        "solver_time_limit_seconds": args.solver_time_limit,
        "replacement_margin_grams": args.replacement_margin,
        "model": args.model,
        "carbon_intensity": intensities,
        "dry_run": bool(args.dry_run),
    }
    store = RunStore.create(args.runs_dir, config, label=args.label or args.gate)
    store.log(f"run {store.run_id}")
    store.log(f"profiles: {profiles.provenance}")

    topology: dict = {}
    if args.backends and args.backends.exists():
        topology = json.loads(args.backends.read_text())

    # P95 and request rate come from the load generator, which runs as a
    # process rather than a pod and so is invisible to Kubernetes service
    # discovery. Worker and replica state come from the Kubernetes API, which
    # holds it authoritatively and needs no exporter. Prometheus is consulted
    # only for worker RAPL energy.
    telemetry = DirectTelemetry(
        scraper=HistogramScraper(url=args.loadgen, service=args.service),
        cluster=KubernetesState(
            namespace=args.namespace,
            service_label=args.service,
            cpu_config_by_deployment={
                d["name"]: d["cpu_config"]
                for d in topology.get("deployments", [])
            },
            context=args.kube_context,
            kubeconfig=args.kubeconfig,
        ),
        service_id=args.service,
        threshold_seconds=args.threshold,
        energy_clients=tuple(
            PrometheusClient(site=n, base_url=u) for n, u in args.site),
    )

    client = OllamaClient(model=args.model, endpoint=args.ollama)
    try:
        client.warm()
        store.log(f"LLM ready: {args.model}")
    except Exception as exc:  # noqa: BLE001
        # Recorded, not fatal. In coverage mode most violations never escalate,
        # so a run is still meaningful; it must be visible in the record that
        # escalation was unavailable.
        store.log(f"WARNING: LLM unreachable ({exc}); escalations will be unresolved")

    if args.dry_run:
        # The router still runs, so a bad weight split is caught offline.
        router = NullRouter()
        backend = DryRunBackend(router=router)
        store.log("dry run: decisions are computed and recorded, nothing is applied")
    else:
        if args.backends is None:
            ap.error("--backends is required unless --dry-run")
        router = EnvoyFileRouter(
            backends=[
                Backend(worker=b["worker"], cpu_config=b["cpu_config"],
                        address=b["address"], port=int(b["port"]))
                for b in topology["backends"]
            ],
            config_dir=args.envoy_config_dir,
            listener_port=int(topology.get("listener_port", 10000)),
            admin_url=args.envoy_admin,
        )
        router.write_clusters()
        backend = KubernetesBackend(
            deployments=[
                DeploymentRef(worker=d["worker"], cpu_config=d["cpu_config"],
                              site=d["site"], name=d["name"],
                              namespace=d.get("namespace", "default"))
                for d in topology["deployments"]
            ],
            router=router,
            contexts=topology["contexts"],
            kubeconfig=args.kubeconfig,
        )
        store.log(
            f"live actuation: {len(topology['deployments'])} deployments across "
            f"{len(topology['contexts'])} clusters; Envoy config in "
            f"{args.envoy_config_dir}"
        )

    controller = Controller(
        profiles=profiles,
        carbon=CarbonModel(args.controller_zone, initial=intensities),
        backend=backend,
        config=ControllerConfig(
            limits=OperatorLimits(
                max_replicas_total=args.max_replicas,
                max_replicas_per_worker=args.max_replicas_per_worker,
                allowed_cpu_configs=tuple(
                    sorted({c for _, c in profiles.pairs()})
                ),
            ),
            horizon_seconds=args.horizon,
            replacement_margin_grams=args.replacement_margin,
            solver_time_limit_seconds=args.solver_time_limit,
            controller_idle_watts=CONTROLLER_IDLE_W,
            solve_energy_joules=SOLVE_JOULES,
            llm_call_energy_joules=LLM_CALL_JOULES,
            escalation_mode=escalation.Mode(args.gate),
        ),
        llm_client=client,
    )

    sampler = EnergySampler(interval_seconds=0.5)
    if not sampler.available:
        store.log("WARNING: no RAPL or GPU counters here; "
                  "decision energy falls back to the characterized constants")
        sampler = None

    loop = ControlLoop(
        controller=controller,
        telemetry=telemetry,
        config=LoopConfig(
            detector=DetectorConfig(
                threshold_seconds=args.threshold,
                tick_seconds=args.tick,
                window_seconds=args.window,
                retry_backoff_seconds=args.retry_backoff,
            ),
            escalation_mode=escalation.Mode(args.gate),
            duration_seconds=args.duration,
            settle_seconds=args.settle,
        ),
        store=store,
        sampler=sampler,
    )
    summary = loop.run()
    store.log(f"summary: {summary}")
    print(f"\nrun written to {store.directory}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
