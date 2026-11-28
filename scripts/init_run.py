#!/usr/bin/env python3
"""Initialize an experiment record; does not launch or monitor experiments."""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def git_output(*args: str) -> str | None:
    try:
        return subprocess.run(
            ["git", "-C", str(ROOT), *args], check=True, capture_output=True, text=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path, help="Non-secret JSON configuration")
    parser.add_argument("--runs-dir", type=Path, default=ROOT / "runs")
    args = parser.parse_args()
    try:
        config = args.config.read_bytes()
        if not isinstance(json.loads(config), dict):
            raise ValueError("configuration must be a JSON object")
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
        parser.error(f"invalid configuration: {error}")

    revision = git_output("rev-parse", "HEAD")
    status = git_output("status", "--porcelain", "--untracked-files=normal")
    now = datetime.now(timezone.utc)
    run_id = now.strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    run_dir = args.runs_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    for name in ("inputs", "raw", "logs", "analysis"):
        (run_dir / name).mkdir()
    (run_dir / "config.json").write_bytes(config)
    metadata = {
        "schema_version": 1,
        "run_id": run_id,
        "created_at_utc": now.isoformat(),
        "status": "prepared",
        "git_revision": revision,
        "git_dirty": None if status is None else bool(status),
        "config_sha256": hashlib.sha256(config).hexdigest(),
        "python_version": platform.python_version(),
        "platform": platform.platform(),
    }
    (run_dir / "metadata.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    print(run_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
