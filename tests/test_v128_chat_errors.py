"""v1.28: chat turns that fail still answer, agy JSON replies, Ollama context and hosts."""

from __future__ import annotations

import io
import json
import threading
import time
import urllib.error
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from leafgit import agent_runner, agent_stream, ollama_client, platforms, worktree_merge
from leafgit.agent_runner import AgentError, run_agent
from leafgit.agent_stream import StreamParser, StreamResult, load_ai_settings, save_ai_settings
from leafgit.registry import ProjectRegistry
from leafgit.scoped_edit import ScopedEditStore
from leafgit.web.app import create_app
from leafgit.worktree_manager import create_worktree
from leafgit.worktree_registry import WorktreeRegistry

GIB = 1024**3


def test_agy_envelope() -> None:
    envelope = agent_stream._agy_envelope
    assert envelope("plain text") == ("plain text", "")
    assert envelope("[1]") == ("[1]", "")
    assert envelope('{"other": 1}') == ('{"other": 1}', "")
    assert envelope('{"response": "\\u003cinsert\\u003ex"}') == ("<insert>x", "")
    assert envelope('{"response": "", "error": "boom"}') == ("", "boom")
    reply, error = envelope('{"response": "", "denied_actions": [{}]}')
    assert not reply and "tool permission" in error


@pytest.mark.parametrize(
    ("payload", "reply", "error"),
    [
        ({"response": "<replacement>x</replacement>"}, "<replacement>x</replacement>", ""),
        ({"response": "", "error": "model overloaded"}, "", "model overloaded"),
    ],
)
def test_agy_text_turn_unwraps_the_json(
    tmp_path: Path, payload: dict[str, str], reply: str, error: str
) -> None:
    result = agent_stream.run_streaming_process(
        ["printf", "%s", json.dumps(payload)],
        tmp_path,
        env={"PATH": "/usr/bin:/bin"},
        provider="agy",
        mode="text",
    )
    assert result.reply == reply
    assert error in result.stderr


@pytest.mark.parametrize(
    ("obj", "expected"),
    [
        ({"type": "result", "subtype": "error_max_turns"}, "error_max_turns"),
        ({"type": "result", "is_error": True, "errors": ["a", "b"]}, "a; b"),
        ({"type": "result", "is_error": True}, "unknown error"),
    ],
)
def test_claude_failure_without_text_has_a_reason(obj: dict[str, Any], expected: str) -> None:
    parser = StreamParser("claude")
    parser.feed_line(json.dumps(obj))
    assert parser.errors == [expected]


def test_context_setting_is_clamped(tmp_path: Path) -> None:
    for given, kept in ((0, 0), (10, 1024), (8192, 8192), (10**9, 1_048_576), (-5, 0)):
        assert save_ai_settings(tmp_path, ollama_num_ctx=given)["ollama_num_ctx"] == kept
    assert load_ai_settings(tmp_path)["ollama_num_ctx"] == 0


def _empty(argv: list[str], *_a: Any, **_kw: Any) -> StreamResult:
    return StreamResult(returncode=0, stdout="", stderr="")


def test_claude_is_not_rerun_and_text_turns_get_no_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def stream(argv: list[str], *_a: Any, **_kw: Any) -> StreamResult:
        calls.append(argv)
        return _empty(argv)

    monkeypatch.setattr(agent_runner, "_run_stream", stream)
    with pytest.raises(AgentError, match="empty reply"):
        run_agent("claude", "hi", tmp_path, session_uid="0" * 32)
    assert len(calls) == 1

    monkeypatch.setattr(
        agent_runner,
        "_run_stream",
        lambda *_a, **_kw: StreamResult(returncode=0, stdout="", stderr="", thinking="hmm"),
    )
    with pytest.raises(AgentError, match="empty reply"):
        run_agent("claude", "hi", tmp_path, mode="text")


def test_ollama_turns_without_settings_use_the_saved_ones(
    tmp_path: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_ai_settings(config_dir, ollama_url="http://10.1.1.1:11434", ollama_num_ctx=4096)
    seen: dict[str, Any] = {}

    def turn(*_a: Any, **kwargs: Any) -> str:
        seen.update(kwargs)
        return "ok"

    monkeypatch.setattr(ollama_client, "run_ollama_turn", turn)
    assert run_agent("ollama", "hi", tmp_path) == "ok"
    assert (seen["configured_url"], seen["num_ctx"]) == ("http://10.1.1.1:11434", 4096)


class _Stream(io.BytesIO):
    def __init__(self, *lines: dict[str, Any]) -> None:
        super().__init__("".join(json.dumps(x) + "\n" for x in lines).encode())


def test_ollama_sends_num_ctx_to_the_host_that_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[tuple[str, dict[str, Any]]] = []
    other = "http://host.containers.internal:11434"

    def post(base: str, payload: dict[str, Any], *, timeout: float) -> Any:
        sent.append((base, payload))
        if base != other:
            raise urllib.error.URLError("refused")
        return _Stream({"message": {"content": "hi"}, "done": True})

    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    monkeypatch.setattr(ollama_client, "_post_chat", post)
    monkeypatch.setattr(ollama_client, "probe_hosts", lambda **_kw: {"active_host": other})
    reply = ollama_client.run_ollama_turn("q", tmp_path, model="m", mode="ask", num_ctx=8192)
    assert reply == "hi"
    assert [base for base, _ in sent] == [ollama_client.DEFAULT_OLLAMA_HOST, other]
    assert sent[-1][1]["options"] == {"num_ctx": 8192}

    monkeypatch.setattr(ollama_client, "probe_hosts", lambda **_kw: {"active_host": ""})
    other = "nowhere"
    with pytest.raises(AgentError, match="request failed"):
        ollama_client.run_ollama_turn("q", tmp_path, model="m", mode="ask")


def test_ollama_http_error_is_not_retried_elsewhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def post(base: str, payload: dict[str, Any], *, timeout: float) -> Any:
        raise urllib.error.HTTPError(base, 500, "no", None, io.BytesIO(b"no memory"))  # type: ignore[arg-type]

    monkeypatch.setattr(ollama_client, "_post_chat", post)
    with pytest.raises(AgentError, match="no memory"):
        ollama_client.run_ollama_turn("q", tmp_path, model="m", mode="ask")


def test_reasoning_is_never_an_edit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    draft = '<leafgit_edit path="draft.tex">x</leafgit_edit>'
    monkeypatch.setattr(
        ollama_client,
        "_post_chat",
        lambda *_a, **_kw: _Stream({"message": {"thinking": draft}, "done": True}),
    )
    assert ollama_client.run_ollama_turn("q", tmp_path, model="m") == draft
    assert not (tmp_path / "draft.tex").exists()
    with pytest.raises(AgentError, match="empty reply"):
        ollama_client.run_ollama_turn("q", tmp_path, model="m", mode="text")


def test_memory_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platforms, "is_macos", lambda: False)
    meminfo = tmp_path / "meminfo"
    monkeypatch.setattr(platforms, "MEMINFO", meminfo)
    assert platforms.memory_bytes() == (None, None)
    meminfo.write_text("MemTotal: 2 kB\nMemAvailable: 1 kB\n", encoding="utf-8")
    assert platforms.memory_bytes() == (2048, 1024)
    meminfo.write_text("Other: 2 kB\n", encoding="utf-8")
    assert platforms.memory_bytes() == (None, None)
    monkeypatch.setattr(platforms, "is_macos", lambda: True)
    monkeypatch.setattr(platforms, "_printed", lambda _argv: "1024\n")
    assert platforms.memory_bytes() == (1024, None)
    monkeypatch.setattr(platforms, "_printed", lambda _argv: "")
    assert platforms.memory_bytes() == (None, None)


def test_printed() -> None:
    assert platforms._printed(["echo", "x"]) == "x\n"
    assert platforms._printed(["false"]) == ""
    assert platforms._printed(["/no/such/program"]) == ""


def test_gpu_memory_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platforms, "DRM", tmp_path)
    monkeypatch.setattr(platforms, "_printed", lambda _argv: "8192, 4096\nbad line\n")
    assert platforms.gpu_memory_bytes() == (8 * GIB, 4 * GIB)
    monkeypatch.setattr(platforms, "_printed", lambda _argv: "")
    assert platforms.gpu_memory_bytes() == (None, None)
    for name, files in (("card0", {}), ("card1", {"total": "100", "used": "40"})):
        device = tmp_path / name / "device"
        device.mkdir(parents=True)
        for key, value in files.items():
            (device / f"mem_info_vram_{key}").write_text(value, encoding="utf-8")
    assert platforms.gpu_memory_bytes() == (100, 60)


INFO = {
    "general.architecture": "q",
    "q.context_length": 32768,
    "q.block_count": 32,
    "q.embedding_length": 4096,
    "q.attention.head_count": 32,
}


def _fake_ollama(monkeypatch: pytest.MonkeyPatch, size: int, info: Any = INFO) -> None:
    def get(url: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        if url.endswith("/api/tags"):
            return {"models": ["junk", {"name": "m", "size": size}]}
        return {"model_info": info}

    monkeypatch.setattr(ollama_client, "_get_json", get)


def test_context_report(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    monkeypatch.setattr(platforms, "memory_bytes", lambda: (16 * GIB, 8 * GIB))
    monkeypatch.setattr(platforms, "gpu_memory_bytes", lambda: (8 * GIB, 7 * GIB))
    report = ollama_client.context_report
    _fake_ollama(monkeypatch, 4 * GIB)

    fits = report(model="m", num_ctx=2048)
    assert fits["warnings"] == [] and fits["max_ctx"] == 32768
    assert fits["estimated_bytes"] > 4 * GIB

    spills = report(model="m", num_ctx=32768)
    assert "slower" in spills["warnings"][0]

    huge = report(model="m", num_ctx=200_000)
    text = " ".join(huge["warnings"])
    assert "at most 32768" in text and "freeze" in text

    monkeypatch.setattr(platforms, "gpu_memory_bytes", lambda: (None, None))
    cpu = " ".join(report(model="m", num_ctx=12000)["warnings"])
    assert "may run on CPU" in cpu and "free now" in cpu

    _fake_ollama(monkeypatch, 0, None)
    assert "unknown" in report(model="m", num_ctx=4096)["warnings"][-1]
    assert report()["estimated_bytes"] is None
    _fake_ollama(monkeypatch, GIB, {})
    assert report(model="m")["max_ctx"] is None

    away = report(configured_url="http://10.2.2.2:11434", model="m", num_ctx=4096)
    assert away["ram_total"] is None and "another machine" in away["warnings"][0]


def test_get_json(monkeypatch: pytest.MonkeyPatch) -> None:
    answers = iter([_Stream({"a": 1}), io.BytesIO(b"[1]")])
    monkeypatch.setattr(ollama_client.urllib.request, "urlopen", lambda *_a, **_kw: next(answers))
    assert ollama_client._get_json("http://x", {"model": "m"}) == {"a": 1}
    assert ollama_client._get_json("http://x") == {}

    def refused(*_a: Any, **_kw: Any) -> Any:
        raise urllib.error.URLError("refused")

    monkeypatch.setattr(ollama_client.urllib.request, "urlopen", refused)
    assert ollama_client._get_json("http://x") == {}


def _web(config_dir: Path, repo: Path) -> TestClient:
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="p", local_path=repo, overleaf_id="local_only")
    reg.set_active("p")
    return TestClient(create_app(config_dir=config_dir))


def _wait(check: Any) -> Any:
    for _ in range(200):
        if found := check():
            return found
        time.sleep(0.02)
    raise AssertionError("timed out")


def test_context_route(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []
    monkeypatch.setattr(
        ollama_client,
        "context_report",
        lambda **kw: seen.append(kw["configured_url"]) or {"warnings": []},
    )
    with _web(config_dir, sample_git_repo) as client:
        client.put("/api/settings/ai", json={"ollama_url": "http://a:1", "ollama_num_ctx": 2048})
        assert client.get("/api/agent/ollama/context?model=m").json() == {"warnings": []}
        client.get("/api/agent/ollama/context?url=http://b:2")
    assert seen == ["http://a:1", "http://b:2"]


@pytest.mark.parametrize("provider", ["claude", "ollama"])
def test_any_chat_failure_still_answers(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    from leafgit import agent_context

    def broken(*_a: Any, **_kw: Any) -> Any:
        raise RuntimeError("worktree exploded")

    monkeypatch.setattr(agent_context, "ensure_chat_worktree", broken)
    with _web(config_dir, sample_git_repo) as client:
        sid = client.post(
            "/api/agent/sessions",
            json={
                "agent_name": provider,
                "session_title": "t",
                "user_intent": "",
                "agent_response_summary": "",
            },
        ).json()["id"]
        client.post(
            "/api/remote-sync/dispatch",
            json={"provider": provider, "prompt": "hi", "run": True, "session_id": sid},
        )
        messages = _wait(lambda: client.get(f"/api/agent/sessions/{sid}").json()["messages"])
    assert "worktree exploded" in messages[-1]["content"]


def test_inline_edit_follows_the_worktree_and_the_model(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rec = create_worktree(sample_git_repo, "edit-wt")
    WorktreeRegistry(sample_git_repo).set_active(rec.worktree_id)
    wt = sample_git_repo / rec.rel_path
    (wt / "main.tex").write_text("one\ntwo\nthree\n", encoding="utf-8")
    seen: dict[str, Any] = {}
    done = threading.Event()

    def agent(provider: str, prompt: str, cwd: Path, **kwargs: Any) -> str:
        seen.update(kwargs, cwd=cwd)
        done.set()
        return "<replacement>TWO</replacement>"

    monkeypatch.setattr(agent_runner, "run_agent", agent)
    body = {
        "file_path": "main.tex",
        "start_line": 2,
        "end_line": 2,
        "instruction": "shout",
        "provider": "agy",
        "model": "gemini-x",
        "run_agent": True,
    }
    with _web(config_dir, sample_git_repo) as client:
        task = client.post("/api/ide/scoped-edit/request", json=body).json()["task"]
        assert done.wait(5)
        url = f"/api/ide/scoped-edit/{task['edit_id']}"
        _wait(lambda: client.get(url).json()["task"]["status"] == "ready")
        assert client.post(f"{url}/accept", json={"recompile": False}).status_code == 200
    assert seen["cwd"] == wt and seen["model"] == "gemini-x"
    assert (wt / "main.tex").read_text(encoding="utf-8") == "one\nTWO\nthree\n"


def test_inline_edit_failures_are_reported(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def agent(*_a: Any, **_kw: Any) -> str:
        raise RuntimeError("surprise")

    monkeypatch.setattr(agent_runner, "run_agent", agent)
    body = {
        "file_path": "main.tex",
        "start_line": 1,
        "end_line": 1,
        "instruction": "x",
        "run_agent": True,
    }
    with _web(config_dir, sample_git_repo) as client:
        task = client.post("/api/ide/scoped-edit/request", json=body).json()["task"]
        url = f"/api/ide/scoped-edit/{task['edit_id']}"
        failed = _wait(lambda: client.get(url).json()["task"]["error"])
    assert failed == "surprise"


def test_workspace_must_stay_in_the_repo(sample_git_repo: Path) -> None:
    store = ScopedEditStore(sample_git_repo)
    with pytest.raises(ValueError, match="Workspace escapes"):
        store.create_task("p", "main.tex", 1, 1, "x", workspace="..")


def test_workspace_without_git_or_with_a_lost_worktree(config_dir: Path, tmp_path: Path) -> None:
    paper = tmp_path / "plain"
    paper.mkdir()
    (paper / "main.tex").write_text("\\section{A}\n", encoding="utf-8")
    with _web(config_dir, paper) as client:
        assert client.get("/api/latex/outline").status_code == 200
        assert client.get("/api/bib").json()["branch"] == ""


def test_resolve_route_reports_the_agent_and_wants_a_merged_file(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from leafgit.web import worktree_routes

    def agent(*_a: Any, **_kw: Any) -> Any:
        raise AgentError("claude is signed out")

    monkeypatch.setattr(worktree_routes, "ai_resolve_conflicts", agent)
    with _web(config_dir, sample_git_repo) as client:
        res = client.post("/api/worktrees/x/resolve-conflicts", json={"provider": "claude"})
    assert res.status_code == 502 and "signed out" in res.json()["detail"]

    monkeypatch.setattr(
        worktree_merge, "resolve_workspace_path", lambda *_a: (sample_git_repo, False, None)
    )
    monkeypatch.setattr(
        worktree_merge,
        "_unmerged_conflicts",
        lambda _p: [{"path": "main.tex", "base": "", "ours": "a", "theirs": "b"}],
    )
    monkeypatch.setattr(worktree_merge, "run_agent", lambda *_a, **_kw: "Sure, I will help.")
    with pytest.raises(worktree_merge.WorktreeError, match="did not return a merged file"):
        worktree_merge.ai_resolve_conflicts(sample_git_repo, "x")


def test_explicit_ollama_settings_are_not_replaced(
    tmp_path: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_ai_settings(config_dir, ollama_url="http://saved:1", ollama_num_ctx=1024)
    seen: dict[str, Any] = {}
    monkeypatch.setattr(ollama_client, "run_ollama_turn", lambda *_a, **kw: seen.update(kw) or "ok")
    run_agent("ollama", "hi", tmp_path, ollama_url="http://mine:2")
    assert (seen["configured_url"], seen["num_ctx"]) == ("http://mine:2", 0)


def test_context_ring_uses_the_chosen_ollama_context(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def agent(*_a: Any, on_tokens: Any, **_kw: Any) -> str:
        on_tokens({"context_tokens": 1024})
        return "done"

    monkeypatch.setattr(agent_runner, "run_agent", agent)
    with _web(config_dir, sample_git_repo) as client:
        client.put("/api/settings/ai", json={"ollama_num_ctx": 4096})
        sid = client.post(
            "/api/agent/sessions",
            json={
                "agent_name": "ollama",
                "session_title": "t",
                "user_intent": "",
                "agent_response_summary": "",
            },
        ).json()["id"]
        client.post(
            "/api/remote-sync/dispatch",
            json={"provider": "ollama", "prompt": "hi", "run": True, "session_id": sid},
        )
        _wait(lambda: client.get(f"/api/agent/sessions/{sid}").json()["messages"])
        ring = client.get(f"/api/agent/context/{sid}").json()
    assert ring["max_tokens"] == 4096 and ring["percent"] == 25.0
