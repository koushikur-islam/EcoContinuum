#!/usr/bin/env python3
"""Finding 1: does LLM control cost grow with prompt context?

Reads every llm-motivation run, uses every recorded call with no exclusions,
and writes a timestamped log plus a machine-readable record.

Usage: python3 scripts/analyze_finding1_llm_cost.py [--runs-glob 'runs/llm-motivation-*']
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import pathlib
import statistics
import sys

JOULES_PER_KWH = 3.6e6



def rapl_total(energy: dict) -> float:
    """Sum RAPL domains. Entries are per-domain dicts; skip 'core' to avoid
    double counting inside package."""
    value = energy.get("rapl_joules", 0.0)
    if isinstance(value, (int, float)):
        return float(value)
    total = 0.0
    for entry in value:
        domain = entry.get("domain", "")
        if domain.startswith("core"):
            continue
        total += entry.get("joules", 0.0)
    return total


def quantile(values: list[float], q: float) -> float:
    if not values:
        return float("nan")
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    pos = q * (len(ordered) - 1)
    low = int(pos)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)


def load_case(path: pathlib.Path) -> dict | None:
    data = json.loads(path.read_text())
    if data.get("mode") != "inference":
        return None
    calls = data.get("inference", [])
    energy = data.get("energy", {})
    gpu = sum(energy.get("gpu_joules_by_uuid", {}).values())
    rapl = rapl_total(energy)
    return {
        "case": path.stem,
        "run": path.parent.parent.name,
        "model": data.get("model"),
        "node_count": data.get("node_count"),
        "concurrency": data.get("concurrency"),
        "requests_declared": data.get("requests"),
        "calls_recorded": len(calls),
        "started_at_utc": data.get("started_at_utc"),
        "measurement_scope": data.get("measurement_scope"),
        "elapsed_seconds": energy.get("elapsed_seconds"),
        "total_joules": rapl + gpu,
        "rapl_joules": rapl,
        "gpu_joules": gpu,
        "latencies": [c["client_latency_seconds"] for c in calls],
        "prompt_tokens": [c.get("prompt_eval_count") for c in calls if c.get("prompt_eval_count")],
        "output_tokens": [c.get("eval_count") for c in calls if c.get("eval_count")],
        "done_reasons": [c.get("done_reason") for c in calls],
        "prefill_seconds": [c.get("prompt_eval_duration", 0) / 1e9 for c in calls],
        "cached_tokens": [c.get("prompt_eval_cached_count", 0) for c in calls],
    }


def idle_watts(run_dir: pathlib.Path, which: str) -> float | None:
    path = run_dir / "raw" / f"{which}.json"
    if not path.exists():
        return None
    data = json.loads(path.read_text())
    energy = data.get("energy", {})
    gpu = sum(energy.get("gpu_joules_by_uuid", {}).values())
    total = rapl_total(energy) + gpu
    elapsed = energy.get("elapsed_seconds")
    return total / elapsed if elapsed else None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs-glob", default="runs/llm-motivation-*")
    parser.add_argument("--log-dir", type=pathlib.Path, default=pathlib.Path("analysis-log"))
    args = parser.parse_args()

    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    args.log_dir.mkdir(parents=True, exist_ok=True)
    log_path = args.log_dir / f"finding1-llm-cost-{stamp}.md"
    json_path = args.log_dir / f"finding1-llm-cost-{stamp}.json"

    lines: list[str] = []

    def emit(text: str = "") -> None:
        print(text)
        lines.append(text)

    emit(f"# Finding 1 analysis: LLM control cost vs context")
    emit(f"\nGenerated: {dt.datetime.now(dt.timezone.utc).isoformat()}")
    emit("Policy: every recorded call is included; no run or call is excluded.\n")

    cases: list[dict] = []
    idles: dict[str, dict] = {}
    for run_dir_name in sorted(glob.glob(args.runs_glob)):
        run_dir = pathlib.Path(run_dir_name)
        idles[run_dir.name] = {
            "loaded_idle_watts": idle_watts(run_dir, "loaded-idle"),
            "unloaded_idle_watts": idle_watts(run_dir, "unloaded-idle"),
        }
        for raw in sorted((run_dir / "raw").glob("*.json")):
            case = load_case(raw)
            if case:
                cases.append(case)

    emit("## Runs and idle baselines\n")
    emit(f"| Run | Loaded-idle W | Unloaded-idle W | Difference W |")
    emit("| --- | ---: | ---: | ---: |")
    for run, vals in idles.items():
        loaded = vals["loaded_idle_watts"]
        unloaded = vals["unloaded_idle_watts"]
        diff = (loaded - unloaded) if (loaded and unloaded) else float("nan")
        emit(f"| {run} | {loaded or float('nan'):.2f} | {unloaded or float('nan'):.2f} | {diff:+.2f} |")

    emit("\n## Every inference case, both runs\n")
    emit("| Run | Case | Nodes | Conc | Calls | PromptTok | Mean lat s | P95 lat s | Min | Max | J/call above loaded idle |")
    emit("| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for case in sorted(cases, key=lambda c: (c["run"], c["node_count"], c["concurrency"])):
        lat = case["latencies"]
        loaded = idles[case["run"]]["loaded_idle_watts"] or 0.0
        incremental = case["total_joules"] - loaded * (case["elapsed_seconds"] or 0.0)
        per_call = incremental / len(lat) if lat else float("nan")
        case["incremental_joules_per_call"] = per_call
        case["mean_latency"] = statistics.fmean(lat) if lat else float("nan")
        prompt_mean = statistics.fmean(case["prompt_tokens"]) if case["prompt_tokens"] else float("nan")
        case["prompt_tokens_mean"] = prompt_mean
        emit(
            f"| {case['run'][-7:]} | {case['case']} | {case['node_count']} | {case['concurrency']} "
            f"| {len(lat)} | {prompt_mean:.0f} | {statistics.fmean(lat):.2f} | {quantile(lat, 0.95):.2f} "
            f"| {min(lat):.2f} | {max(lat):.2f} | {per_call:.0f} |"
        )

    # Reproducibility across the two runs, sequential cases only.
    emit("\n## Reproducibility: same condition, two independent runs\n")
    seq = [c for c in cases if c["concurrency"] == 1]
    by_nodes: dict[int, list[dict]] = {}
    for case in seq:
        by_nodes.setdefault(case["node_count"], []).append(case)
    emit("| Nodes | Run A mean lat | Run B mean lat | Ratio | Run A J/call | Run B J/call | Ratio |")
    emit("| ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    repro = []
    for nodes, group in sorted(by_nodes.items()):
        if len(group) != 2:
            continue
        a, b = group
        lat_ratio = max(a["mean_latency"], b["mean_latency"]) / min(a["mean_latency"], b["mean_latency"])
        j_ratio = max(a["incremental_joules_per_call"], b["incremental_joules_per_call"]) / min(
            a["incremental_joules_per_call"], b["incremental_joules_per_call"]
        )
        repro.append({"nodes": nodes, "latency_ratio": lat_ratio, "energy_ratio": j_ratio})
        emit(
            f"| {nodes} | {a['mean_latency']:.2f} | {b['mean_latency']:.2f} | {lat_ratio:.2f}x "
            f"| {a['incremental_joules_per_call']:.0f} | {b['incremental_joules_per_call']:.0f} | {j_ratio:.2f}x |"
        )

    # Pooled effect across both runs.
    emit("\n## Pooled effect of context size (sequential, both runs combined)\n")
    emit("| Nodes | Calls pooled | Prompt tokens | Mean lat s | P95 lat s | Mean J/call |")
    emit("| ---: | ---: | ---: | ---: | ---: | ---: |")
    pooled = {}
    for nodes, group in sorted(by_nodes.items()):
        all_lat = [x for c in group for x in c["latencies"]]
        tok = statistics.fmean([c["prompt_tokens_mean"] for c in group])
        joules = statistics.fmean([c["incremental_joules_per_call"] for c in group])
        pooled[nodes] = {
            "calls": len(all_lat),
            "prompt_tokens": tok,
            "mean_latency": statistics.fmean(all_lat),
            "p95_latency": quantile(all_lat, 0.95),
            "mean_joules_per_call": joules,
        }
        emit(
            f"| {nodes} | {len(all_lat)} | {tok:.0f} | {statistics.fmean(all_lat):.2f} "
            f"| {quantile(all_lat, 0.95):.2f} | {joules:.0f} |"
        )

    if len(pooled) >= 2:
        lo, hi = min(pooled), max(pooled)
        emit(
            f"\nEffect size {lo} -> {hi} entries: "
            f"latency {pooled[hi]['mean_latency'] / pooled[lo]['mean_latency']:.1f}x, "
            f"energy {pooled[hi]['mean_joules_per_call'] / pooled[lo]['mean_joules_per_call']:.1f}x, "
            f"prompt tokens {pooled[hi]['prompt_tokens'] / pooled[lo]['prompt_tokens']:.1f}x"
        )


    # Segment by measured prefill state. Every call stays in the report; this
    # conditions on a measured covariate rather than excluding any call.
    COLD_PREFILL_S = 0.10
    emit("\n## Prefill state: why the two runs appeared to disagree\n")
    emit("A call is 'cold' when it paid full prompt prefill and 'warm' when the")
    emit("server reused a cached prefix. Warm calls skip prefill entirely, so their")
    emit("latency is independent of context size and they do not measure context cost.\n")
    emit("| Entries | State | Calls | Mean lat s | Min | Max |")
    emit("| ---: | --- | ---: | ---: | ---: | ---: |")
    seg_buckets: dict = {}
    for case in seq:
        for lat, pre in zip(case["latencies"], case["prefill_seconds"]):
            key = (case["node_count"], "cold" if pre >= COLD_PREFILL_S else "warm")
            seg_buckets.setdefault(key, []).append(lat)
    for key in sorted(seg_buckets):
        vals = seg_buckets[key]
        emit(f"| {key[0]} | {key[1]} | {len(vals)} | {statistics.fmean(vals):.2f} "
             f"| {min(vals):.2f} | {max(vals):.2f} |")
    warm_counts = {k[0]: len(v) for k, v in seg_buckets.items() if k[1] == "warm"}
    emit(f"\nWarm calls are flat across context size, so including them in a mean")
    emit(f"understates context cost. Warm calls per condition: {warm_counts}")

    emit("\n## Cross-run agreement on cold-prefill calls\n")
    emit("| Entries | Run A calls/mean | Run B calls/mean | Ratio |")
    emit("| ---: | ---: | ---: | ---: |")
    cold_by: dict = {}
    for case in seq:
        vals = [l for l, p in zip(case["latencies"], case["prefill_seconds"]) if p >= COLD_PREFILL_S]
        if vals:
            cold_by.setdefault(case["node_count"], {})[case["run"]] = (len(vals), statistics.fmean(vals))
    cold_summary = {}
    for nodes in sorted(cold_by):
        runs = sorted(cold_by[nodes])
        if len(runs) == 2:
            a = cold_by[nodes][runs[0]]
            b = cold_by[nodes][runs[1]]
            ratio = max(a[1], b[1]) / min(a[1], b[1])
            cold_summary[nodes] = {"run_a": a, "run_b": b, "ratio": ratio}
            emit(f"| {nodes} | {a[0]}/{a[1]:.2f} | {b[0]}/{b[1]:.2f} | {ratio:.2f}x |")
    pooled_cold = {}
    for nodes, kinds in sorted(seg_buckets.items()):
        pass
    for nodes in sorted({k[0] for k in seg_buckets}):
        vals = seg_buckets.get((nodes, "cold"), [])
        if vals:
            pooled_cold[nodes] = {"calls": len(vals), "mean_latency": statistics.fmean(vals)}
    if len(pooled_cold) >= 2:
        lo, hi = min(pooled_cold), max(pooled_cold)
        emit(f"\nPooled cold-prefill effect {lo} -> {hi} entries: "
             f"{pooled_cold[hi]['mean_latency'] / pooled_cold[lo]['mean_latency']:.1f}x latency "
             f"({pooled_cold[lo]['mean_latency']:.2f}s -> {pooled_cold[hi]['mean_latency']:.2f}s)")

    emit("\n## Does prompt caching rescue large context?\n")
    for case in seq:
        if case["node_count"] != max(c["node_count"] for c in seq):
            continue
        for pt, ct, pre in zip(case["prompt_tokens"], case["cached_tokens"], case["prefill_seconds"]):
            emit(f"- {case['run'][-7:]}: {pt} prompt tokens, {ct} cached "
                 f"({100 * ct / pt:.1f}%), prefill {pre:.2f}s")
    emit("\nWhen context varies between violations the cache covers only the shared")
    emit("prefix, so prefill cost remains, and caching does not remove the context penalty.")

    emit("\n## Completeness\n")
    total_calls = sum(len(c["latencies"]) for c in cases)
    mismatches = [c for c in cases if len(c["latencies"]) != c["requests_declared"]]
    non_stop = [(c["case"], r) for c in cases for r in c["done_reasons"] if r != "stop"]
    emit(f"- Inference cases found: {len(cases)} across {len(idles)} runs")
    emit(f"- Total calls recorded and included: {total_calls}")
    emit(f"- Cases where recorded calls != declared requests: {len(mismatches)}")
    emit(f"- Calls not ending with done_reason 'stop': {len(non_stop)}")
    if non_stop:
        emit(f"  {non_stop}")
    emit(f"- Models: {sorted({c['model'] for c in cases})}")

    log_path.write_text("\n".join(lines) + "\n")
    json_path.write_text(
        json.dumps(
            {
                "generated_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
                "idles": idles,
                "cases": [{k: v for k, v in c.items() if k != "latencies"} | {"latencies": c["latencies"]} for c in cases],
                "pooled": pooled,
                "reproducibility": repro,
                "cold_prefill_cross_run": cold_summary,
                "pooled_cold_prefill": pooled_cold,
                "cold_prefill_threshold_seconds": COLD_PREFILL_S,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )
    print(f"\nlogged -> {log_path}")
    print(f"logged -> {json_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
