#!/usr/bin/env python3
"""Capture the telemetry one violation needs, as a ViolationState record.

Queries Prometheus for the fields listed in the Finding 2 pre-registration and
writes one JSON record per violation. Every record is written, including ones
with missing fields; the matcher reports those as uncovered rather than
guessing, so gaps stay visible.

Usage:
  python3 scripts/collect_violation_state.py \
      --prometheus http://localhost:9090 \
      --service video-pipeline \
      --threshold 1.0 \
      --window 30 \
      --profiles config/worker-profile.example.json \
      --out runs/<run>/violations/<id>.json
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib
import sys
import urllib.parse
import urllib.request

TIMEOUT_SECONDS = 15


def query(base: str, expr: str) -> list[dict]:
    url = f"{base.rstrip('/')}/api/v1/query?" + urllib.parse.urlencode({"query": expr})
    with urllib.request.urlopen(url, timeout=TIMEOUT_SECONDS) as response:
        payload = json.loads(response.read())
    if payload.get("status") != "success":
        raise RuntimeError(f"Prometheus rejected query: {expr}")
    return payload["data"]["result"]


def scalar(base: str, expr: str) -> float | None:
    """Single value, or None when the series is absent. None means 'not
    observed' and must not be coerced to zero."""
    try:
        result = query(base, expr)
    except Exception as exc:  # noqa: BLE001 - record and continue
        print(f"  warn: {expr} failed: {exc}", file=sys.stderr)
        return None
    if not result:
        return None
    return float(result[0]["value"][1])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prometheus", required=True)
    parser.add_argument("--service", required=True)
    parser.add_argument("--threshold", type=float, required=True, help="intent, seconds")
    parser.add_argument("--window", type=int, default=30, help="detection window, seconds")
    parser.add_argument("--profiles", type=pathlib.Path, required=True)
    parser.add_argument("--ground-truth", default=None, help="injected cause, for scoring")
    parser.add_argument("--injection-id", default=None)
    parser.add_argument("--out", type=pathlib.Path, required=True)
    args = parser.parse_args()

    base, svc, win = args.prometheus, args.service, args.window
    profiles = json.loads(args.profiles.read_text())

    observed_p95 = scalar(
        base,
        f'histogram_quantile(0.95, sum(rate(ecocontinuum_request_duration_seconds_bucket'
        f'{{service="{svc}"}}[{win}s])) by (le))',
    )
    request_rate = scalar(
        base, f'sum(rate(ecocontinuum_requests_total{{service="{svc}"}}[{win}s]))'
    )

    replicas = []
    try:
        cpu_use = query(
            base,
            f'sum(rate(container_cpu_usage_seconds_total{{pod=~"{svc}.*",container!=""}}[{win}s])) by (pod, node)',
        )
        cpu_limit = {
            (r["metric"].get("pod")): float(r["value"][1])
            for r in query(
                base,
                f'sum(kube_pod_container_resource_limits{{resource="cpu",pod=~"{svc}.*"}}) by (pod)',
            )
        }
        ready = {
            (r["metric"].get("pod")): float(r["value"][1])
            for r in query(base, f'kube_pod_status_ready{{condition="true",pod=~"{svc}.*"}}')
        }
        for row in cpu_use:
            pod = row["metric"].get("pod")
            node = row["metric"].get("node")
            used = float(row["value"][1])
            limit = cpu_limit.get(pod)
            replicas.append(
                {
                    "pod": pod,
                    "worker": node,
                    "cpu_config": profiles.get("cpu_config_by_pod", {}).get(pod, "default"),
                    "cpu_utilization_ratio": (used / limit) if limit else None,
                    "ready": bool(ready.get(pod, 1.0)),
                }
            )
    except Exception as exc:  # noqa: BLE001
        print(f"  warn: replica telemetry unavailable: {exc}", file=sys.stderr)

    workers = []
    try:
        for row in query(base, 'kube_node_status_condition{condition="Ready",status="true"}'):
            name = row["metric"].get("node")
            workers.append(
                {
                    "name": name,
                    "available": float(row["value"][1]) == 1.0,
                    "free_cpu_millicores": scalar(
                        base,
                        f'(kube_node_status_allocatable{{resource="cpu",node="{name}"}} '
                        f'- ignoring(resource) sum(kube_pod_container_resource_requests'
                        f'{{resource="cpu",node="{name}"}})) * 1000',
                    ),
                    "free_memory_mib": scalar(
                        base,
                        f'(kube_node_status_allocatable{{resource="memory",node="{name}"}} '
                        f'- ignoring(resource) sum(kube_pod_container_resource_requests'
                        f'{{resource="memory",node="{name}"}})) / 1048576',
                    ),
                }
            )
    except Exception as exc:  # noqa: BLE001
        print(f"  warn: worker telemetry unavailable: {exc}", file=sys.stderr)

    record = {
        "schema_version": 1,
        "captured_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "injection_id": args.injection_id,
        "ground_truth_cause": args.ground_truth,
        "service_id": svc,
        "threshold_seconds": args.threshold,
        "detection_window_seconds": win,
        "observed_p95_seconds": observed_p95,
        "request_rate": request_rate,
        "replicas": replicas,
        "workers": workers,
        "serving_capacity": profiles.get("serving_capacity", {}),
        "cpu_request_millicores": profiles.get("cpu_request_millicores", {}),
        "memory_request_mib": profiles.get("memory_request_mib", {}),
        "missing_fields": [
            name
            for name, value in [
                ("observed_p95_seconds", observed_p95),
                ("request_rate", request_rate),
                ("replicas", replicas or None),
                ("workers", workers or None),
            ]
            if value is None
        ],
    }

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
    status = "complete" if not record["missing_fields"] else f"missing {record['missing_fields']}"
    print(f"wrote {args.out}  ({status})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
