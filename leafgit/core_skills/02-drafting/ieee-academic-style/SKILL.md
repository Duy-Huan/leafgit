---
name: ieee-academic-style
description: Enforce publication-grade IEEE Transactions and Conference academic prose in LaTeX manuscripts. Governs sentence architecture, information flow, academic grammar, context-precise verbs and adjectives, section rhetoric, and IEEE typography while eliminating LLM/README writing artifacts. Invoke whenever drafting, rewriting, or polishing IEEE paper sections.
---

# IEEE Academic Writing Style Guide

Transform technical facts, mathematical formulations, and experimental logs into concise, authoritative, publication-grade IEEE prose (`IEEEtran` conference or transactions format).

## 1. Hard Bans (Anti-AI & Anti-README Rules)

1. **No `Bold Label:` Bullet Spam in Body Prose**
   - NEVER structure Introduction gap analyses, Methodology explanations, or Experimental discussions as repetitive `• **Label:** explanation` lists.
   - Write cohesive analytical paragraphs governed by topic sentences and logical transitions.
   - *Exception:* A compact 2–4 item numbered or itemized list is permissible ONLY for explicit Contributions at the end of Section I.
2. **No Laundry-List Sentences**
   - NEVER pack more than three distinct architectural components, parameters, or metrics into a single comma-separated sentence.
   - Restrict each sentence to **one primary technical claim** (typical target: 16–28 words).
3. **No Verbatim Cloning Across Sections**
   - Abstract, Introduction, and Conclusion MUST serve distinct rhetorical roles. Never copy-paste identical metric strings or phrasing across sections.
4. **No Promotional, Vague, or Filler Phrasing**
   - Ban LLM clichés and hype: *delve, tapestry, seamlessly, holistic, game-changer, paradigm shift, revolutionary, cutting-edge, unprecedented, embark, foster, underscore, pave the way, in the realm of, it is worth noting that, needless to say*.
   - Ban empty expletive openers (*"There is a growing interest in..."*, *"It can be seen from Fig. 1 that..."*). Lead directly with the technical subject (*"Fig.~1 illustrates..."*).

## 2. Sentence Architecture & Information Flow

1. **Given-to-New Progression (Topic -> Stress)**
   - Place **familiar context or the prior sentence's concept** in the *topic position* (sentence opening).
   - Place **new claims, mechanisms, or quantitative findings** in the *stress position* (sentence ending).
   - Link consecutive sentences by echoing the preceding stress concept (via exact term, hypernym, or demonstrative + noun: *"This bottleneck..."*, *"Such instability..."*). NEVER use a bare ambiguous *"This"* or *"It"* as a sentence subject.
2. **Paragraph Cohesion Blueprint**
   - **Sentence 1 (Claim / Topic):** State the core analytical point or design objective of the paragraph.
   - **Middle Sentences (Mechanism & Evidence):** Explain *how* or *why* using formal relations, architectural logic, or experimental measurements.
   - **Final Sentence (Implication / Bridge):** State the consequence, trade-off, or transition into the next paragraph.
3. **Rhythm & Syntactic Economy**
   - Alternate concise declarative claims (12–18 words) with complex subordinate sentences (22–30 words) to prevent monotonous AI cadence.
   - Eliminate wordy prepositional chains and zombie nominalizations: *in order to* -> *to*; *due to the fact that* -> *because*; *a large number of* -> *numerous*; *make an improvement to* -> *improve*; *perform an evaluation of* -> *evaluate*.
4. **Prevent Noun-Stacking Ambiguity**
   - Never stack more than three consecutive nouns as modifiers. Break long chains with prepositions.

## 3. Academic Grammatical Structures

1. **Concessive & Contrastive Framing** *(Related Work, Trade-offs, Limitations)*
   - `Although [prior method] achieves [strength], it incurs [limitation].`
   - `Whereas [Approach A] optimizes [property X], [Approach B] targets [property Y].`
   - `Despite [noun phrase], [proposed mechanism] preserves [property].`
2. **Causal & Mechanistic Subordination** *(Methodology, Result Attribution)*
   - `[Mechanism executes X], thereby [reducing/eliminating/preserving Y].`
   - `This degradation is attributable to [root cause], which [consequence].`
   - `Because [structural constraint holds], [observable behavior follows].`
3. **Controlled Nominalization**
   - Use compact technical noun phrases as subjects to maintain an objective, mechanism-centered focus while keeping the main predicate an **action verb** rather than a weak linking verb (*is/are/has*).
4. **Strict Parallelism**
   - Enforce identical grammatical form across coordinated clauses, comparisons, and lists.
   - Ensure logical comparison targets: compare *metric against metric* (`the latency of A is lower than that of B`), NEVER *model against metric*.
5. **Epistemic Calibration (Hedging vs. Asserting)**
   - **Mathematical proof / deterministic code:** *guarantees, preserves, bounds, yields, entails, proves*.
   - **Consistent empirical observation:** *demonstrates, confirms, indicates, achieves, exhibits*.
   - **Hypothesized cause / extrapolation:** *suggests, likely stems from, appears to, may constrain*.
   - Never use absolutes (*always, never, completely, proves*) for empirical benchmarks.
6. **Voice & Tense Matrix**
   - **Active voice** for author decisions and methodology actions (*"We formulate..."*, *"We evaluate..."*).
   - **Passive voice** only when the system artifact or physical process is the logical topic.
   - **Present tense:** Established facts, mathematical definitions, system architecture, and references to figures/tables.
   - **Past tense:** Specific experimental procedures executed, historical prior-work actions, and Conclusion recap.

## 4. Context-Precise Verb Selection

Avoid generic verbs (`do`, `make`, `get`, `use`, `show`, `handle`, `give`, `leverage`, `utilize`).

| Rhetorical Context | Preferred IEEE Verbs | Avoid / Replace |
| :--- | :--- | :--- |
| **Bottlenecks & Failure Modes** | *impede, degrade, incur, exacerbate, constrain, dominate, saturate, destabilize, amplify* | *hurt, make worse, slow down, cause problems for* |
| **Formulation & Modeling** | *formulate, decompose, decouple, parameterize, approximate, relax, map, embed, constrain* | *set up, break down, build, turn into* |
| **System / Algorithmic Mechanism** | *propagate, suppress, mitigate, amortize, reconcile, preserve, enforce, lower, fuse, schedule, converge* | *deal with, handle, fix, take care of, combine nicely* |
| **Evaluation & Empirical Results** | *outperform, surpass, trail, match, exhibit, yield, attain, validate, corroborate, scale with* | *beat, do better than, get, give, show (overused)* |
| **Root-Cause Attribution** | *stem from, arise from, trace to, reflect, explain, account for* | *happen because of, come from* |
| **Literature Positioning** | *introduce, propose, extend, refine, rely on, assume, overlook, restrict, target* | *talk about, look at, come up with, do* |

## 5. Context-Precise Adjectives & Modifiers

1. **Objective Technical Descriptors over Subjective Praise**
   - Replace vague value judgments (*good, great, fast, slow, huge, tiny, dramatic, massive, powerful*) with measurable precision:
     - **Magnitude:** *negligible, marginal, modest, pronounced, substantial* (always pair with numbers or table references).
     - **Mathematical / Behavioral:** *monotonic, sublinear, asymptotic, bounded, deterministic, invariant, orthogonal, convex, ill-conditioned, sparse*.
     - **Architectural / Systems:** *lightweight, calibration-free, end-to-end, hardware-agnostic, closed-form, unified, modular, low-overhead, fine-grained*.
2. **Statistical & Scientific Term Discipline**
   - Reserve **`significant` / `significantly`** strictly for statistically verified differences ($p$-values, confidence intervals, or error bars); otherwise use *substantial, pronounced, marked,* or *notable*.
   - Reserve **`optimal`** strictly for mathematically proven optima; otherwise use *near-optimal, effective, competitive,* or *well-suited*.
   - Reserve **`robust`** only when evaluated under perturbation, noise, or out-of-distribution shifts.
3. **Compound Modifier Hyphenation**
   - Hyphenate compound modifiers preceding a noun (`per-channel quantization`, `closed-loop evaluation`, `rule-driven scheduling`).
   - Do NOT hyphenate adverbs ending in `-ly` (`dynamically quantized weights`).

## 6. Section-by-Section Rhetorical Contracts

| Section | Mandatory Structure & Focus | Common Failure to Avoid |
| :--- | :--- | :--- |
| **Abstract** | 4 moves in 150–250 words: (1) concrete bottleneck, (2) core technical insight, (3) experimental scope, (4) headline quantitative takeaway. Zero citations. | Packing an exhaustive feature checklist into one sentence. |
| **I. Introduction** | Domain context -> quantitative bottleneck -> thematic synthesis of prior-art gaps -> core insight -> concise contributions -> 1-sentence paper organization. | Writing prior-art limitations as a bulleted product comparison. |
| **II. Related Work** | Group by technical paradigm. Close every paragraph by contrasting the cluster directly against the proposed method. | Summarizing papers sequentially without thematic synthesis. |
| **III. Methodology** | State **design rationale and trade-offs first** (*why* this choice over alternatives), then formalize equations and mechanisms. Connect subsections into one coherent flow. | Listing isolated components with parenthetical micro-benchmarks instead of explaining the mechanism. |
| **IV. Experiments** | Protocol & baselines -> end-to-end results with **root-cause attribution** -> ablation/sensitivity -> candid limitations. | Narrating numbers already readable in tables without explaining *why* they occur. |
| **V. Conclusion** | Synthesize architectural takeaways, trade-offs uncovered, and concrete future directions (<150 words). | Recycling the Abstract's exact metric list and wording. |

## 7. IEEE LaTeX & Typography Discipline

- **Titles:** Formal IEEE Title Case (capitalize principal words, hyphenated second elements, and words $\ge 4$ letters); avoid marketing slogans.
- **Multiplication & Units:** Always use `$\times$`, NEVER the letter `x`. Insert a non-breaking space `~` between numerals and units (`6~MB`, `12~ms`) or use `siunitx` consistently.
- **Cross-References & Acronyms:** Define every non-standard acronym on first appearance in both Abstract (if reused) and body text. Use non-breaking spaces: `Fig.~\ref{...}`, `Table~\ref{...}`, `Section~\ref{...}`, `(\ref{...})`. Abbreviate `Fig.` everywhere except sentence start (`Figure~1 shows...`).
- **Captions:** Table captions **above** tables; figure captions **below** figures.
- **Naming Consistency:** Enforce identical spelling, hyphenation, and capitalization for all models, datasets, metrics, and symbols across text, equations, tables, and figures.