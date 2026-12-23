## LeafGit Rules (these override the text above where they differ)

- NotebookLM has read the papers in the `.bib`. Let it help with the thinking too: `notebooklm_query` for technical axes, disagreements and shared limitations across the notebook, and `ref_query(keys, "...", each=True)` for what each paper does and does not do. You choose the structure and write the LaTeX.
- Every mark in a comparison table needs a source: ask for that property with `ref_query(..., each=True)`, and check "no" with `ref_search`, since a paper that does not mention a property may still have it.
- Cite only papers of the `.bib`. When one is missing, tell the author.
- Before you say that the section is done, run `ref_check(file="...")` and correct what it lists.
