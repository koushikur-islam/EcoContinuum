#!/usr/bin/env python3
"""Summarize raw worker profiling records without inventing carbon values."""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any


def summarize(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        worker = record.get("worker_alias")
        if not isinstance(worker, str) or not worker:
            raise ValueError("A profile record is missing its worker alias")
        groups[worker].append(record)
    results = []
    for worker in sorted(groups):
        successful = []
        for entry in groups[worker]:
            if entry.get("status") != "completed":
                continue
            energy = entry.get("energy")
            if not isinstance(energy, dict):
                raise ValueError(f"Completed profile for {worker} has no energy values")
            values = [entry.get("elapsed_seconds"), energy.get("cpu_package_joules"), energy.get("dram_joules")]
            if any(isinstance(n, bool) or not isinstance(n, (int, float)) or not math.isfinite(n) or n < 0 for n in values):
                raise ValueError(f"Completed profile for {worker} has invalid values")
            successful.append(values)
        row: dict[str, Any] = {"worker": worker, "attempts": len(groups[worker]),
                               "completed": len(successful), "failed": len(groups[worker]) - len(successful)}
        if successful:
            durations = [row[0] for row in successful]
            package = [row[1] for row in successful]
            dram = [row[2] for row in successful]
            totals = [row[1] + row[2] for row in successful]
            row.update({
                "mean_elapsed_seconds": statistics.mean(durations),
                "min_elapsed_seconds": min(durations), "max_elapsed_seconds": max(durations),
                "mean_cpu_package_joules": statistics.mean(package),
                "mean_dram_joules": statistics.mean(dram),
                "mean_cpu_plus_dram_joules": statistics.mean(totals),
                "min_cpu_plus_dram_joules": min(totals), "max_cpu_plus_dram_joules": max(totals),
            })
        results.append(row)
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_directory", type=Path)
    parser.add_argument("--output", type=Path, help="Write a new summary JSON file; do not overwrite")
    args = parser.parse_args()
    try:
        files = sorted((args.run_directory / "raw").glob("*.json"))
        if not files:
            raise ValueError("No raw profile records found")
        records = [json.loads(path.read_text(encoding="utf-8")) for path in files]
        if any(not isinstance(record, dict) for record in records):
            raise ValueError("Profile records must be JSON objects")
        output = json.dumps({"measurement_scope": "host CPU package and DRAM energy, including idle and startup",
                             "results": summarize(records)}, indent=2) + "\n"
        if args.output:
            with args.output.open("x", encoding="utf-8") as handle:
                handle.write(output)
        print(output, end="")
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"Could not summarize profiles: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
