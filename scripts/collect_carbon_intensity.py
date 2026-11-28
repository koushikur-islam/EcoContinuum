#!/usr/bin/env python3
"""Fetch one regional Electricity Maps observation for a named site."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from ecocontinuum.electricitymaps import CarbonDataError, fetch_latest  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", required=True, help="Site label, for example tacc")
    parser.add_argument("--zone", help="Verified Electricity Maps zone")
    parser.add_argument("--lat", type=float, help="Site latitude; requires --lon")
    parser.add_argument("--lon", type=float, help="Site longitude; requires --lat")
    parser.add_argument("--emission-factor", choices=("direct", "lifecycle"), default="direct")
    parser.add_argument("--max-age-seconds", type=float, default=7200)
    parser.add_argument("--output", type=Path, help="Append a JSONL record to this local file")
    args = parser.parse_args()
    try:
        observation = fetch_latest(
            api_key=os.environ.get("ELECTRICITY_MAPS_API_KEY", ""), site=args.site,
            zone=args.zone, latitude=args.lat, longitude=args.lon,
            emission_factor_type=args.emission_factor, max_age_seconds=args.max_age_seconds,
        )
        record = json.dumps(observation.as_dict(), sort_keys=True, ensure_ascii=False)
        if args.output:
            with args.output.open("a", encoding="utf-8") as handle:
                handle.write(record + "\n")
        print(record)
    except (CarbonDataError, OSError) as exc:
        print(f"Carbon observation unavailable: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
