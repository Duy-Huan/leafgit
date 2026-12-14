"""`lgit serve` and `lgit connect`: no real SSH, network scan or system command is run."""

from __future__ import annotations

import json
import logging
import os
import signal
import socket
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from typer.testing import CliRunner

from leafgit import __version__, remote, server
from leafgit.cli import app as cli_app
from leafgit.desktop import Desktop, DesktopError
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app

runner = CliRunner()
TOKEN = "t0ken-" + "x" * 30

# Stands in for `ssh -N -L` and for `python -m leafgit.relay`: it only listens.
LISTENER = f"""#!{sys.executable}
import os, signal, socket, sys, time
args = sys.argv[1:]
if os.environ.get("FAKE_FAIL") and os.environ["FAKE_FAIL"] in " ".join(args):
    sys.exit(1)
if "-L" in args:
    port = int(args[args.index("-L") + 1].split(":")[1])
elif "--listen" in args:
    port = int(args[args.index("--listen") + 1])
else:
    print(args[-1])
    sys.exit(0)
if os.environ.get("FAKE_STUBBORN"):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
sock = socket.socket()
sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
sock.bind(("127.0.0.1", port))
sock.listen(64)
time.sleep(60)
"""


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture(autouse=True)
def fake_bin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Every outside program this module could reach is a stub."""
    folder = tmp_path / "bin"
    folder.mkdir()
    for name in ("flatpak-spawn", "tailscale", "ip", "systemctl", "loginctl", "xdg-open"):
        (folder / name).write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    (folder / "ssh").write_text(LISTENER, encoding="utf-8")
    (folder / "python-relay").write_text(LISTENER, encoding="utf-8")
    for stub in folder.iterdir():
        stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(remote, "CONTAINER_ENV", tmp_path / "no-containerenv")
    monkeypatch.setenv("LEAFGIT_APP_DIR", str(tmp_path / "app"))
    monkeypatch.delenv("LEAFGIT_AUTH_TOKEN", raising=False)
    return folder


class Pc:
    """The answers of `lgit` on the other machine."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, tuple[str, ...]]] = []
        self.serve = True
        self.port: int | None = 8765
        self.version = __version__
        self.token = TOKEN
        self.projects: Any = [{"name": "paper", "path": "/p", "branch": "main", "changes": 1}]
        self.fail: tuple[int, str] | None = None

    def __call__(self, target: str, toolbox: str, *args: str) -> subprocess.CompletedProcess[str]:
        self.calls.append((target, toolbox, args))
        if self.fail:
            return subprocess.CompletedProcess([], self.fail[0], "", self.fail[1])
        out = ""
        if args == ("serve", "status", "--json"):
            info = {"version": self.version, "serve": self.serve, "port": self.port}
            out = json.dumps({**info, "hostname": "home-pc"})
        elif args == ("serve", "token"):
            out = self.token + "\n"
        elif args == ("serve", "projects"):
            out = json.dumps(self.projects)
        elif args == ("up",):
            self.port = 9000
        return subprocess.CompletedProcess([], 0, out, "")


@pytest.fixture
def pc(monkeypatch: pytest.MonkeyPatch) -> Pc:
    fake = Pc()
    monkeypatch.setattr(remote, "_ssh", fake)
    return fake


@pytest.fixture
def home(config_dir: Path, fake_bin: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A laptop with one saved server on a free relay port."""
    monkeypatch.setattr(remote, "FIRST_PORT", _free_port())
    monkeypatch.setattr(sys, "executable", str(fake_bin / "python-relay"))
    remote.add_remote(config_dir, "nha", "100.64.0.2", "me")
    yield config_dir
    monkeypatch.delenv("FAKE_FAIL", raising=False)
    if remote.list_remotes(config_dir):
        remote.disconnect(config_dir, "nha")


def _pids(config_dir: Path) -> tuple[int, int]:
    state = json.loads((config_dir / "remotes/nha.json").read_text())
    return state["tunnel_pid"], state["relay_pid"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("name", "-x"),
        ("name", "a/b"),
        ("name", "stop"),
        ("name", "local"),
        ("name", "login"),
        ("address", "-oProxyCommand=id"),
        ("address", "pc;id"),
        ("address", "pc\n"),
        ("address", "fe80::1%$(id)"),
        ("address", "a" * 254),
        ("user", "-l"),
        ("user", "me@other"),
        ("user", "$(id)"),
        ("toolbox", "--help"),
        ("toolbox", "a b"),
        ("network", "wifi"),
    ],
)
def test_nothing_saved_can_become_an_option_or_a_command(
    config_dir: Path, field: str, value: str
) -> None:
    args = {"name": "nha", "address": "10.0.0.1", "user": "me", field: value}
    with pytest.raises(remote.RemoteError, match=f"Invalid {field}"):
        remote.add_remote(config_dir, **args)
    assert remote.list_remotes(config_dir) == []


def test_saving_servers(config_dir: Path) -> None:
    first = remote.add_remote(config_dir, "nha", "home-pc.tail.ts.net", "me", "tailscale")
    second = remote.add_remote(None, "lab", "fd7a::1", "me", toolbox="dev")
    assert (first.port, second.port, second.network) == (8801, 8802, "manual")
    assert [r.name for r in remote.list_remotes(config_dir)] == ["lab", "nha"]
    assert (config_dir / "remotes.yaml").stat().st_mode & 0o777 == 0o600
    with pytest.raises(remote.RemoteError, match="already exists"):
        remote.add_remote(config_dir, "nha", "10.0.0.1", "me")
    remote.remove_remote(config_dir, "nha")
    assert [r.name for r in remote.list_remotes(config_dir)] == ["lab"]
    with pytest.raises(remote.RemoteError, match="No server named"):
        remote.status(config_dir, "nha")
    # a hand-edited file is checked again
    (config_dir / "remotes.yaml").write_text("- {name: x, address: -o, user: u, network: manual}")
    with pytest.raises(remote.RemoteError, match="Invalid address"):
        remote.list_remotes(config_dir)
    (config_dir / "remotes.yaml").write_text("- just text")
    with pytest.raises(remote.RemoteError, match="Cannot read"):
        remote.list_remotes(config_dir)


def test_ssh_command_line(fake_bin: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen.append(command)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(subprocess, "run", run)
    remote._ssh("me@pc", "ai-agents", "serve", "token")
    command = seen[0]
    assert command[0] == "ssh"
    assert "BatchMode=yes" in command and "StrictHostKeyChecking=yes" in command
    assert command[-3:] == ["--", "me@pc", "toolbox run -c ai-agents lgit serve token"]


def test_ssh_runs_without_a_prompt_and_survives_a_missing_client(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert remote._ssh("pc", "box", "up").stdout.strip() == "toolbox run -c box lgit up"
    assert remote._ssh("pc", "", "up").stdout.strip() == "lgit up"
    host = remote.add_remote(tmp_path, "direct", "100.64.0.9", "me", toolbox="")
    assert host.toolbox == ""
    monkeypatch.setenv("PATH", str(tmp_path))
    assert remote._ssh("pc", "box", "up").returncode == 255


@pytest.mark.parametrize(
    ("code", "stderr", "message"),
    [
        (255, "me@pc: Permission denied (publickey).", "ssh-copy-id me@100.64.0.2"),
        (255, "Host key verification failed.", "ssh-copy-id"),
        (255, "No route to host", "Cannot reach"),
        (127, "lgit: not found", "failed: lgit: not found"),
    ],
)
def test_connect_explains_ssh_failures(
    home: Path, pc: Pc, code: int, stderr: str, message: str
) -> None:
    pc.fail = (code, stderr)
    with pytest.raises(remote.RemoteError, match=message):
        remote.connect(home, "nha")


def test_connect_refuses_what_it_cannot_trust(home: Path, pc: Pc) -> None:
    pc.serve = False
    with pytest.raises(remote.RemoteError, match="lgit serve on"):
        remote.connect(home, "nha")
    assert ("up",) not in [call[2] for call in pc.calls]
    pc.serve, pc.token = True, "bad token"
    with pytest.raises(remote.RemoteError, match="did not give a token"):
        remote.connect(home, "nha")
    pc.token, pc.port = TOKEN, 70000
    with pytest.raises(remote.RemoteError, match="did not start"):
        remote.connect(home, "nha")


def test_connect_rejects_an_unreadable_answer(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        remote, "_ssh", lambda *args: subprocess.CompletedProcess([], 0, "motd", "")
    )
    with pytest.raises(remote.RemoteError, match="Unexpected answer"):
        remote.connect(home, "nha")


def test_connect_status_and_stop(home: Path, pc: Pc, monkeypatch: pytest.MonkeyPatch) -> None:
    saved = remote.get_remote(home, "nha")
    url = f"http://127.0.0.1:{saved.port}"
    idle = {"connected": False, "url": "", "version": "", "error": ""}
    assert remote.status(home, "nha") == idle
    pc.port = None  # not running there yet
    assert remote.connect(home, "nha") == {"url": url}
    assert ("up",) in [call[2] for call in pc.calls]
    assert {call[:2] for call in pc.calls} == {("me@100.64.0.2", "ai-agents")}
    tunnel, relay = _pids(home)
    command = Path(f"/proc/{tunnel}/cmdline").read_bytes().decode().split("\0")
    forward = command[command.index("-L") + 1]
    assert forward.startswith("127.0.0.1:") and forward.endswith(":127.0.0.1:9000")
    relayed = Path(f"/proc/{relay}/cmdline").read_bytes().decode()
    assert "leafgit.relay" in relayed and TOKEN not in relayed
    token_file = home / "remotes/nha.token"
    assert token_file.read_text() == TOKEN
    assert token_file.stat().st_mode & 0o777 == 0o600
    up = {"connected": True, "url": url, "version": __version__, "error": ""}
    assert remote.status(home, "nha") == up
    calls = len(pc.calls)
    assert remote.connect(home, "nha") == {"url": url}  # nothing to do
    assert len(pc.calls) == calls

    # The tunnel dies: connecting again replaces it and leaves the relay alone.
    os.kill(tunnel, signal.SIGKILL)
    while server._alive(tunnel):
        pass
    assert "SSH tunnel stopped" in remote.status(home, "nha")["error"]
    remote.connect(home, "nha")
    again, same = _pids(home)
    assert again != tunnel and same == relay

    os.kill(relay, signal.SIGKILL)
    while server._alive(relay):
        pass
    assert "relay stopped" in remote.status(home, "nha")["error"]
    remote.connect(home, "nha")  # a live tunnel without a relay is replaced as well
    tunnel, relay = _pids(home)
    assert not server._alive(again)

    remote.disconnect(home, "nha")
    assert not server._alive(tunnel) and not server._alive(relay)
    assert not token_file.exists()
    assert remote.status(home, "nha") == idle
    remote.disconnect(home, "nha")


def test_disconnect_asked_by_the_relay_keeps_it(
    home: Path, pc: Pc, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote.connect(home, "nha")
    tunnel, relay = _pids(home)
    with monkeypatch.context() as patch:
        patch.setattr(os, "getpid", lambda: relay)
        remote.disconnect(home, "nha")
    assert not server._alive(tunnel) and server._alive(relay)
    assert remote.status(home, "nha")["error"] == ""
    remote.connect(home, "nha")
    assert _pids(home)[1] == relay


def _kill(pid: int) -> None:
    os.kill(pid, signal.SIGKILL)
    while server._alive(pid):
        pass


def test_a_dropped_tunnel_is_reopened(home: Path, pc: Pc, monkeypatch: pytest.MonkeyPatch) -> None:
    assert remote.reconnect(home, "nha") is False  # never connected
    remote.connect(home, "nha")
    tunnel, relay = _pids(home)
    assert remote.dropped(home, "nha") is False and remote.reconnect(home, "nha") is False
    _kill(tunnel)
    assert remote.dropped(home, "nha")
    assert "reconnecting" in remote.status(home, "nha")["error"]
    pc.fail = (255, "No route to host")
    with pytest.raises(remote.RemoteError, match="Cannot reach"):
        remote.reconnect(home, "nha")
    assert remote.dropped(home, "nha")  # still wanted: the next try may work
    pc.fail = None
    assert remote.reconnect(home, "nha") is True
    again, same = _pids(home)
    assert again != tunnel and same == relay and remote.status(home, "nha")["connected"]

    # Without a relay there is nothing to reconnect for.
    _kill(again)
    _kill(relay)
    assert remote.reconnect(home, "nha") is False
    assert "connect again" in remote.status(home, "nha")["error"]


@pytest.mark.parametrize("from_the_relay", [False, True])
def test_a_chosen_disconnect_stays(
    home: Path, pc: Pc, monkeypatch: pytest.MonkeyPatch, from_the_relay: bool
) -> None:
    remote.connect(home, "nha")
    relay = _pids(home)[1]
    with monkeypatch.context() as patch:
        if from_the_relay:
            patch.setattr(os, "getpid", lambda: relay)
        remote.disconnect(home, "nha")
    calls = len(pc.calls)
    assert remote.reconnect(home, "nha") is False and len(pc.calls) == calls


def test_a_disconnect_during_a_retry_wins(
    home: Path, pc: Pc, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote.connect(home, "nha")
    _kill(_pids(home)[0])
    calls = len(pc.calls)
    # The user disconnects while the retry waits for the lock.
    states = iter([True, False])
    monkeypatch.setattr(remote, "dropped", lambda folder, name: next(states))
    assert remote.reconnect(home, "nha") is False and len(pc.calls) == calls


def test_disconnect_deletes_profiles_of_a_cut_off_sign_in(
    home: Path, pc: Pc, tmp_path: Path
) -> None:
    mine = tmp_path / "app" / "firefox-remote-nha.abc"
    other = tmp_path / "app" / "firefox-remote-nha-2.abc"
    mine.mkdir(parents=True)
    other.mkdir()
    remote.connect(home, "nha")
    remote.disconnect(home, "nha")
    assert not mine.exists() and other.exists()


def test_cookies_travel_on_stdin_only(
    config_dir: Path, fake_bin: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote.add_remote(config_dir, "nha", "100.64.0.2", "me")
    seen: list[tuple[list[str], dict[str, Any]]] = []
    answer = [0, remote.REJECTED, 255]

    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen.append((command, kwargs))
        return subprocess.CompletedProcess(command, answer.pop(0), "", "No route to host")

    monkeypatch.setattr(subprocess, "run", run)
    secret = '[{"value": "s3cret-cookie"}]'
    assert remote.send_cookies(config_dir, "nha", "overleaf", secret) is True
    assert remote.send_cookies(config_dir, "nha", "overleaf", secret) is False
    with pytest.raises(remote.RemoteError, match="Cannot reach"):
        remote.send_cookies(config_dir, "nha", "overleaf", secret)
    command, options = seen[0]
    assert command[-1] == "toolbox run -c ai-agents lgit serve import-cookies overleaf"
    assert options["input"] == secret and "env" not in options
    assert "s3cret" not in " ".join(command)


def test_the_pc_imports_cookies_from_stdin(
    config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    received: list[tuple[str, str]] = []

    def take(self: Desktop, provider: str, raw: str) -> None:
        received.append((provider, raw))
        if raw == "no":
            raise DesktopError("Not signed in to overleaf yet.")

    monkeypatch.setattr(Desktop, "import_cookies", take)
    command = ["serve", "import-cookies", "overleaf"]
    assert runner.invoke(cli_app, command, input="[1]").exit_code == 0
    res = runner.invoke(cli_app, command, input="no")
    assert res.exit_code == remote.REJECTED and "Not signed in" in res.output
    assert received == [("overleaf", "[1]"), ("overleaf", "no")]


def test_connect_login_command(config_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[str, str]] = []

    def sign_in(self: Desktop, provider: str, server: str = "") -> None:
        asked.append((provider, server))
        self.set_status(f"login-{provider}-{server}", "success")

    monkeypatch.setattr(Desktop, "browser_login", sign_in)
    assert runner.invoke(cli_app, ["connect", "login", "nha", "overleaf"]).exit_code == 1
    remote.add_remote(config_dir, "nha", "100.64.0.2", "me")
    assert runner.invoke(cli_app, ["connect", "login", "nha", "github"]).exit_code == 2
    assert asked == []
    res = runner.invoke(cli_app, ["connect", "login", "nha", "notebooklm"])
    assert res.exit_code == 0 and "Signed in to NotebookLM on nha." in res.output
    assert asked == [("notebooklm", "nha")]


def test_a_stubborn_process_is_killed(home: Path, pc: Pc, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_STUBBORN", "1")
    remote.connect(home, "nha")
    tunnel, relay = _pids(home)
    clock = iter(range(0, 10_000, 10))
    monkeypatch.setattr(remote.time, "monotonic", lambda: next(clock))
    remote.disconnect(home, "nha")
    monkeypatch.undo()
    while server._alive(tunnel) or server._alive(relay):
        pass


def test_connect_cleans_up_when_a_process_does_not_start(
    home: Path, pc: Pc, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    started: list[int] = []
    real = remote._start_tunnel

    def tunnel(*args: Any) -> int:
        started.append(real(*args))
        return started[-1]

    monkeypatch.setattr(remote, "_start_tunnel", tunnel)
    monkeypatch.setenv("FAKE_FAIL", "leafgit.relay")
    with pytest.raises(remote.RemoteError, match="did not start"):
        remote.connect(home, "nha")
    assert not server._alive(started[0])
    monkeypatch.setenv("FAKE_FAIL", "ExitOnForwardFailure")
    with pytest.raises(remote.RemoteError, match="ssh did not start"):
        remote.connect(home, "nha")
    monkeypatch.delenv("FAKE_FAIL")
    with socket.socket() as other:
        other.bind(("127.0.0.1", remote.get_remote(home, "nha").port))
        other.listen()
        with pytest.raises(remote.RemoteError, match="already listens"):
            remote.connect(home, "nha")
    assert not server._alive(started[-1])
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(remote.RemoteError, match="Cannot run ssh"):
        remote.connect(home, "nha")


def test_remote_projects_are_cached(home: Path, pc: Pc) -> None:
    assert remote.remote_projects(home, "nha") == []
    assert pc.calls == []  # not connected: nothing is asked
    remote.connect(home, "nha")
    row = pc.projects[0]
    assert remote.remote_projects(home, "nha") == [{**row, "cached": False}]
    pc.projects = "not a list of projects"
    assert remote.remote_projects(home, "nha") == [{**row, "cached": True}]
    remote.disconnect(home, "nha")
    assert remote.remote_projects(home, "nha") == [{**row, "cached": True}]


def test_local_projects(config_dir: Path, sample_git_repo: Path, tmp_path: Path) -> None:
    registry = ProjectRegistry(config_dir)
    registry.add_project("paper", sample_git_repo, "local_only")
    registry.add_project("gone", tmp_path / "missing", "local_only")
    (sample_git_repo / "new.tex").write_text("x", encoding="utf-8")
    rows = {row["name"]: row for row in remote.local_projects(config_dir)}
    assert rows["paper"] == {
        "name": "paper",
        "path": str(sample_git_repo),
        "branch": "main",
        "changes": 1,
        "active": True,
    }
    assert rows["gone"]["branch"] == "" and not rows["gone"]["active"]
    out = runner.invoke(cli_app, ["serve", "projects"]).output
    assert {row["name"] for row in json.loads(out)} == {"gone", "paper"}


def test_host_commands(fake_bin: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert remote.host_command(["tailscale"]) == ["tailscale"]
    marker = tmp_path / "containerenv"
    marker.touch()
    monkeypatch.setattr(remote, "CONTAINER_ENV", marker)
    assert remote.host_command(["tailscale"]) == [
        "flatpak-spawn",
        "--host",
        "--directory=/",
        "tailscale",
    ]
    (fake_bin / "flatpak-spawn").write_text('#!/bin/sh\necho "$@"\n', encoding="utf-8")
    assert remote.host_output(["ip"]) == "--host --directory=/ ip"
    monkeypatch.setattr(remote, "CONTAINER_ENV", tmp_path / "none")
    monkeypatch.setenv("PATH", str(tmp_path))
    assert remote.host_output(["ip"]) == ""


def _network(monkeypatch: pytest.MonkeyPatch, tailscale: Any, links: Any) -> None:
    def output(command: list[str]) -> str:
        value = tailscale if command[0] == "tailscale" else links
        return value if isinstance(value, str) else json.dumps(value)

    monkeypatch.setattr(remote, "host_output", output)


def test_scan_finds_both_networks(config_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def peer(name: str, ips: list[str], online: bool = True) -> dict[str, Any]:
        return {"DNSName": f"{name}.ts.net.", "OS": "linux", "TailscaleIPs": ips, "Online": online}

    peers = {
        "a": peer("home-pc", ["fd7a::2", "100.64.0.2"]),
        "b": peer("off", ["100.64.0.3"], online=False),
        "c": peer("locked", ["100.64.0.4"]),
        "d": peer("dead", ["100.64.0.5"]),
        "e": peer("empty", []),
    }
    links = [
        {"ifname": "eth0", "addr_info": [{"local": "192.168.1.2", "prefixlen": 24}]},
        {"ifname": "ztabc", "addr_info": [{"local": "10.147.1.1", "prefixlen": 29}]},
        {"ifname": "ztbig", "addr_info": [{"local": "10.200.0.1", "prefixlen": 16}]},
    ]
    _network(monkeypatch, {"Peer": peers}, links)
    probed: list[str] = []
    open_hosts = {"100.64.0.2", "100.64.0.4", "100.64.0.5", "10.147.1.2", "10.147.1.3"}

    def port_open(address: str, port: int = 22) -> bool:
        probed.append(address)
        return address in open_hosts | {"10.147.1.4"}

    def ssh(target: str, toolbox: str, *args: str) -> subprocess.CompletedProcess[str]:
        def done(code: int, out: str = "", err: str = "") -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess([], code, out, err)

        if target == "100.64.0.4":
            return done(255, err="Permission denied (publickey)")
        if target == "100.64.0.5":
            return done(255, err="Connection reset")
        if target == "10.147.1.3":  # an older LeafGit
            return done(0, "LeafGit 1.9.0\n") if args == ("--version",) else done(2)
        if target == "10.147.1.4":  # SSH works, no LeafGit
            return done(127)
        info = {"version": "1.10.0", "port": 8765, "hostname": "zt-box"}
        return done(0, json.dumps(info))

    monkeypatch.setattr(remote, "_port_open", port_open)
    monkeypatch.setattr(remote, "_ssh", ssh)
    remote.add_remote(config_dir, "nha", "100.64.0.2", "me", toolbox="dev")
    found = {entry["address"]: entry for entry in remote.scan()}
    assert found["100.64.0.2"] == {
        "network": "tailscale",
        "name": "home-pc",
        "address": "100.64.0.2",
        "os": "linux",
        "online": True,
        "ssh": "ready",
        "leafgit": "1.10.0",
        "running": True,
    }
    assert found["100.64.0.3"]["ssh"] == "closed" and "100.64.0.3" not in probed
    assert found["100.64.0.4"]["ssh"] == "needs key"
    assert found["100.64.0.5"]["ssh"] == "closed"
    assert found["10.147.1.2"]["name"] == "zt-box"
    assert found["10.147.1.3"]["leafgit"] == "1.9.0"
    assert (found["10.147.1.4"]["ssh"], found["10.147.1.4"]["leafgit"]) == ("ready", "")
    assert len(found) == 7
    # never the own address, the plain network or a subnet larger than /22
    assert "10.147.1.1" not in probed
    assert not [a for a in probed if a.startswith(("192.168.", "10.200."))]


def test_scan_without_networks(config_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (config_dir / "remotes.yaml").write_text("- broken", encoding="utf-8")
    _network(monkeypatch, "", "")
    assert remote.scan() == []


def test_port_probe() -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        port = sock.getsockname()[1]
        assert remote._port_open("127.0.0.1", port)
    assert not remote._port_open("127.0.0.1", port)


# --- the commands ---


def test_connect_commands(home: Path, pc: Pc, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[list[str]] = []
    monkeypatch.setattr(remote, "host_output", lambda command: opened.append(command) or "")
    assert "not connected" in runner.invoke(cli_app, ["connect", "list"]).output
    pc.version = "1.9.0"
    res = runner.invoke(cli_app, ["connect", "nha"])
    assert res.exit_code == 0, res.output
    url = f"http://127.0.0.1:{remote.get_remote(home, 'nha').port}"
    assert url in res.output and "lgit update" in res.output
    assert opened == [["xdg-open", url]]
    res = runner.invoke(cli_app, ["connect", "nha", "--no-browser"])
    assert res.exit_code == 0 and len(opened) == 1
    assert url in runner.invoke(cli_app, ["connect", "list"]).output
    assert "Disconnected" in runner.invoke(cli_app, ["connect", "stop", "nha"]).output
    pc.fail = (255, "[pc]:22 [/closed] refused")  # not Rich markup
    res = runner.invoke(cli_app, ["connect", "nha"])
    assert res.exit_code == 1 and "[/closed]" in res.output
    assert "Removed" in runner.invoke(cli_app, ["connect", "remove", "nha"]).output
    assert "No servers yet" in runner.invoke(cli_app, ["connect", "list"]).output
    assert runner.invoke(cli_app, ["connect", "stop", "nha"]).exit_code == 1
    assert "scan" in runner.invoke(cli_app, ["connect", "--help"]).output


def test_scan_and_add_commands(config_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    res = runner.invoke(cli_app, ["connect", "add", "nha"])
    assert res.exit_code == 1 and "scan` first" in res.output
    monkeypatch.setattr(remote, "scan", lambda: [])
    assert "Nothing found" in runner.invoke(cli_app, ["connect", "scan"]).output
    entry = {"network": "tailscale", "name": "home-pc\x1b", "address": "100.64.0.2"}
    entry |= {"os": "linux", "online": True, "ssh": "ready", "leafgit": "1.10.0", "running": True}
    other = entry | {"name": "", "address": "100.64.0.3", "online": False, "leafgit": ""}
    other["running"] = False
    monkeypatch.setattr(remote, "scan", lambda: [entry, other])
    out = runner.invoke(cli_app, ["connect", "scan"]).output
    assert "1.10.0 (server running)" in out and "(unknown)" in out and "offline" in out
    assert "\x1b" not in out
    res = runner.invoke(cli_app, ["connect", "add", "nha"], input="3\n")
    assert res.exit_code == 1 and "No such number" in res.output
    res = runner.invoke(cli_app, ["connect", "add", "nha"], input="1\nduy\n")
    assert res.exit_code == 0 and "ssh-copy-id duy@100.64.0.2" in res.output
    assert remote.get_remote(config_dir, "nha").network == "tailscale"
    res = runner.invoke(cli_app, ["connect", "add", "lab", "--address", "10.0.0.5"])
    assert res.exit_code == 0 and remote.get_remote(config_dir, "lab").network == "manual"
    res = runner.invoke(cli_app, ["connect", "add", "bad", "--address", "a b"])
    assert res.exit_code == 1 and "Invalid address" in res.output


def _http(url: str, token: str = "") -> int:
    request = urllib.request.Request(url, headers={"X-LeafGit-Token": token})
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return int(response.status)
    except urllib.error.HTTPError as exc:
        return exc.code


def test_serve_on_and_off_with_a_real_server(
    tmp_path: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LEAFGIT_APP_DIR", str(tmp_path / "app"))
    port = _free_port()
    monkeypatch.setattr(server, "DEFAULT_PORT", port)  # never the user's own 8765
    api = f"{server.url(port)}/api/projects"
    try:
        assert runner.invoke(cli_app, ["serve", "token"]).exit_code == 1
        res = runner.invoke(cli_app, ["serve", "on"])
        assert res.exit_code == 0, res.output
        token = runner.invoke(cli_app, ["serve", "token"]).output.strip()
        assert remote._TOKEN.fullmatch(token)
        assert server.token_file().stat().st_mode & 0o777 == 0o600
        assert (_http(api), _http(api, token)) == (401, 200)
        opened: list[list[str]] = []
        monkeypatch.setattr(remote, "host_output", lambda command: opened.append(command) or "")
        res = runner.invoke(cli_app, ["serve", "open"])
        page = config_dir / "open.html"
        assert res.exit_code == 0 and token not in res.output
        assert opened == [["xdg-open", page.as_uri()]]  # the token is not on a command line
        assert f"{server.url(port)}/?token={token}" in page.read_text()
        assert page.stat().st_mode & 0o777 == 0o600
        jar = urllib.request.build_opener(urllib.request.HTTPCookieProcessor())
        jar.open(f"{server.url(port)}/?token={token}", timeout=5).close()
        with jar.open(api, timeout=5) as response:
            assert response.status == 200
        log = server.log_file().read_text()
        assert "?token=<hidden>" in log and token not in log
        assert "lgit serve open" in runner.invoke(cli_app, ["up"]).output
        state = server.running()
        assert state
        assert token.encode() not in Path(f"/proc/{state['pid']}/cmdline").read_bytes()
        info = json.loads(runner.invoke(cli_app, ["serve", "status", "--json"]).output)
        assert (info["serve"], info["port"], info["version"]) == (True, port, __version__)
        assert runner.invoke(cli_app, ["serve", "on"]).exit_code == 0  # keeps the token
        assert server.auth_token() == token
        monkeypatch.setenv("LEAFGIT_AUTH_TOKEN", token)  # as in a Web UI terminal
        assert "restarted" in runner.invoke(cli_app, ["serve", "off"]).output
        assert _http(api) == 200 and not server.token_file().exists()
        assert not page.exists()
        assert server.url(port) in runner.invoke(cli_app, ["serve", "open"]).output
        assert opened[-1] == ["xdg-open", server.url(port)]
        server.down()
        assert "restarted" not in runner.invoke(cli_app, ["serve", "off"]).output
        assert server.running() is None
    finally:
        server.down()


def test_serve_status_only_prints(config_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "running", lambda: None)
    monkeypatch.setattr(remote.shutil, "which", lambda name: None)
    ran: list[list[str]] = []
    monkeypatch.setattr(remote, "host_output", lambda command: ran.append(command) or "")
    out = runner.invoke(cli_app, ["serve", "status"]).output
    assert out.count("MISSING") == 3 and "enable-linger" in out and "stopped" in out
    assert [command[:2] for command in ran] == [
        ["systemctl", "is-active"],
        ["loginctl", "show-user"],
    ]
    monkeypatch.setattr(remote.shutil, "which", lambda name: "/usr/bin/tmux")
    monkeypatch.setattr(
        remote, "host_output", lambda command: "active" if command[0] == "systemctl" else "yes"
    )
    monkeypatch.setattr(server, "running", lambda: {"port": 8765})
    out = runner.invoke(cli_app, ["serve", "status"]).output
    assert "MISSING" not in out and "port 8765" in out


def test_serve_reports_a_server_error(config_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def busy() -> int:
        raise server.SyncBusy("A sync is still running; try again later.")

    monkeypatch.setattr(server, "serve_on", busy)
    res = runner.invoke(cli_app, ["serve", "on"])
    assert res.exit_code == 1 and "sync is still running" in res.output


def test_version_warning() -> None:
    assert remote.version_warning("") == remote.version_warning(__version__) == ""
    assert "0.1" in remote.version_warning("0.1")


def test_a_recorded_process_that_is_gone_does_not_count() -> None:
    assert not remote._runs(2**22 + 1, "x")  # above the kernel's largest process number
    assert not remote._runs(None, "x") and not remote._runs(1, "x")


# --- the browser's cookie ---

ORIGIN = "http://127.0.0.1:8765"
COOKIE = "leafgit_token_8765"
SOCKETS = "ws://127.0.0.1:8765"  # TestClient ignores base_url for WebSockets


def _browser(config_dir: Path, token: str | None = TOKEN) -> TestClient:
    return TestClient(create_app(config_dir=config_dir, auth_token=token), base_url=ORIGIN)


def test_the_token_is_exchanged_for_a_cookie(config_dir: Path) -> None:
    client = _browser(config_dir)
    assert client.get("/api/projects").status_code == 401
    res = client.get(f"/?token={TOKEN}", follow_redirects=False)
    assert res.status_code == 303 and res.headers["location"] == "/"
    assert res.headers["cache-control"] == "no-store"
    cookie = res.headers["set-cookie"].lower()
    assert cookie.startswith(f"{COOKIE}=") and "httponly" in cookie
    assert "samesite=strict" in cookie
    assert client.get("/api/projects").status_code == 200
    for site in ("same-origin", "none"):
        assert client.get("/api/projects", headers={"Sec-Fetch-Site": site}).status_code == 200
    same = {"Origin": ORIGIN}
    assert client.post("/api/projects/x/activate", headers=same).status_code == 404
    with client.websocket_connect(f"{SOCKETS}/ws/events", headers=same):
        pass
    assert "<html" in client.get("/").text.lower()


@pytest.mark.parametrize("token", ["wrong", "", "tökén"])
def test_a_wrong_token_sets_no_cookie(config_dir: Path, token: str) -> None:
    res = _browser(config_dir).get("/", params={"token": token}, follow_redirects=False)
    assert res.status_code == 401 and "set-cookie" not in res.headers


def test_without_server_mode_there_is_no_exchange(config_dir: Path) -> None:
    res = _browser(config_dir, "").get("/?token=anything", follow_redirects=False)
    assert res.status_code == 200 and "set-cookie" not in res.headers


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "http://127.0.0.1:3000"},  # another port is the same site for the browser
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
        {"Sec-Fetch-Site": "same-site"},
        {"Sec-Fetch-Site": "cross-site"},
    ],
)
def test_the_cookie_only_serves_its_own_page(config_dir: Path, headers: dict[str, str]) -> None:
    client = _browser(config_dir)
    client.cookies.set(COOKIE, TOKEN)
    assert client.get("/api/projects").status_code == 200
    assert client.get("/api/projects", headers=headers).status_code == 401
    assert client.get("/mcp/sse", headers=headers).status_code == 401


@pytest.mark.parametrize("path", ["/ws/events", "/ws/pty"])
@pytest.mark.parametrize(
    ("cookies", "origin"),
    [
        ({}, ORIGIN),
        ({COOKIE: "wrong"}, ORIGIN),
        ({"leafgit_token_8801": TOKEN}, ORIGIN),
        ({COOKIE: TOKEN}, "http://127.0.0.1:3000"),
        ({COOKIE: TOKEN}, "https://evil.example"),
    ],
)
def test_websocket_refusals(
    config_dir: Path, path: str, cookies: dict[str, str], origin: str
) -> None:
    client = _browser(config_dir)
    for name, value in cookies.items():
        client.cookies.set(name, value)
    session = client.websocket_connect(f"{SOCKETS}{path}", headers={"Origin": origin})
    with pytest.raises(WebSocketDisconnect) as refused, session:
        pass
    assert refused.value.code == 1008


@pytest.mark.parametrize(
    ("cookies", "headers", "status"),
    [
        ({}, {}, 401),
        ({COOKIE: "wrong"}, {}, 401),
        ({"leafgit_token_8801": TOKEN}, {}, 401),
        ({COOKIE: TOKEN}, {"Origin": "http://127.0.0.1:3000"}, 403),
        ({COOKIE: TOKEN}, {"Origin": "https://evil.example"}, 403),
        ({COOKIE: TOKEN}, {"Origin": ORIGIN, "Sec-Fetch-Site": "cross-site"}, 401),
    ],
)
def test_state_changing_refusals(
    config_dir: Path, cookies: dict[str, str], headers: dict[str, str], status: int
) -> None:
    client = _browser(config_dir)
    for name, value in cookies.items():
        client.cookies.set(name, value)
    res = client.post("/api/projects/x/activate", headers=headers)
    assert res.status_code == status


def test_server_log_lines_hide_the_token(config_dir: Path) -> None:
    _browser(config_dir)
    seen: list[str] = []

    class Keep(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            seen.append(record.getMessage())

    for name in ("uvicorn.access", "uvicorn.error"):
        logger = logging.getLogger(name)
        handler = Keep()
        logger.addHandler(handler)
        level = logger.level
        logger.setLevel(logging.INFO)
        try:
            logger.info('%s "%s" %d', "client", f"/ws/pty?cmd=bash&token={TOKEN}&x=1", 101)
            logger.info("%(a)s", {"a": "dict arguments are left alone"})
        finally:
            logger.removeHandler(handler)
            logger.setLevel(level)
    assert seen[0] == 'client "/ws/pty?cmd=bash&token=<hidden>&x=1" 101'
    assert TOKEN not in "".join(seen)
