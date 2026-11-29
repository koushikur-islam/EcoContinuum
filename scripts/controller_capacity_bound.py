#!/usr/bin/env python3
"""Sustainable violation rate of one controller, from measured service times.

One controller decides one violation at a time, so the rate it can absorb
before violations queue behind each other is the reciprocal of the mean
decision time. With a covered share `c`, a profile match costing `t_p`, a
model call costing `t_l`, and a solve costing `t_s`:

    E[decision] = c (t_p + t_s) + (1 - c)(t_l + t_s)
    sustainable rate = 60 / E[decision]   violations per minute

Every input is measured on the controller: `t_p` and `t_l` are the gate
latencies of the replay runs, `t_s` is from the CP-SAT size sweep. The output
is therefore a service-time bound, not a run at that rate -- the measured
queueing delay at a given rate comes from scripts/run_controller_scale.py.

    python3 scripts/controller_capacity_bound.py
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib

#: Gate latency, seconds. Measured: profile match and Qwen2.5-3B RCA p50.
T_PROFILE = 0.0001
T_LLM = 0.66
#: CP-SAT solve p50 by continuum size, measured on the controller.
T_SOLVE = {4: 0.0046, 64: 0.0340, 512: 0.2958}
#: Measured controller standing power, and the carbon it emits per minute at
#: the zone intensity of the controller's site.
STANDING_GRAMS_PER_MINUTE = 0.988
#: Carbon charged per LLM call, from the measured per-call energy.
GRAMS_PER_CALL = 0.1609
#: Covered shares. 0.273 is the matched share measured over the nine
#: six-hour Azure runs; the rest show what extending the profile set buys.
SHARES = (0.273, 0.50, 0.75, 0.90)


def crossover(share: float) -> float:
    """Violations per minute at which decision carbon equals standing carbon.

    Only escalated violations carry a model call, so a covered share of `share`
    pushes the crossover out by 1/(1 - share).
    """
    if share >= 1.0:
        return float("inf")
    return STANDING_GRAMS_PER_MINUTE / ((1.0 - share) * GRAMS_PER_CALL)


def rate(share: float, solve: float) -> tuple[float, float]:
    """(mean decision seconds, sustainable violations per minute)."""
    mean = share * (T_PROFILE + solve) + (1.0 - share) * (T_LLM + solve)
    return mean, 60.0 / mean


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log-dir", type=pathlib.Path, default=pathlib.Path("analysis-log"))
    ap.add_argument("--out", type=pathlib.Path,
                    default=pathlib.Path("artifact/analysis/controller-capacity-bound.json"))
    args = ap.parse_args()

    rows = []
    for workers, solve in sorted(T_SOLVE.items()):
        always_mean, always_rate = rate(0.0, solve)
        for share in SHARES:
            mean, gated = rate(share, solve)
            rows.append({
                "workers": workers,
                "solve_p50_seconds": solve,
                "covered_share": share,
                "gated_mean_decision_seconds": mean,
                "gated_sustainable_per_minute": gated,
                "always_mean_decision_seconds": always_mean,
                "always_sustainable_per_minute": always_rate,
                "headroom_factor": gated / always_rate,
                "carbon_crossover_per_minute": crossover(share),
            })

    lines = ["# Controller capacity bound", "",
             f"Generated: {dt.datetime.now(dt.timezone.utc).isoformat()}", "",
             f"Measured inputs: profile match {T_PROFILE*1000:.1f} ms, "
             f"model call {T_LLM:.2f} s, solve "
             + ", ".join(f"{s*1000:.1f} ms at {w}" for w, s in sorted(T_SOLVE.items()))
             + ".", "",
             "A service-time bound, not a run at that rate.", "",
             "| Workers | Covered share | Gated decision s | Gated /min "
             "| Always-LLM /min | Headroom |",
             "| ---: | ---: | ---: | ---: | ---: | ---: |"]
    for r in rows:
        lines.append(
            f"| {r['workers']} | {r['covered_share']:.0%} "
            f"| {r['gated_mean_decision_seconds']:.3f} "
            f"| {r['gated_sustainable_per_minute']:.0f} "
            f"| {r['always_sustainable_per_minute']:.0f} "
            f"| {r['headroom_factor']:.2f}x |")

    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    args.log_dir.mkdir(parents=True, exist_ok=True)
    (args.log_dir / f"controller-capacity-bound-{stamp}.md").write_text(
        "\n".join(lines) + "\n")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(
        {"t_profile_seconds": T_PROFILE, "t_llm_seconds": T_LLM,
         "t_solve_seconds_by_workers": T_SOLVE, "rows": rows},
        indent=2, sort_keys=True) + "\n")
    lines += ["", "## Carbon crossover", "",
              f"Standing {STANDING_GRAMS_PER_MINUTE:.3f} gCO2e/min against "
              f"{GRAMS_PER_CALL:.4f} gCO2e per call.", "",
              "| Covered share | Crossover (violations/min) |",
              "| ---: | ---: |"]
    for share in (0.0,) + SHARES:
        lines.append(f"| {share:.0%} | {crossover(share):.1f} |")
    print("\n".join(lines))
    print(f"\nwritten to {args.out} and analysis-log/controller-capacity-bound-{stamp}.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
