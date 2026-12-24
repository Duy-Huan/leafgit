"""/remote-control, /leafgit-remote and the other interactive commands, in a chat's terminal."""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from leafgit import chat_terminal as term
from leafgit.agent_runner import AgentError, run_agent
from leafgit.agent_sessions import AgentSessionStore
from leafgit.registry import ProjectRegistry
from leafgit.web import chat_terminal_routes, pty_manager
from leafgit.web.app import create_app
from leafgit.web.pty_manager import PtyManager, PtySession

_find_tmux = pty_manager.find_tmux  # before conftest hides tmux
FAKE_TUI = Path(__file__).parent / "fake_tui.py"
UID = "0" * 31 + "1"

# Input boxes as claude 2.1.337, codex-cli 0.172.0 and agy 1.5.26 draw them (tmux capture -e).
CLAUDE_IDLE = "────\n\x1b[39m❯\xa0\x1b[7m \x1b[0m\n────\n  ? for shortcuts"
CODEX_IDLE = "\x1b[1m›\x1b[0m \x1b[2mAsk Codex to do anything\x1b[0m\n  model default"
AGY_IDLE = "────\n\x1b[94m>\x1b[39m\n────\n? for shortcuts"
URL = "https://claude.ai/code/session_FAKE123"
ACTIVE = f"/remote-control is active · Continue here, on your phone, or at {URL}"


@pytest.mark.parametrize("screen", [CLAUDE_IDLE, CODEX_IDLE, AGY_IDLE, "│ > │"])
def test_an_empty_input_box_is_ready(screen: str) -> None:
    assert term.ready_for_command(screen)


@pytest.mark.parametrize(
    "screen",
    [
        "$ ",  # a shell
        "❯ half a question",
        "\x1b[39m❯ y\x1b[7m \x1b[0m",
        "* Thinking (esc to interrupt)\n❯ ",
        "Generating  esc to cancel\n>",
        "Do you want to proceed?\n❯ 1. Yes\n  2. No",
        "❯ \n" + "output\n" * 20,
    ],
)
def test_anything_else_is_not(screen: str) -> None:
    assert not term.ready_for_command(screen)


def test_plain_text_skips_colours_and_links() -> None:
    link = "\x1b]8;;https://x\x1b\\text\x1b]8;;\x07"
    assert term.plain_text(link) == "text"
    coloured = "\x1b[38;5;2ma\x1b[38;2;1;2;7mb\x1b[48:5:7mc\x1b[2md\ne\x1b[22mf\x1b[7mg\x1b[27mh"
    assert term.plain_text(coloured) == "abcd\nefgh"
    assert term.plain_text(coloured, typed_only=True) == "abc\nfh"


def test_remote_url_only_when_announced_and_still_on() -> None:
    assert term.remote_url(ACTIVE) == URL
    agy = "Remote Control is on: https://antigravity.google/remote/abc."
    assert term.remote_url(agy) == "https://antigravity.google/remote/abc"
    assert term.remote_url(f"The paper cites {URL}") == ""
    assert term.remote_url("Remote Control: https://antigravity.google/docs/cli.md") == ""
    assert term.remote_url(f"{ACTIVE}\n/remote-control is no longer active.") == ""


@pytest.mark.parametrize(
    "said",
    [
        "∷ /remote-control needs a Claude subscription. This session uses ANTHROPIC_API_KEY.",
        "Error: You must be logged in to use Remote Control.",
        "  ⎿  Remote control is not enabled for your account.",
    ],
)
def test_the_cli_says_why_not(said: str) -> None:
    assert term.read_screen(f"{said}\n{CLAUDE_IDLE}")[0] == "error"


def test_read_screen_states() -> None:
    assert term.read_screen(ACTIVE) == ("connected", URL)
    assert term.read_screen(CLAUDE_IDLE, history=ACTIVE) == ("connected", URL)
    assert term.read_screen("Quick safety check: trust?")[0] == "needs_input"
    assert term.read_screen(CLAUDE_IDLE) == ("idle", "")
    assert term.read_screen("starting") == ("waiting", "")
    assert term.read_screen(f"{ACTIVE}\n{CLAUDE_IDLE}", remote=False) == ("idle", "")


def test_cli_args(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    sid = term.session_id_of(UID)
    assert sid == "00000000-0000-0000-0000-000000000001" and term.session_id_of("x") == ""
    assert term.cli_args("claude", sid, "My paper!", remote=True) == [
        "--session-id", sid, "--remote-control", "LeafGit-My-paper-",
    ]  # fmt: skip
    (tmp_path / "projects" / "p").mkdir(parents=True)
    (tmp_path / "projects" / "p" / f"{sid}.jsonl").write_text("{}")
    assert term.cli_args("claude", sid, "p", remote=False) == ["--resume", sid]
    assert term.cli_args("claude", "", "p", remote=False) == []
    assert term.cli_args("codex", "t1", "p", remote=False) == ["resume", "t1"]
    assert term.cli_args("agy", "c1", "p", remote=True) == [
        "--conversation",
        "c1",
        "--remote-control",
    ]
    assert term.cli_args("agy", "c1", "p", remote=False) == ["--conversation", "c1"]


def test_the_page_menu_lists_the_commands_the_server_types() -> None:
    page = (Path(term.__file__).parent / "web" / "static" / "index.html").read_text()
    menu = page.split("const NATIVE_SLASH_COMMANDS = {")[1].split("\n    };")[0]
    for provider, commands in term.COMMANDS.items():
        listed = menu.split(f"      {provider}: [")[1].split("],")[0]
        assert [line.split("'")[1] for line in listed.strip().splitlines()] == list(commands)


def test_native_session_ids_are_kept_per_chat_and_cli(tmp_path: Path) -> None:
    store = AgentSessionStore(tmp_path)
    chat = store.log_session("p", "codex", "t", "", "")
    store.set_native_session(chat.id, "codex", "thread")
    store.set_native_session(chat.id, "agy", "conv")
    store.set_native_session(999, "agy", "nobody")
    reopened = AgentSessionStore(tmp_path)
    assert reopened.native_session(chat.id, "codex") == "thread"
    assert reopened.native_session(chat.id, "agy") == "conv"
    assert reopened.native_session(chat.id, "claude") == "" == reopened.native_session(999, "agy")
    assert "native_sessions" not in reopened.get_session_detail(chat.id)["session"]


def test_an_older_database_gains_the_column(tmp_path: Path) -> None:
    chat = AgentSessionStore(tmp_path).log_session("p", "agy", "t", "", "")
    with sqlite3.connect(tmp_path / "agent_sessions.db") as conn:
        conn.execute("ALTER TABLE agent_sessions DROP COLUMN native_sessions")
    store = AgentSessionStore(tmp_path)
    store.set_native_session(chat.id, "agy", "conv")
    assert store.native_session(chat.id, "agy") == "conv"


# --- the headless chat turns of codex ---


def _codex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str) -> Path:
    log = tmp_path / "codex.log"
    script = tmp_path / "bin" / "codex"
    script.parent.mkdir()
    script.write_text(
        f"#!{sys.executable}\nimport json, sys\n"
        f"open({str(log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n{body}\n"
    )
    script.chmod(0o755)
    monkeypatch.setenv("PATH", str(script.parent))
    return log


def test_codex_keeps_one_thread_per_chat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log = _codex(
        tmp_path,
        monkeypatch,
        "if 'gone' in sys.argv: sys.exit('Error: no rollout found for thread id gone')\n"
        "print('not json')\nprint('[1]')\n"
        "print(json.dumps({'type': 'turn.started'}))\n"
        "print(json.dumps({'type': 'thread.started', 'thread_id': 'th1'}))\n"
        "print(json.dumps({'type': 'item.completed', 'item': "
        "{'type': 'agent_message', 'text': 'hi'}}))",
    )
    ids: dict[str, str] = {}
    assert run_agent("codex", "p", tmp_path, session_uid="u", conversations=ids) == "hi"
    assert ids == {"u": "th1"}
    run_agent("codex", "p", tmp_path, session_uid="u", conversations=ids)
    run_agent("codex", "p", tmp_path, session_uid="u", conversations=ids, mode="ask")
    ids["u"] = "gone"  # deleted in the CLI: a new thread, and the chat follows it
    assert run_agent("codex", "p", tmp_path, session_uid="u", conversations=ids) == "hi"
    assert ids == {"u": "th1"}
    assert run_agent("codex", "p", tmp_path) == "hi"  # nowhere to keep it
    calls = log.read_text().splitlines()
    assert '"exec", "--json", "--dangerously' not in calls[0] and '"--json", "--", "p"' in calls[0]
    assert calls[1].startswith('["exec", "resume", ') and '"th1", "--", "p"' in calls[1]
    assert 'sandbox_mode=\\"read-only\\"' in calls[2] and "--sandbox" not in calls[2]


def test_codex_errors_are_shown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _codex(
        tmp_path,
        monkeypatch,
        "print(json.dumps({'type': 'error', 'message': 'quota'}))\n"
        "print(json.dumps({'type': 'turn.failed', 'error': {'message': 'over'}}))\nsys.exit(1)",
    )
    with pytest.raises(AgentError, match="quota\nover"):
        run_agent("codex", "p", tmp_path)


# --- the routes ---


@pytest.fixture
def paper(config_dir: Path, sample_git_repo: Path, tmp_path: Path) -> Path:
    ProjectRegistry(config_dir=config_dir).add_project("paper", sample_git_repo, overleaf_id="")
    return sample_git_repo


@pytest.fixture
def clis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    bin_dir = tmp_path / "fake_clis"
    bin_dir.mkdir()
    for name in ("claude", "codex", "agy"):
        target = bin_dir / name
        target.write_text(f"#!{sys.executable}\n" + FAKE_TUI.read_text().split("\n", 1)[1])
        target.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude_home"))
    monkeypatch.delenv("FAKE_TUI", raising=False)
    monkeypatch.setattr(chat_terminal_routes, "TYPE_PAUSE", 0.05)
    return bin_dir


@pytest.fixture
def web(config_dir: Path, paper: Path, clis: Path) -> Iterator[TestClient]:
    with TestClient(create_app(config_dir=config_dir), base_url="http://localhost:8765") as client:
        yield client
        for session in client.get("/api/pty/sessions").json()["sessions"]:
            client.delete(f"/api/pty/sessions/{session['session_id']}")


def _until(check: Callable[[], Any]) -> Any:
    deadline = time.monotonic() + 20
    while not (found := check()):
        assert time.monotonic() < deadline
        time.sleep(0.05)
    return found


def _run(web: TestClient, command: str = "/remote-control", **body: Any) -> dict[str, Any]:
    res = web.post("/api/chat-terminal/run", json={"command": command, **body})
    assert res.status_code == 200, res.text
    return dict(res.json())


def _state(web: TestClient, started: dict[str, Any], wanted: str, provider: str = "claude") -> Any:
    query = {"chat_id": started["chat_id"], "provider": provider, "remote": started["remote"]}

    def check() -> Any:
        found = web.get("/api/chat-terminal/status", params=query).json()
        return found if found["state"] == wanted else None

    return _until(check)


def _chat(web: TestClient, agent: str = "claude") -> dict[str, Any]:
    body = {"agent_name": agent, "session_title": "t", "user_intent": ""}
    return dict(web.post("/api/agent/sessions", json={**body, "agent_response_summary": ""}).json())


def test_remote_control_starts_claude_and_binds_the_chat(web: TestClient, paper: Path) -> None:
    started = _run(web)
    assert started["state"] == "started" and started["pending"] == ""
    found = _state(web, started, "connected")
    assert found["url"] == URL
    session = web.get(f"/api/agent/sessions/{started['chat_id']}").json()["session"]
    assert session["remote_url"] == URL and session["agent_name"] == "claude"
    assert started["terminal"] == f"native_claude_{session['session_uid']}"
    assert URL in (paper / ".paper_materials/agent_sessions/active_remotes.json").read_text()
    # asked again: already on, nothing is typed
    again = _run(web, chat_id=started["chat_id"])
    assert again["state"] == "connected" or again["state"] == "busy"

    # one writer per session: the chat waits for the terminal
    prompt = {"provider": "claude", "prompt": "hi", "run": True, "session_id": started["chat_id"]}
    held = web.post("/api/remote-sync/dispatch", json=prompt)
    assert held.status_code == 409 and "open in the CLI Terminal" in held.json()["detail"]
    with web.websocket_connect(f"/ws/pty?cmd=claude&session_id={started['terminal']}") as ws:
        assert ws.receive_text()
    web.delete(f"/api/pty/sessions/{started['terminal']}")
    assert web.post("/api/remote-sync/dispatch", json=prompt).status_code == 200
    closed = web.get(
        "/api/chat-terminal/status", params={"chat_id": started["chat_id"], "provider": "claude"}
    )
    assert closed.json()["state"] == "ended"


def test_a_browser_cannot_start_a_native_terminal(web: TestClient) -> None:
    from starlette.websockets import WebSocketDisconnect

    with (
        pytest.raises(WebSocketDisconnect),
        web.websocket_connect("/ws/pty?cmd=claude&session_id=native_claude_x"),
    ):
        pass


@pytest.mark.parametrize("mode", ["exit", "refuse", "ask"])
def test_what_claude_says_is_passed_on(
    web: TestClient, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setenv("FAKE_TUI", mode)
    started = _run(web)
    wanted = {"exit": "ended", "refuse": "error", "ask": "needs_input"}[mode]
    found = _state(web, started, wanted)
    said = {"exit": "must be logged in", "refuse": "needs a Claude subscription", "ask": "question"}
    assert said[mode] in found["message"]
    if mode == "exit":  # the dead terminal still shows it, then a new one replaces it
        with web.websocket_connect(f"/ws/pty?cmd=claude&session_id={started['terminal']}") as ws:
            assert "logged in" in ws.receive_text()
        monkeypatch.setenv("FAKE_TUI", "")
        assert _run(web, chat_id=started["chat_id"])["state"] == "started"


def test_running_terminals_are_typed_into_only_when_ready(
    web: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = _run(web, "/model")
    assert started["pending"] == "/model" and not started["remote"]
    chat = started["chat_id"]
    # without tmux the screen cannot be seen: nothing is typed, and idle is never claimed
    assert "without tmux" in _run(web, "/model", chat_id=chat)["message"]
    with monkeypatch.context() as patch:
        patch.setattr(PtySession, "recent_output", lambda self: CLAUDE_IDLE)
        assert _state(web, started, "waiting")
    assert _run(web, "", chat_id=chat)["state"] == "open"

    screens = {"now": "❯ draft"}
    monkeypatch.setattr(PtySession, "screen", lambda self, history=False: screens["now"])
    monkeypatch.setattr(PtySession, "ended", lambda self: False)
    assert _run(web, "/model", chat_id=chat)["state"] == "busy"
    screens["now"] = CLAUDE_IDLE
    assert _run(web, "/model opus", chat_id=chat)["state"] == "sent"
    assert _state(web, started, "idle")
    assert "keeps resuming the old one" in _run(web, "/clear", chat_id=chat)["message"]
    assert _run(web, "/remote-control", chat_id=chat)["state"] == "sent"
    screens["now"] = ACTIVE
    for _ in range(2):  # the second time the chat already has the link
        assert _run(web, "/remote-control", chat_id=chat)["url"] == URL


def test_an_idle_terminal_gives_the_chat_back(
    web: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = _run(web, "/model")
    prompt = {"provider": "claude", "prompt": "hi", "run": True, "session_id": started["chat_id"]}
    screens: dict[str, str | None] = {"now": None}

    def held() -> bool:
        return web.post("/api/remote-sync/dispatch", json=prompt).status_code == 409

    def running() -> bool:
        listed = web.get("/api/pty/sessions").json()["sessions"]
        return any(s["session_id"] == started["terminal"] for s in listed)

    monkeypatch.setattr(PtySession, "screen", lambda self, history=False: screens["now"])
    # what cannot be seen, what is typed or running, and Remote Control stay the author's
    for screen in (None, "❯ a draft", f"{ACTIVE}\n{CLAUDE_IDLE}"):
        screens["now"] = screen
        assert held() and running(), screen
    screens["now"] = CLAUDE_IDLE
    assert not held() and not running()


def test_leafgit_remote_asks_before_installing(web: TestClient, paper: Path) -> None:
    asked = _run(web, "/leafgit-remote")
    assert asked["state"] == "needs_install" and not (paper / ".claude").exists()
    started = _run(web, "/leafgit-remote", install=True)
    assert started["state"] == "started" and "installed" in started["message"]
    hook = paper / ".paper_materials/agent_sessions/leafgit_hook_sync.py"
    assert "http://127.0.0.1:" in hook.read_text()
    assert _state(web, started, "connected")["url"] == URL
    web.delete(f"/api/pty/sessions/{started['terminal']}")
    assert _run(web, "/leafgit-remote", chat_id=started["chat_id"])["state"] == "started"


def test_agy_and_codex_use_their_own_session(web: TestClient, config_dir: Path) -> None:
    store = AgentSessionStore(config_dir)
    for provider in ("agy", "codex"):
        chat = _chat(web, provider)
        first = _run(web, "/model", provider=provider, chat_id=chat["id"])
        assert first["state"] == "needs_message" and provider in first["message"].lower()
        prompt = {"provider": provider, "prompt": "hi", "run": True, "session_id": chat["id"]}
        assert web.post("/api/remote-sync/dispatch", json=prompt).status_code == 200
        native = _until(lambda c=chat, p=provider: store.native_session(c["id"], p))
        assert native == {"agy": "fake-conv", "codex": "0000-fake-thread"}[provider]
        _until(lambda c=chat: len(web.get(f"/api/agent/sessions/{c['id']}").json()["messages"]))
        started = _run(web, "/model", provider=provider, chat_id=chat["id"])
        assert started["state"] == "started" and started["pending"] == "/model"
    assert _run(web, "/remote-control", provider="codex")["state"] == "unavailable"


def test_agy_remote_control(web: TestClient, config_dir: Path) -> None:
    chat = _chat(web, "agy")
    AgentSessionStore(config_dir).set_native_session(chat["id"], "agy", "conv")
    started = _run(web, provider="antigravity", chat_id=chat["id"])
    found = _state(web, started, "connected", "agy")
    assert found["url"] == "https://antigravity.google/remote/FAKE123"


@pytest.mark.parametrize(
    ("provider", "command", "said"),
    [
        ("codex", "/remote-control", "/rc"),
        ("agy", "/leafgit-remote", "bind_remote_session"),
        ("codex", "/leafgit-remote", "bind_remote_session"),
        ("claude", "/rc", "has no /rc"),
        ("claude", "rm -rf", "has no rm"),
    ],
)
def test_what_a_cli_lacks(web: TestClient, provider: str, command: str, said: str) -> None:
    found = _run(web, command, provider=provider)
    assert found["state"] == "unavailable" and said in found["message"]


def test_refusals(web: TestClient, clis: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def post(**body: Any) -> Any:
        return web.post("/api/chat-terminal/run", json={"command": "/remote-control", **body})

    assert post(provider="vim").status_code == 400
    assert post(command="/model a\nrm -rf /").status_code == 400
    assert post(chat_id=999).status_code == 404
    status = web.get("/api/chat-terminal/status", params={"chat_id": 999, "provider": "claude"})
    assert status.status_code == 404
    chat = _chat(web)
    monkeypatch.setattr(
        PtyManager, "get_or_create", lambda *a, **k: (_ for _ in ()).throw(OSError("no pty"))
    )
    assert "no pty" in post(chat_id=chat["id"]).json()["detail"]
    monkeypatch.setattr(chat_terminal_routes.shutil, "which", lambda name: None)
    assert "not installed" in post().json()["detail"]


def test_a_working_chat_is_not_opened_twice(web: TestClient, clis: Path) -> None:
    chat = _chat(web)
    (clis / "claude").write_text("#!/bin/sh\nsleep 3\necho done\n")
    prompt = {"provider": "claude", "prompt": "hi", "run": True, "session_id": chat["id"]}
    assert web.post("/api/remote-sync/dispatch", json=prompt).status_code == 200
    body = {"command": "/remote-control", "chat_id": chat["id"]}
    busy = _until(
        lambda: (r := web.post("/api/chat-terminal/run", json=body)).status_code == 409 and r
    )
    assert "still working" in busy.json()["detail"]
    # its own hooks report this turn too; the chat has it already
    event = {"hook_event": "Stop", "native_session_id": term.session_id_of(chat["session_uid"])}
    assert web.post("/api/remote-sync/event", json=event).json()["skipped"] == "chat turn"


def test_hook_turns_from_the_terminal_reach_the_same_chat(web: TestClient) -> None:
    chat = _chat(web)
    event = {
        "hook_event": "Stop",
        "native_session_id": term.session_id_of(chat["session_uid"]),
        "assistant_message": "from the terminal",
    }
    assert web.post("/api/remote-sync/event", json=event).json()["session_id"] == chat["id"]


# --- tmux ---


def test_tmux_screen_and_dead_pane(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        pty_manager, "_tmux", lambda tmux, *args: calls.append(args) or answers.get(args[0])
    )
    answers = {"capture-pane": "screen", "display-message": "1\n"}
    session = PtySession("native_claude_u", "sleep", tmp_path, args=("30",))
    try:
        assert session.screen() is None and not session.ended()
        session._tmux_binary = "tmux"
        assert session.screen() == "screen" and "-e" in calls[-1]
        assert session.screen(history=True) == "screen" and "-J" in calls[-1]
        assert session.ended()
        answers.clear()
        assert not session.ended()
    finally:
        session.terminate()


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux is not installed")
def test_real_tmux_end_to_end(
    config_dir: Path, paper: Path, clis: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with tempfile.TemporaryDirectory(prefix="lgt") as private:  # short: it holds a Unix socket
        monkeypatch.setenv("TMUX_TMPDIR", private)
        monkeypatch.delenv("TMUX", raising=False)
        monkeypatch.setattr(pty_manager, "TMUX_SOCKET", "leafgit-test")
        monkeypatch.setattr(pty_manager, "find_tmux", _find_tmux)
        try:
            with TestClient(create_app(config_dir=config_dir), base_url="http://localhost") as web:
                started = _run(web, "/model opus")
                assert _state(web, started, "idle")
                sent = _run(web, "/model opus", chat_id=started["chat_id"])
                assert sent["state"] == "sent"
                terminal = pty_manager._target(started["terminal"])
                shown = ["tmux", "-L", "leafgit-test", "capture-pane", "-p", "-t", f"={terminal}:"]
                _until(
                    lambda: (
                        "ran /model opus"
                        in subprocess.run(shown, capture_output=True, text=True).stdout
                    )
                )
                assert _run(web, chat_id=started["chat_id"])["state"] == "sent"
                assert _state(web, {**started, "remote": True}, "connected")["url"] == URL
                web.delete(f"/api/pty/sessions/{started['terminal']}")

                monkeypatch.setenv("FAKE_TUI", "exit")
                subprocess.run(["tmux", "-L", "leafgit-test", "kill-server"], capture_output=True)
                failed = _run(web)
                assert "logged in" in _state(web, failed, "ended")["message"]
        finally:
            subprocess.run(["tmux", "-L", "leafgit-test", "kill-server"], capture_output=True)
