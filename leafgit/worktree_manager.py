"""Native Git worktree management under `.leafgit/worktrees/`.

Keeps GitHub and Overleaf strictly on `main`: worktrees live inside `.leafgit/worktrees/`,
excluded locally via `<git-common-dir>/info/exclude` (never modifying `.gitignore`).
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from leafgit.fsutil import atomic_write_text
from leafgit.git_ops import PLAIN_NAMES, english, parse_porcelain_z
from leafgit.worktree_registry import (
    BRANCH_PREFIX,
    WORKTREES_REL,
    WorktreeRecord,
    WorktreeRegistry,
    WorktreeRegistryError,
)

_SLUG_RE = re.compile(r"[^a-z0-9]+")
_EXCLUDE_ENTRY = ".leafgit/"


class WorktreeError(Exception):
    """Raised when a native Git worktree operation fails or is refused."""


def _git(
    cwd: Path, *args: str, check: bool = True, index: Path | None = None
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        # --no-optional-locks: the status and diff the page polls must not hold index.lock
        # while Update from main or a merge runs in the same worktree.
        ["git", "--no-optional-locks", *PLAIN_NAMES, *args],
        cwd=str(cwd),
        text=True,
        errors="replace",
        capture_output=True,
        check=False,
        env=english() if index is None else {**english(), "GIT_INDEX_FILE": str(index)},
    )
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip() or f"git {' '.join(args)} failed"
        raise WorktreeError(detail)
    return proc


def slugify_name(name: str) -> str:
    """Turn a user-chosen worktree label into a safe lowercase slug."""
    slug = _SLUG_RE.sub("-", name.strip().lower()).strip("-")[:48]
    if not slug:
        raise WorktreeError("Worktree name must contain at least one letter or digit.")
    return slug


def git_common_dir(repo_path: Path) -> Path:
    """Return the resolved `.git` common directory (works from repo root or any worktree)."""
    raw = _git(repo_path, "rev-parse", "--git-common-dir").stdout.strip()
    path = Path(raw)
    if not path.is_absolute():
        path = (repo_path / path).resolve()
    return path


def ensure_git_exclude(repo_path: Path, entry: str = _EXCLUDE_ENTRY) -> Path:
    """Idempotently add `entry` to `<git-common-dir>/info/exclude` (keeps .gitignore clean)."""
    exclude = git_common_dir(repo_path) / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    existing = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
    lines = [line.strip() for line in existing.splitlines()]
    if entry not in lines:
        sep = "" if (not existing or existing.endswith("\n")) else "\n"
        atomic_write_text(exclude, f"{existing}{sep}{entry}\n")
    return exclude


def guard_git_clean(args: list[str], cwd: Path, repo_root: Path) -> None:
    """Refuse `git clean` with `-x`/`-X` on the repository root so `.leafgit/worktrees/` is safe."""
    if cwd.resolve() != repo_root.resolve():
        return
    for arg in args:
        if arg == "--":
            break
        if arg in ("-x", "-X") or (
            arg.startswith("-") and not arg.startswith("--") and ("x" in arg or "X" in arg)
        ):
            raise WorktreeError(
                "Refused `git clean -x` on repo root: it would delete .leafgit/worktrees/."
            )


def list_git_worktrees(repo_path: Path) -> list[dict[str, str]]:
    """Parse `git worktree list --porcelain` into a list of dicts."""
    out = _git(repo_path, "worktree", "list", "--porcelain").stdout.strip()
    return [
        {line.partition(" ")[0]: line.partition(" ")[2].strip() for line in block.splitlines()}
        for block in out.split("\n\n")
        if block
    ]


def create_worktree(
    repo_path: Path,
    name: str,
    *,
    base_ref: str = "HEAD",
    activate: bool = True,
) -> WorktreeRecord:
    """Create a local Git worktree under `.leafgit/worktrees/<slug>` and register it."""
    root = repo_path.resolve()
    slug = slugify_name(name)
    worktree_id = f"wt-{slug}"
    branch = f"{BRANCH_PREFIX}{slug}"
    rel_path = f"{WORKTREES_REL}/{slug}"
    target = root / rel_path

    ensure_git_exclude(root)
    registry = WorktreeRegistry(root)
    if registry.get(worktree_id) is not None or target.exists():
        raise WorktreeError(f"Worktree '{slug}' already exists.")

    target.parent.mkdir(parents=True, exist_ok=True)
    _git(root, "worktree", "add", "-b", branch, str(target), base_ref)

    record = WorktreeRecord(
        worktree_id=worktree_id,
        name=name.strip(),
        branch=branch,
        rel_path=rel_path,
        created_at=datetime.now(UTC).isoformat(),
    )
    return registry.register(record, activate=activate)


def _remove_with_retry(root: Path, args: list[str], wt_path: Path, *, force: bool) -> None:
    """`git worktree remove`; a file written into the folder meanwhile makes it fail briefly."""
    for attempt in range(5):
        proc = _git(root, *args, check=False)
        if proc.returncode == 0:
            return
        detail = (proc.stderr or proc.stdout).strip()
        if "not empty" not in detail.lower():
            raise WorktreeError(detail or "git worktree remove failed")
        time.sleep(0.2 * (attempt + 1))
    if not force:
        raise WorktreeError(detail)
    shutil.rmtree(wt_path, ignore_errors=True)
    shutil.rmtree(git_common_dir(root) / "worktrees" / wt_path.name, ignore_errors=True)


def remove_worktree(repo_path: Path, worktree_id: str, *, force: bool = False) -> WorktreeRecord:
    """Remove a registered Git worktree and its local branch."""
    root = repo_path.resolve()
    registry = WorktreeRegistry(root)
    record = registry.get(worktree_id)
    if record is None:
        raise WorktreeError(f"Worktree '{worktree_id}' not found.")

    wt_path = root / record.rel_path
    if wt_path.exists():
        args = ["worktree", "remove", *(["--force"] if force else []), str(wt_path)]
        _remove_with_retry(root, args, wt_path, force=force)
    _git(root, "worktree", "prune", check=False)
    _git(root, "branch", "-D", record.branch, check=False)
    return registry.remove(worktree_id)


def keep_work(repo_path: Path, worktree_id: str) -> str:
    """Keep what only this worktree has, before it is deleted; return the commit, "" for nothing.

    Its commits and unsaved changes stay under `refs/leafgit/deleted/`, which nothing pushes:
    `git branch <name> <commit>` brings them back.
    """
    root = repo_path.resolve()
    record = WorktreeRegistry(root).get(worktree_id)
    if record is None:
        return ""  # refused by the deletion itself
    folder = root / record.rel_path
    tip = _git(root, "rev-parse", "-q", "--verify", record.branch, check=False).stdout.strip()
    if tip and (folder / ".git").exists():
        with tempfile.TemporaryDirectory(prefix="leafgit-") as tmp:
            index = Path(tmp) / "index"
            _git(folder, "read-tree", "HEAD", index=index)
            _git(folder, "add", "-A", index=index)
            tree = _git(folder, "write-tree", index=index).stdout.strip()
        if tree != _git(folder, "rev-parse", "HEAD^{tree}").stdout.strip():
            who = ("-c", "user.name=LeafGit", "-c", "user.email=leafgit@localhost")
            text = f"Unsaved changes of the deleted worktree {record.name}"
            made = _git(folder, *who, "commit-tree", tree, "-p", "HEAD", "-m", text)
            tip = made.stdout.strip()
    if (
        not tip
        or _git(root, "merge-base", "--is-ancestor", tip, "HEAD", check=False).returncode == 0
    ):
        return ""
    _git(root, "update-ref", f"refs/leafgit/deleted/{worktree_id}/{tip[:12]}", tip)
    return tip


def resolve_workspace_path(
    repo_path: Path, worktree_id: str | None = None
) -> tuple[Path, bool, WorktreeRecord | None]:
    """Return `(workspace_path, is_main, record)` for the requested or active worktree."""
    root = repo_path.resolve()
    if worktree_id == "main":
        return root, True, None
    registry = WorktreeRegistry(root)
    record = registry.active() if worktree_id is None else registry.get(worktree_id)
    if record is None:
        if worktree_id is not None:
            raise WorktreeError(f"Worktree '{worktree_id}' not found.")
        return root, True, None
    wt_path = (root / record.rel_path).resolve()
    if not wt_path.is_dir():
        raise WorktreeError(f"Worktree folder is missing on disk: {record.rel_path}")
    return wt_path, False, record


def _untracked_line_count(path: Path) -> int:
    try:
        if not path.is_file() or path.stat().st_size > 512_000:
            return 0
        raw = path.read_bytes()
    except OSError:
        return 0
    if b"\0" in raw:
        return 0
    return len(raw.decode("utf-8", errors="replace").splitlines())


def worktree_diff_stats(workspace_path: Path, *, base_ref: str = "main") -> dict[str, Any]:
    """Return added/deleted line counts against `base_ref` (incl. live edits) + dirty count."""
    added = deleted = files = 0
    mb = _git(workspace_path, "merge-base", base_ref, "HEAD", check=False)
    diff_base = mb.stdout.strip() if mb.returncode == 0 and mb.stdout.strip() else base_ref
    diff = _git(workspace_path, "diff", "--numstat", "--no-renames", "-z", diff_base, check=False)
    seen: set[str] = set()
    if diff.returncode == 0:
        for line in filter(None, diff.stdout.split("\0")):
            parts = line.split("\t", 2)
            seen.add(parts[2])
            files += 1
            if parts[0].isdigit():
                added += int(parts[0])
            if parts[1].isdigit():
                deleted += int(parts[1])
    others = ("ls-files", "--others", "--exclude-standard", "-z")
    untracked = _git(workspace_path, *others, check=False).stdout
    for rel in sorted(set(filter(None, untracked.split("\0"))) - seen):
        files += 1
        added += _untracked_line_count(workspace_path / rel)
    status = _git(workspace_path, "status", "--porcelain", "-z", check=False)
    dirty_files = [path for _, path in parse_porcelain_z(status.stdout)]
    return {
        "added": added,
        "deleted": deleted,
        "files": files,
        "dirty": len(dirty_files),
        "dirty_files": dirty_files,
    }


def read_main_file(repo_path: Path, rel_path: str, *, ref: str = "main") -> str:
    """Read a file from `main` (read-only) via `git show <ref>:<rel_path>`."""
    clean = rel_path.strip().lstrip("/")
    posix = PurePosixPath(clean)
    if not clean or posix.is_absolute() or ".." in posix.parts or clean.startswith("-"):
        raise WorktreeError(f"Invalid repository path: {rel_path!r}")
    if ref.startswith("-") or not ref.strip():
        raise WorktreeError(f"Invalid Git ref: {ref!r}")
    return _git(repo_path.resolve(), "show", f"{ref}:{posix.as_posix()}").stdout


def worktree_status_summary(repo_path: Path) -> dict[str, Any]:
    """Return full status of `main` and all registered native worktrees for UI/CLI/MCP."""
    root = repo_path.resolve()
    registry = WorktreeRegistry(root)
    try:
        data = registry.load()
    except WorktreeRegistryError as exc:
        raise WorktreeError(str(exc)) from exc
    branch_proc = _git(root, "rev-parse", "--abbrev-ref", "HEAD", check=False)
    main_branch = branch_proc.stdout.strip() or "main"
    main_stats = worktree_diff_stats(root, base_ref=main_branch)

    # A worktree whose folder is gone is not the workspace: the page works in main then.
    current = data.worktrees.get(data.active_worktree_id or "")
    active = current.worktree_id if current and (root / current.rel_path).is_dir() else None
    entries: list[dict[str, Any]] = []
    for rec in data.worktrees.values():
        wt_path = root / rec.rel_path
        exists = wt_path.is_dir()
        stats = (
            worktree_diff_stats(wt_path, base_ref=main_branch)
            if exists
            else {
                "added": 0,
                "deleted": 0,
                "files": 0,
                "dirty": 0,
                "dirty_files": [],
            }
        )
        entries.append(
            {
                **rec.model_dump(mode="json"),
                "active": active == rec.worktree_id,
                "exists": exists,
                **stats,
            }
        )
    return {
        "main_branch": main_branch,
        "main_dirty": main_stats["dirty"],
        "active_worktree_id": active,
        "worktrees": entries,
    }
