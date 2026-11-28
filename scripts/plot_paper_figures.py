#!/usr/bin/env python3
"""Generate compact, paper-ready motivation figures from recorded runs.

The figures deliberately use only values stored in the run summaries.  They do
not add error bars because the current characterization contains multiple calls
within one controlled run, not repeated independent experimental runs.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import matplotlib as mpl
import matplotlib.pyplot as plt
import numpy as np


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LLM = ROOT / "runs/llm-motivation-20261126T054056Z/analysis/summary.json"
DEFAULT_SERVICE = ROOT / "runs/service-motivation-20261126T054721Z/analysis/summary.json"
DEFAULT_COMPARISON = (
    ROOT / "runs/motivation-comparison-20261126T061000Z/analysis/energy-comparison.json"
)
DEFAULT_OUTPUT = ROOT / "reports/figures"

BLUE = "#3B5B92"
ORANGE = "#D97706"
GREEN = "#3F7D58"
PURPLE = "#7656A5"
GRAY = "#707070"
LIGHT_GRAY = "#D5D5D5"
BLACK = "#222222"


def load_json(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def configure_style() -> None:
    mpl.rcParams.update(
        {
            "font.family": "serif",
            "font.serif": [
                "Times New Roman",
                "Times",
                "Nimbus Roman",
                "DejaVu Serif",
            ],
            "font.size": 7.0,
            "axes.labelsize": 7.0,
            "axes.titlesize": 7.2,
            "legend.fontsize": 6.2,
            "xtick.labelsize": 6.5,
            "ytick.labelsize": 6.5,
            "axes.linewidth": 0.65,
            "xtick.major.width": 0.6,
            "ytick.major.width": 0.6,
            "xtick.major.size": 2.5,
            "ytick.major.size": 2.5,
            "grid.color": LIGHT_GRAY,
            "grid.linewidth": 0.45,
            "grid.linestyle": ":",
            "legend.frameon": False,
            "pdf.fonttype": 42,
            "ps.fonttype": 42,
            "savefig.bbox": "tight",
            "savefig.pad_inches": 0.02,
        }
    )


def polish_axis(ax: plt.Axes, *, grid: bool = True) -> None:
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    if grid:
        ax.grid(axis="y")
        ax.set_axisbelow(True)


def panel_title(ax: plt.Axes, label: str, title: str) -> None:
    ax.set_title(f"({label}) {title}", loc="left", fontweight="bold", pad=2)


def save_figure(fig: plt.Figure, output_dir: Path, stem: str) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_dir / f"{stem}.pdf")
    fig.savefig(output_dir / f"{stem}.png", dpi=400)
    plt.close(fig)


def plot_controller_characterization(llm: dict, comparison: dict, output_dir: Path) -> None:
    cases = llm["cases"]
    sequential_keys = [
        "nodes-10-sequential",
        "nodes-100-sequential",
        "nodes-300-sequential",
    ]
    nodes = np.array([cases[key]["node_count"] for key in sequential_keys])
    latency_mean = np.array(
        [cases[key]["latency_seconds"]["mean"] for key in sequential_keys]
    )
    latency_p95 = np.array(
        [cases[key]["latency_seconds"]["p95"] for key in sequential_keys]
    )
    energy_kj = np.array(
        [cases[key]["incremental_joules_per_request"] / 1000 for key in sequential_keys]
    )

    serving_keys = [
        "nodes-100-sequential",
        "nodes-100-concurrency-4",
        "nodes-100-concurrency-8",
    ]
    serving_labels = ["Sequential", "4-way", "8-way"]
    serving_p95 = np.array(
        [cases[key]["latency_seconds"]["p95"] for key in serving_keys]
    )
    serving_energy = np.array(
        [cases[key]["incremental_joules_per_request"] / 1000 for key in serving_keys]
    )

    fig, axes = plt.subplots(1, 4, figsize=(7.12, 1.82))
    x = np.arange(len(nodes))

    ax = axes[0]
    mean_bars = ax.bar(
        x, latency_mean, width=0.58, color=BLUE, alpha=0.92, label="Mean"
    )
    p95_points = ax.scatter(
        x, latency_p95, marker="D", s=13, color=BLACK, zorder=3, label="P95"
    )
    ax.set_xticks(x, [str(n) for n in nodes])
    ax.set_xlabel("Continuum nodes")
    ax.set_ylabel("Decision latency (s)")
    panel_title(ax, "a", "Context scale")
    polish_axis(ax)
    ax.legend([mean_bars, p95_points], ["Mean", "P95"], loc="upper left")

    ax = axes[1]
    bars = ax.bar(x, energy_kj, width=0.58, color=ORANGE, alpha=0.92)
    ax.set_xticks(x, [str(n) for n in nodes])
    ax.set_xlabel("Continuum nodes")
    ax.set_ylabel("Energy/decision (kJ)")
    panel_title(ax, "b", "Control energy")
    polish_axis(ax)
    for bar, key in zip(bars, sequential_keys):
        eq = comparison["llm_cases"][key]["equivalent_service_requests"]
        label = f"{eq['minimum']:.0f}--{eq['maximum']:.0f}$\\times$"
        ax.text(
            bar.get_x() + bar.get_width() / 2,
            bar.get_height() + max(energy_kj) * 0.035,
            label,
            ha="center",
            va="bottom",
            fontsize=5.8,
        )
    ax.set_ylim(0, max(energy_kj) * 1.18)

    sx = np.arange(len(serving_labels))
    ax = axes[2]
    ax.bar(sx, serving_p95, width=0.58, color=PURPLE, alpha=0.92)
    ax.set_xticks(sx, serving_labels, rotation=18, ha="right")
    ax.set_ylabel("P95 latency (s)")
    panel_title(ax, "c", "Serving mode")
    polish_axis(ax)

    ax = axes[3]
    ax.bar(sx, serving_energy, width=0.58, color=GREEN, alpha=0.92)
    ax.set_xticks(sx, serving_labels, rotation=18, ha="right")
    ax.set_ylabel("Energy/decision (kJ)")
    panel_title(ax, "d", "Amortization")
    polish_axis(ax)

    fig.subplots_adjust(left=0.065, right=0.995, bottom=0.25, top=0.88, wspace=0.5)
    save_figure(fig, output_dir, "motivation-controller-characterization")


def plot_service_characterization(service: dict, output_dir: Path) -> None:
    sites = service["sites"]
    patterns = ["poisson", "gaussian", "bursty"]
    pattern_labels = ["Poisson", "Gaussian", "Bursty"]
    high_keys = [f"{pattern}-rate-4p0" for pattern in patterns]

    def metric(site: str, key: str, *path: str) -> float:
        value = sites[site]["cases"][key]
        for component in path:
            value = value[component]
        return float(value)

    p95 = {
        site: np.array([metric(site, key, "latency_seconds", "p95") for key in high_keys])
        for site in ("tacc", "uc")
    }
    success = {
        site: np.array([metric(site, key, "success_rate") * 100 for key in high_keys])
        for site in ("tacc", "uc")
    }
    energy = {
        site: np.array(
            [metric(site, key, "worker_incremental_joules_per_success") for key in high_keys]
        )
        for site in ("tacc", "uc")
    }

    rates = [0.2, 1.0, 4.0]
    ratio_by_pattern: dict[str, list[float]] = {}
    for pattern in patterns:
        ratios = []
        for rate_key in ("0p2", "1p0", "4p0"):
            key = f"{pattern}-rate-{rate_key}"
            tacc_energy = metric("tacc", key, "worker_incremental_joules_per_success")
            uc_energy = metric("uc", key, "worker_incremental_joules_per_success")
            ratios.append(tacc_energy / uc_energy)
        ratio_by_pattern[pattern] = ratios

    # The worker profiles used the 23:50 UTC Electricity Maps readings.
    observed_ci_ratio = 314.73 / 392.86

    fig, axes = plt.subplots(1, 4, figsize=(7.12, 1.92))
    x = np.arange(len(patterns))
    width = 0.34

    def grouped_bars(ax: plt.Axes, values: dict[str, np.ndarray]) -> None:
        ax.bar(
            x - width / 2,
            values["tacc"],
            width,
            color=BLUE,
            hatch="///",
            edgecolor=BLACK,
            linewidth=0.35,
            label="TACC",
        )
        ax.bar(
            x + width / 2,
            values["uc"],
            width,
            color=ORANGE,
            hatch="...",
            edgecolor=BLACK,
            linewidth=0.35,
            label="UC",
        )
        ax.set_xticks(x, pattern_labels, rotation=18, ha="right")
        polish_axis(ax)

    ax = axes[0]
    grouped_bars(ax, p95)
    ax.set_ylabel("P95 latency (s)")
    panel_title(ax, "a", "Tail latency at 4 req/s")
    ax.legend(loc="upper left", ncol=1)

    ax = axes[1]
    grouped_bars(ax, success)
    ax.set_ylim(0, 105)
    ax.set_ylabel("Successful requests (%)")
    panel_title(ax, "b", "Completion at 4 req/s")

    ax = axes[2]
    grouped_bars(ax, energy)
    ax.set_ylabel("Energy/success (J)")
    panel_title(ax, "c", "Worker energy at 4 req/s")

    ax = axes[3]
    line_styles = {
        "poisson": (BLUE, "o", "-"),
        "gaussian": (GREEN, "s", "--"),
        "bursty": (PURPLE, "^", "-.")
    }
    for pattern, label in zip(patterns, pattern_labels):
        color, marker, style = line_styles[pattern]
        ax.plot(
            rates,
            ratio_by_pattern[pattern],
            color=color,
            marker=marker,
            linestyle=style,
            linewidth=1.0,
            markersize=3.2,
            label=label,
        )
    ax.axhline(
        observed_ci_ratio,
        color=BLACK,
        linestyle=":",
        linewidth=1.0,
        label="Observed grid ratio",
    )
    ax.set_xticks(rates, ["0.2", "1", "4"])
    ax.set_xlabel("Offered rate (req/s)")
    ax.set_ylabel(r"Break-even $I_{UC}/I_{TACC}$")
    ax.set_ylim(0.25, 0.9)
    panel_title(ax, "d", "Placement threshold")
    polish_axis(ax)
    ax.legend(loc="lower right", fontsize=5.3, handlelength=1.7)

    fig.subplots_adjust(left=0.065, right=0.995, bottom=0.27, top=0.88, wspace=0.53)
    save_figure(fig, output_dir, "motivation-service-characterization")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--llm-summary", type=Path, default=DEFAULT_LLM)
    parser.add_argument("--service-summary", type=Path, default=DEFAULT_SERVICE)
    parser.add_argument("--comparison", type=Path, default=DEFAULT_COMPARISON)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    configure_style()
    llm = load_json(args.llm_summary)
    service = load_json(args.service_summary)
    comparison = load_json(args.comparison)
    plot_controller_characterization(llm, comparison, args.output_dir)
    plot_service_characterization(service, args.output_dir)


if __name__ == "__main__":
    main()
