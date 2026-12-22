## LeafGit Rules (these override the text above where they differ)

- There is no `.ref/index.json` or `.ref/pdfs` in LeafGit. Use the local prior art instead:
  - the paper's `.bib` files and `REFERENCES.md`;
  - MCP tools `verify_citations()` and `read_cited_paper(cite_key)`;
  - `.leafgit/corpus-map.yaml` with the `notebooklm-query-protocol` skill, which never creates or chooses a notebook and uses only the notebook linked to the paper.
- Recent work may be searched on the web. Cite only papers actually found, with their DOI or arXiv id.
- Never add a reference to any `.bib` file during a review: list it as a "Missing prior art" item instead.
