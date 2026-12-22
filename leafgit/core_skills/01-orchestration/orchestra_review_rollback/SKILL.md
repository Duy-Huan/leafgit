---
name: orchestra_review_rollback
description: Orchestrates PaperOrchestra Stage 5 (AgentReview Verdicts & Auto-Rollback) and bridges review outputs cleanly into /leafgit-revise (Deep Reviewer Revision Workbench). Enforces strict separation between Auto-Fix items and Needs-Exp hard stops, populates exact Target Spans, and triggers stage rollbacks when structural defects occur.
---

# PaperOrchestra Stage 5 — Review Verdicts, Auto-Rollback & Revision Triage

Convert automated peer-review critiques into deterministic pipeline decisions—either advancing to submission, executing a targeted Auto-Rollback, or dispatching verified tickets to `leafgit_revise`.

## 1. Strict Action Classification (Anti-Hallucination Triage)
Parse every reviewer item (`REVIEW-AGENT-XXX-Cn`) and assign **exact** metadata before enabling any edit action:
- **`Target Span` Mandatory Resolution:** Never leave `Target Span` as `TBD` when dispatching an edit. Resolve every ticket to exact `file:line_start-line_end` or `\section` + `\label` anchors.
- **Four Mutually Exclusive Action Types:**
  1. `Auto-Fix (Text/Style/Layout)` — Prose clarity, typography, anonymity leak, minor notation fix, or layout warning -> route to `scoped_inline_edit` + `Link Diff`.
  2. `Auto-Fix (Lit/Bib/Visual)` — Missing citation context already in NotebookLM, `.bib` repair, or TikZ layout defect -> route to Stage 2–3 (`orchestra_plot_lit_sync`).
  3. `Needs Exp (HARD STOP)` — Reviewer requests new baselines, matched-precision INT8/FP16 runs, missing ablations, or unlogged metrics -> **DISABLE `Auto-Fix`**. Emit a structured experiment checklist specifying exact missing files for `.paper_materials/02_experimental_logs/` and pause for human execution.
  4. `Rebuttal Only` — Reviewer misunderstanding resolvable via existing evidence in the paper -> draft grounded clarification inside `leafgit_revise` without altering correct prose.

## 2. Auto-Rollback Decision Matrix
Trigger an automated rollback instead of patching symptoms superficially when systemic failure thresholds fire:
- **Rollback to Stage 1 (`1. Outline Agent`):** Core contribution claims contradict experimental results, or page overflow exceeds `+15%` requiring structural re-scoping.
- **Rollback to Stage 2–3 (`2-3. Plot & Lit`):** $\ge 1$ `[UNSUPPORTED / FABRICATED]` citation claim, unresolved `bib_issues`, or broken/misaligned compiled `images/*.pdf` figures.
- **Rollback to Stage 4 (`4. Writing Agent`):** Section-level prose violations (AI bullet spam, missing root-cause analysis, or Abstract/Conclusion cloning) localized within text.
- **Loop Cap:** Allow at most **2 consecutive Auto-Rollback cycles** per stage before escalating to the author with a consolidated `Advisor Pack` summary.

## 3. Handoff to `/leafgit-revise` & Traceability
- For every resolved non-`Needs Exp` item, require an attached Git commit/patch reference (`Link Diff`) before marking the item resolved.
- Ensure `Export Rebuttal & PDF` includes only tickets verified against actual diffs and real `.paper_materials/02_experimental_logs/` artifacts.