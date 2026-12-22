---
name: ieee-table-architecture
description: Design and typeset publication-grade IEEE Q1 LaTeX tables using booktabs, siunitx, and threeparttable. Governs adaptive single-column (50% page width) vs. double-column (100% page width) selection, table archetypes, hierarchical headers, decimal alignment, visual ranking cues, and footnotes without font distortion. Invoke whenever creating, refactoring, or auditing tables in IEEE manuscripts.
---

# IEEE Q1 Table Architecture & LaTeX Typesetting

Construct scannable, mathematically aligned, publication-ready tables for two-column `IEEEtran` journals and conferences, dynamically adapting layout span to data density.

---

## 1. Adaptive Width & Column-Span Selection (50% vs. 100%)

Choose table span strictly according to column density and natural text width so typography stays at crisp IEEE body scale (`\footnotesize`, ~8 pt) with zero crowding and zero empty-space stretching.

| Data Density Profile | Target Environment & Width | Internal Sizing Strategy |
| :--- | :--- | :--- |
| **Sparse / Very Compact** (2–3 short columns, e.g., tiny summary or 2-metric comparison) | Single-column `table` ($\le 50\%$ page width, inside `\columnwidth`) | Use standard `tabular` centered (`\centering`) at its **natural width**. Do NOT force-stretch across `\columnwidth` with huge horizontal gaps. |
| **Moderate / Standard** (4–5 compact numerical columns, small ablations, nomenclature, single-dataset results) | Single-column `table` ($\approx 50\%$ page width, full `\columnwidth`) | Fit cleanly to `\columnwidth` using `tabular*` (`@{\extracolsep{\fill}}`) or `tabularx` with `\tabcolsep` in `3.5pt`–`5pt`. |
| **Dense / Multi-Dimensional** ($\ge 6$ numerical columns, multi-level grouped headers across multiple datasets/devices, wide SOTA matrices, literature taxonomies) | Double-column `table*` ($100\%$ page width, full `\textwidth`) | Span full `\textwidth` using `tabular*` or `tabularx` so all headers, `mean ± std` values, and units remain legible at `\footnotesize`. |

### Anti-Distortion Guardrails
- **Promote Instead of Squeezing:** If a single-column `table` overflows `\columnwidth` even at `\footnotesize` with `\tabcolsep=3.5pt` and concise headers, immediately **promote it to `table*` (full 2 columns)**, transpose rows/columns, or split it into two focused tables.
- **Demote Instead of Stretching:** NEVER place a sparse 3–4 column table inside `table*` just to look larger; keep it in single-column `table` (~50% page width) to preserve column rhythm and vertical page budget.
- **Hard Ban on Blind `\resizebox`:** NEVER wrap an oversized table in `\resizebox{\columnwidth}{!}{...}` or `\scalebox` when it shrinks rendered font size below `7pt`.

---

## 2. Structural & Visual Rules (`booktabs` Discipline)

1. **Zero Vertical Rules & Double Lines**
   - NEVER use vertical bars (`|`) or `\hline\hline`. Use exclusively `\toprule`, `\midrule`, `\cmidrule(lr){a-b}`, and `\bottomrule` from `booktabs`.
   - Separate logical row groups (e.g., baseline paradigms vs. proposed variants, or per-item rows vs. summary row) with `\midrule` or subtle vertical breathing space (`\addlinespace[3pt]`), NEVER heavy alternating zebra shading.
2. **Hierarchical Multi-Level Headers**
   - Group related metrics or datasets under shared `\multicolumn{n}{c}{...}` spans separated by trimmed rules `\cmidrule(lr){start-end}` so adjacent spans never visually merge.
   - Place directional optimality arrows (`$\uparrow$` higher is better, `$\downarrow$` lower is better) and exact units (`(ms)`, `(MB)`, `(dB)`, `(%)`) directly in column headers—never repeat units inside every cell.
3. **Decimal & Uncertainty Alignment (`siunitx`)**
   - Align numerical columns on the decimal point and `$\pm$` separator using `siunitx` `S[table-format=...]` columns (with `separate-uncertainty=true` when reporting `mean \pm std`).
   - Left-align text/method columns (`l`); right-align or `S`-align numerical columns; reserve center-align (`c`) only for binary flags (`\checkmark`, `--`) or uniform short codes.
4. **Visual Ranking & Highlighting Hierarchy**
   - Consistently mark top performance per column: **bold** (`\textbf{...}` or `\bfseries` with `detect-weight`) for best, and **underline** (`\underline{...}`) or italic for second-best—state the exact convention explicitly in the caption.
   - Apply at most one subtle neutral tint (`\rowcolor{black!5}` via `colortbl`) exclusively to highlight the proposed method's row or summary row.

---

## 3. `IEEEtran` Caption, Footnote & Float Placement

- **Caption Position & Case:** Place `\caption{...}` **above** the tabular body. Let `IEEEtran` manage uppercase/small-caps formatting automatically (never hardcode inconsistent casing).
- **Anchored Footnotes:** Attach notes tightly beneath `\bottomrule` using `threeparttable` (`\begin{tablenotes}[flushleft]\footnotesize \item[...] ... \end{tablenotes}`), matched to superscript markers (`$^\dagger$`, `$^\ddagger$`, `$^\ast$`).
- **Float Placement:** Use `[t]` or `[t!]` for both `table` and `table*` (`table*` floats only at top/bottom of a page in `IEEEtran`). Never force `[H]` in two-column layouts.

---

## 4. Standard Q1 Table Archetypes

Select the schema and default column span required by each scientific role:

| Archetype | Default Span | Required Columns / Structure | Mandatory Best Practice |
| :--- | :--- | :--- | :--- |
| **SOTA Benchmark Comparison** | `table*` (100%) or `table` (50% if 1 dataset) | Method \| Venue/Year \| Complexity (`#Params`, `FLOPs`, Latency) \| Metrics ($\uparrow/\downarrow$). | Sort chronologically or by paradigm; isolate proposed method at bottom beneath `\midrule`. |
| **Ablation Study** | `table` (50%) | Variant ID \| Component Toggles (`\checkmark`/`--`) \| Cost Delta \| Target Metrics \| Gain ($\Delta$). | Start from minimal base (Row 1); vary one factor per row; show explicit delta column. |
| **Literature Taxonomy** | `table*` (100%) | Work (`\cite{}`) \| Paradigm \| Assumptions \| Supervision/Calibration \| Scope \| Limitations. | Use crisp categorical tokens (`\checkmark`, `--`, short tags), never multi-sentence paragraphs. |
| **Nomenclature / Symbols** | `table` (50%) | Symbol \| Domain / Shape \| Concise Definition. | Group by Scalars/Vectors/Matrices, Operators, and Hyperparameters ($\le 10$ words/row). |
| **Efficiency / Hardware Breakdown** | `table*` (100%) or `table` (50% if single device) | Stage or Model \| Latency \| Memory/VRAM \| Energy \| Artifact Size \| Speedup Ratio. | Anchor every ratio explicitly to a named reference baseline in the header and footnote. |