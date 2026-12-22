---
name: orchestra_material_gate
description: Gatekeeper for PaperOrchestra Stage 0 (Materials). Audits .paper_materials/ completeness, parses venue constraints from 04_conference_guideline.md, binds active LaTeX templates, and flags missing experimental logs before Stage 1 Outline generation.
---

# PaperOrchestra Stage 0 — Material & Constraint Gate

Validate and normalize all immutable inputs in `.paper_materials/` before allowing the pipeline to advance to `1. Outline Agent`.

## 1. Directory Audit Checklist
Inspect `.paper_materials/` (excluded from Overleaf sync) and verify presence and status of four canonical buckets:
1. `01_idea_summary.md` — Core thesis, target problem, proposed method, and claimed contributions (**REQUIRED**).
2. `02_experimental_logs/` — Raw CSV/JSON/Markdown experiment tables, ablation logs, hardware specs, and seed statistics (**REQUIRED for quantitative claims**).
3. `03_latex_template/` — Active `.cls`, `.bst`, and `main.tex` skeleton (**REQUIRED**).
4. `04_conference_guideline.md` — Venue constraints: `Page limit`, `Double-blind`, venue skill binding (`ieee_conference`, `acm_sigconf`, or `thesis_monograph`), and reference exclusion rules (**REQUIRED**).

## 2. Hard Constraint Extraction
Parse `04_conference_guideline.md` into an active session contract enforced across Stages 1–5:
- **Page Budget:** Record exact page cap (excluding or including references per venue rule) and compute per-section page allocation targets.
- **Anonymity Mode:** If `Double-blind: true`, activate anonymity guards (ban author names, affiliations, personal repo URLs, and self-identifying phrasing like *"In our previous work [X]"*).
- **Venue Skill Lock:** Bind the matching formatting skill (`ieee_conference` / `acm_sigconf` / `thesis_monograph`) as mandatory for Stages 2–5.

## 3. Missing-Log Fail-Closed Rule
- If `02_experimental_logs/` is empty or missing metrics referenced in `01_idea_summary.md`, emit a `[MISSING_EXPERIMENTAL_LOGS]` manifest listing exact absent tables/ablations.
- Allow progression to Stage 1 **only** in skeleton-planning mode (marking unbacked nodes as `evidence_status: "pending_log"`). NEVER permit downstream agents to fabricate placeholder metrics.