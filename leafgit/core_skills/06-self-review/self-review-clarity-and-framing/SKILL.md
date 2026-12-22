---
name: self-review-clarity-and-framing
description: Evaluates writing clarity, terminological consistency, equation/symbol definitions, figure-text alignment, and community value.
phase: 06-self-review
---

# Self-Review: Clarity, Framing & Community Value

## Evaluation Checklist
1. **Terminological Consistency**:
   - Flag interchangeable use of distinct technical terms (e.g., mixing up two different metrics, modes, or stage definitions).
   - Verify every acronym is defined at first mention in Abstract and again in Body.
2. **Notation & Equation Hygiene**:
   - Check for undefined variables, reused symbols with conflicting meanings, or unjustified magic thresholds in algorithms.
3. **Figure / Table ↔ Text Alignment**:
   - Verify captions are self-contained and numbers quoted in the main text match the exact values in Tables and Figures.
4. **Question Importance & Community Value**:
   - Is the problem well-motivated with clear practical or theoretical stakes?
   - Does the paper provide enough detail (or commit to releasing code/configs/protocols) for the community to replicate and extend it?

## Output Format
- **Question Importance**: `Positive | Neutral | Negative`
- **Writing Clarity**: `Positive | Neutral | Negative`
- **Value to Community**: `Positive | Neutral | Negative`
- **Specific Clarity Defects**: List with exact `Section / Line / Caption` location.