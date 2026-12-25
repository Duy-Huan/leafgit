"""One request through the terminal, an agent (MCP) and the Web IDE: one answer, or one refusal.

The three share the domain modules, but each picks the folder and the checks itself.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from leafgit import cli, mcp_server
from leafgit.file_locks import lock
from leafgit.git_ops import GitManager
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app
from leafgit.worktree_manager import create_worktree, resolve_workspace_path

TEX = (
    "\\documentclass{article}\n\\begin{document}\n\\section{Only here}\n"
    "Four words stand here \\cite{gone}.\n\\end{document}\n"
)


@pytest.fixture
def api(config_dir: Path, sample_git_repo: Path) -> TestClient:
    (sample_git_repo / "refs.bib").write_text("@misc{old, title={Old}}\n", encoding="utf-8")
    GitManager(sample_git_repo).commit("start")
    ProjectRegistry(config_dir).add_project("paper", sample_git_repo, "local_only")
    return TestClient(create_app(config_dir=config_dir))


@pytest.fixture
def draft(api: TestClient, sample_git_repo: Path) -> Path:
    """The active worktree, with other text and references than the main folder."""
    create_worktree(sample_git_repo, name="draft")
    root = resolve_workspace_path(sample_git_repo, None)[0]
    (root / "main.tex").write_text(TEX, encoding="utf-8")
    (root / "refs.bib").write_text("@misc{new, title={New}}\n", encoding="utf-8")
    (root / "main.log").write_text("! Undefined control sequence.\nl.4 \\oops\n", encoding="utf-8")
    return root


@pytest.mark.parametrize(
    ("tool", "url", "part"),
    [
        (mcp_server.latex_outline, "/api/latex/outline", "outline"),
        (mcp_server.latex_problems, "/api/latex/problems", "problems"),
        (mcp_server.latex_word_count, "/api/latex/wordcount", "words"),
        (mcp_server.verify_citations, "/api/bib/verify", "missing_in_bib"),
        (mcp_server.verify_citations, "/api/bib/verify", "uncited_in_tex"),
    ],
)
def test_an_agent_reads_the_worktree_that_the_page_shows(
    api: TestClient, draft: Path, tool: Callable[[], dict[str, Any]], url: str, part: str
) -> None:
    said = tool()[part]
    assert said and said == api.get(url).json()[part]


def test_an_agent_changes_the_references_of_its_worktree_only(
    api: TestClient, draft: Path, sample_git_repo: Path
) -> None:
    def keys() -> list[str]:
        return [entry["cite_key"] for entry in mcp_server.list_references()["entries"]]

    main = {p: p.read_bytes() for p in sample_git_repo.glob("*.*") if p.is_file()}
    assert keys() == ["new"] == [e["cite_key"] for e in api.get("/api/bib").json()["entries"]]
    mcp_server.normalize_references()
    assert "@misc{new" in (draft / "refs.bib").read_text("utf-8")
    mcp_server.init_repo_layout()
    assert mcp_server.check_repo_layout()["project"] == "paper"
    assert (draft / ".paper_materials").is_dir()
    assert {p: p.read_bytes() for p in sample_git_repo.glob("*.*") if p.is_file()} == main


def test_a_ticket_of_the_page_reaches_an_agent_in_a_worktree_and_comes_back(
    api: TestClient, draft: Path, sample_git_repo: Path
) -> None:
    made = {"source": "Reviewer 1 - Comment 1", "type": "minor-wording", "target": "main.tex:L1"}
    ident = api.post("/api/issues", json={**made, "request": "Explain sigma"}).json()["id"]
    assert [i["id"] for i in mcp_server.leafgit_issue_list()["issues"]] == [ident]
    sha = GitManager(draft).commit("Explain sigma")
    mcp_server.leafgit_issue_submit_fix(ident, str(sha), "We now explain sigma.")
    assert api.get(f"/api/issues/{ident}").json()["status"] == "needs_review"


def test_what_is_known_about_the_papers_stays_in_the_main_folder(
    api: TestClient, draft: Path, sample_git_repo: Path
) -> None:
    known = sample_git_repo / ".paper_materials" / "bib_knowledge.json"
    known.parent.mkdir(exist_ok=True)
    known.write_text('{"new": {"abstract": "We found it."}}', encoding="utf-8")
    (draft / "main.tex").write_text(TEX.replace("gone", "new"), encoding="utf-8")
    assert mcp_server.verify_citations()["verified_metadata"] == ["new"]
    assert mcp_server.read_cited_paper("new")["abstract"] == "We found it."


REFUSED = ["../x.tex", "/etc/x.tex", ".git/config", ".GIT/hooks/x", "a\0b.tex", "", "latexmkrc"]


@pytest.mark.parametrize("path", REFUSED)
def test_no_way_writes_where_none_may(api: TestClient, path: str) -> None:
    body = {"path": path, "content": "x"}
    assert api.put("/api/files/content", json=body).status_code == 400
    with pytest.raises((ValueError, OSError)):
        mcp_server.write_latex_file(path, "x")


def test_an_agent_does_not_write_over_the_pdfs_of_the_references(
    api: TestClient, sample_git_repo: Path
) -> None:
    pdf = sample_git_repo / ".ref" / "smith.pdf"
    pdf.parent.mkdir()
    pdf.write_bytes(b"%PDF")
    with pytest.raises(ValueError, match="are the author's"):
        mcp_server.write_latex_file(".ref/smith.pdf", "x")
    assert pdf.read_bytes() == b"%PDF"


def test_a_locked_file_is_locked_for_agents_and_the_terminal(
    api: TestClient, config_dir: Path, sample_git_repo: Path
) -> None:
    lock(ProjectRegistry(config_dir), "paper", "refs.bib")
    before = (sample_git_repo / "refs.bib").read_bytes()
    for write in (
        mcp_server.normalize_references,
        lambda: mcp_server.write_latex_file("sections/../refs.bib", "x"),
    ):
        with pytest.raises(ValueError, match="locked by the author"):
            write()
    done = CliRunner().invoke(cli.app, ["bib", "normalize", "--no-scholar"])
    assert done.exit_code == 1 and "locked by the author" in done.output
    assert (sample_git_repo / "refs.bib").read_bytes() == before


def test_an_empty_commit_message_is_refused_alike(api: TestClient, sample_git_repo: Path) -> None:
    text = "Write a commit message."
    (sample_git_repo / "main.tex").write_text("x", encoding="utf-8")
    assert api.post("/api/git/commit", json={"message": " "}).json()["detail"] == text
    assert text in CliRunner().invoke(cli.app, ["git", "commit", "-m", " "]).output
    with pytest.raises(ValueError, match=text):
        mcp_server.git_commit_and_push(" ", push_remote=False)


@pytest.mark.parametrize("command", [["sync"], ["pull"], ["bib", "verify", "--bib", "."]])
def test_the_terminal_gives_the_reason_and_no_traceback(
    config_dir: Path,
    sample_git_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
) -> None:
    ProjectRegistry(config_dir).add_project("paper", sample_git_repo, "")
    monkeypatch.setattr("sys.argv", ["lgit", *command])
    with pytest.raises(SystemExit) as stop:
        cli.main()
    said = capsys.readouterr()
    assert stop.value.code == 1
    assert "not linked to an Overleaf" in said.out or "Is a directory" in said.out
