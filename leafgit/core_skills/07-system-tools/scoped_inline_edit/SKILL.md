---
name: scoped_inline_edit
description: "Edit only the highlighted LaTeX span through apply_scoped_edit, with zero collateral changes."
---

# LeafGit Scoped Inline Edit Skill (`apply_scoped_edit`)

## Strict Zero-Collateral Rule
1. When given a `Scoped Edit` task (`edit_id`), call `get_scoped_edit_task(edit_id)` to inspect the locked span (`file_path:start_line..end_line`) and read-only context.
2. NEVER call `write_latex_file` on the whole document for a scoped edit.
3. Revise ONLY the locked `original_latex` snippet while preserving surrounding macros, labels, citations, and formatting.
4. Submit the revision via `apply_scoped_edit(edit_id, replacement_latex, explanation)` — LeafGit enforces a hard line-slice lock so lines outside the highlight cannot change.
