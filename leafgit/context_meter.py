"""How full a chat's context window is, from what each agent CLI reports itself.

One small file per chat in ``<config>/status/context``, written by the chat's turns and by the
status line of the CLI Terminal, so the ring follows both and outlives a restart. The size of the
window comes from the CLI too. What an agent does not report stays ``None``, never a guess of 0%.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

from leafgit.fsutil import atomic_write_text

_TAIL = 512 * 1024  # of a Codex session file; its token counts come with every model call
_UID = re.compile(r"[0-9a-f]{32}")
UNKNOWN: dict[str, Any] = {
    "context_tokens": None,
    "max_tokens": None,
    "percent": None,
    "estimated": False,
}


def context_dir(config_dir: Path) -> Path:
    return config_dir / "status" / "context"


def _count(value: Any) -> int | None:
    good = isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0
    return int(value) if good else None


def _reading(tokens: Any, window: Any, *, estimated: bool = False) -> dict[str, Any]:
    used, size = _count(tokens), _count(window)
    percent = round(min(100.0, used / size * 100), 1) if used and size else None
    return {
        "context_tokens": used,
        "max_tokens": size,
        "percent": percent,
        "estimated": bool(estimated and used),
    }


def _load(path: Path) -> dict[str, Any]:
    with contextlib.suppress(OSError, ValueError):
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    return {}


def codex_tokens(thread_id: str) -> dict[str, int] | None:
    """The last model call of a Codex thread: its input and the model's window.

    ``codex exec --json`` only gives the sum over the whole thread; Codex's own session file has
    the count of the last call.
    """
    if not re.fullmatch(r"[0-9A-Za-z-]{8,64}", thread_id):
        return None
    root = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "sessions"
    for path in root.glob(f"*/*/*/rollout-*{thread_id}.jsonl"):
        with contextlib.suppress(OSError), path.open("rb") as fh:
            fh.seek(max(0, path.stat().st_size - _TAIL))
            for line in reversed(fh.read().splitlines()):
                if b'"token_count"' not in line:
                    continue
                with contextlib.suppress(ValueError, KeyError, TypeError):
                    info = json.loads(line)["payload"]["info"]
                    used = _count(info["last_token_usage"]["input_tokens"])
                    if used:
                        window = _count(info.get("model_context_window")) or 0
                        return {"context_tokens": used, "max_tokens": window}
    return None


class ContextMeter:
    """The last reading of every chat, and the window sizes the CLIs have reported."""

    def __init__(self, config_dir: Path) -> None:
        self._dir = context_dir(config_dir)
        self._windows = config_dir / "status" / "context_windows.json"
        self._lock = threading.Lock()

    def _window(self, provider: str, model: str, reported: int | None) -> int | None:
        """The model's window: reported now, or by an earlier turn, or the known size.

        Claude always reports it, at the end of a turn: until its first one it is unknown.
        """
        from leafgit.model_scanner import context_window_for  # it imports the stream parser

        key = f"{provider}:{model}"
        with self._lock:
            known = _load(self._windows)
            if reported and known.get(key) != reported:
                atomic_write_text(self._windows, json.dumps({**known, key: reported}))
        if reported or _count(known.get(key)):
            return reported or _count(known.get(key))
        return None if provider in ("claude", "codex") else context_window_for(provider, model)

    def record(
        self, chat_uid: str, provider: str, model: str, tokens: dict[str, int]
    ) -> dict[str, Any]:
        """Keep what a turn reported and return the reading to show."""
        window = self._window(provider, model, _count(tokens.get("max_tokens")))
        reading = _reading(
            tokens.get("context_tokens"), window, estimated=bool(tokens.get("estimated"))
        )
        if _UID.fullmatch(chat_uid):
            data = {**reading, "provider": provider, "updated_at": int(time.time())}
            with contextlib.suppress(OSError):  # a full disk must not end the turn
                atomic_write_text(self._dir / f"{chat_uid}.json", json.dumps(data))
        return reading

    def read(self, chat_uid: str, codex_thread: str = "") -> dict[str, Any]:
        """The chat's last reading; for Codex, looked up again, since its terminal reports none."""
        saved = _load(self._dir / f"{chat_uid}.json") if _UID.fullmatch(chat_uid) else {}
        if saved.get("provider") == "codex" and (now := codex_tokens(codex_thread)):
            return _reading(now["context_tokens"], now["max_tokens"])
        return _reading(
            saved.get("context_tokens"),
            saved.get("max_tokens"),
            estimated=bool(saved.get("estimated")),
        )
