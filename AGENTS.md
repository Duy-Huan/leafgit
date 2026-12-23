# AGENTS.md

Rules for agents developing this repository. See `CLAUDE.md` for full architecture and testing details.

## Git workflow

- **Worktree branches stay local.** Commit in the worktree and never push that branch to GitHub.
- **`dev` is the integration branch.** Work from every worktree is merged into `dev`, and `dev` is pushed.
- **`main` only takes `dev`**, through a `dev` -> `main` pull request, once all CI checks pass. Never commit or push to `main` directly.
- Merging into `main` publishes a release (noarch RPM on GitHub Releases), so merge only when the user asks.

## Handoff

- Read `HANDOFF.md` first: where the work stands and what comes next.
- Update it with every release and whenever you stop halfway (what is done, what is not, where it is). It is public: no private paths, project names, IDs or keys.

## Key codebase rules

- **Install**: a noarch RPM (`nfpm.yaml`, `packaging/build_rpm.sh`) inside a Fedora Toolbx. Dependencies are Fedora packages; only `notebooklm-py` and the patched `overleaf-cli` are bundled. `dnf remove` is the uninstaller: do not add one.
- **Desktop (`leafgit/desktop.py`)**: `gh auth login` is the only GitHub sign-in (no PATs); Overleaf/NotebookLM use the host Firefox with LeafGit's own profile.
- **Repo layout & Overleaf sync (`leafgit/repo_layout.py`, `leafgit/overleaf_wrapper.py`, `leafgit/sync_engine.py`)**: `init_layout` never moves, renames, or overwrites existing files. `DATA_DIR` (`others/`), `AGENT_NOTES` (`AGENT.md`, `AGENTS.md`, `CLAUDE.md`), `IGNORED_DIRS`, and untracked Git-ignored (`withheld_files()`) files never go to Overleaf (except PDF figures included via `\includegraphics`); all non-ignored files go to GitHub.

## Verification commands

```bash
ruff check .
ruff format --check .
mypy leafgit
pytest
# RPM package build:
packaging/build_rpm.sh
```
