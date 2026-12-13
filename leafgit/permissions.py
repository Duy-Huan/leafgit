"""4-level Permission Access, `protect_main_branch` enforcement, and Direct Mode checkpoints."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any, Literal

PermissionLevel = Literal["ask", "accept_edits", "approve_safe", "full"]
PERMISSION_LEVELS: tuple[PermissionLevel, ...] = ("ask", "accept_edits", "approve_safe", "full")

SAFE_COMMAND_PREFIXES: tuple[str, ...] = (
    "pdflatex",
    "xelatex",
    "lualatex",
    "latexmk",
    "bibtex",
    "biber",
    "chktex",
    "git status",
    "git diff",
    "git log",
)
_UNSAFE_SHELL_RE = re.compile(r"[;&|`$><\n\r]")


class PermissionError(Exception):
    """Raised when an operation is blocked by permission level or `protect_main_branch`."""


def normalize_permission(value: str | None) -> PermissionLevel:
    raw = (value or "").strip().lower()
    if raw == "accept_edits":
        return "accept_edits"
    if raw == "approve_safe":
        return "approve_safe"
    if raw == "full":
        return "full"
    return "ask"


def allow_write(
    *,
    is_main: bool,
    protect_main_branch: bool,
    is_controlled_inline_patch: bool = False,
) -> bool:
    """Single backend/MCP write gate for `protect_main_branch`."""
    return (not is_main) or (not protect_main_branch) or is_controlled_inline_patch


def check_write(
    *,
    is_main: bool,
    protect_main_branch: bool,
    is_controlled_inline_patch: bool = False,
) -> None:
    """Raise `PermissionError` if writing to the active workspace is blocked."""
    if not allow_write(
        is_main=is_main,
        protect_main_branch=protect_main_branch,
        is_controlled_inline_patch=is_controlled_inline_patch,
    ):
        raise PermissionError(
            "Direct writes on `main` are blocked while `protect_main_branch` is enabled. "
            "Switch to a Worktree, use Inline AI Edit, or disable protection in Project settings."
        )


def effective_permission(
    requested: str | None, *, is_main: bool, protect_main_branch: bool
) -> PermissionLevel:
    """Clamp requested permission to `ask` on protected `main`."""
    level = normalize_permission(requested)
    if is_main and protect_main_branch:
        return "ask"
    return level


def is_safe_command(command: str) -> bool:
    """Whether a shell command is in the `approve_safe` whitelist with no shell chaining."""
    text = command.strip()
    if not text or _UNSAFE_SHELL_RE.search(text):
        return False
    return any(text == prefix or text.startswith(prefix + " ") for prefix in SAFE_COMMAND_PREFIXES)


def create_checkpoint(repo_path: Path) -> str:
    """Create a non-destructive `git stash create` checkpoint before Direct Mode runs on `main`."""
    proc = subprocess.run(
        ["git", "stash", "create"],
        cwd=str(repo_path.resolve()),
        text=True,
        errors="replace",
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        return ""
    return proc.stdout.strip()


def undo_checkpoint(repo_path: Path, checkpoint_sha: str = "") -> dict[str, Any]:
    """Restore tracked files to HEAD (and apply a stash checkpoint if given). Never pushes."""
    root = repo_path.resolve()
    reset = subprocess.run(
        ["git", "checkout", "--", "."],
        cwd=str(root),
        text=True,
        errors="replace",
        capture_output=True,
        check=False,
    )
    if reset.returncode != 0:
        raise PermissionError(reset.stderr.strip() or "Could not reset working tree.")
    applied = False
    if checkpoint_sha.strip():
        sha = checkpoint_sha.strip()
        if not re.fullmatch(r"[0-9a-f]{7,40}", sha):
            raise PermissionError(f"Invalid checkpoint SHA: {sha!r}")
        ap = subprocess.run(
            ["git", "stash", "apply", sha],
            cwd=str(root),
            text=True,
            errors="replace",
            capture_output=True,
            check=False,
        )
        if ap.returncode != 0:
            raise PermissionError(ap.stderr.strip() or f"Could not apply checkpoint {sha}.")
        applied = True
    return {"restored": True, "checkpoint_applied": applied}
