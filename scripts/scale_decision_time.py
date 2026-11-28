#!/usr/bin/env python3
"""Decision latency as the continuum grows: CP-SAT against the model.

This measures the two decision paths directly, with no environment attached,
because neither depends on one: the solver is handed a state and returns a
plan, and the model is handed a prompt and returns a diagnosis. Both are the
real ones, timed on the real clock.

The two scale differently, and the reason is structural rather than empirical:

* the CP-SAT model has a variable per candidate (worker, CPU configuration)
  pair, so its size grows with the continuum;
* the prompt is bounded by the design -- the evidence string, the service
  metrics, and the workers hosting a replica -- so it does not grow with the
  continuum at all, only with the replica count.

Workers beyond the measured four are synthetic, built by replicating the
measured per-worker profiles across more names. That is sound for timing a
solve, which depends on the model's size and structure rather than on any
particular worker's measured capacity, and it is not used for any service
figure.

    python3 scripts/scale_decision_time.py
    python3 scripts/scale_decision_time.py --sizes 4 16 64 256 --repeats 20
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import pathlib
import statistics
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ecocontinuum import llm as llm_mod  # noqa: E402
from ecocontinuum.profiles import ProfileStore  # noqa: E402
from ecocontinuum.rca import CAType, Replica, ViolationState, Worker, match_profile  # noqa: E402
from ecocontinuum.solver import (  # noqa: E402
    NoFeasiblePlan, OperatorLimits, SolverInput, WorkerCapacity, solve,
)

CFG = "as-measured"


def grown_store(base: ProfileStore, workers: int) -> ProfileStore:
    """The measured store, widened to `workers` by replicating its profiles."""
    measured = list(base.worker_names())
    worker_profiles, configs = [], []
    for index in range(workers):
        source = measured[index % len(measured)]
        name = source if index < len(measured) else f"{source}-syn{index}"
        worker_profiles.append(dataclasses.replace(base.worker(source), name=name))
        configs.append(dataclasses.replace(base.config(source, CFG), worker=name))
    return ProfileStore(
        service_id=base.service_id, workers=worker_profiles, configs=configs,
        provenance=(f"{base.provenance} || widened to {workers} workers for a "
                    "solver-scaling measurement by replicating the measured "
                    "per-worker profiles; not used for any service figure"),
    )


def time_solve(store: ProfileStore, rate: float, repeats: int,
               time_limit: float) -> dict:
    names = list(store.worker_names())
    capacity = {n: WorkerCapacity(10750.0, 28720.0, True) for n in names}
    intensity = {n: (378.94 if store.worker(n).zone == "US-TEX-ERCO" else 314.73)
                 for n in names}
    current = {(names[0], CFG): 1}
    limits = OperatorLimits(max_replicas_total=max(4, len(names)),
                            max_replicas_per_worker=1,
                            allowed_cpu_configs=(CFG,))
    inputs = SolverInput(
        service_id=store.service_id, threshold_seconds=2.0, request_rate=rate,
        current_replicas=current, capacity=capacity, carbon_intensity=intensity,
        permitted_ca_types=(CAType.SCALE_OUT, CAType.REPLACEMENT),
        limits=limits, horizon_seconds=300.0, replacement_margin_grams=0.05,
        time_limit_seconds=time_limit,
    )
    samples, statuses = [], []
    for _ in range(repeats):
        started = time.perf_counter()
        try:
            plan = solve(inputs, store)
            statuses.append(plan.status)
        except NoFeasiblePlan as exc:
            statuses.append("INFEASIBLE" if exc.proven else "UNKNOWN")
        samples.append(time.perf_counter() - started)
    return {
        "workers": len(names),
        "repeats": repeats,
        "p50_seconds": statistics.median(samples),
        "p95_seconds": sorted(samples)[max(0, int(0.95 * len(samples)) - 1)],
        "mean_seconds": statistics.fmean(samples),
        "max_seconds": max(samples),
        "statuses": sorted(set(statuses)),
    }


def time_llm(client, store: ProfileStore, replicas: int, repeats: int) -> dict:
    """The gate's LLM call, at a given replica count.

    The prompt carries the workers hosting a replica, so the replica count is
    what moves its size, not the size of the continuum.
    """
    names = list(store.worker_names())
    hosting = names[:replicas]
    state = ViolationState(
        service_id=store.service_id, threshold_seconds=2.0,
        observed_p95_seconds=5.0, request_rate=float(replicas) * 3.0,
        replicas=tuple(Replica(n, CFG, cpu_utilization_ratio=0.4) for n in hosting),
        workers=tuple(Worker(n, True, 10750.0, 28720.0) for n in names),
        serving_capacity=store.serving_capacity_map(2.0),
        cpu_request_millicores={CFG: 3250.0},
        memory_request_mib={CFG: 1280.0},
    )
    match = match_profile(state)
    prompt = llm_mod.build_prompt(
        threshold_seconds=state.threshold_seconds,
        evidence=match.evidence,
        service_metrics={"service_id": state.service_id,
                         "observed_p95_seconds": state.observed_p95_seconds,
                         "request_rate_per_second": state.request_rate,
                         "replica_count": len(state.replicas)},
        worker_metrics={w.name: {"available": w.available,
                                 "free_cpu_millicores": w.free_cpu_millicores,
                                 "free_memory_mib": w.free_memory_mib}
                        for w in state.workers if w.name in set(hosting)},
    )
    samples, prompt_tokens, output_tokens, failures = [], [], [], 0
    for _ in range(repeats):
        started = time.perf_counter()
        try:
            raw, metrics = client.complete(prompt)
            samples.append(time.perf_counter() - started)
            prompt_tokens.append(int(metrics.get("prompt_eval_count", 0) or 0))
            output_tokens.append(int(metrics.get("eval_count", 0) or 0))
            try:
                llm_mod.validate(raw, metrics)
            except llm_mod.InvalidLLMResponse:
                failures += 1
        except Exception:  # noqa: BLE001
            failures += 1
    if not samples:
        return {"replicas": replicas, "repeats": repeats, "failures": failures}
    return {
        "replicas": replicas,
        "repeats": repeats,
        "prompt_characters": len(prompt),
        "p50_seconds": statistics.median(samples),
        "p95_seconds": sorted(samples)[max(0, int(0.95 * len(samples)) - 1)],
        "mean_seconds": statistics.fmean(samples),
        "max_seconds": max(samples),
        "prompt_tokens_median": statistics.median(prompt_tokens) if prompt_tokens else None,
        "output_tokens_median": statistics.median(output_tokens) if output_tokens else None,
        "rejected_or_failed": failures,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profiles", type=pathlib.Path,
                    default=ROOT / "config/profiles/video-pipeline.seed.json")
    ap.add_argument("--sizes", type=int, nargs="+",
                    default=[4, 8, 16, 32, 64, 128, 256, 512])
    ap.add_argument("--replica-counts", type=int, nargs="+", default=[1, 2, 4, 8])
    ap.add_argument("--repeats", type=int, default=15)
    ap.add_argument("--llm-repeats", type=int, default=5)
    ap.add_argument("--solver-time-limit", type=float, default=0.5)
    ap.add_argument("--model", default="qwen2.5:3b")
    ap.add_argument("--ollama", default="http://127.0.0.1:11434/api/generate")
    ap.add_argument("--skip-llm", action="store_true")
    ap.add_argument("--out", type=pathlib.Path,
                    default=ROOT / "artifact/analysis/scale-decision-time.json")
    args = ap.parse_args()

    base = ProfileStore.load(args.profiles)
    results = {"solver": [], "llm": [], "solver_time_limit_seconds":
               args.solver_time_limit, "model": args.model}

    print("CP-SAT, one solve, by continuum size")
    print(f"{'workers':>8} {'p50 (ms)':>10} {'p95 (ms)':>10} {'max (ms)':>10}  status")
    for size in args.sizes:
        store = grown_store(base, size)
        # Load scaled with the continuum, so the solve stays a real problem
        # instead of becoming trivially satisfiable at every size.
        row = time_solve(store, rate=max(1.0, size * 0.75), repeats=args.repeats,
                         time_limit=args.solver_time_limit)
        results["solver"].append(row)
        print(f"{row['workers']:>8} {row['p50_seconds']*1000:>10.2f} "
              f"{row['p95_seconds']*1000:>10.2f} {row['max_seconds']*1000:>10.2f}"
              f"  {','.join(row['statuses'])}")

    if not args.skip_llm:
        print(f"\n{args.model}, one gate call, by replica count")
        print("(the prompt carries the hosting workers, so the continuum's "
              "size does not enter it)")
        client = llm_mod.OllamaClient(model=args.model, endpoint=args.ollama)
        try:
            client.warm()
        except Exception as exc:  # noqa: BLE001
            print(f"\nthe model is not reachable ({type(exc).__name__}), so the "
                  f"LLM side is missing. Start Ollama, or pass --skip-llm to "
                  f"report the solver alone.", file=sys.stderr)
            client = None
        if client is not None:
            store = grown_store(base, max(args.sizes))
            print(f"{'replicas':>9} {'prompt ch':>10} {'p50 (s)':>9} "
                  f"{'p95 (s)':>9} {'prompt tok':>11} {'out tok':>8} {'bad':>4}")
            for replicas in args.replica_counts:
                row = time_llm(client, store, replicas, args.llm_repeats)
                results["llm"].append(row)
                if "p50_seconds" not in row:
                    print(f"{replicas:>9}  all {row['repeats']} call(s) failed")
                    continue
                print(f"{replicas:>9} {row['prompt_characters']:>10} "
                      f"{row['p50_seconds']:>9.2f} {row['p95_seconds']:>9.2f} "
                      f"{row['prompt_tokens_median'] or 0:>11.0f} "
                      f"{row['output_tokens_median'] or 0:>8.0f} "
                      f"{row['rejected_or_failed']:>4}")

    if results["solver"] and results["llm"]:
        biggest = results["solver"][-1]
        llm_row = results["llm"][0]
        if "p50_seconds" in llm_row:
            print(f"\nAt {biggest['workers']} workers one solve takes "
                  f"{biggest['p50_seconds']*1000:.1f} ms at p50, against "
                  f"{llm_row['p50_seconds']:.2f} s for one gate call: a factor "
                  f"of {llm_row['p50_seconds']/biggest['p50_seconds']:.0f}. "
                  f"The gap is structural, not incidental -- the solve grows "
                  f"with the continuum and the prompt does not, so it narrows "
                  f"as the continuum grows and is widest where deployments "
                  f"actually sit.")

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(results, indent=2) + "\n")
    print(f"\nwritten to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
