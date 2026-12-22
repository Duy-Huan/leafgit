"""The Web UI runs the agent CLI itself: chat replies and selection edits."""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from leafgit import agent_runner
from leafgit.agent_runner import AgentError, edit_prompt, parse_edit_reply, run_agent
from leafgit.registry import ProjectRegistry
from leafgit.scoped_edit import ScopedEditStore
from leafgit.web.app import create_app

Fake = Callable[[str, str], Path]


@pytest.fixture
def fake_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Fake:
    """Install a fake claude / agy / codex; each run appends its argv to <name>.log."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setenv("LEAFGIT_AUTH_TOKEN", "")

    def install(name: str, body: str) -> Path:
        log = tmp_path / f"{name}.log"
        script = bin_dir / name
        script.write_text(
            f"#!{sys.executable}\nimport json, os, sys\n"
            f"with open({str(log)!r}, 'a') as fp:\n"
            "    fp.write(json.dumps(sys.argv[1:]) + '\\n')\n"
            f"{body}\n",
            encoding="utf-8",
        )
        script.chmod(0o755)
        return log

    return install


def _calls(log: Path) -> list[list[str]]:
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def test_claude_chat_resumes_or_starts_its_conversation(fake_cli: Fake, tmp_path: Path) -> None:
    log = fake_cli(
        "claude",
        "if '--resume' in sys.argv:\n    sys.exit('No conversation found with that id')\n"
        "print('hello', os.environ.get('LEAFGIT_AUTH_TOKEN'))",
    )
    uid = "0" * 31 + "1"
    assert run_agent("claude", "-x hi", tmp_path, session_uid=uid, model="m1") == "hello None"
    first, second = _calls(log)
    assert "--resume" in first and "--session-id" in second
    assert second[-2:] == ["--session-id", "00000000-0000-0000-0000-000000000001"]
    assert "-x hi" not in second and second[1:3] == ["--model", "m1"]
    run_agent("claude", "hi", tmp_path, session_uid="not-a-uuid", model="--evil")
    assert _calls(log)[-1] == [
        "-p",
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-partial-messages",
        "--replay-user-messages",
    ]


def test_claude_text_only_has_no_tools(fake_cli: Fake, tmp_path: Path) -> None:
    log = fake_cli("claude", "print('ok')")
    run_agent("claude", "p", tmp_path, mode="text")
    argv = _calls(log)[0]
    assert argv[argv.index("--tools") + 1] == "" and "--strict-mcp-config" in argv


def test_codex_and_agy(fake_cli: Fake, tmp_path: Path) -> None:
    codex = fake_cli("codex", "print('from codex')")
    assert run_agent("codex", "p", tmp_path, mode="text") == "from codex"
    assert _calls(codex)[0] == ["exec", "--sandbox", "read-only", "--", "p"]

    agy = fake_cli("agy", "print(json.dumps({'response': 'from agy', 'conversation_id': 'c1'}))")
    known: dict[str, str] = {}
    for _ in range(2):
        reply = run_agent("antigravity", "p", tmp_path, session_uid="s", conversations=known)
        assert reply == "from agy"
    assert _calls(agy)[1][-2:] == ["--conversation", "c1"]
    run_agent("agy", "p", tmp_path, mode="text")
    assert "--sandbox" in _calls(agy)[-1]

    fake_cli("agy", "print('plain text')")
    assert run_agent("agy", "p", tmp_path) == "plain text"


def test_failures_say_why(fake_cli: Fake, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(AgentError, match="Unknown agent"):
        run_agent("rm", "p", tmp_path)
    with pytest.raises(AgentError, match="not on the server's PATH"):
        run_agent("claude", "p", tmp_path)
    fake_cli("claude", "sys.exit('please sign in')")
    with pytest.raises(AgentError, match="please sign in"):
        run_agent("claude", "p", tmp_path)
    fake_cli("claude", "pass")
    with pytest.raises(AgentError, match="empty reply"):
        run_agent("claude", "p", tmp_path)
    fake_cli("claude", "import time\ntime.sleep(30)")
    with pytest.raises(AgentError, match="did not answer"):
        run_agent("claude", "p", tmp_path, timeout=1)

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise PermissionError("denied")

    monkeypatch.setattr(agent_runner.subprocess, "Popen", refuse)
    with pytest.raises(AgentError, match="Could not start"):
        run_agent("claude", "p", tmp_path)


def test_edit_prompt_and_reply() -> None:
    task = {
        "file_path": "main.tex",
        "start_line": 1,
        "end_line": 1,
        "original_latex": "a {b}",
        "instruction": "fix",
        "history": [
            {"instruction": "one", "proposed_latex": "A", "explanation": "n1"},
            {"instruction": "why?", "proposed_latex": None, "explanation": "n2"},
        ],
    }
    prompt = edit_prompt(task)
    assert "a {b}" in prompt and "Your proposal:\nA" in prompt and "n2" in prompt
    assert "Earlier turns" not in edit_prompt({**task, "history": []})
    assert parse_edit_reply("<replacement>\n  x\n</replacement>\n<note> y </note>") == ("  x", "y")
    assert parse_edit_reply("<replacement>x</replacement>") == ("x", "")
    assert parse_edit_reply("<note>just an answer</note>") == (None, "just an answer")
    assert parse_edit_reply("no tags at all") == (None, "no tags at all")


def _client(config_dir: Path, repo: Path) -> TestClient:
    registry = ProjectRegistry(config_dir=config_dir)
    registry.add_project(name="paper", local_path=repo, overleaf_id="local_only")
    registry.set_active("paper")
    return TestClient(create_app(config_dir=config_dir))


def _until(check: Callable[[], Any]) -> Any:
    for _ in range(500):
        if found := check():
            return found
        time.sleep(0.02)
    raise AssertionError("the agent turn did not finish")


def _replies(client: TestClient, sid: int) -> list[str]:
    messages = client.get(f"/api/agent/sessions/{sid}").json()["messages"]
    return [m["content"] for m in messages if m["role"] == "assistant"]


def test_chat_reply_lands_in_the_session(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers: list[Any] = ["the answer", AgentError("not signed in")]

    def fake_run(*_args: Any, **_kwargs: Any) -> str:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return str(answer)

    monkeypatch.setattr(agent_runner, "run_agent", fake_run)
    with _client(config_dir, sample_git_repo) as client:
        sid = client.post(
            "/api/agent/sessions",
            json={
                "agent_name": "claude",
                "session_title": "t",
                "user_intent": "",
                "agent_response_summary": "",
            },
        )
        sid = sid.json()["id"]
        body = {"prompt": "hi", "run": True, "session_id": sid}
        assert client.post("/api/remote-sync/dispatch", json=body).json()["running"]
        assert _until(lambda: _replies(client, sid)) == ["the answer"]
        client.post("/api/remote-sync/dispatch", json=body)
        assert "not signed in" in _until(lambda: _replies(client, sid)[1:])[0]
        for missing in (None, 999):
            refused = client.post("/api/remote-sync/dispatch", json={**body, "session_id": missing})
            assert refused.status_code == 404
        assert client.get("/api/remote-sync/pending").json()["count"] == 0  # nothing queued


def test_selection_edit_proposes_refines_and_applies(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = sample_git_repo / "main.tex"
    source.write_text("one\ntwo\nthree\n", encoding="utf-8")
    answers: list[Any] = [
        "<replacement>TWO</replacement><note>capitals</note>",
        "<replacement>Two</replacement>",
        "<note>it is a number</note>",
        "<replacement>two</replacement>",
        AgentError("no quota"),
    ]
    prompts: list[str] = []

    def fake_run(_provider: str, prompt: str, _cwd: Path, **kwargs: Any) -> str:
        assert kwargs["mode"] == "text"
        prompts.append(prompt)
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return str(answer)

    monkeypatch.setattr(agent_runner, "run_agent", fake_run)
    store = ScopedEditStore(sample_git_repo)

    with _client(config_dir, sample_git_repo) as client:

        def ask(instruction: str, previous: str = "") -> Any:
            res = client.post(
                "/api/ide/scoped-edit/request",
                json={
                    "file_path": "main.tex",
                    "start_line": 2,
                    "end_line": 2,
                    "instruction": instruction,
                    "run_agent": True,
                    "previous_edit_id": previous,
                },
            ).json()
            edit_id = res["task"]["edit_id"]
            done = _until(
                lambda: (
                    (t := store.get_task(edit_id))
                    and (t.status != "pending" or t.explanation or t.error)
                    and t
                )
            )
            _until(lambda: len(_replies(client, res["session_id"])) >= 5 - len(answers))
            return done

        first = ask("shout")
        assert (first.status, first.proposed_latex) == ("ready", "TWO")
        second = ask("calmer", previous=first.edit_id)
        assert second.proposed_latex == "Two" and "Your proposal:\nTWO" in prompts[-1]
        assert store.get_task(first.edit_id).status == "rejected"  # type: ignore[union-attr]
        assert source.read_text(encoding="utf-8") == "one\ntwo\nthree\n"

        question = ask("what is this?")
        assert (question.status, question.explanation) == ("pending", "it is a number")
        unchanged = ask("same")
        assert unchanged.explanation == "No change needed." and unchanged.proposed_latex is None
        failed = ask("again")
        assert failed.error == "no quota"

        client.post(f"/api/ide/scoped-edit/{second.edit_id}/reject")
        sid = client.get("/api/agent/sessions").json()["sessions"][0]["id"]
        shown = client.get(f"/api/agent/sessions/{sid}").json()["messages"]
        assert shown[0]["content"] == "✨ main.tex L2-L2: shout"


@pytest.mark.parametrize("meanwhile", ["rejected", "gone"])
def test_selection_edit_dropped_while_the_agent_works(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch, meanwhile: str
) -> None:
    (sample_git_repo / "main.tex").write_text("one\n", encoding="utf-8")
    store = ScopedEditStore(sample_git_repo)
    finished: list[bool] = []

    def fake_run(*_args: Any, **_kwargs: Any) -> str:
        edit_id = store.list_tasks()[0].edit_id
        finished.append(True)
        if meanwhile == "gone":
            store.store_path.write_text("[]", encoding="utf-8")
            raise AgentError("late")
        store.reject_task(edit_id)
        return "<replacement>ONE</replacement>"

    monkeypatch.setattr(agent_runner, "run_agent", fake_run)
    with _client(config_dir, sample_git_repo) as client:
        body = {"file_path": "main.tex", "start_line": 1, "end_line": 1, "instruction": "x"}
        res = client.post("/api/ide/scoped-edit/request", json={**body, "run_agent": True}).json()
        _until(lambda: finished)
        time.sleep(0.2)
        assert _replies(client, res["session_id"]) == []
    task = store.get_task(res["task"]["edit_id"])
    assert task is None or (task.status, task.proposed_latex) == ("rejected", None)
