---
name: orchestra_plot_lit_sync
description: Orchestrates PaperOrchestra Stage 2-3 (Plot & Lit). Coordinates parallel literature grounding via notebooklm_research and standalone vector figure/table generation via tikz_diagram, resolves all Step 1 bib_issues, and freezes a verified Asset & Evidence Manifest before Stage 4 Writing.
---

# PaperOrchestra Stage 2–3 — Plot & Literature Synchronization

Execute visual asset generation and literature verification concurrently, then freeze all external facts and graphics before releasing the pipeline to `4. Writing Agent`.

## 1. Track A — Literature & BibTeX Resolution
Invoke `notebooklm_research` to satisfy every `required_citations[]` slot and clear every item in Step 1 `bib_issues[]`:
- Map every citation key 1-to-1 to a verified NotebookLM source; block unmapped keys from entering prose.
- Fix broken BibTeX keys (remove `$`, math tokens, or special characters), restore missing publication venues/years, and replace stale arXiv records with published proceedings/journal entries.
- Cache compact, single-source verified facts in the local evidence ledger so Stage 4 consumes dense facts rather than raw PDFs.

## 2. Track B — Visual & Tabular Asset Construction
Invoke `tikz_diagram` (and venue table standards) for every entry in `planned_assets[]`:
- Author each vector diagram/chart as standalone TikZ/PGFPlots in `images/<name>.tex` compiled to `images/<name>.pdf` at true column width (single-column ~50% vs. double-column 100%).
- Bind every quantitative plot and LaTeX table directly to files inside `.paper_materials/02_experimental_logs/`. If an asset depends on `status: pending_log`, halt generation of that asset and log a blocking placeholder rather than inventing data points.
- Run compile + bounding-box + visual-inspection checks on every compiled `images/<name>.pdf`.

## 3. Stage 2–3 Exit Gate (Frozen Handoff)
Stage `plotting_and_lit` may advance to `4. Writing Agent` ONLY when:
1. `bib_issues[]` count equals `0` in `refs.bib`.
2. Every non-pending figure compiles cleanly to `images/<name>.pdf` with zero LaTeX warnings.
3. All symbol names and model spellings are synchronized identically across `research_graph`, `images/*.tex`, and table headers.