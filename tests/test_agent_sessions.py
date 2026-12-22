"""TDD tests for AgentSessionStore (SQLite + .paper_materials JSONL), MCP SSE, and WebSocket PTY."""

from __future__ import annotations

import json
import queue
import subprocess
import threading
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from leafgit import mcp_server
from leafgit.agent_sessions import (
    AgentSessionStore,
    current_agent_source,
)
from leafgit.registry import ProjectRegistry
from leafgit.web import app as web_app_module
from leafgit.web.pty_manager import ALLOWED_PTY_COMMANDS, PtyManager


def test_agent_session_store_sqlite_and_repo_jsonl_mirror(
    config_dir: Path, sample_git_repo: Path
) -> None:
    store = AgentSessionStore(config_dir=config_dir)

    # Record tool actions before logging session
    act1 = store.record_tool_action(
        project="paper1",
        agent_source="claude",
        tool_name="write_latex_file",
        arguments={"rel_path": "main.tex"},
        result_summary="Wrote 120 bytes",
        success=True,
        duration_ms=14,
    )
    act2 = store.record_tool_action(
        project="paper1",
        agent_source="agy",
        tool_name="compile_project",
        arguments={},
        result_summary="Compiled OK",
        success=True,
        duration_ms=800,
    )
    assert act1.id > 0
    assert act2.agent_source == "agy"

    # Log session for claude -> links act1 & mirrors to .paper_materials/agent_sessions/
    sess = store.log_session(
        project="paper1",
        agent_name="claude",
        session_title="Draft Methodology Section",
        user_intent="Write section 3 methodology with equations",
        agent_response_summary="Added Section 3 and verified pdflatex compile.",
        commit_sha="abc1234",
        remote_url="https://claude.ai/code/session_123",
        repo_path=sample_git_repo,
    )
    assert sess.id > 0
    assert sess.agent_name == "claude"
    assert sess.remote_url == "https://claude.ai/code/session_123"

    # Verify JSONL mirror inside .paper_materials/agent_sessions/
    mirror_file = sample_git_repo / ".paper_materials" / "agent_sessions" / "sessions.jsonl"
    assert mirror_file.exists()
    mirrored = json.loads(mirror_file.read_text(encoding="utf-8").splitlines()[-1])
    assert mirrored["session_title"] == "Draft Methodology Section"

    # Log a second session without commit for agy
    store.log_session(
        project="paper1",
        agent_name="agy",
        session_title="Review Related Work",
        user_intent="Check citations in related work",
        agent_response_summary="Verified 5 citations.",
    )

    # List & filter sessions
    all_sessions = store.list_sessions(project="paper1")
    assert len(all_sessions) == 2

    only_claude = store.list_sessions(project="paper1", agent_name="claude")
    assert len(only_claude) == 1
    assert only_claude[0].session_title == "Draft Methodology Section"

    with_commit = store.list_sessions(has_commit=True)
    assert len(with_commit) == 1
    assert with_commit[0].commit_sha == "abc1234"

    today_str = sess.created_at[:10]
    by_date = store.list_sessions(date=today_str)
    assert len(by_date) == 2

    # Session detail includes linked tool actions
    detail = store.get_session_detail(sess.id)
    assert detail is not None
    assert len(detail["actions"]) == 1
    assert detail["actions"][0]["tool_name"] == "write_latex_file"
    assert store.get_session_detail(999999) is None

    # List recent tool actions (all & filtered by agent_source)
    actions = store.list_actions(project="paper1", limit=10)
    assert len(actions) == 2
    assert len(store.list_actions(project="paper1", agent_source="claude")) == 1


@pytest.mark.asyncio
async def test_mcp_sse_asgi_wrapper_sets_agent_source(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[str] = []

    async def fake_inner(scope: dict[str, object], receive: object, send: object) -> None:
        captured.append(current_agent_source.get())

    monkeypatch.setattr(mcp_server.mcp, "sse_app", lambda mount_path="/mcp": fake_inner)
    wrapper = mcp_server.create_mcp_sse_app()

    await wrapper({"type": "http", "query_string": b"agent=claude", "headers": []}, None, None)
    await wrapper(
        {"type": "http", "query_string": b"", "headers": [(b"x-agent-source", b"agy")]},
        None,
        None,
    )
    await wrapper({"type": "http", "query_string": b"", "headers": []}, None, None)
    assert captured == ["claude", "agy", "sse"]


def test_mcp_log_agent_session_and_sse_agent_source_middleware(
    config_dir: Path, sample_git_repo: Path
) -> None:
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper1", local_path=sample_git_repo, overleaf_id="ol_123")

    token = current_agent_source.set("claude")
    try:
        res = mcp_server.log_agent_session(
            agent_name="claude",
            session_title="Polish Abstract",
            user_intent="Tighten abstract to 150 words",
            agent_response_summary="Condensed abstract and recompiled cleanly.",
            remote_url="https://claude.ai/code/abc",
        )
        assert res["agent_name"] == "claude"
        assert res["commit_sha"] is not None
    finally:
        current_agent_source.reset(token)

    # Verify SSE app creation & /mcp mount in FastAPI
    sse_app = mcp_server.create_mcp_sse_app()
    assert sse_app is not None


def test_agent_sessions_rest_and_commit_diff_api(config_dir: Path, sample_git_repo: Path) -> None:
    app = web_app_module.create_app(config_dir=config_dir)
    client = TestClient(app)

    client.post(
        "/api/projects",
        json={
            "name": "paper1",
            "local_path": str(sample_git_repo),
            "overleaf_id": "ol_123",
        },
    )

    # Create a commit to inspect via /api/git/commit/{sha}/diff
    (sample_git_repo / "main.tex").write_text("Updated by claude\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=sample_git_repo, check=True)
    subprocess.run(["git", "commit", "-m", "Claude edit"], cwd=sample_git_repo, check=True)
    sha = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=sample_git_repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()

    # Log session via REST API
    post_res = client.post(
        "/api/agent/sessions",
        json={
            "agent_name": "claude",
            "session_title": "Refine Intro",
            "user_intent": "Add motivation",
            "agent_response_summary": "Updated main.tex",
            "commit_sha": sha,
            "remote_url": "https://claude.ai/code/remote1",
        },
    )
    assert post_res.status_code == 201
    sid = post_res.json()["id"]

    # List & filter sessions
    list_res = client.get("/api/agent/sessions", params={"agent_name": "claude"})
    assert list_res.status_code == 200
    assert len(list_res.json()["sessions"]) == 1

    # Detail & 404
    det_res = client.get(f"/api/agent/sessions/{sid}")
    assert det_res.status_code == 200
    assert det_res.json()["session"]["session_title"] == "Refine Intro"
    assert client.get("/api/agent/sessions/99999").status_code == 404

    # Tool actions feed
    act_res = client.get("/api/agent/actions")
    assert act_res.status_code == 200
    assert "actions" in act_res.json()

    # Commit diff endpoint (valid & invalid sha)
    diff_res = client.get(f"/api/git/commit/{sha}/diff")
    assert diff_res.status_code == 200
    assert "Updated by claude" in diff_res.json()["diff"]
    assert diff_res.json()["files"] and diff_res.json()["files"][0]["added"] >= 1
    assert client.get("/api/git/commit/0000000bad/diff").status_code == 404

    # /api/mcp/tools includes SSE/HTTP config for claude & agy
    tools_body = client.get("/api/mcp/tools").json()
    assert "sse_claude" in tools_body["configs"]
    assert "sse_agy" in tools_body["configs"]


def _recv_text(ws: Any, timeout: float = 5.0) -> str:
    """Receive one WebSocket text frame with a bounded wait so tests never hang."""
    result: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=1)

    def _worker() -> None:
        try:
            result.put(("ok", ws.receive_text()))
        except BaseException as exc:
            result.put(("err", exc))

    threading.Thread(target=_worker, daemon=True).start()
    try:
        kind, payload = result.get(timeout=timeout)
    except queue.Empty as exc:
        raise TimeoutError(f"ws.receive_text() timed out after {timeout}s") from exc
    if kind == "err":
        raise payload
    return str(payload)


def test_websocket_pty_interactive_terminal_and_security(
    config_dir: Path, sample_git_repo: Path
) -> None:
    assert "claude" in ALLOWED_PTY_COMMANDS
    assert "agy" in ALLOWED_PTY_COMMANDS
    assert "sh" in ALLOWED_PTY_COMMANDS

    app = web_app_module.create_app(config_dir=config_dir)
    client = TestClient(app)
    client.post(
        "/api/projects",
        json={
            "name": "paper1",
            "local_path": str(sample_git_repo),
            "overleaf_id": "ol_123",
        },
    )

    # Disallowed command rejected
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/ws/pty?cmd=rm") as ws:
        _recv_text(ws)

    # Allowed `sh` command works: send resize + echo + exit
    with client.websocket_connect("/ws/pty?cmd=sh&session_id=test_sh&persist=false") as ws:
        ws.send_text(json.dumps({"type": "resize", "cols": 100, "rows": 30}))
        ws.send_text("echo LEAFGIT_PTY_OK\n")
        ws.send_text("exit\n")
        collected = ""
        for _ in range(20):
            try:
                chunk = _recv_text(ws)
                collected += chunk
                if "LEAFGIT_PTY_OK" in collected:
                    break
            except TimeoutError:
                raise
            except Exception:
                break
        assert "LEAFGIT_PTY_OK" in collected

    # Persistent PTY session stays alive on detach, can re-attach, and can be killed via REST
    with client.websocket_connect("/ws/pty?cmd=sh&session_id=persist_sh&persist=true") as ws:
        ws.send_text("sleep 0.12 && echo PERSIST_ALIVE\n")
        collected_p = ""
        for _ in range(10):
            collected_p += _recv_text(ws)
            if "PERSIST_ALIVE" in collected_p:
                break

    # Re-attach to existing live session
    with client.websocket_connect("/ws/pty?cmd=sh&session_id=persist_sh&persist=true") as ws:
        ws.send_text("echo REATTACHED\n")
        _recv_text(ws)

    list_pty = client.get("/api/pty/sessions")
    assert list_pty.status_code == 200
    assert any(s["session_id"] == "persist_sh" for s in list_pty.json()["sessions"])

    kill_res = client.delete("/api/pty/sessions/persist_sh")
    assert kill_res.status_code == 200
    assert client.delete("/api/pty/sessions/nonexistent").status_code == 404

    # Auth token enforced on /ws/pty when LEAFGIT_AUTH_TOKEN is set
    sec_app = web_app_module.create_app(config_dir=config_dir, auth_token="tok123")
    sec_client = TestClient(sec_app)
    with pytest.raises(WebSocketDisconnect), sec_client.websocket_connect("/ws/pty?cmd=sh") as ws:
        _recv_text(ws)

    # Direct PtyManager validation & read_chunk timeout/EOF
    mgr = PtyManager()
    with pytest.raises(ValueError, match="not allowed"):
        mgr.get_or_create("bad", "evil_cmd", sample_git_repo)
    sess = mgr.get_or_create("s1", "sh", sample_git_repo)
    assert mgr.get_or_create("s1", "sh", sample_git_repo) is sess
    # Drain any initial shell prompt, then verify zero-timeout poll returns None
    for _ in range(5):
        if sess.read_chunk(timeout=0.01) is None:
            break
    assert sess.read_chunk(timeout=0.0) is None
    sess.terminate()
    assert sess.read_chunk(timeout=0.01) == b""


def test_multimodal_chat_attachments_messages_and_remote_connect(
    config_dir: Path, sample_git_repo: Path
) -> None:
    app = web_app_module.create_app(config_dir=config_dir)
    client = TestClient(app)
    client.post(
        "/api/projects",
        json={
            "name": "paper1",
            "local_path": str(sample_git_repo),
            "overleaf_id": "ol_123",
        },
    )

    # Create a session
    sess = client.post(
        "/api/agent/sessions",
        json={
            "agent_name": "claude",
            "session_title": "Multimodal TikZ Chat",
            "user_intent": "Analyze architecture diagram",
            "agent_response_summary": "Ready to inspect attached diagram.",
        },
    ).json()
    sid = sess["id"]

    # Upload an image attachment & a CSV attachment
    img_res = client.post(
        "/api/agent/attachments",
        files={"file": ("diagram.png", b"\x89PNG\r\n\x1a\nfake", "image/png")},
    )
    assert img_res.status_code == 201
    img_meta = img_res.json()
    assert img_meta["is_image"] is True
    assert img_meta["rel_path"].startswith(".paper_materials/chat_attachments/")

    # Serve uploaded attachment & 404 for missing
    get_att = client.get(img_meta["url"])
    assert get_att.status_code == 200
    assert get_att.content == b"\x89PNG\r\n\x1a\nfake"
    assert client.get("/api/agent/attachments/does_not_exist.png").status_code == 404

    # Post multimodal message without PTY & with live PTY forwarding
    msg_res = client.post(
        f"/api/agent/sessions/{sid}/messages",
        json={
            "role": "user",
            "content": "Convert this diagram to TikZ",
            "attachments": [img_meta],
        },
    )
    assert msg_res.status_code == 201
    assert msg_res.json()["forwarded_to_pty"] is False

    # Forward message to a live persistent PTY session
    with client.websocket_connect("/ws/pty?cmd=sh&session_id=chat_pty&persist=true") as ws:
        fwd_res = client.post(
            f"/api/agent/sessions/{sid}/messages",
            json={
                "role": "user",
                "content": "echo FWD_OK",
                "attachments": [img_meta],
                "pty_session_id": "chat_pty",
            },
        )
        assert fwd_res.status_code == 201
        assert fwd_res.json()["forwarded_to_pty"] is True
        ws.receive_text()
    client.delete("/api/pty/sessions/chat_pty")

    # 404 on unknown session
    assert (
        client.post(
            "/api/agent/sessions/99999/messages",
            json={"role": "user", "content": "hi"},
        ).status_code
        == 404
    )

    # Connect Remote Web Session URL (Claude Web & Antigravity Web)
    rem_res = client.patch(
        f"/api/agent/sessions/{sid}/remote",
        json={"remote_url": "https://claude.ai/code/session_live_123"},
    )
    assert rem_res.status_code == 200
    assert rem_res.json()["remote_url"] == "https://claude.ai/code/session_live_123"
    assert (
        client.patch(
            "/api/agent/sessions/99999/remote",
            json={"remote_url": "https://antigravity.google/live"},
        ).status_code
        == 404
    )

    # Session detail includes messages + updated remote_url
    detail = client.get(f"/api/agent/sessions/{sid}").json()
    assert len(detail["messages"]) == 2
    assert detail["messages"][0]["attachments"][0]["is_image"] is True
    assert detail["session"]["remote_url"] == "https://claude.ai/code/session_live_123"

    # Full Model Pool API returns Claude, Antigravity, and Codex models
    assert "codex" in ALLOWED_PTY_COMMANDS
    models_res = client.get("/api/agent/models")
    assert models_res.status_code == 200
    providers = {m["provider"] for m in models_res.json()["models"]}
    assert providers == {"claude", "agy", "codex"}

    # Persist selected model_name on new session
    codex_sess = client.post(
        "/api/agent/sessions",
        json={
            "agent_name": "codex",
            "model_name": "gpt-5-codex",
            "session_title": "Codex TikZ Generator",
            "user_intent": "Generate TikZ diagram",
            "agent_response_summary": "Done.",
        },
    ).json()
    assert codex_sess["model_name"] == "gpt-5-codex"
    assert "sse_codex" in client.get("/api/mcp/tools").json()["configs"]
