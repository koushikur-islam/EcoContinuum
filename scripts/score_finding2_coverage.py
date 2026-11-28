#!/usr/bin/env python3
"""Finding 2: score RCA coverage and accuracy over a violation corpus.

Reads ViolationState records written by collect_violation_state.py, runs the
pre-registered matcher, and writes a timestamped log. Every record is scored;
none is excluded. Records with missing telemetry are reported as uncovered and
counted separately so instrumentation gaps stay visible.

Usage: python3 scripts/score_finding2_coverage.py VIOLATION_DIR [--llm-cost JSON]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "src"))

from ecocontinuum.rca import Replica, ViolationState, Worker, match_profile  # noqa: E402


def to_state(record: dict) -> ViolationState:
    capacity = {}
    for key, value in (record.get("serving_capacity") or {}).items():
        worker, _, cfg = key.partition("|")
        capacity[(worker, cfg)] = float(value)
    return ViolationState(
        service_id=record["service_id"],
        threshold_seconds=record["threshold_seconds"],
        observed_p95_seconds=record.get("observed_p95_seconds") or 0.0,
        request_rate=record.get("request_rate"),
        replicas=[
            Replica(
                worker=r.get("worker") or "",
                cpu_config=r.get("cpu_config") or "default",
                cpu_utilization_ratio=r.get("cpu_utilization_ratio"),
                ready=bool(r.get("ready", True)),
            )
            for r in record.get("replicas") or []
        ],
        workers=[
            Worker(
                name=w.get("name") or "",
                available=bool(w.get("available", True)),
                free_cpu_millicores=w.get("free_cpu_millicores"),
                free_memory_mib=w.get("free_memory_mib"),
            )
            for w in record.get("workers") or []
        ],
        serving_capacity=capacity,
        cpu_request_millicores={k: float(v) for k, v in (record.get("cpu_request_millicores") or {}).items()},
        memory_request_mib={k: float(v) for k, v in (record.get("memory_request_mib") or {}).items()},
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("violation_dir", type=pathlib.Path)
    parser.add_argument("--log-dir", type=pathlib.Path, default=pathlib.Path("analysis-log"))
    parser.add_argument("--llm-seconds-per-call", type=float, default=8.99,
                        help="measured cold-prefill latency, Finding 1 pooled")
    parser.add_argument("--llm-joules-per-call", type=float, default=1524.0,
                        help="measured energy per call at the matching context size")
    args = parser.parse_args()

    records = []
    for path in sorted(args.violation_dir.glob("*.json")):
        records.append((path.name, json.loads(path.read_text())))
    if not records:
        print(f"no violation records in {args.violation_dir}", file=sys.stderr)
        return 1

    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    args.log_dir.mkdir(parents=True, exist_ok=True)
    log_path = args.log_dir / f"finding2-coverage-{stamp}.md"
    json_path = args.log_dir / f"finding2-coverage-{stamp}.json"

    lines: list[str] = []

    def emit(text: str = "") -> None:
        print(text)
        lines.append(text)

    emit("# Finding 2: RCA coverage and accuracy")
    emit(f"\nGenerated: {dt.datetime.now(dt.timezone.utc).isoformat()}")
    emit(f"Corpus: `{args.violation_dir}`, {len(records)} violations")
    emit("Policy: every record is scored. None is excluded.\n")

    emit("| Record | Ground truth | Matched | Correct | Telemetry | Evidence |")
    emit("| --- | --- | --- | --- | --- | --- |")
    scored = []
    for name, record in records:
        state = to_state(record)
        match = match_profile(state)
        truth = record.get("ground_truth_cause")
        matched = match.profile.value if match.profile else "uncovered"
        expected_uncovered = truth in (None, "none", "uncovered")
        correct = (matched == "uncovered") if expected_uncovered else (matched == truth)
        missing = record.get("missing_fields") or []
        scored.append(
            {
                "record": name,
                "ground_truth": truth,
                "matched": matched,
                "correct": correct,
                "missing_fields": missing,
                "evidence": match.evidence,
                "permitted": [c.value for c in match.permitted_ca_types],
            }
        )
        emit(
            f"| {name} | {truth or 'none'} | {matched} | {'yes' if correct else 'NO'} "
            f"| {'complete' if not missing else ','.join(missing)} | {match.evidence[:60]} |"
        )

    total = len(scored)
    covered = sum(1 for s in scored if s["matched"] != "uncovered")
    correct = sum(1 for s in scored if s["correct"])
    incomplete = sum(1 for s in scored if s["missing_fields"])
    errors = [s for s in scored if not s["correct"]]

    emit("\n## Summary\n")
    emit(f"- Violations scored: {total}")
    emit(f"- Covered by a profile: {covered} ({covered / total:.0%})")
    emit(f"- Escalated to the LLM: {total - covered} ({(total - covered) / total:.0%})")
    emit(f"- Classified correctly against ground truth: {correct}/{total} ({correct / total:.0%})")
    emit(f"- Records with incomplete telemetry: {incomplete}")
    if errors:
        emit("\n### Misclassifications (all reported)\n")
        for e in errors:
            emit(f"- `{e['record']}`: truth {e['ground_truth']}, matched {e['matched']} -- {e['evidence']}")
    else:
        emit("\nNo misclassifications.")

    emit("\n## Avoided LLM cost\n")
    emit(f"Using Finding 1 cold-prefill cost of {args.llm_seconds_per_call:.2f} s and "
         f"{args.llm_joules_per_call:.0f} J per call:")
    emit(f"- LLM calls avoided: {covered}")
    emit(f"- Decision latency avoided: {covered * args.llm_seconds_per_call:.1f} s")
    emit(f"- Controller energy avoided: {covered * args.llm_joules_per_call / 1000:.2f} kJ")
    emit("\nCoverage is a property of this corpus, not of violations in general.")

    log_path.write_text("\n".join(lines) + "\n")
    json_path.write_text(json.dumps(
        {"generated_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
         "corpus": str(args.violation_dir), "scored": scored,
         "summary": {"total": total, "covered": covered, "correct": correct,
                     "incomplete_telemetry": incomplete}},
        indent=2, sort_keys=True) + "\n")
    print(f"\nlogged -> {log_path}")
    print(f"logged -> {json_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
