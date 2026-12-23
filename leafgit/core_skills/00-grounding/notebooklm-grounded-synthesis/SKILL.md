---
name: notebooklm-grounded-synthesis
description: Turn what the cited papers say into an argument in your own words, true to their strength and limits. Use it when writing related work, positioning, baselines or a comparison from NotebookLM's answers.
---

# From the papers to your argument

Readers want to know what the field understands, where it disagrees or stops, and why this paper is needed there. A list of what each paper did does not tell them. Decide what the paragraph has to show, then choose the papers and the numbers that show it. A number belongs in the text when the argument needs it.

If you cannot say yet what the paragraph shows, you do not need more facts but a better conversation: `notebooklm_query` (see `notebooklm-query-protocol`).

## True to the sources

- Keep the strength of a finding. One experiment is no general law, and an assumption is no theorem.
- Numbers compare only when they were measured alike: same data split, same metric, same setting. Say so when they were not.
- With several keys in one `\cite`, the sentence has to be true for each of them.
- NotebookLM often repeats the papers' own phrases. Put them aside, and write what the finding means for your argument. Exchanging a few words of a sentence is still copying. Terms, names and numbers stay as they are, and the rare quotation gets quotation marks.
- When the papers do not say something, leave it out, or say that they do not. For a gap that the author has to fill, write `% TODO(verify:<key>): what is missing`.

`evidence` in an answer shows the papers' own words. Look at it when a statement carries weight. `ref_check` reads the finished text once more.
