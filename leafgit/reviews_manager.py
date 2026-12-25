"""Multi-round reviewer feedback & Point-by-Point Revision Matrix manager."""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from leafgit.fsutil import atomic_write_text, one_writer, save_json
from leafgit.git_ops import PLAIN_NAMES, GitManager
from leafgit.issues import _LATEX, _SYMBOLS
from leafgit.materials import MATERIALS_DIR_NAME
from leafgit.review_check import (
    _log_numbers,
    answer_key,
    check_reviews,
    closed_as,
    closing_problems,
    committed_text,
    direction_of,
    find_passage,
    item_state,
    needs_approval,
    require_changes,
    tex_files,
    uncovered,
)
from leafgit.review_parser import Comment, same_words, split_review
from leafgit.revision_guard import log_signature, new_logs

REVIEWS_SUBDIR = "reviews"
TRASH = "trash"  # below reviews/: nothing that the author deletes here is gone for good
FINISHED = frozenset({"done", "resolved", "closed"})
VALID_SEVERITIES = {"Major", "Minor"}
GENERATED_REBUTTAL_MD = "rebuttal_response.md"
# How a comment is answered: in the text, in a figure or table, with a new experiment, or with
# reasons in the letter alone.
ACTION_TYPES = ("text_edit", "figure_table", "experiment_needed", "rebuttal_only")


def _escape_md_cell(value: str) -> str:
    return value.replace("\r\n", " ").replace("\n", " ").replace("\r", " ").replace("|", "\\|")


def _escape_latex_meta(value: str) -> str:
    return (
        value.replace("\\", "\\textbackslash{}")
        .replace("_", "\\_")
        .replace("%", "\\%")
        .replace("#", "\\#")
        .replace("&", "\\&")
    )


# "$x^2$", but not the money in "It costs $5, then $10".
_MATH_RE = re.compile(
    r"(\$\$[^$]+\$\$|(?<!\\)\$(?=[^\s$])[^$]*(?<=[^\s\\])\$(?!\d)|\\\(.+?\\\)|\\\[.+?\\\]"
    r"|\\begin\{(?:equation|align|gather)\*?\}.+?\\end\{(?:equation|align|gather)\*?\})",
    re.DOTALL,
)
_SIGNS = str.maketrans(
    {char: rf"\ensuremath{{\{name}}}" for char, name in _SYMBOLS.items()}
    | {"−": r"\ensuremath{-}", "²": r"\ensuremath{^2}", "³": r"\ensuremath{^3}"}
    | {"°": r"\ensuremath{^\circ}", "∼": r"\ensuremath{\sim}", "·": r"\ensuremath{\cdot}"}
    | {"Δ": r"\ensuremath{\Delta}", "Σ": r"\ensuremath{\Sigma}", "Ω": r"\ensuremath{\Omega}"}
)


def _text_to_latex(value: str, *, plain: bool = False) -> str:
    """Typeset prose written in Markdown: escape specials and curl quotes, leaving math alone.
    `plain`: the words of a reviewer, in which a backslash or a brace is no LaTeX."""
    parts = _MATH_RE.split(value)
    for idx in range(0, len(parts), 2):
        prose = parts[idx]
        if plain:
            prose = prose.translate(_LATEX)
        else:
            prose = re.sub(r"(?<!\\)([%#&_$])", r"\\\1", prose)
            prose = re.sub(r"(?<!\\)\^", r"\\textasciicircum{}", prose)
        parts[idx] = re.sub(r'"([^"]*)"', r"``\1''", prose)
    return "".join(parts).translate(_SIGNS)


# What LeafGit wrote as a plan before 1.36: it is no answer to a reviewer.
_OLD_PLANS = (
    "",
    "Verify experimental logs in .paper_materials/02_experimental_logs/ first.",
    "Locate exact LaTeX span and apply hard-locked scoped edit.",
)
_NO_RESPONSE = "[Response not written yet]"
# A reviewer may write emoji or Chinese, which stop pdfLaTeX: the PDF shows [?] and the log says for
# what.
_NO_CHARACTER = "LeafGit has no character for "
_ANY_CHARACTER = (
    "\\makeatletter\\def\\UTFviii@undefined@err#1{[?]\\typeout{"
    f"{_NO_CHARACTER}\\detokenize{{#1}}}}}}\\makeatother\n"
)


def _not_shown(log: Path) -> str:
    """The characters that the PDF of the letter shows as [?]."""
    text = log.read_text("utf-8", errors="replace") if log.is_file() else ""
    found = re.findall(re.escape(_NO_CHARACTER) + r"\\*(?:u8:)?(\S+)", text)
    return "".join(dict.fromkeys(found))


_WHO = {"R": "Reviewer"}
_PART_RE = re.compile(r"(?<=\d)[a-z]+$")  # the end of "R1-C2a"


def _quote_tex(text: str) -> str:
    """A passage of the paper, for a letter that has neither its labels nor its packages."""
    text = re.sub(r"\\(?:label|vspace|hspace)\*?\{[^}]*\}", "", text)
    text = re.sub(r"[\s~]*\\cite\w*(?:\[[^\]]*\])*\{([^}]*)\}", r" [\1]", text)
    text = re.sub(r"\\(?:eq|auto|c|C|page)?ref\{([^}]*)\}", r"[\1]", text)
    if re.search(r"\\(?:begin|end|input|include|caption)\b|(?<!\\)&", text):
        return "\\begin{verbatim}\n" + text + "\n\\end{verbatim}\n"
    return re.sub(r"\[([^\]]*_[^\]]*)\]", lambda m: m.group(0).replace("_", "\\_"), text)


def _plain(text: str) -> str:
    """A passage of the paper for a letter in Markdown: the few signs that only LaTeX needs."""
    text = re.sub(r"[ \t~]*\\cite\w*(?:\[[^\]]*\])*\{([^}]*)\}", r" [\1]", text)
    return re.sub(r"\\([%&#_])", r"\1", text.replace("\\,", " ").replace("~", " "))


def new_item(item_id: str, reviewer: str, comment: str) -> dict[str, Any]:
    """A comment that nobody has read yet."""
    return {
        "item_id": item_id,
        "reviewer_id": reviewer,
        "reviewer_comment": comment,
        "severity": "",
        "action_type": "",
        "concern": "",
        "target_location": "TBD",
        "response_plan": "",
        "status": "pending",
        "linked_edit_id": "",
        "experiment_spec": "",
        "experiment_evidence": "",
        "rebuttal_response": "",
    }


def _flat(text: Any) -> str:
    return " ".join(str(text).split())


def _worked_on(row: dict[str, Any]) -> bool:
    """Whether someone put something into this row that a new reading must keep."""
    if closed_as(row):
        return True
    plan = row.get("response_plan", "") not in _OLD_PLANS
    if "concern" not in row:  # read by keywords, before 1.36
        found = ("rebuttal_response", "linked_edit_id", "experiment_evidence")
        return plan or any(row.get(k) for k in (*found, "linked_diff_excerpt"))
    return plan or bool(row.get("action_type")) or "changes" in row


def _place(review: str, row: dict[str, Any]) -> int:
    return review.find("".join(str(row["reviewer_comment"]).split()))


def _is_table_of(table: Path, review_file: str) -> bool:
    try:
        return bool(json.loads(table.read_text(encoding="utf-8"))["review_file"] == review_file)
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _known_rows(
    pieces: list[Comment], ids: list[str], rows: list[dict[str, Any]]
) -> dict[int, int]:
    """Which row (its place in `rows`) each comment of a review is, by its place in `pieces`. Two
    reviewers may write the same words: the ID decides first, then the reviewer."""
    found: dict[int, int] = {}
    texts = [_flat(row.get("reviewer_comment", "")) for row in rows]
    same: tuple[Callable[[int, dict[str, Any]], bool], ...] = (
        lambda at, row: row.get("item_id") == ids[at],
        lambda at, row: row.get("reviewer_id") == pieces[at].reviewer,
        lambda at, row: True,
    )
    for fits in same:
        for at, piece in enumerate(pieces):
            free = (n for n in range(len(rows)) if n not in found.values())
            hit = (n for n in free if texts[n] == _flat(piece.text) and fits(at, rows[n]))
            if at not in found and (n := next(hit, None)) is not None:
                found[at] = n
    return found


def _find(rows: list[dict[str, Any]], item_id: str, review_file: str) -> dict[str, Any]:
    row = next((r for r in rows if r.get("item_id") == item_id), None)
    if row is None:
        raise KeyError(f"Review item '{item_id}' not found in '{review_file}'.")
    return row


class ReviewsManager:
    """Manages .paper_materials/reviews/ (Stanford / IEEE / Scopus reviews & matrices)."""

    def __init__(self, repo_path: Path, paper_root: Path | None = None) -> None:
        self.repo_path = repo_path.resolve()
        self.paper_root = (paper_root or repo_path).resolve()  # a worktree, for an agent in one
        self.reviews_dir = self.repo_path / MATERIALS_DIR_NAME / REVIEWS_SUBDIR

    def _safe_review_path(self, review_file: str) -> Path:
        clean = review_file.strip()
        if (
            not clean
            or clean in {".", ".."}
            or "/" in clean
            or "\\" in clean
            or ".." in clean
            or "\x00" in clean
        ):
            raise ValueError(f"Unsafe review filename: {review_file}")
        target = self.reviews_dir / clean
        if not target.resolve().is_relative_to(self.reviews_dir.resolve()):
            raise ValueError(f"Unsafe review filename: {review_file}")
        return target

    def review_exists(self, review_file: str) -> bool:
        return self._safe_review_path(review_file).is_file()

    def _matrix_path(self, review_file: str) -> Path:
        p = self._safe_review_path(review_file)
        table, own = (self.reviews_dir / f"{name}_matrix.json" for name in (p.stem, p.name))
        if own.is_file():
            return own
        # `decision.md` and `decision.txt` are two reviews: the second one gets a table of its own.
        for suffix in (".md", ".txt"):
            other = p.with_suffix(suffix)
            if other.name != p.name and other.is_file() and _is_table_of(table, other.name):
                return own
        return table

    def save_review(self, review_file: str, content: str) -> dict[str, Any]:
        """Store a reviewer feedback file (e.g. round_1_stanford.md, round_2_ieee_tgrs.md)."""
        clean = review_file.strip()
        if clean and not Path(clean).suffix:
            review_file = f"{clean}.md"  # without an extension it would never be listed
        target = self._safe_review_path(review_file)
        path, number = target, 1
        while self._would_lose_answers(target.name, content):
            # Another letter under a name that is in use ("reviews.txt" of every round).
            number += 1
            target = path.with_name(f"{path.stem}-{number}{path.suffix}")
        atomic_write_text(target, content)
        return {
            "name": target.name,
            "rel_path": target.relative_to(self.repo_path).as_posix(),
            "size": target.stat().st_size,
        }

    def _would_lose_answers(self, review_file: str, content: str) -> bool:
        """Whether a comment that somebody worked on is not in this text any more."""
        if not self.review_exists(review_file):
            return False
        try:
            rows = self.load(review_file)["rows"]
        except (FileNotFoundError, ValueError):
            return False
        words = "".join(content.split())
        said = ("".join(str(r.get("reviewer_comment", "")).split()) for r in rows if _worked_on(r))
        return any(text not in words for text in said)

    def list_reviews(self) -> list[dict[str, Any]]:
        """List all stored review rounds and whether each has a saved Revision Matrix."""
        if not self.reviews_dir.exists():
            return []
        items: list[dict[str, Any]] = []
        reviews_root = self.reviews_dir.resolve()
        for path in sorted(self.reviews_dir.iterdir()):
            # The CLI and the web upload accept plain text reviews as well as Markdown.
            if path.suffix.lower() not in {".md", ".txt"}:
                continue
            if path.name == GENERATED_REBUTTAL_MD or not path.resolve().is_relative_to(
                reviews_root
            ):
                continue
            mpath = self._matrix_path(path.name)
            items.append(
                {
                    "name": path.name,
                    "rel_path": path.relative_to(self.repo_path).as_posix(),
                    "size": path.stat().st_size,
                    "has_matrix": mpath.exists(),
                }
            )
        return items

    @one_writer(lambda self, *_a, **_k: self.repo_path)
    def get_matrix(self, review_file: str) -> list[dict[str, str]]:
        """Return saved Point-by-Point Revision Matrix rows for review_file."""
        mpath = self._matrix_path(review_file)
        if not mpath.exists():
            return []
        try:
            data = json.loads(mpath.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError, UnicodeDecodeError):
            return []
        if not isinstance(data, dict):
            return []
        rows = data.get("rows", [])
        if not isinstance(rows, list):
            return []
        found = [r for r in rows if isinstance(r, dict)]
        if self._refresh_experiments(found):
            data["rows"] = found
            data["markdown_table"] = self._format_markdown_table(found)
            atomic_write_text(mpath, json.dumps(data, indent=2))
        return found

    def _refresh_experiments(self, rows: list[dict[str, str]]) -> bool:
        """Move items out of Needs Exp once a new log arrives; True if any row changed."""
        changed = False
        for row in rows:
            if row.get("status") != "needs_experiment":
                continue
            if "experiment_baseline" not in row:  # A matrix saved before 1.29.
                row["experiment_baseline"] = "\n".join(log_signature(self.repo_path))
                changed = True
                continue
            arrived = new_logs(self.repo_path, row["experiment_baseline"])
            if arrived:
                row["status"] = "pending"
                row["experiment_evidence"] = f"New log(s): {', '.join(arrived)}"
                changed = True
        return changed

    def _format_markdown_table(self, rows: list[dict[str, str]]) -> str:
        lines = [
            "| Reviewer comment | Severity | File/line to change | Response |",
            "|---|---|---|---|",
        ]
        for r in rows:
            lines.append(
                f"| {_escape_md_cell(str(r.get('reviewer_comment', '')))} "
                f"| {_escape_md_cell(str(r.get('severity', '')))} "
                f"| `{_escape_md_cell(str(r.get('target_location', '')))}` "
                f"| {_escape_md_cell(str(r.get('response_plan', '')))} |"
            )
        return "\n".join(lines)

    @one_writer(lambda self, *_a, **_k: self.repo_path)
    def apply_revision(
        self,
        review_file: str,
        revision_matrix: list[dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        """Save a table of comment, severity, place and response in one go. Comments that were
        read from the review keep what else is known about them."""
        target = self._safe_review_path(review_file)
        if not target.is_file():
            raise FileNotFoundError(f"Review file not found: {review_file}")
        review_content = target.read_text(encoding="utf-8", errors="replace")

        if not revision_matrix:
            return {
                "status": "matrix_required",
                "review_file": target.name,
                "review_content": review_content,
                "instruction": (
                    "Better: `ingest_and_parse_review` cuts the review into its comments, and "
                    "`update_review_item` says what each is about and how it is answered. Or call "
                    "this again with `revision_matrix`: "
                    "[{'reviewer_comment': ..., 'severity': 'Major'|'Minor', "
                    "'target_location': 'file.tex:L10-L20', 'response_plan': ...}]."
                ),
            }

        validated: list[dict[str, str]] = []
        for idx, row in enumerate(revision_matrix, start=1):
            if not isinstance(row, dict):
                raise ValueError(f"Row {idx} must be a JSON object.")
            sev = str(row.get("severity", "")).strip()
            if sev not in VALID_SEVERITIES:
                raise ValueError(f"Row {idx} invalid severity '{sev}'. Must be 'Major' or 'Minor'.")
            validated.append(
                {
                    "reviewer_comment": str(row.get("reviewer_comment", "")).strip(),
                    "severity": sev,
                    "target_location": str(row.get("target_location", "")).strip(),
                    "response_plan": str(row.get("response_plan", "")).strip(),
                }
            )

        try:
            payload = self.load(target.name)
        except (FileNotFoundError, ValueError):
            payload = {"review_file": target.name, "rows": []}
        read = [r for r in payload["rows"] if "concern" in r]
        unknown, done = list[str](), list[int]()
        for given in validated:
            words = _flat(given["reviewer_comment"])
            same = [
                n for n, r in enumerate(read) if words and words in _flat(r["reviewer_comment"])
            ]
            same = [n for n in same if n not in done] or same  # two reviewers, the same words
            if same:
                read[same[0]].update({k: v for k, v in given.items() if k != "reviewer_comment"})
                done.append(same[0])
            elif read:
                unknown.append(given["reviewer_comment"])
        payload["rows"] = read or validated
        self._save(target.name, payload)
        rows = payload["rows"]
        return {
            "status": "matrix_saved",
            "review_file": target.name,
            "row_count": len(rows),
            "rows": rows,
            "markdown_table": payload["markdown_table"],
            **({"not_saved": unknown} if unknown else {}),  # no comment of the review says this
        }

    def load(self, review_file: str) -> dict[str, Any]:
        """The saved table of a review, to change it. Raises when there is none, or a broken one."""
        mpath = self._matrix_path(review_file)
        if not mpath.is_file():
            raise FileNotFoundError(f"No parsed review matrix found for '{review_file}'.")
        try:
            payload = json.loads(mpath.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ValueError(f"Corrupted review matrix for '{review_file}': {exc}") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("rows", []), list):
            raise ValueError(f"Corrupted review matrix for '{review_file}'.")
        payload["rows"] = [r for r in payload.get("rows", []) if isinstance(r, dict)]
        return payload

    def _save(self, review_file: str, payload: dict[str, Any]) -> None:
        payload["updated_at"] = datetime.now(UTC).isoformat()
        payload["markdown_table"] = self._format_markdown_table(payload["rows"])
        text = json.dumps(payload, indent=2, ensure_ascii=False)
        save_json(self._matrix_path(review_file), text)

    def _head(self) -> str:
        """The commit that the paper is at: what the reviews are about, unless it was submitted."""
        done = subprocess.run(
            ["git", "-C", str(self.repo_path), "rev-parse", "--verify", "--quiet", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        )
        return done.stdout.strip()

    def _ids_taken(self, review_file: str, pieces: list[Comment]) -> bool:
        """Whether another review has comments under the names of these reviewers."""
        mine = {piece.reviewer for piece in pieces}
        others = [r["name"] for r in self.list_reviews() if r["name"] != review_file]
        ids = {str(row.get("item_id", "")) for name in others for row in self.get_matrix(name)}
        return any(re.fullmatch(rf"{re.escape(who)}-[CN]\d+[a-z]*", i) for who in mine for i in ids)

    @one_writer(lambda self, *_a, **_k: self.repo_path)
    def parse_review_markdown(self, review_file: str) -> dict[str, Any]:
        """Cut a review into its comments, word for word. What they ask for is not guessed: an
        agent reads them and says so with `update_item`. What is known about a comment stays."""
        target = self._safe_review_path(review_file)
        if not target.is_file():
            raise FileNotFoundError(f"Review file not found: {review_file}")
        raw = target.read_text(encoding="utf-8", errors="replace")
        try:
            before = self.load(target.name)
        except (FileNotFoundError, ValueError):
            before = {"rows": []}
        deleted = before.get("deleted", [])
        # A part that an agent cut off a comment is no comment of the review by itself. It stays
        # with the other parts, or its words would be lost.
        parts = [r for r in before["rows"] if _PART_RE.search(str(r.get("item_id", "")))]
        worked = [r for r in before["rows"] if _worked_on(r) or r in parts]
        kept = [*deleted, *(r for r in worked if r not in parts)]
        used = {str(r.get("item_id", "")) for r in [*deleted, *worked]}
        rows: list[dict[str, Any]] = []
        remarks: list[dict[str, Any]] = []
        count: dict[str, int] = {}
        pieces = split_review(raw, target.stem.upper())
        # Two decision letters both have a Reviewer 1, and an ID names one comment of the paper.
        name = f"{target.stem.upper()}-" if self._ids_taken(target.name, pieces) else ""
        comments = [piece for piece in pieces if not piece.remark]
        ids = []
        for piece in comments:
            count[piece.reviewer] = number = count.get(piece.reviewer, 0) + 1
            ids.append(f"{name}{piece.reviewer}-C{number}")
        known = _known_rows(comments, ids, kept)
        fresh: list[dict[str, Any]] = []
        for at, piece in enumerate(comments):
            if at in known:
                if known[at] >= len(deleted):  # else the author deleted it
                    rows.append(kept[known[at]])
                continue
            while ids[at] in used:  # by another comment: the review was changed
                count[piece.reviewer] += 1
                ids[at] = f"{name}{piece.reviewer}-C{count[piece.reviewer]}"
            row = new_item(ids[at], piece.reviewer, piece.text)
            row["severity"] = piece.severity
            if piece.severity:
                row["review_severity"] = piece.severity
            fresh.append(row)
        for piece in pieces:
            if piece.remark:
                number = sum(r["reviewer_id"] == piece.reviewer for r in remarks) + 1
                remarks.append(
                    {
                        "item_id": f"{name}{piece.reviewer}-N{number}",
                        "reviewer_id": piece.reviewer,
                        "text": piece.text,
                    }
                )
        # Comments that an agent cut in parts, or that a table saved by hand has under other words.
        review = "".join(raw.split())
        whole = set[str]()  # comments whose parts were found
        for row in [r for r in worked if not any(r is one for one in rows)]:
            words = "".join(str(row.get("reviewer_comment", "")).split())
            if words and words in review:
                hits = [r for r in fresh if words in "".join(r["reviewer_comment"].split())]
                hits = [r for r in hits if row.get("reviewer_id") in (None, r["reviewer_id"])]
                parent = _PART_RE.sub("", str(row.get("item_id", "")))
                if parent in whole:
                    hits = []
                elif own := [r for r in hits if r["item_id"] == parent]:
                    hits = own
                    whole.add(parent)
                fresh = [r for r in fresh if not any(r is hit for hit in hits)]
                rows.append(row)
        rows += fresh
        taken = {_flat(r["reviewer_comment"]) for r in rows}
        payload = {
            "review_file": target.name,
            "baseline": before.get("baseline") or self._head(),
            "rows": sorted(rows, key=lambda r: _place(review, r)),
            "remarks": [r for r in remarks if _flat(r["text"]) not in taken],
            "deleted": deleted,
        }
        self._save(target.name, payload)
        return {
            "review_file": target.name,
            "item_count": len(rows),
            "needs_experiment_count": sum(r.get("status") == "needs_experiment" for r in rows),
            "rows": payload["rows"],
            "remarks": payload["remarks"],
        }

    @one_writer(lambda self, *_a, **_k: self.repo_path)
    def update_item(
        self,
        review_file: str,
        item_id: str,
        status: str | None = None,
        target_location: str | None = None,
        response_plan: str | None = None,
        linked_edit_id: str | None = None,
        experiment_spec: str | None = None,
        experiment_evidence: str | None = None,
        rebuttal_response: str | None = None,
        concern: str | None = None,
        severity: str | None = None,
        action_type: str | None = None,
        related: list[str] | None = None,
        conflicts_with: list[str] | None = None,
        changes: list[str] | None = None,
        removed: list[str] | None = None,
    ) -> dict[str, Any]:
        """Say what a comment is about, how it is answered, and which passages answer it."""
        if severity is not None and severity not in VALID_SEVERITIES:
            raise ValueError(f"Invalid severity '{severity}'. Must be 'Major' or 'Minor'.")
        if action_type is not None and action_type not in ACTION_TYPES:
            raise ValueError(f"Invalid action_type '{action_type}': {', '.join(ACTION_TYPES)}.")
        payload = self.load(review_file)
        rows = payload["rows"]
        self._promote(payload, item_id)
        row = _find(rows, item_id, review_file)
        for other in [*(related or []), *(conflicts_with or [])]:
            _find(rows, other, review_file)
        if changes is not None or removed is not None:
            old, new = self.baseline_text(payload), self.paper_text()
            require_changes(changes or [], removed or [], old, new)
        updates = {
            "status": status,
            "target_location": target_location,
            "response_plan": response_plan,
            "linked_edit_id": linked_edit_id,
            "experiment_spec": experiment_spec,
            "experiment_evidence": experiment_evidence,
            "rebuttal_response": rebuttal_response,
            "concern": concern,
            "severity": severity,
            "action_type": action_type,
            "related": related,
            "conflicts_with": conflicts_with,
            "changes": changes,
            "removed": removed,
        }
        row |= {key: value for key, value in updates.items() if value is not None}
        if status == "needs_experiment" and row.get("action_type") in ("text_edit", "figure_table"):
            row["action_type"] = "experiment_needed"
        waits = action_type == "experiment_needed" and status is None
        if status == "needs_experiment" or (waits and "experiment_baseline" not in row):
            row["status"] = "needs_experiment"
            row["experiment_baseline"] = "\n".join(log_signature(self.repo_path))
        self._save(review_file, payload)
        return row

    def _promote(self, payload: dict[str, Any], item_id: str) -> None:
        """A remark that asks for something after all becomes a comment."""
        remark = next((r for r in payload.get("remarks", []) if r["item_id"] == item_id), None)
        if remark is not None:
            payload["remarks"].remove(remark)
            payload["rows"].append(new_item(item_id, remark["reviewer_id"], remark["text"]))

    @one_writer(lambda self, *_a, **_k: self.repo_path)
    def split_item(self, review_file: str, item_id: str, parts: list[str]) -> list[dict[str, Any]]:
        """Cut a comment that asks for several things. The parts are the reviewer's own words, and
        together they are the whole comment."""
        payload = self.load(review_file)
        rows = payload["rows"]
        row = _find(rows, item_id, review_file)
        if len(parts) < 2 or not all(part.strip() for part in parts):
            raise ValueError("Give at least two parts.")
        if not same_words(parts, str(row.get("reviewer_comment", ""))):
            raise ValueError(
                "The parts together have to be the reviewer's comment, word for word and in order."
            )
        found = []
        for number, part in enumerate(parts):
            one = new_item(f"{item_id}{chr(97 + number)}", str(row["reviewer_id"]), part.strip())
            kept = {k: row[k] for k in ("severity", "review_severity") if k in row}
            found.append(one | kept)
        at = rows.index(row)
        rows[at : at + 1] = found
        self._save(review_file, payload)
        return found

    @one_writer(lambda self, *_a, **_k: self.repo_path)
    def approve(
        self,
        review_file: str,
        item_ids: list[str] | None = None,
        note: str = "",
        action_type: str | None = None,
        undo: bool = False,
        seen: dict[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """The author agrees with the direction of these comments (default: of all that were read),
        or changes it. Only a person calls this: the Web UI or a terminal, never MCP.
        `seen`: the directions that were on the screen; what changed since is not agreed to."""
        if action_type is not None and action_type not in ACTION_TYPES:
            raise ValueError(f"Invalid action_type '{action_type}': {', '.join(ACTION_TYPES)}.")
        payload = self.load(review_file)
        rows = payload["rows"]
        chosen = [_find(rows, ident, review_file) for ident in item_ids or []]
        if not item_ids:
            chosen = [r for r in rows if needs_approval(r)]
        for row in chosen:
            now = direction_of(row)
            if not undo and (seen or {}).get(str(row.get("item_id")), now) != now:
                raise ValueError(
                    f"How {row['item_id']} is to be answered changed while you read. Read it again."
                )
        for row in chosen:
            if undo:
                row.pop("approved", None)
                continue
            if action_type:
                row["action_type"] = action_type
            if not row.get("action_type"):
                raise ValueError(
                    f"{row['item_id']} was not read yet: there is nothing to agree to."
                )
            if note.strip():
                row["author_note"] = " ".join(note.split())[:1000]
            if row["action_type"] != "experiment_needed" and "experiment_baseline" in row:
                del row["experiment_baseline"]  # the author does without the experiment
                if row.get("status") == "needs_experiment":
                    row["status"] = "pending"
            row["approved"] = direction_of(row)
        self._save(review_file, payload)
        return chosen

    @one_writer(lambda self, *_a, **_k: self.repo_path)
    def close(
        self,
        review_file: str,
        item_ids: list[str] | None = None,
        how: str = "resolved",
        reason: str = "",
        undo: bool = False,
    ) -> list[dict[str, Any]]:
        """The author ends these comments (default: all still open): `resolved` is done and stays
        in the letter, `closed` is not answered at all. Only a person calls this, never MCP."""
        if how not in ("resolved", "closed"):
            raise ValueError(f"Invalid state '{how}': resolved or closed.")
        payload = self.load(review_file)
        rows = payload["rows"]
        chosen = [_find(rows, ident, review_file) for ident in item_ids or []]
        if not item_ids:
            chosen = [r for r in rows if bool(closed_as(r)) == undo]
        for row in chosen:
            row.pop("closed", None)
            if undo and row.pop("verified", None):
                row["reopened"] = answer_key(row)  # an agent needs a new answer to close it again
            if not undo:
                row["closed"] = {
                    "as": how,
                    "reason": _flat(reason)[:1000],
                    "at": datetime.now(UTC).isoformat(),
                }
        self._save(review_file, payload)
        return chosen

    @one_writer(lambda self, *_a, **_k: self.repo_path)
    def verify(self, review_file: str, item_id: str, asks: list[dict[str, str]]) -> dict[str, Any]:
        """An agent has read the revised paper against this comment and closes it. LeafGit does
        not take its word: it lists why not, or keeps the check for exactly this answer."""
        payload = self.load(review_file)
        row = _find(payload["rows"], item_id, review_file)
        why = closing_problems(self, payload, row, asks)
        if why:
            return {"item_id": item_id, "closed": False, "problems": why}
        row["verified"] = {
            "key": answer_key(row),
            "asks": [{k: _flat(one[k]) for k in ("ask", "answered_by")} for one in asks],
            "not_covered": uncovered(row, asks),
            "at": datetime.now(UTC).isoformat(),
        }
        self._save(review_file, payload)
        state = ReviewsManager(self.repo_path).states(review_file)[item_id]  # in the main folder
        return {"item_id": item_id, "closed": True, "problems": [], **state} | {
            "not_covered": row["verified"]["not_covered"]
        }

    @one_writer(lambda self, *_a, **_k: self.repo_path)
    def delete_items(
        self, review_file: str, item_ids: list[str], undo: bool = False
    ) -> list[dict[str, Any]]:
        """Take comments out of the table, or put them back. They are kept beside it, so reading
        the review again does not bring them back. Only a person calls this, never MCP."""
        payload = self.load(review_file)
        rows, deleted = payload["rows"], payload.setdefault("deleted", [])
        source, target = (deleted, rows) if undo else (rows, deleted)
        chosen = [_find(source, ident, review_file) for ident in dict.fromkeys(item_ids)]
        for row in chosen:
            source.remove(row)
            target.append(row)
        if undo:
            path = self._safe_review_path(review_file)
            text = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
            review = "".join(text.split())
            rows.sort(key=lambda r: _place(review, r))
        self._save(review_file, payload)
        return chosen

    def deleted_ids(self, review_file: str) -> list[str]:
        try:
            deleted = self.load(review_file).get("deleted", [])
        except (FileNotFoundError, ValueError):
            return []
        return [str(row["item_id"]) for row in deleted]

    @one_writer(lambda self, *_a, **_k: self.repo_path)
    def delete_review(self, review_file: str) -> str:
        """Move a review and its table into the trash folder; return where they are now."""
        path, table = self._safe_review_path(review_file), self._matrix_path(review_file)
        if not path.is_file():
            raise FileNotFoundError(f"Review file not found: {review_file}")
        trash = self.reviews_dir / TRASH / datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")
        trash.mkdir(parents=True)
        for one in (path, table):
            if one.is_file():
                one.rename(trash / one.name)
        return trash.relative_to(self.repo_path).as_posix()

    def _drafts(self) -> dict[str, str]:
        """The text of the paper in each of its worktrees, by branch."""
        from leafgit.worktree_manager import WorktreeRegistry

        return {
            record.branch: "\n\n".join(tex_files(self.repo_path / record.rel_path).values())
            for record in WorktreeRegistry(self.repo_path).list_records()
        }

    def states(self, review_file: str) -> dict[str, dict[str, str]]:
        """Where each comment stands, from the paper as it is now (see `item_state`)."""
        rows = self.get_matrix(review_file)
        if not rows:
            return {}
        old, new = self.baseline_text(self.load(review_file)), self.paper_text()
        logs, drafts = _log_numbers(self.repo_path), lru_cache(maxsize=1)(self._drafts)
        return {
            str(row.get("item_id", "")): item_state(row, old, new, logs, drafts) for row in rows
        }

    def baseline_text(self, payload: dict[str, Any]) -> str | None:
        """The .tex files of the paper that the reviewers read; None when nobody can tell."""
        from leafgit import submissions

        state = submissions.load_state(self.repo_path)
        active = state.revise.baseline_id or state.active_submission_id
        record = next((r for r in state.history if r.id == active), None)
        # Once the revised paper is submitted it is not what the reviewers of the last round read.
        head = str(payload.get("baseline") or "")
        if record and head and not self._is_before(record.commit_sha, head):
            read = [r for r in state.history if self._is_before(r.commit_sha, head)]
            record = read[-1] if read else record
        sha = record.commit_sha if record else str(payload.get("baseline") or "")
        return committed_text(self.repo_path, sha) if sha else None

    def _is_before(self, sha: str, head: str) -> bool:
        ask = ["merge-base", "--is-ancestor", sha, head]
        return GitManager(self.repo_path).run_raw(ask).returncode == 0

    def paper_text(self) -> str:
        return "\n\n".join(tex_files(self.paper_root).values())

    @one_writer(lambda self, *_a, **_k: self.repo_path)
    def auto_link_revise_diff(
        self,
        review_file: str,
        item_id: str,
        *,
        baseline_sha: str | None = None,
        file_path: str | None = None,
    ) -> dict[str, str]:
        """Optionally link a review item to the manuscript's Revise Mode diff excerpt."""
        import subprocess

        from leafgit import submissions

        mpath = self._matrix_path(review_file)
        if not mpath.is_file():
            raise FileNotFoundError(f"No parsed review matrix found for '{review_file}'.")
        payload = json.loads(mpath.read_text(encoding="utf-8"))
        rows: list[dict[str, str]] = [r for r in payload.get("rows", []) if isinstance(r, dict)]
        row = next((r for r in rows if r.get("item_id") == item_id), None)
        if row is None:
            raise KeyError(f"Review item '{item_id}' not found in '{review_file}'.")

        sha = baseline_sha
        if not sha:
            st = submissions.load_state(self.repo_path)
            active_id = st.revise.baseline_id or st.active_submission_id
            rec = next((r for r in st.history if r.id == active_id), None)
            if rec is not None:
                sha = rec.commit_sha

        diff_cmd = ["git", "--no-optional-locks", *PLAIN_NAMES, "-C", str(self.paper_root)]
        diff_cmd += ["diff", "-U0"]
        if sha:
            diff_cmd.append(sha)
        if file_path:
            diff_cmd.extend(["--", file_path])
        proc = subprocess.run(
            diff_cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
        )
        added_lines: list[str] = []
        changed_file = file_path or ""
        for line in proc.stdout.splitlines():
            if line.startswith("+++ b/") and not changed_file:
                changed_file = line[6:].strip()
            elif line.startswith("+") and not line.startswith("+++"):
                txt = line[1:].strip()
                if txt and not txt.startswith("%"):
                    added_lines.append(txt)
        excerpt = " ".join(added_lines)[:600]
        row["linked_file"] = changed_file or row.get("target_location", "")
        row["linked_diff_excerpt"] = excerpt
        row["linked_baseline_sha"] = (sha or "")[:12]
        if changed_file and row.get("target_location") in ("", "TBD"):
            row["target_location"] = changed_file
        payload["rows"] = rows
        payload["updated_at"] = datetime.now(UTC).isoformat()
        payload["markdown_table"] = self._format_markdown_table(rows)
        atomic_write_text(mpath, json.dumps(payload, indent=2))
        return row

    def _letter_item(
        self,
        row: dict[str, Any],
        number: int,
        todo: list[str],
        sources: dict[str, str],
        main_tex: str,
    ) -> tuple[str, str]:
        """One comment and its answer, in Markdown and in LaTeX."""
        cid = str(row.get("item_id") or f"C{number}")
        comment, plan = str(row.get("reviewer_comment", "")), row.get("response_plan", "")
        answer = row.get("rebuttal_response") or ""
        if "concern" not in row and not answer and plan not in _OLD_PLANS:
            answer = plan  # a table saved by hand, whose last column is the response
        answer = answer or _NO_RESPONSE
        quoted = "\n".join(f"> {line}".rstrip() for line in comment.splitlines())
        said = _text_to_latex(comment, plain=True)
        md = [f"### {cid}\n{quoted}\n", f"**Response:** {answer}\n"]
        tex = [
            f"\\paragraph{{{_escape_latex_meta(cid)}}}\n\\textit{{{said}}}\n",
            f"\\textbf{{Response:}} {_text_to_latex(answer)}\n",
        ]
        for text in row.get("changes", []):
            found = find_passage(sources, text)
            place = self._place_name(found, main_tex) if found else "In the paper"
            md.append(
                f"*{place}:*\n\n" + "\n".join(f"> {x}" for x in _plain(text).splitlines()) + "\n"
            )
            tex.append(
                f"\\textbf{{{_escape_latex_meta(place)}:}}\n"
                f"\\begin{{quote}}\\color{{revisecolor}}{_quote_tex(text)}\\end{{quote}}\n"
            )
        if excerpt := row.get("linked_diff_excerpt") if "changes" not in row else "":
            md.append(f"*Revised excerpt:* `{excerpt}`\n")
            tex.append(
                "\\textbf{Revised Excerpt:} "
                f"{{\\color{{revisecolor}}{_text_to_latex(excerpt)}}}\n"
            )
        if "concern" not in row and row.get("experiment_evidence"):
            md.append(f"*Experimental evidence:* `{row['experiment_evidence']}`\n")
        for detail in todo:
            md.append(f"**[OPEN: {detail}]**\n")
            tex.append(f"\\textbf{{[OPEN: {_escape_latex_meta(detail)}]}}\n")
        return "\n".join(md), "\n".join(tex)

    def _place_name(self, found: tuple[str, int, str], main_tex: str) -> str:
        from leafgit.latex_tools import synctex_forward

        name, line, heading = found
        seen = synctex_forward(self.paper_root, main_tex, name, line)
        page = f", page {seen['page']}" if seen.get("page") else ""
        if not heading:
            return f"{name}{page}"
        return f"{heading if heading == 'Abstract' else f'Section “{heading}”'}{page}"

    def rebuttal_pdf_path(self) -> Path:
        return self.reviews_dir / "build" / "Response_to_Reviewers.pdf"

    def export_rebuttal_letter(
        self,
        review_files: list[str] | None = None,
        *,
        compile_pdf: bool = False,
        revise_color_hex: str | None = None,
        main_tex: str = "main.tex",
    ) -> dict[str, Any]:
        """Write the response letter (Markdown, LaTeX, optional PDF). What `check_reviews` still
        finds open is marked in it, so that a draft is never taken for the letter."""
        from leafgit import submissions
        from leafgit.compiler import LatexCompiler

        for name in review_files or []:
            if not self.review_exists(name) and not self.get_matrix(name):
                raise FileNotFoundError(f"No such review: {name}")
        self.reviews_dir.mkdir(parents=True, exist_ok=True)
        files = review_files or [item["name"] for item in self.list_reviews() if item["has_matrix"]]

        sub_state = submissions.load_state(self.repo_path)
        raw_hex = (revise_color_hex or sub_state.revise.color_hex or "#1d4ed8").lstrip("#").upper()
        hex_code = raw_hex if re.fullmatch(r"[0-9A-F]{6}", raw_hex) else "1D4ED8"

        md_sections = ["# Point-by-Point Response to Reviewers\n"]
        tex_body = [
            "\\section*{Point-by-Point Response to Reviewers}\n"
            "We thank the editor and the reviewers for their careful reading. Each comment is "
            "followed by our answer and by the passages of the paper that changed.\n"
        ]
        sources = tex_files(self.paper_root)
        read = [name for name in files if self._matrix_path(name).is_file()]
        checked = check_reviews(self, read) if read else {"problems": []}
        open_ones: dict[tuple[str, str], list[str]] = {}
        for one in checked["problems"]:
            key = (one.get("review_file", ""), one["item_id"])
            open_ones.setdefault(key, []).append(one["detail"])
        if open_ones:
            draft = "DRAFT: not ready to send. What is still open is marked below."
            md_sections.append(f"**{draft}**\n")
            tex_body.append(f"\\textbf{{{draft}}}\n")
        for fname in files:
            reviewer = ""
            for idx, r in enumerate(self.get_matrix(fname), start=1):
                if closed_as(r) == "closed":
                    continue
                who = _WHO.get(str(r.get("reviewer_id", ""))[:1], "") if "concern" in r else ""
                title = f"{who} {str(r['reviewer_id'])[1:]}".strip() if who else fname
                if r.get("reviewer_id") == "AE":
                    title = "Associate Editor"
                if title != reviewer:
                    reviewer = title
                    md_sections.append(f"## {title}\n")
                    clean = _escape_latex_meta(title.replace("_", " "))
                    tex_body.append(f"\\subsection*{{{clean}}}\n")
                todo = open_ones.get((fname, str(r.get("item_id", ""))), [])
                md, tex = self._letter_item(r, idx, todo, sources, main_tex)
                md_sections.append(md)
                tex_body.append(tex)

        md_text = "\n".join(md_sections).strip() + "\n"
        tex_fragment = "\n".join(tex_body).strip() + "\n"
        standalone_tex = (
            "\\documentclass[11pt]{article}\n"
            "\\IfFileExists{t5enc.def}{\\usepackage[T5]{fontenc}}{}\n"
            "\\usepackage[utf8]{inputenc}\n"
            f"{_ANY_CHARACTER}"
            "\\usepackage[margin=2.2cm]{geometry}\n"
            "\\usepackage{xcolor}\n"
            "\\usepackage{amsmath,amssymb}\n"
            f"\\definecolor{{revisecolor}}{{HTML}}{{{hex_code}}}\n"
            "\\begin{document}\n"
            f"{tex_fragment}"
            "\\end{document}\n"
        )
        md_path = self.reviews_dir / GENERATED_REBUTTAL_MD
        tex_path = self.reviews_dir / "rebuttal_response.tex"
        standalone_path = self.reviews_dir / "Response_to_Reviewers.tex"
        atomic_write_text(md_path, md_text)
        atomic_write_text(tex_path, tex_fragment)
        atomic_write_text(standalone_path, standalone_tex)

        pdf_rel = ""
        compile_ok = False
        not_shown = ""
        compile_errors: list[str] = []
        if compile_pdf:
            res = LatexCompiler().compile(
                self.reviews_dir, "Response_to_Reviewers.tex", engine="pdflatex"
            )
            compile_ok = res.success
            compile_errors = [e.message for e in res.errors]
            not_shown = _not_shown(self.rebuttal_pdf_path().with_suffix(".log"))
            if res.success and res.pdf_path:
                pdf_rel = Path(res.pdf_path).resolve().relative_to(self.repo_path).as_posix()

        return {
            "markdown_path": md_path.relative_to(self.repo_path).as_posix(),
            "latex_path": tex_path.relative_to(self.repo_path).as_posix(),
            "standalone_tex_path": standalone_path.relative_to(self.repo_path).as_posix(),
            "pdf_path": pdf_rel,
            "compile_success": compile_ok,
            "compile_errors": compile_errors,
            "not_shown": not_shown,
            "markdown": md_text,
            "latex": tex_fragment,
            "open": sum(map(len, open_ones.values())),
        }
