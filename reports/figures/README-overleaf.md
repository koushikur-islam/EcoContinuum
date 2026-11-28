# Using these figures in Overleaf

The PDFs contain **zero raster objects** — they are pure vector and cannot
blur in the compiled document. Verify with:

```
python3 -c "import re;d=open('finding2-control-plane.pdf','rb').read();print(len(re.findall(rb'/Subtype\s*/Image',d)))"
```

If a figure looks blurry, one of the following is happening.

## 1. You are including the .png, not the .pdf

Use the PDF. Omit the extension and let LaTeX choose:

```latex
\includegraphics[width=\textwidth]{figures/finding2-control-plane}
```

## 2. Overleaf's preview downsamples

The built-in viewer renders the page at screen resolution. Text that looks
soft there is sharp in the real file. Download the compiled PDF, or zoom to
200% in the viewer, before judging.

## 3. The figure is being scaled down

This is the usual cause of unreadable text. These figures are drawn at
**7.16 in**, which is IEEE double-column width. Placed in a single column
they are scaled to 49% and the 13 pt type renders at about 6 pt.

Put them in a full-width float:

```latex
\begin{figure*}[t]
  \centering
  \includegraphics[width=\textwidth]{figures/finding3-intent-carbon}
  \caption{...}
  \label{fig:intent-carbon}
\end{figure*}
```

Never use `[scale=...]` or a width larger than `\textwidth`; both resample
the layout away from its design size.

## If you need a single-column version

Ask for a redraw at 3.45 in rather than scaling these. Three panels do not
fit a single column at readable type; the layout has to change to two panels
or a vertical stack.

## Checking before you commit

`reports/figures/_preview/*-truesize-1.png` are 300 dpi renders at the exact
printed size. If the text is comfortable there, it is comfortable on paper.
