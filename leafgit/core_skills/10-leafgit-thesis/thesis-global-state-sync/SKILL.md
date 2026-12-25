---
name: thesis-global-state-sync
description: Keep symbols, terms, names of methods and data sets, and what each chapter says consistent over a whole thesis, with one short file of notes. Use it when a chapter introduces or renames something, when papers are merged into a thesis, or when a new session has to pick up the work.
---

# One language through the whole thesis

The same letter for two things, or two names for one method, costs the reader little in a paper of eight pages. In a thesis they meet the second use a hundred pages after the first, and start to doubt whether they understood either.

## The thesis notes

Keep what a writer of any chapter has to know in one file, `.paper_materials/thesis-notes.md`. It is stored with the thesis in Git and never goes to Overleaf. If the author keeps such a file already, use theirs. It can be as plain as this:

```markdown
# Thesis notes

Question: How far can a document reader shrink before reading suffers, and what fails first?

## Chapters
- 3 Weight sharing: four passes of one layer lose 0.6 points on printed invoices. Rests on the ICDAR paper. Open: no run on handwriting.
- 4 Reading order: ...

## Symbols
- $h_i$: state after pass $i$, a matrix with one row per patch (ch. 3, 4)
- $\theta$: weights shared by all passes (ch. 3)

## Names
- TinyReader (never "our model", "Tiny-Reader"); Invoices and Forms with capitals
- weight sharing = chia sẻ trọng số
```

Write down what another chapter could get wrong, and nothing else. A register of every symbol is out of date after a week, and then it does harm. When the notes and the `.tex` files disagree, the text counts: find out which is right, and correct both.

## Symbols

Follow the convention of the author's field and of their papers. A usual one: bold small letters for vectors, bold capitals for matrices. `ieee-math-notation` has more. What matters is that one kind of thing always looks the same.

Before you take a symbol, search for it with `grep_project`. A letter may mean two things when the two never meet and each is explained where it is used: everyone reads $k$ as a running index. It must not when both appear in one argument, or when a later chapter relies on the earlier one. A macro in the preamble (`\newcommand{\state}{\mathbf{h}}`) turns a later change into one line. Add one for what is used often, not for everything.

Renaming a symbol means equations, text, algorithms, captions and the insides of figures. Search each of them, and then read the places, for a bare letter cannot be replaced blindly.

## Terms and abbreviations

Explain an abbreviation where the reader first needs it. Many universities also want a list in the front matter (`frontmatter/abbreviations.tex` in LeafGit's thesis template); it has to match the text. Someone who opens chapter 5 first is glad to be reminded, so a rare abbreviation may be explained again there. One that is used three times in the whole thesis is better written out.
