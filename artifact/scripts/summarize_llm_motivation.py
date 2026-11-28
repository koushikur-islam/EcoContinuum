#!/usr/bin/env python3
"""Summarize controller energy and latency from LLM motivation profiles."""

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


def measured_joules(profile: dict) -> tuple[float, float, float]:
    rapl = sum(float(item["joules"]) for item in profile["energy"]["rapl_joules"])
    gpu = sum(float(value) for value in profile["energy"]["gpu_joules_by_uuid"].values())
    return rapl + gpu, rapl, gpu


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-dir", required=True, type=Path)
    args = parser.parse_args()
    profiles = {
        path.stem: json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(args.raw_dir.glob("*.json"))
    }
    loaded_total, _, _ = measured_joules(profiles["loaded-idle"])
    loaded_seconds = float(profiles["loaded-idle"]["energy"]["elapsed_seconds"])
    loaded_idle_watts = loaded_total / loaded_seconds

    summary = {
        "measurement_scope": "controller CPU-package and DRAM RAPL plus both NVIDIA GPUs",
        "loaded_idle_watts": loaded_idle_watts,
        "cases": {},
    }
    for name, profile in profiles.items():
        total, rapl, gpu = measured_joules(profile)
        elapsed = float(profile["energy"]["elapsed_seconds"])
        results = profile.get("inference", [])
        latencies = [float(item["client_latency_seconds"]) for item in results]
        requests = len(results)
        incremental = max(0.0, total - loaded_idle_watts * elapsed) if requests else None
        summary["cases"][name] = {
            "mode": profile["mode"],
            "node_count": profile["node_count"],
            "concurrency": profile["concurrency"],
            "requests": requests,
            "elapsed_seconds": elapsed,
            "measured_joules": total,
            "rapl_joules": rapl,
            "gpu_joules": gpu,
            "average_watts": total / elapsed,
            "incremental_joules_above_loaded_idle": incremental,
            "incremental_joules_per_request": incremental / requests if requests else None,
            "throughput_requests_per_second": requests / elapsed if requests else None,
            "prompt_tokens_mean": statistics.fmean(
                float(item["prompt_eval_count"]) for item in results
            ) if results else None,
            "output_tokens_mean": statistics.fmean(
                float(item["eval_count"]) for item in results
            ) if results else None,
            "latency_seconds": {
                "mean": statistics.fmean(latencies) if latencies else None,
                "p50": percentile(latencies, 0.50),
                "p95": percentile(latencies, 0.95),
                "maximum": max(latencies) if latencies else None,
            },
        }
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
