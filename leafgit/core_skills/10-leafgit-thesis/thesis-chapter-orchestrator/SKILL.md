---
name: thesis-chapter-orchestrator
description: Write or revise a doctoral thesis with LeafGit. How a thesis differs from a paper, which core skill helps with which part, which IEEE rules do not apply, and how to work on one chapter without losing the others. Start here for any work on a thesis or dissertation.
---

# Writing a doctoral thesis

A paper convinces a reviewer of one result. A thesis shows that its author can carry a question over several years: choose it, answer it in parts, and say at the end what is known now that was not known before. Its examiners read all of it, often over several evenings, and then ask about it in person. They have time, and they notice when a chapter was written to fill a plan.

The craft of a good paragraph, equation, table or figure is the same as in a paper, and the other core skills hold it. The skills of this group add what only a thesis has: length, a line through several studies, and an examination.

## Three things that count more than any skill

- **The university's rules.** Order of the parts, margins, language, length, citation style and what a thesis from published papers may look like differ from place to place. Ask the author for the regulations, or look in `.paper_materials/04_conference_guideline.md`. Where they say something, they win, also over the skills here.
- **What the author has done.** Results come from the paper, the author's publications and `.paper_materials/02_experimental_logs/`. What is missing is written as `% TODO(author): ...` and named in your answer.
- **The author's voice.** The author will defend every sentence aloud. Keep their terms and their way of arguing, and do not make them claim more than they would say in the room.

## Which skill helps with what

| Work | In this group | Together with |
|---|---|---|
| The question and the plan | `thesis-blueprint-and-rq` | `orchestra_outline_graph` |
| Papers become chapters | `thesis-paper-compilation` | `ieee-math-notation`, `ieee-bibtex-hygiene` |
| Literature review | `thesis-lit-review-matrix` | `notebooklm-query-protocol`, `notebooklm-grounded-synthesis`, `ieee-literature-synthesis` |
| Technical chapters | `thesis-method-expansion` | `ieee-math-notation`, `ieee-experiment-analysis`, `ieee-scientific-data-representation` |
| Tables and figures | `thesis-typesetting-layout` | `ieee-table-architecture`, `ieee-tikz-design-system`, `ieee-pgfplots-scientific-charts`, `ieee-tikz-visual-qa` |
| Abstract, introduction, conclusion | `thesis-intro-and-conclusion` | `ieee-academic-style` |
| Symbols, names, terms | `thesis-global-state-sync` | `ieee-math-notation` |
| References inside the thesis | `thesis-cross-ref-verifier` | `ieee-bibtex-hygiene`, `notebooklm-claim-verifier` |
| Reading it as a whole | `thesis-coherence-audit` | `self-review-orchestrator`, one chapter at a time |
| Comments of supervisors and examiners | | `leafgit_revise` |
| The defence | `thesis-viva-defense-prep` | |

Open the ones that the task at hand needs. One or two are usually enough.

## Which paper rules stay behind

The IEEE skills were written for two-column papers of a few pages. Their advice on sentences, evidence, notation and honest numbers holds here too. These parts do not:

- limits on length: a conclusion under 150 words, an abstract of 150 to 250, the hunt for every spare line;
- `IEEEtran`, `\columnwidth`, `figure*`, half-width tables, "Section IV" in Roman numerals, `Index Terms`;
- fixed openings, sentence lengths and paragraph shapes. Over 150 pages a pattern that looks tidy on one page becomes a noise that the reader hears everywhere;
- the English word lists, when the thesis is written in another language.

## One chapter at a time

You cannot hold a whole thesis in your head, and you need not. For a chapter, know four things: the question of the thesis, what the chapter has to contribute to it, what the reader already knows when they arrive, and the symbols and names in use. `latex_outline` shows the build of the whole, `grep_project` finds where something was said before, and the thesis notes (`thesis-global-state-sync`) hold the rest. Then read the chapter itself in full, with the last pages of the one before and the first of the one after.

Think about the chapter before you write it. What will the reader believe at its end that they did not at its beginning? If that cannot be said in a sentence or two, talk it over with the author first.

Write as much in one go as belongs together, and read it in its place. If you had to change what the chapter claims, look for the other places that speak of it: abstract, introduction, conclusion, the chapters that build on it.

## When the thesis is in Vietnamese

Write Vietnamese, do not translate. A sentence that only makes sense once it is turned back into English has to be written again.

- Prefer verbs to chains of nouns: "mô hình hội tụ nhanh hơn" and not "sự hội tụ của mô hình được thực hiện một cách nhanh hơn". "Được", "bị", "việc", "sự" and "một cách" are often there only because an English sentence was.
- Give a technical term in Vietnamese where the field has one, with the English in brackets the first time: "cơ chế chú ý (attention mechanism)". Keep the English where nobody uses another word. Then stay with your choice.
- Do without the phrases that fill space: "có thể thấy rằng", "đóng vai trò vô cùng quan trọng", "trong bối cảnh hiện nay", "không chỉ ... mà còn" and "không phải ... mà là" in every paragraph.
- How the author refers to themselves ("tác giả", "luận án", "chúng tôi") is theirs and the university's to choose. Use one of them throughout.
- A decimal comma or a decimal point: follow the university, the same in text, tables and figures.

## Before you call a chapter done

Read it once from start to end as an examiner who has not seen the plan. `compile_project` runs without errors, `ref_check(file="chapters/<name>.tex")` finds nothing wrong, and you have told the author what is still open. Then write down in the thesis notes what this chapter now says.
