---
name: ieee-abstract-craft
description: Draft, compress, and audit publication-grade IEEE Q1-Q2 Abstracts and Index Terms. Enforces the 5-move rhetorical blueprint, high-density syntactic compression, strict tense choreography, IEEE Xplore self-containment rules, keyword indexing strategy, and claim-to-evidence alignment. Invoke whenever writing or revising an IEEE Abstract after Methodology and Experiments are finalized.
---

# IEEE Q1-Q2 Abstract & Index Terms Craft

Author a single-paragraph, self-contained, information-dense IEEE Abstract (typically 150–200 words for conferences; 180–250 words for Transactions/journals) engineered to survive Associate Editor desk-screening, guide automated reviewer matching, and accurately synthesize verified contributions.

---

## 1. Execution Timing & Grounding Prerequisite

- **Write Last, Never First:** Draft or finalize the Abstract ONLY after Section III (Methodology) and Section IV (Experiments) are locked and verified against the project Fact Sheet / Evidence Ledger.
- **Zero Unverified Claims:** Every quantitative figure, baseline comparison, architectural capability, and boundary condition stated in the Abstract MUST trace verbatim to verified tables or equations in the manuscript.

---

## 2. The 5-Move IEEE Abstract Blueprint

Structure the single paragraph as an unbroken logical arc across five disciplined moves. Every problem introduced in Moves 1–2 MUST be resolved by Move 3 and quantitatively substantiated in Move 4.

| Move | Budget | Rhetorical Mandate | Failure Modes to Eliminate |
| :--- | :--- | :--- | :--- |
| **1. Technical Context & Bottleneck** | 1–2 sentences (20–35 words) | Open directly inside the specific technical regime and pinpoint the exact structural, mathematical, or physical bottleneck. | Generic textbook openers (*"In recent years, deep learning has achieved remarkable success..."*). |
| **2. Structural Gap of Prior Art** | 1 sentence (15–30 words; may merge with Move 1) | Identify *why* dominant existing paradigms fail under this regime (fundamental trade-off, restrictive assumption, scaling cost, or instability). | Vague dismissals (*"Existing methods are suboptimal / still face challenges"*) without naming the mechanism of failure. |
| **3. Core Insight & Methodology** | 2–3 sentences (50–80 words) | State the unifying technical insight first, followed by at most 2–3 causally linked mechanisms explaining *how* the design overcomes Move 2. | Packing 5–6 disconnected components into a single comma-separated laundry list; listing features without causal linkage. |
| **4. Evaluation Scope & Headline Evidence** | 1–2 sentences (40–65 words) | Specify benchmark/dataset/hardware scope and report decisive quantitative results against strong baselines (using exact absolute + relative metrics and proper aggregation means). | Qualitative boasts (*"achieves superior performance"*) without numbers, or cherry-picking a single unrepresentative metric while hiding trade-offs. |
| **5. Broader Implication / Scope** | 1 concise sentence (15–25 words; optional) | State the practical deployment impact, theoretical guarantee, or generalizability takeaway (and code/artifact availability only for non-blind camera-ready). | Empty wrap-ups (*"These results demonstrate the effectiveness of our approach"*). |

---

## 3. High-Density Syntax, Grammar & Tense Choreography

Because every word in an Abstract carries disproportionate weight, enforce strict grammatical economy without sacrificing precision:

1. **Disciplined Tense Shifts**
   - **Moves 1–2 (Domain reality & persistent limitations):** Present simple (*"suffers from"*, *"scales quadratically with"*, *"degrades under"*).
   - **Move 3 (Proposed framework as an enduring contribution):** Present simple (*"we propose"*, *"formulates"*, *"decouples"*, *"enforces"*). Avoid flipping randomly between past and present within Move 3.
   - **Move 4 (Experimental verification):** Present simple for steady empirical properties (*"achieves"*, *"reduces"*, *"preserves"*) or past simple for bounded experimental execution (*"evaluated across..."*). Maintain internal consistency across all result clauses.
2. **Causal Compression Patterns**
   - Fuse mechanism and effect cleanly using compact participial or prepositional bridges rather than bloated relative clauses:
     - `By [gerund mechanism], [Method] [action verb] [targeted bottleneck] while [preserving/maintaining constraint].`
     - `Rather than [costly prior paradigm], [Method] [core mechanism], thereby [quantified structural gain].`
   - Reduce wordy clauses (`which is designed to estimate...` -> `estimating...`; `that are trained on...` -> `trained on...`).
3. **Eliminate Meta-Discourse & Throat-Clearing**
   - Avoid bloated self-references (*"In this paper, we present a novel approach called..."*). Lead cleanly with *"We propose [Name], a..."* or *"[Name] addresses this bottleneck by..."*.
   - Ban promotional adjectives (*novel, superior, state-of-the-art [as self-praise], promising, impressive, remarkable, significant [unless statistically tested]*). Let the quantified gap over named baselines carry the persuasion.
4. **Anti-Cloning Separation (Abstract vs. Intro vs. Conclusion)**
   - Never copy sentences verbatim from the Abstract into Section I or Section V. Frame the Abstract as a **compact standalone technical summary**, Section I as a **progressive scholarly argument**, and Section V as **synthesized takeaways and limitations**.

---

## 4. Strict IEEE Xplore Self-Containment Rules

An IEEE Abstract is indexed and displayed independently of the PDF on IEEE Xplore; it MUST parse cleanly in isolation:

- **Hard Prohibitions:**
  - ZERO citations (`\cite{...}`).
  - ZERO cross-references to sections, equations, tables, or figures (`Section~III`, `Eq.~(2)`, `Fig.~1`, `Table~II`).
  - ZERO footnotes, bullet points, or paragraph breaks.
  - ZERO display equations; minimize inline mathematical notation to simple symbols that survive plain-text abstract scraping.
- **Acronym Economy Rule:**
  - Expand every non-standard acronym on first use ONLY if it appears **at least twice** within the Abstract (or is a high-value search keyword). If an acronym is used only once, write out the full term instead of burning words on an unused abbreviation.
  - Retain standard IEEE body-text compliance: any acronym introduced in the Abstract MUST still be re-defined upon first occurrence in Section I.
- **Balanced Precision:**
  - Match rounding and units to `ieee-scientific-data-representation` (e.g., `$2.61\times$`, non-breaking spaces `~` before units, explicit distinction between percentage points and relative `%`).
  - When reporting speedups or efficiency gains, pair them with the corresponding accuracy/fidelity boundary so the reader sees both sides of the trade-off immediately.

---

## 5. `Index Terms` (Keywords) Engineering

Immediately beneath the Abstract, craft **4–6 `Index Terms`** optimized for both IEEE Xplore searchability and Associate Editor reviewer assignment:

- **Formatting:** Alphabetical order, lowercase (except proper nouns and standard acronyms), comma-separated, terminated with a period.
- **3-Layer Coverage Strategy:**
  1. **1–2 Broad IEEE Taxonomy Anchors** (ensures accurate routing to the right technical committee and reviewer pool).
  2. **2–3 Specific Methodological / Algorithmic Terms** (pinpoints core technical contribution).
  3. **1–2 Application / Problem Domain Terms** (anchors the target task or hardware class).
- **Zero Title Redundancy:** Prefer complementary high-signal synonyms or taxonomy phrases over simply repeating exact phrases already in the paper title, unless the term is an indispensable standard indexing label.

---

## 6. Pre-Commit 5-Point Abstract Audit

Before finalizing the Abstract, verify all five gates:
1. **Length & Format Gate:** Single paragraph strictly within venue word budget (150–200 conf. / 180–250 journal); zero `\cite`, `\ref`, or broken math.
2. **Orphan-Acronym Gate:** Every defined acronym is reused within the Abstract (or justified as a canonical indexing term).
3. **Closed-Loop Alignment Gate:** Every bottleneck in Move 1 maps to a mechanism in Move 3 and a quantified result in Move 4.
4. **Fact-Sheet Fidelity Gate:** Every metric, dataset count, model count, and hardware spec matches Section IV tables identically (including aggregation type: arithmetic vs. geometric mean, mean vs. median).
5. **First-Sentence Specialist Gate:** Sentence 1 could NOT be pasted onto 100 unrelated papers; it immediately establishes technical authority for an expert reviewer.