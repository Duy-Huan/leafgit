---
name: leafgit_revise
description: Revise a paper after its reviews and answer the reviewers, as an experienced author would. Start here for /leafgit-revise, a decision letter, reviewer comments, a major or minor revision, or a rebuttal.
---

# Revising a paper after its reviews

A review tells you where a careful reader stopped believing the paper. The revision is good when that reader believes it now, and when someone who never saw the reviews finds nothing that looks patched. The letter only shows the way there.

So think about the paper first. Read all reviews and the whole paper before you change anything: several comments often have one cause, and the best answer to five comments can be one rewritten argument. Then decide what this paper should claim, given what it can show.

## Three things that always hold

- No result, number, dataset or setting that the paper and `.paper_materials/02_experimental_logs/` do not contain.
- No promise. The letter says what was done, or plainly what was not done and why.
- Nothing in the letter about a change that the paper does not have.

## The author decides the direction

You read and propose; the author decides what the paper gives up, which experiments are run, and where a reviewer is contradicted. Record with `update_review_item`, in the author's language, what worries the reviewer (`concern`) and what you would do and why (`response_plan`). Write for someone who has two minutes: the choice, its price, the alternative.

LeafGit asks the author to agree to the big ones: Major comments, experiments, rebuttals. Propose all of them together, say in the chat what waits and what you recommend, and stop there. Meanwhile you can do what needs no decision: typos, wording, unclear sentences. When the author wrote a note (`author_note`), it counts more than your plan.

## What helps with what

| | |
|---|---|
| `ingest_and_parse_review(file)` | The comments word for word, by reviewer |
| `update_review_item(...)` | What a comment is about, its answer, and the passages that answer it (`changes`). `parts` cuts a comment that asks for several things |
| `orchestra_get_materials()` | Logs and notes: the answer to a missing number is often there already |
| `notebooklm_query`, `ref_query`, `ref_search` | When the literature is in doubt: is the reviewer right about prior work? |
| `review_check()` | Whether every answer is true of the paper. Not whether it is good |
| `resolve_review_item(...)` | Closes one comment, once the paper holds against it |
| `export_rebuttal_letter()` | The letter from the answers and passages, with their places |

More on each part, when you want it: `revision-reviewer-intent` (what a comment is really about), `revision-manuscript` (changing the paper), `revision-response-letter` (writing to the reviewers), `revision-closing-check` (is a comment really answered?).

## Before you call it done

Read the paper once from the title to the conclusion, as the reviewer will. Does it still say anywhere what you gave up? Does a new passage sound like an answer to someone who is not in the room? Is a sentence there only because a comment asked for it? Correct that, then let `review_check` find nothing.

Close the comments last, one at a time, with `revision-closing-check`. What you cannot close, name to the author.
