"""Files the author locked against AI agents (a finished `refs.bib`).

The lock is kept per project in `projects.yaml` (`ProjectConfig.locked_files`) and applies to the
same relative path in every worktree. It stops agents only: the editor, the Reference Manager and
Overleaf sync pulls still write the file. Only a person unlocks (a terminal or the Web UI); there
is no MCP tool for it.
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath

from leafgit.registry import ProjectConfig, ProjectRegistry


class FileLockError(ValueError):
    """A path that cannot be locked, or a file an agent may not change."""


def normalize(rel: str) -> str:
    """The POSIX form of a path inside the paper; refuses empty, absolute and `..` paths."""
    text = str(rel).strip().replace("\\", "/")
    if not text or "\x00" in text or text.startswith("/"):
        raise FileLockError(f"'{rel}' is not a path inside the paper.")
    parts = [p for p in PurePosixPath(text).parts if p != "."]
    if not parts or ".." in parts:
        raise FileLockError(f"'{rel}' is not a path inside the paper.")
    return "/".join(parts)


def locked_paths(proj: ProjectConfig) -> list[str]:
    """The locked files of a project, sorted."""
    return sorted(proj.locked_files)


def is_locked(proj: ProjectConfig, rel: str) -> bool:
    """Whether the file is locked; a path that cannot be normalised is not."""
    try:
        return normalize(rel) in proj.locked_files
    except FileLockError:
        return False


def refuse_if_locked(proj: ProjectConfig, rel: str) -> None:
    """Raise the message an agent sees when it tries to change a locked file."""
    if is_locked(proj, rel):
        name = normalize(rel)
        raise FileLockError(
            f"{name} is locked by the author; propose the change in your reply instead."
        )


def lock(registry: ProjectRegistry, project: str, rel: str) -> ProjectConfig:
    """Lock a file of the project (idempotent)."""
    proj = registry.get_project(project)
    name = normalize(rel)
    if name in proj.locked_files:
        return proj
    return registry.update_project(proj.name, locked_files=sorted({*proj.locked_files, name}))


def unlock(registry: ProjectRegistry, project: str, rel: str) -> ProjectConfig:
    """Unlock a file of the project (idempotent). Callers must be a person, never an agent."""
    proj = registry.get_project(project)
    name = normalize(rel)
    if name not in proj.locked_files:
        return proj
    return registry.update_project(
        proj.name, locked_files=[f for f in proj.locked_files if f != name]
    )


def workspace_roots(proj: ProjectConfig) -> list[Path]:
    """The main checkout and every worktree of the paper."""
    from leafgit.worktree_registry import WorktreeRegistry

    roots = [proj.path]
    for record in WorktreeRegistry(proj.path).list_records():
        roots.append((proj.path / record.rel_path).resolve())
    return roots


def claude_deny_rules(proj: ProjectConfig, extra_roots: list[Path] | None = None) -> list[str]:
    """`permissions.deny` rules of Claude Code: `Edit(<abs>)` and `Write(<abs>)` per locked file."""
    roots = [*workspace_roots(proj), *(extra_roots or [])]
    rules: list[str] = []
    for rel in locked_paths(proj):
        for root in dict.fromkeys(r.resolve() for r in roots):
            rules += [f"{tool}({root / rel})" for tool in ("Edit", "Write")]
    return rules


def context_notice(locked: list[str]) -> str:
    """The line of the agent context that names the locked files."""
    names = ", ".join(f"`{n}`" for n in sorted(locked))
    return (
        f"- LOCKED by the author, never edit, rewrite, normalise or delete: {names}. "
        "Propose any change in your reply instead; a change to them is put back at the end "
        "of the turn."
    )
