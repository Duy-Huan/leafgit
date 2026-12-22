---
name: ieee-scientific-data-representation
description: Enforce statistical rigor, mathematical precision, honest aggregation, and optimal modality selection when representing quantitative scientific data in IEEE Q1 manuscripts. Prevents misleading averages, false precision, uncontextualized gains, and mismatched reporting protocols.
---

# IEEE Q1 Scientific Data Representation Standards

Ensure every number, summary statistic, ratio, and comparison across prose, tables, and charts meets peer-review standards for statistical validity and reproducibility.

---

## 1. Modality Selection Matrix (Prose vs. Table vs. Chart)

Never duplicate identical full datasets across both a table and a chart; choose one primary representation per analytical goal:

| Analytical Purpose | Optimal Modality | Rationale |
| :--- | :--- | :--- |
| 1–3 isolated scalar measurements | **Inline Prose** | Overhead of a float interrupts two-column reading flow. |
| Exact multi-metric lookups, SOTA benchmarks, ablations, exact `mean ± std` | **Table** | Enables precise cell-by-cell numerical verification and multi-axis scanning. |
| Trends, scaling curves, hyperparameter sweeps, convergence, distributions | **Line / Box / Violin Plot** | Reveals slope, saturation, variance, and inflection points invisible in raw tables. |
| Multi-objective trade-offs (e.g., Accuracy vs. Latency / FLOPs / Energy) | **2D Pareto Scatter Plot** | Immediately exposes dominated vs. Pareto-optimal operating points. |
| Spatial, spectral, or visual fidelity differences | **Qualitative Grid + Error/Residual Map** | Exposes local artifacts (blur, ringing, boundary drift) masked by global averages. |

---

## 2. Numerical Precision & Significant-Digit Discipline

1. **No False Precision:** Match decimal places strictly to measurement noise and domain convention (e.g., `2` decimal places for dB/PSNR or percentages when variance is $\sim 0.05$; `3`–`4` for normalized `[0,1]` indices such as SSIM or cosine similarity; `1`–`2` for millisecond latencies or speedup ratios).
2. **Column-Uniform Rounding:** Every entry within the same metric column MUST share identical decimal precision (`12.40`, `8.05`, `0.90` — never mixing `12.4`, `8.052`, `0.9`).
3. **Uncertainty-Coupled Rounding:** Round the mean to the same decimal place as its uncertainty (`24.35 ± 0.12`, NEVER `24.3518 ± 0.12`). Keep uncertainty to 1–2 significant figures.
4. **Scientific Notation & Scaling:** Factor shared powers of ten into the column header (`Latency ($\times 10^2$ ms)` or `Params (M)`) instead of repeating `e-04` across every cell.

---

## 3. Aggregation & Statistical Rigor

1. **Correct Mean Selection (Hard Mathematical Rule):**
   - **Arithmetic Mean:** Valid for additive quantities on identical scales (e.g., PSNR across images, classification accuracy, energy per run).
   - **Geometric Mean:** MANDATORY when aggregating normalized ratios or speedups across heterogeneous workloads (arithmetic averaging of speedups mathematically biases toward whichever baseline is chosen as denominator).
   - **Harmonic Mean:** Mandatory when averaging rates over fixed work (e.g., throughput/FPS over equal total tasks).
   - **Median + IQR (or P50 / P95 / P99):** Mandatory for heavy-tailed latency, tail memory, or skewed runtime measurements.
2. **Dispersion & Sample Size:**
   - State exact trial count ($N$ seeds, episodes, or runs) in the setup and caption.
   - Report dispersion (`mean ± std`, 95% confidence interval, or bootstrap error bars) for stochastic training, sampling, or closed-loop rollouts.
3. **Statistical Significance Reporting:**
   - Only claim a *"statistically significant"* improvement when backed by a stated test (e.g., paired $t$-test, Wilcoxon signed-rank test) with explicit threshold markers (`$^\ast p < 0.05$`, `$^{\ast\ast} p < 0.01$`) documented in table notes or captions.
4. **Absolute + Relative Framing:**
   - Never report relative percentage gains alone without anchoring to absolute values (e.g., write *"reduces error from $0.42$ to $0.21$ ($-50.0\%$)"*, not *"reduces error by $50\%$"*).
   - Distinguish **percentage points (`pp` or `pt`)** from **relative percentage (`%`)** when comparing accuracy or success rates.

---

## 4. Missing Data, Failures & Fair-Comparison Integrity

- **Explicit Failure Markers:** Never silently omit failed baselines or replace them with zeros. Mark them explicitly with standardized tokens and footnote definitions:
  - `OOM` (out of memory, specifying device VRAM/RAM limit),
  - `T/O` (timeout, specifying budget),
  - `N/A` (architecturally unsupported),
  - `--` (not reported in source paper, citing original protocol).
- **Consistent Denominators in Summary Rows:** When a baseline fails (`OOM`) on a subset of benchmarks, compute summary averages strictly over the **shared valid subset** and document the excluded items in a footnote.
- **Protocol Parity Markers:** If a cited baseline number originates from a slightly different evaluation protocol (e.g., different backbone, input resolution, or precision), tag it with a footnote marker (`$^\dagger$`) and explicitly disclose the discrepancy.