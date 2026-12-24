"""100%-coverage tests for Pillars 3 & 4: Locked Core Skills vs Repo Skills & /leafgit-revise."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from leafgit.cli import app as cli_app
from leafgit.mcp_server import (
    MCP_TOOL_FUNCTIONS,
    create_review_scoped_edit,
    export_rebuttal_letter,
    ingest_and_parse_review,
    leafgit_revise_prompt,
    update_review_item,
)
from leafgit.registry import ProjectRegistry
from leafgit.reviews_manager import ReviewsManager
from leafgit.skills_manager import CORE_MCP_SKILLS, SkillsManager
from leafgit.web.app import create_app
from tests.reviews import triage

runner = CliRunner()


def _init_project(tmp_path: Path, monkeypatch: Any) -> tuple[Path, Path]:
    cfg_dir = tmp_path / "cfg"
    repo_dir = tmp_path / "paper"
    repo_dir.mkdir(parents=True, exist_ok=True)
    (repo_dir / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\nDraft claim.\n\\end{document}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("LEAFGIT_CONFIG_DIR", str(cfg_dir))
    reg = ProjectRegistry(config_dir=cfg_dir)
    reg.add_project(name="icml2026", local_path=repo_dir, overleaf_id="ol_v100")
    reg.set_active("icml2026")
    return cfg_dir, repo_dir


def test_locked_core_skills_vs_repo_custom_skills(tmp_path: Path, monkeypatch: Any) -> None:
    cfg_dir, repo_dir = _init_project(tmp_path, monkeypatch)
    mgr = SkillsManager(repo_dir)

    assert "leafgit_revise" in CORE_MCP_SKILLS
    listed = mgr.list_skills()
    assert all(s["source"] == "core" and s["locked"] is True for s in listed)

    # Core skills cannot be overwritten or deleted
    with pytest.raises(PermissionError, match="locked"):
        mgr.save_skill("leafgit_revise", "tampered")
    with pytest.raises(PermissionError, match="locked"):
        mgr.delete_skill("ieee_conference")

    # Custom repo skill can be created, listed separately, read, and deleted
    saved = mgr.save_skill("custom_icml_notation", "# Custom Notation\nUse bold vectors.\n")
    assert saved["source"] == "repo" and saved["locked"] is False
    listed2 = mgr.list_skills()
    repo_items = [s for s in listed2 if s["source"] == "repo"]
    assert len(repo_items) == 1 and repo_items[0]["name"] == "custom_icml_notation"
    assert "bold vectors" in mgr.get_skill("custom_icml_notation")

    # Web API: 403 on locked core skill, CRUD on repo skill
    client = TestClient(create_app(config_dir=cfg_dir))
    assert client.put("/api/skills/leafgit_revise", json={"content": "x"}).status_code == 403
    assert client.delete("/api/skills/leafgit_revise").status_code == 403
    assert client.delete("/api/skills/bad..name").status_code == 400
    assert client.delete("/api/skills/missing_repo_skill").status_code == 404
    assert client.delete("/api/skills/custom_icml_notation").status_code == 200

    # CLI: lgit skills add / remove (including locked error & not found)
    assert (
        runner.invoke(cli_app, ["skills", "add", "my_repo_rule", "--content", "# Rule\n"]).exit_code
        == 0
    )
    assert (
        runner.invoke(cli_app, ["skills", "add", "leafgit_revise", "--content", "x"]).exit_code == 1
    )
    assert runner.invoke(cli_app, ["skills", "remove", "leafgit_revise"]).exit_code == 1
    assert runner.invoke(cli_app, ["skills", "remove", "my_repo_rule"]).exit_code == 0
    assert runner.invoke(cli_app, ["skills", "remove", "my_repo_rule"]).exit_code == 1


def test_deep_reviewer_revision_engine_mcp_and_api(tmp_path: Path, monkeypatch: Any) -> None:
    cfg_dir, repo_dir = _init_project(tmp_path, monkeypatch)
    mgr = ReviewsManager(repo_dir)

    assert "ingest_and_parse_review" in MCP_TOOL_FUNCTIONS
    assert "update_review_item" in MCP_TOOL_FUNCTIONS
    assert "create_review_scoped_edit" in MCP_TOOL_FUNCTIONS
    assert "export_rebuttal_letter" in MCP_TOOL_FUNCTIONS
    assert "ingest_and_parse_review" in leafgit_revise_prompt("r1.md", "R1-C1")

    # Missing file / matrix / item error branches
    with pytest.raises(FileNotFoundError):
        mgr.parse_review_markdown("missing.md")
    with pytest.raises(FileNotFoundError):
        mgr.update_item("missing.md", "X-1", status="applied")

    # Save multi-type reviewer .md covering all 4 action types
    r1_text = "\n".join(
        [
            "# Reviewer 1",
            "1. [Major] Please add an ablation experiment comparing runtime baseline on Dataset X.",
            "2. [Minor] Improve Figure 2 diagram clarity.",
            "3. Clarify why this assumption holds?",
            "4. Fix phrasing in Section 1 introduction sentence.",
        ]
    )
    mgr.save_review("r1.md", r1_text)
    parsed = ingest_and_parse_review("r1.md")
    assert parsed["item_count"] == 4
    assert parsed["needs_experiment_count"] == 0  # nothing is guessed
    assert [r.get("severity") for r in parsed["rows"]] == ["Major", "Minor", None, None]
    triage(mgr, "r1.md", "experiment", "figure", "rebuttal", "text")
    assert ingest_and_parse_review("r1.md")["needs_experiment_count"] == 1

    # Paragraph fallback parser when no numbered bullets
    mgr.save_review("r2.md", "This entire paragraph requests clearer notation in Section 3.")
    parsed_r2 = mgr.parse_review_markdown("r2.md")
    assert parsed_r2["item_count"] == 1

    # Update item & missing item KeyError
    with pytest.raises(KeyError):
        mgr.update_item("r1.md", "R1-C999", status="applied")

    updated = update_review_item(
        review_file="r1.md",
        item_id="R1-C1",
        status="applied",
        experiment_evidence=".paper_materials/02_experimental_logs/ablation_v2.csv",
        rebuttal_response="Added Table II with runtime ablation results.",
    )
    assert updated["item"]["status"] == "applied"

    # Create hard-locked scoped edit linked to R1-C4
    scoped = create_review_scoped_edit(
        review_file="r1.md",
        item_id="R1-C4",
        file_path="main.tex",
        start_line=3,
        end_line=3,
        instruction="Refine Draft claim phrasing",
    )
    assert scoped["task"]["start_line"] == 3

    # Export rebuttal letter (.md and .tex)
    rebuttal = export_rebuttal_letter()
    assert (repo_dir / rebuttal["markdown_path"]).is_file()
    assert (repo_dir / rebuttal["latex_path"]).is_file()
    assert "R1-C1" in rebuttal["markdown"]
    assert "Added Table II" in rebuttal["markdown"] and rebuttal["open"] > 0

    # Export with empty review file skipped cleanly
    mgr.save_review("empty.md", "")
    assert "Point-by-Point" in mgr.export_rebuttal_letter(["empty.md", "r1.md"])["markdown"]

    # Web API: upload multiple .md, parse, auto-fix, export-rebuttal
    client = TestClient(create_app(config_dir=cfg_dir))
    up_res = client.post(
        "/api/reviews/upload",
        files=[
            (
                "files",
                ("rev_upload.txt", b"1. Clarify equation 1 phrasing carefully.\n", "text/plain"),
            )
        ],
    )
    assert up_res.status_code == 200
    uploaded_name = up_res.json()["uploaded"][0]["name"]
    assert uploaded_name.endswith(".md")

    assert client.post(f"/api/reviews/{uploaded_name}/parse").status_code == 200
    assert client.post("/api/reviews/nope.md/parse").status_code == 404
    assert client.post("/api/reviews/bad..name/parse").status_code == 400

    # Auto-fix on unparsed review + specific item + 404 item
    mgr.save_review("unparsed.md", "1. Tighten abstract wording cleanly.\n")
    af_res = client.post("/api/reviews/unparsed.md/auto-fix", json={"provider": "claude"})
    assert af_res.status_code == 409 and af_res.json()["detail"]["code"] == "unread"
    triage(mgr, "unparsed.md", "text")
    af_res = client.post("/api/reviews/unparsed.md/auto-fix", json={"provider": "claude"})
    # An item has no Target Span yet: refused until one that exists is set.
    assert af_res.status_code == 409 and af_res.json()["detail"]["code"] == "target_unresolved"
    item_url = "/api/reviews/unparsed.md/items/UNPARSED-C1"
    assert client.patch(item_url, json={"target_location": "main.tex:L99"}).status_code == 400
    missing = "/api/reviews/unparsed.md/items/NOPE"
    assert client.patch(missing, json={"target_location": "main.tex:L3"}).status_code == 404
    set_res = client.patch(item_url, json={"target_location": "main.tex:L3"})
    assert set_res.json()["item"]["autofix"]["allowed"] is True
    af_res = client.post("/api/reviews/unparsed.md/auto-fix", json={"provider": "claude"})
    assert af_res.status_code == 200 and af_res.json()["count"] == 1
    assert af_res.json()["blocked"] == []
    assert (
        client.post(
            "/api/reviews/unparsed.md/auto-fix", json={"item_id": "NOPE", "provider": "claude"}
        ).status_code
        == 404
    )

    exp_res = client.post("/api/reviews/export-rebuttal", json={"review_files": None})
    assert exp_res.status_code == 200
    assert "Point-by-Point" in exp_res.json()["markdown"]
