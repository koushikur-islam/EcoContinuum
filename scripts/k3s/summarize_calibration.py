#!/usr/bin/env python3
"""Summarize a two-site K3s calibration run without external dependencies."""

from __future__ import annotations

import argparse
import json
import statistics
from pathlib import Path


def percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(fraction * (len(ordered) - 1))))
    return ordered[index]


def request_summary(path: Path) -> dict:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    results = [row for row in rows if row.get("type") == "result"]
    latencies = [float(row["latency_seconds"]) for row in results if row.get("ok")]
    return {
        "requests": len(results),
        "successful": sum(bool(row.get("ok")) for row in results),
        "latency_seconds": {
            "mean": statistics.fmean(latencies) if latencies else None,
            "p50": percentile(latencies, 0.50),
            "p95": percentile(latencies, 0.95),
            "maximum": max(latencies) if latencies else None,
        },
    }


def energy_summary(path: Path) -> dict:
    payload = json.loads(path.read_text(encoding="utf-8"))
    series = payload.get("data", {}).get("result", [])
    totals: dict[str, float] = {}
    for item in series:
        metric = item.get("metric", {})
        node = metric.get("node", "unknown")
        domain = metric.get("domain", "unknown")
        values = [float(value) for _, value in item.get("values", [])]
        # RAPL counters can wrap. Summing only non-negative increments is a
        # conservative calibration view; publication runs use the raw series.
        delta = sum(max(0.0, current - previous) for previous, current in zip(values, values[1:]))
        totals[f"{node}:{domain}"] = totals.get(f"{node}:{domain}", 0.0) + delta
    return {"counter_delta_joules": totals, "note": "Calibration only; raw series retained."}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", required=True, type=Path)
    args = parser.parse_args()
    summary = {"run_dir": str(args.run_dir), "sites": {}}
    for site in ("tacc", "uc"):
        summary["sites"][site] = {
            **request_summary(args.run_dir / "raw" / f"{site}-requests.jsonl"),
            "energy": energy_summary(args.run_dir / "raw" / f"{site}-energy.json"),
        }
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
