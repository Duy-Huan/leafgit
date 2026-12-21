---
name: ieee-bibtex-hygiene
description: Audit and clean BibTeX (.bib) files and LaTeX citations to meet IEEEtran.bst standards. Fixes broken LaTeX escaping, capitalization loss, missing publication venues/years, duplicate keys, and stale arXiv preprints. Invoke before finalizing references.
---

# IEEE BibTeX & Citation Hygiene

Ensure every entry in `.bib` files and every `\cite{}` in `.tex` files compiles cleanly under `IEEEtran.bst` without formatting defects or incomplete metadata.

## 1. LaTeX Escaping & Math in Titles

- Detect and fix broken escaping: escaped dollar signs (`\$...\$`), raw Unicode math/Greek characters (`π`, `×`, `≤`, `α`, `–`), or unescaped `&`, `%`, `_`.
- Wrap inline math in titles properly inside braces so `IEEEtran` preserves it: e.g., `title = {{$\pi_0$}: ...}`.
- Replace raw Unicode dashes and quotes with standard LaTeX (`--`, `` ``...'' ``).

## 2. Capitalization Protection

- `IEEEtran.bst` automatically lowercases title words after the first word.
- Protect all acronyms, proper nouns, chemical/mathematical symbols, and named models/datasets inside `{...}` (e.g., `{CNN}`, `{INT8}`, `{TVM}`, `{ONNX}`, `{FP32}`, `{PyTorch}`, `{ViT}`, `{RISC-V}`, `{GPU}`).

## 3. Bibliographic Completeness

- Flag any `@inproceedings` missing `booktitle` or `year`.
- Flag any `@article` missing `journal`, `volume`, or `year`.
- Flag bare title-only entries and list the exact missing fields (`booktitle`, `journal`, `pages`, `year`, `doi`).
- Verify author name formatting (`Last, First and Last, First` or `First Last and First Last`) with no stray commas or truncated `et al.` in the `.bib` field.

## 4. Stale arXiv Preprint Resolution

- Flag `@misc` or `arXiv` entries for papers that have already been published in peer-reviewed journals or conferences.
- Recommend upgrading them to the official published `@inproceedings` or `@article` record (including `pages` and `doi` where available, and removing redundant `http://arxiv.org/...` URLs once published).

## 5. In-Text Citation Discipline

- Verify `\usepackage{cite}` is loaded so consecutive citations compress cleanly (`[1]–[3]`).
- Enforce a non-breaking space before citations (`prior work~\cite{key}`).
- Never use a citation number as a grammatical noun without an author name (write *"Smith et al.~\cite{smith2024} demonstrated..."*, NOT *"[6] demonstrated..."*).