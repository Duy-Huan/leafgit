"""Real-time event bus and cross-process file lock for CLI, MCP, and Web UI sync."""

from __future__ import annotations

import asyncio
import fcntl
import json
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import Any

from pydantic import BaseModel, Field

from leafgit.registry import get_default_config_dir


class SyncEvent(BaseModel):
    """Structured real-time event shared across CLI, MCP, and Web UI."""

    event_type: str
    project: str | None = None
    message: str
    payload: dict[str, Any] = Field(default_factory=dict)
    timestamp: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


class FileLock:
    """Advisory cross-process file lock using fcntl.flock."""

    def __init__(self, lock_path: Path) -> None:
        self.lock_path = lock_path
        self._fp: Any = None

    def __enter__(self) -> FileLock:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        self._fp = self.lock_path.open("a+", encoding="utf-8")
        fcntl.flock(self._fp.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        if self._fp is not None:
            fcntl.flock(self._fp.fileno(), fcntl.LOCK_UN)
            self._fp.close()
            self._fp = None


class EventBus:
    """Pub/sub event bus with JSONL persistence for cross-process status sync."""

    def __init__(self, config_dir: Path | None = None) -> None:
        self.config_dir = config_dir if config_dir is not None else get_default_config_dir()
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.event_log_path = self.config_dir / "events.jsonl"
        self.lock_path = self.config_dir / "leafgit.lock"
        self._subscribers: dict[asyncio.Queue[SyncEvent], asyncio.AbstractEventLoop | None] = {}

    def subscribe(self) -> asyncio.Queue[SyncEvent]:
        """Register an async subscriber queue for WebSocket broadcasts."""
        queue: asyncio.Queue[SyncEvent] = asyncio.Queue()
        try:
            loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        self._subscribers[queue] = loop
        return queue

    def unsubscribe(self, queue: asyncio.Queue[SyncEvent]) -> None:
        """Remove a subscriber queue."""
        self._subscribers.pop(queue, None)

    def _persist(self, event: SyncEvent) -> None:
        with FileLock(self.lock_path), self.event_log_path.open("a", encoding="utf-8") as fp:
            fp.write(event.model_dump_json() + "\n")

    def publish_sync(self, event: SyncEvent) -> None:
        """Persist event and fan out to any active in-process subscribers."""
        self._persist(event)
        try:
            running: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        for queue, loop in list(self._subscribers.items()):
            if loop is None or loop is running:
                queue.put_nowait(event)
            elif not loop.is_closed():
                # asyncio.Queue is not thread-safe: wake the consumer on its own loop.
                loop.call_soon_threadsafe(queue.put_nowait, event)

    async def publish(self, event: SyncEvent) -> None:
        """Async wrapper to persist and broadcast a SyncEvent."""
        self.publish_sync(event)

    def recent_events(self, limit: int = 50) -> list[SyncEvent]:
        """Read the most recent persisted events from events.jsonl."""
        if not self.event_log_path.exists():
            return []
        events: list[SyncEvent] = []
        lines = self.event_log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        for line in reversed(lines):  # the log only grows: read no more of it than was asked for
            if len(events) == limit > 0:
                break
            if not line.strip():
                continue
            try:
                events.append(SyncEvent.model_validate(json.loads(line)))
            except (json.JSONDecodeError, ValueError):
                continue
        return events[::-1][-limit:]
