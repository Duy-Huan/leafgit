## LeafGit Rules (these override the text above where they differ)

- `ref_list()` replaces `.leafgit/corpus-map.yaml`, and no evidence ledger is needed: LeafGit remembers the answers of `ref_query`.
- Check one paper at a time: `ref_query(["key"], "Does the paper state that ...? Quote the value.")`.
- For a number, unit or formula use `ref_query(["key"], "<the claim's own words and value>", mode="verify")`. It quotes the PDF word for word with its page. No matching passage is not a contradiction: ask once more with the words the paper uses, then report the claim as not verified.
