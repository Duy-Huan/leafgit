---
name: ieee-tikz-design-system
description: Enforce IEEE Q1 publication-grade visual design standards for TikZ and PGFPlots figures. Governs true-to-column physical sizing, typography consistency, colorblind-safe semantic palettes, stroke hierarchy, and standalone vector PDF compilation. Invoke before writing any TikZ or PGFPlots code.
---

# IEEE Q1 TikZ Visual Design System

Produce crisp, vector-native scientific graphics engineered specifically for two-column IEEE journals and conferences (`IEEEtran`), eliminating visual clutter, mismatched typography, and rescaling artifacts.

## 1. True-to-Scale Physical Sizing (Zero Blind Rescaling)

Design every figure directly at its final printed width so typography never distorts:
- **Single-column figure (`figure`):** Target width `8.5cm`–`8.8cm` ($\approx 3.45\text{ in}$, matching `\columnwidth`).
- **Double-column figure (`figure*`):** Target width `17.5cm`–`18.0cm` ($\approx 7.1\text{ in}$, matching `\textwidth`).
- **Hard Ban on Blind `\resizebox`:** NEVER author an oversized canvas and shrink it via `\resizebox{\columnwidth}{!}{...}` or `\scalebox`, which produces microscopic, inconsistent labels. Adjust node widths, spacing, and layout geometry instead.
- **Standalone Modular Compilation:** Author each complex figure in its own `.tex` file using `\documentclass[tikz,border=2pt]{standalone}` inside `figures/`, compile it to a standalone vector `.pdf`, and include it in the main manuscript via `\includegraphics{figures/<name>.pdf}` at `scale=1.0`.

## 2. Typography & Label Discipline

- **Font Family & Size:** Match the manuscript font family or use clean sans-serif (`\sffamily`) uniformly inside diagrams. Keep primary node labels at `7pt`–`8pt` (`\footnotesize` or `\scriptsize`) and secondary edge annotations at `6.5pt`–`7pt` — strictly matching IEEE caption scale (8 pt). Never allow rendered text below `6pt`.
- **Math Consistency:** Use identical LaTeX math symbols, bolding, and subscripts inside figure labels as defined in the main text (`ieee-math-notation`).
- **Concise Micro-Copy:** Keep box labels scannable ($\le 2$–$3$ short lines per block). Move detailed explanations to the figure caption or body prose.

## 3. Colorblind-Safe Semantic Palette & Grayscale Resilience

- **Ban Garish Defaults:** NEVER use raw saturated primary colors (`red`, `blue`, `green`, `yellow`, `cyan`, `magenta`).
- **Semantic Color Roles (Muted Academic Tones):** Assign at most 3–4 functional colors per figure using perceptual, colorblind-safe palettes (e.g., muted Okabe-Ito or Paul Tol equivalents):
  - *Neutral / Existing Infrastructure:* Light slate/cool gray fill (`fill=black!4`, `draw=black!45`).
  - *Primary Proposed Contribution:* Muted steel blue or deep teal (`fill` at `10%`–`15%` tint, `draw` at `70%`–`85%` shade).
  - *Secondary Accent / Key Highlight:* Muted amber/ochre or muted terracotta (low-saturation tint fill, darker border).
  - *Validation / Auxiliary Path:* Muted sage green or dashed slate border.
- **Luminance & Grayscale Safety:** Ensure high text-to-background contrast (dark charcoal text `black!90` on light tints $\le 18\%$ opacity). Always pair color distinctions with a second visual channel (border style: solid vs. dashed vs. dotted, or icon/marker shape) so meaning survives grayscale printing.

## 4. Stroke & Geometry Hierarchy

Maintain strict visual weight differentiation across layers:
- **Background container / stage frames:** `0.5pt`–`0.6pt`, dashed or subtle solid border, very light fill (`3%`–`6%`), `rounded corners=3pt`.
- **Standard functional blocks:** `0.7pt`–`0.85pt` border, `rounded corners=2pt`, uniform `inner sep=3.5pt`–`5pt`.
- **Dataflow connectors / arrows:** `0.7pt`–`0.9pt` (`black!80`), crisp arrowheads via `arrows.meta` (`-{Stealth[length=2.1mm, width=1.4mm]}`). Never use legacy `->` tips.
- **Auxiliary / feedback / control lines:** `0.6pt`, `densely dashed` or `dotted`, slightly lighter gray (`black!60`).