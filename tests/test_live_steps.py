"""Live tool steps in the chat: their matching, and the diff of each file an edit changed."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from leafgit import agent_runner, chat_changes
from leafgit.agent_stream import AgentEvent
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app


def test_live_diffs_show_only_changed_files_of_the_paper(
    sample_git_repo: Path, tmp_path: Path
) -> None:
    repo = sample_git_repo
    (repo / "same.tex").write_text("same\n", encoding="utf-8")
    (repo / "binary.dat").write_bytes(b"\xff\xfe\x00")
    (repo / "huge.dat").write_bytes(b"x" * (chat_changes.MAX_FILE + 1))
    (repo / "long.tex").write_text("a\n", encoding="utf-8")
    (repo / "locked.tex").write_text("a\n", encoding="utf-8")
    before = chat_changes.snapshot(repo)

    (repo / "main.tex").write_text("new line\n", encoding="utf-8")
    (repo / "added.tex").write_text("one\ntwo\n", encoding="utf-8")
    (repo / "binary.dat").write_bytes(b"\xfe\xff\x01")
    (repo / "huge.dat").write_bytes(b"y" * (chat_changes.MAX_FILE + 2))
    (repo / "long.tex").write_text("\n".join(f"line {i}" for i in range(500)), encoding="utf-8")
    (repo / "locked.tex").write_text("b\n", encoding="utf-8")
    outside = tmp_path / "outside.tex"
    outside.write_text("x", encoding="utf-8")
    (repo / ".leafgit").mkdir(exist_ok=True)
    (repo / ".leafgit" / "state.json").write_text("{}", encoding="utf-8")
    (repo / "locked.tex").chmod(0)
    try:
        paths = [
            "main.tex",
            str(repo / "main.tex"),  # an absolute path, and twice
            "same.tex",
            "added.tex",
            "binary.dat",
            "huge.dat",
            "long.tex",
            "locked.tex",
            "gone.tex",
            ".leafgit/state.json",
            str(outside),
            "../outside.tex",
        ]
        diffs = {d["path"]: d for d in chat_changes.live_diffs(repo, before, paths)}
    finally:
        (repo / "locked.tex").chmod(0o644)

    # a file that cannot be read is skipped; so are the unchanged, the missing and the foreign
    expected = {"main.tex", "added.tex", "binary.dat", "huge.dat", "long.tex"}
    if os.geteuid() == 0:  # root reads a file of mode 0
        expected.add("locked.tex")
    assert set(diffs) == expected
    assert diffs["main.tex"]["added"] == 1 and diffs["main.tex"]["removed"] >= 1
    assert "+new line" in diffs["main.tex"]["diff"]
    assert diffs["added.tex"]["removed"] == 0 and diffs["added.tex"]["added"] == 2
    assert "binary file" in diffs["binary.dat"]["diff"]
    assert "large file" in diffs["huge.dat"]["diff"]
    long_lines = diffs["long.tex"]["diff"].splitlines()
    assert len(long_lines) == chat_changes.LIVE_DIFF_LINES + 1
    assert long_lines[-1].startswith("…") and diffs["long.tex"]["added"] > 200


def test_live_diffs_without_a_snapshot_are_empty(tmp_path: Path) -> None:
    assert chat_changes.live_diffs(tmp_path, None, ["main.tex"]) == []


def test_steps_are_matched_by_id_then_index_then_the_last_running_one() -> None:
    steps: list[dict[str, Any]] = []
    track = chat_changes.track_step
    # Claude: announced without its input, named by the update, closed by id
    first = track(steps, "tool_use", "Edit", {"id": "t1", "paths": []})
    track(steps, "tool_use", "Bash · ls", {"id": "t2"})
    again = track(
        steps, "tool_use", "Edit · intro.tex", {"id": "t1", "update": True, "paths": ["intro.tex"]}
    )
    assert again is first and len(steps) == 2 and first["label"] == "Edit · intro.tex"
    done = track(steps, "tool_result", "Edit · intro.tex", {"id": "t1", "paths": ["intro.tex"]})
    assert done is first and first["status"] == "done" and steps[1]["status"] == "running"
    # an update for a tool never announced is a new step
    track(steps, "tool_use", "Read · a.tex", {"id": "t3", "update": True})
    assert len(steps) == 3
    # agy: by step_index; a bare word never replaces the label
    track(steps, "tool_use", "View · b.tex", {"step_index": 4})
    track(steps, "tool_use", "View · c.tex", {"step_index": 5})
    ended = track(steps, "tool_result", "ok", {"step_index": 4})
    assert ended["label"] == "View · b.tex" and ended["status"] == "done"
    # no id and no index: the last running step; a failure keeps its excerpt
    failed = track(steps, "tool_result", "error", {"is_error": True, "error": "boom"})
    assert failed["label"] == "View · c.tex"
    assert failed["status"] == "error" and failed["error"] == "boom"
    # a result nobody announced is shown as a finished step
    late = track(steps, "tool_result", "Grep · x", {"id": "zz"})
    assert late["status"] == "done" and late["label"] == "Grep · x"
    # an id that is closed is not reopened: the last running step takes it
    track(steps, "tool_result", "Bash · ls", {"id": "t1"})
    assert steps[1]["status"] == "done"


def test_step_files_are_named_from_the_workspace(tmp_path: Path) -> None:
    real = tmp_path / "real"
    (real / "sections").mkdir(parents=True)
    link = tmp_path / "link"
    link.symlink_to(real)
    text, paths = chat_changes.relative_step(
        "Edit · chat-1/sections/a.tex, y/z/other.tex, b.tex",
        [str(link / "worktrees/chat-1/sections/a.tex"), "/x/y/z/other.tex", "b.tex"],
        link / "worktrees" / "chat-1",
    )
    assert paths == ["sections/a.tex", "/x/y/z/other.tex", "b.tex"]
    assert text == "Edit · sections/a.tex, y/z/other.tex, b.tex"
    # the agent reports the real folder behind a link the workspace is reached by
    text, paths = chat_changes.relative_step(
        "Edit · real/sections/a.tex", [str(real / "sections" / "a.tex")], link
    )
    assert (text, paths) == ("Edit · sections/a.tex", ["sections/a.tex"])


def _paper(config_dir: Path, repo: Path) -> None:
    registry = ProjectRegistry(config_dir=config_dir)
    registry.add_project(name="paper", local_path=repo, overleaf_id="local_only")
    registry.set_active("paper")


def _chat_turn(client: TestClient, prompt: str) -> dict[str, Any]:
    sid = client.post(
        "/api/agent/sessions",
        json={
            "agent_name": "claude",
            "session_title": "t",
            "user_intent": "",
            "agent_response_summary": "",
        },
    ).json()["id"]
    client.post(
        "/api/remote-sync/dispatch", json={"prompt": prompt, "run": True, "session_id": sid}
    )
    for _ in range(500):
        messages = client.get(f"/api/agent/sessions/{sid}").json()["messages"]
        if messages:
            return dict(messages[-1])
        time.sleep(0.02)
    raise AssertionError("no reply")


def test_chat_turn_streams_each_edit_with_its_diff(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    published: list[AgentEvent] = []

    def fake_run(_provider: str, _prompt: str, cwd: Path, **kwargs: Any) -> str:
        emit = kwargs["on_event"]

        def send(kind: str, text: str, **meta: Any) -> None:
            event = AgentEvent(kind, text, meta=meta)
            emit(event)
            published.append(event)

        send("tool_use", "Edit", id="t1", tool="Edit", paths=[])
        send("tool_use", "Edit · main.tex", id="t1", tool="Edit", paths=["main.tex"], update=True)
        (cwd / "main.tex").write_text("edited live\n", encoding="utf-8")
        send("tool_result", "Edit · main.tex", id="t1", tool="Edit", paths=["main.tex"])
        send("tool_use", "Edit · nothing.tex", id="t2", paths=["nothing.tex"])
        send(
            "tool_result",
            "Edit · nothing.tex",
            id="t2",
            paths=["nothing.tex"],
            is_error=True,
            error="no such file",
        )
        send("tool_use", "Bash · false", id="t3", paths=[])
        send("tool_result", "Bash · false", id="t3", paths=[], is_error=True, error="exit 1")
        return "done"

    monkeypatch.setattr(agent_runner, "run_agent", fake_run)
    _paper(config_dir, sample_git_repo)
    with TestClient(create_app(config_dir=config_dir)) as client:
        message = _chat_turn(client, "edit main")
    steps = next(a for a in message["attachments"] if a.get("kind") == "process_steps")["steps"]
    assert [(s["label"], s["status"]) for s in steps] == [
        ("Edit · main.tex", "done"),
        ("Edit · nothing.tex", "error"),
        ("Bash · false", "error"),
    ]
    diff = steps[0]["diffs"][0]
    assert diff["path"] == "main.tex" and diff["added"] == 1 and "+edited live" in diff["diff"]
    assert steps[1]["error"] == "no such file" and "diffs" not in steps[1]
    assert steps[2]["error"] == "exit 1"
    # what the page was sent for the finished edit carries the same diff
    result = next(e for e in published if e.kind == "tool_result")
    assert result.meta["diffs"][0]["path"] == "main.tex"
    assert "diffs" not in published[0].meta


def test_chat_turn_without_git_sends_no_diff(
    config_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "plain"
    folder.mkdir()
    (folder / "main.tex").write_text("a\n", encoding="utf-8")
    seen: list[AgentEvent] = []

    def fake_run(_provider: str, _prompt: str, cwd: Path, **kwargs: Any) -> str:
        (cwd / "main.tex").write_text("b\n", encoding="utf-8")
        event = AgentEvent(
            "tool_result", "Edit · main.tex", meta={"id": "t", "paths": ["main.tex"]}
        )
        kwargs["on_event"](event)
        seen.append(event)
        return "done"

    monkeypatch.setattr(agent_runner, "run_agent", fake_run)
    _paper(config_dir, folder)
    with TestClient(create_app(config_dir=config_dir)) as client:
        message = _chat_turn(client, "edit main")
    steps = next(a for a in message["attachments"] if a.get("kind") == "process_steps")["steps"]
    assert steps == [{"label": "Edit · main.tex", "status": "done", "paths": ["main.tex"]}]
    assert "diffs" not in seen[0].meta


def test_tool_step_labels() -> None:
    from leafgit.agent_stream import tool_step

    assert tool_step("Edit", None) == ("Edit", [])
    assert tool_step("Edit", {"other": 1}) == ("Edit", [])
    assert tool_step("", {}) == ("tool", [])
    assert tool_step("Edit", {"file_path": "/a/b/c/d.tex"}) == (
        "Edit · b/c/d.tex",
        ["/a/b/c/d.tex"],
    )
    label, paths = tool_step(
        "MultiEdit", {"edits": [{"file_path": "a.tex"}, {"file_path": "a.tex"}, "x", {}]}
    )
    assert (label, paths) == ("MultiEdit · a.tex", ["a.tex"])
    assert tool_step("Bash", {"command": "latexmk   main.tex"}) == ("Bash · latexmk main.tex", [])
    long = tool_step("Bash", {"command": "x" * 100})[0]
    assert long == "Bash · " + "x" * 61 + "…"
    assert tool_step("mcp__leafgit__compile", {"command": "  "}) == ("leafgit · compile", [])


def test_codex_items_become_labelled_steps() -> None:
    import json

    from leafgit.agent_stream import StreamParser

    seen: list[AgentEvent] = []
    parser = StreamParser("codex", on_event=seen.append)

    def feed(kind: str, item: dict[str, Any]) -> None:
        parser.feed_line(json.dumps({"type": kind, "item": item}))

    feed("item.started", {"id": "c1", "type": "command_execution", "command": "ls"})
    feed(
        "item.completed",
        {
            "id": "c1",
            "type": "command_execution",
            "command": "ls",
            "status": "failed",
            "aggregated_output": "no  such\ndir",
        },
    )
    feed(
        "item.completed",
        {
            "id": "f1",
            "type": "file_change",
            "status": "completed",
            "changes": [{"path": "/w/main.tex"}, "x", {}],
        },
    )
    feed("item.completed", {"id": "f2", "type": "file_change", "changes": "none"})
    feed(
        "item.started",
        {
            "id": "m1",
            "type": "mcp_tool_call",
            "server": "leafgit",
            "tool": "compile",
            "arguments": {"query": "q"},
        },
    )
    feed(
        "item.completed",
        {
            "id": "m1",
            "type": "mcp_tool_call",
            "server": "leafgit",
            "tool": "compile",
            "status": "declined",
        },
    )
    feed(
        "item.completed",
        {
            "id": "m2",
            "type": "mcp_tool_call",
            "name": "n",
            "arguments": "raw",
            "status": "completed",
        },
    )
    feed("item.completed", {"id": "b2", "type": "command_execution", "status": "failed"})
    done = [e for e in seen if e.kind == "tool_result"]
    assert [e.text for e in done] == [
        "Bash · ls",
        "Edit · /w/main.tex",
        "Edit",
        "leafgit · compile · q",
        "n",
        "Bash",
    ]
    assert done[0].meta["is_error"] and done[0].meta["error"] == "no such dir"
    assert done[1].meta["paths"] == ["/w/main.tex"] and not done[1].meta["is_error"]
    assert done[3].meta["is_error"] and done[3].meta["error"] == "declined"
    assert done[5].meta["error"] == "failed"


def test_claude_error_text_may_come_as_blocks() -> None:
    import json

    from leafgit.agent_stream import StreamParser

    seen: list[AgentEvent] = []
    parser = StreamParser("claude", on_event=seen.append)
    block = {"type": "tool_use", "id": "t", "name": "Edit", "input": {"file_path": "a.tex"}}
    parser.feed_line(json.dumps({"type": "assistant", "message": {"content": [block]}}))
    result = {
        "type": "tool_result",
        "tool_use_id": "t",
        "is_error": True,
        "content": [{"type": "text", "text": "not  found"}, "x"],
    }
    parser.feed_line(json.dumps({"type": "user", "message": {"content": [result]}}))
    done = [e for e in seen if e.kind == "tool_result"][0]
    assert done.text == "Edit · a.tex" and done.meta["error"] == "not found"
