"""Project lifecycle: import a folder or a GitHub repository, remove, trash or delete a project."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from leafgit import platforms
from leafgit.desktop import DesktopError, list_folders
from leafgit.fsutil import atomic_write_text
from leafgit.git_ops import GitManager, english
from leafgit.registry import (
    PROJECT_NAME,
    ProjectConfig,
    ProjectNotFoundError,
    ProjectRegistry,
    RegistryError,
)

TRASH_DAYS = 7
_URL_RE = re.compile(r"^(https://|ssh://|git@)[^\s]+$")
_PERCENT_RE = re.compile(r"(\d{1,3})%")
_GIT_IDENTITY = ["-c", "user.name=LeafGit", "-c", "user.email=leafgit@localhost"]
_EVENT = Callable[[dict[str, Any]], object]
MODES = ("unregister", "trash", "permanent")


class LifecycleError(Exception):
    """A problem to show the author; the folder or the registry was not changed."""


class GitHubAuthError(LifecycleError):
    """Raised when GitHub CLI or PAT authentication is missing or rejected."""


def _real(path: str | Path) -> Path:
    return Path(path).expanduser().resolve()


def blocked_reason(path: Path) -> str:
    """Why this folder can never be a project (empty when it can)."""
    if path == Path(path.anchor) or path == Path.home().resolve():
        return "This is a system folder (the root or your home folder)."
    if path.is_relative_to(platforms.ROOT.resolve()):
        return "This is LeafGit's own installation folder."
    parts = path.parts
    if any(a == ".leafgit" and b == "worktrees" for a, b in zip(parts, parts[1:], strict=False)):
        return "This folder is a worktree of another project."
    return ""


def _registered_name(registry: ProjectRegistry, path: Path) -> str:
    for proj in registry.list_projects():
        if _real(proj.local_path) == path:
            return proj.name
    return ""


def _resolve_project_name(name: str, folder: Path) -> str:
    cleaned = name.strip()
    if cleaned:
        if not PROJECT_NAME.fullmatch(cleaned):
            raise LifecycleError(
                "The project name may only have letters, digits, '.', '_' and '-'."
            )
        return cleaned
    derived = re.sub(r"[^A-Za-z0-9._-]", "-", folder.name).lstrip(".-")[:58]
    return derived or "paper"


def find_main_tex(path: Path) -> str:
    """`main.tex`, else the first .tex file with a \\documentclass, else `main.tex`."""
    if (path / "main.tex").is_file():
        return "main.tex"
    for tex in sorted(path.glob("*.tex")):
        with contextlib.suppress(OSError):
            if "\\documentclass" in tex.read_text(encoding="utf-8", errors="replace"):
                return tex.name
    return "main.tex"


def _has_tex(path: Path) -> bool:
    return any(path.glob("*.tex")) or any(path.glob("*/*.tex"))


def inspect_folder(registry: ProjectRegistry, path: str) -> dict[str, Any]:
    """What an import would find in this folder."""
    real = _real(path)
    if not real.is_dir():
        raise LifecycleError(f"No such folder: {path}")
    is_git = (real / ".git").exists()
    branch = remote = ""
    if is_git:
        git = GitManager(real)
        branch = git.run_raw(["branch", "--show-current"]).stdout.strip()
        remote = git.run_raw(["remote", "get-url", "origin"]).stdout.strip()
    return {
        "path": str(real),
        "is_git_repo": is_git,
        "has_tex_files": _has_tex(real),
        "has_leafgit_dir": (real / ".leafgit").is_dir(),
        "already_registered": _registered_name(registry, real),
        "blocked": blocked_reason(real),
        "branch": branch,
        "remote": remote,
        "main_tex": find_main_tex(real),
    }


def browse_folders(registry: ProjectRegistry, path: str = "") -> dict[str, Any]:
    """Server-side folder listing enriched with Git, LaTeX and registration flags."""
    effective_path = path.strip()
    if not effective_path and not Path.home().is_dir():
        effective_path = str(Path.cwd())
    try:
        listing = list_folders(effective_path)
    except DesktopError as exc:
        raise LifecycleError(str(exc)) from exc
    registered = {_real(p.local_path): p.name for p in registry.list_projects()}
    folders = []
    for entry in listing["folders"]:
        child = _real(entry["path"])
        folders.append(
            {
                **entry,
                "is_git_repo": bool(entry["git"]),
                "has_tex_files": _has_tex(child),
                "already_registered": registered.get(child, ""),
            }
        )
    info = inspect_folder(registry, listing["path"])
    return {**listing, **info, "folders": folders}


def _git_path(root: Path, rel: str) -> Path:
    out = GitManager(root).run_raw(["rev-parse", "--git-path", rel]).stdout.strip()
    target = Path(out)
    return target if target.is_absolute() else root / target


def _exclude_leafgit(root: Path) -> None:
    """Keep `.leafgit/` out of Git without touching the repository's own .gitignore."""
    exclude = _git_path(root, "info/exclude")
    exclude.parent.mkdir(parents=True, exist_ok=True)
    lines = exclude.read_text(encoding="utf-8").splitlines() if exclude.exists() else []
    if ".leafgit/" not in lines:
        lines.append(".leafgit/")
        atomic_write_text(exclude, "\n".join(lines) + "\n")


def _init_git(root: Path) -> None:
    git = GitManager(root)
    for args in (
        ["init", "-b", "main"],
        ["add", "-A"],
        [*_GIT_IDENTITY, "commit", "-m", "Initial commit", "--allow-empty"],
    ):
        proc = git.run_raw(args)
        if proc.returncode != 0:
            raise LifecycleError(f"git {args[0]} failed: {proc.stderr.strip()}")


def bootstrap_project(
    registry: ProjectRegistry,
    path: str,
    *,
    name: str = "",
    init_git: bool = False,
) -> dict[str, Any]:
    """The pipeline both imports end in: make the folder a LeafGit project and open it."""
    real = _real(path)
    if not real.is_dir():
        raise LifecycleError(f"No such folder: {path}")
    if reason := blocked_reason(real):
        raise LifecycleError(reason)
    if existing := _registered_name(registry, real):
        raise LifecycleError(f"Already a project: '{existing}'. Open it instead.")
    base = _resolve_project_name(name, real)
    initialized = False
    if not (real / ".git").exists():
        if not init_git:
            raise LifecycleError("This folder is not a Git repository; allow initializing Git.")
        _init_git(real)
        initialized = True
    _exclude_leafgit(real)
    reattached = (real / ".leafgit").is_dir()
    (real / ".leafgit").mkdir(exist_ok=True)
    chosen, number = base, 2
    main_tex = find_main_tex(real)
    branch = GitManager(real).run_raw(["branch", "--show-current"]).stdout.strip() or "main"
    with registry.changing():  # the list as it is now: a clone may have taken minutes
        if existing := _registered_name(registry, real):
            raise LifecycleError(f"Already a project: '{existing}'. Open it instead.")
        taken = {p.name for p in registry.list_projects()}
        while chosen in taken:
            chosen, number = f"{base}-{number}", number + 1
        registry.add_project(chosen, real, "local_only", main_tex=main_tex, branch=branch)
    registry.set_active(chosen)
    return {
        "name": chosen,
        "path": str(real),
        "main_tex": main_tex,
        "branch": branch,
        "reattached": reattached,
        "initialized": initialized,
    }


def _count(git: GitManager, cwd: Path, args: list[str]) -> int:
    proc = git.run_raw(args, cwd)
    return len(proc.stdout.splitlines()) if proc.returncode == 0 else 0


def _unpushed(git: GitManager, cwd: Path) -> int:
    if git.run_raw(["rev-parse", "--verify", "--quiet", "@{u}"], cwd).returncode == 0:
        return _count(git, cwd, ["log", "@{u}..HEAD", "--oneline"])
    # A branch that tracks nothing (a sync pushes without -u): what no remote branch holds.
    return _count(git, cwd, ["rev-list", "HEAD", "--not", "--remotes"])


def delete_check(proj: ProjectConfig, active_runs: int) -> dict[str, Any]:
    """Everything the delete dialog warns about, counted on main and on every worktree."""
    if not proj.path.is_dir():
        return {
            "active_runs": active_runs,
            "dirty_files_count": 0,
            "unpushed_commits": 0,
            "worktrees_count": 0,
        }
    git = GitManager(proj.path)
    listing = git.run_raw(["worktree", "list", "--porcelain"]).stdout
    trees = [Path(ln[9:]) for ln in listing.splitlines() if ln.startswith("worktree ")]
    main_root = proj.path.resolve()
    roots = [main_root, *(t for t in trees if t.resolve() != main_root and t.is_dir())]
    dirty = sum(_count(git, r, ["status", "--porcelain"]) for r in roots)
    unpushed = sum(_unpushed(git, r) for r in roots)
    return {
        "active_runs": active_runs,
        "dirty_files_count": dirty,
        "unpushed_commits": unpushed,
        "worktrees_count": len(roots) - 1,
    }


def trash_dir(config_dir: Path) -> Path:
    return config_dir / "trash"


def delete_project(
    registry: ProjectRegistry,
    name: str,
    mode: str,
    config_dir: Path,
    *,
    active_runs: int = 0,
    before_delete: Callable[[ProjectConfig], object] | None = None,
) -> dict[str, Any]:
    """Remove a project from LeafGit; `trash` and `permanent` also take its folder off the disk."""
    if mode not in MODES:
        raise LifecycleError(f"Unknown mode '{mode}'; use unregister, trash or permanent.")
    proj = registry.get_project(name)
    if mode == "unregister":
        registry.remove_project(name)
        return {"removed": name, "mode": mode}
    real = proj.path.resolve()
    if reason := blocked_reason(real):
        raise LifecycleError(reason)
    if active_runs:
        raise LifecycleError(
            "An agent or terminal is still running on this project. Stop it first."
        )
    if before_delete is not None:
        before_delete(proj)
    was_active = registry._data.active_project == name
    registry.remove_project(name)  # first: a half-deleted folder must not stay registered
    if not real.exists():
        return {"removed": name, "mode": mode}
    try:
        if mode == "trash":
            trash = trash_dir(config_dir)
            trash.mkdir(parents=True, exist_ok=True)
            dest = trash / f"{name}-{int(time.time())}-{uuid.uuid4().hex[:6]}"
            meta = {"name": name, "original_path": str(real), "deleted_at": time.time()}
            record = trash / f"{dest.name}.json"
            atomic_write_text(record, json.dumps(meta))  # first: a paper there needs its record
            try:
                shutil.move(str(real), str(dest))
            except OSError:
                if not dest.exists():
                    record.unlink()
                raise
            return {"removed": name, "mode": mode, "trash_path": str(dest)}
        shutil.rmtree(real)
    except OSError as exc:
        registry.add_project(proj.name, proj.local_path, proj.overleaf_id)
        registry.update_project(
            name, **proj.model_dump(exclude={"name"})
        )  # its locks and settings too
        if was_active:
            registry.set_active(name)
        raise LifecycleError(f"Could not remove the folder: {exc}") from exc
    return {"removed": name, "mode": mode}


def purge_trash(config_dir: Path, days: int = TRASH_DAYS) -> int:
    """Delete trashed projects older than `days`; return how many went."""
    trash = trash_dir(config_dir)
    if not trash.is_dir():
        return 0
    gone = 0
    for meta in trash.glob("*.json"):
        with contextlib.suppress(OSError, ValueError, KeyError):
            deleted_at = float(json.loads(meta.read_text("utf-8"))["deleted_at"])
            if time.time() - deleted_at > days * 86400:
                shutil.rmtree(trash / meta.stem, ignore_errors=True)
                meta.unlink()
                gone += 1
    return gone


def valid_clone_url(url: str) -> bool:
    return bool(_URL_RE.match(url.strip()))


def repo_name(url: str) -> str:
    tail = re.split(r"[/:]", url.strip().rstrip("/"))[-1].removesuffix(".git")
    return tail or "paper"


def list_github_repos(token: str = "") -> list[dict[str, Any]]:
    """The signed-in user's repositories, through `gh` (a token overrides its sign-in)."""
    env = {**os.environ, **({"GH_TOKEN": token} if token else {})}
    fields = "nameWithOwner,url,description,isPrivate"
    try:
        proc = subprocess.run(
            ["gh", "repo", "list", "--limit", "100", "--json", fields],
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise LifecycleError(f"GitHub CLI not available: {exc}") from exc
    if proc.returncode != 0:
        detail = proc.stderr.strip() or "Sign in first: gh auth login."
        raise GitHubAuthError(detail)
    try:
        rows: list[dict[str, Any]] = json.loads(proc.stdout or "[]")
    except ValueError as exc:
        raise LifecycleError("GitHub returned an unreadable list.") from exc
    out: list[dict[str, Any]] = []
    for row in rows:
        slug = str(row.get("nameWithOwner", ""))
        out.append(
            {
                "nameWithOwner": slug,
                "url": str(row.get("url") or (f"https://github.com/{slug}.git" if slug else "")),
                "description": str(row.get("description") or ""),
                "isPrivate": bool(row.get("isPrivate", False)),
            }
        )
    return out


class GitHubCloneJob:
    """One `git clone --progress` running in the background, cancellable, cleaned on failure."""

    def __init__(
        self,
        registry: ProjectRegistry,
        url: str,
        target: Path,
        *,
        branch: str = "",
        token: str = "",
        name: str = "",
        on_event: _EVENT | None = None,
    ) -> None:
        self.id = uuid.uuid4().hex[:12]
        self.url, self.target, self.branch, self.token = url, target, branch, token
        self.registry, self.name, self.on_event = registry, name, on_event
        self.status = "running"
        self.percent = 0
        self.error = ""
        self.project: dict[str, Any] = {}
        self._cancel = threading.Event()
        self._proc: subprocess.Popen[str] | None = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def join(self, timeout: float | None = None) -> None:
        self._thread.join(timeout)

    def cancel(self) -> None:
        self._cancel.set()
        proc = self._proc
        if proc is not None and proc.poll() is None:
            with contextlib.suppress(OSError):
                proc.terminate()

    def snapshot(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "status": self.status,
            "percent": self.percent,
            "error": self.error,
            "target": str(self.target),
            "project": self.project,
        }

    def _emit(self) -> None:
        if self.on_event is not None:
            self.on_event({"event_type": "import_progress", **self.snapshot()})

    def _redact(self, text: str) -> str:
        return text.replace(self.token, "<redacted>") if self.token else text

    def _finish(self, status: str, error: str = "", *, ours: bool = True) -> None:
        self.status, self.error = status, self._redact(error)
        if status != "done" and ours:
            shutil.rmtree(self.target, ignore_errors=True)  # no half-cloned folder is left
        self._emit()

    def _run(self) -> None:
        env = {**english(), "GIT_TERMINAL_PROMPT": "0"}
        askpass = ""
        if self.token:
            fd, askpass = tempfile.mkstemp(prefix="lgit-askpass-")
            with os.fdopen(fd, "w") as fh:
                fh.write(
                    "#!/bin/sh\n"
                    'case "$1" in Username*) echo x-access-token;; *) echo "$LGIT_PAT";; esac\n'
                )
            os.chmod(askpass, 0o700)
            env.update({"GIT_ASKPASS": askpass, "LGIT_PAT": self.token})
        argv = ["git", "clone", "--progress"]
        if self.branch:
            argv += ["--branch", self.branch]
        argv += ["--", self.url, str(self.target)]
        try:
            self._clone(argv, env)
        finally:
            if askpass:
                with contextlib.suppress(OSError):
                    os.unlink(askpass)

    def _clone(self, argv: list[str], env: dict[str, str]) -> None:
        if self._cancel.is_set():
            return self._finish("cancelled")
        try:
            proc = subprocess.Popen(
                argv, stderr=subprocess.PIPE, stdout=subprocess.DEVNULL, text=True, env=env
            )
        except OSError as exc:
            return self._finish("failed", f"Could not start git: {exc}")
        self._proc = proc
        if self._cancel.is_set():
            with contextlib.suppress(OSError):
                proc.terminate()
        tail = ""
        stderr = proc.stderr
        assert stderr is not None
        while chunk := stderr.read(256):
            tail = (tail + chunk)[-600:]
            if found := _PERCENT_RE.findall(chunk):
                self.percent = max(self.percent, min(100, int(found[-1])))
                self._emit()
        code = proc.wait()
        if self._cancel.is_set():
            return self._finish("cancelled")
        if code != 0:
            lines = tail.strip().splitlines()
            # Git refused a folder with files: they are not from this clone.
            ours = "already exists and is not an empty directory" not in tail
            # After its reason Git may give advice, over several lines.
            said = [line for line in lines if line.startswith(("fatal:", "error:"))] or lines
            return self._finish("failed", said[-1] if said else "clone failed", ours=ours)
        try:
            self.project = bootstrap_project(self.registry, str(self.target), name=self.name)
        except (LifecycleError, RegistryError, OSError) as exc:
            return self._finish("failed", str(exc))
        self.percent = 100
        return self._finish("done")


class JobRegistry:
    """The clone jobs of this server."""

    def __init__(self) -> None:
        self._jobs: dict[str, GitHubCloneJob] = {}
        self._lock = threading.Lock()

    def add(self, job: GitHubCloneJob) -> GitHubCloneJob:
        with self._lock:
            if any(j.target == job.target and j.status == "running" for j in self._jobs.values()):
                raise LifecycleError(f"{job.target} is already being imported.")
            self._jobs[job.id] = job
        job.start()
        return job

    def get(self, job_id: str) -> GitHubCloneJob:
        if job_id not in self._jobs:
            raise LifecycleError(f"No such import job: {job_id}")
        return self._jobs[job_id]


def prepare_clone_target(registry: ProjectRegistry, url: str, target_dir: str, root: Path) -> Path:
    """Validate a clone request and return the folder to clone into."""
    if not valid_clone_url(url):
        raise LifecycleError("Use an https://, ssh:// or git@host:path repository URL.")
    target = _real(target_dir) if target_dir.strip() else (root / repo_name(url)).resolve()
    if reason := blocked_reason(target):
        raise LifecycleError(reason)
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise LifecycleError(f"{target} already exists and is not empty.")
    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True)
    if not os.access(parent, os.W_OK):
        raise LifecycleError(f"Cannot write in {parent}.")
    if _registered_name(registry, target):
        raise LifecycleError(f"{target} is already a project.")
    return target


__all__ = [
    "GitHubAuthError",
    "GitHubCloneJob",
    "JobRegistry",
    "LifecycleError",
    "ProjectNotFoundError",
    "bootstrap_project",
    "browse_folders",
    "delete_check",
    "delete_project",
    "inspect_folder",
    "list_github_repos",
    "prepare_clone_target",
    "purge_trash",
    "repo_name",
    "trash_dir",
    "valid_clone_url",
]
