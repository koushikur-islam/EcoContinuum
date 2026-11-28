#!/usr/bin/env python3
"""Collect one regional Electricity Maps observation per configured site."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from ecocontinuum.electricitymaps import CarbonDataError, fetch_latest  # noqa: E402
from ecocontinuum.sites import load_sites  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "config" / "site-mapping.json")
    parser.add_argument("--include-planned", action="store_true", help="Also fetch regions with no active workers")
    parser.add_argument("--emission-factor", choices=("direct", "lifecycle"), default="direct")
    parser.add_argument("--max-age-seconds", type=float, default=7200)
    parser.add_argument("--output", type=Path, help="Append successful observations as JSONL")
    args = parser.parse_args()
    try:
        sites = load_sites(args.config)
    except ValueError as error:
        print(f"Invalid site mapping: {error}", file=sys.stderr)
        return 1
    api_key = os.environ.get("ELECTRICITY_MAPS_API_KEY", "")
    if not api_key.strip():
        print("Set ELECTRICITY_MAPS_API_KEY before making an API request", file=sys.stderr)
        return 1
    selected = [site for site in sites if site.status == "active" or args.include_planned]
    if not selected:
        print("No sites selected", file=sys.stderr)
        return 1

    failed = False
    for site in selected:
        try:
            observation = fetch_latest(
                api_key=api_key, site=site.id, zone=site.zone,
                emission_factor_type=args.emission_factor, max_age_seconds=args.max_age_seconds,
            )
            record = json.dumps(observation.as_dict(), sort_keys=True, ensure_ascii=False)
            if args.output:
                with args.output.open("a", encoding="utf-8") as handle:
                    handle.write(record + "\n")
            print(record)
        except (CarbonDataError, OSError) as error:
            print(f"Site {site.id}: {error}", file=sys.stderr)
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
