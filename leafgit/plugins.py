"""The two unofficial tools LeafGit drives, as plugins it can update from their own projects.

Each ships inside the RPM (``/usr/lib/leafgit/plugins/<name>``). A newer upstream version is
installed beside it in ``/var/lib/leafgit/plugins/<name>``; removing the package removes both.
Stdlib only: the ``overleaf`` and ``notebooklm`` launchers import this module.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from typing import Any

from leafgit.fsutil import os_error_text  # stdlib only, like this module

BUNDLED = Path(__file__).resolve().parent.parent / "plugins"
UPDATED = Path("/var/lib/leafgit/plugins")
NAMES = ("overleaf", "notebooklm")
PYPI = "https://pypi.org/pypi/notebooklm-py/json"
OVERLEAF_REPO = "dylantmoore/overleaf-cli"
MAX_DOWNLOAD = 50 * 1024 * 1024


class PluginError(Exception):
    """A problem to show the user."""


@dataclass
class Plugin:
    name: str
    version: str  # the one in use; "" if the package has none (a development checkout)
    folder: Path
    updated: bool  # newer than what the RPM ships


@dataclass
class Release:
    version: str
    url: str
    sha256: str = ""  # of the download, when the project publishes one


def _info(folder: Path) -> dict[str, str]:
    try:
        data = json.loads((folder / "plugin.json").read_text(encoding="utf-8"))
        return {str(k): str(v) for k, v in data.items()}
    except (OSError, ValueError, AttributeError):
        return {}


def _number(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version)[:4])


def _patch_digest() -> str:
    try:
        return hashlib.sha256((BUNDLED / "overleaf" / "patch.py").read_bytes()).hexdigest()
    except OSError:
        return ""


def plugin(name: str) -> Plugin:
    """The copy to run: an update only while it still fits the installed LeafGit."""
    if name not in NAMES:
        raise PluginError(f"Unknown plugin '{name}'; there are: {', '.join(NAMES)}.")
    bundled, updated = _info(BUNDLED / name), _info(UPDATED / name)
    fits = False
    if bundled and updated:
        if name == "notebooklm":
            fits = _number(updated.get("version", "")) > _number(bundled["version"])
        else:  # patched by LeafGit: made with this release's patch, on this release's pin
            fits = (updated.get("patch"), updated.get("base")) == (
                _patch_digest(),
                bundled["version"],
            )
    folder = (UPDATED if fits else BUNDLED) / name
    return Plugin(name, (updated if fits else bundled).get("version", ""), folder, fits)


def _get(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "LeafGit"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            content: bytes = response.read(MAX_DOWNLOAD + 1)
    except (OSError, HTTPException) as exc:
        raise PluginError(f"Download failed: {os_error_text(exc)}") from exc
    if len(content) > MAX_DOWNLOAD:
        raise PluginError(f"Download is too large: {url}")
    return content


def latest(name: str) -> Release:
    """What the tool's own project currently publishes."""
    try:
        if name == "notebooklm":
            data = json.loads(_get(PYPI))
            version = str(data["info"]["version"])
            wheel = next(f for f in data["urls"] if f["filename"].endswith("-py3-none-any.whl"))
            release = Release(version, str(wheel["url"]), str(wheel["digests"]["sha256"]))
            valid = bool(re.fullmatch(r"\d+(\.\d+){1,3}", version)) and release.url.startswith(
                "https://files.pythonhosted.org/"
            )
        else:
            data = json.loads(_get(f"https://api.github.com/repos/{OVERLEAF_REPO}/commits/main"))
            version = str(data["sha"])
            url = f"https://codeload.github.com/{OVERLEAF_REPO}/tar.gz/{version}"
            release = Release(version, url)
            valid = bool(re.fullmatch(r"[0-9a-f]{40}", version))
    except (ValueError, KeyError, TypeError, StopIteration) as exc:
        raise PluginError(f"Unexpected answer about {name}: {exc}") from exc
    if not valid:
        raise PluginError(f"Unexpected answer about {name}.")
    return release


def newer(current: Plugin, release: Release) -> bool:
    if current.name == "notebooklm":
        return _number(release.version) > _number(current.version)
    return release.version != current.version


def _run(command: list[str], home: Path) -> str:
    """Test-run downloaded code, only ever after the user agreed to it."""
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(home)}  # no sign-ins to reach
    try:
        proc = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
            env=env,
            cwd=home,
            # no terminal to read from, and none of the caller's sudo ticket
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise PluginError(f"The new version does not run: {exc}") from exc
    return proc.stdout + proc.stderr


def notebooklm_command(folder: Path) -> list[str]:
    # The .deb and the macOS package keep the libraries notebooklm needs beside LeafGit.
    root = str(Path(__file__).resolve().parent.parent)
    code = (
        f"import sys; sys.path.insert(0, sys.argv.pop(1)); sys.path.insert(1, {root!r}); "
        "from notebooklm.notebooklm_cli import main; sys.argv[0] = 'notebooklm'; sys.exit(main())"
    )
    return [sys.executable, "-P", "-c", code, str(folder / "vendor")]


def _stage_notebooklm(release: Release, content: bytes, stage: Path) -> None:
    if hashlib.sha256(content).hexdigest() != release.sha256:
        raise PluginError("The download does not match what PyPI published.")
    # A wheel is a zip of the files themselves: unpacking runs nothing.
    with zipfile.ZipFile(io.BytesIO(content)) as wheel:
        wheel.extractall(stage / "vendor")
    command = notebooklm_command(stage)
    for args, expected in ((["--version"], release.version), (["source", "list", "--help"], "-n")):
        if expected not in _run([*command, *args], stage):
            raise PluginError(
                f"notebooklm-py {release.version} does not run here (it may need a newer LeafGit)."
            )


def _dependencies(folder: Path) -> Any:
    package = json.loads((folder / "package.json").read_text(encoding="utf-8"))
    return package.get("dependencies", {})


def _stage_overleaf(release: Release, content: bytes, stage: Path) -> None:
    unpacked = stage / "unpacked"
    with tarfile.open(fileobj=io.BytesIO(content), mode="r:gz") as archive:
        archive.extractall(unpacked, filter="data")
    (source,) = unpacked.iterdir()
    target = stage / "overleaf-cli"
    source.rename(target)
    unpacked.rmdir()
    bundled = BUNDLED / "overleaf" / "overleaf-cli"
    if _dependencies(target) != _dependencies(bundled):
        raise PluginError("overleaf-cli now needs other libraries: wait for a LeafGit release.")
    shutil.copytree(bundled / "node_modules", target / "node_modules", symlinks=True)
    patch = [sys.executable, "-I", str(BUNDLED / "overleaf" / "patch.py"), str(target)]
    if subprocess.run(patch, capture_output=True, check=False).returncode != 0:
        raise PluginError("overleaf-cli changed too much for LeafGit's fixes: wait for a release.")
    program = target / "bin" / "overleaf.mjs"
    program.chmod(0o755)
    answer = _run(["node", str(program), "projects"], stage)
    if "Not authenticated" not in answer:
        raise PluginError("The new overleaf-cli does not run here.")


def stage(name: str, release: Release, folder: Path) -> Path:
    """Download a version, check it runs, and lay it out ready to install."""
    target = folder / name
    target.mkdir()
    content = _get(release.url)
    info = {"name": name, "version": release.version}
    try:
        if name == "notebooklm":
            _stage_notebooklm(release, content, target)
        else:
            _stage_overleaf(release, content, target)
            info |= {"patch": _patch_digest(), "base": _info(BUNDLED / name)["version"]}
    except (OSError, ValueError, KeyError, tarfile.TarError, zipfile.BadZipFile) as exc:
        raise PluginError(f"Could not unpack {name}: {exc}") from exc
    (target / "plugin.json").write_text(json.dumps(info), encoding="utf-8")
    return target


def _sudo(*command: str) -> None:
    if subprocess.run(["sudo", *command], check=False).returncode != 0:
        raise PluginError("The plugin was not changed.")


def _install(name: str, staged: Path) -> None:
    final, incoming = UPDATED / name, UPDATED / f"{name}.new"
    _sudo("rm", "-rf", str(incoming))
    _sudo("mkdir", "-p", str(incoming))
    _sudo("cp", "-R", f"{staged}/.", str(incoming))
    _sudo("chmod", "-R", "u=rwX,go=rX", str(incoming))
    _sudo("rm", "-rf", str(final))
    _sudo("mv", str(incoming), str(final))


def short(version: str) -> str:
    return version[:12] if len(version) == 40 else version


def update(name: str, say: Callable[[str], None], confirm: Callable[[str], bool]) -> None:
    """Install the project's newest version of one plugin, if the user agrees."""
    current = plugin(name)
    if not current.version:
        raise PluginError("Plugins come with the installed package, not a development checkout.")
    release = latest(name)
    if not newer(current, release):
        say(f"{name} {short(current.version)} is up to date.")
        return
    if not sys.stdin.isatty():
        raise PluginError("Run this in a terminal: it asks you first, and for your password.")
    question = (
        f"Download, test-run and install {name} {short(release.version)} "
        f"(now {short(current.version)})? It is third-party code that uses your sign-in, "
        "not reviewed by LeafGit."
    )
    if not confirm(question):  # before any of the new code runs
        say(f"{name} stays at {short(current.version)}.")
        return
    with tempfile.TemporaryDirectory() as tmp:
        say(f"Downloading and testing {name} {short(release.version)}...")
        _install(name, stage(name, release, Path(tmp)))
    say(f"{name} is now {short(release.version)}.")


def reset(name: str) -> None:
    """Go back to the version the RPM ships."""
    plugin(name)  # refuses unknown names before they reach a path
    if (UPDATED / name).exists():  # nothing installed over the shipped one: no sudo needed
        _sudo("rm", "-rf", str(UPDATED / name))


def report() -> list[dict[str, Any]]:
    """Versions in use and published, for `lgit update --check` and the Web UI."""
    rows = []
    for name in NAMES:
        current = plugin(name)
        if not current.version:
            continue
        row: dict[str, Any] = {"name": name, "version": short(current.version), "latest": ""}
        row["available"] = False
        try:
            release = latest(name)
        except PluginError:
            pass
        else:
            row |= {"latest": short(release.version), "available": newer(current, release)}
        rows.append(row)
    return rows
