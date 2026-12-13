"""What this machine runs: shown by `lgit info` and Settings > Info."""

from __future__ import annotations

import platform
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from leafgit import __version__, platforms, plugins, server, updates
from leafgit.registry import ProjectRegistry, get_default_config_dir

AUTHOR = "Duy-Huan Nguyen"

# command, arguments that print its version
TOOLS = (
    ("git", "--version"),
    ("git-lfs", "--version"),
    ("gh", "--version"),
    ("node", "--version"),
    ("latexmk", "-v"),
    ("tmux", "-V"),
)
AGENTS = (("claude", "--version"), ("agy", "--version"), ("codex", "--version"))
OS_RELEASE = Path("/etc/os-release")
CONTAINER_ENV = Path("/run/.containerenv")


def command_version(command: str, flag: str) -> str:
    """The version a program prints, or "" if it is missing or does not answer."""
    try:
        proc = subprocess.run(
            [command, flag],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    found = re.search(r"\d+\.\d+[\w.+-]*", proc.stdout + proc.stderr)
    return found.group(0) if found and proc.returncode == 0 else ""


def _setting(path: Path, key: str) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    found = re.search(rf'^{key}="?([^"\n]*)"?$', text, re.MULTILINE)
    return found.group(1) if found else ""


def _plugins() -> list[dict[str, str]]:
    rows = []
    for name in plugins.NAMES:
        found = plugins.plugin(name)
        source = "updated" if found.updated else "shipped with LeafGit"
        if not found.version:
            source = "not packaged (development checkout)"
        rows.append({"name": name, "version": plugins.short(found.version), "source": source})
    return rows


def collect(config_dir: Path | None = None) -> dict[str, Any]:
    """Versions and places; no sign-ins, tokens or paper content."""
    state = server.running()
    folder = config_dir or get_default_config_dir()
    with ThreadPoolExecutor() as pool:  # some of these take a second to start
        versions = dict(
            zip(
                (name for name, _ in TOOLS + AGENTS),
                pool.map(lambda tool: command_version(*tool), TOOLS + AGENTS),
                strict=True,
            )
        )
    return {
        "leafgit": __version__,
        "author": AUTHOR,
        "installed": server.is_installed(),
        "server": server.url(state["port"]) if state else "",
        "package": platforms.label() if server.is_installed() else "",
        "system": platforms.mac_name()
        if platforms.is_macos()
        else _setting(OS_RELEASE, "PRETTY_NAME"),
        "toolbox": _setting(CONTAINER_ENV, "name"),
        "python": platform.python_version(),
        "texlive": updates.tex_year(),
        "plugins": _plugins(),
        "tools": {name: versions[name] for name, _ in TOOLS},
        "agents": {name: versions[name] for name, _ in AGENTS},
        "machine": ProjectRegistry(folder).get_node_config(),
        "config_dir": str(folder),
        "log": str(server.log_file()),
    }


def lines(info: dict[str, Any]) -> list[str]:
    """The same, as `lgit info` prints it."""

    def row(label: str, value: object) -> str:
        return f"  {label:<12} {value or '-'}"

    kind = "" if info["installed"] else " (development checkout)"
    out = [
        f"LeafGit {info['leafgit']}{kind}",
        row("Author", info["author"]),
        row("Server", info["server"] or "stopped (`lgit up`)"),
        row("Package", info["package"]),
        row("System", info["system"]),
        row("Toolbox", info["toolbox"]),
        row("TeX Live", info["texlive"]),
        row("Python", info["python"]),
        "Plugins",
        *(
            row(p["name"], f"{p['version']} ({p['source']})" if p["version"] else p["source"])
            for p in info["plugins"]
        ),
        "Tools",
        *(row(name, version) for name, version in info["tools"].items()),
        "Agents",
        *(row(name, version) for name, version in info["agents"].items()),
        "This machine",
        row("Name", info["machine"].get("device_name")),
        row("Role", info["machine"].get("node_role")),
        row("Settings", info["config_dir"]),
        row("Server log", info["log"]),
    ]
    return out
