---
name: ieee-pgfplots-scientific-charts
description: Author IEEE Q1 quantitative scientific charts using PGFPlots directly from verified CSV/DAT experiment logs. Enforces data-backed plotting, dual color-plus-marker encoding, clean axis ergonomics, error bars/bands, and multi-panel groupplots.
---

# IEEE Q1 PGFPlots Quantitative Chart Standards

Generate publication-grade scientific plots in native LaTeX (`pgfplots` + `pgfplotslibrary{groupplots,fillbetween,colorbrewer}`) that inherit exact manuscript typography and trace 1-to-1 to verified experimental data.

## 1. Data-Driven Grounding Rule

- **Zero Hardcoded Fabricated Data:** Load plotted series directly from verified `.csv` or `.dat` artifacts (`\addplot table[col sep=comma, x=..., y=...] {data/<file>.csv};`). If small inline tables are unavoidable (e.g., $\le 8$ verified ablation points from the Evidence Ledger), cite the exact source log in a LaTeX comment above the table.
- **Statistical Uncertainty:** For multi-seed or repeated measurements, render dispersion explicitly via `error bars/.cd, y dir=both, y explicit` (bar/line charts) or translucent confidence bands (`fill between`, `opacity=0.18`).

## 2. Chart Selection & Multi-Panel Composition

Match plot geometry strictly to the analytical claim:
- **Scaling / Convergence / Sensitivity:** Line plots with distinct markers and error bands.
- **Multi-Objective Trade-offs (Accuracy vs. Latency / Params / Energy):** 2D Pareto scatter plots with a highlighted Pareto frontier curve and annotated ideal-corner direction arrow.
- **Categorical Comparisons & Ablations:** Grouped vertical or horizontal bar charts with thin subtle borders, zero 3D-extruded bars, and value annotations only when they do not collide.
- **Multi-Panel Figures (`(a)`, `(b)`, `(c)`):** Use `\begin{groupplot}` with aligned axes, uniform panel heights, shared axis labels where identical, and one unified centered legend placed cleanly above (`legend to name=...`) to reclaim plot area.

## 3. Axis Ergonomics & Dual Encoding

- **Minimalist Chart Junk Removal:** Use `axis lines*=left` (or crisp thin full box `0.5pt`), subtle dashed major grid lines (`major grid style={densely dashed, gray!25, line width=0.4pt}`), `tick align=outside`, and `compat=1.18`.
- **Dual Visual Encoding (Colorblind & Print Safe):** Assign every plotted series a unique combination of **(a) muted academic color**, **(b) line pattern** (`solid`, `dashed`, `densely dotted`, `dashdotted`), and **(c) marker geometry** (`o`, `square*`, `triangle*`, `diamond*`, `pentagon*`). Reserve solid thick lines (`1.2pt`) and filled markers for the proposed method; use thinner or dashed strokes (`0.8pt`–`0.95pt`) for baselines.
- **Non-Occluding Legends & Labels:** Never allow a legend box to cover data curves, error bars, or Pareto points. Prefer placing legends horizontally above the axes (`at={(0.5,1.03)}, anchor=south, legend columns=-1`) or labeling curves directly at their endpoints.
- **Honest Axis Scales:** Always start bar-chart value axes at zero. If truncating a line-plot axis or using logarithmic scales (`xmode=log`), state it clearly via tick formatting and never distort relative visual slopes.