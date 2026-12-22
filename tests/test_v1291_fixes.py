"""1.30.0: a branch switch keeps the compiled PDF (PV01); no PDF yet is not an error (PV02)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from leafgit.compiler import clean_build_files
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def _build(repo: Path) -> dict[str, str]:
    files = {
        "build/main.pdf": "%PDF-1.7 compiled",
        "build/main_revise.pdf": "%PDF-1.7 revise",
        "build/main.synctex.gz": "map",
        "build/main.aux": "stale aux",
        "build/main.bbl": "stale bbl",
        "build/main.toc": "stale toc",
        "build/sub/part.aux": "stale",
        "old.pdf": "%PDF old-style output next to its .tex",
        "old.synctex": "map",
        "old.aux": "stale",
    }
    (repo / "old.tex").write_text("x", encoding="utf-8")
    (repo / "refs.bib").write_text("@misc{a, title={x}}\n", encoding="utf-8")
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")
    return files


@pytest.mark.parametrize("keep", [True, False])
def test_clean_can_keep_what_the_preview_shows(sample_git_repo: Path, keep: bool) -> None:
    files = _build(sample_git_repo)
    done = clean_build_files(sample_git_repo, keep_outputs=keep)
    outputs = {n for n in files if n.endswith((".pdf", ".synctex.gz", ".synctex"))}
    for name in files:
        assert (sample_git_repo / name).exists() is (keep and name in outputs), name
    assert set(done["removed"]) == (set(files) - outputs if keep else set(files))  # type: ignore[call-overload]


@pytest.fixture
def client(config_dir: Path, sample_git_repo: Path) -> TestClient:
    registry = ProjectRegistry(config_dir=config_dir)
    registry.add_project(name="p", local_path=sample_git_repo, overleaf_id="local_only")
    registry.set_active("p")
    return TestClient(create_app(config_dir=config_dir))


def test_a_branch_switch_keeps_the_pdf_and_drops_stale_aux(
    client: TestClient, sample_git_repo: Path
) -> None:
    _git(sample_git_repo, "branch", "side")
    _build(sample_git_repo)
    with client:
        before = client.get("/api/pdf")
        assert before.status_code == 200
        assert client.post("/api/scm/branches/switch", json={"name": "side"}).status_code == 200
        after = client.get("/api/pdf")
    assert after.status_code == 200 and after.content == before.content
    assert not (sample_git_repo / "build" / "main.aux").exists()
    assert not (sample_git_repo / "build" / "main.bbl").exists()


def test_no_pdf_yet_is_204_for_the_preview_and_404_otherwise(client: TestClient) -> None:
    with client:
        for mode in ("auto", "clean", "revise"):
            quiet = client.get("/api/pdf", params={"mode": mode, "missing_ok": "1"})
            assert quiet.status_code == 204 and quiet.content == b""
            assert client.get("/api/pdf", params={"mode": mode}).status_code == 404


def test_the_page_asks_quietly() -> None:
    page = (Path(__file__).parents[1] / "leafgit" / "web" / "static" / "index.html").read_text(
        encoding="utf-8"
    )
    assert "fetch(_pdfUrl(true) + '&missing_ok=1')" in page
    assert "/api/pdf?t=${Date.now()}&missing_ok=1" in page
