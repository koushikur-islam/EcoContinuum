#!/usr/bin/env python3
"""Run a small, measured EcoContinuum checkpoint-boundary trial.

This runner is deliberately narrow.  It exercises the real control path on the
controller and workers; it is not a full experimental framework.  Energy
profiles and carbon-intensity values are supplied explicitly so every early
result records whether it used a controlled replay or an observed trace.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


ROOT = Path("/home/cc/EcoContinuum")
WORKER_SCRIPT = ROOT / "scripts" / "run_video_segment.sh"
LLM_SCRIPT = ROOT / "scripts" / "run_llm_episode.sh"


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_json_output(completed: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    for line in reversed(completed.stdout.splitlines()):
        try:
            return json.loads(line)
        except json.JSONDecodeError:
            continue
    raise RuntimeError(f"Expected JSON output, received:\n{completed.stdout}\n{completed.stderr}")


def run(command: list[str], *, timeout: int = 300) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, text=True, capture_output=True, check=True, timeout=timeout)


def carbon_g(energy_joules: float, intensity_g_per_kwh: float) -> float:
    return energy_joules / 3_600_000 * intensity_g_per_kwh


def worker_command(args: argparse.Namespace, site: str, index: int, checkpoint: str | None) -> list[str]:
    host = args.cloud_host if site == "cloud" else args.edge_host
    command = [
        "ssh", host, "sudo", "bash", str(WORKER_SCRIPT),
        "--site", site,
        "--job-id", args.job_id,
        "--segment-index", str(index),
        "--duration-seconds", str(args.duration_seconds),
        "--resolution", args.resolution,
        "--threads", str(args.threads),
        "--preset", args.preset,
    ]
    if checkpoint:
        command.extend(["--checkpoint", checkpoint])
    return command


def transfer_checkpoint(args: argparse.Namespace, source: str, target: str, checkpoint_path: str, index: int) -> dict[str, Any]:
    """Copy the application manifest through the controller and record real bytes/time.

    The synthetic input is deliberately pre-staged at both workers.  Therefore
    this transfer measures control/checkpoint handling only, not a full media
    dataset movement experiment.
    """
    source_host = args.cloud_host if source == "cloud" else args.edge_host
    target_host = args.cloud_host if target == "cloud" else args.edge_host
    with tempfile.TemporaryDirectory(prefix="ecocontinuum-checkpoint-") as directory:
        local_path = Path(directory) / f"checkpoint-{index}.json"
        target_path = f"/tmp/ecocontinuum-{args.job_id}-checkpoint-{index}.json"
        started = time.monotonic()
        run(["scp", f"{source_host}:{checkpoint_path}", str(local_path)])
        run(["scp", str(local_path), f"{target_host}:{target_path}"])
        elapsed_ms = int((time.monotonic() - started) * 1000)
        return {
            "source_site": source,
            "target_site": target,
            "checkpoint_bytes": local_path.stat().st_size,
            "transfer_duration_ms": elapsed_ms,
            "target_checkpoint_path": target_path,
            "pre_staged_input": True,
        }


def run_llm(args: argparse.Namespace, state: dict[str, Any]) -> dict[str, Any]:
    completed = run(
        [
            "sudo", "bash", str(LLM_SCRIPT),
            "--model", args.model,
            "--timeout-seconds", str(args.llm_timeout_seconds),
            "--state-json", json.dumps(state, separators=(",", ":")),
        ],
        timeout=args.llm_timeout_seconds + 30,
    )
    return parse_json_output(completed)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--job-id", default=f"feasibility-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}")
    parser.add_argument("--segments", type=int, default=3)
    parser.add_argument("--start-site", choices=("cloud", "edge"), default="cloud")
    parser.add_argument("--duration-seconds", type=int, default=120)
    parser.add_argument("--resolution", default="1920x1080")
    parser.add_argument("--threads", type=int, default=12)
    parser.add_argument("--preset", default="slow")
    parser.add_argument("--cloud-host", default="eco-cloud-worker")
    parser.add_argument("--edge-host", default="eco-edge-worker")
    parser.add_argument("--cloud-energy-j", type=float, required=True)
    parser.add_argument("--edge-energy-j", type=float, required=True)
    parser.add_argument("--cloud-carbon-g-per-kwh", type=float, required=True)
    parser.add_argument("--edge-carbon-g-per-kwh", type=float, required=True)
    parser.add_argument("--controller-carbon-g-per-kwh", type=float, required=True)
    parser.add_argument("--llm-min-energy-j", type=float, required=True)
    parser.add_argument("--handoff-carbon-g", type=float, default=0.0)
    parser.add_argument("--carbon-input", choices=("controlled-replay", "observed-trace"), required=True)
    parser.add_argument("--model", default="qwen2.5:7b-instruct")
    parser.add_argument("--llm-timeout-seconds", type=int, default=60)
    parser.add_argument("--output-root", default="/home/cc/ecocontinuum-results")
    args = parser.parse_args()

    if args.segments < 1:
        parser.error("--segments must be positive")
    for value in (args.cloud_energy_j, args.edge_energy_j, args.llm_min_energy_j):
        if value <= 0:
            parser.error("profiled energy values must be positive")

    profiles = {"cloud": args.cloud_energy_j, "edge": args.edge_energy_j}
    intensities = {"cloud": args.cloud_carbon_g_per_kwh, "edge": args.edge_carbon_g_per_kwh}
    output_dir = Path(args.output_root) / args.job_id
    output_dir.mkdir(parents=True, exist_ok=True)

    result: dict[str, Any] = {
        "job_id": args.job_id,
        "started_at_utc": now(),
        "purpose": "initial measured EcoContinuum control-path feasibility trial",
        "carbon_input": args.carbon_input,
        "important_limitations": [
            "The synthetic video input is pre-staged at both workers.",
            "Checkpoint transfer is a measured manifest/control transfer; it is not a full media-data migration result.",
            "handoff_carbon_g is an explicit input because handoff energy is not yet profiled separately in this initial trial.",
        ],
        "profiles": {"segment_rapl_joules": profiles, "llm_min_rapl_joules": args.llm_min_energy_j},
        "carbon_intensity_g_per_kwh": {**intensities, "controller": args.controller_carbon_g_per_kwh},
        "events": [],
    }

    current = args.start_site
    checkpoint: str | None = None
    controller_carbon_g = 0.0
    worker_carbon_g = 0.0
    total_transfer_bytes = 0

    for index in range(args.segments):
        if index > 0:
            alternative = "edge" if current == "cloud" else "cloud"
            remaining = args.segments - index
            stay_g = remaining * carbon_g(profiles[current], intensities[current])
            alternative_g = remaining * carbon_g(profiles[alternative], intensities[alternative]) + args.handoff_carbon_g
            maximum_saving_g = stay_g - alternative_g
            llm_floor_g = carbon_g(args.llm_min_energy_j, args.controller_carbon_g_per_kwh)
            admit_llm = maximum_saving_g > llm_floor_g
            decision_event: dict[str, Any] = {
                "event": "checkpoint_decision",
                "at_segment_boundary": index,
                "current_site": current,
                "remaining_segments": remaining,
                "predicted_stay_carbon_g": stay_g,
                "optimistic_alternative_carbon_g": alternative_g,
                "maximum_credible_saving_g": maximum_saving_g,
                "llm_payback_floor_g": llm_floor_g,
                "llm_admitted": admit_llm,
            }
            selected = current
            if admit_llm:
                state = {
                    "allowed_actions": ["stay", "cloud", "edge"],
                    "current_site": current,
                    "remaining_segments": remaining,
                    "sites": {
                        site: {
                            "predicted_segment_energy_j": profiles[site],
                            "carbon_intensity_g_per_kwh": intensities[site],
                            "feasible": True,
                        }
                        for site in ("cloud", "edge")
                    },
                    "deadline_slack_seconds": None,
                    "note": "Use the supplied state only. A site switch adds an explicit checkpoint handoff.",
                }
                llm = run_llm(args, state)
                action = llm["decision"]["action"]
                selected = current if action == "stay" else action
                selected_g = (
                    stay_g
                    if selected == current
                    else remaining * carbon_g(profiles[selected], intensities[selected]) + args.handoff_carbon_g
                )
                validator_accepted = selected == current or selected_g < stay_g
                if not validator_accepted:
                    selected = current
                actual_llm_carbon_g = carbon_g(llm["total_rapl_joules"], args.controller_carbon_g_per_kwh)
                controller_carbon_g += actual_llm_carbon_g
                decision_event.update({
                    "llm_result": llm,
                    "llm_actual_carbon_g": actual_llm_carbon_g,
                    "validator_accepted": validator_accepted,
                    "selected_plan_predicted_carbon_g": selected_g,
                    "selected_site": selected,
                })
            else:
                decision_event["selected_site"] = current

            if selected != current:
                if not checkpoint:
                    raise RuntimeError("A selected handoff has no source checkpoint")
                handoff = transfer_checkpoint(args, current, selected, checkpoint, index)
                checkpoint = handoff["target_checkpoint_path"]
                total_transfer_bytes += handoff["checkpoint_bytes"]
                decision_event["handoff"] = handoff
            result["events"].append(decision_event)
            current = selected

        worker = parse_json_output(run(worker_command(args, current, index, checkpoint), timeout=args.duration_seconds * 3 + 180))
        worker["event"] = "segment_execution"
        worker["operational_carbon_g_using_input_trace"] = carbon_g(worker["total_rapl_joules"], intensities[current])
        worker_carbon_g += worker["operational_carbon_g_using_input_trace"]
        result["events"].append(worker)
        checkpoint = worker["checkpoint_path"]

    result["finished_at_utc"] = now()
    result["summary"] = {
        "worker_execution_carbon_g": worker_carbon_g,
        "controller_llm_carbon_g": controller_carbon_g,
        "handoff_carbon_g_input": args.handoff_carbon_g,
        "network_carbon_not_estimated_g": None,
        "partial_total_carbon_g": worker_carbon_g + controller_carbon_g + args.handoff_carbon_g,
        "transferred_checkpoint_bytes": total_transfer_bytes,
        "llm_calls": sum(1 for event in result["events"] if event.get("event") == "checkpoint_decision" and event["llm_admitted"]),
        "handoffs": sum(1 for event in result["events"] if event.get("event") == "checkpoint_decision" and "handoff" in event),
        "final_site": current,
    }
    path = output_dir / "controller-trial.json"
    path.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"result_path": str(path), **result["summary"]}, sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, RuntimeError) as error:
        print(f"EcoContinuum trial failed: {error}", file=sys.stderr)
        raise SystemExit(1)
