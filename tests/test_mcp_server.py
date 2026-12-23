"""TDD tests for leafgit.mcp_server."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from leafgit import mcp_server
from leafgit.compiler import CompileResult
from leafgit.registry import ProjectRegistry


def test_mcp_project_and_file_tools(config_dir: Path, sample_git_repo: Path) -> None:
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper1", local_path=sample_git_repo, overleaf_id="ol_123")

    listed = mcp_server.list_projects()
    assert listed["active_project"] == "paper1"
    assert len(listed["projects"]) == 1

    switched = mcp_server.switch_project("paper1")
    assert switched["active_project"] == "paper1"

    content = mcp_server.read_latex_file("main.tex")
    assert "Hello LeafGit!" in content["content"]

    written = mcp_server.write_latex_file("sections/intro.tex", "\\section{Intro}\n")
    assert written["path"] == "sections/intro.tex"
    assert (sample_git_repo / "sections" / "intro.tex").read_text(
        encoding="utf-8"
    ) == "\\section{Intro}\n"

    # Path traversal blocked
    with pytest.raises(ValueError, match="outside project"):
        mcp_server.read_latex_file("../../etc/passwd")

    with pytest.raises(FileNotFoundError):
        mcp_server.read_latex_file("does_not_exist.tex")


def test_mcp_compile_git_and_overleaf_tools(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper1", local_path=sample_git_repo, overleaf_id="ol_123")

    fake_compiler = MagicMock()
    fake_compiler.compile.return_value = CompileResult(
        success=True,
        pdf_path=str(sample_git_repo / "main.pdf"),
        engine="pdflatex",
        duration_ms=42,
        errors=[],
        warnings=[],
        raw_log_excerpt="ok",
    )
    monkeypatch.setattr(mcp_server, "LatexCompiler", lambda: fake_compiler)

    comp = mcp_server.compile_project()
    assert comp["success"] is True

    # Git status & diff & commit
    (sample_git_repo / "main.tex").write_text("agent edit\n", encoding="utf-8")
    st = mcp_server.git_status_and_diff()
    assert st["status"]["clean"] is False
    assert "+agent edit" in st["diff"]

    commit_res = mcp_server.git_commit_and_push("Agent update", push_remote=False)
    assert commit_res["commit"] is not None
    assert commit_res["pushed"] is False

    fake_gm = MagicMock()
    fake_gm.commit.return_value = "deadbeef"
    fake_gm.push.return_value = "ok"
    monkeypatch.setattr(mcp_server, "GitManager", lambda _p: fake_gm)
    commit_push = mcp_server.git_commit_and_push("Push test", push_remote=True)
    assert commit_push["pushed"] is True

    # Overleaf pull & push
    fake_ol = MagicMock()
    fake_ol.pull.return_value = ["main.tex"]
    fake_ol.push.return_value = ["main.tex"]
    monkeypatch.setattr(mcp_server, "OverleafClient", lambda: fake_ol)

    (sample_git_repo / "main.tex").write_text("uncommitted\n", encoding="utf-8")
    pull_res = mcp_server.sync_pull_overleaf(auto_backup=True)
    assert pull_res["backup_commit"]
    assert pull_res["files"] == ["main.tex"]

    pull_nb = mcp_server.sync_pull_overleaf(auto_backup=False)
    assert pull_nb["backup_commit"] is None

    push_res = mcp_server.sync_push_overleaf()
    assert push_res["files"] == ["main.tex"]


def test_run_mcp_server_invokes_stdio(monkeypatch: pytest.MonkeyPatch) -> None:
    run_mock = MagicMock()
    monkeypatch.setattr(mcp_server.mcp, "run", run_mock)
    mcp_server.run_mcp_server()
    run_mock.assert_called_once_with(transport="stdio")


def test_mcp_parity_manifest_and_invoke_tool(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from leafgit.overleaf_wrapper import WorktreeParity

    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper1", local_path=sample_git_repo, overleaf_id="ol_123")

    fake_ol = MagicMock()
    fake_ol.check_parity.return_value = WorktreeParity(
        in_sync=True,
        matched=["main.tex", "refs.bib"],
        only_local=[],
        only_remote=[],
    )
    monkeypatch.setattr(mcp_server, "OverleafClient", lambda: fake_ol)

    parity = mcp_server.check_worktree_parity()
    assert parity["in_sync"] is True
    assert parity["matched"] == ["main.tex", "refs.bib"]

    manifest = mcp_server.get_mcp_tools_manifest()
    names = [t["name"] for t in manifest]
    assert "list_projects" in names
    assert "check_worktree_parity" in names

    res = mcp_server.invoke_mcp_tool("list_projects", {})
    assert res["active_project"] == "paper1"

    with pytest.raises(KeyError, match="Unknown MCP tool"):
        mcp_server.invoke_mcp_tool("does_not_exist", {})

    # 3-way sync & daemon_sync_once MCP tools
    fake_ol.list_files.return_value = [{"id": "d1", "path": "main.tex"}]
    fake_ol.pull.return_value = ["main.tex", "refs.bib"]
    fake_ol.push.return_value = ["main.tex"]
    dry = mcp_server.sync_3way(dry_run=True)
    assert dry["dry_run"] is True
    assert "main.tex" in dry["to_push"]

    synced = mcp_server.daemon_sync_once(push_github=False)
    assert synced["status"] == "synced"

    grep_res = mcp_server.grep_project("LeafGit")
    assert grep_res["total_matches"] >= 1
    assert grep_res["matches"][0]["path"] == "main.tex"

    refs = mcp_server.list_references()
    assert refs["count"] == 1
    assert refs["entries"][0]["cite_key"] == "smith2025"

    norm = mcp_server.normalize_references(sync_scholar=False)
    assert norm["total"] == 1

    # PaperOrchestra MCP tools
    st0 = mcp_server.orchestra_status()
    assert st0["state"]["current_stage"] == "materials"
    mats = mcp_server.orchestra_get_materials()
    assert len(mats["materials"]) >= 2
    saved = mcp_server.orchestra_save_outline({"title": "Paper"})
    assert saved["state"]["current_stage"] == "plotting_and_lit"
    fig = mcp_server.orchestra_register_figure("figures/f1.pdf", "Fig 1")
    assert len(fig["state"]["figures"]) == 1
    pr = mcp_server.orchestra_get_stage_prompt("writing")
    assert "Step 4" in pr["prompt"]
    rev = mcp_server.orchestra_record_review("improvement", "Strong paper", score=9.0)
    assert rev["verdict"] == "improvement"

    # Official Bib Reader & Citation Verifier MCP tools
    from leafgit import bib_manager

    fake_reader = MagicMock()
    fake_reader.enrich_bib.return_value = {"total": 1, "enriched": ["smith2025"]}
    fake_reader.read_paper.return_value = {"cite_key": "smith2025", "abstract": "Abs"}
    monkeypatch.setattr(bib_manager, "PaperReader", lambda _p, **_k: fake_reader)

    assert mcp_server.enrich_bib_metadata()["enriched"] == ["smith2025"]
    assert mcp_server.read_cited_paper("smith2025")["abstract"] == "Abs"
    assert mcp_server.verify_citations()["all_valid"] is True
