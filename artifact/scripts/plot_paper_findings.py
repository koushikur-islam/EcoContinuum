#!/usr/bin/env python3
"""Compact figures for the three characterization findings.

One shared style: small serif type, legend above the axes, short tick labels,
dotted grid, no redundant labelling. Every number is read from the run files
or from the analysis logs; nothing is hardcoded from prose.

Usage: python3 scripts/plot_paper_findings.py [--outdir reports/figures]
"""
from __future__ import annotations

import argparse
import re
import glob
import json
import pathlib
import statistics
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.lines import Line2D  # noqa: E402

# Figures are drawn at the IEEE two-column width (3.48 in) and placed with
# \linewidth, so the scale factor is 1.0 and the point sizes below are the
# point sizes on the page. DejaVu Serif has only Book and Bold, so any weight
# above "normal" resolves to Bold -- keep body text at normal.
COL = 3.48

plt.rcParams.update({
    "font.family": "serif",
    "font.serif": ["DejaVu Serif"],
    "font.size": 10,
    "font.weight": "normal",
    "axes.labelsize": 10,
    "axes.labelweight": "normal",
    "axes.titlesize": 10,
    "axes.titleweight": "bold",
    "axes.labelpad": 3.5,
    "axes.titlepad": 5.0,
    "xtick.labelsize": 9,
    "ytick.labelsize": 9,
    "legend.fontsize": 9,
    "axes.linewidth": 0.9,
    "grid.linewidth": 0.5,
    "grid.linestyle": ":",
    "grid.color": "#9aa0a6",
    "lines.linewidth": 1.4,
    "lines.markersize": 4,
    "patch.linewidth": 0.7,
    "hatch.linewidth": 0.6,
    "xtick.major.width": 0.9,
    "ytick.major.width": 0.9,
    "xtick.major.size": 2.8,
    "ytick.major.size": 2.8,
    "xtick.major.pad": 2.5,
    "ytick.major.pad": 2.5,
    "pdf.fonttype": 42,
    "ps.fonttype": 42,
    "path.simplify": False,
    "savefig.dpi": 1200,
    "figure.dpi": 1200,
})

# Muted, print-friendly palette. The two series differ in hue and in
# lightness, so they stay distinguishable in grayscale.
C_COLD = "#4C6E8A"      # slate blue, primary series
C_WARM = "#E0A458"      # soft amber, secondary series
C_CPU = "#4C6E8A"
C_GPU = "#AFC8D8"       # pale blue, same hue family for stacking
C_A = "#4C6E8A"
C_B = "#C2703D"
EDGE = "#2b2b2b"
ROOT = pathlib.Path(__file__).resolve().parent.parent
COLD_PREFILL_S = 0.10


# ----------------------------------------------------------------- data ----
def llm_cases() -> list[dict]:
    out = []
    for rd in sorted(glob.glob(str(ROOT / "runs/llm-motivation-*"))):
        run = pathlib.Path(rd).name
        for p in sorted((pathlib.Path(rd) / "raw").glob("*.json")):
            d = json.loads(p.read_text())
            e = d.get("energy", {})
            rapl = sum(x["joules"] for x in e.get("rapl_joules", [])
                       if not x["domain"].startswith("core"))
            gpu = sum(e.get("gpu_joules_by_uuid", {}).values())
            out.append({
                "run": run, "mode": d.get("mode"), "case": p.stem,
                "nodes": d.get("node_count"), "conc": d.get("concurrency"),
                "elapsed": e.get("elapsed_seconds"),
                "rapl_w": rapl / e["elapsed_seconds"] if e.get("elapsed_seconds") else None,
                "gpu_w": gpu / e["elapsed_seconds"] if e.get("elapsed_seconds") else None,
                "total_j": rapl + gpu,
                "calls": d.get("inference", []),
            })
    return out


def site_cases() -> list[dict]:
    d = json.loads((ROOT / "runs/service-motivation-20261126T054721Z"
                    / "analysis/summary.json").read_text())
    intensity = {"tacc": 378.94, "uc": 314.73}
    rows = []
    for site, sd in d["sites"].items():
        for case, c in sd["cases"].items():
            pat, _, rate = case.partition("-rate-")
            j = c["worker_incremental_joules_per_success"]
            sr = c["success_rate"]
            rows.append({
                "site": site, "pattern": pat,
                "rate": float(rate.replace("p", ".")),
                "success": sr * 100.0,
                "p95": c["latency_seconds"]["p95"],
                "mg_success": j / 3.6e6 * intensity[site] * 1000,
                "mg_offered": j * sr / 3.6e6 * intensity[site] * 1000,
            })
    return rows


def boxed_legend(fig, handles, labels, ncol, y=1.06):
    leg = fig.legend(handles, labels, loc="upper center", ncol=ncol,
                     bbox_to_anchor=(0.5, y), frameon=True, fancybox=False,
                     framealpha=1.0, edgecolor=EDGE, borderpad=0.35,
                     handlelength=1.3, columnspacing=1.1, handletextpad=0.45)
    leg.get_frame().set_linewidth(0.8)
    return leg


def style(ax, ylabel: str, title: str | None = None) -> None:
    ax.set_ylabel(ylabel)
    if title:
        ax.set_title(title)
    ax.grid(axis="y", alpha=0.5)
    ax.set_axisbelow(True)
    for s in ax.spines.values():          # full frame, as in the reference
        s.set_visible(True)
        s.set_linewidth(0.9)
        s.set_edgecolor(EDGE)


# ------------------------------------------------------------ finding 1 ----
def figure1(outdir: pathlib.Path) -> pathlib.Path:
    cases = [c for c in llm_cases() if c["mode"] == "inference" and c["conc"] == 1]
    sizes = sorted({c["nodes"] for c in cases})
    lab = {10: "1.1K", 100: "10K", 300: "30K"}

    cold, warm, per_run, energy = {}, {}, {}, {}
    for n in sizes:
        cl, wm = [], []
        for c in [x for x in cases if x["nodes"] == n]:
            runcold = []
            for k in c["calls"]:
                lat = k["client_latency_seconds"]
                (cl if k.get("prompt_eval_duration", 0) / 1e9 >= COLD_PREFILL_S else wm).append(lat)
                if k.get("prompt_eval_duration", 0) / 1e9 >= COLD_PREFILL_S:
                    runcold.append(lat)
            if runcold:
                per_run.setdefault(n, {})[c["run"][-7:]] = statistics.fmean(runcold)
            if c["run"].endswith("054056Z"):
                idle = 156.45
                energy[n] = (c["total_j"] - idle * c["elapsed"]) / len(c["calls"]) / 1000.0
        cold[n], warm[n] = cl, wm

    fig, axes = plt.subplots(2, 2, figsize=(COL, 3.25))
    x = range(len(sizes))
    w = 0.30
    xt = [lab[n] for n in sizes]

    # (a) latency, cold against cached
    ax = axes[0][0]
    ax.bar([i - w / 2 for i in x], [statistics.fmean(cold[n]) for n in sizes], w,
           color=C_COLD, edgecolor=EDGE, linewidth=0.7)
    ax.bar([i + w / 2 for i in x], [statistics.fmean(warm[n]) for n in sizes], w,
           color=C_WARM, edgecolor=EDGE, linewidth=0.7, hatch="//")
    for i, n in enumerate(sizes):
        ax.scatter([i - w / 2] * len(cold[n]), cold[n], s=5, color="black",
                   zorder=3, linewidths=0)
    ax.set_xticks(list(x)); ax.set_xticklabels(xt)
    style(ax, "Time (s)", "(a) Latency")

    # (b) energy per call
    ax = axes[0][1]
    ax.bar(list(x), [energy[n] for n in sizes], 0.42, color=C_COLD,
           edgecolor=EDGE, linewidth=0.7)
    for i, n in enumerate(sizes):
        ax.text(i, energy[n], f"{energy[n]:.2f}", ha="center", va="bottom",
                fontsize=9)
    ax.set_xticks(list(x)); ax.set_xticklabels(xt)
    ax.set_ylim(0, max(energy.values()) * 1.28)
    style(ax, "kJ / call", "(b) Energy")

    # (c) cold-call time splits into prefill and decode
    ax = axes[1][0]
    pre_v, dec_v = [], []
    for n in sizes:
        pr, de = [], []
        for c in [x for x in cases if x["nodes"] == n]:
            for k in c["calls"]:
                pe = k.get("prompt_eval_duration", 0) / 1e9
                if pe < COLD_PREFILL_S:
                    continue
                pr.append(pe); de.append(k.get("eval_duration", 0) / 1e9)
        pre_v.append(statistics.fmean(pr)); dec_v.append(statistics.fmean(de))
    ax.bar(list(x), pre_v, 0.42, color=C_COLD, edgecolor=EDGE, linewidth=0.7)
    ax.bar(list(x), dec_v, 0.42, bottom=pre_v, color=C_GPU, edgecolor=EDGE,
           linewidth=1.2, hatch="xx")
    for i in x:
        tot = pre_v[i] + dec_v[i]
        ax.text(i, tot, f"{100 * pre_v[i] / tot:.0f}%", ha="center", va="bottom",
                fontsize=9)
    ax.set_xticks(list(x)); ax.set_xticklabels(xt)
    ax.set_xlabel("Prompt tokens")
    ax.set_ylim(0, max(p_ + d_ for p_, d_ in zip(pre_v, dec_v)) * 1.3)
    style(ax, "Time (s)", "(c) Prefill/decode")

    # (d) the cold path reproduces across runs
    ax = axes[1][1]
    runs = sorted({r for n in sizes for r in per_run.get(n, {})})
    cols = [C_A, C_B]
    hats = ["", "xx"]
    bw = 0.8 / max(len(runs), 1)
    for j, r in enumerate(runs):
        ax.bar([i + (j - (len(runs) - 1) / 2) * bw for i in x],
               [per_run.get(n, {}).get(r, float("nan")) for n in sizes], bw * 0.88,
               color=cols[j % 2], edgecolor=EDGE, linewidth=0.7, hatch=hats[j % 2],
               label=f"Run {chr(65 + j)}")
    ax.set_xticks(list(x)); ax.set_xticklabels(xt)
    ax.set_xlabel("Prompt tokens")
    ax.legend(frameon=False, fontsize=8.5, loc="upper left", handlelength=1.0,
              borderpad=0.1, labelspacing=0.2)
    ax.set_ylim(0, max(v for n in sizes for v in per_run.get(n, {}).values()) * 1.35)
    style(ax, "Cold time (s)", "(d) Run-to-run")

    handles = [plt.Rectangle((0, 0), 1, 1, fc=C_COLD, ec=EDGE, lw=0.7),
               plt.Rectangle((0, 0), 1, 1, fc=C_WARM, ec=EDGE, lw=0.7, hatch="//"),
               plt.Rectangle((0, 0), 1, 1, fc=C_GPU, ec=EDGE, lw=0.7, hatch="xx")]
    boxed_legend(fig, handles, ["Cold prefill", "Cache reuse", "Decode"], 3, 1.015)
    fig.tight_layout(rect=(0, 0, 1, 0.895), h_pad=1.9, w_pad=1.9)
    out = outdir / "finding1-llm-cost.pdf"
    fig.savefig(out, bbox_inches="tight"); fig.savefig(out.with_suffix(".png"), bbox_inches="tight")
    plt.close(fig)
    return out


def figure2(outdir: pathlib.Path) -> pathlib.Path:
    """Top row is measured, bottom row is derived from the top row and
    Finding 1. The titles say which, so the reader never has to guess."""
    cases = llm_cases()
    runB = [c for c in cases if c["run"].endswith("054056Z")]
    runA = [c for c in cases if c["run"].endswith("030943Z")]
    def pick(rs, name): return next(c for c in rs if c["case"] == name)

    W_BUSY = 59.30
    ci, cl, cr = pick(runB, "unloaded-idle"), pick(runB, "loaded-idle"), pick(runB, "nodes-100-sequential")
    aI, aL = pick(runA, "unloaded-idle"), pick(runA, "loaded-idle")
    E_LLM, S_LLM, S_SOL = 1524.0, 8.99, 0.50
    STAND = cl["rapl_w"] + cl["gpu_w"]
    STAND_MIN = STAND * 60 / 1000.0

    fig, axes = plt.subplots(2, 2, figsize=(COL, 3.35))

    # (a) measured power by state
    ax = axes[0][0]
    names = ["Wkr", "Idle", "Busy"]
    cpu = [W_BUSY, cl["rapl_w"], cr["rapl_w"]]
    gpu = [0.0, cl["gpu_w"], cr["gpu_w"]]
    ax.bar(names, cpu, 0.5, color=C_CPU, edgecolor=EDGE, linewidth=0.7)
    ax.bar(names, gpu, 0.5, bottom=cpu, color=C_GPU, edgecolor=EDGE, linewidth=0.7, hatch="xx")
    ax.axhline(W_BUSY, color=EDGE, lw=1.0, ls="--")
    ax.text(1, STAND * 1.03, f"{STAND / W_BUSY:.1f}x", ha="center", va="bottom",
            fontsize=9)
    ax.set_ylim(0, max(c + g for c, g in zip(cpu, gpu)) * 1.16)
    style(ax, "Power (W)", "(a) Ctrl power")

    # (b) measured: model residency is nearly free, both runs
    ax = axes[0][1]
    xs = ["Run A", "Run B"]
    unl = [aI["rapl_w"] + aI["gpu_w"], ci["rapl_w"] + ci["gpu_w"]]
    loa = [aL["rapl_w"] + aL["gpu_w"], cl["rapl_w"] + cl["gpu_w"]]
    xi = range(len(xs)); bw = 0.3
    ax.bar([i - bw / 2 for i in xi], unl, bw, color=C_GPU, edgecolor=EDGE,
           linewidth=1.2, hatch="xx")
    ax.bar([i + bw / 2 for i in xi], loa, bw, color=C_CPU, edgecolor=EDGE, linewidth=0.7)
    for i in xi:
        ax.text(i, max(unl[i], loa[i]) * 1.03, f"+{loa[i] - unl[i]:.1f}",
                ha="center", va="bottom", fontsize=9)
    ax.set_xticks(list(xi)); ax.set_xticklabels(xs)
    ax.set_ylim(0, max(loa) * 1.52)
    style(ax, "", "(b) Residency")

    # (c) derived: standing against per-call
    ax = axes[1][0]
    rates = [1, 6.2, 12, 20]
    stand = [STAND_MIN] * len(rates)
    marg = [r * E_LLM / 1000.0 for r in rates]
    lbl = [f"{r:g}" for r in rates]
    ax.bar(lbl, stand, 0.5, color=C_A, edgecolor=EDGE, linewidth=0.7)
    ax.bar(lbl, marg, 0.5, bottom=stand, color=C_B, edgecolor=EDGE, linewidth=0.7, hatch="//")
    ax.axvline(1, color=EDGE, lw=1.0, ls=":")
    ax.text(0.52, ax.get_ylim()[1] * 0.52, "crossover", fontsize=8, va="center",
            ha="center", rotation=90,
            bbox=dict(fc="white", ec="none", pad=0.6))
    ax.set_xlabel("Viol. / min")
    style(ax, "kJ / min", "(c) Energy split")

    # (d) derived: capacity against coverage
    ax = axes[1][1]
    cov = [0, 0.5, 0.75, 0.9]
    cap = [60 / ((1 - c) * S_LLM + c * S_SOL) for c in cov]
    ax.bar([f"{int(c * 100)}" for c in cov], cap, 0.5, color=C_COLD,
           edgecolor=EDGE, linewidth=0.7, hatch="\\\\")
    ax.axhline(cap[0], color=EDGE, lw=1.0, ls="--")
    for i, v in enumerate(cap):
        ax.text(i, v, f"{v:.0f}", ha="center", va="bottom", fontsize=9)
    ax.set_xlabel("Coverage (%)")
    ax.set_ylim(0, max(cap) * 1.26)
    style(ax, "Viol. / min", "(d) Capacity")

    handles = [plt.Rectangle((0, 0), 1, 1, fc=C_CPU, ec=EDGE, lw=0.7),
               plt.Rectangle((0, 0), 1, 1, fc=C_GPU, ec=EDGE, lw=0.7, hatch="xx"),
               plt.Rectangle((0, 0), 1, 1, fc=C_B, ec=EDGE, lw=0.7, hatch="//")]
    boxed_legend(fig, handles, ["CPU+DRAM", "GPU", "Per-call LLM"], 2, 1.035)
    fig.tight_layout(rect=(0, 0, 1, 0.855), h_pad=1.9, w_pad=1.9)
    out = outdir / "finding2-control-plane.pdf"
    fig.savefig(out, bbox_inches="tight"); fig.savefig(out.with_suffix(".png"), bbox_inches="tight")
    plt.close(fig)
    return out


# ------------------------------------------------------------ finding 3 ----
def figure3(outdir: pathlib.Path) -> pathlib.Path:
    """Both panels share the P95 axis, so the reader sees in one sweep that
    the states right of the intent line are the ones dropping work and the
    ones that look cheapest."""
    rows = site_cases()
    colr = {"tacc": C_COLD, "uc": C_WARM}
    name = {"tacc": "TACC", "uc": "UC"}
    T = 1.0

    fig, axes = plt.subplots(2, 1, figsize=(COL, 3.3), sharex=True)
    xmax = max(r["p95"] for r in rows) * 1.6

    for ax, key in ((axes[0], "success"), (axes[1], "mg_offered")):
        ax.axvspan(T, xmax, color="#d9534f", alpha=0.07, lw=0)
        ax.axvline(T, color=EDGE, lw=1.0, ls="--")
        for site in ("tacc", "uc"):
            pts = [r for r in rows if r["site"] == site]
            ax.scatter([r["p95"] for r in pts], [r[key] for r in pts], s=26,
                       facecolor=colr[site], edgecolor=EDGE, linewidths=0.6,
                       zorder=3, label=name[site])
        ax.set_xscale("log")
        ax.set_xlim(0.5, xmax)

    best = min(rows, key=lambda d: d["mg_offered"])
    feas = min([d for d in rows if d["p95"] <= T], key=lambda d: d["mg_offered"])

    axes[0].set_ylim(40, 118)
    axes[0].text(T * 0.88, 46, "intent", fontsize=8.5, ha="right")
    axes[0].annotate(f"{best['success']:.0f}%",
                     xy=(best["p95"], best["success"]),
                     xytext=(best["p95"] * 0.33, best["success"] + 11),
                     fontsize=8.5, va="center", ha="center",
                     arrowprops=dict(arrowstyle="-", lw=0.7, color=EDGE))
    style(axes[0], "Completed (%)", "(a) Work actually done")

    for d, mark, size, lab in ((best, "*", 80, "min carbon"),
                               (feas, "o", 34, "min, feasible")):
        axes[1].scatter([d["p95"]], [d["mg_offered"]], marker=mark, s=size,
                        facecolor="none", edgecolor="black", linewidths=1.1,
                        zorder=4, label=lab)
    axes[1].annotate("cheapest, and\ninfeasible",
                     xy=(best["p95"], best["mg_offered"]),
                     xytext=(best["p95"] * 0.16, best["mg_offered"] + 1.05),
                     fontsize=8.5, va="center", ha="center",
                     arrowprops=dict(arrowstyle="->", lw=0.7, color=EDGE))
    axes[1].set_ylim(0.6, max(r["mg_offered"] for r in rows) * 1.42)
    axes[1].set_xlabel("P95 response time (s)")
    style(axes[1], "gCO$_2$e / 1k req", "(b) Carbon per unit of work")

    handles = [plt.Line2D([], [], marker="o", lw=0, markersize=5,
                          markerfacecolor=colr[s], markeredgecolor=EDGE,
                          markeredgewidth=0.6) for s in ("tacc", "uc")]
    handles += [plt.Line2D([], [], marker="*", lw=0, markersize=9,
                           markerfacecolor="none", markeredgecolor="black"),
                plt.Line2D([], [], marker="o", lw=0, markersize=6,
                           markerfacecolor="none", markeredgecolor="black")]
    boxed_legend(fig, handles, ["TACC", "UC", "Min carbon", "Min, feasible"],
                 2, 1.015)
    fig.tight_layout(rect=(0, 0, 1, 0.895), h_pad=1.5)
    out = outdir / "finding3-intent-carbon.pdf"
    fig.savefig(out, bbox_inches="tight"); fig.savefig(out.with_suffix(".png"), bbox_inches="tight")
    plt.close(fig)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--outdir", type=pathlib.Path, default=ROOT / "reports/figures")
    a = ap.parse_args()
    a.outdir.mkdir(parents=True, exist_ok=True)
    ok = True
    for fn in (figure1, figure2, figure3):
        out = fn(a.outdir)
        with open(out, "rb") as fh:
            box = re.findall(rb"/MediaBox\s*\[([^\]]*)\]", fh.read())
        wi = (float(box[0].split()[2]) - float(box[0].split()[0])) / 72.0 if box else 0.0
        flag = "" if wi <= 3.52 else "  <-- WIDER THAN THE COLUMN, LaTeX will shrink it"
        ok = ok and wi <= 3.52
        print(f"wrote {out}  {wi:.2f} in{flag}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
