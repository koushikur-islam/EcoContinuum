#!/usr/bin/env python3
"""Run repeated, sequential FFmpeg energy profiles through configured SSH aliases."""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import shlex
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKER_SCRIPT = ROOT / "scripts" / "profile_ffmpeg_worker.py"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_config(path: Path) -> dict[str, object]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("Cannot read profile configuration") from error
    if not isinstance(data, dict):
        raise ValueError("Profile configuration must be an object")
    workers = data.get("workers")
    if not isinstance(workers, list) or not workers or any(
        not isinstance(w, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", w) for w in workers
    ) or len(workers) != len(set(workers)):
        raise ValueError("workers must be distinct SSH aliases")
    for field in ("video_seconds", "frames_per_second", "threads", "repetitions", "timeout_seconds"):
        if isinstance(data.get(field), bool) or not isinstance(data.get(field), int) or data[field] < 1:
            raise ValueError(f"{field} must be a positive integer")
    if isinstance(data.get("order_seed"), bool) or not isinstance(data.get("order_seed"), int):
        raise ValueError("order_seed must be an integer")
    if not isinstance(data.get("resolution"), str) or not re.fullmatch(r"[1-9]\d{1,4}x[1-9]\d{1,4}", data["resolution"]):
        raise ValueError("resolution must look like 1280x720")
    if not isinstance(data.get("image"), str) or not data["image"]:
        raise ValueError("image must be a nonempty string")
    if not isinstance(data.get("expected_image_id"), str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", data["expected_image_id"]):
        raise ValueError("expected_image_id must be a sha256 image ID")
    if data.get("encoder") != "libx264" or data.get("preset") not in (
        "ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow"
    ):
        raise ValueError("Only the specified libx264 presets are supported")
    return data


def run_profile(config: dict[str, object], worker: str, worker_source: bytes) -> subprocess.CompletedProcess[bytes]:
    remote_args = [
        "python3", "-", "--image", str(config["image"]), "--expected-image-id", str(config["expected_image_id"]),
        "--video-seconds", str(config["video_seconds"]), "--resolution", str(config["resolution"]),
        "--frames-per-second", str(config["frames_per_second"]), "--threads", str(config["threads"]),
        "--preset", str(config["preset"]), "--timeout-seconds", str(config["timeout_seconds"]),
    ]
    ssh = ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=10",
           "--", worker, shlex.join(remote_args)]
    return subprocess.run(ssh, input=worker_source, capture_output=True, timeout=int(config["timeout_seconds"]) + 40)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    try:
        config = load_config(args.config)
        worker_source = WORKER_SCRIPT.read_bytes()
        init = subprocess.run([sys.executable, str(ROOT / "scripts" / "init_run.py"), "--config", str(args.config)],
                              capture_output=True, text=True, check=True)
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print(f"Cannot prepare profile: {error}", file=sys.stderr)
        return 1

    run_dir = Path(init.stdout.strip())
    (run_dir / "inputs" / "profile_ffmpeg_worker.py").write_bytes(worker_source)
    metadata_path = run_dir / "metadata.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    metadata.update({"status": "running", "started_at_utc": utc_now(),
                     "worker_script_sha256": hashlib.sha256(worker_source).hexdigest()})
    metadata_path.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    print(f"Run directory: {run_dir}", flush=True)
    failed = 0
    attempts = 0
    rng = random.Random(config["order_seed"])
    try:
        for repetition in range(1, int(config["repetitions"]) + 1):
            order = list(config["workers"])
            rng.shuffle(order)
            for worker in order:
                attempts += 1
                stem = f"{worker}-r{repetition}"
                print(f"Profiling {worker}, repetition {repetition}...", flush=True)
                result: dict[str, object] = {"worker_alias": worker, "repetition": repetition, "status": "failed"}
                try:
                    completed = run_profile(config, worker, worker_source)
                    stdout = completed.stdout.decode("utf-8", errors="replace")
                    stderr = completed.stderr.decode("utf-8", errors="replace")
                    (run_dir / "logs" / f"{stem}.ssh.stdout.log").write_text(stdout, encoding="utf-8")
                    (run_dir / "logs" / f"{stem}.ssh.stderr.log").write_text(stderr, encoding="utf-8")
                    remote = json.loads(stdout)
                    if not isinstance(remote, dict):
                        raise ValueError("Remote result was not a JSON object")
                    result.update(remote)
                    if completed.returncode != 0 or remote.get("status") != "completed":
                        result["status"] = "failed"
                        result.setdefault("error", f"SSH exited with code {completed.returncode}")
                except (OSError, subprocess.TimeoutExpired, ValueError, json.JSONDecodeError) as error:
                    result["error"] = str(error)
                if result["status"] != "completed":
                    failed += 1
                (run_dir / "raw" / f"{stem}.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
                print(f"{stem}: {result['status']}", flush=True)
    except KeyboardInterrupt:
        metadata["status"] = "interrupted"
        raise
    except Exception:
        metadata["status"] = "failed"
        raise
    finally:
        if metadata["status"] == "running":
            metadata["status"] = "completed" if failed == 0 else "completed_with_failures"
        metadata.update({"finished_at_utc": utc_now(), "attempts": attempts, "failed_attempts": failed})
        metadata_path.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
