#!/usr/bin/env python3
"""Summarize matched service-load request and worker-energy measurements."""

from __future__ import annotations

import argparse
import json
import statistics
from pathlib import Path


WORKERS = {
    "tacc": {"eco-worker-tacc"},
    "uc": {"eco-worker-uc-2"},
    "ncar": {"eco-worker-ncar"},
}


def percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(fraction * (len(ordered) - 1))))
    return ordered[index]


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def counter_ranges(path: Path) -> dict[tuple[str, str], float]:
    ranges = {}
    for series in load_json(path).get("data", {}).get("result", []):
        metric = series.get("metric", {})
        values = series.get("values", [])
        if values:
            ranges[(metric.get("node", ""), metric.get("path", ""))] = float(values[-1][1])
    return ranges


def energy(path: Path, window: dict, site: str, ranges: dict[tuple[str, str], float]) -> tuple[float, float]:
    start = float(window["started_unix_seconds"])
    end = float(window["ended_unix_seconds"])
    total = 0.0
    observed_seconds = []
    for series in load_json(path).get("data", {}).get("result", []):
        metric = series.get("metric", {})
        node = metric.get("node", "")
        domain = metric.get("domain", "")
        if node not in WORKERS[site] or not domain.startswith("package-"):
            continue
        values = [(float(timestamp), float(value)) for timestamp, value in series.get("values", [])]
        values = [(timestamp, value) for timestamp, value in values if start <= timestamp <= end]
        if len(values) < 2:
            continue
        observed_seconds.append(values[-1][0] - values[0][0])
        maximum = ranges.get((node, metric.get("path", "")))
        for (_, previous), (_, current) in zip(values, values[1:]):
            delta = current - previous
            if delta < 0 and maximum is not None:
                delta += maximum
            if delta >= 0:
                total += delta
    return total, min(observed_seconds) if observed_seconds else 0.0


def requests(path: Path) -> dict:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    results = [row for row in rows if row.get("type") == "result"]
    successful = [row for row in results if row.get("ok")]
    latencies = [float(row["latency_seconds"]) for row in successful]
    pipeline = [float(row["pipeline_seconds"]) for row in successful if row.get("pipeline_seconds") is not None]
    return {
        "requests": len(results),
        "successful": len(successful),
        "success_rate": len(successful) / len(results) if results else None,
        "latency_seconds": {
            "mean": statistics.fmean(latencies) if latencies else None,
            "p50": percentile(latencies, 0.50),
            "p95": percentile(latencies, 0.95),
            "maximum": max(latencies) if latencies else None,
        },
        "pipeline_seconds": {
            "mean": statistics.fmean(pipeline) if pipeline else None,
            "p50": percentile(pipeline, 0.50),
            "p95": percentile(pipeline, 0.95),
            "maximum": max(pipeline) if pipeline else None,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-dir", required=True, type=Path)
    args = parser.parse_args()
    summary = {
        "measurement_scope": "selected worker top-level processor-package RAPL; excludes DRAM on every site",
        "selected_workers": {site: sorted(workers) for site, workers in WORKERS.items()},
        "sites": {},
    }
    for site in ("tacc", "uc", "ncar"):
        ranges = counter_ranges(args.raw_dir / f"{site}-rapl-ranges.json")
        idle_window = load_json(args.raw_dir / f"{site}-idle-window.json")
        idle_joules, idle_seconds = energy(
            args.raw_dir / f"{site}-idle-energy.json", idle_window, site, ranges
        )
        idle_watts = idle_joules / idle_seconds
        cases = {}
        for request_path in sorted(args.raw_dir.glob(f"{site}-*-requests.jsonl")):
            stem = request_path.name.removesuffix("-requests.jsonl")
            case = stem.removeprefix(f"{site}-")
            window = load_json(args.raw_dir / f"{stem}-window.json")
            measured, observed = energy(args.raw_dir / f"{stem}-energy.json", window, site, ranges)
            active = max(0.0, measured - idle_watts * observed)
            request_data = requests(request_path)
            cases[case] = {
                **request_data,
                "pattern": window["pattern"],
                "offered_rate_per_second": window["rate_per_second"],
                "energy_observed_seconds": observed,
                "worker_measured_joules": measured,
                "worker_incremental_joules_above_idle": active,
                "worker_incremental_joules_per_success": (
                    active / request_data["successful"] if request_data["successful"] else None
                ),
            }
        summary["sites"][site] = {
            "worker_idle_watts": idle_watts,
            "idle_observed_seconds": idle_seconds,
            "cases": cases,
        }
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
