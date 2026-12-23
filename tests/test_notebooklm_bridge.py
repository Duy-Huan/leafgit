"""100%-coverage tests for LeafGit v1.1.0 NotebookLM (notebooklm-py) Grounded Research Bridge."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from leafgit.cli import app as cli_app
from leafgit.mcp_server import (
    MCP_TOOL_FUNCTIONS,
    _resolve_project,
    notebooklm_delete_source,
    notebooklm_query,
    notebooklm_research_prompt,
    notebooklm_status,
    notebooklm_sync_sources,
)
from leafgit.notebooklm_bridge import NotebookLMBridge, _extract_bib_urls
from leafgit.registry import ProjectRegistry
from leafgit.skills_manager import DEFAULT_SKILLS
from leafgit.web.app import create_app

runner = CliRunner()


def _init_paper_repo(tmp_path: Path, monkeypatch: Any) -> tuple[Path, Path]:
    cfg_dir = tmp_path / "cfg"
    repo_dir = tmp_path / "paper"
    repo_dir.mkdir(parents=True, exist_ok=True)
    (repo_dir / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}Hi\\end{document}\n", encoding="utf-8"
    )
    (repo_dir / "refs.bib").write_text(
        "@article{vaswani2017,\n"
        "  title={Attention Is All You Need},\n"
        "  eprint={1706.03762},\n"
        "  doi={10.48550/arXiv.1706.03762},\n"
        "  url={https://arxiv.org/abs/1706.03762}\n"
        "}\n"
        "@article{smith2024,\n"
        "  title={Grounded Writing},\n"
        "  eprint={2401.12345}\n"
        "}\n",
        encoding="utf-8",
    )
    mat_dir = repo_dir / ".paper_materials"
    mat_dir.mkdir(parents=True, exist_ok=True)
    (mat_dir / "01_idea.md").write_text("# Idea\nGrounded writing.\n", encoding="utf-8")
    (mat_dir / "notebooklm_notes.md").write_text("internal\n", encoding="utf-8")

    monkeypatch.setenv("LEAFGIT_CONFIG_DIR", str(cfg_dir))
    reg = ProjectRegistry(config_dir=cfg_dir)
    reg.add_project(name="icml2026", local_path=repo_dir, overleaf_id="ol_nlm")
    reg.set_active("icml2026")
    return cfg_dir, repo_dir


def test_notebooklm_bridge_full_lifecycle(tmp_path: Path, monkeypatch: Any) -> None:
    _, repo_dir = _init_paper_repo(tmp_path, monkeypatch)
    assert "Never create or choose a notebook" in DEFAULT_SKILLS["notebooklm_research"]

    urls = _extract_bib_urls(repo_dir)
    assert "https://arxiv.org/abs/1706.03762" in urls
    assert "https://doi.org/10.48550/arXiv.1706.03762" in urls

    bridge = NotebookLMBridge(repo_dir)

    # Corrupt config & cache recovery
    bridge.config_path.write_text("{corrupt", encoding="utf-8")
    bridge.cache_path.write_text("{corrupt", encoding="utf-8")
    monkeypatch.setattr(shutil, "which", lambda name: None)
    st0 = bridge.status()
    assert st0["bound"] is False
    assert st0["cli_installed"] is False

    # Validation errors before bind
    with pytest.raises(ValueError, match="notebook_id"):
        bridge.bind_notebook("   ")
    with pytest.raises(ValueError, match="No NotebookLM"):
        bridge.sync_sources()
    with pytest.raises(ValueError, match="Question cannot be empty"):
        bridge.query("   ")
    assert bridge.query("What is the baseline?").backend == "local-files"

    # Bind notebook 1-to-1
    st1 = bridge.bind_notebook("nb-icml-2026", title="ICML 2026 Refs")
    assert st1["bound"] is True
    assert st1["notebook_url"] == "https://notebooklm.google.com/notebook/nb-icml-2026"

    # Missing CLI error on query & sync
    assert "not found" in bridge.query("What is the transformer complexity?").degraded
    sync_err = bridge.sync_sources(sources=["https://example.com/p1.pdf"])
    assert len(sync_err["errors"]) >= 1

    # Mock installed notebooklm-py CLI
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/local/bin/notebooklm")
    calls: list[list[str]] = []

    class _FakeProc:
        def __init__(self, rc: int = 0, out: str = "", err: str = "") -> None:
            self.returncode = rc
            self.stdout = out
            self.stderr = err

    def fake_run(cmd: list[str], **kwargs: Any) -> _FakeProc:
        calls.append(cmd)
        if "source" in cmd:
            return _FakeProc(0, "added")
        if "plain-text" in cmd[-1]:
            return _FakeProc(0, "Transformers use O(n^2) attention [1] and [2].")
        if "fail-cmd" in cmd[-1]:
            return _FakeProc(1, "", "cookie expired")
        return _FakeProc(
            0,
            json.dumps(
                {
                    "answer": "Vaswani et al. introduced scaled dot-product attention.",
                    "citations": [{"source": "Vaswani2017.pdf"}, "Sec. 3.2"],
                }
            ),
        )

    monkeypatch.setattr(subprocess, "run", fake_run)

    # Sync bib URLs + materials (skips notebooklm_*.json automatically) + dedup on second call
    sync1 = bridge.sync_sources(
        sources=["https://example.com/extra.pdf"], sync_bib_urls=True, sync_materials=True
    )
    assert len(sync1["added"]) >= 3
    sync2 = bridge.sync_sources(
        sources=["https://example.com/extra.pdf"], sync_bib_urls=True, sync_materials=True
    )
    assert sync2["added"] == []
    assert len(sync2["skipped"]) >= 3

    # Live JSON query -> cached on second identical query (0 extra CLI calls!)
    q1 = bridge.query("Explain scaled dot-product attention")
    assert q1.cached is False
    assert "Vaswani" in q1.answer
    assert "Vaswani2017.pdf" in q1.citations

    calls_before = len(calls)
    q2 = bridge.query("  explain scaled dot-product   attention ")
    assert q2.cached is True
    assert len(calls) == calls_before
    # Asked again, the answer goes to the end of the history with a newer timestamp
    history = bridge._load_cache()
    assert [h.question for h in history].count("Explain scaled dot-product attention") == 1
    assert history[-1].question == "Explain scaled dot-product attention"
    assert q2.timestamp == history[-1].timestamp != q1.timestamp

    # Plain-text stdout fallback extracts [1], [2] citation markers
    q_plain = bridge.query("plain-text question", use_cache=False)
    assert q_plain.citations == ["[1]", "[2]"]

    # A CLI failure falls back to the repo's own files
    assert "cookie expired" in bridge.query("fail-cmd question", use_cache=False).degraded


def test_notebooklm_mcp_web_and_cli(tmp_path: Path, monkeypatch: Any) -> None:
    cfg_dir, _ = _init_paper_repo(tmp_path, monkeypatch)
    assert "notebooklm_query" in MCP_TOOL_FUNCTIONS
    assert "notebooklm_query" in notebooklm_research_prompt("ablation baseline")

    monkeypatch.setattr(shutil, "which", lambda name: "/usr/local/bin/notebooklm")

    class _OkProc:
        returncode = 0
        stdout = json.dumps({"answer": "Grounded answer from NotebookLM.", "citations": ["P1"]})
        stderr = ""

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _OkProc())

    # MCP tools
    NotebookLMBridge(Path(_resolve_project(None).path)).bind_notebook("nb-mcp-1", title="MCP NB")
    assert notebooklm_status()["notebook_id"] == "nb-mcp-1"
    assert len(notebooklm_sync_sources()["added"]) >= 2
    assert notebooklm_query("Summarize P1")["answer"] == "Grounded answer from NotebookLM."

    # Web REST API
    client = TestClient(create_app(config_dir=cfg_dir))
    assert client.get("/api/notebooklm/status").status_code == 200
    assert client.post("/api/notebooklm/bind", json={"notebook_id": ""}).status_code == 400
    with monkeypatch.context() as account:
        account.setattr(
            NotebookLMBridge, "list_notebooks", lambda self: [{"id": "nb-web-1", "title": "Web NB"}]
        )
        NotebookLMBridge(Path(_resolve_project(None).path)).set_lock(False)
        assert (
            client.post("/api/notebooklm/bind", json={"notebook_id": "nb-web-1"}).status_code == 200
        )
    assert (
        client.post("/api/notebooklm/sync-sources", json={"sync_bib_urls": True}).status_code == 200
    )
    assert client.post("/api/notebooklm/query", json={"question": ""}).status_code == 400
    q_resp = client.post("/api/notebooklm/query", json={"question": "What is the metric?"})
    assert q_resp.status_code == 200
    assert q_resp.json()["answer"] == "Grounded answer from NotebookLM."

    # Error path when sync-sources called on unbound project
    cfg2 = tmp_path / "cfg2"
    repo2 = tmp_path / "repo2"
    repo2.mkdir()
    reg2 = ProjectRegistry(config_dir=cfg2)
    reg2.add_project(name="unbound", local_path=repo2, overleaf_id="ol_2")
    reg2.set_active("unbound")
    client2 = TestClient(create_app(config_dir=cfg2))
    assert client2.post("/api/notebooklm/sync-sources", json={}).status_code == 400

    # CLI lgit nlm status / bind / sync / ask
    assert runner.invoke(cli_app, ["nlm", "bind", "nb-cli-1"]).exit_code == 1  # no terminal
    NotebookLMBridge(repo2).bind_notebook("nb-cli-1", title="CLI NB")
    assert runner.invoke(cli_app, ["nlm", "status"]).exit_code == 0
    assert runner.invoke(cli_app, ["nlm", "sync"]).exit_code == 0
    ask_res = runner.invoke(cli_app, ["nlm", "ask", "Key contribution?"])
    assert ask_res.exit_code == 0
    assert "Grounded answer" in ask_res.stdout


def test_notebooklm_studio_notes_and_rest_api(tmp_path: Path, monkeypatch: Any) -> None:
    cfg_dir, repo_dir = _init_paper_repo(tmp_path, monkeypatch)
    bridge = NotebookLMBridge(repo_dir)

    # Corrupt studio notes JSON recovery
    bridge.notes_path.write_text("{corrupt", encoding="utf-8")
    assert bridge.status()["studio_notes"] == []

    # Empty content validation
    with pytest.raises(ValueError, match="Note content cannot be empty"):
        bridge.save_note("Title", "   ")

    # Save & delete note directly via bridge
    saved = bridge.save_note(
        title="Baseline Matrix",
        content="| Model | Acc |\n|---|---|\n| Ours | 94.2% |",
        kind="briefing",
    )
    assert saved["id"]
    assert saved["title"] == "Baseline Matrix"
    assert len(bridge.status()["studio_notes"]) == 1
    assert bridge.delete_note("non-existent-id") is False
    assert bridge.delete_note(saved["id"]) is True
    assert bridge.status()["studio_notes"] == []

    # Web REST API: POST /api/notebooklm/notes & DELETE /api/notebooklm/notes/{note_id}
    client = TestClient(create_app(config_dir=cfg_dir))
    assert (
        client.post("/api/notebooklm/notes", json={"title": "Empty", "content": "  "}).status_code
        == 400
    )
    create_resp = client.post(
        "/api/notebooklm/notes",
        json={
            "title": "Reviewer FAQ",
            "content": "Grounded answer with [1] citation.",
            "kind": "note",
        },
    )
    assert create_resp.status_code == 200
    note_id = create_resp.json()["note"]["id"]
    assert len(client.get("/api/notebooklm/status").json()["studio_notes"]) == 1
    assert client.delete("/api/notebooklm/notes/missing-id").status_code == 404
    assert client.delete(f"/api/notebooklm/notes/{note_id}").status_code == 200
    assert client.get("/api/notebooklm/status").json()["studio_notes"] == []


def test_notebooklm_two_way_sync_and_delete(tmp_path: Path, monkeypatch: Any) -> None:
    cfg_dir, repo_dir = _init_paper_repo(tmp_path, monkeypatch)
    bridge = NotebookLMBridge(repo_dir)
    bridge.bind_notebook("nb-2way", title="2-Way Notebook")

    # Parser edge cases
    assert bridge._parse_remote_sources("") == []
    assert bridge._parse_remote_sources("{bad") == []
    assert bridge._parse_remote_sources('"not-a-list"') == []
    parsed = bridge._parse_remote_sources(
        json.dumps(
            {
                "sources": [
                    "not-a-dict",
                    {"id": "", "title": "", "url": ""},
                    {
                        "id": "src-web-1",
                        "title": "Remote Web Paper",
                        "url": "https://arxiv.org/abs/2501.00001",
                        "type": "url",
                    },
                ]
            }
        )
    )
    assert len(parsed) == 1
    assert parsed[0]["remote_id"] == "src-web-1"

    # Invalid direction raises ValueError
    with pytest.raises(ValueError, match="direction must be one of"):
        bridge.sync_sources(direction="invalid")

    # _append_remote_url_to_bib skips non-http and duplicates
    assert bridge._append_remote_url_to_bib("Local", "/tmp/a.pdf", "r1") is False
    assert (
        bridge._append_remote_url_to_bib("Dup", "https://arxiv.org/abs/1706.03762", "r2") is False
    )

    monkeypatch.setattr(shutil, "which", lambda name: "/usr/local/bin/notebooklm")

    remote_state: list[dict[str, str]] = [
        {
            "id": "src-web-1",
            "title": "Remote Web Paper",
            "url": "https://arxiv.org/abs/2501.00001",
            "type": "url",
        },
        {
            "id": "src-web-2",
            "title": "Uploaded Lecture.pdf",
            "url": "",
            "type": "pdf",
        },
    ]
    fail_delete = {"flag": False}

    class _FakeProc:
        def __init__(self, rc: int = 0, out: str = "", err: str = "") -> None:
            self.returncode = rc
            self.stdout = out
            self.stderr = err

    def fake_run(cmd: list[str], **kwargs: Any) -> _FakeProc:
        if cmd[1:3] == ["source", "list"]:
            return _FakeProc(0, json.dumps(remote_state))
        if cmd[1:3] == ["source", "add"]:
            return _FakeProc(0, "ok")
        if cmd[1:3] == ["source", "delete"]:
            if fail_delete["flag"]:
                return _FakeProc(1, "", "remote delete failed")
            return _FakeProc(0, "deleted")
        return _FakeProc(0, "{}")

    monkeypatch.setattr(subprocess, "run", fake_run)

    # 1. Full 2-way sync (pull remote -> local + pull_to_bib + push refs.bib -> remote)
    res1 = bridge.sync_sources(direction="both", pull_to_bib=True)
    assert len(res1["pulled"]) == 2
    assert "https://arxiv.org/abs/2501.00001" in res1["added_to_bib"]
    assert len(res1["added"]) >= 2
    assert (repo_dir / ".paper_materials" / "notebooklm_sources_index.md").is_file()
    assert "nlm_srcweb1" in (repo_dir / "refs.bib").read_text(encoding="utf-8")

    # 2. Second pull when src-web-2 was deleted on NotebookLM Web -> pruned locally!
    remote_state.pop(1)
    res2 = bridge.sync_sources(direction="pull")
    assert res2["pulled"] == []
    assert "Uploaded Lecture.pdf" in res2["removed_remote"]

    # 3. delete_source: missing -> ValueError, remote error captured, remote success via MCP & REST
    with pytest.raises(ValueError, match="not found"):
        bridge.delete_source("nonexistent")

    fail_delete["flag"] = True
    del_err = bridge.delete_source("src-web-1", delete_remote=True)
    assert del_err["remote_deleted"] is False
    assert "remote delete failed" in del_err["remote_error"]

    # Re-pull src-web-1 and delete via MCP tool (success)
    fail_delete["flag"] = False
    bridge.sync_sources(direction="pull")
    assert "notebooklm_delete_source" in MCP_TOOL_FUNCTIONS
    mcp_del = notebooklm_delete_source("src-web-1", delete_remote=True)
    assert mcp_del["remote_deleted"] is True

    # Re-pull src-web-1 and delete via Web REST API (200 & 404)
    bridge.sync_sources(direction="pull")
    client = TestClient(create_app(config_dir=cfg_dir))
    assert (
        client.delete("/api/notebooklm/sources", params={"source_key": "missing"}).status_code
        == 404
    )
    ok_del = client.delete(
        "/api/notebooklm/sources", params={"source_key": "src-web-1", "delete_remote": "true"}
    )
    assert ok_del.status_code == 200
    assert ok_del.json()["remote_deleted"] is True
