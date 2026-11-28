#!/usr/bin/env python3
"""Finding 2: controller capacity under violation load.

Drives a stream of violation events at a shared controller and compares two
escalation policies:

  always-llm  every violation gets an LLM call, as IntentContinuum does
  gated       the deterministic RCA profiles handle covered violations and
              only uncovered ones reach the LLM

The LLM path makes real Ollama calls and is measured. The solver path is a
stub with a fixed service time until CP-SAT lands; its cost is recorded as a
bound, not a measurement, and the output says so.

Every violation is written to the record file, including queued, late, and
unresolved ones. Nothing is dropped.

Run on the controller node:
  python3 scripts/run_controller_scale.py --policy gated --rate 6 \
      --duration 300 --out runs/controller-scale-<stamp>

Validate the harness anywhere:
  python3 scripts/run_controller_scale.py --policy gated --rate 6 \
      --duration 60 --mock-llm --out /tmp/dryrun
"""
from __future__ import annotations

import argparse
import json
import pathlib
import queue
import random
import sys
import threading
import time
from datetime import datetime, timezone

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))

from ecocontinuum.rca import Replica, ViolationState, Worker, match_profile  # noqa: E402

# Reuse the measured instrumentation from the LLM characterization.
sys.path.insert(0, str(HERE))
try:
    from profile_llm_control import EnergyMonitor, build_prompt, ollama_generate
except Exception:  # noqa: BLE001 - mock runs do not need it
    EnergyMonitor = None  # type: ignore[assignment]
    build_prompt = None  # type: ignore[assignment]
    ollama_generate = None  # type: ignore[assignment]

#: Ground-truth causes and whether a profile is expected to cover them.
#: Taken from config/intentcontinuum-taxonomy.json.
CAUSES = {
    "replica_shortfall": True,
    "cpu_saturation": True,
    "worker_capacity_loss": True,
    "high_mem_utilization_on_pods": False,
    "traffic_congestion_on_switches": False,
    "Unknown_Reason": False,
}

WORKERS = ["eco-worker-tacc", "eco-worker-uc-2"]
CAPACITY = {("eco-worker-tacc", "c1000"): 4.0, ("eco-worker-uc-2", "c1000"): 2.5}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def make_violation(index: int, cause: str, rng: random.Random) -> ViolationState:
    """Synthesize telemetry consistent with a ground-truth cause."""
    worker = rng.choice(WORKERS)
    capacity = CAPACITY[(worker, "c1000")]
    available = True
    ready = True
    cpu_ratio = rng.uniform(0.25, 0.6)
    rate = rng.uniform(0.3, 0.8) * capacity

    if cause == "replica_shortfall":
        rate = capacity * rng.uniform(1.5, 3.0)
        cpu_ratio = rng.uniform(0.7, 0.95)
    elif cause == "cpu_saturation":
        cpu_ratio = rng.uniform(0.92, 1.0)
    elif cause == "worker_capacity_loss":
        available = False
        ready = False
        cpu_ratio = 0.0
    # The three uncovered causes keep nominal compute telemetry on purpose:
    # the evidence a profile can see looks healthy, so no rule fires.

    return ViolationState(
        service_id=f"svc-{index % 8}",
        threshold_seconds=1.0,
        observed_p95_seconds=rng.uniform(1.5, 4.0),
        request_rate=rate,
        replicas=[Replica(worker=worker, cpu_config="c1000",
                          cpu_utilization_ratio=cpu_ratio, ready=ready)],
        workers=[Worker(name=w, available=(available if w == worker else True),
                        free_cpu_millicores=20000.0, free_memory_mib=150000.0)
                 for w in WORKERS],
        serving_capacity=CAPACITY,
        cpu_request_millicores={"c1000": 1000.0},
        memory_request_mib={"c1000": 512.0},
    )


def arrivals(rate_per_minute: float, duration_s: float, pattern: str,
             rng: random.Random) -> list[float]:
    """Violation arrival offsets in seconds."""
    offsets: list[float] = []
    if pattern == "poisson":
        t = 0.0
        lam = rate_per_minute / 60.0
        while True:
            t += rng.expovariate(lam)
            if t >= duration_s:
                break
            offsets.append(t)
    elif pattern == "bursty":
        period, width = 60.0, 10.0
        n = int(rate_per_minute * duration_s / 60.0)
        for _ in range(n):
            centre = rng.randrange(0, max(1, int(duration_s / period))) * period + period / 2
            offsets.append(min(duration_s - 0.01, max(0.0, rng.gauss(centre, width / 3))))
        offsets.sort()
    else:
        raise SystemExit(f"unknown pattern {pattern}")
    return offsets


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--policy", choices=("always-llm", "gated"), required=True)
    p.add_argument("--rate", type=float, required=True, help="violations per minute")
    p.add_argument("--duration", type=float, default=300.0, help="seconds")
    p.add_argument("--pattern", choices=("poisson", "bursty"), default="poisson")
    p.add_argument("--coverable-fraction", type=float, default=0.6,
                   help="fraction of violations drawn from profile-covered causes")
    p.add_argument("--seed", type=int, default=41)
    p.add_argument("--context-entries", type=int, default=100)
    p.add_argument("--solver-seconds", type=float, default=0.5)
    p.add_argument("--solver-joules-bound", type=float, default=10.0)
    p.add_argument("--model", default="qwen2.5:3b")
    p.add_argument("--endpoint", default="http://127.0.0.1:11434/api/generate")
    p.add_argument("--output-tokens", type=int, default=256)
    p.add_argument("--mock-llm", action="store_true",
                   help="replace the LLM with a sleep drawn from measured latency")
    p.add_argument("--mock-llm-seconds", type=float, default=8.99)
    p.add_argument("--out", type=pathlib.Path, required=True)
    args = p.parse_args()

    rng = random.Random(args.seed)
    offsets = arrivals(args.rate, args.duration, args.pattern, rng)
    covered_causes = [c for c, ok in CAUSES.items() if ok]
    uncovered_causes = [c for c, ok in CAUSES.items() if not ok]
    plan = []
    for i, off in enumerate(offsets):
        pool = covered_causes if rng.random() < args.coverable_fraction else uncovered_causes
        plan.append((off, rng.choice(pool)))

    args.out.mkdir(parents=True, exist_ok=True)
    records: list[dict] = []
    work: "queue.Queue[tuple[int, float, str]]" = queue.Queue()
    done = threading.Event()

    monitor = None
    if not args.mock_llm and EnergyMonitor is not None:
        monitor = EnergyMonitor(0.5)
        monitor.start()

    def controller() -> None:
        """Serial controller: one decision at a time, as a shared controller is."""
        while not (done.is_set() and work.empty()):
            try:
                index, arrived, cause = work.get(timeout=0.2)
            except queue.Empty:
                continue
            started = time.monotonic()
            state = make_violation(index, cause, random.Random(args.seed + index))
            match = match_profile(state)

            if args.policy == "gated" and match.covered:
                path = "solver"
                time.sleep(args.solver_seconds)
                llm = None
            else:
                path = "llm"
                if args.mock_llm:
                    time.sleep(args.mock_llm_seconds)
                    llm = {"mock": True, "client_latency_seconds": args.mock_llm_seconds}
                else:
                    try:
                        llm = ollama_generate(args.endpoint, args.model,
                                              build_prompt(args.context_entries, index),
                                              "10m", args.output_tokens)
                    except Exception as exc:  # noqa: BLE001 - record, never drop
                        llm = {"error": str(exc)}
            finished = time.monotonic()
            records.append({
                "index": index,
                "ground_truth_cause": cause,
                "expected_covered": CAUSES[cause],
                "arrived_monotonic": arrived,
                "started_monotonic": started,
                "finished_monotonic": finished,
                "queue_wait_seconds": started - arrived,
                "decision_seconds": finished - started,
                "total_seconds": finished - arrived,
                "path": path,
                "matched_profile": match.profile.value if match.profile else None,
                "match_correct": (match.covered == CAUSES[cause]),
                "evidence": match.evidence,
                "llm": llm,
            })
            work.task_done()

    thread = threading.Thread(target=controller, daemon=True)
    thread.start()

    t0 = time.monotonic()
    for index, (offset, cause) in enumerate(plan):
        sleep_for = t0 + offset - time.monotonic()
        if sleep_for > 0:
            time.sleep(sleep_for)
        work.put((index, time.monotonic(), cause))
    done.set()
    thread.join(timeout=max(120.0, args.duration))

    energy = monitor.summarize() if monitor else None
    if monitor:
        monitor.stop()

    result = {
        "schema_version": 1,
        "generated_utc": utc_now(),
        "policy": args.policy,
        "rate_violations_per_minute": args.rate,
        "pattern": args.pattern,
        "duration_seconds": args.duration,
        "coverable_fraction": args.coverable_fraction,
        "seed": args.seed,
        "context_entries": args.context_entries,
        "solver_seconds": args.solver_seconds,
        "solver_joules_bound": args.solver_joules_bound,
        "solver_is_stub": True,
        "mock_llm": args.mock_llm,
        "violations_generated": len(plan),
        "violations_completed": len(records),
        "records": records,
        "energy": energy,
    }
    out = args.out / f"{args.policy}-rate{args.rate:g}-{args.pattern}-seed{args.seed}.json"
    out.write_text(json.dumps(result, indent=2, sort_keys=True, default=str) + "\n")

    waits = [r["queue_wait_seconds"] for r in records]
    llm_calls = sum(1 for r in records if r["path"] == "llm")
    wrong = sum(1 for r in records if not r["match_correct"])
    print(f"policy={args.policy} rate={args.rate}/min generated={len(plan)} completed={len(records)}")
    if waits:
        waits_sorted = sorted(waits)
        print(f"  queue wait  mean {sum(waits)/len(waits):.2f}s  "
              f"p95 {waits_sorted[int(0.95*(len(waits)-1))]:.2f}s  max {max(waits):.2f}s")
    print(f"  LLM calls {llm_calls}/{len(records)}  classification errors {wrong}")
    print(f"  wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
