#!/usr/bin/env python3
"""Finding 2: analyze controller-scale runs and plot the result.

Reads every run written by run_controller_scale.py, compares always-llm with
gated at each violation rate, and writes a timestamped log plus a figure.
Every violation record is counted, including late and unresolved ones.

Usage: python3 scripts/analyze_controller_scale.py RUN_DIR [--figure PATH]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib
import statistics
import sys


def quantile(values: list[float], q: float) -> float:
    if not values:
        return float("nan")
    s = sorted(values)
    if len(s) == 1:
        return s[0]
    pos = q * (len(s) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def summarize(run: dict) -> dict:
    recs = run["records"]
    waits = [r["queue_wait_seconds"] for r in recs]
    totals = [r["total_seconds"] for r in recs]
    llm = sum(1 for r in recs if r.get("escalated", r["path"] == "llm"))
    decisions = [r["decision_seconds"] for r in recs]
    gates = [r["gate_seconds"] for r in recs if "gate_seconds" in r]
    solves = [r["solve_seconds"] for r in recs if r.get("solve_seconds")]
    statuses = sorted({r["solver_status"] for r in recs
                       if r.get("solver_status")})
    errors = [r for r in recs if not r["match_correct"]]
    energy = run.get("energy")
    measured_j = None
    if energy:
        measured_j = sum(d["joules"] for d in energy.get("rapl_joules", [])
                         if not d["domain"].startswith("core"))
        measured_j += sum(energy.get("gpu_joules_by_uuid", {}).values())
    return {
        "policy": run["policy"],
        "rate": run["rate_violations_per_minute"],
        "pattern": run["pattern"],
        "generated": run["violations_generated"],
        "completed": run["violations_completed"],
        "unprocessed": run["violations_generated"] - run["violations_completed"],
        "llm_calls": llm,
        "llm_fraction": llm / len(recs) if recs else float("nan"),
        "decision_mean": statistics.fmean(decisions) if decisions else float("nan"),
        "gate_p50": statistics.median(gates) if gates else float("nan"),
        "solve_p50": statistics.median(solves) if solves else float("nan"),
        "solver_statuses": statuses,
        # One controller decides one violation at a time, so the sustainable
        # arrival rate is the reciprocal of the mean decision time. This is a
        # service-time bound, not a run at that rate.
        "sustainable_rate_per_minute": (60.0 / statistics.fmean(decisions)
                                        if decisions else float("nan")),
        "workers": run.get("workers"),
        "wait_mean": statistics.fmean(waits) if waits else float("nan"),
        "wait_p95": quantile(waits, 0.95),
        "wait_max": max(waits) if waits else float("nan"),
        "total_mean": statistics.fmean(totals) if totals else float("nan"),
        "classification_errors": len(errors),
        "error_detail": [(r["ground_truth_cause"], r["matched_profile"]) for r in errors],
        "measured_joules": measured_j,
        "mock_llm": run.get("mock_llm", False),
        "solver_is_stub": run.get("solver_is_stub", True),
    }


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("run_dir", type=pathlib.Path)
    p.add_argument("--log-dir", type=pathlib.Path, default=pathlib.Path("analysis-log"))
    p.add_argument("--figure", type=pathlib.Path)
    args = p.parse_args()

    runs = [json.loads(f.read_text()) for f in sorted(args.run_dir.glob("*.json"))]
    if not runs:
        print(f"no runs in {args.run_dir}", file=sys.stderr)
        return 1
    rows = sorted((summarize(r) for r in runs), key=lambda d: (d["rate"], d["policy"]))

    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    args.log_dir.mkdir(parents=True, exist_ok=True)
    log = args.log_dir / f"finding2-controller-scale-{stamp}.md"
    lines: list[str] = []

    def emit(t: str = "") -> None:
        print(t)
        lines.append(t)

    mock = any(r["mock_llm"] for r in rows)
    emit("# Finding 2: controller capacity under violation load")
    emit(f"\nGenerated: {dt.datetime.now(dt.timezone.utc).isoformat()}")
    emit(f"Runs: `{args.run_dir}`, {len(rows)} runs")
    if mock:
        emit("\n**Harness validation run: the LLM is mocked with a fixed sleep.**")
        emit("Numbers show that the pipeline works, not a measured result.")
    if any(r["solver_is_stub"] for r in rows):
        emit("\nThe solver path is a stub with a fixed service time. Its cost is a")
        emit("bound, not a measurement, until CP-SAT lands.")
    emit("\n## Per run\n")
    emit("The decision is the production one: the gate is a profile match or a")
    emit("real model call, the solve is real CP-SAT. The sustainable rate is")
    emit("60 / mean decision time, which is what one serial controller can")
    emit("absorb before violations queue behind each other.")
    emit("")
    emit("| Rate /min | Policy | Workers | Gen | Done | Escalated | Gate p50 s "
         "| Solve p50 s | Decision mean s | Sustainable /min | Wait mean s "
         "| Wait p95 s | Errors |")
    emit("| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: "
         "| ---: | ---: | ---: |")
    for r in rows:
        emit(f"| {r['rate']:g} | {r['policy']} | {r['workers']} | {r['generated']} "
             f"| {r['completed']} | {r['llm_calls']} | {r['gate_p50']:.4f} "
             f"| {r['solve_p50']:.4f} | {r['decision_mean']:.3f} "
             f"| {r['sustainable_rate_per_minute']:.1f} | {r['wait_mean']:.2f} "
             f"| {r['wait_p95']:.2f} | {r['classification_errors']} |")
    statuses = sorted({st for r in rows for st in r["solver_statuses"]})
    emit(f"\nSolver statuses across all runs: {', '.join(statuses) or 'none'}")

    emit("\n## Gated versus always-llm\n")
    emit("| Rate /min | Wait mean always | Wait mean gated | Reduction | LLM calls avoided |")
    emit("| ---: | ---: | ---: | ---: | ---: |")
    by_rate: dict[float, dict[str, dict]] = {}
    for r in rows:
        by_rate.setdefault(r["rate"], {})[r["policy"]] = r
    for rate in sorted(by_rate):
        pair = by_rate[rate]
        if len(pair) != 2:
            continue
        a, g = pair["always-llm"], pair["gated"]
        red = a["wait_mean"] / g["wait_mean"] if g["wait_mean"] > 0 else float("inf")
        emit(f"| {rate:g} | {a['wait_mean']:.2f} | {g['wait_mean']:.2f} | {red:.1f}x "
             f"| {a['llm_calls'] - g['llm_calls']} |")

    total_err = sum(r["classification_errors"] for r in rows)
    emit(f"\n## Completeness\n")
    emit(f"- Violations generated: {sum(r['generated'] for r in rows)}")
    emit(f"- Violations completed: {sum(r['completed'] for r in rows)}")
    emit(f"- Left in queue at end of run: {sum(r['unprocessed'] for r in rows)}")
    emit(f"- Classification errors: {total_err}")
    for r in rows:
        if r["error_detail"]:
            emit(f"  - rate {r['rate']:g} {r['policy']}: {r['error_detail']}")

    log.write_text("\n".join(lines) + "\n")
    print(f"\nlogged -> {log}")

    if args.figure:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        rates = sorted(by_rate)
        pairs = [r for r in rates if len(by_rate[r]) == 2]
        fig, axes = plt.subplots(1, 3, figsize=(11, 3.2))
        for ax, key, label in (
            (axes[0], "wait_mean", "Mean queue wait (s)"),
            (axes[1], "wait_p95", "P95 queue wait (s)"),
            (axes[2], "llm_fraction", "Fraction of violations using the LLM"),
        ):
            for pol, style in (("always-llm", "o-"), ("gated", "s--")):
                ax.plot(pairs, [by_rate[r][pol][key] for r in pairs], style, label=pol)
            ax.set_xlabel("Violation arrival rate (per minute)")
            ax.set_ylabel(label)
            ax.grid(alpha=0.3)
        axes[0].legend(frameon=False, fontsize=8)
        title = "Controller capacity under violation load"
        if mock:
            title += "  [harness validation, LLM mocked]"
        fig.suptitle(title, fontsize=10)
        fig.tight_layout()
        args.figure.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(args.figure, dpi=150, bbox_inches="tight")
        print(f"figure -> {args.figure}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
