## LeafGit Rules (these override the text above where they differ)

- LeafGit keeps the registry itself. Do not write `.leafgit/corpus-map.yaml`: call the MCP tool `ref_list()`. `synced` and `remote-only` papers are in NotebookLM, `pending-sync` has only a PDF on this computer, `no-pdf` has neither.
- `[UNMAPPED_SOURCE]` is a paper with the status `no-pdf`. `ref_draft_pdf(doi)` and `ref_commit_pdf` file an open copy and upload it. Without an open copy, ask the author for the PDF.
- A paper has one notebook, which the author linked. Never create, choose or split notebooks.
