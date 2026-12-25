"""Message queue and Steer: the queue store, Claude's live stdin and the routes (1.31.0)."""

from __future__ import annotations

import json
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from leafgit import agent_runner
from leafgit.agent_runner import run_agent
from leafgit.agent_stream import ActiveRun, LiveInput, RunRegistry
from leafgit.chat_queue import MAX_ITEMS, ChatQueue, QueueError
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app


def _wait(cond: Callable[[], Any], what: str = "condition", seconds: float = 8.0) -> Any:
    end = time.time() + seconds
    while time.time() < end:
        value = cond()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what}")


# --- the store ------------------------------------------------------------------------------


def test_queue_store_crud_and_order(tmp_path: Path) -> None:
    q = ChatQueue(tmp_path / "cfg")
    assert q.list(1) == [] and q.first(1) is None and q.get(1, "x") is None
    a = q.add(1, {"prompt": "first", "provider": "claude", "skills": [{"id": "s", "mode": "once"}]})
    b = q.add(1, {"prompt": "second", "attachments": [{"rel_path": "x.png"}]})
    c = q.add(1, {"prompt": "third"})
    assert [i["prompt"] for i in q.list(1)] == ["first", "second", "third"]
    assert q.list(2) == [] and a["skills"] == [{"id": "s", "mode": "once"}]
    assert q.get(1, b["id"]) == b
    assert q.update(1, c["id"], position=0)["id"] == c["id"]  # type: ignore[index]
    assert [i["prompt"] for i in q.list(1)] == ["third", "first", "second"]
    assert q.update(1, c["id"], position=99) is not None
    assert [i["prompt"] for i in q.list(1)] == ["first", "second", "third"]
    assert q.update(1, a["id"], prompt="edited")["prompt"] == "edited"  # type: ignore[index]
    assert q.update(1, "nope", prompt="x") is None
    with pytest.raises(QueueError, match="empty"):
        q.update(1, a["id"], prompt="  ")
    # a message with files may lose its text
    assert q.update(1, b["id"], prompt="")["prompt"] == ""  # type: ignore[index]
    with pytest.raises(QueueError, match="too long"):
        q.update(1, a["id"], prompt="x" * 200_001)
    assert q.remove(1, "nope") is None
    assert q.remove(1, a["id"])["prompt"] == "edited"  # type: ignore[index]
    assert q.first(1)["id"] == b["id"]  # type: ignore[index]
    assert q.remove(1, b["id"]) == b | {"prompt": ""}
    back = q.add(1, {"prompt": "urgent"})
    assert q.update(1, back["id"], position=0) is not None
    assert [i["id"] for i in q.list(1)] == [back["id"], c["id"]]
    # a second object on the same file sees the same queue (two servers or tabs)
    assert [i["id"] for i in ChatQueue(tmp_path / "cfg").list(1)] == [back["id"], c["id"]]
    q.remove(1, back["id"])
    q.remove(1, c["id"])
    assert json.loads(q.path.read_text("utf-8")) == {}  # an empty chat leaves nothing behind


def test_queue_store_limits_and_damaged_file(tmp_path: Path) -> None:
    q = ChatQueue(tmp_path)
    with pytest.raises(QueueError, match="empty"):
        q.add(1, {"prompt": " "})
    with pytest.raises(QueueError, match="too long"):
        q.add(1, {"prompt": "x" * 200_001})
    for n in range(MAX_ITEMS):
        q.add(1, {"prompt": f"m{n}"})
    with pytest.raises(QueueError, match="At most"):
        q.add(1, {"prompt": "one more"})
    q.path.write_text("not json", "utf-8")
    assert q.list(1) == []
    q.path.write_text("[1]", "utf-8")
    assert q.list(1) == []


# --- Claude's stdin -----------------------------------------------------------------------------


class _Pipe:
    def __init__(self, *, broken: bool = False) -> None:
        self.lines: list[str] = []
        self.closed = False
        self.broken = broken

    def write(self, text: str) -> None:
        if self.broken:
            raise BrokenPipeError
        self.lines.append(text)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True
        if self.broken:
            raise OSError("already")


def _echo(text: str) -> str:
    return json.dumps({"type": "user", "isReplay": True, "message": {"content": text}})


def _user(pipe: _Pipe, n: int) -> str:
    return json.loads(pipe.lines[n])["message"]["content"]


def test_live_input_closes_after_the_last_result() -> None:
    live, pipe = LiveInput(), _Pipe()
    assert not live.closed and live.attach(pipe, "first")
    assert live.send("steer one") and live.send("steer two")
    assert [_user(pipe, i) for i in range(3)] == ["first", "steer one", "steer two"]
    live.observe("plain text, not json")
    live.observe('{"type": broken')
    live.observe("[1]")  # json that is no event
    live.observe(_echo("first"))
    live.observe('{"type": "result"}')  # two echoes are still missing: stay open
    assert not pipe.closed
    live.observe(_echo("steer one"))
    live.observe(_echo("steer two"))
    live.observe('{"type": "assistant"}')
    live.observe('{"type": "result"}')
    assert pipe.closed and live.closed
    assert live.send("too late") is False and len(pipe.lines) == 3


def test_live_input_buffers_before_start_and_replays_on_a_second_start() -> None:
    live = LiveInput()
    assert live.send("early")  # the process is not started yet
    first = _Pipe()
    live.attach(first, "prompt")
    assert [_user(first, i) for i in range(2)] == ["prompt", "early"]
    live.close()
    live.close()  # closing twice is fine
    second = _Pipe()  # the CLI was started again (resume failed): it gets everything again
    live.attach(second, "prompt")
    assert [_user(second, i) for i in range(2)] == ["prompt", "early"]
    assert not live.closed


def test_live_input_a_broken_pipe_refuses_and_gives_up_after_the_grace() -> None:
    live = LiveInput()
    assert live.attach(_Pipe(broken=True), "first") is False and live.closed
    assert live.send("x") is False
    # a pipe that breaks later
    live2, pipe = LiveInput(), _Pipe()
    live2.attach(pipe, "first")
    pipe.broken = True
    assert live2.send("x") is False and live2.closed
    # an echo that never comes (older CLI): close after the grace
    now = [0.0]
    live3, pipe3 = LiveInput(clock=lambda: now[0], grace=5.0), _Pipe()
    live3.attach(pipe3, "first")
    live3.poll()  # no result yet
    live3.observe('{"type": "result"}')
    now[0] = 4.0
    live3.poll()
    assert not pipe3.closed
    now[0] = 6.0
    live3.poll()
    assert pipe3.closed
    # a send after the result starts waiting again
    live4, pipe4 = LiveInput(clock=lambda: now[0], grace=5.0), _Pipe()
    live4.attach(pipe4, "first")
    live4.observe('{"type": "result"}')
    assert live4.send("more")
    now[0] = 100.0
    live4.poll()
    assert not pipe4.closed


FAKE_CLAUDE = r"""
import json, sys, threading, time
lines = []
def reader():
    for raw in sys.stdin:
        lines.append(json.loads(raw)["message"]["content"])
        print(json.dumps({"type": "user", "isReplay": True, "message": {"content": lines[-1]}}),
              flush=True)
reading = threading.Thread(target=reader, daemon=True)
reading.start()
while not lines:
    time.sleep(0.01)
print(json.dumps({"type": "assistant", "message": {"content": [
    {"type": "tool_use", "id": "t1", "name": "Bash", "input": {}}]}}), flush=True)
deadline = time.time() + 1.0  # the "tool" runs; a steer may arrive meanwhile
while time.time() < deadline and len(lines) < 2:
    time.sleep(0.02)
time.sleep(0.1)
print(json.dumps({"type": "result", "subtype": "success",
                  "result": "answered " + " | ".join(lines)}), flush=True)
reading.join(10)  # ends when LeafGit closes stdin after the result
"""


@pytest.fixture
def fake_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "claude"
    script.write_text(f"#!{sys.executable}\n{FAKE_CLAUDE}", encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))
    return bin_dir


def test_claude_turn_takes_a_steer_on_stdin(fake_claude: Path, tmp_path: Path) -> None:
    live = LiveInput()
    out: dict[str, str] = {}

    def turn() -> None:
        out["reply"] = run_agent(
            "claude", "first message", tmp_path, session_uid="0" * 31 + "1", live_input=live
        )

    worker = threading.Thread(target=turn)
    worker.start()
    time.sleep(0.3)  # the fake CLI is "running a tool"
    assert live.send("and also this")
    worker.join(15)
    assert out["reply"] == "answered first message | and also this"
    assert live.closed and live.send("late") is False  # stdin was closed after the last result


def test_claude_turn_without_live_input_still_gets_its_prompt(
    fake_claude: Path, tmp_path: Path
) -> None:
    # nobody can steer it: one message, and the process ends after its result
    reply = run_agent("claude", "only message", tmp_path, session_uid="0" * 31 + "1")
    assert "only message" in reply


def test_long_claude_message_goes_through_stdin(fake_claude: Path, tmp_path: Path) -> None:
    big = "x" * 300_000  # over the argument limit, fine on stdin
    assert run_agent("claude", big, tmp_path, session_uid="0" * 31 + "1") == f"answered {big}"
    with pytest.raises(agent_runner.AgentError, match="instructions"):
        run_agent("claude", "hi", tmp_path, session_uid="0" * 31 + "1", system_prompt="s" * 300_000)


# --- the registry ----------------------------------------------------------------------------


def test_run_registry_steer_outcomes() -> None:
    reg = RunRegistry()
    assert reg.steer(1, "x") == "none"
    reg.register(1, "r1")  # an agent without live input
    assert reg.steer(1, "x") == "restart"
    live = LiveInput()
    run = reg.register(2, "r2", live=live)
    assert isinstance(run, ActiveRun)
    assert reg.steer(2, "hello") == "live" and run.steered == ["hello"]
    live.close()
    assert reg.steer(2, "late") == "closed" and run.steered == ["hello"]
    run3 = reg.register(3, "r3", live=LiveInput())
    run3.stopped = True
    assert reg.steer(3, "x") == "closed"


# --- the routes ---------------------------------------------------------------------------------


class Turns:
    """A fake agent: each turn waits until released, and records what it was asked."""

    def __init__(self) -> None:
        self.prompts: list[str] = []
        self.lives: list[LiveInput | None] = []
        self.gates: dict[str, threading.Event] = {}
        self.fail: set[str] = set()
        self.released = False

    def gate(self, prompt: str) -> threading.Event:
        return self.gates.setdefault(prompt, threading.Event())

    def __call__(self, provider: str, prompt: str, cwd: Path, **kwargs: Any) -> str:
        self.prompts.append(prompt)
        self.lives.append(kwargs.get("live_input"))
        cancel: threading.Event = kwargs["cancel_event"]
        gate = self.gate(prompt)
        while not gate.is_set() and not self.released:
            if cancel.is_set():
                return "partial answer\n\n_(stopped)_"
            time.sleep(0.01)
        if prompt in self.fail:
            raise agent_runner.AgentError("boom")
        return f"reply to {prompt}"


@pytest.fixture
def turns(monkeypatch: pytest.MonkeyPatch) -> Iterator[Turns]:
    fake = Turns()
    monkeypatch.setattr(agent_runner, "run_agent", fake)
    yield fake
    fake.released = True


HELD = {"why": ""}  # what a fake "terminal holds this chat" check answers


@pytest.fixture
def client(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch, turns: Turns
) -> Iterator[TestClient]:
    import leafgit.web.chat_terminal_routes as ctr

    HELD["why"] = ""
    monkeypatch.setattr(ctr, "holds_session", lambda *args, **kwargs: HELD["why"])
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper", local_path=sample_git_repo, overleaf_id="local_only")
    reg.set_active("paper")
    with TestClient(create_app(config_dir=config_dir)) as test_client:
        yield test_client
        turns.released = True  # a failed test must not leave a turn waiting for ever


def _chat(client: TestClient, agent: str = "claude") -> int:
    made = client.post(
        "/api/agent/sessions",
        json={
            "agent_name": agent,
            "session_title": "Q",
            "user_intent": "",
            "agent_response_summary": "",
        },
    )
    return int(made.json()["id"])


def _send(client: TestClient, sid: int, prompt: str, provider: str = "claude") -> None:
    client.post(f"/api/agent/sessions/{sid}/messages", json={"role": "user", "content": prompt})
    res = client.post(
        "/api/remote-sync/dispatch",
        json={"provider": provider, "prompt": prompt, "run": True, "session_id": sid},
    )
    assert res.status_code == 200


def _queue(
    client: TestClient, sid: int, prompt: str, provider: str = "claude", **extra: Any
) -> dict[str, Any]:
    res = client.post(
        f"/api/agent/sessions/{sid}/queue", json={"prompt": prompt, "provider": provider, **extra}
    )
    assert res.status_code == 201, res.text
    return dict(res.json())


def _messages(client: TestClient, sid: int) -> list[dict[str, Any]]:
    return list(client.get(f"/api/agent/sessions/{sid}").json()["messages"])


def test_queue_routes_edit_reorder_remove(client: TestClient, turns: Turns) -> None:
    sid = _chat(client)
    base = f"/api/agent/sessions/{sid}/queue"
    assert client.get(base).json() == {"queue": [], "running": False}
    _send(client, sid, "work")
    _wait(lambda: client.get(base).json()["running"], "turn running")
    a = _queue(client, sid, "one")["item"]
    b = _queue(client, sid, "two", effort="high", attachments=[{"rel_path": "f.png"}])["item"]
    assert [i["prompt"] for i in client.get(base).json()["queue"]] == ["one", "two"]
    edited = client.patch(f"{base}/{b['id']}", json={"prompt": "two!", "position": 0})
    assert [i["prompt"] for i in edited.json()["queue"]] == ["two!", "one"]
    assert client.patch(f"{base}/{a['id']}", json={"prompt": " "}).status_code == 400
    assert client.patch(f"{base}/nope", json={"prompt": "x"}).status_code == 404
    assert client.delete(f"{base}/{a['id']}").json()["queue"][0]["id"] == b["id"]
    assert client.delete(f"{base}/{a['id']}").status_code == 404
    assert client.post(base, json={"prompt": " "}).status_code == 400
    bad = client.post(base, json={"prompt": "x", "skills": [{"id": "no-such-skill"}]})
    assert bad.status_code == 404
    for url in ("/api/agent/sessions/9999/queue",):
        assert client.get(url).status_code == 404
        assert client.post(url, json={"prompt": "x"}).status_code == 404
    assert client.delete("/api/agent/sessions/9999/queue/x").status_code == 404
    assert client.post("/api/agent/sessions/9999/queue/x/steer").status_code == 404
    assert client.post(f"{base}/nope/steer").status_code == 404
    turns.gate("work").set()
    _wait(lambda: "two! @f.png" in turns.prompts, "the queued message ran")


def test_queued_messages_run_in_order_after_a_normal_end(client: TestClient, turns: Turns) -> None:
    sid = _chat(client)
    _send(client, sid, "work")
    _wait(lambda: turns.prompts == ["work"], "first turn")
    _queue(client, sid, "one")
    _queue(client, sid, "two", attachments=[{"rel_path": ".paper_materials/a.png"}])
    turns.gate("work").set()
    _wait(lambda: len(turns.prompts) == 2, "second turn")
    assert turns.prompts[1] == "one"
    turns.gate("one").set()
    _wait(lambda: len(turns.prompts) == 3, "third turn")
    assert turns.prompts[2] == "two @.paper_materials/a.png"
    turns.gate("two @.paper_materials/a.png").set()
    _wait(lambda: len(_messages(client, sid)) == 6, "all replies")
    roles = [(m["role"], m["content"]) for m in _messages(client, sid)]
    assert roles[1:] == [
        ("assistant", "reply to work"),
        ("user", "one"),
        ("assistant", "reply to one"),
        ("user", "two"),
        ("assistant", "reply to two @.paper_materials/a.png"),
    ]
    assert client.get(f"/api/agent/sessions/{sid}/queue").json() == {"queue": [], "running": False}


def test_a_stopped_or_failed_turn_does_not_start_the_queue(
    client: TestClient, turns: Turns
) -> None:
    sid = _chat(client)
    base = f"/api/agent/sessions/{sid}/queue"
    _send(client, sid, "work")
    _wait(lambda: turns.prompts == ["work"], "turn")
    queued = _queue(client, sid, "later")["item"]
    _wait(lambda: client.post(f"/api/agent/sessions/{sid}/stop").json()["stopped"], "stop")
    _wait(lambda: not client.get(base).json()["running"], "turn over")
    assert [i["id"] for i in client.get(base).json()["queue"]] == [queued["id"]]
    assert turns.prompts == ["work"]
    # a failing turn does not run it either
    turns.fail.add("bad")
    turns.gate("bad").set()
    _send(client, sid, "bad")
    _wait(lambda: not client.get(base).json()["running"] and len(turns.prompts) == 2, "failed")
    assert len(client.get(base).json()["queue"]) == 1
    # steering with nothing running just starts it
    res = client.post(f"{base}/{queued['id']}/steer").json()
    assert res == {"status": "started", "mode": "live"}
    _wait(lambda: "later" in turns.prompts, "the steered message started as a turn")
    turns.gate("later").set()


def test_adding_to_an_idle_chat_starts_it_at_once(client: TestClient, turns: Turns) -> None:
    sid = _chat(client)
    res = client.post(
        f"/api/agent/sessions/{sid}/queue", json={"prompt": "now", "provider": "claude"}
    ).json()
    assert res["started"] is True and res["queue"] == []
    _wait(lambda: turns.prompts == ["now"], "it started")
    turns.gate("now").set()


def test_steer_live_goes_to_the_running_claude_turn(client: TestClient, turns: Turns) -> None:
    sid = _chat(client)
    base = f"/api/agent/sessions/{sid}/queue"
    _send(client, sid, "work")
    _wait(lambda: turns.prompts == ["work"], "turn")
    item = _queue(client, sid, "change course", attachments=[{"rel_path": "a.pdf"}])["item"]
    res = client.post(f"{base}/{item['id']}/steer").json()
    assert res == {"status": "steered", "mode": "live"}
    live = turns.lives[0]
    assert live is not None and live._steers == ["change course @a.pdf"]
    assert client.get(base).json()["queue"] == []
    assert _messages(client, sid)[-1] == {**_messages(client, sid)[-1], "role": "user"}
    assert _messages(client, sid)[-1]["content"] == "change course"
    # stdin closed meanwhile (the last result was out): the message stays queued
    late = _queue(client, sid, "too late")["item"]
    live.close()
    assert client.post(f"{base}/{late['id']}/steer").json() == {"status": "queued", "mode": "live"}
    assert [i["prompt"] for i in client.get(base).json()["queue"]] == ["too late"]
    turns.gate("work").set()
    _wait(lambda: "too late" in turns.prompts, "it ran as the next turn")
    turns.gate("too late").set()


def test_a_queued_compact_waits_for_its_own_turn(client: TestClient, turns: Turns) -> None:
    sid = _chat(client)
    base = f"/api/agent/sessions/{sid}/queue"
    _send(client, sid, "work")
    _wait(lambda: turns.prompts == ["work"], "turn")
    item = _queue(client, sid, "/compact")["item"]
    # steered into the running turn it would be read as words, not as the command
    assert client.post(f"{base}/{item['id']}/steer").json()["status"] == "queued"
    assert [i["prompt"] for i in client.get(base).json()["queue"]] == ["/compact"]
    turns.gate("work").set()
    _wait(lambda: not client.get(base).json()["queue"], "its own turn")


def test_steer_restarts_the_turn_of_an_agent_without_live_input(
    client: TestClient, turns: Turns
) -> None:
    sid = _chat(client, "codex")
    base = f"/api/agent/sessions/{sid}/queue"
    _send(client, sid, "work", "codex")
    _wait(lambda: turns.prompts == ["work"], "turn")
    assert turns.lives == [None]
    item = _queue(client, sid, "do this instead", "codex")["item"]
    res = client.post(f"{base}/{item['id']}/steer").json()
    assert res == {"status": "steered", "mode": "restart"}
    _wait(lambda: turns.prompts == ["work", "do this instead"], "the message became the next turn")
    msgs = _wait(lambda: len(_messages(client, sid)) >= 3 and _messages(client, sid), "messages")
    assert "partial answer" in msgs[1]["content"]  # the partial reply was kept
    assert msgs[2] == {**msgs[2], "role": "user", "content": "do this instead"}
    turns.gate("do this instead").set()
    _wait(lambda: not client.get(base).json()["running"], "over")


def test_steer_while_the_turn_is_only_starting_stays_queued(
    client: TestClient, turns: Turns, monkeypatch: pytest.MonkeyPatch
) -> None:
    sid = _chat(client)
    base = f"/api/agent/sessions/{sid}/queue"
    _send(client, sid, "work")
    _wait(lambda: turns.prompts == ["work"], "turn")
    item = _queue(client, sid, "x")["item"]
    # the registry knows no run yet (a turn counted as started, not registered)
    monkeypatch.setattr(RunRegistry, "steer", lambda self, key, text: "none")
    assert client.post(f"{base}/{item['id']}/steer").json() == {"status": "queued", "mode": "live"}
    turns.gate("work").set()
    _wait(lambda: "x" in turns.prompts, "ran after the turn")
    turns.gate("x").set()


def test_a_held_session_or_a_lost_skill_keeps_the_message(
    client: TestClient, turns: Turns, monkeypatch: pytest.MonkeyPatch
) -> None:
    sid = _chat(client)
    base = f"/api/agent/sessions/{sid}/queue"
    _send(client, sid, "work")
    _wait(lambda: turns.prompts == ["work"], "turn")
    _queue(client, sid, "held one")
    HELD["why"] = "A terminal holds this chat."
    turns.gate("work").set()
    _wait(lambda: not client.get(base).json()["running"], "turn over")
    assert turns.prompts == ["work"]  # not started: still queued
    assert [i["prompt"] for i in client.get(base).json()["queue"]] == ["held one"]
    # Steer on an idle chat that is held: it stays queued too
    item = client.get(base).json()["queue"][0]
    res = client.post(f"{base}/{item['id']}/steer").json()
    assert res == {"status": "queued", "mode": "live"}
    assert len(client.get(base).json()["queue"]) == 1
    # the terminal is closed: now a skill has gone
    HELD["why"] = ""
    from leafgit.skills_manager import SkillsManager

    def lost(self: Any, refs: Any) -> Any:
        raise FileNotFoundError("gone")

    monkeypatch.setattr(SkillsManager, "turn_context", lost)
    res = client.post(f"{base}/{item['id']}/steer").json()
    assert res["status"] == "queued" and turns.prompts == ["work"]
    monkeypatch.undo()
    monkeypatch.setattr(agent_runner, "run_agent", turns)
    assert client.post(f"{base}/{item['id']}/steer").json()["status"] == "started"
    _wait(lambda: "held one" in turns.prompts, "it ran")
    turns.gate("held one").set()


def test_a_deleted_chat_drops_its_queued_message(
    client: TestClient, turns: Turns, monkeypatch: pytest.MonkeyPatch
) -> None:
    from leafgit.agent_sessions import AgentSessionStore

    sid = _chat(client)
    _send(client, sid, "work")
    _wait(lambda: turns.prompts == ["work"], "turn")
    _queue(client, sid, "orphan")
    monkeypatch.setattr(AgentSessionStore, "get_session_detail", lambda self, key: None)
    turns.gate("work").set()
    time.sleep(0.5)
    assert turns.prompts == ["work"]


def test_a_failure_while_starting_the_next_message_is_logged(
    client: TestClient, turns: Turns, monkeypatch: pytest.MonkeyPatch
) -> None:
    from leafgit.chat_queue import ChatQueue as Store

    sid = _chat(client)
    _send(client, sid, "work")
    _wait(lambda: turns.prompts == ["work"], "turn")
    _queue(client, sid, "next")

    def broken(self: Any, key: Any) -> Any:
        raise OSError("disk")

    monkeypatch.setattr(Store, "first", broken)
    turns.gate("work").set()
    _wait(lambda: len(_messages(client, sid)) == 2, "the reply of the first turn")
    time.sleep(0.2)
    assert turns.prompts == ["work"]


def test_the_next_message_waits_when_another_turn_began(client: TestClient, turns: Turns) -> None:
    """Two turns at once (two tabs): the queue never starts a third process on the session."""
    sid = _chat(client)
    base = f"/api/agent/sessions/{sid}/queue"
    _send(client, sid, "work")
    _wait(lambda: turns.prompts == ["work"], "turn")
    _send(client, sid, "work two")  # a second tab dispatched too: it waits for the chat lock
    _queue(client, sid, "queued")
    turns.gate("work").set()
    _wait(lambda: "work two" in turns.prompts, "second dispatch")
    time.sleep(0.2)
    assert "queued" not in turns.prompts  # still behind the running turn
    assert len(client.get(base).json()["queue"]) == 1
    turns.gate("work two").set()
    _wait(lambda: "queued" in turns.prompts, "its turn came")
    turns.gate("queued").set()


class SlowToStop(Turns):
    """An agent that needs a moment to end after Stop, as a real process does."""

    def __call__(self, provider: str, prompt: str, cwd: Path, **kwargs: Any) -> str:
        reply = super().__call__(provider, prompt, cwd, **kwargs)
        if "stopped" in reply:
            time.sleep(0.6)
        return reply


def test_two_steers_in_a_row_both_arrive(
    client: TestClient, turns: Turns, monkeypatch: pytest.MonkeyPatch, config_dir: Path
) -> None:
    slow = SlowToStop()
    monkeypatch.setattr(agent_runner, "run_agent", slow)
    sid = _chat(client, "codex")
    _send(client, sid, "work", "codex")
    _wait(lambda: slow.prompts == ["work"], "turn")
    items = [_queue(client, sid, p, "codex")["item"] for p in ("waits", "steer one", "steer two")]
    base = f"/api/agent/sessions/{sid}/queue"
    for item in items[1:]:
        assert client.post(f"{base}/{item['id']}/steer").json()["status"] == "steered"
        # A server that is killed now must not take the message with it.
        assert item["id"] in [i["id"] for i in ChatQueue(config_dir).list(sid)]
    slow.released = True
    _wait(lambda: len(slow.prompts) == 4, "every message ran")
    assert slow.prompts == ["work", "steer one", "steer two", "waits"]
    _wait(lambda: not client.get(base).json()["running"], "over")
    assert client.get(base).json()["queue"] == []


def test_a_message_that_cannot_start_stays_in_a_full_queue(
    client: TestClient, turns: Turns, monkeypatch: pytest.MonkeyPatch
) -> None:
    from leafgit.agent_sessions import AgentSessionStore

    sid = _chat(client)
    base = f"/api/agent/sessions/{sid}/queue"
    _send(client, sid, "work")
    _wait(lambda: turns.prompts == ["work"], "turn")
    _queue(client, sid, "next")
    stored = AgentSessionStore.add_message

    def broken(self: Any, key: Any, role: str, *args: Any, **more: Any) -> Any:
        if role == "user":
            raise OSError("disk")
        return stored(self, key, role, *args, **more)

    monkeypatch.setattr(AgentSessionStore, "add_message", broken)
    turns.gate("work").set()
    _wait(lambda: not client.get(base).json()["running"], "turn over")
    time.sleep(0.2)
    assert [i["prompt"] for i in client.get(base).json()["queue"]] == ["next"]


def test_stop_reaches_the_turn_that_runs_when_another_waits(
    client: TestClient, turns: Turns
) -> None:
    sid = _chat(client)
    _send(client, sid, "work")
    _wait(lambda: turns.prompts == ["work"], "turn")
    _send(client, sid, "from another tab")
    time.sleep(0.2)
    assert client.post(f"/api/agent/sessions/{sid}/stop").json()["stopped"]
    base = f"/api/agent/sessions/{sid}/queue"
    _wait(lambda: not client.get(base).json()["running"], "both over")
