#!/usr/bin/env python3
"""Estimate profiled CPU+DRAM carbon when one grid interval covers a trial."""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from ecocontinuum.carbon import operational_carbon_grams  # noqa: E402
from ecocontinuum.sites import load_sites  # noqa: E402

INTERVALS = {"5_minutes": 300, "15_minutes": 900, "hourly": 3600}


def timestamp(value: Any) -> datetime:
    if not isinstance(value, str):
        raise ValueError("Missing timestamp")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("Timestamp has no timezone")
    return parsed.astimezone(timezone.utc)


def estimate_trial(profile: dict[str, Any], observations: list[dict[str, Any]], site: str, zone: str) -> dict[str, Any]:
    """Require one recorded, matching grid interval to fully cover the trial."""
    result: dict[str, Any] = {"worker": profile.get("worker_alias"), "repetition": profile.get("repetition"),
                              "site": site, "zone": zone, "status": "unavailable"}
    if profile.get("status") != "completed":
        result["reason"] = "profile did not complete"
        return result
    start, end = timestamp(profile.get("started_at_utc")), timestamp(profile.get("finished_at_utc"))
    if end <= start:
        raise ValueError("Profile has an invalid time window")
    eligible = []
    for obs in observations:
        if obs.get("site") != site or obs.get("zone") != zone or obs.get("emission_factor_type") != "direct" or obs.get("flow_traced") is not True:
            continue
        period = INTERVALS.get(obs.get("temporal_granularity"))
        if period is None:
            continue
        observed = timestamp(obs.get("observed_at"))
        value = obs.get("intensity_gco2e_per_kwh")
        if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value) or value < 0:
            continue
        if observed <= start and end <= observed + timedelta(seconds=period):
            eligible.append((timestamp(obs.get("retrieved_at")), obs))
    if not eligible:
        result["reason"] = "no matching grid observation covers the full profile window"
        return result
    _, selected = max(eligible, key=lambda pair: pair[0])
    energy = profile.get("energy")
    if not isinstance(energy, dict):
        raise ValueError("Completed profile is missing energy")
    package, dram = energy.get("cpu_package_joules"), energy.get("dram_joules")
    if any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or x < 0 for x in (package, dram)):
        raise ValueError("Completed profile has invalid energy")
    total = package + dram
    intensity = selected["intensity_gco2e_per_kwh"]
    result.update({"status": "estimated", "cpu_and_dram_joules": total,
                   "grid_intensity_gco2e_per_kwh": intensity,
                   "estimated_cpu_and_dram_carbon_gco2e": operational_carbon_grams(
                       energy_joules=total, carbon_intensity_g_per_kwh=intensity),
                   "grid_observed_at": selected["observed_at"], "grid_retrieved_at": selected["retrieved_at"],
                   "grid_updated_at": selected.get("updated_at"),
                   "grid_temporal_granularity": selected.get("temporal_granularity"),
                   "grid_is_estimated": selected.get("is_estimated"),
                   "estimation_method": selected.get("estimation_method")})
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_directory", type=Path)
    parser.add_argument("--observations", type=Path, required=True)
    parser.add_argument("--site-mapping", type=Path, default=ROOT / "config" / "site-mapping.json")
    parser.add_argument("--output", type=Path, help="Write a new JSON file; do not overwrite")
    args = parser.parse_args()
    try:
        files = sorted((args.run_directory / "raw").glob("*.json"))
        if not files:
            raise ValueError("No raw profile records found")
        profiles = [json.loads(path.read_text(encoding="utf-8")) for path in files]
        observations = [json.loads(line) for line in args.observations.read_text(encoding="utf-8").splitlines() if line.strip()]
        if any(not isinstance(x, dict) for x in profiles + observations):
            raise ValueError("Profile and observation records must be JSON objects")
        node_sites = {node: site for site in load_sites(args.site_mapping) for node in site.nodes}
        estimates = []
        for profile in profiles:
            worker = profile.get("worker_alias")
            if worker not in node_sites:
                raise ValueError(f"No site mapping for worker {worker}")
            site = node_sites[worker]
            estimates.append(estimate_trial(profile, observations, site.id, site.zone))
        output = json.dumps({
            "measurement_scope": "Estimated carbon for host CPU-package and DRAM energy only; includes idle and Docker startup. Excludes controller, GPU, network, and other facility energy.",
            "accounting": "direct, flow-traced regional grid intensity; each observation is applied only to a trial fully inside its recorded interval",
            "estimates": estimates,
        }, indent=2) + "\n"
        if args.output:
            with args.output.open("x", encoding="utf-8") as handle:
                handle.write(output)
        print(output, end="")
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"Could not estimate profile carbon: {error}", file=sys.stderr)
        return 1
    return 1 if any(x["status"] != "estimated" for x in estimates) else 0


if __name__ == "__main__":
    raise SystemExit(main())
