---
name: notebooklm-query-protocol
description: Execute token-efficient, hallucination-resistant queries via NotebookLM CLI. Enforces remote offloading (never dumping raw PDFs into agent context), schema-constrained micro-queries, source-scoped isolation, and local Evidence Ledger caching.
---

# NotebookLM Token-Efficient Retrieval Protocol

Use NotebookLM CLI as a remote read-only compression engine so the drafting agent consumes dense, verified facts rather than raw paper text.

## 1. Token Economy Rules

1. **Zero Raw-PDF Context Dumping**
   - NEVER read full reference PDFs or multi-page raw text dumps into the agent context window when the paper is indexed in NotebookLM. Offload reading, filtering, and extraction to NotebookLM CLI.
2. **Local Evidence Ledger Caching (`.leafgit/evidence-ledger.md`)**
   - Persist every verified NotebookLM answer as a compact, atomic entry indexed by `[bibkey | claim_id | topic | retrieved_fact | source_scope]`.
   - **Cache-First Rule:** Before issuing any CLI query, search `.leafgit/evidence-ledger.md`. Re-query NotebookLM ONLY when a specific fact is missing or needs deeper verification.
3. **Schema-Constrained Micro-Queries**
   - NEVER send vague open-ended prompts (*"Summarize all papers on X"*), which return verbose, low-density prose that wastes context tokens.
   - Constrain every NotebookLM CLI prompt to a fixed output schema (compact Markdown table or key-value fields) with explicit brevity bounds (e.g., $\le 25$ words per cell).

## 2. Source-Scoped Isolation (Anti-Conflation)

Select query scope strictly by task type:
- **Multi-Source / Notebook-Wide Query:** Permitted ONLY for discovery—identifying thematic clusters, taxonomy axes, or which papers address a specific problem. Always instruct NotebookLM to tag every bullet/row with its exact source title.
- **Single-Source Scoped Query (`--source <source_id>`):** MANDATORY whenever extracting exact equations, mathematical assumptions, hyperparameters, dataset splits, numerical metrics, complexity bounds, or specific limitations. Never rely on an unfiltered notebook query for baseline numbers or equations.

## 3. Explicit Negative-Answer Constraint

Append a fail-closed instruction to every NotebookLM CLI query:
- Require the tool to output `"NOT_FOUND_IN_SOURCE"` for any requested field not explicitly stated in the selected source(s).
- Treat `"NOT_FOUND_IN_SOURCE"` as a hard stop against inference; never ask NotebookLM to speculate or extrapolate beyond the uploaded text.