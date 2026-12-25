# LeafGit system architecture

This document describes what LeafGit is made of, where data lives, and the safety rules the code upholds. Daily use is covered in [`USER_GUIDE.md`](USER_GUIDE.md); the directory tree of a paper is in [`PROJECT_LAYOUT.md`](PROJECT_LAYOUT.md).

## 1. Overview

LeafGit is a LaTeX writing tool that puts working on your own machine first. Each paper is a Git repo, connected to GitHub, an Overleaf project (Free plan) and optionally a NotebookLM notebook.

LeafGit is a `noarch` RPM installed **inside a Fedora Toolbx** (for example `ai-agents`), next to the agent CLIs. Nothing is installed on the host, and there is no container of its own.

```mermaid
flowchart TB
  subgraph HOST["Fedora host"]
    BRW["Browser"]
    FF["Firefox (LeafGit's own profile)"]
  end
  subgraph TB2["Toolbx ai-agents (shares home, network, display with the host)"]
    AG["claude / agy / codex CLI"]
    UI["lgit up: Web IDE + API + MCP (127.0.0.1:8765)"]
    CLI["lgit CLI / lgit mcp (stdio)"]
    CORE["Domain modules in leafgit/"]
    BIN["TeX Live, git, gh, git-lfs,<br/>overleaf-cli (patched), notebooklm"]
  end
  REPOS[("Paper repos")]
  EXT["GitHub · Overleaf · NotebookLM"]

  AG -- "MCP stdio / HTTP" --> CLI
  BRW --> UI
  UI -- "flatpak-spawn --host" --> FF
  UI --> CORE
  CLI --> CORE
  CORE --> REPOS
  CORE --> BIN --> EXT
```

## 2. Components

### 2.1. The package

| Path | Content |
|---|---|
| `/usr/bin/lgit`, `/usr/bin/leafgit` | Symlinks to `/usr/lib/leafgit/lgit.py` |
| `/usr/lib/leafgit/leafgit/` | LeafGit code |
| `/usr/lib/leafgit/vendor/` | `notebooklm-py` (not in Fedora) |
| `/usr/lib/leafgit/plugins/` | The two plugins `overleaf` and `notebooklm`, with their versions in `plugin.json` |
| `/usr/lib/leafgit/bin/` | The `overleaf` and `notebooklm` commands: run the plugin version in use |
| `/var/lib/leafgit/plugins/` | Plugin versions updated from upstream (`leafgit/plugins.py`); deleted when the package is removed |
| `/usr/share/leafgit/global-skills/` | Global skills |

### Other systems (`leafgit/platforms.py`, `tests/test_platforms.py`)

The release also ships a `.deb`, a macOS package and a Windows installer. A file `install-kind` beside the package ("deb" or "macos"; absent for the RPM) decides what `lgit update` downloads and how it installs it, what `lgit info` and the update notice say, and a few system calls.

| Package | Built by | Notes |
|---|---|---|
| `.deb` (amd64, arm64) | `packaging/build_deb.sh`, `nfpm-deb.yaml` | The Python libraries of `packaging/python-requirements.txt` sit beside `leafgit/` in `/usr/lib/leafgit`, with compiled modules for Python 3.11–3.14 |
| macOS (arm64, x86_64) | `packaging/build_macos.sh` | Own Python (python-build-standalone, pinned by sha256) in `/usr/local/lib/leafgit`; Node, git, gh, tmux, TeX from Homebrew/MacTeX; `ps` instead of `/proc`, `osascript` instead of zenity; no VS Code tab |
| Windows | `packaging/build_windows.sh`, `packaging/windows/` | NSIS installer that installs the `.deb` in WSL2 and adds `lgit.cmd`; sign-ins use the Windows Firefox |

Remote servers over SSH still expect `lgit` in a Toolbx on the PC, so a Debian, macOS or WSL machine cannot yet be the PC side.

All other dependencies of the RPM are Fedora packages declared in `nfpm.yaml`, so `sudo dnf remove leafgit` also removes the packages it pulled in (packages you already had are kept). There is no separate uninstall command. `packaging/build_rpm.sh` builds the package.

### 2.2. External tools

`overleaf-cli` is pinned to a commit and then patched with `packaging/patch_overleaf_cli.py`:

| Patch | Reason |
|---|---|
| Read non-ASCII characters correctly | Otherwise documents with Vietnamese diacritics cannot be edited |
| Add `tree`, `delete-file` | Ids are needed to create files in new folders and to delete files on Overleaf |
| `edit` sends only the changed words | Keeps comments and text someone else is typing |
| `edit --expect-file` | Refuses to write if the document differs from the copy just downloaded |

The three front ends share the domain modules; no logic is written separately for one front end:

| Front end | File | Notes |
|---|---|---|
| `lgit` CLI | `leafgit/cli.py` | |
| MCP server | `leafgit/mcp_server.py` | stdio, SSE (`/mcp/sse`), Streamable HTTP (`/mcp`, `/mcp/http`). Tools run in threads, locked per project. |
| Web IDE + API | `leafgit/web/app.py`, `web/static/index.html` | Single-file interface with no build step; WebSocket `/ws/events`, `/ws/pty`. |

Shell layout (`index.html`, every identifier prefixed `layout`): the left bar `#layoutRail` is fixed and `body` leaves room for it with `padding-left`; related tabs are grouped into menus (`data-layout-flyout`), and the `#tabBtn*` buttons keep their ids so `switchTab` is unchanged. In the IDE tab, `#layoutIdeBar` (file tree button + the `data-layout-mode` = `latex|both|pdf` switch on `#tabIde`) sits above `#layoutIdeRow`, which holds the file tree (`#layoutTree`, width set by the CSS variable `--layout-tree-w`, dragged with `#layoutTreeSplitter`), the editor and the PDF (width as a percentage). The state is stored in `localStorage` under the `leafgit_layout_*` keys (`rail_hidden`, `tree_hidden`, `tree_w`, `pdf_share`, `mode`), every access wrapped in `try/catch`. Shortcuts: `Ctrl+\` rail, `Ctrl+B` file tree.

### 2.3. Domain modules (`leafgit/`)

| Group | Module | Job |
|---|---|---|
| Sync | `sync_engine.py` | 3-way merge Git ↔ Overleaf, auto-sync |
| | `overleaf_wrapper.py` | Calls `overleaf-cli`; defines which files may go to Overleaf |
| | `conflicts.py`, `cli_conflicts.py`, `web/conflict_routes.py` | Conflict resolver: scan, preview and apply from Git objects (`merge-tree`, `merge-file --diff3`); `lgit conflicts`/`resolve`, `/api/conflicts` |
| | `git_ops.py` | Git operations; `commit(paths)` picks files, `remote_state()` counts unpushed/unpulled commits (no network), `publish()` pushes the branch to `origin` (no force, no password prompt, passwords masked in errors). Front ends: `lgit git commit/push`, `/api/git/commit` (`paths`, `push` defaults to false), `/api/git/push`. The MCP tool `git_commit_and_push` is unchanged |
| | `chat_changes.py`, `memory_view.py` | Diff and Undo for an agent's chat turn, and the live step list (`track_step`, `live_diffs`: each finished edit step carries the diff of its files against the start of the turn); the `.agents/` overview for `lgit memory` and the Memory tab |
| | `tests/qa/`, `tests/evals/` | Test matrix that measures coverage by running things (CLI, HTTP/MCP, Playwright) and agent evals with coder_eval; CI: `test-matrix`, `agent-evals` |
| Projects | `registry.py` | This machine's project list |
| | `links.py` | Pick and lock the Overleaf project and notebook |
| | `remotes.py` | New Project's optional remotes (`lgit new`, `lgit remotes`, `/api/remotes/options`, `/api/projects/{name}/remotes`): create or pick GitHub, Overleaf, NotebookLM only on the author's confirmation, first sync, lock; repository visibility read live from GitHub, public to private only. No MCP tool |
| | `template_store.py`, `cli_templates.py` | Add (ZIP or Overleaf project, read only) and remove user templates: `lgit template`, `/api/templates`, Settings > Templates. No MCP tool |
| | `repo_layout.py` | Create and check the standard directory tree |
| | `language.py` | The paper's writing language (`en`, `vi`): the rule agents are given, the Vietnamese LaTeX packages |
| Accounts | `auth_manager.py` | Sign in to GitHub (through `gh`) and Overleaf; NotebookLM status |
| | `desktop.py` | Sign in with Firefox, pick a project folder |
| | `account.py`, `cli_account.py`, `web/account_routes.py` | The private repository `<login>/leafgit-config` shares the paper list and user templates between computers (`lgit account`, `/api/account`); created only after confirmation, refused unless private, downloaded content validated, nothing removed. No MCP tool |
| Installation | `server.py`, `updates.py` | Background server (`up`/`down`), check for and install new versions |
| Writing | `compiler.py`, `synctex_mapper.py` | Compile, map PDF ↔ source |
| | `spelling.py` | Spell check of the prose with `hunspell` (English, Vietnamese by word), the paper's own dictionary; `/api/spelling`, `lgit latex spell`; no MCP tool |
| | `scoped_edit.py`, `diff_hunks.py`, `diff_parse.py` | Edits within a selected range, per-hunk diffs; `diff_parse` splits a unified diff into per-file entries for the page's `openDiffModal` |
| | `agent_usage.py` | Usage-limit windows of Claude (stream `rate_limit_event`, session-only `statusLine`), Codex (`codex app-server`) and agy (`agy usage --json`); unknown is never 0% |
| | `agent_runner.py` | The Web UI runs `claude`/`agy`/`codex` for one turn (chat, editing a selection); when editing a selection, `claude` has no tools and the file changes only after the author approves |
| | `latex_tools.py` | LaTeX Workshop style: outline, problems from the compile log, word count, `\ref`/`\cite` keys, forward SyncTeX |
| | `latex_lint.py` | Checks of the unsaved editor buffer (braces, environments, `$`, unknown references, `chktex`) with fixes |
| | `ai_suggest.py` | Ghost-text suggestions while typing |
| | `bib_manager.py` | BibTeX, Scholar lookup |
| | `refs.py`, `ref_pdf.py`, `ref_sync.py`, `ref_query.py` (`cli_refs.py`, `web/ref_routes.py`) | PDFs of the references in `.ref/` (this computer only): recognising a PDF, draft and commit, fetching open copies, matching NotebookLM sources with the `.bib`, questions about references (4.8b) |
| | `claims.py`, `claim_check.py` | Whether the cited papers say what the sentences of the paper claim (4.8c) |
| | `agent_skills.py` | The agent's own skills for the chat's `/` menu (`GET /api/agent/skills?agent=`): frontmatter `name`/`description` only from the folders `global-skills/install-global-skills.sh` writes (and the paper's `.claude/skills` for Claude), size and count capped, no path or body returned; no MCP tool |
| | `skills_manager.py`, `core_skills/` | Locked Core skills (`core_skills/<category>/<id>/SKILL.md`, read recursively with their YAML frontmatter, old names kept as aliases), the paper's own `skills/` at any depth as the chat's worktree sees it, the skill block of one chat turn, TikZ figures |
| | `skill_files.py`, `web/skill_routes.py` | The tree of `skills/`: create, edit, move and delete (`/api/skill-files`, Web UI only) |
| | `review_parser.py`, `reviews_manager.py`, `review_check.py`, `revision_guard.py`, `cli_reviews.py` | Reviews cut into comments word for word; how each is answered, the author's agreement and the letter; whether the answers are true of the paper; whether an item may be edited now |
| | `orchestra.py`, `materials.py` | PaperOrchestra workflow, material store |
| | `notebooklm_bridge.py` | Cited question answering, source sync |
| | `plugins.py` | Choose the plugin version in use, update from PyPI / GitHub |
| | `sysinfo.py` | Version information for `lgit info` and `GET /api/system/info` |
| | `scaffold.py`, `zip_import.py`, `templates/` | Set up a new paper (`lgit new`, `/api/projects/new`, `/api/projects/new-zip`) from a template, an Overleaf project, a GitHub repository or a ZIP |
| Help | `help.py`, `guide.py` | What each command and skill does (`lgit help`, `/api/help`); `docs/USER_GUIDE.md` by section (`lgit guide`, `/api/guide`) |
| VS Code tab | `vscode_server.py`, `cli_vscode.py`, `web/vscode_routes.py` | Install, start and reverse-proxy code-server with LaTeX Workshop |
| | `issues.py` | Revision Tickets: files, statuses, conflict lock, rebuttal export |
| | `remote.py` | Remote servers: network scan, SSH tunnel, token, `lgit serve`/`connect` |
| | `relay.py`, `web/hosts.py` | Relay port on the laptop; the `/api/hosts` API shared with the app |
| | `scm.py`, `github_repo.py`, `web/scm_routes.py` | For the VS Code extension: files/diffs/history/branches by ref (`/api/scm/*`), repo/issues/PRs through the user's `gh` (`/api/github/*`, `gh` already signed in, no token stored) |
| | `vsix.py`, `vscode-extension/` | Plain JavaScript extension; the server packages the `.vsix` itself with zip (`/api/vscode/*`), no vsce or network needed |
| | `tikz.py` | Finds `tikzpicture`/`tikzcd`/pgfplots blocks in a `.tex`; compiles a single block to PNG for preview (routes `/api/tikz/blocks`, `/api/tikz/render`; interface in the `TIKZ AREA` block of `index.html`) |
| | `export.py` | Pack a zip for manual upload to Overleaf; read local references when NotebookLM is broken |
| Agent | `agent_sessions.py` | Work session log |
| | `chat_terminal.py`, `web/chat_terminal_routes.py` | A chat's native CLI session and its terminal: interactive commands, Remote Control |
| | `remote_bridge.py`, `model_pool.py` | Connect external agent sessions, model list |
| Base | `event_bus.py`, `fsutil.py` | Events, file locks, atomic file writes |

`tikz.py` runs `pdflatex -no-shell-escape` and `pdftoppm` with argument lists (no shell), in a temporary directory that is always deleted, with a 30-second limit, at most 2 compiles in parallel, and at most 200,000 characters of code. There is no MCP tool: the preview is only for Web IDE users and writes nothing into the repo.

`remote_bridge.py` holds standalone scripts as strings, which are written out elsewhere to run.

## 3. Where data lives

| Place | Content |
|---|---|
| `~/.config/leafgit` | `projects.yaml` (projects, Overleaf links, locks), `status/`, `notebooklm/`, `agent_sessions.db`, `events.jsonl`, `sync-*.lock` |
| `~/.config/overleaf-cli` | Overleaf sign-in session |
| `~/.local/share/leafgit` | Separate Firefox profile, `server.json`, `server.log` |
| `~/.config/gh`, `~/.gitconfig` | Yours; LeafGit shares them |
| In the repo: `.leafgit/sync_state.json` | SHA-256 hashes of the previous sync (not committed to Git) |
| In the repo: `.leafgit/resolve_draft.json` | Conflict choices saved by `lgit resolve` |
| `~/.local/share/leafgit/vscode/` | code-server, LaTeX Workshop, its settings and socket |
| `~/.config/leafgit/templates/` | The author's own paper templates |
| In the repo: branch `leafgit/overleaf-remote` | Overleaf snapshot, used as the merge base |
| On GitHub: `refs/leafgit/overleaf/<overleaf_id>` | The same merge base for a second computer; pushed after a verified sync, never forced, adopted only forwards |
| In the repo: `.paper_materials/`, `others/`, `skills/` | Materials, data, writing rules. Go to GitHub, not to Overleaf. |
| In the main checkout: `.ref/` | PDFs of the references (`pdfs/`), `inbox/`, drafts (`.tmp/`, forgotten after 24 h) and `index.json`. Go neither to GitHub nor to Overleaf |

The package contains no token, cookie or SSH key. dnf does not touch the folders in your home.

## 4. Main flows

### 4.1. Server and repo registration

1. `lgit up` runs `lgit ui` as a background process (its own session), listening only on `127.0.0.1`, and writes the PID and version to `server.json` (if the version differs, `up` restarts it; Python runs with `-P`). It does not use systemd and does not start by itself.
2. `lgit down` waits for every `sync-*.lock` before stopping, so a push is never cut off halfway.
3. `lgit register` only writes to `projects.yaml`: paths in the toolbox are the same as on the host.

### 4.2. 3-way sync (`lgit sync`)

```mermaid
sequenceDiagram
  participant G as Repo (your branch)
  participant S as SyncEngine
  participant O as Overleaf
  S->>G: backup commit
  S->>G: merge GitHub (if enabled)
  S->>O: download the whole project (zip)
  S->>G: write the snapshot to leafgit/overleaf-remote (from a temporary folder)
  S->>G: merge the snapshot into your branch
  alt conflict
    S-->>G: abort the merge, keep your files, report the file names
  else clean merge
    S->>O: send the changed files (with the "expected" content)
    alt Overleaf was edited in the meantime
      O-->>S: CHANGED_ON_OVERLEAF
      S->>S: download again, merge, retry (at most 2 more times)
    end
    S->>O: download again to verify
    S->>G: update the merge base and state
  end
```

One way: `lgit pull` (`mirror_pull`) makes the worktree match Overleaf after backing up; `lgit push` (`mirror_push`) reads Overleaf first and does not touch files that were edited or deleted there, unless `--force` is given. Whatever it did not do is reported.

### 4.3. Signing in with Firefox

```mermaid
sequenceDiagram
  participant U as LeafGit (toolbox)
  participant F as Host Firefox (separate profile)
  U->>F: flatpak-spawn --host firefox, open the sign-in page
  F-->>U: the user signs in; LeafGit reads the profile's cookies (shared home)
  U->>U: test them in a temporary directory before replacing the stored session
```

GitHub uses the device flow of `gh auth login`: LeafGit shows the code and you enter it at `github.com/login/device`. There is no token input field.

### 4.4. Picking and locking links

The list comes from the signed-in account itself. `link` only accepts an ID that is in the list, then locks it. LeafGit has no function that creates an Overleaf project or a notebook. Switching to a different Overleaf project deletes the sync state and the `leafgit/overleaf-remote` branch, because the old merge base describes another project.

| | Stored in | Follows Git? |
|---|---|---|
| Overleaf link + lock | The machine's `projects.yaml` | No |
| NotebookLM link + lock | `.paper_materials/notebooklm_config.json` | Yes |

### 4.5. Remote work over SSH

Laptop: `browser → relay 127.0.0.1:880x → ssh -L → LeafGit on the PC`. The relay answers only `/api/hosts/…` itself; all other HTTP, SSE and WebSocket traffic is forwarded to the PC with the token. Without a tunnel it returns 502 and never does the work locally instead. The relay keeps the same Host/Origin checks as `web/app.py` (a test compares the two).

- `lgit serve on` writes `<config>/server_token` (0600); with this file present, `lgit up` requires the token. `GET /?token=` exchanges it for an HttpOnly, SameSite=Strict cookie named after the port; the token is masked in logs.
- SSH: keys only (`BatchMode`, `StrictHostKeyChecking=yes`), commands run through `toolbox run -c <toolbox> lgit …`; names, addresses, users and toolbox names are strictly validated before they become arguments.
- State on the laptop: `remotes.yaml`, `remotes/<name>.*`.
- Web terminals run in tmux (`tmux -L leafgit`); only an explicit Kill ends a session. The token is not put into the terminal environment.
- The relay watches the tunnel and reconnects (backing off up to 60 s) until the user disconnects.
- Signing in for a server: `/api/hosts/{name}/login/{overleaf|notebooklm}` is answered by the laptop and not forwarded. Cookies travel over stdin (`lgit serve import-cookies`, `overleaf login --cookie -`) and are not stored on the laptop.
- `GET /api/host/folders`: browse folders on the server (folders only).
- No MCP tool adds, connects or removes servers.

### 4.6. Resolving a conflict

`sync_bidirectional` aborts the merge and records which side conflicted (`SyncReport.source`: Overleaf or GitHub). `lgit resolve` or the Web resolver reads the conflict from Git objects only and previews the result. Applying checks that the choices still match, backs up, downloads Overleaf again and compares, builds the merge commit in a temporary index, fast-forwards and runs a normal sync. If either side moved, nothing is applied. A choice settles only the conflicting hunks; other edits of both sides are kept. The Web resolver does not push to GitHub.

### 4.7. VS Code tab

`browser → /vscode/ (LeafGit) → unix socket → code-server`. `lgit vscode install` downloads versions pinned by sha256 in `vscode_server.py`. `POST /api/vscode/start` starts code-server on the active paper; it stops with the server that started it and with `lgit down`.

### 4.8. Chat and CLI Terminal

A chat turn always ends in a stored answer: a failure anywhere in the turn becomes a `⚠️` reply and a `remote_sync_turn` event with `error`, never a silent task. Non-streaming turns (`mode` `text`/`suggest`: editing a selection, ghost text, merge proposals) return only what the model wrote, so `agy`'s JSON envelope is unwrapped and a reasoning or tool summary is never used as their answer. Ollama turns send `options.num_ctx` from `ai_settings.json` (`ollama_num_ctx`, 0 = model default); `GET /api/agent/ollama/context` estimates memory against RAM/VRAM from `platforms.py`.

**Message queue and Steer** (`chat_queue.py`, routes in `web/app.py`; no MCP tool). A message written while a turn runs is stored per chat in `chat_queue.json` of the config directory (text, provider, model, effort, permission, worktree, skills, refs, attachments; never a token). Routes: `GET`/`POST /api/agent/sessions/{id}/queue`, `PATCH`/`DELETE /api/agent/sessions/{id}/queue/{item}` (edit the text or move it with `position`), `POST /api/agent/sessions/{id}/queue/{item}/steer`. Every change publishes a `chat_queue` event (`queue`, plus `started`/`steered`/`error`). When a turn ends normally (`_chat_turn` returns `True`: not failed, not stopped) `_guarded_chat_turn` starts the next item through `_start_queued`, which saves the user message and launches the turn like the dispatch route and only then takes the item out of the queue: a held session, a lost skill, an error or a killed server leaves it at the front. `turn_counts` and `RunRegistry` tell whether a turn is active, so the queue never starts a second process on a native session. Claude chat turns run with `--input-format stream-json --replay-user-messages`: the first prompt is the first stdin line (no argument size limit for the message), and `LiveInput` (`agent_stream.py`) keeps stdin open for steers, counts the `isReplay` echoes and closes stdin at the first `result` with no echo missing (or `STEER_ECHO_GRACE` seconds after a result whose echo never comes). Steer answers `{status, mode}`: `live` writes the message to the running Claude turn (saved as a user message of that turn, `steered` in the event); `restart` (Codex, Agy, Gemini, Ollama) stops the turn as Stop does, keeps its partial reply and starts the message at once (`restarting`); a closed stdin leaves it queued (`status` `queued`); with nothing running it starts as the next turn (`started`). Codex still runs through `codex exec`; `turn/steer` of `codex app-server` is a possible follow-up.

Each chat keeps a native session per provider (`native_sessions` in `agent_sessions.db`). An interactive command, `/remote-control` or Connect Remote opens the terminal `native_<provider>_<uid>` on that session (`POST /api/chat-terminal/run`); text is typed only when the input box is visibly empty. One writer per session: the chat answers 409 while that terminal is alive, and the terminal is refused while a chat turn runs. `/leafgit-remote` (Claude) asks before installing its command and hooks.

**Model lists.** `ModelScanner` (`model_scanner.py`) probes every agent CLI and Ollama; a full scan takes 10-15 s, so the real server starts one at start-up (`create_app(warm_scanner=True)`) and `GET /api/agent/scanner?wait=false`, which the page uses, never waits: it answers the last result (`stale` when older than the 5-minute TTL, a fresh scan then runs in the background) or `loading` with no providers. Only one full scan runs at a time; `refresh=true` (the picker's Refresh) waits for a new one. Ollama alone is looked at again after 10 s (30 s while its daemon is off). The page loads the scan right after it loads, and every dropdown that picks a model (chat picker, popup chat, Edit with AI, terminal pre-launch, AI-suggest bar, Ollama context) shows "Loading models…" until it has the answer and lists the same providers (all but Missing CLI) from it.

### 4.8a. Merging a worktree into main (`worktree_merge.py`, `web/worktree_routes.py`)

**Merge all** (`POST /api/worktrees/{id}/merge`) merges the whole worktree branch after `validate_merge`. **Merge selected** lets the author pick files and hunks: `GET /api/worktrees/{id}/merge-preview` lists the committed changes since the merge base with `main`, a hunk being one difflib group with `HUNK_CONTEXT` lines of context, each marked `in_main` (`main` already has it) or `conflict` (it does not merge with `main`'s own edits). Added, deleted and binary files and mode changes are whole-file only. `POST /api/worktrees/{id}/merge-selected` takes `{path: "all" | [hunk ids]}` plus `expect_head`/`expect_main` from the preview and refuses, writing nothing, if either side moved, the worktree has uncommitted edits, `main` has uncommitted edits in incoming paths, or a chosen change conflicts. Taking everything while `main` touched none of the files is a whole-branch merge; any other pick is built as one single-parent commit in a private index (`GIT_INDEX_FILE`), so what was left out stays in the worktree and a later preview shows the merged hunks as `in_main`. Conflicts are settled per region: `conflict_segments` runs `git merge-file --diff3` with 31-character markers (so a line of `=======` in the paper is not taken for one) and splits the result into text and regions; `resolve_segments` takes one choice per region (`ours`, `theirs`, `both`, `both_theirs_first`, `base`, or `custom` text without markers). `merge-preview` lists the regions of each conflicting hunk or whole file, and `merge-selected` takes `resolutions` (`{path: {"<hunk id>": [choices]}}`, `{"regions": [...]}` or `{"take": "ours"|"theirs"}`), merging the chosen hunks into `main` one after the other. For Update from main, `GET /api/worktrees/{id}/conflicts` lists the regions of every unmerged file (ours is the worktree) and `POST /api/worktrees/{id}/resolve-regions` writes the choices and commits once nothing is left. **Uncommitted work in `main` (1.31).** Every merge path (`merge_to_main`, `merge_selected`, `GitManager.merge_branch` behind `/api/git/merge-branch`) builds the merged commit without touching a file (`git merge-tree --write-tree` + `commit-tree -p old -p branch`, or `_commit_plans`) and then calls `_land(root, old, new, local_resolutions, pending)`. That commit is only the tree to land: no ref points to it. `_land` writes the difference between `old` and `new` into the checked-out files, leaves `HEAD` and the branch at `old`, and keeps the author's uncommitted edits, staged changes and untracked files: it never commits, stashes (the stash stack is shared) or discards them. `changed` = paths differing between the commits; `local` = those `changed` paths `main` has edited (working tree or index against `old`, or an untracked/ignored file in the way of an incoming file). Paths outside `changed` are never touched. For each `local` path, ours (the disk file in clean form via `hash-object --path`), base (`old`) and theirs (`new`) are merged with `conflict_segments`; a text conflict is settled per region (`resolve_segments`) or by a whole side, and a deleted, binary or `filter`-attributed (Git LFS) file takes a whole side. Nothing is written while a conflict is unsettled: the routes answer 200 `{"merged": false, "local_conflicts": [{path, fingerprint, regions, whole_file, local_deleted, incoming_deleted, binary}]}` and the page opens the diff popup (`#localMergeModal`); the request is sent again with `local_resolutions` (`{path: {"take"|"regions", "fingerprint"}}`), the fingerprint being a hash of the ours and theirs blobs so an edit made while the popup was open is asked again. `_land` refuses up front (no write) when `main` is mid-merge, rebase or cherry-pick or has unmerged entries, when a `local` path is a folder or link, or when an incoming file needs a folder where `main` has a file. The move is: back up the disk content of each `local` file under `.git/leafgit/merge-backup/<UTC time>/` (kept only for files that were overwritten, the folder is removed when empty), put each `local` path back to `old`, `git read-tree -m -u old new` (the two-tree form keeps unrelated index entries), `_unstage` (`git --literal-pathspecs reset -q old` on the paths that landed, read NUL-separated from stdin) so they show as unstaged changes while `main`'s own staged files stay staged, then write the planned content. A failure after the first write rolls back (each changed path back to `old`, then the local files) and raises `WorktreeError`. A `local` file that was staged ends up as an unstaged change. `validate_merge` therefore has no error for a dirty `main`: `checks.main_clean` is true when the merge touches no uncommitted path, and it adds `main_local_files`, `local_conflicts` and `main_dirty_count`; `merge-preview` adds `main_dirty_files` (`{path, touched}`) and `main_local` per file. **No commit on `main` (1.31.1).** A merge only writes files; `main`'s history changes only when the author commits. Each merge is noted in `.git/leafgit/pending-merge.json` (`{"merges": [{branch, what, into, message, base, files, incoming, full, at}]}`, written with `atomic_write_text`, read as untrusted: shas and paths are validated, a bad row is dropped). `base` is `main`'s commit the files were written on, `incoming` the blob each landed path got from the merge, `full` the branch commit when the whole branch was merged (None for a selection). A later merge of the same branch takes those blobs as the 3-way base of its landed paths (`_pending_blobs`), so newer worktree work lands on top of the uncommitted merge instead of conflicting with it, and merging again before the commit lands nothing. `pending_merge` (read-only; in `/api/git/status` as `pending_merge`) lists the rows' files that are still uncommitted and the message to offer ("Merge worktree intro into main"); the Git tab ticks only those files and fills the message once, both editable. `GitManager.commit` (the Git tab, CLI and sync's `auto_backup`) calls `record_merged_commit(root, before)` after it commits: a row none of whose files is uncommitted any more is done, and when it was a whole-branch merge, history changed its files since `base` (they were committed, not put back) and `HEAD` does not contain `full` yet, `HEAD` is made again with the same tree, message, author, committer and dates plus `full` as one more parent (`commit-tree` + `update-ref` from the commit just made), so Git sees the branch as merged. A commit made in a terminal is ordinary; the next LeafGit commit records the rows it completed. `merge-preview` marks parts that `main`'s uncommitted files already hold as `in_main` (`_mark_in_files`, from the disk content) and lists files held whole in `held_uncommitted`, which the picker leaves out. No MCP tool may merge into `main` or settle a conflict.

### 4.8b. PDFs of the references (`refs.py`, `ref_pdf.py`, `ref_sync.py`, `ref_query.py`)

- **Identity.** A reference is its DOI, arXiv ID or title; the citation key is only a label. `RefStore.find` therefore finds a PDF after a key changed by any route, and `realign` renames the file and the index entry.
- **Store.** `.ref/` is in the main checkout (`git_common_dir`), shared by all worktrees. It is kept out of Git by `.gitignore` and by `.git/info/exclude` (for branches without that line), out of Overleaf by `IGNORED_DIRS`, and `lgit repo check` reports an error if it was committed. `index.json` is written under a `FileLock`; one that cannot be read counts as empty and its PDFs are offered again as new files.
- **Recognising (`ref_pdf.py`).** `pdftotext` and `pdfinfo` read the first two pages with a time limit. A DOI in the text may be that of a cited paper, so nothing found is believed until the looked-up title stands at the top of page 1 (`title_on_page`). DOIs introduced as the paper's own ("Digital Object Identifier") come first. Without a match the author gets a draft to fill in, `verified` false.
- **Draft and commit.** `draft()` copies the file to `.tmp/<sha256>.pdf` and proposes `attach` (DOI or arXiv ID and title match an entry), `suggest` (title only), `new` or `duplicate`; it writes nothing else. `commit()` files the PDF and, for `new`, writes the entry through `BibManager.add_or_rename_entry`. Publishers stamp each download, so a duplicate is found by the paper as well as by sha256.
- **Fetching (`pull`).** URLs come only from arXiv, OpenAlex and Semantic Scholar, never from the `.bib`. `download()` takes https only, checks every redirect and refuses addresses that are not public, and caps the size while it streams. LeafGit signs in to no publisher.
- **NotebookLM IDs.** Each source in `synced_sources` of `.paper_materials/notebooklm_config.json` (committed) carries `cite_key` and `doi`. `link()` matches by stored key, `[citekey]` in the title, DOI, arXiv ID or URL, then an unambiguous title; what stays unclear is the author's to say (`POST /api/refs/link`). `sync()` renames sources whose key changed, uploads PDFs as `[citekey] Title`, and never uploads one the notebook already has. Opening the References tab matches the IDs only (`upload: false`), at most every ten minutes. A failed upload is retried only when the author asks.
- **Long work** runs in `ref_sync.JOBS`: at most one pull and one sync per paper, in a thread, reported by `refs_updated` events; a start during a run makes it run once more.
- **Asking (`ref_query.py`, MCP `ref_query`, `lgit ref ask`).** An agent gets answers, not papers. In this order: the same question about the same sources from `.ref/answers.json`; `notebooklm ask -s <source>` with a length limit, its `[1]` markers turned into citation keys and the `cited_text` behind them kept as `evidence` (statements with numbers first); passages of the PDFs here. `each=True` asks every paper alone, `AT_ONCE` = 4 at a time, because NotebookLM reads one paper closer than several; what is not ready after about 40 s is `pending` and kept for the next call. A passage is at most 450 characters with its page, about 1,500 characters for one paper and 3,000 for several, chosen by the rarest words of the question. `mode="verify"` uses the PDFs, and NotebookLM's search for a paper without one here. PDFs are read with `pdftotext -raw`: tables stay in rows, and a line that ends in a hyphen is not joined with the next, which would turn "10-" and "20" into "1020". Without a question the result is a card per paper, NotebookLM's own source guide (it costs no question), kept as one file per source in `.paper_materials/ref_cards/` so that two computers do not conflict. `ref_list` gives one line per paper from its card or, without one, its abstract (`RefQuery.about`; not for lists of more than 50, and it waits at most 20 s), so that an agent knows the field before its first question and need not ask every paper what it is about.
- **Searching (`ref_search`, `lgit ref search`).** `notebooklm source search` returns passages word for word in about 5 seconds and asks no question. Up to three named papers are searched in their PDFs instead, which gives the page.
- **NotebookLM is the agent's tool.** LeafGit prescribes no order of questions, no form of answer and no plan for the text. `notebooklm_query` is for thinking (where papers disagree, what they assume, what speaks against a sentence), `ref_query` and `ref_search` for facts. One skill, `notebooklm-query-protocol`, describes this with examples; the MCP server's `instructions`, `agent_context.py`, `AGENT.md` and the literature step of PaperOrchestra say it in a few sentences. Only two rules are left, and both are about the result: nothing about a paper from memory, and `ref_check` finds nothing wrong. Clients that load tools only by name otherwise pick `read_cited_paper`. That tool gives the abstract (or the card) and sends the PDF text only with `full_text=True`, or when neither is known.
- **Going on from an answer.** NotebookLM keeps one conversation per notebook, shared with its web page, so the questions of LeafGit show there, and those of several agents mix. Therefore an answer has an `id`, and a question with `after=<id>` is sent with the last `MAX_TURNS` questions and answers of its own thread, as far as `ASK_BYTES` leaves room; it also stays with the same papers. Questions of `ref_query` and `ref_check` are written to stand alone. Answers are kept in `.paper_materials/notebooklm_cache.json` with NotebookLM's numbers for the Web UI; agents and the CLI get them as `[citekey]` (`NotebookLMQueryResult.named`). LeafGit never passes `--new`, which would delete the conversation. Questions take up to a minute; they wait neither for each other nor behind the project's lock.
- **Citation check (`verify_citations`).** `citations()` reads the `.tex` files as LaTeX does: comments, verbatim text, `\citestyle` and the like are no citations, and `\nocite{*}` uses every entry. Missing keys come with file and line (`missing_at`).
- **MCP:** `ref_list`, `ref_query`, `ref_search`, `ref_check`, `ref_draft_pdf` (DOI, arXiv ID, or a PDF inside the paper) and `ref_commit_pdf` (`added_by: agent`, a locked `.bib` is refused). No tool deletes a PDF, ties a source to an entry, creates a notebook or accepts a sentence.

### 4.8c. Do the papers say so? (`claims.py`, `claim_check.py`)

However an agent asked NotebookLM, LeafGit checks what it wrote.

- **What is checked.** `claims_in()` finds the sentences with a `\cite`, and the sentences with a number that follow, in the same paragraph, on a citation of exactly one paper: that is where writers put most numbers. Sentences about the writers' own work ("we", "our", "chúng tôi") do not follow on, and tables and formulas are left out. A sentence that cites three papers is checked against each.
- **Two judges.** NotebookLM gets up to 20 numbered sentences of up to 12 papers in one question (fewer when they are long, because it refuses a question of more than about 5,300 bytes, or 4,300 of Vietnamese: `ASK_BYTES`; a refused one is asked in halves), four questions at a time, and says SUPPORTED, GENERAL, PARTLY, CONTRADICTED or NOT FOUND, with a quote. LeafGit believes a SUPPORTED only when that quote is in the text of the source and so is every number of the sentence. A sentence without a verdict is asked about once more.
- **Whose words.** `copied_from()` compares a sentence that is right with the text of the paper, on this computer: `COPIED_RUN` words in a row, or two thirds of the words of a longer sentence in the order of one passage, make it `copied`. Quotation marks and the paper's title are no copy. Sentences without a citation or number are compared too (`Claim.aside`), with every paper that their paragraph cites; NotebookLM is not asked about them, and they are not counted as right.
- **Verdicts.** `contradicted`, `not_found`, `overstated`, `unproven` and `copied` have to be corrected; for `not_found`, `closest` names another reference that seems to be meant. `uncited` (a follow-on sentence that the paper says nothing about) is only pointed out. `unchecked` has no source in the notebook.
- **Kept** per source in `.paper_materials/claim_checks/<source id>.json`, which goes to GitHub, under a hash of the sentence and the place of the citation in it. Only new or changed sentences are asked about, and a verdict does not depend on the file or the line.
- **Accepting.** The author keeps a sentence with a reason, in the Web UI (`POST /api/refs/claims/accept`) or a terminal (`lgit ref accept`). There is no MCP tool for it, `write_latex_file` refuses the verdict files, and one that an agent changed by itself during a chat turn is put back: LeafGit knows its own by their sha256 in `.leafgit/claim_checks.json`, and trusts the committed ones (`is_ours`). As with tickets, this does not hold back an agent with a shell in a terminal.
- **The gate (`literature_gate`).** `PaperOrchestra` refuses the Writing and Refinement prompts, and the improving review that leads to Refinement, while a sentence has to be corrected or is still being checked (it waits `GATE_SECONDS`). It holds only for a paper with a linked notebook, and opens with a note when NotebookLM cannot be reached. Compiling, Git and sync never look at it.
- **How well it works** is measured with `tests/qa/claims/` (148 labelled sentences about seven public papers) on a real notebook; results are in `qa/RUNS.md`.

### 4.9. AI suggest

`POST /api/ai/suggest` (cancel: `/api/ai/suggest/cancel`), Web only and off by default. It sends at most 2000 characters before and 500 after the cursor to the chosen CLI, run without tools (Claude) or in a read-only sandbox (Codex, agy) from an empty temporary directory; one request at a time, 2 s apart, 20 a minute, 30 s timeout.

## 5. MCP server

73 tools. Configure clients with `lgit mcp-config`; add `?agent=<name>` so the log records the right agent.

| Group | Tools |
|---|---|
| Projects and files | `list_projects`, `list_project_files`, `switch_project`, `read_latex_file`, `write_latex_file`, `grep_project`, `compile_project`, `check_repo_layout`, `init_repo_layout`, `latex_outline`, `latex_problems`, `latex_word_count` |
| Git and Overleaf | `export_zip`, `git_status_and_diff`, `git_commit_and_push`, `git_worktrees_status`, `sync_3way`, `sync_pull_overleaf`, `sync_push_overleaf`, `daemon_sync_once`, `check_worktree_parity` |
| Revision tickets | `leafgit_issue_list`, `leafgit_issue_get`, `leafgit_issue_create`, `leafgit_issue_submit_fix` |
| Scoped edits | `get_scoped_edit_task`, `apply_scoped_edit` |
| References | `list_references`, `normalize_references`, `enrich_bib_metadata`, `verify_citations`, `read_cited_paper`, `ref_list`, `ref_query`, `ref_search`, `ref_check`, `ref_draft_pdf`, `ref_commit_pdf` |
| NotebookLM | `notebooklm_status`, `notebooklm_query`, `notebooklm_sync_sources`, `notebooklm_delete_source` |
| Reviewer | `ingest_and_parse_review`, `create_review_scoped_edit`, `apply_reviewer_revision`, `update_review_item`, `review_check`, `resolve_review_item`, `export_rebuttal_letter` |
| PaperOrchestra | `orchestra_status`, `orchestra_get_materials`, `orchestra_get_stage_prompt`, `orchestra_save_outline`, `orchestra_register_figure`, `orchestra_record_review` |
| Skills and figures | `list_paper_skills`, `get_paper_skill`, `save_paper_skill`, `create_and_compile_tikz_figure` |
| Agent sessions | `log_agent_session`, `get_session_context`, `get_session_handoff`, `compact_session_context`, `update_session_pins`, `bind_remote_session`, `push_remote_turn`, `poll_pending_prompts` |

PaperOrchestra's stage follows the agent: `orchestra_get_stage_prompt` for a stage (and `orchestra_save_outline`, `orchestra_register_figure`, an improving review) moves the pipeline forward to it and never back; only a reset goes back. The stepper and the `@skill` suggestions read that stage.

No tool creates, links or unlocks an Overleaf project or notebook, approves a ticket, agrees to the direction of a revision or resolves a conflict.

Prompts: `leafgit-remote`, `leafgit-scoped-edit`, `leafgit-revise`, `leafgit-notebooklm-research`.

### Core skills, `@skill` and Auto-Fix guardrails

- **Core skills** ship in `leafgit/core_skills/` as `<category>/<id>/SKILL.md` (`00-grounding` to `10-leafgit-thesis`). `skills_manager.load_core_skills()` reads them once, with `name` and `description` from the frontmatter and the category from the folder. A `LEAFGIT.md` beside a skill is appended to it: LeafGit's own rules (never create a notebook, figures in `images/`) kept apart from the skill text. `SKILL_ALIASES` keeps the names used before 1.29 (`ieee_conference`, `notebooklm_research`, `tikz_diagram`). Core skills are locked: the Web API, CLI and MCP refuse to save or delete them. **Skill auto** (`skill_auto.py`, `skill_auto` in `ai_settings.json`, off by default) picks up to three skills for a chat message from its words and the state of the paper, by rules and without a model. The chat sends `skill_auto: true` with a message, and the server decides when the turn starts; `POST /api/skills/auto` is the preview, `lgit skills auto|pick` the terminal's way, and `list_paper_skills(task=...)` the agents'. `GET /api/skills` returns `id`, `name`, `description`, `scope`, `locked`, `category`, `path`.
- **The paper's skills** have one source for every front end: `SkillsManager.at(repo, worktree_id)`. A worktree starts with a copy of main's `skills/` that is soon out of date, so its file counts only where the worktree changed it and main does not hold the change yet (`worktree_merge.unmerged_files`). Everything is read from disk on each call (parsed again when mtime, ctime, size or inode change). Creating and saving always writes to the workspace, for the author and for an agent's `save_paper_skill`, so it reaches main with the merge: a file in protected main would be put back at the end of the turn. `skill_files.py` refuses links, unsafe names, names of Core skills and entries that are only partly merged; a save carries the hash of the version that was opened (409 when the file moved on), and a deletion names the files the author agreed to lose.
- **Live skills**: `skills/` is changed by editors, agents and Git, which `EventBus` does not see. The page asks for `GET /api/skills?worktree=` every 3 seconds while the Skills tab or the `@` menu is open and redraws only when the answer differs.
- **`/` and `@` in the chat box**: `@` lists LeafGit's skills (`GET /api/skills`) and makes chips; `/` lists the agent's own skills (`GET /api/agent/skills`, `agent_skills.py`) and, at the very start of a message, its CLI commands, and writes `/name` into the text (MN01).
- **`@skill`**: `POST /api/remote-sync/dispatch` takes `skills: [{id, mode: once|pinned}]`. Unknown names are refused with 404 before anything starts; more than 12 give 400. `SkillsManager.turn_context()` builds one block that `_chat_turn` adds to the turn's instructions (`system_prompt`), after `split_command`, so `/` commands route as before: Claude gets it with `--append-system-prompt` (a resumed chat does not keep a copy per message), Ollama in the system message, Codex, Antigravity and Gemini ahead of the message in their single prompt argument, whose total size `run_agent` checks against `MAX_ARG_BYTES`. It is never saved as the author's message; a queued prompt for a native session (`run: false`) still carries it in front of the text. The server publishes `skill_injected` (skills, modes, `estimated_tokens`), shown in the Execution Stream, and warns when a local model (`ollama`) gets more than 2. Pinned skills live in the browser, per chat and worktree. `GET /api/skills/suggest` gives one to three skills for the PaperOrchestra stage or the worktree's name.
- **Auto-Fix** (`revision_guard.check_autofix`): refused for a Needs Exp item until a new or changed non-empty file appears in `.paper_materials/02_experimental_logs/` (the matrix keeps a signature of the logs from when the item was flagged, so setting the status back by hand does not unlock it), for a Target Span that is empty, `TBD` or not in the paper (`file:Lstart-Lend`, `\section{..}`, `\label{..}`), for rebuttal-only items and for items not open. The same check runs in `POST /api/reviews/{file}/auto-fix` (409 with `code`) and in the MCP tool `create_review_scoped_edit`. `GET .../matrix` returns the verdict of each row for the button; `PATCH .../items/{id}` sets a Target Span. No MCP tool may skip it.

### Revising after reviews (`review_parser.py`, `reviews_manager.py`, `review_check.py`)

- **Reading.** `split_review()` looks only at the form (headings, numbers, bullets, paragraphs) and gives comments and remarks per reviewer; every word is in one of them. What a comment is about (`concern`), its weight and how it is answered (`action_type`) come from an agent through `update_review_item`, or from the author. Until then an item is `unread`. Reading a file again keeps what is known. A comment can be cut in parts, which together must be the reviewer's words.
- **The author's word.** `approve()` (Web UI, or `lgit review approve` in a terminal; no MCP tool) stores a hash of way and plan in `approved`. `needs_approval()` asks for Major comments, experiments and rebuttals, and again when the plan changes. Only the author can turn an experiment into something else. `write_latex_file` refuses the table files. As with tickets, this does not hold back an agent with a shell.
- **What changed.** An item has `changes` and `removed`: passages of the .tex files, any number of them. `require_changes()` holds them against the submitted version (the active submission, else the commit at which the review was read) and the paper now, both when they are recorded and when the letter is checked. Their section and page are looked up for the letter, never stored.
- **Where a comment stands** (`item_state`) is worked out each time from the paper as it is, never stored: `open`, `worktree` (changed there only), `fixed`, `done`, `resolved`, `closed`. `done` needs an agent's check (`verify()`, MCP `resolve_review_item`) that belongs to exactly this answer (`answer_key`). `closing_problems` refuses it unless the author agreed where needed, the letter check finds nothing, every request is in the reviewer's words and its answer in the paper, at least one answer is in a passage changed for the comment, new numbers have a source, an experiment has a new log and the citations hold. Resolve by word, Close, Reopen and Delete belong to the author (Web UI or terminal, no MCP tool); after Reopen the same answer cannot close it again. The skill is `revision-closing-check`.
- **`check_reviews()`** judges facts only, never style: a score for style would teach agents to write to a pattern. The letter can always be exported; what is open is marked in it. Nothing else (compile, Git, sync) looks at the check.
- Tables from before 1.36 have no `concern` key: they are shown and exported as they are, and never ask for agreement.

### What a worktree still has to merge (`worktree_merge.py`)

`worktree_diff` and `merge_state` compare the files on disk, not the commits, since a merge writes main's files and commits nothing. `_left_of_file` does a 3-way merge in memory (from what an earlier merge brought, else the merge base): equal to main's file means nothing is left; otherwise the patch shows only the rest. A conflict or anything Git cannot read counts as left. The page asks every 3 s while it is seen and draws only when the answer changed.

### Context of a chat (`context_meter.py`)

One small file per chat in `status/context/`, written from every model call of a chat turn and from the status line of Claude's terminal; the event `agent_context` carries it to the page. The size is the last call's input with cache reads and writes, never the sum of a turn. The window comes from what Claude or Codex reports, and is unknown until then.

### `?` review items and `!` tickets in the chat (`chat_refs.py`)

- The composer lists them with `GET /api/agent/refs?kind=review|ticket&q=` (the IDE's active worktree, fuzzy match on id and text) and turns a pick, or a typed full id and a space, into a chip for one message. `?` and `!` open only at the start of the message or after a space.
- `POST /api/remote-sync/dispatch` takes `refs: [{kind, id}]`. `_ref_context` resolves them with `chat_refs.resolve_refs`: once at dispatch (ids the paper does not have become `warnings` and are not sent; `refs_attached` is published) and again inside `_chat_turn` after the chat's turn lock, so a queued message reads the latest state. They are looked up in the turn's worktree, then in the paper's main folder (a worktree made for the chat holds only what was committed, and the report-back tools work on the main folder). The block joins the turn's instructions like a skill block (a queued native prompt carries it in front of the text) and quotes reviewer and ticket text as data.
- Reading only. Ticket blocks name `leafgit_issue_submit_fix`, review item blocks `update_review_item` and `resolve_review_item`.

### Global skills (`global-skills/`)

Besides the per-repo skills (`skills/`), the package has 7 shared skills for paper-writing agents. `install-global-skills.sh` installs them into the home folder (`~/.agents/global-skills/`, symlinked into the skill folders of Claude Code, agy, Orca and Hermes). `critical-peer-reviewer` relies on the warnings of `compile_project`, including `Overfull \hbox`.

### Updates

1. Opening the Web UI makes LeafGit ask for `releases/latest` (at most once a day) and show a dot. The Web UI does not install anything.
2. `lgit update` in a terminal: downloads this install's package (RPM, `.deb` or macOS), checks the sha256, stops the server, installs with `sudo dnf`, `apt-get` or `installer`, starts the server again.
3. Then `lgit update` upgrades the `texlive*` packages with `sudo dnf upgrade` (`--no-tex` to skip). TeX Live is not pinned; the daily check records the number of waiting packages for Settings to show.

## 6. Safety rules

### 6.1. Paper data

- Always make a backup commit before syncing; abort the merge on conflict.
- Delete on Overleaf only the files that an earlier sync had merged here and that have now been deleted here.
- A document is written only while it still matches the copy just downloaded. Images and deletions are checked with a download right before, so a gap of a few seconds remains.
- A write is trusted only after downloading again and comparing.
- Not sent to Overleaf: Git-ignored files (except PDF figures that are `\includegraphics`'d), `others/`, `.ref/`, `.paper_materials/`, `skills/`, `AGENT.md`, `AGENTS.md`, `CLAUDE.md`. If Git cannot read the repo, it stops and sends nothing.
- Text files over 2 MB are skipped and named.

- Only a person applies a conflict resolution: the CLI needs a terminal, and there is no MCP tool.
- A new paper from a ZIP is size-limited; unsafe paths and links are refused, and agent instruction files, `latexmkrc` and dot files are left out and reported.

### 6.2. Isolation

- A Toolbx is **not a sandbox**. The Web IDE, its terminal and LaTeX compilation have the same rights as your user over your whole home, and agents in the same toolbox can also read the sign-in sessions LeafGit stores.
- Updates: the sha256 and the file both come from GitHub and the RPM is not GPG-signed, so whoever can create a release can run their code as root in the toolbox once you type your password.

### 6.3. Web and MCP

- The VS Code extension (`vscode-extension/`) only calls the server's `/api/*`, with the token in SecretStorage (header `x-leafgit-token`). `/api/scm/*` takes refs and paths from the client, so it validates them: a ref must point to a commit and not start with `-`, a path must be inside the repo and outside `.git`. The routes only read, switch/create branches and create issues/PRs; there is no discard, delete or `push --force`, and no matching MCP tool. Creating an issue/PR publishes text, so the extension asks for confirmation first.

- `LEAFGIT_AUTH_TOKEN` (if set) protects `/api/*`, `/mcp`, `/mcp/*`; WebSockets check the token and `Origin` themselves.
- **Networks** (`mesh_share.py`, `Gate`, the outermost ASGI layer): this computer, Tailscale and ZeroTier are let in without a token; every other network is refused until the author shares it, and then needs the token in `lan_share_token` (link, QR code, then a cookie). A connection is judged by both of its addresses and the interface names. `GET/POST /api/remote/share`, `lgit serve share [on|off]`.
- State-changing requests from another origin are rejected. Without a token, unknown host names are rejected (`LEAFGIT_ALLOWED_HOSTS`).
- The link lock is a guard against mistakes, **not access control**: a process that can write your files or call the Web API can still unlock.

- code-server runs with `--auth none` on a 0600 socket in a 0700 folder, so every route to it must keep the `/api` checks (the HTTP middleware covers `/vscode`, the WebSocket calls `_websocket_allowed`). The token, cookie and `Authorization` header are stripped from forwarded requests and its environment. Its port proxy stays on for the PDF viewer, so a local web app opened through it runs on LeafGit's origin. Workspace trust stays enabled. `lgit vscode install`/`remove` need a terminal and confirmation; the Web UI and MCP cannot run them.
- The chat terminal has no MCP tool.
- A locked file (`ProjectConfig.locked_files` in `projects.yaml`, `file_locks.py`, `POST /api/bib/lock`, `lgit bib lock|unlock|locks`) is a guard against AI agents only: the editor, the Reference Manager and Overleaf sync pulls still write it. Only a person locks or unlocks (the Web UI, or a terminal for `lgit bib unlock`); there is no MCP tool for either, and `list_references` only reports `locked`. Every MCP write (`write_latex_file`, `normalize_references`, `enrich_bib_metadata`, `apply_reviewer_revision`, `apply_scoped_edit`, `create_review_scoped_edit`, `create_and_compile_tikz_figure`, `save_paper_skill`) and every scoped-edit route (create, propose, accept) refuses it. A chat turn reads the locks at its start, names them in the agent context, and `chat_changes.record(..., locked)` puts a changed locked file back at the end (the card says "Locked by you, put back"), so unlocking mid-turn does not help. Claude terminals that LeafGit opens get `permissions.deny` rules `Edit(<abs path>)`/`Write(<abs path>)` for each locked file in the main checkout and every worktree, passed with `--settings` (the author's `~/.claude/settings.json` is never edited). The lock cannot stop an agent that writes with its own tools in a terminal LeafGit did not open; the put-back in chat and `lgit bib` refusals without a terminal are the other layers.
- Protect main (`ProjectConfig.protect_main_branch`): an editing turn runs in its own worktree, and at its end the guard (`agent_context.MainWatch`, `revert_main_leaks`) puts back what changed in the main folder since the turn started. It keeps LeafGit's own state (`.agents/`, `.paper_materials/`), the files of a commit that landed on `main` meanwhile (a sync, or the author's commit), and what the author changed through the Web IDE meanwhile (a save, or a merge, which since 1.31.1 writes into `main`'s files without a commit): while a turn watches main, every state-changing `/api/*` request except `/api/agent/` and `/api/mcp/` snapshots main before and after (`author_changes_middleware`) and takes the difference into the turn's starting point (`author_changed`). Changes made outside the Web IDE during the turn cannot be told apart from an agent's and are put back; a copy of each stays in `.leafgit/put-back/<chat>-<time>/`, which the warning names.
- Web lookup: every chat and terminal permission level lets the agent read the web. Claude's allowlists (`_CLAUDE_SAFE_TOOLS` for Accept edits and Approve for me, `_CLAUDE_READ_ONLY` for Ask and `/leafgit-ask`) carry `WebSearch,WebFetch`, because `claude -p` refuses whatever is not listed; Codex chat turns and terminals get `-c web_search="live"` (its own search tool, outside the shell sandbox). The selection editor and ghost text (`text`, `suggest`) keep `--tools ""`.

## 7. Environment variables

| Variable | Effect |
|---|---|
| `LEAFGIT_CONFIG_DIR` | Configuration directory (default `~/.config/leafgit`) |
| `LEAFGIT_AUTH_TOKEN` | Turns on authentication for the API and MCP |
| `LEAFGIT_ALLOWED_HOSTS` | Host names accepted when there is no token |
| `LEAFGIT_APP_DIR` | Server state directory (default `~/.local/share/leafgit`) |
| `LEAFGIT_DEVICE_NAME` | Machine name when working across devices |
| `LEAFGIT_GIT_CREDENTIALS` | File that stores Git credentials |
| `GH_CONFIG_DIR`, `NOTEBOOKLM_HOME` | Where the GitHub and NotebookLM sessions are stored |
| `LEAFGIT_URL`, `LEAFGIT_ORCA_URL`, `LEAFGIT_ORCA_TOKEN` | Connect the agent bridge and Orca |
| `LEAFGIT_SCHOLAR_PROXY`, `SEMANTIC_SCHOLAR_API_KEY` | Literature lookup |

## 8. Testing and release

- `ruff check .`, `ruff format --check .`, `mypy leafgit`, `pytest` (100% coverage of `leafgit/` is required).
- `tests/e2e_playwright.py` runs the real Web IDE with `pdflatex`.
- External services (`overleaf`, `notebooklm`, `gh`, Firefox, `zenity`, `dnf`) are faked in tests.
- CI builds the RPM, installs it for real on the `fedora-toolbox:45` image, runs `lgit up`/`down`, then `dnf remove`. It does the same with the `.deb` on Ubuntu and Debian images and with the package on macOS runners; on Windows only the installer's files and its setup script (against a fake `wsl`) are tested, as hosted runners have no WSL2.
- Branches: work in a worktree (not pushed) → `dev` → PR into `main`.
- When `main` receives a version that has no `v<version>` tag yet, CI creates the tag and a GitHub Release with every package, `install-macos.sh` and `SHA256SUMS`; a missing one fails the job. The version is written in `pyproject.toml`, `leafgit/__init__.py` and `leafgit/web/app.py`.

## 9. Known limitations

- **Safe degradation:** `overleaf-cli` and `notebooklm-py` ship in the same RPM but are only called when needed. If they break, MCP, compiling and Git still work: `sync` still pushes to GitHub and then reports the Overleaf error, `export-zip` replaces the push to Overleaf, and `notebooklm_query` answers from `.bib` and `REFERENCES.md` with the reason in `degraded`.
- There is no adapter for the official Git Bridge of Overleaf Premium yet.
- TeX Live is the toolbox's Fedora package (Fedora 45: TeX Live 2026), deliberately not pinned; a new TeX Live year arrives with a new Fedora.
- **Plugins:** the two tools are in the same RPM file but in separate directories and updated separately (`lgit plugin`). The user is asked **first**; only after agreeing is the code downloaded, test-run (no stdin, own session, unable to use the terminal or the sudo ticket) and installed. An updated `overleaf` version is used only while it matches the patch and pin of the installed LeafGit; upgrading LeafGit goes back to the bundled version. LeafGit does not review this third-party code, yet it uses your sign-in sessions.

- Signing in with Firefox, picking folders with `zenity` and `lgit update` have only been checked by tests with fakes until they are tried on a real machine.
- The package is built for Fedora 45. Moving the toolbox to a newer Fedora requires rechecking the dependencies.
- The server does not start by itself after a reboot.
- Real-time events are delivered only within the same process: actions from the CLI or MCP stdio are written to `events.jsonl` but not pushed to an open Web UI.

## 10. LaTeX Workshop-style editing tools

`latex_tools.py` is read-only (writes no file, makes no network call). Three surfaces share it:

- Web: `GET /api/latex/outline|problems|wordcount|completions`, `POST /api/latex/synctex-forward`. CLI: `lgit latex outline|problems|wordcount`. MCP has only the three read tools `latex_outline`, `latex_problems`, `latex_word_count`.
- **Outline**: follows `\input`/`\include`/`\subfile` from the main file (at most 200 files, not leaving the repo, skipping `IGNORED_DIRS`), and collects `\section`…`\paragraph`, figures, tables (with `\caption`) and `\label`, with file:line. It reads saved files, not unsaved editor content.
- **Problems**: `parse_problems` reads the `.log` of the last compile, tracks the `(file` stack to assign files to warnings (a heuristic, because the log wraps at 79 characters), and collects `file:line:` and `!` errors, warnings (including `(pkg)` continuation lines) and overfull/underfull boxes. The older `compiler.parse_latex_log` is still used for the `/api/compile` result.
- **Forward SyncTeX** runs `synctex view`; with `synctex` missing, no PDF or no position, it returns `available: false` with the reason and the interface only shows a message. Reverse SyncTeX is a double-click on the PDF (`/api/ide/resolve-selection`, already existing).
- **Completion**: commands, environments and `\ref`/`\cite` keys are handled in the browser (`lwCompletionContext`, `lwCompleteOptions`); the keys come from `/api/latex/completions`. The CodeMirror integration (with `@codemirror/autocomplete`) is part of the bundled `static/vendor/codemirror.mjs`, so completion works offline.
- **Saving**: the page writes only typed text, and sends the text it had opened as `base`; `PUT /api/files/content` answers 409 when the file on disk is another one by now. `fsutil.save_source` keeps Windows line ends, refuses a file that is not UTF-8 when letters would be lost, and leaves the old file when a write fails. `write_bib` changes only the entries of a `.bib`.
- **Several writers**: the page, agents over MCP and the terminal are separate processes. Whoever reads a file, changes it and writes it back does so inside `fsutil.writing(path)`: an `flock` on the paper's main folder (its worktrees share it) or on the state folder, re-entrant, without a lock file, gone with the process. Never wait for a network, a compile or an agent inside; a slow lookup reads the file again before it writes. State files go through `fsutil.save_json`, which keeps a file it cannot read as `<name>.broken`.
- **Sync download**: `SyncEngine._pull_snapshot` downloads into a temporary folder and commits the tracking branch with its own index (`_git_with_index`), so the author's files, index and branch are touched only by the merge.
- **Compile on edit** is off by default and remembered in the browser's `localStorage`; when on, 2 seconds after the last edit it runs the save + compile flow as `Ctrl+S` does.
- **Word count** is built in (`method: builtin`): it drops what precedes `\begin{document}`, comments, math, math/verbatim environments, and the arguments of `\cite`/`\ref`/`\label`…; it is an approximation, not `texcount`.
