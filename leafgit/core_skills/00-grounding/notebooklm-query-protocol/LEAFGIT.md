## LeafGit Rules (these override the text above where they differ)

## Purpose (Token-Saving & Zero-Hallucination Grounding)
Each LeafGit paper repository binds 1-to-1 to a dedicated Google NotebookLM notebook containing all reference PDFs, arXiv papers, and background notes. Querying NotebookLM via `notebooklm-py` returns concise, source-cited facts and saves 80-95% tokens.

## Mandatory Agent Protocol
1. **Check Binding:** Always call `notebooklm_status()` before drafting Related Work, Baseline Comparisons, Method justifications, or Reviewer Rebuttals.
2. **Never create or choose a notebook:** If none is bound, ask the author to link one (`lgit link notebooklm`, or Settings > Active paper), and keep writing from local references meanwhile (rule 5). Never create notebooks or Overleaf projects. Use `notebooklm_sync_sources(sync_bib_urls=True)` to push arXiv/DOI URLs from `refs.bib`.
3. **Ask, never read:** go through these steps and stop at the first one that answers.
   1. `ref_list()`: which papers there are, and which of them NotebookLM has.
   2. `ref_query(["key1", "key2"])` without a question: a short card of each paper.
   3. `ref_query(["key1", "key2"], "one focused question")`: up to 12 papers in one question. This is the single-source query of the text above, and LeafGit adds the length limit and keeps the answers, so no evidence ledger is needed.
   4. `ref_query([...], "...", mode="verify")`: the PDF's own words with the page, for a number or formula that goes into the paper.
   5. `notebooklm_query(question)`: the whole notebook, to discover themes or which paper covers a topic.

   `read_cited_paper(key, full_text=True)` costs about ten times as much. Use it only when these steps did not answer.
4. **Verify Citations Before Writing LaTeX:** NEVER invent a `\cite{...}` key. Take keys from `ref_list()`, check with `verify_citations()`, and enrich missing BibTeX via `enrich_bib_metadata()`. `list_references()` returns the whole BibTeX: avoid it for a survey.
5. **When NotebookLM is unavailable:** never stop writing. `ref_query` then quotes the PDFs on this computer, and `notebooklm_query` returns the local `.bib` entries and `materials/REFERENCES.md` with a `degraded` reason: use only what those files say, tell the author the reason once, and suggest signing in again in Settings > Accounts.
