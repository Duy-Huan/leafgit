"""What needs the desktop: signing in with Firefox and picking a project folder.

LeafGit runs in a Toolbx, which shares the home folder, the network and the display with the
host. Firefox is the host's (through ``flatpak-spawn``) unless the toolbox has its own, and it
always gets LeafGit's own profile. Progress is kept in ``<config>/status`` for the Web UI.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from leafgit import platforms
from leafgit.auth_manager import AuthManager
from leafgit.fsutil import atomic_write_text
from leafgit.overleaf_wrapper import OverleafClient, OverleafError
from leafgit.registry import (
    ProjectRegistry,
    RegistryError,
    get_default_config_dir,
    register_repo,
)
from leafgit.remote import RemoteError, send_cookies
from leafgit.server import app_dir

LOGIN_TIMEOUT = 360  # seconds
MAX_FOLDERS = 1000
UPDATE_TIMEOUT = 3600
_BUSY_STATES = ("pending", "waiting")
_beginning = threading.Lock()
LOGIN_URLS = {
    "github": "https://github.com/login/device",
    "overleaf": "https://www.overleaf.com/login",
    "notebooklm": "https://notebooklm.google.com/",
}
DEVICE_URL = LOGIN_URLS["github"]
_GH_CODE = re.compile(r"\b([0-9A-Z]{4}-[0-9A-Z]{4})\b")
FIREFOX_PREFS = """\
user_pref("browser.aboutwelcome.enabled", false);
user_pref("browser.shell.checkDefaultBrowser", false);
user_pref("datareporting.policy.dataSubmissionEnabled", false);
"""


class DesktopError(Exception):
    """A sign-in or a request for a folder did not work."""


def firefox_profile() -> Path:
    # The Windows Firefox cannot keep a profile inside WSL.
    if platforms.windows_firefox() and (folder := platforms.windows_app_dir()):
        return folder / "firefox"
    return app_dir() / "firefox"


def firefox_command() -> list[str]:
    # In WSL, Ubuntu's `firefox` is only a pointer to a snap: take the Windows one first.
    if windows := platforms.windows_firefox():
        return [windows]
    if platforms.is_macos() and (mac := platforms.mac_firefox()):
        return [mac]
    if own := shutil.which("firefox") or shutil.which("firefox-esr"):
        return [own]
    if shutil.which("flatpak-spawn"):
        # --watch-bus: the window closes with us, and terminate() reaches it.
        return ["flatpak-spawn", "--host", "--directory=/", "--watch-bus", "firefox"]
    raise DesktopError("Firefox was not found.")


def has_display() -> bool:
    if platforms.is_macos() or platforms.windows_firefox():
        return True
    return bool(os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY"))


@contextlib.contextmanager
def firefox(url: str, profile: Path | None = None) -> Any:
    """Firefox with LeafGit's profile (or the given one), closed again on the way out."""
    if not has_display():
        raise DesktopError("No desktop session to open Firefox in.")
    command = firefox_command()
    profile = profile or firefox_profile()
    profile.mkdir(parents=True, exist_ok=True, mode=0o700)
    (profile / "user.js").write_text(FIREFOX_PREFS, encoding="utf-8")
    where = platforms.windows_path(profile) if command[0].endswith(".exe") else str(profile)
    proc = subprocess.Popen([*command, "--new-instance", "--profile", where, url])
    try:
        yield proc
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()


# --- throwaway profiles: signing a server in ------------------------------------------


def forget_server_profiles(server: str = "*", older_than: float = 0) -> None:
    """Delete profiles that a sign-in for a server left behind (its process was killed)."""
    # "." cannot be part of a server name, so one name never matches another.
    for folder in firefox_profile().parent.glob(f"firefox-remote-{server}.*"):
        with contextlib.suppress(OSError):
            if time.time() - folder.stat().st_mtime >= older_than:
                shutil.rmtree(folder)


@contextlib.contextmanager
def _server_profile(server: str) -> Any:
    """A new profile, only this user's, gone with its cookies on the way out."""
    forget_server_profiles(older_than=LOGIN_TIMEOUT)
    # Under the home folder: the host's Firefox sees the same one as this toolbox.
    parent = firefox_profile().parent
    parent.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix=f"firefox-remote-{server}.", dir=parent))
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def login_key(provider: str, server: str = "") -> str:
    """The status of a sign-in; one for a server never shows as one of this machine."""
    return f"login-{provider}-{server}" if server else f"login-{provider}"


# --- cookies of a profile ---------------------------------------------------------------


def wants(provider: str, host: str, name: str) -> bool:
    """Whether a cookie belongs to the service being signed in to."""
    host = host.lstrip(".")
    if provider == "overleaf":
        return name == "overleaf_session2" and host in ("overleaf.com", "www.overleaf.com")
    return provider == "notebooklm" and (host == "google.com" or host.endswith(".google.com"))


def read_cookies(provider: str, profile: Path | None = None) -> list[dict[str, Any]]:
    """Cookies of a service, even while Firefox is open."""
    with tempfile.TemporaryDirectory(dir=os.environ.get("XDG_RUNTIME_DIR") or None) as tmp:
        for name in ("cookies.sqlite", "cookies.sqlite-wal"):
            with contextlib.suppress(OSError):
                shutil.copy((profile or firefox_profile()) / name, tmp)
        query = "SELECT name, value, host, path, expiry, isSecure, isHttpOnly FROM moz_cookies"
        try:
            with contextlib.closing(sqlite3.connect(Path(tmp) / "cookies.sqlite")) as db:
                rows = db.execute(query + " WHERE originAttributes = ''").fetchall()
        except sqlite3.Error:  # not created yet, or copied in the middle of a write
            return []
    return [
        {
            "name": name,
            "value": value,
            "domain": host,
            "path": path,
            # newer Firefox versions store milliseconds
            "expires": expiry // 1000 if expiry > 10**11 else expiry,
            "secure": bool(secure),
            "httpOnly": bool(http_only),
        }
        for name, value, host, path, expiry, secure, http_only in rows
        if wants(provider, host, name)
    ]


def complete(provider: str, cookies: list[dict[str, Any]]) -> bool:
    """Whether there is enough to be worth testing."""
    names = {c["name"] for c in cookies}
    return bool(names) if provider == "overleaf" else {"SID", "__Secure-1PSIDTS"} <= names


def list_folders(path: str = "", suffix: str = "") -> dict[str, Any]:
    """The directories in a directory, Git repositories marked, for choosing a project.

    With a suffix (".pdf") the files that end with it are listed too, for choosing one.
    """
    folder = Path(path).expanduser() if path else Path.home()
    if not folder.is_absolute():
        raise DesktopError("Type the full path of the folder.")
    found = []
    files = []
    try:
        folder = folder.resolve()
        with os.scandir(folder) as entries:
            for entry in entries:
                with contextlib.suppress(OSError):  # one unreadable entry hides only itself
                    if not entry.name.startswith(".") and entry.is_dir():
                        git = os.path.exists(os.path.join(entry.path, ".git"))
                        found.append({"name": entry.name, "path": entry.path, "git": git})
                    elif (
                        suffix
                        and not entry.name.startswith(".")
                        and entry.name.lower().endswith(suffix)
                        and entry.is_file()
                    ):
                        files.append({"name": entry.name, "path": entry.path})
        is_repo = (folder / ".git").exists()
    except (OSError, ValueError) as exc:
        raise DesktopError(f"Cannot open this folder: {exc}") from exc
    found.sort(key=lambda row: str(row["name"]).lower())
    files.sort(key=lambda row: row["name"].lower())
    listing: dict[str, Any] = {
        "path": str(folder),
        "parent": "" if folder.parent == folder else str(folder.parent),
        "git": is_repo,
        "folders": found[:MAX_FOLDERS],
        "truncated": len(found) > MAX_FOLDERS,
    }
    if suffix:
        listing["files"] = files[:MAX_FOLDERS]
        listing["truncated"] = listing["truncated"] or len(files) > MAX_FOLDERS
    return listing


class Desktop:
    """Sign-ins and folder picking, started from the Web UI or the CLI."""

    def __init__(self, config_dir: Path | None = None) -> None:
        self.config_dir = config_dir or get_default_config_dir()
        self.root = self.config_dir / "status"

    @property
    def available(self) -> bool:
        return has_display()

    def status(self, key: str) -> dict[str, Any]:
        """Current state of an action; one that stays unanswered becomes an error."""
        state: dict[str, Any] = {"state": "idle", "message": ""}
        try:
            data = json.loads((self.root / f"{key}.json").read_text(encoding="utf-8"))
            updated = float(data["updated"])
            timeout = UPDATE_TIMEOUT if key == "update" else LOGIN_TIMEOUT
            # A server that was killed in the middle must not keep the next try waiting.
            gone = "pid" in data and not platforms.alive(int(data["pid"]))
            if data["state"] in _BUSY_STATES and (gone or time.time() - updated > timeout):
                state = {"state": "error", "message": "It did not finish in time."}
            else:
                state = {
                    "message": "",
                    **{k: v for k, v in data.items() if k not in ("updated", "pid")},
                }
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        return {"user_code": None, "name": None, "path": None, **state}

    def age(self, key: str) -> float:
        """Seconds since an action last reported; infinite if it never did."""
        try:
            data = json.loads((self.root / f"{key}.json").read_text(encoding="utf-8"))
            return time.time() - float(data["updated"])
        except (OSError, ValueError, KeyError, TypeError):
            return float("inf")

    def set_status(self, key: str, state: str, message: str = "", **extra: Any) -> None:
        data = {"state": state, "message": message, "updated": time.time(), **extra}
        if state in _BUSY_STATES:
            data["pid"] = os.getpid()
        atomic_write_text(self.root / f"{key}.json", json.dumps(data), mode=0o600)

    def begin(self, key: str, work: Callable[[], None], needs_display: bool = True) -> None:
        """Run an action in the background, one at a time."""
        if needs_display and not self.available:
            raise DesktopError("No desktop session: start LeafGit with `lgit up` from one.")
        with _beginning:  # two requests at once must not both start it
            if self.status(key)["state"] in _BUSY_STATES:
                raise DesktopError("This is already in progress.")
            self.set_status(key, "pending", "Starting...")
        threading.Thread(target=work, daemon=True).start()

    # --- projects -----------------------------------------------------------------------

    def open_project(self, path: str | None, name: str | None, overleaf_id: str | None) -> None:
        """Register a project; without a path a folder picker is shown."""
        self.begin(
            "open-project",
            lambda: self._open_project(path, name, overleaf_id),
            needs_display=not path,
        )

    def _open_project(self, path: str | None, name: str | None, overleaf_id: str | None) -> None:
        try:
            if not path:
                path = self._pick_folder()
            elif not os.path.isabs(path):
                raise DesktopError("Type the full path of the folder.")
            registry = ProjectRegistry(self.config_dir)
            project = register_repo(registry, Path(path), name or "", overleaf_id or "")
        except (DesktopError, RegistryError, OSError, ValueError) as exc:
            self.set_status("open-project", "error", str(exc))
            return
        self.set_status(
            "open-project",
            "success",
            f"Opened {project.name}.",
            name=project.name,
            path=project.local_path,
        )

    def _pick_folder(self) -> str:
        self.set_status("open-project", "waiting", "Choose the folder in the window.")
        title = "Open a project in LeafGit"
        if platforms.is_macos():
            script = f'POSIX path of (choose folder with prompt "{title}")'
            dialog = ["osascript", "-e", script]
        elif shutil.which("zenity"):
            dialog = ["zenity", "--file-selection", "--directory", f"--title={title}"]
        else:
            raise DesktopError(
                f"zenity is missing: {platforms.install_hint('zenity')}, or type the full path."
            )
        picked = subprocess.run(
            dialog,
            capture_output=True,
            text=True,
            check=False,
        )
        if not picked.stdout.strip():
            raise DesktopError("No folder was chosen.")
        return picked.stdout.strip()

    # --- sign-ins -----------------------------------------------------------------------

    def start_login(self, provider: str) -> None:
        """Sign in to a service in the background."""
        key = f"login-{provider}"
        if provider == "github":  # works without a desktop: the code can be typed anywhere
            self.begin(key, self._github_login, needs_display=False)
        else:
            self.begin(key, lambda: self.browser_login(provider))

    def start_server_login(self, provider: str, server: str) -> None:
        """Sign a server in with this machine's Firefox, in the background."""
        self.begin(login_key(provider, server), lambda: self.browser_login(provider, server))

    def browser_login(self, provider: str, server: str = "") -> None:
        """Open Firefox and keep the session once the user has signed in.

        For a `server`, a throwaway profile is used and the cookies go there over SSH, to be
        tested and stored there only.
        """
        key = login_key(provider, server)
        profiles = _server_profile(server) if server else contextlib.nullcontext()
        try:
            with profiles as profile, firefox(LOGIN_URLS[provider], profile) as proc:
                self.set_status(key, "waiting", "Sign in in the Firefox window that has opened.")
                self._await_cookies(provider, proc, server, profile)
        except (DesktopError, RemoteError, OSError) as exc:
            self.set_status(key, "error", str(exc))
        else:
            if server:
                self.set_status(key, "success", f"Signed in on {server}.")

    def _accepts(self, provider: str, cookies: str, server: str) -> bool:
        if server:
            return send_cookies(self.config_dir, server, provider, cookies)
        try:
            self.import_cookies(provider, cookies)
        except DesktopError:  # not signed in yet
            return False
        return True

    def _await_cookies(
        self,
        provider: str,
        proc: subprocess.Popen[bytes],
        server: str,
        profile: Path | None,
    ) -> None:
        tried: list[dict[str, Any]] = []
        deadline = time.monotonic() + LOGIN_TIMEOUT - 60
        while time.monotonic() < deadline:
            closed = proc.poll() is not None
            cookies = read_cookies(provider, profile)
            if cookies != tried and complete(provider, cookies):
                tried = cookies
                if self._accepts(provider, json.dumps(cookies), server):
                    return
            if closed:
                break
            time.sleep(2)
        raise DesktopError("Firefox was closed, or time ran out, before you signed in.")

    # GitHub: `gh auth login` with its device flow; gh keeps the session itself.
    def _github_login(self) -> None:
        with contextlib.suppress(DesktopError):  # the status already says what happened
            self.github_login(browser=True)

    def github_login(
        self, announce: Callable[[str], None] | None = None, browser: bool = False
    ) -> str:
        """Sign in with `gh auth login`, reporting the one-time code; return the user name."""
        try:
            with tempfile.TemporaryDirectory() as tmp:
                self._device_flow(Path(tmp) / "gitconfig", announce, browser)
            user = AuthManager(config_dir=self.config_dir).adopt_gh_login()
        except (DesktopError, OSError, ValueError, subprocess.SubprocessError) as exc:
            self.set_status("login-github", "error", str(exc))
            raise DesktopError(str(exc)) from exc
        self.set_status("login-github", "success", f"Signed in as {user}.")
        return user

    def _device_flow(
        self, spare_gitconfig: Path, announce: Callable[[str], None] | None, browser: bool
    ) -> None:
        env = {k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN")}
        # gh may edit the global Git config while signing in; setup-git does that properly after.
        env["GIT_CONFIG_GLOBAL"] = str(spare_gitconfig)
        env["BROWSER"] = "true"  # LeafGit opens the page itself, with its own profile
        login = ["gh", "auth", "login", "--hostname", "github.com", "--git-protocol", "https"]
        proc = subprocess.Popen(
            [*login, "--web", "--skip-ssh-key"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=env,
        )
        timer = threading.Timer(LOGIN_TIMEOUT, proc.kill)
        timer.start()
        output: list[str] = []
        window = contextlib.ExitStack()
        try:
            assert proc.stdout is not None
            asked = False
            for line in proc.stdout:
                output.append(line.strip())
                found = _GH_CODE.search(line)
                if found and not asked:
                    asked = True
                    message = f"Type this code at {DEVICE_URL}"
                    self.set_status("login-github", "waiting", message, user_code=found[1])
                    if announce:
                        announce(f"{message} : {found[1]}")
                    if browser:
                        # The code also works in any other browser, so this one is optional.
                        with contextlib.suppress(DesktopError, OSError):
                            window.enter_context(firefox(DEVICE_URL))
            failed = proc.wait() != 0
        finally:
            window.close()
            timer.cancel()
            proc.kill()
            proc.wait()
        if failed:
            raise DesktopError((output or ["GitHub sign-in failed."])[-1])

    # Overleaf and NotebookLM: the cookies of LeafGit's Firefox profile.
    def import_cookies(self, provider: str, raw: str) -> None:
        """Save a browser session once it is known to work, so a bad one replaces nothing."""
        try:
            cookies = json.loads(raw)
            if not isinstance(cookies, list):
                raise ValueError("expected a list")
            if provider == "overleaf":
                self._import_overleaf(cookies)
            elif provider == "notebooklm":
                self._import_notebooklm(json.dumps(cookies))
            else:
                raise ValueError(f"unknown service '{provider}'")
        except (ValueError, KeyError, TypeError) as exc:
            raise DesktopError(f"Bad sign-in data: {exc}") from exc
        except (OverleafError, OSError, subprocess.SubprocessError) as exc:
            raise DesktopError(f"Not signed in to {provider} yet.") from exc
        self.set_status(f"login-{provider}", "success", "Signed in.")

    def _import_overleaf(self, cookies: list[dict[str, Any]]) -> None:
        values = {c["name"]: c["value"] for c in cookies}
        cookie = f"overleaf_session2={values['overleaf_session2']}"
        # overleaf-cli saves the cookie before testing it, so test it in a throwaway home.
        with tempfile.TemporaryDirectory() as home:
            OverleafClient(home=Path(home)).login_cookie(cookie)
        AuthManager(config_dir=self.config_dir).save_overleaf_auth(cookie)

    def _import_notebooklm(self, cookies: str) -> None:
        def run(*args: str) -> None:
            cmd = ["notebooklm", *args]
            subprocess.run(
                cmd, input=cookies, text=True, capture_output=True, timeout=60, check=True
            )

        with tempfile.TemporaryDirectory() as tmp:
            trial = ["--storage", str(Path(tmp) / "storage_state.json")]
            run(*trial, "auth", "import-cookies", "-")
            run(*trial, "auth", "check", "--test", "--passive")
        run("auth", "import-cookies", "-")
