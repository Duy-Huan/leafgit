"""Small filesystem helpers shared by LeafGit state stores."""

from __future__ import annotations

import os
import re
import stat
import tempfile
from pathlib import Path
from urllib.error import HTTPError, URLError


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
