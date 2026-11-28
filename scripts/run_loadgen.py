#!/usr/bin/env python3
"""Drive a ramping request rate at the service and export the metrics the
controller reads.

Runs on the client VM, sends through the Envoy listener, and serves a
Prometheus endpoint on --metrics-port. Prometheus must scrape it; add to the
scrape config:

    - job_name: loadgen
      static_configs:
        - targets: ['<client-vm>:9095']

Offered rate ramps so the run crosses the region where a serial controller
saturates, rather than sitting on one side of it.

Example:

    python3 scripts/run_loadgen.py \\
        --url http://127.0.0.1:10000/process \\
        --service video-pipeline \\
        --ramp 0.5:60 --ramp 1:60 --ramp 2:60 --ramp 4:60 --ramp 8:60 \\
        --runs-dir runs --label ramp-1
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from ecocontinuum.loadgen import (  # noqa: E402
    LoadGenerator, Metrics, RampStage, linear_ramp,
)
from ecocontinuum.runstore import RunStore  # noqa: E402

# The work parameters the characterization drove the service with, from
# scripts/k3s/run_service_load_matrix.sh. The service defaults are far
# heavier (8 s clip, 48 frames, medium preset), which takes ~2.4 s per
# request instead of ~0.7 s. Sending anything else makes the profile store's
# serving capacity and energy per request inapplicable, because they were
# measured against this workload.
CHARACTERIZED_WORK = {
    "service_id": "video-pipeline",
    "clip_seconds": 3,
    "analysis_frames": 12,
    "preset": "veryfast",
}


def parse_stage(value: str) -> RampStage:
    if ":" not in value:
        raise argparse.ArgumentTypeError("expected RATE:SECONDS, e.g. 4:60")
    rate, _, seconds = value.partition(":")
    return RampStage(float(rate), float(seconds))


def serve_metrics(metrics: Metrics, port: int) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path.startswith("/metrics"):
                body = metrics.render().encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; version=0.0.4")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, *args) -> None:  # keep the run log readable
            return

    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", required=True, help="request URL, usually the Envoy listener")
    ap.add_argument("--service", required=True)
    ap.add_argument("--ramp", action="append", type=parse_stage, default=[],
                    metavar="RATE:SECONDS", help="repeatable ramp stage")
    ap.add_argument("--linear", nargs=4, type=float, default=None,
                    metavar=("START", "STOP", "STEPS", "SECONDS"),
                    help="generate an even ramp instead of listing stages")
    ap.add_argument("--timeout", type=float, default=30.0)
    ap.add_argument("--method", choices=("GET", "POST"), default="POST",
                    help="the video pipeline exposes POST /process")
    ap.add_argument("--body", default=json.dumps(CHARACTERIZED_WORK),
                    help="JSON request body; defaults to the work the "
                         "characterization measured")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--max-in-flight", type=int, default=256)
    ap.add_argument("--metrics-port", type=int, default=9095)
    ap.add_argument("--runs-dir", type=pathlib.Path, default=ROOT / "runs")
    ap.add_argument("--label", default="loadgen")
    args = ap.parse_args()

    if args.linear:
        start, stop, steps, seconds = args.linear
        stages = linear_ramp(start, stop, int(steps), seconds)
    elif args.ramp:
        stages = tuple(args.ramp)
    else:
        ap.error("give --ramp at least once, or --linear")

    metrics = Metrics(service=args.service)
    serve_metrics(metrics, args.metrics_port)

    store = RunStore.create(
        args.runs_dir,
        {
            "url": args.url, "service": args.service, "seed": args.seed,
            "body": args.body,
            "timeout_seconds": args.timeout,
            "stages": [{"rate": s.rate_per_second, "seconds": s.duration_seconds}
                       for s in stages],
            "metrics_port": args.metrics_port,
        },
        label=args.label,
    )
    total = sum(s.duration_seconds for s in stages)
    store.log(f"loadgen {store.run_id}: {len(stages)} stages, {total:.0f}s, "
              f"{stages[0].rate_per_second:g} to {stages[-1].rate_per_second:g} req/s")
    store.log(f"metrics on :{args.metrics_port}/metrics")
    store.log(f"work parameters: {args.body}")

    body = args.body.encode() if args.method == "POST" else None

    def send() -> tuple[float, bool]:
        request = urllib.request.Request(
            args.url, data=body, method=args.method,
            headers={"Content-Type": "application/json"} if body else {},
        )
        started = time.perf_counter()
        try:
            with urllib.request.urlopen(request, timeout=args.timeout) as response:
                response.read()
            return time.perf_counter() - started, True
        except (urllib.error.URLError, OSError):
            # Includes HTTP errors: a 503 from an overloaded pipeline is a
            # failed request, not a slow one.
            return time.perf_counter() - started, False

    generator = LoadGenerator(
        send=send, stages=stages, metrics=metrics,
        on_result=lambda row: store.append("requests", row),
        seed=args.seed, max_in_flight=args.max_in_flight,
    )
    try:
        summary = generator.run()
    except KeyboardInterrupt:
        generator.stop()
        summary = {"interrupted": True,
                   "offered": metrics.offered_total,
                   "completed": metrics.requests_total}
    store.finish(summary)
    store.log(f"summary: {json.dumps(summary, default=str)}")
    print(f"\nrun written to {store.directory}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
