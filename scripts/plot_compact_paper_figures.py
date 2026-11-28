#!/usr/bin/env python3
"""Generate compact LowCarb/HolyDiver-style characterization figures."""

from __future__ import annotations

import json
from pathlib import Path

import matplotlib as mpl
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.patches import Patch
from matplotlib.lines import Line2D


ROOT = Path(__file__).resolve().parents[1]
LLM_RUN = ROOT / "runs/llm-motivation-20261126T054056Z"
SERVICE_SUMMARY = (
    ROOT / "runs/service-motivation-20261126T054721Z/analysis/summary.json"
)
OUTPUT_DIR = ROOT / "reports/figures"

BLUE = "#5B7FA6"
ORANGE = "#D67A4A"
SALMON = "#E9968A"
BLACK = "#202020"
GRID = "#D7D7D7"


def read_json(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def configure_style() -> None:
    mpl.rcParams.update(
        {
            "font.family": "serif",
            "font.serif": ["Times New Roman", "Times", "Nimbus Roman", "DejaVu Serif"],
            "font.size": 6.2,
            "axes.labelsize": 6.2,
            "axes.titlesize": 6.4,
            "legend.fontsize": 5.5,
            "xtick.labelsize": 5.6,
            "ytick.labelsize": 5.6,
            "axes.linewidth": 0.55,
            "xtick.major.width": 0.5,
            "ytick.major.width": 0.5,
            "xtick.major.size": 2.0,
            "ytick.major.size": 2.0,
            "grid.color": GRID,
            "grid.linewidth": 0.35,
            "grid.linestyle": ":",
            "legend.frameon": False,
            "pdf.fonttype": 42,
            "ps.fonttype": 42,
            "savefig.bbox": "tight",
            "savefig.pad_inches": 0.015,
        }
    )


def clean_axis(ax: plt.Axes) -> None:
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.grid(axis="y")
    ax.set_axisbelow(True)


def save(fig: plt.Figure, stem: str) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    fig.savefig(OUTPUT_DIR / f"{stem}.pdf")
    fig.savefig(OUTPUT_DIR / f"{stem}.png", dpi=500)
    plt.close(fig)


def latency_samples(case: str) -> np.ndarray:
    data = read_json(LLM_RUN / "raw" / f"{case}.json")
    return np.array([item["client_latency_seconds"] for item in data["inference"]])


def plot_llm_controller() -> None:
    summary = read_json(LLM_RUN / "analysis" / "summary.json")["cases"]

    context_cases = ["nodes-10-sequential", "nodes-100-sequential", "nodes-300-sequential"]
    context_labels = ["10", "100", "300"]
    concurrency_cases = [
        "nodes-100-sequential",
        "nodes-100-concurrency-4",
        "nodes-100-concurrency-8",
    ]
    concurrency_labels = ["1", "4", "8"]

    fig, axes = plt.subplots(2, 2, figsize=(3.42, 2.48), sharey="row")
    column_specs = [
        (context_cases, context_labels, "Context Size", "Continuum Nodes"),
        (concurrency_cases, concurrency_labels, "Request Concurrency", "Concurrent LLM Requests"),
    ]

    rng = np.random.default_rng(17)
    for col, (cases, labels, title, xlabel) in enumerate(column_specs):
        x = np.arange(len(cases))
        samples = [latency_samples(case) for case in cases]
        means = np.array([values.mean() for values in samples])
        energy = np.array(
            [summary[case]["incremental_joules_per_request"] / 1000 for case in cases]
        )

        ax = axes[0, col]
        ax.bar(x, means, width=0.56, color=BLUE, edgecolor=BLACK, linewidth=0.3)
        for idx, values in enumerate(samples):
            jitter = rng.uniform(-0.11, 0.11, size=len(values))
            ax.scatter(
                np.full(len(values), idx) + jitter,
                values,
                s=5.5,
                facecolors="none",
                edgecolors=BLACK,
                linewidths=0.45,
                zorder=3,
            )
        ax.set_title(title, pad=1.5)
        ax.set_xticks(x, labels)
        clean_axis(ax)

        ax = axes[1, col]
        ax.bar(x, energy, width=0.56, color=SALMON, edgecolor=BLACK, linewidth=0.3)
        ax.set_xticks(x, labels)
        ax.set_xlabel(xlabel, labelpad=1.5)
        clean_axis(ax)

    axes[0, 0].set_ylabel("LLM Decision\nLatency (s)")
    axes[1, 0].set_ylabel("LLM Inference Energy\n(kJ/decision)")
    axes[0, 0].set_ylim(0, 38)
    axes[1, 0].set_ylim(0, 6.5)

    legend_handles = [
        Patch(facecolor=BLUE, edgecolor=BLACK, linewidth=0.3, label="Mean"),
        Line2D(
            [0],
            [0],
            marker="o",
            linestyle="none",
            markerfacecolor="none",
            markeredgecolor=BLACK,
            markersize=3.3,
            label="Individual call",
        ),
    ]
    fig.legend(
        handles=legend_handles,
        loc="upper center",
        bbox_to_anchor=(0.5, 1.015),
        ncol=2,
        columnspacing=0.8,
        handletextpad=0.35,
    )
    fig.subplots_adjust(left=0.18, right=0.995, top=0.86, bottom=0.18, hspace=0.28, wspace=0.16)
    save(fig, "motivation-llm-controller-compact")


def plot_workload_carbon() -> None:
    data = read_json(SERVICE_SUMMARY)["sites"]
    patterns = ["poisson", "gaussian", "bursty"]
    titles = ["Poisson Arrivals", "Gaussian Arrivals", "Bursty Arrivals"]
    rate_keys = ["0p2", "1p0", "4p0"]
    rate_labels = ["0.2", "1", "4"]

    # Recorded Electricity Maps values used with the worker characterization.
    intensity = {"tacc": 392.86, "uc": 314.73}

    fig, axes = plt.subplots(3, 3, figsize=(3.42, 3.12), sharex="col", sharey="row")
    x = np.arange(len(rate_keys))
    width = 0.34

    for col, (pattern, title) in enumerate(zip(patterns, titles)):
        latency: dict[str, list[float]] = {"tacc": [], "uc": []}
        success: dict[str, list[float]] = {"tacc": [], "uc": []}
        carbon: dict[str, list[float]] = {"tacc": [], "uc": []}

        for site in ("tacc", "uc"):
            for rate_key in rate_keys:
                case = data[site]["cases"][f"{pattern}-rate-{rate_key}"]
                latency[site].append(case["latency_seconds"]["mean"])
                success[site].append(case["success_rate"] * 100)
                joules = case["worker_incremental_joules_per_success"]
                carbon[site].append(joules * intensity[site] / 3600)  # mgCO2e

        rows = [latency, success, carbon]
        for row, values in enumerate(rows):
            ax = axes[row, col]
            ax.bar(
                x - width / 2,
                values["tacc"],
                width,
                color=BLUE,
                hatch="///",
                edgecolor=BLACK,
                linewidth=0.3,
                label="TACC",
            )
            ax.bar(
                x + width / 2,
                values["uc"],
                width,
                color=ORANGE,
                hatch="...",
                edgecolor=BLACK,
                linewidth=0.3,
                label="UC",
            )
            ax.set_xticks(x, rate_labels)
            clean_axis(ax)
        axes[0, col].set_title(title, pad=1.5)
        axes[2, col].set_xlabel("Offered Load\n(requests/s)", labelpad=1.5)

    axes[0, 0].set_ylabel("Mean Service\nTime (s)")
    axes[1, 0].set_ylabel("Successful\nRequests (%)")
    axes[2, 0].set_ylabel("Operational Carbon\n(mgCO$_2$e/success)")
    axes[0, 0].set_ylim(0, 11.5)
    axes[1, 0].set_ylim(0, 105)
    axes[2, 0].set_ylim(0, 3.35)

    fig.legend(
        handles=[
            Patch(facecolor=BLUE, hatch="///", edgecolor=BLACK, linewidth=0.3, label="TACC"),
            Patch(facecolor=ORANGE, hatch="...", edgecolor=BLACK, linewidth=0.3, label="UC"),
        ],
        loc="upper center",
        bbox_to_anchor=(0.5, 1.01),
        ncol=2,
        columnspacing=0.8,
        handletextpad=0.35,
    )
    fig.subplots_adjust(left=0.22, right=0.995, top=0.89, bottom=0.15, hspace=0.16, wspace=0.12)
    save(fig, "motivation-workload-carbon-compact")


def main() -> None:
    configure_style()
    plot_llm_controller()
    plot_workload_carbon()


if __name__ == "__main__":
    main()
