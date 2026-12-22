"""AI chat sessions: every provider x mode x permission x resume x outcome ends cleanly.

The author reads either the agent's reply or one short sentence about what went wrong. Never a
Python traceback, never "None", never a raw JSON blob, never an endless "working...".

Layer 1 runs `run_agent` against fake CLIs that replay output recorded from the real `claude` and
`agy` (tests/fixtures/agent_streams) and synthetic output for the other shapes. Layer 2 checks the
HTTP side: whatever the turn raises, the chat gets an assistant message.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from leafgit import agent_runner
from leafgit.agent_runner import AgentError, run_agent
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app

FIXTURES = Path(__file__).parent / "fixtures" / "agent_streams"
PROVIDERS = ("claude", "codex", "agy", "gemini")
ASK = ("ask", None)
AGENT_MODES = (
    ("agent", "ask"),
    ("agent", "accept_edits"),
    ("agent", "approve_safe"),
    ("agent", "full"),
)
ALL_MODES = (ASK, *AGENT_MODES)
FEW_MODES = (ASK, ("agent", "full"))
REPLY = "The title is Attention Is All You Need."

FAKE_CLI = """#!{python}
import json, os, signal, sys, time
plan = json.load(open(os.environ["FAKE_PLAN"]))
if plan.get("stale") and ("--resume" in sys.argv or "--conversation" in sys.argv):
    sys.stderr.write(plan["stale"] + "\\n")
    sys.exit(1)
sys.stdout.buffer.write(bytes.fromhex(plan["stdout_hex"]))
sys.stdout.buffer.flush()
sys.stderr.write(plan.get("stderr", ""))
sys.stderr.flush()
if plan.get("hang"):
    time.sleep(60)
if plan.get("kill"):
    os.kill(os.getpid(), signal.SIGKILL)
sys.exit(plan.get("exit", 0))
"""


def jl(*objs: dict[str, Any]) -> str:
    return "".join(json.dumps(o) + "\n" for o in objs)


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


# ---- what each provider prints --------------------------------------------------------------


def good(provider: str, text: str = REPLY) -> str:
    if provider == "claude":
        return jl(
            {"type": "system", "subtype": "init", "session_id": "s-1"},
            {
                "type": "stream_event",
                "event": {
                    "type": "content_block_delta",
                    "delta": {"type": "text_delta", "text": text},
                },
            },
            {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}},
            {"type": "result", "subtype": "success", "is_error": False, "result": text},
        )
    if provider == "codex":
        return jl(
            {"type": "thread.started", "thread_id": "th-1"},
            {"type": "item.completed", "item": {"id": "m", "type": "agent_message", "text": text}},
            {"type": "turn.completed", "usage": {"input_tokens": 5, "output_tokens": 5}},
        )
    if provider == "agy":
        return jl(
            {"event": "init", "conversation_id": "c-1"},
            {
                "event": "step_update",
                "step_update": {
                    "conversation_id": "c-1",
                    "step_type": "agent_response",
                    "state": "ACTIVE",
                    "text_delta": text,
                },
            },
            {
                "event": "result",
                "result": {"conversation_id": "c-1", "status": "SUCCESS", "response": text},
            },
        )
    return jl(
        {"type": "init", "session_id": "g-1"},
        {"type": "message", "role": "assistant", "content": text, "delta": True},
        {"type": "result", "status": "success"},
    )


def result_only(provider: str, text: str = REPLY) -> str:
    """The answer only in the closing envelope, nothing streamed before it."""
    if provider == "claude":
        return jl({"type": "result", "subtype": "success", "is_error": False, "result": text})
    if provider == "codex":
        return jl(
            {"type": "item.completed", "item": {"id": "m", "type": "agent_message", "text": text}}
        )
    if provider == "agy":
        return jl(
            {
                "event": "result",
                "result": {"conversation_id": "c", "status": "SUCCESS", "response": text},
            }
        )
    return jl({"type": "result", "status": "success", "response": text})


def tools_only(provider: str) -> str:
    """The agent edited files and said nothing after it."""
    if provider == "claude":
        return jl(
            {
                "type": "stream_event",
                "event": {
                    "type": "content_block_start",
                    "content_block": {"type": "tool_use", "id": "t1", "name": "Edit"},
                },
            },
            {
                "type": "user",
                "message": {
                    "content": [{"type": "tool_result", "tool_use_id": "t1", "is_error": False}]
                },
            },
            {"type": "result", "subtype": "success", "is_error": False, "result": ""},
        )
    if provider == "codex":
        item = {"id": "c", "type": "command_execution", "command": "pdflatex main.tex"}
        return jl(
            {"type": "item.started", "item": item},
            {"type": "item.completed", "item": {**item, "status": "ok"}},
            {"type": "turn.completed", "usage": {}},
        )
    if provider == "agy":
        step = {"conversation_id": "c", "step_type": "tool", "tool_name": "replace_file_content"}
        return jl(
            {"event": "step_update", "step_update": {**step, "state": "ACTIVE"}},
            {"event": "step_update", "step_update": {**step, "state": "DONE"}},
            {"event": "result", "result": {"status": "SUCCESS", "response": ""}},
        )
    return jl({"type": "tool_use", "tool_name": "edit"}, {"type": "result", "status": "success"})


def thinking_only(provider: str) -> str:
    if provider == "claude":
        return jl(
            {
                "type": "stream_event",
                "event": {
                    "type": "content_block_delta",
                    "delta": {"type": "thinking_delta", "thinking": "Looking at the abstract."},
                },
            },
            {"type": "result", "subtype": "success", "is_error": False, "result": ""},
        )
    if provider == "agy":
        return jl(
            {
                "event": "step_update",
                "step_update": {"step_type": "agent_response", "thinking_delta": "Reading."},
            },
            {"event": "result", "result": {"status": "SUCCESS", "response": ""}},
        )
    if provider == "codex":
        return jl(
            {"type": "item.updated", "item": {"id": "r", "type": "reasoning", "text": "Thinking."}},
            {"type": "turn.completed", "usage": {}},
        )
    return jl(
        {"type": "message", "role": "model", "content": [{"text": REPLY}]},
        {"type": "result", "status": "success"},
    )


def error_event(provider: str, message: str) -> str:
    """The CLI reports a failure in its own stream."""
    if provider == "claude":
        return jl(
            {
                "type": "result",
                "subtype": "error_during_execution",
                "is_error": True,
                "result": message,
            }
        )
    if provider == "codex":
        return jl(
            {"type": "error", "message": message},
            {"type": "turn.failed", "error": {"message": message}},
        )
    if provider == "agy":
        return jl(
            {
                "event": "result",
                "result": {"status": "ERROR", "response": "", "error": message},
            }
        )
    return jl({"type": "error", "message": message}, {"type": "result", "status": "error"})


# ---- scenarios -----------------------------------------------------------------------------

Plan = dict[str, Any]
Build = Callable[[str], Plan]


def plan(stdout: str | bytes = "", *, stderr: str = "", exit_code: int = 0, **extra: Any) -> Plan:
    raw = stdout if isinstance(stdout, bytes) else stdout.encode("utf-8")
    return {"stdout_hex": raw.hex(), "stderr": stderr, "exit": exit_code, **extra}


QUOTA = "RESOURCE_EXHAUSTED (code 429): Individual quota reached. Resets in 4h."
AGY_QUOTA_STDERR = (
    "error: Individual quota reached.\n"
    'AGY_ERROR: {"short_error":"' + QUOTA + '","status":"RESOURCE_EXHAUSTED","error_code":429}\n'
)

# name: (expectation, build, every permission level?)
SCENARIOS: dict[str, tuple[str, Build, bool]] = {
    "normal": ("reply", lambda p: plan(good(p)), True),
    "result_only": ("reply", lambda p: plan(result_only(p)), True),
    "empty_exit0": ("error", lambda p: plan(""), True),
    "exit1_stderr": ("error", lambda p: plan("", stderr="boom: it broke\n", exit_code=1), True),
    "reply_then_exit1": ("reply", lambda p: plan(good(p), exit_code=1), False),
    "reply_then_noise_stderr": (
        "reply",
        lambda p: plan(
            good(p), stderr="Reading additional input from stdin...\n(node:1) Warning\n"
        ),
        False,
    ),
    "tools_only": ("reply", lambda p: plan(tools_only(p)), False),
    "thinking_only": ("reply", lambda p: plan(thinking_only(p)), False),
    "empty_exit0_with_stderr": (
        "error",
        lambda p: plan("", stderr="something went wrong upstream\n"),
        False,
    ),
    "error_event_exit0": (
        "error",
        lambda p: plan(error_event(p, "Credit balance is too low")),
        False,
    ),
    "error_event_exit1": (
        "error",
        lambda p: plan(error_event(p, "Invalid API key"), exit_code=1),
        False,
    ),
    "quota": (
        "error",
        lambda p: plan(
            error_event(p, QUOTA), stderr=AGY_QUOTA_STDERR if p == "agy" else QUOTA, exit_code=3
        ),
        False,
    ),
    "not_signed_in": (
        "error",
        lambda p: plan("", stderr="Error: Not logged in. Run `codex login`.\n", exit_code=1),
        False,
    ),
    "plain_text_exit0": ("reply", lambda p: plan(REPLY + "\n"), False),
    "garbage_binary_exit1": (
        "error",
        lambda p: plan(b"\x00\xff\xfe\x80garbage", exit_code=1),
        False,
    ),
    "invalid_utf8_inside_reply": (
        "reply",
        lambda p: plan(good(p).encode() + b"\xff\xfe broken tail\n"),
        False,
    ),
    "truncated_json_only": ("error", lambda p: plan('{"type": "result", "res'), False),
    "reply_then_truncated_line": (
        "reply",
        lambda p: plan(good(p) + '{"type": "assistant", "mess'),
        False,
    ),
    "huge_reply": ("reply", lambda p: plan(good(p, "x" * 600_000)), False),
    "huge_stderr_exit1": ("error", lambda p: plan("", stderr="e" * 400_000, exit_code=1), False),
    "stale_conversation": (
        "reply",
        lambda p: plan(good(p), stale="No conversation found with that id: conversation not found"),
        False,
    ),
    "killed_no_output": ("error", lambda p: plan("", kill=True), False),
    "killed_after_reply": ("reply", lambda p: plan(good(p), kill=True), False),
    "hang_no_output": ("error", lambda p: plan("", hang=True), False),
    "hang_after_reply": ("reply", lambda p: plan(good(p), hang=True), False),
}
HANGS = {"hang_no_output", "hang_after_reply"}

CASES = [
    pytest.param(
        provider, scenario, mode, perm, resume, id=f"{provider}-{scenario}-{mode}-{perm}-{resume}"
    )
    for scenario, (_expected, _build, every) in SCENARIOS.items()
    for provider in PROVIDERS
    for mode, perm in (ALL_MODES if every else FEW_MODES)
    for resume in ("fresh", "resume")
    if not (scenario in HANGS and resume == "resume")
]


def _plan_file(directory: Path, content: Plan) -> str:
    path = directory / "fake_plan.json"
    path.write_text(json.dumps(content), encoding="utf-8")
    return str(path)


BAD_TEXT = re.compile(r"Traceback|object at 0x|NoneType|\bNone\b|<coroutine|^\s*[{\[]", re.I)


def clean_message(message: str, *, internal: bool = False) -> None:
    """One short sentence a person can act on. A LeafGit bug may name its exception type."""
    assert message.strip(), "an error with no words"
    assert len(message) <= 2200, f"an error of {len(message)} characters"
    assert "Traceback" not in message and "\n  File " not in message
    if not internal:
        assert not BAD_TEXT.search(message), f"not for a person to read: {message[:300]!r}"


@pytest.fixture
def fake_clis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in PROVIDERS:
        script = bin_dir / name
        script.write_text(FAKE_CLI.format(python=sys.executable), encoding="utf-8")
        script.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setenv("LEAFGIT_AUTH_TOKEN", "")
    return bin_dir


@pytest.mark.parametrize(("provider", "scenario", "mode", "perm", "resume"), CASES)
def test_turn_ends_with_a_reply_or_one_clear_sentence(
    provider: str,
    scenario: str,
    mode: str,
    perm: str | None,
    resume: str,
    fake_clis: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected, build, _every = SCENARIOS[scenario]
    monkeypatch.setenv("FAKE_PLAN", _plan_file(tmp_path, build(provider)))
    uid = uuid.uuid4().hex
    known = {uid: "conv-known"} if resume == "resume" else {}
    started = time.monotonic()
    try:
        reply: str | None = run_agent(
            provider,
            "What is the title?",
            tmp_path,
            session_uid=uid,
            mode=mode,
            permission=perm,
            conversations=known,
            timeout=1,
            max_wall=4,
        )
        error: AgentError | None = None
    except AgentError as exc:
        reply, error = None, exc
    assert time.monotonic() - started < 15, "the turn did not stop"

    if error is not None:
        clean_message(str(error))
    else:
        assert reply is not None and reply.strip(), "an empty reply was returned as success"
        clean_message_for_reply = reply if len(reply) < 2000 else reply[:2000]
        assert "Traceback" not in clean_message_for_reply
    assert (expected == "reply") == (error is None), (
        f"expected a {expected}, got {'error: ' + str(error) if error else 'reply'}"
    )


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize("size", [150_000, 400_000])
def test_a_prompt_too_long_for_the_command_line_says_so(
    provider: str, size: int, fake_clis: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Twelve long skills plus a long message must not end as "Argument list too long"."""
    monkeypatch.setenv("FAKE_PLAN", _plan_file(tmp_path, plan(good(provider))))
    # A Claude chat message goes through stdin (no limit); its instructions are still an argument.
    text, instructions = ("hi", "x" * size) if provider == "claude" else ("x" * size, "")
    with pytest.raises(AgentError) as caught:
        run_agent(
            provider,
            text,
            tmp_path,
            session_uid=uuid.uuid4().hex,
            mode="agent",
            system_prompt=instructions,
        )
    clean_message(str(caught.value))
    assert "too long" in str(caught.value) and "Errno" not in str(caught.value)


def test_a_cli_that_is_not_installed_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    for provider in PROVIDERS:
        with pytest.raises(AgentError) as caught:
            run_agent(provider, "hi", tmp_path, session_uid=uuid.uuid4().hex, mode="agent")
        clean_message(str(caught.value))
        assert "PATH" in str(caught.value)


def test_a_cli_that_cannot_be_started_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = tmp_path / "claude"
    script.write_text("#!/nonexistent/interpreter\n", encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(AgentError) as caught:
        run_agent("claude", "hi", tmp_path, session_uid=uuid.uuid4().hex)
    clean_message(str(caught.value))


# ---- recorded from the real CLIs ------------------------------------------------------------


@pytest.mark.parametrize(
    ("provider", "name", "expect"),
    [
        ("claude", "claude_text.jsonl", "PONG"),
        ("claude", "claude_tool.jsonl", "documentclass"),
        ("agy", "agy_tool.jsonl", "documentclass"),
    ],
)
@pytest.mark.parametrize(("mode", "perm"), ALL_MODES)
def test_real_recorded_output_gives_the_reply(
    provider: str,
    name: str,
    expect: str,
    mode: str,
    perm: str | None,
    fake_clis: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FAKE_PLAN", _plan_file(tmp_path, plan(fixture(name))))
    events: list[str] = []
    reply = run_agent(
        provider,
        "q",
        tmp_path,
        session_uid=uuid.uuid4().hex,
        mode=mode,
        permission=perm,
        on_event=lambda e: events.append(e.kind),
    )
    assert expect in reply
    assert "text" in events


def test_real_recorded_quota_is_one_sentence(
    fake_clis: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stderr = (FIXTURES / "agy_quota.stderr").read_text(encoding="utf-8")
    monkeypatch.setenv(
        "FAKE_PLAN",
        _plan_file(tmp_path, plan(fixture("agy_quota.jsonl"), stderr=stderr, exit_code=3)),
    )
    limited: list[str] = []
    with pytest.raises(AgentError) as caught:
        run_agent("agy", "q", tmp_path, session_uid=uuid.uuid4().hex, on_rate_limit=limited.append)
    clean_message(str(caught.value))
    assert str(caught.value).startswith("Quota limit reached for agy")
    assert limited, "the model was not marked as rate limited"


# ---- the HTTP side: a failing turn still answers the chat ------------------------------------

BOOMS: dict[str, Callable[[], BaseException]] = {
    "AgentError": lambda: AgentError("claude failed (exit 1): boom"),
    "ValueError": lambda: ValueError("bad value"),
    "OSError": lambda: OSError(28, "No space left on device"),
    "KeyError": lambda: KeyError("session"),
    "RuntimeError": lambda: RuntimeError("worker died"),
    "AttributeError": lambda: AttributeError("'NoneType' object has no attribute 'x'"),
    "TypeError": lambda: TypeError("unsupported operand"),
    "TimeoutExpired": lambda: subprocess.TimeoutExpired("claude", 5),
    "CalledProcessError": lambda: subprocess.CalledProcessError(128, ["git", "worktree", "add"]),
    "UnicodeDecodeError": lambda: UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"),
    "JSONDecodeError": lambda: json.JSONDecodeError("Expecting value", "", 0),
    "BrokenPipeError": lambda: BrokenPipeError(32, "Broken pipe"),
    "MemoryError": lambda: MemoryError(),
    "EmptyMessage": lambda: RuntimeError(""),
}


def _wait_for_reply(client: TestClient, sid: int, count: int) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    for _ in range(300):
        messages = client.get(f"/api/agent/sessions/{sid}").json()["messages"]
        if len(messages) >= count:
            return messages
        time.sleep(0.02)
    return messages


@pytest.fixture
def web(config_dir: Path, sample_git_repo: Path) -> TestClient:
    registry = ProjectRegistry(config_dir=config_dir)
    registry.add_project(name="paper", local_path=sample_git_repo, overleaf_id="local_only")
    registry.set_active("paper")
    return TestClient(create_app(config_dir=config_dir))


def _chat(client: TestClient, provider: str) -> int:
    created = client.post(
        "/api/agent/sessions",
        json={
            "agent_name": provider,
            "session_title": "matrix",
            "user_intent": "",
            "agent_response_summary": "",
        },
    )
    return int(created.json()["id"])


def _send(client: TestClient, sid: int, provider: str, **extra: Any) -> Any:
    return client.post(
        "/api/remote-sync/dispatch",
        json={
            "provider": provider,
            "prompt": "polish the abstract",
            "run": True,
            "session_id": sid,
            **extra,
        },
    )


@pytest.mark.parametrize("provider", [*PROVIDERS, "ollama"])
@pytest.mark.parametrize("boom", sorted(BOOMS))
def test_whatever_the_agent_raises_the_chat_gets_a_message(
    provider: str, boom: str, web: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def explode(*_a: Any, **_k: Any) -> str:
        raise BOOMS[boom]()

    monkeypatch.setattr(agent_runner, "run_agent", explode)
    with web:
        sid = _chat(web, provider)
        assert _send(web, sid, provider).status_code == 200
        messages = _wait_for_reply(web, sid, 1)
    assert messages, "the chat is still waiting: no message was stored"
    last = messages[-1]
    assert last["role"] == "assistant" and last["content"].startswith("⚠️")
    clean_message(last["content"].removeprefix("⚠️").strip(), internal=True)


@pytest.mark.parametrize("boom", sorted(BOOMS))
def test_a_failure_before_the_agent_starts_still_answers(
    boom: str, web: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from leafgit import agent_context

    def explode(*_a: Any, **_k: Any) -> Any:
        raise BOOMS[boom]()

    monkeypatch.setattr(agent_context, "ensure_chat_worktree", explode)
    with web:
        sid = _chat(web, "claude")
        assert _send(web, sid, "claude").status_code == 200
        messages = _wait_for_reply(web, sid, 1)
    assert messages and messages[-1]["content"].startswith("⚠️")
    clean_message(messages[-1]["content"].removeprefix("⚠️").strip(), internal=True)


@pytest.mark.parametrize("reply", ["", "   ", "\n"])
def test_a_blank_reply_is_not_stored_as_an_answer(
    reply: str, web: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agent_runner, "run_agent", lambda *_a, **_k: reply)
    with web:
        sid = _chat(web, "claude")
        assert _send(web, sid, "claude").status_code == 200
        messages = _wait_for_reply(web, sid, 1)
    assert messages and messages[-1]["content"].strip(), "an empty message in the chat"


@pytest.mark.parametrize(
    "request_body",
    [
        {"provider": "nope-ai"},
        {"provider": "claude", "permission": "root"},
        {"provider": "claude", "worktree_id": "does-not-exist"},
        {"provider": "claude", "effort": "extreme"},
        {"provider": "claude", "model_name": "--dangerously-skip-permissions"},
        {"provider": "claude", "worktree_id": "../../etc"},
    ],
)
def test_odd_requests_answer_and_never_crash(
    request_body: dict[str, Any], web: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agent_runner, "run_agent", lambda *_a, **_k: "fine")
    with web:
        sid = _chat(web, "claude")
        reply = _send(web, sid, **request_body)
        assert reply.status_code < 500, reply.text
        if reply.status_code == 200:
            assert _wait_for_reply(web, sid, 1), "the chat is still waiting"


def test_two_messages_at_once_both_get_answers(
    web: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agent_runner, "run_agent", lambda *_a, **_k: "answered")
    with web:
        sid = _chat(web, "claude")
        for _ in range(3):
            assert _send(web, sid, "claude").status_code == 200
        messages = _wait_for_reply(web, sid, 3)
    assert len([m for m in messages if m["role"] == "assistant"]) == 3
