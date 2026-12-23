---
name: notebooklm-corpus-registry
description: Which cited papers NotebookLM has, and what to do about one it does not have. Use it when a reference cannot be asked about, or when papers are added to the project.
---

# Which papers NotebookLM has

LeafGit keeps the match between the `.bib` and the notebook itself. There is no file to maintain: `ref_list()` shows it.

| Status | The paper |
|---|---|
| `synced`, `remote-only` | is in NotebookLM: ask about it |
| `pending-sync` | has only a PDF on this computer: `ref_query` quotes it |
| `no-pdf` | is known by its BibTeX entry only |

- For a paper without a PDF, `ref_draft_pdf(doi)` and `ref_commit_pdf` file an open copy and upload it. Without an open copy, ask the author for the PDF.
- What such a paper says stays unknown until someone has read it. Its title and what you remember of it are no source.
- `notebooklm_sync_sources(sync_bib_urls=True)` adds the arXiv and DOI pages of the `.bib`.
- One paper has one notebook, linked by the author. Never create, choose or split notebooks.
