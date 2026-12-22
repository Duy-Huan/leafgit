---
name: orchestra_outline_graph
description: Governs PaperOrchestra Stage 1 (Outline Agent). Enforces the Step 1 JSON Outline & Research Graph schema, binds every claimed contribution to verifiable evidence nodes, allocates strict page budgets, and surfaces bib_issues prior to plotting and writing.
---

# PaperOrchestra Stage 1 — Outline & Research Graph Architect

Synthesize Stage 0 materials into a machine-checkable `JSON Outline & Research Graph` that serves as the single structural contract for Stages 2–5.

## 1. Mandatory JSON Graph Structure
Ensure the Step 1 JSON artifact contains five synchronized top-level blocks:
1. `venue_contract`: `{ "page_limit", "double_blind", "venue_skill", "total_target_words" }`.
2. `research_graph`:
   - `problem_bottleneck`: Quantitative problem definition grounded in `01_idea_summary.md`.
   - `contributions[]`: Array of atomic claims (`id`, `statement`, `method_section`, `evidence_node_ids[]`).
   - `evidence_nodes[]`: Verified or pending empirical artifacts (`id`, `source_file`, `metric_scope`, `status: verified | pending_log`).
3. `section_outline[]`: Ordered section specs (`sec_id`, `title`, `page_budget`, `key_points[]`, `required_citations[]`, `assigned_assets[]`).
4. `planned_assets[]`: Registry of every required figure (`images/<name>.pdf`, span `1col | 2col`) and table (`tab:<name>`, span `1col | 2col`) mapped to its source log in `02_experimental_logs/`.
5. `bib_issues[]`: Explicit pre-flight log of missing keys, malformed BibTeX keys (e.g., containing `$` or unescaped symbols), mismatched years, or stale arXiv entries found in existing drafts or `refs.bib`.

## 2. Structural Invariants
- **Zero Orphan Claims:** Every entry in `contributions[]` MUST link to at least one `method_section` and at least one `evidence_nodes[]` entry.
- **Page-Budget Conservation:** The sum of `section_outline[].page_budget` plus `planned_assets[]` vertical footprint MUST fit within `venue_contract.page_limit` (reserving explicit margin for references if counted).
- **Stage Transition Gate:** Do not mark Stage 1 complete while unresolved structural contradictions exist between `01_idea_summary.md` and `02_experimental_logs/`.