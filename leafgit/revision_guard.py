"""Whether a reviewer item may be auto-fixed: no invented results, no unanchored edits."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from leafgit.materials import MATERIALS_DIR_NAME

LOGS_SUBDIR = "02_experimental_logs"
LOGS_DIR = f"{MATERIALS_DIR_NAME}/{LOGS_SUBDIR}/"
ACTIONABLE_STATUSES = frozenset({"", "pending", "in_progress"})
SPAN_HINT = (
    "Requires resolved `Target Span` (e.g., `file:line_start-line_end` or `\\section`) "
    "from `orchestra_review_rollback`."
)
LOGS_HINT = f"Upload required logs to `{LOGS_DIR}` to unlock"
_LINES_RE = re.compile(r"(?<![\w./-])([\w./-]+\.[A-Za-z]{1,8}):L?(\d+)(?:\s*[-\u2013]\s*L?(\d+))?")
_COMMAND_RE = re.compile(r"\\((?:sub)*section\*?|label|chapter\*?|paragraph\*?)\{([^{}]+)\}")


class AutoFixBlocked(ValueError):
    """A refusal with a code a front end can act on."""

    def __init__(self, code: str, reason: str, item_id: str = "") -> None:
        self.code, self.reason, self.item_id = code, reason, item_id
        super().__init__(f"Auto-Fix blocked ({code}) for {item_id or 'item'}: {reason}")

    def to_dict(self) -> dict[str, str]:
        return {
            "error": "autofix_blocked",
            "code": self.code,
            "item_id": self.item_id,
            "reason": self.reason,
        }


def log_signature(repo_path: Path) -> list[str]:
    """One entry per non-empty experiment log: name, size and modification time."""
    folder = repo_path / MATERIALS_DIR_NAME / LOGS_SUBDIR
    if not folder.is_dir():
        return []
    root = folder.resolve()
    found = []
    for path in sorted(folder.rglob("*")):
        if (
            path.name.startswith(".")
            or not path.is_file()
            or not path.resolve().is_relative_to(root)
        ):
            continue
        info = path.stat()
        if info.st_size:
            found.append(f"{path.relative_to(folder).as_posix()}|{info.st_size}|{info.st_mtime_ns}")
    return found


def new_logs(repo_path: Path, baseline: str) -> list[str]:
    """Names of logs added or changed since an item was flagged."""
    known = set(baseline.split("\n"))
    return [s.split("|")[0] for s in log_signature(repo_path) if s not in known]


def _tex_sources(repo_path: Path) -> list[str]:
    texts = []
    for path in sorted(repo_path.rglob("*.tex")):
        parts = path.relative_to(repo_path).parts
        if any(part.startswith(".") for part in parts) or not path.is_file():
            continue
        texts.append(path.read_text(encoding="utf-8", errors="replace"))
    return texts


def span_resolves(repo_path: Path, span: str) -> bool:
    """True when every `file:lines` and `\\section`/`\\label` in span exists in the paper."""
    text = (span or "").strip()
    if not text or text.upper() == "TBD":
        return False
    root = repo_path.resolve()
    lines = _LINES_RE.findall(text)
    commands = _COMMAND_RE.findall(text)
    for name, start, end in lines:
        path = root / name
        if not path.resolve().is_relative_to(root) or not path.is_file():
            return False
        first, last = int(start), int(end or start)
        total = len(path.read_text(encoding="utf-8", errors="replace").splitlines())
        if not 1 <= first <= last <= total:
            return False
    if commands:
        sources = _tex_sources(root)
        for command, argument in commands:
            wanted = f"\\{command}{{{argument}}}"
            if not any(wanted in source for source in sources):
                return False
    return bool(lines or commands)


def check_autofix(
    repo_path: Path, row: dict[str, Any], span: str | None = None, paper_root: Path | None = None
) -> None:
    """Raise AutoFixBlocked unless the item may be edited now (span overrides the stored one).
    `paper_root`: the worktree whose text is edited; the logs are in the main folder."""
    from leafgit.review_check import closed_as, needs_approval

    item_id = str(row.get("item_id") or "")
    action = str(row.get("action_type") or "")
    if ended := closed_as(row):
        raise AutoFixBlocked("closed", f"The author {ended} this comment.", item_id)
    if "concern" in row and not action:
        raise AutoFixBlocked(
            "unread", "Nobody has read this comment yet: say what it is about first.", item_id
        )
    status = str(row.get("status") or "")
    if action == "rebuttal_only":
        raise AutoFixBlocked(
            "rebuttal_only",
            "Rebuttal only: answer the reviewer without editing the paper.",
            item_id,
        )
    baseline = row.get("experiment_baseline")
    experimental = action == "experiment_needed" or baseline is not None
    if status == "needs_experiment" or (
        experimental and not new_logs(repo_path, str(baseline or ""))
    ):
        raise AutoFixBlocked("needs_experiment", LOGS_HINT, item_id)
    if status not in ACTIONABLE_STATUSES:
        raise AutoFixBlocked(
            "not_actionable", f"Status '{status}' is not open for editing.", item_id
        )
    if needs_approval(row):
        raise AutoFixBlocked(
            "not_approved", "The author has not agreed with this direction yet.", item_id
        )
    target = str(row.get("target_location") or "") if span is None else span
    if not span_resolves(paper_root or repo_path, target):
        raise AutoFixBlocked("target_unresolved", SPAN_HINT, item_id)


def autofix_state(
    repo_path: Path, row: dict[str, Any], paper_root: Path | None = None
) -> dict[str, Any]:
    """The same verdict as data, for the button of one matrix row."""
    try:
        check_autofix(repo_path, row, paper_root=paper_root)
    except AutoFixBlocked as exc:
        label = "Awaiting Logs" if exc.code == "needs_experiment" else "Auto-Fix"
        return {"allowed": False, "code": exc.code, "label": label, "reason": exc.reason}
    return {"allowed": True, "code": "ok", "label": "Auto-Fix", "reason": ""}
