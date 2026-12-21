---
name: leafgit-paper-workflow
description: Orchestrate multi-stage IEEE Q1-Q2 manuscript authoring, TikZ/PGFPlots visual engineering, and peer-review revision inside LeafGit with NotebookLM CLI grounding. Prevents single-shot monolith generation, citation hallucinations, and unverified graphics by enforcing corpus registration, Evidence Ledger caching, incremental section drafting, visual QA, and fail-closed verification gates.
---

# LeafGit IEEE Q1-Q2 Paper Authoring Workflow

Execute manuscript drafting, visual generation, and revision in strict incremental stages to preserve scientific rigor, token efficiency, factual grounding, publication-grade visuals, and clean Git diffs.

---

## 0. Active Skill Routing Map

Load ONLY the skills required for the active stage to keep agent context lean:

- **Stage 1 — Grounding (`00-grounding/`):** `notebooklm-corpus-registry`, `notebooklm-query-protocol`.
- **Stage 2 — Prose & Data Drafting (`02-drafting/`):** `ieee-academic-style` (always active), `ieee-math-notation`, `ieee-literature-synthesis`, `ieee-experiment-analysis`, `ieee-table-architecture`, `ieee-scientific-data-representation`, `ieee-data-visual-encoding`, `ieee-abstract-craft`.
- **Stage 3 — Vector Visuals (`03-visuals-tikz/`):** `ieee-tikz-design-system`, `ieee-tikz-architecture-layout`, `ieee-pgfplots-scientific-charts`, `ieee-tikz-visual-qa`.
- **Stage 4 — QA & Revision (`04-qa-and-review/`):** `notebooklm-claim-verifier`, `ieee-bibtex-hygiene`, `ieee-reviewer-audit`, `ieee-latex-typesetting-qa`, `ieee-rebuttal-revision`.

---

## 1. Stage 1 — Workspace & NotebookLM Grounding (Before Drafting)

Before writing or editing any prose, table, or figure:
1. **Local Experiment Fact Sheet:** Inspect workspace artifacts (experimental logs, CSV/JSON tables, scripts, figures, and existing `.tex`/`.bib` files) to lock exact internal metrics, hardware specs, dataset splits, sample sizes, and notation.
2. **External Literature Grounding (`00-grounding/`):**
   - Run `notebooklm-corpus-registry` to verify `.leafgit/corpus-map.yaml` maps every target `\cite{bibkey}` to its NotebookLM `(notebook_id, source_id)`.
   - Run `notebooklm-query-protocol` to extract only missing external facts via schema-constrained micro-queries and cache them in `.leafgit/evidence-ledger.md`. NEVER dump raw reference PDFs into agent context.
3. **Zero Fabrication Rule:** Never invent, interpolate, or extrapolate unverified internal or external numbers. Insert `\todo{...}` or `% TODO(verify:<bibkey>): ...` whenever data is missing.

---

## 2. Stage 2 — Incremental Section-by-Section Drafting

Draft or revise **at most one major section per turn** to prevent context dilution and verbatim repetition. Apply `ieee-academic-style` to every section and follow this dependency order for new manuscripts:

1. **Section III (Methodology):** Lock mathematical notation, equations, algorithms, and complexity (`ieee-math-notation`), plus design rationale and trade-offs.
2. **Section IV (Experiments) & Data Tables:**
   - Govern statistical aggregation, precision, and missing-data markers via `ieee-scientific-data-representation`.
   - Typeset adaptive single-column (50%) or double-column (100%) `booktabs`/`siunitx` tables via `ieee-table-architecture`.
   - Write root-cause, ablation, sensitivity, and failure-case analyses via `ieee-experiment-analysis` paired with source-verified baseline protocols (`notebooklm-grounded-synthesis`).
3. **Section I (Introduction) & Section II (Related Work):** Frame motivation, thematic taxonomy, and gap-to-design alignment strictly from `.leafgit/evidence-ledger.md` (`notebooklm-grounded-synthesis`, `ieee-literature-synthesis`).
4. **Abstract, `Index Terms`, & Section V (Conclusion) — ALWAYS LAST:**
   - Draft the Abstract and `Index Terms` strictly via `ieee-abstract-craft` (5-move blueprint + IEEE Xplore self-containment + 5-Point Abstract Audit).
   - Synthesize Section V as architectural takeaways and future directions without cloning Abstract phrasing.

---

## 3. Stage 3 — Vector Figures & Visual QA (`03-visuals-tikz/`)

Whenever authoring or updating architectural diagrams, quantitative charts, or qualitative comparison grids:
1. **Encoding & Design System:** Apply `ieee-data-visual-encoding` and `ieee-tikz-design-system` (true-to-column physical width, colorblind-safe muted palette, standalone PDF compilation, zero blind `\resizebox`).
2. **Build by Figure Type:**
   - *System / Neural / 3D Tensor Diagrams:* Use `ieee-tikz-architecture-layout`.
   - *Quantitative Plots:* Use `ieee-pgfplots-scientific-charts` reading directly from verified `.csv`/`.dat` logs.
3. **Mandatory Visual QA Gate:** Run `ieee-tikz-visual-qa` (compile standalone PDF -> verify `pdfinfo` bounding box -> rasterize at 300 DPI -> inspect 8-point defect checklist -> bounded self-repair up to 3 iterations) before including `\includegraphics{figures/<fig>.pdf}` in the manuscript.

---

## 4. Stage 4 — Pre-Commit Verification & Submission Gate

Before reporting task completion to the author:
1. **Factual & Citation Audit:** Run `notebooklm-claim-verifier` on every citation-bearing sentence. Any `[UNSUPPORTED / FABRICATED]` or `[MISATTRIBUTED]` verdict is a **HARD BLOCKER** that must be resolved before commit.
2. **Style & Abstract Check:** Verify zero `Bold Label:` bullet spam, zero laundry-list sentences, consistent IEEE typography (`ieee-academic-style`), and pass the 5-Point Abstract Audit (`ieee-abstract-craft`) if the Abstract was touched.
3. **Reference Check:** Audit added or modified `.bib` entries and `\cite{}` calls (`ieee-bibtex-hygiene`).
4. **Typesetting Check:** Confirm zero broken references, zero `Overfull \hbox`, clean float placement, and double-blind compliance (`ieee-latex-typesetting-qa`).
5. **Scientific Audit:** Run `ieee-reviewer-audit` on major milestones and report any **Blocker** or **Major** risks in the chat summary (never pollute `.tex` prose with meta-commentary).

*Post-Review Revision Cycle:* When processing a peer-review decision letter, invoke `ieee-rebuttal-revision` to decompose comments into `AE/R1/R2` items, draft the 3-layer Response Letter, and generate synchronized `\rev{...}` marked-up and clean PDFs from LeafGit diffs.

---

## 5. Stage 5 — LeafGit Diff Discipline

- Preserve existing user macros, `\label{}` identifiers, figure paths, and custom packages unless explicitly instructed to refactor.
- Localize edits strictly to the target section or standalone figure file so Git worktree diffs remain minimal and reviewable line by line.
- Avoid reformatting untouched paragraphs or reordering unrelated BibTeX entries in the same commit.