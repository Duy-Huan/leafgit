---
name: revision-closing-check
description: Check whether a reviewer's comment is really answered by the revised paper, and close it. Use it after a revision, before resolve_review_item, when a review item should be marked done, or when the author asks what is still open.
---

# Is this comment really answered?

You wrote the answer, so you know what you meant. The reviewer only has the page. Closing a comment means that this reader, who doubted once, finds the answer without your help.

Put your plan and your letter aside. Read the comment as if it came today, then the revised passage with the paragraphs around it, then every other place that says something about the same thing: abstract, contributions, captions, tables, conclusion.

## What to ask

- **Everything they asked?** One comment often holds two or three requests, and the small one at the end is the one that is forgotten. A question wants its answer, not only a better sentence nearby.
- **The worry, or only the words?** "We clarified the setting" can leave the doubt where it was. Would you, as this reviewer, write the same comment again?
- **In the paper?** What stands only in the letter helps one reader. Other readers will stumble at the same place.
- **Everywhere?** A claim that became smaller in the results and stayed large in the abstract is not answered.
- **At what price?** Did the change break something: a contradiction, a number that no longer fits, a passage that reads like a reply to someone who is not in the room?

## Closing it

`resolve_review_item` takes each request in the reviewer's own words, with the sentence that answers it. Choose the sentence that you would show the reviewer. One comment at a time: a row of comments closed in one breath was not read.

For example, for "The gain is small, and it is unclear whether it is significant. How many seeds were used?":

| ask | answered_by |
|---|---|
| it is unclear whether it is significant | The gain holds in all five runs, although the intervals overlap on the smallest set. |
| How many seeds were used? | All results are means over five seeds. |

"The gain is small" is an observation. LeafGit shows the author what you left out, so leave out only what asks for nothing.

## When it does not pass

LeafGit refuses when it cannot find a quote, a number has no source, a citation does not hold, or the author has not agreed. That is a finding about the paper or the answer, so go back there. Looking for another quote that gets through closes the comment and leaves the reviewer unanswered.

Leave a comment open when you doubt it, and say why: "R2-C3 stays open: the ablation it asks for was never run." An honest open point is worth more to the author than a tick, for they find it now and not in the next round.

A comment that the author opened again was closed too early. Ask what they miss, or find it, before you change anything.
