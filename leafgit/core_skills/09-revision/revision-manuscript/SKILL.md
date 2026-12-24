---
name: revision-manuscript
description: Change a manuscript after reviews so that it reads as if written in one go - fix the argument and not the sentence, carry a change through the whole paper, keep the author's voice. Use it when editing .tex for reviewer comments.
---

# Changing the paper

The easy way is to add a sentence for every comment. The paper grows, its line gets lost, and every patch shows. Better to ask where in the argument the reader fell off, and to write that part again so that the question does not come up.

- **Often the answer is to take away.** A claim that is too large, an "obviously", a paragraph that nobody needs. A paper that says less and proves it is stronger.
- **Work in paragraphs, not in sentences.** Read the paragraph before and the one after. What does the reader know when they arrive, and what do they need next? Then write the passage again, with the new thought where it belongs and not at the end.
- **The page does not know the reviewers.** No "as suggested", no "it should be noted that", no sudden defence. If a passage only makes sense to someone who read the comment, it belongs in the letter.
- **Keep the author's voice.** Their terms, their sentence length, their way of saying "we". What was good stays, word for word.
- **Say it once, well.** A limitation belongs where the reader would draw the wrong conclusion, not also in three other sections as a formula.

## A change travels

What the paper claims stands in many places: title, abstract, contributions, captions, the discussion of the results, the conclusion, sometimes the keywords. When a claim changes, look for all of them with `grep_project`, also in other words ("any document", "all kinds of", "in general"). They need not say the same sentence. They need to be true together.

The title is the claim that most people read, and the one that is forgotten most often. When the paper now claims less than its title promises, propose a title that fits, together with the other decisions for the author.

The same goes for a number, a name, a symbol, a table that got a column. A method that is now described differently has to fit the experiment that used it.

## What the paper may say

- Numbers come from the paper, the tables and the logs. Compute a mean or a ratio from them if it helps, and say what it is of. When the data are thin (one run, one test set), the text says so without apology.
- A difference within the spread of the runs is no difference; one outside it is one, also when it is inconvenient. A lower number is lower. Say how much, and what the reader gets in exchange.
- What is not known stays open: `% TODO(author): ...` for the author, and never an invented detail in the text. This includes settings, sources of data and reasons for a choice.
- New sentences about cited work are in your own words and cited, and `ref_check` finds nothing wrong in them.

## Then read it

Read the revised section from its first line, aloud in your head. Uneven rhythm, a repeated opening, three sentences that all start with "We", a list where there was an argument: these show where a machine or a tired author was at work. Rewrite those places. Compile, and look at the pages that changed.

Give the passages that answer a comment to `update_review_item(changes=[...])`, copied from the file, and `removed` for what is gone.
