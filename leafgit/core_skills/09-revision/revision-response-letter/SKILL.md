---
name: revision-response-letter
description: Write the response letter to the editor and the reviewers (rebuttal, point-by-point response) - short, direct, true to the revised paper. Use it after the paper was changed, or for a rebuttal without changes.
---

# Writing to the reviewers

The reviewer opens the letter months later, with little time and one question: did they take me seriously? They should find the answer to their comment in the first sentence, and be able to check it without searching.

`rebuttal_response` holds your answer to one comment, in English. LeafGit puts the reviewer's words above it and the changed passages with their place below, so do not repeat either.

- **Begin with the answer.** "You are right: the claim went beyond our data, and it is now limited to printed English forms and invoices." Or: "Yes, the numbers are means over five seeds; the caption says so, but the text did not." What was changed and why follows, in as few sentences as it takes.
- **A person writes to a person.** Not every answer needs thanks, and none needs "We sincerely appreciate your insightful comment". If two answers in a row begin alike, change one. The length follows the comment: a typo gets a line.
- **Disagree openly and kindly.** Say what is right about the comment, then your reason with its evidence. No reviewer minds a good argument; everyone minds being ignored.
- **Say what was not done.** "We did not run this experiment, because ... The paper now names it as an open limit in Section 5." That is stronger than a promise, and it is true.
- **Where reviewers disagree,** tell each what the other asked for and how the paper serves both.
- **When one change answers several comments,** explain it once, and point to it from the others in a sentence.
- Numbers and facts in the letter stand in the paper, too. What convinces a reviewer would also convince a reader.

An editor who summed up the reviews gets a short answer of their own: what the paper claims now, and the two or three changes that matter most.

`export_rebuttal_letter()` writes the letter. As long as `review_check()` finds something open, it is marked in the text as a draft. For a version with the changes in colour, LeafGit has Revise Mode: the author need not mark anything by hand.
