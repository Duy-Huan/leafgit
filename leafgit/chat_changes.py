"""What an agent turn changed in the paper, so the author can read it and undo it."""

from __future__ import annotations

import base64
import contextlib
import difflib
import json
import re
import subprocess
import uuid
from collections.abc import Collection
from pathlib import Path
from typing import Any

from leafgit.claim_check import VERDICTS_DIR, is_ours
from leafgit.fsutil import atomic_write_bytes, atomic_write_text

MAX_FILE = 1_000_000  # larger files are compared by size and time only, and cannot be undone
MAX_DIFF_LINES = 400
# Only their own tools may change these; whatever a turn did to them is put back at once.
PROTECTED = (".agents/issues/",)
# Written by LeafGit itself while an agent asks about the references: nothing to undo.
_SKIPPED = (".leafgit/", ".paper_materials/agent_sessions/", ".paper_materials/ref_cards/")
_ID = re.compile(r"[0-9a-f]{12}\Z")

Snapshot = dict[str, bytes | str]


def _listed(repo: Path) -> list[str]:
    proc = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=repo,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise ValueError("The chat needs a Git repository, to know what changed.")
    names = proc.stdout.decode("utf-8", errors="surrogateescape").split("\0")
    return sorted({n for n in names if n and not n.startswith(_SKIPPED)})


def snapshot(repo: Path) -> Snapshot:
    """The content of every file Git does not ignore."""
    found: Snapshot = {}
    for name in _listed(repo):
        path = repo / name
        if path.is_symlink() or not path.is_file():
            continue
        stat = path.stat()
        if stat.st_size > MAX_FILE:
            found[name] = f"{stat.st_size}:{stat.st_mtime_ns}"
        else:
            found[name] = path.read_bytes()
    return found


def _put(repo: Path, name: str, content: bytes | None) -> None:
    path = repo / name
    if content is None:
        path.unlink(missing_ok=True)
    else:
        atomic_write_bytes(path, content)


def _diff(name: str, before: bytes | str | None, after: bytes | str | None) -> str:
    try:
        old = before.decode("utf-8") if isinstance(before, bytes) else before
        new = after.decode("utf-8") if isinstance(after, bytes) else after
    except UnicodeDecodeError:
        return f"{name}: binary file changed"
    if isinstance(before, str) or isinstance(after, str):
        return f"{name}: large file changed (cannot be undone here)"
    lines = list(
        difflib.unified_diff(
            (old or "").splitlines(),
            (new or "").splitlines(),
            f"a/{name}" if before is not None else "/dev/null",
            f"b/{name}" if after is not None else "/dev/null",
            lineterm="",
        )
    )
    if len(lines) > MAX_DIFF_LINES:
        lines = [*lines[:MAX_DIFF_LINES], f"… {len(lines) - MAX_DIFF_LINES} more lines"]
    return "\n".join(lines)


LIVE_DIFF_LINES = 200


def live_diffs(repo: Path, before: Snapshot | None, paths: list[str]) -> list[dict[str, Any]]:
    """The diff of each of `paths` on disk against the start of the turn, for the live chat.

    Only files inside `repo` that changed are listed; without a snapshot (no Git) nothing is.
    """
    if before is None:
        return []
    root = repo.resolve()
    shown: list[dict[str, Any]] = []
    for raw in dict.fromkeys(paths):
        try:
            target = (root / raw).resolve()
            name = target.relative_to(root).as_posix()
        except (ValueError, OSError):
            continue
        if name.startswith(_SKIPPED) or not target.is_file():
            continue
        after: bytes | str
        stat = target.stat()
        try:
            after = (
                f"{stat.st_size}:{stat.st_mtime_ns}"
                if stat.st_size > MAX_FILE
                else target.read_bytes()
            )
        except OSError:
            continue
        old = before.get(name)
        if old == after:
            continue
        text = _diff(name, old, after)
        lines = text.splitlines()
        added = sum(1 for x in lines if x.startswith("+") and not x.startswith("+++"))
        removed = sum(1 for x in lines if x.startswith("-") and not x.startswith("---"))
        if len(lines) > LIVE_DIFF_LINES:
            text = "\n".join(
                [*lines[:LIVE_DIFF_LINES], f"… {len(lines) - LIVE_DIFF_LINES} more lines"]
            )
        shown.append({"path": name, "diff": text, "added": added, "removed": removed})
    return shown


def relative_step(text: str, paths: list[str], root: Path) -> tuple[str, list[str]]:
    """The label and paths of a step with the files of the workspace named from its root.

    Agents report absolute paths; the label shows `main.tex`, not `worktrees/chat-1/main.tex`.
    """
    from leafgit.agent_stream import short_path

    kept: list[str] = []
    for raw in paths:
        path = Path(raw)
        rel = raw
        if path.is_absolute():
            for base, found in ((root, path), (root.resolve(), path.resolve())):
                if found.is_relative_to(base):
                    rel = found.relative_to(base).as_posix()
                    break
        if rel != raw:
            text = text.replace(short_path(raw), rel)
        kept.append(rel)
    return text, kept


def track_step(
    steps: list[dict[str, Any]], kind: str, text: str, meta: dict[str, Any]
) -> dict[str, Any]:
    """Apply a `tool_use` / `tool_result` event to the turn's steps and return the step it hit.

    A step is found by the tool's id, then by `step_index`, then it is the last running one; a
    result never replaces the label with a bare word.
    """
    tid, sidx = meta.get("id") or "", meta.get("step_index")

    def find(*, running: bool) -> dict[str, Any] | None:
        for key, want in (("id", tid), ("step_index", sidx)):
            if want in ("", None):
                continue
            for s in reversed(steps):
                if s.get(key) == want and (s["status"] == "running" or not running):
                    found: dict[str, Any] = s
                    return found
        if not running:
            return None
        last: dict[str, Any] | None = next(
            (s for s in reversed(steps) if s["status"] == "running"), None
        )
        return last

    if kind == "tool_use":
        step = find(running=False) if meta.get("update") else None
        if step is None:
            step = {"label": text, "status": "running", "id": tid, "step_index": sidx}
            steps.append(step)
        else:
            step["label"] = text
        if meta.get("paths"):
            step["paths"] = meta["paths"]
        return step
    step = find(running=True)
    if step is None:
        step = {"label": text, "status": "running", "id": tid, "step_index": sidx}
        steps.append(step)
    elif text and text not in ("ok", "error"):
        step["label"] = text
    step["status"] = "error" if meta.get("is_error") else "done"
    if meta.get("paths"):
        step["paths"] = meta["paths"]
    if meta.get("error"):
        step["error"] = meta["error"]
    return step


def _encode(content: bytes | str | None) -> str | None:
    return base64.b64encode(content).decode("ascii") if isinstance(content, bytes) else None


def _decode(content: str | None) -> bytes | None:
    return None if content is None else base64.b64decode(content)


def _store(repo: Path, change_id: str) -> Path:
    if not _ID.match(change_id):
        raise KeyError(f"Unknown change: {change_id}")
    return repo / ".leafgit" / "changes" / f"{change_id}.json"


def record(repo: Path, before: Snapshot, locked: Collection[str] = ()) -> dict[str, Any] | None:
    """Compare with `before`; None when nothing changed. `locked`: files the author locked at the
    start of the turn; a change to them is put back."""
    after = snapshot(repo)
    files: list[dict[str, Any]] = []
    refused: list[str] = []
    locked_back: list[str] = []
    for name in sorted(set(before) | set(after)):
        old, new = before.get(name), after.get(name)
        if old == new:
            continue
        if name.startswith(PROTECTED) and not isinstance(old, str):
            _put(repo, name, old)
            refused.append(name)
            continue
        if name.startswith(VERDICTS_DIR):  # `ref_check` wrote it, or the agent did, to pass
            if isinstance(new, bytes) and not isinstance(old, str) and not is_ours(repo, name, new):
                _put(repo, name, old)
                refused.append(name)
            continue
        if name in locked and not isinstance(old, str):
            _put(repo, name, old)
            locked_back.append(name)
            continue
        files.append(
            {
                "path": name,
                "diff": _diff(name, old, new),
                "undoable": not isinstance(old, str) and not isinstance(new, str),
                "before": _encode(old),
                "after": _encode(new),
            }
        )
    if not files and not refused and not locked_back:
        return None
    change = {"change_id": uuid.uuid4().hex[:12], "undone": False, "files": files}
    atomic_write_text(_store(repo, str(change["change_id"])), json.dumps(change))
    return {**public(change), "refused": refused, "locked_back": locked_back}


def public(change: dict[str, Any]) -> dict[str, Any]:
    """The change without the stored file contents."""
    files = [{k: f[k] for k in ("path", "diff", "undoable")} for f in change["files"]]
    return {"change_id": change["change_id"], "undone": change["undone"], "files": files}


def load(repo: Path, change_id: str) -> dict[str, Any]:
    path = _store(repo, change_id)
    if not path.is_file():
        raise KeyError(f"Unknown change: {change_id}")
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def is_undone(roots: Collection[Path], change_id: str) -> bool | None:
    """Whether a change was undone; None when no folder has it any more."""
    for root in roots:
        with contextlib.suppress(KeyError, OSError, ValueError):
            return bool(load(root, change_id)["undone"])
    return None


def undo(repo: Path, change_id: str) -> dict[str, Any]:
    """Put the files back, only if none of them was touched since."""
    change = load(repo, change_id)
    if change["undone"]:
        raise ValueError("This change was already undone.")
    files = [f for f in change["files"] if f["undoable"]]
    for f in files:
        path = repo / f["path"]
        if path.is_symlink() or not path.resolve().is_relative_to(repo.resolve()):
            raise ValueError(f"{f['path']} is not a file of this paper.")
        current = path.read_bytes() if path.is_file() else None
        if current != _decode(f["after"]):
            raise ValueError(f"{f['path']} was edited since; undo it by hand.")
    for f in files:
        _put(repo, f["path"], _decode(f["before"]))
    change["undone"] = True
    atomic_write_text(_store(repo, change_id), json.dumps(change))
    return public(change)
