"""Bugs of the Web IDE found by the fifth round of the bug hunt (BH125-BH139)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from leafgit.registry import ProjectRegistry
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
