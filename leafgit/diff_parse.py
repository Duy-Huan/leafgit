"""Split a unified Git diff into per-file entries for the diff viewer."""

from __future__ import annotations

import re
from typing import Any

_HEADER = re.compile(r'^diff --git "?a/(?P<a>.+?)"? "?b/(?P<b>.+?)"?$')


def split_unified_diff(text: str) -> list[dict[str, Any]]:
    """Return `{path, status, added, deleted, patch}` for each file of a `git diff`/`git show`.

    Text before the first `diff --git` line (a `git show --stat` header) is ignored.
    """
    files: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    lines: list[str] = []

    def close() -> None:
        if current is not None:
            current["patch"] = "\n".join(lines) + "\n"
            files.append(current)

    for line in text.splitlines():
        header = _HEADER.match(line)
        if header:
            close()
            lines = [line]
            current = {
                "path": header.group("b"),
                "status": "M",
                "untracked": False,
                "added": 0,
                "deleted": 0,
            }
        elif current is not None:
            lines.append(line)
            if line.startswith("new file mode"):
                current["status"] = "A"
            elif line.startswith("deleted file mode"):
                current["status"] = "D"
            elif line.startswith("+") and not line.startswith("+++ "):
                current["added"] += 1
            elif line.startswith("-") and not line.startswith("--- "):
                current["deleted"] += 1
    close()
    return files
