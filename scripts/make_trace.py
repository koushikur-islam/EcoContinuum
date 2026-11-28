#!/usr/bin/env python3
"""Generate arrival traces and fault schedules for the trace-driven evaluation.

A trace is two things: when requests arrive, and what goes wrong. The arrivals
decide whether the service can meet its intent; the faults decide which root
cause the matcher is asked to recognise. Both are written to disk and both are
seeded, so an arm is replayable and both arms see the same sequence.

**The arrival rates are bounded by what the environment model was validated
on.** `scripts/calibrate_replay.py` reports the model within 1.3% below
saturation and 0.7% at sustained saturation, but pessimistic by about 49% when
a burst arrives at an already-saturated worker. So the default profiles ramp
with Poisson arrivals and keep per-replica load inside the validated regime,
and the bursty profile exists to be run as a sensitivity arm rather than as a
headline.

**The faults are what make the gate measurable.** With load alone the matcher
only ever sees replica shortfall, one of its three profiles, and the escalation
path is never exercised on a cause the profiles do not cover. The schedule
therefore includes a worker loss, a cause that is covered, and a latency fault
with no capacity signature at all, which no profile can explain and which must
escalate. An evaluation that only ever ramps load cannot tell a working gate
from one stuck open.

    python3 scripts/make_trace.py --profile ramp --out traces/ramp.json
    python3 scripts/make_trace.py --list
"""
from __future__ import annotations

import argparse
import json
import math
import pathlib
import random
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]

#: Each stage is (rate per second, seconds). Rates are chosen against the
#: measured single-replica capacity: 4 req/s met a 2 s intent, 1 req/s met it
#: with room to spare.
PROFILES: dict[str, dict] = {
    "ramp": {
        "description": "Poisson arrivals climbing past one replica's measured "
                       "capacity and settling inside two replicas'. The "
                       "headline profile: every rate is in the validated "
                       "regime.",
        "arrival_process": "poisson",
        "stages": [(1.0, 120), (3.0, 120), (5.0, 180), (6.5, 180), (3.0, 120)],
    },
    "diurnal": {
        "description": "A sinusoidal day compressed into the run, peaking "
                       "above one replica's capacity twice. Tests that the "
                       "controller does not act on the way down.",
        "arrival_process": "sinusoidal",
        "mean_rate": 3.2,
        "amplitude": 2.6,
        "period_seconds": 420,
        "duration_seconds": 840,
    },
    "step": {
        "description": "A single abrupt step from healthy to saturated, then "
                       "back. The cleanest measurement of time to recovery.",
        "arrival_process": "poisson",
        "stages": [(1.0, 150), (6.5, 300), (1.0, 150)],
    },
    "gaussian": {
        "description": "A Gaussian surge over a Poisson base, with the sigma "
                       "and peak multiplier the characterization sweep used, "
                       "so the evaluation's arrival patterns are the ones "
                       "that profiled the service.",
        "arrival_process": "gaussian",
        "stages": [(1.5, 600)],
        "gaussian_sigma_fraction": 0.16666666666666666,
        "peak_multiplier": 4.0,
    },
    "bursty": {
        "description": "Poisson arrivals with periodic bursts. SENSITIVITY "
                       "ONLY: the environment is pessimistic by about 49% "
                       "here, so it belongs beside the fidelity table and not "
                       "in a headline number.",
        "arrival_process": "bursty",
        "stages": [(1.0, 120), (3.0, 180), (5.0, 240), (2.0, 120)],
        "burst_period_seconds": 60.0,
        "burst_width_seconds": 8.0,
        "peak_multiplier": 4.0,
    },
}

#: Faults are expressed in the vocabulary the matcher reasons in, so what each
#: one is supposed to provoke is explicit rather than implied.
FAULTS: dict[str, dict] = {
    "worker_loss": {
        "description": "A hosting worker goes away mid-run. Covered by the "
                       "worker capacity loss profile, which permits "
                       "re-placement only.",
        "expects_profile": "worker_capacity_loss",
    },
    "contention": {
        "description": "A neighbour takes most of a worker's capacity. The "
                       "rate stays inside profiled capacity, the service's "
                       "own replica is starved rather than saturated, and the "
                       "worker stays available, so no profile covers it -- but "
                       "scaling out to an uncontended worker does fix it. The "
                       "case that separates what escalation is worth from what "
                       "a profile match already gives.",
        "expects_profile": None,
    },
    "latency_fault": {
        "description": "Response time rises with no capacity signature: rate "
                       "stays inside profiled capacity, no replica is "
                       "saturated, every worker is up. No profile covers it, "
                       "so the gate must escalate. This is the only fault "
                       "that tests the uncovered path.",
        "expects_profile": None,
    },
}


def poisson_arrivals(stages, rng: random.Random) -> list[float]:
    """Exponential inter-arrival times, piecewise-constant rate."""
    arrivals: list[float] = []
    now = 0.0
    for rate, seconds in stages:
        end = now + seconds
        if rate <= 0:
            now = end
            continue
        while True:
            now += rng.expovariate(rate)
            if now >= end:
                now = end
                break
            arrivals.append(now)
    return arrivals


def sinusoidal_arrivals(mean_rate: float, amplitude: float, period: float,
                        duration: float, rng: random.Random) -> list[float]:
    """Thinned Poisson process with a sinusoidal rate.

    Thinning keeps the arrivals a genuine inhomogeneous Poisson process rather
    than a rate curve sampled on a grid.
    """
    peak = mean_rate + amplitude
    arrivals: list[float] = []
    now = 0.0
    while True:
        now += rng.expovariate(peak)
        if now >= duration:
            break
        rate = mean_rate + amplitude * math.sin(2 * math.pi * now / period)
        if rate > 0 and rng.random() <= rate / peak:
            arrivals.append(now)
    return arrivals


def gaussian_arrivals(stages, sigma_fraction: float, multiplier: float,
                      rng: random.Random) -> list[float]:
    """Poisson arrivals under a Gaussian surge centred in the window.

    Thinned, so the result is a genuine inhomogeneous Poisson process. The
    rate is the stage rate multiplied by a Gaussian bump of peak
    `multiplier`, with standard deviation `sigma_fraction` of the stage.
    """
    arrivals: list[float] = []
    now = 0.0
    for rate, seconds in stages:
        end = now + seconds
        centre = now + seconds / 2.0
        sigma = max(1e-9, sigma_fraction * seconds)
        peak = rate * multiplier
        if peak <= 0:
            now = end
            continue
        while True:
            now += rng.expovariate(peak)
            if now >= end:
                now = end
                break
            shape = math.exp(-0.5 * ((now - centre) / sigma) ** 2)
            effective = rate * (1.0 + (multiplier - 1.0) * shape)
            if rng.random() <= effective / peak:
                arrivals.append(now)
    return arrivals


def bursty_arrivals(stages, period: float, width: float, multiplier: float,
                    rng: random.Random) -> list[float]:
    """Poisson arrivals whose rate is multiplied inside a periodic window."""
    arrivals: list[float] = []
    now = 0.0
    for rate, seconds in stages:
        end = now + seconds
        peak = rate * multiplier
        if peak <= 0:
            now = end
            continue
        while True:
            now += rng.expovariate(peak)
            if now >= end:
                now = end
                break
            in_burst = (now % period) < width
            effective = rate * multiplier if in_burst else rate
            if rng.random() <= effective / peak:
                arrivals.append(now)
    return arrivals


def build_arrivals(profile: dict, seed: int) -> list[float]:
    rng = random.Random(seed)
    kind = profile["arrival_process"]
    if kind == "poisson":
        return poisson_arrivals(profile["stages"], rng)
    if kind == "sinusoidal":
        return sinusoidal_arrivals(
            profile["mean_rate"], profile["amplitude"],
            profile["period_seconds"], profile["duration_seconds"], rng)
    if kind == "gaussian":
        return gaussian_arrivals(
            profile["stages"], profile["gaussian_sigma_fraction"],
            profile["peak_multiplier"], rng)
    if kind == "bursty":
        return bursty_arrivals(
            profile["stages"], profile["burst_period_seconds"],
            profile["burst_width_seconds"], profile["peak_multiplier"], rng)
    raise ValueError(f"unknown arrival process: {kind}")


def duration_of(profile: dict) -> float:
    if "stages" in profile:
        return float(sum(seconds for _rate, seconds in profile["stages"]))
    return float(profile["duration_seconds"])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", default="ramp", choices=sorted(PROFILES))
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--fault", default=None, choices=sorted(FAULTS),
                    help="inject a fault; omit for load alone")
    ap.add_argument("--fault-at", type=float, default=None,
                    help="seconds into the run; defaults to 55%% of it")
    ap.add_argument("--fault-seconds", type=float, default=180.0)
    ap.add_argument("--worker", default="eco-worker-tacc",
                    help="worker the fault applies to")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--out", type=pathlib.Path, default=None)
    args = ap.parse_args()

    if args.list:
        print("arrival profiles")
        for name, profile in sorted(PROFILES.items()):
            print(f"  {name:<9} {duration_of(profile):>5.0f}s  "
                  f"{profile['description']}")
        print("\nfaults")
        for name, fault in sorted(FAULTS.items()):
            expects = fault["expects_profile"] or "none (must escalate)"
            print(f"  {name:<14} expects {expects}\n"
                  f"                 {fault['description']}")
        return 0

    profile = PROFILES[args.profile]
    arrivals = build_arrivals(profile, args.seed)
    duration = duration_of(profile)
    if not arrivals:
        print("the profile produced no arrivals", file=sys.stderr)
        return 1

    trace = {
        "schema_version": 1,
        "profile": args.profile,
        "profile_description": profile["description"],
        "arrival_process": profile["arrival_process"],
        "seed": args.seed,
        "duration_seconds": duration,
        "arrival_count": len(arrivals),
        "mean_rate_per_second": len(arrivals) / duration,
        "sensitivity_only": args.profile == "bursty",
        "arrivals": [round(a, 6) for a in arrivals],
        "fault": None,
    }
    if args.fault:
        at = args.fault_at if args.fault_at is not None else 0.55 * duration
        trace["fault"] = {
            "kind": args.fault,
            "worker": args.worker,
            "from_seconds": round(at, 3),
            "to_seconds": round(at + args.fault_seconds, 3),
            "expects_profile": FAULTS[args.fault]["expects_profile"],
            "description": FAULTS[args.fault]["description"],
        }

    out = args.out or ROOT / "traces" / (
        f"{args.profile}-{args.fault or 'load'}-seed{args.seed}.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(trace, indent=2) + "\n")

    print(f"{out}")
    print(f"  {len(arrivals)} arrivals over {duration:.0f}s "
          f"(mean {trace['mean_rate_per_second']:.2f} req/s)")
    if trace["fault"]:
        print(f"  fault {args.fault} on {args.worker} "
              f"from {trace['fault']['from_seconds']:.0f}s "
              f"to {trace['fault']['to_seconds']:.0f}s")
    if trace["sensitivity_only"]:
        print("  marked sensitivity-only: the environment is pessimistic here")
    return 0


if __name__ == "__main__":
    sys.exit(main())
