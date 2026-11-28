# Paper figure provenance

Run the following command from the repository root to regenerate the figures:

```bash
XDG_CACHE_HOME="$PWD/.cache" \
MPLCONFIGDIR="$PWD/.cache/matplotlib" \
MPLBACKEND=Agg \
python3 scripts/plot_paper_figures.py
```

The script reads only committed experiment summaries and creates vector PDF
files for the paper together with high-resolution PNG previews.

## Controller characterization

- Figure: `motivation-controller-characterization.pdf`
- LLM measurements:
  `runs/llm-motivation-20261126T054056Z/analysis/summary.json`
- Workload-equivalent comparison:
  `runs/motivation-comparison-20261126T061000Z/analysis/energy-comparison.json`
- Measurement boundary: controller CPU-package and DRAM RAPL plus both P100
  GPUs.

## Service characterization

- Figure: `motivation-service-characterization.pdf`
- Measurements:
  `runs/service-motivation-20261126T054721Z/analysis/summary.json`
- Measurement boundary: worker CPU-package and DRAM RAPL.
- Panel (d) uses the 23:50 UTC Electricity Maps readings used for the worker
  profile comparison: 392.86 gCO2e/kWh for TACC and 314.73 gCO2e/kWh for UC.

## Statistical limitation

The current summaries contain several requests within one controlled run per
condition. They support initial characterization but not confidence intervals
across independent runs. Repeat each condition with fixed seeds before the
conference submission, then add uncertainty marks without changing the figure
layout.
