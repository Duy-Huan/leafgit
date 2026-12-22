---
name: notebooklm-grounded-synthesis
description: Transform verified NotebookLM Evidence Ledger entries into original, hallucination-free IEEE LaTeX prose. Enforces zero-extrapolation grounding, attribute-locked taxonomy synthesis, multi-citation purity, and anti-plagiarism paraphrasing.
---

# Grounded Academic Synthesis from NotebookLM Evidence

Convert structured facts in `.leafgit/evidence-ledger.md` into publication-grade LaTeX sections without introducing unverified claims or verbatim text leakage.

## 1. Strict Grounding & Zero-Extrapolation Rules

1. **Ledger-Only External Claims**
   - Every external technical claim (prior-art mechanism, complexity, dataset, baseline score, or stated limitation) written into `.tex` MUST trace to an entry in `.leafgit/evidence-ledger.md` paired with a verified `bibkey` from `.leafgit/corpus-map.yaml`.
   - NEVER supplement missing details from pretrained model memory.
2. **Missing-Fact Handling**
   - When an attribute resolves to `"NOT_FOUND_IN_SOURCE"`, either issue one narrowed single-source CLI query targeting the relevant section (e.g., experimental setup or appendix), or omit the claim and insert `% TODO(verify:<bibkey>): <missing_attribute>`.
3. **Epistemic Scope Fidelity**
   - Preserve the exact strength and boundary conditions of each retrieved fact. Never inflate a bounded empirical observation into a universal claim, and never convert an assumption into a proven theorem during stylistic rewriting.

## 2. Synthesis Patterns for IEEE Sections

- **Taxonomy & Related Work (`ieee-literature-synthesis`):** Populate a fixed-axis comparison matrix (rows = `bibkey`, columns = architectural paradigm, assumptions, complexity, limitations) exclusively from ledger entries before writing prose. Draft contrasts strictly from populated cells.
- **Baseline & Method Attribution (`ieee-experiment-analysis`):** Report external baseline numbers only alongside their exact evaluation protocol (dataset split, resolution, metric definition) verified from single-source queries. Flag protocol mismatches explicitly rather than comparing incompatible numbers silently.
- **Multi-Citation Cluster Purity:** When grouping multiple references in one citation (`~\cite{k1,k2,k3}`), verify that the exact clause holds true for **every** paper in the cluster. Never attach tangential papers to pad citation count.

## 3. Anti-Plagiarism Paraphrasing Discipline

- NotebookLM responses frequently echo phrasing from source PDFs. NEVER copy NotebookLM prose verbatim into `.tex`.
- Synthesize exclusively from atomic structured facts (entities, mechanisms, numbers, trade-offs) and render fresh prose adhering strictly to `ieee-academic-style`.