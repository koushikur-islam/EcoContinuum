#!/usr/bin/env python3
"""Summarize per-trial carbon estimates, retaining unavailable counts."""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any


def summarize(estimates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for entry in estimates:
        if not isinstance(entry.get("worker"), str) or not entry["worker"]:
            raise ValueError("Carbon estimate lacks a worker ID")
        grouped[entry["worker"]].append(entry)
    results = []
    for worker, entries in sorted(grouped.items()):
        values = []
        for entry in entries:
            if entry.get("status") != "estimated":
                continue
            value = entry.get("estimated_cpu_and_dram_carbon_gco2e")
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                raise ValueError(f"Invalid carbon estimate for {worker}")
            values.append(value)
        row: dict[str, Any] = {"worker": worker, "attempts": len(entries), "estimated": len(values),
                               "unavailable": len(entries) - len(values)}
        if values:
            row.update({"mean_carbon_gco2e": statistics.mean(values),
                        "min_carbon_gco2e": min(values), "max_carbon_gco2e": max(values)})
        results.append(row)
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("estimates", type=Path)
    parser.add_argument("--output", type=Path, help="Write a new JSON file; do not overwrite")
    args = parser.parse_args()
    try:
        data = json.loads(args.estimates.read_text(encoding="utf-8"))
        estimates = data.get("estimates") if isinstance(data, dict) else None
        if not isinstance(estimates, list) or not estimates or any(not isinstance(x, dict) for x in estimates):
            raise ValueError("Expected a nonempty list of carbon estimates")
        output = json.dumps({"measurement_scope": data.get("measurement_scope"),
                             "results": summarize(estimates)}, indent=2) + "\n"
        if args.output:
            with args.output.open("x", encoding="utf-8") as handle:
                handle.write(output)
        print(output, end="")
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"Could not summarize profile carbon: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
