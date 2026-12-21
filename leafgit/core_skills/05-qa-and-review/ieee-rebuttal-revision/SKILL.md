---
name: ieee-rebuttal-revision
description: Draft structured, diplomatic, and evidence-backed Response to Reviewers letters and generate tracked marked-up manuscript revisions using LeafGit diffs for IEEE Major/Minor Revision cycles. Invoke when addressing peer-review comments.
---

# IEEE Rebuttal & Major/Minor Revision Workflow

Convert reviewer critiques into a clear, respectful, verifiable **Response to Reviewers** document paired with cleanly highlighted manuscript revisions.

## 1. Decomposition & Triage

1. Parse the decision letter into individually numbered items: `AE-1, AE-2, ...` (Associate Editor) and `R1-1, R1-2, R2-1, ...` (Reviewers).
2. Split compound paragraphs containing multiple questions into distinct sub-items (`R1-2a`, `R1-2b`) so zero sub-questions go unanswered.
3. Classify each item before drafting:
   - **Actionable Revision:** Requires text clarification, new ablation/experiment, or added citation.
   - **Misunderstanding:** Reviewer missed existing text -> clarify politely *and* improve manuscript clarity so future readers do not make the same mistake.
   - **Out-of-Scope / Disagreement:** Acknowledge the merit of the suggestion, provide principled technical justification grounded in evidence, and explicitly scope it as future work where appropriate.

## 2. Three-Layer Response Format

Every item in the Response Letter MUST follow this exact structure:
1. **Reviewer Comment:** Quote the reviewer's comment verbatim (italicized or shaded box).
2. **Author Response:** Begin with a concise, respectful acknowledgment (avoid sycophancy or defensiveness). Answer directly with concrete technical reasoning and new quantitative results where applicable.
3. **Manuscript Revision:** State the exact location (`Section X.Y, Page Z, Table W`) and quote the revised/added text verbatim so the reviewer can verify the fix without hunting through the PDF.

## 3. LeafGit Marked-Up vs. Clean Manuscript Discipline

- Define a toggleable LaTeX macro for tracked changes:
  - Marked-up version: `\newcommand{\rev}[1]{\textcolor{blue}{#1}}`
  - Clean version: `\newcommand{\rev}[1]{#1}`
- Cross-check all `\rev{...}` blocks against `git diff` in LeafGit to guarantee 100% alignment between the Response Letter quotes and the submitted marked-up PDF.