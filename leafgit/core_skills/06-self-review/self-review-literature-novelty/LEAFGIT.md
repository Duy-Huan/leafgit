## LeafGit Rules (these override the text above where they differ)

- `.ref/` holds the PDFs on this computer only, and another computer may not have them. Do not read `.ref/index.json` or whole PDFs: call the MCP tool `ref_list()`, which tells for every reference whether its PDF is here and whether NotebookLM has it. It replaces `.leafgit/corpus-map.yaml` too.
- NotebookLM has read the cited papers: review with it as with a second reviewer who knows them. `notebooklm_query` talks a doubt through, and `after=<id>` goes on from an answer. It does not know the manuscript, so quote the contribution or the sentence you doubt. For example: has one of these papers already done this, and what is left that is new? What would their authors object to in this paragraph? Which of them is the strongest rival, and is it treated fairly? What you ask is up to you.
- Its view is a lead, not a verdict. Before a finding goes into the report, see the paper's own words (`evidence`, or `ref_search`) and give them with the `[citekey]`. Such quotations belong in the report; the manuscript says things in its own words, and `ref_check()` lists sentences that do not. `ref_check()` does not judge whether sentences are true that have neither a citation nor a number ("Its authors ignore the cost"): read those yourself. "None of the cited papers does this" says nothing about papers that are not cited.
- Other local prior art:
  - the paper's `.bib` files and `REFERENCES.md`;
  - MCP tools `verify_citations()`, `ref_query(cite_keys, question)`, which asks NotebookLM and otherwise quotes the PDF, and `ref_check()`, which lists the sentences that their paper does not support;
  - the `notebooklm-query-protocol` skill, which never creates or chooses a notebook and uses only the notebook linked to the paper.
- Recent work may be searched on the web. Cite only papers actually found, with their DOI or arXiv id.
- Never add a reference to any `.bib` file during a review: list it as a "Missing prior art" item instead.
