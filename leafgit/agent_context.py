"""Per-turn agent context rules, auto-worktree routing, and post-turn `main` leak guard."""

from __future__ import annotations

import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path

from leafgit import chat_changes, file_locks
from leafgit.language import writing_rule
from leafgit.worktree_manager import (
    WorktreeError,
    create_worktree,
    resolve_workspace_path,
    slugify_name,
)
from leafgit.worktree_registry import WorktreeRecord, WorktreeRegistry

_MCP_TOOL_HIGHLIGHTS = (
    "list_project_files, read_latex_file, write_latex_file, compile_project, "
    "grep_project, git_status_and_diff, git_commit_and_push, list_references, "
    "verify_citations, ref_list, ref_query, ref_search, ref_check, list_paper_skills"
)


@dataclass(slots=True)
class WorkspaceResolution:
    """Resolved workspace directory and branch metadata for a single chat turn."""

    workspace_path: Path
    is_main: bool
    worktree_id: str
    branch: str
    worktree_name: str
    auto_created: bool = False
    record: WorktreeRecord | None = None


def current_branch(repo_path: Path) -> str:
    """Return the checked-out Git branch name for ``repo_path``, defaulting to ``main``."""
    proc = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=str(repo_path),
        text=True,
        errors="replace",
        capture_output=True,
        check=False,
    )
    name = proc.stdout.strip() if proc.returncode == 0 else ""
    return name or "main"


def ensure_chat_worktree(
    repo_path: Path,
    *,
    session_id: int | str,
    worktree_id: str | None,
    protect_main_branch: bool,
    mode: str,
) -> WorkspaceResolution:
    """Resolve turn workspace, auto-creating/reusing ``leafgit/wt/chat-<sid>`` on protected main.

    - If the chat is already targeting a worktree, open the CLI directly in that worktree folder.
    - If targeting ``main`` while ``protect_main_branch`` is enabled and ``mode == "agent"``,
      automatically create or reuse the dedicated chat worktree ``leafgit/wt/chat-<sid>``.
    """
    root = repo_path.resolve()
    try:
        workspace_path, is_main, wt_rec = resolve_workspace_path(root, worktree_id)
    except WorktreeError:
        workspace_path, is_main, wt_rec = root, True, None

    if not is_main and wt_rec is not None:
        return WorkspaceResolution(
            workspace_path=workspace_path,
            is_main=False,
            worktree_id=wt_rec.worktree_id,
            branch=wt_rec.branch,
            worktree_name=wt_rec.name,
            auto_created=False,
            record=wt_rec,
        )

    if protect_main_branch and mode == "agent":
        slug = f"chat-{slugify_name(str(session_id))}"
        chat_wid = f"wt-{slug}"
        registry = WorktreeRegistry(root)
        existing = registry.get(chat_wid)
        if existing is not None:
            existing_path = (root / existing.rel_path).resolve()
            if existing_path.is_dir():
                return WorkspaceResolution(
                    workspace_path=existing_path,
                    is_main=False,
                    worktree_id=existing.worktree_id,
                    branch=existing.branch,
                    worktree_name=existing.name,
                    auto_created=False,
                    record=existing,
                )
            registry.remove(chat_wid)
        try:
            created = create_worktree(root, slug, activate=False)
            return WorkspaceResolution(
                workspace_path=(root / created.rel_path).resolve(),
                is_main=False,
                worktree_id=created.worktree_id,
                branch=created.branch,
                worktree_name=created.name,
                auto_created=True,
                record=created,
            )
        except WorktreeError:
            pass

    return WorkspaceResolution(
        workspace_path=root,
        is_main=True,
        worktree_id="main",
        branch=current_branch(root),
        worktree_name="main",
        auto_created=False,
        record=None,
    )


def list_project_skills(repo_path: Path, worktree_id: str = "main") -> list[str]:
    """The names of the paper's own skills as the turn sees them (at any depth, up to 20)."""
    from leafgit.skills_manager import SkillsManager

    return sorted(SkillsManager.at(repo_path, worktree_id).repo_skills())[:20]


def build_agent_context(
    project_name: str,
    repo_path: Path,
    resolution: WorkspaceResolution,
    *,
    language: str = "en",
    protect_main_branch: bool = True,
    mcp_url: str = "",
    locked: list[str] | None = None,
) -> str:
    """Build the compact per-turn system rule/context block injected into every CLI turn."""
    root = repo_path.resolve()
    allowed = resolution.workspace_path.resolve()
    lines = [
        "[LeafGit Session Context]",
        f"- Project: {project_name}",
        f"- Branch: {resolution.branch} | Worktree: {resolution.worktree_id}"
        f" ({resolution.worktree_name})",
        f"- Allowed working directory (ONLY edit files inside this absolute path): {allowed}",
    ]
    if not resolution.is_main:
        lines.append(
            f"- Main checkout ({root}) is PROTECTED and READ-ONLY for this turn. "
            "Never modify files outside your assigned worktree directory."
        )
    elif protect_main_branch:
        lines.append("- Protect main is ENABLED: do NOT modify files on `main`; answer read-only.")
    lines.extend(
        [
            "- Never commit or edit `.leafgit/`. Never modify `others/`, `AGENTS.md`, `CLAUDE.md`, "
            "or `.agents/issues/` unless explicitly instructed.",
            f"- Language rule: {writing_rule(language)}",
            f"- LeafGit MCP tools available: {_MCP_TOOL_HIGHLIGHTS}"
            + (f" (endpoint: {mcp_url})" if mcp_url else ""),
            "- Cited papers: NotebookLM has read them. Think with it (`notebooklm_query`, "
            "`ref_query`, `ref_search`) rather than read PDFs or `.ref/`, in the way that suits "
            "the task. Write nothing about a paper from memory, and let `ref_check` find nothing "
            "wrong before you call a text with citations done. Write as a researcher does: "
            "take what a paper found, say it in your own sentences and cite it; never copy.",
        ]
    )
    if locked:
        lines.append(file_locks.context_notice(locked))
    skills = list_project_skills(root, resolution.worktree_id)
    if skills:
        lines.append(f"- This paper's own skills (`get_paper_skill`): {', '.join(skills)}")
    return "\n".join(lines)


# LeafGit's own state in the main folder, written through LeafGit by the author and by agents
# reporting back (ticket files, review items, materials): never a leak to put back.
LEAFGIT_STATE = (".agents/", ".paper_materials/")


@dataclass(slots=True, eq=False)
class MainWatch:
    """What protected ``main`` held when a chat turn started.

    ``before`` follows the author: a change they make in the main folder through the Web IDE
    while the turn runs (`author_changed`) becomes part of it, so the turn never puts it back.
    """

    repo: Path
    before: chat_changes.Snapshot
    head: str
    turn: bool = False  # the turn's own workspace: see `watch_turn`
    _key: Path = field(init=False)

    def __post_init__(self) -> None:
        self._key = self.repo.resolve()


_WATCHES: list[MainWatch] = []
_WATCH_LOCK = threading.Lock()


def _head(repo: Path) -> str:
    proc = subprocess.run(
        ["git", "--no-optional-locks", "rev-parse", "-q", "--verify", "HEAD"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.stdout.strip()


def watch_main(repo: Path) -> MainWatch:
    """Start watching protected ``main`` for one turn (ValueError without Git)."""
    watch = MainWatch(repo, chat_changes.snapshot(repo), _head(repo))
    with _WATCH_LOCK:
        _WATCHES.append(watch)
    return watch


def watch_turn(workspace: Path, before: chat_changes.Snapshot) -> MainWatch:
    """Watch the folder a turn works in: a file the author saves there through the Web IDE
    meanwhile is not the turn's change, so undoing the turn leaves it alone."""
    watch = MainWatch(workspace, before, "", turn=True)
    with _WATCH_LOCK:
        _WATCHES.append(watch)
    return watch


def unwatch_main(watch: MainWatch | None) -> None:
    with _WATCH_LOCK:
        if watch in _WATCHES:
            _WATCHES.remove(watch)


def watched_mains(*, turns: bool = False) -> list[Path]:
    """The main folders a running turn watches, each once; with `turns` also their workspaces."""
    with _WATCH_LOCK:
        return list(dict.fromkeys(w.repo for w in _WATCHES if turns or not w.turn))


def author_changed(
    repo: Path, before: chat_changes.Snapshot, after: chat_changes.Snapshot
) -> list[str]:
    """Take what the author changed in ``repo`` (a Web request) into every watch of it."""
    changed = [n for n in sorted(set(before) | set(after)) if before.get(n) != after.get(n)]
    key = repo.resolve()
    with _WATCH_LOCK:
        for watch in _WATCHES:
            if watch._key != key:
                continue
            for name in changed:
                if name in after:
                    watch.before[name] = after[name]
                else:
                    watch.before.pop(name, None)
    return changed


def _moved_paths(repo: Path, head_before: str) -> set[str]:
    """Paths a commit that landed on ``main`` during the turn changed (merge, sync, pull)."""
    head_now = _head(repo) if head_before else ""
    if not head_now or head_now == head_before:
        return set()
    proc = subprocess.run(
        ["git", "--no-optional-locks", "diff", "--name-only", "--no-renames", "-z"]
        + [head_before, head_now],
        cwd=repo,
        capture_output=True,
        check=False,
    )
    names = proc.stdout.decode("utf-8", errors="surrogateescape").split("\0")
    return {n for n in names if n}


def revert_main_leaks(
    repo_path: Path,
    before_main: chat_changes.Snapshot,
    head_before: str = "",
    copies: Path | None = None,
) -> list[str]:
    """Put back the files an agent changed on protected ``main`` during its turn.

    What they held goes to ``copies``: it may be the author's, from another editor or a terminal.

    Not put back: LeafGit's own state (`LEAFGIT_STATE`), what the author changed through the
    Web IDE meanwhile (already in ``before_main``, see `MainWatch`), and the files a commit
    that landed on ``main`` meanwhile changed (``head_before`` is HEAD at the start).
    """
    after = chat_changes.snapshot(repo_path)
    moved = _moved_paths(repo_path, head_before)
    reverted: list[str] = []
    for name in sorted(set(before_main) | set(after)):
        old, new = before_main.get(name), after.get(name)
        if old == new or name.startswith(LEAFGIT_STATE) or name in moved:
            continue
        if not isinstance(old, str):
            if copies is not None and new is not None:
                (copies / name).parent.mkdir(parents=True, exist_ok=True)
                (repo_path / name).replace(copies / name)
            chat_changes._put(repo_path, name, old)
        reverted.append(name)
    return reverted


def format_main_leak_warning(leaked_paths: list[str], copies: str = "") -> str:
    """Format a warning appended to the chat turn when protected ``main`` edits were reverted."""
    if not leaked_paths:
        return ""
    listed = ", ".join(f"`{p}`" for p in leaked_paths)
    return (
        f"\n\n> ⚠️ **Protect main guard:** Unauthorized edits on `main` were reverted ({listed}). "
        "Work stays isolated in the chat worktree."
        + (f" If a change was yours, its text is in `{copies}`." if copies else "")
    )
