---
name: ieee-tables-figures-craft
description: Design publication-grade IEEE LaTeX tables and vector figures with booktabs formatting, decimal alignment, self-contained captions, and colorblind-safe visual hierarchy. Invoke whenever creating or refining tables, plots, or architectural diagrams.
---

# IEEE Publication-Grade Tables & Figures

Ensure every table and figure communicates its core takeaway at a glance and adheres strictly to IEEE visual standards.

## 1. LaTeX Table Craftsmanship (`booktabs` & `siunitx`)

1. **Clean Horizontal Rules Only:** Use `\toprule`, `\midrule`, and `\bottomrule` from `booktabs`. **NEVER use vertical rules (`|`)** or double horizontal lines.
2. **Visual Hierarchy:**
   - **Bold** the best result per metric; **underline** (or italicize) the second-best result. State this convention explicitly in the caption.
   - Include directional arrows in column headers ($\uparrow$ higher is better; $\downarrow$ lower is better).
   - Group related columns cleanly with `\cmidrule(lr){a-b}` under multi-column headers.
3. **Numeric Alignment:** Align decimal points using `siunitx` (`S` column type) or consistent right-alignment with identical significant digits across every column.
4. **Width Control:** Fit tables cleanly within `\columnwidth` (single-column `table`) or `\textwidth` (double-column `table*`). Avoid shrinking font below `\scriptsize`; abbreviate verbose headers with footnotes (`\textsuperscript{\dagger}`) instead.

## 2. Self-Contained Captions

A reviewer skimming only figures, tables, and captions must understand the paper's findings without searching the body text:
- **Table Captions:** Place **above** the table. State what is compared, the evaluation regime/dataset, units, and highlight conventions (bold/underline).
- **Figure Captions:** Place **below** the figure. Describe: (1) what the visual depicts, (2) encoding of colors/markers/subfigures `(a)–(d)`, and (3) the key empirical or architectural takeaway.

## 3. Vector Figure & Plot Standards

1. **Vector First:** Export plots and diagrams as vector PDF/EPS (or native TikZ/PGFPlots). Use high-DPI ($\ge 300$ DPI) raster PNG/JPG ONLY for photographic/qualitative imagery.
2. **Typography Parity:** Render axis labels, tick labels, and legends at 8–9 pt equivalent at final column width so text is never microscopic or oversized relative to body prose.
3. **Accessible & Print-Safe Palettes:** Use colorblind-safe palettes (e.g., Okabe-Ito, Viridis, ColorBrewer) AND pair colors with distinct line styles (solid, dashed, dotted) or marker shapes so plots remain legible in grayscale print.
4. **Zero Chart Junk:** Remove unnecessary outer bounding boxes, redundant titles (put the title in the caption), and cluttered gridlines (use light dashed gridlines only where needed to read values).