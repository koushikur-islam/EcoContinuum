#!/usr/bin/env python3
"""Compare measured LLM-control energy with measured service energy."""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--llm-summary", required=True, type=Path)
    parser.add_argument("--service-summary", required=True, type=Path)
    args = parser.parse_args()
    llm = json.loads(args.llm_summary.read_text(encoding="utf-8"))
    service = json.loads(args.service_summary.read_text(encoding="utf-8"))

    service_cases = []
    for site, site_data in service["sites"].items():
        for name, case in site_data["cases"].items():
            joules = case.get("worker_incremental_joules_per_success")
            if joules is not None and joules > 0:
                service_cases.append({"site": site, "case": name, "joules": float(joules)})
    service_min = min(item["joules"] for item in service_cases)
    service_max = max(item["joules"] for item in service_cases)

    loaded = llm["cases"]["loaded-idle"]["average_watts"]
    unloaded = llm["cases"]["unloaded-idle"]["average_watts"]
    residency_watts = max(0.0, loaded - unloaded)
    comparison = {
        "measurement_boundary": {
            "llm": llm["measurement_scope"],
            "service": service["measurement_scope"],
        },
        "service_joules_per_success_range": {"minimum": service_min, "maximum": service_max},
        "model_residency_incremental_watts": residency_watts,
        "model_residency_incremental_kwh_per_day": residency_watts * 24 / 1000,
        "llm_cases": {},
    }
    for name, case in llm["cases"].items():
        joules = case.get("incremental_joules_per_request")
        if joules is None:
            continue
        joules = float(joules)
        per_thousand_kwh = joules * 1000 / 3_600_000
        comparison["llm_cases"][name] = {
            "incremental_joules_per_decision": joules,
            "equivalent_service_requests": {
                "minimum": joules / service_max,
                "maximum": joules / service_min,
            },
            "energy_kwh_per_1000_decisions": per_thousand_kwh,
            "carbon_gco2e_per_1000_decisions": {
                str(intensity): per_thousand_kwh * intensity for intensity in (100, 300, 600)
            },
            "residency_energy_equivalent_calls_per_day": (
                residency_watts * 86_400 / joules if joules else None
            ),
            "throughput_requests_per_second": case["throughput_requests_per_second"],
            "latency_seconds": case["latency_seconds"],
            "prompt_tokens_mean": case["prompt_tokens_mean"],
        }
    print(json.dumps(comparison, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
