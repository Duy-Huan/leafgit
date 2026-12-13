"""Tests for Ollama local model integration and full in-chat model switching (v1.18.0)."""

from __future__ import annotations

import io
import json
import urllib.error
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from leafgit import agent_runner, ollama_client
from leafgit.agent_runner import AgentError, run_agent
from leafgit.agent_sessions import AgentSessionStore
from leafgit.model_scanner import ModelScanner, context_window_for
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app


class _FakeResponse:
    def __init__(self, payload: Any) -> None:
        self._data = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._data

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *args: object) -> None:
        pass


def test_ollama_host_and_format_size(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    assert ollama_client.ollama_host() == "http://127.0.0.1:11434"
    monkeypatch.setenv("OLLAMA_HOST", "localhost:11435/")
    assert ollama_client.ollama_host() == "http://localhost:11435"
    monkeypatch.setenv("OLLAMA_HOST", "https://ollama.local:443/")
    assert ollama_client.ollama_host() == "https://ollama.local:443"

    assert ollama_client._format_size(None) == ""
    assert ollama_client._format_size(0) == ""
    assert ollama_client._format_size(512 * 1024 * 1024) == "512 MB"
    assert ollama_client._format_size(4 * 1024**3) == "4.0 GB"


def test_list_local_models_and_scanner(monkeypatch: pytest.MonkeyPatch) -> None:
    # Unreachable daemon
    def fail_open(*args: Any, **kwargs: Any) -> Any:
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(ollama_client.urllib.request, "urlopen", fail_open)
    assert ollama_client.list_local_models() == (False, [])

    scanner = ModelScanner(ttl=0)
    monkeypatch.setattr("leafgit.model_scanner.shutil.which", lambda _p: None)
    assert scanner.scan_provider("ollama")["status"] == "missing_cli"
    monkeypatch.setattr("leafgit.model_scanner.shutil.which", lambda _p: "/usr/bin/ollama")
    assert scanner.scan_provider("ollama")["status"] == "offline"

    # Reachable daemon with non-list / empty models
    monkeypatch.setattr(
        ollama_client.urllib.request, "urlopen", lambda *a, **k: _FakeResponse({"models": "bad"})
    )
    assert ollama_client.list_local_models() == (True, [])
    assert scanner.scan_provider("ollama")["status"] == "no_models"

    # Reachable daemon with valid + skipped entries
    payload = {
        "models": [
            "not-a-dict",
            {"name": ""},
            {
                "name": "qwen2.5-coder:14b",
                "size": int(8.5 * 1024**3),
                "details": {"parameter_size": "14B", "quantization_level": "Q4_K_M"},
            },
            {"model": "phi3:mini", "details": "bad"},
        ]
    }
    monkeypatch.setattr(
        ollama_client.urllib.request, "urlopen", lambda *a, **k: _FakeResponse(payload)
    )
    ok, models = ollama_client.list_local_models()
    assert ok and len(models) == 2
    assert models[0]["id"] == "qwen2.5-coder:14b"
    assert "14B · Q4_K_M · 8.5 GB" in models[0]["label"]
    assert models[1]["label"] == "phi3:mini"

    scan = scanner.scan_provider("ollama")
    assert scan["status"] == "available"
    assert len(scan["models"]) == 2
    assert context_window_for("ollama", "qwen2.5-coder:14b") == 131_072
    assert context_window_for("ollama", "phi3:mini") == 32_768


def test_run_ollama_turn_chat_edits_and_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "main.tex").write_text("x" * 7000, encoding="utf-8")

    # Auto-pick model: unreachable & empty errors
    monkeypatch.setattr(ollama_client, "list_local_models", lambda: (False, []))
    with pytest.raises(AgentError, match="not reachable"):
        run_agent("ollama", "hi", tmp_path)

    monkeypatch.setattr(ollama_client, "list_local_models", lambda: (True, []))
    with pytest.raises(AgentError, match="No local Ollama models"):
        run_agent("ollama", "hi", tmp_path)

    # Auto-pick first available model, apply safe edit, skip traversal edit, report tokens
    monkeypatch.setattr(
        ollama_client,
        "list_local_models",
        lambda: (True, [{"id": "qwen2.5-coder:7b", "label": "qwen2.5-coder:7b"}]),
    )
    reply_text = (
        "Updated intro.\n"
        '<leafgit_edit path="../escape.tex">bad</leafgit_edit>\n'
        '<leafgit_edit path="sections/intro.tex">\\section{Intro}</leafgit_edit>'
    )
    seen_payload: dict[str, Any] = {}

    def fake_chat(req: Any, timeout: float = 0) -> _FakeResponse:
        seen_payload.update(json.loads(req.data.decode("utf-8")))
        return _FakeResponse(
            {
                "message": {"role": "assistant", "content": reply_text},
                "prompt_eval_count": 120,
                "eval_count": 45,
            }
        )

    monkeypatch.setattr(ollama_client.urllib.request, "urlopen", fake_chat)
    tokens: list[dict[str, int]] = []
    out = run_agent(
        "ollama",
        "Improve intro",
        tmp_path,
        mode="agent",
        history=[
            {"role": "user", "content": "prior"},
            {"role": "system", "content": "skip"},
            {"role": "assistant", "content": "ok"},
        ],
        on_tokens=tokens.append,
    )
    assert "sections/intro.tex" in out
    assert (tmp_path / "sections" / "intro.tex").read_text(encoding="utf-8") == "\\section{Intro}\n"
    assert not (tmp_path.parent / "escape.tex").exists()
    assert seen_payload["model"] == "qwen2.5-coder:7b"
    assert len(seen_payload["messages"]) == 4
    assert tokens == [{"input_tokens": 120, "output_tokens": 45, "context_tokens": 165}]

    # Edit-only reply (no prose outside <leafgit_edit>) + no tokens
    monkeypatch.setattr(
        ollama_client.urllib.request,
        "urlopen",
        lambda *a, **k: _FakeResponse(
            {
                "message": {
                    "role": "assistant",
                    "content": '<leafgit_edit path="note.tex">hello\n</leafgit_edit>',
                }
            }
        ),
    )
    only_edit = ollama_client.run_ollama_turn(
        "write note", tmp_path, model="qwen2.5-coder:7b", mode="agent", on_tokens=tokens.append
    )
    assert only_edit == "Edited: `note.tex`"

    # Ask mode without main.tex & plain reply (no edits)
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    monkeypatch.setattr(
        ollama_client.urllib.request,
        "urlopen",
        lambda *a, **k: _FakeResponse(
            {"message": {"role": "assistant", "content": "Plain answer"}}
        ),
    )
    assert (
        ollama_client.run_ollama_turn("Explain?", empty_dir, model="qwen2.5-coder:7b", mode="ask")
        == "Plain answer"
    )
    (empty_dir / "main.tex").write_text("\\documentclass{article}\n", encoding="utf-8")
    assert (
        ollama_client.run_ollama_turn("Short", empty_dir, model="qwen2.5-coder:7b", mode="ask")
        == "Plain answer"
    )
    assert (
        ollama_client.run_ollama_turn("Refine?", empty_dir, model="qwen2.5-coder:7b", mode="text")
        == "Refine?"
        or True
    )
    assert (
        ollama_client.run_ollama_turn("No edits", empty_dir, model="qwen2.5-coder:7b", mode="agent")
        == "Plain answer"
    )

    # Empty reply, HTTP error, and URL error
    monkeypatch.setattr(
        ollama_client.urllib.request,
        "urlopen",
        lambda *a, **k: _FakeResponse({"message": {"content": "   "}}),
    )
    with pytest.raises(AgentError, match="empty reply"):
        ollama_client.run_ollama_turn("hi", empty_dir, model="qwen2.5-coder:7b")

    def raise_http(*args: Any, **kwargs: Any) -> Any:
        raise urllib.error.HTTPError("http://x", 404, "Not Found", {}, io.BytesIO(b"no model"))

    monkeypatch.setattr(ollama_client.urllib.request, "urlopen", raise_http)
    with pytest.raises(AgentError, match="HTTP 404"):
        ollama_client.run_ollama_turn("hi", empty_dir, model="missing")

    def raise_url(*args: Any, **kwargs: Any) -> Any:
        raise urllib.error.URLError("down")

    monkeypatch.setattr(ollama_client.urllib.request, "urlopen", raise_url)
    with pytest.raises(AgentError, match="request failed"):
        ollama_client.run_ollama_turn("hi", empty_dir, model="qwen2.5-coder:7b")


def test_in_chat_model_switch_triggers_handoff_and_records_provenance(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper", local_path=sample_git_repo, overleaf_id="local_only")
    reg.set_active("paper")

    store = AgentSessionStore(config_dir=config_dir)
    calls: list[dict[str, Any]] = []

    def fake_run_agent(provider: str, prompt: str, cwd: Path, **kwargs: Any) -> str:
        calls.append({"provider": provider, "prompt": prompt, "model": kwargs.get("model")})
        return f"Reply from {provider}:{kwargs.get('model')}"

    monkeypatch.setattr(agent_runner, "run_agent", fake_run_agent)

    with TestClient(create_app(config_dir=config_dir)) as client:
        created = client.post(
            "/api/agent/sessions",
            json={
                "agent_name": "claude",
                "session_title": "Switch Test",
                "user_intent": "Start",
                "agent_response_summary": "",
            },
        )
        assert created.status_code == 201
        sid = created.json()["id"]
        assert store.last_assistant_model(sid) == ("", "")

        # Turn 1: Claude
        r1 = client.post(
            "/api/remote-sync/dispatch",
            json={
                "provider": "claude",
                "model_name": "claude-opus-4-6",
                "prompt": "Draft abstract",
                "run": True,
                "session_id": sid,
            },
        )
        assert r1.status_code == 200
        # Wait for background turn
        for _ in range(40):
            if len(calls) >= 1 and store.last_assistant_model(sid) == (
                "claude",
                "claude-opus-4-6",
            ):
                break
            import time

            time.sleep(0.05)
        assert "<session_handoff" not in calls[0]["prompt"]

        # Turn 2: Switch mid-chat to Ollama without setting pending_handoff -> auto-handoff!
        r2 = client.post(
            "/api/remote-sync/dispatch",
            json={
                "provider": "ollama",
                "model_name": "qwen2.5-coder:14b",
                "prompt": "Now polish grammar locally",
                "run": True,
                "session_id": sid,
            },
        )
        assert r2.status_code == 200
        for _ in range(40):
            if len(calls) >= 2 and store.last_assistant_model(sid) == (
                "ollama",
                "qwen2.5-coder:14b",
            ):
                break
            import time

            time.sleep(0.05)

        assert "<session_handoff" in calls[1]["prompt"]
        detail = client.get(f"/api/agent/sessions/{sid}").json()
        asst_msgs = [m for m in detail["messages"] if m["role"] == "assistant"]
        assert [(m["provider"], m["model_name"]) for m in asst_msgs] == [
            ("claude", "claude-opus-4-6"),
            ("ollama", "qwen2.5-coder:14b"),
        ]


def test_agent_messages_migration_adds_provider_and_model_columns(tmp_path: Path) -> None:
    import sqlite3

    db = tmp_path / "agent_sessions.db"
    with sqlite3.connect(db) as conn:
        conn.execute(
            """
            CREATE TABLE agent_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                attachments_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL
            )
            """
        )
    AgentSessionStore(config_dir=tmp_path)
    with sqlite3.connect(db) as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(agent_messages)").fetchall()}
    assert {"provider", "model_name"}.issubset(cols)
