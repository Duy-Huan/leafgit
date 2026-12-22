---
name: self-review-verdict-and-action
description: Synthesizes specialist reports into a final review score, Major/Minor categorization, and leafgit orchestra_review_rollback directives.
phase: 06-self-review
---

# Self-Review: Verdict & Rollback Action Plan

## Scoring & Recommendation Thresholds
Compute an overall readiness score (0–100) weighted across:
- Novelty & Prior-Art Positioning (25%)
- Methodology & Experimental Soundness (35%)
- Claims Support & Evidence Alignment (20%)
- Writing Clarity & Community Value (20%)

Map to recommendation tiers:
- **≥ 85**: Accept-Ready (minor polish only)
- **70–84**: Accept with Revisions (run targeted writing/citation fixes)
- **50–69**: Revise & Resubmit (structural reframing or additional experiments needed)
- **< 50**: Reject / Major Overhaul Required

## Final Report Structure
1. **Summary & Overall Score**: 3–5 sentence neutral summary + score table across all dimensions.
2. **Strengths**: Concise bullets grounded in specific evidence.
3. **Major Comments (Blocking / High Impact)**: Methodological gaps, unsupported claims, missing ablations, weak novelty framing.
4. **Minor Comments (Polish)**: Notation typos, caption mismatches, terminology drift, missing citations.
5. **LeafGit Rollback Directives**:
   - Emit structured action items compatible with `orchestra_review_rollback`:
     - `Action Type`: `TEXT_REWRITE` | `CITE_GROUNDING` | `NEEDS_EXP` (`Awaiting Logs`) | `VISUAL_FIX`
     - `Target Span`: Exact section/paragraph/table/figure label
     - `Required Fix`: Concrete acceptance criterion before marking resolved.