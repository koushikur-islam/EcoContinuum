#!/usr/bin/env python3
"""Extract the headline metrics from one or more control-loop runs.

Reports, per run and per gate mode:

  decision time      P95 and mean, split by path (solver-only vs escalated)
  recovery time      detection to intent restored
  carbon             decision / reconfiguration / service, plus standing
  assurance          recovered, unresolved, stale and no-plan counts

Two rules are enforced, both of them consequences of Finding 3.

Carbon is never divided by offered work on its own. A controller that fails
to recover does less work and so looks cheaper per unit, which is exactly the
perverse incentive the characterization documents. Carbon is reported next to
the unresolved rate, and per *recovered* violation, so the denominator cannot
be improved by failing.

Nothing is excluded. Failed, unresolved and stale recoveries are counted and
reported; dropping them would flatter whichever technique fails most.

Usage:
  python3 scripts/analyze_recovery_runs.py runs/20261128T*-coverage-* runs/*-always-*
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib
import statistics
import sys


def quantile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    index = min(int(round(q * (len(ordered) - 1))), len(ordered) - 1)
    return ordered[index]


def read_jsonl(path: pathlib.Path) -> list[dict]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


def analyze(run_dir: pathlib.Path) -> dict | None:
    manifest_path = run_dir / "manifest.json"
    if not manifest_path.exists():
        return None
    manifest = json.loads(manifest_path.read_text())
    if not (run_dir / "decisions.jsonl").exists():
        # A load-generator run has a manifest but no decisions. Its directory
        # name carries the arm it drove ("load-coverage-..."), so a glob on
        # the arm name matches it too; skipping it keeps that glob usable.
        return None
    decisions = read_jsonl(run_dir / "decisions.jsonl")
    observations = read_jsonl(run_dir / "observations.jsonl")
    summary_path = run_dir / "summary.json"
    summary = json.loads(summary_path.read_text()) if summary_path.exists() else {}

    by_path: dict[str, list[float]] = {}
    for row in decisions:
        by_path.setdefault(row.get("path", "?"), []).append(
            float(row.get("decision_seconds", 0.0))
        )

    outcomes: dict[str, int] = {}
    for row in decisions:
        key = row.get("outcome", "?")
        outcomes[key] = outcomes.get(key, 0) + 1
    recovered = outcomes.get("recovered", 0)

    recovery_times = [
        float(r["recovery_seconds"]) for r in decisions
        if r.get("outcome") == "recovered" and r.get("recovery_seconds") is not None
    ]

    # Assurance from the detector's own record, independent of the ledger.
    ticks = len(observations)
    above = sum(
        1 for o in observations
        if o.get("signal") in ("suspected", "violation", "coalesced")
        and (o.get("p95_seconds") or 0) > manifest["config"]["threshold_seconds"]
    )
    unobserved = sum(1 for o in observations if o.get("signal") == "no_observation")

    carbon = {
        "decision": sum(float(r.get("decision_carbon_grams", 0.0)) for r in decisions),
        "reconfig": sum(float(r.get("reconfig_carbon_grams", 0.0)) for r in decisions),
        "service": sum(float(r.get("service_carbon_grams", 0.0)) for r in decisions),
        "standing": float(summary.get("standing_carbon_grams", 0.0)),
    }
    carbon["total"] = sum(carbon.values())

    return {
        "run_id": manifest["run_id"],
        "gate": manifest["config"].get("gate"),
        "git_dirty": manifest.get("git_dirty"),
        "elapsed_seconds": float(summary.get("elapsed_seconds", 0.0)),
        "ticks": ticks,
        "ticks_unobserved": unobserved,
        "recoveries": len(decisions),
        "violations_per_minute": float(summary.get("violations_per_minute", 0.0)),
        "outcomes": outcomes,
        "recovered": recovered,
        "unresolved_rate": (
            1.0 - recovered / len(decisions) if decisions else None
        ),
        "decision_seconds_by_path": {
            path: {
                "n": len(v),
                "mean": statistics.fmean(v),
                "p95": quantile(v, 0.95),
                "max": max(v),
            }
            for path, v in sorted(by_path.items())
        },
        "recovery_seconds": {
            "n": len(recovery_times),
            "mean": statistics.fmean(recovery_times) if recovery_times else None,
            "p95": quantile(recovery_times, 0.95),
        },
        "carbon_grams": carbon,
        "carbon_grams_per_recovered": (
            carbon["total"] / recovered if recovered else None
        ),
        "llm_calls": sum(1 for r in decisions if r.get("llm_called")),
        "measured_controller_watts": summary.get("measured_controller_watts"),
        "ticks_above_intent": above,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("runs", nargs="+", type=pathlib.Path)
    ap.add_argument("--out", type=pathlib.Path, default=None,
                    help="write the report here; defaults to a timestamped "
                         "file under analysis-log/")
    args = ap.parse_args()

    results = []
    for run_dir in args.runs:
        result = analyze(run_dir)
        if result is None:
            print(f"skipping {run_dir}: not a control-loop run", file=sys.stderr)
            continue
        results.append(result)
    if not results:
        print("no runs analyzed", file=sys.stderr)
        return 1

    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = args.out or (
        pathlib.Path(__file__).resolve().parent.parent
        / f"analysis-log/recovery-metrics-{stamp}.md"
    )
    lines = [
        f"# Recovery metrics", "",
        f"Generated {stamp} (UTC) from {len(results)} run(s). "
        "Every recovery is included, successful or not.", "",
        "| Run | Gate | Recov. | Unres. | Decision P95 (s) | Recovery P95 (s) "
        "| Carbon (g) | g/recovered |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for r in results:
        paths = r["decision_seconds_by_path"]
        worst = max((v["p95"] or 0) for v in paths.values()) if paths else 0.0
        lines.append(
            f"| {r['run_id']} | {r['gate']} | {r['recovered']} "
            f"| {(r['unresolved_rate'] or 0):.1%} | {worst:.3f} "
            f"| {(r['recovery_seconds']['p95'] or 0):.1f} "
            f"| {r['carbon_grams']['total']:.3f} "
            f"| {(r['carbon_grams_per_recovered'] or 0):.4f} |"
        )
    lines += ["", "## Decision time by path", ""]
    for r in results:
        lines.append(f"**{r['run_id']}** (gate={r['gate']}, {r['llm_calls']} LLM calls)")
        for path, v in r["decision_seconds_by_path"].items():
            lines.append(
                f"- `{path}`: n={v['n']}, mean {v['mean']:.3f}s, "
                f"p95 {(v['p95'] or 0):.3f}s, max {v['max']:.3f}s"
            )
        c = r["carbon_grams"]
        lines.append(
            f"- carbon: decision {c['decision']:.4f} g, reconfig {c['reconfig']:.4f} g, "
            f"service {c['service']:.4f} g, standing {c['standing']:.4f} g"
        )
        lines.append(
            f"- outcomes: {r['outcomes']}; ticks {r['ticks']} "
            f"({r['ticks_unobserved']} unobserved)"
        )
        if r["git_dirty"]:
            lines.append("- NOTE: produced from a dirty working tree")
        lines.append("")
    lines += [
        "## Reading these numbers", "",
        "Carbon per recovered violation uses recoveries that actually restored",
        "the intent as the denominator. Carbon divided by offered work would",
        "reward a controller that drops work, which is the failure mode the",
        "characterization documents in Finding 3, so it is not reported here.",
        "Read the carbon column next to the unresolved rate, never alone.",
    ]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n")
    out.with_suffix(".json").write_text(json.dumps(results, indent=2, sort_keys=True) + "\n")
    print("\n".join(lines[:8]))
    print(f"\nwrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
