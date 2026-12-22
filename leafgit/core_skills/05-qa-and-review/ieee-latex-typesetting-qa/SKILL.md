---
name: ieee-latex-typesetting-qa
description: Audit LaTeX compilation logs, IEEEtran two-column layout, float placement, double-blind anonymity, and journal submission compliance prior to submission. Invoke as the final pre-submission QA gate.
---

# IEEE LaTeX Typesetting & Submission QA

Eliminate visual defects, compilation warnings, and administrative desk-reject triggers before generating the submission PDF.

## 1. Compilation & Layout Checks

1. **Zero Broken References:** Confirm zero `??` citations, undefined `\ref{}` targets, or multiply defined `\label{}` warnings in the `.log` file.
2. **Overflow Prevention:** Flag and resolve `Overfull \hbox` (> 2 pt) in text, equations, URLs (use `\usepackage{url}` / `\usepackage{xurl}`), and tables so nothing bleeds into the center gutter or page margins.
3. **IEEE Float Discipline:**
   - Use `[t]` or `[t!]` for figures and tables (avoid `[h]` or `[H]` in two-column `IEEEtran`).
   - Verify double-column floats (`figure*`, `table*`) do not appear on Page 1 unless strictly intended, and ensure every float is referenced in the body text before or near its appearance.
4. **Final Page Balance:** Ensure the two columns on the last page are balanced (e.g., via `\usepackage{balance}` + `\balance` or `flushend`) without breaking bibliography formatting.

## 2. Double-Blind Anonymity Sanitizer

When targeting a double-blind venue, scan all `.tex`, `.bib`, and figure metadata for identity leaks:
- Author names, affiliations, emails, grant numbers, or Acknowledgments left uncommented.
- Personal/lab GitHub, HuggingFace, or project URLs (replace with anonymous links or *"available upon acceptance"*).
- First-person self-citations (*"In our prior work [X]..."* -> rewrite in third person: *"Prior work by [X]..."*).
- PDF metadata (`pdftitle`, `pdfauthor` in `\hypersetup`).

## 3. Venue Compliance Checklist

- Verify page limit compliance (main body vs. references/appendix rules).
- Confirm Abstract word count (typically 150–250 words) and `Index Terms` count (typically 4–6 alphabetically ordered terms).
- For IEEE Transactions camera-ready submissions, verify inclusion of required sections: *Acknowledgment*, *References*, and *Author Biographies* (if mandated by the journal).