# Bugs found by QA


Severity: A = data loss or security hole, B = broken feature, C = confusing or display. Fixed means fixed in 1.9.0 with a test, **not yet** re-checked on the installed package.

### 4.1. Fixed

| Code | Case | Severity | Description | Status |
|---|---|---|---|---|
| Q01 | W02 | A | Repo content (commit message, file names, branches, review responses) was inserted straight into the HTML of the Web IDE, which has a terminal | Fixed |
| Q02 | M01 | A | MCP could write into `.git/` (hooks), `.claude/`, `.leafgit/` | Fixed |
| Q03 | T01 | A | A `javascript:` URL could be saved as a remote session link | Fixed |
| Q04 | F05 | A | Replace all with a pattern matching the empty string (a regex like `x*`, or calling the API with an empty search) corrupted files | Fixed |
| Q05 | O01 | A | Registering a figure or pinning a file could point outside the repo | Fixed |
| Q06 | V01 | B | Rejecting an already applied change was recorded as "rejected" although the file had changed; applying twice reported the wrong reason | Fixed |
| Q07 | C01 | B | Vietnamese titles and TikZ did not compile | Fixed |
| Q08 | M01 | B | `switch_project` reported an error / HTTP 500 | Fixed |
| Q09 | M01 | B | There was no tool that lists files | Fixed (`list_project_files`) |
| Q10 | N01 | B | A message pointed to a tool that does not exist (`notebooklm_bind`) | Fixed |
| Q11 | A02 | B | A sign-in error told you to run a command that is not on PATH and printed raw JSON | Fixed |
| Q12 | B01 | B | Rate limiting went unreported (Semantic Scholar 429, Google Scholar's verification page reported "not found") | Fixed |
| Q13 | B01 | B | A missing `.bib` reported every citation as valid; an empty `bib_knowledge.json` was created | Fixed |
| Q14 | C01 | B | A wrong engine caused a traceback / HTTP 500; review auto-fix HTTP 500 | Fixed |
| Q15 | V01 | B | A review saved without the `.md` suffix did not show | Fixed |
| Q16 | P01 | B | A project folder that does not exist was accepted; negative daemon interval | Fixed |
| Q17 | F02 | B | The web could not add a project without an Overleaf ID | Fixed |
| Q18 | S01 | C | A port taken by a non-web program gave a generic error; `up --port 0` was misleading | Fixed |
| Q19 | I02 | C | A pydantic warning in the server log | Fixed |
| Q20 | G01 | C | Merging a branch that does not exist reported a "conflict" | Fixed |
| Q21 | E01 | C | A wrong Orca bridge URL was accepted | Fixed |
| Q22 | W01 | C | The light theme was uneven | Fixed |
| Q23 | W01 | C | The web terminal wrapped lines at the wrong width | Fixed |
| Q24 | W01 | C | `.xdv` files showed in the file tree | Fixed |
| Q31 | Y01 | B | A file just pulled from Overleaf was sent straight back: wrong count of pushed files and a needless write to Overleaf | Fixed, checked for real |
| Q32 | N01 | B | A document already in the notebook was uploaded again as a duplicate (relinking, second machine) | Fixed, checked for real |
| Q33 | W01 | B | A job in the web terminal froze when no browser was connected and the job printed a lot | Fixed in 1.10.0 (**not in 1.9.0**) |
| Q34 | N01 | B | Existing sources were matched by file name only, so a file with different content could be skipped silently (found by the main-branch agent) | Fixed in 1.10.0 (**not in 1.9.0**) |
| Q35 | Y04 | C | With Overleaf down and the GitHub push failing too, only the GitHub error was shown (found by the main-branch agent) | Fixed in 1.10.0 (**not in 1.9.0**) |
| Q36 | W01 | C | After `lgit update`, Settings → Updates still showed the old latest version for up to 24 hours | Fixed in 1.10.0, found on the installed 1.9.0 |
| Q37 | G02 | C | `dnf remove` left bytecode in `/usr/lib/leafgit` when LeafGit had run as root | Fixed in 1.10.0, checked by CI |
| Q38 | W01 | C | Commands calling the host failed when run from a folder that only exists in the toolbox | Fixed in 1.10.0 |
| Q39 | Y01 | B | The repo's `.agents/` folder was synced to Overleaf, where co-authors could read the agent's notes | Fixed in 1.10.0 |
| Q40 | W01 | B | The Overleaf cookie passed as a command-line argument at sign-in, readable by other users on the machine | Fixed in 1.10.0 |
| Q41 | G02 | A | Plugin update ran the freshly downloaded code before asking, even when answered "no", right after sudo (found by the main-branch agent) | Fixed in 1.10.0 |
| Q44 | B | Writing a file through `/api/file` lost data: the route did not exist and the Web UI reported a successful save | Fixed on `dev` |
| Q45 | C | The "Open Live Model Pool" palette item did nothing (dead code) | Removed on `dev` |
| Q46 | C | Compacting a chat session removed the pinned files | Fixed on `dev` |
| Q47 | C | `bib normalize` on a missing file returned 500 | Fixed on `dev` (a clear 502/404) |
| Q48 | B | MCP tools could write into LeafGit configuration located inside the paper | Fixed on `dev` |
| Q49 | C | Disconnecting MCP SSE midway printed a traceback | Fixed on `dev` |
| Q50 | B | Web terminal: after switching back and forth between claude/agy/codex/shell, every keystroke was sent several times | Fixed on `dev` |
| Q51 | C | Choosing an empty `.bib` file kept the old entry selected (Delete/Sync acted on the wrong one) | Fixed on `dev` |
| Q52 | B | Committing while the Web UI refreshed the status reported `index.lock` (git status held the lock) | Fixed on `dev` (`--no-optional-locks`) |
| Q53 | B | The Web UI had no separate commit and push buttons, and `lgit git commit/push` was missing | Added on `dev` |
| Q54 | C | `/api/git/commit` defaulted to `push=true` | Default changed to `false` in 1.12.0 |
| Q55 | C | `/ws/pty` had an exit branch that could never happen (`stop_event`) | Removed in 1.12.1 |
| Q56 | B | Asking NotebookLM a question already asked showed nothing new in the chat: the cached answer stayed in its old place and the interface removed the waiting bubble because it saw the answer "already there", so it looked as if the chat could not send (most often with "hi" right after reopening) | Fixed on `dev` (a cached answer moves to the end of the history with a new timestamp; the interface removes the bubble only once that exact record is shown) |
| Q57 | B | Typing or picking `/remote-control`, `/leafgit-remote`, `/compact`... in the chat pane: the agent runs without a terminal (`claude -p`), so the command had no effect and the model answered "command not installed" (the `/` menu even offered them) | Fixed on `dev` (the chat refuses with a pointer to the CLI Terminal; the menu says the command runs in the terminal) |
| Q58 | B | On a phone (390 px) the Sessions tab laid out three columns side by side: a 288 px list, about 60 px left for the chat and the 375 px terminal drawer off screen, so chatting was impossible; the Issues tab overflowed too. Fix: below 768 px the panes stack vertically (CSS in `index.html`); UI case "on a phone the chat has room" in the `session_list` flow. Found while taking phone screenshots after the 1.14.0 release (not in a release yet). |
| Q59 | A | A project with an old-style `.gitignore` (no `/build/`): `build/main.pdf`, `.aux`, `.log` were committed into the repo by the auto-backup or `LeafGit: Commit all changes`. Found while trying the extension's Commit command in a real VS Code. Fix: `build/` writes its own `build/.gitignore` (`*`) when compiling; test `test_build_folder_ignores_itself_in_git`. |

### 4.2. Still open

None — all known bugs (`Q01`–`Q59`, `RC01`–`RC06`, `ED01`, `VS01`, `UX01`–`UX03`) are fixed as of `v1.24.0`:

| Code | Case | Severity | Description | Status |
|---|---|---|---|---|
| Q25 | M01 | C | `grep_project` trimmed leading whitespace so `column` did not match `text` | Fixed in 1.24.0 |
| Q26 | C01 | C | `raw_log_excerpt` could start in the middle of a word | Fixed in 1.24.0 |
| Q27 | B01 | C | `list_references` returned a reformatted `raw_bibtex` | Fixed in 1.24.0 |
| Q28 | M01 | C | Missing MCP tools for listing reviews and selection edits | Fixed in 1.24.0 (`list_reviews`, `list_selection_edits`) |
| Q29 | M01 | C | MCP `serverInfo.version` reported the library version instead of LeafGit's | Fixed in 1.24.0 |
| Q30 | W01 | C | Unused JavaScript remained (model pool, context pins) | Fixed (removed) |

## Chat and CLI Terminal (branch `Duy-Huan/w-remote`, not released)

Levels as above. "Fixed" means fixed with tests against a fake CLI, not checked on an installed build or a real account.

| ID | Level | Description | Status |
|---|---|---|---|
| RC01 | B | `/remote-control` and `/leafgit-remote` in the Web UI chat did nothing: the chat runs the CLI without a terminal | Fixed |
| RC02 | B | The `/remote` and Connect Remote buttons sent `/remote-control` + `\n` into whatever PTY was open, a shell or another CLI included | Fixed |
| RC03 | A | An unknown `/...` command in the chat was typed into the open PTY, a shell included | Fixed in page & backend API (1.24.0) |
| RC04 | B | Every Codex message was a new session (no memory); agy's conversation id was lost when the server restarted | Fixed |
| RC05 | C | Turns from the terminal hook did not reach their chat (ids with and without `-`); a chat turn was recorded by the hook as a second session | Fixed |
| RC06 | C | The `/` menu listed commands a CLI does not have (`/cost`, `/approvals`, `/help` of Codex; `/plan`, `/compact`, `/review` of agy) | Fixed |

## Editor (found in 1.14.1)

| ID | Level | Description | Status |
|---|---|---|---|
| ED01 | B | The LaTeX editor had no syntax colouring at all: the CDN loaded two copies of CodeMirror's packages | Fixed in 1.15.0 |

## VS Code (branch `Duy-Huan/w-vscode`)

| ID | Level | Description | Status |
|---|---|---|---|
| VS01 | B | "open in VS Code" opened no folder: the link only set the server address, so VS Code kept whatever window was in front | Fixed in 1.15.0 (now `vscode://file/<paper>`; clicking it in a desktop VS Code not tried) |

## Frontend & UX Audit (found in 1.20.0 installed-package QA)

| ID | Level | Description | Status |
|---|---|---|---|
| UX01 | C | Success toasts for branch switch/create and account clone (`showToast(msg, 'success')`) rendered with red error styling because `showToast(msg, isError)` treated any truthy second argument as an error | Fixed in 1.21.0 |
| UX02 | C | `#authGithubBadge` (`Connected (<user>)`) wrapped onto two lines inside the Settings > Accounts card pill | Fixed in 1.21.0 |
| UX03 | C | Pressing `Escape` while the Settings modal (`#authModal`) is open does not dismiss the modal (caught by 7-Pillar QA check `A02` on installed `1.23.1`) | Fixed in 1.23.2 |

## AI session (found by the AI session matrix, 1.29.0)

| ID | Level | Description | Status |
|---|---|---|---|
| AI01 | A | A CLI that printed its whole answer and then exited non-zero or was killed showed `claude failed (exit 1): {"type": "system"...}` (raw event stream) instead of the answer | Fixed in 1.29.0 |
| AI02 | B | A cut-off JSON line was shown as the reply | Fixed in 1.29.0 |
| AI03 | B | A prompt over 128 KB failed with `[Errno 7] Argument list too long` | Fixed in 1.29.0 (clear "too long" message) |
| AI04 | B | A blank reply was stored as an empty assistant message | Fixed in 1.29.0 |
| AI05 | B | Codex, Antigravity and Gemini get the instructions and the message as one command-line argument, but the 120 KB limit was checked on each part: instructions of 70 KB (long `@skill`s) and a 70 KB message passed the check and failed with `[Errno 7] Argument list too long`. Found by the combination matrix | Fixed on `dev` for 1.30.0 (the sum is checked; `tests/test_matrix_v129_skills.py`) |
| AI06 | B | `@skill` text was put in front of the author's message instead of the turn's instructions (spec 1.29, 2.4): a resumed Claude chat kept one more copy of a pinned skill in its own history for every message sent | Fixed on `dev` for 1.30.0 (skills go into the instructions: `--append-system-prompt` for Claude, the system message for Ollama) |
| AI08 | B | After AI07, `/` right after a word (`xin chào/`, `abc/`) still opened no skill menu: only `@` worked there (reported by the author) | Fixed on `dev` for 1.30.1 (`/` after a word lists every skill, then only names starting with 3+ typed letters; UI case "@ and / after typed text list skills anywhere in the message") |
| AI07 | B | In the chat, `@` opened the skill menu only after a space and `/` only when the message started with it, so after some text (`xin chào@`, `polish this,@ieee`, `see /ieee`, a `/` on a new line) no skill was offered (reported by the author) | Fixed on `dev` for 1.30.1 (UI cases "@ and / after typed text list skills anywhere in the message" and "a / in a path, and/or or an e-mail address opens nothing") |

## Build and preview (found by the installed-package QA of 1.29.0)

| ID | Level | Description | Status |
|---|---|---|---|
| PV01 | B | Switching branch in the header deleted the whole `build/` folder, the compiled PDF included (1.28.0 cleaned stale `.aux`/`.bbl` on a switch and took the outputs with them): the preview went blank until the next compile. Found by the zero-console-error gate of `qa/run_installed_qa.py` (`404 GET /api/pdf` right after U03) | Fixed on `dev` for 1.30.0 (a switch keeps PDFs and SyncTeX maps; `tests/test_v1291_fixes.py`) |
| PV02 | C | A paper with no PDF yet logged `Failed to load resource: 404` in the browser console each time the preview or the Issues tab looked for one | Fixed on `dev` for 1.30.0 (`/api/pdf?missing_ok=1` answers 204) |
| PV03 | B | A click or double click in the PDF preview put the editor cursor on the whole line (or the wrong line), never on the clicked word: SyncTeX gives no column (`Column:-1` with pdfTeX), the word was only used to pick a line (the first match in a 40-line window, not the nearest to the click), `/api/ide/resolve-selection` and `synctex-inverse` returned no column, the PDF.js text layer was not stretched to the page text so the browser picked the wrong word, a single click did nothing, and `Input:` paths recorded in a moved worktree were refused | Fixed on `dev` (`synctex_mapper.locate_word` finds the word nearest to the SyncTeX line, both routes return `column`/`end_column`/`stale`, text layer scaled to the PDF width, click and double click select the word; `tests/test_synctex_click.py`, E2E step "PDF dblclick/click on a word") |
| PV04 | B | Two compiles of one paper could run at once in the same `build/` folder (a second click on Compile, Ctrl+S right after it, an agent compiling meanwhile) and spoil each other's files; the UI matrix once saw "Compilation failed" with no log, then every compile after it fail | Fixed on `dev` for 1.30.1 (one compile per folder at a time; `tests/test_v1301_fixes.py`) |
| PV05 | C | Auto-compile waited for a running compile only when the label read exactly "Compiling...", so during a Revise, Clean or from-scratch compile an edit started another one. Auto-compile itself still works; it is off by default (checked in the browser for 1.30.1 after the author asked whether it was gone) | Fixed on `dev` for 1.30.1 (`window.compileInFlight`; UI case "waits while any compile runs, then compiles once") |

## Worktree merge (reported by the author, 1.29.0)

| ID | Level | Description | Status |
|---|---|---|---|
| WM01 | B | Merging a worktree into `main` took the whole branch: there was no way to pick files or hunks and leave the rest in the worktree | Fixed on `dev` (Merge Center file and hunk picker, `merge-preview` / `merge-selected`; `tests/test_merge_selected.py`, UI flow "Worktrees & Merge Tab") |
| WM02 | C | The Merge Center's diff was one plain text block; AI conflict proposals replaced it | Fixed on `dev` (coloured hunks per file; proposals show in their own block) |
| WM03 | B | A conflict could only be settled for a whole file (AI proposal or hand-written file); there was no way to choose per conflict region, neither when merging into `main` nor after Update from main | Fixed on `dev` (per-region choices in the Merge Center; `conflicts` / `resolve-regions`; `tests/test_merge_selected.py`, UI case "Merge Center conflicts") |
| WM04 | B | Update from main failed with "Committer identity unknown" on a computer with no Git name and email: the `git merge` step did not get LeafGit's fallback identity (found by the browser check of WM03) | Fixed on `dev` (`test_update_from_main_works_without_a_git_identity`) |
| WM05 | B | Update from main or a merge could fail with `fatal: Unable to create '.../index.lock'` while the Worktrees tab refreshed: the status and diff calls the page polls took Git's index lock in the same worktree (found by the UI matrix, Worktrees & Merge Tab) | Fixed on `dev` for 1.30.1 (read-only Git calls run with `--no-optional-locks`; `tests/test_v1301_fixes.py`) |

## UI audit (`tests/qa/ui_audit.py`, W2 branch)

Found by clicking every control at 1920x1080, 1366x768, 1024x768 and 390x844. The ids continue the `UX` series above (UX01-UX03 are older).

| ID | Level | Description | Status |
|---|---|---|---|
| UX04 | B | "Show diff" / "View diff" (stale-file banner), "Diff vs Mine" (Git & Sync) and "Diff <sha>" (agent sessions) only showed a toast or filled a hidden `<pre>`: no diff was on screen | Fixed: `openDiffModal` (`#diffModal`), file list with +/- counts, unified/side-by-side, Esc, focus trap. `/api/git/worktree-diff` and `/api/git/commit/{sha}/diff` now also return `files` (parsed in `leafgit/diff_parse.py`) |
| UX05 | C | A toast (fixed, bottom right, 3.5 s) sat over the NotebookLM "Ask NotebookLM" send button and swallowed its click | Fixed: the toast ignores the pointer (`pointer-events-none`) and sits above modals (`z-[70]`) |
| UX06 | C | `/api/pdf` answers 404 on every page load of a paper that was never compiled, a red line in the browser console | Fixed on `dev` by PV02 (the page asks `/api/pdf?missing_ok=1`, answered 204) |
| UX07 | C | Overlap findings of an early audit version (starter cards cut by the chat composer, sticky skill-tree heading, boxes inside a closed `<details>`) | Not bugs: those lists scroll; the audit now measures the visible part only |

Audit result on this branch: 4 screen sizes, 0 findings left. What the audit does not do: click inside terminals, the editor and the PDF; type into fields; run with real accounts.

## References (reported by the author, 1.30.0)

| ID | Level | What | Status |
|---|---|---|---|
| RF01 | A | "Sync with Google Scholar" never got Scholar's BibTeX: Google answers LeafGit's first request with HTTP 429 and its robot check (`google.com/sorry`), so every sync silently used Crossref/OpenAlex/arXiv and said nothing. Copying Cite -> BibTeX works only in the author's own browser | Fixed on `dev` for 1.30.1 (Sync and Fetch say when Scholar blocked them; **📋 Paste from Scholar** / `lgit bib paste` take BibTeX copied in the browser and replace the matching entries by DOI, title or key; `tests/test_bib_paste.py`) |
| RF02 | B | After a sync the keys in `\cite{}` did not follow the new BibTeX keys from the CLI and MCP (`lgit bib normalize`, `normalize_references` never renamed), and pasting BibTeX without selecting the entry first added a duplicate instead of replacing it | Fixed on `dev` for 1.30.1 (all front ends rename by default, `--keep-keys` / `sync_cite_keys=false` to opt out; paste matches the entry) |
| RF03 | C | The `\cite{}` rename missed `\Citep`, `\Textcite` and the later groups of biblatex `\parencites{a}{b}`, and keys from Crossref (`Vaswani_2017`) or with accents did not look like Scholar's | Fixed on `dev` for 1.30.1 (`rewrite_cite_keys_in_tex`, `scholar_style_key`) |

| RF04 | A | Save in the References editor replaced the selected entry with whatever BibTeX was in the editor, even another paper, and renamed every `\cite{}` of it to the other paper's key. The first entry is selected when the tab opens, so pasting a new paper and pressing Save made the paper cite the wrong work (found by the coordinator's browser check of RF02). Also: adding BibTeX under a key already in use overwrote that entry, and replacing an entry with a key held by another entry deleted that other entry | Fixed on `dev` for 1.30.1 (`same_paper`: same DOI, or same title / title plus subtitle with matching years; another paper is added beside the old one under its own key and nothing is renamed; a key in use is never taken over; `tests/test_bib_paste.py`, `tests/test_cite_sync.py`, UI case "Save with another paper's BibTeX keeps the selected entry") |
| RF05 | B | Sync with Scholar took whatever the lookup returned, so a search that found another paper replaced the entry and renamed its `\cite{}` | Fixed on `dev` for 1.30.1 (such entries are left as they were and listed in `skipped_other_paper`) |
| RF06 | C | Verify Citations only read `\cite…`: keys in `\parencite`, `\textcite`, `\Citep` and multicite commands were never checked | Fixed on `dev` for 1.30.1 (`cited_key_counts`) |

## Live tool steps (reported by the author, 1.30.1)

| ID | Level | What | Status |
|---|---|---|---|
| AS01 | B | While an agent edited files in a chat, the step list said only the tool name and then `ok` / `error`: the end of a step **replaced** its label (parser, `_on_stream_event` in `web/app.py`, `handleAgentStreamEvent` in the page) and no diff was shown until the whole turn was over. Introduced in 1.27.0 (`257755f`, "overhaul streaming", 2026-12-20: Claude's `tool_result` was emitted as `ok`/`error`, Gemini's as its status) | Fixed on this branch for 1.30.1: steps keep their label (`Edit · main.tex`), show ✓/✗ with the error excerpt, and an edit shows `+N −M` and its diff as soon as the file changed (`chat_changes.live_diffs`, `track_step`, `relative_step`); the saved message replays them. `tests/test_live_steps.py`, UI case "an edit shows as a live step with its diff" |
| AS02 | C | A step's label showed the agent's absolute path cut to its last three parts (`worktrees/chat-1/main.tex`) instead of the file in the paper | Fixed (`chat_changes.relative_step`) |

## Regression audit, IDE side (`qa/REGRESSION_AUDIT.md`, branch `Duy-Huan/regress-ide`)

Found by re-checking every user-facing feature of 1.14 to 1.30.1 outside the AI chat, in a real browser at 1366 px and 390 px and against the matrix. No feature was found gone: every function, element id, route, CLI command and MCP tool of 1.15 to 1.29 still exists except the ones removed on purpose (Orca in 1.17, the share toggles in 1.26.1, the provider tabs in 1.27.3). What follows was broken or unwatched.

| ID | Level | Description | Status |
|---|---|---|---|
| RG01 | B | On a phone (390 px) the Worktrees & Merge tab kept its two columns: the diff pane and every action (Merge into main, Update from main, Validate, Delete) were pushed off the right edge | Fixed on this branch (the panes stack below 768 px); UI case "on a phone every tab fits the width..." |
| RG02 | B | On a phone the NotebookLM tab kept three columns: the chat and the Studio notes were off screen, only Sources showed | Fixed on this branch (same case) |
| RG03 | C | The Issues tab showed a large blank white page where the PDF goes when the paper has no PDF yet (an empty iframe) | Fixed: "No PDF yet. Press Compile..." on the dark background; UI cases "without a PDF the tab says so..." and "with a compiled PDF the frame shows it" |
| RG04 | C | On a phone the Reference Manager title was squeezed into six lines by the file picker and badges beside it, and "Pull from GitHub" wrapped onto three lines | Fixed (`flex-wrap`, `whitespace-nowrap`); same UI case |
| RG05 | C | The matrix had no case for the Scholar paste box's handlers (`closeBibPaste()` x2, `bibPasteFromClipboard()`, the per-reference `openBibPaste(selectedBibEntry, true)`): the UI surface reported 4 gaps and failed (1.30.1 work in progress) | Fixed: two References cases |
| RG06 | C | The CLI matrix failed on `lgit sync --no-github`: the `bib normalize` / `bib paste` cases before it rewrote `refs.bib`, so the first sync saw a file different from the fake Overleaf copy and stopped in the resolver (correct behaviour, wrong test set-up) | Fixed in `tests/qa/cli_cases.py` (restores `refs.bib` and `main.tex`) |
| RG07 | C | Soft wrap, LaTeX colouring, Simple/Pro mode hiding the developer controls, and the `build/` output location had no matrix case | Added: Editor, Layout and Compile cases of the `regression_audit` UI flow |
| RG08 | C | The user guide and ARCHITECTURE.md still said the editor loads from a CDN and has no completion offline (true before 1.26.0) | Fixed in both |

## Locked .bib (BL, 1.31.0)

Found while building the lock that keeps AI agents away from a finished `.bib`.

| ID | Level | Description | Status |
|---|---|---|---|
| BL01 | A | Without a lock, any AI path could rewrite `refs.bib`: MCP `write_latex_file`, `normalize_references`, `enrich_bib_metadata`, scoped edits (create, propose, accept), a chat turn editing files directly, and a Claude terminal | Fixed: `file_locks.py`; MCP and scoped-edit guards; `chat_changes.record(..., locked)` puts the file back from the locks read at the start of the turn; `permissions.deny` rules in the Claude terminal `--settings` (`tests/test_file_locks.py`) |
| BL02 | B | `lgit bib normalize`, `enrich` and `search --add` run from an agent's shell would have bypassed the lock | Fixed: they refuse a locked file when stdin is not a terminal |
| BL03 | C | Known limit, not closed: an agent that writes with its own tools in a terminal LeafGit did not open is stopped by nothing before the fact (chat turns are put back afterwards; Claude terminals opened by LeafGit deny the write) | Documented in `docs/ARCHITECTURE.md` section 6.3 |

## Message queue and Steer (reported by the author, 1.31.0)

| ID | Level | Description | Status |
|---|---|---|---|
| CQ01 | B | While an agent worked, the send button turned into Stop: pressing Enter or Send killed the turn, and a new message could not be written down for later | Fixed (1.31.0): Enter/`↑` queues the message in a card above the composer (`chat_queue.py`, `/api/agent/sessions/{id}/queue`), `■` is its own button, Esc still stops. Tests: `tests/test_chat_queue.py`, API matrix "queue" cases, UI flow "Chat queue" |
| CQ02 | B | A Claude chat message travelled as a command-line argument: over 120 KB (a long pasted text plus attachments) the turn was refused | Fixed: a Claude chat turn sends its prompt as the first stream-json line on stdin (`--input-format stream-json --replay-user-messages`); only the instructions still count against `MAX_ARG_BYTES` (`test_long_claude_message_goes_through_stdin`) |
| CQ03 | B | Found while building the queue: a page reloaded during a running turn forgot it was running, so Enter would have started a second turn on the same native session | Fixed: `GET /api/agent/sessions/{id}/queue` returns `running` and the page restores its state; a started turn is also counted server-side (`turn_counts`), so the queue never starts a second process on a session |
| CQ04 | C | Found while building the queue: a Claude turn whose stdin never closes would hang until the idle timeout if the CLI did not echo a steered message | Fixed: `LiveInput` closes stdin `STEER_ECHO_GRACE` seconds after a `result` whose echo is missing (`test_live_input_a_broken_pipe_refuses_and_gives_up_after_the_grace`) |

## Request audit, AI side (`qa/REQUEST_AUDIT.md`, branch `Duy-Huan/regress-ai`)

Found while checking every spec and chat request of the author against the running app. Fixed on this branch with tests.

| ID | Level | Description | Status |
|---|---|---|---|
| RA01 | B | The model list of Edit with AI, the chat picker and the ghost-text bar came from a 5-minute cache: a model pulled with `ollama pull` (or an Ollama started after the page) did not show up for minutes, and a list left open never updated | Fixed (Ollama is looked at again every 10 s, 30 s while its daemon is off, the open list asks every 12 s; `tests/test_ra_model_list.py`) |
| RA02 | C | A chat answered as `antigravity` and then as `agy` (two spellings of one provider) showed an "antigravity -> agy · handoff" divider and was given a hand-off block | Fixed (`last_assistant_model` and the timeline treat them as one; `tests/test_ra_model_list.py`) |
| RA03 | C | Settings > AI saved any text as the Ollama address (`javascript:x`, `ftp://...`) | Fixed (400 "The Ollama address must look like http://127.0.0.1:11434."; `tests/test_ra_model_list.py`, matrix API case) |
| RA04 | B | `PATCH /api/agent/sessions/{id}/model` accepted any provider name: the chat was left with a provider (`nope`) that cannot run and the timeline showed a handoff to it | Fixed (400 "Unknown provider"; `Antigravity`/`OLLAMA` are accepted in any case; matrix API case) |
| RA05 | B | PaperOrchestra never reached the stages Outline and Writing: the stepper never lit "1. Outline Agent" or "4. Writing Agent", the stage-based skill suggestions of those stages never appeared, and saving the outline again moved a later stage back to Plot & Lit | Fixed (asking for a stage's prompt starts it; forward only; `tests/test_ra_orchestra.py`) |
| RA06 | C | UX02 came back: the page script replaced the class of the GitHub/Overleaf/NotebookLM badges on every status refresh and dropped `whitespace-nowrap`, so "Connected (user)" wrapped into two lines at 390 px | Fixed (matrix UI case "the account badges stay on one line") |
| RA07 | C | `docs/ARCHITECTURE.md` still listed the `orca_*` MCP tools and `orca_pool.py` removed in 1.17.0 | Fixed (docs) |
| RA08 | C | The picker showed a coloured dot only; Not logged in / Missing CLI / Rate-limited (spec 1.17) were only in a tooltip, and the Edit with AI list showed raw codes such as `(broken_cli)` | Fixed (words under each provider; matrix UI case) |
| RA09 | B | The usage ring was only filled when its popover was opened, kept the previous chat's percentage after switching chats, never changed colour with the percentage or the model's quota, and had no Compact button (spec 1.17 2.2) | Fixed (refresh on opening a chat, after a turn and on a model change; amber 75%, red 90% or quota used; Compact context button; matrix UI case) |
| RA10 | C | At 390 px the model picker and the usage popover ran past the right edge of the screen (text cut off); the Edit with AI header squeezed the file badge to "m…" | Fixed (`max-w-[calc(100vw-5rem)]`, wrapping header; checked in the browser at 1366 and 390) |
| RA11 | A | **Edit with AI offered only three models** (`claude\|`, `agy\|`, `codex\|`) for 8-15 s after the page loaded, and no Gemini or Ollama: the fallback list was drawn while the scanner had not answered (its first scan after a server start takes that long and the page waited for it), and every dropdown (popup chat, terminal pre-launch, AI-suggest bar) had its own idea of the list | Fixed (scan started with the server; `wait=false` answers at once with the last result or `loading`; the page loads it in the background and every picker shows "Loading models…" until it is complete; `tests/test_ra_model_list.py`, matrix UI cases in flow `ai_popup`) |
| RA12 | C | Found by CI (run 51077907964) after RA09: two usage-ring refreshes at once (opening a chat, a model change, the end of a turn) could finish out of order, and the older answer painted over the newer one: the ring went back to "—" and green while the chat was at 80%. The matrix case "turns amber" failed now and then | Fixed (`refreshUsageRing` paints only its latest call; matrix UI case "a late answer of an older ring refresh does not paint over a newer one" makes the first answer come last) |
| RA13 | C | Found by the 1.31.0 matrix run ("an agent without live input stops its turn" failed once): a chat reload that began before the author picked another model, or sent a message, answered afterwards and put the old model back in the picker, so a message queued next went to the old agent (Claude instead of Codex) | Fixed (`selectAgentSession` leaves the picker alone when a pick or a send happened while it loaded; matrix UI case "a chat reload that began before a model pick keeps the picked model" fails on the old page) |
| RA14 | C | Found by CI run 51093590567 ("@ and / after typed text list skills anywhere" failed in both attempts, never locally): leaving the chat box closes its skill menu 150 ms later, even when the author is back in the box by then, so a click on a chip's × followed by typing `abc/` showed the menu and then closed it under the author's eyes | Fixed (the timer closes the menu only if the box still has no focus; matrix UI case "a skill menu opened right after leaving the box stays open" fails on the old page). The Completion cases that failed in the same run pressed Tab or Enter while CodeMirror's list was disabled for one refresh (standard CodeMirror behaviour, as in Overleaf): the cases now wait for the live list |
## Merging into a dirty main (reported by the author, 1.31.0)

| ID | Level | What | Status |
|---|---|---|---|
| MD01 | A | Merging a worktree was refused whenever the main checkout had any uncommitted edit or staged change ("Main repository has uncommitted changes; commit or stash them first"), even on files the worktree did not touch (for example JSON results an agent wrote into `others/data/`), in `validate_merge`, `merge_to_main` and `merge_selected` | Fixed for 1.31.0: `_land` moves `main` to the merge commit and keeps every uncommitted change; only a file both sides changed is merged or asked about in a popup (`tests/test_merge_dirty_main.py`, UI case "Merge with uncommitted work in main") |
| MD02 | A | The Merge button of the worktrees monitor (`POST /api/git/merge-branch`, `GitManager.merge_branch`) made an auto-backup commit of everything uncommitted in main (`git add -A`) and then merged, so the author's uncommitted files were committed without being asked (and, unlike the other merge paths, pushed into history that is later published) | Fixed for 1.31.0: no commit of main's work; same merge-tree / commit-tree / `_land` path (`test_merge_branch_does_not_commit_main_work`) |

## Chat references `?` and `!` (CR series, 1.31.0)

Found while building the feature; each is covered by a test.

| ID | Level | What | Status |
|---|---|---|---|
| CR01 | B | A turn runs in the worktree LeafGit makes for the chat, which holds only what was committed: a ticket or review item that is not committed yet (the usual case) was "not found" for the agent, although the author had just picked it from the list. Found by the first dispatch test | Fixed (`resolve_refs` looks in the turn's worktree, then in the paper's main folder, where the report-back tools work; `test_a_turn_gets_the_refs_as_instructions`) |
| CR02 | C | A full id typed in lower case (`?round_1_ieee-c3 `) made no chip: the id check only knew `-C` | Fixed (case-insensitive; UI case "a typed full id and a space becomes a chip") |
| CR03 | C | Design risk: `ok ?` + Enter would have picked the first review item instead of sending the message | Prevented: after other text, a bare `?` or `!` takes no pick with Enter until the author moves in the list or types a letter (Tab always picks); UI case "Enter after a bare ? ... sends it" |
| CR04 | - | Not CR: the UI case "@ and / after typed text list skills anywhere in the message" failed once in four runs (Enter pressed before the skill menu had refreshed); it passed on the next runs | Noted for the regress-ai worker; timing in the existing case. The cause was a page race, found when CI failed the case twice: RA14 (fixed for 1.31.0) |
| CR05 | A? | Seen by the test of a queued message, not fixed (not in this area): on a protected `main`, `agent_context.revert_main_leaks` puts back **every** change made to the main folder while a chat turn runs, including `.agents/issues/REV-*.md`. The author's guidance written in the Issues tab during a turn was lost in the test. The `leafgit_issue_submit_fix` / `update_review_item` tools the new reference blocks tell the agent to call also write in the main folder; not run with a real agent, so whether their write is reverted is unverified | Fixed (`agent_context.MainWatch`: `.agents/` and `.paper_materials/` are never put back, nor the files of a commit that landed on main during the turn, nor what the author changed through the Web IDE meanwhile, taken in by `author_changes_middleware`; `tests/test_main_guard.py`). The same flaw also put back the author's own editor saves, merges and syncs into main during a protected turn |

## Web lookup of the agents (reported by the author, 1.31.0)

| ID | Level | Description | Status |
|---|---|---|---|
| WL01 | A | An agent in the chat could not look anything up on the web while writing. At the default level **Accept edits**, and at **Approve for me**, Claude ran with `--allowedTools` without `WebSearch`/`WebFetch`, and `claude -p` refuses an unlisted tool since nobody can approve it: the agent said "WebSearch was blocked by a permission prompt" and answered from memory (checked with a real Claude Haiku turn). **Ask** and `/leafgit-ask` allowed only `Read,Grep,Glob`. Codex chat turns never asked for its web search. Terminals at Approve for me ran Claude with `dontAsk` and no list, which refuses web search and edits alike | Fixed (`agent_runner._CLAUDE_SAFE_TOOLS`, `_CLAUDE_READ_ONLY`, `_CODEX_WEB`, `chat_terminal.interactive_cli_args`; `tests/test_web_lookup.py`; a real `run_agent` turn with Claude Haiku now calls WebSearch at Accept edits, Approve for me and Ask). Not run: a real Codex turn (Codex was not signed in on the test machine; the option was checked against its config parser) |

## Merging into main without a commit (NC series, 1.31.1)

Found while building the feature (the author asked that a merge leave main's history alone until they commit); each is covered by a test.

| ID | Level | What | Status |
|---|---|---|---|
| NC01 | B | Found by the 1.31.1 UI matrix ("the Git tab ticks only the merged files" got three parents): a merge whose files had been put back, not committed, was still taken as committed at the next LeafGit commit, which then got that worktree branch as one more parent although it held none of its changes | Fixed (each pending merge keeps `base`, main's commit it was written on; `record_merged_commit` adds the branch only when history changed the merge's files since; test "a merge put back is dropped without recording the branch") |
| NC02 | C | Found by the 1.31.1 UI matrix: after every part of a worktree was merged, the Merge Center still listed its files (marked *in main*) instead of "Nothing to merge", since no commit moves the merge base any more | Fixed (`merge-preview` lists `held_uncommitted`, which the picker leaves out and explains; UI case "dedicated tab with per-file Unified/Split diff ...") |
| NC03 | C | A merged, uncommitted worktree showed as "+N ahead", counted as "newer than yours", and editing a merged file in main warned that a worktree had newer commits of it | Fixed (`list_worktrees` gives `merged` freshness and `merged_pending`; the attention counts and `file_freshness` skip it; test "the worktree list shows a merge waiting for its commit", UI case checks the *merged · not committed* badge) |
| NC04 | - | Not a LeafGit bug: the layout audit of CI run 51105934699 reported "'✓ Validate' cannot be clicked: covered by" the stale-file banner of the IDE. Its click before, **Open in IDE**, switches the tab once main is active, after the audit's 100 ms look; the next click came in the middle of that switch | Fixed in the audit: a click another element took is reported only when the control is still covered once the page has settled (`still_covered`) |
| NC05 | B | Found by CI run 51131246665 on dev 6facd8d ("Header Worktree Switcher" got HTTP 500 from `GET /api/git/status`): the status read added in 1.31.1 for the pending merge failed when the active worktree's folder was deleted while the page polled it ("Unable to read current working directory"), and the whole status answer became a 500 | Fixed (the status answers with `pending_merge: null` when Git cannot read the record; test "the status answers when git cannot read the pending record") |
| NC06 | C | Found by the same run ("highlight citations is remembered and recompiles"; older code, not new in 1.31.1): each toggle of the compile menu reads the options, and an answer that came after the author's click on **Highlight citations** ticked the box back to the old value, although the new value was saved | Fixed (a click made while a read is on its way wins; matrix UI case "a read of the options that answers after a click keeps the click") |
| NC07 | B | Reported by the release agent from the first run of the 1.31.1 release on main ("v1.27.0 Project Lifecycle" never saw `DELETE /api/projects/ui-imp-local`; the toast said "Removed ui-gh-cloned"). Older code, not new in 1.31.1. Opening **Settings → Paper** reloads the project list. When that answer came after the author had picked another project there, it put the active project back in the list, and **Remove project** then removed the active project instead of the one picked (files kept). **Delete Local** asks for the name typed, so it was not reached | Fixed (only the latest load fills the list; matrix UI case "a late reload of the project list keeps the project picked there") |
| NC08 | - | Not a LeafGit bug; reported by the release agent from the same run: regression_audit clicked `wrapcheck.tex` 5 s after asking for the file list, and a busy runner listed the new file later | Fixed in the test: it waits up to 30 s for the file, asking for the list again each second |
| NC09 | C | Found during the installed QA of 1.31.2 on the author's toolbox. The active project's folder had been deleted outside LeafGit, and `lgit status` then printed Git's own error, "fatal: cannot change to '…'". Older code, not new in 1.31.x | Fixed: `lgit status` names the project, says its folder is missing, and points to `lgit project use` / `lgit project remove` (which deletes no files); it still exits 1. Test in `tests/test_cli.py::test_login_and_status_cli` |
| MN01 | C | Reported by the author with a screenshot (1.31.2): in the chat box, `/` typed after text ("hadhsh /") listed LeafGit's CORE/REPO skills, not the agent's own. `/` and `@` shared one trigger. The agent's own skills (`~/.claude/skills`, the global skills, and the codex and agy folders) were listed nowhere | Fixed (1.32.0), as the author decided: `/` anywhere lists the agent's own skills (`leafgit/agent_skills.py`, `GET /api/agent/skills`), plus its CLI commands at the very start; LeafGit's skills are under `@` only. A pick puts `/name ` where the `/` was. UI cases "/ anywhere lists the agent's own skills…" and "the / menu follows the agent…"; class M1 of `qa/MINOR.md` |
| MN02 | C | Found by the new `minor` surface (M4). When the active project's folder was missing, was no Git repository, or had no commit, `GET /api/git/status`, `lgit status` and `lgit worktrees` showed Git's own "fatal: …". NC09 had fixed only `lgit status` with a missing folder | Fixed: `git_ops.explain()` says these three states in a sentence and drops Git's `fatal:`/`error:` prefix from every Git error. Tests in `tests/test_minor_errors.py` |
| MN03 | C | Found by M4: a folder that disappeared under a route answered "[Errno 2] No such file or directory: '…'" (for example `GET /api/worktrees`) | Fixed: `fsutil.os_error_text()` in the web handler and the CLI entry gives "No such file or directory: /path" |
| MN04 | C | Found by M4: a broken `projects.yaml` made every CLI command print a Python traceback | Fixed: the CLI entry catches `RegistryError`, and the message says which file and how to recover |
| MN05 | B | Found by M4: with a broken `projects.yaml`, `GET /api/projects` answered HTTP 500 | Fixed: a `RegistryError` handler answers 409 with the same sentence (404 for a project that does not exist) |
| MN06 | C | Found by M1: for Ollama (and Gemini), `/` at the start of a message offered Claude's CLI commands (`/compact`, `/model`, …), which those agents do not have | Fixed: an agent without its own list gets only `/leafgit-ask` |
| MN07 | C | Found by M2 (the class of NC06/NC07). A value the author typed while the panel loaded was overwritten when the answer came. This happened in four places: MCP tool arguments, the raw BibTeX editor, the PaperOrchestra outline, and Settings → Agents (node name and role, Ollama URL, time limits) | Fixed in one place: `loadStart()`/`loadField()` in the page, so a field changed after its load started keeps the author's value |
| MN08 | C | Found by the UI audit while 1.33 was built. **📋 Copy** of a citation key, **Copy** of the MCP configuration and of a skill said "Copied" although the browser had refused (no permission), or the page had no clipboard at all (opened over plain http from another computer). Older code | Fixed: all three use `copyTextToClipboard`, which falls back to the old copy command and says "Could not copy" when that is refused too |
| MN09 | C | Found by the matrix on the installed 1.32.0 package (M5a, class M3): without a network, Settings → Updates said "Could not ask GitHub: <urlopen error [Errno 111] Connection refused>". The surface missed it from source, where LeafGit does not ask for updates. `lgit update`, the plugin updates, the VS Code download and the two scholar lookups had the same raw text. Older code | Fixed: `fsutil.os_error_text` also unwraps `URLError` and drops `[Errno N]`; an answer that is not a release says so in words (`tests/test_minor_errors.py`) |
| MN10 | B | Found while 1.35 was built, and then in the whole class. The CLI dropped words in square brackets, because the library that colours its output takes them for a style. An error lost the citation key (`main.tex:4 [smith2020]`), and `lgit bib list` lost "[Invited]" of a title. Worst: `lgit skills show` printed the LaTeX of 11 core skills without `[t]`, `[conference]` and the like, so an agent that works through the CLI copied broken examples. The same for `lgit orchestra prompt` and `lgit guide`. Older code | Fixed in one place: `leafgit/console.py` knows only LeafGit's own colours, and every `cli*.py` prints through it (`tests/test_console.py`; class M3 of the `minor` surface) |
| MN11 | C | Found while 1.35 was built: a click on a place (a citation, a search result) selected the wrong line when the file had changed on disk after the editor opened it, for example through an agent. Older code | Fixed: `jumpToMatch` reads the file again when it changed on disk and has no unsaved edits |
| MN12 | C | Found by CI run 51363857234 on dev 93fced9 ("New project: GitHub and Overleaf; a failed step is retried alone"): `GET /api/conflicts` answered HTTP 500 with a traceback when Git refused to read `HEAD` for a moment while a new paper had its first sync. Git's own reason was thrown away, so why it refused is not known. Older code | Fixed: the read is tried once more after 0.3 s, and what still fails is told in Git's words (HTTP 400) |
| MN13 | C | Found by hand with the installed 1.36.0: when the repository does not have the commit that the reviewers read (a history that was written anew, a table from another copy), `lgit review check` said "The reviewers never read this passage" about every removed passage, and called every number new | Fixed in 1.36.1: without that version only the paper as it is now is looked at. In the same table, an answered comment no longer shows "TBD" and a field for its place |
| MN14 | B | Reported by the author: a bare `?` or `!` in the chat shows no IDs of reviews and tickets. With nothing to list the menu stayed closed without a word (none of the author's papers has a review or ticket). Looking further: a worktree did not list what only the main folder has, although a message would have found it; only 8 were listed; since 1.36.0 the IDs `R1-C1a` and `R1-N1` made no chip when typed, and two decision letters could share `R1-C1` | Fixed in 1.36.2: the menu says why it is empty and opens the right tab; both folders are read; all are listed; the IDs are recognised, and unique in a paper |
| MN15 | B | Reported by the author: `/compact` typed in the chat jumped to the terminal. Q57 had assumed that no such command works without one; Claude takes `/compact` over stream-json, and answers with `compact_boundary` | Fixed in 1.37.0: it is a turn of the chat, alone (no skills, attachments or handoff with it), and the reply gives the tokens before and after. A queued one is never steered into a running turn |
| MN16 | B | Reported by the author: the context ring did not move, and showed 100% with most of the window free. `cache_creation_input_tokens` was left out, a turn's `usage` (the sum of all its calls) was taken for the context, the window was fixed at 200,000, and the number was read at the end of a turn only | Fixed in 1.37.0 (`context_meter.py`): the last call against the window that the agent reports, sent at every call; a window that nobody reported is not guessed |
| MN17 | B | Reported by the author: after a command in the terminal, every message of the chat asked "Close that terminal and send this message in the chat?" | Fixed in 1.37.0: a terminal that waits at an empty prompt, without Remote Control, is closed by the message. Class M2 has no eye for this; the chat flow of the matrix checks it now |
| MN18 | B | Reported by the author: after a merge from a worktree (which writes main's files and commits nothing) the Worktrees tab still showed the whole diff and "Merge into main", as if nothing had been merged. It compared commits. Looking further: files with accents in their names had an empty diff there, for Git quotes such names | Fixed in 1.37.0: files are compared as they are on disk, with only the rest shown, kept up to date while the page is seen; the merge buttons go when nothing is left |
| MN19 | B | Reported by the author: a `skill.md` written into `skills/` did not show in the Web UI. The Skills panel loaded only when its tab was opened, the `@` menu kept its first list for good, `skill.md` in lower case became a skill called "skill", and nothing looked at the chat's worktree | Fixed in 1.38.0: one source (`SkillsManager.at`) for the page, chat, CLI and MCP, asked again every 3 seconds while it is seen. Class M2; the flow `skills` of the matrix writes the files from outside |
| MN20 | B | Found while MN19 was fixed: `save_paper_skill` in a worktree chat wrote to the main folder, where the protect-main guard removed the file at the end of the turn, although the agent had been told that it was saved | Fixed in 1.38.0: it writes to the workspace, as `write_latex_file` does |

## PDFs of the references (RP series, 1.33.0)

| ID | Level | What | Status |
|---|---|---|---|
| RP01 | B | Found by reading the code for 1.33: the NotebookLM routes (sync, delete a source, ask) were `async def` around a blocking command, so the whole Web IDE stood still for everyone while NotebookLM answered (up to minutes). Older code | Fixed: they are plain functions, which FastAPI runs in a thread |
| RP02 | B | Found with real downloads while 1.33 was built: `read_cited_paper` and the new `ref pull` got the web page of an article instead of its PDF, because OpenAlex's `oa_url` is often that page | Fixed: `pdf_url` of the best open location, or of any other, comes first; an arXiv ID that a register names is used directly |
| RP03 | B | Found with the real NotebookLM while 1.33 was built (the fake had hidden it): `notebooklm source add --title` confirms the title but lists an uploaded PDF under its file name. A fresh clone then had only the DOI, or nothing, to tell which paper it is | Fixed: LeafGit renames the source right after the upload, and the next sync repairs a name that did not stick. The fake now behaves like the real tool |
| RP04 | B | Same live test: an arXiv page that the author had added is called `[1706.03762] Title`. LeafGit took that for an old citation key and renamed the source | Fixed: only sources that LeafGit uploaded, or whose tag is a key the paper really had, are renamed. The page got its title back |
| RP05 | B | Same live test: a paper in two `.bib` files under two keys had its PDF and source renamed back and forth, once by each file's sync | Fixed: a sync leaves alone what another `.bib` of the paper names |
| RP06 | C | Found while 1.34 was built: **Verify Citations** and `lgit bib verify` took `\citestyle{acmauthoryear}` and `\nocite{*}` for missing references, so a correct ACM paper failed the check. Commented-out citations counted too. Older code | Fixed: `citations()` reads the text as LaTeX does |
| RP07 | B | Found by a real agent while 1.35 was built, before any release: `ref_check` of a section with 17 ordinary citations answered "Chat request was rejected by the server", also when asked again. NotebookLM refuses a question of more than about 5,300 bytes (English) or 4,300 (Vietnamese), and up to 20 citations went into one. The benchmark has shorter sentences and the fake took any length, so nothing showed it. A conversation with three long turns (`after`) would have failed in the same way | Fixed: questions stay under `ASK_BYTES` (4,200 bytes), earlier turns are cut to what is left, and what is refused all the same is asked in halves. A question of the author or an agent that is too long says so. Both fakes now refuse like the real one |

## Bug hunt (BH series, 1.38.0)

Found by a search with random, stateful, fuzz and fault tests (STANDARD.md, layer "Random input").

| ID | Level | What | Status |
|---|---|---|---|
| BH01 | B | Found by: stateful test. A skill disappeared from the tree, the `@` menu and the agents when another one had the same name in a folder that sorts first (`tone.md` and `01-writing/tone.md`) | Fixed in 1.38.0: each skill has its own ID; the plain name goes to the one at the top (test_random_skills.py) |
| BH02 | C | Found by: random headers. The byte order mark that Notepad writes hid the description of a skill, and setting one wrote a second header; a header with Windows line ends came back with mixed ones | Fixed in 1.38.0: both are read and kept (test_random_skills.py) |
| BH03 | B | Found by: odd names. One file name in `skills/` that is not UTF-8 emptied the whole Skills tab | Fixed in 1.38.0: that file is left out, the others show (test_random_skills.py) |
| BH04 | C | Found by: odd names. Skills called `wait...md`, `.x.md` or ` a.md`, and a folder whose name ends in `.md`, were listed but could not be opened or deleted | Fixed in 1.38.0: a path that the tree shows is accepted (test_random_skills.py) |
| BH05 | A | Found by: odd bytes. Renaming a skill that is not UTF-8 replaced its accented letters for good | Fixed in 1.38.0: the name in its header is left alone (test_random_skills.py) |
| BH06 | B | Found by: accents instead of ASCII names. **Update from main** with a conflict in a file with accents (`kết quả.tex`) showed both sides empty and could not be resolved. Garbled names and 0 changed lines also stood in lists of changes, the handoff text, the advisor pack and linked reviews. Names with `[` `]` were taken for patterns | Fixed in 1.38.0: Git is asked for names as they are (test_worktree_merge.py, test_random_merges.py) |
| BH07 | B | Found by: stateful merge test (seed 2). After a merge that waits for a commit, when main had its own commits in the same file, the Worktrees tab still listed the file as left to merge, with a diff that deletes main's lines | Fixed in 1.38.0: the worktree's side is merged with main before it is compared (test_random_merges.py) |
| BH08 | A | Found by: reading the page, then a browser case. Compile, Search and the AI edit wrote the editor's text back even when nothing was typed: a change that an agent in a terminal, `git pull` or another editor had made was undone without a word | Fixed in 1.38.0: only typed text is saved, and `PUT /api/files/content` takes `base`: when the file changed on disk too, it answers 409 and the page asks (UI flow `unsaved_text`, test_random_parsers.py) |
| BH09 | A | Found by: reading the page, then a browser case. Opening another file, or switching paper, worktree or branch, dropped unsaved text without a word | Fixed in 1.38.0: it is saved first; when that fails the page stays where it is (UI flow `unsaved_text`) |
| BH10 | A | Found by: odd bytes. Saving or compiling a file that is not UTF-8 (an old Latin-1 `.tex`) replaced its accented letters for good; so did a new citation key and every write of such a `.bib` | Fixed in 1.38.0: saving is refused with the reason; a new key changes only the key's bytes (test_random_parsers.py, UI flow `unsaved_text`) |
| BH11 | B | Found by: Windows line ends. A save, a scoped edit, taking back a change or a new key turned a file with Windows line ends into one that differs in every line | Fixed in 1.38.0: the line ends stay (test_random_parsers.py) |
| BH12 | A | Found by: fault injection (full disk). A save on a full disk left the file empty, and the page showed HTTP 500 | Fixed in 1.38.0: files are written beside the old one and put in its place; the reason is shown (test_random_parsers.py) |
| BH13 | C | Found by: late answers. A slow answer opened a file or a skill that the author had left, or replaced what was typed meanwhile | Fixed in 1.38.0: late answers are dropped (UI flow `unsaved_text`) |
| BH14 | B | Found by: random lines. After a form feed or U+2028 (they come with text copied from a PDF) line numbers were off: an AI edit of a selection replaced the wrong line, and search, pre-submit checks and PDF clicks pointed beside the place | Fixed in 1.38.0: lines are counted as TeX, Git and the editor do (`fsutil.lines_of`) (test_random_parsers.py) |
| BH15 | C | Found by: API fuzzing. HTTP 500 for a folder given as `.bib` file or as the file to save, and for a number too large for the database | Fixed in 1.38.0: HTTP 400 with the reason (test_fuzz_api.py) |
| BH16 | A | Found by: random `.bib` files. Adding, deleting or normalising a reference dropped `@string`, `@preamble` and comments, put macros in braces (`month={jan}`), cut `"a" # b`, and lost every entry after one with a missing brace | Fixed in 1.38.0: `write_bib` changes only the entries; one that LeafGit cannot read whole is written back as it was (test_random_parsers.py) |
| BH17 | C | Found by: accents instead of ASCII names. The `@` menu closed when the name of a skill was typed with Vietnamese letters | Fixed in 1.38.0: letters of every language count (UI flow `unsaved_text`) |
| BH18 | B | Found by: random reviews. A paragraph of a review that starts with "Major concerns:" and also ends with a colon was taken for a heading and dropped, though no word of a review may get lost | Fixed in 1.38.0: only a line that is nothing but the label is a heading (test_random_parsers.py) |
| BH19 | C | Found by reading the page. Closing the browser tab with unsaved text asks nothing, and the text is gone | Fixed in 1.38.0 as the author decided: the browser asks while text in the editor or a skill is unsaved (UI flow `unsaved_text`) |
| BH20 | A | Found by: two processes writing at once. The page, an agent (MCP) and the terminal each read a file, changed it and wrote it back: projects disappeared from `projects.yaml`, references from `.bib`, and locked files, renamed keys, accepted AI edits, words and notes were lost | Fixed in 1.38.0: one writer at a time per paper or state folder (`fsutil.writing`), across processes and worktrees; it ends with the process (test_many_writers.py) |
| BH21 | A | Found by: a slow lookup. `bib normalize` and `bib enrich` wrote back the list they had read minutes before: references added, edited or deleted meanwhile were undone | Fixed in 1.38.0: the file is read again after the lookup and only the looked-up fields change (test_many_writers.py) |
| BH22 | B | Found by: a slow lookup. A NotebookLM sync in the background undid a lock or a change of notebook made meanwhile | Fixed in 1.38.0: only the source list is saved (test_many_writers.py) |
| BH23 | B | Found by: two saves at once. Of two saves of a source file or a skill from the same text both succeeded, and the first was lost without a word | Fixed in 1.38.0: checking and writing are one step: the second gets "changed on disk" (test_many_writers.py) |
| BH24 | A | Found by: random sync sequences. Text saved while a sync downloaded landed on the tracking branch and came back as a false conflict with Overleaf | Fixed in 1.38.0: the download goes to a temporary folder and never touches the author's files or branch (test_random_sync.py) |
| BH25 | A | Found by: killing the server during a sync. Git-ignored files, held only in memory, were gone, the paper stayed on `leafgit/overleaf-remote` and every later sync was refused | Fixed in 1.38.0: same change as BH24 (test_random_sync.py) |
| BH26 | A | Found by: random chat sequences. A queued message was lost by two quick Steers, by a server that was killed or by an error while its turn started | Fixed in 1.38.0: a message leaves the queue only when its turn has started (test_chat_queue.py) |
| BH27 | B | Found by: random chat sequences. Stop did not reach the running turn while a second one (another tab) waited | Fixed in 1.38.0: Stop reaches every turn of the chat (test_chat_queue.py) |
| BH28 | A | Found by: reading the guard of Protect main. What the author changed in the main folder with another program during a turn was put back, and the text was gone | Fixed in 1.38.0: the rule stays; a copy goes to `.leafgit/put-back/`, and the warning names it (test_main_guard.py) |
| BH29 | C | Found by: broken state files. A broken `worktrees.json` gave HTTP 500 on the file, word count and reference routes | Fixed in 1.38.0: HTTP 409 with the reason (test_fuzz_api.py) |
| BH30 | A | Found by: broken state files. A review table, chat queue, list of AI edits, notes or notebook link that could not be read (cut off, or with merge marks) counted as empty, and the next change replaced it | Fixed in 1.38.0: the unreadable file is kept beside the new one as `<name>.broken` (test_broken_state.py) |
| BH31 | A | Found by: a full disk. An upload that replaces a file emptied the old one first, so both were lost; undoing a chat turn and resolving a merge wrote the same way | Fixed in 1.38.0: written beside the file, then put in its place (test_many_writers.py) |
| BH32 | B | Found by: the same request through terminal, MCP and HTTP. In a worktree the agent's tools for outline, problems, word count, layout, references and citations read the main folder, and `normalize_references` and the TikZ tool wrote there: `verify_citations` said all was well while the worktree cited a missing key | Fixed in 1.38.0: they use the worktree the page shows; tickets, reviews, `.ref/` and what is known about the papers stay in main (test_same_answer.py) |
| BH33 | B | Found by: the same comparison. `write_latex_file` could replace a PDF in `.ref/` with text, though no tool may delete one | Fixed in 1.38.0: refused (test_same_answer.py) |
| BH34 | C | Found by: the same comparison. `lgit sync` and `lgit pull` of a paper without Overleaf, and a folder given as `.bib`, ended in a traceback; the page accepted `.GIT/` | Fixed in 1.38.0: the reason in one line; refused like `.git/` (test_same_answer.py) |
| BH40 | A | Found by: two tabs on two papers. A save, compile or chat message of one tab landed in the paper the other tab had opened | Fixed in 1.38.0: each tab names the paper it shows (test_page_paper.py, flow two_papers) |
| BH41 | A | Found by: switching papers with a chat open. The chat of the old paper stayed, and the next message went on with it | Fixed in 1.38.0: the chat goes with its paper (flow two_papers) |
| BH42 | A | Found by: typing, then clicking the open file again or the end of an agent's turn. Unsaved text was dropped | Fixed in 1.38.0: the text stays (flow typed_text_stays) |
| BH43 | A | Found by: the editor and a change on disk. A save wrote over what another program had changed | Fixed in 1.38.0: asked first (flow typed_text_stays) |
| BH44 | A | Found by: "Replace in this file" while a picture was open. It replaced in the whole paper | Fixed in 1.38.0: only the file named, or nothing (flow typed_text_stays) |
| BH45 | B | Found by: saving quickly twice. The page said "changed on disk" though only it had written | Fixed in 1.38.0: its own saves are known (flow typed_text_stays) |
| BH46 | A | Found by: slow answers and a double Enter. A message was answered in another chat, or sent twice | Fixed in 1.38.0: a message belongs to the chat it was written in and goes once (flow chat_races) |
| BH47 | B | Found by: clicking through chats. A late answer showed the wrong chat | Fixed in 1.38.0: only the newest request is shown (flow chat_races) |
| BH48 | B | Found by: restarting the server during a turn. The chat waited for ever | Fixed in 1.38.0: it says that the turn ended (flow chat_races) |
| BH49 | B | Found by: a server that refuses or is gone. Buttons did nothing or said it had worked | Fixed in 1.38.0: the reason is shown (flow server_says_no) |
| BH50 | B | Found by: many PDF refreshes, a half-written PDF. Old workers stayed in memory | Fixed in 1.38.0: the one before is closed (flow server_says_no) |
| BH51 | B | Found by: switching papers with a picture open. It covered the new paper | Fixed in 1.38.0: it closes with its paper (flow two_papers) |
| BH52 | B | Found by: the terminal after a switch. It showed the shell of the other paper | Fixed in 1.38.0: a terminal belongs to one paper and one worktree (test_page_paper.py, flow two_papers) |
| BH53 | A | Found by: typing in the Orchestra materials during a refresh. The text was dropped | Fixed in 1.38.0: it stays (flow typed_text_stays) |
| BH54 | A | Found by: making or deleting a worktree with unsaved text. The text was lost or saved to the wrong folder | Fixed in 1.38.0: saved or asked first (flow typed_text_stays) |
| BH55 | A | Found by: words typed while a save was running. They counted as saved and were lost | Fixed in 1.38.0: saved too (flow typed_text_stays) |
| BH56 | B | Found by: Retry and Auto-Fix. They wiped the message being typed | Fixed in 1.38.0: it stays (flow chat_races) |
| BH57 | A | Found by: going to another tab and back with unsaved BibTeX or outline. They were lost without a word | Fixed in 1.38.0: they stay, and another reference or leaving the page asks first (flow typed_text_stays) |
| BH60 | B | Found by: advisor pack from a worktree. No letter, "draft", no list of changes: it looked for submissions and reviews in the worktree | Fixed in 1.38.0: read from the paper's main folder (test_knowledge_and_submission.py) |
| BH61 | A | Found by: orchestra in a worktree. A "degradation" verdict reverted the author's committed text in the main folder and left the bad draft | Fixed in 1.38.0: Git works in the folder being judged; a checkpoint of another worktree is not restored and the round says so (test_knowledge_and_submission.py) |
| BH62 | A | Found by: rollback after tickets and submissions. An orchestra rollback, or going back to a version, also took back tickets, submissions and reviews | Fixed in 1.38.0: these are never part of what is brought back (test_knowledge_and_submission.py) |
| BH63 | A | Found by: random sequences on reviews. Two reviewers with the same words, an added or a split comment: answers or the reviewer's words were lost, or one ID stood twice | Fixed in 1.38.0: matched by ID, then reviewer, then words; unanswered parts stay (test_knowledge_and_submission.py) |
| BH64 | A | Found by: a second letter under a used file name, or `decision.md` beside `decision.txt`, wiped the first answers | Fixed in 1.38.0: the new letter becomes `name-2.md`; each file has its own table (test_knowledge_and_submission.py) |
| BH65 | B | Found by: round 2. Locking it reopened every finished comment of round 1 | Fixed in 1.38.0: compared with the submission that those reviewers read (test_knowledge_and_submission.py) |
| BH66 | B | Found by: closing with text in a LaTeX comment counted as proven; the author's notes in `others/` counted as read by the reviewers | Fixed in 1.38.0: only printed text of the paper counts (test_knowledge_and_submission.py) |
| BH67 | B | Found by: letters with `R^2`, `{`, `\alpha`, `≤`, "$5 … $10" did not compile | Fixed in 1.38.0: escaped (test_knowledge_and_submission.py) |
| BH68 | B | Found by: worktrees. Linking a diff, the scoped edit of a comment and `ref_draft_pdf` used the main folder | Fixed in 1.38.0: they use the worktree (test_knowledge_and_submission.py) |
| BH69 | B | Found by: a PDF with a password gave HTTP 500 | Fixed in 1.38.0: the reason in one line (test_knowledge_and_submission.py) |
| BH70 | B | Found by: "Reviewer #1: This paper…" on one line: all comments went to one reviewer | Fixed in 1.38.0: read as a new reviewer (test_knowledge_and_submission.py) |
| BH71 | B | Found by: `apply_reviewer_revision` said "saved" and dropped rows that match no comment | Fixed in 1.38.0: listed in `not_saved` (test_knowledge_and_submission.py) |
| BH72 | A | Found by: random sequences on `.bib`. Two entries under one key: a delete removed both papers, a rename replaced both or moved `\cite` to the wrong one | Fixed in 1.38.0: only the entry meant is changed (test_knowledge_and_submission.py) |
| BH73 | B | Found by: adding a text with two BibTeX entries saved the first only | Fixed in 1.38.0: refused with the reason (test_knowledge_and_submission.py) |
| BH74 | B | Found by: a key rename missed `\cite {a}`, keys over several lines and options with `]` in braces | Fixed in 1.38.0: found (test_knowledge_and_submission.py) |
| BH75 | A | Found by: a key given to another paper: its PDF was overwritten, or the wrong PDF was shown | Fixed in 1.38.0: the first paper's PDF stays under a key of its own (test_knowledge_and_submission.py) |
| BH76 | B | Found by: a key given to another paper: the old NotebookLM source answered for the new paper | Fixed in 1.38.0: the source is no longer linked to that key (test_knowledge_and_submission.py) |
| BH77 | B | Found by: the pre-submit check missed undefined citations (lines cut at 79 characters) and author names, called figures of `\graphicspath` missing, and passed without a compile | Fixed in 1.38.0: read as TeX writes them; "not checked" without a compile (test_knowledge_and_submission.py) |
| BH78 | B | Found by: all templates. Slides and posters of papers with formulas did not compile | Fixed in 1.38.0: formulas are kept whole, tables and displays left out (test_knowledge_and_submission.py) |
| BH79 | C | Found by: a ZIP with `fig.tex` and `paper.tex` opened the figure as the paper | Fixed in 1.38.0: a standalone figure comes last (test_knowledge_and_submission.py) |
| BH80 | A | Found by: links in a paper. The second sync removed links to folders and broken links: read as deleted on Overleaf | Fixed in 1.38.0: they stay (test_git_and_sync_hunt.py) |
| BH81 | A | Found by: the same. A co-author's edit of a linked file was ignored, then overwritten | Fixed in 1.38.0: reported and never replaced (test_git_and_sync_hunt.py) |
| BH82 | A | Found by: the same. `mirror_pull` wrote through links, also outside the paper | Fixed in 1.38.0: it writes through no link (test_git_and_sync_hunt.py) |
| BH83 | A | Found by: submodules. A pull overwrote work in them; one not checked out here was deleted on Overleaf | Fixed in 1.38.0: left alone (test_git_and_sync_hunt.py) |
| BH84 | A | Found by: a half-done merge. The auto-backup committed the conflict marks and sent them to Overleaf | Fixed in 1.38.0: refused with the reason (test_git_and_sync_hunt.py) |
| BH85 | B | Found by: a file that became a folder, or back: every later sync failed | Fixed in 1.38.0: both ways work (test_git_and_sync_hunt.py) |
| BH86 | A | Found by: linking another Overleaf project while a sync ran: the next sync read files as deleted | Fixed in 1.38.0: the old state is not written any more (test_git_and_sync_hunt.py) |
| BH87 | B | Found by: a merge held the paper's lock while compiling: nobody could save | Fixed in 1.38.0: compiled without the lock (test_git_and_sync_hunt.py) |
| BH88 | B | Found by: worktree routes waited for the lock on the event loop: the page froze | Fixed in 1.38.0: they wait in a thread (test_git_and_sync_hunt.py) |
| BH89 | B | Found by: no save possible where a folder cannot be locked (simulated) | Fixed in 1.38.0: saved without the lock (test_git_and_sync_hunt.py) |
| BH90 | B | Found by: a refused branch switch left the work in the stash | Fixed in 1.38.0: given back (test_git_and_sync_hunt.py) |
| BH91 | B | Found by: the delete dialog said 0 unpushed commits for a branch without upstream | Fixed in 1.38.0: counted (test_git_and_sync_hunt.py) |
| BH92 | B | Found by: a paper whose folder could not be removed lost its locks and settings | Fixed in 1.38.0: kept (test_git_and_sync_hunt.py) |
| BH93 | B | Found by: two `lgit up` at once: `lgit down` could not stop the one that ran | Fixed in 1.38.0: one start at a time (test_git_and_sync_hunt.py) |
| BH94 | C | Found by: `lgit down` ended in a traceback when the server ended by itself | Fixed in 1.38.0: quiet (test_git_and_sync_hunt.py) |
| BH95 | B | Found by: a broken-off update left the server down, a truncated download gave a traceback | Fixed in 1.38.0: the server is back, the reason in one line (test_git_and_sync_hunt.py) |
| BH96 | C | Found by: `lgit bib --proxy` with a bad address: traceback; the whole event log was read each time | Fixed in 1.38.0: the reason in one line; only its end is read (test_git_and_sync_hunt.py) |
| BH97 | B | Found by: one path behind a link made ignored files count as not ignored | Fixed in 1.38.0: asked path by path (test_git_and_sync_hunt.py) |
| BH98 | B | Found by: a folder here became a file, Overleaf edited in it: the paper stayed half merged although the report said otherwise | Fixed in 1.38.0: the merge is undone (test_git_and_sync_hunt.py) |
| BH99 | B | Found by: the resolver could not settle that conflict, and renamed the file to `part~<sha>` | Fixed in 1.38.0: settled, with its own name (test_git_and_sync_hunt.py) |
| BH120 | B | Found by: a worktree commit made during the compile check was merged uncompiled | Fixed in 1.38.0: refused: check and merge again (test_git_and_sync_hunt.py) |
| BH121 | A | Found by: committing after a conflicting Update from main took the conflict marks into main | Fixed in 1.38.0: refused while marks are left (test_git_and_sync_hunt.py) |
| BH122 | A | Found by: worker C of the bug hunt. Deleting a worktree dropped its unmerged commits and unsaved changes for good | Fixed in 1.38.0: its last state is kept in Git under `refs/leafgit/deleted/`, and the terminal says how to bring it back (test_hunt_leftovers.py) |
| BH123 | B | Found by: worker B. A PDF figure with a dot in its name (`{{plot.v1}.pdf}`, `plot.v1`) was not sent to Overleaf | Fixed in 1.38.0 (test_hunt_leftovers.py) |
| BH124 | B | Found by: worker B. Files pulled in with `\input s/a`, `\import` and `\subimport` were left out of outline, word count and checks | Fixed in 1.38.0 (test_hunt_leftovers.py) |
| BH58 | A | Found by: round 5, Web IDE. A compile of the paper just left, or a file opened in it, landed in the next paper or worktree | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH59 | A | Found by: round 5, Web IDE. Fix after lines were added, and a file read again while a save was on its way, replaced newer text | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH125 | A | Found by: round 5, Web IDE. Replace could change something else than what Find listed, or another paper | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH126 | A | Found by: round 5, Web IDE. Revert of a hunk dropped what was being typed | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH127 | A | Found by: round 5, Web IDE. Revert of a hunk could write into another file | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH128 | B | Found by: round 5, Web IDE. An upload followed a file that was moved while the server was slow | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH129 | A | Found by: round 5, Web IDE. A save during a rename or move went to the old path | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH130 | B | Found by: round 5, Web IDE. The file tree lost track of what the author did while the server was slow | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH131 | A | Found by: round 5, Web IDE. An AI edit of selected lines was applied to other lines once text was added above | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH132 | B | Found by: round 5, Web IDE. The mini chat of selected lines lost its selection while the author went on | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH133 | B | Found by: round 5, Web IDE. The answer of the mini chat came under another file | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH134 | B | Found by: round 5, Web IDE. A click in the PDF landed on another word after typing or opening a file | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH135 | B | Found by: round 5, Web IDE. Outline jumps went by the file on disk, not the text on screen | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH136 | C | Found by: round 5, Web IDE. Problem marks and TikZ went by the file on disk, not the text on screen | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH137 | B | Found by: round 5, Web IDE. Links, pictures, downloads and the MCP page used the paper opened last, not the one on screen | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH138 | C | Found by: round 5, Web IDE. The problems panel kept a height that covered a smaller screen | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH139 | C | Found by: round 5, Web IDE. The VS Code tab showed the wrong state while the server was slow or away | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH140 | B | Found by: round 5, chat, terminals and settings. A file attached to a turn in a worktree did not reach the agent there | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH141 | A | Found by: round 5, chat, terminals and settings. An attached HTML or SVG file ran its scripts as LeafGit's own page | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH142 | A | Found by: round 5, chat, terminals and settings. Undo of a turn also took back what the author saved while it ran | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH143 | A | Found by: round 5, chat, terminals and settings. Undo Run took back more than the run | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH144 | A | Found by: round 5, chat, terminals and settings. Direct Mode did not show that main was protected | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH145 | B | Found by: round 5, chat, terminals and settings. A quick prompt replaced the typed text | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH146 | B | Found by: round 5, chat, terminals and settings. Send did not wait for an upload, and the file was left behind | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH147 | B | Found by: round 5, chat, terminals and settings. A popup question showed another state than the chat's | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH148 | C | Found by: round 5, chat, terminals and settings. Retry dropped the skills and files of the message | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH149 | B | Found by: round 5, chat, terminals and settings. Editing a queued message lost text | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH150 | B | Found by: round 5, chat, terminals and settings. Pinned skills were not kept | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH151 | B | Found by: round 5, chat, terminals and settings. Steers pressed one after the other changed order | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH152 | B | Found by: round 5, chat, terminals and settings. Older chats could not be reached; 200 are now listed | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH153 | C | Found by: round 5, chat, terminals and settings. Scrolling, chat titles and Stop did not follow the chat on screen | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH154 | C | Found by: round 5, chat, terminals and settings. Settings, the MCP page and Memory did not say what failed | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH155 | A | Found by: round 5, chat, terminals and settings. A second chat of one visit worked in the first chat's worktree | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH156 | C | Found by: round 5, chat, terminals and settings. A refused change of language or model was not told | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH157 | A | Found by: round 5, chat, terminals and settings. An HTML or SVG file of the paper ran its scripts as LeafGit's own page | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH158 | B | Found by: round 5, chat, terminals and settings. The popup showed the history of another workspace | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH159 | B | Found by: round 5, chat, terminals and settings. An undone change showed as applied again after a reload | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH160 | A | Found by: round 5, Git, merge, sync and projects. A choice made for one conflict settled a later one | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH161 | A | Found by: round 5, Git, merge, sync and projects. An AI proposal for one worktree was written into another | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH162 | B | Found by: round 5, Git, merge, sync and projects. A refused switch opened the Merge Center of another worktree | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH163 | A | Found by: round 5, Git, merge, sync and projects. Settling a conflict dropped the text typed beside it | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH164 | B | Found by: round 5, Git, merge, sync and projects. A reload lost Settle and Abort of a half done update | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH165 | A | Found by: round 5, Git, merge, sync and projects. The editor kept the old text after Update from main | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH166 | B | Found by: round 5, Git, merge, sync and projects. The diff hid deleted lines that begin with two dashes | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH167 | B | Found by: round 5, Git, merge, sync and projects. A worktree that cannot be read showed the changes of another | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH168 | A | Found by: round 5, Git, merge, sync and projects. A file that changed while the others were settled was not asked about | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH169 | C | Found by: round 5, Git, merge, sync and projects. Text typed for a conflict mixed line ends in a file with Windows ones | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH170 | A | Found by: round 5, Git, merge, sync and projects. A refresh of the Git tab ticked again what was unticked, and it was committed | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH171 | A | Found by: round 5, Git, merge, sync and projects. The Git tab committed conflict marks during a half done merge | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH172 | A | Found by: round 5, Git, merge, sync and projects. Text not saved yet was missing from a commit, version, submission, push and merge | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH173 | B | Found by: round 5, Git, merge, sync and projects. A commit message with U+2028 or a form feed emptied the Git page | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH174 | A | Found by: round 5, Git, merge, sync and projects. Going back to a version left the newer text in the editor | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH175 | B | Found by: round 5, Git, merge, sync and projects. A submission whose push failed did not say so | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH176 | C | Found by: round 5, Git, merge, sync and projects. A second press reported an error | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH177 | C | Found by: round 5, Git, merge, sync and projects. Every refused branch switch offered a stash | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH178 | B | Found by: round 5, Git, merge, sync and projects. New files in a new folder showed as clean | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH179 | B | Found by: round 5, Git, merge, sync and projects. A Git that speaks Vietnamese broke Update from main | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH180 | B | Found by: round 5, references, reviews and small screens. A reference key with a slash could not be deleted or read | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH181 | A | Found by: round 5, references, reviews and small screens. A second click deleted the next reference, or added one twice | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH182 | A | Found by: round 5, references, reviews and small screens. Saving an entry overwrote an agent's change | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH183 | A | Found by: round 5, references, reviews and small screens. A lookup, paste or normalize replaced BibTeX being typed | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH184 | B | Found by: round 5, references, reviews and small screens. DOI and arXiv links with a tracking part, angle brackets or `/html/` failed | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH185 | B | Found by: round 5, references, reviews and small screens. `@book(...)` with round brackets was not seen | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH186 | C | Found by: round 5, references, reviews and small screens. The biblatex fields `date` and `journaltitle` were ignored | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH187 | B | Found by: round 5, references, reviews and small screens. A key rename missed `\bibentry` | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH188 | A | Found by: round 5, references, reviews and small screens. A second click deleted the next source or note | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH189 | A | Found by: round 5, references, reviews and small screens. The 51st note dropped the oldest | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH190 | B | Found by: round 5, references, reviews and small screens. A question went to another paper's notebook | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH191 | B | Found by: round 5, references, reviews and small screens. A failed sync said "0 pulled" and emptied the typed source | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH192 | B | Found by: round 5, references, reviews and small screens. Stored answers named old keys | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH193 | A | Found by: round 5, references, reviews and small screens. A NotebookLM pull wrote into a locked `.bib` | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH194 | B | Found by: round 5, references, reviews and small screens. Advisor comments were imported but not shown | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH195 | B | Found by: round 5, references, reviews and small screens. A letter with emoji or Chinese had no PDF and said nothing | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH196 | B | Found by: round 5, references, reviews and small screens. The Reviews tab lost typing, and buttons acted on the wrong review | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH197 | A | Found by: round 5, references, reviews and small screens. Long materials were saved cut, PDFs and an agent's work overwritten, deletes did not ask | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH198 | A | Found by: round 5, references, reviews and small screens. Typed ticket guidance was lost, and a ticket could be approved before it was shown | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH199 | A | Found by: round 5, references, reviews and small screens. Edited slides were overwritten | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH200 | B | Found by: round 5, references, reviews and small screens. Review comments numbered 100 and up were hidden | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH201 | C | Found by: round 5, references, reviews and small screens. Adding a template twice gave a server error | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH202 | C | Found by: round 5, references, reviews and small screens. The language box showed an unsaved choice; references of another tab were not shown | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH203 | B | Found by: round 5, references, reviews and small screens. On a tablet the chat, NotebookLM and Tickets had no room | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH204 | B | Found by: round 5, references, reviews and small screens. On a phone the list of chats was out of reach | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH205 | C | Found by: round 5, references, reviews and small screens. A note the server refused to save or delete said nothing | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH206 | B | Found by: round 5, references, reviews and small screens. Settings showed the links and language of the paper picked before | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH207 | C | Found by: round 5, references, reviews and small screens. Protect main turned off showed as an empty value | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH208 | A | Found by: round 5, references, reviews and small screens. Skill text typed during a slow move or create was lost | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH209 | A | Found by: round 5, references, reviews and small screens. Agree on a review could record a plan that was not on the screen, or drop the chosen way | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH210 | C | Found by: round 5, references, reviews and small screens. A slow letter, pack or slides appeared under the next paper | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH211 | B | Found by: round 5, references, reviews and small screens. After a slow answer the last paper's references, reviews or materials stood under the next paper | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH212 | C | Found by: round 5, references, reviews and small screens. A log lost its Windows line ends; a template without a name said "HTTP 422" | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH213 | B | Found by: round 5, references, reviews and small screens. On a phone the list of papers was cut, the Compile menu lay behind the rail and Fit width did not fit | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH214 | C | Found by: round 5, references, reviews and small screens. A reference deleted in one tab stayed in the other | Fixed in 1.38.0 (test_hunt_papers.py, flow papers_round5) |
| BH220 | C | Found by: round 5, chat, terminals and settings. The colour of Revise was wrong in Settings | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH221 | B | Found by: round 5, chat, terminals and settings. A reload lost a sign-in that was running | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH222 | C | Found by: round 5, chat, terminals and settings. A refused cookie gave no reason | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH223 | C | Found by: round 5, chat, terminals and settings. GitHub sign-out did not say what it did | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH224 | C | Found by: round 5, chat, terminals and settings. A template name was not kept or checked right | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH225 | C | Found by: round 5, chat, terminals and settings. The connection test reported wrongly | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH226 | B | Found by: round 5, chat, terminals and settings. After `lgit up --port` the MCP config to copy named the default port | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH227 | C | Found by: round 5, chat, terminals and settings. Text could not be read in the light theme | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH228 | C | Found by: round 5, chat, terminals and settings. Content overflowed its box | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH229 | C | Found by: round 5, chat, terminals and settings. The terminal's status line could not be read in the light theme | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH240 | A | Found by: round 5, Git, merge, sync and projects. An import that failed because the folder had been filled meanwhile deleted that folder | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH241 | B | Found by: round 5, Git, merge, sync and projects. An import whose name was taken meanwhile ran for ever | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH242 | A | Found by: round 5, Git, merge, sync and projects. A trash record that could not be written brought the project back on a folder that was gone | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH243 | B | Found by: round 5, Git, merge, sync and projects. Of two servers added at once one was lost | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH244 | A | Found by: round 5, Git, merge, sync and projects. Removing a paper dropped the text typed in it | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH245 | C | Found by: round 5, Git, merge, sync and projects. A second press on Import registered the folder twice | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH246 | B | Found by: round 5, Git, merge, sync and projects. The last paper stayed in the editor after it was removed | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH247 | A | Found by: round 5, Git, merge, sync and projects. A delete check that failed let the author delete without its warnings | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH248 | C | Found by: round 5, Git, merge, sync and projects. An import in one tab closed the import window of another | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH249 | B | Found by: round 5, Git, merge, sync and projects. A reload forgot the online steps of New Project not run yet | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH250 | B | Found by: round 5, Git, merge, sync and projects. Resolve conflicts of the setup panel opened the conflicts of the paper on screen | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH251 | B | Found by: round 5, Git, merge, sync and projects. A sync that got no answer or an unreadable one stayed on Running | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH252 | A | Found by: round 5, Git, merge, sync and projects. Text typed while a branch opened was dropped | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH253 | B | Found by: round 5, Git, merge, sync and projects. A branch made from a worktree was not the one on screen | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH254 | A | Found by: round 5, Git, merge, sync and projects. A late answer showed the links of another paper, and Unlock took the paper picked | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH255 | A | Found by: round 5, Git, merge, sync and projects. The note that a file will be deleted became the text of the file | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH256 | B | Found by: round 5, Git, merge, sync and projects. A reload lost the choices in the conflict resolver | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH257 | A | Found by: round 5, Git, merge, sync and projects. A tag name could run code in the page | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH258 | A | Found by: round 5, Git, merge, sync and projects. A tag name could run code in a second place of the page | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH259 | B | Found by: round 5, Git, merge, sync and projects. Two requests for one empty folder undid each other, and neither made the paper | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH260 | A | Found by: round 5, Git, merge, sync and projects. A worktree whose folder is gone showed as open while text went into main | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH261 | C | Found by: round 5, Git, merge, sync and projects. A failed clone showed the end of Git's advice | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH262 | C | Found by: round 5, Git, merge, sync and projects. A second press on Create reported an error | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH263 | B | Found by: round 5, Git, merge, sync and projects. A sign-in of one paper turned to the paper opened since | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH264 | B | Found by: round 5, Git, merge, sync and projects. A terminal for a sign-in turned to the paper opened since | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH265 | B | Found by: round 5, Git, merge, sync and projects. For six minutes every new try said a sign-in was already in progress | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH266 | A | Found by: round 5, Git, merge, sync and projects. Setup replaced a settings file and the permissions in it were gone | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH267 | A | Found by: round 5, Git, merge, sync and projects. Text went into the paper open in the page, and from there to its GitHub | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH268 | C | Found by: round 5, Git, merge, sync and projects. A second press on Push, Pull or a server's Add and Remove reported an error | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH269 | B | Found by: round 5, Git, merge, sync and projects. The npm package did not upgrade its Python packages | Fixed in 1.38.0 (round 5 tests and matrix flows) |
| BH270 | B | Found by: the matrix on the merged tree. While the page still reloaded after one branch or worktree was made, or a version restored, asking for another did nothing and said nothing (from BH176) | Fixed in 1.38.0: the guard is per name (flow sync_hunt) |
| BH271 | B | Found by: the matrix on a busy machine. Outline text typed before the first read had answered was replaced after a tab switch | Fixed in 1.38.0 (flow typed_text_stays) |
| BH272 | C | Found by: the matrix on a busy machine. While the page reloaded after "Merge selected", a press for the parts left did nothing | Fixed in 1.38.0 (flow merge_again_hunt) |
| BH273 | B | Found by: the matrix in CI (a slow machine). A chat list asked for in one paper and answered after a switch chose a chat of the paper left | Fixed in 1.38.0: a late list or chat is dropped (flow two_papers) |
| BH274 | C | Found by: CI on the release pull request and on `main` (flow sync_hunt). An older answer about the Git status put the name of the branch just left back into the header | Fixed after 1.38.0, on `dev`: an older answer is dropped (flow sync_hunt) |
| BH275 | B | Found by: CI on `main` (test_many_writers.py). Where the chat database did not exist yet, processes that opened it at the same moment (server, MCP, CLI) could end with `database is locked`; 133 of 320 openings failed when forced | Fixed after 1.38.0, on `dev`: the switch to write-ahead logging is waited for, 0 of 320 (test_many_writers.py) |
| BH276 | A | Found by: each permission level run on the real Claude Code. At **Accept edits** and **Approve for me** the agent could create and change any file of the computer, not only the paper: the list of allowed tools named `Edit` and `Write` without a folder | Fixed in 1.38.2: editing comes from the mode, or from rules for the folders of the turn (test_agent_stream.py; checked on the real CLI) |
| BH277 | A | Found by: each permission level run on the real agy. In the chat, **Accept edits** (the default) and **Approve for me** ran every command and wrote outside the paper, the same as Full access (`--dangerously-skip-permissions`, added in 1.27.5) | Fixed in 1.38.2: accept-edits mode with rules for the safe commands, for this run only (test_agent_stream.py; checked on the real CLI). The author chose this |
| BH278 | B | Found by: hunting Skills with two tabs on one chat. A skill pinned in one tab did not show in the other, and the next change there wrote its older list back, which removed the pin | Fixed in 1.38.2: tabs of one browser follow each other's pins (flow pinned_skills_two_tabs) |
| BH279 | C | Found by: every tab, settings pane and dialog in light and dark, with a contrast measure. Hard to read: the Help tab that is not chosen and "Only in Local Git" in light, the empty note about touched files in Sessions in both | Fixed in 1.38.2: stronger colours (measured again) |
| BH280 | B | Found by: CI on the 1.38.1 pull request (flow ai_edit), in 1.38.0. Edit with AI closed before the server had answered opened again when the proposal came over the WebSocket, and showed a proposal that was then rejected | Fixed in 1.38.1 (flow ai_edit) |
| BH281 | C | Found by: CI on the 1.38.1 pull request (flow chat), in 1.38.0. A model picked while a chat was being read for the first time was put back to the chat's saved one on screen | Fixed in 1.38.1 (flow chat) |
| BH282 | C | Found by: the UI matrix run on two processor cores (flow of BH253). A file opened right after a change of workspace or branch, while the page was still reloading, was replaced by the file that was open before | Fixed in 1.38.2 (flow of the header) |
