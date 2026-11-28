#!/usr/bin/env python3
"""Analyze a site-characterization run.

Reads a run directory produced by the site-characterization experiment and
reports, per site and case: service time, incremental worker energy above
idle, busy power above idle, and operational carbon per successful request.

Energy is top-level processor-package RAPL only. AMD nodes (NCAR) expose no
DRAM domain, so DRAM is excluded on every site to keep one comparable
boundary across vendors.

Usage:
  python3 scripts/analyze_site_characterization.py RUN_DIR [--intensity JSON]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib
import sys

JOULES_PER_KWH = 3.6e6


def load_intensities(path: pathlib.Path) -> dict[str, dict]:
    """Latest stored Electricity Maps observation per site."""
    latest: dict[str, dict] = {}
    if not path.exists():
        return latest
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        obs = json.loads(line)
        site = obs.get("site")
        if site is None:
            continue
        if site not in latest or obs["observed_at"] > latest[site]["observed_at"]:
            latest[site] = obs
    return latest


def analyze(run_dir: pathlib.Path, intensity_path: pathlib.Path) -> dict:
    summary = json.loads((run_dir / "analysis" / "summary.json").read_text())
    intensities = load_intensities(intensity_path)

    rows = []
    for site, site_data in summary["sites"].items():
        obs = intensities.get(site)
        intensity = obs["intensity_gco2e_per_kwh"] if obs else None
        for case_name, case in site_data["cases"].items():
            successes = case["successful"]
            mean_pipeline = case["pipeline_seconds"]["mean"]
            busy_seconds = successes * mean_pipeline
            incremental = case["worker_incremental_joules_above_idle"]
            joules_per_request = case["worker_incremental_joules_per_success"]
            rows.append(
                {
                    "site": site,
                    "case": case_name,
                    "pattern": case["pattern"],
                    "offered_rate_per_second": case["offered_rate_per_second"],
                    "requests": case["requests"],
                    "successful": successes,
                    "success_rate": case["success_rate"],
                    "p95_latency_seconds": case["latency_seconds"]["p95"],
                    "mean_pipeline_seconds": mean_pipeline,
                    "idle_watts": site_data["worker_idle_watts"],
                    "busy_watts_above_idle": incremental / busy_seconds if busy_seconds else None,
                    "joules_per_success_above_idle": joules_per_request,
                    "carbon_intensity_gco2e_per_kwh": intensity,
                    "mgco2e_per_success": (
                        joules_per_request / JOULES_PER_KWH * intensity * 1000.0
                        if intensity is not None
                        else None
                    ),
                    "carbon_intensity_observed_at": obs["observed_at"] if obs else None,
                }
            )
    return {
        "run_directory": run_dir.name,
        "measurement_scope": summary.get("measurement_scope"),
        "selected_workers": summary.get("selected_workers"),
        "rows": rows,
    }


def warn_alignment(rows: list[dict], run_dir: pathlib.Path) -> list[str]:
    """Flag carbon observations that are not aligned with the energy windows."""
    warnings: list[str] = []
    windows = sorted((run_dir / "raw").glob("*-window.json"))
    starts = []
    for window in windows:
        data = json.loads(window.read_text())
        if "started_unix_seconds" in data:
            starts.append(data["started_unix_seconds"])
    if not starts:
        return warnings
    window_start = dt.datetime.utcfromtimestamp(min(starts))
    for row in rows:
        stamp = row["carbon_intensity_observed_at"]
        if stamp is None:
            warnings.append(f"{row['site']}: no carbon observation stored")
            continue
        observed = dt.datetime.fromisoformat(stamp).replace(tzinfo=None)
        gap_hours = abs((window_start - observed).total_seconds()) / 3600.0
        if gap_hours > 1.0:
            warnings.append(
                f"{row['site']}: carbon observation is {gap_hours:.1f} h from the energy window"
            )
    return sorted(set(warnings))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=pathlib.Path)
    parser.add_argument(
        "--intensity",
        type=pathlib.Path,
        default=pathlib.Path("runs/site-mapping/private-carbon/observations.jsonl"),
    )
    parser.add_argument("--json-out", type=pathlib.Path)
    args = parser.parse_args()

    result = analyze(args.run_dir, args.intensity)
    rows = result["rows"]

    print(f"run: {result['run_directory']}")
    print(f"scope: {result['measurement_scope']}\n")
    header = (
        f"{'site':6s} {'case':28s} {'n':>3s} {'succ%':>6s} {'P95 s':>7s} "
        f"{'J/req':>7s} {'busyW':>7s} {'idleW':>7s} {'gCO2/kWh':>9s} {'mgCO2/req':>10s}"
    )
    print(header)
    print("-" * len(header))
    for row in sorted(rows, key=lambda r: (r["case"], r["mgco2e_per_success"] or 0)):
        print(
            f"{row['site']:6s} {row['case'][:28]:28s} {row['successful']:3d} "
            f"{row['success_rate'] * 100:6.1f} {row['p95_latency_seconds']:7.3f} "
            f"{row['joules_per_success_above_idle']:7.2f} "
            f"{row['busy_watts_above_idle']:7.1f} {row['idle_watts']:7.1f} "
            f"{row['carbon_intensity_gco2e_per_kwh'] or float('nan'):9.2f} "
            f"{row['mgco2e_per_success'] or float('nan'):10.3f}"
        )

    warnings = warn_alignment(rows, args.run_dir)
    if warnings:
        print("\nWARNINGS")
        for warning in warnings:
            print(f"  - {warning}")

    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
        print(f"\nwrote {args.json_out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
