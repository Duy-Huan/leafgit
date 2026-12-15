"""Regression tests for QA hardening fixes (RC03, Q25-Q29, Stash & Switch submission safety)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from leafgit import __version__, mcp_server, scm, submissions
from leafgit.bib_manager import parse_bibtex
from leafgit.compiler import _tail_excerpt
from leafgit.git_ops import GitManager
from leafgit.registry import ProjectConfig, ProjectRegistry
from leafgit.web.app import create_app


def _init_repo(path: Path) -> ProjectConfig:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.email", "qa@leafgit.local"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.name", "QA"], cwd=path, check=True)
    (path / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n    indented target\n\\end{document}\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "main.tex"], cwd=path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=path, check=True)
    return ProjectConfig(name="qa-hard", local_path=str(path), overleaf_id="", main_tex="main.tex")


def test_tail_excerpt_line_boundaries() -> None:
    assert _tail_excerpt("short", limit=20) == "short"
    long_text = "alpha\n" + ("x" * 30) + "\nbeta\ngamma"
    ex = _tail_excerpt(long_text, limit=15)
    assert ex == "beta\ngamma"
    no_nl = "a" * 50
    assert _tail_excerpt(no_nl, limit=10) == "a" * 10


def test_raw_bibtex_preserved_verbatim() -> None:
    raw = "@article{key2026,\n  TITLE = {Exact   Spacing},\n  author = {Doe, Jane}\n}"
    entries = parse_bibtex(raw)
    assert len(entries) == 1
    assert entries[0].raw_bibtex == raw


def test_mcp_version_grep_column_and_list_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert mcp_server.mcp._mcp_server.version == __version__
    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("LEAFGIT_CONFIG_DIR", str(cfg_dir))
    proj = _init_repo(tmp_path / "paper")
    reg = ProjectRegistry(config_dir=cfg_dir)
    reg.add_project(proj.name, proj.local_path, proj.overleaf_id)
    reg.set_active(proj.name)

    res = mcp_server.grep_project("target")
    assert res["total_matches"] == 1
    m = res["matches"][0]
    assert m["text"] == "    indented target"
    assert m["text"][m["column"] - 1 :].startswith("target")

    revs = mcp_server.list_reviews()
    assert revs["project"] == proj.name
    assert revs["count"] == 0

    edits = mcp_server.list_selection_edits()
    assert edits["project"] == proj.name
    assert edits["count"] == 0


def test_stash_and_switch_preserves_submissions_yaml(tmp_path: Path) -> None:
    proj = _init_repo(tmp_path / "paper")
    gm = GitManager(proj.path)
    scm.new_branch(gm, "feature")
    scm.switch_branch(gm, "main")

    submissions.submit_paper(proj, venue="IEEE")
    submissions.log_decision(proj.path, decision="major_revision", note="Revise")
    (proj.path / "main.tex").write_text("dirty uncommitted edit\n", encoding="utf-8")

    scm.switch_branch(gm, "feature", stash=True)
    assert gm.current_branch() == "feature"
    st = submissions.load_state(proj.path)
    assert st.status == "revising"
    assert len(st.history) == 1


def test_rc03_backend_rejects_slash_command_to_pty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("LEAFGIT_CONFIG_DIR", str(cfg_dir))
    proj = _init_repo(tmp_path / "paper")
    reg = ProjectRegistry(config_dir=cfg_dir)
    reg.add_project(proj.name, proj.local_path, proj.overleaf_id)
    reg.set_active(proj.name)

    client = TestClient(create_app(config_dir=cfg_dir))
    sess = client.post(
        "/api/agent/sessions",
        json={
            "agent_name": "claude",
            "session_title": "RC03 Guard",
            "user_intent": "test",
            "agent_response_summary": "ok",
        },
    ).json()
    sid = sess["id"]
    r = client.post(
        f"/api/agent/sessions/{sid}/messages",
        json={"content": "  /unknown-cmd", "pty_session_id": "pty-1"},
    )
    assert r.status_code == 400
    assert "Slash commands" in r.json()["detail"]
