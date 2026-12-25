---
name: thesis_monograph
description: "Thesis and dissertation rules: one file per chapter, figures in images/, checked cross-references."
---

# Thesis / Dissertation Monograph Skill

## Mandatory Rules
- One file per chapter in `chapters/`, each imported from `main.tex` with `\include{chapters/<name>}`; keep the mathematical notation consistent.
- ALL figures (TikZ diagrams, plots, photos) MUST live in `images/`, compiled standalone to PDF, and imported with `width=0.85\linewidth`.
- Maintain Nomenclature / Acronyms and verify all `\ref` & `\eqref` links.
- How to plan, write and check a doctoral thesis stands in the Core skills of `10-leafgit-thesis`; start with `thesis-chapter-orchestrator`.
