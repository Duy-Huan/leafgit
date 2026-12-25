---
name: thesis-typesetting-layout
description: Set a long LaTeX thesis so that it prints and reads well - front matter, page numbers, chapter openings, long tables, wide figures, captions and lists, appendices. Use it for the look of a thesis, for layout warnings, and before it is printed or handed in.
---

# The look of a thesis

The university's template and regulations come first. LeafGit's `leafgit-thesis` follows one Vietnamese university; whoever uses another keeps that one's class and style files as they are, and works around their quirks in the preamble. Rules for files stand in `thesis_monograph`: a file per chapter in `chapters/`, front matter in `frontmatter/`, figures in `images/`.

## Front matter

Which pages, in which order, with which words (declaration, acknowledgements, abstracts, lists): from the regulations. The author writes the acknowledgements and signs the declaration, so do not invent either. Roman page numbers before the first chapter and Arabic ones from there are usual. In the `book` class `\frontmatter` and `\mainmatter` do this; `report` has neither, and needs `\pagenumbering{roman}` and `\pagenumbering{arabic}`.

## Floats

A thesis page has one column, so the widths of a two-column paper do not apply: measure against `\linewidth`. A figure that was drawn for a narrow column looks coarse when it is stretched to the full width. Set it at a width that suits it, or draw it again from its source with text about as large as the caption.

- Let figures and tables float (`[tbp]`), and refer to them by number. `[H]` everywhere leaves half-empty pages. If they pile up at the end of a chapter, there are often too many for the text around them.
- A table longer than a page needs `longtable` with its head repeated; one wider than a page, `sidewaystable` (package `rotating`) or fewer columns. Do not shrink it with `\resizebox` until nobody can read it.
- `\caption[Short title]{The full caption ...}` keeps the lists of figures and tables readable. Give one where the caption is longer than a line.
- Table captions above, figure captions below, unless the university says otherwise.

## Chapters and appendices

`\include` starts a new page, and in a two-sided `book` a chapter opens on the right-hand page. The blank page before it is meant to be there. For one-sided printing or a PDF, `oneside` removes it. Appendices follow `\appendix`, and each is mentioned in the text.

Packages have an order: `hyperref` late, `cleveref` after it. Long theses also meet clashes of packages that came with different papers. Remove those that nothing uses any more, one at a time, compiling in between.

## Looking at it

`compile_project`, then `latex_problems`. An overfull box of a point or two is not visible; one of twenty is text in the margin. Better than the log is the PDF: turn every page once. A heading alone at the foot of a page, a figure far from its text, a last page with two lines, an equation that runs into its number, accents that are missing. Correct page breaks last, when the text no longer changes, or you will do it twice.

For print, ask what the binder needs: a wider inner margin, embedded fonts, the page size. For small typography `ieee-latex-typesetting-qa` helps, except where it speaks of two columns and blind review.
