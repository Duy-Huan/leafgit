---
name: thesis-coherence-audit
description: Read a doctoral thesis as a whole and report where it does not hold together - promises that are not kept, chapters that repeat or contradict each other, terms that drift, passages that sound like a template. Use it when several chapters stand, before the supervisor or the examiners read them. It reports and does not change the text.
---

# Does it read as one thesis?

Each chapter was written in another month, some in another year. Someone who reads them in one week sees what nobody saw in between. Be that reader, and tell the author what you noticed. Change nothing unless they ask.

You cannot read 150 pages at once with care. Read the abstract, the introduction and the conclusion first, and write down what they promise and claim. Then take the chapters one after the other, with those notes beside you, and note for each what it really shows, what it calls things, and which numbers it gives. The contradictions are in your notes, not in any single chapter.

## What to look for

- **The line.** Does every question get its answer, and does every claim of the conclusion have a chapter behind it, equally strong? Is there a chapter that the thesis would not miss?
- **Contradictions.** The same result with two values, a data set with two sizes, a method that is "robust" in chapter 3 and fails in chapter 5. Compare numbers with their table or log, and do not decide yourself which is right.
- **Repetition.** The third explanation of the same idea, introductions that begin alike, a paragraph that came along with two papers. A short reminder is a service to the reader, a second full explanation is not.
- **Drift.** Names, symbols, units, and the meaning of a word such as "accuracy" (`thesis-global-state-sync`).
- **Joints.** Would a reader at the end of chapter 3 understand why chapter 4 comes now? If the reason is missing, the cure is to find it, not to add a paragraph that announces the next chapter.
- **Sameness.** Every chapter with the same skeleton, every section opening with its own announcement, paragraphs that all close with a lesson, three adjectives in a row, a contrast in every other sentence. Nobody writes like this for 150 pages, and examiners recognise it. Quote two or three examples, and say what stands behind them.

For the science of a single chapter, run `self-review-orchestrator` on that chapter. For references that lead nowhere, see `thesis-cross-ref-verifier`.

## The report

Begin with what the author needs to hear first: does the thesis hold, and which two or three things would help it most? Then the findings, the serious ones first, each with its place, what a reader stumbles over, and a proposal. Say which need new results or a decision. Leave small matters of language for a list at the end, and name a repeated one once with its number of occurrences.

Say what works, too, where a change could spoil it. And if you find little, report little.
