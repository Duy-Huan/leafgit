---
name: notebooklm-query-protocol
description: Think the literature through with NotebookLM, which has read the paper's references. What it is good at, what each tool costs, and what holds for the result. Use it for related work, introductions, baselines, rebuttals and any question about a cited paper.
---

# Thinking with NotebookLM

NotebookLM has read the papers in the author's notebook. You have not. Work with it as with a colleague who knows them well: bring your own idea, listen, doubt, ask on. You decide what to ask, how often, and when you know enough. The argument and the LaTeX are yours.

## What it is good for

It finds facts, but it is more useful for thinking. Some questions that other writers found worth asking, as an idea of the range and not as a list to work through:

- "These three all report gains from depth. Do they agree on why?"
- "What do all of them take for granted that would not hold for scanned pages?"
- "I want to write that attention made recurrence unnecessary. Which of these papers speaks against it?"
- "Here is my paragraph: ... Is it fair to the second paper? What would its authors object to?"
- "What did you expect these papers to discuss that none of them does?"

It does not know the author's paper, so tell it what matters: the problem, the claim, the constraint. An answer that surprises you, or that is too smooth, is a good place to ask on.

## The tools

| Tool | Good at | Takes |
|---|---|---|
| `notebooklm_query("...")` | Talking an idea through, about the whole notebook or, with `cite_keys`, some papers. Pass the `id` of an answer as `after` to go on from it | 20-45 s |
| `ref_query([keys], "...")` | Facts about up to 12 papers. With `each=True` every paper is asked alone and read closer. Without a question: what each is about | 20-45 s |
| `ref_search("words")` | The papers' exact words: a value, a table row, a definition. Also which paper says something | 5 s |
| `ref_query([key], "words", mode="verify")` | The PDF's own words with the page | 1 s |
| `ref_check(text="...")` or `file="..."` | Whether your sentences say what the papers say, in words of your own | under a minute for a section |
| `ref_list()` | Which papers there are, what each is about, and which NotebookLM has | at once, the first time up to 20 s |

Questions that do not depend on each other can go out side by side. Answers are kept, so asking the same again costs nothing. "Not stated" in an answer about several papers proves little: ask that paper alone, or search. `read_cited_paper(key, full_text=True)` loads a whole paper into your context, about ten times the cost of asking.

## What holds for the result

- Nothing about a paper from memory, also when you know the paper.
- You write as a researcher writes an article: take what a paper found, say it in your own sentences where your argument needs it, and cite it. The papers' words, in `evidence` too, are there to understand and to check, not to paste or to change a little.
- `ref_check` finds nothing wrong before you call a text with citations done. If you are sure that a sentence it doubts is right, tell the author why: only they can accept it.

## The notebook is the author's

- Never create or choose a notebook. If none is linked, say so once (`lgit link notebooklm`, or Settings > Active paper) and go on with what is here.
- When NotebookLM cannot be reached, the tools say why in `degraded` and answer from the PDFs and the `.bib` on this computer. Use those, tell the author once, and keep writing.
- Cite keys from `ref_list()`. A paper that is missing from the `.bib` is a question for the author.
