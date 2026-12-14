"""The .deb, macOS and Windows (WSL2) installs: what differs from the RPM."""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from leafgit import __version__, desktop, platforms, server, sysinfo, updates, vscode_server
from leafgit.cli import app as cli_app
from leafgit.web.app import create_app

runner = CliRunner()
REPO = Path(__file__).resolve().parent.parent
PACKAGING = REPO / "packaging"


@pytest.fixture
def install(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[..., None]:
    """Pretend to be installed by a given package, on a given system."""
    osrelease = tmp_path / "osrelease"

    def become(
        kind: str, system: str = "linux", machine: str = "x86_64", wsl: bool = False
    ) -> None:
        if kind != "rpm":
            (tmp_path / "install-kind").write_text(f"{kind}\n")
        osrelease.write_text("6.6-microsoft-standard-WSL2" if wsl else "6.14.0-generic")
        monkeypatch.setattr(platforms, "ROOT", tmp_path)
        monkeypatch.setattr(platforms, "OSRELEASE", osrelease)
        monkeypatch.setattr(platforms.sys, "platform", system)
        monkeypatch.setattr(platforms.platform, "machine", lambda: machine)

    return become


def _fake_run(
    monkeypatch: pytest.MonkeyPatch, answer: Callable[[list[str]], tuple[int, str]]
) -> list[list[str]]:
    asked: list[list[str]] = []

    def run(cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        asked.append(cmd)
        code, out = answer(cmd)
        return subprocess.CompletedProcess(cmd, code, out)

    monkeypatch.setattr(subprocess, "run", run)
    return asked


def _missing(cmd: list[str], **_: object) -> None:
    raise FileNotFoundError(cmd[0])


# --- which install this is ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "system", "wsl", "label", "hint", "command"),
    [
        ("rpm", "linux", False, "RPM", "sudo dnf install tmux", "/usr/bin/lgit"),
        ("deb", "linux", False, ".deb", "sudo apt install tmux", "/usr/bin/lgit"),
        ("deb", "linux", True, "Windows (WSL2, .deb)", "sudo apt install tmux", "/usr/bin/lgit"),
        ("macos", "darwin", False, "macOS installer", "brew install tmux", "/usr/local/bin/lgit"),
        ("strange", "linux", False, "RPM", "sudo dnf install tmux", "/usr/bin/lgit"),
    ],
)
def test_kinds(
    install: Callable[..., None],
    kind: str,
    system: str,
    wsl: bool,
    label: str,
    hint: str,
    command: str,
) -> None:
    install(kind, system, wsl=wsl)
    assert (platforms.label(), platforms.install_hint("tmux")) == (label, hint)
    assert platforms.launcher() == command


def test_not_wsl_without_proc(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(platforms, "OSRELEASE", tmp_path / "absent")
    assert not platforms.is_wsl()
    assert platforms.windows_firefox() == ""


# --- processes, with and without /proc ----------------------------------------------------


def test_processes_on_linux() -> None:
    assert platforms.cmdline(os.getpid())
    assert platforms.cmdline(2**30) == []
    assert platforms.alive(os.getpid())
    assert not platforms.alive(2**30)


def test_processes_on_macos(install: Callable[..., None], monkeypatch: pytest.MonkeyPatch) -> None:
    install("macos", "darwin")
    out = {"command=": "/x/python3 -P -m leafgit.cli ui --port 9", "stat=": "S+"}
    _fake_run(monkeypatch, lambda cmd: (0, out[cmd[3]] + "\n"))
    assert b"leafgit.cli" in platforms.cmdline(42)
    assert platforms.alive(42)
    out["stat="] = "Z"
    assert not platforms.alive(42)
    monkeypatch.setattr(platforms.subprocess, "run", _missing)
    assert platforms.cmdline(42) == []
    assert not platforms.alive(42)


# --- Windows through WSL2 -----------------------------------------------------------------


@pytest.fixture
def windows(
    install: Callable[..., None], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> dict[str, Any]:
    """WSL with a Windows Firefox, and fake cmd.exe and wslpath."""
    install("deb", wsl=True)
    exe = tmp_path / "firefox.exe"
    exe.write_text("")
    monkeypatch.setattr(platforms, "WINDOWS_FIREFOX", (exe,))
    local = tmp_path / "Local"
    state: dict[str, Any] = {"local": r"C:\Users\a\AppData\Local", "exe": str(exe), "dir": local}

    def answer(cmd: list[str]) -> tuple[int, str]:
        if cmd[0] == "cmd.exe":
            return 0, state["local"]
        if cmd[1] == "-u":
            return 0, str(local)
        return 0, "C:\\win\\" + Path(cmd[2]).name

    _fake_run(monkeypatch, answer)
    return state


def test_windows_firefox_and_its_profile(windows: dict[str, Any]) -> None:
    assert desktop.firefox_command() == [windows["exe"]]
    assert desktop.firefox_profile() == windows["dir"] / "LeafGit" / "firefox"
    assert desktop.has_display()  # no DISPLAY needed for a Windows program
    with desktop._server_profile("home") as folder:
        assert folder.parent == windows["dir"] / "LeafGit"
    windows["local"] = "%LOCALAPPDATA%"  # cmd.exe could not expand it
    assert desktop.firefox_profile() == server.app_dir() / "firefox"


def test_windows_firefox_gets_a_windows_path(
    windows: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[list[str]] = []

    class Proc:
        def __init__(self, command: list[str]) -> None:
            started.append(command)

        def terminate(self) -> None:
            pass

        def wait(self, timeout: float | None = None) -> int:
            return 0

    monkeypatch.setattr(desktop.subprocess, "Popen", Proc)
    with desktop.firefox("https://example.org"):
        pass
    assert started[0][-2] == "C:\\win\\firefox"


def test_windows_tools_missing(
    install: Callable[..., None], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    install("deb", wsl=True)
    monkeypatch.setattr(platforms.subprocess, "run", _missing)
    assert platforms.windows_app_dir() is None
    assert platforms.windows_path(tmp_path) == str(tmp_path)
    _fake_run(monkeypatch, lambda cmd: (1, "nonsense"))
    assert platforms.windows_app_dir() is None


def test_open_command(install: Callable[..., None], monkeypatch: pytest.MonkeyPatch) -> None:
    install("deb", wsl=True)
    monkeypatch.setattr(platforms.shutil, "which", lambda name: f"/w/{name}")
    assert platforms.open_command("http://x") == ["explorer.exe", "http://x"]
    assert platforms.open_command("file:///x") == ["xdg-open", "file:///x"]
    install("macos", "darwin")
    assert platforms.open_command("http://x") == ["open", "http://x"]


# --- macOS --------------------------------------------------------------------------------


def test_mac_firefox(
    install: Callable[..., None], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    install("macos", "darwin")
    monkeypatch.setattr(platforms.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(platforms, "MAC_FIREFOX", Path("Apps/firefox"))
    monkeypatch.setattr(desktop.shutil, "which", lambda name: None)
    with pytest.raises(desktop.DesktopError, match="not found"):
        desktop.firefox_command()
    (tmp_path / "Apps").mkdir()
    (tmp_path / "Apps/firefox").write_text("")
    assert desktop.firefox_command() == [str(tmp_path / "Apps/firefox")]
    assert desktop.has_display()


def test_mac_folder_dialog(
    install: Callable[..., None], monkeypatch: pytest.MonkeyPatch, config_dir: Path
) -> None:
    install("macos", "darwin")
    asked = _fake_run(monkeypatch, lambda cmd: (0, "/Users/a/paper/\n"))
    assert desktop.Desktop(config_dir)._pick_folder() == "/Users/a/paper/"
    assert asked[0][0] == "osascript"


def test_mac_server_and_vscode(
    install: Callable[..., None], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    install("macos", "darwin")
    monkeypatch.setattr(server, "ROOT", tmp_path)
    (tmp_path / "lgit.py").write_text("")
    monkeypatch.setenv("PATH", "/usr/bin")
    monkeypatch.setenv("NOTEBOOKLM_HOME", str(tmp_path))
    server.setup_env()
    paths = os.environ["PATH"].split(os.pathsep)
    assert paths == [str(tmp_path / "bin"), "/usr/bin", *platforms.MAC_PATHS]
    with pytest.raises(vscode_server.VSCodeError, match="macOS"):
        vscode_server.install()


def test_info_names_the_package(
    install: Callable[..., None], monkeypatch: pytest.MonkeyPatch, config_dir: Path
) -> None:
    install("macos", "darwin")
    monkeypatch.setattr(server, "is_installed", lambda: True)
    monkeypatch.setattr(platforms.platform, "mac_ver", lambda: ("15.2", ("", "", ""), ""))
    monkeypatch.setattr(sysinfo, "command_version", lambda *_: "")
    monkeypatch.setattr(updates, "tex_year", lambda: "")
    info = sysinfo.collect(config_dir)
    assert (info["package"], info["system"]) == ("macOS installer", "macOS 15.2")
    assert any(line.split() == ["Package", "macOS", "installer"] for line in sysinfo.lines(info))


# --- updates: each install gets its own package -------------------------------------------


@pytest.mark.parametrize(
    ("kind", "machine", "name", "command"),
    [
        ("rpm", "x86_64", "leafgit-9.0.0-1.noarch.rpm", ["sudo", "dnf", "install"]),
        ("deb", "x86_64", "leafgit_9.0.0_amd64.deb", ["sudo", "apt-get", "install"]),
        ("deb", "aarch64", "leafgit_9.0.0_arm64.deb", ["sudo", "apt-get", "install"]),
        ("macos", "arm64", "leafgit-9.0.0-macos-arm64.pkg", ["sudo", "installer", "-pkg"]),
        ("macos", "x86_64", "leafgit-9.0.0-macos-x86_64.pkg", ["sudo", "installer", "-pkg"]),
    ],
)
def test_package_per_install(
    install: Callable[..., None], kind: str, machine: str, name: str, command: list[str]
) -> None:
    install(kind, "darwin" if kind == "macos" else "linux", machine)
    assert updates.package_name("9.0.0") == name
    assert updates.install_command(Path("/t/p"))[:3] == command
    # the release job must publish the names the updater asks for (macOS is not in the release)
    if kind != "macos":
        workflow = (REPO / ".github/workflows/ci-cd.yml").read_text()
        assert name.replace("_9.0.0", "_${VERSION}").replace("9.0.0", "$VERSION") in workflow


@pytest.mark.parametrize("kind", ["deb", "macos"])
def test_no_package_for_other_processors(install: Callable[..., None], kind: str) -> None:
    install(kind, "linux", "riscv64")
    with pytest.raises(updates.UpdateError, match="riscv64"):
        updates.package_name("9.0.0")


@pytest.mark.parametrize(("kind", "tool"), [("deb", "apt"), ("macos", "installer")])
def test_update_downloads_and_installs(
    install: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    config_dir: Path,
    kind: str,
    tool: str,
) -> None:
    install(
        kind, "darwin" if kind == "macos" else "linux", "arm64" if kind == "macos" else "x86_64"
    )
    content = b"a package"
    name = updates.package_name("99.0.0")
    asset = {"name": name, "digest": f"sha256:{hashlib.sha256(content).hexdigest()}"}
    release = json.dumps({"tag_name": "v99.0.0", "assets": [asset]}).encode()

    def urlopen(request: Any, timeout: float) -> io.BytesIO:
        address = getattr(request, "full_url", request)
        if address == updates.RELEASE_API:
            return io.BytesIO(release)
        assert address.endswith(f"/v99.0.0/{name}")
        return io.BytesIO(content)

    monkeypatch.setattr(updates.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(updates.sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(server, "running", lambda: {"pid": 1, "port": 9})
    monkeypatch.setattr(server, "down", lambda: True)
    ran = _fake_run(monkeypatch, lambda cmd: (0, ""))
    said: list[str] = []
    updates._update_leafgit(said.append)
    assert ran[0][-1].endswith(name) or ran[0][-3].endswith(name)
    assert ran[1] == [platforms.launcher(), "up", "--port", "9"]
    assert said[-1] == "Updated to 99.0.0."
    _fake_run(monkeypatch, lambda cmd: (1, ""))
    with pytest.raises(updates.UpdateError, match=f"{tool} did not install"):
        updates._update_leafgit(said.append)


def test_tex_on_debian(install: Callable[..., None], monkeypatch: pytest.MonkeyPatch) -> None:
    install("deb")
    upgradable = "Inst texlive-base [1] (2 u)\nInst git [1] (2 u)\nInst texlive-xetex [1] (2 u)\n"
    state = {"code": 0, "out": upgradable}

    def answer(cmd: list[str]) -> tuple[int, str]:
        if cmd[0] == "dpkg-query":
            return 0, "2023.20240207-1"
        return state["code"], state["out"]

    asked = _fake_run(monkeypatch, answer)
    monkeypatch.setattr(updates.sys.stdin, "isatty", lambda: True, raising=False)
    assert updates.tex_year() == "2023"
    assert updates.tex_pending() == 2
    said: list[str] = []
    updates.update_tex(said.append)
    assert ["sudo", "apt-get", "update"] in asked
    assert asked[-2] == [
        "sudo",
        "apt-get",
        "install",
        "--only-upgrade",
        "texlive-base",
        "texlive-xetex",
    ]
    state["code"] = 100
    assert updates.tex_pending() is None


def test_tex_on_macos(install: Callable[..., None], monkeypatch: pytest.MonkeyPatch) -> None:
    install("macos", "darwin")
    state = {"out": "tlmgr revision 1\nTeX Live (https://tug.org/texlive) version 2025\n"}
    _fake_run(monkeypatch, lambda cmd: (0, state["out"]))
    assert updates.tex_year() == "2025"
    assert updates.tex_pending() is None
    said: list[str] = []
    updates.update_tex(said.append)
    assert "tlmgr update" in said[0]
    state["out"] = ""
    assert updates.tex_year() == ""


def test_npm_install_kind(install: Callable[..., None], monkeypatch: pytest.MonkeyPatch) -> None:
    install("npm", "linux")
    assert platforms.package_kind() == "npm"
    assert platforms.label() == "npm"
    monkeypatch.setattr(platforms.shutil, "which", lambda _name: "/usr/local/bin/lgit")
    assert platforms.launcher() == "/usr/local/bin/lgit"
    monkeypatch.setattr(platforms.shutil, "which", lambda _name: None)
    assert platforms.launcher() == "lgit"
    assert updates.installer() == "npm"
    assert updates.tex_pending() is None
    said: list[str] = []
    updates.update_tex(said.append)
    assert "tlmgr" in said[0]
    monkeypatch.setattr(updates, "latest_release", lambda: ("99.0.0", "https://example", ""))
    updates._update_leafgit(said.append)
    assert "npm install -g @winxkin/leafgit@99.0.0" in said[-1]


@pytest.mark.parametrize(
    ("kind", "system", "wsl", "where"),
    [
        ("rpm", "linux", False, "toolbox"),
        ("deb", "linux", False, "apt"),
        ("deb", "linux", True, "WSL"),
        ("macos", "darwin", False, "macOS"),
    ],
)
def test_update_notice_says_how(
    install: Callable[..., None], config_dir: Path, kind: str, system: str, wsl: bool, where: str
) -> None:
    install(kind, system, wsl=wsl)
    client = TestClient(create_app(config_dir), base_url="http://127.0.0.1")
    answer = client.get("/api/system/update").json()
    assert where in answer["where"] and answer["version"] == __version__


def test_serve_open_uses_the_system_opener(
    install: Callable[..., None], monkeypatch: pytest.MonkeyPatch, config_dir: Path
) -> None:
    from leafgit import remote

    install("macos", "darwin")
    opened: list[list[str]] = []
    monkeypatch.setattr(server, "up", lambda: 9)
    monkeypatch.setattr(server, "auth_token", lambda: "")
    monkeypatch.setattr(remote, "host_output", lambda cmd: opened.append(cmd) or "")
    assert runner.invoke(cli_app, ["serve", "open"]).exit_code == 0
    assert opened == [["open", server.url(9)]]


# --- the packaging scripts ----------------------------------------------------------------


def _tool(folder: Path, name: str, body: str) -> None:
    path = folder / name
    path.write_text(f"#!{sys.executable}\nimport os, sys\n{body}\n")
    path.chmod(0o755)


@pytest.mark.parametrize("tampered", [False, True])
def test_mac_install_script(tmp_path: Path, tampered: bool) -> None:
    tools, served = tmp_path / "tools", tmp_path / "served"
    tools.mkdir()
    served.mkdir()
    name = "leafgit-9.0.0-macos-arm64.pkg"
    (served / name).write_bytes(b"pkg")
    digest = hashlib.sha256(b"other" if tampered else b"pkg").hexdigest()
    (served / "SHA256SUMS").write_text(f"{digest}  {name}\n")
    _tool(tools, "uname", "print('Darwin' if sys.argv[1] == '-s' else 'arm64')")
    _tool(
        tools,
        "curl",
        "import shutil; shutil.copy(sys.argv[-1].removeprefix('file://'), sys.argv[-2])",
    )
    _tool(
        tools,
        "shasum",
        "import hashlib; print(hashlib.sha256(open(sys.argv[-1],'rb').read()).hexdigest(), '-')",
    )
    _tool(tools, "sudo", f"open({str(tmp_path / 'sudo.log')!r}, 'w').write(' '.join(sys.argv[1:]))")
    env = {
        "PATH": f"{tools}:{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "LEAFGIT_DOWNLOADS": f"file://{served}",
    }
    proc = subprocess.run(
        ["bash", str(PACKAGING / "macos/install.sh")],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if tampered:
        assert proc.returncode == 1 and "does not match" in proc.stderr
        assert not (tmp_path / "sudo.log").exists()
    else:
        assert proc.returncode == 0, proc.stderr
        assert (tmp_path / "sudo.log").read_text().startswith("installer -pkg ")


def test_mac_uninstall(tmp_path: Path) -> None:
    lib = tmp_path / "usr/local/lib/leafgit"
    lib.mkdir(parents=True)
    (tmp_path / "usr/local/bin").mkdir()
    (tmp_path / "usr/local/bin/lgit").write_text("")
    env = {"PATH": os.environ["PATH"], "LEAFGIT_UNINSTALL_ROOT": str(tmp_path)}
    subprocess.run(["bash", str(PACKAGING / "macos/uninstall.sh")], env=env, check=True)
    assert not lib.exists() and not (tmp_path / "usr/local/bin/lgit").exists()


@pytest.mark.parametrize(
    ("argument", "removes"),
    [("0", True), ("1", False), ("remove", True), ("purge", True), ("upgrade", False)],
)
def test_postremove_of_rpm_and_deb(tmp_path: Path, argument: str, removes: bool) -> None:
    plugins = tmp_path / "var/lib/leafgit"
    plugins.mkdir(parents=True)
    script = (PACKAGING / "postremove.sh").read_text()
    script = script.replace("/var/lib/", f"{tmp_path}/var/lib/")
    script = script.replace("/usr/lib/", f"{tmp_path}/usr/lib/")
    subprocess.run(["sh", "-c", script, "postremove", argument], check=True)
    assert plugins.exists() is not removes
