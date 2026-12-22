---
name: self-review-methodology-soundness
description: Audits experimental soundness, claims-to-evidence support, data splits, ablation completeness, and reproducibility.
phase: 06-self-review
---

# Self-Review: Methodology & Experimental Soundness

## Core Principle
A paper cannot be rated sound if its central claims exceed its empirical evidence or if its evaluation protocol is incomplete.

## Evaluation Checklist
1. **Claims Support Audit**:
   - Map each major claim in Abstract/Introduction/Conclusion to a specific Table, Figure, or Proof.
   - Flag **Unsupported Claims** (e.g., claiming "real-time deployability", "generalizability", or "clinical/production readiness" without latency, cross-dataset, or hardware profiling data).
2. **Experimental Soundness & Leakage**:
   - Check dataset size, train/val/test split hygiene (e.g., risk of sample/patient/scene leakage), and number of random seeds / variance reporting.
   - Verify whether aggregate metrics hide per-class or failure-case regressions.
3. **Baseline Fairness & Ablations**:
   - Are all compared models evaluated under identical resolution, budget, hardware, and hyperparameters?
   - Does every newly introduced module/loss term have a dedicated ablation row proving its isolated contribution?
4. **Reproducibility & Mathematical Rigor**:
   - Are hyperparameters, thresholds, and stopping criteria explicitly defined or justified?
   - Are complexity metrics (FLOPs, params, memory, latency) reported alongside accuracy?

## Output Format
- **Claims Support Verdict**: `Positive | Neutral | Negative`
- **Experimental Soundness Verdict**: `Positive | Neutral | Negative`
- **Blocking Flaws (`Needs Exp`)**: List any missing experiments/logs that must be placed in `.paper_materials/02_experimental_logs/` before text auto-fix can run.