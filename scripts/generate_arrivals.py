#!/usr/bin/env python3
"""Create a synthetic arrival trace without connecting to a testbed."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ecocontinuum.arrivals import ArrivalConfig, generate_arrivals  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pattern", choices=("poisson", "bursty", "gaussian"), required=True)
    parser.add_argument("--duration-seconds", type=float, required=True)
    parser.add_argument("--mean-rate", type=float, required=True, help="Expected average arrivals per second")
    parser.add_argument("--services", type=int, default=1, help="Number of logical services")
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--peak-multiplier", type=float, default=4.0)
    parser.add_argument("--burst-period-seconds", type=float, default=60.0)
    parser.add_argument("--burst-width-seconds", type=float, default=10.0)
    parser.add_argument("--gaussian-sigma-fraction", type=float, default=1.0 / 6.0)
    parser.add_argument("--output", type=Path, required=True, help="New JSONL trace file")
    args = parser.parse_args()

    try:
        config = ArrivalConfig(
            pattern=args.pattern,
            duration_seconds=args.duration_seconds,
            mean_rate_per_second=args.mean_rate,
            service_count=args.services,
            seed=args.seed,
            peak_multiplier=args.peak_multiplier,
            burst_period_seconds=args.burst_period_seconds,
            burst_width_seconds=args.burst_width_seconds,
            gaussian_sigma_fraction=args.gaussian_sigma_fraction,
        )
    except ValueError as error:
        parser.error(str(error))

    count = 0
    try:
        with args.output.open("x", encoding="utf-8") as handle:
            handle.write(json.dumps(config.metadata(), sort_keys=True) + "\n")
            for arrival in generate_arrivals(config):
                handle.write(json.dumps(arrival, sort_keys=True) + "\n")
                count += 1
    except FileExistsError:
        parser.error(f"output already exists: {args.output}")
    except OSError as error:
        parser.error(f"cannot write output: {error}")

    print(json.dumps({"trace_file": str(args.output), "arrival_count": count, "trace_source": "synthetic"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
