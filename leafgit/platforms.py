"""What differs between the systems LeafGit is installed on.

The RPM (Fedora) is the plain case. The .deb and the macOS installer write ``install-kind``
beside the package; Windows runs the .deb inside WSL2. Stdlib only, imports nothing of LeafGit.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

# /usr/lib/leafgit (RPM, .deb) or /usr/local/lib/leafgit (macOS); the checkout otherwise.
ROOT = Path(__file__).resolve().parent.parent
OSRELEASE = Path("/proc/sys/kernel/osrelease")
WINDOWS_FIREFOX = (
    Path("/mnt/c/Program Files/Mozilla Firefox/firefox.exe"),
    Path("/mnt/c/Program Files (x86)/Mozilla Firefox/firefox.exe"),
)
MAC_FIREFOX = Path("Applications/Firefox.app/Contents/MacOS/firefox")
MEMINFO = Path("/proc/meminfo")
DRM = Path("/sys/class/drm")
MAC_PATHS = ("/opt/homebrew/bin", "/usr/local/bin", "/Library/TeX/texbin")


def is_macos() -> bool:
    return sys.platform == "darwin"


def is_wsl() -> bool:
    try:
        return "microsoft" in OSRELEASE.read_text(encoding="utf-8").lower()
    except OSError:
        return False


def _printed(argv: list[str]) -> str:
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return proc.stdout if proc.returncode == 0 else ""


def memory_bytes() -> tuple[int | None, int | None]:
    """(installed, available) RAM; None for what the system does not tell."""
    if is_macos():
        total = _printed(["sysctl", "-n", "hw.memsize"]).strip()
        return (int(total) if total.isdigit() else None), None
    try:
        lines = MEMINFO.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None, None
    kib = {name: int(rest.split()[0]) for name, _, rest in (ln.partition(":") for ln in lines)}
    found = (kib.get("MemTotal"), kib.get("MemAvailable"))
    return (
        found[0] * 1024 if found[0] is not None else None,
        found[1] * 1024 if found[1] is not None else None,
    )


def gpu_memory_bytes() -> tuple[int | None, int | None]:
    """(total, free) video memory of NVIDIA or AMD cards; None when it cannot be read."""
    query = ["nvidia-smi", "--query-gpu=memory.total,memory.free", "--format=csv,noheader,nounits"]
    total = free = 0
    for line in _printed(query).splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) == 2 and all(p.isdigit() for p in parts):
            total += int(parts[0]) * 1024**2
            free += int(parts[1]) * 1024**2
    if total:
        return total, free
    for card in DRM.glob("card*/device"):
        try:
            size = int((card / "mem_info_vram_total").read_text(encoding="utf-8"))
            used = int((card / "mem_info_vram_used").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        total += size
        free += size - used
    return (total, free) if total else (None, None)


def package_kind() -> str:
    """Which package installed this copy: "rpm", "deb", "macos" or "npm"."""
    try:
        found = (ROOT / "install-kind").read_text(encoding="utf-8").strip()
    except OSError:
        return "rpm"
    return found if found in ("deb", "macos", "npm") else "rpm"


def label() -> str:
    """The package, as `lgit info` names it."""
    kind = package_kind()
    if kind == "deb" and is_wsl():
        return "Windows (WSL2, .deb)"
    return {"rpm": "RPM", "deb": ".deb", "macos": "macOS installer", "npm": "npm"}[kind]


def install_hint(name: str) -> str:
    """The command that adds a missing system program."""
    if is_macos():
        return f"brew install {name}"
    return f"sudo {'apt' if package_kind() == 'deb' else 'dnf'} install {name}"


def launcher() -> str:
    """The installed `lgit` command."""
    kind = package_kind()
    if kind == "npm":
        return shutil.which("lgit") or "lgit"
    return "/usr/local/bin/lgit" if kind == "macos" else "/usr/bin/lgit"


def _ps(pid: int, field: str) -> str:
    try:
        proc = subprocess.run(
            ["ps", "-ww", "-o", f"{field}=", "-p", str(pid)],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return proc.stdout.strip()


def cmdline(pid: int) -> list[bytes]:
    """The arguments of a process; empty if there is none. macOS has no /proc."""
    if is_macos():
        return os.fsencode(_ps(pid, "command")).split()
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
    except OSError:
        return []


def alive(pid: int) -> bool:
    """Whether the process still runs (a zombie does not)."""
    if is_macos():
        state = _ps(pid, "stat")
        return bool(state) and not state.startswith("Z")
    try:
        status = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return False
    return status.rpartition(")")[2].split()[0] != "Z"


def mac_firefox() -> str:
    for base in (Path("/"), Path.home()):
        if (base / MAC_FIREFOX).is_file():
            return str(base / MAC_FIREFOX)
    return ""


def windows_firefox() -> str:
    """The Windows Firefox, as WSL can start it."""
    if not is_wsl():
        return ""
    return next((str(path) for path in WINDOWS_FIREFOX if path.is_file()), "")


def _output(command: list[str], cwd: str | None = None) -> str:
    try:
        proc = subprocess.run(
            command, capture_output=True, text=True, timeout=30, check=False, cwd=cwd
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return proc.stdout.strip() if proc.returncode == 0 else ""


def windows_app_dir() -> Path | None:
    """%LOCALAPPDATA%\\LeafGit as a WSL path: where a Windows program can keep files."""
    # cmd.exe complains about a Linux working directory, so start it on the Windows drive.
    local = _output(["cmd.exe", "/c", "echo %LOCALAPPDATA%"], cwd="/mnt/c")
    path = _output(["wslpath", "-u", local]) if local and "%" not in local else ""
    return Path(path) / "LeafGit" if path else None


def windows_path(path: Path) -> str:
    return _output(["wslpath", "-w", str(path)]) or str(path)


def open_command(target: str) -> list[str]:
    """Open an address or a page in the user's own browser."""
    if is_macos():
        return ["open", target]
    if target.startswith("http") and is_wsl() and shutil.which("explorer.exe"):
        return ["explorer.exe", target]
    return ["xdg-open", target]


def mac_name() -> str:
    return f"macOS {platform.mac_ver()[0]}".strip()
