---
name: revision-reviewer-intent
description: Find out what a reviewer's comment is really about and choose how to answer it - change the paper, run an experiment, or give reasons. Use it when triaging reviews, when reviewers contradict each other, or when a comment seems wrong.
---

# What the reviewer is worried about

A comment is a symptom. "Add an experiment on X" may mean that the reader does not believe the claim reaches X; then a narrower claim answers it as well as the experiment, and today. "Please clarify" may mean that two paragraphs contradict each other. Ask of each comment: what did this reader believe at this point, and what would have kept them with us?

Read the words as they stand, too. A question deserves an answer, not only a changed sentence, and a comment with three requests has three.

## Comments belong together

- The same worry comes from two reviewers in different words, or in five comments of one. Say so with `related`, and solve it once where it starts.
- Reviewers can want opposite things: shorter and more detailed, bolder and more careful. Name it with `conflicts_with`. There is usually a paper that serves both, because they stumbled over different things: what one calls too long is often not what the other misses. If there is not, the author chooses, and the letter tells both openly.
- What the editor writes weighs most. It names what the decision depends on.

## Three ways to answer

**Change the paper** when the reader had a point, also when they are wrong in the letter but right to have stumbled. If they missed something that is there, it was in the wrong place or said too quietly. Tell them kindly where it was, and make it easier to find.

**New results** when the claim matters to the paper and cannot be narrowed. Look into the logs first; what was measured is often only not reported. If it was not measured, write in `experiment_spec` what exactly has to be run, so that the author can judge its cost, and offer what the paper would say without it.

**Reasons alone** when the request rests on a misunderstanding, would make another paper of this one, or is wrong. Then say what is right about the comment, and give the evidence. Look twice before choosing this: is the paper really innocent?

On prior work the reviewer is often right. Talk it through with NotebookLM before you defend a novelty claim: has one of the cited papers done this already, and what exactly is left that is new? A smaller claim that holds is worth more than a large one that a reviewer has seen through.

## How much it weighs

`Major` is what could sink the paper: claims, evidence, novelty, soundness, whether the work can be repeated. Everything the reader can overlook is `Minor`. Do not make a comment smaller because it is hard.
