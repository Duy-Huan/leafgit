---
name: notebooklm-claim-verifier
description: Check that the cited papers really say what a LaTeX text claims, and correct it where they do not. Use it before a text with citations is called done, and after polishing.
---

# Do the papers say so?

`ref_check(text="...")` or `ref_check(file="sections/related.tex")` reads every sentence with a citation against its paper. Without arguments it reads the whole paper. NotebookLM judges, and LeafGit compares its quote and your numbers with the paper's text. Sentences with a number that follow on a citation are read too, and the wording of the whole paragraph is compared with the papers it cites. While `pending` is not 0, call it again.

- `problems` come with the paper's own words. Usually the sentence says too much, a number belongs elsewhere, or the key is wrong (`closest` may name the right paper).
- `copied` means that the sentence has the paper's wording, or nearly so. Look away from the paper and write anew what your reader needs from it, with its citation.
- `uncited` numbers are not in the paper cited before them: cite their source, or leave them when they are the author's own.
- If you are sure that a sentence is right all the same, look for the proof with `ref_search` and tell the author. Only they can accept it.

## What it does not see

Read these yourself, with `ref_query([key], "the row's own words", mode="verify")` where it helps:

- tables, formulas, and numbers that stand before the citation in another sentence;
- a comparison of numbers that were not measured alike;
- a limit that belongs to another paper, or a caveat that was polished away;
- a paper described fairly in each sentence and unfairly as a whole.

No matching passage is no contradiction: try the words the paper would use, and otherwise report the value as not verified.
