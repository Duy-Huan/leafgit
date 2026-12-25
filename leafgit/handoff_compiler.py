"""0-token Cross-Agent Handoff Compiler and unified per-worktree JSONL transcripts."""

from __future__ import annotations

import contextlib
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from leafgit.fsutil import lines_of
from leafgit.git_ops import PLAIN_NAMES
from leafgit.worktree_lifecycle import transcripts_dir


def transcript_path(repo_path: Path, worktree_id: str, *, popup: bool = False) -> Path:
    """Return path to `transcript.jsonl` (Primary) or `popup_transcript.jsonl` (Popup Chat)."""
    wid = worktree_id.strip() or "main"
    filename = "popup_transcript.jsonl" if popup else "transcript.jsonl"
    return transcripts_dir(repo_path, wid) / filename


def append_turn(
    repo_path: Path,
    worktree_id: str,
    *,
    role: str,
    content: str,
    provider: str = "",
    model: str = "",
    popup: bool = False,
) -> Path:
    """Append one normalized chat turn to the worktree's JSONL transcript."""
    path = transcript_path(repo_path, worktree_id, popup=popup)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "ts": datetime.now(UTC).isoformat(),
        "role": role,
        "provider": provider,
        "model": model,
        "content": content,
    }
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return path


def read_transcript(
    repo_path: Path, worktree_id: str, *, popup: bool = False, limit: int = 20
) -> list[dict[str, Any]]:
    """Read the most recent `limit` turns from the worktree transcript."""
    path = transcript_path(repo_path, worktree_id, popup=popup)
    if not path.is_file():
        return []
    turns: list[dict[str, Any]] = []
    for line in lines_of(path.read_text(encoding="utf-8", errors="replace")):
        if not line.strip():
            continue
        with contextlib.suppress(ValueError):
            obj = json.loads(line)
            if isinstance(obj, dict) and "role" in obj and "content" in obj:
                turns.append(obj)
    return turns[-limit:] if limit > 0 else turns


def _git_output(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "--no-optional-locks", *PLAIN_NAMES, *args],  # never hold index.lock
        cwd=str(cwd),
        text=True,
        errors="replace",
        capture_output=True,
        check=False,
    )
    return proc.stdout.strip() if proc.returncode == 0 else ""


def compile_handoff(
    repo_path: Path,
    workspace_path: Path,
    worktree_id: str,
    *,
    popup: bool = False,
    max_turns: int = 8,
    max_diff_chars: int = 4000,
) -> str:
    """Compile a 0-token `<session_handoff>` XML block from transcript + current git diff."""
    turns = read_transcript(repo_path, worktree_id, popup=popup, limit=max_turns)
    status = _git_output(workspace_path, "status", "--short")
    diff = _git_output(workspace_path, "diff", "--stat")
    patch = _git_output(workspace_path, "diff")
    if len(patch) > max_diff_chars:
        patch = patch[:max_diff_chars] + "\n... [truncated]"

    parts = [f'<session_handoff worktree="{worktree_id or "main"}">']
    if turns:
        parts.append("<recent_turns>")
        for turn in turns:
            who = turn.get("role", "user")
            prov = turn.get("provider") or ""
            tag = f"{who} ({prov})" if prov else who
            text = str(turn.get("content", "")).strip()
            if len(text) > 1200:
                text = text[:1200] + "..."
            parts.append(f"[{tag}]: {text}")
        parts.append("</recent_turns>")
    if status:
        parts.append(f"<git_status>\n{status}\n</git_status>")
    if diff:
        parts.append(f"<git_diff_stat>\n{diff}\n</git_diff_stat>")
        parts.append(f"<git_diff>\n{patch}\n</git_diff>")
    parts.append("</session_handoff>")
    return "\n".join(parts)
