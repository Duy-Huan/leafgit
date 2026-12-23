## LeafGit Rules (these override the text above where they differ)

- `.ref/` holds the PDFs on this computer only, and another computer may not have them. Do not read `.ref/index.json` or whole PDFs: call the MCP tool `ref_list()`, which tells for every reference whether its PDF is here and whether NotebookLM has it. It replaces `.leafgit/corpus-map.yaml` too.
- Other local prior art:
  - the paper's `.bib` files and `REFERENCES.md`;
  - MCP tools `verify_citations()`, `ref_query(cite_keys, question)`, which asks NotebookLM and otherwise quotes the PDF, and `ref_check()`, which lists the sentences that their paper does not support;
  - the `notebooklm-query-protocol` skill, which never creates or chooses a notebook and uses only the notebook linked to the paper.
- Recent work may be searched on the web. Cite only papers actually found, with their DOI or arXiv id.
- Never add a reference to any `.bib` file during a review: list it as a "Missing prior art" item instead.
