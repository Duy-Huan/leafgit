"""Regressions for what the full CLI, MCP and web sweep of 1.8.0 found."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from leafgit import mcp_server
from leafgit.agent_sessions import AgentSessionStore, load_active_remotes, save_active_remote
from leafgit.auth_manager import AuthManager
from leafgit.bib_manager import (
    PaperReader,
    ScholarBibClient,
    ScholarRateLimitError,
    verify_citations,
)
from leafgit.cli import app as cli_app
from leafgit.git_ops import GitError, GitManager
from leafgit.materials import MaterialsManager
from leafgit.orchestra import PaperOrchestra
from leafgit.overleaf_wrapper import OverleafAuthError, OverleafClient
from leafgit.registry import ProjectRegistry
from leafgit.reviews_manager import ReviewsManager
from leafgit.skills_manager import _render_standalone_tikz
from leafgit.web.app import create_app

runner = CliRunner()


@pytest.fixture
def project(config_dir: Path, sample_git_repo: Path) -> Path:
    ProjectRegistry().add_project("p", sample_git_repo, "local_only")
    return sample_git_repo


@pytest.fixture
def client(project: Path, config_dir: Path) -> TestClient:
    return TestClient(create_app(config_dir), raise_server_exceptions=False)


def test_switching_project_over_mcp_is_audited_not_an_error(project: Path) -> None:
    res = mcp_server.invoke_mcp_tool("switch_project", {"name": "p"})
    assert res["active_project"] == "p"


@pytest.mark.parametrize("path", [".git/config", ".GIT/hooks/pre-commit", ".claude/settings.json"])
def test_agents_cannot_touch_git_or_agent_settings(project: Path, path: str) -> None:
    for call in (
        lambda: mcp_server.read_latex_file(path),
        lambda: mcp_server.write_latex_file(path, "x"),
    ):
        with pytest.raises(ValueError, match="inside .git"):
            call()


@pytest.mark.parametrize("query,regex", [("", False), ("x*", True)])
def test_replacing_the_empty_string_is_refused(
    client: TestClient, project: Path, query: str, regex: bool
) -> None:
    before = {p: p.read_bytes() for p in project.glob("*.tex")}
    res = client.post(
        "/api/search/replace", json={"query": query, "replacement": "y", "regex": regex}
    )
    assert res.status_code == 400
    assert before == {p: p.read_bytes() for p in project.glob("*.tex")}


def test_mistakes_are_4xx_not_500(client: TestClient, project: Path) -> None:
    assert client.post("/api/compile", json={"engine": "bad"}).status_code == 400
    assert client.post("/api/reviews/none.md/auto-fix", json={}).status_code == 404
    missing = {"name": "m", "local_path": str(project / "nowhere")}
    assert client.post("/api/projects", json=missing).status_code == 400
    assert client.post("/api/daemon/start", json={"interval_seconds": -5}).status_code == 422
    here = {"name": "local", "local_path": str(project)}
    assert client.post("/api/projects", json=here).json()["overleaf_id"] == "local_only"
    bad = {"provider": "claude", "url": "javascript:alert(1)"}
    assert client.post("/api/agent/remotes/publish", json=bad).status_code == 400


def test_only_web_addresses_become_remote_links(project: Path, config_dir: Path) -> None:
    with pytest.raises(ValueError, match="http"):
        save_active_remote(project, "claude", "javascript:alert(1)")
    with pytest.raises(ValueError, match="http"):
        mcp_server.bind_remote_session(remote_url="file:///etc/passwd")
    save_active_remote(project, "claude", "https://claude.ai/code/x")
    shared = project / ".paper_materials/agent_sessions/active_remotes.json"
    shared.write_text('{"agy": {"url": "javascript:x"}, "n": 1}', encoding="utf-8")
    assert load_active_remotes(project) == {}
    shared.write_text("[]", encoding="utf-8")
    assert load_active_remotes(project) == {}
    store = AgentSessionStore()
    saved = store.log_session("p", "claude", "t", "i", "s")
    assert store.update_remote_url(saved.id, "") is not None
    with pytest.raises(ValueError, match="inside the paper"):
        store.update_pins(saved.id, ["../../etc/passwd"])
    from leafgit.agent_sessions import _synced_url

    assert _synced_url("javascript:x") is None


def test_figures_reviews_and_citations(project: Path) -> None:
    with pytest.raises(ValueError, match="inside the paper"):
        PaperOrchestra(project).register_figure("../../x", "c")
    assert ReviewsManager(project).save_review("round2", "x")["name"] == "round2.md"
    report = verify_citations(project, project / "nope.bib")
    assert report["bib_missing"] and not report["all_valid"]


def test_vietnamese_tikz_gets_the_font_encoding() -> None:
    assert "[T5]{fontenc}" in _render_standalone_tikz("\\node{Tiếng};")
    assert "[T5]" not in _render_standalone_tikz("\\node{A};")


def test_wrong_input_gets_a_clear_message(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(GitError, match="No such branch"):
        GitManager(project).merge_branch("nope")
    with pytest.raises(ValueError, match="Use one of"):
        MaterialsManager(project).list_materials("nope")

    def rejected(self: object, cookie: str) -> None:
        raise OverleafAuthError("signed out")

    monkeypatch.setattr(OverleafClient, "login_cookie", rejected)
    with pytest.raises(OverleafAuthError, match="rejected this cookie"):
        AuthManager().save_overleaf_auth("bad")


def test_cli_mistakes(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert runner.invoke(cli_app, ["compile", "-e", "bad"]).exit_code == 1
    res = runner.invoke(cli_app, ["remote", "publish", "claude", "javascript:x", "-p", "p"])
    assert res.exit_code == 1 and "http" in res.output
    assert runner.invoke(cli_app, ["up", "--port", "0"]).exit_code == 2
    res = runner.invoke(cli_app, ["project", "add", "x", str(project / "nowhere")])
    assert res.exit_code == 1 and "No such folder" in res.output
    assert runner.invoke(cli_app, ["project", "add", "y", str(project)]).exit_code == 0
    monkeypatch.setattr(
        PaperReader, "read_paper", lambda *a, **k: {"error": "'k' is not in refs.bib."}
    )
    res = runner.invoke(cli_app, ["bib", "read", "k"])
    assert res.exit_code == 1 and "not in refs.bib" in res.output


def test_scholar_verification_page_is_not_reported_as_no_match() -> None:
    page = httpx.Response(200, text="<html><title>Verifying...</title></html>")
    client = httpx.Client(transport=httpx.MockTransport(lambda request: page))
    with pytest.raises(ScholarRateLimitError):
        ScholarBibClient()._get_checked(client, "https://scholar.google.com/scholar?q=x")
