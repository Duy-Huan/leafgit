"""Hard-locked scoped inline edit engine preventing AI from modifying lines outside selection."""

from __future__ import annotations

import contextlib
import difflib
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from leafgit.fsutil import lines_of, one_writer, save_json, save_source


class ScopedEditTask(BaseModel):
    """A pinpoint LaTeX edit task locked to an exact line range in a single file."""

    edit_id: str
    project: str
    file_path: str
    start_line: int
    end_line: int
    original_latex: str
    instruction: str
    provider: str = "claude"
    session_uid: str = ""
    model: str = ""
    workspace: str = ""  # worktree folder relative to the repo; "" is the repo itself
    auto_apply: bool = False
    status: Literal["pending", "ready", "accepted", "rejected"] = "pending"
    proposed_latex: str | None = None
    unified_diff: str = ""
    explanation: str = ""
    error: str = ""
    history: list[dict[str, Any]] = Field(default_factory=list)
    created_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


class ScopedEditStore:
    """Repo-backed store for scoped inline edits with strict hard-locked slice replacement."""

    def __init__(self, repo_path: Path) -> None:
        self.repo_path = repo_path.resolve()
        self.store_path = (
            self.repo_path / ".paper_materials" / "agent_sessions" / "scoped_edits.json"
        )

    def _load_all(self) -> list[ScopedEditTask]:
        if not self.store_path.is_file():
            return []
        try:
            raw = json.loads(self.store_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return []
        if not isinstance(raw, list):
            return []
        tasks: list[ScopedEditTask] = []
        for item in raw:
            # The store is git-synced; skip records broken by a merge instead of failing all.
            with contextlib.suppress(ValueError, TypeError):
                tasks.append(ScopedEditTask(**item))
        return tasks

    def _save_all(self, tasks: list[ScopedEditTask]) -> None:
        save_json(
            self.store_path, json.dumps([t.model_dump() for t in tasks[-50:]], indent=2) + "\n"
        )

    def _find(self, edit_id: str) -> tuple[list[ScopedEditTask], ScopedEditTask]:
        tasks = self._load_all()
        task = next((t for t in tasks if t.edit_id == edit_id), None)
        if task is None:
            raise KeyError(f"Scoped edit task '{edit_id}' not found.")
        return tasks, task

    def _base(self, workspace: str) -> Path:
        base = (self.repo_path / workspace).resolve()
        if not base.is_relative_to(self.repo_path):
            raise ValueError("Workspace escapes repository directory.")
        return base

    def _resolve_target(self, file_path: str, workspace: str = "") -> Path:
        base = self._base(workspace)
        target = (base / file_path).resolve()
        if not target.is_relative_to(base):
            raise ValueError("Target file escapes repository directory.")
        if not target.is_file():
            raise FileNotFoundError(f"Target file not found: {file_path}")
        return target

    @one_writer(lambda self, *_a, **_k: self.repo_path)
    def create_task(
        self,
        project: str,
        file_path: str,
        start_line: int,
        end_line: int,
        instruction: str,
        provider: str = "claude",
        session_uid: str = "",
        auto_apply: bool = False,
        previous_edit_id: str = "",
        model: str = "",
        workspace: str = "",
    ) -> ScopedEditTask:
        """Create and lock a scoped edit task for exact 1-indexed lines [start_line..end_line]."""
        target = self._resolve_target(file_path, workspace)
        lines = lines_of(target.read_text(encoding="utf-8"))
        if start_line < 1 or end_line < start_line or end_line > len(lines):
            raise ValueError(
                f"Invalid line range {start_line}..{end_line} for {file_path} ({len(lines)} lines)."
            )
        original = "\n".join(lines[start_line - 1 : end_line])
        task = ScopedEditTask(
            edit_id=f"edit_{uuid.uuid4().hex[:10]}",
            project=project,
            file_path=target.relative_to(self._base(workspace)).as_posix(),
            model=model,
            workspace=workspace,
            start_line=start_line,
            end_line=end_line,
            original_latex=original,
            instruction=instruction.strip(),
            provider=provider.strip() or "claude",
            session_uid=session_uid.strip(),
            auto_apply=auto_apply,
        )
        tasks = self._load_all()
        earlier = next((t for t in tasks if t.edit_id == previous_edit_id), None)
        if earlier is not None and earlier.file_path == task.file_path:
            # A follow-up in the same mini chat: only the newest proposal can be accepted.
            turn = {
                "instruction": earlier.instruction,
                "proposed_latex": earlier.proposed_latex,
                "explanation": earlier.explanation,
            }
            task.history = [*earlier.history, turn][-6:]
            if earlier.status != "accepted":
                earlier.status = "rejected"
        tasks.append(task)
        self._save_all(tasks)
        return task

    def get_task(self, edit_id: str) -> ScopedEditTask | None:
        return next((t for t in self._load_all() if t.edit_id == edit_id), None)

    def list_tasks(self, limit: int = 20) -> list[ScopedEditTask]:
        return list(reversed(self._load_all()))[:limit]

    def get_task_with_context(self, edit_id: str, context_lines: int = 5) -> dict[str, Any]:
        """Return locked edit task plus read-only surrounding context lines for the AI."""
        task = self.get_task(edit_id)
        if task is None:
            raise KeyError(f"Scoped edit task '{edit_id}' not found.")
        target = self._resolve_target(task.file_path, task.workspace)
        lines = lines_of(target.read_text(encoding="utf-8"))
        before = lines[max(0, task.start_line - 1 - context_lines) : task.start_line - 1]
        after = lines[task.end_line : min(len(lines), task.end_line + context_lines)]
        return {
            **task.model_dump(),
            "readonly_context_before": "\n".join(before),
            "readonly_context_after": "\n".join(after),
        }

    def _refuse_applied(self, task: ScopedEditTask) -> None:
        """An applied edit is in the file: its record must keep saying so."""
        if task.status == "accepted":
            raise ValueError(f"Scoped edit task '{task.edit_id}' is already accepted.")

    @one_writer(lambda self, *_a, **_k: self.repo_path)
    def submit_proposal(
        self, edit_id: str, replacement_latex: str, explanation: str = ""
    ) -> ScopedEditTask:
        """Record an AI's scoped replacement proposal and compute a locked unified diff."""
        tasks, task = self._find(edit_id)
        self._refuse_applied(task)
        clean_replacement = replacement_latex.rstrip("\n")
        diff_lines = list(
            difflib.unified_diff(
                task.original_latex.splitlines(),
                clean_replacement.splitlines(),
                fromfile=f"{task.file_path}:L{task.start_line}-L{task.end_line} (original)",
                tofile=f"{task.file_path}:L{task.start_line}-L{task.end_line} (proposed)",
                lineterm="",
            )
        )
        task.proposed_latex = clean_replacement
        task.unified_diff = "\n".join(diff_lines)
        task.explanation = explanation.strip()
        task.status = "ready"
        self._save_all(tasks)
        if task.auto_apply:
            return self.accept_task(edit_id)
        return task

    @one_writer(lambda self, *_a, **_k: self.repo_path)
    def record_reply(self, edit_id: str, explanation: str = "", error: str = "") -> ScopedEditTask:
        """Record an answer that proposes no change, or why there is no answer."""
        tasks, task = self._find(edit_id)
        task.explanation = explanation.strip()
        task.error = error.strip()
        self._save_all(tasks)
        return task

    @one_writer(lambda self, *_a, **_k: self.repo_path)
    def accept_task(self, edit_id: str) -> ScopedEditTask:
        """Surgically apply ONLY lines [start_line..end_line], leaving all other lines untouched."""
        tasks, task = self._find(edit_id)
        if task.proposed_latex is None:
            raise ValueError(f"Scoped edit task '{edit_id}' has no proposed replacement yet.")
        if task.status != "ready":
            # Re-applying an insertion would duplicate it; a rejected proposal must stay rejected.
            raise ValueError(f"Scoped edit task '{edit_id}' is already {task.status}.")
        target = self._resolve_target(task.file_path, task.workspace)
        raw_text = target.read_text(encoding="utf-8")
        had_trailing_nl = raw_text.endswith("\n")
        lines = lines_of(raw_text)
        original = task.original_latex.split("\n")
        if lines[task.start_line - 1 : task.end_line] != original:
            # Lines added or removed above moved it; it is applied only where there is no doubt.
            size = len(original)
            found = [i for i in range(len(lines)) if lines[i : i + size] == original]
            if len(found) != 1:
                raise ValueError(
                    f"File '{task.file_path}' changed outside locked span "
                    f"L{task.start_line}-L{task.end_line}."
                )
            task.start_line, task.end_line = found[0] + 1, found[0] + size
        replacement_lines = lines_of(task.proposed_latex)
        new_lines = lines[: task.start_line - 1] + replacement_lines + lines[task.end_line :]
        new_text = "\n".join(new_lines) + ("\n" if had_trailing_nl else "")
        save_source(target, new_text)
        task.status = "accepted"
        self._save_all(tasks)
        return task

    @one_writer(lambda self, *_a, **_k: self.repo_path)
    def reject_task(self, edit_id: str) -> ScopedEditTask:
        """Reject a proposed scoped edit without modifying the LaTeX file."""
        tasks, task = self._find(edit_id)
        self._refuse_applied(task)
        task.status = "rejected"
        self._save_all(tasks)
        return task
