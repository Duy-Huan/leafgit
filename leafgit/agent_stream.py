"""Line-by-line streaming CLI runner, live event parsers, idle-timeout, and Stop registry.

Replaces blocking ``proc.communicate()`` for AI chat turns so the Web UI receives live thinking,
tool calls, and text deltas as the CLI emits them, never fabricates reasoning, enforces an
activity-resetting idle timeout plus a 4-hour absolute cap, and lets the user stop a running turn
while preserving partial output.
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import signal
import subprocess
import threading
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from leafgit.agent_usage import parse_claude_rate_limit_event
from leafgit.context_meter import codex_tokens
from leafgit.fsutil import atomic_write_text

DEFAULT_IDLE_TIMEOUT = 600  # seconds of silence before interrupting a turn
DEFAULT_MAX_WALL = 14_400  # 4-hour absolute wall-clock cap
MIN_IDLE_TIMEOUT = 10
MAX_IDLE_TIMEOUT = 86_400
MIN_MAX_WALL = 60
MAX_MAX_WALL = 86_400
MIN_NUM_CTX = 1024
MAX_NUM_CTX = 1_048_576
STOP_GRACE_SECONDS = 3.0
# A steer whose echo never comes back (an older CLI): close stdin this long after a result.
STEER_ECHO_GRACE = 20.0
_POLL_INTERVAL = 0.05


def _clamp_int(value: Any, default: int, low: int, high: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, parsed))


def _clamp_num_ctx(value: Any) -> int:
    """Ollama context length in tokens; 0 keeps the model's own default."""
    parsed = _clamp_int(value, 0, 0, MAX_NUM_CTX)
    return max(MIN_NUM_CTX, parsed) if parsed else 0


def ai_settings_path(config_dir: Path) -> Path:
    return config_dir / "ai_settings.json"


def load_ai_settings(config_dir: Path) -> dict[str, Any]:
    """Load persisted AI chat runtime and Ollama settings from ``config_dir``."""
    defaults: dict[str, Any] = {
        "idle_timeout_seconds": DEFAULT_IDLE_TIMEOUT,
        "max_wall_seconds": DEFAULT_MAX_WALL,
        "ollama_url": "",
        "ollama_num_ctx": 0,
        "skill_auto": False,
    }
    path = ai_settings_path(config_dir)
    if not path.is_file():
        return defaults
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return defaults
    if not isinstance(raw, dict):
        return defaults
    return {
        "idle_timeout_seconds": _clamp_int(
            raw.get("idle_timeout_seconds"),
            DEFAULT_IDLE_TIMEOUT,
            MIN_IDLE_TIMEOUT,
            MAX_IDLE_TIMEOUT,
        ),
        "max_wall_seconds": _clamp_int(
            raw.get("max_wall_seconds"),
            DEFAULT_MAX_WALL,
            MIN_MAX_WALL,
            MAX_MAX_WALL,
        ),
        "ollama_url": str(raw.get("ollama_url") or "").strip(),
        "ollama_num_ctx": _clamp_num_ctx(raw.get("ollama_num_ctx")),
        "skill_auto": raw.get("skill_auto") is True,
    }


def _valid_ollama_url(raw: str) -> bool:
    """An http(s) address, or a bare host[:port] as ``normalize_ollama_url`` accepts."""
    if "://" in raw and not raw.startswith(("http://", "https://")):
        return False
    try:
        parts = urllib.parse.urlsplit(raw if "://" in raw else f"http://{raw}")
        parts.port  # noqa: B018  (raises on a port that is not a number)
    except ValueError:
        return False
    return bool(parts.hostname)


def save_ai_settings(
    config_dir: Path,
    *,
    idle_timeout_seconds: int | None = None,
    max_wall_seconds: int | None = None,
    ollama_url: str | None = None,
    ollama_num_ctx: int | None = None,
    skill_auto: bool | None = None,
) -> dict[str, Any]:
    """Update and persist AI chat runtime and Ollama settings."""
    current = load_ai_settings(config_dir)
    if idle_timeout_seconds is not None:
        current["idle_timeout_seconds"] = _clamp_int(
            idle_timeout_seconds, DEFAULT_IDLE_TIMEOUT, MIN_IDLE_TIMEOUT, MAX_IDLE_TIMEOUT
        )
    if max_wall_seconds is not None:
        current["max_wall_seconds"] = _clamp_int(
            max_wall_seconds, DEFAULT_MAX_WALL, MIN_MAX_WALL, MAX_MAX_WALL
        )
    if ollama_url is not None:
        wanted = ollama_url.strip()
        if wanted and not _valid_ollama_url(wanted):
            raise ValueError("The Ollama address must look like http://127.0.0.1:11434.")
        current["ollama_url"] = wanted
    if ollama_num_ctx is not None:
        current["ollama_num_ctx"] = _clamp_num_ctx(ollama_num_ctx)
    if skill_auto is not None:
        current["skill_auto"] = skill_auto
    config_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_text(
        ai_settings_path(config_dir), json.dumps(current, indent=2, sort_keys=True) + "\n"
    )
    return current


@dataclass(slots=True)
class AgentEvent:
    """Single live event emitted by an agent CLI or local Ollama stream."""

    kind: str  # thinking | text | tool_use | tool_result | usage | error | heartbeat
    text: str = ""
    ts: float = field(default_factory=time.time)
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "text": self.text,
            "ts": self.ts,
            "meta": dict(self.meta),
        }


@dataclass(slots=True)
class StreamResult:
    """Result of a streamed CLI execution, preserving partial output on stop/timeout."""

    returncode: int
    stdout: str
    stderr: str
    reply: str = ""
    thinking: str = ""
    stopped: bool = False
    timed_out: bool = False
    timeout_reason: str = ""
    events: list[AgentEvent] = field(default_factory=list)


def _terminate_process_group(
    proc: subprocess.Popen[str], *, grace: float = STOP_GRACE_SECONDS
) -> None:
    """Send SIGTERM to ``proc``'s process group, escalating to SIGKILL after ``grace`` seconds."""
    if proc.poll() is not None:
        return
    with contextlib.suppress(OSError):
        os.killpg(proc.pid, signal.SIGTERM)
    try:
        proc.wait(timeout=max(0.05, grace))
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            proc.wait(timeout=1.0)


class LiveInput:
    """Stdin of a Claude turn that takes more messages while it works (a Steer).

    Claude runs with ``--input-format stream-json --replay-user-messages``: the first prompt is
    the first stdin line, and a line written during a tool run joins the same turn. Every
    message written is echoed back on stdout (``isReplay``). Stdin stays open until a ``result``
    arrives with no echo missing, then it is closed so the process ends; after that ``send``
    refuses and the caller keeps the message queued.
    """

    def __init__(
        self, *, clock: Callable[[], float] = time.monotonic, grace: float = STEER_ECHO_GRACE
    ) -> None:
        self._lock = threading.Lock()
        self._clock = clock
        self._grace = grace
        self._stdin: Any = None
        self._closed = False
        self._steers: list[str] = []  # accepted steers, written again if the CLI is started again
        self._unechoed = 0
        self._result_at: float | None = None

    @staticmethod
    def _line(text: str) -> str:
        return json.dumps({"type": "user", "message": {"role": "user", "content": text}}) + "\n"

    def _write(self, text: str) -> bool:
        try:
            self._stdin.write(self._line(text))
            self._stdin.flush()
        except (OSError, ValueError):
            self._close_locked()
            return False
        return True

    def _close_locked(self) -> None:
        self._closed = True
        stdin, self._stdin = self._stdin, None
        if stdin is not None:
            with contextlib.suppress(OSError, ValueError):
                stdin.close()

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed

    def attach(self, stdin: Any, first: str) -> bool:
        """Start feeding a (new) process: the first prompt, then the steers taken so far."""
        with self._lock:
            self._stdin, self._closed, self._result_at = stdin, False, None
            messages = [first, *self._steers]
            self._unechoed = len(messages)
            return all(self._write(m) for m in messages)

    def send(self, text: str) -> bool:
        """Add a message to the running turn; ``False`` when stdin is already closed."""
        with self._lock:
            if self._closed:
                return False
            if self._stdin is not None:
                if not self._write(text):
                    return False
                self._unechoed += 1
            self._steers.append(text)  # not attached yet: written when the process starts
            self._result_at = None
            return True

    def observe(self, line: str) -> None:
        """Read one stdout line: count echoes, close stdin after the last ``result``."""
        if '"type"' not in line:
            return
        try:
            obj = json.loads(line)
        except ValueError:
            return
        kind = obj.get("type") if isinstance(obj, dict) else None
        with self._lock:
            if kind == "user" and obj.get("isReplay"):
                self._unechoed = max(0, self._unechoed - 1)
            if kind == "result":
                if self._unechoed == 0:
                    self._close_locked()
                else:
                    self._result_at = self._clock()
            elif kind in ("user", "assistant"):
                self._result_at = None

    def poll(self) -> None:
        """Give up waiting for an echo that is not coming."""
        with self._lock:
            if self._result_at is not None and self._clock() - self._result_at >= self._grace:
                self._close_locked()

    def close(self) -> None:
        with self._lock:
            self._close_locked()


@dataclass
class ActiveRun:
    """Live metadata for an in-flight chat turn so Stop can cancel it cleanly."""

    session_key: str
    run_id: str
    started_at: float = field(default_factory=time.time)
    proc: subprocess.Popen[str] | None = None
    cancel_event: threading.Event = field(default_factory=threading.Event)
    stopped: bool = False
    live: LiveInput | None = None  # set for a turn that can take messages while it runs
    steered: list[str] = field(default_factory=list)  # what was added to it while it ran


class RunRegistry:
    """Thread-safe registry of running chat turns keyed by session id.

    Two tabs can start two turns of one chat. They run one after the other: the first is the one
    that runs, the others wait for it.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._runs: dict[str, list[ActiveRun]] = {}

    def register(
        self,
        session_key: int | str,
        run_id: str,
        *,
        cancel_event: threading.Event | None = None,
        live: LiveInput | None = None,
    ) -> ActiveRun:
        key = str(session_key)
        run = ActiveRun(
            session_key=key,
            run_id=run_id,
            cancel_event=cancel_event if cancel_event is not None else threading.Event(),
            live=live,
        )
        with self._lock:
            self._runs.setdefault(key, []).append(run)
        return run

    def attach_proc(
        self, session_key: int | str, proc: subprocess.Popen[str], *, grace: float = 0.5
    ) -> None:
        key = str(session_key)
        kill_now = False
        with self._lock:
            run = next(iter(self._runs.get(key, [])), None)
            if run is not None:
                run.proc = proc
                kill_now = run.stopped
        if kill_now:
            _terminate_process_group(proc, grace=grace)

    def unregister(self, session_key: int | str, run_id: str | None = None) -> None:
        key = str(session_key)
        with self._lock:
            left = [r for r in self._runs.pop(key, []) if run_id is not None and r.run_id != run_id]
            if left:
                self._runs[key] = left

    def get(self, session_key: int | str) -> ActiveRun | None:
        with self._lock:
            return next(iter(self._runs.get(str(session_key), [])), None)

    def is_running(self, session_key: int | str) -> bool:
        return self.get(session_key) is not None

    def steer(self, session_key: int | str, text: str) -> str:
        """Hand ``text`` to the running turn: ``live`` (taken), ``closed`` (this turn can take
        messages but is past that point), ``restart`` (this agent cannot) or ``none`` (idle)."""
        with self._lock:
            run = next(iter(self._runs.get(str(session_key), [])), None)
            if run is None:
                return "none"
            live, stopped = run.live, run.stopped
        if live is None:
            return "restart"
        if stopped or not live.send(text):
            return "closed"
        with self._lock:
            run.steered.append(text)
        return "live"

    def stop(self, session_key: int | str, *, grace: float = STOP_GRACE_SECONDS) -> bool:
        """Stop the turn of ``session_key`` and those that wait (SIGTERM -> grace -> SIGKILL)."""
        with self._lock:
            runs = list(self._runs.get(str(session_key), []))
            for run in runs:
                run.stopped = True
                run.cancel_event.set()
            procs = [run.proc for run in runs if run.proc is not None]
        for proc in procs:
            _terminate_process_group(proc, grace=grace)
        return bool(runs)


def extract_tokens(usage: Any) -> dict[str, int] | None:
    """Normalize token usage dictionaries emitted by Claude, Codex, Agy, Gemini, or Ollama."""
    if not isinstance(usage, dict):
        return None
    inp = int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
    cache = int(
        usage.get("cache_read_input_tokens")
        or usage.get("cached_input_tokens")
        or usage.get("cache_read_tokens")
        or 0
    )
    written = int(usage.get("cache_creation_input_tokens") or 0)  # sent too, and now cached
    out = int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
    total = inp + cache + written
    if total <= 0 and out <= 0:
        return None
    return {
        "input_tokens": inp,
        "cache_read_tokens": cache,
        "output_tokens": out,
        "context_tokens": total,
    }


def _suffix_delta(prev: str, full: str) -> str:
    """Return only the newly added suffix when a CLI sends cumulative item snapshots."""
    if not full:
        return ""
    if prev and full.startswith(prev):
        return full[len(prev) :]
    return full


_PATH_KEYS = (
    "file_path",
    "notebook_path",
    "filePath",
    "TargetFile",
    "AbsolutePath",
    "path",
    "Path",
    "file",
)
_DETAIL_KEYS = (
    "command",
    "CommandLine",
    "pattern",
    "Pattern",
    "query",
    "Query",
    "url",
    "Url",
    "description",
)


def tool_step(tool_name: str, params: Any) -> tuple[str, list[str]]:
    """`Edit · sections/intro.tex` or `Bash · latexmk main.tex`, and the files the tool touches.

    The label is what the chat shows while the step runs and after it ends; the paths let the
    server show the diff of each file as soon as the step is done.
    """
    name = tool_name.removeprefix("mcp__").replace("__", " · ") or "tool"
    if not isinstance(params, dict):
        return name, []
    paths = [
        str(params[k]).strip() for k in _PATH_KEYS if isinstance(params.get(k), str) and params[k]
    ][:1]
    for edit in params.get("edits") or []:  # MultiEdit-style lists
        if isinstance(edit, dict) and isinstance(edit.get("file_path"), str):
            paths.append(edit["file_path"])
    if paths:
        shown = ", ".join(dict.fromkeys(short_path(p) for p in paths))
        return f"{name} · {shown}", list(dict.fromkeys(paths))
    for key in _DETAIL_KEYS:
        val = params.get(key)
        if isinstance(val, str) and val.strip():
            short = " ".join(val.strip().split())
            return f"{name} · {short[:61] + '…' if len(short) > 64 else short}", []
    return name, []


def _result_text(content: Any) -> str:
    if isinstance(content, list):
        return " ".join(
            str(part.get("text") or "") for part in content if isinstance(part, dict)
        ).strip()
    return str(content or "").strip()


def short_path(path: str) -> str:
    parts = Path(path).parts
    return "/".join(parts[-3:]) if len(parts) > 3 else path


def _agy_tool_label(tool_name: str, tool_info: Any) -> str:
    """Build a concise Orca-style tool step label from agy's ``tool_info`` payload."""
    if not isinstance(tool_info, dict):
        return tool_name
    params = tool_info.get("parameters")
    if not isinstance(params, dict):
        return tool_name
    for key in ("CommandLine", "command", "Query", "query", "Pattern", "pattern", "Url", "url"):
        val = params.get(key)
        if isinstance(val, str) and val.strip():
            short = " ".join(val.strip().split())
            if len(short) > 64:
                short = short[:61] + "…"
            return f"{tool_name} · {short}"
    for key in ("Path", "TargetFile", "AbsolutePath", "SearchPath", "path", "file_path"):
        val = params.get(key)
        if isinstance(val, str) and val.strip():
            tail = Path(val.strip()).name or val.strip()
            return f"{tool_name} · {tail}"
    return tool_name


def _format_duration_short(raw: Any) -> str:
    if not isinstance(raw, (int, float)) or isinstance(raw, bool) or raw <= 0:
        return ""
    if raw < 10.0:
        return f"{raw:.1f}s"
    return f"{int(round(raw))}s"


class StreamParser:
    """Incremental line-by-line JSON event parser for Claude, Codex, Agy, and Gemini."""

    def __init__(
        self,
        provider: str,
        *,
        session_uid: str = "",
        conversations: dict[str, str] | None = None,
        on_event: Callable[[AgentEvent], object] | None = None,
        on_usage: Callable[[list[dict[str, Any]]], object] | None = None,
        on_tokens: Callable[[dict[str, int]], object] | None = None,
    ) -> None:
        self.provider = provider
        self.session_uid = session_uid
        self.conversations = conversations
        self.on_event = on_event
        self.on_usage = on_usage
        self.on_tokens = on_tokens

        self.events: list[AgentEvent] = []
        self.thinking_chunks: list[str] = []
        self.text_chunks: list[str] = []
        self.assistant_messages: list[str] = []
        self.result_text: str | None = None
        self.errors: list[str] = []
        self.plain_lines: list[str] = []
        self.saw_json = False

        self._saw_thinking_delta = False
        self._saw_text_delta = False
        self._seen_tool_ids: set[str] = set()
        self._tool_steps: dict[str, tuple[str, list[str], str]] = {}  # id -> label, paths, tool
        self._codex_item_text: dict[str, str] = {}
        self._rate_windows: list[dict[str, Any]] = []
        self._tokens: dict[str, int] | None = None
        self._claude_model = ""
        self._thread_id = ""  # Codex
        self.compact_note = ""  # what `/compact` did: Claude gives it no reply text

    def _emit(
        self, kind: str, text: str = "", meta: dict[str, Any] | None = None
    ) -> list[AgentEvent]:
        ev = AgentEvent(kind=kind, text=text, meta=meta or {})
        self.events.append(ev)
        if kind == "thinking" and text:
            self.thinking_chunks.append(text)
        elif kind == "text" and text:
            self.text_chunks.append(text)
        if self.on_event is not None:
            self.on_event(ev)
        return [ev]

    def _tool_started(
        self, tid: str, tool: str, params: Any, *, update: bool = False
    ) -> list[AgentEvent]:
        label, paths = tool_step(tool, params)
        if tid:
            self._tool_steps[tid] = (label, paths, tool)
        meta: dict[str, Any] = {"id": tid, "tool": tool, "paths": paths}
        if update:
            meta["update"] = True
        return self._emit("tool_use", label, meta)

    def _tool_done(
        self, tid: str, is_error: bool, *, fallback: str = "", error: str = "", **extra: Any
    ) -> list[AgentEvent]:
        label, paths, tool = self._tool_steps.get(tid, (fallback or "tool", [], ""))
        meta: dict[str, Any] = {"id": tid, "tool": tool, "paths": paths, "is_error": is_error}
        if is_error and error:
            meta["error"] = " ".join(error.split())[:300]
        meta.update(extra)
        return self._emit("tool_result", label, meta)

    def _record_conversation(self, cid: str) -> None:
        if self.conversations is not None and self.session_uid and cid[:1] not in ("", "-"):
            self.conversations[self.session_uid] = cid

    def _record_tokens(self, usage: Any) -> list[AgentEvent]:
        return self._report_tokens(extract_tokens(usage))

    def _report_tokens(self, found: dict[str, int] | None) -> list[AgentEvent]:
        if not found or found == self._tokens:
            return []
        self._tokens = found
        if self.on_tokens is not None:
            self.on_tokens(found)
        return self._emit("usage", "", found)

    def feed_line(self, raw_line: str) -> list[AgentEvent]:
        """Parse one stdout line and emit any resulting live events."""
        line = raw_line.strip()
        if not line:
            return []
        try:
            obj = json.loads(line)
        except ValueError:
            self.plain_lines.append(raw_line.rstrip("\r\n"))
            return self._emit("heartbeat", "")
        if not isinstance(obj, dict):
            self.plain_lines.append(raw_line.rstrip("\r\n"))
            return self._emit("heartbeat", "")

        self.saw_json = True
        if self.provider == "claude":
            return self._parse_claude(obj)
        if self.provider == "codex":
            return self._parse_codex(obj)
        if self.provider == "agy":
            return self._parse_agy(obj)
        return self._parse_gemini(obj)

    def _claude_window(self, usage: Any) -> int:
        """The context window of the chat's model in a result's ``modelUsage``, or 0."""
        models = {k: v for k, v in usage.items() if isinstance(v, dict)} if usage else {}
        for name, info in models.items():
            same = self._claude_model in (name.split("[")[0], info.get("canonicalModel"))
            if same or len(models) == 1:
                return int(info.get("contextWindow") or 0)
        return 0

    def _claude_compacted(self, obj: dict[str, Any]) -> list[AgentEvent]:
        """`/compact`, or Claude compacting by itself in the middle of a turn."""
        if obj.get("compact_result") == "failed":
            why = str(obj.get("compact_error") or "Claude gave no reason.")
            self.compact_note = f"Nothing was compacted: {why}"
        meta = obj.get("compact_metadata")
        if obj.get("subtype") != "compact_boundary" or not isinstance(meta, dict):
            return []
        before, after = int(meta.get("pre_tokens") or 0), int(meta.get("post_tokens") or 0)
        self.compact_note = "Context compacted."
        if not before or not after:
            return []
        self.compact_note = f"Context compacted: {before:,} → about {after:,} tokens."
        return self._report_tokens({"context_tokens": after, "estimated": 1})

    def _parse_claude(self, obj: dict[str, Any]) -> list[AgentEvent]:
        etype = obj.get("type")
        emitted: list[AgentEvent] = []
        own = not obj.get("parent_tool_use_id")  # a subagent has a context of its own
        if etype == "system":
            return self._claude_compacted(obj) or self._emit("heartbeat")
        if etype == "stream_event":
            inner = obj.get("event")
            if not isinstance(inner, dict):
                return self._emit("heartbeat")
            itype = inner.get("type")
            if itype == "message_start":
                self._saw_thinking_delta = False
                self._saw_text_delta = False
                msg = inner.get("message")
                if isinstance(msg, dict) and own:
                    self._claude_model = str(msg.get("model") or "")
                    emitted.extend(self._record_tokens(msg.get("usage")))
                return emitted or self._emit("heartbeat")
            if itype == "content_block_start":
                block = inner.get("content_block")
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    tid = str(block.get("id") or "")
                    name = str(block.get("name") or "tool")
                    if tid:
                        self._seen_tool_ids.add(tid)
                    # the input streams in afterwards; the `assistant` event names the file
                    return self._tool_started(tid, name, block.get("input"))
                return self._emit("heartbeat")
            if itype == "content_block_delta":
                delta = inner.get("delta")
                if not isinstance(delta, dict):
                    return self._emit("heartbeat")
                dtype = delta.get("type")
                if dtype == "thinking_delta":
                    chunk = str(delta.get("thinking") or "")
                    if chunk:
                        self._saw_thinking_delta = True
                        return self._emit("thinking", chunk)
                elif dtype == "text_delta":
                    chunk = str(delta.get("text") or "")
                    if chunk:
                        self._saw_text_delta = True
                        return self._emit("text", chunk)
                return self._emit("heartbeat")
            return self._emit("heartbeat")

        if etype == "rate_limit_event":
            windows = parse_claude_rate_limit_event(obj)
            if windows:
                self._rate_windows.extend(windows)
                if self.on_usage is not None:
                    self.on_usage(list(self._rate_windows))
            return self._emit("heartbeat")

        if etype == "assistant":
            message = obj.get("message")
            if isinstance(message, dict):
                if own:
                    self._claude_model = str(message.get("model") or self._claude_model)
                    emitted.extend(self._record_tokens(message.get("usage")))
                content = message.get("content")
                if isinstance(content, list):
                    for block in content:
                        if not isinstance(block, dict):
                            continue
                        btype = block.get("type")
                        if btype == "thinking":
                            thought = str(block.get("thinking") or "")
                            if thought and not self._saw_thinking_delta:
                                emitted.extend(self._emit("thinking", thought))
                        elif btype == "text":
                            text = str(block.get("text") or "").strip()
                            if text:
                                self.assistant_messages.append(text)
                                if not self._saw_text_delta:
                                    emitted.extend(self._emit("text", text))
                        elif btype == "tool_use":
                            tid = str(block.get("id") or "")
                            name = str(block.get("name") or "tool")
                            seen = bool(tid) and tid in self._seen_tool_ids
                            if tid:
                                self._seen_tool_ids.add(tid)
                            emitted.extend(
                                self._tool_started(tid, name, block.get("input"), update=seen)
                            )
            return emitted or self._emit("heartbeat")

        if etype == "user":
            message = obj.get("message")
            if isinstance(message, dict) and isinstance(message.get("content"), list):
                for block in message["content"]:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        tid = str(block.get("tool_use_id") or "")
                        is_err = bool(block.get("is_error"))
                        emitted.extend(
                            self._tool_done(
                                tid,
                                is_err,
                                fallback="error" if is_err else "ok",
                                error=_result_text(block.get("content")),
                            )
                        )
            return emitted or self._emit("heartbeat")

        if etype == "result":
            subtype = str(obj.get("subtype") or "")
            failed = bool(obj.get("is_error")) or subtype.startswith("error")
            if failed and not str(obj.get("result") or "").strip():
                raw_errors = obj.get("errors")
                listed = raw_errors if isinstance(raw_errors, list) else []
                reason = "; ".join(str(e) for e in listed if e) or subtype or "unknown error"
                self.errors.append(reason)
                emitted.extend(self._emit("error", reason))
            if isinstance(obj.get("result"), str):
                res_str = obj["result"].strip()
                if obj.get("is_error") and res_str:
                    self.errors.append(res_str)
                    emitted.extend(self._emit("error", res_str))
                elif res_str:
                    self.result_text = res_str
            # A result sums up every model call of the turn: only the last call is the context.
            counted = self._tokens or extract_tokens(obj.get("usage"))
            if counted:
                window = self._claude_window(obj.get("modelUsage"))
                emitted.extend(
                    self._report_tokens({**counted, "max_tokens": window} if window else counted)
                )
            return emitted or self._emit("heartbeat")

        return self._emit("heartbeat")

    def _parse_codex(self, obj: dict[str, Any]) -> list[AgentEvent]:
        etype = str(obj.get("type") or "")
        if etype == "thread.started":
            self._thread_id = str(obj.get("thread_id") or "")
            self._record_conversation(self._thread_id)
            return self._emit("heartbeat")

        if etype in ("item.completed", "turn.completed"):
            self._report_tokens(codex_tokens(self._thread_id))
        if etype in ("item.started", "item.updated", "item.completed"):
            item = obj.get("item")
            if not isinstance(item, dict):
                return self._emit("heartbeat")
            itype = str(item.get("type") or "")
            item_id = str(item.get("id") or f"{itype}:{len(self._codex_item_text)}")
            if itype == "reasoning":
                text = str(item.get("text") or "")
                if not text and isinstance(item.get("summary"), list):
                    text = "\n".join(str(s) for s in item["summary"] if s)
                delta = _suffix_delta(self._codex_item_text.get(item_id, ""), text)
                if text:
                    self._codex_item_text[item_id] = text
                return self._emit("thinking", delta) if delta else self._emit("heartbeat")
            if itype == "agent_message":
                text = str(item.get("text") or "")
                delta = _suffix_delta(self._codex_item_text.get(item_id, ""), text)
                if text:
                    self._codex_item_text[item_id] = text
                if etype == "item.completed" and text.strip():
                    self.assistant_messages.append(text.strip())
                return self._emit("text", delta) if delta else self._emit("heartbeat")
            if itype in ("command_execution", "mcp_tool_call", "file_change"):
                status = str(item.get("status") or "")
                failed = status in ("failed", "declined", "error")
                if itype == "file_change":
                    raw_changes = item.get("changes")
                    changes: list[Any] = raw_changes if isinstance(raw_changes, list) else []
                    paths = [
                        str(c["path"]) for c in changes if isinstance(c, dict) and c.get("path")
                    ]
                    params: dict[str, Any] = {"edits": [{"file_path": p} for p in paths]}
                    tool = "Edit"
                elif itype == "command_execution":
                    params, tool = {"command": str(item.get("command") or "")}, "Bash"
                else:
                    tool = str(item.get("tool") or item.get("name") or itype)
                    server = str(item.get("server") or "")
                    tool = f"{server} · {tool}" if server else tool
                    args = item.get("arguments")
                    params = args if isinstance(args, dict) else {}
                if etype == "item.completed":
                    if item_id not in self._tool_steps:
                        self._tool_started(item_id, tool, params)
                    output = str(item.get("aggregated_output") or item.get("error") or "")
                    return self._tool_done(item_id, failed, error=output or status)
                if etype == "item.started":
                    return self._tool_started(item_id, tool, params)
            return self._emit("heartbeat")

        if etype in ("error", "turn.failed"):
            err_obj = obj.get("error")
            failure: dict[str, Any] = err_obj if isinstance(err_obj, dict) else obj
            msg = str(failure.get("message") or "").strip()
            if msg:
                self.errors.append(msg)
                return self._emit("error", msg)
            return self._emit("heartbeat")

        return self._emit("heartbeat")

    def _parse_agy(self, obj: dict[str, Any]) -> list[AgentEvent]:
        emitted: list[AgentEvent] = []
        cid = str(obj.get("conversation_id") or obj.get("session_id") or "")
        if cid:
            self._record_conversation(cid)
        emitted.extend(self._record_tokens(obj.get("usage")))

        # Real `agy --output-format stream-json` emits nested `event` envelopes:
        # `init`, `step_update`, and `result`.
        event = str(obj.get("event") or "")
        if event == "step_update":
            step = obj.get("step_update")
            if isinstance(step, dict):
                scid = str(step.get("conversation_id") or "")
                if scid:
                    self._record_conversation(scid)
                step_usage = step.get("usage")
                emitted.extend(self._record_tokens(step_usage))
                thought = str(
                    step.get("thinking_delta")
                    or step.get("thought_delta")
                    or step.get("thinking")
                    or step.get("thought")
                    or ""
                )
                if thought:
                    emitted.extend(self._emit("thinking", thought))
                elif (
                    step.get("step_type") == "agent_response"
                    and str(step.get("state") or "").upper() == "DONE"
                    and isinstance(step_usage, dict)
                    and int(step_usage.get("thinking_tokens") or 0) > 0
                ):
                    ttok = int(step_usage["thinking_tokens"])
                    dur = _format_duration_short(step.get("duration_seconds"))
                    note = (
                        f"Reasoned ({ttok} thinking tokens · {dur})\n"
                        if dur
                        else f"Reasoned ({ttok} thinking tokens)\n"
                    )
                    emitted.extend(self._emit("thinking", note))
                delta = str(step.get("text_delta") or "")
                if delta:
                    self._saw_text_delta = True
                    emitted.extend(self._emit("text", delta))
                elif step.get("step_type") != "tool":
                    step_text = str(step.get("text") or step.get("response") or "").strip()
                    if step_text and not self._saw_text_delta:
                        self.assistant_messages.append(step_text)
                        emitted.extend(self._emit("text", step_text))
                if step.get("step_type") == "tool":
                    tname = str(step.get("tool_name") or "tool")
                    label = _agy_tool_label(tname, step.get("tool_info"))
                    sidx = step.get("step_index")
                    state = str(step.get("state") or "").upper()
                    info = step.get("tool_info")
                    params = info.get("parameters") if isinstance(info, dict) else None
                    _, paths = tool_step(tname, params)
                    if state == "ACTIVE":
                        emitted.extend(
                            self._emit(
                                "tool_use",
                                label,
                                {"tool": tname, "step_index": sidx, "paths": paths},
                            )
                        )
                    elif state in ("DONE", "ERROR"):
                        dur = _format_duration_short(step.get("duration_seconds"))
                        done_label = f"{label} ({dur})" if dur else f"{label}: {state.lower()}"
                        emitted.extend(
                            self._emit(
                                "tool_result",
                                done_label,
                                {
                                    "tool": tname,
                                    "step_index": sidx,
                                    "is_error": state == "ERROR",
                                    "paths": paths,
                                },
                            )
                        )
            return emitted or self._emit("heartbeat")

        if event == "result":
            res = obj.get("result")
            if isinstance(res, dict):
                rcid = str(res.get("conversation_id") or "")
                if rcid:
                    self._record_conversation(rcid)
                if self._tokens is None:  # else the steps gave the last call, this is the sum
                    emitted.extend(self._record_tokens(res.get("usage")))
                err = str(res.get("error") or "").strip()
                if err:
                    self.errors.append(err)
                    emitted.extend(self._emit("error", err))
                if isinstance(res.get("response"), str):
                    resp = res["response"].strip()
                    if resp:
                        self.result_text = resp
                        if not self.text_chunks:
                            emitted.extend(self._emit("text", resp))
                    elif isinstance(res.get("denied_actions"), list) and res["denied_actions"]:
                        denied = [
                            str(a.get("display_name") or a.get("action") or "tool")
                            for a in res["denied_actions"]
                            if isinstance(a, dict)
                        ]
                        msg = (
                            f"agy blocked tool permission ({', '.join(denied) or 'tool'}) "
                            "in headless mode. Switch chat permission to Full Access and retry."
                        )
                        self.errors.append(msg)
                        emitted.extend(self._emit("error", msg))
            return emitted or self._emit("heartbeat")

        etype = str(obj.get("type") or "")
        if etype in ("thinking", "reasoning", "thought"):
            thought = str(obj.get("thinking") or obj.get("text") or obj.get("content") or "")
            if thought:
                emitted.extend(self._emit("thinking", thought))
        elif etype in ("tool_use", "tool_call"):
            name = str(obj.get("name") or obj.get("tool") or "tool")
            tid = str(obj.get("id") or obj.get("tool_id") or "")
            emitted.extend(self._tool_started(tid, name, obj.get("parameters") or obj.get("input")))
        elif etype == "tool_result":
            status = str(obj.get("status") or "ok")
            tid = str(obj.get("id") or obj.get("tool_id") or "")
            failed = status.lower() in ("error", "failed")
            emitted.extend(
                self._tool_done(tid, failed, fallback=status, error=_result_text(obj.get("output")))
            )
        elif etype == "error":
            msg = str(obj.get("message") or obj.get("error") or "").strip()
            if msg:
                self.errors.append(msg)
                emitted.extend(self._emit("error", msg))
        elif etype in ("text", "delta", "assistant", "message"):
            text = str(obj.get("delta") or obj.get("text") or obj.get("content") or "")
            if text:
                emitted.extend(self._emit("text", text))

        if (
            isinstance(obj.get("thinking"), str)
            and obj["thinking"]
            and etype not in ("thinking", "reasoning", "thought")
        ):
            emitted.extend(self._emit("thinking", obj["thinking"]))
        if isinstance(obj.get("response"), str):
            resp = obj["response"].strip()
            if resp:
                self.result_text = resp
                if not self.text_chunks:
                    emitted.extend(self._emit("text", resp))
        return emitted or self._emit("heartbeat")

    def _parse_gemini(self, obj: dict[str, Any]) -> list[AgentEvent]:
        emitted: list[AgentEvent] = []
        sid = str(obj.get("session_id") or "")
        if sid:
            self._record_conversation(sid)
        emitted.extend(self._record_tokens(obj.get("stats") or obj.get("usage")))

        etype = str(obj.get("type") or "")
        if etype in ("thought", "thinking", "reasoning"):
            thought = str(obj.get("content") or obj.get("text") or obj.get("thought") or "")
            if thought:
                emitted.extend(self._emit("thinking", thought))
        elif etype in ("tool_use", "tool_call"):
            name = str(obj.get("tool_name") or obj.get("name") or "tool")
            tid = str(obj.get("tool_id") or obj.get("id") or "")
            emitted.extend(self._tool_started(tid, name, obj.get("parameters") or obj.get("args")))
        elif etype == "tool_result":
            status = str(obj.get("status") or "ok")
            tid = str(obj.get("tool_id") or obj.get("id") or "")
            failed = status.lower() in ("error", "failed")
            out = obj.get("output") or obj.get("error")
            err = out.get("message") if isinstance(out, dict) else out
            emitted.extend(self._tool_done(tid, failed, fallback=status, error=_result_text(err)))
        elif etype == "error":
            msg = str(obj.get("message") or obj.get("error") or "").strip()
            if msg:
                self.errors.append(msg)
                emitted.extend(self._emit("error", msg))
        elif etype == "message" and obj.get("role") in ("assistant", "model"):
            raw_content = obj.get("content")
            if isinstance(raw_content, list):
                text = "".join(
                    str(part.get("text") or "") if isinstance(part, dict) else str(part or "")
                    for part in raw_content
                )
            else:
                text = str(raw_content or "")
            if text:
                if obj.get("delta"):
                    emitted.extend(self._emit("text", text))
                elif text.strip():
                    self.assistant_messages.append(text.strip())
                    emitted.extend(self._emit("text", text))

        if isinstance(obj.get("response"), str) and obj["response"].strip():
            resp = obj["response"].strip()
            self.result_text = resp
            if not self.text_chunks:
                emitted.extend(self._emit("text", resp))
        return emitted or self._emit("heartbeat")

    def final_reply(self, fallback_stdout: str = "") -> str:
        """Return the best assembled reply text (including partial streamed text)."""
        if self.result_text:
            return self.result_text
        if self.provider == "codex" and self.assistant_messages:
            return self.assistant_messages[-1]
        if self.assistant_messages and not self._saw_text_delta:
            return "\n".join(self.assistant_messages).strip()
        if self.text_chunks:
            return "".join(self.text_chunks).strip()
        if self.saw_json:
            return self.compact_note
        plain = "\n".join(self.plain_lines).strip() or fallback_stdout.strip()
        # A cut-off JSON event is not an answer.
        return "" if plain.startswith(('{"', "[{")) else plain

    def final_thinking(self) -> str:
        """Return accumulated thinking text emitted by the CLI (empty when none emitted)."""
        return "".join(self.thinking_chunks).strip()


def _agy_envelope(stdout: str) -> tuple[str, str]:
    """(reply, error) of ``agy --output-format json``; other output is returned as it is."""
    try:
        data = json.loads(stdout)
    except ValueError:
        return stdout, ""
    if not isinstance(data, dict) or not ("response" in data or "error" in data):
        return stdout, ""
    error = str(data.get("error") or "").strip()
    denied = data.get("denied_actions")
    reply = str(data.get("response") or "").strip()
    if not reply and not error and denied:
        error = "agy blocked tool permission in headless mode."
    return reply, error


def run_streaming_process(
    argv: list[str],
    cwd: Path,
    *,
    env: dict[str, str],
    provider: str,
    mode: str = "agent",
    idle_timeout: float = DEFAULT_IDLE_TIMEOUT,
    max_wall: float = DEFAULT_MAX_WALL,
    session_uid: str = "",
    conversations: dict[str, str] | None = None,
    on_start: Callable[[subprocess.Popen[str]], None] | None = None,
    on_event: Callable[[AgentEvent], object] | None = None,
    on_usage: Callable[[list[dict[str, Any]]], object] | None = None,
    on_tokens: Callable[[dict[str, int]], object] | None = None,
    cancel_event: threading.Event | None = None,
    clock: Callable[[], float] = time.monotonic,
    popen: Callable[..., subprocess.Popen[str]] = subprocess.Popen,
    stop_grace: float = STOP_GRACE_SECONDS,
    live: LiveInput | None = None,
    stdin_text: str = "",
) -> StreamResult:
    """Run ``argv`` with line-by-line streaming, idle timeout, max wall cap, and stop support.

    With ``live`` the first message (``stdin_text``) goes to stdin as stream-json and stdin stays
    open for steers until ``live`` closes it; otherwise stdin is closed."""
    proc = popen(
        argv,
        cwd=str(cwd),
        env=env,
        text=True,
        errors="replace",
        bufsize=1,
        stdin=subprocess.DEVNULL if live is None else subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    if live is not None:
        live.attach(proc.stdin, stdin_text)
    if on_start is not None:
        on_start(proc)

    parse_structured = mode not in ("text", "suggest")
    parser = StreamParser(
        provider,
        session_uid=session_uid,
        conversations=conversations,
        on_event=on_event if parse_structured else None,
        on_usage=on_usage,
        on_tokens=on_tokens,
    )

    lines_q: queue.Queue[tuple[str, str | None]] = queue.Queue()

    def _reader(tag: str, stream: Any) -> None:
        try:
            if stream is not None:
                for line in iter(stream.readline, ""):
                    lines_q.put((tag, line))
        except (OSError, ValueError):
            pass
        finally:
            lines_q.put((tag, None))

    t_out = threading.Thread(target=_reader, args=("out", proc.stdout), daemon=True)
    t_err = threading.Thread(target=_reader, args=("err", proc.stderr), daemon=True)
    t_out.start()
    t_err.start()

    out_lines: list[str] = []
    err_lines: list[str] = []
    eof_count = 0
    started_at = clock()
    last_activity = started_at
    stopped = False
    timed_out = False
    timeout_reason = ""

    while eof_count < 2:
        if cancel_event is not None and cancel_event.is_set():
            stopped = True
            _terminate_process_group(proc, grace=stop_grace)
            break

        if live is not None:
            live.poll()
        now = clock()
        if (now - last_activity) >= idle_timeout:
            timed_out = True
            timeout_reason = f"idle for {int(idle_timeout)} seconds"
            _terminate_process_group(proc, grace=stop_grace)
            break
        if (now - started_at) >= max_wall:
            timed_out = True
            timeout_reason = f"exceeded max runtime of {int(max_wall)} seconds"
            _terminate_process_group(proc, grace=stop_grace)
            break

        try:
            tag, chunk = lines_q.get(timeout=_POLL_INTERVAL)
        except queue.Empty:
            continue

        if chunk is None:
            eof_count += 1
            continue

        last_activity = clock()
        if tag == "out":
            out_lines.append(chunk)
            if live is not None:
                live.observe(chunk)
            if parse_structured:
                parser.feed_line(chunk)
        else:
            err_lines.append(chunk)

    if live is not None:
        live.close()
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        proc.wait(timeout=2.0)
    t_out.join(timeout=0.5)
    t_err.join(timeout=0.5)

    # Drain any lines buffered just before exit so partial output is never dropped.
    while True:
        try:
            tag, chunk = lines_q.get_nowait()
        except queue.Empty:
            break
        if chunk is None:
            continue
        if tag == "out":
            out_lines.append(chunk)
            if parse_structured:
                parser.feed_line(chunk)
        else:
            err_lines.append(chunk)

    raw_stdout = "".join(out_lines).strip()
    raw_stderr = "".join(err_lines).strip()
    combined_err = "\n".join([*parser.errors, raw_stderr]).strip() if parser.errors else raw_stderr
    reply = parser.final_reply(raw_stdout) if parse_structured else raw_stdout
    if provider == "agy" and not parse_structured:
        reply, envelope_error = _agy_envelope(raw_stdout)
        if envelope_error:
            combined_err = f"{envelope_error}\n{combined_err}".strip()
    returncode = proc.returncode if proc.returncode is not None else -1
    return StreamResult(
        returncode=returncode,
        stdout=raw_stdout,
        stderr=combined_err,
        reply=reply,
        thinking=parser.final_thinking(),
        stopped=stopped,
        timed_out=timed_out,
        timeout_reason=timeout_reason,
        events=parser.events,
    )
