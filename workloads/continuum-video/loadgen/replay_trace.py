#!/usr/bin/env python3
"""Replay an EcoContinuum JSONL arrival trace against a workload endpoint."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path


def send(endpoint: str, event: dict, timeout: float, work: dict) -> dict:
    started_wall = time.time()
    started = time.perf_counter()
    payload = {**event, **work}
    request = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    status = 0
    error = None
    response_body = None
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = response.status
            response_body = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        error = str(exc)
    return {
        "type": "result",
        "request_id": event["request_id"],
        "service_id": event["service_id"],
        "scheduled_offset_seconds": event["offset_seconds"],
        "started_unix_seconds": started_wall,
        "latency_seconds": time.perf_counter() - started,
        "http_status": status,
        "ok": 200 <= status < 300,
        "error": error,
        "pipeline_seconds": response_body.get("pipeline_seconds") if isinstance(response_body, dict) else None,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace", type=Path, required=True)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--max-inflight", type=int, default=64)
    parser.add_argument("--timeout-seconds", type=float, default=180)
    parser.add_argument("--clip-seconds", type=int, default=8)
    parser.add_argument("--analysis-frames", type=int, default=48)
    parser.add_argument("--preset", choices=("veryfast", "medium", "slow"), default="medium")
    args = parser.parse_args()

    if args.output.exists():
        parser.error(f"output already exists: {args.output}")
    lines = [json.loads(line) for line in args.trace.read_text(encoding="utf-8").splitlines()]
    metadata = next(item for item in lines if item.get("type") == "metadata")
    arrivals = [item for item in lines if item.get("type") == "arrival"]
    work = {"clip_seconds": args.clip_seconds, "analysis_frames": args.analysis_frames, "preset": args.preset}
    lock = threading.Lock()
    experiment_start = time.monotonic()

    def record(future: concurrent.futures.Future) -> None:
        result = future.result()
        with lock, args.output.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(result, sort_keys=True) + "\n")

    header = {
        "type": "metadata", "source_trace": str(args.trace), "endpoint": args.endpoint,
        "work": work, "trace_metadata": metadata, "started_unix_seconds": time.time(),
    }
    args.output.write_text(json.dumps(header, sort_keys=True) + "\n", encoding="utf-8")
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.max_inflight) as executor:
        futures = []
        for event in arrivals:
            delay = experiment_start + event["offset_seconds"] - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            future = executor.submit(send, args.endpoint, event, args.timeout_seconds, work)
            future.add_done_callback(record)
            futures.append(future)
        concurrent.futures.wait(futures)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
