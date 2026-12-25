"""Real-time minor-segment Git diff against HEAD with word-level tokens and per-hunk revert."""

from __future__ import annotations

import difflib
import hashlib
import re
import subprocess
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from leafgit.fsutil import lines_of, one_writer, save_source

_WORD_RE = re.compile(r"\S+|\s+")


class WordToken(BaseModel):
    """Single word-level inline diff token."""

    op: Literal["equal", "del", "ins"]
    text: str


class DiffHunk(BaseModel):
    """A single minor-segment diff hunk with deterministic ID and word-level highlights."""

    hunk_id: str
    op: Literal["replace", "insert", "delete"]
    old_start: int
    old_end: int
    new_start: int
    new_end: int
    old_lines: list[str] = Field(default_factory=list)
    new_lines: list[str] = Field(default_factory=list)
    word_tokens: list[WordToken] = Field(default_factory=list)


def _compute_word_tokens(old_text: str, new_text: str) -> list[WordToken]:
    """Compute inline word-level tokens between old_text and new_text."""
    old_toks = _WORD_RE.findall(old_text)
    new_toks = _WORD_RE.findall(new_text)
    sm = difflib.SequenceMatcher(None, old_toks, new_toks)
    tokens: list[WordToken] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            tokens.append(WordToken(op="equal", text="".join(old_toks[i1:i2])))
        elif tag == "delete":
            tokens.append(WordToken(op="del", text="".join(old_toks[i1:i2])))
        elif tag == "insert":
            tokens.append(WordToken(op="ins", text="".join(new_toks[j1:j2])))
        else:
            tokens.append(WordToken(op="del", text="".join(old_toks[i1:i2])))
            tokens.append(WordToken(op="ins", text="".join(new_toks[j1:j2])))
    return tokens


def _make_hunk_id(
    op: str, old_start: int, new_start: int, old_l: list[str], new_l: list[str]
) -> str:
    raw = f"{op}:{old_start}:{new_start}:{'|'.join(old_l)}=>{'|'.join(new_l)}"
    return f"h_{hashlib.sha1(raw.encode('utf-8')).hexdigest()[:10]}"


def _read_head_file(repo_path: Path, rel_posix: str) -> tuple[str, str]:
    """Return (head_content, head_short_sha) for rel_posix, or ('', '') if untracked/no HEAD."""
    sha_proc = subprocess.run(
        ["git", "-C", str(repo_path), "rev-parse", "--short", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    head_sha = sha_proc.stdout.strip() if sha_proc.returncode == 0 else ""
    if not head_sha:
        return "", ""
    show_proc = subprocess.run(
        ["git", "-C", str(repo_path), "show", f"HEAD:{rel_posix}"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if show_proc.returncode != 0:
        return "", head_sha
    return show_proc.stdout, head_sha


def compute_minor_hunks(
    repo_path: Path,
    rel_path: str,
    live_content: str | None = None,
) -> dict[str, Any]:
    """Compute fine-grained minor-segment hunks comparing live file against Git HEAD."""
    root = repo_path.resolve()
    target = (root / rel_path).resolve()
    if not target.is_relative_to(root):
        raise ValueError("File path escapes repository directory.")
    rel_posix = target.relative_to(root).as_posix()

    head_text, head_sha = _read_head_file(root, rel_posix)
    if live_content is None:
        if not target.is_file():
            return {"path": rel_posix, "head_sha": head_sha, "hunk_count": 0, "hunks": []}
        live_content = target.read_text(encoding="utf-8", errors="replace")

    old_lines = lines_of(head_text)
    new_lines = lines_of(live_content)
    sm = difflib.SequenceMatcher(None, old_lines, new_lines)
    hunks: list[DiffHunk] = []

    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        if tag == "replace":
            pair_count = min(i2 - i1, j2 - j1)
            for offset in range(pair_count):
                ol = [old_lines[i1 + offset]]
                nl = [new_lines[j1 + offset]]
                hunks.append(
                    DiffHunk(
                        hunk_id=_make_hunk_id("replace", i1 + offset + 1, j1 + offset + 1, ol, nl),
                        op="replace",
                        old_start=i1 + offset + 1,
                        old_end=i1 + offset + 1,
                        new_start=j1 + offset + 1,
                        new_end=j1 + offset + 1,
                        old_lines=ol,
                        new_lines=nl,
                        word_tokens=_compute_word_tokens(ol[0], nl[0]),
                    )
                )
            if (i2 - i1) > pair_count:
                rem_old = old_lines[i1 + pair_count : i2]
                hunks.append(
                    DiffHunk(
                        hunk_id=_make_hunk_id("delete", i1 + pair_count + 1, j2, rem_old, []),
                        op="delete",
                        old_start=i1 + pair_count + 1,
                        old_end=i2,
                        new_start=j2,
                        new_end=j2,
                        old_lines=rem_old,
                        new_lines=[],
                        word_tokens=_compute_word_tokens("\n".join(rem_old), ""),
                    )
                )
            elif (j2 - j1) > pair_count:
                rem_new = new_lines[j1 + pair_count : j2]
                hunks.append(
                    DiffHunk(
                        hunk_id=_make_hunk_id("insert", i2, j1 + pair_count + 1, [], rem_new),
                        op="insert",
                        old_start=i2,
                        old_end=i2,
                        new_start=j1 + pair_count + 1,
                        new_end=j2,
                        old_lines=[],
                        new_lines=rem_new,
                        word_tokens=_compute_word_tokens("", "\n".join(rem_new)),
                    )
                )
            continue

        ol = old_lines[i1:i2]
        nl = new_lines[j1:j2]
        op_name: Literal["insert", "delete"] = "insert" if tag == "insert" else "delete"
        hunks.append(
            DiffHunk(
                hunk_id=_make_hunk_id(op_name, i1 + 1, j1 + 1, ol, nl),
                op=op_name,
                old_start=i1 + 1 if ol else i1,
                old_end=i2,
                new_start=j1 + 1 if nl else j1,
                new_end=j2,
                old_lines=ol,
                new_lines=nl,
                word_tokens=_compute_word_tokens("\n".join(ol), "\n".join(nl)),
            )
        )

    return {
        "path": rel_posix,
        "head_sha": head_sha,
        "hunk_count": len(hunks),
        "hunks": [h.model_dump() for h in hunks],
    }


@one_writer(lambda repo_path, *_a, **_k: repo_path)
def revert_single_hunk(repo_path: Path, rel_path: str, hunk_id: str) -> dict[str, Any]:
    """Surgically revert ONLY the matching minor hunk back to HEAD without touching other edits."""
    root = repo_path.resolve()
    target = (root / rel_path).resolve()
    if not target.is_relative_to(root):
        raise ValueError("File path escapes repository directory.")
    if not target.is_file():
        raise FileNotFoundError(f"File not found: {rel_path}")

    raw_text = target.read_text(encoding="utf-8")
    had_trailing_nl = raw_text.endswith("\n")
    diff_res = compute_minor_hunks(root, rel_path, live_content=raw_text)
    hunk_dict = next((h for h in diff_res["hunks"] if h["hunk_id"] == hunk_id), None)
    if hunk_dict is None:
        raise KeyError(f"Diff hunk '{hunk_id}' not found in '{rel_path}'.")
    hunk = DiffHunk(**hunk_dict)

    lines = lines_of(raw_text)
    if hunk.op == "delete":
        insert_at = max(0, min(len(lines), hunk.new_end))
        updated = lines[:insert_at] + hunk.old_lines + lines[insert_at:]
    else:
        start_idx = max(0, hunk.new_start - 1)
        end_idx = max(start_idx, hunk.new_end)
        updated = lines[:start_idx] + hunk.old_lines + lines[end_idx:]

    new_text = "\n".join(updated) + ("\n" if had_trailing_nl and updated else "")
    save_source(target, new_text)
    after = compute_minor_hunks(root, rel_path, live_content=new_text)
    return {
        "path": after["path"],
        "reverted_hunk_id": hunk_id,
        "head_sha": after["head_sha"],
        "content": new_text,
        "hunk_count": after["hunk_count"],
        "hunks": after["hunks"],
    }
