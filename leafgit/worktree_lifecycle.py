"""Worktree lifecycle management: workspace pinning (`run_id` -> `worktree_id`) and cleanup."""

from __future__ import annotations

import shutil
import threading
from pathlib import Path
from typing import Any

from leafgit.worktree_manager import WorktreeError, keep_work, remove_worktree


class WorkspacePinRegistry:
    """Pins each active agent `run_id` to its `worktree_id` so UI switching never misroutes it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pins: dict[str, str] = {}

    def pin(self, run_id: str, worktree_id: str) -> None:
        with self._lock:
            self._pins[run_id] = worktree_id

    def unpin(self, run_id: str) -> str | None:
        with self._lock:
            return self._pins.pop(run_id, None)

    def worktree_of(self, run_id: str) -> str | None:
        with self._lock:
            return self._pins.get(run_id)

    def active_runs(self, worktree_id: str) -> list[str]:
        with self._lock:
            return [rid for rid, wid in self._pins.items() if wid == worktree_id]

    def has_active_runs(self, worktree_id: str) -> bool:
        return bool(self.active_runs(worktree_id))


def transcripts_dir(repo_path: Path, worktree_id: str) -> Path:
    """Where a worktree's `transcript.jsonl` and `popup_transcript.jsonl` live."""
    return repo_path.resolve() / ".leafgit" / "transcripts" / worktree_id


def cleanup_worktree(
    repo_path: Path,
    worktree_id: str,
    pins: WorkspacePinRegistry,
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Delete a worktree, its local branch, and its linked transcripts unless a run is active."""
    active = pins.active_runs(worktree_id)
    if active:
        raise WorktreeError(
            f"Cannot delete worktree '{worktree_id}' while {len(active)} agent run(s) are active."
        )
    kept = keep_work(repo_path, worktree_id)
    removed = remove_worktree(repo_path, worktree_id, force=force)
    tdir = transcripts_dir(repo_path, worktree_id)
    removed_transcripts = False
    if tdir.exists():
        shutil.rmtree(tdir, ignore_errors=True)
        removed_transcripts = True
    return {
        "removed": removed.model_dump(mode="json"),
        "removed_transcripts": removed_transcripts,
        "kept": kept,
    }
