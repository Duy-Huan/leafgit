"""Branch coverage for cli, mcp_server, model_pool, notebooklm_bridge, orca_pool, orchestra
and overleaf_wrapper: the paths that decline to do something (nothing to add, nothing found,
an empty answer), which a test that follows the happy path never takes."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from typer.testing import CliRunner

from leafgit import cli, mcp_server, model_pool
from leafgit.agent_sessions import current_agent_source
from leafgit.model_pool import LiveModelPool, _parse_cli_models_output
from leafgit.notebooklm_bridge import NotebookLMBridge, _extract_bib_urls
from leafgit.orchestra import PaperOrchestra
from leafgit.overleaf_wrapper import OverleafClient, referenced_pdfs
from leafgit.registry import ProjectRegistry

runner = CliRunner()


# --- model_pool ---


def test_model_list_that_is_not_a_list_or_holds_unusable_items() -> None:
    assert _parse_cli_models_output('{"models": 5}', "agy", "agy_cli") == []
    parsed = _parse_cli_models_output(
        json.dumps(["  ", 7, {"label": "no id"}, {"id": "antigravity-pro"}]), "agy", "agy_cli"
    )
    assert [m["id"] for m in parsed] == ["antigravity-pro"]


def _response(code: int, payload: Any = None, text: str = "") -> MagicMock:
    resp = MagicMock()
    resp.status_code = code
    resp.json.return_value = payload if payload is not None else {}
    resp.text = text
    return resp


def test_providers_fall_back_when_the_answer_is_an_error_or_empty(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setenv("ANTIGRAVITY_MODELS_URL", "https://agy.invalid/models")
    monkeypatch.delenv("ANTIGRAVITY_API_KEY", raising=False)  # no Authorization header
    monkeypatch.setattr(model_pool.Path, "home", lambda: tmp_path)
    pool = LiveModelPool()

    answers: list[MagicMock] = []
    monkeypatch.setattr(model_pool.httpx, "get", lambda *a, **kw: answers.pop(0))
    monkeypatch.setattr(model_pool.shutil, "which", lambda _c: "/usr/bin/agy")
    monkeypatch.setattr(
        model_pool.subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(a, 0, stdout="[]", stderr=""),
    )

    # An error status from every provider
    answers[:] = [_response(500), _response(500), _response(500)]
    assert pool._fetch_claude()[1] == "offline_default"
    assert pool._fetch_antigravity()[1] == "offline_default"
    assert pool._fetch_codex()[1] == "offline_default"
    # A good status with no usable model
    answers[:] = [_response(200, {"data": []}), _response(200, text=""), _response(200, {})]
    assert pool._fetch_claude()[1] == "offline_default"
    assert pool._fetch_antigravity()[1] == "offline_default"  # the CLI knows no model either
    assert pool._fetch_codex()[1] == "offline_default"


# --- notebooklm_bridge ---


def _paper(tmp_path: Path, bib: str) -> Path:
    repo = tmp_path / "paper"
    repo.mkdir()
    (repo / "refs.bib").write_text(bib, encoding="utf-8")
    return repo


def test_a_reference_seen_before_is_listed_once(tmp_path: Path) -> None:
    repo = _paper(
        tmp_path,
        "@article{a,\n  url={https://example.org/p},\n  note={https://example.org/p},\n"
        "  eprint={1706.03762},\n  note2={https://arxiv.org/abs/1706.03762},\n"
        "  doi={10.1/x},\n  eprint={1706.03762}, doi={10.1/x}\n}\n"
        "@article{b,\n  url={https://doi.org/10.1/x}\n}\n",
    )
    urls = _extract_bib_urls(repo)
    assert len(urls) == len(set(urls))
    assert "https://example.org/p" in urls and "https://doi.org/10.1/x" in urls


class _Proc:
    def __init__(self, rc: int = 0, out: str = "", err: str = "") -> None:
        self.returncode, self.stdout, self.stderr = rc, out, err


def test_notebooklm_bind_again_pull_unnumbered_source_and_delete_local_only(
    config_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _paper(tmp_path, "@article{a, title={A}}\n")
    bridge = NotebookLMBridge(repo)
    bridge.bind_notebook("nb-1", title="One")
    bridge.bind_notebook("nb-1")  # the same notebook again keeps what was recorded

    monkeypatch.setattr(shutil, "which", lambda _n: "/usr/bin/notebooklm")
    remote = [{"id": "", "title": "No id", "url": "https://example.org/a", "type": "url"}]

    def fake_run(cmd: list[str], **kwargs: Any) -> _Proc:
        if cmd[1:3] == ["source", "list"]:
            return _Proc(0, json.dumps(remote))
        return _Proc(0, "ok")

    monkeypatch.setattr(subprocess, "run", fake_run)
    pulled = bridge.sync_sources(direction="pull")["pulled"]
    assert [p["remote_id"] for p in pulled] == [""]

    # A source with no id on the web has nothing to delete there
    res = bridge.delete_source("https://example.org/a", delete_remote=True)
    assert res["remote_deleted"] is False and res["remote_error"] == ""


@pytest.mark.parametrize("answer", ["[1, 2]", json.dumps({"answer": "A", "citations": "none"})])
def test_notebooklm_answer_that_is_not_the_expected_shape(
    config_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    repo = _paper(tmp_path, "@article{a, title={A}}\n")
    bridge = NotebookLMBridge(repo)
    bridge.bind_notebook("nb-1")
    monkeypatch.setattr(shutil, "which", lambda _n: "/usr/bin/notebooklm")
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: _Proc(0, answer))
    result = bridge.query("What is it?", use_cache=False)
    assert result.answer


# --- orchestra ---


def test_an_improvement_outside_a_git_repository_has_no_checkpoint(tmp_path: Path) -> None:
    orch = PaperOrchestra(tmp_path)
    entry = orch.record_review(verdict="improvement", feedback="Better")
    assert entry["checkpoint_sha"] is None and entry["rolled_back"] is False


# --- overleaf_wrapper ---


def test_a_private_figure_is_not_sent_and_an_id_less_remote_file_is_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "repo"
    (root / "others").mkdir(parents=True)
    (root / "others" / "fig.pdf").write_bytes(b"%PDF")
    (root / "main.tex").write_text("\\includegraphics{others/fig.pdf}\n", encoding="utf-8")
    assert referenced_pdfs(root) == set()

    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        out = (
            json.dumps(
                [
                    {"id": "d1", "path": "main.tex", "type": "doc"},
                    {"id": "", "path": "orphan.tex", "type": "doc"},
                ]
            )
            if cmd[1] == "files"
            else "{}"
        )
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    pushed = OverleafClient().push("proj123", root, mirror=True)
    assert pushed == ["main.tex"]
    assert not [c for c in calls if c[1].startswith("delete")]


# --- mcp_server ---


def test_logging_a_session_with_no_commit_to_record(
    config_dir: Path, tmp_path: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    registry = ProjectRegistry(config_dir=config_dir)
    registry.add_project(name="paper", local_path=sample_git_repo, overleaf_id="ol")
    registry.add_project(name="plain", local_path=plain, overleaf_id="ol2")
    token = current_agent_source.set("claude")
    try:
        args = {
            "agent_name": "claude",
            "session_title": "t",
            "user_intent": "i",
            "agent_response_summary": "s",
        }
        # The caller names the commit
        given = mcp_server.log_agent_session(**args, project="paper", commit_sha="abc1234")
        assert given["commit_sha"] == "abc1234"
        # Not a Git repository
        assert mcp_server.log_agent_session(**args, project="plain")["commit_sha"] is None
        # A repository whose history says nothing
        monkeypatch.setattr(mcp_server.GitManager, "log", lambda self, limit=10: [])
        assert mcp_server.log_agent_session(**args, project="paper")["commit_sha"] is None
    finally:
        current_agent_source.reset(token)


@pytest.mark.asyncio
async def test_the_mcp_wrapper_leaves_other_scopes_and_empty_headers_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []

    async def inner(scope: dict[str, object], receive: object, send: object) -> None:
        seen.append(current_agent_source.get())

    monkeypatch.setattr(mcp_server.mcp, "sse_app", lambda mount_path="/": inner)
    wrapper = mcp_server.create_mcp_sse_app()
    await wrapper({"type": "lifespan"}, None, None)
    await wrapper(
        {"type": "http", "query_string": b"", "headers": [(b"x-agent-source", b"  ")]}, None, None
    )
    assert seen == ["sse", "sse"]


# --- cli ---


def test_cli_search_without_add_and_read_without_summary(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from leafgit import bib_manager

    client = MagicMock()
    client.search_and_fetch_bibtex.return_value = bib_manager.ScholarResult(
        title="T",
        bibtex="@misc{k, title={T}}",
        scholar_url="https://scholar.google.com/x",
        paper_url="",
    )
    monkeypatch.setattr(bib_manager, "ScholarBibClient", lambda **kw: client)
    res = runner.invoke(cli.app, ["bib", "search", "T"])
    assert res.exit_code == 0 and "Scholar URL" in res.output

    runner.invoke(cli.app, ["project", "add", "p", str(sample_git_repo), "--overleaf-id", "ol"])
    reader = MagicMock()
    reader.read_paper.return_value = {
        "title": "",
        "year": "2025",
        "citation_count": 0,
        "pdf_cached": False,
        "tldr": "",
        "abstract": "",
    }
    monkeypatch.setattr(bib_manager, "PaperReader", lambda _p: reader)
    res = runner.invoke(cli.app, ["bib", "read", "k"])
    assert res.exit_code == 0 and "TLDR" not in res.output and "Abstract" not in res.output


def test_cli_daemon_loop_cycle_with_no_report_and_monitor_without_events(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    from leafgit import sync_engine
    from leafgit.overleaf_wrapper import WorktreeParity

    runner.invoke(cli.app, ["project", "add", "p", str(sample_git_repo), "--overleaf-id", "ol"])
    daemon = MagicMock()
    daemon.run_once.return_value = None
    monkeypatch.setattr(sync_engine, "AutoSyncDaemon", lambda *a, **kw: daemon)
    monkeypatch.setattr(time, "sleep", MagicMock(side_effect=KeyboardInterrupt))
    assert runner.invoke(cli.app, ["daemon", "--interval", "5"]).exit_code != 0
    daemon.run_once.assert_called_once()

    fake_ol = MagicMock()
    fake_ol.check_parity.return_value = WorktreeParity(
        in_sync=True, matched=[], only_local=[], only_remote=[]
    )
    monkeypatch.setattr(cli, "OverleafClient", lambda: fake_ol)
    res = runner.invoke(cli.app, ["monitor"])
    assert res.exit_code == 0 and "Recent Sync Events" not in res.output


def test_cli_up_without_installed_skills_connect_without_warning_update_check_short(
    config_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from leafgit import remote, server, updates

    monkeypatch.setattr(server, "up", lambda port: 8765)
    monkeypatch.setattr(server, "SKILLS_INSTALLER", tmp_path / "missing-installer.sh")
    monkeypatch.setattr(server, "auth_token", lambda: "")
    res = runner.invoke(cli.app, ["up"])
    assert res.exit_code == 0 and "8765" in res.output

    monkeypatch.setattr(remote, "connect", lambda home, name: {"url": "http://127.0.0.1:9"})
    monkeypatch.setattr(remote, "status", lambda home, name: {"version": "1.12.0"})
    monkeypatch.setattr(remote, "version_warning", lambda version: "")
    res = runner.invoke(cli.app, ["connect", "nha", "--no-browser"])
    assert res.exit_code == 0 and "Warning" not in res.output

    monkeypatch.setattr(updates, "latest_release", lambda: ("1.12.0", "", ""))
    res = runner.invoke(cli.app, ["update", "--check", "--no-tex", "--no-plugins"])
    assert res.exit_code == 0 and "TeX Live" not in res.output


def test_a_failing_agy_cli_falls_back_to_the_offline_list(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Without relying on an `agy` installed on the machine that runs the tests."""
    monkeypatch.delenv("ANTIGRAVITY_API_KEY", raising=False)
    monkeypatch.setattr(model_pool.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(model_pool.httpx, "get", lambda *a, **kw: _response(500))
    monkeypatch.setattr(model_pool.shutil, "which", lambda _c: "/usr/bin/agy")
    monkeypatch.setattr(
        model_pool.subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(a, 1, stdout="", stderr="boom"),
    )
    assert LiveModelPool()._fetch_antigravity()[1] == "offline_default"
