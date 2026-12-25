"""A read-only overview of a paper's agent memory in `.agents/`."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

MEMORY_DIR = ".agents/memory"
SKILLS_DIR = ".agents/skills"
ISSUES_DIR = ".agents/issues"
_MAX_BYTES = 500_000
_DATE = re.compile(r"\b(20\d\d-\d\d-\d\d)\b")
_ENTRY = re.compile(r"^(?:#{2,6} |[-*] |\d+\. )")


def _read(repo: Path, path: Path) -> str | None:
    """The text of a file inside the paper; a link that leaves it is not followed."""
    if not path.is_file() or not path.resolve().is_relative_to(repo.resolve()):
        return None
    with path.open("rb") as fp:
        text = fp.read(_MAX_BYTES).decode("utf-8", errors="replace")
    return text.removeprefix("\ufeff")  # Windows editors begin a file with a mark


def parse_entries(text: str) -> list[dict[str, str]]:
    """One entry per `##` heading, or per top-level list item outside a heading."""
    entries: list[list[str]] = []
    under_heading = False
    for line in text.splitlines():
        starts = bool(_ENTRY.match(line))
        if line.startswith("##"):
            under_heading = True
        elif under_heading:
            starts = False  # lists under a heading belong to it
        if starts:
            entries.append([line])
        elif entries and line.strip() and not line.startswith("# "):
            entries[-1].append(line)
    found = []
    for lines in entries:
        title = _ENTRY.sub("", lines[0]).strip()
        body = "\n".join(lines[1:]).strip()
        date = _DATE.search(title) or _DATE.search(body)
        found.append({"title": title, "body": body, "date": date.group(1) if date else ""})
    return found


def _front_matter(text: str) -> dict[str, Any]:
    if not text.startswith("---"):
        return {}
    try:
        data = yaml.safe_load(text.split("---", 2)[1])
    except (yaml.YAMLError, IndexError):
        return {}
    return data if isinstance(data, dict) else {}


def _tickets(repo: Path) -> dict[str, int]:
    counts: dict[str, int] = {}
    for path in sorted((repo / ISSUES_DIR).glob("*.md")):
        status = str(_front_matter(_read(repo, path) or "").get("status") or "unknown")
        counts[status] = counts.get(status, 0) + 1
    return counts


def overview(repo: Path) -> dict[str, Any]:
    """Memory files and their entries, a dated timeline, project skills and ticket counts."""
    files: list[dict[str, Any]] = []
    for path in sorted((repo / MEMORY_DIR).glob("*.md")):
        text = _read(repo, path)
        if text is None:
            continue
        files.append(
            {
                "name": path.stem,
                "path": path.relative_to(repo).as_posix(),
                "updated": datetime.fromtimestamp(path.stat().st_mtime, UTC).date().isoformat(),
                "entries": parse_entries(text),
            }
        )
    skills = []
    for path in sorted((repo / SKILLS_DIR).glob("*/SKILL.md")):
        text = _read(repo, path)
        if text is None:
            continue
        meta = _front_matter(text)
        skills.append(
            {
                "name": str(meta.get("name") or path.parent.name),
                "description": str(meta.get("description") or ""),
                "path": path.relative_to(repo).as_posix(),
            }
        )
    timeline = sorted(
        (
            {"date": e["date"], "file": f["name"], "title": e["title"]}
            for f in files
            for e in f["entries"]
            if e["date"]
        ),
        key=lambda e: e["date"],
        reverse=True,
    )
    return {
        "present": (repo / ".agents").is_dir(),
        "files": files,
        "timeline": timeline,
        "skills": skills,
        "tickets": _tickets(repo),
    }
