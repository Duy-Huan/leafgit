"""Small filesystem helpers shared by LeafGit state stores."""

from __future__ import annotations

import contextlib
import fcntl
import functools
import hashlib
import itertools
import json
import os
import re
import stat
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import ParamSpec, TypeVar
from urllib.error import HTTPError, URLError

P = ParamSpec("P")
T = TypeVar("T")


def atomic_write_bytes(path: Path, data: bytes, *, mode: int | None = None) -> None:
    """Atomically write bytes to path using a same-directory temp file and os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    target_mode = (
        mode
        if mode is not None
        else (stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o644)
    )
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fp:
            os.fchmod(fp.fileno(), target_mode)
            fp.write(data)
            fp.flush()
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def atomic_write_text(path: Path, content: str, *, mode: int | None = None) -> None:
    """Atomically write UTF-8 text to path using a same-directory temp file and os.replace."""
    atomic_write_bytes(path, content.encode("utf-8"), mode=mode)


def save_json(path: Path, text: str) -> None:
    """Write a JSON state file. One that cannot be read (cut off, or with the marks of a Git
    merge) counts as empty where it is loaded: it is kept beside the new one, not replaced."""
    if path.is_file():
        try:
            json.loads(path.read_bytes())
        except ValueError:
            copies = (path.with_name(f"{path.name}.broken{n or ''}") for n in itertools.count())
            path.replace(next(copy for copy in copies if not copy.exists()))
    atomic_write_text(path, text)


LOCK_SECONDS = 30.0
_held = threading.local()


def _writers_folder(path: Path) -> Path:
    """The folder that stands for all files written together with `path`: the paper's main
    folder, also for its worktrees, or the nearest folder outside a repository."""
    path = path.resolve()
    near = next(folder for folder in (path, *path.parents) if folder.is_dir())
    for folder in (near, *near.parents):
        mark = folder / ".git"
        if mark.is_file():
            found = re.match(r"gitdir: (.+)/\.git/worktrees/[^/]+\s*$", mark.read_text("utf-8"))
            main = (folder / found[1]).resolve() if found else folder
            return main if main.is_dir() else folder
        if mark.exists():
            return folder
    return near


def _lock_file(folder: Path) -> int:
    name = hashlib.sha256(os.fsencode(folder)).hexdigest()[:16]
    path = Path(tempfile.gettempdir()) / f"leafgit-{os.getuid()}-{name}.lock"
    return os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)


@contextlib.contextmanager
def writing(path: Path) -> Iterator[None]:
    """Only one thread of one process (page, agent, terminal) changes this paper's files, or the
    state in this folder, from reading them to writing them back. Never wait for a network or an
    agent inside. Nested use is fine; the lock ends with the process, and leaves no file.
    """
    folder = _writers_folder(path)
    held: set[Path] = _held.__dict__.setdefault("folders", set())
    if folder in held:
        yield
        return
    fd = os.open(folder, os.O_RDONLY)
    try:
        until, own_file = time.monotonic() + LOCK_SECONDS, False
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if not isinstance(exc, BlockingIOError):
                    if own_file:
                        raise
                    # A network drive that cannot lock a folder (NFS): a file on this computer
                    # stands for it.
                    os.close(fd)
                    fd, own_file = _lock_file(folder), True
                    continue
                if time.monotonic() > until:
                    raise TimeoutError(
                        f"Another LeafGit process is still writing in {folder}. Nothing was "
                        "changed; try again."
                    ) from None
                time.sleep(0.01)
        held.add(folder)
        try:
            yield
        finally:
            held.discard(folder)
    finally:
        os.close(fd)


def one_writer(place: Callable[P, Path]) -> Callable[[Callable[P, T]], Callable[P, T]]:
    """Run a function inside `writing(place(...))`; `place` gets the function's arguments."""

    def wrap(fn: Callable[P, T]) -> Callable[P, T]:
        @functools.wraps(fn)
        def inner(*args: P.args, **kwargs: P.kwargs) -> T:
            with writing(place(*args, **kwargs)):
                return fn(*args, **kwargs)

        return inner

    return wrap


def lines_of(text: str) -> list[str]:
    """The lines as TeX, Git and the editor count them. `str.splitlines` also breaks at a form
    feed or U+2028, which come along with text copied from a PDF: every number after it is off."""
    lines = re.split(r"\r\n|\r|\n", text)
    return lines if lines[-1] else lines[:-1]


def save_source(path: Path, text: str) -> None:
    """Write a source file that was read as UTF-8, edited and comes back.

    Its Windows line ends stay, or every line would count as changed. A file that is not UTF-8
    was shown with a \ufffd for each letter that could not be read: writing those loses the letters.
    A write that fails (a full disk) leaves the file as it was.
    """
    path = path.resolve()  # a link (one refs.bib for several papers) stays a link
    old = path.read_bytes() if path.is_file() else b""
    if "\ufffd" in text:
        try:
            old.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError(
                f"{path.name} is not UTF-8, and its letters shown as \ufffd would be lost. "
                "Nothing was saved. Convert the file to UTF-8 first (iconv), or type them again."
            ) from None
    if b"\r\n" in old and b"\n" not in old.replace(b"\r\n", b""):
        text = re.sub(r"\r?\n", "\r\n", text)
    atomic_write_text(path, text)


def os_error_text(exc: Exception) -> str:
    """ "No such file or directory: /x", not "[Errno 2] No such file or directory: '/x'".

    Also "Connection refused", not "<urlopen error [Errno 111] Connection refused>", and the same
    for httpx, whose errors only hold the text.
    """
    if isinstance(exc, URLError) and not isinstance(exc, HTTPError):
        return os_error_text(exc.reason) if isinstance(exc.reason, OSError) else str(exc.reason)
    if isinstance(exc, OSError) and exc.strerror and exc.filename:
        return f"{exc.strerror}: {exc.filename}"
    return re.sub(r"^\[Errno -?\d+\] ", "", str(exc))
