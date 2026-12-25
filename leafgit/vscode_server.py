"""VS Code in the Web IDE: code-server in LeafGit's own folder, on a private Unix socket.

Nothing is downloaded unless the author runs `lgit vscode install` in a terminal. Versions and
checksums are pinned below. code-server is a full shell with no password of its own, so its
only door is a socket (mode 600, folder 700) that the web server proxies under `/vscode/`
behind the same checks as `/api`.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import platform
import shutil
import signal
import socket
import stat
import subprocess
import tarfile
import tempfile
import time
import urllib.request
from collections.abc import Iterator
from http.client import HTTPException
from pathlib import Path
from typing import Any

from leafgit import platforms, server
from leafgit.fsutil import atomic_write_text, os_error_text

CODE_SERVER_VERSION = "4.149.1"
# arch of the release file -> sha256 of code-server-<version>-linux-<arch>.tar.gz
CODE_SERVER_SHA256 = {
    "amd64": "28d330e82b77898d1340e8cc1cd9a811b5e6134e321120a93ae8f92e0241e2fe",
    "arm64": "4892a40b95b68cf3b839dff4b4e73eba1dbf8fc574a485604f735b635ff655a1",
}
CODE_SERVER_URL = (
    "https://github.com/coder/code-server/releases/download/v{version}/"
    "code-server-{version}-linux-{arch}.tar.gz"
)
EXTENSION_ID = "James-Yu.latex-workshop"
EXTENSION_VERSION = "10.20.1"
EXTENSION_SHA256 = "f1ba8a6a2269a03b4fa53770e117bf0249b1f2af8366db2a2b816452915163e9"
EXTENSION_URL = (
    "https://open-vsx.org/api/James-Yu/latex-workshop/{version}/file/"
    "James-Yu.latex-workshop-{version}.vsix"
)
INSTALL_COMMAND = "lgit vscode install"

# Written once; what the author changes afterwards stays.
SETTINGS: dict[str, Any] = {
    "latex-workshop.latex.outDir": "%WORKSPACE_FOLDER%/build",  # where LeafGit compiles
    "extensions.autoUpdate": False,
    "extensions.autoCheckUpdates": False,
    "telemetry.telemetryLevel": "off",
    "update.mode": "none",
    "chat.disableAIFeatures": True,  # no Copilot panel over the paper
    "workbench.secondarySideBar.defaultVisibility": "hidden",
    "workbench.colorTheme": "Default Dark Modern",
    "files.watcherExclude": {"**/.leafgit/**": True},
    "search.exclude": {"**/.leafgit/**": True},
    "files.exclude": {"**/.leafgit/**": True},
}

_ARCH = {"x86_64": "amd64", "aarch64": "arm64"}
_MAX_SOCKET_PATH = 100  # a Unix socket address holds 107 bytes
START_TIMEOUT = 60.0
STOP_TIMEOUT = 10.0
# Never handed to code-server and so to its terminals.
_HIDDEN_ENV = {"LEAFGIT_AUTH_TOKEN", "PASSWORD", "HASHED_PASSWORD", "PORT", "TMUX", "TMUX_PANE"}
# A LeafGit started from a VS Code terminal must not make code-server talk to that window.
_HIDDEN_PREFIXES = ("VSCODE_", "CODE_SERVER_", "CS_", "ELECTRON_")


class VSCodeError(Exception):
    """A problem to show the user."""


def base_dir() -> Path:
    return server.app_dir() / "vscode"


def binary() -> Path:
    return base_dir() / "code-server" / "bin" / "code-server"


def log_file() -> Path:
    return base_dir() / "server.log"


def _marker() -> Path:
    return base_dir() / "installed.json"


def _process_file() -> Path:
    return base_dir() / "process.json"


def socket_path() -> Path:
    path = base_dir() / "run" / "code.sock"
    if len(os.fsencode(path)) <= _MAX_SOCKET_PATH:
        return path
    key = hashlib.sha256(os.fsencode(base_dir())).hexdigest()[:12]
    return Path(tempfile.gettempdir()) / f"leafgit-vscode-{os.getuid()}-{key}" / "code.sock"


def _private_dir(path: Path) -> None:
    """A folder only this user can enter; refuse one that somebody else made."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise VSCodeError(f"{path} is not a private folder of this user; remove it.")
    path.chmod(0o700)


def installed_versions() -> dict[str, str] | None:
    try:
        data = json.loads(_marker().read_text(encoding="utf-8"))
        found = {key: str(data[key]) for key in ("code_server", "latex_workshop")}
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return found if binary().is_file() else None


def status() -> dict[str, Any]:
    found = installed_versions()
    wanted = {"code_server": CODE_SERVER_VERSION, "latex_workshop": EXTENSION_VERSION}
    return {
        "installed": found is not None,
        "versions": found,
        "pinned": wanted,
        "outdated": found is not None and found != wanted,
        "running": running() is not None,
        "command": INSTALL_COMMAND,
        "path": str(base_dir()),
    }


def arch() -> str:
    machine = platform.machine()
    if machine not in _ARCH:
        raise VSCodeError(f"code-server has no pinned build for {machine}.")
    return _ARCH[machine]


def _download(url: str, target: Path, sha256: str) -> None:
    digest = hashlib.sha256()
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "leafgit"})
        with urllib.request.urlopen(request, timeout=60) as source, target.open("wb") as out:
            while chunk := source.read(1 << 20):
                digest.update(chunk)
                out.write(chunk)
    except (OSError, HTTPException) as exc:
        raise VSCodeError(f"Could not download {url}: {os_error_text(exc)}") from exc
    if digest.hexdigest() != sha256:
        raise VSCodeError(f"Checksum mismatch for {url}; nothing was installed.")


def clean_env() -> dict[str, str]:
    hidden = _HIDDEN_ENV | ({"PYTHONPATH"} if server.is_installed() else set())
    return {
        key: value
        for key, value in os.environ.items()
        if key not in hidden and not key.startswith(_HIDDEN_PREFIXES)
    }


def _common_args() -> list[str]:
    base = base_dir()
    return [
        str(binary()),
        "--config",
        str(base / "config.yaml"),
        "--user-data-dir",
        str(base / "data"),
        "--extensions-dir",
        str(base / "extensions"),
    ]


def _write_settings() -> None:
    path = base_dir() / "data" / "User" / "settings.json"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, json.dumps(SETTINGS, indent=2) + "\n")


def install() -> None:
    """Download both pinned files, check them, then replace the installed copy."""
    if platforms.is_macos():  # only Linux builds are pinned
        raise VSCodeError("The VS Code tab is not available on macOS yet.")
    machine = arch()
    base = base_dir()
    _private_dir(base)
    with tempfile.TemporaryDirectory(prefix="stage-", dir=base) as tmp:
        stage = Path(tmp)
        archive, vsix = stage / "code-server.tar.gz", stage / "latex-workshop.vsix"
        url = CODE_SERVER_URL.format(version=CODE_SERVER_VERSION, arch=machine)
        _download(url, archive, CODE_SERVER_SHA256[machine])
        _download(EXTENSION_URL.format(version=EXTENSION_VERSION), vsix, EXTENSION_SHA256)
        with tarfile.open(archive) as tar:
            tar.extractall(stage / "unpacked", filter="data")
        unpacked = stage / "unpacked" / f"code-server-{CODE_SERVER_VERSION}-linux-{machine}"
        if not (unpacked / "bin" / "code-server").is_file():
            raise VSCodeError("The code-server archive does not have the expected layout.")
        stop()
        _marker().unlink(missing_ok=True)
        shutil.rmtree(base / "code-server", ignore_errors=True)
        shutil.rmtree(base / "extensions", ignore_errors=True)
        unpacked.rename(base / "code-server")
        atomic_write_text(base / "config.yaml", "auth: none\n", mode=0o600)
        # The extension is installed in place: VS Code records absolute paths.
        done = subprocess.run(
            [*_common_args(), "--install-extension", str(vsix)],
            env=clean_env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )
        if done.returncode != 0:
            raise VSCodeError(f"Could not install {EXTENSION_ID}: {done.stderr or done.stdout}")
    _write_settings()
    versions = {"code_server": CODE_SERVER_VERSION, "latex_workshop": EXTENSION_VERSION}
    atomic_write_text(_marker(), json.dumps(versions))


def remove() -> bool:
    """Delete code-server, its extensions and its settings; return whether any were there."""
    stop()
    if not base_dir().exists():
        return False
    shutil.rmtree(base_dir())
    return True


def running() -> int | None:
    """The process id of the code-server this folder started, if it is still that process."""
    try:
        pid = int(json.loads(_process_file().read_text(encoding="utf-8"))["pid"])
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return pid if os.fsencode(socket_path()) in cmdline else None


def _connects(path: Path) -> bool:
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(2)
        return sock.connect_ex(str(path)) == 0


@contextlib.contextmanager
def _lock() -> Iterator[None]:
    """Two browser tabs asking at once must not start two code-servers."""
    with (base_dir() / "start.lock").open("a+") as fp:
        fcntl.flock(fp.fileno(), fcntl.LOCK_EX)
        yield


def start() -> int:
    """Start code-server unless it already answers; return its process id."""
    if installed_versions() is None:
        raise VSCodeError(f"VS Code is not installed. Run `{INSTALL_COMMAND}` in a terminal.")
    path = socket_path()
    _private_dir(path.parent)
    with _lock():
        pid = running()
        if pid is not None and _connects(path):
            return pid
        stop()
        command = [
            *_common_args(),
            "--socket",
            str(path),
            "--socket-mode",
            "600",
            "--auth",
            "none",
            "--disable-telemetry",
            "--disable-update-check",
            "--ignore-last-opened",
        ]
        with log_file().open("ab") as log:
            proc = subprocess.Popen(
                command,
                env=clean_env(),
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,  # so `stop` reaches its helpers too
                cwd=Path.home(),
            )
        atomic_write_text(_process_file(), json.dumps({"pid": proc.pid}), mode=0o600)
        deadline = time.monotonic() + START_TIMEOUT
        while not _connects(path):
            if proc.poll() is not None or time.monotonic() > deadline:
                stop()
                raise VSCodeError(f"VS Code did not start; see {log_file()}")
            time.sleep(0.1)
        path.chmod(0o600)
        return proc.pid


def stop() -> bool:
    """Stop code-server and its helpers; return whether it was running."""
    pid = running()
    if pid is not None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(pid, signal.SIGTERM)
        deadline = time.monotonic() + STOP_TIMEOUT
        while server._alive(pid):
            if time.monotonic() > deadline:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(pid, signal.SIGKILL)
                break
            time.sleep(0.1)
    _process_file().unlink(missing_ok=True)
    socket_path().unlink(missing_ok=True)
    return pid is not None
