"""Interactive WebSocket PTY session manager supporting detach/re-attach for claude/agy/bash.

With tmux installed, each terminal lives in a session of a LeafGit-private tmux server and the web
PTY is only a client of it, so jobs survive a server restart or update.
"""

from __future__ import annotations

import base64
import contextlib
import fcntl
import json
import os
import pty
import re
import select
import shutil
import signal
import struct
import subprocess
import termios
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from leafgit.chat_terminal import TERMINAL_PREFIX

ALLOWED_PTY_COMMANDS = {"claude", "agy", "codex", "gemini", "ollama", "bash", "sh", "lgit"}

_BACKLOG = 1024 * 1024  # output kept while no browser is attached
_RECENT = 16 * 1024  # output kept for reading what a program said

TMUX_SOCKET = "leafgit"  # `tmux -L leafgit attach` over SSH reaches the same terminals
_REPLAY_LINES = 2000  # scrollback sent again on re-attach
# Set before the first pane exists. The terminal must behave like the plain PTY: no status bar,
# no prefix key (agents use Ctrl-B), and no alternate screen, so the browser keeps scrollback.
_TMUX_OPTIONS = (
    ("-g", "status", "off"),
    ("-g", "prefix", "None"),
    ("-g", "prefix2", "None"),
    ("-g", "history-limit", "10000"),
    ("-g", "default-terminal", "tmux-256color"),
    ("-s", "escape-time", "10"),
    ("-s", "terminal-overrides", "xterm*:smcup@:rmcup@"),
    ("-as", "terminal-features", ",xterm*:RGB"),
)

_REMOTE_URL_RE = re.compile(
    r"https://(claude\.ai/code/[^\s\x1b]+|antigravity\.google/[^\s\x1b]+"
    r"|chatgpt\.com/codex[^\s\x1b]*)"
)


def find_tmux() -> str | None:
    return shutil.which("tmux")


def _session_env() -> dict[str, str]:
    """The server's environment, without its auth token (and any surrounding tmux)."""
    hidden = {"LEAFGIT_AUTH_TOKEN", "TMUX", "TMUX_PANE"}
    env = {k: v for k, v in os.environ.items() if k not in hidden}
    env["TERM"] = "xterm-256color"
    return env


def _tmux_argv(tmux: str, *args: str) -> list[str]:
    # -f: the user's tmux.conf must not change how web terminals behave. -u: always UTF-8.
    return [tmux, "-L", TMUX_SOCKET, "-f", os.devnull, "-u", *args]


def _tmux(tmux: str, *args: str) -> str | None:
    """Run a tmux command; None when it fails (for instance: no server yet)."""
    try:
        done = subprocess.run(
            _tmux_argv(tmux, *args), env=_session_env(), capture_output=True, timeout=10
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.decode("utf-8", errors="replace") if done.returncode == 0 else None


def _target(session_id: str) -> str:
    """The tmux session name of a terminal ('.' and ':' are not allowed in one)."""
    if re.fullmatch(r"[A-Za-z0-9_-]+", session_id):
        return session_id
    return "~" + session_id.encode("utf-8").hex()


def _tmux_sessions(tmux: str) -> dict[str, dict[str, str]]:
    """The terminals living in tmux, by session id, from what was noted when they started."""
    found = {}
    for line in (_tmux(tmux, "list-sessions", "-F", "#{@leafgit}") or "").split():
        try:
            meta = json.loads(base64.b64decode(line))
            if meta["command"] in ALLOWED_PTY_COMMANDS:
                found[meta["session_id"]] = meta
        except (ValueError, KeyError, TypeError):
            continue  # not one of ours
    return found


def _new_tmux_session(
    tmux: str,
    session_id: str,
    command: str,
    cwd: Path,
    args_of_command: tuple[str, ...] = (),
    extra_env: dict[str, str] | None = None,
) -> dict[str, str]:
    if shutil.which(command) is None:  # tmux would start and end at once, without a word
        raise FileNotFoundError(command)
    meta = {
        "session_id": session_id,
        "command": command,
        "cwd": str(cwd.resolve()),
        "created_at": datetime.now(UTC).isoformat(),
    }
    note = base64.b64encode(json.dumps(meta).encode("utf-8")).decode("ascii")
    name = _target(session_id)
    args = ["start-server", ";"]
    for flag, option, value in _TMUX_OPTIONS:
        args += ["set-option", flag, option, value, ";"]
    # A tmux server started earlier may still hold these.
    stale = ["LEAFGIT_AUTH_TOKEN"] + ([] if "PYTHONPATH" in os.environ else ["PYTHONPATH"])
    for variable in stale:
        args += ["set-environment", "-gu", variable, ";"]
    args += ["new-session", "-d", "-s", name, "-x", "120", "-y", "32"]
    for ek, ev in (extra_env or {}).items():
        args += ["-e", f"{ek}={ev}"]
    args += ["-c", meta["cwd"].replace("#", "##"), command, *args_of_command, ";"]  # -c expands
    if session_id.startswith(TERMINAL_PREFIX):  # if the CLI ends at once, keep what it said
        args += ["set-option", "-t", f"={name}:", "remain-on-exit", "on", ";"]
    args += ["set-option", "-t", f"={name}:", "@leafgit", note]
    if _tmux(tmux, *args) is None:
        raise OSError(f"tmux could not start '{command}'")
    return meta


class PtySession:
    """Single pseudo-terminal subprocess session.

    With `tmux`, the subprocess is a tmux client of the existing session for `session_id`.
    """

    def __init__(
        self,
        session_id: str,
        command: str,
        cwd: Path,
        tmux: str | None = None,
        args: tuple[str, ...] = (),
        extra_env: dict[str, str] | None = None,
    ) -> None:
        self.session_id = session_id
        self.command = command
        self.cwd = cwd.resolve()
        self.created_at = datetime.now(UTC).isoformat()
        self.in_tmux = tmux is not None

        self.remote_url: str | None = None
        self._closed = False
        argv, size, history = [command, *args], (120, 32), b""
        self._tmux_binary = tmux
        self._recent = bytearray()
        if tmux is not None:
            target = f"={_target(session_id)}:"
            argv = _tmux_argv(tmux, "attach-session", "-t", target)
            size, history = self._history(tmux, target, size)

        master_fd, slave_fd = pty.openpty()
        self.master_fd = master_fd
        self.resize(*size)
        proc_env = _session_env()
        if extra_env:
            proc_env.update(extra_env)
        try:
            self.proc = subprocess.Popen(
                argv,
                cwd=str(self.cwd),
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                env=proc_env,
                start_new_session=True,
                close_fds=True,
            )
        except OSError:
            os.close(master_fd)
            raise
        finally:
            os.close(slave_fd)
        # Read all the time: with nobody attached, a full terminal buffer would stop the job.
        self._output = bytearray(history[-_BACKLOG:])
        self._eof = False
        self._arrived = threading.Condition()
        self._started = threading.Event()
        self._reader = threading.Thread(target=self._drain, daemon=True)
        self._reader.start()
        if self.in_tmux:  # tmux discards input typed before it has drawn
            self._started.wait(5)

    def _history(
        self, tmux: str, target: str, size: tuple[int, int]
    ) -> tuple[tuple[int, int], bytes]:
        """The window's size, and what scrolled off it, pushed above the screen tmux will draw."""
        info = _tmux(
            tmux, "display-message", "-p", "-t", target,
            "#{window_width} #{window_height} #{history_size}",
        )  # fmt: skip
        numbers = (info or "").split()
        if len(numbers) != 3:  # tmux answers with blanks for a session that has just ended
            return size, b""
        cols, rows, lines = (int(n) for n in numbers)
        if not lines:
            return (cols, rows), b""
        text = _tmux(
            tmux, "capture-pane", "-p", "-e", "-J", "-t", target,
            "-S", f"-{_REPLAY_LINES}", "-E", "-1",
        )  # fmt: skip
        if text is None:
            return (cols, rows), b""
        if found := _REMOTE_URL_RE.findall(text):
            self.remote_url = "https://" + found[-1]
        replay = text.replace("\n", "\r\n") + "\x1b[0m" + "\r\n" * rows
        return (cols, rows), replay.encode("utf-8")

    def _drain(self) -> None:
        while not self._closed:
            try:
                ready, _, _ = select.select([self.master_fd], [], [], 0.1)
                if not ready:
                    continue
                chunk = os.read(self.master_fd, 65536)
            except OSError:
                chunk = b""
            if not chunk:
                break
            self._started.set()
            if m := _REMOTE_URL_RE.search(chunk.decode("utf-8", errors="replace")):
                self.remote_url = m.group(0)
            with self._arrived:
                self._recent += chunk
                del self._recent[:-_RECENT]
                self._output += chunk
                del self._output[:-_BACKLOG]
                self._arrived.notify_all()
        self._started.set()
        with self._arrived:
            self._eof = True
            self._arrived.notify_all()

    def screen(self, history: bool = False) -> str | None:
        """What the terminal shows, with colours; None without tmux (only a byte stream then).

        With `history`, also the lines that scrolled off, with wrapped lines joined.
        """
        if self._tmux_binary is None:
            return None
        args = ["capture-pane", "-p", "-t", f"={_target(self.session_id)}:"]
        args += ["-J", "-S", "-200"] if history else ["-e"]
        return _tmux(self._tmux_binary, *args)

    def recent_output(self) -> str:
        """The last output, whether or not a browser has read it."""
        with self._arrived:
            return self._recent.decode("utf-8", errors="replace")

    def ended(self) -> bool:
        """A tmux pane kept open after its program exited (the client is still attached)."""
        if self._tmux_binary is None:
            return False
        target = f"={_target(self.session_id)}:"
        dead = _tmux(self._tmux_binary, "display-message", "-p", "-t", target, "#{pane_dead}")
        return (dead or "").strip() == "1"

    @property
    def alive(self) -> bool:
        """Return True if the child process is still running."""
        return self.proc.poll() is None

    def write(self, data: str) -> None:
        """Send input bytes to the PTY master file descriptor."""
        if not self.alive:
            return
        pending = memoryview(data.encode("utf-8"))
        while pending:  # os.write may accept only part of a large paste
            pending = pending[os.write(self.master_fd, pending) :]

    def resize(self, cols: int, rows: int) -> None:
        """Update terminal window size via TIOCSWINSZ."""
        if self._closed:
            return
        winsize = struct.pack("HHHH", min(max(1, rows), 0xFFFF), min(max(1, cols), 0xFFFF), 0, 0)
        with contextlib.suppress(OSError):
            fcntl.ioctl(self.master_fd, termios.TIOCSWINSZ, winsize)
            # The PTY is nobody's controlling terminal, so tmux is told by hand.
            if self.in_tmux and hasattr(self, "proc"):
                self.proc.send_signal(signal.SIGWINCH)

    def read_chunk(self, size: int = 4096, timeout: float = 0.05) -> bytes | None:
        """Take unread output (returns None on timeout, b'' on EOF)."""
        with self._arrived:
            if not self._output and not self._eof:
                self._arrived.wait(timeout)
            if self._output:
                chunk = bytes(self._output[:size])
                del self._output[:size]
                return chunk
            return b"" if self._eof else None

    def terminate(self) -> None:
        """Terminate the child process group and close the PTY descriptor."""
        if self._closed:  # the fd number may already belong to something else
            return
        self._closed = True
        self._reader.join(timeout=2)  # it must not read a descriptor number used again
        if self.alive:
            with contextlib.suppress(OSError):
                os.killpg(os.getpgid(self.proc.pid), signal.SIGTERM)
            try:
                self.proc.wait(timeout=1.5)
            except subprocess.TimeoutExpired:  # pragma: no cover
                with contextlib.suppress(OSError):
                    os.killpg(os.getpgid(self.proc.pid), signal.SIGKILL)
        with contextlib.suppress(OSError):
            os.close(self.master_fd)

    def to_dict(self) -> dict[str, Any]:
        """Return serializable metadata for this PTY session."""
        return {
            "session_id": self.session_id,
            "command": self.command,
            "cwd": str(self.cwd),
            "alive": self.alive,
            "remote_url": self.remote_url,
            "created_at": self.created_at,
        }


class PtyManager:
    """Manages active and persistent PTY sessions for the Web UI terminal."""

    def __init__(self) -> None:
        self._sessions: dict[str, PtySession] = {}
        self._lock = threading.RLock()

    def get_or_create(
        self,
        session_id: str,
        command: str,
        cwd: Path,
        args: tuple[str, ...] | list[str] = (),
        extra_env: dict[str, str] | None = None,
    ) -> PtySession:
        """Return an existing live session or spawn a new whitelisted PTY session."""
        if command not in ALLOWED_PTY_COMMANDS:
            raise ValueError(
                f"Command '{command}' is not allowed. Allowed: {sorted(ALLOWED_PTY_COMMANDS)}"
            )
        with self._lock:
            existing = self._sessions.get(session_id)
            if existing is not None and existing.alive:
                return existing
            self._forget(session_id)
            tmux = find_tmux()
            if tmux is None:
                session = PtySession(
                    session_id, command, cwd, args=tuple(args), extra_env=extra_env
                )
                self._sessions[session_id] = session
                return session
            meta = _tmux_sessions(tmux).get(session_id)
            if meta is not None and not Path(meta["cwd"]).is_dir():
                _tmux(tmux, "kill-session", "-t", f"={_target(session_id)}")
                meta = None
            if meta is None:
                meta = _new_tmux_session(
                    tmux, session_id, command, cwd, tuple(args), extra_env=extra_env
                )
            return self._join(tmux, meta)

    def attach(self, session_id: str, command: str, cwd: Path) -> PtySession:
        """For a browser that just connected: a new tmux client repaints, with scrollback."""
        with self._lock:
            if session_id.startswith(TERMINAL_PREFIX):
                # Only /api/chat-terminal starts these: a browser must not get a bare CLI.
                known = self.get(session_id)
                if known is None:
                    raise ValueError(f"No terminal '{session_id}'.")
                if not known.alive:
                    return known  # still holds what it said before it ended
            existing = self._sessions.get(session_id)
            if command in ALLOWED_PTY_COMMANDS and existing is not None and existing.in_tmux:
                self._forget(session_id)
            return self.get_or_create(session_id, command, cwd)

    def get(self, session_id: str) -> PtySession | None:
        """A session by ID, including one left in tmux by an earlier server."""
        with self._lock:
            if session_id not in self._sessions:
                self._restore()
            return self._sessions.get(session_id)

    def _join(self, tmux: str, meta: dict[str, str]) -> PtySession:
        session_id = meta["session_id"]
        session = PtySession(session_id, meta["command"], Path(meta["cwd"]), tmux=tmux)
        session.created_at = meta["created_at"]
        self._sessions[session_id] = session
        return session

    def _restore(self) -> None:
        """Attach to tmux sessions this server does not follow yet."""
        if tmux := find_tmux():
            for session_id, meta in _tmux_sessions(tmux).items():
                if session_id not in self._sessions and Path(meta["cwd"]).is_dir():
                    self._join(tmux, meta)

    def _forget(self, session_id: str) -> bool:
        """Close this server's end; a tmux session goes on."""
        session = self._sessions.pop(session_id, None)
        if session is None:
            return False
        session.terminate()
        return True

    def list_sessions(self) -> list[dict[str, Any]]:
        """List all tracked PTY sessions (cleaning up exited ones)."""
        with self._lock:
            for session_id, session in list(self._sessions.items()):
                if not session.alive:
                    self._forget(session_id)
            self._restore()
            return [s.to_dict() for s in self._sessions.values()]

    def kill(self, session_id: str) -> bool:
        """End a terminal on purpose: its process, and its tmux session."""
        with self._lock:
            tmux = find_tmux()
            killed = bool(tmux) and (
                _tmux(str(tmux), "kill-session", "-t", f"={_target(session_id)}") is not None
            )
            return self._forget(session_id) or killed

    def detach_all(self) -> None:
        """On server stop: close the tmux clients and leave their sessions running."""
        with self._lock:
            for session_id, session in list(self._sessions.items()):
                if session.in_tmux:
                    self._forget(session_id)
