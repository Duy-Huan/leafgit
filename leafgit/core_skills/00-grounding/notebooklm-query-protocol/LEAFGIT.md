## LeafGit Rules (these override the text above where they differ)

## Purpose (Token-Saving & Zero-Hallucination Grounding)
Each LeafGit paper repository binds 1-to-1 to a dedicated Google NotebookLM notebook containing all reference PDFs, arXiv papers, and background notes. Querying NotebookLM via `notebooklm-py` returns concise, source-cited facts and saves 80-95% tokens.

## Mandatory Agent Protocol
1. **Check Binding:** Always call `notebooklm_status()` before drafting Related Work, Baseline Comparisons, Method justifications, or Reviewer Rebuttals.
2. **Never create or choose a notebook:** If none is bound, ask the author to link one (`lgit link notebooklm`, or Settings > Active paper), and keep writing from local references meanwhile (rule 5). Never create notebooks or Overleaf projects. Use `notebooklm_sync_sources(sync_bib_urls=True)` to push arXiv/DOI URLs from `refs.bib`.
3. **Ask, never read. How you ask is up to you.** NotebookLM has read the papers: work with it as with a colleague who knows them. Look at the evidence it gives, ask again when an answer is thin, and send several questions at once when they do not depend on each other.

   | Tool | Good at | Cost |
   |---|---|---|
   | `ref_list()` | Which papers there are, and which NotebookLM has | instant |
   | `ref_query([keys])` | What each paper is about | instant when kept |
   | `ref_query([keys], "question")` | Comparing up to 12 papers in one answer | 20-45 s |
   | `ref_query([keys], "question", each=True)` | Facts of every paper: it reads one paper closer than several | about 25 s for four |
   | `ref_search("words of the paper")` | An exact value, table row or definition; which paper says something | about 5 s |
   | `ref_query([key], "words", mode="verify")` | The PDF's own words with the page | under 1 s |
   | `notebooklm_query("question")` | The whole notebook: themes, disagreements, gaps. For a follow-up pass `use_cache=False`. Without a question it suggests some | 20-45 s |
   | `ref_check(text="...")`, `ref_check(file="...")` | Whether your sentences say what the papers say: those with a `\cite`, and those with a number right after one | 25-40 s for a section |

   - "Not stated" in an answer about several papers is no proof: ask that paper alone, or search for the words.
   - No evidence ledger is needed: LeafGit keeps the answers and the verdicts.
   - `read_cited_paper(key, full_text=True)` costs about ten times as much. Use it only when nothing above answered.

   Three rules hold however you work:
   - Write nothing about a paper from memory.
   - Write a number only after you saw it in the paper's words (`evidence`, `ref_search` or `mode="verify"`).
   - Run `ref_check` before you say that a text with citations is done, and correct what it lists. When you are sure that a sentence is right all the same, tell the author why: only they can accept it.
4. **Verify Citations Before Writing LaTeX:** NEVER invent a `\cite{...}` key. Take keys from `ref_list()`, check with `verify_citations()`, and enrich missing BibTeX via `enrich_bib_metadata()`. `list_references()` returns the whole BibTeX: avoid it for a survey.
5. **When NotebookLM is unavailable:** never stop writing. `ref_query` then quotes the PDFs on this computer, and `notebooklm_query` returns the local `.bib` entries and `materials/REFERENCES.md` with a `degraded` reason: use only what those files say, tell the author the reason once, and suggest signing in again in Settings > Accounts.
