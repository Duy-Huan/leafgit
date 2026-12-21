---
name: notebooklm-corpus-registry
description: Maintain a deterministic 1-to-1 registry between NotebookLM CLI notebooks/sources and local BibTeX citation keys. Enforce corpus hygiene, topic partitioning, and unmapped-source blocking before any literature retrieval or drafting.
---

# NotebookLM Corpus & Citation Registry

Maintain strict alignment between remote NotebookLM sources and local LaTeX `.bib` keys so every retrieved fact resolves deterministically to a valid citation.

## 1. Mandatory Registry File (`.leafgit/corpus-map.yaml`)

Maintain a lightweight local manifest mapping every NotebookLM source to its exact BibTeX key:

- Required fields per entry: `bibkey`, `notebook_id`, `source_id`, `source_title`, `year`, `role` (`related_work | baseline | theory | dataset | survey`).
- **Pre-Query Lookup:** Before invoking NotebookLM CLI, inspect `.leafgit/corpus-map.yaml` to resolve exact `notebook_id` and `source_id` values. Never guess source identifiers or citation keys from memory.
- **Sync Discipline:** Whenever a new paper is added via NotebookLM CLI or `.bib`, update `.leafgit/corpus-map.yaml` immediately and verify zero duplicate source uploads.

## 2. Corpus Partitioning Rules

Prevent retrieval dilution and token bloat as the literature pool grows:
- Keep notebooks scoped by research role rather than dumping all PDFs into one monolith when the corpus exceeds ~25 papers (e.g., separate notebooks for `core-sota`, `baselines-and-metrics`, and `theoretical-foundations`).
- Prefer clean text/PDF primary sources over secondary blog summaries.

## 3. Unmapped-Source Gate

- If a target `\cite{bibkey}` exists in `.bib` but has no mapped `source_id` in `.leafgit/corpus-map.yaml`, tag it `[UNMAPPED_SOURCE]` and halt factual extraction for that paper until the source is ingested or explicitly provided by the author.
- NEVER fill in technical details of an unmapped paper using pretrained parametric memory.