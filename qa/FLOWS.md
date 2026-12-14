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
| F12 | Update | Settings reports a new release, `lgit update`, the server restarts, data stays | - | - |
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
| G01 | Git | commit, push, `worktrees`, branch merge | Missing branch, conflict, no remote | PASS | - |
| B01 | References | `bib list/verify/normalize/enrich/search/read` | Missing `.bib`, missing key, rate limited (429, CAPTCHA) | PASS (external services are blocking, so successful results could not be checked) | - |
| O01 | Materials, Orchestra | `materials *`, `orchestra *` | Wrong kind, path outside the repo | PASS | - |
| K01 | Skills | `skills *`, global skills | Locked skills cannot be deleted; install, `--live`, uninstall | PASS (per repo), - (global) | - |
| V01 | Review | `review *`, edit by selection | An applied change is not applied/rejected again; stops if the file changed | PASS | - |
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

## Remote Server Network QA — 2 Podman Containers (mandatory from v1.20+)

| Code | Area | Check | What counts as PASS | Before release | Installed |
|---|---|---|---|---|---|
| R01 | Isolated Podman network setup | Launch `leafgit-qa-host` & `leafgit-qa-client` on `leafgit-qa-net` with installed RPM | Both containers run `lgit --version == <release>` independently with zero host contamination | - | `podman_remote_qa.sh` |
| R02 | Direct-host (`toolbox=""`) registration | Register `leafgit-qa-host` from `leafgit-qa-client` with empty `toolbox` | Accepted cleanly (`toolbox=""`); `lgit connect list` shows direct host entry | - | `podman_remote_qa.sh` |
| R03 | Real SSH probe & auth | `lgit connect` / `GET /api/hosts` over `leafgit-qa-net` with `BatchMode=yes` + pinned `known_hosts` | Host reachable via direct `lgit` (no `toolbox run -c`); returns host LeafGit version | - | `podman_remote_qa.sh` |
| R04 | SSH relay tunnel & remote projects | Connect relay tunnel from client to host `:8765`, list remote papers | Client sees `remote-paper` hosted on `leafgit-qa-host` over the relay tunnel | - | `podman_remote_qa.sh` |
| R05 | Remote API file read over tunnel | Fetch `main.tex` of `remote-paper` through the client relay | Returns HTTP 200 with exact remote LaTeX content | - | `podman_remote_qa.sh` |
| R06 | Disconnect & clean teardown | Disconnect host on client; `trap EXIT` removes both containers & network | Tunnel closed cleanly; `podman ps -a` and `podman network ls` show zero leftover QA resources | - | `podman_remote_qa.sh` |
