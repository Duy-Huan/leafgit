## LeafGit Rules (these override the text above where they differ)

- How a paper is revised after real reviews stands in `leafgit_revise` (group `09-revision`). LeafGit does not sort comments by itself: `ingest_and_parse_review` gives them word for word, and you say with `update_review_item` what each is about.
- "Link Diff" above means the passages that answer a comment: `update_review_item(changes=[...], removed=[...])`. LeafGit checks that they are really new in the paper.
- The author agrees to Major comments, experiments and rebuttals before the paper is changed for them. No tool does that for them.
- `review_check()` tells what is still open before the letter goes out.
