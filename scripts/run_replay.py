#!/usr/bin/env python3
"""Run one EcoContinuum arm against a trace, with no cluster attached.

The controller is the real one. The detector, the RCA matcher, the escalation
gate, CP-SAT, the Ollama client and the ledger are the same objects the live
runner builds, and `ControlLoop` is unmodified. Only the environment is
replaced, by `ecocontinuum.replay`, whose fidelity against the measured runs
is reported by `scripts/calibrate_replay.py`.

What stays a measurement rather than a model:

* decision time -- the solver and the model really run, timed on the real clock
* LLM cost -- qwen2.5:3b really answers, and its token counts are its own
* controller power -- RAPL is sampled on this host when it is readable
* the coupling between them -- the loop's clock absorbs real elapsed time, so
  a decision that takes three seconds leaves the violation unfixed for three
  seconds and the recovery time it reports includes them

What is modeled: response time, time to recovery and service energy.

    python3 scripts/run_replay.py --gate coverage --trace traces/ramp-load-seed42.json
    python3 scripts/run_replay.py --gate always   --trace traces/ramp-load-seed42.json
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ecocontinuum import escalation  # noqa: E402
from ecocontinuum.carbon import CarbonModel  # noqa: E402
from ecocontinuum.controller import Controller, ControllerConfig  # noqa: E402
from ecocontinuum.detector import DetectorConfig  # noqa: E402
from ecocontinuum.energy import EnergySampler  # noqa: E402
from ecocontinuum.llm import OllamaClient, ScriptedLLM  # noqa: E402
from ecocontinuum.loop import ControlLoop, LoopConfig  # noqa: E402
from ecocontinuum.profiles import ProfileStore  # noqa: E402
from ecocontinuum.replay import (  # noqa: E402
    ReplayBackend, ReplayClock, ReplayEnvironment, ReplayTelemetry,
    ServiceDemand, WorkerModel,
)
from ecocontinuum.runstore import RunStore  # noqa: E402
from ecocontinuum.solver import OperatorLimits  # noqa: E402

#: Measured on the controller node, as in scripts/run_ecocontinuum.py.
CONTROLLER_IDLE_W = 156.45
LLM_CALL_JOULES = 1524.0
SOLVE_JOULES = 5.0

SERVICE_DATA = ROOT / "artifact/data/service/run-20261126T054721Z"
FIDELITY = ROOT / "artifact/analysis/replay-fidelity.json"
PATTERNS = ("poisson", "gaussian", "bursty")
UNCONTENDED_RATES = ("0p2", "1p0")

#: Which site's measurements each worker takes. The profile store names four
#: workers across two sites, so re-placement is testable here even though the
#: single-site cluster could not exercise it.
SITE_OF = {
    "eco-worker-tacc": "tacc",
    "eco-worker-tacc-2": "tacc",
    "eco-worker-uc": "uc",
    "eco-worker-uc-2": "uc",
}
#: Measured node facts. Cores and memory are the node's; energy per request
#: and idle power come from the characterization.
NODE_CPU_MILLICORES = 14000.0
NODE_MEMORY_MIB = 30000.0
ENERGY_J_PER_REQUEST = {"tacc": 12.4255, "uc": 30.8107}


def demand_for(site: str) -> ServiceDemand:
    """Uncontended per-request service demand, measured at this site."""
    return ServiceDemand.from_runs(
        site,
        [SERVICE_DATA / "raw" / f"{site}-{p}-rate-{r}-requests.jsonl"
         for p in PATTERNS for r in UNCONTENDED_RATES],
    )


def fitted_capacity() -> dict[str, dict]:
    if not FIDELITY.exists():
        raise SystemExit(
            f"no fidelity file at {FIDELITY}.\n"
            "Run scripts/calibrate_replay.py first: the environment's capacity "
            "is fitted from the measured runs, not assumed."
        )
    return json.loads(FIDELITY.read_text())["fitted"]


def build_workers(profiles: ProfileStore, pod_ready_seconds: float) -> list[WorkerModel]:
    fitted = fitted_capacity()
    demands = {site: demand_for(site) for site in ("tacc", "uc")}
    workers = []
    for name in profiles.worker_names():
        site = SITE_OF.get(name)
        if site is None:
            raise SystemExit(f"no measured site mapping for worker {name!r}")
        profile = profiles.worker(name)
        workers.append(WorkerModel(
            name=name,
            site=site,
            zone=profile.zone,
            demand=demands[site],
            capacity=float(fitted[site]["capacity"]),
            concurrency_exponent=float(fitted[site]["concurrency_exponent"]),
            energy_joules_per_request=ENERGY_J_PER_REQUEST[site],
            idle_watts=profile.idle_watts,
            cpu_millicores=NODE_CPU_MILLICORES,
            memory_mib=NODE_MEMORY_MIB,
            pod_ready_seconds=pod_ready_seconds,
        ))
    return workers


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gate", required=True,
                    choices=[m.value for m in escalation.Mode])
    ap.add_argument("--trace", type=pathlib.Path, required=True)
    ap.add_argument("--service", default="video-pipeline")
    ap.add_argument("--threshold", type=float, default=2.0,
                    help="P95 intent, seconds. 2.0 is the measured feasible "
                         "point: one replica met it at 4 req/s")
    ap.add_argument("--profiles", type=pathlib.Path,
                    default=ROOT / "config/profiles/video-pipeline.seed.json")
    ap.add_argument("--start-worker", default="eco-worker-tacc")
    ap.add_argument("--tick", type=float, default=5.0)
    ap.add_argument("--window", type=int, default=30)
    ap.add_argument("--settle", type=float, default=None,
                    help="seconds to wait before verifying. Defaults to "
                         "pod readiness plus the detection window, which is "
                         "the soonest the action can show up in P95")
    ap.add_argument("--retry-backoff", type=float, default=60.0)
    ap.add_argument("--horizon", type=float, default=300.0)
    ap.add_argument("--solver-time-limit", type=float, default=0.5)
    ap.add_argument("--replacement-margin", type=float, default=0.05)
    ap.add_argument("--max-replicas", type=int, default=4)
    ap.add_argument("--max-replicas-per-worker", type=int, default=1,
                    help="one by default: the profile was measured with a "
                         "single replica alone on the node")
    ap.add_argument("--pod-ready-seconds", type=float, default=20.0)
    ap.add_argument("--request-timeout", type=float, default=30.0)
    ap.add_argument("--duration", type=float, default=None,
                    help="stop the control loop after this many trace "
                         "seconds instead of replaying the whole trace. "
                         "Bounds how many LLM calls a run can make, which "
                         "matters for the always-LLM method: it escalates "
                         "every violation, and a violation it does not repair "
                         "recurs after each backoff")
    ap.add_argument("--model", default="qwen2.5:3b")
    ap.add_argument("--ollama", default="http://127.0.0.1:11434/api/generate")
    ap.add_argument("--controller-zone", default="US-TEX-ERCO")
    ap.add_argument("--intensity", action="append", default=[],
                    metavar="ZONE=GCO2E")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--label", default="")
    ap.add_argument("--runs-dir", type=pathlib.Path, default=ROOT / "runs")
    ap.add_argument("--no-llm", action="store_true",
                    help="profile-only: no LLM is configured, so a violation "
                         "no profile covers ends unresolved. Measures what "
                         "escalation is worth rather than assuming it")
    ap.add_argument("--shadow", default="intensity",
                    choices=("none", "intensity"),
                    help="also solve each violation under the carbon-greedy "
                         "rule and record whether it agrees. Off the timed "
                         "path; it does not enter decision latency")
    ap.add_argument("--scripted-llm", action="store_true",
                    help="WIRING SMOKE TEST ONLY. Replaces the model with a "
                         "canned answer. Recorded in the manifest, and a run "
                         "made with it is not a result")
    args = ap.parse_args()

    if args.settle is None:
        # Verification reads P95 over a trailing window, so it cannot see the
        # action until the pods are serving and the window has turned over.
        args.settle = args.pod_ready_seconds + args.window
    trace = json.loads(args.trace.read_text())
    arrivals = [float(a) for a in trace["arrivals"]]
    duration = float(trace["duration_seconds"])
    fault = trace.get("fault")
    if args.duration is not None and args.duration < duration:
        # Both methods see the same prefix of the same arrivals, so the
        # comparison is unaffected; only the window is shorter.
        scale = float(args.duration) / duration
        duration = float(args.duration)
        arrivals = [a for a in arrivals if a <= duration]
        if fault:
            # The fault is placed at a fraction of the trace, so capping the
            # window without moving it puts the fault outside the run: at a
            # 1200 s window a fault scheduled for 11880 s never fires, and the
            # faulted runs silently repeat the load-only run. Rescaled so it
            # still lands at the same fraction of the window it is given.
            fault = dict(fault)
            span = fault["to_seconds"] - fault["from_seconds"]
            fault["from_seconds"] = round(fault["from_seconds"] * scale, 3)
            fault["to_seconds"] = round(
                fault["from_seconds"] + max(60.0, span * scale), 3)
            fault["rescaled_for_window"] = True

    profiles = ProfileStore.load(args.profiles)
    intensities = dict(
        (part.split("=", 1)[0], float(part.split("=", 1)[1]))
        for part in args.intensity
    ) or {"US-TEX-ERCO": 378.94, "US-MIDA-PJM": 314.73}
    missing = {profiles.worker(w).zone for w in profiles.worker_names()} - set(intensities)
    if missing:
        ap.error(f"no carbon intensity given for zone(s): {sorted(missing)}")

    workers = build_workers(profiles, args.pod_ready_seconds)
    unavailable, stalls = {}, {}
    if fault and fault["kind"] == "worker_loss":
        unavailable[fault["worker"]] = (fault["from_seconds"], fault["to_seconds"])
    if fault and fault["kind"] == "latency_fault":
        # Enough to breach a 2 s intent on its own, and no CPU is spent on it,
        # so no profile can account for it.
        stalls[fault["worker"]] = (fault["from_seconds"], fault["to_seconds"], 2.0)

    contention = {}
    if fault and fault["kind"] == "contention":
        # 35% of the worker left to this service: enough to breach a 2 s
        # intent at a rate its profile says it can serve.
        contention[fault["worker"]] = (fault["from_seconds"],
                                       fault["to_seconds"], 0.35)

    environment = ReplayEnvironment(
        workers=workers,
        arrivals=arrivals,
        initial_replicas={(args.start_worker, "as-measured"): 1},
        seed=args.seed,
        unavailable_windows=unavailable,
        stall_windows=stalls,
        contention_windows=contention,
        timeout_seconds=args.request_timeout,
    )

    config = {
        "harness": "replay",
        "gate": args.gate,
        "service": args.service,
        "threshold_seconds": args.threshold,
        "profiles": str(args.profiles),
        "profiles_provenance": profiles.provenance,
        "trace": str(args.trace),
        "trace_profile": trace.get("profile"),
        "trace_seed": trace.get("seed"),
        "trace_arrivals": len(arrivals),
        "trace_window_seconds": duration,
        # The trace's own provenance: dataset, checksum, day, window,
        # selection rule and the function chosen. Carried per run so it is
        # immutable and travels with the result, instead of living in a
        # derived file that every machine regenerates and then conflicts on.
        "trace_source": trace.get("source"),
        "trace_mean_rate": trace.get("mean_rate_per_second"),
        "trace_sensitivity_only": bool(trace.get("sensitivity_only")),
        "fault": fault,
        "duration_seconds": duration,
        "tick_seconds": args.tick,
        "window_seconds": args.window,
        "settle_seconds": args.settle,
        "retry_backoff_seconds": args.retry_backoff,
        "horizon_seconds": args.horizon,
        "solver_time_limit_seconds": args.solver_time_limit,
        "replacement_margin_grams": args.replacement_margin,
        "max_replicas_total": args.max_replicas,
        "max_replicas_per_worker": args.max_replicas_per_worker,
        "pod_ready_seconds": args.pod_ready_seconds,
        "request_timeout_seconds": args.request_timeout,
        "model": ("none" if args.no_llm
                  else "scripted" if args.scripted_llm else args.model),
        "scripted_llm": bool(args.scripted_llm),
        "no_llm": bool(args.no_llm),
        "method": ("EcoContinuum w/o LLM" if args.no_llm
                   else "Always-LLM" if args.gate == "always"
                   else "EcoContinuum"),
        "shadow_objective": None if args.shadow == "none" else args.shadow,
        "carbon_intensity": intensities,
        "environment": {
            "kind": "processor-sharing, measured service demand",
            "fidelity": str(FIDELITY),
            "workers": {
                w.name: {"site": w.site, "capacity": w.capacity,
                         "concurrency_exponent": w.concurrency_exponent,
                         "demand_samples": len(w.demand.seconds),
                         "mean_demand_seconds": w.demand.mean_seconds}
                for w in workers
            },
        },
    }
    store = RunStore.create(args.runs_dir, config,
                            label=args.label or f"replay-{args.gate}")
    store.log(f"run {store.run_id}")
    store.log(f"profiles: {profiles.provenance}")
    store.log(f"trace: {args.trace.name}, {len(arrivals)} arrivals over "
              f"{duration:.0f}s, mean {trace.get('mean_rate_per_second', 0):.2f} req/s")
    if trace.get("sensitivity_only"):
        store.log("NOTE: this trace is sensitivity-only; the environment is "
                  "pessimistic in this regime (see the fidelity table)")
    if fault:
        store.log(f"fault: {fault['kind']} on {fault['worker']} "
                  f"{fault['from_seconds']:.0f}-{fault['to_seconds']:.0f}s, "
                  f"expects profile {fault['expects_profile'] or 'none'}")

    if args.no_llm:
        client = None
        store.log("profile-only: no LLM configured; uncovered violations "
                  "will end unresolved")
    elif args.scripted_llm:
        store.log("WARNING: scripted LLM. This run is a wiring check, "
                  "not a result.")
        client = ScriptedLLM([json.dumps({
            "root_cause": "shared dependency latency",
            "evidence": "p95 rose while replica CPU stayed low",
            "ca_types": ["scale_out", "replacement"],
        })] * 400)
    else:
        client = OllamaClient(model=args.model, endpoint=args.ollama)
        try:
            client.warm()
            store.log(f"LLM ready: {args.model}")
        except Exception as exc:  # noqa: BLE001
            store.log(f"WARNING: LLM unreachable ({exc}); "
                      "escalations will be unresolved")

    clock = ReplayClock()
    backend = ReplayBackend(environment)
    telemetry = ReplayTelemetry(environment, args.service, args.threshold,
                                clock=clock)

    controller = Controller(
        profiles=profiles,
        carbon=CarbonModel(args.controller_zone, initial=intensities),
        backend=backend,
        config=ControllerConfig(
            limits=OperatorLimits(
                max_replicas_total=args.max_replicas,
                max_replicas_per_worker=args.max_replicas_per_worker,
                allowed_cpu_configs=tuple(sorted({c for _, c in profiles.pairs()})),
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
        # Recovery time is measured in the replay's time base; decision time
        # stays on the real clock, because the solver and the model really run.
        clock=clock,
    )
    if args.shadow != "none":
        controller.shadow_objective = args.shadow

    sampler = EnergySampler(interval_seconds=0.5)
    if not sampler.available:
        store.log("WARNING: no readable RAPL or GPU counters here; "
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
            duration_seconds=duration,
            settle_seconds=args.settle,
        ),
        store=store,
        sampler=sampler,
        clock=clock,
        sleep=clock.sleep,
    )
    summary = loop.run()

    # Drain the trace so the service figures cover all of it, not only the
    # part the loop happened to read.
    environment.advance_to(max(duration, environment.now))
    summary["replay"] = {
        "offered": environment.offered,
        "completed": environment.total_completions,
        "timed_out": environment.timed_out,
        "dropped_no_endpoint": environment.dropped,
        "completion_ratio": environment.completion_ratio,
        "measured_service_joules": environment.service_joules(),
        # Per worker, and converted at each worker's own zone intensity. The
        # ledger's service_carbon_grams is the solver's projection over its
        # 300 s horizon for the plan it chose, which is a different quantity
        # from the service carbon the run produced: summing the projection
        # over recoveries understated this run by a factor of 25.
        "measured_service_joules_by_worker":
            environment.service_joules_by_worker(),
        "measured_service_carbon_grams": sum(
            joules / 3.6e6 * intensities[
                profiles.worker(worker).zone]
            for worker, joules in environment.service_joules_by_worker().items()
        ),
        "pods_started": environment.started_pods,
        "final_replicas": {f"{w}/{c}": n
                           for (w, c), n in environment.current_replicas().items()},
        "actuations": backend.applied,
    }
    store.log(f"replay: {summary['replay']}")
    store.log(f"summary: {summary}")
    store.finish(summary)
    print(f"\nrun written to {store.directory}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
