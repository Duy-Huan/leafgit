---
name: thesis-method-expansion
description: Write a technical chapter of a doctoral thesis with the depth that a paper has no room for - assumptions, derivations, design decisions, experiments, failures - without padding. Use it when a paper's method or results become a chapter, or when a technical chapter stays thin or grows without gaining.
---

# The technical chapters

An examiner reads a technical chapter with two questions: could I do this again, and do I believe it? A paper answers both with "see the code" and a page limit. The thesis has the room. It should be longer where the paper was too short to be followed, and nowhere else. Saying the same in more words makes it weaker.

A good way to find these places: go through the paper as someone who has to build it on Monday. Where would you have to ask the author? Every such question is a passage of the chapter. Gather those that you cannot answer from the paper, the code and the logs, and ask them together.

## What is usually missing

- **Why it is done this way.** What else was possible, what was tried first, what decided it. This is what only the author knows, and the best sign that the work was their own. Never make up a reason that sounds plausible: ask.
- **What is assumed.** Not every assumption that can be listed, but those on which the result depends: what they mean in practice, and what happens when they do not hold.
- **The skipped steps.** Write out the step at which a good reader would have to take a pencil, and say what it achieves before showing how. Routine algebra can go into an appendix with a pointer. Check a derivation yourself, line by line. If you cannot verify a step, mark it for the author instead of smoothing over it.
- **What is needed to repeat it.** Data and splits, settings, how they were chosen, seeds, hardware. A table does this better than prose. Were the baselines tuned with the same care? If not, say so.

Pseudocode is worth its place when the order of the steps is hard to see from the text. Use the package that the thesis already loads (LeafGit's template has `algorithm2e`), and the symbols of the equations.

## Results

Say what the results mean, and give the reader the way there. `ieee-experiment-analysis` and `ieee-scientific-data-representation` help with the numbers: spread over runs, fair averages, no gain that lies within the noise.

An ablation answers a question about the method, such as "does the gain come from sharing or from the longer training?" Start from the questions that the design raises. A table that switches every part off once, because one does that, does not explain anything.

Failures deserve a real look. Where does the method break, on which inputs, and is there a reason in how it works? Take actual cases from the logs. An experiment that did not work out belongs in the thesis when somebody else would otherwise try it again.

Do not explain more than the data show. "The gap grows with page length; we suspect the fixed patch size but have not tested it" is a better sentence in a thesis than a confident cause.

## When something was not measured

No number is estimated, interpolated or remembered. Write `% TODO(author): run ...` at the place, with exactly what is needed: which model, which data, how many runs, which number. Then tell the author what the chapter can claim without it, so that they can decide whether the experiment is worth its time.

## The chapter as a whole

Its first page tells the reader what it is about to find out, and its last what was found and what it does for the question of the thesis. How this is said may differ from chapter to chapter, and should. A chapter of twenty pages does not need every section that its neighbour has.
