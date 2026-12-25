"""Whether the answers to the reviewers hold: every comment answered, nothing claimed that the paper
does not show, no number without a source, and the author agrees with the direction.

LeafGit judges facts only. Whether the revision reads well is for people and for the agent that
reads it again: a score for style would teach agents to write to a pattern.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from leafgit.claims import numbers
from leafgit.overleaf_wrapper import DATA_DIR, IGNORED_DIRS
from leafgit.revision_guard import LOGS_DIR, log_signature, new_logs

if TYPE_CHECKING:
    from leafgit.reviews_manager import ReviewsManager

MAX_LOG_BYTES = 2_000_000
MIN_ANSWER = 5  # words that an agent has to quote as the answer to one request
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
_HEADING_RE = re.compile(
    r"\\(?:chapter|(?:sub)*section)\*?(?:\[[^\]]*\])?\{((?:[^{}]|\{[^{}]*\})*)\}|\\begin\{abstract\}"
)
_COMMENT_RE = re.compile(r"(?<!\\)%.*")


# -- the text of the paper ---------------------------------------------------------------------


def _is_of_the_paper(parts: tuple[str, ...]) -> bool:
    return not any(p.startswith(".") or p in IGNORED_DIRS or p == DATA_DIR for p in parts[:-1])


def tex_files(root: Path) -> dict[str, str]:
    """The .tex files of a paper by their path; not those of its data, notes and agents."""
    found = {}
    for path in sorted(root.rglob("*.tex")):
        parts = path.relative_to(root).parts
        if _is_of_the_paper(parts) and path.is_file():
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

    names = [
        n for n in git("ls-tree", "-r", "-z", "--name-only", sha).split("\0") if n[-4:] == ".tex"
    ]
    names = [name for name in names if _is_of_the_paper(PurePosixPath(name).parts)]
    return "\n\n".join(git("show", f"{sha}:{name}") for name in names)


def _flat(text: str) -> str:
    return " ".join(text.split())


def _is_printed(text: str, paper: str) -> bool:
    """Whether the paper has these words, and not only in a comment."""
    words = _flat(_COMMENT_RE.sub("", text))
    return (
        bool(words) and _flat(text) in _flat(paper) and words in _flat(_COMMENT_RE.sub("", paper))
    )


def require_changes(changes: list[str], removed: list[str], old: str | None, new: str) -> None:
    """Raise unless these passages really are new in the paper, or gone from it. Without the
    version that the reviewers read (None) only the paper as it is now can be looked at."""
    known, old, whole, new = old is not None, _flat(old or ""), new, _flat(new)
    for given in changes:
        text = _flat(given)
        if not _is_printed(given, whole):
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
        or row.get("review_severity") == "Major"  # the review calls it so, whatever an agent says
    )


def closed_as(row: dict[str, Any]) -> str:
    """`resolved` (the author says it is done), `closed` (not to be answered) or ''."""
    closed = row.get("closed")
    return str(closed.get("as", "")) if isinstance(closed, dict) else ""


def needs_approval(row: dict[str, Any]) -> bool:
    """Whether the author still has to agree. Tables from before 1.36 never asked."""
    if "concern" not in row or not row.get("action_type") or closed_as(row):
        return False
    return is_big(row) and row.get("approved") != direction_of(row)


# -- the letter --------------------------------------------------------------------------------


def _log_numbers(repo: Path) -> set[str]:
    return _numbers_of(repo, tuple(log_signature(repo)))


@lru_cache(maxsize=8)
def _numbers_of(repo: Path, _signature: tuple[str, ...]) -> set[str]:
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
    """What a reader of the letter could hold against this answer. A comment that the author
    resolved needs neither a changed passage nor their word, but what the letter says stays true."""
    ended = closed_as(row)
    answer = _flat(str(row.get("rebuttal_response", "")))
    found: list[tuple[str, str]] = []
    if not row.get("action_type") and not ended:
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
    elif ended:
        pass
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


# -- an agent closes a comment -----------------------------------------------------------------


def answer_key(row: dict[str, Any]) -> str:
    """The answer to a comment as it is now. An agent's check holds for exactly this one."""
    parts = [row.get("reviewer_comment"), row.get("action_type"), row.get("rebuttal_response")]
    parts += [*row.get("changes", []), "--", *row.get("removed", [])]
    return hashlib.sha256("\n".join(_flat(str(p or "")) for p in parts).encode()).hexdigest()[:16]


def ask_problems(row: dict[str, Any], asks: list[dict[str, str]], new: str) -> list[str]:
    """Whether each thing the reviewer asks for (their words) has an answer that is really there:
    words of the paper as it is now, or of the letter for what is answered in the letter alone."""
    comment = _flat(str(row.get("reviewer_comment", "")))
    changed = [_flat(text) for text in row.get("changes", [])]
    letter = _flat(str(row.get("rebuttal_response", "")))
    in_letter = row.get("action_type") == "rebuttal_only" or bool(row.get("removed"))
    if not asks:
        return ["Say what the reviewer asks for, each with the words that answer it."]
    found, new_words = [], False
    for one in asks:
        ask, answer = _flat(str(one.get("ask", ""))), _flat(str(one.get("answered_by", "")))
        if len(ask.split()) < 2 or ask not in comment:
            found.append(f'Not the reviewer\'s words: "{ask[:120]}".')
        if len(answer.split()) < MIN_ANSWER:
            found.append(f'Give the whole sentence that answers "{ask[:80]}".')
        elif not (_is_printed(str(one["answered_by"]), new) or (in_letter and answer in letter)):
            found.append(f'Not in the paper: "{answer[:120]}".')
        new_words |= any(answer in text or text in answer for text in changed)
    if changed and not new_words and not found:
        found.append("None of these answers is in a passage that changed for this comment.")
    return found


def uncovered(row: dict[str, Any], asks: list[dict[str, str]]) -> str:
    """The rest of the comment, for the author's eye: what the agent did not take for a request."""
    rest = _flat(str(row.get("reviewer_comment", "")))
    for one in asks:
        rest = rest.replace(_flat(str(one.get("ask", ""))), " … ")
    return _flat(re.sub(r"(?:\W*…\W*)+", " … ", rest)).strip(" …")


def closing_problems(
    manager: ReviewsManager,
    payload: dict[str, Any],
    row: dict[str, Any],
    asks: list[dict[str, str]],
) -> list[str]:
    """Why an agent may not close this comment. Stricter than the check of the letter: what cannot
    be proved here is for the author to resolve."""
    from leafgit.claim_check import CHECK_SECONDS

    if ended := closed_as(row):
        return [f"The author {ended} this comment."]
    if "concern" not in row:
        return ["This table is from before 1.36: read the comments of the review again."]
    if row.get("reopened") == answer_key(row):
        return ["The author opened this comment again: something about its answer has to change."]
    old, new = manager.baseline_text(payload), manager.paper_text()
    logs = _log_numbers(manager.repo_path)
    found = [one["detail"] for one in item_problems(row, old, new, logs)]
    if old is None:
        found.append("The version that the reviewers read is not known: the author has to look.")
    if row.get("action_type") == "experiment_needed" and not new_logs(
        manager.repo_path, str(row.get("experiment_baseline", ""))
    ):
        found.append(f"No new experiment log in {LOGS_DIR} for this comment.")
    if strange := new_numbers(row, old, logs):
        found.append(f"New in the paper, and in no log: {', '.join(strange)}.")
    found += ask_problems(row, asks, new)
    if not found:  # last, for it may ask NotebookLM
        cited = _cited(manager, row.get("changes", []), CHECK_SECONDS)
        found += [f"{one['problem']}: {one['detail']}" for one in cited]
    return found


def item_state(
    row: dict[str, Any],
    old: str | None,
    new: str,
    logs: set[str],
    drafts: Callable[[], dict[str, str]],
) -> dict[str, str]:
    """Where a comment stands: `resolved` or `closed` by the author, `done` (the answer holds, and
    an agent checked it against the comment), `fixed` (answered, but not checked or not complete),
    `worktree` (changed there only) or `open`. It is worked out from the paper as it is now, so a
    comment opens again by itself when its passage goes. `drafts`: the paper in each worktree."""
    if ended := closed_as(row):
        return {"state": ended, "note": str(row["closed"].get("reason", ""))}
    if "concern" not in row:  # a table from before 1.36 does not say what changed
        return {"state": "open", "note": ""}
    problems = item_problems(row, old, new, logs)
    if not problems:
        checked = row.get("verified") or {}
        if checked.get("key") == answer_key(row) and not ask_problems(row, checked["asks"], new):
            return {"state": "done", "note": ""}
        return {"state": "fixed", "note": "Not checked against the comment again yet."}
    changes, removed = row.get("changes", []), row.get("removed", [])
    if changes or removed:
        if all(one["problem"] != "change_gone" for one in problems):
            return {"state": "fixed", "note": problems[0]["detail"]}
        for branch, text in drafts().items():
            try:
                require_changes(changes, removed, old, text)
            except ValueError:
                continue
            return {"state": "worktree", "note": f"Changed in {branch}, not merged yet."}
    return {"state": "open", "note": problems[0]["detail"]}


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
            if closed_as(row) == "closed":
                detail = "You closed this comment: the letter leaves it out."
                look_at.append({"review_file": name, **_problem(row, "closed", detail)})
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
