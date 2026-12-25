# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

LeafGit (`lgit`) is a local-first LaTeX authoring tool that links local Git paper repos to GitHub and Overleaf Free. It ships a Typer CLI, a FastMCP server, and a FastAPI Web IDE, installed as a noarch RPM inside a Fedora Toolbx. `docs/USER_GUIDE.md` and `docs/PROJECT_LAYOUT.md` (linked from the README) document the user workflow, CLI manual, and standard paper/thesis tree.

`docs/ARCHITECTURE.md` describes the whole system: components, state, flows, MCP tool groups and safety rules. Keep it current when those change.

`AGENT.md` is **not** about developing this codebase. It tells AI agents how to write papers through a running LeafGit instance.

## Git workflow

- **Worktree branches stay local.** Commit in the worktree and never push that branch to GitHub.
- **`dev` is the integration branch.** Work from every worktree is merged into `dev`, and `dev` is pushed.
- **`main` only takes `dev`**, through a `dev` -> `main` pull request, once all CI checks pass. Never commit or push to `main` directly.
- Merging into `main` publishes a release (see below), so merge only when the user asks.

## Releases (decided by the maintainer, from 1.16)

- A release ships, side by side on the GitHub Release: the RPM, a .deb (Debian and Ubuntu family) and a Windows installer that runs LeafGit through WSL2 (no native Windows build). The npm package `@winxkin/leafgit` (built by `packaging/build_npm.sh`, version synced to `pyproject.toml`) is verified in CI and published by the release job with the secret `NPM_TOKEN`. (macOS installer is not released.)
- Updates come from the GitHub releases of this repository, each install getting its own kind of package.
- Free options first: no paid code signing or developer accounts; document how to allow the unsigned installers.
- Every release has notes in `docs/releases/v<version>.md` (English: what changed, upgrade notes, what was not verified); the GitHub release publishes that file and a test fails without it.
- **`HANDOFF.md`** (root) lets the author go on from another machine: where the work stands, what comes next, how to set up, the whole way from a worktree to the tag, the GitHub release and npm, what was decided. Bring it up to date with every release, after the installed QA, and whenever work stops halfway; a test fails when it names another version. The repository is public, so nothing private goes into it.
- The author is Duy-Huan Nguyen; Settings > Info and `lgit info` name them.

## Commands

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"          # add ".[e2e]" for Playwright, ".[notebooklm]" for NotebookLM

ruff check .
ruff format --check .
mypy leafgit
pytest                           # fails below 100% line and branch coverage of leafgit/

pytest tests/test_sync_engine.py --no-cov
pytest tests/test_sync_engine.py::<test_name> --no-cov
pytest tests/test_server.py --no-cov

# E2E: a standalone script, not collected by pytest. Needs pdflatex and `playwright install chromium`.
python tests/e2e_playwright.py --screenshots-dir <dir>

# Test matrix: CLI + HTTP/MCP + Playwright, in an isolated sandbox (fake accounts, no network);
# fails when a command, route, MCP tool or page handler has no case. Writes qa/TEST_MATRIX.md.
python tests/qa/run_matrix.py --out matrix-report --doc qa/TEST_MATRIX.md
# Agent evals (UiPath coder_eval, pinned): `plan` costs no tokens; `run` needs ANTHROPIC_API_KEY
coder_eval plan tests/evals/tasks

lgit ui                              # Web IDE (dev), 127.0.0.1:8765
lgit mcp                             # MCP over stdio

# Build the noarch RPM (needs node/npm and nfpm)
NFPM=/path/to/nfpm packaging/build_rpm.sh
# .deb (same needs), Windows installer (after the .deb; needs makensis), macOS (on a Mac)
NFPM=/path/to/nfpm packaging/build_deb.sh && packaging/build_windows.sh
packaging/build_macos.sh
```

Use `--no-cov` when running a subset, otherwise the coverage gate in `addopts` (`--cov=leafgit --cov-fail-under=100`) fails the run.

CI (Python 3.12, minimum 3.11) runs lint, `mypy leafgit`, shellcheck and the global skills check, pytest, E2E, builds the RPM with `packaging/build_rpm.sh`, and installs, starts and removes it in a `fedora-toolbox:45` container. A push to `main` (when `v<version>` does not exist yet) tags and creates the GitHub Release attaching the `.noarch.rpm`. The version is repeated in `pyproject.toml`, `leafgit/__init__.py`, `packaging/npm/package.json` and the `FastAPI(...)` call in `leafgit/web/app.py`.

## QA

`qa/` is the single source for how LeafGit is tested: `qa/README.md` (start here), `qa/STANDARD.md` (layers, commands, release gate, safety rules, pitfalls), `qa/FLOWS.md` (flows and branches to check), `qa/RUNS.md` (history), `qa/BUGS.md` (found bugs), `qa/MINOR.md` (minor errors: classes M1-M5, the `minor` matrix surface and the read-only pass on the author's machine), `qa/TEST_MATRIX.md` (generated; never hand-edit). Record every meaningful run in `qa/RUNS.md` and every bug in `qa/BUGS.md`; a minor error found by hand also becomes a row in its class of `qa/MINOR.md`.

## Architecture

### Three front ends over shared modules

`cli.py`, `mcp_server.py` and `web/app.py` are separate entry points over the same domain modules in `leafgit/`. Logic belongs in a domain module; a feature is often exposed in all three. Many domain imports are deliberately local to the function that uses them.

- **MCP**: a tool needs both the `@mcp.tool()` decorator and an entry in `MCP_TOOL_FUNCTIONS`. The dict drives the Web UI manifest and `/api/mcp/call`, which goes through `invoke_mcp_tool` for audit logging. The same `mcp` object serves stdio, SSE (`/mcp/sse?agent=...`), and Streamable HTTP (`/mcp` and `/mcp/http?agent=...`), mounted inside the web app.
- **Web**: all routes are closures inside `create_app(config_dir, auth_token)`. `LEAFGIT_AUTH_TOKEN` protects `/api/*`, `/mcp`, and `/mcp/*` through HTTP middleware. That middleware does not cover WebSockets: `/ws/pty` and `/ws/events` check the token and the `Origin` header themselves. The middleware also rejects cross-origin state-changing requests and, without a token, unknown public host names (`LEAFGIT_ALLOWED_HOSTS`).
- **Frontend**: one file, `web/static/index.html`, with no build step. Tailwind, CodeMirror, PDF.js, xterm and KaTeX are bundled in `web/static/vendor/` and served at `/vendor/` (no network needed).

### Graceful degradation (`tests/test_degradation.py`)

Overleaf and NotebookLM go through unofficial tools, so their failure must never stop the MCP server, compiling or Git. `sync_bidirectional` still pushes GitHub when Overleaf cannot be read; `export.py` provides `export_zip` (`lgit export-zip`, MCP `export_zip`, `/api/export-zip`) as the manual route; `NotebookLMBridge.query` answers from local `.bib` files and `REFERENCES.md` and sets `degraded`.

### Links (`leafgit/links.py`, tested in `tests/test_links.py`)

Which Overleaf project and NotebookLM notebook a paper uses is the author's choice, from the account's own list or newly created for them, and then locked (`ProjectConfig.overleaf_locked`, `NotebookLMConfig.locked`). LeafGit creates a GitHub repository, Overleaf project or notebook only on the author's explicit tick (Web) or confirmation in a terminal (CLI), never on its own, and never deletes one. Keep it that way: no MCP tool may link, unlock, create or change a repository's visibility, and the CLI commands `link`/`unlock` and every creating or linking command require a terminal. Changing the Overleaf project drops the sync state and `leafgit/overleaf-remote`.

`leafgit/remotes.py` (`lgit new`, `lgit remotes`, `web/new_routes.py`; `tests/test_remotes.py`) sets up New Project's remotes, one resumable step each (`.leafgit/remotes.json`): create or pick, first sync (`SyncEngine.first_sync`; differing content goes to the conflict resolver), then lock. A new repository is public unless the author picks private or internal. Visibility is always read from GitHub (`unknown` if it cannot be), and LeafGit only ever changes public to private.

`leafgit/account.py` (`tests/test_account.py`) keeps the paper list and user templates in the private repository `<login>/leafgit-config`: created only on the author's confirmation, used only while GitHub says private, never holding cookies, tokens or paths, never deleting. What it holds is untrusted. No MCP tool.

### PDFs of the references (`refs.py`, `ref_pdf.py`, `ref_sync.py`, `ref_query.py`, `claims.py`, `claim_check.py`, `cli_refs.py`, `web/ref_routes.py`; `tests/test_refs.py`, `test_ref_pdf.py`, `test_ref_sync.py`, `test_ref_query.py`, `test_claims.py`, `test_claim_check.py`, `test_ref_front_ends.py`, `test_claim_front_ends.py`)

`.ref/` in the main checkout holds one PDF per reference and **stays on this computer**: never commit it, never send it to Overleaf. A reference is its DOI, arXiv ID or title; the key is only a label. Nothing read from a PDF is believed until the looked-up title is at the top of its first page. Fetch PDFs only from URLs that arXiv, OpenAlex or Semantic Scholar give (never the `.bib`'s `url`), through `ref_pdf.download`, and sign in to no publisher. The NotebookLM ID of each paper travels in `.paper_materials/notebooklm_config.json` (`cite_key`, `doi`). Agents may draft and commit a reference over MCP (marked `added_by: agent`, refused for a locked `.bib`); no MCP tool deletes a PDF, links a source or creates a notebook. Agents work on papers through `notebooklm_query` and `ref_query` (NotebookLM first, then short passages with their page): neither returns a whole paper, and every text that guides agents (the `instructions` of the MCP server, `agent_context.py`, `orchestra.py`, `AGENT.md`, the skills of `00-grounding`) names them before `read_cited_paper`, which sends the PDF text only with `full_text=True`. NotebookLM is the agent's own tool, a colleague to think with and not a database to query: guidance gives examples and says what each tool is good at, never an order of steps, a form for questions or a plan for the text. It stands once in the skill `notebooklm-query-protocol`; elsewhere a sentence or two is enough. LeafGit checks the result instead: `ref_check` holds each citing sentence against its paper (what it says, and that it does not copy the paper's wording), and `literature_gate` keeps PaperOrchestra from Writing and Refinement while one is wrong. Only the author accepts such a sentence (Web UI or terminal, with a reason): add no MCP tool for that, and let nothing else (compile, Git, sync) wait for the check. Never call `notebooklm ask --new`: it deletes the author's conversation. After a change to the question or the rules of `claim_check.py`, measure again with `tests/qa/claims/measure.py`. Tests use `tests/papers.py` and `tests/qa/tiny_pdf.py`, whose `fake_poppler` stands in where poppler is missing.

### Install in a Toolbx

LeafGit runs directly in a Fedora Toolbx next to the agent CLIs: no host install, no own container. A toolbox is not a sandbox; do not describe it as one.

- **RPM (`nfpm.yaml`, `packaging/build_rpm.sh`)**: noarch, everything under `/usr/lib/leafgit`, `packaging/lgit.py` as `/usr/bin/lgit`. Dependencies are Fedora packages named in `nfpm.yaml` (a new Python dependency must be added there too); only `notebooklm-py` and the patched `overleaf-cli` are bundled, as plugins under `plugins/`. `dnf remove leafgit` is the uninstaller.
- **Plugins (`leafgit/plugins.py`, `tests/test_plugins.py`)**: stdlib only (the `overleaf`/`notebooklm` launchers import it). Updates from PyPI / GitHub are confirmed by the user **before** any downloaded code runs, then staged, test-run without a terminal (`stdin` closed, own session) and copied with sudo to `/var/lib/leafgit/plugins` (removed by `packaging/postremove.sh`). Never install one without asking, and never from the Web UI or MCP.
- **Server (`leafgit/server.py`, `tests/test_server.py`)**: `lgit up`/`down` run `lgit ui` as a background process on 0.0.0.0, without systemd (the toolbox would reach the host's). `down` holds the `sync-*.lock` files first; `up` restarts a server of another version and runs Python with `-P` so files in the home folder cannot shadow libraries. `setup_env` adds the bundled tools to `PATH` and drops `PYTHONPATH` so compiles and terminals do not import LeafGit's libraries.
- **Who gets in (`leafgit/mesh_share.py`, `tests/test_share_gate.py`)**: `Gate` is the outermost ASGI layer. This computer, Tailscale and ZeroTier need no token (the author's decision); every other network is refused, WebSockets and MCP too, until the author shares it (Settings > Remote, `lgit serve share on` in a terminal, also over SSH) and then needs the token of the link or QR code. Judge a connection by both of its addresses and the interface names, never by a header. Stopping or renewing ends every earlier link. No MCP tool.
- **Desktop (`leafgit/desktop.py`, `tests/test_desktop.py`)**: GitHub sign-in is `gh auth login` device flow only (no PAT input), using the user's own `gh` and Git config. Overleaf/NotebookLM open the host Firefox via `flatpak-spawn` with the profile `~/.local/share/leafgit/firefox`; cookies are tested in a temporary directory before replacing stored ones. Open Project uses `zenity` or an absolute path.
- **Updates (`leafgit/updates.py`, `tests/test_updates.py`)**: the Web UI only reports a newer release; `lgit update` verifies the sha256 and runs `sudo dnf install` in a terminal, then upgrades the `texlive*` packages (`--no-tex`). TeX Live is deliberately not pinned.

### Other systems (`leafgit/platforms.py`, `tests/test_platforms.py`, `tests/packaging/`)

The release also has a `.deb`, a macOS package and a Windows (WSL2) installer; `install-kind` beside the package tells them apart (absent: RPM). Put system differences in `platforms.py` (never read `/proc` elsewhere: macOS has none). A new Python dependency goes into `nfpm.yaml` and, pinned, into `packaging/python-requirements.txt`. The release job lists every asset name; a test keeps it equal to `updates.package_name`.

### Remote over SSH (`remote.py`, `relay.py`, `web/hosts.py`; `tests/test_remote.py`, `test_relay.py`, `test_hosts.py`)

`lgit serve on` makes the PC's server require a token; `lgit connect <name>` opens `ssh -L` and a relay on the laptop. The relay answers only `/api/hosts` itself and forwards everything else with the token; without a tunnel it errors and never does the work locally. Keep its Host/Origin guards equal to `web/app.py` (a test compares them). Names, addresses, users and toolbox names reach `ssh`, so validate them in `remote.py`. No MCP tool may manage servers. Sign-ins for a server run Firefox on the laptop and send cookies over SSH on stdin only (never argv, never kept on the laptop). Web terminals run in `tmux -L leafgit` (`web/pty_manager.py`, `tests/test_pty_tmux.py`): only an explicit kill ends a session, and the auth token is stripped from their environment.

### Writing aids and help

- `latex_lint.py` (`tests/test_latex_lint.py`) checks the unsaved editor buffer; `ai_suggest.py` (`tests/test_ai_suggest.py`) gives ghost text: Web only, off by default, agent CLI without tools or read-only from an empty directory, rate limited. Keep it that way.
- `language.py`: the paper's writing language (`en`, `vi`), told to every agent that writes into the paper.
- Skills of a paper (`skills_manager.py`, `skill_files.py`, `web/skill_routes.py`; `tests/test_skill_files.py`): always read them through `SkillsManager.at(repo, worktree_id)`, never from `proj.path` alone or from a cache. A worktree's file wins only where the worktree changed it. Creating and saving in a worktree stays there until the merge. Creating folders, moving and deleting is the author's (Web UI, terminal): no MCP tool. The page never drops text that is being typed.
- Skill auto (`skill_auto.py`; `tests/test_skill_auto.py`): rules over the request and the paper's state, no model call, off by default, one switch for Web and `lgit skills auto`. It only adds instructions, the author's own `@` skills come first, and what it picked is always shown. A new Core skill needs a place in `RULES`.
- `help.py` (`lgit help`, `/api/help`; `tests/test_help.py` keeps skill names matching) and `guide.py` (`lgit guide`, `/api/guide`; `tests/test_guide.py`). `docs/USER_GUIDE.md` ships in the package: its `## ` headings are the guide's topic names, and it must not use relative or `#anchor` links (the terminal and Help window cannot follow them).
- `lgit attach` sets `LEAFGIT_PROJECT` (`PROJECT_ENV` in `registry.py`) for a subshell.

### Usage limits of the agents (`agent_usage.py`, `/api/agent/usage`; `tests/test_agent_usage.py`)

Codex: `codex app-server` JSON-RPC (`account/rateLimits/read`), agy: `agy usage --json`, Claude: the `rate_limit_event` of LeafGit's own `stream-json` chat turns and a `statusLine` command passed with `--settings` to the terminals LeafGit opens (never edit the author's `~/.claude/settings.json`). Read no token, call no private web endpoint; what an agent does not report stays `None` (shown unknown, never 0%). No MCP tool.

### Context ring (`context_meter.py`; `tests/test_context_meter.py`)

The context is the input of the last model call with its cache reads and writes, never a turn's sum. A window that the agent does not report stays unknown: do not guess it for Claude or Codex.

### Chat terminal (`chat_terminal.py`, `web/chat_terminal_routes.py`)

Interactive CLI commands and Remote Control run in the chat's native session in a terminal. Keep one writer per session, type only into a visibly empty input box, close a terminal for the chat only when it waits there with no Remote Control (`release_idle`), and add no MCP tool. Claude's `/compact` runs in the chat.

### VS Code in the Web IDE (`vscode_server.py`, `cli_vscode.py`, `web/vscode_routes.py`; `tests/test_vscode_server.py`, fake `tests/qa/fake_code_server.py`)

code-server and LaTeX Workshop versions and sha256 are pinned in `vscode_server.py`. Install and remove need a terminal and confirmation, never the Web UI or MCP. code-server listens only on a 0600 socket with `--auth none`, so every path to it must keep the `/api` checks (HTTP middleware covers `/vscode`; the WebSocket calls `_websocket_allowed`). Strip the token, cookie and `Authorization` from forwarded requests and its environment. Keep workspace trust enabled. It stops with the server that started it and with `lgit down`.

### New papers and revision tickets

- A LeafGit template is a folder `leafgit/templates/papers/leafgit-<name>/` (repository layout, `template.yaml` with `tags: [leafgit-templates]`) plus its Vietnamese files under `templates/vi/`; add it to `BUILT_IN` in `tests/test_new.py`, to `tests/qa/cli_cases.py` and to the guide.
- `scaffold.py` (`cli_new.py`, `zip_import.py`, `web/new_routes.py`, data in `leafgit/templates/`; `tests/test_new.py`): never creates or links an Overleaf project, never writes into a non-empty folder, rolls back on failure. No MCP tool.
- `issues.py` (`cli_issues.py`, `web/issue_routes.py`; `tests/test_issues.py`, `test_issue_front_ends.py`): per-repo state in `.agents/issues/`. MCP tools `leafgit_issue_list/get/create/submit_fix` only; none may approve, reject or write guidance, and `write_latex_file` refuses ticket files. Keep it that way. CLI approve/reject need a terminal.

### Revising after reviews (`review_parser.py`, `reviews_manager.py`, `review_check.py`, `cli_reviews.py`; `tests/test_review_parser.py`, `test_review_check.py`)

LeafGit cuts reviews into comments word for word and never guesses what they ask for: agents read, the author decides. Only the author agrees to the direction of a Major comment, an experiment or a rebuttal (`approve`: Web UI or terminal): add no MCP tool for that. An agent closes a comment only through `resolve_review_item`, whose rules (`closing_problems`) must stay strict; Resolve by word, Close, Reopen and Delete have no MCP tool. The letter tells only of passages that `require_changes` finds new in the paper. `check_reviews` judges facts, never style. The skills of `09-revision` guide thinking and prescribe no steps; the measure is the revised paper, which must read as if written in one go.

### Command line output (`leafgit/console.py`; `tests/test_console.py`)

Every `cli*.py` prints through this `Console`: it knows only LeafGit's own colours, so `[key]` or `\begin{figure}[t]` in what it prints stays. A new colour goes into its pattern; print a whole text (a skill, a prompt) with `markup=False`.

### Repo layout (`leafgit/repo_layout.py`, tested in `tests/test_repo_layout.py`)

Defines the standard paper (`sections/`) and thesis (`frontmatter/`, `chapters/`) source tree, exposed via `lgit repo init`, `lgit repo check` (`--all`, `--strict`), and MCP tools `init_repo_layout` / `check_repo_layout`. `init_layout` only creates or extends missing skeleton files, `.gitignore` (with negations so logs in `others/` and `.paper_materials/` stay tracked), `.paper_materials/`, `others/data/`, `images/`, and default `skills/`; it never moves, renames, or overwrites existing files. `check_layout` enforces secrets, main `.tex`, broken references (including forbidding imports from `others/`), 2 MB Overleaf doc limit, large files without Git LFS (>50 MB warning, >100 MB error, `lgit repo init-lfs`), ignored data files in `others/` and `.paper_materials/`, loose files/folders, and naming conventions.

### State lives in two places

- **Per machine**, in `LEAFGIT_CONFIG_DIR` (default `~/.config/leafgit`): `projects.yaml` (`registry.py`: projects, active project, node role), `status/` (progress of sign-ins and update checks), `notebooklm/`, `agent_sessions.db` (SQLite WAL) and `events.jsonl` (`event_bus.py`). Server state and the Firefox profile are in `~/.local/share/leafgit` (`LEAFGIT_APP_DIR`).
- **Per paper repo**: `.leafgit/sync_state.json` (SHA-256 snapshot), `.paper_materials/` (materials, orchestra state, reviews, agent session log), `others/` (project data/scripts), and `skills/`.

MCP tools construct `ProjectRegistry()` with no arguments, so they find config through the environment. This is why `/api/mcp/call` temporarily sets `LEAFGIT_CONFIG_DIR`.

`EventBus` fans out to subscribers in the same process only. Events from the CLI or stdio MCP are appended to `events.jsonl` but are not pushed to `/ws/events` clients.

### Overleaf sync

`overleaf_wrapper.py` shells out to the external `overleaf` binary (npm package `dylantmoore/overleaf-cli`). The RPM build pins it and patches it (`packaging/patch_overleaf_cli.py`): non-ASCII reading, the `tree` and `delete-file` commands, `edit` sending only the changed words, `edit --expect-file`, and `login --cookie -` (read from stdin). An unpatched install cannot sign in with a cookie, edit documents containing accents, create files in new folders or delete remote files. It also owns `IGNORED_DIRS`, `IGNORED_SUFFIXES`, `TEXT_SUFFIXES`, `DATA_DIR = "others"`, `AGENT_NOTES = {"AGENT.md", "AGENTS.md", "CLAUDE.md"}`, `is_ignored_path`, `is_local_only`, `referenced_pdfs`, and `withheld_files`, which other modules reuse:

- `_is_private` excludes `DATA_DIR` (`others/`), `AGENT_NOTES` at repo root, and `IGNORED_DIRS` (`.git`, `.agents`, `.claude`, `.leafgit`, `.paper_materials`, `.ref`, `skills`, `__pycache__`, `.venv`, `node_modules`) from Overleaf push, extraction, and remote deletion.
- `withheld_files()` (via `git ls-files --others --ignored`) lists untracked Git-ignored files, which never go to Overleaf, except PDF figures included by `\includegraphics` (`referenced_pdfs`). It raises rather than return nothing when Git cannot read a repository. `compute_file_hashes` still includes them; `SyncEngine._local_hashes` drops them.
- `is_local_only` protects dotfiles, `others/`, `README.md`, `LICENSE`, and `AGENT_NOTES` from local deletion during mirror pulls.

`conflicts.py` (`cli_conflicts.py`, `web/conflict_routes.py`) resolves a conflicting sync from Git objects. Applying needs a person (a terminal or the Web UI; no MCP tool), downloads Overleaf again and refuses if either side moved.

`sync_engine.py` does the 3-way sync: auto-backup commit, mirror the Overleaf zip onto the `leafgit/overleaf-remote` branch, merge into the user's branch (abort on conflict), optionally push to GitHub, then push changed files to Overleaf by hash.

These paths are destructive: mirror mode deletes local files absent from the Overleaf zip, and pushing deletes remote files removed locally. Front ends go through `SyncEngine` (`sync_bidirectional`, `mirror_pull`, `mirror_push`), which keeps Git-ignored files and only deletes remotely what an earlier sync had merged here; calling `OverleafClient.pull`/`push` with `mirror=True` directly skips those guards. A write is trusted only after downloading Overleaf again. Documents are written only if they still match the last download (`expected` in `OverleafClient.push`, `CHANGED_ON_OVERLEAF`); uploads and deletions download once more right before. Files that moved are in `stale`, and `sync_bidirectional` merges and retries up to `STALE_RETRIES` times. `mirror_push` reads Overleaf first and leaves what was edited or deleted there unless `force` is set; what it did not do is in `push_report()`, which every front end must show. Untracked Git-ignored files (`withheld_files`) are never sent, and ignored figures changed on Overleaf are not overwritten. A partial push keeps the old merge base only for the paths it held back. `.pdf` is in `IGNORED_SUFFIXES`; only PDFs that the sources include (`referenced_pdfs`) are synced. Documents over `MAX_DOC_CHARS` (Overleaf's 2 MB limit) are skipped and reported.

### Embedded scripts

`remote_bridge.py` holds standalone, stdlib-only Python scripts as string literals (Claude Code hook, agent bridge) that get written out and run elsewhere. They cannot import `leafgit`. Some `def`s that look top-level in a grep of this file are inside those strings and are not importable module functions.

## Testing

External binaries and services (`overleaf`, `notebooklm`, `orca`, `gh`, `firefox`, `zenity`, `sudo dnf`, HTTP APIs) are faked in tests. `tests/conftest.py` provides `config_dir`, which isolates `LEAFGIT_CONFIG_DIR`, and `sample_git_repo`, a real Git repo. Use `config_dir` in any test that touches registry, session or event state. Coverage is enforced at 100% of `leafgit/`, lines and branches (`branch = true`).
