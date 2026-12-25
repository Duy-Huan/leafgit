---
name: thesis-cross-ref-verifier
description: Check the references inside a thesis - chapters, figures, tables, equations, appendices, citations - and whether the places they point to hold what was promised. Use it after chapters were moved, merged or renamed, and before the thesis is handed in.
---

# Do the references lead somewhere?

What a machine can see, let it look for. `compile_project`, then `latex_problems`, name undefined and doubled labels. `verify_citations` compares the keys with the `.bib`, and `check_repo_layout` finds files that are included and not there. A thesis needs two or three runs before `??` disappears; if one stays, `compile_project(clean=True)` tells whether it is real.

## What no log shows

- **Numbers typed by hand.** "Chapter 3" and "Table 2" become wrong with the first chapter that moves. Search the text, in the thesis's own language too ("Chương", "Bảng", "Hình", "công thức"), and use `\ref` or `\eqref`. "Chapter 3 of Bishop's book" is right as it is.
- **The wrong target.** After a merge of papers, `\ref{fig:overview}` may lead to another chapter's overview without any warning. Follow the references of a chapter that came from a paper one by one.
- **Promises.** "As we show in Section 5.2": does it show that? "This is discussed later": is it? Read the place, not only its title. If the promise was dropped, drop the sentence.
- **Things that nobody mentions.** A figure or table that the text never uses, or an appendix that no chapter sends the reader to. Either the text needs it, and should say what to see there, or it can go.
- **`\label` before `\caption`.** It then takes the number of the section, and the reference looks right until someone follows it.

## Labels

If labels collide or say nothing, give them the kind and the subject: `fig:sharing-pipeline`, `tab:sharing-ablation`. Leave the chapter's number out: it is the first thing to change. Labels that work can stay as they are. If you rename one, change every `\ref` to it, and compile.

## Citations

Whether a cited paper says what the thesis claims is a different question, and the more important one: `ref_check(file="chapters/<name>.tex")`, with `notebooklm-claim-verifier`. A placeholder such as `[TODO cite]` or `(Author, Year)` is an open question for the author. Do not fill it with a paper that sounds right.
