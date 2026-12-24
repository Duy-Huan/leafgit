"""New releases of LeafGit and of the TeX Live packages: look for them and install them.

Each install gets its own kind of package: dnf for the RPM, apt for the .deb (also inside
WSL2 on Windows) and Apple's installer for the macOS package.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import subprocess
import sys
import tempfile
import urllib.request
from collections.abc import Callable
from http.client import HTTPException
from pathlib import Path

from leafgit import __version__, platforms, plugins, server
from leafgit.desktop import Desktop
from leafgit.fsutil import os_error_text

REPOSITORY = "Duy-Huan/leafgit"
RELEASE_API = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
DOWNLOADS = f"https://github.com/{REPOSITORY}/releases/download"
MAX_PACKAGE = 200 * 1024 * 1024
CHECK_EVERY = 24 * 3600
TEX = "texlive*"  # not pinned: papers are compiled with what Fedora currently ships


class UpdateError(Exception):
    """A problem to show the user."""


def version_tuple(text: str) -> tuple[int, ...]:
    if not re.fullmatch(r"\d{1,5}\.\d{1,5}\.\d{1,5}", text):
        raise UpdateError(f"Unexpected version: {text!r}")
    return tuple(map(int, text.split(".")))


def latest_release() -> tuple[str, str, str]:
    """Version of the newest release, its page and the sha256 of this install's package."""
    request = urllib.request.Request(RELEASE_API, headers={"User-Agent": "LeafGit"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            data = json.loads(response.read(1_000_000))
        version = str(data["tag_name"]).removeprefix("v")
        version_tuple(version)
        digests = {a["name"]: str(a.get("digest") or "") for a in data.get("assets", [])}
        notes = str(data.get("html_url", ""))
    except (OSError, HTTPException) as exc:
        raise UpdateError(f"Could not ask GitHub: {os_error_text(exc)}") from exc
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise UpdateError("Could not ask GitHub: it gave an unexpected answer.") from exc
    digest = digests.get(package_name(version), "").removeprefix("sha256:")
    return version, notes, digest


def rpm_name(version: str) -> str:
    return f"leafgit-{version}-1.noarch.rpm"


def package_name(version: str) -> str:
    """The release file this install updates itself with."""
    kind, machine = platforms.package_kind(), platform.machine()
    if kind == "deb":
        arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(machine)
        if not arch:
            raise UpdateError(f"There is no .deb for {machine}.")
        return f"leafgit_{version}_{arch}.deb"
    if kind == "macos":
        arch = {"x86_64": "x86_64", "arm64": "arm64"}.get(machine)
        if not arch:
            raise UpdateError(f"There is no macOS package for {machine}.")
        return f"leafgit-{version}-macos-{arch}.pkg"
    return rpm_name(version)


def installer() -> str:
    """The program that installs this kind of package; it asks for the password."""
    return {"rpm": "dnf", "deb": "apt", "macos": "installer", "npm": "npm"}[
        platforms.package_kind()
    ]


def install_command(package: Path) -> list[str]:
    kind = platforms.package_kind()
    if kind == "deb":
        return ["sudo", "apt-get", "install", str(package)]
    if kind == "macos":
        return ["sudo", "installer", "-pkg", str(package), "-target", "/"]
    return ["sudo", "dnf", "install", str(package)]


def _output(command: list[str]) -> tuple[int, str]:
    try:
        proc = subprocess.run(command, capture_output=True, text=True, timeout=300, check=False)
    except (OSError, subprocess.SubprocessError):
        return -1, ""
    return proc.returncode, proc.stdout


def tex_year() -> str:
    """Which TeX Live is installed, or "" if it cannot be told."""
    kind = platforms.package_kind()
    if kind in ("macos", "npm"):  # MacTeX, BasicTeX or system TeX outside the package manager
        found = re.search(r"TeX Live [^\n]*version (\d{4})", _output(["tlmgr", "--version"])[1])
        return found[1] if found else ""
    if kind == "deb":
        code, out = _output(["dpkg-query", "-W", "-f", "${Version}", "texlive-base"])
    else:
        code, out = _output(["rpm", "-q", "--qf", "%{VERSION}", "texlive-base"])
    return out[:4] if code == 0 else ""


def _apt_tex() -> list[str] | None:
    """The TeX Live packages apt would upgrade, from its own lists (no password needed)."""
    code, out = _output(["apt-get", "-s", "upgrade"])
    if code != 0:
        return None
    return [line.split()[1] for line in out.splitlines() if line.startswith("Inst texlive")]


def tex_pending(refresh: bool = False) -> int | None:
    """How many TeX Live packages have an update; None if nothing can say."""
    kind = platforms.package_kind()
    if kind in ("macos", "npm"):
        return None
    if kind == "deb":
        names = _apt_tex()
        return None if names is None else len(names)
    command = ["dnf", "-q", "check-upgrade", *(["--refresh"] if refresh else []), TEX]
    code, out = _output(command)
    if code not in (0, 100):  # 100: there are updates
        return None
    return sum(line.startswith("texlive") for line in out.splitlines())


def check(config_dir: Path | None = None) -> bool:
    """Record for the Web UI whether a newer release exists."""
    desktop = Desktop(config_dir)
    tex = {"tex_year": tex_year(), "tex_pending": tex_pending(), "plugins": plugins.report()}
    tex["installed"] = __version__  # a result from before an update is not trusted
    info = {"latest": "", "notes": "", "available": False}
    try:
        version, notes, _ = latest_release()
        info = {
            "latest": version,
            "notes": notes,
            "available": version_tuple(version) > version_tuple(__version__),
        }
    except UpdateError as exc:
        desktop.set_status("version", "error", str(exc), **info, **tex)
        return False
    desktop.set_status("version", "success", "", **info, **tex)
    return bool(info["available"])


def download(version: str, digest: str, folder: Path) -> Path:
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise UpdateError(f"Release {version} has no checksum for {package_name(version)}.")
    address = f"{DOWNLOADS}/v{version}/{package_name(version)}"
    try:
        with urllib.request.urlopen(address, timeout=300) as response:
            content = response.read(MAX_PACKAGE + 1)
    except (OSError, HTTPException) as exc:
        raise UpdateError(f"Download failed: {os_error_text(exc)}") from exc
    if len(content) > MAX_PACKAGE or hashlib.sha256(content).hexdigest() != digest:
        raise UpdateError("The downloaded file does not match the release; nothing installed.")
    target = folder / package_name(version)
    target.write_bytes(content)
    return target


def _need_terminal() -> None:
    if not sys.stdin.isatty():
        raise UpdateError(f"Run `lgit update` in a terminal: {installer()} asks for your password.")


def update(
    say: Callable[[str], None],
    tex: bool = True,
    confirm: Callable[[str], bool] | None = None,
) -> None:
    """Install the newest release, then newer TeX Live packages and plugins.

    Plugins are third-party code, so they are only offered when `confirm` can ask the user.
    """
    if not server.is_installed():
        raise UpdateError("This is a development checkout; update it with git.")
    _update_leafgit(say)
    if tex:
        update_tex(say)
    if confirm:
        update_plugins(say, confirm)


def update_plugins(
    say: Callable[[str], None],
    confirm: Callable[[str], bool],
    names: tuple[str, ...] = plugins.NAMES,
) -> bool:
    """Offer each plugin's newest version; one failing leaves the others. True if none did."""
    fine = True
    for name in names:
        try:
            plugins.update(name, say, confirm)
        except plugins.PluginError as exc:
            say(f"{name}: {exc}")
            fine = False
    return fine


def update_tex(say: Callable[[str], None]) -> None:
    kind = platforms.package_kind()
    if kind == "macos":
        say("TeX Live on macOS is updated with: sudo tlmgr update --self --all")
        return
    if kind == "npm":
        say("Update TeX Live with your system package manager or tlmgr.")
        return
    if kind == "deb":  # apt's lists are only as new as the last `apt-get update`
        _need_terminal()
        subprocess.run(["sudo", "apt-get", "update"], check=False)
    pending = tex_pending(refresh=True)
    if pending is None:
        say("Could not check the TeX Live packages; try again later.")
        return
    if pending == 0:
        say(f"TeX Live {tex_year()} packages are up to date.")
        return
    _need_terminal()
    say(f"Updating {pending} TeX Live package(s)...")
    command = ["sudo", "dnf", "upgrade", "--refresh", TEX]
    if kind == "deb":
        command = ["sudo", "apt-get", "install", "--only-upgrade", *(_apt_tex() or [])]
    if subprocess.run(command, check=False).returncode:
        raise UpdateError(f"{installer()} did not update TeX Live.")
    say(f"TeX Live {tex_year()} packages updated.")


def _update_leafgit(say: Callable[[str], None]) -> None:
    """Install the newest release and restart the server if it was running."""
    version, _, digest = latest_release()
    if version_tuple(version) <= version_tuple(__version__):
        say(f"{__version__} is the newest version.")
        return
    if platforms.package_kind() == "npm":
        say(f"Installed via npm. Update with: npm install -g @winxkin/leafgit@{version}")
        return
    _need_terminal()
    with tempfile.TemporaryDirectory() as tmp:
        say(f"Downloading {version}...")
        package = download(version, digest, Path(tmp))
        if platforms.package_kind() == "deb":  # apt reads it as its own unprivileged user
            os.chmod(tmp, 0o755)
            package.chmod(0o644)
        state = server.running()
        server.down()
        try:
            installed = subprocess.run(install_command(package), check=False)
        except OSError as exc:
            raise UpdateError(f"Could not run {installer()}: {os_error_text(exc)}") from exc
        finally:  # also after Ctrl+C at the password
            if state:
                # The new files, not the modules this process already holds.
                command = [platforms.launcher(), "up", "--port", str(state["port"])]
                subprocess.run(command, check=False)
    if installed.returncode != 0:
        raise UpdateError(
            f"{installer()} did not install {version}; {__version__} is still in use."
        )
    say(f"Updated to {version}.")
