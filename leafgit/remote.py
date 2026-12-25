"""LeafGit on another machine over SSH (`lgit serve` there, `lgit connect` here).

The PC keeps listening on 127.0.0.1 only. This machine holds an `ssh -L` tunnel to it and a
relay (`leafgit.relay`, its own process) in front of the tunnel. Only SSH keys are used.
"""

from __future__ import annotations

import contextlib
import dataclasses
import fcntl
import ipaddress
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from leafgit import __version__, platforms, server
from leafgit.fsutil import atomic_write_text, writing
from leafgit.git_ops import GitError, GitManager
from leafgit.registry import ProjectRegistry, get_default_config_dir

DEFAULT_TOOLBOX = "ai-agents"
FIRST_PORT = 8801
NETWORKS = ("tailscale", "zerotier", "manual")
# Words of `lgit connect`, and what the interface calls this machine.
RESERVED_NAMES = ("scan", "add", "list", "stop", "remove", "open", "login", "local")
SSH_TIMEOUT = 90.0  # `lgit up` on the PC waits for its server
READY_TIMEOUT = 30.0
REJECTED = 3  # exit status of `lgit serve import-cookies`: not signed in yet
CONTAINER_ENV = Path("/run/.containerenv")

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")
_USER = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,31}")
_LABEL = r"[A-Za-z0-9_]([A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?"
_HOSTNAME = re.compile(rf"{_LABEL}(\.{_LABEL})*\.?")
_TOOLBOX = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_TOKEN = re.compile(r"[A-Za-z0-9_-]{16,256}")


@dataclass
class Remote:
    name: str
    address: str
    user: str
    network: str  # tailscale | zerotier | manual
    toolbox: str = DEFAULT_TOOLBOX
    port: int = FIRST_PORT  # the relay's port on this machine


class RemoteError(RuntimeError):
    """A problem to show the user."""


def _is_address(address: str) -> bool:
    if "%" in address:  # an IPv6 zone may hold any text
        return False
    try:
        ipaddress.ip_address(address)
    except ValueError:
        return len(address) <= 253 and _HOSTNAME.fullmatch(address) is not None
    return True


def _validate(remote: Remote) -> Remote:
    """Nothing stored may turn into an ssh option or a shell command on either machine."""
    checks = (
        ("name", _NAME.fullmatch(str(remote.name)) and remote.name not in RESERVED_NAMES),
        ("address", _is_address(str(remote.address))),
        ("user", _USER.fullmatch(str(remote.user))),
        ("network", remote.network in NETWORKS),
        ("toolbox", remote.toolbox == "" or _TOOLBOX.fullmatch(str(remote.toolbox))),
        ("port", isinstance(remote.port, int) and 1024 <= remote.port <= 65535),
    )
    for field, good in checks:
        if not good:
            raise RemoteError(f"Invalid {field}: {getattr(remote, field)!r}")
    return remote


# --- the saved machines ---


def _file(config_dir: Path | None) -> Path:
    return (config_dir or get_default_config_dir()) / "remotes.yaml"


def list_remotes(config_dir: Path | None) -> list[Remote]:
    path = _file(config_dir)
    if not path.is_file():
        return []
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or []
        return [_validate(Remote(**entry)) for entry in raw]
    except (OSError, yaml.YAMLError, TypeError, ValueError) as exc:
        raise RemoteError(f"Cannot read {path}: {exc}") from exc


def _save(config_dir: Path | None, remotes: list[Remote]) -> None:
    data = [dataclasses.asdict(r) for r in sorted(remotes, key=lambda r: r.name)]
    atomic_write_text(_file(config_dir), yaml.safe_dump(data, sort_keys=False), mode=0o600)


def _changing(config_dir: Path | None) -> contextlib.AbstractContextManager[None]:
    """From reading the list to writing it back, no other process changes it."""
    folder = _file(config_dir).parent
    folder.mkdir(parents=True, exist_ok=True)
    return writing(folder)


def get_remote(config_dir: Path | None, name: str) -> Remote:
    for remote in list_remotes(config_dir):
        if remote.name == name:
            return remote
    raise RemoteError(f"No server named {name!r}; see `lgit connect list`.")


def add_remote(
    config_dir: Path | None,
    name: str,
    address: str,
    user: str,
    network: str = "manual",
    toolbox: str = DEFAULT_TOOLBOX,
) -> Remote:
    with _changing(config_dir):
        remotes = list_remotes(config_dir)
        if any(r.name == name for r in remotes):
            raise RemoteError(f"A server named {name!r} already exists.")
        used = {r.port for r in remotes}
        port = next(p for p in range(FIRST_PORT, 65536) if p not in used)
        remote = _validate(Remote(name, address, user, network, toolbox, port))
        _save(config_dir, [*remotes, remote])
    return remote


def remove_remote(config_dir: Path | None, name: str) -> None:
    disconnect(config_dir, name)
    with _changing(config_dir):
        _save(config_dir, [r for r in list_remotes(config_dir) if r.name != name])
    for suffix in ("json", "token", "projects.json", "log", "lock"):
        _path(config_dir, name, suffix).unlink(missing_ok=True)


# --- running commands there and here ---


def _ssh_options() -> list[str]:
    # BatchMode: never a password prompt. Unknown host keys are never accepted for the user.
    options = ["BatchMode=yes", "StrictHostKeyChecking=yes", "ConnectTimeout=8"]
    return [arg for option in options for arg in ("-o", option)]


def _ssh(
    target: str, toolbox: str, *lgit_args: str, stdin: str | None = None
) -> subprocess.CompletedProcess[str]:
    """Run `lgit ...` on another machine (inside a toolbox if set, or directly on the host)."""
    argv = (
        ["toolbox", "run", "-c", toolbox, "lgit", *lgit_args] if toolbox else ["lgit", *lgit_args]
    )
    command = shlex.join(argv)
    try:
        return subprocess.run(
            ["ssh", *_ssh_options(), "--", target, command],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=SSH_TIMEOUT,
            check=False,
            input=stdin or "",  # never a prompt waiting for the terminal
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess([], 255, "", str(exc))


def _needs_key(stderr: str) -> bool:
    return "Permission denied" in stderr or "Host key verification failed" in stderr


def _explain(remote: Remote, proc: subprocess.CompletedProcess[str]) -> RemoteError:
    target = f"{remote.user}@{remote.address}"
    detail = proc.stderr.strip()[-500:]
    if proc.returncode == 255 and _needs_key(proc.stderr):
        return RemoteError(
            f"SSH needs a key for {target}. Run in a terminal: ssh-copy-id {target}\n"
            "(no key yet: ssh-keygen -t ed25519). If the PC's host key changed, check why.\n"
            f"{detail}"
        )
    if proc.returncode == 255:
        return RemoteError(f"Cannot reach {target} over SSH: {detail}")
    return RemoteError(f"LeafGit on {remote.name} failed: {detail or proc.stdout.strip()[-500:]}")


def _run_there(remote: Remote, *lgit_args: str) -> str:
    proc = _ssh(f"{remote.user}@{remote.address}", remote.toolbox, *lgit_args)
    if proc.returncode != 0:
        raise _explain(remote, proc)
    return proc.stdout


def _json_there(remote: Remote, *lgit_args: str) -> Any:
    output = _run_there(remote, *lgit_args)
    try:
        return json.loads(output)
    except ValueError as exc:
        raise RemoteError(f"Unexpected answer from {remote.name}: {output[:200]!r}") from exc


def host_command(command: list[str]) -> list[str]:
    """Run on the host when this is a toolbox."""
    if CONTAINER_ENV.exists() and shutil.which("flatpak-spawn"):
        # without --directory it fails from a folder that only the toolbox has
        return ["flatpak-spawn", "--host", "--directory=/", *command]
    return command


def host_output(command: list[str]) -> str:
    """What a host command prints, or "" if it is missing or fails."""
    try:
        proc = subprocess.run(
            host_command(command),
            capture_output=True,
            text=True,
            errors="replace",
            timeout=15,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return proc.stdout.strip()


def send_cookies(config_dir: Path | None, name: str, provider: str, cookies: str) -> bool:
    """Have a server test and store a browser session; False if it is not signed in yet."""
    remote = get_remote(config_dir, name)
    target = f"{remote.user}@{remote.address}"
    proc = _ssh(target, remote.toolbox, "serve", "import-cookies", provider, stdin=cookies)
    if proc.returncode == REJECTED:
        return False
    if proc.returncode != 0:
        raise _explain(remote, proc)
    return True


# --- finding machines ---


def _tailscale() -> list[dict[str, Any]]:
    try:
        peers = json.loads(host_output(["tailscale", "status", "--json"]))["Peer"].values()
    except (ValueError, KeyError, TypeError, AttributeError):
        return []
    found = []
    for peer in peers:
        addresses = sorted(peer.get("TailscaleIPs") or [], key=lambda a: ":" in a)  # IPv4 first
        if not addresses or not _is_address(addresses[0]):
            continue
        name = (peer.get("DNSName") or "").split(".")[0] or peer.get("HostName") or ""
        found.append(
            {
                "network": "tailscale",
                "name": name,
                "address": addresses[0],
                "os": peer.get("OS") or "",
                "online": bool(peer.get("Online")),
            }
        )
    return found


def _zerotier_addresses() -> list[str]:
    """Every other address of the ZeroTier subnets of /22 or smaller."""
    try:
        links = json.loads(host_output(["ip", "-j", "-4", "addr", "show"]))
        own = [
            ipaddress.ip_interface(f"{info['local']}/{info['prefixlen']}")
            for link in links
            if str(link.get("ifname", "")).startswith("zt")
            for info in link.get("addr_info", [])
        ]
    except (ValueError, KeyError, TypeError, AttributeError):
        return []
    mine = {interface.ip for interface in own}
    return sorted(
        {
            str(address)
            for interface in own
            if interface.network.prefixlen >= 22
            for address in interface.network.hosts()
            if address not in mine
        },
        key=ipaddress.ip_address,
    )


def _port_open(address: str, port: int = 22) -> bool:
    try:
        with socket.create_connection((address, port), timeout=1.5):
            return True
    except OSError:
        return False


def _probe(entry: dict[str, Any], saved: dict[str, Remote]) -> dict[str, Any]:
    """Whether SSH answers with a key, and which LeafGit is behind it."""
    entry = {**entry, "ssh": "closed", "leafgit": "", "running": False}
    if not entry["online"] or not _port_open(entry["address"]):
        return entry
    known = saved.get(entry["address"])
    # Without a saved user, the SSH configuration decides.
    target = f"{known.user}@{known.address}" if known else entry["address"]
    toolbox = known.toolbox if known else DEFAULT_TOOLBOX
    proc = _ssh(target, toolbox, "serve", "status", "--json")
    if proc.returncode == 255:
        entry["ssh"] = "needs key" if _needs_key(proc.stderr) else "closed"
        return entry
    entry["ssh"] = "ready"
    try:
        info = json.loads(proc.stdout)
        entry["leafgit"] = str(info["version"])
        entry["running"] = bool(info["port"])
        entry["name"] = entry["name"] or str(info.get("hostname") or "")
    except (ValueError, KeyError, TypeError):  # an older LeafGit, or none
        old = re.search(r"LeafGit (\S+)", _ssh(target, toolbox, "--version").stdout)
        entry["leafgit"] = old.group(1) if old else ""
    return entry


def scan() -> list[dict[str, Any]]:
    """Machines on Tailscale and ZeroTier. Only on request: it probes SSH."""
    try:
        saved = {r.address: r for r in list_remotes(None)}
    except RemoteError:
        saved = {}
    found = _tailscale()
    seen = {entry["address"] for entry in found}
    others = [a for a in _zerotier_addresses() if a not in seen]
    with ThreadPoolExecutor(max_workers=64) as pool:
        found += [
            {"network": "zerotier", "name": "", "address": address, "os": "", "online": True}
            for address, is_open in zip(others, pool.map(_port_open, others), strict=True)
            if is_open
        ]
        return list(pool.map(lambda entry: _probe(entry, saved), found))


# --- the tunnel and the relay ---


def _path(config_dir: Path | None, name: str, suffix: str) -> Path:
    return (config_dir or get_default_config_dir()) / "remotes" / f"{name}.{suffix}"


def _state(config_dir: Path | None, name: str) -> dict[str, Any]:
    try:
        state = json.loads(_path(config_dir, name, "json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


@contextlib.contextmanager
def _locked(config_dir: Path | None, name: str) -> Iterator[None]:
    """One connect or disconnect at a time: the Web UI and the CLI may both ask."""
    path = _path(config_dir, name, "lock")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with path.open("a+") as fp:
        fcntl.flock(fp.fileno(), fcntl.LOCK_EX)
        yield


def _runs(pid: object, argument: str) -> bool:
    """Whether the recorded process is still the one started here (numbers get reused)."""
    if not isinstance(pid, int) or pid <= 1:
        return False
    return argument.encode() in platforms.cmdline(pid)


def _forward(upstream: int, port: int) -> str:
    return f"127.0.0.1:{upstream}:127.0.0.1:{port}"


def _tunnel_runs(state: dict[str, Any]) -> bool:
    return _runs(state.get("tunnel_pid"), str(state.get("forward")))


def _relay_runs(config_dir: Path | None, name: str, state: dict[str, Any]) -> bool:
    return _runs(state.get("relay_pid"), str(_path(config_dir, name, "token")))


def _stop(pid: int) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.kill(pid, signal.SIGTERM)
        deadline = time.monotonic() + 5
        while server._alive(pid):
            if time.monotonic() > deadline:
                os.kill(pid, signal.SIGKILL)
                break
            time.sleep(0.1)


def _start(command: list[str], port: int, log: Path, env: dict[str, str] | None = None) -> int:
    """Start a background process and wait until it listens on its port."""
    with log.open("ab") as out:
        try:
            proc = subprocess.Popen(
                command,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                start_new_session=True,  # outlives the terminal that ran `lgit connect`
                cwd=Path.home(),
            )
        except OSError as exc:
            raise RemoteError(f"Cannot run {command[0]}: {exc}") from exc
    deadline = time.monotonic() + READY_TIMEOUT
    while not server.listens(port):
        if proc.poll() is not None or time.monotonic() > deadline:
            proc.kill()
            proc.wait()
            raise RemoteError(f"{Path(command[0]).name} did not start; see {log}")
        time.sleep(0.1)
    return proc.pid


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _start_tunnel(remote: Remote, forward: str, upstream: int, log: Path) -> int:
    options = [
        "ExitOnForwardFailure=yes",
        "ServerAliveInterval=15",
        "ServerAliveCountMax=3",
        "ControlMaster=no",  # a shared connection would leave no process to stop
        "ControlPath=none",
    ]
    command = ["ssh", "-N", "-L", forward, *_ssh_options()]
    command += [arg for option in options for arg in ("-o", option)]
    return _start([*command, "--", f"{remote.user}@{remote.address}"], upstream, log)


def _start_relay(config_dir: Path, remote: Remote, upstream: int, log: Path) -> int:
    if server.listens(remote.port):
        raise RemoteError(f"Something else already listens on port {remote.port}.")
    command = [sys.executable, "-P", "-m", "leafgit.relay", "--name", remote.name]
    command += ["--listen", str(remote.port), "--upstream", str(upstream)]
    command += ["--token-file", str(_path(config_dir, remote.name, "token"))]
    command += ["--config-dir", str(config_dir)]
    env = {**os.environ, "PYTHONPATH": str(server.ROOT)} if server.is_installed() else None
    return _start(command, remote.port, log, env)


def _server_there(remote: Remote) -> dict[str, Any]:
    """Version and port of the PC's server, started if needed. It must require a token."""
    info = _json_there(remote, "serve", "status", "--json")
    if not info.get("serve"):
        raise RemoteError(f"Server mode is off on {remote.name}: run `lgit serve on` there.")
    if not info.get("port"):
        _run_there(remote, "up")
        info = _json_there(remote, "serve", "status", "--json")
    port = info.get("port")
    if not isinstance(port, int) or not 0 < port < 65536:
        raise RemoteError(f"The server on {remote.name} did not start; see `lgit logs` there.")
    return {"port": port, "version": str(info.get("version") or "")}


def connect(config_dir: Path | None, name: str) -> dict[str, Any]:
    """Tunnel to the PC and put the relay in front; return the address to open."""
    folder = (config_dir or get_default_config_dir()).resolve()
    remote = get_remote(folder, name)
    with _locked(folder, name):
        _connect(folder, remote)
    return {"url": server.url(remote.port)}


def _connect(folder: Path, remote: Remote) -> None:
    """The work of `connect`, with the lock held."""
    name = remote.name
    state = _state(folder, name)
    relay = _relay_runs(folder, name, state)
    if relay and _tunnel_runs(state):
        return
    if _tunnel_runs(state):
        _stop(state["tunnel_pid"])
    there = _server_there(remote)
    token = _run_there(remote, "serve", "token").strip()
    if not _TOKEN.fullmatch(token):
        raise RemoteError(f"{name} did not give a token.")
    atomic_write_text(_path(folder, name, "token"), token, mode=0o600)
    # A relay that is still up (it may be the caller) keeps its upstream port.
    upstream = int(state["upstream"]) if relay else _free_port()
    forward = _forward(upstream, there["port"])
    log = _path(folder, name, "log")
    state = {
        "upstream": upstream,
        "forward": forward,
        "version": there["version"],
        "relay_pid": state["relay_pid"] if relay else None,
    }
    state["tunnel_pid"] = _start_tunnel(remote, forward, upstream, log)
    if not relay:
        try:
            state["relay_pid"] = _start_relay(folder, remote, upstream, log)
        except RemoteError:
            _stop(state["tunnel_pid"])
            raise
    atomic_write_text(_path(folder, name, "json"), json.dumps(state), mode=0o600)


def dropped(config_dir: Path | None, name: str) -> bool:
    """Whether the tunnel is gone although the user did not disconnect."""
    state = _state((config_dir or get_default_config_dir()).resolve(), name)
    return "forward" in state and not _tunnel_runs(state)


def reconnect(config_dir: Path | None, name: str) -> bool:
    """Replace a tunnel that dropped, never one the user closed. For the relay."""
    folder = (config_dir or get_default_config_dir()).resolve()
    if not dropped(folder, name):
        return False
    remote = get_remote(folder, name)
    with _locked(folder, name):
        # Asked again: the user may have disconnected while this waited for the lock.
        if not dropped(folder, name) or not _relay_runs(folder, name, _state(folder, name)):
            return False
        _connect(folder, remote)
    return True


def disconnect(config_dir: Path | None, name: str) -> None:
    folder = (config_dir or get_default_config_dir()).resolve()
    get_remote(folder, name)
    with _locked(folder, name):
        state = _state(folder, name)
        if _tunnel_runs(state):
            _stop(state["tunnel_pid"])
        if _relay_runs(folder, name, state):
            if state["relay_pid"] == os.getpid():
                # Asked from the relay's own page: it stays up to show that and to reconnect.
                state = {k: state[k] for k in ("upstream", "relay_pid")}
                atomic_write_text(_path(folder, name, "json"), json.dumps(state), mode=0o600)
                return
            _stop(state["relay_pid"])
            from leafgit.desktop import forget_server_profiles  # desktop imports this module

            forget_server_profiles(name)  # a sign-in the relay was running is cut off
        _path(folder, name, "json").unlink(missing_ok=True)
        _path(folder, name, "token").unlink(missing_ok=True)


def status(config_dir: Path | None, name: str) -> dict[str, Any]:
    folder = (config_dir or get_default_config_dir()).resolve()
    remote = get_remote(folder, name)
    state = _state(folder, name)
    tunnel = _tunnel_runs(state)
    connected = tunnel and _relay_runs(folder, name, state)
    error = ""
    if "forward" in state and not connected:
        relay = _relay_runs(folder, name, state)
        what = "SSH tunnel" if relay or not tunnel else "relay"
        then = "reconnecting" if relay else "connect again"
        error = f"The {what} stopped; {then} (log: {_path(folder, name, 'log')})."
    return {
        "connected": connected,
        "url": server.url(remote.port) if connected else "",
        "version": str(state.get("version") or ""),
        "error": error,
    }


def version_warning(version: str) -> str:
    if not version or version == __version__:
        return ""
    return (
        f"The server runs LeafGit {version}, this machine {__version__}: "
        "run `lgit update` on the older one."
    )


# --- on the PC (`lgit serve`) ---


def serve_info(config_dir: Path | None = None) -> dict[str, Any]:
    """What a laptop asks first."""
    state = server.running()
    return {
        "version": __version__,
        "hostname": ProjectRegistry(config_dir).get_node_config()["device_name"]
        or socket.gethostname(),
        "port": state["port"] if state else None,
        "serve": bool(server.auth_token()),
    }


def serve_checks(user: str) -> list[tuple[str, bool, str]]:
    """(what, whether it is fine, the command that fixes it). Nothing is changed here."""
    return [
        (
            "sshd on the host",
            host_output(["systemctl", "is-active", "sshd"]) == "active",
            "on the host: sudo systemctl enable --now sshd",
        ),
        (
            "linger (jobs survive logout)",
            host_output(["loginctl", "show-user", user, "--property=Linger", "--value"]) == "yes",
            f"on the host: loginctl enable-linger {shlex.quote(user)}",
        ),
        (
            "tmux (terminals survive disconnects)",
            shutil.which("tmux") is not None,
            ("in the toolbox: " if platforms.package_kind() == "rpm" else "")
            + platforms.install_hint("tmux"),
        ),
    ]


# --- projects ---


def local_projects(config_dir: Path | None) -> list[dict[str, Any]]:
    """This machine's projects as the project picker shows them."""
    registry = ProjectRegistry(config_dir)
    active = registry.get_active()
    rows = []
    for project in registry.list_projects():
        branch, changes = "", 0
        with contextlib.suppress(GitError, OSError):
            found = GitManager(project.path).status()
            branch = found.branch
            changes = len({*found.modified, *found.staged, *found.untracked})
        rows.append(
            {
                "name": project.name,
                "path": project.local_path,
                "branch": branch,
                "changes": changes,
                "active": active is not None and active.name == project.name,
            }
        )
    return rows


def remote_projects(config_dir: Path | None, name: str) -> list[dict[str, Any]]:
    """The server's projects; the last list seen, marked `cached`, when it cannot be asked."""
    remote = get_remote(config_dir, name)
    cache = _path(config_dir, name, "projects.json")
    if status(config_dir, name)["connected"]:
        with contextlib.suppress(RemoteError, TypeError, ValueError):
            rows = [dict(row) for row in _json_there(remote, "serve", "projects")]
            atomic_write_text(cache, json.dumps(rows), mode=0o600)
            return [{**row, "cached": False} for row in rows]
    try:
        return [{**row, "cached": True} for row in json.loads(cache.read_text(encoding="utf-8"))]
    except (OSError, ValueError, TypeError):
        return []
