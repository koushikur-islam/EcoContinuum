#!/usr/bin/env python3
"""Build arrival traces from the Azure Functions 2019 invocation dataset.

The dataset is per-function, per-minute invocation counts for 46,412 functions
over two weeks, released with Shahrad et al., "Serverless in the Wild"
(USENIX ATC 2020). It is used here for the *arrival process* only. Service
demand, energy per request and idle power come from this project's own
measurements: Azure's execution durations belong to Azure's functions, not to
a video-analytics pipeline, and mixing the two would make the service figures
unattributable.

    https://github.com/Azure/AzurePublicDataset
    invocations_per_function_md.anon.d01.csv  (HashFunction, Trigger, 1..1440)

**Selection is by a stated rule, not by eye.** Candidates are HTTP-triggered
functions -- a user-facing request stream, which is what an interactive
latency intent is about -- whose arrival rate over the chosen window falls
inside the band the environment model was validated on. Every candidate is
then scored on two axes computed from its own counts:

* `diurnal_ratio`: peak over mean of the hour-smoothed rate. Slow structure.
* `burst_index`: coefficient of variation of the per-minute count around that
  smoothed rate. Fast structure, with the slow trend removed so a function is
  not called bursty merely for having a rush hour.

The representative of each class is the candidate that scores highest on the
axis that defines it, and its hash, day, window and both scores are recorded
in the trace file. A rate-matched homogeneous Poisson trace is emitted
alongside, so burstiness can be isolated from mean rate: the two differ in
nothing else.

**Arrivals are count-preserving.** Each minute's arrivals are placed
uniformly at random inside that minute, as many as the trace recorded. The
alternative, drawing a Poisson count with that mean, would add variance the
dataset does not contain and blur the very burstiness being studied.

    python3 scripts/make_azure_trace.py --dataset <path> --survey
    python3 scripts/make_azure_trace.py --dataset <path>
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import pathlib
import random
import statistics
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
MINUTES_PER_DAY = 1440

#: The band the environment model is validated for, in requests per second.
#: Below it nothing violates and the run measures nothing; above it the
#: profiled capacity of the whole topology is exceeded and every recovery is
#: correctly but uninformatively infeasible.
DEFAULT_MIN_RATE = 1.0
DEFAULT_MAX_RATE = 6.0
#: And the peak minute has to stay servable by the topology, or the trace
#: spends its time in a regime no corrective action can fix.
DEFAULT_MAX_PEAK_RATE = 10.0


def smooth(counts: list[float], width: int = 60) -> list[float]:
    """Centred moving average, used to separate slow structure from fast."""
    out = []
    half = width // 2
    for i in range(len(counts)):
        low, high = max(0, i - half), min(len(counts), i + half + 1)
        out.append(sum(counts[low:high]) / (high - low))
    return out


def score(counts: list[float]) -> dict:
    """Rate, slow structure and fast structure for one function's counts."""
    total = sum(counts)
    minutes = len(counts)
    mean_per_minute = total / minutes if minutes else 0.0
    if mean_per_minute <= 0:
        return {}
    slow = smooth(counts)
    residual = [
        (c - s) / s for c, s in zip(counts, slow) if s > 0
    ]
    return {
        "invocations": total,
        "mean_rate_per_second": mean_per_minute / 60.0,
        "peak_rate_per_second": max(counts) / 60.0,
        "diurnal_ratio": (max(slow) / mean_per_minute) if mean_per_minute else 0.0,
        "burst_index": (statistics.pstdev(residual) if len(residual) > 1 else 0.0),
        "idle_minutes": sum(1 for c in counts if c == 0),
    }


def candidates(dataset: pathlib.Path, window: tuple[int, int],
               min_rate: float, max_rate: float,
               max_peak_rate: float, trigger: str) -> list[dict]:
    first, last = window
    found = []
    with dataset.open(newline="") as handle:
        reader = csv.reader(handle)
        header = next(reader)
        offset = header.index("1")
        for row in reader:
            if trigger and row[3] != trigger:
                continue
            try:
                counts = [float(v) for v in row[offset + first - 1:offset + last]]
            except ValueError:
                continue
            if len(counts) != last - first + 1:
                continue
            stats = score(counts)
            if not stats:
                continue
            if not min_rate <= stats["mean_rate_per_second"] <= max_rate:
                continue
            if stats["peak_rate_per_second"] > max_peak_rate:
                continue
            found.append({
                "function": row[2], "app": row[1], "trigger": row[3],
                "counts": counts, **stats,
            })
    return found


def classify(found: list[dict], burst_quantile: float = 0.9,
             diurnal_quantile: float = 0.9) -> dict[str, dict]:
    """Pick one representative per class, by the axis that defines it."""
    if not found:
        return {}
    bursts = sorted(f["burst_index"] for f in found)
    diurnals = sorted(f["diurnal_ratio"] for f in found)

    def at(values, q):
        return values[min(len(values) - 1, int(q * len(values)))]

    burst_cut = at(bursts, burst_quantile)
    diurnal_cut = at(diurnals, diurnal_quantile)

    bursty = [f for f in found if f["burst_index"] >= burst_cut]
    diurnal = [f for f in found
               if f["diurnal_ratio"] >= diurnal_cut and f["burst_index"] < burst_cut]
    steady = [f for f in found
              if f["burst_index"] < burst_cut and f["diurnal_ratio"] < diurnal_cut]

    chosen = {}
    if bursty:
        chosen["bursty"] = max(bursty, key=lambda f: f["burst_index"])
    if diurnal:
        chosen["diurnal"] = max(diurnal, key=lambda f: f["diurnal_ratio"])
    if steady:
        # The median, not the minimum. The steadiest candidate in this dataset
        # is a function delivering an identical count every single minute,
        # burst index exactly zero -- a monitor or a generator, not a
        # workload. The other two classes are defined by an extreme, so their
        # representative is one; "steady" means typical, so its
        # representative is the middle of its own class.
        chosen["steady"] = sorted(steady, key=lambda f: f["burst_index"])[len(steady) // 2]
    chosen_cuts = {"burst_index": burst_cut, "diurnal_ratio": diurnal_cut}
    return {"classes": chosen, "cuts": chosen_cuts,
            "population": {"bursty": len(bursty), "diurnal": len(diurnal),
                           "steady": len(steady)}}


def arrivals_from_counts(counts: list[float], seed: int) -> list[float]:
    """Count-preserving arrivals: each minute's own count, placed inside it."""
    rng = random.Random(seed)
    arrivals = []
    for index, count in enumerate(counts):
        base = index * 60.0
        for _ in range(int(round(count))):
            arrivals.append(base + rng.uniform(0.0, 60.0))
    arrivals.sort()
    return arrivals


def poisson_arrivals(rate: float, duration: float, seed: int) -> list[float]:
    rng = random.Random(seed)
    arrivals, now = [], 0.0
    while True:
        now += rng.expovariate(rate)
        if now >= duration:
            return arrivals
        arrivals.append(now)


def sha256(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", type=pathlib.Path, required=True,
                    help="invocations_per_function_md.anon.dNN.csv")
    ap.add_argument("--day", default="d01")
    ap.add_argument("--first-minute", type=int, default=361,
                    help="1-based; default starts at 06:00 of the trace day")
    ap.add_argument("--minutes", type=int, default=360,
                    help="six hours by default. An hour cannot exhibit "
                         "diurnal structure, so a window that short makes the "
                         "diurnal class meaningless")
    ap.add_argument("--trigger", default="http")
    ap.add_argument("--min-rate", type=float, default=DEFAULT_MIN_RATE)
    ap.add_argument("--max-rate", type=float, default=DEFAULT_MAX_RATE)
    ap.add_argument("--max-peak-rate", type=float, default=DEFAULT_MAX_PEAK_RATE)
    ap.add_argument("--seeds", type=int, nargs="+", default=[42, 43, 44])
    ap.add_argument("--survey", action="store_true",
                    help="report the candidate population and stop")
    ap.add_argument("--out-dir", type=pathlib.Path, default=ROOT / "traces")
    ap.add_argument("--skip-checksum", action="store_true")
    ap.add_argument("--fault", default=None,
                    choices=("worker_loss", "latency_fault", "contention"),
                    help="inject a fault into the generated traces. Load "
                         "alone only ever presents the matcher with replica "
                         "shortfall, so the other profiles and the uncovered "
                         "path go untested")
    ap.add_argument("--fault-worker", default="eco-worker-tacc")
    ap.add_argument("--fault-seconds", type=float, default=600.0)
    args = ap.parse_args()

    window = (args.first_minute, args.first_minute + args.minutes - 1)
    if window[1] > MINUTES_PER_DAY:
        ap.error(f"window ends at minute {window[1]}, past the day")

    found = candidates(args.dataset, window, args.min_rate, args.max_rate,
                       args.max_peak_rate, args.trigger)
    print(f"{len(found)} candidate {args.trigger} function(s) in "
          f"minutes {window[0]}-{window[1]} of {args.day} "
          f"with mean rate in [{args.min_rate}, {args.max_rate}] req/s "
          f"and peak <= {args.max_peak_rate} req/s")
    if not found:
        print("no candidate matched; widen the band or move the window",
              file=sys.stderr)
        return 1

    result = classify(found)
    print(f"class population: {result['population']}")
    print(f"class cuts (90th percentile of the candidates): {result['cuts']}")
    print()
    header = (f"{'class':<9} {'mean req/s':>10} {'peak req/s':>10} "
              f"{'diurnal':>8} {'burst':>7} {'invocations':>11} {'idle min':>8}")
    print(header)
    print("-" * len(header))
    for name, f in sorted(result["classes"].items()):
        print(f"{name:<9} {f['mean_rate_per_second']:>10.2f} "
              f"{f['peak_rate_per_second']:>10.2f} "
              f"{f['diurnal_ratio']:>8.2f} {f['burst_index']:>7.2f} "
              f"{int(f['invocations']):>11} {f['idle_minutes']:>8}")

    if args.survey:
        return 0

    checksum = "" if args.skip_checksum else sha256(args.dataset)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name, f in sorted(result["classes"].items()):
        duration = float(args.minutes * 60)
        for seed in args.seeds:
            for kind in ("azure", "poisson"):
                if kind == "azure":
                    arrivals = arrivals_from_counts(f["counts"], seed)
                    description = (
                        f"Real Azure Functions arrivals, {name} class: "
                        f"per-minute counts replayed from the dataset, each "
                        f"minute's arrivals placed uniformly inside it."
                    )
                else:
                    # Same mean rate, same duration, no structure. The only
                    # difference from the trace above is its burstiness.
                    arrivals = poisson_arrivals(
                        len(f["counts"]) and sum(f["counts"]) / duration,
                        duration, seed)
                    description = (
                        f"Rate-matched homogeneous Poisson baseline for the "
                        f"{name} class. Same mean rate and duration, no "
                        f"diurnal or burst structure."
                    )
                if not arrivals:
                    continue
                trace = {
                    "schema_version": 1,
                    "profile": f"azure-{name}" if kind == "azure" else f"azurepoisson-{name}",
                    "profile_description": description,
                    "arrival_process": ("azure-functions-2019-counts"
                                        if kind == "azure" else "poisson"),
                    "seed": seed,
                    "duration_seconds": duration,
                    "arrival_count": len(arrivals),
                    "mean_rate_per_second": len(arrivals) / duration,
                    "sensitivity_only": False,
                    "source": {
                        "dataset": "Azure Functions 2019 invocation counts",
                        "citation": ("Shahrad et al., Serverless in the Wild, "
                                     "USENIX ATC 2020"),
                        "url": "https://github.com/Azure/AzurePublicDataset",
                        "file": args.dataset.name,
                        "sha256": checksum,
                        "day": args.day,
                        "minutes": list(window),
                        "trigger": f["trigger"],
                        "hash_function": f["function"],
                        "hash_app": f["app"],
                        "class": name,
                        "diurnal_ratio": f["diurnal_ratio"],
                        "burst_index": f["burst_index"],
                        "selection": {
                            "min_rate_per_second": args.min_rate,
                            "max_rate_per_second": args.max_rate,
                            "max_peak_rate_per_second": args.max_peak_rate,
                            "class_cuts": result["cuts"],
                            "candidates": len(found),
                        },
                        "service_demand_note": (
                            "Arrivals only. Service demand, energy per "
                            "request and idle power are this project's own "
                            "measurements; Azure's durations are not used."
                        ),
                    },
                    "arrivals": [round(a, 6) for a in arrivals],
                    "fault": None,
                }
                if args.fault:
                    at = 0.55 * duration
                    trace["fault"] = {
                        "kind": args.fault,
                        "worker": args.fault_worker,
                        "from_seconds": round(at, 3),
                        "to_seconds": round(at + args.fault_seconds, 3),
                        "expects_profile": (
                            "worker_capacity_loss"
                            if args.fault == "worker_loss" else None),
                        "description": (
                            "A hosting worker goes away mid-run."
                            if args.fault == "worker_loss" else
                            "Response time rises with no capacity signature, "
                            "so no profile covers it and the gate must "
                            "escalate."),
                    }
                    trace["profile"] = f"{trace['profile']}-{args.fault}"
                suffix = args.fault or "load"
                out = args.out_dir / f"{trace['profile'].replace('-' + suffix, '')}-{suffix}-seed{seed}.json"
                out.write_text(json.dumps(trace, indent=2) + "\n")
                written.append(out)
                print(f"  {out.name}: {len(arrivals)} arrivals over "
                      f"{duration:.0f}s (mean {trace['mean_rate_per_second']:.2f} req/s)")
    # The arrival arrays are derived data and large, so they stay out of the
    # repository. This manifest is what makes them reproducible: the dataset's
    # checksum, the window, the selection rule, and which function was chosen
    # for each class with the scores that chose it.
    selection = {
        "dataset": {
            "name": "Azure Functions 2019 invocation counts",
            "citation": ("Shahrad, Fonseca, Goiri, Chaudhry, Batum, Cooke, "
                         "Laureano, Tresness, Russinovich, Bianchini, "
                         "Serverless in the Wild, USENIX ATC 2020"),
            "url": "https://github.com/Azure/AzurePublicDataset",
            "file": args.dataset.name,
            "sha256": checksum,
            "day": args.day,
            "minutes": list(window),
            "trigger": args.trigger,
        },
        "selection_rule": {
            "min_rate_per_second": args.min_rate,
            "max_rate_per_second": args.max_rate,
            "max_peak_rate_per_second": args.max_peak_rate,
            "class_cuts_quantile": 0.9,
            "class_cuts": result["cuts"],
            "candidates": len(found),
            "population": result["population"],
            "note": ("The rate band is the regime the environment model is "
                     "validated on; see artifact/analysis/replay-fidelity.json."),
        },
        "arrival_construction": (
            "Count-preserving: each minute contributes exactly the number of "
            "invocations the dataset recorded, placed uniformly at random "
            "inside that minute under the trace's seed."
        ),
        "service_demand_note": (
            "Arrivals only. Service demand, energy per request and idle power "
            "are this project's own measurements."
        ),
        "classes": {
            name: {k: f[k] for k in (
                "function", "app", "trigger", "invocations",
                "mean_rate_per_second", "peak_rate_per_second",
                "diurnal_ratio", "burst_index", "idle_minutes")}
            for name, f in sorted(result["classes"].items())
        },
        "seeds": args.seeds,
        "files_written": sorted(p.name for p in written),
    }
    manifest = args.out_dir / "azure-selection.json"
    manifest.write_text(json.dumps(selection, indent=2) + "\n")
    print(f"\n{len(written)} trace file(s)")
    print(f"provenance: {manifest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
