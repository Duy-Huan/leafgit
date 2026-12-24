"""How full a chat's context is: during a turn, after `/compact`, and from the CLI Terminal."""

from __future__ import annotations

import json
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from leafgit.agent_stream import StreamParser
from leafgit.agent_usage import claude_statusline_settings
from leafgit.context_meter import ContextMeter, codex_tokens, context_dir
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app
from tests.test_v17_phase2 import fake_cli  # noqa: F401

UID = "0" * 31 + "1"
THREAD = "01a2b3c4-thread"


def parse(provider: str, *lines: dict[str, Any]) -> tuple[StreamParser, list[dict[str, int]]]:
    seen: list[dict[str, int]] = []
    parser = StreamParser(provider, on_tokens=seen.append)
    for line in lines:
        parser.feed_line(json.dumps(line))
    return parser, seen


def call(tokens: int, written: int = 0, parent: str | None = None) -> dict[str, Any]:
    usage = {"input_tokens": 2, "cache_read_input_tokens": tokens - 2 - written}
    message = {
        "model": "claude-x",
        "usage": {**usage, "cache_creation_input_tokens": written, "output_tokens": 1},
    }
    event = {"type": "message_start", "message": message}
    return {"type": "stream_event", "event": event, "parent_tool_use_id": parent}


def result(models: Any, tokens: int = 90_000) -> dict[str, Any]:
    usage = {"input_tokens": tokens}
    return {"type": "result", "result": "", "usage": usage, "modelUsage": models}


def test_every_call_of_claude_counts_and_the_sum_does_not() -> None:
    models = {
        "claude-small": {"contextWindow": 200_000},
        "claude-x[1m]": {"contextWindow": 1_000_000},
        "broken": 3,
    }
    subagent = call(70_000, parent="toolu_1")
    said = {"type": "assistant", "parent_tool_use_id": "toolu_1", "message": subagent["event"]}
    _, seen = parse("claude", call(26_000, 16_000), call(40_000), subagent, said, result(models))
    assert [t["context_tokens"] for t in seen] == [26_000, 40_000, 40_000]
    assert "max_tokens" not in seen[0] and seen[-1]["max_tokens"] == 1_000_000
    # a model of another name, and a CLI that reports no window
    named = {"a": {"canonicalModel": "claude-x", "contextWindow": 5}, "b": {}}
    assert parse("claude", call(10), result(named))[1][-1]["max_tokens"] == 5
    assert "max_tokens" not in parse("claude", call(10), result({"a": {}, "b": {}}))[1][-1]
    assert parse("claude", result(None, 0))[1] == []
    parser, _ = parse("claude")
    assert [e.kind for e in parser.feed_line('{"type": "news"}')] == ["heartbeat"]


def boundary(**meta: int) -> dict[str, Any]:
    return {"type": "system", "subtype": "compact_boundary", "compact_metadata": meta}


def test_compacting_is_told_in_words_and_tokens() -> None:
    parser, seen = parse("claude", boundary(pre_tokens=25_772, post_tokens=9_852), result({}, 0))
    assert parser.final_reply() == "Context compacted: 25,772 → about 9,852 tokens."
    assert seen[0] == {"context_tokens": 9_852, "estimated": 1}
    assert parse("claude", boundary())[0].final_reply() == "Context compacted."
    failed = {"type": "system", "subtype": "status", "compact_result": "failed"}
    why = {**failed, "compact_error": "Not enough messages to compact."}
    assert parse("claude", why)[0].final_reply().endswith("Not enough messages to compact.")
    assert "no reason" in parse("claude", failed)[0].final_reply()


def rollout(home: Path, *infos: Any) -> None:
    folder = home / "sessions" / "2026" / "12" / "24"
    folder.mkdir(parents=True, exist_ok=True)
    lines = ["{}", *(json.dumps({"payload": {"type": "token_count", "info": i}}) for i in infos)]
    (folder / f"rollout-x-{THREAD}.jsonl").write_text("\n".join(lines), encoding="utf-8")


def info(tokens: int, window: Any = 272_000) -> dict[str, Any]:
    return {"last_token_usage": {"input_tokens": tokens}, "model_context_window": window}


def test_codex_is_read_from_its_own_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    assert codex_tokens("../x") is None and codex_tokens(THREAD) is None
    rollout(tmp_path, info(100), info(13_600), None, info(0))
    assert codex_tokens(THREAD) == {"context_tokens": 13_600, "max_tokens": 272_000}
    started = {"type": "thread.started", "thread_id": THREAD}
    done = {"type": "turn.completed", "usage": {"input_tokens": 999_999}}
    assert parse("codex", started, done)[1] == [{"context_tokens": 13_600, "max_tokens": 272_000}]
    rollout(tmp_path, info(50, None))
    assert codex_tokens(THREAD) == {"context_tokens": 50, "max_tokens": 0}
    rollout(tmp_path)
    assert codex_tokens(THREAD) is None

    meter = ContextMeter(tmp_path)
    meter.record(UID, "codex", "", {"context_tokens": 10, "max_tokens": 100})
    assert meter.read(UID, THREAD)["percent"] == 10.0  # nothing newer
    rollout(tmp_path, info(68_000))  # its terminal went on
    assert meter.read(UID, THREAD)["percent"] == 25.0


def test_the_window_is_learned_and_never_guessed_for_claude(tmp_path: Path) -> None:
    meter = ContextMeter(tmp_path)
    first = meter.record(UID, "claude", "opus", {"context_tokens": 40_000})
    assert (first["context_tokens"], first["percent"]) == (40_000, None)
    meter.record(UID, "claude", "opus", {"context_tokens": 40_000, "max_tokens": 1_000_000})
    assert (
        meter.record("not a chat", "claude", "opus", {"context_tokens": 500_000})["percent"] == 50
    )
    again = ContextMeter(tmp_path)  # a restart
    assert again.read(UID)["percent"] == 4.0
    assert again.read("../x")["percent"] is None
    assert meter.record(UID, "agy", "", {"context_tokens": 100_000})["percent"] == 10.0
    (context_dir(tmp_path) / f"{UID}.json").write_text("[]", encoding="utf-8")
    assert again.read(UID)["context_tokens"] is None


def test_the_status_line_of_the_terminal_reports_too(tmp_path: Path) -> None:
    command = json.loads(claude_statusline_settings(tmp_path))["statusLine"]["command"]
    meter, session = ContextMeter(tmp_path), str(uuid.UUID(UID))
    transcript = tmp_path / "t.jsonl"

    def feed(usage: Any, **more: Any) -> dict[str, Any]:
        window = {"context_window_size": 1_000_000, "current_usage": usage}
        data = {"session_id": session, "context_window": window, "transcript_path": str(transcript)}
        subprocess.run([command], input=json.dumps(data | more), text=True, check=True)
        return meter.read(UID)

    assert feed(None)["context_tokens"] is None  # just started, no transcript
    usage = {"input_tokens": 2, "cache_creation_input_tokens": 27_364}
    now = feed({**usage, "cache_read_input_tokens": 10_714})
    assert (now["context_tokens"], now["percent"], now["estimated"]) == (38_080, 3.8, False)
    said = '{"type":"assistant"}\n'
    transcript.write_text("{}\n" + said, encoding="utf-8")
    assert feed(None)["context_tokens"] == 38_080  # opened again: still what the chat had
    line = {"subtype": "compact_boundary", "compactMetadata": {"postTokens": 9_852}}
    text = said + json.dumps(line).replace(": ", ":") + "\n{}\n"
    transcript.write_text(text, encoding="utf-8")
    now = feed(None)
    assert (now["context_tokens"], now["estimated"]) == (9_852, True)
    assert feed(usage, session_id="../../x")["context_tokens"] == 9_852
    assert feed(usage, context_window=3)["context_tokens"] == 9_852


# ---- the chat ---------------------------------------------------------------


@pytest.fixture
def web(
    config_dir: Path, sample_git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Any:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    registry = ProjectRegistry(config_dir=config_dir)
    registry.add_project(name="paper", local_path=sample_git_repo, overleaf_id="local_only")
    registry.set_active("paper")
    with TestClient(create_app(config_dir=config_dir)) as client:
        yield client


def ask(web: TestClient, chat: int, prompt: str, provider: str = "claude") -> str:
    before = len(web.get(f"/api/agent/sessions/{chat}").json()["messages"])
    body = {"provider": provider, "prompt": prompt, "run": True, "session_id": chat}
    assert web.post("/api/remote-sync/dispatch", json=body).status_code == 200
    for _ in range(400):
        messages = web.get(f"/api/agent/sessions/{chat}").json()["messages"]
        if len(messages) > before:
            return str(messages[-1]["content"])
        time.sleep(0.02)
    raise AssertionError("no reply")


def test_compact_runs_in_the_chat(
    web: TestClient,
    tmp_path: Path,
    fake_cli: Any,  # noqa: F811
    sample_git_repo: Path,
) -> None:
    lines = [call(26_000), boundary(pre_tokens=26_000, post_tokens=900), result({}, 0)]
    script = "\n".join(json.dumps(line) for line in lines)
    fake_cli("claude", f"import sys\nsys.stdin.readline()\nprint({script!r})")
    fake_cli("codex", "print('ok from codex')")
    made = {"agent_name": "claude", "session_title": "t", "user_intent": ""}
    chat = web.post("/api/agent/sessions", json={**made, "agent_response_summary": ""}).json()
    assert "Nothing to compact yet" in ask(web, chat["id"], "/compact")
    saved = tmp_path / "claude" / "projects" / "p" / f"{uuid.UUID(chat['session_uid'])}.jsonl"
    saved.parent.mkdir(parents=True)
    saved.write_text("{}", encoding="utf-8")
    assert "26,000 → about 900" in ask(web, chat["id"], "/compact keep the plan")
    ring = web.get(f"/api/agent/context/{chat['id']}").json()
    assert ring["context_tokens"] == 900 and ring["estimated"] is True
    # it is no turn of work: no worktree was made for it
    assert not list((sample_git_repo / ".leafgit" / "worktrees").glob("chat-*"))
    events = [
        e for e in web.get("/api/events").json()["events"] if e["event_type"] == "agent_context"
    ]
    assert events[-1]["payload"]["session_id"] == chat["id"]
    # after another agent, Claude has not seen the last turns: the handover must not get lost
    assert "ok from codex" in ask(web, chat["id"], "go on", "codex")
    assert "since codex did" in ask(web, chat["id"], "/compact")
