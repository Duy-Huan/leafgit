"""Bugs of the Web IDE found by the fifth round of the bug hunt (BH125-BH139)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from leafgit.latex_tools import outline
from leafgit.registry import ProjectRegistry
from leafgit.scoped_edit import ScopedEditStore
from leafgit.tikz import find_blocks
from leafgit.web.app import create_app


@pytest.fixture
def client(config_dir: Path, sample_git_repo: Path) -> TestClient:
    ProjectRegistry(config_dir).add_project("p", sample_git_repo, "")
    return TestClient(create_app(config_dir))


@pytest.mark.parametrize(
    ("query", "replacement", "before", "after"),
    [
        (r"\s+$", "", b"One  \r\n\r\nTwo\t\r\n\r\nThree\r\n", b"One\r\n\r\nTwo\r\n\r\nThree\r\n"),
        (r"^Next", "Then", b"First\nNext\nNext Next\n", b"First\nThen\nThen Next\n"),
        (r"a\nb", "ab", b"a\nb\nc\n", b"ab\nc\n"),
    ],
)
def test_replace_changes_what_find_lists(
    client: TestClient,
    sample_git_repo: Path,
    query: str,
    replacement: str,
    before: bytes,
    after: bytes,
) -> None:
    """BH125: `^` and `$` meant the whole file, and trailing spaces took the line end along."""
    file = sample_git_repo / "part.tex"
    file.write_bytes(before)
    body = {"query": query, "replacement": replacement, "regex": True, "file_path": "part.tex"}
    assert client.post("/api/search/replace", json=body).status_code == 200
    assert file.read_bytes() == after


def test_an_ai_edit_follows_its_lines(sample_git_repo: Path) -> None:
    """BH131: lines typed above the selection made Approve impossible."""
    file = sample_git_repo / "main.tex"
    store = ScopedEditStore(sample_git_repo)
    file.write_text("one\ntwo\nthree\n", "utf-8")
    task = store.create_task("p", "main.tex", 2, 2, "x")
    store.submit_proposal(task.edit_id, "TWO")
    file.write_text("above\none\ntwo\nthree\n", "utf-8")
    done = store.accept_task(task.edit_id)
    assert file.read_text("utf-8") == "above\none\nTWO\nthree\n"
    assert (done.start_line, done.end_line) == (3, 3)
    # Two places with the same text: which one was meant is not known, so nothing is written.
    task = store.create_task("p", "main.tex", 2, 2, "x")
    store.submit_proposal(task.edit_id, "ONE")
    file.write_text("above\nnew\none\none\n", "utf-8")
    with pytest.raises(ValueError, match="changed outside locked span"):
        store.accept_task(task.edit_id)
    assert file.read_text("utf-8") == "above\nnew\none\none\n"


def test_places_are_counted_as_the_editor_does(sample_git_repo: Path) -> None:
    """BH135, BH136: an emoji or a form feed (text from a PDF) came before."""
    block = "\\begin{tikzpicture}\n\\draw (0,0);\n\\end{tikzpicture}"
    first, second = find_blocks(f"\U0001f600 {block}\n{block}\n")
    assert (first["start"], first["end"]) == (3, 3 + len(block))
    assert second["start"] == 3 + len(block) + 1
    (sample_git_repo / "main.tex").write_text("a\x0cb\u2028c\n\\section{One}\n", "utf-8")
    assert [(item["title"], item["line"]) for item in outline(sample_git_repo, "main.tex")] == [
        ("One", 2)
    ]


def test_links_and_tools_belong_to_the_paper_on_screen(
    client: TestClient, config_dir: Path, sample_git_repo: Path, tmp_path: Path
) -> None:
    """BH137: with two papers in two tabs, a link without a header took the other paper."""
    other = tmp_path / "other"
    other.mkdir()
    (other / "main.tex").write_text("other paper\n", "utf-8")
    registry = ProjectRegistry(config_dir)
    registry.add_project("ô b", other, "")
    registry.set_active("p")
    link = "/api/files/download?path=main.tex"
    assert client.get(link).content == (sample_git_repo / "main.tex").read_bytes()
    assert client.get(f"{link}&paper=%C3%B4%20b").text == "other paper\n"
    assert client.get(f"{link}&paper=gone").status_code == 404

    def read(arguments: dict[str, str | None], paper: str = "%C3%B4%20b") -> str:
        body = {"tool": "read_latex_file", "arguments": {"rel_path": "main.tex", **arguments}}
        answer = client.post("/api/mcp/call", json=body, headers={"X-LeafGit-Paper": paper})
        return str(answer.json()["result"])

    assert "other paper" in read({})
    assert "other paper" in read({"project": None})
    assert "other paper" not in read({"project": "p"})
    assert "other paper" not in read({}, paper="")
