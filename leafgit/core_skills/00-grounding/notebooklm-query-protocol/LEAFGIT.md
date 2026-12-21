## LeafGit Rules (these override the text above where they differ)

## Purpose (Token-Saving & Zero-Hallucination Grounding)
Each LeafGit paper repository binds 1-to-1 to a dedicated Google NotebookLM notebook containing all reference PDFs, arXiv papers, and background notes. Querying NotebookLM via `notebooklm-py` returns concise, source-cited facts and saves 80-95% tokens.

## Mandatory Agent Protocol
1. **Check Binding:** Always call `notebooklm_status()` before drafting Related Work, Baseline Comparisons, Method justifications, or Reviewer Rebuttals.
2. **Never create or choose a notebook:** If none is bound, ask the author to link one (`lgit link notebooklm`, or Settings > Active paper), and keep writing from local references meanwhile (rule 5). Never create notebooks or Overleaf projects. Use `notebooklm_sync_sources(sync_bib_urls=True)` to push arXiv/DOI URLs from `refs.bib`.
3. **Query Instead of Dumping Raw PDFs:** Call `notebooklm_query(question)` with focused questions (exact baseline numbers, dataset splits, equations, limitations). Repeated questions are served instantly from `.paper_materials/notebooklm_cache.json`.
4. **Verify Citations Before Writing LaTeX:** NEVER invent a `\cite{...}` key. Cross-check every retrieved paper against `refs.bib` via `list_references()` and `verify_citations()`, and enrich missing BibTeX via `enrich_bib_metadata()`.
5. **When NotebookLM is unavailable:** never stop writing. `notebooklm_query` then returns the local `.bib` entries and `materials/REFERENCES.md` with a `degraded` reason: use only what those files say, tell the author the reason once, and suggest signing in again in Settings > Accounts.
