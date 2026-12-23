## LeafGit Rules (these override the text above where they differ)

- The evidence is what `ref_query` and `ref_search` returned, not `.leafgit/evidence-ledger.md`: do not create that file or `.leafgit/corpus-map.yaml`. The same question about the same papers is answered from LeafGit's cache.
- Ways to build a comparison, as you see fit: one question for up to 12 papers (`ref_query(["a", "b", "c"], "Table: method, dataset, metric, best value, limitation")`), the same question to every paper alone (`each=True`: slower, but closer), or `notebooklm_query` for themes, disagreements and gaps across the notebook. `[citekey]` marks the paper a statement comes from.
- A number goes into the paper only after you saw it in the paper's words. Run `ref_check(text="...")` on the finished paragraphs and correct what it lists.
