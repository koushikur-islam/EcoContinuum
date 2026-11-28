#!/usr/bin/env python3
"""Record NVIDIA GPU power samples as CSV; does not calculate energy."""

from __future__ import annotations

import argparse
import csv
import math
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--duration-seconds", type=float, required=True)
    parser.add_argument("--interval-seconds", type=float, default=1.0)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not all(math.isfinite(x) and x > 0 for x in (args.duration_seconds, args.interval_seconds)):
        parser.error("duration and interval must be finite and positive")

    start = time.monotonic()
    deadline = start + args.duration_seconds
    with args.output.open("x", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["sample_started_utc", "sample_finished_utc", "started_monotonic_ns",
                         "finished_monotonic_ns", "gpu_uuid", "power_watts"])
        while time.monotonic() < deadline:
            started_utc = datetime.now(timezone.utc).isoformat()
            started_ns = time.monotonic_ns()
            result = subprocess.run(
                ["nvidia-smi", "--query-gpu=uuid,power.draw", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, check=True, timeout=10,
            )
            finished_ns = time.monotonic_ns()
            finished_utc = datetime.now(timezone.utc).isoformat()
            for row in csv.reader(result.stdout.splitlines(), skipinitialspace=True):
                if len(row) != 2:
                    raise RuntimeError(f"Unexpected nvidia-smi output: {row!r}")
                writer.writerow([started_utc, finished_utc, started_ns, finished_ns, row[0], row[1]])
            handle.flush()
            remaining = deadline - time.monotonic()
            if remaining > 0:
                time.sleep(min(args.interval_seconds, remaining))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
