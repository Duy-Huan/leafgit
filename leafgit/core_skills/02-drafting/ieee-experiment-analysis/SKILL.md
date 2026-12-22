---
name: ieee-experiment-analysis
description: Elevate Section IV (Experiments) to Q1-Q2 IEEE journal standards with rigorous evaluation protocols, statistical reporting, root-cause attribution, ablation and sensitivity studies, Pareto trade-off analysis, and candid failure-case discussion. Invoke when drafting or upgrading experimental sections.
---

# IEEE Experimental Rigor & Analytical Reporting

Move beyond surface-level number narration to deliver deep, reproducible, reviewer-proof empirical analysis.

## 1. Reproducibility & Protocol Completeness

State all experimental parameters unambiguously in Section IV.A:
- **Datasets & Splits:** Exact benchmark names, versions, train/val/test partitions, and preprocessing.
- **Baselines:** Exact versions, configurations, precision modes, and whether numbers are reproduced under identical hardware/protocol or quoted from published papers.
- **Hardware & Environment:** Processor models, memory/VRAM limits, power modes, software stack, warm-up protocol, and measurement tools.
- **Statistical Rigor:** Report `mean ± std` (or median with IQR/percentiles for skewed latency) across multiple seeds/runs whenever stochasticity or system variance exists. Specify sample sizes ($N$).

## 2. Analytical Depth (Beyond Table Narration)

NEVER merely repeat numbers already visible in a table. Every analytical paragraph must follow the **Observation -> Root-Cause -> Implication** pattern:
1. **Observation:** Highlight the decisive trend, anomaly, or Pareto frontier shift.
2. **Root-Cause Attribution:** Explain *why* the behavior occurs in terms of memory bandwidth, arithmetic intensity, numerical distribution, architectural bottleneck, or optimization dynamics.
3. **Implication:** Connect the finding back to the paper's core thesis or deployment trade-offs.

## 3. Mandatory Q1–Q2 Evaluation Pillars

1. **Main Quantitative Comparison:** Benchmark against strong, up-to-date, precision-fair SOTA baselines across multiple datasets or workload families.
2. **Ablation Study:** Isolate the marginal contribution of each major architectural/algorithmic component by systematically enabling/disabling or replacing it under identical conditions.
3. **Hyperparameter / Design Sensitivity:** Analyze sensitivity to critical design parameters (e.g., block size, threshold, regularization weight, bit-width) to demonstrate stability rather than brittle tuning.
4. **Efficiency & Pareto Trade-Offs:** Report quality alongside computational cost (latency, throughput, FLOPs, peak memory, energy, or artifact size).
5. **Failure Cases & Limitations:** Candidly analyze regimes where the proposed method underperforms, degrades, or hits hardware/theoretical boundaries, explaining the root cause and scoping future remedies.