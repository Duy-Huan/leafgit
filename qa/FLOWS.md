# Flows and branches to check

The list of manual and automated checks by user flow and by feature group. Status convention: [STANDARD.md](STANDARD.md). Run history: [RUNS.md](RUNS.md). Bugs: [BUGS.md](BUGS.md).

## 1. Complete usage flows

Each flow goes from start to finish like a real user.

| Code | Flow | Steps | Before release (1.9.0) | Installed |
|---|---|---|---|---|
| F01 | New machine | Download the RPM, compare the sha256, `sudo dnf install`, `lgit up`, connect an agent, open the Web UI | - | WAIT |
| F02 | New paper | `git init`, `lgit repo init`, `lgit register`, write, compile, `repo check`, commit | PASS | - |
| F03 | Existing paper | `lgit bootstrap` or Open Project, the layout only adds missing files | PASS (CLI), - (zenity) | - |
| F04 | Linking | Sign in, `lgit link overleaf`, `lgit link notebooklm`, lock | WAIT | WAIT |
| F05 | Daily writing | Edit in the Web IDE, find/replace, compile, live diff, revert, commit | PASS | - |
| F06 | Writing with an agent | Claude CLI reads, edits, compiles and checks through MCP | - | - |
| F07 | Sync | `lgit sync` both ways with Overleaf and GitHub | WAIT | WAIT |
| F08 | Review | Load comments, comment table, edit by selection, export the response letter | PASS | - |
| F09 | Submitting while Overleaf is down | Compile, commit, `lgit export-zip`, upload the zip to Overleaf | PASS (except the upload step) | - |
| F10 | NotebookLM is down | `lgit nlm ask` answers from `.bib` and `REFERENCES.md`, stating why | PASS | - |
| F11 | Second machine | `bootstrap`, hydrate agent sessions, node role | - | - |
| F12 | Update | Settings reports a new release, `lgit update`, the server restarts, data stays | - | PASS (1.31.0: `lgit update` from 1.30.0 in the `ai-agents` toolbox, TeX Live and plugins up to date, projects kept; no server was running, so the restart was not seen) |
| F13 | Uninstall and reinstall | Follow the Uninstall section of the README exactly, then reinstall | - | WAIT |

## 2. Branches by feature group

The "Branches to check" column includes error paths.

| Code | Group | Command / action | Branches to check | Before release | Installed |
|---|---|---|---|---|---|
| I02 | Installation | `lgit --help`, `info`, bundled tools | No odd warnings | PASS | - |
| S01 | Server | `up`, `down`, `info`, `logs`, `ui` | Repeated runs, version change, busy port, wrong port, does not stop during a sync; listens on 127.0.0.1 only | PASS | - |
| S02 | Server | Close the terminal that ran `up` | The server stays alive | - | - |
| P01 | Project | `register`, `unregister`, `ps`, `project add/list/use/remove`, `status`, `config` | Not a Git repo, bad name, missing folder, unknown project | PASS | - |
| P02 | Project | Open Project | zenity, absolute path, cancelled choice, wrong path | PASS (except zenity) | - |
| A01 | GitHub | `auth status`, `auth github` | Signed in, not signed in, cancelled; disconnect | - | - |
| A02 | Overleaf | Firefox, `auth overleaf`, `login` | Good cookie, bad cookie (does not overwrite the old one), expired | PASS (bad cookie) | WAIT |
| A03 | NotebookLM | Firefox, `auth notebooklm` | Sign in, cancel, expired | - | WAIT |
| L01 | Linking | `link`, `unlock`, `overleaf list`, `nlm bind/list`, Settings | Lock; changing project drops the sync state; refused without a terminal; MCP cannot link | PASS (refusal branches) | WAIT |
| C01 | Compile | CLI, UI, MCP; 4 engines; Vietnamese; TikZ | Errors report the right file and line, wrong engine, missing file | PASS | - |
| R01 | Layout | `repo init/check/init-lfs` | paper and thesis, no overwrite, `--strict`, `--all` | PASS | - |
| Y01 | Sync | `pull`, `push`, `sync`, `daemon`, `monitor` | Both ways, with Vietnamese, `--dry-run`, `--force` | PASS (faked) | WAIT |
| Y02 | Sync | Both sides edit the same line | Stops, loses no content | PASS (faked) | WAIT |
| Y03 | Sync | New file in a new folder, deleted file, `others/`, ignored file, file > 2 MB | Follows the rules | PASS (faked) | WAIT |
| Y04 | Sync | Overleaf unusable | Still pushes GitHub, understandable error, `export-zip` (no overwrite, writes nothing into the repo) | PASS | - |
| G00 | What is left to merge | Worktrees tab, Merge Center, header list | No change, merged and not committed, committed, copied by hand, a part merged, a new edit after the merge, the merge dropped in main, a conflict, names with accents: the merge buttons and the diff follow the files without a refresh | PASS | - |
| G01 | Git | commit, push, `worktrees`, branch merge | Missing branch, conflict, no remote | PASS | - |
| B01 | References | `bib list/verify/normalize/enrich/search/read` | Missing `.bib`, missing key, rate limited (429, CAPTCHA) | PASS (external services are blocking, so successful results could not be checked) | - |
| B02 | Reference PDFs | `ref list/add/scan/pull/sync/remove/ask/search`, Add PDFs, drop, `.ref/inbox/`, badges, linking a source, split preview, citation check | DOI of a cited paper, unknown paper, duplicate, web page named `.pdf`, no open copy, no network, no notebook, failed upload, changed key, worktree deleted, NotebookLM down (passages of the PDF), empty answer, PDF gone during the preview, `\nocite{*}`; `.ref/` never in Git or on Overleaf | PASS (faked); real downloads and lookups checked with public papers | WAIT (a PDF from a paid IEEE account) |
| B03 | Checked citations | `ref check`, `ref accept`, MCP `ref_check`, Check N sentences, the list, It is right…, the gate of PaperOrchestra | Wrong number, wrong paper, overstated, a quote that is not in the paper, the paper's own wording (cited or beside a citation), a number that follows on a citation, no source, no notebook, signed out, NotebookLM down or slow (`pending`), a sentence changed after it was kept, accepting without a terminal or without a reason; an agent can never accept | PASS (faked); measured with 148 labelled sentences on a real notebook | - |
| O01 | Materials, Orchestra | `materials *`, `orchestra *` | Wrong kind, path outside the repo, a stage that waits for the citations | PASS | - |
| K01 | Skills | `skills *`, the Skills tab, `@`, Skill auto (on in one tab, off in a terminal; queue; paper and thesis; no accents), `save_paper_skill`, global skills | Locked skills cannot be deleted; files written, changed and deleted outside the page; typing while the file changes; a worktree's skill, before and after the merge; install, `--live`, uninstall | PASS (per repo), - (global) | - |
| V01 | Review | `review *`, edit by selection | An applied change is not applied/rejected again; stops if the file changed | PASS | - |
| V02 | Revise after reviews | `/leafgit-revise`, Read comments, `review plan/approve/check/letter`, Check answers, Export | Several reviewers and an editor in one file, comments over several lines, a remark that asks for something, unread, waiting for the author, another way, a note while the table is drawn again, a plan that changes after the agreement, an experiment without a log, a passage that is not new or gone again, a promise, a number without a source, a table from before 1.36, no notebook; an agent can never agree. Ending a comment: Resolve, Close with a reason, Reopen, Delete, Put back, Delete review; an agent closes with proof, is refused without it, and the comment opens again when its passage goes | PASS (faked); real agents compared blind on a paper with traps; a real agent closed 6 of 11 comments and left the 5 that a planted sentence or missing data kept open | - |
| N01 | NotebookLM | `nlm status/sync/ask`, notes, sources | Not linked, sign-in error, real answer | PASS (error branches) | WAIT |
| T01 | Agent sessions | `remote init-hooks/list/open/publish` | URL that is not http(s), a real Claude session | PASS (error branches) | - |
| E01 | Orca | `orca *` | Not configured, bad URL, real bridge | PASS (error branches) | - |
| W01 | Web IDE | 7 tabs, Settings, new/edit/upload/delete file, PDF, terminal, light and dark themes | No console errors; repo content does not run as HTML | PASS | - |
| W02 | Web protection | Foreign Origin, unknown Host, token, paths escaping the repo, `.git/` | Rejected | PASS | - |
| M01 | Agent (stdio) | `lgit mcp`, `mcp-config` | A real Claude CLI session | PASS (called directly) | - |
| M02 | Agent (HTTP) | `/mcp?agent=` | Connection, audit log | - | - |
| G02 | Plugin | `plugin list/update/reset`, `update` | No new version; refusal; wrong sha256; the new version does not run, needs other libraries, cannot be patched; no terminal; removing the package also deletes the updates | PASS (tests; downloaded and test-ran the real versions of both projects) | - |
| U01 | Update | `update`, `--check`, `--no-tex` | Wrong sha256, no new release, TeX Live packages waiting or not checkable | PASS (faked) | - |
| X01 | Uninstall | `dnf remove` | The package is fully removed; repos and the `gh` sign-in stay | - | WAIT |

**Every page flow, also while things go wrong** (1.38.0, BH58 to BH269): with the server slow or failing, the author types on, presses again, changes paper, worktree, branch or tab, and reloads. Nothing typed may be lost or land elsewhere, and a failure must be told.

## Frontend, Visual & User Experience (UX) flows (mandatory from v1.20+)

| Code | Area | Check | What counts as PASS | Before release | Installed |
|---|---|---|---|---|---|
| U01 | Responsive layout & overflow | Load Web IDE at `1440×900` (desktop) and `1280×800` (laptop) | `document.documentElement.scrollWidth <= window.innerWidth`; primary header controls visible and unclipped | `run_installed_qa.py` | `run_installed_qa.py` |
| U02 | Dark & Light theme visual quality | Toggle `#btnThemeToggle` between Dark and Light modes across IDE, Agents, Settings | `html.light` toggles cleanly; zero console errors; readable contrast & borders verified via screenshots | `run_installed_qa.py` | `run_installed_qa.py` |
| U03 | Popover & Modal ergonomics | Open/close Branch Switcher, Worktree Switcher, Model Picker, Settings modal; click outside | Mutual exclusion between header popovers; click-outside dismisses cleanly; zero z-index overlap | `run_installed_qa.py` | `run_installed_qa.py` |
| U04 | Full-width Linux Terminal UX | Switch to Terminal (`#btnSessionViewTerminal`), start `shell`, type `echo`, press `Ctrl+K`, `Ctrl+S`, `Esc`, then switch back to Chat | Terminal expands full-width (`>= 600px`); real PTY output echoed (`0` WebSocket 403); global shortcuts never hijack terminal input | `run_installed_qa.py` | `run_installed_qa.py` |
| U05 | Real-time Model Picker, Effort Points & Orca Handoff | Refresh live scanner (5 providers), click Effort points (`codex` 6 levels incl. `ultra`, `agy` 5 levels, `gemini` disabled), switch `claude → agy` | Real CLI models listed; Effort points sync with slider & IDE Popup Chat; `⇄ claude → agy` badge & timeline divider rendered | `run_installed_qa.py` | `run_installed_qa.py` |
| U06 | Master's Thesis template & single `main` branch | `lgit new --template thesis --language vi` + real `pdflatex` compile | Only 1 branch `main` exists; `images/logo.png` imported; compiled PDF has Type B double-border outer & inner covers + full frontmatter/chapters/IEEE refs | `run_installed_qa.py` | `run_installed_qa.py` |
| U07 | Header Branch Switcher convenience | Create branch with `Enter` / `+ Create` from `#headerBranchPopover`, switch back to `main` in 1 click | Branch badge updates immediately; toast confirms switch; IDE & GitTree refresh cleanly | `run_installed_qa.py` | `run_installed_qa.py` |
| U08 | Smart `leafgit-config` sync & custom clone location | Delete a local registered project folder, sync account, pick custom parent folder & clone | Reports `here: false` + `Missing locally`; cloning to custom folder clears stale entry & restores repo | `pytest` + `run_installed_qa.py` | `run_installed_qa.py` |

## 7-Pillar Real-Product UX Certification Flows (mandatory 100% PASS from v1.24+)

| Code | Pillar | Check | What counts as PASS | Installed |
|---|---|---|---|---|
| P01 | Performance | CLI cold start (`lgit --version`) | Completes in `< 2,000ms` | `run_installed_qa.py` |
| P02 | Performance | Web IDE initial page load | `DOMContentLoaded` → editor ready in `< 2,500ms` | `run_installed_qa.py` |
| P03 | Performance | Tab switch latency (IDE, Agents, Worktrees, Versions, Settings) | Average switch `< 200ms` | `run_installed_qa.py` |
| P04 | Performance | Core API latency (`GET/PUT /api/files/content`, cached `/api/agent/scanner`) | Each call `< 250ms` | `run_installed_qa.py` |
| V01 | Visual | 4-Viewport Responsive Matrix (`1440×900`, `1280×800`, `768×1024`, `393×852`) | Zero horizontal overflow & zero header overlap; iPhone drawers toggle cleanly | `run_installed_qa.py` |
| V02 | Visual | WCAG AA Contrast Gate (Dark & Light) | Primary controls `>= 3.0:1`, body/labels `>= 4.5:1` in both themes | `run_installed_qa.py` |
| V03 | Visual | Zero Broken Assets & Missing Glyphs | Every visible `<img>` loaded (`naturalWidth > 0`) & `<svg>` non-zero bbox | `run_installed_qa.py` |
| V04 | Visual | Toast Semantic Accuracy | Success toast styled emerald/green (never red `UX01`); error toast red | `run_installed_qa.py` |
| V05 | Visual | Single-Line Badge & Pill Hygiene | `#authGithubBadge`, `#headerSubmissionPill`, `#branchBadge` height `<= 36px` | `run_installed_qa.py` |
| E01 | Authoring | CodeMirror Syntax Highlighting & `Ctrl+S` Persistence | `.cm-content` has syntax tokens; edit + save survives full page reload | `run_installed_qa.py` |
| E02 | Authoring | All Shipped Templates + Vietnamese Unicode | `article`, `ieee`, `thesis` (VI) compile cleanly with real `pdflatex`; `pdftotext` confirms text | `run_installed_qa.py` |
| E03 | Authoring | Actionable LaTeX Error Diagnostics | Deliberate `\undefinedqaerror` reports exact file + line; fixing clears error | `run_installed_qa.py` |
| E04 | Authoring | Submission Lock & Revise Mode Dual-PDF Fidelity | Lock `submit-r1-*`, `major_revision`, compile Revise (`show_deletions=True`) & Clean PDF; distinct valid PDFs + `Content-Disposition` | `run_installed_qa.py` |
| E05 | Authoring | Model Picker Live Scanner, Effort Points & Orca Handoff | 5-provider live discovery; Effort points sync; `⇄ claude → agy` badge & divider | `run_installed_qa.py` |
| A01 | Keyboard/a11y | Full-width Linux Terminal & Keyboard Isolation | Terminal width `>= 600px`, real PTY `echo`, `Ctrl+K`/`Ctrl+S`/`Esc` stay inside PTY | `run_installed_qa.py` |
| A02 | Keyboard/a11y | `Esc` Dismisses Overlays & Modals | `Esc` closes Branch Switcher, Model Picker, Submission Popover, Settings Modal | `run_installed_qa.py` |
| A03 | Keyboard/a11y | Accessible Icon-Only Controls | 100% of visible icon-only `<button>` elements have `title` or `aria-label` | `run_installed_qa.py` |
| A04 | Keyboard/a11y | Header Popover Mutual Exclusion & Click-Outside | Opening one header popover closes the others; clicking outside dismisses cleanly | `run_installed_qa.py` |
| D01 | Resilience | Dirty Branch Guard + 1-Click Stash & Switch | Uncommitted edit triggers dirty guard; Stash & Switch preserves edits cleanly | `run_installed_qa.py` |
| D02 | Resilience | Server Restart Persistence | Restarting `/usr/bin/lgit ui` preserves active project, `.agents/submissions.yaml`, and revise config | `run_installed_qa.py` |
| D03 | Resilience | Deleted Local Folder Recovery (`leafgit-config`) | Missing local project directory detected cleanly without crash | `run_installed_qa.py` |
| D04 | Resilience | Zero Errors Gate (Offline/Unauth Graceful UX) | `0` browser `console.error`, `0` uncaught `pageerror`, `0` HTTP `5xx` | `run_installed_qa.py` |
| D05 | Security | Local-First Security Boundary | Server binds `127.0.0.1` only; rejects `../` path traversal and `.git/` writes | `run_installed_qa.py` |
| K01 | Packaging | RPM Upgrade & Clean Uninstall/Reinstall (`F13`/`X01`) | `lgit update` + `dnf remove` leaves 0 package/bytecode files while keeping papers & config | `podman_lifecycle_qa.sh` |
| K02 | Packaging | Cross-Distro `.deb` (Ubuntu 24.04) & npm Parity (`@winxkin/leafgit`) | Fresh Ubuntu `.deb` install/run/remove + fresh npm install match release version | `podman_deb_qa.sh` + npm |
| K03 | Remote | 2-Container Podman Remote Server QA (`R01`–`R06`) | Real SSH + relay tunnel, direct-host `toolbox=""`, remote file read & compile, clean teardown | `podman_remote_qa.sh` |

## Remote Server Network QA — 2 Podman Containers (mandatory from v1.20+)

| Code | Area | Check | What counts as PASS | Before release | Installed |
|---|---|---|---|---|---|
| R01 | Isolated Podman network setup | Launch `leafgit-qa-host` & `leafgit-qa-client` on `leafgit-qa-net` with installed RPM | Both containers run `lgit --version == <release>` independently with zero host contamination | - | `podman_remote_qa.sh` |
| R02 | Direct-host (`toolbox=""`) registration | Register `leafgit-qa-host` from `leafgit-qa-client` with empty `toolbox` | Accepted cleanly (`toolbox=""`); `lgit connect list` shows direct host entry | - | `podman_remote_qa.sh` |
| R03 | Real SSH probe & auth | `lgit connect` / `GET /api/hosts` over `leafgit-qa-net` with `BatchMode=yes` + pinned `known_hosts` | Host reachable via direct `lgit` (no `toolbox run -c`); returns host LeafGit version | - | `podman_remote_qa.sh` |
| R04 | SSH relay tunnel & remote projects | Connect relay tunnel from client to host `:8765`, list remote papers | Client sees `remote-paper` hosted on `leafgit-qa-host` over the relay tunnel | - | `podman_remote_qa.sh` |
| R05 | Remote API file read over tunnel | Fetch `main.tex` of `remote-paper` through the client relay | Returns HTTP 200 with exact remote LaTeX content | - | `podman_remote_qa.sh` |
| R06 | Disconnect & clean teardown | Disconnect host on client; `trap EXIT` removes both containers & network | Tunnel closed cleanly; `podman ps -a` and `podman network ls` show zero leftover QA resources | - | `podman_remote_qa.sh` |
