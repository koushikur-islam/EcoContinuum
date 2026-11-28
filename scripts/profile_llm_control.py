#!/usr/bin/env python3
"""Measure a bounded local-LLM runtime-assurance workload on one controller.

The measurement combines host CPU/DRAM RAPL counters with sampled NVIDIA GPU
power. It is a controller-level measurement, not a model-only attribution.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import math
import subprocess
import threading
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


POWER_CAP = Path("/sys/devices/virtual/powercap")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def rapl_domains() -> list[dict]:
    domains = []
    for energy_path in sorted(POWER_CAP.glob("**/energy_uj")):
        name_path = energy_path.parent / "name"
        range_path = energy_path.parent / "max_energy_range_uj"
        if not name_path.exists() or not range_path.exists():
            continue
        domains.append(
            {
                "path": str(energy_path),
                "domain": name_path.read_text().strip(),
                "maximum_uj": float(range_path.read_text().strip()),
            }
        )
    return domains


def read_rapl(domains: list[dict]) -> dict[str, float]:
    return {item["path"]: float(Path(item["path"]).read_text().strip()) for item in domains}


def read_gpu_power() -> dict[str, float]:
    result = subprocess.run(
        [
            "nvidia-smi",
            "--query-gpu=uuid,power.draw",
            "--format=csv,noheader,nounits",
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    values = {}
    for line in result.stdout.splitlines():
        uuid, power = (part.strip() for part in line.split(",", 1))
        values[uuid] = float(power)
    return values


class EnergyMonitor:
    def __init__(self, interval_seconds: float) -> None:
        self.interval_seconds = interval_seconds
        self.domains = rapl_domains()
        self.samples: list[dict] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._collect, daemon=True)
        self._thread.start()
        while not self.samples:
            time.sleep(0.01)

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=max(10.0, 2 * self.interval_seconds))
        self._sample()

    def _sample(self) -> None:
        self.samples.append(
            {
                "monotonic_seconds": time.monotonic(),
                "observed_at_utc": utc_now(),
                "rapl_uj": read_rapl(self.domains),
                "gpu_power_watts": read_gpu_power(),
            }
        )

    def _collect(self) -> None:
        while not self._stop.is_set():
            self._sample()
            self._stop.wait(self.interval_seconds)

    def summarize(self) -> dict:
        rapl_joules = {item["path"]: 0.0 for item in self.domains}
        ranges = {item["path"]: item["maximum_uj"] for item in self.domains}
        gpu_joules: dict[str, float] = {}
        for previous, current in zip(self.samples, self.samples[1:]):
            elapsed = current["monotonic_seconds"] - previous["monotonic_seconds"]
            for path, current_uj in current["rapl_uj"].items():
                delta = current_uj - previous["rapl_uj"][path]
                if delta < 0:
                    delta += ranges[path]
                rapl_joules[path] += delta / 1_000_000.0
            for uuid, current_watts in current["gpu_power_watts"].items():
                previous_watts = previous["gpu_power_watts"].get(uuid, current_watts)
                gpu_joules[uuid] = gpu_joules.get(uuid, 0.0) + elapsed * (previous_watts + current_watts) / 2
        domain_names = {item["path"]: item["domain"] for item in self.domains}
        return {
            "elapsed_seconds": self.samples[-1]["monotonic_seconds"] - self.samples[0]["monotonic_seconds"],
            "rapl_joules": [
                {"path": path, "domain": domain_names[path], "joules": joules}
                for path, joules in sorted(rapl_joules.items())
            ],
            "gpu_joules_by_uuid": gpu_joules,
            "samples": self.samples,
        }


def node_state(index: int, observation: int) -> dict:
    overloaded = (index + observation) % 11 == 0
    return {
        "node_id": f"node-{index:04d}",
        "site": ("edge", "regional-cloud", "central-cloud")[index % 3],
        "cpu_capacity_cores": 32 + 16 * (index % 3),
        "cpu_utilization_before_percent": 52 + (index + observation) % 17,
        "cpu_utilization_violation_percent": 94 if overloaded else 58 + (index + observation) % 31,
        "memory_capacity_gib": 128 + 64 * (index % 3),
        "memory_utilization_percent": 48 + (index + observation) % 37,
        "replicas": 1 if overloaded else 2 + index % 3,
        "response_time_seconds": 2.8 if overloaded else 0.7 + (index % 9) / 10,
        "network_rtt_milliseconds": 4 + index % 43,
        "available_actions": ["keep", "scale", "change_cpu", "move_service"],
    }


def build_prompt(node_count: int, request_id: int) -> str:
    state = {
        "observation_sequence": request_id,
        "intent": {"metric": "response_time_seconds", "maximum": 1.0},
        "violation": {"service": f"video-{request_id % 8}", "observed": 2.8},
        "nodes": [node_state(index, request_id) for index in range(node_count)],
    }
    return (
        "You are the runtime assurance decision maker for a Kubernetes edge-cloud continuum. "
        "Use the monitored state to identify the root cause of this response-time violation and "
        "choose one feasible corrective action. Return only compact JSON with root_cause, action, "
        "target_node, replicas, and reason. Do not invent a node.\nSTATE:\n"
        + json.dumps(state, separators=(",", ":"))
    )


def ollama_generate(endpoint: str, model: str, prompt: str, keep_alive: str, output_tokens: int) -> dict:
    body = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "keep_alive": keep_alive,
        "format": "json",
        "options": {"temperature": 0, "num_predict": output_tokens, "seed": 42},
    }
    request = urllib.request.Request(
        endpoint,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    started = time.perf_counter()
    with urllib.request.urlopen(request, timeout=600) as response:
        result = json.loads(response.read().decode("utf-8"))
    result["client_latency_seconds"] = time.perf_counter() - started
    result.pop("context", None)
    return result


def unload(endpoint: str, model: str) -> None:
    ollama_generate(endpoint, model, "unload", "0", 1)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("unloaded-idle", "loaded-idle", "inference"), required=True)
    parser.add_argument("--model", default="qwen2.5:3b")
    parser.add_argument("--endpoint", default="http://127.0.0.1:11434/api/generate")
    parser.add_argument("--node-count", type=int, default=10)
    parser.add_argument("--requests", type=int, default=1)
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--duration-seconds", type=float, default=30)
    parser.add_argument("--sample-interval-seconds", type=float, default=0.5)
    parser.add_argument("--output-tokens", type=int, default=256)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error(f"output already exists: {args.output}")
    if min(args.node_count, args.requests, args.concurrency, args.output_tokens) < 1:
        parser.error("node count, requests, concurrency, and output tokens must be positive")
    if not math.isfinite(args.duration_seconds) or args.duration_seconds <= 0:
        parser.error("duration must be finite and positive")

    record: dict = {
        "schema_version": 1,
        "measurement_scope": "controller CPU-package and DRAM RAPL plus all NVIDIA GPU power",
        "mode": args.mode,
        "model": args.model,
        "node_count": args.node_count,
        "requests": args.requests,
        "concurrency": args.concurrency,
        "output_tokens": args.output_tokens,
        "started_at_utc": utc_now(),
    }
    results = []
    if args.mode == "unloaded-idle":
        unload(args.endpoint, args.model)
    else:
        # Preload outside the measurement window so warm and idle cases share
        # the same resident model state.
        ollama_generate(args.endpoint, args.model, "Return {}", "10m", 1)

    monitor = EnergyMonitor(args.sample_interval_seconds)
    monitor.start()
    try:
        if args.mode in {"unloaded-idle", "loaded-idle"}:
            time.sleep(args.duration_seconds)
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as executor:
                futures = [
                    executor.submit(
                        ollama_generate,
                        args.endpoint,
                        args.model,
                        build_prompt(args.node_count, index),
                        "10m",
                        args.output_tokens,
                    )
                    for index in range(args.requests)
                ]
                results = [future.result() for future in futures]
    finally:
        monitor.stop()
    record["finished_at_utc"] = utc_now()
    record["energy"] = monitor.summarize()
    record["inference"] = [
        {
            key: result.get(key)
            for key in (
                "client_latency_seconds",
                "total_duration",
                "load_duration",
                "prompt_eval_count",
                "prompt_eval_cached_count",
                "prompt_eval_duration",
                "eval_count",
                "eval_duration",
                "done_reason",
            )
        }
        for result in results
    ]
    args.output.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
