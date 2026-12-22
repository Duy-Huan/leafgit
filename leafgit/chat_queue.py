"""Messages written while an agent is still answering: a per-chat queue kept on the server.

The page adds a message here instead of starting a second turn. The server starts the next
one itself when a turn ends normally, or the author presses Steer (``web/chat_queue_routes.py``).
One JSON file in the config directory, so it survives a reload and is the same in two tabs.
It holds the text of a message and its settings; never a token or a cookie.
"""

from __future__ import annotations

import contextlib
import json
import os
import threading
import uuid
from pathlib import Path
from typing import Any

QUEUE_FILE = "chat_queue.json"
MAX_ITEMS = 50  # per chat
MAX_PROMPT_CHARS = 200_000

# What a queued message keeps of the dispatch request.
_FIELDS = (
    "prompt",
    "provider",
    "model_name",
    "effort",
    "permission",
    "worktree_id",
    "skills",
    "refs",
    "attachments",
    "pending_handoff",
)


class QueueError(ValueError):
    """The queue refused a change (full, empty message, unknown message)."""


class ChatQueue:
    """Thread-safe queues keyed by chat session id, stored in ``<config_dir>/chat_queue.json``."""

    def __init__(self, config_dir: Path) -> None:
        self.path = Path(config_dir) / QUEUE_FILE
        self._lock = threading.Lock()

    def _load(self) -> dict[str, list[dict[str, Any]]]:
        try:
            data = json.loads(self.path.read_text("utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save(self, data: dict[str, list[dict[str, Any]]]) -> None:
        data = {k: v for k, v in data.items() if v}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f"{self.path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            tmp.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
            tmp.replace(self.path)
        finally:
            with contextlib.suppress(OSError):
                tmp.unlink()

    def list(self, session_id: int | str) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._load().get(str(session_id), []))

    def add(self, session_id: int | str, fields: dict[str, Any], *, front: bool = False) -> dict:
        """Append a message (or put it back at the front) and return the stored item."""
        prompt = str(fields.get("prompt") or "")
        attachments = list(fields.get("attachments") or [])
        if not prompt.strip() and not attachments:
            raise QueueError("An empty message cannot be queued.")
        if len(prompt) > MAX_PROMPT_CHARS:
            raise QueueError("The message is too long to queue.")
        item: dict[str, Any] = {k: fields.get(k) for k in _FIELDS}
        item["prompt"] = prompt
        item["attachments"] = attachments
        item["skills"] = list(fields.get("skills") or [])
        item["refs"] = list(fields.get("refs") or [])
        item["id"] = str(fields.get("id") or uuid.uuid4().hex[:12])
        with self._lock:
            data = self._load()
            items = data.setdefault(str(session_id), [])
            if len(items) >= MAX_ITEMS:
                raise QueueError(f"At most {MAX_ITEMS} messages can wait in one chat.")
            items.insert(0 if front else len(items), item)
            self._save(data)
        return item

    def get(self, session_id: int | str, item_id: str) -> dict[str, Any] | None:
        return next((i for i in self.list(session_id) if i["id"] == item_id), None)

    def remove(self, session_id: int | str, item_id: str) -> dict[str, Any] | None:
        """Take one item out of the queue and return it (``None`` when it is not there)."""
        with self._lock:
            data = self._load()
            items = data.get(str(session_id), [])
            found = next((i for i in items if i["id"] == item_id), None)
            if found is None:
                return None
            items.remove(found)
            self._save(data)
            return found

    def pop_first(self, session_id: int | str) -> dict[str, Any] | None:
        with self._lock:
            data = self._load()
            items = data.get(str(session_id), [])
            if not items:
                return None
            first = items.pop(0)
            self._save(data)
            return first

    def update(
        self,
        session_id: int | str,
        item_id: str,
        *,
        prompt: str | None = None,
        position: int | None = None,
    ) -> dict[str, Any] | None:
        """Edit the text and/or move the item to ``position`` (0 = next to run)."""
        with self._lock:
            data = self._load()
            items = data.get(str(session_id), [])
            found = next((i for i in items if i["id"] == item_id), None)
            if found is None:
                return None
            if prompt is not None:
                if not prompt.strip() and not found["attachments"]:
                    raise QueueError("An empty message cannot be queued.")
                if len(prompt) > MAX_PROMPT_CHARS:
                    raise QueueError("The message is too long to queue.")
                found["prompt"] = prompt
            if position is not None:
                items.remove(found)
                items.insert(max(0, min(position, len(items))), found)
            self._save(data)
            return found
