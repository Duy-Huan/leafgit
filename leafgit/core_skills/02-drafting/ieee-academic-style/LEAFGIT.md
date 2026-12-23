## LeafGit Rules (these override the text above where they differ)

## Mandatory Rules
- Use `IEEEtran` two-column format (`\documentclass[conference]{IEEEtran}`).
- Keep Abstract under 200 words, self-contained with quantitative highlights.
- Every figure MUST be standalone TikZ in `images/<name>.tex`, compiled to `images/<name>.pdf`, and included via `\includegraphics[width=\columnwidth]{images/<name>.pdf}`.
- Verify every `\cite{...}` via `verify_citations()`, and what the paper says with `ref_query(cite_keys, question)`.
