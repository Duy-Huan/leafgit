"""`?` and `!` chips on a message queued while the agent runs (1.31.0): kept, shown, read live."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_chat_queue import Turns, _chat, _messages, _queue, _send, _wait, client, turns  # noqa: F401

from leafgit import agent_runner
from leafgit.issues import IssueStore

TICKET = {"kind": "ticket", "id": "REV-001"}


@pytest.fixture
def system_prompts(monkeypatch: pytest.MonkeyPatch, turns: Turns) -> list[str]:  # noqa: F811
    seen: list[str] = []

    def spy(provider: str, prompt: str, cwd: Path, **kwargs: Any) -> str:
        seen.append(str(kwargs.get("system_prompt") or ""))
        return turns(provider, prompt, cwd, **kwargs)

    monkeypatch.setattr(agent_runner, "run_agent", spy)
    return seen


def _ticket(repo: Path) -> None:
    IssueStore(repo).create("Reviewer 2 - Comment 4", "figure", "main.tex", "Make the legend big.")


def test_a_queued_message_keeps_its_refs_and_they_reach_its_turn(
    client: TestClient,  # noqa: F811
    turns: Turns,  # noqa: F811
    system_prompts: list[str],
    sample_git_repo: Path,
) -> None:
    _ticket(sample_git_repo)
    IssueStore(sample_git_repo).set_guidance("REV-001", "Use 14 pt.")
    sid = _chat(client)
    _send(client, sid, "work")
    _wait(lambda: turns.prompts == ["work"], "turn")
    queued = _queue(client, sid, "and this", refs=[TICKET])
    assert queued["item"]["refs"] == [TICKET]
    turns.gate("work").set()
    _wait(lambda: "and this" in turns.prompts, "the queued message ran")
    turns.gate("and this").set()
    assert "Make the legend big." in system_prompts[-1]
    assert "Use 14 pt." in system_prompts[-1]
    assert "leafgit_issue_submit_fix" in system_prompts[-1]
    _wait(lambda: any(m["content"] == "🎫 REV-001\nand this" for m in _messages(client, sid)))


def test_a_ref_that_is_gone_is_refused_nowhere_but_not_sent(
    client: TestClient,  # noqa: F811
    turns: Turns,  # noqa: F811
    system_prompts: list[str],
) -> None:
    sid = _chat(client)
    _send(client, sid, "work")
    _wait(lambda: turns.prompts == ["work"], "turn")
    _queue(client, sid, "ghost", refs=[{"kind": "review", "id": "NOPE-C1"}])
    turns.gate("work").set()
    _wait(lambda: "ghost" in turns.prompts, "it ran")
    turns.gate("ghost").set()
    assert "Attached references" not in system_prompts[-1]


def test_a_steered_message_carries_the_refs_on_its_line(
    client: TestClient,  # noqa: F811
    turns: Turns,  # noqa: F811
    sample_git_repo: Path,
) -> None:
    _ticket(sample_git_repo)
    sid = _chat(client)
    _send(client, sid, "work")
    _wait(lambda: turns.prompts == ["work"], "turn")
    item = _queue(client, sid, "look here", refs=[TICKET])["item"]
    res = client.post(f"/api/agent/sessions/{sid}/queue/{item['id']}/steer").json()
    assert res == {"status": "steered", "mode": "live"}
    live = turns.lives[0]
    assert live is not None
    line = live._steers[0]
    assert "Make the legend big." in line and line.endswith("look here")
    assert _messages(client, sid)[-1]["content"] == "🎫 REV-001\nlook here"
    turns.gate("work").set()


def test_a_bad_ref_in_the_queue_is_refused(client: TestClient) -> None:  # noqa: F811
    sid = _chat(client)
    res = client.post(
        f"/api/agent/sessions/{sid}/queue",
        json={"prompt": "x", "provider": "claude", "refs": [{"kind": "note", "id": "x"}]},
    )
    assert res.status_code == 422
