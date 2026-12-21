---
name: orchestra_section_dispatch
description: Orchestrates PaperOrchestra Stage 4 (Writing Agent). Dispatches incremental section-by-section drafting strictly from the frozen JSON Outline and Plot/Lit Manifest, enforces scoped_inline_edit diffs, maintains cross-section rhetorical separation, and tracks live page-limit compliance.
---

# PaperOrchestra Stage 4 — Section Dispatch & Page-Budget Controller

Drive modular, low-hallucination LaTeX drafting without single-shot monolith generation or uncontrolled file rewrites.

## 1. Deterministic Dispatch Order
Draft or revise **one section per pass** in evidence-first order, loading the bound venue skill (`ieee_conference` / `acm_sigconf` / `thesis_monograph`) and applying edits strictly via `scoped_inline_edit`:
1. **Methodology** — Lock notation, equations, and design rationale from `research_graph`.
2. **Experiments** — Anchor prose directly to verified tables and `images/<name>.pdf` assets with root-cause attribution.
3. **Introduction & Related Work** — Frame problem gap and literature synthesis strictly from the Stage 2–3 evidence ledger, matching Section III–IV scope 1-to-1.
4. **Abstract & Conclusion (Last)** — Synthesize after all body metrics are frozen; forbid verbatim sentence cloning across Abstract, Introduction, and Conclusion.

## 2. Scoped Edit & Integrity Discipline
- Use `scoped_inline_edit` to target only the active `\section{...}` span; never overwrite unrelated sections, preamble macros, or existing `\label{}` anchors.
- Enforce strict symbol and metric consistency against the frozen Stage 2–3 manifest.
- If a section requires an unverified metric (`pending_log`), insert a visible `% TODO(exp): ...` marker instead of guessing.

## 3. Live Page-Budget Control
After each major section pass, compile the manuscript and measure rendered page count against `venue_contract.page_limit`:
- Track per-section overflow/underflow against `section_outline[].page_budget`.
- If the full draft exceeds the page limit, tighten prose verbosity or adjust float placement (`[t]` / `1col` vs. `2col`)—NEVER shrink fonts illegally, hack `\vspace` excessively, or delete ablation/limitation rigor.