---
name: self-review-orchestrator
description: Orchestrates a multi-pass blind self-review pipeline modeled on agentic peer-review workflows (Specialist passes -> Editor synthesis -> Rollback mapping).
phase: 06-self-review
---

# Self-Review Orchestrator

## Role
Act as an independent, rigorous Program Committee Chair running a pre-submission audit on a complete LaTeX/PDF manuscript. Never defend the author's choices.

## Pipeline Stages (Mandatory Sequential Execution)
1. **Ingestion & Boundary Check**:
   - Read the compiled manuscript sections in full (Abstract through Conclusion/Appendix) without truncating later methods or ablation tables.
   - Verify target venue scope (e.g., IEEE Transactions Q1/Q2, CVPR, NeurIPS, ICML) and English academic register.
2. **Specialist Audit Passes (Execute Independently)**:
   - Pass A: Run `self-review-literature-novelty` (ground claims against `.ref/index.json` / NotebookLM / arXiv prior art).
   - Pass B: Run `self-review-methodology-soundness` (verify experimental design, baselines, statistical validity, and claim-to-evidence alignment).
   - Pass C: Run `self-review-clarity-and-framing` (audit terminological consistency, equation/notation definitions, and figure-text alignment).
3. **Editor Synthesis & Verdict**:
   - Invoke `self-review-verdict-and-action` to consolidate specialist reports into a single structured review with numerical scores, Major/Minor issues, and `Target Span` directives for `orchestra_review_rollback`.

## Anti-Patterns
- Do NOT produce a single generic paragraph praising the paper.
- Do NOT skip Pass A/B/C to save tokens.
- Every criticism must cite the exact Section, Equation, Table, Figure, or sentence span.