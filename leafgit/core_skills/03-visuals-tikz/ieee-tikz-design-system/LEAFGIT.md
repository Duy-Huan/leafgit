## LeafGit Rules (these override the text above where they differ)

## Mandatory Rules
1. NEVER inline huge TikZ code blocks inside `main.tex`.
2. Create standalone `images/<figure_name>.tex` using `\documentclass[tikz,border=2pt]{standalone}` with libraries `arrows.meta,positioning,shapes.geometric,calc,fit,backgrounds`.
3. Compile `images/<figure_name>.tex` -> `images/<figure_name>.pdf` via `create_and_compile_tikz_figure(...)`.
4. Import compiled PDF into `main.tex` (or thesis chapters) with `\columnwidth` (two-column) or `0.85\linewidth` (single-column / thesis).
