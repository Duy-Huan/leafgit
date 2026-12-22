---
name: self-review-literature-novelty
description: Grounded prior-art check, novelty scoring, and research trajectory positioning against local references (.ref/pdfs, NotebookLM) and recent literature.
phase: 06-self-review
---

# Self-Review: Literature & Novelty Audit

## Objective
Verify whether the paper's claimed originality holds up against state-of-the-art prior art, mirroring literature-grounded agentic review.

## Evaluation Checklist
1. **Claimed Contributions vs. Actual Novelty**:
   - Extract every bulleted contribution from the Introduction.
   - Classify each as: *Fundamental Novelty*, *Architectural/Applied Combination*, or *Incremental Engineering*.
   - Flag any overstated claims (e.g., "first to...", "novel framework") if components are established methods merely combined.
2. **Prior-Art Grounding**:
   - Cross-check the Related Work section against `.ref/index.json` and `00-grounding/notebooklm-corpus-registry`.
   - Identify missing recent baselines, foundational benchmarks, or directly competing threads.
3. **Research Trajectory & Positioning**:
   - Does the paper clearly state *why* existing SOTA fails on the exact constraint this paper addresses?
   - Does it compare fairly against the strongest recent methods rather than outdated baselines?

## Output Format
- **Novelty Rating**: `1–5` (with brief justification per contribution).
- **Missing/Weak Prior Art**: Bullet list of specific research threads or baseline families absent from the draft.
- **Overclaim Flags**: Exact quoted sentences requiring hedging or re-framing.