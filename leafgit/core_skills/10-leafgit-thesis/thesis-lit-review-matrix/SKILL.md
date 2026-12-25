---
name: thesis-lit-review-matrix
description: Write the background and literature review chapter of a doctoral thesis - what the reader has to know, how the field is ordered, and why the thesis's question is still open - with a comparison table when it helps. Use it for the literature chapter of a thesis.
---

# The literature chapter

A related work section shows that a paper is new. The literature chapter of a thesis shows that its author understands the field: which ideas it rests on, where its people disagree, what everybody assumes, and why the question of the thesis is still open after all that work. The reader should finish it believing that this question had to be asked.

So the chapter needs a view of its own. Before you write, try to say it: "The field has made these models accurate by making them large, and has rarely asked what the size is for." Everything in the chapter supports this view, qualifies it, or makes it understandable. What does none of these can go, however well known.

## Finding the view

NotebookLM has read the papers. Think with it (`notebooklm-query-protocol`): what do these lines of work take for granted, where do two papers report opposite findings, and what would explain it? What speaks against the author's own position? Ask the author too. After years in the field they have opinions that no paper states.

Work with the papers of `refs.bib`. If an important one seems to be missing, tell the author; a claim that "no work has studied this" is only as good as the search behind it, and that search was theirs.

## Order

Order the papers by the idea that separates them, and choose the one that leads to your question. The same papers can be ordered by architecture, by what they assume about the data, or by what they cost to run. For a thesis on small models the last says more than the first. An order that is used in every survey is a good start and rarely the best one.

Within a group, tell how the thinking developed: what an idea solved, what it left, who took it further. A few works in depth, others in a clause. If every paragraph runs "A proposed, B improved, C extended", or every one ends with "however, these methods do not consider", then a pattern has taken the place of an argument.

## What the reader has to know

Basics are there for the later chapters. Explain what those use, in the thesis's own notation, as far as they use it, and send the reader to a textbook for the rest. The derivation of back-propagation proves nothing about the author any more.

## The table

A table is good when the reader wants to compare many works by the same few properties. Then choose the columns from your argument: what separates these works with regard to the question? "Main limitation" as a column often reads like a list of accusations; a property with a value ("needs page layout: yes") is fairer and easier to check. If the works share no common properties, prose compares better.

Each cell is a claim about a paper. Fill it from the paper (`ref_query` with `each=True`, `ref_search` for a value), write "not reported" where the paper is silent, and do not set numbers beside each other that were measured under different conditions without saying so. For the form see `ieee-table-architecture`; for more than a page, `thesis-typesetting-layout`.

## The end of the chapter

The gap should be no surprise by now. Say in the author's words what remains open, and how it leads to the questions of the thesis. Be exact and fair: "has been studied for printed text only" can be checked, "has received little attention" cannot. If a recent paper has come close, name it and say what is still different.

`ref_check(file="chapters/<name>.tex")` finds nothing wrong before the chapter is done. A thesis is compared with its sources by software and by people, so this chapter more than any other has to be in the author's own words.
