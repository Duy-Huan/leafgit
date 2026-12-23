## LeafGit Rules (these override the text above where they differ)

- `ref_check(text="...")` or `ref_check(file="sections/related.tex")` does this check: NotebookLM judges every sentence with a citation, and LeafGit compares its quote and your numbers with the paper. Without arguments it checks the whole paper. Call it again while `pending` is not 0.
- `problems` holds the paper's own words. Correct the sentence, or the citation key when `closest` names the right paper, and check again. If you are sure that a sentence is right all the same, look for the proof with `ref_search`, and tell the author: only they can accept a sentence.
- A sentence with a number that follows on a citation of one paper is checked against that paper. When the paper does not have it, it is listed in `uncited`: cite its source, or leave it when it is the author's own number.
- `ref_list()` replaces `.leafgit/corpus-map.yaml`, and no evidence ledger is needed.
- Tables and formulas are not checked: compare them yourself with `ref_query(["key"], "<the row's own words>", mode="verify")`. No matching passage is not a contradiction: try the words the paper uses, then report the value as not verified.
