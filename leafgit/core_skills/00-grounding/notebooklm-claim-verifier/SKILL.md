---
name: notebooklm-claim-verifier
description: Audit every citation-bearing sentence in a LaTeX draft against its mapped NotebookLM source to detect fabricated claims, misattributions, inexact metrics, and overstated scopes prior to commit or submission.
---

# NotebookLM Post-Draft Claim & Citation Verifier

Perform a fail-closed factual audit of all external claims in a drafted `.tex` section against the ground-truth papers indexed in NotebookLM.

## 1. Verification Workflow

1. **Extract Citation-Bearing Claims:** Parse every sentence in the target `.tex` file containing `\cite{...}`. Split compound sentences into atomic `(claim_text, bibkey)` pairs.
2. **Resolve Source Mapping:** Map each `bibkey` via `.leafgit/corpus-map.yaml` to its exact `(notebook_id, source_id)`. Flag any unmapped key immediately.
3. **Targeted Ground-Truth Check:**
   - First check `.leafgit/evidence-ledger.md` for an exact verified match.
   - For any claim not conclusively covered by the ledger (or altered during stylistic polishing), issue a focused **single-source** NotebookLM CLI verification query asking whether the source explicitly supports, contradicts, or omits the exact claim.

## 2. Audit Dimensions

Evaluate every `(claim_text, bibkey)` pair across five strict checks:
1. **Key & Source Integrity:** Cited `bibkey` matches the intended paper in both `.bib` and `.leafgit/corpus-map.yaml`.
2. **Mechanistic Fidelity:** Described algorithm, loss, architecture, or proof accurately reflects the source.
3. **Quantitative Exactness:** Numbers, metrics, datasets, units, and hardware settings match the source without rounding errors or swapped columns.
4. **Attribution Purity:** No conflation between Paper A and Paper B (e.g., assigning one paper's limitation or result to another).
5. **Scope Calibration:** Polishing passes did not silently exaggerate empirical scope or drop critical caveats/assumptions.

## 3. Verdict Taxonomy & Fail-Closed Gate

Emit a concise verification table in the review output (never modify facts silently without reporting):
- **`[VERIFIED]`** — Directly substantiated by the mapped source.
- **`[OVERSTATED]`** — Directionally true, but prose exaggerates certainty or scope -> narrow wording.
- **`[INEXACT]`** — Metric, setting, or technical term deviates slightly -> replace with exact source value.
- **`[MISATTRIBUTED]`** — Fact belongs to a different paper -> correct `\cite{key}`.
- **`[UNSUPPORTED / FABRICATED]`** — Absent from or contradicted by the source -> **HARD BLOCKER**; remove claim or replace with verified evidence before commit.