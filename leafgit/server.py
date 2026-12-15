"""Where LeafGit is installed, and its background Web/MCP server (no systemd: `lgit up`)."""

from __future__ import annotations

import contextlib
import fcntl
import html
import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from leafgit import __version__, platforms
from leafgit.fsutil import atomic_write_text
from leafgit.registry import get_default_config_dir

DEFAULT_PORT = 8765
READY_TIMEOUT = 60.0
STOP_TIMEOUT = 15.0
SYNC_TIMEOUT = 120.0


class ServiceError(Exception):
    """A problem to show the user."""


class SyncBusy(ServiceError):
    """Stopping now could cut a push to Overleaf in half."""


# The package's folder when installed, the checkout otherwise.
ROOT = platforms.ROOT
SKILLS_INSTALLER = (
    ROOT if platforms.package_kind() == "macos" else Path("/usr/share/leafgit")
) / "global-skills/install-global-skills.sh"


def app_dir() -> Path:
    """Per-user state: LeafGit's Firefox profile and the running server."""
    env = os.environ.get("LEAFGIT_APP_DIR")
    return Path(env) if env else Path.home() / ".local/share/leafgit"


def is_installed() -> bool:
    """Whether this process runs from a package (not a development checkout)."""
    return (ROOT / "lgit.py").is_file()


def setup_env() -> None:
    """Make the bundled tools findable and keep their sign-ins in LeafGit's own folder."""
    if not is_installed():
        return
    # Compiles and terminals started by LeafGit must not import its libraries.
    os.environ.pop("PYTHONPATH", None)
    paths = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p != str(ROOT / "bin")]
    if platforms.package_kind() == "macos":  # Homebrew and MacTeX, whoever started us
        paths += [p for p in platforms.MAC_PATHS if p not in paths]
    os.environ["PATH"] = os.pathsep.join([str(ROOT / "bin"), *paths])
    os.environ.setdefault("NOTEBOOKLM_HOME", str(get_default_config_dir() / "notebooklm"))


def url(port: int) -> str:
    return f"http://127.0.0.1:{port}"


def answers(address: str) -> bool:
    try:
        with urllib.request.urlopen(address, timeout=2):
            return True
    except urllib.error.HTTPError:
        return True
    except OSError:
        return False


def listens(port: int) -> bool:
    """Whether anything, web server or not, already holds the port."""
    with socket.socket() as sock:
        sock.settimeout(2)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _state_file() -> Path:
    return app_dir() / "server.json"


def log_file() -> Path:
    return app_dir() / "server.log"


def token_file() -> Path:
    """There while server mode (`lgit serve on`) is on."""
    return get_default_config_dir() / "server_token"


def auth_token() -> str:
    try:
        return token_file().read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return ""


def _login_file() -> Path:
    return get_default_config_dir() / "open.html"


def login_page(port: int) -> Path:
    """A private page that signs the browser in: the token stays off command lines."""
    target = f"{url(port)}/?token={urllib.parse.quote(auth_token(), safe='')}"
    page = f'<meta http-equiv="refresh" content="0;url={html.escape(target)}">\n'
    atomic_write_text(_login_file(), page, mode=0o600)
    return _login_file()


def running() -> dict[str, Any] | None:
    """The server started by `up`, if its process is still that server."""
    try:
        state = json.loads(_state_file().read_text(encoding="utf-8"))
        pid, port = int(state["pid"]), int(state["port"])
        cmdline = platforms.cmdline(pid)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if b"leafgit.cli" not in cmdline or str(port).encode() not in cmdline:
        return None  # the number now belongs to another process
    return {"pid": pid, "port": port, "version": state.get("version")}


def up(port: int | None = None) -> int:
    """Start the server in the background (localhost only); return its port."""
    state = running()
    if state:
        if port and port != state["port"]:
            raise ServiceError(f"Already running on port {state['port']}; `lgit down` first.")
        if state["version"] == __version__:
            return int(state["port"])
        port = int(state["port"])  # an upgrade: the running one still has the old code
        down()
    port = port or DEFAULT_PORT
    if listens(port):
        hint = "an old LeafGit container? On the host: podman rm -f leafgit"
        raise ServiceError(
            f"Something else already listens on port {port} ({hint}). "
            "Or start on another port: lgit up --port <number>."
        )
    app_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
    from leafgit.mesh_share import is_mesh_share_enabled

    token = auth_token()
    bind_host = "0.0.0.0" if (token and is_mesh_share_enabled()) else "127.0.0.1"
    # -P: files in the home folder must not shadow the libraries.
    command = [sys.executable, "-P", "-m", "leafgit.cli", "ui", "--host", bind_host]
    command += ["--port", str(port)]
    env = dict(os.environ)
    env["LEAFGIT_BIND_HOST"] = bind_host
    if is_installed():
        env["PYTHONPATH"] = str(ROOT)
    if token:  # in the environment: command lines are visible to everyone
        env["LEAFGIT_AUTH_TOKEN"] = token
    with log_file().open("ab") as log:
        proc = subprocess.Popen(
            command,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,  # outlives the terminal that ran `lgit up`
            cwd=Path.home(),
        )
    started = {"pid": proc.pid, "port": port, "host": bind_host, "version": __version__}
    atomic_write_text(_state_file(), json.dumps(started), mode=0o600)
    deadline = time.monotonic() + READY_TIMEOUT
    while not answers(url(port)):
        if proc.poll() is not None or time.monotonic() > deadline:
            proc.kill()
            _state_file().unlink(missing_ok=True)
            raise ServiceError(f"LeafGit did not start; see {log_file()}")
        time.sleep(0.2)
    return port


@contextlib.contextmanager
def no_sync(timeout: float | None = None) -> Iterator[None]:
    """Hold every sync lock: stopping halfway through a push could lose files."""
    deadline = time.monotonic() + (SYNC_TIMEOUT if timeout is None else timeout)
    held = []
    try:
        for path in sorted(get_default_config_dir().glob("sync-*.lock")):
            fp = path.open("a+")
            held.append(fp)
            while True:
                try:
                    fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic() > deadline:
                        raise SyncBusy("A sync is still running; try again later.") from None
                    time.sleep(0.5)
        yield
    finally:
        for fp in held:
            fp.close()


def _alive(pid: int) -> bool:
    with contextlib.suppress(ChildProcessError):
        os.waitpid(pid, os.WNOHANG)  # reap it when this process started it
    return platforms.alive(pid)


def down() -> bool:
    """Stop the server; return whether one was running."""
    state = running()
    if not state:
        _state_file().unlink(missing_ok=True)
        _stop_vscode()  # `lgit ui` in a terminal may have left one
        return False
    pid = int(state["pid"])
    with no_sync():
        os.killpg(pid, signal.SIGTERM)
        deadline = time.monotonic() + STOP_TIMEOUT
        while _alive(pid):
            if time.monotonic() > deadline:
                os.killpg(pid, signal.SIGKILL)
                break
            time.sleep(0.2)
    _state_file().unlink(missing_ok=True)
    _stop_vscode()  # in its own process group, so it survives a killed server
    return True


def _stop_vscode() -> None:
    from leafgit import vscode_server  # it imports this module

    vscode_server.stop()


def serve_on() -> int:
    """Require a token from now on, (re)starting the server; return its port."""
    state = running()
    down()
    if not auth_token():
        token_file().parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(token_file(), secrets.token_urlsafe(32), mode=0o600)
    return up(int(state["port"]) if state else None)


def serve_off() -> bool:
    """Drop the token; a running server is restarted without it (return whether one was)."""
    from leafgit.mesh_share import set_mesh_share_enabled

    state = running()
    down()
    # A terminal of the Web UI carries the server's token: the new server must not inherit it.
    if os.environ.get("LEAFGIT_AUTH_TOKEN") == auth_token():
        os.environ.pop("LEAFGIT_AUTH_TOKEN", None)
    token_file().unlink(missing_ok=True)
    _login_file().unlink(missing_ok=True)
    set_mesh_share_enabled(False)
    if state:
        up(int(state["port"]))
    return state is not None


def serve_share_on() -> int:
    """Enable Tailscale/ZeroTier direct browser sharing (0.0.0.0 + token) and (re)start."""
    from leafgit.mesh_share import ensure_share_token, set_mesh_share_enabled

    state = running()
    down()
    ensure_share_token()
    set_mesh_share_enabled(True)
    return up(int(state["port"]) if state else None)


def serve_share_off() -> bool:
    """Disable direct network sharing and bind back to 127.0.0.1."""
    from leafgit.mesh_share import set_mesh_share_enabled

    state = running()
    down()
    set_mesh_share_enabled(False)
    if state:
        up(int(state["port"]))
    return state is not None


def serve_share_rotate() -> int:
    """Rotate the auth token so old share links stop working, and (re)start."""
    from leafgit.mesh_share import ensure_share_token

    state = running()
    down()
    ensure_share_token(rotate=True)
    return up(int(state["port"]) if state else None)


def schedule_share_restart(action: str) -> None:
    """Run a server restart helper in a detached session so the server never kills itself."""
    env = dict(os.environ)
    if is_installed():
        env["PYTHONPATH"] = str(ROOT)
    cmd = [
        sys.executable,
        "-P",
        "-c",
        "import sys, time; time.sleep(0.35); "
        "from leafgit import server; getattr(server, sys.argv[1])()",
        action,
    ]
    subprocess.Popen(
        cmd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        cwd=Path.home(),
    )
