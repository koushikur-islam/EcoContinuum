#!/usr/bin/env python3
"""Run a synthetic FFmpeg workload inside a whole-host RAPL observation window.

Designed to run over SSH as `python3 -`; stdout is one JSON record. The RAPL
values cover both CPU packages and available DRAM, not the container alone.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import socket
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_perf_csv(text: str) -> dict[str, float]:
    """Read the two aggregated, system-wide energy events from perf's CSV."""
    wanted = {"power/energy-pkg/": "cpu_package_joules", "power/energy-ram/": "dram_joules"}
    result: dict[str, float] = {}
    for line in text.splitlines():
        columns = line.split(";")
        if len(columns) < 3 or columns[2].strip() not in wanted:
            continue
        event = columns[2].strip()
        if wanted[event] in result:
            raise ValueError(f"Duplicate perf event: {event}")
        if columns[1].strip().lower() != "joules":
            raise ValueError(f"Unexpected units for perf event: {event}")
        try:
            number = float(columns[0].strip())
        except ValueError as exc:
            raise ValueError(f"Unavailable perf event: {event}") from exc
        if not math.isfinite(number) or number < 0:
            raise ValueError(f"Invalid energy for perf event: {event}")
        result[wanted[event]] = number
    if len(result) != len(wanted):
        raise ValueError("One or more requested RAPL energy events are missing")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--expected-image-id", required=True)
    parser.add_argument("--video-seconds", required=True, type=int)
    parser.add_argument("--resolution", required=True)
    parser.add_argument("--frames-per-second", required=True, type=int)
    parser.add_argument("--threads", required=True, type=int)
    parser.add_argument("--preset", required=True)
    parser.add_argument("--timeout-seconds", required=True, type=int)
    args = parser.parse_args()
    if any(n < 1 for n in (args.video_seconds, args.frames_per_second, args.threads, args.timeout_seconds)):
        parser.error("duration, frame rate, threads, and timeout must be positive")
    if not re.fullmatch(r"[1-9]\d{1,4}x[1-9]\d{1,4}", args.resolution):
        parser.error("resolution must look like 1280x720")
    if args.preset not in ("ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow"):
        parser.error("unsupported x264 preset")

    record: dict[str, object] = {
        "schema_version": 1, "host": socket.gethostname(), "status": "failed",
        "measurement_scope": "system-wide CPU-package and DRAM RAPL; includes idle and Docker startup",
        "workload": "synthetic FFmpeg testsrc2; null output", "image": args.image,
        "expected_image_id": args.expected_image_id, "started_at_utc": None,
        "finished_at_utc": None, "elapsed_seconds": None,
    }
    container_name = f"eco-profile-{uuid.uuid4().hex[:12]}"
    try:
        image = subprocess.run(
            ["sudo", "-n", "docker", "image", "inspect", args.image, "--format", "{{.Id}}"],
            capture_output=True, text=True, timeout=20, check=True,
        ).stdout.strip()
        record["image_id"] = image
        if image != args.expected_image_id:
            raise RuntimeError("Worker image ID differs from the expected image")
        ffmpeg = [
            "docker", "run", "--rm", "--pull=never", "--name", container_name, args.image,
            "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
            f"testsrc2=size={args.resolution}:rate={args.frames_per_second}",
            "-t", str(args.video_seconds), "-c:v", "libx264", "-preset", args.preset,
            "-threads", str(args.threads), "-f", "null", "-",
        ]
        command = ["sudo", "-n", "env", "LC_ALL=C", "perf", "stat", "-a", "-x", ";",
                   "-e", "power/energy-pkg/,power/energy-ram/", "--", *ffmpeg]
        record["command"] = command
        record["container_name"] = container_name
        record["started_at_utc"] = utc_now()
        start = time.monotonic()
        try:
            completed = subprocess.run(command, capture_output=True, text=True, timeout=args.timeout_seconds)
        finally:
            record["elapsed_seconds"] = time.monotonic() - start
            record["finished_at_utc"] = utc_now()
        record["returncode"] = completed.returncode
        record["stdout"] = completed.stdout
        record["perf_and_workload_stderr"] = completed.stderr
        if completed.returncode != 0:
            raise RuntimeError(f"perf or workload exited with code {completed.returncode}")
        record["energy"] = parse_perf_csv(completed.stderr)
        record["status"] = "completed"
    except subprocess.TimeoutExpired as error:
        record["error"] = f"Process timed out after {error.timeout} seconds"
        record["timeout_stdout"] = (error.stdout or b"").decode(errors="replace") if isinstance(error.stdout, bytes) else error.stdout
        record["timeout_stderr"] = (error.stderr or b"").decode(errors="replace") if isinstance(error.stderr, bytes) else error.stderr
        # Remove only this trial's uniquely named container if it survived timeout.
        try:
            cleanup = subprocess.run(["sudo", "-n", "docker", "rm", "-f", container_name], capture_output=True, text=True, timeout=20)
            record["timeout_cleanup_returncode"] = cleanup.returncode
            record["timeout_cleanup_stderr"] = cleanup.stderr
        except (OSError, subprocess.TimeoutExpired) as cleanup_error:
            record["timeout_cleanup_error"] = str(cleanup_error)
    except subprocess.CalledProcessError as error:
        record["error"] = str(error)
        record["preflight_stderr"] = error.stderr
    except (OSError, RuntimeError, ValueError) as error:
        record["error"] = str(error)
    print(json.dumps(record, sort_keys=True))
    return 0 if record["status"] == "completed" else 1


if __name__ == "__main__":
    sys.exit(main())
