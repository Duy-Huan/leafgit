---
name: ieee-literature-synthesis
description: Structure Section I (Introduction) and Section II (Related Work) for Q1-Q2 IEEE papers using thematic taxonomies, critical synthesis, comparative attribute matrices, and tight gap-to-design alignment. Invoke when drafting or restructuring literature reviews and positioning arguments.
---

# IEEE Literature Synthesis & Research Positioning

Transform collections of prior papers into a sharp, thematic scholarly narrative that establishes novelty and justifies the proposed design.

## 1. Anti-Patterns to Eliminate

- **Chronological "Laundry-List" Summaries:** NEVER write *"Author A [1] proposed X. Author B [2] proposed Y. Author C [3] proposed Z."*
- **Uncritical Citation Dumping:** NEVER group 8–10 citations into a single vague claim without distinguishing their underlying mechanisms or trade-offs.
- **Disconnected Related Work:** NEVER end a Related Work subsection without explicitly contrasting that body of work against the proposed method.

## 2. Thematic Taxonomy Construction

1. **Organize by Technical Paradigm, Not Chronology:** Partition prior work into 2–4 mutually exclusive, collectively exhaustive (MECE) technical axes (e.g., by optimization paradigm, architectural mechanism, hardware target, or supervision regime).
2. **Paragraph Synthesis Structure:**
   - **Opening:** Define the paradigm and its core operating principle.
   - **Representative Works:** Synthesize representative methods by *how* they advance or trade off key properties (accuracy, efficiency, generality, assumptions).
   - **Structural Limitation:** Identify the fundamental bottleneck shared by the entire category—not merely a minor implementation quirk of one paper.
   - **Positioning Pivot:** Close the paragraph by stating precisely how the proposed approach overcomes or reconciles that limitation.

## 3. Comparative Positioning Matrix (Recommended for Q1–Q2)

For crowded research domains, synthesize prior SOTA and the proposed method in a compact **Qualitative Comparison Table** (in Section I or II) using binary/categorical markers ($\checkmark$, $\times$, $\circ$) across 4–6 decisive technical dimensions (e.g., calibration-free, hardware-agnostic, closed-form, dynamic-shape support, memory overhead). Every column MUST correspond to a gap argued in the text.

## 4. Gap-to-Contribution Traceability

Enforce strict 1-to-1 alignment across the paper's narrative spine:
- Every **Research Gap** identified in Section I–II MUST map to a specific **Design Choice** in Section III.
- Every **Contribution** claimed in Section I MUST be non-overlapping, falsifiable, and directly backed by quantitative evidence in Section IV.