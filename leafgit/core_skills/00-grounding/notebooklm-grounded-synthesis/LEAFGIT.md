## LeafGit Rules (these override the text above where they differ)

- The evidence is what `ref_query` returned, not `.leafgit/evidence-ledger.md`: do not create that file or `.leafgit/corpus-map.yaml`. The same question about the same papers is answered from LeafGit's cache.
- Fill a comparison matrix with one question for up to 12 papers: `ref_query(["a", "b", "c"], "Table: method, dataset, metric, best value, limitation")`. `[citekey]` marks the paper a statement comes from.
- Before a number goes into the paper, confirm it with `mode="verify"`.
