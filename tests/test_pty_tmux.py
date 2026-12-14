"""Web terminals live in tmux, so they outlive the server. Always on a private temporary socket."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from leafgit.web import pty_manager
from leafgit.web.app import create_app
from leafgit.web.pty_manager import PtyManager, PtySession

_find_tmux = pty_manager.find_tmux  # before conftest hides tmux

# Enough of tmux for the code paths, so they are tested where tmux is not installed.
_FAKE_TMUX = """
import json, os, sys
state = os.path.join(os.environ["TMUX_TMPDIR"], "state.json")
sessions = json.load(open(state)) if os.path.exists(state) else {}
args = sys.argv[6:]  # after -L name -f file -u
if args[0] == "attach-session":
    print("attached", flush=True)
    os.execvp("sh", ["sh", "-c", 'while read -r line; do eval "$line"; done'])  # dies on TERM
commands = [[]]
for arg in args:
    commands.append([]) if arg == ";" else commands[-1].append(arg)
for cmd in commands:
    if cmd[0] == "new-session":
        sessions[cmd[cmd.index("-s") + 1]] = ""
    elif cmd[0] == "set-option" and "@leafgit" in cmd:
        sessions[cmd[2].strip("=:")] = cmd[-1]
    elif cmd[0] == "list-sessions":
        print("\\n".join(sessions.values()))
    elif cmd[0] == "display-message":
        print("80 24 1")
    elif cmd[0] == "capture-pane":
        print("old https://claude.ai/code/from_history")
    elif cmd[0] == "kill-session":
        if sessions.pop(cmd[-1].lstrip("="), None) is None:
            sys.exit(1)
json.dump(sessions, open(state, "w"))
"""


@pytest.fixture(params=["fake", "real"])
def tmux(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    real = shutil.which("tmux")
    if request.param == "real" and real is None:
        pytest.skip("tmux is not installed")
    with tempfile.TemporaryDirectory(prefix="lgt") as private:  # short: it holds a Unix socket
        binary = str(real)
        if request.param == "fake":
            script = Path(private) / "tmux"
            script.write_text(f"#!{sys.executable}\n{_FAKE_TMUX}", encoding="utf-8")
            script.chmod(0o755)
            binary = str(script)
        monkeypatch.setenv("TMUX_TMPDIR", private)
        monkeypatch.delenv("TMUX", raising=False)
        monkeypatch.setattr(pty_manager, "TMUX_SOCKET", "leafgit-test")
        monkeypatch.setattr(pty_manager, "find_tmux", lambda: binary)
        try:
            yield request.param
        finally:
            if request.param == "real":
                subprocess.run([binary, "-L", "leafgit-test", "kill-server"], capture_output=True)


def _until(session: PtySession, marker: bytes) -> bytes:
    got = bytearray()
    deadline = time.monotonic() + 15
    while marker not in got:
        assert time.monotonic() < deadline, bytes(got[-2000:])
        got += session.read_chunk(65536, timeout=0.1) or b""
    return bytes(got)


def _wait_for(path: Path) -> str:
    deadline = time.monotonic() + 15
    while not path.exists():
        assert time.monotonic() < deadline, path
        time.sleep(0.05)
    return path.read_text(encoding="utf-8")


def test_job_survives_a_server_restart(
    tmux: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LEAFGIT_AUTH_TOKEN", "secret-token")
    monkeypatch.delenv("PYTHONPATH", raising=False)
    monkeypatch.setenv("PATH", f"/leafgit-bin-marker:{os.environ['PATH']}")
    first = PtyManager()
    session = first.get_or_create("web.sh", "sh", tmp_path)  # '.' is not valid in a tmux name
    assert first.get_or_create("web.sh", "sh", tmp_path) is session
    session.write(
        'echo "[$LEAFGIT_AUTH_TOKEN|$PYTHONPATH|$PATH]" > env.tmp; mv env.tmp env\n'
        "seq 1 100; sleep 1; touch job-done\n"
    )
    env = _wait_for(tmp_path / "env")
    assert env.startswith("[||") and "/leafgit-bin-marker" in env

    first.detach_all()  # the server stops
    assert not session.alive
    if tmux == "real":  # the fake's job ends with its client
        _wait_for(tmp_path / "job-done")

    second = PtyManager()
    [listed] = second.list_sessions()
    assert listed == {**session.to_dict(), "alive": True, "remote_url": listed["remote_url"]}
    restored = second.get("web.sh")
    assert restored is not None
    again = second.attach("web.sh", "sh", tmp_path)  # a browser connects
    assert again is not restored and not restored.alive
    restored.resize(10, 10)  # the old connection may still say this
    again.resize(100, 30)
    if tmux == "real":
        replay = _until(again, b"100")
        assert b"\r\n7\r\n" in replay  # scrolled off the screen long ago
    else:
        assert again.remote_url == "https://claude.ai/code/from_history"

    assert second.kill("web.sh")
    assert PtyManager().list_sessions() == []
    assert not second.kill("web.sh")


def test_closing_on_purpose_and_exiting(tmux: str, tmp_path: Path) -> None:
    manager = PtyManager()
    manager.get_or_create("left", "sh", tmp_path)
    manager.detach_all()
    assert PtyManager().kill("left")  # one this server never attached to
    assert manager.get("left") is None

    session = manager.get_or_create("done", "sh", tmp_path)
    session.write("exit\n")
    session.proc.wait(timeout=10)
    if tmux == "real":
        assert manager.list_sessions() == []


def test_web_app_keeps_terminals_across_restarts(tmux: str, config_dir: Path) -> None:
    url = "/ws/pty?cmd=sh&session_id=web_sh"
    with TestClient(create_app(config_dir=config_dir)) as client, client.websocket_connect(url):
        pass
    with TestClient(create_app(config_dir=config_dir)) as client:
        sessions = client.get("/api/pty/sessions").json()["sessions"]
        assert [s["session_id"] for s in sessions] == ["web_sh"]
        with client.websocket_connect(url) as socket:
            socket.send_text("echo BACK\n")
            got = ""
            while "BACK" not in got:
                got += socket.receive_text()
        assert client.delete("/api/pty/sessions/web_sh").status_code == 200
        assert client.get("/api/pty/sessions").json()["sessions"] == []


def test_stale_tmux_session_with_deleted_cwd_is_replaced(tmux: str, tmp_path: Path) -> None:
    gone = tmp_path / "gone"
    gone.mkdir()
    fresh = tmp_path / "fresh"
    fresh.mkdir()

    first = PtyManager()
    first.get_or_create("stale_sh", "sh", gone)
    first.detach_all()
    gone.rmdir()

    second = PtyManager()
    assert second.list_sessions() == []
    reborn = second.get_or_create("stale_sh", "sh", fresh)
    assert reborn.alive and reborn.cwd == fresh
    assert second.kill("stale_sh")


def test_tmux_failures(tmux: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manager = PtyManager()
    monkeypatch.setattr(pty_manager.shutil, "which", lambda _name: None)
    with pytest.raises(FileNotFoundError):
        manager.get_or_create("s", "agy", tmp_path)
    monkeypatch.undo()

    monkeypatch.setattr(pty_manager, "_tmux", lambda *_args: None)
    monkeypatch.setattr(pty_manager, "find_tmux", lambda: "/nonexistent/tmux")
    with pytest.raises(OSError, match="could not start"):
        manager.get_or_create("s", "sh", tmp_path)


def test_unreadable_answers_are_tolerated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A command that cannot run, and a session on the socket that LeafGit did not start.
    assert pty_manager._tmux("/nonexistent/tmux", "list-sessions") is None
    monkeypatch.setattr(pty_manager, "_tmux", lambda *_args: "bm90IGpzb24=\n")
    assert pty_manager._tmux_sessions("tmux") == {}

    # No history to replay: the window ended, has none, or ends between the two questions.
    session = PtySession("s", "sh", tmp_path)
    try:
        for answers, size in (
            ([None], (120, 32)),
            (["  \n"], (120, 32)),
            (["80 24 0"], (80, 24)),
            (["80 24 5", None], (80, 24)),
        ):
            replies = iter(answers)
            monkeypatch.setattr(pty_manager, "_tmux", lambda *_args, r=replies: next(r))
            assert session._history("tmux", "=s:", (120, 32)) == (size, b"")
    finally:
        session.terminate()


def test_tmux_is_looked_up_on_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pty_manager.shutil, "which", lambda name: f"/usr/bin/{name}")
    assert _find_tmux() == "/usr/bin/tmux"
