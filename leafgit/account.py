"""GitHub as the LeafGit account: a private repository that two computers share.

`<you>/leafgit-config` holds the list of papers (name and GitHub repository) and your own
templates. Never a cookie, token or path. It is used only while GitHub says it is private,
what comes from it is treated as untrusted, and nothing is deleted on either side. There is
no MCP tool.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import yaml

from leafgit.auth_manager import AuthManager
from leafgit.event_bus import FileLock
from leafgit.fsutil import atomic_write_bytes, atomic_write_text
from leafgit.git_ops import GitError, GitManager
from leafgit.github_repo import GitHubError, repo_slug, run_gh, run_gh_json
from leafgit.registry import PROJECT_NAME, ProjectRegistry, default_projects_dir

REPOSITORY = "leafgit-config"
SIGN_IN = "GitHub is not signed in. Sign in under Settings > Accounts, or `lgit auth github`."
MAX_FILE = 5 * 1024 * 1024
MAX_TEMPLATE = 50 * 1024 * 1024
MAX_PROJECTS = 500


class AccountError(ValueError):
    """The account cannot be used; the message is for the author."""


def _state_file(config_dir: Path) -> Path:
    return config_dir / "account.json"


def linked(config_dir: Path) -> str:
    """The account repository this computer uses, or ''."""
    try:
        return str(json.loads(_state_file(config_dir).read_text(encoding="utf-8"))["repo"])
    except (OSError, ValueError, KeyError, TypeError):
        return ""


def _user(config_dir: Path) -> str:
    auth = AuthManager(config_dir=config_dir)
    if not auth._detect_gh_cli_user():
        raise AccountError(SIGN_IN)
    return auth.adopt_gh_login()


def _require_private(repo: str) -> None:
    seen = run_gh_json(["repo", "view", repo, "--json", "visibility"])
    if str(seen.get("visibility", "")).upper() != "PRIVATE":
        raise AccountError(f"{repo} is not private. LeafGit only uses a private repository.")


def status(config_dir: Path) -> dict[str, Any]:
    repo = linked(config_dir)
    return {"repo": repo, "linked": bool(repo)}


def setup(config_dir: Path) -> str:
    """Use `<you>/leafgit-config`, creating it private; the author has confirmed."""
    repo = f"{_user(config_dir)}/{REPOSITORY}"
    try:
        run_gh_json(["repo", "view", repo, "--json", "visibility"])
    except GitHubError:
        run_gh(["repo", "create", repo, "--private"])
    _require_private(repo)
    atomic_write_text(_state_file(config_dir), json.dumps({"repo": repo}))
    return repo


def forget(config_dir: Path) -> None:
    """Stop using the account here; the repository on GitHub stays."""
    _state_file(config_dir).unlink(missing_ok=True)
    shutil.rmtree(config_dir / "account", ignore_errors=True)


def _checkout(config_dir: Path, repo: str) -> GitManager:
    folder = config_dir / "account"
    if not (folder / ".git").is_dir():
        shutil.rmtree(folder, ignore_errors=True)
        run_gh(["repo", "clone", repo, str(folder)])
    git = GitManager(folder)
    if git.run_raw(["fetch", "origin"]).returncode != 0:
        raise AccountError(f"Cannot read {repo} from GitHub.")
    if git.run_raw(["rev-parse", "--verify", "--quiet", "origin/main"]).returncode == 0:
        # Nothing here is the author's own work: it is rebuilt from this computer below.
        git._run(["checkout", "-q", "-B", "main", "origin/main"])
        git._run(["reset", "-q", "--hard", "origin/main"])
        git._run(["clean", "-qfdx"])
    else:
        git._run(["checkout", "-q", "-B", "main"])
    return git


def _github_of(path: Path) -> str:
    try:
        return repo_slug(path)
    except (GitHubError, GitError, OSError):
        return ""


def _local_exists(path: Path) -> bool:
    """True only when a registered local project folder and its Git repo still exist on disk."""
    return path.is_dir() and (path / ".git").exists()


def _papers(registry: ProjectRegistry, shared: Path) -> tuple[list[dict[str, Any]], str]:
    """The union of both lists, and the text to keep in the repository."""
    known: dict[str, str] = {}
    try:
        if shared.is_symlink() or shared.stat().st_size > MAX_FILE:
            raise AccountError("The project list in the account is not usable.")
        data = yaml.safe_load(shared.read_text(encoding="utf-8")) or {}
        for name, item in list(data.get("projects", {}).items())[:MAX_PROJECTS]:
            slug = str(item.get("github", ""))
            if PROJECT_NAME.fullmatch(str(name)) and slug.count("/") == 1 and slug[0] != "-":
                known[str(name)] = slug
    except FileNotFoundError:
        pass
    except (OSError, ValueError, AttributeError, yaml.YAMLError) as exc:
        raise AccountError(f"The project list in the account cannot be read: {exc}") from exc
    here: set[str] = set()
    missing_local: set[str] = set()
    for proj in registry.list_projects():
        if _local_exists(proj.path):
            here.add(proj.name)
            if slug := _github_of(proj.path):
                known[proj.name] = slug
        else:
            missing_local.add(proj.name)
    listed = [
        {
            "name": n,
            "github": s,
            "here": n in here,
            **({"missing_local": True} if n in missing_local else {}),
        }
        for n, s in sorted(known.items())
    ]
    text = yaml.safe_dump({"projects": {n: {"github": s} for n, s in sorted(known.items())}})
    return listed, text


def _template_files(folder: Path) -> dict[str, bytes] | None:
    """The files of a template, or None when it must not travel (links, size)."""
    found: dict[str, bytes] = {}
    total = 0
    for path in sorted(folder.rglob("*")):
        rel = path.relative_to(folder)
        if any(part.startswith(".") for part in rel.parts):
            continue  # .git, .env and other private files stay where they are
        if path.is_symlink():
            return None
        if not path.is_file():
            continue
        size = path.stat().st_size
        total += size
        if size > MAX_FILE or total > MAX_TEMPLATE:
            return None
        found[rel.as_posix()] = path.read_bytes()
    return found


def _names(folder: Path) -> set[str]:
    if not folder.is_dir():
        return set()
    return {
        p.name
        for p in folder.iterdir()
        if PROJECT_NAME.fullmatch(p.name) and p.is_dir() and not p.is_symlink()
    }


def _templates(config_dir: Path, shared: Path) -> dict[str, list[str]]:
    mine = config_dir / "templates"
    done: dict[str, list[str]] = {"received": [], "sent": [], "differ": [], "left_out": []}
    if shared.is_symlink():
        raise AccountError("The templates in the account are not usable.")
    for name in sorted(_names(mine) | _names(shared)):
        here = _template_files(mine / name) if name in _names(mine) else {}
        there = _template_files(shared / name) if name in _names(shared) else {}
        if here is None or there is None:
            done["left_out"].append(name)
        elif here and there:
            if here != there:
                done["differ"].append(name)  # each computer keeps its own
        elif here or there:
            target = (shared if here else mine) / name
            for rel, data in (here or there).items():
                (target / rel).parent.mkdir(parents=True, exist_ok=True)
                atomic_write_bytes(target / rel, data)
            done["sent" if here else "received"].append(name)
    return done


def sync(config_dir: Path) -> dict[str, Any]:
    """Bring both sides together; nothing is removed from either."""
    repo = linked(config_dir)
    if not repo:
        raise AccountError("No account yet: run `lgit account setup`.")
    _user(config_dir)
    with FileLock(config_dir / "account.lock"):
        _require_private(repo)
        git = _checkout(config_dir, repo)
        listed, text = _papers(ProjectRegistry(config_dir), git.repo_path / "projects.yaml")
        templates = _templates(config_dir, git.repo_path / "templates")
        atomic_write_text(git.repo_path / "projects.yaml", text)
        git.commit("sync: papers and templates", add_all=True)
        pushed = git.run_raw(["push", "origin", "main"])
        if pushed.returncode != 0:
            raise AccountError(f"Cannot write to {repo}: {pushed.stderr.strip()}")
    return {
        "repo": repo,
        "projects": listed,
        "templates": templates,
        "default_parent": str(default_projects_dir()),
    }


def clone_project(
    config_dir: Path, name: str, github: str, parent: Path | None = None
) -> dict[str, Any]:
    """Clone a paper from `leafgit-config` into a chosen folder, clearing stale missing entries."""
    if not PROJECT_NAME.fullmatch(name):
        raise AccountError(f"Invalid project name: {name!r}")
    if github.count("/") != 1 or github.startswith("-"):
        raise AccountError(f"Invalid GitHub repository: {github!r}")
    registry = ProjectRegistry(config_dir)
    existing = next((p for p in registry.list_projects() if p.name == name), None)
    if existing is not None and not _local_exists(existing.path):
        registry.remove_project(name)
    from leafgit.scaffold import create_project

    target_parent = (parent or default_projects_dir()).expanduser()
    return create_project(name, target_parent, config_dir, github_repo=github)
