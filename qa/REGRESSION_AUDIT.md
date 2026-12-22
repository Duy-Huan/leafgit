# Regression audit, IDE side (everything except the AI chat)

Why: "the good things of earlier versions keep getting dropped". This file lists every user-facing feature of 1.14 to 1.30.1 outside the AI chat, where its code, test and matrix case are, and whether it still works.

Run: 2026-12-22, branch `Duy-Huan/regress-ide` on top of `357831e` (1.30.1 in progress), sandbox with fake accounts, Chromium (Playwright), 1366x768 and 390x844 (plus 768 and 1024 for the off-screen scan). Bugs found are `RG01`-`RG08` in [BUGS.md](BUGS.md).

Status: OK (works, with evidence), FIXED (was BROKEN, repaired here), ADDED (worked, had no matrix case, case added). Nothing was found GONE.

## How it was checked

1. **Nothing removed by accident.** The page's functions, element ids, HTTP routes, CLI commands and MCP tools of the tags v1.15.0, v1.16.0, v1.20.0, v1.24.0, v1.26.0, v1.28.0 and v1.29.0 were compared with today's. Gone since 1.15: only Orca (removed in 1.17.0 on purpose), the share enable/disable/rotate buttons (1.26.1), the provider tabs and `selectProviderWorkspace` (1.27.3, chat side), `lwBar` (the editor tools moved to the top bar in 1.16) and the old `npOverleaf` field (New Project rebuilt in 1.16). Everything else is still there.
2. **Baseline matrix on `357831e`:** UI 467 cases, 0 failed, 4 handlers without a case (the Scholar paste box, `RG05`); API 691 cases, 0 failed, 0 gaps; audit (every control at 4 sizes) 4 cases, 0 findings; CLI 335 cases, 1 failed (`RG06`, a test set-up fault).
3. **Real browser pass** at 1366 and 390 px of the IDE (compile, PDF, the three view modes) and every tab: `Sync`, `Worktrees`, `VS Code`, `Bib`, `NotebookLM`, `Issues`, `Memory`, `Mcp`, Settings, Help, New Project. A script lists every visible control that sits outside the page width (outside a scrolling box). That found `RG01`, `RG02`; the screenshots found `RG03`, `RG04`. 0 console or page errors.
4. **pytest of the areas** (compiler, spelling, SyncTeX click, lint, TikZ, conflicts, selective merge, worktree merge, issues, Scholar paste, 1.30.1 fixes, help, guide, updates): 264 passed.
5. Fixes got matrix cases in the new UI flow `regression_audit` (`tests/qa/ui_flows.py`); each case was run without its fix and failed.

## Checklist

"Case" is `group | name` of `tests/qa/ui_flows.py` unless it says API (`api_cases.py`) or CLI (`cli_cases.py`).

### Editor

| Feature (since) | Code, test | Matrix case | Status |
|---|---|---|---|
| Soft wrap of long lines (1.28) | `EditorView.lineWrapping`, `.cm-content { overflow-wrap }` | Editor \| a long line wraps inside the pane, with no sideways scroll | ADDED |
| LaTeX highlighting (1.15, bug ED01) | CodeMirror `stex`, `leafgit/web/static/vendor/codemirror.mjs`; `qa/run_installed_qa.py` E01 | Editor \| LaTeX is coloured: a command differs from plain text | ADDED |
| Find, replace, grep, Ctrl+F (1.0) | `/api/search/*`; `tests/test_web_api.py`, `test_claude_regressions.py` | Find \| 8 cases (open, empty pattern, file, project, bad regex, replace, Escape) | OK |
| Live problems and Fix / AI fix (1.15) | `latex_lint.py`; `tests/test_latex_lint.py` | Problems \| 9 cases (live problem, Fix, AI, resize) | OK |
| Problems panel from the compile log (1.15) | `compiler.parse_latex_log`; `tests/test_compiler.py` | Problems \| a clean compile / an error is listed and a click jumps | OK |
| Completion: commands, environments, `\ref`, `\cite`, files, snippets, Tab (1.15) | `lwCompleteOptions`; Playwright | Completion \| 15 cases | OK |
| Spelling, per-file undo/redo (1.16) | `spelling.py`; `tests/test_spelling.py` | Editor \| 3 cases | OK |
| Outline, word count (1.15) | | Outline \| 4 cases, Words \| 1 | OK |
| TikZ editor (1.15) | `tests/test_tikz.py` | TikZ \| 8 cases | OK |
| Live Diff with revert per hunk (1.15) | | Live diff \| 3 cases | OK |
| AI suggest, AI edit of a selection (chat side tools, listed only) | `ai_suggest.py` | AI suggest \| 9, AI edit \| 10 | OK |
| Inline preview of PNG, SVG, PDF files (1.27.5) | | Files \| Overleaf-style inline preview... | OK |

### PDF and compile

| Feature | Code, test | Matrix case | Status |
|---|---|---|---|
| PDF.js preview, zoom, page box (1.0) | | PDF \| 8 cases | OK |
| Mouse zoom: Ctrl + wheel, Ctrl +/-/0 (1.29) | `pdfViewport` wheel listener | PDF \| Ctrl + wheel zooms with the mouse; Ctrl +, - and 0 | OK |
| SyncTeX forward (button, Ctrl+Alt+J) and back (double click) (1.15, 1.25) | `synctex_mapper.py`; `tests/test_synctex_click.py` | SyncTeX \| 2 cases; PDF \| double click jumps to the source | OK |
| Click puts the cursor on the clicked word (PV03, 1.30) | | PDF \| click puts the cursor on the word | OK |
| Compile, engines, Ctrl+S (1.0) | `tests/test_compiler.py` | Compile \| 6 cases, API compile cases | OK |
| Outputs in `build/`, root stays clean, ignored by Git (1.28) | `test_compile_writes_everything_into_build`, `test_build_folder_ignores_itself_in_git` | Compile \| outputs go to build/ ... | ADDED |
| Recompile from scratch, Clear cached files, `lgit clean` (1.29) | `test_compile_clean_runs_the_clean_first`, `test_clean_build_files_*` | Compile \| Recompile from scratch...; Clear cached files...; CLI `clean` | OK |
| Highlight citations option (1.16) | | Compile \| highlight citations is remembered... | OK |
| Auto-compile (1.15) | | Auto-compile \| 2 cases | OK |
| A branch switch keeps the PDF (PV01, 1.30) | `tests/test_v1291_fixes.py`; `combo` surface | combo case for PV01 | OK |
| No 404 for a paper without PDF (PV02) | `/api/pdf?missing_ok=1` | Issues \| without a PDF the tab says so | OK, case added |

### Layout

| Feature | Matrix case | Status |
|---|---|---|
| Left rail with group menus, hide with Ctrl+\ (1.15) | Layout \| a group menu opens...; keys hide the rail...; the rail toggle in the header... | OK |
| Resizable and hidable file tree, Ctrl+B | Layout \| drag the file tree splitter; the tree toggle... | OK |
| Resizable editor / PDF divider, remembered | Layout \| drag the divider; the split is remembered... | OK |
| LaTeX / Both / PDF modes, remembered | Layout \| view modes...; the view mode is remembered... | OK |
| Simple / Pro mode hides the developer controls (1.26) | Layout \| Simple mode hides the developer controls, Pro mode brings them back; v1.26.0 Features | ADDED |
| Phone layout: every tab fits 390 px (1.23) | Layout \| on a phone every tab fits the width... | FIXED (`RG01`-`RG04`) |
| Command palette, project picker, theme, ⋯ menu | Command palette \| 3, Navigation \| 6, Appearance, Layout \| the more menu... | OK |
| Offline: no CDN (1.26) | `tests/test_v126_features.py` (`/vendor/`) | the matrix page blocks everything but the server and the CDN list | OK |

### Git, worktrees, merge

| Feature | Matrix case | Status |
|---|---|---|
| Git tab, graph with lanes, commit, push, pull (1.15) | Git \| 8 cases | OK |
| Worktrees tab: create, switch, validate, update from main, delete (1.17, 1.18) | Worktrees & Merge Tab \| ...; Header Worktree Switcher \| ... | OK (phone layout FIXED, `RG01`) |
| Merge Center: pick files and hunks, merge selected (1.30) | Worktrees & Merge Tab \| ... pick and merge one hunk; `tests/test_merge_selected.py` | OK |
| Settle each conflict region (1.30) | Merge Center conflicts \| settle each conflict region... | OK |
| Diff popup (Show diff, 1.30) | Diff popup \| 3 cases | OK |
| Stale worktree warning, merge newer version | Stale warning \| 4 cases | OK |
| Dirty branch guard, stash and switch (1.20) | `qa/run_installed_qa.py` D01; `tests/test_scm.py` | OK |

### Sync

| Feature | Matrix case | Status |
|---|---|---|
| Overleaf sync with the fake CLI: dry run, 3-way, parity (1.0) | Sync \| 4 cases; CLI `sync`, `pull`, `push`, `daemon` | OK (CLI case set-up FIXED, `RG06`) |
| Conflict resolver, hunk by hunk, apply, keyboard (1.15) | Conflicts \| 11 cases; CLI `conflicts`, `resolve` | OK |
| Export zip when Overleaf is down (1.0) | Sync menu \| download the zip; CLI `export-zip`; API `/api/export-zip` | OK |
| Auto-sync daemon | Auto-sync \| start and stop the daemon | OK |
| Versions (annotated tags, restore) (1.16) | Versions \| 4 cases | OK |

### References

| Feature | Matrix case | Status |
|---|---|---|
| Reference cards, filter, verify, normalize, enrich, read (1.15, 1.28) | References \| 17 cases; CLI `bib *` | OK |
| Scholar paste box, per reference and general; Paste clipboard; Close (1.30.1) | References \| a reference's Paste Scholar BibTeX button...; Paste clipboard fills the box... | ADDED (`RG05`) |
| Scholar paste replaces the entry and renames `\cite{}` (1.30.1) | References \| Scholar BibTeX pasted replaces...; API `/api/bib/paste`; CLI `bib paste`; `tests/test_bib_paste.py` | OK |

### Projects, tickets, settings

| Feature | Matrix case | Status |
|---|---|---|
| New Project: templates, ZIP import, GitHub/Overleaf remotes, Browse (1.16) | New project \| 11 cases; Templates \| 4 | OK |
| Open / add / remove / delete project (1.27) | Settings projects \| 7; v1.27 project lifecycle flow | OK |
| Issues and revision tickets (1.16) | Issues \| 10 cases; `tests/test_issues.py` | OK (blank PDF page FIXED, `RG03`) |
| Settings, accounts, links and locks, Info, Updates | Accounts \| 9, Links \| 4, Updates \| 3, Info \| 1 | OK |
| Help window and `lgit guide` (1.15) | Help \| 4 cases; `tests/test_help.py`, `test_guide.py` | OK |
| Remote hosts, direct share links (1.20, 1.26) | Remote \| 11, Remote web \| 4 | OK |
| VS Code page and card (1.15) | VS Code \| 3, VS Code tab \| 5 (fake code-server) | OK |
| Submissions and Revise mode, Advisor pack, OCR, slides and poster (1.23-1.26) | Submissions \| ...; v1.26.0 Features; API and CLI cases | OK |

## What this audit did not do

- No real accounts (Overleaf, NotebookLM, GitHub, Scholar), no host Firefox, no `sudo dnf`.
- No installed-package run: this is the "before release" level of `STANDARD.md`.
- Chat, agent runner, skills menu, models, Ollama and Orchestra are the other worker's.
- The emoji in buttons show as empty boxes in the headless browser's font; that is the test machine, not the page.
- Typing with a system input method, other browsers than Chromium, and concurrent actions.
