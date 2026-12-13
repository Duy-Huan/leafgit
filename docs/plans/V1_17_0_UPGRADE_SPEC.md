# LeafGit v1.17.0 Technical Specification — Orca-Free & Unified Agent Workspace

- **Target version:** `1.17.0`
- **Status:** Approved for phased implementation
- **Related upgrade note:** `upgrade/1.17.0.md`

---

## 1. Architecture Overview

LeafGit v1.17.0 removes the external Orca dependency (`leafgit/orca_pool.py`, Orca Sidecar, CLI/MCP/Web/UI hooks) and replaces it with a 100% native local agent workspace built on Git worktrees, unified CLI adapters (`claude`, `codex`, `agy`, `gemini`), 0-token cross-agent handoff, and a backend-enforced 4-level permission model.

### Non-Negotiable Invariants
1. **Single remote branch (`main`):** GitHub and Overleaf only ever see `main`. Worktree branches (`leafgit/wt/<slug>`) and `.leafgit/` metadata stay strictly local.
2. **No dirty `.gitignore`:** `.leafgit/` is excluded via `<git-common-dir>/info/exclude`, never by mutating `.gitignore`. `.leafgit` is already in `overleaf_wrapper.IGNORED_DIRS`.
3. **100% coverage & 0-gap QA matrix:** Every new module in `leafgit/` maintains 100% line and branch coverage (`pytest`) and every CLI command, HTTP route, MCP tool, and HTML `on*` handler has a case in `tests/qa/run_matrix.py`.
4. **No fake 0%:** Any unreported context window or quota metric stays `None` (rendered as `unknown`).

---

## 2. Module Map & Data Schemas

### Phase 1 — Native Worktree Management & Orca Removal

| File | Responsibility |
|---|---|
| `leafgit/worktree_registry.py` | Atomic persistence of `.leafgit/registry/worktrees.json`; tracks `worktree_id`, `name`, `branch`, `path`, `created_at`, `active`, `primary_session_id`, `popup_session_id`. |
| `leafgit/worktree_manager.py` | `git worktree add/list/remove/prune`, `ensure_git_exclude()` (`<common-dir>/info/exclude`), `git clean -x` guard, `diff_stats()`, `read_main_file()`, per-worktree `build/` isolation. |
| `leafgit/worktree_lifecycle.py` | `WorkspacePinRegistry` (`run_id` → `worktree_id` pinning), deletion guard while any run is active, cascading cleanup (worktree + local branch + Primary Session + Popup Chat). |
| `leafgit/web/worktree_routes.py` | `/api/worktrees/*` HTTP routes. |
| `leafgit/vscode_server.py` | Merges `**/.leafgit/**` into `files.watcherExclude`, `search.exclude`, `files.exclude` in `code-server` `settings.json`. |
| Removed | `leafgit/orca_pool.py`, `tests/test_orca_pool.py`, `lgit orca`, `/api/orca/*`, MCP `orca_*` tools, Orca UI blocks. |

`.leafgit/registry/worktrees.json` schema:
```json
{
  "version": 1,
  "active_worktree_id": "wt-intro-rev",
  "worktrees": {
    "wt-intro-rev": {
      "worktree_id": "wt-intro-rev",
      "name": "intro-rev",
      "branch": "leafgit/wt/intro-rev",
      "path": ".leafgit/worktrees/intro-rev",
      "created_at": "2026-12-13T12:00:00+00:00",
      "primary_session_id": 12,
      "popup_session_id": 13
    }
  }
}
```

### Phase 2 — Native CLI Adapters, `ModelScanner`, 0-Token Handoff & Permissions

| File | Responsibility |
|---|---|
| `leafgit/model_scanner.py` | Scans `claude`, `codex`, `agy`, `gemini` for binary presence, local auth/config status, and 429 cooldowns (`available`, `missing_cli`, `not_logged_in`, `rate_limited`); 5–10 min TTL cache with force refresh. |
| `leafgit/handoff_compiler.py` | Appends normalized turns to `transcript.jsonl` / `popup_transcript.jsonl`; compiles `<session_handoff>` XML (recent turns + worktree `git status` + capped `git diff`) with 0 LLM tokens when `pending_handoff=True`. |
| `leafgit/permissions.py` | 4 levels (`ask`, `accept_edits`, `approve_safe`, `full`), safe command whitelist, single write gate (`allow_write`), Direct Mode `git stash create` Auto-Checkpoint and 1-click Undo Run. |
| `leafgit/agent_runner.py` | Adds `gemini` adapter; maps Effort (`low`/`medium`/`high`/`max`) and Permission level per CLI; extracts stream token usage and detects 429 rate-limit errors. |
| `leafgit/agent_usage.py` | Extends v1.16.0 quota tracking with per-session Context Window `%` (`input_tokens + cache_read` / model max context) and 429 cooldown notifications. |
| `leafgit/registry.py` & `leafgit/manifest.py` | Adds `protect_main_branch: bool = True` to `ProjectConfig` and `.config/leafgit.yaml`. |

CLI Adapter Flag Matrix:
| Provider | Effort | `ask` | `accept_edits` | `approve_safe` | `full` |
|---|---|---|---|---|---|
| `claude` | `--effort <lvl>` | `--tools Read,Grep,Glob` | `--permission-mode acceptEdits` | `--permission-mode default --allowedTools <safe>` | `--dangerously-skip-permissions` |
| `codex` | `-c model_reasoning_effort="<lvl>"` | `--sandbox read-only` | `--sandbox workspace-write` | `--sandbox workspace-write` | `--dangerously-bypass-approvals-and-sandbox` |
| `agy` | `--effort <lvl>` | `--sandbox --mode plan` | `--mode accept-edits` | `--mode accept-edits` | `--dangerously-skip-permissions --mode auto` |
| `gemini` | *(no CLI flag)* | `--approval-mode plan` | `--approval-mode auto_edit` | `--approval-mode auto_edit` | `--approval-mode yolo` |

### Phase 3 — Worktree Merge Center & `main` Sync

| File | Responsibility |
|---|---|
| `leafgit/worktree_merge.py` | `sync_from_main()` (`git merge main --no-commit`), 3-way conflict extraction (`:1:`, `:2:`, `:3:`), AI LaTeX conflict resolution returning reviewable diff, `validate_merge()` (dirty tree, `git merge-tree` dry-run, optional `pdflatex` gate), exclusive `merge_to_main()` lock. |
| `leafgit/mcp_server.py` | Adds optional `ref: str = ""` (`"main"`) to `read_latex_file`, `list_project_files`, `grep_project`; enforces `permissions.check_write()` on all write tools. |

### Phase 4 — Unified Chat Control Bar, Worktree Switcher & IDE Popup Chat

- **Unified Control Bar (`index.html`):** shared component for both Session Agent and Popup Chat containing 2-column Model Picker + Effort slider, Context/Quota Usage Ring, 4-level Permission Dropdown, and Worktree Switcher footer (`[Env] · [Worktree] · [Branch] +A -D`).
- **Worktree Merge Center (`index.html`):** diff viewer (file & hunk), Update from `main` + AI conflict review, Pre-Merge Validation, Merge into `main`, independent Cleanup.
- **IDE Popup Chat (`index.html`, `web/app.py`, `vscode-extension/`):** floating chat bound to active Worktree with separate `popup_transcript.jsonl`, active file + selection context, Agent Activity, Live Diff, per-worktree Read-Parallel / Write-Queue lock, and dirty-buffer guard (built-in CodeMirror + `vscode-extension/` `/api/ide/dirty-files`).

---

## 3. Rollout Phases & Verification

Each phase commits cleanly on the local worktree branch only after:
1. `ruff check .` & `ruff format --check .`
2. `mypy leafgit`
3. `pytest` (100% line & branch coverage)
4. `node --test packaging/npm/test/lgit.test.js && node --test vscode-extension/test/lib.test.js`
5. `python tests/qa/run_matrix.py --out matrix-report --doc qa/TEST_MATRIX.md` (0 failed, 0 gaps)
