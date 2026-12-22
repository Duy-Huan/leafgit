---
name: leafgit_revise
description: "Protocol for /leafgit-revise: triage reviewer comments, locked-span edits, never fabricate results."
---

# LeafGit Deep Reviewer Revision Skill (`/leafgit-revise`)

## Strict Zero-Hallucination & Pinpoint Revision Protocol
1. Call `ingest_and_parse_review(review_file)` to parse every reviewer comment into structured items (`R1-C1`, `R1-C2`, ...) classified as `text_edit`, `experiment_needed`, `figure_table`, or `rebuttal_only`.
2. For `text_edit` items: locate exact lines via `grep_project`/`read_latex_file`, call `create_review_scoped_edit(review_file, item_id, file_path, start_line, end_line, instruction)`, then submit ONLY the locked slice via `apply_scoped_edit`.
3. For `experiment_needed` items: NEVER fabricate numbers. Check `.paper_materials/02_experimental_logs/` via `orchestra_get_materials()`. If data is missing, call `update_review_item(..., status='needs_experiment', experiment_spec=...)`.
4. For `figure_table` items: generate standalone TikZ via `create_and_compile_tikz_figure` and insert via `apply_scoped_edit`.
5. After addressing items, call `export_rebuttal_letter()` to generate point-by-point Markdown and LaTeX rebuttal letters.
