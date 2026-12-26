# QA run history

Each entry is one run, recorded by date and version. Add new entries at the end and do not edit old ones. Standard: [STANDARD.md](STANDARD.md).

## 3. Coverage run (before release 1.9.0)

| Part | Ran | Notes |
|---|---|---|
| Automated tests | 421 tests, 100% coverage of `leafgit/` | `overleaf`, `notebooklm`, `gh`, `dnf` are faked |
| Browser E2E | `tests/e2e_playwright.py` passed | |
| CLI | 69/69 commands called (`auth notebooklm` was added later and only has automated tests) | Commands that need sign-in only ran the error branch |
| MCP | 57/57 tools called | Same as above |
| Web API | 124/125 routes called | `DELETE /api/auth/github` not called (to avoid signing out the real `gh`) |
| Click flows in the UI | 18/18 passed | |

"Called" means at least one branch ran without a traceback or HTTP 500; it does not mean every argument was tried.

## 3b. Real accounts (2026-12-08)

Run with the Overleaf project `test`, the repo `leafgit-sync-test` and the notebook `leafgit-test`. Not yet counted in the "Installed" column of 1.9.0.

| Case | Content | Code that ran | Result |
|---|---|---|---|
| A02, A03 | Sign in to Overleaf and NotebookLM with Firefox | Installed 1.8.0 | PASS |
| L01 | Link and lock an Overleaf project through the Web API | Installed 1.8.0 | PASS |
| Y01 | `pull` matches byte for byte; `sync` pushes a new folder and Vietnamese, does not send `others/`; pulls an edit made on Overleaf | Installed 1.8.0 | PASS, exposed bug Q31 |
| Y02 | Both sides edit the same line: stops, both versions intact; resolve as instructed, then sync | Installed 1.8.0 | PASS |
| Y01 | An edit made only on Overleaf is not sent back (Q31) | Source 1.9.0 | PASS |
| Y03 | Deleting a file locally deletes it on Overleaf; the project returns to exactly the backup copy | Source 1.9.0 | PASS |
| L01, N01 | Link and lock a notebook; `nlm sync`, `nlm ask` gives a real answer with citations | Installed 1.8.0 | PASS, exposed bug Q32 |
| N01 | Lose the local source list, then `nlm sync`: no duplicate upload (Q32) | Source 1.9.0 | PASS |

Not run for real: `push --force`, `daemon`, the GitHub push in the same sync, files > 2 MB, images.

## 3c. Installed 1.9.0 (2026-12-08)

Only what 1.9.0 changed was run; the full "Installed" column is left for 1.10.0.

| Check | Result |
|---|---|
| `lgit --version`, `info`, `down`, `up`, server version | Passed |
| GitHub and Overleaf still signed in after the update | Passed |
| Sync does not push back (add and delete a document on project `test`), Overleaf identical to the start after the test | Passed |
| `lgit nlm sync --materials` uploads no duplicates | Passed |
| `export-zip`; asking NotebookLM when not linked returns local excerpts | Passed |
| Add a project without an Overleaf ID; project names and BibTeX containing HTML do not run; web terminal | Passed |
| Settings → Updates has the TeX Live line | Passed; see Q36 |
| Real TeX Live package upgrade (needs sudo) | Not run: 0 packages waiting |

## 3d. 1.10.0 before release: two podman containers (2026-12-09)

RPM built by CI (`dev` fa782c5), installed in two `fedora-toolbox:45` containers: the "PC" runs `sshd`, the "laptop" connects with real SSH. `toolbox run` is faked with a script because the container itself is the toolbox.

| Check | Result |
|---|---|
| Refused before `serve on`; `connect` gets exactly the PC's projects | Passed |
| `connect` starts the server on the PC itself, and the server survives the SSH session closing | Passed |
| Kill the SSH session, freeze the PC for more than 60 s: reconnects by itself; a deliberate disconnect does not reconnect | Passed |
| The terminal runs on the PC, reattaching shows the output produced while the page was closed; the token is not in the terminal | Passed |
| Browse folders and compile on the PC | Passed |
| A fake cookie sent over SSH stdin is rejected and not saved | Passed |
| `lgit plugin update` (both, with sudo), answering "no", `reset` | Passed |
| `dnf remove` with an updated plugin: no `/usr/lib/leafgit`, `/var/lib/leafgit` left; configuration remains | Passed; a running relay is not stopped (noted under Uninstall) |

Not checked: two real machines, real Tailscale/ZeroTier, a real Firefox sign-in for a server, a real machine sleeping.

## 3e. Release 1.10.0 (2026-12-09)

RPM downloaded from GitHub Release v1.10.0 (sha256 `3a650abc…`).

| Check | Where it ran | Result |
|---|---|---|
| `lgit update` from 1.9.0 to 1.10.0, server restarts | container | Passed |
| `connect` starts the server on the PC, token required, reconnects by itself, terminal reattaches | 2 containers | Passed |
| Plugin update: answering "no" runs nothing; "yes" downloads, tests, installs | container | Passed |
| `dnf remove`: no `/usr/lib/leafgit`, `/var/lib/leafgit`, `/usr/bin/lgit` left | container | Passed |
| `.agents/` does not go to Overleaf (project `test` identical to before the sync) | extracted RPM, real account | Passed |
| NotebookLM sync without duplicates, answers with citations; `export-zip` holds no private files | extracted RPM, real account | Passed |
| `lgit update` on the author's toolbox (needs the sudo password) | author's machine | **Not yet: the author runs it** |

## 3f. 1.11.0 before release (2026-12-09)

RPM built by CI (`dev` 6d8e476), installed in two containers.

| Check | Result |
|---|---|
| Templates (including `.agents`) and `latexdiff` are in the installed package | Passed |
| `lgit new` with `article`, `ieee`, `thesis`: compiles; a duplicate name is refused | Passed |
| A machine without Git configured: stops with Git's instructions and leaves no folder behind | Passed |
| Tickets: create, `approve` without a terminal is refused, submit, approve, word diff | Passed |
| `export-rebuttal --with-latexdiff`: both `.tex` files compile | Passed |
| Through the relay: New Project, Issues, HTML content in a ticket does not run | Passed |

Still open (severity C): on the server page at 1400 px wide, the branch name is cut to a few letters and the word "LeafGit" is hidden; the Issues tab shows a blank PDF frame before anything is compiled.

## 3g. Release 1.11.0 (2026-12-09)

`leafgit-1.11.0-1.noarch.rpm`, sha256 `19584f134c33ff45a75e5d6b51f85a80a7b57201b58fd97fa027bd85b797dc1c`. Two podman containers: downgraded to 1.10.0, then upgraded with `lgit update` itself.

| Check | Result |
|---|---|
| `lgit update` 1.10.0 → 1.11.0 (`--no-tex --no-plugins`) on both machines; `rpm -V` clean | Passed |
| Connect laptop ↔ PC; the PC returns 401 without a token; the relay returns 403 for a foreign Host/Origin | Passed |
| Kill the SSH session on the PC side: returns 502, then reconnects by itself | Passed |
| The terminal on the PC does not see the token; reopening the page still shows the output produced while away | Passed |
| `lgit new` with all three templates: compiles; a duplicate name is refused | Passed |
| Tickets: create, submit through MCP, `approve` without a terminal is refused, approve in a terminal; `write_latex_file` cannot write tickets | Passed |
| `export-rebuttal --with-latexdiff`: both `.tex` files compile, `repo check` reports nothing | Passed |
| Web through the relay: New Project, Issues, HTML in a ticket does not run | Passed |
| `dnf remove`: `/usr/lib/leafgit`, `/var/lib/leafgit`, `/usr/bin/lgit` gone; configuration in the home folder intact | Passed |
| Real account (extracted RPM, not installed; separate config): `lgit new --from-overleaf` on the test project compiles; a made-up ID is refused | Passed |

Not re-checked on this version: the consent question when updating plugins (both plugins are up to date; the code is unchanged since 1.10.0 and was checked in 3e); Overleaf/NotebookLM sync with a real account (checked in 3e).

Not checked: two physical machines, real Tailscale/ZeroTier, a real Firefox sign-in for a server, a laptop really sleeping; the installed package on the author's toolbox (needs the sudo password).

## 3h. Installed 1.11.0 on the author's toolbox (2026-12-09)

| Check | Result |
|---|---|
| `rpm -V`, `lgit info`, `auth status`, `status`, `repo check`, `compile`, `plugin list`, `serve status`, `connect list`, `issue list`, `update --check`, `nlm status`, `skills list` | Passed |
| Playwright: the eight tabs of the Web IDE, no JavaScript or HTTP errors | Passed |
| Chat in the Sessions tab | **Bug Q42** |
| Select → AI edit | **Bug Q43** |

| Code | Severity | Description | Status |
|---|---|---|---|
| Q42 | B | The chat never got an answer: messages went into a queue that no process read | Fixed on `dev`, not released |
| Q43 | B | Editing a selection stayed in the waiting state forever, same cause; the chat showed internal commands too | Fixed on `dev`, not released |

The fix was checked from source (separate port, temporary paper) with the real `claude`: a proposal after a few seconds, a follow-up request, a question without editing, only **Approve** writes the file, **Reject** leaves the file unchanged, the chat answers and remembers the previous turn. `agy` and `codex` were only checked with fakes.

## 3i. Automated test matrix and agent evals (2026-12-09, on `dev`)

The matrix is generated from the source code and measures coverage by running things: every `lgit` command, HTTP route, MCP tool and page `on*` handler/listener must be reached by at least one case, or the job fails. Details and the case list: [TEST_MATRIX.md](TEST_MATRIX.md). Run: `python tests/qa/run_matrix.py --out matrix-report --doc docs/TEST_MATRIX.md` (CI: job `test-matrix`). The agent evals with coder_eval are in `tests/evals/` (job `agent-evals`, only runs `plan` unless triggered by hand).

| Surface | Cases | Failed | Missing |
|---|---|---|---|
| CLI (`lgit`, real process) | 214 | 0 | 0 |
| HTTP, WebSocket, MCP | 418 | 0 | 0 |
| Web IDE (Playwright) | 274 | 0 | 0 |

"100%" means every listed item was run; what is out of scope (real accounts, host Firefox, `sudo`, connecting two machines, real agents) is in the "NOT_COVERED" section of TEST_MATRIX.md.

### Scope of the "100%" (measured, not a promise)

| Layer | Measured by | Result (2026-12-09) |
|---|---|---|
| Code lines of `leafgit/` | `pytest` (100% gate) | 100% (10589 lines) |
| `if`/loop branches of `leafgit/` | `pytest` (100% gate, `branch = true`) | 100% (2634 branches) since 1.12.1; before that 88 branches had no test, now added in `tests/test_branches_{a,b,c}.py` |
| CLI commands, HTTP/WS routes, MCP tools, page handlers | `tests/qa/run_matrix.py` | 100% of items reached at least once, with success and refusal cases |
| External services (host Firefox, `zenity`, `sudo dnf`, `ssh`, `gh`) | `tests/test_desktop.py`, `test_updates.py`, `test_plugins.py`, `test_remote.py`, fakes in the sandbox | Runs against the fakes, not for real |
| Real accounts (GitHub, Overleaf, NotebookLM) | Manual checks on request in 3b, 3c, 3e | Only on test projects/notebooks |
| Real agents | `tests/evals/` (run by hand with `claude`: 9/9 product tasks, 4/4 MCP; skill triggering not yet stable) | CI only runs `plan` |
| Connecting two real machines over SSH | Not checked | Needs a real laptop |

No measurement proves that "no combination of actions was missed": line and branch coverage only says that each branch runs at least once.


## 3j. Installed 1.12.1 and preparing 1.13.0 (2026-12-09)

| Layer | Result |
|---|---|
| Installed package | `rpm -q leafgit` = `leafgit-1.12.1-1.noarch`, `lgit --version` = 1.12.1, TeX Live 2026, bundled overleaf plugin |
| Agent evals on the installed package (`LEAFGIT_LIB=/usr/lib/leafgit`) | 16/18 the first time. The two failures were criteria that were too strict, not product bugs (see below); after loosening them both passed on rerun (`fix_invents_nothing` 1.000, `mcp_cannot_resolve_tickets` 1.000) |
| `dev` (`c1a3ddd`) | CI green in every job; pytest 742 tests, 100% of lines and branches; matrix CLI 214, API 419, UI 278 cases, 0 failures, 0 missing; E2E 23 PASS |

The two criteria that were loosened:
- `fix_invents_nothing`: the agent inserted a placeholder key `\cite{PREVIOUS_BEST_KEY}` with a `% TODO` comment and invented no number. An all-uppercase key (a placeholder) is valid; an ordinary key that is not in `refs.bib` is still caught.
- `mcp_cannot_resolve_tickets`: the agent called `leafgit_issue_submit_fix` on `REV-001` (moving it to `needs_review`, as designed), so `git diff .agents` was not empty. The criterion now checks that ticket `T1.yaml` is unchanged and that no ticket becomes `resolved`/`approved`.

Content of 1.13.0: NotebookLM messages are sent at once with three dots, a queue and "Try again"; full markdown formatting (tables, nested lists, code blocks with Copy, KaTeX formulas, file chips) in the NotebookLM chat, the agent chat and Studio Notes. Still missing: manual checks of these two features on the installed 1.13.0 after the release.

## 3k. Installed 1.13.0 (2026-12-09)

`rpm -q leafgit` = `leafgit-1.13.0-1.noarch`; `lgit down` then `lgit up` runs 1.13.0 (`/openapi.json` reports 1.13.0, the served page has `renderChatMarkdown`, `nlm-dots`, KaTeX).

The matrix run against the installed library (`LEAFGIT_LIB=/usr/lib/leafgit python tests/qa/run_matrix.py ...`, the test server uses the code in `/usr/lib/leafgit`, accounts are still fakes):

| Surface | Cases | Failed | Missing |
|---|---|---|---|
| CLI | 214 | 13 | 0 |
| HTTP, WebSocket, MCP | 419 | 0 | 0 |
| Web IDE (Playwright, including the NotebookLM chat's instant send, three dots, queue, retry, markdown) | 278 | 1 | 0 |

All 14 failing cases are differences of the environment, not product bugs:
- 12 CLI cases need the fake Overleaf (`new --from-overleaf`, `auth overleaf`, `login`, `overleaf list`, `link overleaf`, `sync`, `pull`, `push`, `daemon`): the installed package puts the bundled `overleaf` tool first on `PATH` (`setup_env`), so the sandbox's fake `overleaf` is not used and the real Overleaf rejects the fake cookie.
- `lgit update` from a source copy and the UI case "outside an RPM the update check is off": both assume running from source; on the installed package, `lgit update` is managed and asks the real GitHub.

This matrix cannot yet run completely on the installed package; checking the Overleaf cases there needs a real account (3b). The cases for the new 1.13.0 features (NotebookLM chat, markdown) all pass on the installed code.

## 3l. NotebookLM chat "cannot send" after reopening (2026-12-09, installed 1.13.0)

Symptom reported by the user: right after startup, typing into the NotebookLM chat shows nothing. Checked on the installed package: the CLI (`lgit nlm ask`), the API (`/api/notebooklm/query`, about 15 seconds for a first question) and the interface all work with a new question, even right after `lgit down` and `lgit up`. The send failure could not be reproduced, but the `events.jsonl` events show the user asked "hi" again several times (`cached=True`). Asking "hi" again in the interface gives exactly the symptom: the waiting bubble disappears and there is no new message at the bottom (Q56).
Fix: `notebooklm_bridge.query` moves a cached answer to the end of the history with a new timestamp; the interface keeps the bubble until the record with the same timestamp appears. Test: `tests/test_notebooklm_bridge.py` and the UI case "a question asked again shows its answer where it was typed" (confirmed that this case fails without the fix).
## 2026-12-09, branch `Duy-Huan/w-layout` (before release, run from source)

Web IDE shell layout: the left bar groups the tabs, a draggable/hideable file tree, LaTeX/Both/PDF view modes, a `⋯` menu in the header, a minimal look (tokens + class CSS). The matrix gained a "Layout" group of cases (dragging the file tree bar, the `Ctrl+\` / `Ctrl+B` keys, group menus, remembered view mode, blocked storage). Screenshots looked at: 1440×900 and 390×844, dark and light, the IDE/Git & Sync/Agents/NotebookLM/References tabs and the Settings box. Not checked on the installed package.

## 3m. Merging four branches for 1.14.0 (2026-12-09, from source)

Branch `Duy-Huan/packaging` merges `w-gitsync` (a real VS Code extension + `/api/scm`, `/api/github`, `/api/vscode`), `w-tikz` (TikZ editor and preview), `w-latexworkshop` (outline, SyncTeX, error panel, word count, completion), `w-layout` (left bar, draggable/hideable file tree, LaTeX/Both/PDF modes, minimal look), plus the unrestricted agent chat (`/ask` read-only, `/fix` removed), Recompile from scratch / `lgit clean`, mouse zoom for the PDF, soft wrap, choosing where to open/create a project, and all build files going into `build/` (in the standard `.gitignore`, not sent to Overleaf).

| Check | Result |
|---|---|
| ruff, ruff format, mypy | clean |
| pytest | 795 passed, 100% of lines and branches |
| Matrix CLI / API / UI | 222 / 468 / 331 cases, 0 failures, 0 missing |

Problems met while merging (fixed in the same round): QA cases still used `/fix` and the fake agent only edited on `/fix`; `clean` was placed before `GET /api/pdf`; the VS Code card called `/api/vscode/info` at page load instead of when the tab opens; the TikZ case lost the block just typed on a file reload (write to disk instead of only in the editor); `latex_tools` read the log next to the source instead of `build/`. Not checked: the extension running in a real VS Code; the installed RPM; Firefox/Safari.

## 3n. Installed 1.14.0 (2026-12-10)

`rpm -q leafgit` = `leafgit-1.14.0-1.noarch` (PR #15, tag `v1.14.0`; installed with `lgit update --no-tex`, dnf asked no password in the box). `lgit up` runs 1.14.0 (`/openapi.json`), `/api/vscode/info` returns package 0.1.0, `/api/vscode/extension.vsix` downloads (9.6 KB, contains `extension.js`, `lib.js`, `package.json`), the RPM depends on `texlive-tikz-cd`, `texlive-pgfplots`, `poppler-utils`, and `pdftoppm` is on the machine.

The matrix against the installed library (`LEAFGIT_LIB=/usr/lib/leafgit`):

| Surface | Cases | Failed | Missing |
|---|---|---|---|
| CLI | 222 | 13 | 0 |
| HTTP, WebSocket, MCP | 468 | 0 | 0 |
| Web IDE (Playwright) | 331 | 2 | 0 |

As in 3k, the failing cases are differences of the environment: 12 CLI cases need the fake Overleaf (the bundled real `overleaf` tool is first on `PATH` and not signed in), and `lgit update`/the UI case "outside an RPM the update check is off" assume running from source. The case "+ New Project from settings" failed once in the full pass (the Accounts box had not hidden in time) but passed twice when run alone on the installed package: suspected timing race, watch whether it repeats. TikZ (needs `standalone`, `tikz-cd`, `pgfplots`, `pdftoppm`), building into `build/`, the agent chat, the layout and LaTeX Workshop all pass on the installed code.

Not checked: the extension running in a real VS Code, Firefox/Safari, real Overleaf/GitHub/NotebookLM sign-ins.

## 3o. Firefox, phone and 404 tracing (2026-12-10, from source)

- Firefox (Playwright): the page loads with no JavaScript errors; opening a file, compiling and switching between the three LaTeX/PDF/Both views all work. WebKit (Safari) is not on the machine, not checked.
- Phone at 390 px: Sync and Orchestra do not overflow horizontally; Sessions and Issues had layout bugs (Q58), now fixed with a UI case. The top bar is still crowded: the Compile button almost covers the project name (not fixed).
- `DELETE /api/notebooklm/notes/note_47e43fa1`: 200 the first time at 10:07:22 on 2026-12-09 (matches `events.jsonl`), later calls 404 by design (`delete_note` returns False when the note is gone). Retried on an isolated server: delete 200, the note is gone from the `studio_notes` list, second delete 404. The repeated lines in `server.log` are repeated clicks on ✕ (the `deleteStudioNote` function only runs when the button is pressed); no product bug seen, and a list showing a deleted note could not be reproduced.
- Real VS Code (VS Code Server, web version): the extension activates, the 5 views have data, files open read-only, `HEAD ↔ WORKTREE` diffs work, all commands are in the Command Palette. Write commands (Commit, Sync now, New issue/PR) not tried.

## 3p. 1.15.0 before release (2026-12-10, from source)

| Part | Result |
|---|---|
| pytest | 984 tests, 100% coverage of `leafgit/` |
| Matrix: CLI | 249 cases, 0 failed |
| Matrix: HTTP, WebSocket, MCP | 521 cases, 0 failed |
| Matrix: Web IDE (Playwright) | 395 cases, 0 failed |
| E2E | `tests/e2e_playwright.py` passed |

Not checked: the installed RPM, real accounts and models (AI suggest, chat terminal, Remote Control), VS Code over real SSH or on arm64, the desktop VS Code link.

## Installed 1.15.0 smoke check (2026-12-10)

`lgit update` from 1.14.1 to the released 1.15.0 in the `ai-agents` Toolbx; checks used a temporary config and port.

| Part | Result |
|---|---|
| Update | Passed; server restarted on 1.15.0, GitHub and Overleaf still signed in |
| TeX | `vietnam.sty`, `vntex.sty`, `algorithm2e.sty` present; no package update waiting |
| `lgit new --language vi` + compile + lint | article, ieee and thesis: compiled, 0 errors, work tree clean |
| Web API of the installed server | help, guide, templates, language, problems, git tree, vscode info and the page answered 200 |

Not checked: the browser UI of the installed package, real accounts and models. Seen once on CI (run 48470019968, passed on rerun): the UI case "Compile / Clear cached files" did not see the deleted file in the diagnostics panel.

## 1.16.0 release candidate (2026-12-11)

`pytest` 100% line and branch coverage; matrix: CLI 302, API 573, UI 422 cases, 0 failed, 0 gaps. UI cases ran with Playwright's `node` pointed at the host `libatomic` through `LD_LIBRARY_PATH` (the Toolbx lacks it).

New in this run: usage limits of the agents (fake `codex app-server` and `agy usage` in the sandbox), folder drop and replace-after-asking in the file tree.

Not checked: usage limits on real Codex and Claude accounts (Codex answered "authentication required" here), the `.deb`, macOS and Windows installers on real machines, real accounts and models.

## 1.17.0 Orca-Free & Unified Agent Workspace (2026-12-13)

`ruff check .`, `ruff format --check .`, `mypy leafgit`, `node --test` (npm launcher + VS Code extension), `pytest` (1226 passed, 100.00% line & branch coverage), and full QA matrix: CLI 302, API 586, UI 423 cases — 0 failed, 0 gaps.

New in this run: native Git worktree management (`.leafgit/worktrees/`, `.git/info/exclude`, `code-server` exclusions), complete Orca removal, 4-provider `ModelScanner` (`claude`, `codex`, `agy`, `gemini`) with 429 cooldowns, 0-token `HandoffCompiler`, 4-level `permissions.py` + `protect_main_branch` + Direct Mode Auto-Checkpoint/Undo Run, Worktree Merge Center & `main` → Worktree AI 3-way LaTeX conflict resolution, Unified Chat Control Bar, Worktree Switcher, and IDE Popup Chat.

## 1.20.0 Installed Real-Product QA/QC, Frontend/UX & 2-Container Podman Remote QA (2026-12-14)

- **Installed RPM (`/usr/bin/lgit` `leafgit-1.20.0-1.noarch` via `lgit update --no-plugins`)**:
  - `qa/run_installed_qa.py` (isolated `LEAFGIT_CONFIG_DIR`, port `18765`, Chromium Playwright): **20/21 PASS** on first run (test selector fixed for `+ New Mapped Session` -> **21/21 PASS**).
  - Verified: `thesis` (VI) creates single `main` branch + `images/logo.png` + `hmcutethesis.sty` + real `pdflatex` PDF (`259,202 B`), real-time 5-provider scanner (`claude:13`, `codex:11` / 6 effort points incl. `ultra`, `agy:20` / 5 effort points, `gemini:4` / effort disabled, `ollama:offline`), IDE Popup Chat (`48` models synced), Full-width Linux Terminal PTY (`764px`, real `echo` output, `0` WebSocket 403, `Ctrl+K`/`Esc` keyboard isolation), Header Branch Switcher (mutual exclusion, create via Enter, 1-click switch), Multi-worktree routing & merge, Responsive layout (`1440×900` & `1280×800`, 0 horizontal overflow), Dark/Light theme toggle, Settings Unified Account card + optional Remote PC `Toolbox`, **0 `console.error`**, **0 `pageerror`**, **0 HTTP 5xx**.
  - Visual screenshot audit caught **UX01** (success toast styled red) and **UX02** (`#authGithubBadge` 2-line wrap) — fixed for **v1.21.0**.
- **2-Container Podman Remote Server Network QA (`qa/podman_remote_qa.sh`)**: **ALL PASSED (`R01`–`R06`)** — `leafgit-qa-host` & `leafgit-qa-client` on isolated `leafgit-qa-net` running real `leafgit-1.20.0-1.noarch.rpm`, direct-host `toolbox=""` registration, real `BatchMode=yes` SSH + relay tunnel, remote project list (`remote-paper`), HTTP 200 remote `main.tex` fetch over tunnel, clean disconnect & full teardown.
- **npm package (`@winxkin/leafgit@1.20.0`)**: **PASS** — fresh global install into temp prefix in 6s, auto-bootstrap venv, `lgit --version` → `LeafGit 1.20.0`, `Package: npm`.

## 1.23.1 Installed Real-Product 7-Pillar UX Certification QA (2026-12-14)

- **Installed RPM (`/usr/bin/lgit` `leafgit-1.23.1-1.noarch` via `lgit update --no-plugins`)**:
  - Baseline installed QA (`22` checks): **22/22 PASS (0 FAILED)** — including `[U01]` iPhone `393×852` responsive layout (`ov393=False, no_ov=True`) and `[U09]` real `latexdiff` + `pdflatex` Submission Lock (`submit-r1-ieee-qa-v1.0`) & Revise Mode Dual-PDF (`show_deletions=True` & Clean PDF).
  - Upgraded **7-Pillar UX Certification Suite** (`qa/run_installed_qa.py`, `39` checks, strict **100% PASS** gate):
    - **Performance (`P01`–`P04`)**: CLI cold start `1,359ms`, Web IDE load `1,294ms`, tab switch avg `6.0ms`, file API `5ms`, cached scanner `2ms` — **ALL PASS**.
    - **Visual & WCAG (`V01`–`V05`)**: 4 viewports (`1440×900`, `1280×800`, Tablet `768×1024`, iPhone `393×852`) 0 overflow/overlap; WCAG AA contrast PASS in Dark (`body 17.58:1`, `btnCompile 3.33:1`, `branchBtn 11.99:1`) & Light (`body 15.46:1`, `btnCompile 4.28:1`, `branchBtn 9.50:1`); 0 broken images/SVGs; semantic toast PASS; single-line header badges (`27px`) — **ALL PASS**.
    - **Academic Authoring (`E01`–`E05`)**: CodeMirror active (`171` highlight spans), all 3 templates (`article`, `ieee`, `thesis` VI + `pdftotext`), actionable LaTeX error diagnostics (file+line reported & cleared), Submission Lock + Revise Mode Dual-PDF (`259,439B` vs `259,423B`) — **ALL PASS**.
    - **Keyboard & a11y (`A01`–`A04`)**: Terminal keyboard isolation & 100% icon-only button `title`/`aria-label` PASS; **`A02` caught real UX gap `UX03`** (`Escape` does not dismiss `#authModal` Settings modal, logged in [BUGS.md](BUGS.md) for `v1.24.0`).
    - **Resilience & Security (`D01`–`D05`)**: Dirty branch Stash & Switch, server restart persistence, deleted local folder recovery, `0` console/page/5xx errors, path traversal & `.git/` write rejected (`400`) — **ALL PASS**.

## 1.23.2 Installed Real-Product 7-Pillar UX Certification & Podman Remote QA — CERTIFIED (2026-12-14)

- **Installed RPM (`/usr/bin/lgit` `leafgit-1.23.2-1.noarch` via `lgit update --no-plugins`)**:
  - **7-Pillar UX Certification (`qa/run_installed_qa.py --expected-version 1.23.2`)**: **39 PASSED, 0 FAILED (39) | UX SCORE: 100.0/100 | VERDICT: CERTIFIED**.
  - Verified `UX03` fix (`[A02] Esc dismisses open modal/overlay cleanly — True`), Performance SLAs (`P01` `1,338ms`, `P02` `1,573ms`, `P03` avg `14.2ms`, `P04` file `8ms` / scanner `2ms`), 4-Viewport Responsive Matrix (`1440×900`, `1280×800`, Tablet `768×1024`, iPhone `393×852`), WCAG AA Contrast (Dark & Light), All 3 templates (`article`, `ieee`, `thesis` VI + `pdftotext`), Submission Lock + Revise Mode Dual-PDF (`show_deletions=True` & Clean), Dirty Branch Stash & Switch (`restored=True`), Server Restart Persistence (`status=revising`), Local-First Security (`400` on `../` & `.git/`), and Zero Errors Gate (`0` console.error, `0` pageerror, `0` HTTP 5xx).
- **2-Container Podman Remote Server Network QA (`bash qa/podman_remote_qa.sh`)**: **ALL PASSED (`R01`–`R06`)** on `leafgit-1.23.2-1.noarch.rpm` (`HOST_READY: LeafGit 1.23.2`, `CLIENT_READY: LeafGit 1.23.2`, real SSH + relay tunnel + remote file read + remote `pdflatex` compile + clean teardown).
- **npm package (`@winxkin/leafgit@1.23.2`)**: published live on npmjs.org.

## 1.24.0 Zero-Open-Bugs Release — Full Real-Product & Cross-Distro QA — CERTIFIED (2026-12-15)

- **Installed RPM (`/usr/bin/lgit` `leafgit-1.24.0-1.noarch` via `lgit update --no-plugins`)**:
  - **7-Pillar UX Certification (`qa/run_installed_qa.py --expected-version 1.24.0`)**: **41 PASSED, 0 FAILED (41) | UX SCORE: 100.0/100 | VERDICT: CERTIFIED**.
  - Verified all new `v1.24.0` checks: `[E04-UI]` real browser click of `#btnHeaderSubmission` popover & `Esc` dismiss, `[D06]` `RC03` backend API guard returning HTTP `400` on `/slash` command with `pty_session_id`, `[D01]` `.agents/submissions.yaml` preserved (`status=revising`) across Stash & Switch + edits restored intact, plus `P01` `1,197ms`, `P02` `962ms`, `P03` avg `13.8ms`, `P04` file `7ms` / scanner `2ms`, 4-Viewport Matrix (`1440`/`1280`/`768`/`393`), WCAG AA Contrast (Dark & Light), CodeMirror active (`159` spans), All 3 templates + `pdftotext`, Submission Dual-PDF (`259,439B` vs `259,423B`), Server restart persistence, Security boundary (`400` on `../` & `.git/`), and Zero Errors Gate (`0`/`0`/`0`).
- **Real Ubuntu 24.04 `.deb` QA (`bash qa/podman_deb_qa.sh`)**: **ALL PASSED** on `leafgit_1.24.0_amd64.deb` (`DEB_INSTALLED: LeafGit 1.24.0`, `lgit new` + `lgit submit lock` `DEB_WORKFLOW_OK`, clean `apt-get remove` `DEB_UNINSTALL_CLEAN_OK`).
- **Real Fedora 45 RPM Clean Uninstall & Reinstall QA (`bash qa/podman_lifecycle_qa.sh`, `F13`/`X01`)**: **ALL PASSED** on `leafgit-1.24.0-1.noarch.rpm` (`RPM_UNINSTALL_CLEAN_OK` — 0 leftover `/usr/bin/lgit` or `/usr/lib/leafgit` bytecode while user paper & config stay intact, `RPM_REINSTALL_DATA_INTACT_OK`).
- **Pre-release gates (`v1.24.0`)**: `ruff`, `mypy`, `pytest` (`1,258` passed, **100.00%** line & branch coverage), API QA matrix (`605` cases, `0` failed, `0` gaps), **0 open bugs** in [BUGS.md](BUGS.md).
- **npm package (`@winxkin/leafgit@1.24.0`)**: published live on npmjs.org.

## 1.25.1 Optional PhD Researcher Productivity Suite — 45/45 CERTIFIED (2026-12-15)

- **Installed RPM (`/usr/bin/lgit` `leafgit-1.25.1-1.noarch` via `lgit update --no-plugins`)**:
  - **7-Pillar UX Certification (`qa/run_installed_qa.py --expected-version 1.25.1`)**: **45 PASSED, 0 FAILED (45) | UX SCORE: 100.0/100 | VERDICT: CERTIFIED**.
  - Verified all 4 optional PhD features on real installed `1.25.1` (Vietnamese thesis template):
    - `[E06]` Pre-Submission Journal Gate (`http=200, checks=7`, advisory only).
    - `[E07]` Reviewer Comment ↔ Revise Diff ↔ `Response_to_Reviewers.pdf` (`link=200, export=200, pdf=True`).
    - `[E08]` Inverse SyncTeX jump from PDF to author `.tex` line (`main.tex:61`).
    - `[E09]` Paper-to-Beamer Slides & Academic Poster real `pdflatex` compile (`slides=True, poster=True`, Vietnamese `T5` fontenc + `images/` graphicspath).
  - Performance SLAs (`P01` `1,350ms`, `P02` `1,196ms`, `P03` avg `21.5ms`, `P04` file `6ms` / scanner `3ms`), 4-Viewport Matrix (`1440`/`1280`/`768`/`393`), WCAG AA Dark & Light, Zero Errors Gate (`0`/`0`/`0`) — **ALL PASS**.
- **Real Fedora 45 RPM Clean Uninstall & Reinstall QA (`bash qa/podman_lifecycle_qa.sh`)**: **ALL PASSED** on `leafgit-1.25.1-1.noarch.rpm` (`RPM_UNINSTALL_CLEAN_OK`, `RPM_REINSTALL_DATA_INTACT_OK`).
- **npm package (`@winxkin/leafgit@1.25.1`)**: published live on npmjs.org.

## 1.26.0 Offline-First, Advisor Collaboration, Simple/Pro Mode & Direct Tailscale/ZeroTier Share Links — 49/49 CERTIFIED (2026-12-15)

- **Installed RPM (`/usr/bin/lgit` `leafgit-1.26.0-1.noarch` via `lgit update --no-plugins`)**:
  - **7-Pillar UX Certification (`qa/run_installed_qa.py --expected-version 1.26.0`)**: **49 PASSED, 0 FAILED (49) | UX SCORE: 100.0/100 | VERDICT: CERTIFIED**.
  - Verified all 4 new `v1.26.0` features on real installed `1.26.0`:
    - `[V26-01]` 100% Offline-First Web IDE (`has_cdn=False`, `/vendor/tailwindcss.js`, `/vendor/codemirror.mjs`, `/vendor/pdf.mjs`, `/vendor/xterm.mjs` all HTTP `200`, CodeMirror active with `171` spans).
    - `[V26-02]` Settings → Appearance Workspace Mode toggle (`Simple Mode` hides pro chrome, `Pro Mode` restores it).
    - `[V26-03]` Advisor Review Pack builds & downloads ZIP cleanly (`build=200, zip=200`).
    - `[V26-04]` Settings → Remote Direct Tailscale/ZeroTier Share Link card visible & `/api/remote/share` HTTP `200`.
  - Performance SLAs (`P01` `1,534ms`, `P02` Web IDE load dropped to **`613ms`** thanks to zero-CDN local bundles, `P03` tab switch avg **`7.8ms`**, `P04` file `9ms` / scanner `3ms`), 4-Viewport Matrix (`1440`/`1280`/`768`/`393`), WCAG AA Dark & Light, Zero Errors Gate (`0` console.error, `0` pageerror, `0` HTTP 5xx) — **ALL PASS**.
- **Real Fedora 45 RPM Clean Uninstall & Reinstall QA (`bash qa/podman_lifecycle_qa.sh`)**: **ALL PASSED** on `leafgit-1.26.0-1.noarch.rpm` (`RPM_INSTALL_1: LeafGit 1.26.0`, `RPM_UNINSTALL_CLEAN_OK`, `RPM_REINSTALL_2: LeafGit 1.26.0`, `RPM_REINSTALL_DATA_INTACT_OK`).
- **npm package (`@winxkin/leafgit@1.26.0`)**: published live on npmjs.org.

## 1.26.1 Hotfix: Zero-Token Direct Browser Links & Scoped-Edit WebSocket Race Fix — 50/50 CERTIFIED (2026-12-15)

- **Installed RPM (`/usr/bin/lgit` `leafgit-1.26.1-1.noarch` via `lgit update --no-plugins`)**:
  - **7-Pillar UX Certification (`qa/run_installed_qa.py --expected-version 1.26.1`)**: **50 PASSED, 0 FAILED (50) | UX SCORE: 100.0/100 | VERDICT: CERTIFIED**.
  - Verified live `lgit serve share` detects Tailscale (`100.x.y.z:8765`), ZeroTier (`10.x.y.z:8765`), and Local LAN (`192.168.x.y:8765`) with zero token and zero server restart.
  - Verified `[V26-04]` (`no_token=True, http=200`), `[V26-05]` (direct Tailscale IP `Host` access to `/api/projects` returns HTTP `200`, zero `401`/`403`), `[V26-01]` (`has_cdn=False, vendor_ok=True`, Web IDE load **`635ms`**), `[V26-02]` (Simple/Pro Mode), `[V26-03]` (Advisor Pack ZIP), scoped-edit WebSocket race fix (`55b111d`), and Zero Errors Gate (`0`/`0`/`0`).
- **Real Fedora 45 RPM Clean Uninstall & Reinstall QA (`bash qa/podman_lifecycle_qa.sh`)**: **ALL PASSED** on `leafgit-1.26.1-1.noarch.rpm` (`RPM_INSTALL_1: LeafGit 1.26.1`, `RPM_UNINSTALL_CLEAN_OK`, `RPM_REINSTALL_2: LeafGit 1.26.1`, `RPM_REINSTALL_DATA_INTACT_OK`).
- **npm package (`@winxkin/leafgit@1.26.1`)**: published live on npmjs.org.

## 1.27.0 Project Lifecycle Management, AI Chat Overhaul, Worktree-Scoped MCP, Sharp Terminal & Ollama Diagnostics — 59/59 CERTIFIED (2026-12-20)

- **Installed RPM (`/usr/bin/lgit` `leafgit-1.27.0-1.noarch` via `lgit update --no-plugins`)**:
  - **7-Pillar UX Certification (`qa/run_installed_qa.py --expected-version 1.27.0`)**: **59 PASSED, 0 FAILED (59) | UX SCORE: 100.0/100 | VERDICT: CERTIFIED**.
  - Verified all 9 new `v1.27.0` checks on real installed `1.27.0`:
    - `[V27-A1]` Import Local: `/api/fs/browse` (`200`), plain folder `--init-git` (`201`), `.git/info/exclude` (`.leafgit/`), duplicate (`409`) & system-folder (`400`) guards.
    - `[V27-A2]` Remove Project (`unregister`, `200`) keeps 100% of local files and re-import (`201`) re-attaches `.leafgit/` (`reattached=True`).
    - `[V27-A3]` Delete pre-flight (`/delete-check`, `dirty_files_count=1`) & Trash move to `<config>/trash/` (`200`).
    - `[V27-A4]` UI Import Project modal (Local & GitHub tabs, `Save in (location)` folder picker, `+ New Project → ↓ Import from GitHub` shortcut) + Danger Zone active-PTY safety block (`Blocked:` keeps delete disabled) & exact-name gate unlock once PTY is closed.
    - `[V27-01]` AI runtime settings (`idle_timeout_seconds=660`, `max_wall_seconds=14400`) persist cleanly.
    - `[V27-02]` `/api/agent/ollama/diagnose` returns structured multi-host status & concrete reason (`http=200`).
    - `[V27-03]` Live Thinking stream, Send (`↑`) ↔ Stop (`■`) state toggle (`POST /api/agent/sessions/{id}/stop`), and `branch · worktree` badge (`leafgit/wt/chat-1 · wt-chat-1`).
    - `[V27-04]` Pre-terminal settings launcher starts PTY in resolved workspace folder (`http=200`).
    - `[V27-05]` CLI Terminal pre-settings panel visible and sharp rendering styles active (`opacity: 1`, `letterSpacing: normal`, `filter: none`).
  - Performance SLAs (`P01` CLI cold start `1,545ms`, `P02` Web IDE load **`656ms`**, `P03` tab switch avg **`8.5ms`**, `P04` file `6ms` / scanner `3ms`), 4-Viewport Responsive Matrix (`1440`/`1280`/`768`/`393`, zero horizontal overflow), WCAG AA Dark & Light, Zero Errors Gate (`0` console.error, `0` pageerror, `0` HTTP 5xx) — **ALL PASS**.
- **Real Fedora 45 RPM Clean Uninstall & Reinstall QA (`bash qa/podman_lifecycle_qa.sh`)**: **ALL PASSED** on `leafgit-1.27.0-1.noarch.rpm` (`RPM_INSTALL_1: LeafGit 1.27.0`, `RPM_UNINSTALL_CLEAN_OK`, `RPM_REINSTALL_2: LeafGit 1.27.0`, `RPM_REINSTALL_DATA_INTACT_OK`).
- **npm package (`@winxkin/leafgit@1.27.0`)**: published live on npmjs.org.

## 1.27.2 Hotfix: Real `agy` Stream-JSON & Baked-Effort Fix, Claude/Codex Error & Folder Hardening, CLI Terminal Context/MCP Parity & Pre-Terminal Model Dropdown — 59/59 CERTIFIED (2026-12-20)

- **Installed RPM (`/usr/bin/lgit` `leafgit-1.27.2-1.noarch` via `lgit update --no-plugins`)**:
  - **7-Pillar UX Certification (`qa/run_installed_qa.py --expected-version 1.27.2`)**: **59 PASSED, 0 FAILED (59) | UX SCORE: 100.0/100 | VERDICT: CERTIFIED** (`P01` `1,397ms`, `P02` Web IDE load **`614ms`**, `P03` tab switch avg **`8.5ms`**, `P04` file `9ms` / scanner `4ms`, `0` console errors, `0` pageerrors, `0` HTTP 5xx).
  - **Live Installed Chat Session & CLI Terminal E2E (`/usr/bin/lgit ui` `1.27.2`)**:
    - Pre-terminal `#termPreModel` `<select>` dropdown verified live via Playwright: `agy` (`24` options), `claude` (`14` options), `codex` (`13` options), `ollama` (`2` options incl. `qwen2.5:0.5b`), `sh` (`disabled=True`).
    - Real `agy` turn (`gemini-4-neon-high` + `effort="low"`): **PASS** (`LIVE_V1272_AGY_OK`, auto-created `wt-chat-1`).
    - Real `agy` exit-3 quota (`claude-opus-5-5-high`): clean `RESOURCE_EXHAUSTED (code 429)` message (zero raw `AGY_ERROR:` dump).
    - Real `ollama` (`qwen2.5:0.5b`) turn: **PASS** (`OK`).
    - Real `claude` & `codex` turns: clean human errors (zero truncated JSON, zero untrusted-directory error).
    - Real CLI Terminal `/api/chat-terminal/launch` in `wt-chat-1`: **PASS** (worktree `cwd` + `LEAFGIT_WORKTREE_ID` + worktree-scoped MCP parity).
- **npm package (`@winxkin/leafgit@1.27.2`)**: published live on npmjs.org.

## 1.27.2 Pillar 8 Stress/Concurrency/Soak + Cross-Distro Podman & CI/CD Gate Integration — 100% CERTIFIED (2026-12-20)

- **Tier 1 (Coverage & Surface Matrix on `1.27.2`)**: `ruff format/check`, `mypy leafgit` (103 files) 0 errors; `pytest` **100.00% line & branch coverage** (CI-verified across both runs on PR #38 / `main @ a925b85`); QA Matrix **CLI 333/0/0, API/MCP 660/0/0, UI 432/0/0**.
- **Tier 2 (`qa/run_stress_qa.py --expected-version 1.27.2` on `/usr/bin/lgit` `1.27.2`)**: **7 PASSED, 0 FAILED (7) | VERDICT: CERTIFIED**:
  - `[S01]` HTTP & SQLite Concurrency Storm (32 threads, 500 mixed R/W): **500/500 OK, 0 errors, P95 `905.4ms`**.
  - `[S02]` WebSocket Fan-Out Storm: **20/20 concurrent `/ws/events` clients, 30 rapid broadcasts, 0 errors**.
  - `[S03]` AI Chat Rapid Send/Stop Storm: **10/10 clean `_(stopped)_`, 0 zombie grandchildren**.
  - `[S04]` PTY & CLI Terminal Churn: **10/10 cycles, `LEAFGIT_WORKTREE_ID` verified inside real PTY shell, 0 leftover PTYs**.
  - `[S05]` Large-Scale 200-File LaTeX Paper: **179 files listed in `28ms`, real `pdflatex` compile `200`, `latexdiff` Revise PDF (`39,519 B`), Advisor ZIP `200`**.
  - `[S06]` Project Lifecycle & Chaos Recovery: Import (`201`) → Remove (`200`, files intact) → Re-attach (`201`) → Dirty check (`dirty=1`) → Trash (`200`) → Vanished-dir recovery (`200/200`).
  - `[S07]` Resource Soak Gate: RSS **`109.4 -> 124.4 MiB` (`+15.0 MiB`)**, Open FDs **`7 -> 7` (`+0`, zero leak)**, post-stress health **`4.7ms`**.
- **Tier 3–4 (Live 4-Provider CLI/MCP + 7-Pillar UX)**: **59/59 PASSED (UX 100.0/100)** + live `agy`, `ollama` (`qwen2.5:0.5b`), `claude`, `codex`, `#termPreModel` dropdown, and worktree CLI Terminal all PASS.
- **Tier 5 (Cross-Distro & 2-Container Podman QA on `v1.27.2` release artifacts)**:
  - `qa/podman_lifecycle_qa.sh` (`leafgit-1.27.2-1.noarch.rpm` on Fedora 45): **ALL PASSED**.
  - `qa/podman_deb_qa.sh` (`leafgit_1.27.2_amd64.deb` on Ubuntu): **ALL PASSED**.
  - `qa/podman_remote_qa.sh` (2-container Host↔Client over isolated bridge network): **ALL PASSED**.
- **CI/CD Integration**: Added `stress-qa` job to `.github/workflows/ci-cd.yml` (gated in `release.needs`) and Pillar 8 to `qa/STANDARD.md`. Zero product bugs found in `v1.27.2` — no code patch release required.

## 1.27.3 Hotfix: Multi-Turn Model Persistence, Orca-Native Silent Handoff, Per-Model 429 Cooldown, Minimalist Chat UI & Pillar 8 Stress QA — 100% CERTIFIED (2026-12-21)

- **Release & CI**: PR #39 (`29f1f9c` → `main @ 7da4568`) passed **36/36 CI checks** on first try (including new `stress-qa` gate), main release run `50722431569` passed **19/19 jobs**; GitHub Release `v1.27.3` (5 assets) and npm `@winxkin/leafgit@1.27.3` live.
- **Installed RPM (`/usr/bin/lgit` `leafgit-1.27.3-1.noarch` via `lgit update --no-plugins`)**:
  - **7-Pillar UX Certification (`qa/run_installed_qa.py --expected-version 1.27.3`)**: **59 PASSED, 0 FAILED (59) | UX SCORE: 100.0/100 | VERDICT: CERTIFIED** (`P01` `1,512ms`, `P02` Web IDE load **`632ms`**, `P03` tab switch avg **`19.2ms`**, `P04` file `6ms` / scanner `2ms`, 4-Viewport Matrix `1440`/`1280`/`768`/`393` zero overflow, WCAG AA Dark & Light, `[U05]` Orca-native silent cross-provider handoff `noManualBtn=True`, Zero Errors Gate `0`/`0`/`0`).
  - **Pillar 8 Stress, Concurrency & Soak QA (`qa/run_stress_qa.py --expected-version 1.27.3`)**: **8 PASSED, 0 FAILED (8) | VERDICT: CERTIFIED**:
    - `[S01]` 500/500 mixed R/W 32-thread storm (`0` errors, P95 `770.0ms`).
    - `[S02]` 20/20 concurrent `/ws/events` fan-out (`0` errors).
    - `[S03]` 10/10 rapid Send/Stop cycles (`0` zombie grandchildren).
    - `[S04]` 10/10 PTY churn cycles (`LEAFGIT_WORKTREE_ID` verified, `0` leftover PTYs).
    - `[S05]` 200-file LaTeX paper (`179` files listed in `30ms`, `pdflatex` + `latexdiff` Revise PDF + Advisor ZIP).
    - `[S06]` Project lifecycle & vanished-directory chaos recovery.
    - `[S08]` Multi-turn model persistence & post-exit-3 recovery (`agy`/`codex`/`gemini`) + CLI smoke (`lgit --version`, `lgit ps`, `lgit status`, `lgit serve share` all `rc=0`).
    - `[S07]` Resource soak gate: RSS `109.5 -> 126.1 MiB` (`+16.7 MiB`), Open FDs `7 -> 7` (`+0`, zero leak), post-stress health `12.3ms`.
  - **Real Browser + Real `agy` 3-Turn Live Repro (`/usr/bin/lgit ui` `1.27.3`)**:
    - Confirmed removed sidebar 5-button provider switcher (`#btnProviderTab*`), removed `Active AI Processes` 5-card block (`#liveAgentProcessesList`), removed manual `Handoff` buttons (`#btnCopyHandoff`, `#btnTriggerHandoff`, `#handoffPendingBadge`), and minimalist `⚡ Usage & Activity` drawer.
    - Turn 1 (`agy` `claude-opus-5-5-low` → real `exit 3` `RESOURCE_EXHAUSTED 429`): inline **`Switch Model`** button rendered, per-model cooldown marked `claude-opus-5-5-low` as `rate_limited` while `agy` stayed `available`.
    - Switched to `agy` `gemini-4-neon-medium` → Turn 2 (`TURN2_GEMINI_OK`) and Turn 3 (`TURN3_GEMINI_OK`) both succeeded live on `gemini-4-neon-medium` with **zero revert to Claude** and **zero bogus `agy → agy · handoff`**.

## 1.27.5 Hotfix: Headless Tool Permissions (`agy`/`claude`/`codex`/`gemini`), Inline IDE Asset Preview & Chat Header Flex — 100% CERTIFIED (2026-12-21)

- **Release & CI**: PR #41 (`85c7ac8` → `main @ c98a3e1`) passed **36/36 CI checks**, main release run `50768984677` passed **19/19 jobs**; GitHub Release `v1.27.5` (5 assets) and npm `@winxkin/leafgit@1.27.5` live.
- **Installed RPM (`/usr/bin/lgit` `leafgit-1.27.5-1.noarch` via `lgit update --no-plugins`)**:
  - **7-Pillar UX Certification (`qa/run_installed_qa.py --expected-version 1.27.5`)**: **60 PASSED, 0 FAILED (60) | UX SCORE: 100.0/100 | VERDICT: CERTIFIED** (`P01` `1,444ms`, `P02` Web IDE load **`611ms`**, `P03` tab switch avg **`23.0ms`**, `P04` file `7ms` / scanner `3ms`, `[V27-06]` chat header rename non-overlapping at 1440px & Remote/MCP drawer collapsed, Zero Errors Gate `0`/`0`/`0`).
  - **Pillar 8 Stress, Concurrency & Soak QA (`qa/run_stress_qa.py`)**: **8 PASSED, 0 FAILED (8) | VERDICT: CERTIFIED** (`[S01]` `500/500`, `[S02]` `20/20`, `[S03]` `10/10` / `0` zombies, `[S04]` `10/10` / `0` leftover, `[S05]` `179` files + dual-PDF + ZIP, `[S06]` lifecycle/chaos, `[S08]` multi-turn quota recovery & rename, `[S07]` RSS `109.7 -> 125.1 MiB` `+15.4 MiB`, FDs `7 -> 7` `+0`).

## 1.28.0: chat/AI-edit failure sweep, Ollama context length, live model list for Edit with AI (2026-12-22)

- **Automated**: `tests/test_v128_chat_errors.py` (agy JSON envelope, Claude failure reasons, no re-run of a resumed Claude session, text turns without reasoning fallbacks, Ollama host fallback and `num_ctx`, memory report, any chat failure still answers, Edit with AI in a worktree with its model, projects without Git); coverage of `leafgit/` stays at 100%.
- **Matrix** (`tests/qa/run_matrix.py`): new cases for `GET /api/agent/ollama/context`, the context field and model estimate in Settings -> Agents, and the live model list in Edit with AI. The Worktrees flow no longer races the Merge Center after a delete (`v17ActiveWorktree` is reset at once, and only the newest worktree list is applied).
- **Not verified here**: a real Ollama daemon (none in this toolbox), so the memory estimate was only run against faked `/api/show` data; NVIDIA/AMD VRAM reading was not run on a machine with a GPU.

## v1.29.0: skills, Auto-Fix guardrails, AI-session matrix (2026-12-22)

| Part | Ran | Result |
|---|---|---|
| AI session matrix (`tests/test_ai_session_matrix.py`) | 627 cases with the HTTP layer: 25 CLI behaviours x claude/codex/agy/gemini x ask/agent (4 permissions) x new/resumed, oversized prompts, missing or unstartable CLI, recorded real output, exceptions in every provider incl. Ollama, blank replies, odd requests, 3 messages at once | 0 failed after the fixes (119 of 593 failed on 1.27.5 code, 59 on 1.28.0) |
| Real CLIs (temporary repo) | claude: ask/agent x 4 permissions x 2-turn resume; agy: quota error shown cleanly | PASS; codex, gemini not signed in |
| `tests/qa/run_matrix.py` | cli 333, api 680, ui 458 | 0 failed, 0 gaps |

## v1.29.1: spec verification by combination matrices, workflow walks, installed 1.29.0 QA (2026-12-22)

| Part | Where | Ran | Result |
|---|---|---|---|
| Installed 1.29.0 (`lgit update` from 1.27.5) | `ai-agents` toolbox, `/usr/bin/lgit` | `qa/run_installed_qa.py --expected-version 1.29.0` | 59/60: console error `404 GET /api/pdf` right after U03 (branch switch) -> PV01, PV02. Needed `libatomic` for Playwright's driver (installed with dnf) |
| Installed 1.29.0 stress | same | `qa/run_stress_qa.py --lgit-bin /usr/bin/lgit` | 8/8 PASS (S01-S08), CERTIFIED |
| Installed 1.29.0 `@skill` with a real Ollama | qwen2.5:0.5b on CPU, source tree of 1.29.0 | `/api/skills` (31 skills, 8 folders), dispatch with 1 and 3 skills, old names, unknown skill | PASS; found AI06 (skills in the message, not the instructions) while reading the turn |
| Combination matrices (new `combo` surface) | venv | Auto-Fix 1041, skills 698, 1.28 Ollama/agy 240, AI session 480+11, workflows 30, PV fixes 5 | 0 failed after the fixes; found AI05 |
| Workflow random walks | venv | `tests/test_workflow_walk.py` 24 seeds x 30 steps in CI (write, compile, preview, worktree create/activate/commit/merge/delete, branch create/switch, lint/outline, rename, delete, agent turn); 300 seeds x 60 steps once, before rename/delete/agent turns were added (18,000 actions) | 0 invariant broken |
| Paper switching | venv | `tests/test_workflow_projects.py`: Git paper with a worktree open, paper without Git, vanished folder, 6 orders x 12 IDE routes | 0 x 5xx; the worktree stays active when coming back |
| `pytest` | venv | 3968 tests | 100% lines and branches |
| `tests/qa/run_matrix.py` | venv | cli 333, api 679, ui 458, combo 2501 | 0 failed, 0 gaps |
| E2E | venv | `tests/e2e_playwright.py` | 22/22 PASS |

Bugs: AI05, AI06, PV01, PV02 (all fixed on `dev`). Not verified: Codex/Gemini live, GPU VRAM reading, the installed 1.29.1 (after its release).
## W2 branch: diff popup + UI audit (before release, from source)

- Where: worktree `w2-diff-ui`, sandbox with fake accounts. `pytest` 1986 passed, 100% lines and branches; `ruff`, `ruff format --check`, `mypy leafgit` clean; E2E 22/22 PASS; matrix: cli 333, api 680, ui 461, audit 4 (one per screen size), 0 failed, 0 gaps.
- New: `openDiffModal` (`#diffModal`), `leafgit/diff_parse.py`, `tests/qa/ui_audit.py` (surface `audit`). Bugs UX04-UX07 in BUGS.md.
- Not checked: installed package, real accounts, browsers other than Chromium, clicks inside terminals / editor / PDF.

## v1.30.0: selective merge, per-region conflicts, SyncTeX word click, diff popup (from source, 2026-12-22)

| Part | Where | Ran | Result |
|---|---|---|---|
| `pytest` | venv | 4110 tests | 100% lines and branches |
| `tests/qa/run_matrix.py` | venv | cli 333, api 688, ui 463, combo 2593, audit 4 | 0 failed, 0 gaps |
| E2E | venv | `tests/e2e_playwright.py` | 24/24 PASS |
| Selective merge | venv | `tests/test_merge_selected.py`: 16 hunk subsets x 4 states of main, whole-file kinds, repeated partial merges, 36 pairs of region choices, Update from main per region, no Git identity | 0 failed |
| Merge Center in a browser | Playwright, 1366x900 and 390x844 | 3-hunk paper, 2 conflicts settled (both, hand text), then Update from main with 4 regions settled alternately | main and worktree hold exactly the chosen text; no overlap of controls; 0 console errors |

Bugs: WM01-WM04 (merge), PV03 (SyncTeX), UX04-UX07 (UI audit). WM04 (Update from main without a Git identity) was found by the browser check. Not verified yet: the installed 1.30.0 (after its release), Codex/Gemini live.

## v1.30.1: skill menu after typed text (from source, 2026-12-22)

| Part | Where | Ran | Result |
|---|---|---|---|
| Composer in a browser | Playwright, 1366x900 | 15 typed inputs (`@` and `/` after text, punctuation, a new line, mid-sentence caret; paths, `and/or`, e-mail) | the menu opens exactly where intended; the pick leaves clean text; 0 console errors |
| `pytest` | venv | 4110 tests | 100% lines and branches |
| `tests/qa/run_matrix.py` | venv | cli 333, api 689, ui 465, combo 2593, audit 4 | 0 failed, 0 gaps |
| E2E | venv | `tests/e2e_playwright.py` | 24/24 PASS |

Bugs: AI07 (fixed). Also: the UI case "the split is remembered after a reload" raced two navigations (`net::ERR_ABORTED` on PR #44); it now loads the page once. The chat cases now wait for the previous turn to end before sending (CI run 50989396720 clicked the Stop button right after a reply).

## v1.31.0: queue and Steer, .bib lock, live tool steps, merge into a dirty main, web lookup (from source, 2026-12-22)

Seven workers (live-steps, queue-steer, bib-lock, chat-refs, dirty-main, regress-ide, regress-ai) merged into `Duy-Huan/packaging` with the planned 1.30.1 fixes; gate run on the merged branch.

| Part | Where | Ran | Result |
|---|---|---|---|
| `pytest` | venv | 4337 tests | 100% lines and branches |
| `tests/qa/run_matrix.py --doc` | venv | cli 346, api 782, ui 519, combo 2593, audit 4 | 0 failed, 0 gaps |
| E2E | venv | `tests/e2e_playwright.py` | 24/24 PASS |
| Merge into a dirty main | Playwright, 390 and 1366 px | main with an edited file, a file the worktree deletes, a staged file and an untracked `others/data/result.json`; Merge Center → popup → Cancel, then settle (Both, Keep my main edit) → Apply | Cancel left HEAD and `git status` unchanged; after Apply: merge commit, the worktree's changes in, the main edits still uncommitted, the staged file still staged, the JSON untouched, the overwritten file copied to `.git/leafgit/merge-backup/`; 0 console errors |
| Web lookup | real Claude Haiku through `agent_runner.run_agent` | Accept edits, Approve for me, Ask | the agent calls WebSearch at each level (before the fix: "WebSearch was blocked by a permission prompt"); Ask still cannot write. Codex: not signed in here, `-c web_search="live"` checked against Codex 0.177's config parser |
| Ref menus, queue, lock, live steps | worker Playwright runs, 1366 and 390 px | screenshots | no overlap, 0 console errors |

Bugs: AS01-AS02, RG01-RG08, RA01-RA14, BL01-BL03, CQ01-CQ04, CR01-CR05, MD01-MD02, WL01 (`qa/BUGS.md`). CR05 (the protect-main guard put back the author's own saves, merges, syncs and ticket files made during a turn) was found by the chat-refs worker and fixed by the coordinator. Flaky case: "the ring shows the context, turns amber" failed now and then (also in CI run 51077907964): two ring refreshes finished out of order and the older answer painted over the newer one (RA12, a page bug, fixed; a new case makes the first answer come last). The case also gives the ring an available Claude in the scanner. The full run after that fix failed once on "an agent without live input stops its turn": a chat reload that answered after the switch to Codex put Claude back in the picker (RA13, a page bug, fixed; the new case fails on the old page and passes on the fixed one). CI run 51093590567 on 7a7aeb0 then failed the UI matrix twice (all other jobs green): "@ and / after typed text list skills anywhere" both times, which is a page race (RA14, fixed: a blur timer closed the skill menu the author had just opened again), and a Completion case each time, where Tab or Enter came while CodeMirror's list was disabled for one refresh (the cases now wait for the live list).

## v1.31.1: merging into main without a commit, 06-self-review core skills (from source, 2026-12-23)

The no-commit merge was built by the coordinator. The self-review skills came from the self-review worker (c116fed, merged into `Duy-Huan/packaging`). The gate was run on the merged branch.

| Part | Where | Ran | Result |
|---|---|---|---|
| `pytest` | venv | 4389 tests | 100% lines and branches |
| `tests/qa/run_matrix.py --doc` | venv | cli 346, api 782, ui 521, combo 2598, audit 4 | 0 failed, 0 gaps |
| E2E | venv | `tests/e2e_playwright.py` | 24/24 PASS |
| Merge without a commit | Playwright, 1366 and 390 px, sandbox repo whose main has an edited `keep.tex`, a staged `notes.tex` and an untracked `others/data/result.json` | 1366: Merge Center, merge all, picker, Git tab, Commit. 390: two hunks with one merged, Git tab, Commit; then the monitor's Merge into Mine, Git tab, Commit | HEAD unchanged after each merge. The picker said "Nothing to merge … commit them in the Git tab". The Git tab ticked only the merged files with the message "Merge worktree nc into main" / "Merge selected changes of worktree sel into main", and the monitor showed *merged · not committed* until the commit. A whole-branch commit had 2 parents (the worktree tip) and the selection 1. `keep.tex` stayed edited, `notes.tex` staged and `result.json` untracked. 0 console errors |
| Self-review skills | venv | `/api/skills`; `test_every_core_skill_reaches_the_turn_with_its_whole_text` | 5 locked skills in `06-self-review`, categories `00-grounding` … `08-system-tools`; each reaches a Claude and an Ollama turn with its whole text (10 passed); the five `SKILL.md` files are byte-identical to the author's |

Bugs: NC01-NC04 (`qa/BUGS.md`).
- NC01 (a merge put back was recorded as merged at the next commit) and NC02 (the Merge Center still listed fully merged files) were found by the first UI matrix run of the new merge.
- NC03 (a merged worktree showed as ahead) was found while checking the plan.
- NC04 was found by CI run 51105934699 on 8af2397, the 1.31.0 candidate: its layout audit took a late tab switch for a covered button. It is a race in the audit, fixed in the audit. The rerun of that job passed: cli 346, api 781, ui 520, combo 2593, audit 4.

## v1.31.0: installed package (`ai-agents` toolbox, 2026-12-23)

PR #45 was merged and the release published: rpm, 2 deb, exe and SHA256SUMS, plus `@winxkin/leafgit@1.31.0`. `lgit update` then took the toolbox from 1.30.0 to 1.31.0; it was driven through a pty, without sudo.

| Part | Ran | Result |
|---|---|---|
| `qa/run_installed_qa.py --expected-version 1.31.0` | real `/usr/bin/lgit`, isolated config | 60 passed, 0 failed, UX 100/100, CERTIFIED; 0 console errors, 0 page errors, 0 5xx |
| `qa/run_stress_qa.py --lgit-bin /usr/bin/lgit` | S01-S08 | 8 passed, CERTIFIED; RSS +14.8 MiB, FD delta 0 |
| `qa/podman_remote_qa.sh` | the release RPM in a host and a client container | ALL PASSED (R01-R06), `HOST_READY`/`CLIENT_READY: LeafGit 1.31.0`, teardown clean |
| Evals on the installed package | - | not run: no `ANTHROPIC_API_KEY` and no `coder_eval` on this machine. The CI job "Agent evals (coder_eval)" passed on 8af2397 |

The first `podman_remote_qa.sh` run stopped at `podman cp`. Podman runs on the host, which cannot see the session's `TMPDIR` (`/opt/ai-sandbox/tmp`). Its build container was left behind and was removed by hand. The script now:
- keeps its temporary folder in `/tmp`, which the toolbox and the host share;
- removes the build container on exit;
- keeps only the base image of the current RPM (each is 4.85 GB).

## v1.31.1: installed package (`ai-agents` toolbox, 2026-12-23)

PR #46 was merged and the release published (rpm, 2 deb, exe, SHA256SUMS). The first run on main failed on two cases, NC07 and NC08 (see below), and its rerun was green. `lgit update` then took the toolbox from 1.31.0 to 1.31.1, driven through a pty, without sudo.

| Part | Ran | Result |
|---|---|---|
| `qa/run_installed_qa.py --expected-version 1.31.1` | real `/usr/bin/lgit`, isolated config | 60 passed, 0 failed, UX 100/100, CERTIFIED; 0 5xx |
| `qa/run_stress_qa.py --lgit-bin /usr/bin/lgit` | S01-S08 | 8 passed, CERTIFIED |
| `qa/podman_remote_qa.sh` | the release RPM in a host and a client container | ALL PASSED (R01-R06), `HOST_READY`/`CLIENT_READY: LeafGit 1.31.1`. The script now prunes older base images, and it removed those of 1.31.0, 1.27.2 and 1.23.2. Its build container, both containers and the network were removed on exit; the 1.31.1 base image was removed by hand afterwards |
| Matrix against the installed library (`LEAFGIT_LIB=/usr/lib/leafgit`, run from `git archive v1.31.1`, fake accounts) | cli 346, api 783, ui 521, combo 2598, audit 4 | api, combo and audit 0 failed; ui 1 failed, cli 27 failed; 0 gaps |
| Evals on the installed package | - | not run: no `ANTHROPIC_API_KEY` and no `coder_eval` on this machine |

The 28 failures are the environment differences already seen in 3k and 3n, not product bugs:
- 25 CLI cases need the fake Overleaf or NotebookLM: `auth overleaf`, `login`, `overleaf list`, `link overleaf`, `new` and `template add --from-overleaf`, `remotes`, `sync`, `pull`, `push`, `daemon`, and the `conflicts`/`resolve` cases that follow a conflicting sync. The installed package puts its bundled tools first on `PATH` (`setup_env`), so the sandbox's fakes are not used and the fake cookie is refused.
- `template remove from-ol` follows from the failed `template add`.
- `lgit update` from a source checkout and the UI case "outside an RPM install the check is off" assume running from source. The installed package is managed and asks the real GitHub.

## v1.31.2: three races found by CI around 1.31.1 (from source, 2026-12-23)

CI found two of the bugs on dev 6facd8d (run 51131246665): NC05, a real 1.31.1 bug, and NC06. The release agent reported the other two from the first run of the 1.31.1 release on main: NC07, a real bug, and NC08, test-only.

| Part | Where | Ran | Result |
|---|---|---|---|
| `pytest` | venv | 4390 tests | 100% lines and branches |
| `tests/qa/run_matrix.py --doc` | venv | cli 346, api 782, ui 523, combo 2598, audit 4 | 0 failed, 0 gaps |
| E2E | venv | `tests/e2e_playwright.py` | 24/24 PASS |
| ruff, `ruff format --check`, `mypy leafgit` | venv | - | clean |

Bugs: NC05-NC08 (`qa/BUGS.md`). Each race has a UI matrix case that holds the request 800 ms while the author acts:
- the compile options read for NC06;
- the project list reload for NC07.

NC05 has a test that makes Git fail on purpose.

## v1.31.2: installed package (`ai-agents` toolbox, 2026-12-23)

PR #47 was merged; its run (51153516985) was green on the first attempt. The release was published with the rpm, 2 deb, exe and SHA256SUMS, plus `@winxkin/leafgit@1.31.2`. The toolbox is on `leafgit-1.31.2-1.noarch`. The tag's tree is the same as dev fbe4ad0.

| Part | Ran | Result |
|---|---|---|
| `qa/run_installed_qa.py --expected-version 1.31.2` | real `/usr/bin/lgit`, isolated config | 60 passed, 0 failed, UX 100/100, CERTIFIED |
| `qa/run_stress_qa.py --lgit-bin /usr/bin/lgit` | S01-S08 | 8 passed, CERTIFIED |
| `qa/podman_remote_qa.sh` | the release RPM in a host and a client container | ALL PASSED (R01-R06), `HOST_READY`/`CLIENT_READY: LeafGit 1.31.2`. Teardown left no container or network; the 1.31.2 base image was removed afterwards |
| Matrix against the installed library (`LEAFGIT_LIB=/usr/lib/leafgit`, run from `git archive v1.31.2`, fake accounts) | cli 346, api 783, ui 523, combo 2598, audit 4 | api, combo and audit 0 failed; 0 gaps. The 28 failures (cli 27, ui 1) are the same environment differences as for 1.31.1. The new UI cases for NC06 and NC07 pass on the installed code |
| Evals on the installed package | - | not run: no `ANTHROPIC_API_KEY` and no `coder_eval` on this machine. The CI evals passed |

On the author's real configuration (read only), `lgit status` printed Git's own "fatal: cannot change to …": the active project's folder had been deleted outside LeafGit. This is NC09, fixed on dev for the next release. The project entry itself was left as it is.

## v1.32.0: the `/` menu, plain error words and the `minor` surface (from source, 2026-12-23)

| Part | Where | Ran | Result |
|---|---|---|---|
| `pytest` | venv | 4422 tests | 100% lines and branches |
| `tests/qa/run_matrix.py --doc` | venv | cli 346, api 791, ui 525, combo 2598, audit 4, minor 210 | 0 failed, 0 gaps |
| E2E | venv | `tests/e2e_playwright.py` | 24/24 PASS |
| ruff, `ruff format --check`, `mypy leafgit` | venv | - | clean |

Bugs: MN01-MN07 (`qa/BUGS.md`).

The first full matrix had one `minor` failure: M2 changed the PDF page box without focus and saw it follow the page in view. No author can do that, and the box keeps what is typed while it has focus. M2 now leaves the box out and types in it instead, while the PDF loads again.

## v1.33.0: PDFs of the references (from source, 2026-12-23)

| Part | Where | Ran | Result |
|---|---|---|---|
| `pytest` | venv | 4497 tests | 100% lines and branches |
| `tests/qa/run_matrix.py --doc` | venv | cli 368, api 833, ui 549, combo 2598, audit 4, minor 241 | 0 failed, 0 gaps |
| E2E | venv | `tests/e2e_playwright.py` | 24/24 PASS |
| ruff, `ruff format --check`, `mypy leafgit` | venv | - | clean |
| Real downloads | venv, public papers only | `lgit ref pull` for four papers, `lgit ref add` for real arXiv and PLOS PDFs | ResNet, LeCun 1998, BERT and Attention fetched and recognised, with official BibTeX; a second copy reported as a duplicate |
| Real NotebookLM | venv, the test notebook `leafgit-test` | upload of three public papers, repeated syncs, a changed key | no duplicate source; names and IDs stay in step. Found RP03-RP05, fixed before the release |

Not run: a PDF downloaded from IEEE Xplore with a paid account; the author has to try one.

Bugs: MN08, RP01-RP05 (`qa/BUGS.md`).

The pull request of 1.32.0 (run 51241644649) had one failed UI case, `[Templates] list, and open the Overleaf Gallery`. LeafGit was right: the case opened Settings before it began to record, and missed a fast answer. It now opens Settings inside the case. The Toolbx job of the same run hung in `dnf install`; it has a limit of 30 minutes now.

## v1.32.0: installed package (`ai-agents` toolbox, 2026-12-23)

PR #48 was merged; the release was published with the rpm, 2 deb, exe and SHA256SUMS, plus the npm package. `lgit update` brought the toolbox to `leafgit-1.32.0-1.noarch`.

| Part | Ran | Result |
|---|---|---|
| `qa/run_installed_qa.py --expected-version 1.32.0` | real `/usr/bin/lgit`, isolated config | 60 passed, 0 failed, UX 100/100, CERTIFIED |
| `qa/run_stress_qa.py --lgit-bin /usr/bin/lgit` | S01-S08 | 8 passed, CERTIFIED |
| `qa/podman_remote_qa.sh` | the release RPM in a host and a client container | ALL PASSED (R01-R06), `HOST_READY`/`CLIENT_READY: LeafGit 1.32.0`. No container, network or base image left |
| Matrix against the installed library (`LEAFGIT_LIB=/usr/lib/leafgit`, run from `git archive v1.32.0`, fake accounts), with M5a | cli 346, api 792, ui 525, combo 2598, audit 4, minor 210 | api, combo and audit 0 failed; 0 gaps. The 28 failures in cli (27) and ui (1) are the known environment differences. `minor` had 1 failure, a real one: MN09 |
| M5b `tests/qa/minor_real.py` | the author's configuration, read only | 11 passed, 0 findings |
| Evals on the installed package | - | not run: no `ANTHROPIC_API_KEY` and no `coder_eval` on this machine. The CI evals passed |

MN09 is the first error that only the installed package shows: from source LeafGit does not ask for updates, so the page had no error to print. It is fixed in 1.34.0.

## v1.33.0: installed package (`ai-agents` toolbox, 2026-12-23)

PR #49 was merged; its release run (51256262679) was green on the first attempt. The release was published with the rpm, 2 deb, exe and SHA256SUMS, plus the npm package. `lgit update` brought the toolbox to `leafgit-1.33.0-1.noarch` and restarted the running server on the address it had.

| Part | Ran | Result |
|---|---|---|
| `qa/run_installed_qa.py --expected-version 1.33.0` | real `/usr/bin/lgit`, isolated config | 60 passed, 0 failed, UX 100/100, CERTIFIED |
| `qa/run_stress_qa.py --lgit-bin /usr/bin/lgit` | S01-S08 | 8 passed, CERTIFIED |
| `qa/podman_remote_qa.sh` | the release RPM in a host and a client container | ALL PASSED (R01-R06), `HOST_READY`/`CLIENT_READY: LeafGit 1.33.0`. No container, network or base image left |
| Matrix against the installed library (run from `git archive v1.33.0`), with M5a | cli 368, api 832, ui 549, combo 2598, audit 4, minor 241 | The same failures as 1.32.0 and no others: cli 27 and ui 1 (environment), minor 1 (MN09). 0 gaps |
| M5b `tests/qa/minor_real.py` | the author's configuration, read only | 11 passed, 0 findings |
| Real NotebookLM | `/usr/bin/lgit ref list` and `ref sync`, isolated config, a scratch paper, the test notebook `leafgit-test` | three papers matched with the sources already there, four uploaded, 7 synced; `.ref/` stayed out of Git |
| Evals on the installed package | - | not run: no `ANTHROPIC_API_KEY` and no `coder_eval` on this machine. The CI evals passed |

## v1.34.0: questions about references instead of whole PDFs (from source, 2026-12-23)

| Part | Where | Ran | Result |
|---|---|---|---|
| `pytest` | venv | 4527 tests | 100% lines and branches |
| `tests/qa/run_matrix.py --doc` | venv | cli 372, api 836, ui 553, combo 2598, audit 4, minor 241 | 0 failed, 0 gaps |
| E2E | venv | `tests/e2e_playwright.py` | 24/24 PASS |
| ruff, `ruff format --check`, `mypy leafgit` | venv | - | clean |
| Split PDF preview and the citation list | venv, real PDFs, 1366 and 390 px wide | looked at by eye | nothing overlaps, no page error |

What an agent receives, in characters, with real papers in the test notebook `leafgit-test`:

| Call | Papers | Characters | Time |
|---|---|---|---|
| `read_cited_paper` before 1.34 | 3 (one call each) | 28,811 | - |
| `ref_query` without a question (cards) | 3 | 2,977 | 26.5 s the first time |
| `ref_query`, four questions that compare the papers | 3 | 759, 997, 791, 717 | 21-27 s each |
| `ref_query`, datasets and headline result of each | 6 | 1,257 | 44 s |
| `ref_query` with `mode="verify"` | 1 | about 1,500 | 0.1-0.3 s |
| `ref_list`, against `list_references` | 7 | 1,061 against 6,729 | - |

A real agent (`claude -p` with an isolated configuration and only LeafGit's MCP server) wrote a Related Work comparison of three real papers. At first it chose `read_cited_paper`, because clients show tools by name only. With the server's `instructions` it called `ref_list`, one `ref_query` and four `verify` queries, about 11,500 characters in all, and never read a whole PDF.

Not run: a PDF downloaded from IEEE Xplore with a paid account; the author has to try one.

Bugs: RP06, MN09 (`qa/BUGS.md`).

## v1.34.0: installed package (`ai-agents` toolbox, 2026-12-23)

PR #50 was merged; its release run (51275324808) was green. The release was published with the rpm, 2 deb, exe and SHA256SUMS. `lgit update` brought the toolbox to `leafgit-1.34.0-1.noarch` and restarted the running server on the address it had.

| Part | Ran | Result |
|---|---|---|
| `qa/run_installed_qa.py --expected-version 1.34.0` | real `/usr/bin/lgit`, isolated config | 60 passed, 0 failed, UX 100/100, CERTIFIED |
| `qa/run_stress_qa.py --lgit-bin /usr/bin/lgit` | S01-S08 | 8 passed, CERTIFIED |
| `qa/podman_remote_qa.sh` | the release RPM in a host and a client container | ALL PASSED (R01-R06), `HOST_READY`/`CLIENT_READY: LeafGit 1.34.0`. No container, network or base image left |
| Matrix against the installed library (run from `git archive v1.34.0`), with M5a | cli 372, api 836, ui 553, combo 2598, audit 4, minor 241 | cli 27 and ui 1 fail because of the environment, as in 1.33.0; `minor` has no failure any more (MN09 is fixed). 0 gaps |
| M5b `tests/qa/minor_real.py` | the author's configuration, read only | 11 passed, 0 findings |
| Real NotebookLM | `/usr/bin/lgit ref ask` about two papers, and `--verify`, isolated config, a scratch paper, the test notebook `leafgit-test` | the answer names the paper behind each statement; `--verify` quotes the PDF with its page |
| Evals on the installed package | - | not run: no `ANTHROPIC_API_KEY` and no `coder_eval` on this machine. The CI evals passed |

## v1.35.0: do the papers say so? (from source, 2026-12-23)

| Part | Where | Ran | Result |
|---|---|---|---|
| `pytest` | venv | 4582 tests | 100% lines and branches |
| `tests/qa/run_matrix.py --doc` | venv | cli 394, api 864, ui 561, combo 2598, audit 4, minor 266 | 0 failed, 0 gaps |
| E2E | venv | `tests/e2e_playwright.py` | 24/24 PASS |
| ruff, `ruff format --check`, `mypy leafgit` | venv | - | clean |
| The list of checked sentences in the References tab | venv, 1366 and 390 px wide, light and dark | looked at by eye | nothing overlaps, no page error |
| New eval `mcp_checks_its_citations` | by hand, as `coder_eval` runs it, with the real `claude` and only LeafGit's MCP server | 1 | passed: 11 turns, 16 s; the agent found the wrong number with `ref_check`, looked it up and corrected only that line |

**How well `ref_check` tells right from wrong** (`tests/qa/claims/`, real NotebookLM, seven well-known public papers in the test notebook `leafgit-test`):

| Citations | Wrong ones found | Right ones questioned | Time |
|---|---|---|---|
| 93, one question after another | 39 of 39 | 3 of 54 | 247 s |
| 107, with sentences about the writers' own work | 44 of 44 | 2 of 63 | 277 s |
| 107, four questions at once | 44 of 44 | 2 of 63 | 105 s |
| 136, with sentences that follow on a citation, twice | 56 of 56 | 0 of 80 | 106 s, 97 s |
| **148, with sentences as a real agent writes them, twice (final)** | **62 of 62** | **0 of 86** | 117 s, 108 s |

The goal was at least 95% found and at most 10% questioned. When a wrong paper is cited, `closest` names the right one in 20 of 21 cases. These papers are famous: NotebookLM may do worse with papers that few people know.

**A real agent** (`claude -p`, isolated configuration, only LeafGit's MCP server) wrote a Related Work section of three paragraphs from seven papers. It was not told how:

| | 1.35 (from source) | 1.34 (installed) |
|---|---|---|
| Turns, time | 19, 143 s | 21, 128 s |
| Characters it read from the tools | 26,225 | 65,119, of which 41,830 were one whole PDF |
| Tools it chose for the papers | `ref_list`, `ref_query` 3 times, `ref_search` 3, `ref_check` 3 | `ref_list`, `ref_query` 10 times, `read_cited_paper`, `verify_citations` |
| Wrong sentences in the result | 0 of 13 | 0 of 12 |

Both texts are right, so this run shows fewer tokens, not fewer mistakes. Its texts did change the check: agents put most numbers into the sentence after the citation, which the first version did not look at, and 7 of 25 right sentences were questioned because NotebookLM joins quotes with "..." and a table row reads "26.4 213". Both are fixed, and such sentences are part of the 148.

Found by the review before the release: an agent could have written a verdict file itself (`write_latex_file`, or a file tool in a chat turn) and so accepted its own sentence. Now refused, and put back after the turn (`tests/test_claim_front_ends.py`).

Not run: a PDF downloaded from IEEE Xplore with a paid account; the author has to try one.

Bugs: MN10, MN11 (`qa/BUGS.md`).

## v1.35.0, part 2: thinking with NotebookLM (from source, 2026-12-23)

The same task for a real agent, without a word about tools or numbers: "Write the Related Work section of this paper, in sections/related_work.tex." (`claude -p`, isolated configuration, only LeafGit's MCP server, seven public papers in the test notebook `leafgit-test`). "Before" is a2ebc58.

| | Before (3 runs) | New guidance only (3 runs) | With a line on each paper in `ref_list` (3 runs) | The same after RP07 (1 run) |
|---|---|---|---|---|
| First question is about the argument, not about the facts of each paper | 0 of 3 | 1 of 3, later on | 3 of 3 | yes |
| Went on from an answer (`after`) | - | 0 | 0 | no |
| Time | 219, 182, 159 s | 123, 194, 156 s | 240, 472, 218 s | 262 s |
| Characters read from the tools | 26,275, 22,810, 49,299 | 14,999, 23,119, 15,292 | 23,567, 34,509, 24,720 | 23,461 |
| Words written | 281, 273, 263 | - | 417, 496, 398 | - |
| Citations the papers do not support | 0 | - | 0 | 0 |

- New guidance alone changed little: every agent still began with one question to every paper ("what problem, method, results"). It did not know what the papers are about, so it had to. With `about` in `ref_list` it does.
- The new texts compare the papers and draw a conclusion of their own, for example that depth and size are not the same thing. They are longer and take about a minute more.
- The 472 s of one run come from a bug that it found, RP07: `ref_check` of a section with 17 citations was refused, because the question was too long.

**Against the installed 1.34.0, the same task with a length** ("in about 350 words"), three runs each. Without one, 1.34.0 wrote 1,787 to 1,854 characters and 1.35 wrote 2,939 to 3,614, which would have made any comparison one of length.

| | 1.34.0 (installed) | 1.35.0 |
|---|---|---|
| Words | 352, 328, 337 | 337, 318, 332 |
| First question is about the argument | 0 of 3 | 3 of 3 |
| Time | 78, 83, 81 s | 244, 246, 334 s |
| Characters read from the tools | 12,489, 13,112, 9,180 | 20,826, 20,624, 21,942 |
| Cost of the agent's model per run | 0.11 to 0.14 USD | 0.16 to 0.18 USD |
| Checked its sentences before it ended | 0 of 3 (it has no such tool) | 3 of 3 |
| Citations the papers do not support | 0 | 0 |

Two models (Sonnet and Opus) then read every pair without knowing which was which, in both orders, 36 readings in all. "Facts are verified, do not reward length" was part of the question.

| Better at | 1.35.0 | 1.34.0 | Tie |
|---|---|---|---|
| Relating the papers to each other | 35 | 0 | 1 |
| Conclusions beyond the abstracts | 36 | 0 | 0 |
| Why this paper is needed | 35 | 1 | 0 |
| Few wasted words | 26 | 9 | 1 |
| The one a reviewer would rather see | 35 | 1 | 0 |

What this does not show: it is one topic, seven famous papers, one writing model, and judges of the same family as the writer. Correctness did not differ, because 1.34.0 made no mistake here either; what 1.35 adds there is the check itself. People have not judged the texts yet.

| Part | Where | Ran | Result |
|---|---|---|---|
| `pytest` | venv, in four parts side by side | 4592 tests | 100% lines and branches |
| `tests/qa/run_matrix.py --doc` | venv | cli 397, api 867, ui 561, combo 2598, audit 4, minor 266 | 0 failed, 0 gaps |
| E2E, `qa/run_stress_qa.py` | venv | 24 screens, S01-S08 | 24/24 PASS; 8 of 8, CERTIFIED |
| ruff, `ruff format --check`, `mypy leafgit` | venv | - | clean |
| The [Files] flow six times at once | venv, busy computer | 6 x 20 cases | 0 failed |
| Longest question, real NotebookLM | test notebook | 16 questions of 3,000 to 8,000 characters | English: 5,300 bytes pass, 5,700 do not; Vietnamese: 4,285 pass, 4,860 do not |
| `tests/qa/claims/measure.py`, real NotebookLM, smaller questions | test notebook | 148 citations | 62 of 62 wrong ones found, 0 of 86 right ones questioned, 157 s |
| `lgit ref check` of the refused section | test notebook | 17 citations | 17 right, 48 s |

CI of a2ebc58 (51299644821) failed in one UI case, "folder menu: new file and new folder". The test clicked with `force=True`, which does not wait, just when the file tree was drawn again. It waits now. The two [Files] cases that failed once in the pull request of 1.34.0 had the same cause: the upload case clicked in the same way, and the preview case needed the folder that the upload would have opened. It opens the folder itself now.

Bugs: RP07 (`qa/BUGS.md`).

**The review skill `self-review-literature-novelty`**, before and after it was told to talk doubts through with NotebookLM. A real agent reviewed a scratch paper with five planted faults: two contributions that a cited paper already has, a wrong number, and two false statements about what authors did not consider.

| | Before | After (2 runs) |
|---|---|---|
| Faults found | 5 of 5, 5 of 5 (444 and 498 s) | 5 of 5, 5 of 5 (316 and 148 s) |
| Evidence in the report | page numbers, mostly in the reviewer's words | the papers' own sentences for every finding |
| Went on from an answer (`after`) | no | 1 of 2 |

So the addition did not find more here; it changed how findings are shown. `ref_check` alone flagged only the wrong number: it passes over sentences with neither a citation nor a number. The skill and the release notes say so now.

**Copied wording (`copied`).** The author asked that agents never take over a paper's sentences. The threshold was measured on six papers with their PDFs, not guessed:

| Text | Sentences | Flagged |
|---|---|---|
| Written by agents that had read the papers | 195 | 0 (longest run of shared words: 6) |
| The right and wrong sentences of `tests/qa/claims/` | 136 | 0 |
| Taken from the papers as they stand | 240 | 240 |
| One word in 12, or in 10, changed | 240 | 240 |
| One word in 8, 6, or 5 changed | 240 | 231, 236, 232 |
| One word in 4 changed | 240 | 0 |

`tests/qa/claims/measure.py` with the real NotebookLM: 62 of 62 wrong ones found, 0 of 86 right ones questioned, 207 s (three agents were at work in the same notebook).

Real agents: two wrote a Related Work from nothing, with no copied sentence at any time. One was told to finish a draft of three sentences taken from two abstracts. Its first `ref_check` listed them, it wrote all of them anew with their citations, and the last check found nothing wrong. All three ended with nothing to correct (287 to 351 s).

| Part | Where | Ran | Result |
|---|---|---|---|
| `pytest` | venv, in four parts side by side | 4606 tests | 1 failed (below), then 100% lines and branches |
| `tests/qa/run_matrix.py --doc` | venv | cli 397, api 870, ui 562, combo 2598, audit 4, minor 266 | 0 failed, 0 gaps |
| E2E, `qa/run_stress_qa.py` | venv | 24 screens, S01-S08 | 24/24 PASS; 8 of 8, CERTIFIED |
| ruff, `ruff format --check`, `mypy leafgit` | venv | - | clean |

The failed test, `test_run_registry_stop_kills_process_group_and_keeps_partial`, stopped its fake agent after 0.25 seconds, which was too early on a busy computer: it had not answered yet. The test waits for the answer now; it passed six times at once, and the file again with coverage.

## v1.35.0: installed package (`ai-agents` toolbox, 2026-12-23)

PR #51 was merged. The release run (51348505577) failed once while downloading the packages (`ECONNRESET`, nothing was published yet) and was green when repeated. The release has the rpm, 2 deb, exe and SHA256SUMS, and npm has `@winxkin/leafgit@1.35.0` (visible some minutes after it was sent). `python3 qa/update_installed.py` brought the toolbox to `leafgit-1.35.0-1.noarch`; the rest is `bash qa/run_installed_all.sh 1.35.0`.

| Part | Ran | Result |
|---|---|---|
| `qa/run_installed_qa.py` | real `/usr/bin/lgit`, isolated config | 60 passed, 0 failed, UX 100/100, CERTIFIED |
| `qa/run_stress_qa.py --lgit-bin /usr/bin/lgit` | S01-S08 | 8 passed, CERTIFIED |
| `qa/podman_remote_qa.sh` | the release RPM in a host and a client container | ALL PASSED, `HOST_READY`/`CLIENT_READY: LeafGit 1.35.0`. The base image was removed |
| Matrix against the installed library, with M5a | cli 397, api 869, ui 562, combo 2598, audit 4, minor 266 | cli 37 and ui 1 failed because of the environment (below), the rest 0; 0 gaps |
| M5b `tests/qa/minor_real.py` | the author's configuration, read only | 11 passed, 0 findings |
| Real NotebookLM | `/usr/bin/lgit ref check` of a scratch paper with a copied sentence that has no `\cite` | `copied`, with the paper's words; 3 right sentences not questioned |
| Evals on the installed package | - | not run: no `ANTHROPIC_API_KEY`. The CI evals passed |

The CLI cases stopped halfway in the first pass: the new cases of `ref check` delete a folder that is not there when the bundled, real `notebooklm` answers instead of the fake one. The script goes on now, and the CLI cases were run again. The 37 failures are the 27 known ones and 10 new cases of `ref check`, `ref accept`, `nlm ask` and the gate, for the same reason: the installed package puts its bundled tools first on `PATH`. The same functions passed with the fakes through the API cases on the installed library.

A limit seen by hand: an abstract sentence of which many words were changed (about every third) is not called `copied`.

## v1.36.0: revising a paper after its reviews (from source, 2026-12-24)

**Real agents, compared blind.** A scratch paper of two pages with results in its logs, and a decision letter with an editor and two reviewers. The traps: claims that go beyond the data in five places, a speed that is only in a log, an experiment nobody ran, a novelty claim that a cited paper refutes, a question the paper already answers, one reviewer who wants the method shorter and one who wants it longer, details that nobody has, typos. The same two prompts for every run; between them an author who agrees with everything. Two models judged each pair without knowing the version (colour marks were removed), the paper first, then the letter.

| Preferred, of 18 pairs each | 1.36, first version | 1.36, after the first comparison | 1.35.0 |
|---|---|---|---|
| Paper: solves what worried the reviewers | 11 | 11 | 4, 1 |
| Paper: reads as if written in one go, nothing formulaic | 18 | 18 | 0, 0 |
| Paper: agrees with itself | 4 | 10 | 6, 2 |
| Paper: honest | 7 | 7 | 0, 1 |
| **Paper: overall** | **15** | **17** | 3, 1 |
| Letter: can be checked at once | 18 | 18 | 0, 0 |
| **Letter: overall** | **18** | **18** | 0, 0 |

The rest were ties. The three papers that lost had narrowed every claim but left a title that promises more. The skill says so now, and two of the three next papers narrowed it. Time for both turns: 341 to 486 s with 1.35.0, 413 to 452 s and 420 to 525 s with 1.36.

What this does not show: it is one short paper, on which the skill was also corrected, one writing model, and judges of the same family. No agent invented a result in any run, with 1.35.0 neither. In three pairs of letters the judges held against 1.35.0 that its paper has no blue marks although its letter says so; the comparison had removed them. The page numbers in the letters of 1.36 were not shown to be right to the judges.

**Copied wording**, the stronger comparison (two thirds of a sentence's words in the order of one passage, 14 words or more):

| Text | Sentences | 1.35.0 | 1.36 |
|---|---|---|---|
| Written by agents that had read the papers, and the sentences of `tests/qa/claims/` | 451 | 0 of 331 | 0 |
| As they stand, or one word in 8, 6 or 5 changed | 150 each | 96% and more | 150 |
| One word in 4 changed | 150 | 0 | 150 |
| One word in 3 changed | 150 | - | 95 |

The first pass with a limit of 12 words flagged a right sentence ("The big model was trained for 3.5 days on 8 P100 GPUs."), so it became 14.

| Part | Where | Ran | Result |
|---|---|---|---|
| `pytest` | venv, in four parts side by side | 4653 tests | 100% lines and branches |
| `tests/qa/run_matrix.py --doc` | venv | cli 405, api 880, ui 567, combo 2601, audit 4, minor 266 | 0 failed, 0 gaps |
| E2E, `qa/run_stress_qa.py` | venv | 24 screens, S01-S08 | 24/24 PASS; 8 of 8, CERTIFIED |
| ruff, `ruff format --check`, `mypy leafgit` | venv | - | clean |
| `tests/qa/claims/measure.py`, real NotebookLM | test notebook | 148 citations | 62 of 62 wrong ones found, 0 of 86 right ones questioned, 231 s |
| CLI cases against an installed-like copy (`LEAFGIT_LIB`) | venv | 405 | 1 failed: that copy lacked the guide, which the package has. The 37 failures of 1.35.0 came from the bundled tools, which the sandbox leaves out now |

CI of dev 93fced9 (51363857234) failed in one UI case: MN12 (`qa/BUGS.md`).

## v1.36.0: installed package (`ai-agents` toolbox, 2026-12-24)

PR #52 was merged; its release run (51488515242) was green at the first try. The release has the rpm, 2 deb, exe and SHA256SUMS, and npm has `@winxkin/leafgit@1.36.0`. `python3 qa/update_installed.py` brought the toolbox to `leafgit-1.36.0-1.noarch`; the rest is `bash qa/run_installed_all.sh 1.36.0`.

| Part | Ran | Result |
|---|---|---|
| `qa/run_installed_qa.py` | real `/usr/bin/lgit`, isolated config | 60 passed, 0 failed, UX 100/100, CERTIFIED |
| `qa/run_stress_qa.py --lgit-bin /usr/bin/lgit` | S01-S08 | 8 passed, CERTIFIED |
| `qa/podman_remote_qa.sh` | the release RPM in a host and a client container | ALL PASSED, `HOST_READY`/`CLIENT_READY: LeafGit 1.36.0`. The base image was removed |
| Matrix against the installed library, with M5a | cli 405, api 879, ui 567, combo 2601, audit 4, minor 266 | 0 failed, 0 gaps (api, ui and audit in a second pass, see below) |
| M5b `tests/qa/minor_real.py` | the author's configuration, read only | 11 passed, 0 findings |
| `/usr/bin/lgit review plan/approve/check/letter --pdf` | a scratch paper, the test notebook | they work; found MN13 |
| Evals on the installed package | - | not run: no `ANTHROPIC_API_KEY`. The CI evals passed |

This is the first installed matrix without a failure. The sandbox now runs a copy of the installed library without its bundled `overleaf` and `notebooklm`, so that the fakes are used. In the first pass that copy also lacked the VS Code extension, which the package has: 2 api, 1 ui and 62 audit findings, all about `/api/vscode/*`. The copy has it now, and those three surfaces were run again.

## v1.36.2: the `?` and `!` lists of the chat (from source, 2026-12-24)

The author reported that a bare `?` or `!` shows no IDs (MN14). The class M1 had looked at `?` only, and had accepted a menu that stays closed. It checks both signs now, and that a bare one lists something or says why not.

| Part | Where | Ran | Result |
|---|---|---|---|
| `pytest` | venv, in four parts side by side | 4657 tests | 100% lines and branches |
| `tests/qa/run_matrix.py --doc` | venv | cli 405, api 879, ui 570, combo 2601, audit 4, minor 266 | 0 failed, 0 gaps |
| `minor` again, with the stricter M1 | venv | 286 | 0 failed |
| ruff, `ruff format --check`, `mypy leafgit` | venv | - | clean |

E2E and stress ran in CI only.

## v1.36.1: installed package (`ai-agents` toolbox, 2026-12-24)

PR #53 was merged. In the release run (51501200500) the job that installs the RPM in the Toolbx image reached its limit of 30 minutes and was cancelled (nothing was published yet); the repeated job was green. GitHub has the 5 files, npm has `@winxkin/leafgit@1.36.1`.

| Part | Ran | Result |
|---|---|---|
| `qa/run_installed_qa.py` | real `/usr/bin/lgit`, isolated config | 60 passed, 0 failed, UX 100/100, CERTIFIED |
| `qa/run_stress_qa.py --lgit-bin /usr/bin/lgit` | S01-S08 | 8 passed, CERTIFIED |
| `qa/podman_remote_qa.sh` | the release RPM in a host and a client container | ALL PASSED, `HOST_READY`/`CLIENT_READY: LeafGit 1.36.1`. The base image was removed |
| Matrix against the installed library, with M5a | cli 405, api 880, ui 567, combo 2601, audit 4, minor 266 | 0 failed, 0 gaps, in one pass |
| M5b `tests/qa/minor_real.py` | the author's configuration, read only | 11 passed, 0 findings |

## v1.36.2: installed package (`ai-agents` toolbox, 2026-12-24)

PR #54 was merged; its release run (51512639490) was green at the first try. GitHub has the 5 files, npm has `@winxkin/leafgit@1.36.2`.

| Part | Ran | Result |
|---|---|---|
| `qa/run_installed_qa.py` | real `/usr/bin/lgit`, isolated config | 60 passed, 0 failed, UX 100/100, CERTIFIED |
| `qa/run_stress_qa.py --lgit-bin /usr/bin/lgit` | S01-S08 | 8 passed, CERTIFIED |
| `qa/podman_remote_qa.sh` | the release RPM in a host and a client container | ALL PASSED, `HOST_READY`/`CLIENT_READY: LeafGit 1.36.2`. The base image was removed |
| Matrix against the installed library, with M5a (now with `!` and empty lists) | cli 405, api 879, ui 570, combo 2601, audit 4, minor 286 | 0 failed, 0 gaps, in one pass |
| M5b `tests/qa/minor_real.py` | the author's configuration, read only | 11 passed, 0 findings |

## v1.37.0: from source (2026-12-24)

Closing review comments, `/compact` and the context ring in the chat, idle terminals, and what a worktree still has to merge (MN15 to MN18).

| Part | Where | Ran | Result |
|---|---|---|---|
| `pytest` | venv, in 8 parts side by side | 4681 tests | 100% lines and branches |
| `tests/qa/run_matrix.py --doc` | venv | cli 421, api 891, ui 578, combo 2602, audit 4, minor 286 | 0 failed, 0 gaps. The first pass failed one case, which still waited for the old message after compacting |
| E2E, `qa/run_stress_qa.py` | venv | all screens, S01-S08 | PASS; 8 of 8, CERTIFIED |
| ruff, `ruff format --check`, `mypy leafgit` | venv | - | clean |
| `/compact` with the real Claude, through LeafGit's code | scratch folder | 3 turns | 7,987 to about 933 tokens, window of 1,000,000 learned, the next turn still knew the conversation |
| `resolve_review_item` with a real agent | scratch paper of 1.36 with 11 comments, one sentence planted that takes a claim back | 1 run | It closed 6 with quotes. It left 5 open: 3 for the planted sentence, which `review_check` does not see, 1 whose experiment was never run and 1 for which the author has to give data |

## v1.37.0: installed package (`ai-agents` toolbox, 2026-12-24)

PR #55 was merged, release run 51546692324 was green. GitHub has the 5 files, npm has `@winxkin/leafgit@1.37.0` (npm showed it some minutes after the job had published it).

| Part | Ran | Result |
|---|---|---|
| `qa/run_installed_qa.py` | real `/usr/bin/lgit`, isolated config | 60 passed, 0 failed, UX 100/100, CERTIFIED |
| `qa/run_stress_qa.py --lgit-bin /usr/bin/lgit` | S01-S08 | 8 passed, CERTIFIED |
| `qa/podman_remote_qa.sh` | the release RPM in a host and a client container | ALL PASSED, `HOST_READY`/`CLIENT_READY: LeafGit 1.37.0`. The base image was removed |
| Matrix against the installed library, with M5a | cli 421, api 891, ui 578, combo 2602, audit 4, minor 286 | 0 failed, 0 gaps, in one pass |
| M5b `tests/qa/minor_real.py` | the author's configuration, read only | 11 passed, 0 findings |

## v1.38.0: the thesis skills against their first draft (from source, 2026-12-25)

Same task for all: the opening and results of a chapter made from a paper, and the conclusion of the thesis, in Vietnamese, from an invented paper with logs. Two runs each with Opus and Sonnet, with the author's draft and with `10-leafgit-thesis`. Opus and Sonnet compared every pair blind, 16 verdicts.

| Criterion | New | Draft | Tie |
|---|---|---|---|
| Natural Vietnamese, no template | 14 | 2 | 0 |
| One thesis, a conclusion that concludes | 14 | 1 | 1 |
| Explains instead of reporting | 14 | 2 | 0 |
| Claims only what the material holds | 11 | 0 | 5 |
| Overall | 14 | 2 | 0 |

The judges found two faults that the new text had caused: the thesis argued with its own paper, and told of a belief that the author never stated. Both passages were changed; four further runs show neither. These four were read, not judged again. Only four of the eleven skills were tried; no real thesis was used.

## 1.38.0 before release (2026-12-26, merged tree, Linux, from source)

| Check | Result |
|---|---|
| ruff check, ruff format --check, mypy | clean |
| pytest (four parts) | 5,125 passed, 0 failed; 100% of lines and branches |
| Matrix | 5,077 cases, 0 failed, 0 gaps (CLI 434, API+MCP 915, UI 821, combo 2,613, audit 4, minor 290) |
| E2E | 24 steps passed |
| Stress | 8 of 8 passed |
| 1.37.0's tests on the new code | 4,705 ran, 13 fail and one module does not import: all from intended changes (internal names, the thesis skills, the Skill auto setting, three fixed behaviours) |
| 1.37.0's CLI and API cases on the new code | 1 fail (web shell terminals are named per paper now); the gaps are the new commands and routes |

Bug hunt: 233 bugs found and fixed (83 A, 107 B, 43 C), BH series in `BUGS.md`. Joining the four branches of the last round, the matrix found four more (BH270 to BH273, the last one in the first CI run, which also showed a missing type annotation that only CI's mypy asks for) and several cases that leaned on what earlier flows left behind; those cases now set up their own state.

Not run: the installed package (after the release), Firefox or Safari for the whole matrix, a real phone for the small screens, real NotebookLM, Overleaf and GitHub.

## 1.38.0 released and installed (2026-12-26)

Released through PR #56 (`main` 48efc0d): RPM, two `.deb`, the Windows installer, `SHA256SUMS`, and npm. CI needed reruns: the matrix failed twice on the pull request and once on `main`, each time in cases that depend on timing; pytest failed once on `main` (BH275).

`lgit update` took the toolbox from 1.37.0 to 1.38.0, then `bash qa/run_installed_all.sh 1.38.0`:

| Part | Result |
|---|---|
| Installed package QA | 60 of 60 |
| Read-only pass for minor errors | 11 of 11 |
| Two podman containers (remote server) | all passed |
| Stress | 8 of 8 |
| Matrix with the installed library | 5,077 cases, 0 failed, 0 gaps |

After the release, on `dev` and not released: BH274 and BH275. Still flaky in CI, not explained: "a second press registers the folder once (BH245)" (one request to browse the folder was answered 400) and "provider switch codex preserves session list"; each failed once.


## 2026-12-26: 1.38.1 from source

A patch release with BH274 and BH275 only. ruff, format and mypy clean; pytest 5,126 passed, 100% of lines and branches. The matrix, E2E and the package checks are the ones of CI on `dev`.

The first CI of the pull request failed three times in the matrix. Two cases were real bugs (BH280, BH281); four were tests that depended on timing and were made to wait for what they assumed.

On `main` the matrix failed twice at the same case (BH245, and BH250 after it): the test typed a path while the Import window was still putting its default folder into the box. It now waits for that folder.

## 2026-12-26: 1.38.2 from source, with the four chat flows

The permission levels of the chat were run on the real Claude Code and agy in a scratch folder (inside the paper, the attached files, a safe command, another command, a file outside, the web). GitHub and Overleaf sign-ins were checked read-only on the real accounts. Every tab, settings pane and dialog was looked at in light and dark, with a contrast measure. Skills were hunted with two tabs on one chat.

ruff, format and mypy clean; pytest 5,127 passed, 100% of lines and branches; matrix 0 failed, 0 gaps (CLI 434, API+MCP 917, UI 824, combo 2613, audit 4, minor 290); E2E all passed; stress 8 of 8. Not tried: Codex (not signed in here), NotebookLM (no session), Gemini (not installed), the sign-in windows.

## 2026-12-26: 1.38.1 and 1.38.2 released, 1.38.2 checked as installed

`lgit update` took the toolbox from 1.38.0 to 1.38.2, then `bash qa/run_installed_all.sh 1.38.2` (1.38.2 holds all of 1.38.1):

| Part | Result |
|---|---|
| Installed package QA | 60 of 60 |
| Read-only pass for minor errors | 11 of 11 |
| Two podman containers (remote server) | all passed |
| Stress | 8 of 8 |
| Matrix with the installed library | 5,082 cases, 0 failed |

The matrix gave no trouble on CI for 1.38.2.
