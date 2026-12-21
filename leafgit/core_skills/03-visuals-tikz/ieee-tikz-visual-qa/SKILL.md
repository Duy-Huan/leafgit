---
name: ieee-tikz-visual-qa
description: Mandatory compile-render-inspect verification gate for all TikZ and PGFPlots figures. Compiles standalone LaTeX figures, verifies physical PDF dimensions and zero warnings, rasterizes to high-DPI PNG for visual defect inspection, and enforces iterative layout repair until publication-clean.
---

# IEEE Q1 TikZ Visual Compilation & Inspection Gate

NEVER deliver uncompiled or uninspected TikZ/PGFPlots code. Every generated or modified figure MUST pass this deterministic verification loop before being integrated into the manuscript.

## 1. Stage 1 — Deterministic Build & Log Audit

1. Compile the standalone figure (`figures/<fig>.tex`) using `pdflatex -interaction=nonstopmode -halt-on-error`.
2. Audit the `.log` file and confirm:
   - Exit status `0` with zero LaTeX/TikZ/PGFPlots errors.
   - Zero `Overfull \hbox`, `Dimension too large`, `Missing character`, or undefined control sequence warnings.
3. Verify the generated PDF bounding box via `pdfinfo figures/<fig>.pdf` (Page size in points; $1\text{ cm} \approx 28.35\text{ pt}$):
   - Single-column target: width $\le 252\text{ pt}$ ($\le 8.9\text{ cm}$).
   - Double-column target: width $\le 516\text{ pt}$ ($\le 18.2\text{ cm}$).
   - If the PDF exceeds target width by $>5\%$, refactor layout geometry/wrapping — do NOT mask it with `\resizebox`.

## 2. Stage 2 — High-DPI Rasterization & Visual Inspection

Rasterize `figures/<fig>.pdf` to a `300 DPI` PNG (e.g., via `pdftoppm -png -r 300 -singlefile`) and inspect the rendered image against this mandatory **8-Point Defect Checklist**:

| # | Defect Category | Pass Criterion |
| :- | :--- | :--- |
| 1 | **Text Overflow & Clipping** | Zero text extending past node borders, figure margins, or axis frames. |
| 2 | **Node & Label Collisions** | Zero overlapping boxes, edge labels, tick labels, or panel tags `(a)/(b)`. |
| 3 | **Arrow Routing Cleanliness** | Zero connectors cutting through text or unrelated blocks; crisp arrowhead contact on borders. |
| 4 | **Alignment & Symmetry** | Sibling nodes aligned on shared baselines/centers; balanced vertical and horizontal gutters. |
| 5 | **Typography Legibility** | All labels legible at 100% print scale (`7pt`–`8pt` primary, $\ge 6.5\text{pt}$ secondary); consistent math fonts. |
| 6 | **Legend & Data Clearance** | Legend boxes do not occlude any curves, bars, error bars, or annotations. |
| 7 | **Whitespace & Aspect Ratio** | Compact vertical footprint with balanced outer padding; no dead empty quadrants. |
| 8 | **Grayscale & Contrast Readability** | Text contrast is crisp; distinct visual groups remain distinguishable without relying solely on hue. |

## 3. Stage 3 — Bounded Self-Repair Loop

- If **any** checklist item fails, diagnose the exact root cause (e.g., insufficient `node distance`, narrow `text width`, colliding `yshift`, cramped legend position), patch `figures/<fig>.tex`, recompile, re-rasterize, and re-inspect.
- Run up to **3 repair iterations** autonomously until all 8 checks pass.
- If a dense topology still cannot fit cleanly within single-column width after refactoring, escalate explicitly to the author recommending either promotion to a double-column `figure*` or splitting into two focused subfigures.
- Once verified clean, confirm that the main manuscript includes the compiled vector PDF (`\includegraphics{figures/<fig>.pdf}`) with a matching `ieee-tables-figures-craft` self-contained caption.