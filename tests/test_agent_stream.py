"""Tests for live streaming CLI runner, parsers, idle-timeout, Stop, and real-server gate."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from leafgit import agent_runner, agent_stream
from leafgit.agent_runner import AgentError, run_agent
from leafgit.agent_stream import (
    DEFAULT_IDLE_TIMEOUT,
    DEFAULT_MAX_WALL,
    AgentEvent,
    RunRegistry,
    StreamParser,
    extract_tokens,
    load_ai_settings,
    run_streaming_process,
    save_ai_settings,
)
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app


def _make_script(tmp_path: Path, name: str, body: str) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    script = bin_dir / name
    script.write_text(f"#!{sys.executable}\n{body}\n", encoding="utf-8")
    script.chmod(0o755)
    return script


def test_ai_settings_load_save_and_edge_cases(tmp_path: Path) -> None:
    cfg = tmp_path / "cfg"
    assert load_ai_settings(cfg) == {
        "idle_timeout_seconds": DEFAULT_IDLE_TIMEOUT,
        "max_wall_seconds": DEFAULT_MAX_WALL,
        "ollama_url": "",
    }

    saved = save_ai_settings(
        cfg, idle_timeout_seconds=900, max_wall_seconds=7200, ollama_url="  http://10.0.0.5:11434  "
    )
    assert saved == {
        "idle_timeout_seconds": 900,
        "max_wall_seconds": 7200,
        "ollama_url": "http://10.0.0.5:11434",
    }
    assert load_ai_settings(cfg) == saved

    # Partial update preserves other fields and clamps out-of-range values
    clamped = save_ai_settings(cfg, idle_timeout_seconds=1, max_wall_seconds=999_999)
    assert clamped["idle_timeout_seconds"] == agent_stream.MIN_IDLE_TIMEOUT
    assert clamped["max_wall_seconds"] == agent_stream.MAX_MAX_WALL
    assert clamped["ollama_url"] == "http://10.0.0.5:11434"
    only_url = save_ai_settings(cfg, ollama_url="http://127.0.0.1:11434")
    assert only_url["ollama_url"] == "http://127.0.0.1:11434"

    # Non-int, non-dict, and corrupt JSON fall back safely
    path = agent_stream.ai_settings_path(cfg)
    path.write_text("{bad json", encoding="utf-8")
    assert load_ai_settings(cfg)["idle_timeout_seconds"] == DEFAULT_IDLE_TIMEOUT
    path.write_text("[]", encoding="utf-8")
    assert load_ai_settings(cfg)["max_wall_seconds"] == DEFAULT_MAX_WALL
    path.write_text(json.dumps({"idle_timeout_seconds": "nope"}), encoding="utf-8")
    assert load_ai_settings(cfg)["idle_timeout_seconds"] == DEFAULT_IDLE_TIMEOUT


def test_event_and_tokens_helpers() -> None:
    ev = AgentEvent(kind="thinking", text="step 1", ts=12.5, meta={"a": 1})
    assert ev.to_dict() == {"kind": "thinking", "text": "step 1", "ts": 12.5, "meta": {"a": 1}}
    assert extract_tokens(None) is None
    assert extract_tokens({"input_tokens": 0, "output_tokens": 0}) is None
    assert extract_tokens({"prompt_tokens": 10, "completion_tokens": 5}) == {
        "input_tokens": 10,
        "cache_read_tokens": 0,
        "output_tokens": 5,
        "context_tokens": 10,
    }


def test_stream_parser_all_providers() -> None:
    # Claude: stream_event (message_start, content_block_start, thinking_delta, text_delta),
    # rate_limit_event, assistant dedup, user tool_result, result, unknown event, non-dict, blank
    seen: list[AgentEvent] = []
    usage_seen: list[list[dict[str, Any]]] = []
    tok_seen: list[dict[str, int]] = []
    cp = StreamParser(
        "claude", on_event=seen.append, on_usage=usage_seen.append, on_tokens=tok_seen.append
    )
    assert cp.feed_line("   ") == []
    assert cp.feed_line("not json")[0].kind == "heartbeat"
    assert cp.feed_line("[1, 2]")[0].kind == "heartbeat"
    for obj in [
        {"type": "stream_event", "event": "bad"},
        {
            "type": "stream_event",
            "event": {"type": "message_start", "message": {"usage": {"input_tokens": 100}}},
        },
        {"type": "stream_event", "event": {"type": "message_start", "message": "x"}},
        {
            "type": "stream_event",
            "event": {
                "type": "content_block_start",
                "content_block": {"type": "tool_use", "id": "t1", "name": "Read"},
            },
        },
        {
            "type": "stream_event",
            "event": {
                "type": "content_block_start",
                "content_block": {"type": "tool_use", "name": "Glob"},
            },
        },
        {
            "type": "stream_event",
            "event": {"type": "content_block_start", "content_block": {"type": "text"}},
        },
        {"type": "stream_event", "event": {"type": "content_block_delta", "delta": "bad"}},
        {
            "type": "stream_event",
            "event": {
                "type": "content_block_delta",
                "delta": {"type": "thinking_delta", "thinking": "Checking "},
            },
        },
        {
            "type": "stream_event",
            "event": {
                "type": "content_block_delta",
                "delta": {"type": "thinking_delta", "thinking": ""},
            },
        },
        {
            "type": "stream_event",
            "event": {
                "type": "content_block_delta",
                "delta": {"type": "text_delta", "text": "Hello"},
            },
        },
        {
            "type": "stream_event",
            "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": ""}},
        },
        {
            "type": "stream_event",
            "event": {"type": "content_block_delta", "delta": {"type": "other"}},
        },
        {"type": "stream_event", "event": {"type": "ping"}},
        {
            "type": "rate_limit_event",
            "rate_limit_info": {"unifiedWindows": {"five_hour": {"utilization": 0.4}}},
        },
        {"type": "rate_limit_event", "rate_limit_info": {}},
        {
            "type": "assistant",
            "message": {
                "content": [
                    "skip",
                    {"type": "thinking", "thinking": "dup ignored"},
                    {"type": "text", "text": "Hello"},
                    {"type": "tool_use", "id": "t1", "name": "Read"},
                    {"type": "tool_use", "id": "t2", "name": "Edit"},
                    {"type": "tool_use", "name": "Write"},
                    {"type": "other"},
                ]
            },
        },
        {"type": "assistant", "message": "bad"},
        {"type": "assistant", "message": {"content": "bad"}},
        {
            "type": "user",
            "message": {
                "content": [
                    {"type": "tool_result", "tool_use_id": "t1", "is_error": False},
                    {"type": "tool_result", "tool_use_id": "t2", "is_error": True},
                    {"type": "text"},
                ]
            },
        },
        {"type": "user", "message": "bad"},
        {
            "type": "result",
            "is_error": True,
            "result": "You've hit your weekly limit",
        },
        {
            "type": "result",
            "result": "Final answer",
            "usage": {"input_tokens": 200, "output_tokens": 50},
        },
        {"type": "result", "result": 123},
        {"type": "system"},
    ]:
        cp.feed_line(json.dumps(obj))
    assert cp.final_thinking() == "Checking"
    assert cp.final_reply() == "Final answer"
    assert any(e.kind == "tool_use" and e.text == "Read" for e in seen)
    assert any(e.kind == "tool_use" and e.text == "Edit" for e in seen)
    assert any(e.kind == "tool_result" and e.text == "error" for e in seen)
    assert usage_seen and tok_seen[-1]["input_tokens"] == 200

    # Claude assistant thinking/text without prior deltas
    cp2 = StreamParser("claude")
    cp2.feed_line(
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {"type": "thinking", "thinking": "Deep thought"},
                        {"type": "thinking", "thinking": ""},
                        {"type": "text", "text": "Answer text"},
                        {"type": "text", "text": "   "},
                    ]
                },
            }
        )
    )
    assert cp2.final_thinking() == "Deep thought"
    assert cp2.final_reply() == "Answer text"

    # Claude text_delta only (no result, no assistant)
    cp3 = StreamParser("claude")
    cp3.feed_line(
        json.dumps(
            {
                "type": "stream_event",
                "event": {
                    "type": "content_block_delta",
                    "delta": {"type": "text_delta", "text": "streamed"},
                },
            }
        )
    )
    assert cp3.final_reply() == "streamed"

    # Codex: thread.started, reasoning delta + summary, agent_message, tools, usage, error
    convs: dict[str, str] = {}
    xp = StreamParser("codex", session_uid="u1", conversations=convs)
    for obj in [
        {"type": "thread.started", "thread_id": "th-99"},
        {"type": "item.updated", "item": "bad"},
        {"type": "item.updated", "item": {"id": "r1", "type": "reasoning", "text": "Step 1"}},
        {
            "type": "item.updated",
            "item": {"id": "r1", "type": "reasoning", "text": "Step 1 -> Step 2"},
        },
        {
            "type": "item.updated",
            "item": {"id": "r1", "type": "reasoning", "text": "Step 1 -> Step 2"},
        },
        {
            "type": "item.updated",
            "item": {"id": "r2", "type": "reasoning", "summary": ["Sum A", "Sum B"]},
        },
        {"type": "item.updated", "item": {"id": "r3", "type": "reasoning", "text": ""}},
        {
            "type": "item.started",
            "item": {"id": "c1", "type": "command_execution", "command": "pdflatex main.tex"},
        },
        {
            "type": "item.updated",
            "item": {"id": "c1", "type": "command_execution", "command": "pdflatex main.tex"},
        },
        {
            "type": "item.completed",
            "item": {
                "id": "c1",
                "type": "command_execution",
                "command": "pdflatex main.tex",
                "status": "ok",
            },
        },
        {"type": "item.updated", "item": {"id": "m1", "type": "agent_message", "text": "Hi "}},
        {
            "type": "item.completed",
            "item": {"id": "m1", "type": "agent_message", "text": "Hi there"},
        },
        {"type": "item.completed", "item": {"id": "m2", "type": "agent_message", "text": ""}},
        {"type": "item.started", "item": {"type": "other"}},
        {"type": "turn.completed", "usage": {"input_tokens": 50, "output_tokens": 10}},
        {"type": "turn.completed", "usage": {}},
        {"type": "error", "message": "oops"},
        {"type": "turn.failed", "error": {"message": ""}},
        {"type": "other"},
    ]:
        xp.feed_line(json.dumps(obj))
    assert convs["u1"] == "th-99"
    assert xp.final_thinking() == "Step 1 -> Step 2Sum A\nSum B"
    assert xp.final_reply() == "Hi there"
    assert xp.errors == ["oops"]

    # Agy: stream-json thinking, tool_use, tool_result, error, delta, response
    aconvs: dict[str, str] = {}
    ap = StreamParser("agy", session_uid="u2", conversations=aconvs)
    for obj in [
        {"type": "thinking", "thinking": "Agy thinks", "conversation_id": "ac-1"},
        {"type": "thinking", "thinking": ""},
        {"type": "tool_use", "name": "read_file"},
        {"type": "tool_result", "status": "ok"},
        {"type": "error", "message": "warn"},
        {"type": "error", "message": ""},
        {"type": "delta", "delta": "Part 1"},
        {"type": "delta", "delta": ""},
        {"type": "other", "thinking": "Extra thought"},
        {"type": "other", "thinking": ""},
        {
            "type": "result",
            "response": "Final agy",
            "usage": {"input_tokens": 10, "output_tokens": 2},
        },
    ]:
        ap.feed_line(json.dumps(obj))
    assert aconvs["u2"] == "ac-1"
    assert "Agy thinks" in ap.final_thinking() and "Extra thought" in ap.final_thinking()
    assert ap.final_reply() == "Final agy"

    # Agy response when no prior text_chunks
    ap2 = StreamParser("agy")
    ap2.feed_line(json.dumps({"response": "Direct agy"}))
    assert ap2.final_reply() == "Direct agy"
    ap3 = StreamParser("agy")
    ap3.feed_line(json.dumps({"response": ""}))
    assert ap3.final_reply() == ""

    # Gemini: thought, tool_use, tool_result, error, message delta vs full, response
    gconvs: dict[str, str] = {}
    gp = StreamParser("gemini", session_uid="u3", conversations=gconvs)
    for obj in [
        {"type": "init", "session_id": "gs-1"},
        {"type": "thought", "content": "Gem reasoning"},
        {"type": "thought", "content": ""},
        {"type": "tool_use", "tool_name": "grep"},
        {"type": "tool_result", "status": "ok"},
        {"type": "error", "message": "gerr"},
        {"type": "error", "message": ""},
        {"type": "message", "role": "assistant", "content": "chunk1", "delta": True},
        {"type": "message", "role": "assistant", "content": "full msg"},
        {"type": "message", "role": "assistant", "content": ""},
        {"type": "message", "role": "assistant", "content": "   "},
        {"type": "message", "role": "user", "content": "ignored"},
        {
            "type": "result",
            "response": "Gem final",
            "stats": {"input_tokens": 20, "output_tokens": 5},
        },
    ]:
        gp.feed_line(json.dumps(obj))
    assert gconvs["u3"] == "gs-1"
    assert gp.final_thinking() == "Gem reasoning"
    assert gp.final_reply() == "Gem final"

    gp2 = StreamParser("gemini")
    gp2.feed_line(json.dumps({"response": "Only response"}))
    assert gp2.final_reply() == "Only response"


def test_streaming_runner_exceeds_300s_with_activity_resets_idle_timer(tmp_path: Path) -> None:
    """A CLI emitting events over >300s (scaled via mock clock) must NOT time out."""
    script = _make_script(
        tmp_path,
        "claude",
        "import json, sys, time\n"
        "for i in range(6):\n"
        "    print(json.dumps({'type': 'stream_event', 'event': {'type': 'content_block_delta', "
        "'delta': {'type': 'thinking_delta', 'thinking': f'step-{i} '}}}), flush=True)\n"
        "    time.sleep(0.06)\n"
        "print(json.dumps({'type': 'result', "
        "'result': 'Finished after long reasoning'}), flush=True)\n",
    )
    # Mock clock: 1 real second == 1000 simulated seconds -> ~0.36s real == ~360s simulated!
    t0 = time.monotonic()
    sim_clock = lambda: (time.monotonic() - t0) * 1000.0  # noqa: E731

    events: list[AgentEvent] = []
    res = run_streaming_process(
        [str(script)],
        tmp_path,
        env=dict(os.environ),
        provider="claude",
        mode="agent",
        idle_timeout=250.0,  # would fail if idle timer wasn't reset by events
        max_wall=2000.0,
        on_event=events.append,
        clock=sim_clock,
    )
    assert res.returncode == 0
    assert not res.timed_out and not res.stopped
    assert res.reply == "Finished after long reasoning"
    assert "step-0" in res.thinking and "step-5" in res.thinking
    assert [e.text for e in events if e.kind == "thinking"] == [f"step-{i} " for i in range(6)]


def test_streaming_runner_idle_timeout_and_max_wall_preserve_partial(tmp_path: Path) -> None:
    # Silent after partial output -> idle timeout fires and preserves partial text
    silent = _make_script(
        tmp_path,
        "claude_silent",
        "import json, sys, time\n"
        "print(json.dumps({'type': 'stream_event', 'event': {'type': 'content_block_delta', "
        "'delta': {'type': 'text_delta', 'text': 'Partial before stall'}}}), flush=True)\n"
        "print('stderr info', file=sys.stderr, flush=True)\n"
        "time.sleep(10)\n",
    )
    res_idle = run_streaming_process(
        [str(silent)],
        tmp_path,
        env=dict(os.environ),
        provider="claude",
        mode="agent",
        idle_timeout=0.25,
        max_wall=10.0,
        stop_grace=0.1,
    )
    assert res_idle.timed_out and "idle" in res_idle.timeout_reason
    assert res_idle.reply == "Partial before stall"
    assert "stderr info" in res_idle.stderr

    # Chatty beyond max_wall -> max_wall fires even though events keep arriving
    chatty = _make_script(
        tmp_path,
        "claude_chatty",
        "import json, time\n"
        "for i in range(100):\n"
        "    print(json.dumps({'type': 'stream_event', 'event': {'type': 'content_block_delta', "
        "'delta': {'type': 'text_delta', 'text': f'c{i} '}}}), flush=True)\n"
        "    time.sleep(0.03)\n",
    )
    res_wall = run_streaming_process(
        [str(chatty)],
        tmp_path,
        env=dict(os.environ),
        provider="claude",
        mode="agent",
        idle_timeout=5.0,
        max_wall=0.2,
        stop_grace=0.1,
    )
    assert res_wall.timed_out and "max runtime" in res_wall.timeout_reason
    assert res_wall.reply.startswith("c0")


def test_run_registry_stop_kills_process_group_and_keeps_partial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Child ignores SIGTERM so escalation to SIGKILL is exercised too!
    script = _make_script(
        tmp_path,
        "claude",
        "import json, signal, subprocess, sys, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        "print(json.dumps({'type': 'stream_event', 'event': {'type': 'content_block_delta', "
        "'delta': {'type': 'text_delta', 'text': 'Halfway answer'}}}), flush=True)\n"
        "time.sleep(30)\n",
    )
    monkeypatch.setenv("PATH", str(script.parent))

    reg = RunRegistry()
    assert not reg.is_running(42)
    assert not reg.stop(42)

    active = reg.register(42, "run-1")
    assert reg.is_running(42)

    def _stop_soon() -> None:
        time.sleep(0.25)
        assert reg.stop(42, grace=0.1)

    stopper = threading.Thread(target=_stop_soon)
    stopper.start()
    reply = run_agent(
        "claude",
        "go",
        tmp_path,
        mode="agent",
        on_start=lambda p: reg.attach_proc(42, p, grace=0.1),
        cancel_event=active.cancel_event,
    )
    stopper.join(timeout=5)
    reg.unregister(42, "wrong-id")
    assert reg.is_running(42)
    reg.unregister(42, "run-1")
    assert not reg.is_running(42)
    assert "Halfway answer" in reply and "_(stopped)_" in reply

    # Late attach_proc after stop() kills the process immediately
    active2 = reg.register(43, "run-2")
    assert reg.stop(43, grace=0.1)
    assert active2.stopped
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(10)"], start_new_session=True
    )
    reg.attach_proc(43, proc, grace=0.1)
    assert proc.poll() is not None
    reg.attach_proc(999, proc, grace=0.1)  # unknown session is a no-op
    reg.unregister(43)
    # _terminate_process_group on already exited proc is a no-op
    agent_stream._terminate_process_group(proc, grace=0.05)


def test_run_streaming_process_drains_buffered_and_handles_reader_error(tmp_path: Path) -> None:
    class _BrokenStream:
        def readline(self) -> str:
            raise ValueError("closed pipe")

    class _FakeProc:
        pid = os.getpid()
        returncode = 0
        stdout = _BrokenStream()
        stderr = None

        def poll(self) -> int:
            return 0

        def wait(self, timeout: float = 0) -> int:
            return 0

    res = run_streaming_process(
        ["fake"],
        tmp_path,
        env={},
        provider="claude",
        mode="text",
        popen=lambda *a, **kw: _FakeProc(),  # type: ignore[arg-type, return-value]
    )
    assert res.returncode == 0

    # Also test drain loop after cancel_event is already set while output was buffered
    fast = _make_script(
        tmp_path,
        "fast",
        "import json, sys\n"
        "print(json.dumps({'type': 'stream_event', 'event': {'type': 'content_block_delta', "
        "'delta': {'type': 'text_delta', 'text': 'buffered'}}}), flush=True)\n"
        "print('errline', file=sys.stderr, flush=True)\n",
    )
    cancel = threading.Event()
    res2 = run_streaming_process(
        [str(fast)],
        tmp_path,
        env=dict(os.environ),
        provider="claude",
        mode="agent",
        on_start=lambda _p: (time.sleep(0.15), cancel.set()),  # type: ignore[func-returns-value]
        cancel_event=cancel,
        stop_grace=0.05,
    )
    assert res2.stopped

    # Drain loop in text mode (parse_structured=False)
    cancel_txt = threading.Event()
    res3 = run_streaming_process(
        [str(fast)],
        tmp_path,
        env=dict(os.environ),
        provider="claude",
        mode="text",
        on_start=lambda _p: (time.sleep(0.15), cancel_txt.set()),  # type: ignore[func-returns-value]
        cancel_event=cancel_txt,
        stop_grace=0.05,
    )
    assert res3.stopped

    # Exhausting all fallback commands when every attempt reports missing conversation
    always_missing = _make_script(
        tmp_path,
        "claude_missing",
        "import sys\nsys.exit('No conversation found')\n",
    )
    old_path = os.environ.get("PATH", "")
    (tmp_path / "bin" / "claude").write_text(
        always_missing.read_text(encoding="utf-8"), encoding="utf-8"
    )
    (tmp_path / "bin" / "claude").chmod(0o755)
    try:
        os.environ["PATH"] = str(tmp_path / "bin")
        with pytest.raises(AgentError, match="No conversation found"):
            run_agent("claude", "hi", tmp_path, session_uid="0" * 32, mode="agent")
    finally:
        os.environ["PATH"] = old_path

    # Also test run_agent returning partial output on idle timeout vs raising when empty
    stall_with_out = _make_script(
        tmp_path,
        "claude_partial",
        "import json, time\n"
        "print(json.dumps({'type': 'stream_event', 'event': {'type': 'content_block_delta', "
        "'delta': {'type': 'text_delta', 'text': 'some partial'}}}), flush=True)\n"
        "time.sleep(10)\n",
    )
    old_path = os.environ.get("PATH", "")
    (tmp_path / "bin" / "claude").write_text(
        stall_with_out.read_text(encoding="utf-8"), encoding="utf-8"
    )
    (tmp_path / "bin" / "claude").chmod(0o755)
    try:
        os.environ["PATH"] = str(tmp_path / "bin")
        out = run_agent("claude", "hi", tmp_path, mode="agent", timeout=1)
        assert "some partial" in out and "stopped:" in out
    finally:
        os.environ["PATH"] = old_path

    # Codex error combined with stderr
    err_script = _make_script(
        tmp_path,
        "codex",
        "import json, sys\n"
        "print(json.dumps({'type': 'error', 'message': 'bad req'}))\n"
        "sys.exit(1)\n",
    )
    try:
        os.environ["PATH"] = str(err_script.parent)
        with pytest.raises(AgentError, match="bad req"):
            run_agent("codex", "hi", tmp_path, mode="agent")
    finally:
        os.environ["PATH"] = old_path


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_real_server_gate_streaming_thinking_and_stop(
    config_dir: Path, sample_git_repo: Path, tmp_path: Path
) -> None:
    """Real-server gate: run real uvicorn LeafGit server with fake streaming CLI + Stop."""
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper", local_path=sample_git_repo, overleaf_id="local_only")
    reg.set_active("paper")

    # Fake claude CLI: streams thinking chunks, tool use, and either finishes or waits to be stopped
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    fake_claude = fake_bin / "claude"
    fake_claude.write_text(
        f"#!{sys.executable}\n"
        "import json, sys, time\n"
        "prompt = sys.argv[-1]\n"
        "if 'STOP_ME' in prompt:\n"
        "    print(json.dumps({'type': 'stream_event', 'event': {'type': 'content_block_delta', "
        "'delta': {'type': 'thinking_delta', "
        "'thinking': 'Working on long proof...'}}}), flush=True)\n"
        "    print(json.dumps({'type': 'stream_event', 'event': {'type': 'content_block_delta', "
        "'delta': {'type': 'text_delta', 'text': 'Partial proof start'}}}), flush=True)\n"
        "    time.sleep(30)\n"
        "else:\n"
        "    print(json.dumps({'type': 'stream_event', 'event': {'type': 'content_block_delta', "
        "'delta': {'type': 'thinking_delta', 'thinking': 'Live thought 1. '}}}), flush=True)\n"
        "    time.sleep(0.05)\n"
        "    print(json.dumps({'type': 'stream_event', 'event': {'type': 'content_block_start', "
        "'content_block': {'type': 'tool_use', 'id': 'tu1', 'name': 'Read'}}}), flush=True)\n"
        "    print(json.dumps({'type': 'stream_event', 'event': {'type': 'content_block_delta', "
        "'delta': {'type': 'thinking_delta', 'thinking': 'Live thought 2.'}}}), flush=True)\n"
        "    print(json.dumps({'type': 'result', 'result': 'Streamed final reply'}), flush=True)\n",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)

    port = _free_port()
    env = dict(os.environ)
    env["LEAFGIT_CONFIG_DIR"] = str(config_dir)
    env["PATH"] = f"{fake_bin}{os.pathsep}{env.get('PATH', '')}"
    env.pop("LEAFGIT_AUTH_TOKEN", None)

    server = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "leafgit.web.app:create_app",
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        # Wait for real server to come up
        for _ in range(100):
            try:
                with urllib.request.urlopen(f"{base}/api/settings/ai", timeout=1) as r:
                    if r.status == 200:
                        break
            except Exception:
                time.sleep(0.1)
        else:
            raise AssertionError("Real LeafGit server did not start")

        def _req(path: str, method: str = "GET", body: dict[str, Any] | None = None) -> Any:
            data = json.dumps(body).encode("utf-8") if body is not None else None
            headers = {"Content-Type": "application/json"} if data is not None else {}
            req = urllib.request.Request(f"{base}{path}", data=data, headers=headers, method=method)
            with urllib.request.urlopen(req, timeout=10) as resp:
                return json.loads(resp.read().decode("utf-8"))

        # Update AI settings over real HTTP
        updated = _req(
            "/api/settings/ai", "PUT", {"idle_timeout_seconds": 660, "max_wall_seconds": 7200}
        )
        assert updated["idle_timeout_seconds"] == 660

        # Create session and run a normal streamed turn
        sess = _req(
            "/api/agent/sessions",
            "POST",
            {
                "agent_name": "claude",
                "session_title": "Stream Gate",
                "user_intent": "",
                "agent_response_summary": "",
            },
        )
        sid = sess["id"]
        _req(
            "/api/remote-sync/dispatch",
            "POST",
            {"provider": "claude", "prompt": "Explain", "run": True, "session_id": sid},
        )
        msgs: list[dict[str, Any]] = []
        for _ in range(100):
            msgs = _req(f"/api/agent/sessions/{sid}")["messages"]
            if msgs:
                break
            time.sleep(0.05)
        assert msgs[-1]["content"] == "Streamed final reply"
        assert any(
            a.get("kind") == "thinking" and "Live thought 1." in a.get("text", "")
            for a in msgs[-1]["attachments"]
        )

        # Now start a long turn and stop it via POST /api/agent/sessions/{id}/stop
        _req(
            "/api/remote-sync/dispatch",
            "POST",
            {"provider": "claude", "prompt": "STOP_ME", "run": True, "session_id": sid},
        )
        stopped_ok = False
        for _ in range(50):
            res_stop = _req(f"/api/agent/sessions/{sid}/stop", "POST")
            if res_stop["stopped"]:
                stopped_ok = True
                break
            time.sleep(0.05)
        assert stopped_ok
        for _ in range(100):
            msgs = _req(f"/api/agent/sessions/{sid}")["messages"]
            if len(msgs) >= 2:
                break
            time.sleep(0.05)
        assert "_(stopped)_" in msgs[-1]["content"]
    finally:
        if server.poll() is None:
            os.killpg(server.pid, 15)
            server.wait(timeout=5)


def test_ai_settings_and_stop_via_testclient(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper", local_path=sample_git_repo, overleaf_id="local_only")
    reg.set_active("paper")

    # Exercise in-process _chat_turn streaming callback and thinking attachment persistence
    def stream_agent(_provider: str, _prompt: str, _cwd: Path, **kwargs: Any) -> str:
        on_ev = kwargs.get("on_event")
        if on_ev is not None:
            on_ev(AgentEvent(kind="heartbeat", text=""))
            on_ev(AgentEvent(kind="thinking", text="Live thought"))
            on_ev(AgentEvent(kind="text", text="Live reply"))
        return "Live reply"

    monkeypatch.setattr(agent_runner, "run_agent", stream_agent)
    with TestClient(create_app(config_dir=config_dir)) as client:
        assert client.get("/api/settings/ai").json()["idle_timeout_seconds"] == 600
        upd = client.put(
            "/api/settings/ai",
            json={
                "idle_timeout_seconds": 900,
                "max_wall_seconds": 3600,
                "ollama_url": "http://127.0.0.1:11434",
            },
        )
        assert upd.status_code == 200 and upd.json()["idle_timeout_seconds"] == 900
        # Stop on idle session returns stopped=False cleanly
        assert client.post("/api/agent/sessions/999/stop").json() == {
            "session_id": 999,
            "stopped": False,
        }
        sid = client.post(
            "/api/agent/sessions",
            json={
                "agent_name": "claude",
                "session_title": "InProc",
                "user_intent": "",
                "agent_response_summary": "",
            },
        ).json()["id"]
        client.post(
            "/api/remote-sync/dispatch",
            json={"provider": "claude", "prompt": "Explain", "run": True, "session_id": sid},
        )
        msgs: list[dict[str, Any]] = []
        for _ in range(100):
            msgs = client.get(f"/api/agent/sessions/{sid}").json()["messages"]
            if msgs:
                break
            time.sleep(0.02)
        assert msgs[-1]["content"] == "Live reply"
        assert any(
            a.get("kind") == "thinking" and a.get("text") == "Live thought"
            for a in msgs[-1]["attachments"]
        )


def test_agy_real_event_envelope_effort_and_error_formatting(tmp_path: Path) -> None:
    """Cover real `agy 1.5.x` stream-json envelopes, baked-effort guard, and AGY_ERROR parsing."""
    convs: dict[str, str] = {}
    tok_seen: list[dict[str, int]] = []
    ev_seen: list[AgentEvent] = []
    p = StreamParser(
        "agy",
        session_uid="agy-live",
        conversations=convs,
        on_event=ev_seen.append,
        on_tokens=tok_seen.append,
    )
    for obj in [
        {"event": "init", "conversation_id": "conv-init"},
        {"event": "step_update", "step_update": "not-a-dict"},
        {"event": "step_update", "step_update": {"step_type": "user_input", "state": "DONE"}},
        {
            "event": "step_update",
            "step_update": {
                "conversation_id": "conv-step",
                "step_type": "agent_response",
                "state": "ACTIVE",
                "thinking_delta": "Checking equations. ",
                "text_delta": "Hello ",
                "usage": {"input_tokens": 100, "output_tokens": 10, "cache_read_tokens": 20},
            },
        },
        {
            "event": "step_update",
            "step_update": {"step_type": "tool", "state": "ACTIVE", "tool_name": "run_command"},
        },
        {
            "event": "step_update",
            "step_update": {"step_type": "tool", "state": "DONE", "tool_name": "run_command"},
        },
        {
            "event": "step_update",
            "step_update": {"step_type": "tool", "state": "ERROR", "tool_name": "run_command"},
        },
        {
            "event": "step_update",
            "step_update": {"step_type": "tool", "state": "QUEUED", "tool_name": "run_command"},
        },
        {"event": "result", "result": "not-a-dict"},
        {
            "event": "result",
            "result": {
                "conversation_id": "conv-final",
                "status": "SUCCESS",
                "response": "Hello world!",
                "usage": {"input_tokens": 150, "output_tokens": 25},
            },
        },
    ]:
        p.feed_line(json.dumps(obj))

    assert convs["agy-live"] == "conv-final"
    assert p.final_thinking() == "Checking equations."
    assert p.final_reply() == "Hello world!"
    assert tok_seen[-1]["input_tokens"] == 150
    assert any(e.kind == "tool_use" and e.text == "run_command" for e in ev_seen)
    assert any(e.kind == "tool_result" and e.meta.get("is_error") is True for e in ev_seen)

    # Result without prior text_delta emits text; denied_actions & error emit actionable errors
    p2 = StreamParser("agy")
    p2.feed_line(json.dumps({"event": "result", "result": {"response": "Direct reply"}}))
    assert p2.final_reply() == "Direct reply"

    p3 = StreamParser("agy")
    p3.feed_line(
        json.dumps(
            {
                "event": "result",
                "result": {
                    "status": "SUCCESS",
                    "response": "",
                    "denied_actions": [{"action": "command", "display_name": "Bash"}, "skip"],
                },
            }
        )
    )
    assert p3.errors and "Bash" in p3.errors[0]

    p4 = StreamParser("agy")
    p4.feed_line(
        json.dumps(
            {
                "event": "result",
                "result": {
                    "status": "ERROR",
                    "response": "",
                    "error": "Third-party quota reached.",
                },
            }
        )
    )
    assert p4.errors == ["Third-party quota reached."]

    p5 = StreamParser("agy")
    p5.feed_line(json.dumps({"event": "result", "result": {"status": "SUCCESS"}}))
    assert p5.final_reply() == ""

    # Effort flag guard: baked-effort agy models skip --effort; base models map max -> xhigh
    assert agent_runner._effort_flags("agy", "low", "gemini-4-neon-high") == []
    assert agent_runner._effort_flags("agy", "high", "gemini-pro-orchestrator") == []
    assert agent_runner._effort_flags("agy", "max", "") == ["--effort", "xhigh"]
    assert agent_runner._effort_flags("agy", "medium", "custom-base") == ["--effort", "medium"]

    # AGY_ERROR JSON formatting
    raw_err = (
        'error: quota\nAGY_ERROR: {"short_error":"RESOURCE_EXHAUSTED (code 429): quota reached"}'
    )
    assert agent_runner._format_cli_error("agy", raw_err) == (
        "RESOURCE_EXHAUSTED (code 429): quota reached"
    )
    assert agent_runner._format_cli_error("agy", "AGY_ERROR: {not-json}") == "AGY_ERROR: {not-json}"
    assert agent_runner._format_cli_error("agy", 'AGY_ERROR: {"status":"ERR"}') == (
        'AGY_ERROR: {"status":"ERR"}'
    )
    assert agent_runner._format_cli_error("agy", "plain error") == "plain error"
    assert agent_runner._format_cli_error("claude", raw_err) == raw_err

    # Stale conversation fallback for agy and gemini
    assert agent_runner._is_missing_conversation('error: conversation "abc-1" not found')
    agy_cmds = agent_runner._commands("agy", "hi", "s1", None, "agent", "old-cid")
    assert (
        len(agy_cmds) == 2
        and "--conversation" in agy_cmds[0]
        and "--conversation" not in agy_cmds[1]
    )
    gem_cmds = agent_runner._commands("gemini", "hi", "s1", None, "agent", "old-gid")
    assert len(gem_cmds) == 2 and "--resume" in gem_cmds[0] and "--resume" not in gem_cmds[1]
    assert tmp_path.is_dir()


def test_session_model_persists_across_mid_chat_model_and_provider_switches(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mid-chat model/provider switches must persist on the session and never revert on Turn 2+."""
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper", local_path=sample_git_repo, overleaf_id="local_only")
    reg.set_active("paper")

    seen_calls: list[tuple[str, str | None, str]] = []

    def fake_agent(provider: str, prompt: str, _cwd: Path, **kw: Any) -> str:
        seen_calls.append((provider, kw.get("model"), prompt))
        if kw.get("model") == "claude-sonnet-5-5-medium":
            raise agent_runner.AgentError(
                "agy failed (exit 3): RESOURCE_EXHAUSTED (code 429): Third-party quota reached."
            )
        return f"ok:{provider}:{kw.get('model')}"

    monkeypatch.setattr(agent_runner, "run_agent", fake_agent)
    with TestClient(create_app(config_dir=config_dir)) as client:
        # Turn 1: agy with quota-exhausted third-party model
        sess = client.post(
            "/api/agent/sessions",
            json={
                "agent_name": "agy",
                "model_name": "claude-sonnet-5-5-medium",
                "session_title": "SwitchTest",
                "user_intent": "",
                "agent_response_summary": "",
            },
        ).json()
        sid = sess["id"]

        # PATCH /api/agent/sessions/{id}/model works (200) and rejects missing session (404)
        assert (
            client.patch(
                "/api/agent/sessions/999999/model",
                json={"agent_name": "agy", "model_name": "gemini-4-neon-medium"},
            ).status_code
            == 404
        )
        p_ok = client.patch(
            f"/api/agent/sessions/{sid}/model",
            json={"agent_name": "antigravity", "model_name": "claude-sonnet-5-5-medium"},
        )
        assert p_ok.status_code == 200 and p_ok.json()["agent_name"] == "agy"

        def _turn(prov: str, model: str, expected_len: int) -> dict[str, Any]:
            client.post(
                "/api/remote-sync/dispatch",
                json={
                    "provider": prov,
                    "model_name": model,
                    "prompt": f"turn for {prov}/{model}",
                    "run": True,
                    "session_id": sid,
                },
            )
            detail: dict[str, Any] = {}
            for _ in range(100):
                detail = client.get(f"/api/agent/sessions/{sid}").json()
                if len(detail["messages"]) >= expected_len:
                    break
                time.sleep(0.02)
            return detail

        d1 = _turn("agy", "claude-sonnet-5-5-medium", 1)
        assert "exit 3" in d1["messages"][-1]["content"]

        # Turn 2: switch to Gemini Neon (Medium) within SAME provider agy -> NO handoff XML!
        d2 = _turn("agy", "gemini-4-neon-medium", 2)
        assert d2["session"]["agent_name"] == "agy"
        assert d2["session"]["model_name"] == "gemini-4-neon-medium"
        assert d2["messages"][-1]["content"] == "ok:agy:gemini-4-neon-medium"
        assert "<session_handoff" not in seen_calls[-1][2]

        # Turn 3..6: cross-provider switches across claude, codex, gemini, ollama -> DO handoff!
        for idx, (prov, mod) in enumerate(
            [
                ("claude", "claude-sonnet-4-6"),
                ("codex", "gpt-5.4"),
                ("gemini", "gemini-2.5-pro"),
                ("ollama", "qwen2.5:0.5b"),
            ],
            start=3,
        ):
            dn = _turn(prov, mod, idx)
            assert dn["session"]["agent_name"] == prov
            assert dn["session"]["model_name"] == mod
            assert dn["messages"][-1]["content"] == f"ok:{prov}:{mod}"
            assert "<session_handoff" in seen_calls[-1][2]

        # Also cover update_session_model with repo_path=None directly and gemini missing session
        from leafgit.agent_sessions import AgentSessionStore

        store = AgentSessionStore(config_dir=config_dir)
        store.update_session_model(sid, "agy", None, repo_path=None)
        reloaded = store.get_session_detail(sid)
        assert reloaded is not None and reloaded["session"]["model_name"] is None
        assert agent_runner._is_missing_conversation("Error: session 'xyz' not found")
        assert agent_runner._is_missing_conversation("No session found")

    # Per-model rate-limit cooldown: agy third-party model quota keeps provider available
    from leafgit import model_scanner

    scanner = model_scanner.ModelScanner(ttl=0.0)
    scanner.record_rate_limit(
        "agy",
        model="claude-sonnet-5-5-medium",
        cooldown_seconds=60.0,
        reason="Third-party quota reached. Please switch to Gemini models",
    )
    assert scanner.cooldown_info("agy")[0] is None
    assert scanner.model_cooldown_info("agy", "claude-sonnet-5-5-medium")[0] is not None
    monkeypatch.setattr(model_scanner.shutil, "which", lambda _n: "/usr/bin/agy")
    monkeypatch.setattr(
        model_scanner,
        "_models_for",
        lambda _p, _b: (
            [
                {"id": "claude-sonnet-5-5-medium", "label": "Claude Sonnet 5.5 (Medium)"},
                {"id": "gemini-4-neon-medium", "label": "Gemini Neon (Medium)"},
            ],
            "agy_cli",
        ),
    )
    monkeypatch.setattr(model_scanner, "probe_cli_binary", lambda _b, ttl=0: (True, "1.5.32"))
    monkeypatch.setattr(model_scanner, "_auth_present", lambda _p: True)
    snap = scanner.scan_provider("agy")
    assert snap["status"] == "available"
    by_id = {m["id"]: m for m in snap["models"]}
    assert by_id["claude-sonnet-5-5-medium"]["status"] == "rate_limited"
    assert "status" not in by_id["gemini-4-neon-medium"]

    # Expired model cooldown auto-cleans; clear_rate_limit clears model & provider cooldown
    scanner._model_cooldowns[("agy", "claude-sonnet-5-5-medium")] = (0.0, "old")
    assert scanner.model_cooldown_info("agy", "claude-sonnet-5-5-medium") == (None, "")
    scanner.record_rate_limit("agy", model="claude-sonnet-5-5-medium", reason="Third-party quota")
    scanner.clear_rate_limit("agy", model="claude-sonnet-5-5-medium")
    assert scanner.model_cooldown_info("agy", "claude-sonnet-5-5-medium") == (None, "")
