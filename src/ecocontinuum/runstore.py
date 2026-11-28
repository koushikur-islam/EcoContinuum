"""Every run is written to its own timestamped directory, and nothing is dropped.

A run directory is append-only and self-describing. It holds the configuration
that produced it, the git revision and whether the tree was dirty, every
observation the detector made, every decision the controller took, the energy
windows, and the ledger. Failed, unresolved and stale recoveries are written
with the same weight as successes -- a technique that fails often must not
look cheap because its failures were not recorded.

Layout:

    runs/<timestamp>-<id>/
      manifest.json      configuration, git revision, environment
      observations.jsonl one line per detector tick
      decisions.jsonl    one line per recovery, including failures
      energy.jsonl       one line per measured energy window
      ledger.jsonl       the recovery ledger
      events.log         human-readable trace of the run
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import json
import pathlib
import platform
import subprocess
import sys
import uuid


def _git(root: pathlib.Path, *args: str) -> str | None:
    try:
        return subprocess.run(
            ["git", "-C", str(root), *args],
            check=True, capture_output=True, text=True, timeout=10,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


@dataclasses.dataclass
class RunStore:
    """Creates and writes one run directory."""

    directory: pathlib.Path
    run_id: str

    @classmethod
    def create(
        cls,
        runs_dir: pathlib.Path | str,
        config: dict,
        label: str = "",
        repo_root: pathlib.Path | None = None,
    ) -> "RunStore":
        runs_dir = pathlib.Path(runs_dir)
        now = dt.datetime.now(dt.timezone.utc)
        suffix = f"-{label}" if label else ""
        run_id = now.strftime("%Y%m%dT%H%M%SZ") + suffix + "-" + uuid.uuid4().hex[:6]
        directory = runs_dir / run_id
        directory.mkdir(parents=True, exist_ok=False)

        root = repo_root or pathlib.Path(__file__).resolve().parents[2]
        dirty = _git(root, "status", "--porcelain")
        manifest = {
            "run_id": run_id,
            "started_utc": now.isoformat(),
            "config": config,
            "git_revision": _git(root, "rev-parse", "HEAD"),
            # Recorded, not enforced: a result from a dirty tree is still a
            # result, but a reader has to be able to see that it was.
            "git_dirty": bool(dirty),
            "python": sys.version.split()[0],
            "platform": platform.platform(),
        }
        (directory / "manifest.json").write_text(
            json.dumps(manifest, indent=2, sort_keys=True, default=str) + "\n"
        )
        return cls(directory=directory, run_id=run_id)

    # -- appending -------------------------------------------------------
    def append(self, stream: str, record: dict) -> None:
        """Append one JSON record to a stream. Flushed immediately.

        Flushed per line so a run killed mid-experiment keeps everything up to
        the moment it died, rather than losing a buffer.
        """
        path = self.directory / f"{stream}.jsonl"
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, sort_keys=True, default=str) + "\n")
            handle.flush()

    def log(self, message: str) -> None:
        line = f"{dt.datetime.now(dt.timezone.utc).isoformat()}  {message}"
        with (self.directory / "events.log").open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
            handle.flush()
        print(line, flush=True)

    def finish(self, summary: dict) -> pathlib.Path:
        path = self.directory / "summary.json"
        payload = dict(summary)
        payload["ended_utc"] = dt.datetime.now(dt.timezone.utc).isoformat()
        path.write_text(json.dumps(payload, indent=2, sort_keys=True, default=str) + "\n")
        return path
