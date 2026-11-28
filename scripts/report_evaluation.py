#!/usr/bin/env python3
"""Aggregate replay runs into the tables the evaluation claims.

One run is one arm against one trace under one seed. This groups them by
trace and arm, reports each metric as a median with its range across seeds,
and pairs the arms run-for-run so the gate's effect is a difference on
identical arrivals rather than a difference of averages.

Every number here comes from the run records. Where a quantity is modeled
rather than measured it is marked, because the two cannot be read the same
way: decision time, gate time, solve time, LLM tokens and controller power
are measurements, and response time, time to recovery and service energy come
from the environment model whose fidelity `calibrate_replay.py` reports.

    python3 scripts/report_evaluation.py runs/*suite-*
    python3 scripts/report_evaluation.py runs/*suite-* --out artifact/analysis/evaluation
"""
from __future__ import annotations

import argparse
import json
import math
import pathlib
import statistics
import sys

MODELED = "modeled"
MEASURED = "measured"


def read_jsonl(path: pathlib.Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text().splitlines() if l.strip()]


def quantile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(q * len(ordered)) - 1)]


def load_run(run_dir: pathlib.Path, include_scripted: bool = False) -> dict | None:
    manifest = run_dir / "manifest.json"
    if not manifest.exists() or not (run_dir / "summary.json").exists():
        return None
    meta = json.loads(manifest.read_text())
    config = meta.get("config", {})
    if config.get("harness") != "replay":
        return None
    if config.get("scripted_llm") and not include_scripted:
        # A scripted run is a wiring check. Including it would put invented
        # decision times in a table of measurements.
        return None
    # A run with no violations writes no decisions file. That is a result --
    # the intent held for the whole window -- not a missing run, and dropping
    # it biased every metric towards the traces that gave trouble.
    decisions = read_jsonl(run_dir / "decisions.jsonl")
    observations = read_jsonl(run_dir / "observations.jsonl")
    summary = json.loads((run_dir / "summary.json").read_text())
    replay = summary.get("replay", {})

    threshold = config.get("threshold_seconds", 0.0)
    ticks = len(observations)
    above = sum(
        1 for o in observations
        if (o.get("p95_seconds") or 0.0) > threshold
    )
    tick_seconds = config.get("tick_seconds", 5.0)

    outcomes: dict[str, int] = {}
    for row in decisions:
        outcomes[row.get("outcome", "?")] = outcomes.get(row.get("outcome", "?"), 0) + 1

    def times(field: str, where=lambda r: True) -> list[float]:
        return [float(r.get(field, 0.0)) for r in decisions if where(r)]

    escalated = [r for r in decisions if r.get("llm_called")]
    rejected = [r for r in decisions if r.get("path") == "rejected"]
    truncated = [r for r in rejected if r.get("llm_truncated")]
    recovered = [r for r in decisions if r.get("outcome") == "recovered"]

    return {
        "run_id": meta.get("run_id"),
        "dir": str(run_dir),
        # The paper names methods, not gate settings, and a run with no LLM
        # configured is a different method from one whose gate happens to be
        # closed. Fall back to the gate for runs recorded before the method
        # was written into the manifest.
        "gate": config.get("method") or config.get("gate"),
        "trace": config.get("trace_profile") or "?",
        "seed": config.get("trace_seed"),
        "fault": (config.get("fault") or {}).get("kind"),
        "sensitivity_only": bool(config.get("trace_sensitivity_only")),
        "model": config.get("model"),
        "arrivals": config.get("trace_arrivals"),
        "mean_rate": config.get("trace_mean_rate"),
        "violations": len(decisions),
        "escalations": len(escalated),
        "rejected": len(rejected),
        "truncated": len(truncated),
        "outcomes": outcomes,
        "recovered": len(recovered),
        # -- measured ---------------------------------------------------
        "decision_seconds": times("decision_seconds"),
        "gate_seconds_profile": times("gate_seconds", lambda r: not r.get("llm_called")),
        "gate_seconds_llm": times("gate_seconds", lambda r: r.get("llm_called")),
        "solve_seconds": [t for t in times("solve_seconds") if t > 0.0],
        "prompt_tokens": [int(r.get("llm_prompt_tokens", 0)) for r in escalated],
        "output_tokens": [int(r.get("llm_output_tokens", 0)) for r in escalated],
        "controller_watts": summary.get("measured_controller_watts"),
        # Energy actually sampled around each decision, from the controller's
        # own RAPL and GPU counters. Reported beside the constant-based figure
        # because the constant is 1524 J, taken from the characterization case
        # whose prompt was 10,060 tokens, while EcoContinuum's bounded prompt
        # is about 325. A constant from the wrong regime inflates both methods
        # equally, so the ratio survives it, but the absolute carbon and the
        # violation-rate crossover do not.
        "measured_decision_joules": [
            float(r["measured_decision_joules"]) for r in decisions
            if r.get("measured_decision_joules") is not None],
        # -- modeled ----------------------------------------------------
        "recovery_seconds": [float(r["recovery_seconds"]) for r in recovered
                             if r.get("recovery_seconds") is not None],
        # Split by coverage. The gate only changes what happens to a violation
        # a profile explains; pooling the two hides the one comparison the
        # recovery-time result rests on.
        "recovery_seconds_covered": [
            float(r["recovery_seconds"]) for r in recovered
            if r.get("recovery_seconds") is not None and r.get("path") == "profile"],
        "recovery_seconds_uncovered": [
            float(r["recovery_seconds"]) for r in recovered
            if r.get("recovery_seconds") is not None and r.get("path") != "profile"],
        "time_above_intent_fraction": (above / ticks) if ticks else None,
        "seconds_above_intent": above * tick_seconds,
        "offered": replay.get("offered"),
        "completed": replay.get("completed"),
        "timed_out": replay.get("timed_out"),
        "completion_ratio": replay.get("completion_ratio"),
        "pods_started": replay.get("pods_started"),
        "service_joules": replay.get("measured_service_joules"),
        # -- carbon -----------------------------------------------------
        "carbon": {
            "decision": sum(float(r.get("decision_carbon_grams", 0.0)) for r in decisions),
            "reconfig": sum(float(r.get("reconfig_carbon_grams", 0.0)) for r in decisions),
            # The run's own service carbon. Falls back to the whole-run joules
            # at the controller's zone for runs recorded before the per-worker
            # split existed, and last of all to the solver's projection, which
            # is a 300 s horizon estimate per recovery and not a run total.
            "service": (
                float(replay["measured_service_carbon_grams"])
                if replay.get("measured_service_carbon_grams") is not None
                else (float(replay["measured_service_joules"]) / 3.6e6
                      * float((config.get("carbon_intensity") or {}).get(
                          config.get("controller_zone", "US-TEX-ERCO"), 378.94))
                      if replay.get("measured_service_joules") is not None
                      else sum(float(r.get("service_carbon_grams", 0.0))
                               for r in decisions))
            ),
            "standing": float(summary.get("standing_carbon_grams", 0.0)),
        },
        "service_carbon_source": (
            "measured per worker" if replay.get("measured_service_carbon_grams") is not None
            else "measured total at controller zone" if replay.get("measured_service_joules") is not None
            else "solver projection (not a run total)"
        ),
        "solver_projected_service_grams": sum(
            float(r.get("service_carbon_grams", 0.0)) for r in decisions),
        "violations_per_minute": (
            len(decisions) / (float(summary.get("elapsed_seconds", 0.0)) / 60.0)
            if summary.get("elapsed_seconds") else None),
    }


def spread(values: list[float], fmt: str = "{:.3f}") -> str:
    clean = [v for v in values if v is not None]
    if not clean:
        return "-"
    if len(clean) == 1:
        return fmt.format(clean[0])
    return (fmt.format(statistics.median(clean))
            + " [" + fmt.format(min(clean)) + ", " + fmt.format(max(clean)) + "]")


def group_key(run: dict) -> tuple:
    return (run["trace"], run["fault"] or "-", run["gate"])


def report(runs: list[dict]) -> str:
    groups: dict[tuple, list[dict]] = {}
    for run in runs:
        groups.setdefault(group_key(run), []).append(run)

    lines: list[str] = []
    w = lines.append
    w("# EcoContinuum evaluation")
    w("")
    models = sorted({r["model"] for r in runs if r.get("model")})
    w(f"{len(runs)} runs over {len({(r['trace'], r['fault']) for r in runs})} "
      f"trace(s), {len({r['seed'] for r in runs})} seed(s) per arm. "
      f"LLM: {', '.join(models) or 'none'}.")
    w("")
    w("Each cell is the median across seeds, with the range in brackets. "
      "Decision, gate and solve times, token counts and controller power are "
      "**measured**. Time to recovery, time above intent, completion and "
      "service energy come from the **environment model**; see the fidelity "
      "table for the error on each regime.")
    w("")

    def table(title: str, header: list[str], rows: list[list[str]], note: str = ""):
        w(f"## {title}")
        w("")
        if note:
            w(note)
            w("")
        w("| " + " | ".join(header) + " |")
        w("|" + "|".join("---" for _ in header) + "|")
        for row in rows:
            w("| " + " | ".join(row) + " |")
        w("")

    # -- decision latency and escalation ---------------------------------
    rows = []
    for key in sorted(groups):
        trace, fault, gate = key
        g = groups[key]
        rows.append([
            trace, fault, gate, str(len(g)),
            spread([r["violations"] for r in g], "{:.0f}"),
            spread([(r["escalations"] / r["violations"] * 100) if r["violations"] else 0.0
                    for r in g], "{:.0f}%"),
            spread([q for r in g if (q := quantile(r["gate_seconds_profile"], 0.5)) is not None], "{:.4f}"),
            spread([q for r in g if (q := quantile(r["gate_seconds_llm"], 0.5)) is not None], "{:.2f}"),
            spread([q for r in g if (q := quantile(r["solve_seconds"], 0.5)) is not None], "{:.4f}"),
            spread([q for r in g if (q := quantile(r["decision_seconds"], 0.95)) is not None], "{:.2f}"),
        ])
    table("Decision latency and escalation (measured)",
          ["trace", "fault", "arm", "runs", "violations", "escalated",
           "gate p50 profile (s)", "gate p50 LLM (s)", "solve p50 (s)",
           "decision p95 (s)"],
          rows,
          "The gate is a profile match or an LLM call; the solve is CP-SAT. "
          "Decision time is their sum, which is what a violation waits for.")

    # -- decision quality ------------------------------------------------
    rows = []
    for key in sorted(groups):
        trace, fault, gate = key
        g = groups[key]

        def pct(outcome: str) -> str:
            return spread([
                (r["outcomes"].get(outcome, 0) / r["violations"] * 100)
                if r["violations"] else 0.0 for r in g], "{:.0f}%")

        rows.append([
            trace, fault, gate,
            pct("recovered"), pct("no_action"), pct("no_plan"),
            pct("unresolved"),
            spread([(r["rejected"] / r["escalations"] * 100) if r["escalations"] else 0.0
                    for r in g], "{:.0f}%"),
            spread([(r["truncated"] / r["escalations"] * 100) if r["escalations"] else 0.0
                    for r in g], "{:.0f}%"),
            spread([q for r in g if (q := quantile(r["recovery_seconds"], 0.5)) is not None], "{:.0f}"),
            spread([r["time_above_intent_fraction"] * 100 for r in g
                    if r["time_above_intent_fraction"] is not None], "{:.1f}%"),
        ])
    table("Decision quality",
          ["trace", "fault", "arm", "recovered", "no action", "no plan",
           "unresolved", "LLM rejected", "of which truncated",
           "recovery p50 (s)", "time above intent"],
          rows,
          "`no action` is the solver answering that the current deployment "
          "already satisfies every constraint it knows about, so the cause is "
          "outside what a corrective action reaches. `no plan` is a proof "
          "that none exists within the operator limits. `LLM rejected` is the "
          "share of escalations whose answer failed validation, and "
          "`of which truncated` the share that failed only because "
          "generation hit the output-token budget. Recovery time "
          "and time above intent are modeled.")

    # -- carbon ----------------------------------------------------------
    rows = []
    for key in sorted(groups):
        trace, fault, gate = key
        g = groups[key]
        for part in ("decision",):
            pass
        rows.append([
            trace, fault, gate,
            spread([r["violations_per_minute"] for r in g
                    if r["violations_per_minute"] is not None], "{:.3f}"),
            spread([r["carbon"]["decision"] for r in g], "{:.4f}"),
            spread([(r["carbon"]["decision"] / r["violations"]) if r["violations"] else 0.0
                    for r in g], "{:.4f}"),
            spread([statistics.fmean(r["measured_decision_joules"])
                    for r in g if r["measured_decision_joules"]], "{:.0f}"),
            spread([r["carbon"]["standing"] for r in g], "{:.2f}"),
            spread([r["carbon"]["service"] for r in g], "{:.2f}"),
            spread([sum(r["carbon"].values()) for r in g], "{:.2f}"),
        ])
    table("Carbon (gCO2e)",
          ["trace", "fault", "arm", "viol/min", "decision",
           "decision per viol.", "measured J/decision", "standing",
           "service", "total"],
          rows,
          "`measured J/decision` is energy sampled around each decision from "
          "the controller's own counters; compare it against the 1524 J "
          "constant the decision column is charged at, which came from a "
          "10,060-token prompt. Decision carbon is charged per solve and per "
          "LLM call from the constant. Standing is the controller's own power "
          "across the run, identical in both arms. Service carbon is the "
          "run's own, at each worker's zone intensity. Read the saving "
          "against the decision term, which is the only one the gate acts "
          "on; the total's denominator is dominated by standing power at a "
          "low violation rate, which is the subject of Finding 2 rather than "
          "a property of the gate.")

    # -- service impact --------------------------------------------------
    rows = []
    for key in sorted(groups):
        trace, fault, gate = key
        g = groups[key]
        rows.append([
            trace, fault, gate,
            spread([r["offered"] for r in g if r["offered"] is not None], "{:.0f}"),
            spread([(r["timed_out"] / r["offered"] * 100) for r in g
                    if r["offered"] and r["timed_out"] is not None], "{:.2f}%"),
            spread([r["completion_ratio"] * 100 for r in g
                    if r["completion_ratio"] is not None], "{:.2f}%"),
            spread([r["pods_started"] for r in g if r["pods_started"] is not None], "{:.0f}"),
        ])
    table("Service impact (modeled)",
          ["trace", "fault", "arm", "offered", "timed out", "completion ratio",
           "pods started"], rows)

    # -- recovery time, split by coverage --------------------------------
    rows = []
    for key in sorted(groups):
        trace, fault, gate = key
        g = groups[key]
        cells = []
        for field in ("recovery_seconds_covered", "recovery_seconds_uncovered"):
            for q in (0.5, 0.95):
                cells.append(spread(
                    [v for r in g if (v := quantile(r[field], q)) is not None],
                    "{:.0f}"))
        counts = (sum(len(r["recovery_seconds_covered"]) for r in g),
                  sum(len(r["recovery_seconds_uncovered"]) for r in g))
        rows.append([trace, fault, gate, f"{counts[0]}/{counts[1]}"] + cells)
    table("Violation recovery time, by coverage (modeled)",
          ["trace", "fault", "arm", "n cov/unc", "covered p50", "covered p95",
           "uncovered p50", "uncovered p95"], rows,
          "Recovery time runs from detection to the intent being restored and "
          "held, so it includes the decision latency that preceded the action. "
          "Only recovered violations contribute.")

    # -- paired comparison -----------------------------------------------
    paired = {}
    for run in runs:
        paired.setdefault((run["trace"], run["fault"] or "-", run["seed"]), {})[run["gate"]] = run
    rows = []
    deltas: dict[str, list[float]] = {}
    for key in sorted(paired, key=lambda k: (str(k[0]), str(k[1]), str(k[2]))):
        pair = paired[key]
        if "coverage" not in pair or "always" not in pair:
            continue
        c, a = pair["coverage"], pair["always"]
        def ratio(x, y):
            return (x / y) if y else None
        row = {
            "trace": key[0], "fault": key[1], "seed": key[2],
            "escalations_coverage": c["escalations"],
            "escalations_always": a["escalations"],
            "decision_p95_coverage": quantile(c["decision_seconds"], 0.95),
            "decision_p95_always": quantile(a["decision_seconds"], 0.95),
            "decision_carbon_coverage": c["carbon"]["decision"],
            "decision_carbon_always": a["carbon"]["decision"],
            "recovery_p50_coverage": quantile(c["recovery_seconds"], 0.5),
            "recovery_p50_always": quantile(a["recovery_seconds"], 0.5),
        }
        rows.append([
            str(key[0]), str(key[1]), str(key[2]),
            f"{c['escalations']} vs {a['escalations']}",
            (f"{row['decision_p95_coverage']:.3f} vs {row['decision_p95_always']:.3f}"
             if row["decision_p95_coverage"] is not None
             and row["decision_p95_always"] is not None else "-"),
            (f"{row['decision_carbon_coverage']:.4f} vs "
             f"{row['decision_carbon_always']:.4f}"),
            (f"{row['recovery_p50_coverage']:.0f} vs {row['recovery_p50_always']:.0f}"
             if row["recovery_p50_coverage"] is not None
             and row["recovery_p50_always"] is not None else "-"),
        ])
        if row["decision_carbon_always"]:
            deltas.setdefault("decision_carbon_ratio", []).append(
                row["decision_carbon_always"] / row["decision_carbon_coverage"]
                if row["decision_carbon_coverage"] else float("inf"))
        if (row["decision_p95_coverage"] and row["decision_p95_always"]):
            deltas.setdefault("decision_p95_ratio", []).append(
                row["decision_p95_always"] / row["decision_p95_coverage"])
    if rows:
        table("Paired: the same trace and seed under both arms",
              ["trace", "fault", "seed", "escalations", "decision p95 (s)",
               "decision carbon (g)", "recovery p50 (s)"], rows,
              "Identical arrivals, so the only difference is the gate. Each "
              "cell reads coverage vs always.")
        finite = [v for v in deltas.get("decision_carbon_ratio", []) if math.isfinite(v)]
        if finite:
            w(f"Always-LLM pays {statistics.median(finite):.1f}x the decision "
              f"carbon of the gated arm (median over {len(finite)} pairs"
              + (f", and the gated arm spent none at all in "
                 f"{len(deltas['decision_carbon_ratio']) - len(finite)} of them"
                 if len(deltas["decision_carbon_ratio"]) > len(finite) else "")
              + ").")
            w("")
        if deltas.get("decision_p95_ratio"):
            w(f"Decision latency at p95 is "
              f"{statistics.median(deltas['decision_p95_ratio']):.1f}x higher "
              f"under always-LLM (median over "
              f"{len(deltas['decision_p95_ratio'])} pairs).")
            w("")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("runs", nargs="+", type=pathlib.Path)
    ap.add_argument("--out", type=pathlib.Path, default=None)
    ap.add_argument("--include-scripted", action="store_true",
                    help="DEBUG ONLY. Includes runs made with the scripted "
                         "stub, whose decision times are not measurements of "
                         "anything. Never use for a reported table")
    args = ap.parse_args()

    runs = []
    skipped = 0
    for run_dir in args.runs:
        loaded = load_run(run_dir, include_scripted=args.include_scripted)
        if loaded is None:
            skipped += 1
            continue
        runs.append(loaded)
    if not runs:
        print(f"no replay runs to report ({skipped} skipped: not a replay run, "
              f"or scripted)", file=sys.stderr)
        return 1
    text = report(runs)
    if args.include_scripted:
        text = ("> **NOT A RESULT.** Built with --include-scripted, so some "
                "decision times come from a canned stub.\n\n") + text
    print(text)
    if skipped:
        print(f"\n{skipped} path(s) skipped: not a replay run, or scripted.",
              file=sys.stderr)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.with_suffix(".md").write_text(text + "\n")
        args.out.with_suffix(".json").write_text(
            json.dumps(runs, indent=2, default=str) + "\n")
        print(f"\nwritten to {args.out.with_suffix('.md')} and "
              f"{args.out.with_suffix('.json')}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
