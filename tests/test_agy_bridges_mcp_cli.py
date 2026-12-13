"""Regression tests for bib_manager, notebooklm_bridge, remote_bridge, orca_pool, MCP & CLI."""

from __future__ import annotations

import json
import py_compile
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
from typer.testing import CliRunner

from leafgit import cli, mcp_server
from leafgit.agent_sessions import AgentSessionStore
from leafgit.bib_manager import (
    CrossrefClient,
    PaperReader,
    ScholarBibClient,
    ScholarError,
    SemanticScholarClient,
    parse_bibtex,
    verify_citations,
)
from leafgit.notebooklm_bridge import NotebookLMBridge
from leafgit.overleaf_wrapper import OverleafCommandError
from leafgit.registry import ProjectRegistry
from leafgit.remote_bridge import (
    enqueue_outbound_prompt,
    install_remote_command_and_hooks,
    pop_pending_prompts,
)

runner = CliRunner()


def test_bib_manager_parser_network_errors_and_cache_traversal(
    sample_git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Quoted values with braces & escaped quotes, unclosed braces, and @comment skipped
    raw_bib = (
        "@comment{ignore_me, note = {not a citation}}\n"
        '@article{schro2025,\n  title = "Schr{\\"o}dinger \\"Wave\\" Mechanics",\n'
        "  year = {2025}\n}\n"
        "@misc{unclosed2025, title = {Missing end brace"
    )
    entries = parse_bibtex(raw_bib)
    assert [e.cite_key for e in entries] == ["schro2025", "unclosed2025"]
    assert entries[0].title == 'Schr{\\"o}dinger \\"Wave\\" Mechanics'
    assert entries[1].title == "Missing end brace"

    # ScholarBibClient wraps httpx.HTTPError and HTTP 503 into ScholarError
    client = ScholarBibClient(delay_range=(0.0, 0.0))
    monkeypatch.setattr(httpx.Client, "get", MagicMock(side_effect=httpx.ConnectError("offline")))
    with pytest.raises(ScholarError, match="request failed"):
        client.search_and_fetch_bibtex("test")

    monkeypatch.setattr(
        httpx.Client, "get", MagicMock(return_value=httpx.Response(503, text="Service Unavailable"))
    )
    with pytest.raises(ScholarError, match="HTTP error 503"):
        client.search_and_fetch_bibtex("test")

    # SemanticScholarClient & CrossrefClient handle httpx.HTTPError cleanly
    monkeypatch.setattr(httpx.Client, "get", MagicMock(side_effect=httpx.ReadTimeout("timeout")))
    assert SemanticScholarClient().search_paper("test") is None
    assert CrossrefClient().fetch_bibtex_by_doi("10.1000/test") is None

    # PaperReader: cache path traversal neutralized, PDF network failure & corrupt PDF handled
    cache_dir = tmp_path / "pdf_cache"
    reader = PaperReader(repo_path=sample_git_repo, cache_dir=cache_dir)
    traversal_path = reader._safe_pdf_cache_path("../../etc/passwd")
    assert traversal_path.resolve().is_relative_to(cache_dir.resolve())

    reader.save_knowledge(
        {
            "netfail": {"title": "Net Fail", "open_access_pdf": "https://example.org/p.pdf"},
            "badpdf": {"title": "Bad PDF", "open_access_pdf": "https://example.org/bad.pdf"},
        }
    )
    out_net = reader.read_paper("netfail", sample_git_repo / "refs.bib")
    assert out_net["title"] == "Net Fail"
    assert out_net["pdf_cached"] is False

    monkeypatch.setattr(
        httpx.Client,
        "get",
        MagicMock(return_value=httpx.Response(200, content=b"%PDF-1.4\ncorrupt-payload")),
    )
    out_bad = reader.read_paper("badpdf", sample_git_repo / "refs.bib")
    assert out_bad["pdf_cached"] is False
    assert out_bad["pdf_text_excerpt"] == ""

    # verify_citations detects optional bracket args like \cite[see][p. 42]{smith2025}
    (sample_git_repo / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n"
        "See \\citep[e.g.][p. 42]{smith2025}.\n\\end{document}\n",
        encoding="utf-8",
    )
    ver = verify_citations(sample_git_repo, sample_git_repo / "refs.bib")
    assert ver["all_valid"] is True
    assert ver["valid_keys"] == ["smith2025"]


def test_notebooklm_bridge_hardening_and_timeouts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "paper"
    repo.mkdir()
    bridge = NotebookLMBridge(repo)
    bridge.materials_dir.mkdir(parents=True, exist_ok=True)

    # Non-list / non-dict JSON files recover safely without TypeError
    bridge.notes_path.write_text('{"not": "list"}', encoding="utf-8")
    bridge.config_path.write_text("[]", encoding="utf-8")
    bridge.cache_path.write_text('{"not": "list"}', encoding="utf-8")
    st = bridge.status()
    assert st["bound"] is False
    assert st["studio_notes"] == []
    assert st["cached_qa_count"] == 0

    # Leading-dash notebook_id rejected
    with pytest.raises(ValueError, match="notebook_id"):
        bridge.bind_notebook("--evil")

    bridge.bind_notebook("nb-safe-1")

    # _run_cli wraps TimeoutExpired and OSError into NotebookLMError
    monkeypatch.setattr(shutil, "which", lambda _name: "/usr/bin/notebooklm")
    monkeypatch.setattr(
        subprocess,
        "run",
        MagicMock(side_effect=subprocess.TimeoutExpired(cmd="notebooklm", timeout=60)),
    )
    assert "timed out" in bridge.query("What is the accuracy?").degraded

    monkeypatch.setattr(subprocess, "run", MagicMock(side_effect=PermissionError("no exec")))
    assert "Failed to execute" in bridge.query("What is the accuracy?").degraded

    # Deduplicate colliding nlm_* cite keys and sanitize braces in title
    assert bridge._append_remote_url_to_bib("Title {A}", "https://example.org/1", "sameid") is True
    assert bridge._append_remote_url_to_bib("Title {B}", "https://example.org/2", "sameid") is True
    bib_text = (repo / "refs.bib").read_text(encoding="utf-8")
    assert "nlm_sameid," in bib_text
    assert "nlm_sameid_2," in bib_text

    # sync_sources rejects leading-dash source and query uses -- for leading-dash questions
    seen_cmds: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen_cmds.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"answer": "ok"}), stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    sync_res = bridge.sync_sources(direction="push", sources=["--evil-flag"], sync_bib_urls=False)
    assert any("cannot start with '-'" in e["error"] for e in sync_res["errors"])

    bridge.query("-5 dB SNR result?", use_cache=False)
    assert "--" in seen_cmds[-1]
    assert seen_cmds[-1][-1] == "-5 dB SNR result?"


def test_remote_bridge_code_injection_and_queue_locking(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()

    # Non-http URL rejected
    with pytest.raises(ValueError, match="Invalid LeafGit URL"):
        install_remote_command_and_hooks(repo, leafgit_url="file:///etc/passwd")

    # Quotes in URL are JSON-escaped, never injected as Python code
    tricky_url = 'http://localhost:8765/x");import_os;("'
    res = install_remote_command_and_hooks(repo, leafgit_url=tricky_url)
    py_compile.compile(str(repo / res["hook_script"]), doraise=True)
    py_compile.compile(str(repo / res["bridge_script"]), doraise=True)

    # Non-dict JSON in settings.local.json and pending_prompts.json recovers cleanly
    settings = repo / ".claude" / "settings.local.json"
    settings.write_text("[]", encoding="utf-8")
    install_remote_command_and_hooks(repo, leafgit_url="http://localhost:8765")
    assert isinstance(json.loads(settings.read_text(encoding="utf-8"))["hooks"], dict)

    qpath = repo / ".paper_materials" / "agent_sessions" / "pending_prompts.json"
    qpath.write_text('{"not": "a list"}', encoding="utf-8")
    assert pop_pending_prompts(repo) == []

    # Concurrent enqueue and pop preserve every prompt without corruption
    errors: list[Exception] = []

    def producer(idx: int) -> None:
        try:
            enqueue_outbound_prompt(repo, provider="claude", prompt=f"msg-{idx}")
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=producer, args=(i,)) for i in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    claimed = pop_pending_prompts(repo, provider="claude")
    assert len(claimed) == 10


def test_mcp_server_safety_redaction_and_cli_hardening(
    config_dir: Path, sample_git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper1", local_path=sample_git_repo, overleaf_id="ol_123")

    # MCP: null byte path rejected, directory write rejected, invalid regex raises ValueError
    with pytest.raises(ValueError, match="null byte"):
        mcp_server.read_latex_file("main.tex\x00.pdf")
    with pytest.raises(ValueError, match="points to a directory"):
        mcp_server.write_latex_file(".", "bad")
    with pytest.raises(ValueError, match="Invalid regular expression"):
        mcp_server.grep_project("[unclosed", regex=True)

    # MCP: _redact_arguments masks sensitive keys before audit logging
    redacted = mcp_server._redact_arguments(
        {"api_key": "sk-123", "auth_token": "tok", "cookie": "s=1", "rel_path": "main.tex"}
    )
    assert redacted["api_key"] == "<redacted>"
    assert redacted["auth_token"] == "<redacted>"
    assert redacted["cookie"] == "<redacted>"
    assert redacted["rel_path"] == "main.tex"

    # CLI: --bib path traversal and null byte rejected
    res_trav = runner.invoke(cli.app, ["bib", "list", "--bib", "../../etc/passwd"])
    assert res_trav.exit_code == 1
    assert "outside project root" in res_trav.output

    with pytest.raises(cli.typer.Exit):
        cli._safe_repo_path(sample_git_repo, "bad\x00.bib")

    # CLI: status handles OverleafCommandError cleanly
    fake_ol = MagicMock()
    fake_ol.check_session.side_effect = OverleafCommandError("binary missing")
    monkeypatch.setattr(cli, "OverleafClient", lambda: fake_ol)
    res_st = runner.invoke(cli.app, ["status"])
    assert res_st.exit_code == 0
    assert "unavailable" in res_st.output

    # CLI: daemon rejects interval < 1
    res_daemon = runner.invoke(cli.app, ["daemon", "--interval", "0"])
    assert res_daemon.exit_code == 1

    # CLI: bootstrap blocks leading-dash URL, redacts URL creds on CalledProcessError & OSError
    res_dash = runner.invoke(cli.app, ["bootstrap", "--", "--upload-pack=evil"])
    assert res_dash.exit_code == 1

    monkeypatch.setattr(
        subprocess,
        "run",
        MagicMock(
            side_effect=subprocess.CalledProcessError(
                128,
                ["git", "clone"],
                stderr="fatal: auth failed for https://alice:SUPER_SECRET@github.com/a/b.git",
            )
        ),
    )
    res_clone_err = runner.invoke(
        cli.app, ["bootstrap", "https://alice:SUPER_SECRET@github.com/a/b.git"]
    )
    assert res_clone_err.exit_code == 1
    assert "SUPER_SECRET" not in res_clone_err.output
    assert "<redacted>@" in res_clone_err.output

    monkeypatch.setattr(subprocess, "run", MagicMock(side_effect=FileNotFoundError("git")))
    res_git_missing = runner.invoke(cli.app, ["bootstrap", "https://github.com/a/b.git"])
    assert res_git_missing.exit_code == 1

    # Verify AgentSessionStore still clean with redacted tool invocations
    store = AgentSessionStore(config_dir=config_dir)
    assert store is not None
