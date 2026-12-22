## LeafGit Rules (these override the text above where they differ)

- A self-review reads the manuscript and never edits it: make no changes to any `.tex` or `.bib` file.
- Never call `orchestra_record_review` with `auto_rollback` true (it resets Git), and never run `apply_reviewer_revision` or `create_review_scoped_edit` from the review.
- Save the final report as `.paper_materials/reviews/self-review-<YYYYMMDD>.md`:
  - Write each Major and Minor comment on its own numbered line (`1. ...`) so `ingest_and_parse_review` can split it.
  - Include each comment's Target Span as `file.tex:L<start>-L<end>` or a `\label`.
- Then call `ingest_and_parse_review(review_file)`.
- The Action Types map to LeafGit's review items:
  - `TEXT_REWRITE` and `CITE_GROUNDING` -> `text_edit`;
  - `VISUAL_FIX` -> `figure_table`;
  - `NEEDS_EXP` -> `experiment_needed`, which stays "Awaiting Logs" until new files are in `.paper_materials/02_experimental_logs/`.
- Never invent a number, a result, or a citation.
