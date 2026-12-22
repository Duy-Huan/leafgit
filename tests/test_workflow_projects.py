"""Switching between papers: Git with a worktree open, a folder without Git, a vanished folder.

Every IDE route must answer for the active paper only, never 5xx, and come back to the same
workspace when the author returns to a paper.
"""

from __future__ import annotations

import itertools
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app

READS = [
    ("GET", "/api/files", None),
    ("GET", "/api/files/content?path=main.tex", None),
    ("GET", "/api/latex/outline", None),
    ("POST", "/api/latex/lint", {"file": "main.tex", "text": "\\section{A}\n"}),
    ("GET", "/api/pdf?missing_ok=1", None),
    ("GET", "/api/worktrees", None),
    ("GET", "/api/scm/branches", None),
    ("GET", "/api/scm/changes", None),
    ("GET", "/api/skills", None),
    ("GET", "/api/skills/suggest", None),
    ("GET", "/api/project/config", None),
    ("GET", "/api/ide/dirty-files", None),
]


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def _paper(root: Path, name: str, *, git: bool) -> Path:
    repo = root / name
    repo.mkdir()
    (repo / "main.tex").write_text(f"\\section{{{name}}}\n", encoding="utf-8")
    if git:
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "-c", "user.email=a@b.c", "-c", "user.name=A", "add", "-A")
        _git(repo, "-c", "user.email=a@b.c", "-c", "user.name=A", "commit", "-qm", "base")
    return repo


@pytest.fixture
def papers(tmp_path: Path, config_dir: Path) -> tuple[TestClient, dict[str, Path]]:
    found = {
        "git": _paper(tmp_path, "git", git=True),
        "plain": _paper(tmp_path, "plain", git=False),
        "gone": _paper(tmp_path, "gone", git=True),
    }
    registry = ProjectRegistry(config_dir=config_dir)
    for name, path in found.items():
        registry.add_project(name=name, local_path=path, overleaf_id="local_only")
    registry.set_active("git")
    return TestClient(create_app(config_dir=config_dir)), found


@pytest.mark.parametrize("order", list(itertools.permutations(["git", "plain", "gone"])))
def test_every_route_answers_for_the_active_paper(
    papers: tuple[TestClient, dict[str, Path]], order: tuple[str, ...]
) -> None:
    client, found = papers
    with client:
        made = client.post("/api/worktrees", json={"name": "draft", "activate": True})
        assert made.status_code == 201
        (found["git"] / ".leafgit" / "worktrees" / "draft" / "main.tex").write_text(
            "\\section{in the worktree}\n", encoding="utf-8"
        )
        shutil.rmtree(found["gone"])
        for name in (*order, "git"):
            switched = client.post(f"/api/projects/{name}/activate")
            assert switched.status_code < 500, switched.text
            if switched.status_code >= 400:
                assert name == "gone"
                continue
            for method, url, body in READS:
                res = client.request(method, url, json=body)
                assert res.status_code < 500, f"{name} {url}: {res.status_code} {res.text[:300]}"
            if name in ("git", "plain"):
                text = client.get("/api/files/content", params={"path": "main.tex"}).json()
                want = "in the worktree" if name == "git" else "plain"
                assert want in text["content"], (name, text)
        # Back on the paper with the worktree: still in it.
        assert client.get("/api/worktrees").json()["active_worktree_id"] == "wt-draft"
