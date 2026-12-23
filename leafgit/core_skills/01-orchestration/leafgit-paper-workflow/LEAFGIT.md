## LeafGit Rules (these override the text above where they differ)

- Literature grounding uses the MCP tools `ref_list()` (which papers NotebookLM has), `ref_query(cite_keys, question)` (up to 12 papers in one question; `each=True` asks each alone; `mode="verify"` quotes the PDF), `ref_search(words)` and, before a text is done, `ref_check()`. Do not write `.leafgit/corpus-map.yaml` or `.leafgit/evidence-ledger.md`: `.leafgit/` belongs to LeafGit, and the answers are kept for you.
