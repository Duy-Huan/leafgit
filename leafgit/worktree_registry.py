"""Local registry for LeafGit native Git worktrees (`.leafgit/registry/worktrees.json`)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from leafgit.fsutil import atomic_write_text, one_writer

WORKTREES_REL = ".leafgit/worktrees"
REGISTRY_REL = ".leafgit/registry/worktrees.json"
BRANCH_PREFIX = "leafgit/wt/"


class WorktreeRegistryError(Exception):
    """Raised when the local worktree registry cannot be read or updated."""


class WorktreeRecord(BaseModel):
    """Metadata for a single local LeafGit worktree."""

    worktree_id: str
    name: str
    branch: str
    rel_path: str
    created_at: str
    primary_session_id: int | None = None
    popup_session_id: int | None = None


class WorktreeRegistryData(BaseModel):
    """Serializable registry persisted in `.leafgit/registry/worktrees.json`."""

    version: int = 1
    active_worktree_id: str | None = None
    worktrees: dict[str, WorktreeRecord] = Field(default_factory=dict)


class WorktreeRegistry:
    """Manages local worktree registrations for a single paper repository."""

    def __init__(self, repo_path: Path) -> None:
        self.repo_path = repo_path.resolve()
        self.registry_file = self.repo_path / REGISTRY_REL

    def load(self) -> WorktreeRegistryData:
        if not self.registry_file.exists():
            return WorktreeRegistryData()
        try:
            raw = json.loads(self.registry_file.read_text(encoding="utf-8"))
            return WorktreeRegistryData.model_validate(raw)
        except (OSError, ValueError, ValidationError) as exc:
            raise WorktreeRegistryError(
                f"Corrupted worktree registry {self.registry_file}: {exc}"
            ) from exc

    def save(self, data: WorktreeRegistryData) -> None:
        self.registry_file.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(
            self.registry_file,
            json.dumps(data.model_dump(mode="json"), indent=2, sort_keys=True) + "\n",
        )

    def list_records(self) -> list[WorktreeRecord]:
        data = self.load()
        return list(data.worktrees.values())

    def get(self, worktree_id: str) -> WorktreeRecord | None:
        return self.load().worktrees.get(worktree_id)

    def active(self) -> WorktreeRecord | None:
        data = self.load()
        if not data.active_worktree_id:
            return None
        return data.worktrees.get(data.active_worktree_id)

    @one_writer(lambda self, *_a, **_k: self.repo_path)
    def set_active(self, worktree_id: str | None) -> WorktreeRecord | None:
        data = self.load()
        if worktree_id is None or worktree_id == "main":
            data.active_worktree_id = None
            self.save(data)
            return None
        record = data.worktrees.get(worktree_id)
        if record is None:
            raise WorktreeRegistryError(f"Worktree '{worktree_id}' is not registered.")
        data.active_worktree_id = worktree_id
        self.save(data)
        return record

    @one_writer(lambda self, *_a, **_k: self.repo_path)
    def register(self, record: WorktreeRecord, *, activate: bool = True) -> WorktreeRecord:
        data = self.load()
        if record.worktree_id in data.worktrees:
            raise WorktreeRegistryError(f"Worktree '{record.worktree_id}' already exists.")
        data.worktrees[record.worktree_id] = record
        if activate:
            data.active_worktree_id = record.worktree_id
        self.save(data)
        return record

    @one_writer(lambda self, *_a, **_k: self.repo_path)
    def remove(self, worktree_id: str) -> WorktreeRecord:
        data = self.load()
        record = data.worktrees.pop(worktree_id, None)
        if record is None:
            raise WorktreeRegistryError(f"Worktree '{worktree_id}' is not registered.")
        if data.active_worktree_id == worktree_id:
            data.active_worktree_id = None
        self.save(data)
        return record

    @one_writer(lambda self, *_a, **_k: self.repo_path)
    def set_sessions(
        self,
        worktree_id: str,
        *,
        primary_session_id: int | None = None,
        popup_session_id: int | None = None,
    ) -> WorktreeRecord:
        data = self.load()
        record = data.worktrees.get(worktree_id)
        if record is None:
            raise WorktreeRegistryError(f"Worktree '{worktree_id}' is not registered.")
        updates: dict[str, Any] = {}
        if primary_session_id is not None:
            updates["primary_session_id"] = primary_session_id
        if popup_session_id is not None:
            updates["popup_session_id"] = popup_session_id
        updated = record.model_copy(update=updates)
        data.worktrees[worktree_id] = updated
        self.save(data)
        return updated
