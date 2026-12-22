"""TDD tests for per-repo skills/, TikZ images/ pipeline, and .paper_materials/reviews/."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from leafgit.compiler import CompileResult
from leafgit.reviews_manager import ReviewsManager
from leafgit.skills_manager import (
    DEFAULT_SKILLS,
    SkillsManager,
    create_and_compile_tikz_figure,
    load_core_skills,
)


def test_skills_manager_init_list_read_create_delete(sample_git_repo: Path) -> None:
    mgr = SkillsManager(sample_git_repo)
    # First list_skills() auto-initializes default skills when skills/ does not exist yet
    listed = mgr.list_skills()
    names = [s["name"] for s in listed]
    assert len(names) == len(load_core_skills())
    assert "ieee-tikz-design-system" in names
    assert "ieee-academic-style" in names
    assert "thesis_monograph" in names
    assert "acm_sigconf" in names
    # Calling init_default_skills() populates once and is idempotent on repeat
    assert len(mgr.init_default_skills()) == len(DEFAULT_SKILLS)
    assert mgr.init_default_skills() == []

    tikz_doc = mgr.get_skill("tikz_diagram")
    assert "images/" in tikz_doc
    assert "standalone" in tikz_doc

    # Create custom skill & delete
    mgr.save_skill("nature_letter", "# Nature Letter Skill\nKeep under 4 pages.\n")
    assert "Nature Letter" in mgr.get_skill("nature_letter")
    assert mgr.delete_skill("nature_letter") is True
    assert mgr.delete_skill("nonexistent") is False

    with pytest.raises(FileNotFoundError):
        mgr.get_skill("does_not_exist")
    with pytest.raises(ValueError, match="Unsafe skill name"):
        mgr.get_skill("../escape")


def test_create_and_compile_tikz_figure_in_images_folder(
    sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from leafgit import skills_manager

    pdf_out = sample_git_repo / "images" / "fig_arch.pdf"

    def fake_compile(
        project_dir: Path, main_tex: str = "main.tex", engine: str = "pdflatex", timeout: int = 120
    ) -> CompileResult:
        (project_dir / main_tex).with_suffix(".pdf").write_bytes(b"%PDF-1.4\n%tikz\n")
        return CompileResult(
            success=True,
            pdf_path=str((project_dir / main_tex).with_suffix(".pdf")),
            engine=engine,
            duration_ms=80,
        )

    fake_comp = MagicMock()
    fake_comp.compile.side_effect = fake_compile
    monkeypatch.setattr(skills_manager, "LatexCompiler", lambda: fake_comp)

    res = create_and_compile_tikz_figure(
        repo_path=sample_git_repo,
        figure_name="fig_arch",
        tikz_code=r"\node[draw] (a) {LeafGit};",
        layout="two_column",
        caption="LeafGit System Architecture.",
    )
    assert res["success"] is True
    assert (sample_git_repo / "images" / "fig_arch.tex").exists()
    assert pdf_out.exists()
    assert r"\includegraphics[width=\columnwidth]{images/fig_arch.pdf}" in res["latex_snippet"]

    # Thesis layout uses 0.85\linewidth
    res_thesis = create_and_compile_tikz_figure(
        repo_path=sample_git_repo,
        figure_name="fig_thesis_flow",
        tikz_code=r"\node[draw] (b) {Thesis};",
        layout="thesis",
        caption="Thesis Workflow.",
    )
    assert r"0.85\linewidth" in res_thesis["latex_snippet"]
    assert "images/fig_thesis_flow.pdf" in res_thesis["latex_snippet"]

    with pytest.raises(ValueError, match="Unsafe figure name"):
        create_and_compile_tikz_figure(sample_git_repo, "../bad", r"\node{};")


def test_reviews_manager_and_point_by_point_revision_matrix(sample_git_repo: Path) -> None:
    mgr = ReviewsManager(sample_git_repo)
    saved = mgr.save_review(
        "round_1_stanford.md",
        "# Stanford Agentic Reviewer\n"
        "1. [Major] Clarify ablation table.\n"
        "2. [Minor] Fix typo in Eq. 2.\n",
    )
    assert saved["name"] == "round_1_stanford.md"
    assert (sample_git_repo / ".paper_materials" / "reviews" / "round_1_stanford.md").exists()

    listed = mgr.list_reviews()
    assert len(listed) == 1
    assert listed[0]["has_matrix"] is False

    # Step 1: Call apply_reviewer_revision without matrix -> requires 4-column matrix first
    prompt_res = mgr.apply_revision("round_1_stanford.md")
    assert prompt_res["status"] == "matrix_required"
    assert "Point-by-Point Revision Matrix" in prompt_res["instruction"]
    assert "Stanford Agentic Reviewer" in prompt_res["review_content"]

    # Step 2: Submit valid 4-column revision matrix
    matrix = [
        {
            "reviewer_comment": "Clarify ablation table.",
            "severity": "Major",
            "target_location": "sections/experiments.tex:L42-L60",
            "response_plan": "Added baseline comparison and std-dev across 5 seeds.",
        },
        {
            "reviewer_comment": "Fix typo in Eq. 2.",
            "severity": "Minor",
            "target_location": "main.tex:L28",
            "response_plan": "Corrected subscript notation.",
        },
    ]
    applied = mgr.apply_revision("round_1_stanford.md", revision_matrix=matrix)
    assert applied["status"] == "matrix_saved"
    assert applied["row_count"] == 2
    assert (
        "| Reviewer comment | Severity | File/line to change | Response |"
        in applied["markdown_table"]
    )

    # Subsequent listing shows has_matrix=True and matrix retrievable
    assert mgr.list_reviews()[0]["has_matrix"] is True
    assert len(mgr.get_matrix("round_1_stanford.md")) == 2
    assert mgr.get_matrix("nonexistent.md") == []

    # Invalid severity or missing column raises ValueError
    with pytest.raises(ValueError, match="severity"):
        mgr.apply_revision(
            "round_1_stanford.md",
            revision_matrix=[
                {
                    "reviewer_comment": "x",
                    "severity": "Invalid",
                    "target_location": "a.tex:1",
                    "response_plan": "y",
                }
            ],
        )

    with pytest.raises(FileNotFoundError):
        mgr.apply_revision("missing_review.md")

    with pytest.raises(ValueError, match="Unsafe review filename"):
        mgr.save_review("../evil.md", "bad")


def test_skills_tikz_and_reviews_cli_mcp_and_web_api(
    config_dir: Path, sample_git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient
    from typer.testing import CliRunner

    from leafgit import cli, mcp_server, skills_manager
    from leafgit.web import app as web_app_module

    runner = CliRunner()
    runner.invoke(
        cli.app,
        ["project", "add", "paper1", str(sample_git_repo), "--overleaf-id", "ol_123"],
    )

    # CLI skills & review
    assert runner.invoke(cli.app, ["skills", "init"]).exit_code == 0
    res_slist = runner.invoke(cli.app, ["skills", "list"])
    assert res_slist.exit_code == 0 and "acm_sigconf" in res_slist.output
    assert runner.invoke(cli.app, ["skills", "show", "tikz_diagram"]).exit_code == 0
    assert runner.invoke(cli.app, ["skills", "show", "nonexistent"]).exit_code == 1

    assert runner.invoke(cli.app, ["review", "list"]).exit_code == 0
    rev_file = tmp_path / "round_1_stanford.md"
    rev_file.write_text("# Stanford Review\n- Major: clarify eq 1\n", encoding="utf-8")
    assert runner.invoke(cli.app, ["review", "import", str(rev_file)]).exit_code == 0
    assert "round_1_stanford.md" in runner.invoke(cli.app, ["review", "list"]).output

    # MCP tools
    assert len(mcp_server.list_paper_skills()["skills"]) >= 4
    assert "standalone" in mcp_server.get_paper_skill("tikz_diagram")["content"]
    assert mcp_server.save_paper_skill("custom", "# Custom")["name"] == "custom"

    fake_comp = MagicMock()
    fake_comp.compile.return_value = CompileResult(
        success=True,
        pdf_path=str(sample_git_repo / "images" / "f1.pdf"),
        engine="pdflatex",
        duration_ms=20,
    )
    monkeypatch.setattr(skills_manager, "LatexCompiler", lambda: fake_comp)
    tikz_res = mcp_server.create_and_compile_tikz_figure("f1", r"\node{Hi};", caption="Fig 1")
    assert tikz_res["success"] is True

    mat_req = mcp_server.apply_reviewer_revision("paper1", "round_1_stanford.md")
    assert mat_req["status"] == "matrix_required"
    mat_saved = mcp_server.apply_reviewer_revision(
        "paper1",
        "round_1_stanford.md",
        revision_matrix=[
            {
                "reviewer_comment": "Clarify eq 1",
                "severity": "Major",
                "target_location": "main.tex:L10",
                "response_plan": "Expanded derivation",
            }
        ],
    )
    assert mat_saved["status"] == "matrix_saved"

    # Web API /api/skills & /api/reviews
    app = web_app_module.create_app(config_dir=config_dir)
    client = TestClient(app)
    assert client.get("/api/skills").status_code == 200
    assert client.get("/api/skills/tikz_diagram").status_code == 200
    assert client.get("/api/skills/missing").status_code == 404
    assert client.get("/api/skills/..bad").status_code == 400
    assert client.put("/api/skills/custom", json={"content": "# Updated"}).status_code == 200
    assert client.put("/api/skills/..bad", json={"content": "x"}).status_code == 400

    assert client.get("/api/reviews").status_code == 200
    assert (
        client.post("/api/reviews", json={"name": "round_2_ieee.md", "content": "R2"}).status_code
        == 200
    )
    assert (
        client.post("/api/reviews", json={"name": "../bad.md", "content": "x"}).status_code == 400
    )
    assert len(client.get("/api/reviews/round_1_stanford.md/matrix").json()["rows"]) == 1
    assert client.get("/api/reviews/..bad.md/matrix").status_code == 400
