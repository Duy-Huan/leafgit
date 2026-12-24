"""State that cannot be read (cut off, or with the marks of a Git merge) is kept, never replaced
by an empty one: it holds answers to reviewers, notes and links."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from leafgit.bib_manager import record_renames
from leafgit.chat_queue import ChatQueue
from leafgit.fsutil import save_json
from leafgit.notebooklm_bridge import NotebookLMBridge
from leafgit.orchestra import PaperOrchestra
from leafgit.reviews_manager import ReviewsManager
from leafgit.scoped_edit import ScopedEditStore

MERGED = '<<<<<<< HEAD\n{"mine": 1}\n=======\n{"theirs": 2}\n>>>>>>> origin/main\n'


def _review(repo: Path) -> object:
    reviews = ReviewsManager(repo)
    reviews.save_review("R1.md", "1. The method is unclear.")
    return reviews.parse_review_markdown("R1.md")


@pytest.mark.parametrize(
    ("file", "write"),
    [
        (".paper_materials/reviews/R1_matrix.json", _review),
        (
            ".paper_materials/agent_sessions/scoped_edits.json",
            lambda repo: ScopedEditStore(repo).create_task("p", "main.tex", 1, 1, "x"),
        ),
        (
            ".paper_materials/notebooklm_studio_notes.json",
            lambda repo: NotebookLMBridge(repo).save_note("t", "text"),
        ),
        (
            ".paper_materials/notebooklm_config.json",
            lambda repo: NotebookLMBridge(repo).bind_notebook("other"),
        ),
        (
            ".paper_materials/orchestra_state.json",
            lambda repo: PaperOrchestra(repo).save_outline({"a": 1}),
        ),
        (".leafgit/bib_renames.json", lambda repo: record_renames(repo, {"a": "b"})),
        ("chat_queue.json", lambda repo: ChatQueue(repo).add(1, {"prompt": "x"})),
    ],
)
@pytest.mark.parametrize("held", [MERGED.encode(), b'{"rows": [{"answ', b"\xff\xfe"])
def test_unreadable_state_is_kept_beside_the_new_one(
    config_dir: Path,
    sample_git_repo: Path,
    file: str,
    write: Callable[[Path], object],
    held: bytes,
) -> None:
    path = sample_git_repo / file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(held)
    write(sample_git_repo)
    write(sample_git_repo)  # the new file is fine: the old copy stays the only one
    assert path.read_bytes() != held
    copies = list(path.parent.glob(f"{path.name}.broken*"))
    assert [copy.read_bytes() for copy in copies] == [held]


def test_every_broken_version_is_kept(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    for held in ("{1", "{2", "{3"):
        path.write_text(held, encoding="utf-8")
        path.chmod(0o600)
        save_json(path, "{}")
    kept = sorted(p.read_text("utf-8") for p in tmp_path.glob("state.json.broken*"))
    assert kept == ["{1", "{2", "{3"]
    path.chmod(0o600)
    save_json(path, "[]")
    assert path.stat().st_mode & 0o777 == 0o600  # a private file stays private
