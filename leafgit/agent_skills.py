"""The AI agent's own skills, as its CLI would offer them after `/` (not LeafGit's catalog).

They live where `global-skills/install-global-skills.sh` puts them, plus the agent's
per-repository folder. The files are written by anyone: only the frontmatter `name` and
`description` are read, with size and count limits, and no path or body is returned.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from leafgit.skills_manager import _split_frontmatter

PROVIDERS = ("claude", "codex", "agy", "ollama")
MAX_FILE_BYTES = 64 * 1024
MAX_SKILLS = 200
MAX_DESCRIPTION = 300
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:\-]{0,63}")


def _roots(provider: str, repo: Path | None) -> list[tuple[Path, str]]:
    home = Path.home()
    if provider == "claude":
        config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude")
        roots = [(config / "skills", "user"), (home / ".claude" / "skills", "user")]
        if repo is not None:
            roots.append((repo / ".claude" / "skills", "project"))
        return roots
    if provider == "codex":
        return [(home / ".codex" / "skills", "user"), (home / ".agents" / "skills", "user")]
    if provider == "agy":
        return [
            (home / ".gemini" / "config" / "skills", "user"),
            (home / ".agents" / "skills", "user"),
        ]
    return []  # ollama has no skills of its own


def _read_skill(folder: Path) -> dict[str, str] | None:
    path = folder / "SKILL.md"
    try:
        if not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
            return None
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    meta = _split_frontmatter(text)[0]
    name = meta.get("name") if isinstance(meta.get("name"), str) else folder.name
    if not _NAME.fullmatch(str(name)):
        return None
    raw = meta.get("description")
    description = " ".join(raw.split())[:MAX_DESCRIPTION] if isinstance(raw, str) else ""
    return {"name": str(name), "description": description}


def list_agent_skills(provider: str, repo: Path | None = None) -> list[dict[str, Any]]:
    """Skills of `provider` (one of `PROVIDERS`), sorted by name, the first of a name kept."""
    if provider not in PROVIDERS:
        raise ValueError(f"Unknown agent '{provider}'. Use one of: {', '.join(PROVIDERS)}.")
    found: dict[str, dict[str, Any]] = {}
    for root, scope in _roots(provider, repo):
        try:
            folders = sorted(p for p in root.iterdir() if p.is_dir())[:MAX_SKILLS]
        except OSError:
            continue
        for folder in folders:
            skill = _read_skill(folder)
            if skill and skill["name"] not in found and len(found) < MAX_SKILLS:
                found[skill["name"]] = {**skill, "scope": scope}
    return sorted(found.values(), key=lambda s: s["name"].lower())
