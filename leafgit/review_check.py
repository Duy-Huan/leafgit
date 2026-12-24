"""Whether the answers to the reviewers hold: every comment answered, nothing claimed that the paper
does not show, no number without a source, and the author agrees with the direction.

LeafGit judges facts only. Whether the revision reads well is for people and for the agent that
reads it again: a score for style would teach agents to write to a pattern.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from leafgit.claims import numbers
from leafgit.overleaf_wrapper import DATA_DIR, IGNORED_DIRS
from leafgit.revision_guard import LOGS_DIR

if TYPE_CHECKING:
    from leafgit.reviews_manager import ReviewsManager

MAX_LOG_BYTES = 2_000_000
_DID = (
    r"(?:added|revised|rewritten|rewrote|corrected|changed|removed|shortened|expanded|clarified|"
    r"included|inserted|moved|replaced|toned|softened|narrowed|updated|fixed|cut|extended|"
    r"restructured|reworded|reported|merged|split|deleted|condensed)"
)
_CLAIMS_RE = re.compile(
    rf"\bwe\s+(?:have\s+|also\s+|now\s+|therefore\s+|thus\s+|then\s+)*{_DID}\b"
    rf"|\b(?:has|have)\s+(?:now\s+|also\s+)*been\s+{_DID}\b"
    r"|\bthe\s+(?:revised|new)\s+(?:manuscript|paper|version|text)\s+now\b",
    re.IGNORECASE,
)
_PROMISE_RE = re.compile(
    r"\bwe\s+(?:will|shall|plan to|intend to|are going to)\s+(?:also\s+|then\s+)*"
    r"(?:add|include|report|revise|provide|run|conduct|perform|extend|update|clarify|correct)\b",
    re.IGNORECASE,
)
# "Section 3", "Table II", "Reviewer 2", "comment 1.4", "R2-C1", "page 4", "Eq. (3)", "lines 10-12"
_REFERENCE_RE = re.compile(
    r"\b(?:sections?|secs?\.|tables?|figures?|figs?\.|equations?|eqs?\.|reviewers?|referees?|"
    r"comments?|points?|pages?|pp?\.|lines?|steps?|items?|contributions?)[\s~]*\(?"
    r"\d+(?:\.\d+)*\)?(?:\s*(?:[-–,]|and|to)\s*\(?\d+(?:\.\d+)*\)?)*"
    r"|\b(?:R\d+|AE)-[CN]\d+[a-z]?|\\\w*ref\{[^}]*\}|\\cite\w*(?:\[[^\]]*\])?\{[^}]*\}",
    re.IGNORECASE,
)
_HEADING_RE = re.compile(r"\\(?:sub)*section\*?\{((?:[^{}]|\{[^{}]*\})*)\}|\\begin\{abstract\}")


# -- the text of the paper ---------------------------------------------------------------------


def tex_files(root: Path) -> dict[str, str]:
    """The .tex files of a paper by their path; not those of its data, notes and agents."""
    found = {}
    for path in sorted(root.rglob("*.tex")):
        parts = path.relative_to(root).parts
        if any(p.startswith(".") or p in IGNORED_DIRS or p == DATA_DIR for p in parts[:-1]):
            continue
        if path.is_file():
            found["/".join(parts)] = path.read_text(encoding="utf-8", errors="replace")
    return found


def committed_text(repo: Path, sha: str) -> str | None:
    """The .tex files of a commit; None when this repository does not have it (any more)."""
    try:
        return _committed(repo, sha)
    except LookupError:
        return None


@lru_cache(maxsize=8)
def _committed(repo: Path, sha: str) -> str:

    def git(*args: str) -> str:
        done = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if done.returncode != 0:
            raise LookupError(sha)
        return done.stdout

    names = git("ls-tree", "-r", "-z", "--name-only", sha).split("\0")
    return "\n\n".join(git("show", f"{sha}:{name}") for name in names if name.endswith(".tex"))


def _flat(text: str) -> str:
    return " ".join(text.split())


def require_changes(changes: list[str], removed: list[str], old: str | None, new: str) -> None:
    """Raise unless these passages really are new in the paper, or gone from it. Without the
    version that the reviewers read (None) only the paper as it is now can be looked at."""
    known, old, new = old is not None, _flat(old or ""), _flat(new)
    for text in map(_flat, changes):
        if not text or text not in new:
            raise ValueError(
                f'This passage is not in the paper: "{text[:120]}". Give the .tex file\'s words.'
            )
        if text in old:
            raise ValueError(f'The reviewers already read this passage: "{text[:120]}".')
    for text in map(_flat, removed):
        if not text or (known and text not in old):
            raise ValueError(f'The reviewers never read this passage: "{text[:120]}".')
        if text in new:
            raise ValueError(f'This passage is still in the paper: "{text[:120]}".')


def _pattern(text: str) -> str:
    return r"\s+".join(re.escape(word) for word in text.split())


def find_passage(files: dict[str, str], text: str) -> tuple[str, int, str] | None:
    """(file, line, heading) of a passage of the paper."""
    for name, source in files.items():
        if found := re.search(_pattern(text), source):
            heads = list(_HEADING_RE.finditer(source, 0, found.start() + 1))
            title = (heads[-1].group(1) or "Abstract") if heads else ""
            return name, source.count("\n", 0, found.start()) + 1, title
    return None


# -- the author's word -------------------------------------------------------------------------


def direction_of(row: dict[str, Any]) -> str:
    """What the author agrees to. When the agent plans something else, they are asked again."""
    said = f"{row.get('action_type', '')}\n{_flat(str(row.get('response_plan', '')))}"
    return hashlib.sha256(said.encode()).hexdigest()[:16]


def is_big(row: dict[str, Any]) -> bool:
    return (
        row.get("severity") == "Major"
        or row.get("action_type") in ("experiment_needed", "rebuttal_only")
        or "experiment_baseline" in row  # it was to have an experiment once
    )


def needs_approval(row: dict[str, Any]) -> bool:
    """Whether the author still has to agree. Tables from before 1.36 never asked."""
    if "concern" not in row or not row.get("action_type"):
        return False
    return is_big(row) and row.get("approved") != direction_of(row)


# -- the letter --------------------------------------------------------------------------------


def _log_numbers(repo: Path) -> set[str]:
    folder = repo / LOGS_DIR
    found = set[str]()
    for path in sorted(folder.rglob("*")) if folder.is_dir() else []:
        if path.is_file() and path.stat().st_size <= MAX_LOG_BYTES:
            text = path.read_text(encoding="utf-8", errors="ignore")
            # "1,91.9" is two cells of a table, or a number of a language that writes "28,4".
            found |= numbers(text, everywhere=True) | numbers(
                re.sub(r"[,;]", " ", text), everywhere=True
            )
    return found


def item_problems(
    row: dict[str, Any], old: str | None, new: str, logs: set[str]
) -> list[dict[str, str]]:
    """What a reader of the letter could hold against this answer."""
    answer = _flat(str(row.get("rebuttal_response", "")))
    found: list[tuple[str, str]] = []
    if not row.get("action_type"):
        return [_problem(row, "unread", "Nobody has read this comment yet.")]
    if needs_approval(row):
        found.append(("not_approved", "The author has not agreed with this direction yet."))
    if not answer:
        found.append(("no_answer", "There is no answer to this comment."))
    passages = [*row.get("changes", []), *row.get("removed", [])]
    if passages:
        try:
            require_changes(row.get("changes", []), row.get("removed", []), old, new)
        except ValueError as exc:
            found.append(("change_gone", str(exc)))
    elif said := _CLAIMS_RE.search(answer):
        found.append(
            (
                "nothing_changed",
                f'The answer says "{said.group(0)}", but no changed passage is given for it.',
            )
        )
    elif row["action_type"] in ("text_edit", "figure_table") and answer:
        found.append(("nothing_changed", "No changed passage of the paper is given for this."))
    if said := _PROMISE_RE.search(answer):
        found.append(
            (
                "promise",
                f'"{said.group(0)}" is a promise. Do it now, or say plainly what is not done.',
            )
        )
    known = logs | numbers(f"{new}\n{row.get('reviewer_comment', '')}", everywhere=True)
    if absent := sorted(numbers(_REFERENCE_RE.sub(" ", answer)) - known):
        found.append(
            (
                "number",
                f"{', '.join(absent)}: neither in the paper nor in {LOGS_DIR} nor in the comment.",
            )
        )
    return [_problem(row, kind, detail) for kind, detail in found]


def _problem(row: dict[str, Any], kind: str, detail: str) -> dict[str, str]:
    return {"item_id": str(row.get("item_id", "")), "problem": kind, "detail": detail}


def new_numbers(row: dict[str, Any], old: str | None, logs: set[str]) -> list[str]:
    """Numbers that a changed passage brings into the paper and no log contains."""
    if old is None:
        return []
    text = _REFERENCE_RE.sub(" ", "\n".join(row.get("changes", [])))
    return sorted(numbers(text) - numbers(old, everywhere=True) - logs)


def check_reviews(
    manager: ReviewsManager, review_files: list[str] | None = None, seconds: float = 0
) -> dict[str, Any]:
    """The state of the answers. `problems` have to be solved before the letter goes out; `look_at`
    is for the eye. With `seconds`, new sentences about cited papers are checked (`ref_check`)."""
    names = review_files or [r["name"] for r in manager.list_reviews() if r["has_matrix"]]
    logs, new = _log_numbers(manager.repo_path), manager.paper_text()
    problems, look_at = [], []
    answered = total = 0
    passages: list[str] = []
    for name in names:
        payload = manager.load(name)
        old = manager.baseline_text(payload)
        for row in payload["rows"]:
            if "concern" not in row:  # a table from before 1.36, kept as it is
                continue
            total += 1
            wrong = item_problems(row, old, new, logs)
            answered += not wrong
            problems += [{"review_file": name, **one} for one in wrong]
            if strange := new_numbers(row, old, logs):
                detail = f"New in the paper, and in no log: {', '.join(strange)}. Where from?"
                look_at.append({"review_file": name, **_problem(row, "new_number", detail)})
            passages += row.get("changes", [])
    problems += _cited(manager, passages, seconds)
    return {"items": total, "answered": answered, "problems": problems, "look_at": look_at}


def _cited(manager: ReviewsManager, passages: list[str], seconds: float) -> list[dict[str, str]]:
    """New sentences that their paper does not support, or that copy its words."""
    from leafgit.claim_check import ClaimCheck
    from leafgit.claims import claims_in
    from leafgit.notebooklm_bridge import NotebookLMBridge

    claims = [claim for text in passages for claim in claims_in(text)]
    if not claims or not NotebookLMBridge(manager.repo_path).status()["bound"]:
        return []
    found = []
    for bib in sorted(manager.paper_root.rglob("*.bib")):
        if set(bib.relative_to(manager.paper_root).parts) & IGNORED_DIRS:
            continue
        check = ClaimCheck(manager.repo_path, bib)
        mine = [c for c in claims if check.query.entries.keys() & set(c.keys)]
        report = check.check(mine, seconds) if seconds else check.report(mine)
        found += [
            {"item_id": "", "problem": f.verdict, "detail": f"{f.text} ({f.note})"}
            for f in report.wrong
        ]
        if report.pending:
            detail = report.degraded or "New sentences about cited papers: run the check again."
            found.append({"item_id": "", "problem": "pending", "detail": detail})
    return found
