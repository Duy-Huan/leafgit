"""Create or pick the GitHub repository, Overleaf project and NotebookLM notebook of a paper.

Each service is one step: create or pick, first sync, then lock the link. What a step did is
kept in <repo>/.leafgit/remotes.json, so a failed one can be run again without creating
anything twice. Nothing is ever deleted on a service. Only the author may ask for a step: the
Web UI (a tick) and a terminal (a confirmation); MCP has no tool for it.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, get_args

from leafgit import manifest
from leafgit.auth_manager import AuthManager
from leafgit.event_bus import FileLock
from leafgit.fsutil import atomic_write_text, one_writer
from leafgit.git_ops import GitError, GitManager
from leafgit.github_repo import GitHubError, repo_slug, run_gh, run_gh_json
from leafgit.links import UNLINKED, LinkError, Service, choices, current, link
from leafgit.notebooklm_bridge import NotebookLMBridge, NotebookLMError
from leafgit.overleaf_wrapper import OverleafClient, OverleafError
from leafgit.registry import ProjectConfig, ProjectRegistry
from leafgit.sync_engine import OVERLEAF_BRANCH, SyncEngine

Remote = Literal["github", "overleaf", "notebooklm"]
Mode = Literal["create", "existing"]
Visibility = Literal["private", "public", "internal"]  # of a repository LeafGit creates
PUBLIC_WARNING = (
    "⚠ PUBLIC repository: anyone can read the whole repository, including unpublished text, "
    ".paper_materials and others/. Double-blind venues may treat that as revealing the authors; "
    "you can make it private before submitting."
)
COPIES_STAY = "Forks, clones and cached copies made while it was public are not removed."
CACHE_SECONDS = 30
INTERNAL_NEEDS_ORG = (
    "'internal' only exists for a repository of an organization: give it as organization/name."
)
REMOTES: tuple[Remote, ...] = get_args(Remote)  # the order in which they are set up
LABELS: dict[str, str] = {"github": "GitHub", "overleaf": "Overleaf", "notebooklm": "NotebookLM"}
GITHUB_SIGN_IN = (
    "GitHub is not signed in. Sign in under Settings > Accounts in the Web UI, "
    "or run `lgit auth github`."
)
PUSH_TIMEOUT = 300

_REPO_NAME = re.compile(r"(?:[A-Za-z0-9_][\w.-]*/)?[A-Za-z0-9_.][\w.-]*")
_SLUG = re.compile(r"[A-Za-z0-9_][\w.-]*/[A-Za-z0-9_.][\w.-]*")
_FAILURES = (GitError, OverleafError, NotebookLMError, LinkError, ValueError, OSError)


class RemoteError(ValueError):
    """The step cannot be done as asked; the message is for the author."""


def check_slug(value: str) -> str:
    """`owner/name` of an existing GitHub repository."""
    if not _SLUG.fullmatch(value.strip()):
        raise RemoteError("Give the GitHub repository as owner/name.")
    return value.strip()


# --- visibility: GitHub is the only source of truth -----------------------------------

_SEEN: dict[str, tuple[float, str]] = {}  # slug -> (when read, visibility)


def repo_visibility(repo: Path, refresh: bool = False) -> dict[str, str]:
    """The repository of `origin` and who can read it now, as GitHub says.

    "slug" is empty without a GitHub origin; "unknown" when it cannot be read.
    """
    try:
        slug = repo_slug(repo)
    except GitHubError:
        return {"slug": "", "url": "", "visibility": "unknown"}
    seen = _SEEN.get(slug)
    value = seen[1] if seen and not refresh and time.monotonic() - seen[0] < CACHE_SECONDS else ""
    if not value:
        try:
            answer = run_gh_json(["repo", "view", slug, "--json", "visibility"])
            value = str(answer["visibility"]).lower()
        except (GitHubError, KeyError, TypeError):
            value = "unknown"
        if value in get_args(Visibility):
            _SEEN[slug] = (time.monotonic(), value)
        else:
            value = "unknown"
            _SEEN.pop(slug, None)
    return {"slug": slug, "url": f"https://github.com/{slug}", "visibility": value}


def make_private(registry: ProjectRegistry, project: str | None) -> dict[str, str]:
    """Turn a public repository private, on the author's say-so. Never the other way."""
    proj = registry.get_project(project)
    now = repo_visibility(proj.path, refresh=True)
    if not now["slug"]:
        raise RemoteError("This paper's origin is not a GitHub repository.")
    if now["visibility"] != "public":
        raise RemoteError(
            f"GitHub says {now['slug']} is {now['visibility']}; only a public one is made private."
        )
    change = ["--visibility", "private", "--accept-visibility-change-consequences"]
    run_gh(["repo", "edit", now["slug"], *change])
    return repo_visibility(proj.path, refresh=True)


# --- what was done --------------------------------------------------------------------


def _state_path(repo: Path) -> Path:
    return repo / ".leafgit" / "remotes.json"


def load_state(repo: Path) -> dict[str, dict[str, Any]]:
    try:
        raw = json.loads(_state_path(repo).read_text(encoding="utf-8"))
        return {k: dict(v) for k, v in raw.items() if k in REMOTES}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


@one_writer(lambda repo, *_a, **_k: repo)
def _save(repo: Path, service: str, entry: dict[str, Any]) -> None:
    state = {**load_state(repo), service: entry}
    atomic_write_text(_state_path(repo), json.dumps(state, indent=2) + "\n")


def save_baseline(repo: Path, remote_id: str, hashes: dict[str, str]) -> None:
    """The local copy was just made from this Overleaf project: `hashes` is what it held."""
    _save(repo, "overleaf", {"id": remote_id, "baseline": hashes})


def public(service: str, entry: dict[str, Any]) -> dict[str, Any]:
    """A step as the front ends see it."""
    keys = ("mode", "value", "visibility", "id", "status", "message")
    return {"service": service, **{k: entry[k] for k in keys if k in entry}}


def status(registry: ProjectRegistry, project: str | None) -> list[dict[str, Any]]:
    """The steps asked for so far, in the order they run."""
    proj = registry.get_project(project)
    state = load_state(proj.path)
    return [public(s, state[s]) for s in REMOTES if "status" in state.get(s, {})]


# --- what can be chosen ---------------------------------------------------------------


def options(registry: ProjectRegistry) -> dict[str, dict[str, Any]]:
    """Per service: whether it can be used now, why not, and what the account already has."""
    found: dict[str, dict[str, Any]] = {}
    listings: dict[str, Callable[[], list[dict[str, Any]]]] = {
        "github": lambda: _repositories(registry.config_dir),
        "overleaf": lambda: choices(registry, "overleaf"),
        "notebooklm": lambda: choices(registry, "notebooklm"),
    }
    for service, listing in listings.items():
        try:
            found[service] = {"ok": True, "reason": "", "items": listing()}
        except _FAILURES as exc:
            found[service] = {"ok": False, "reason": str(exc), "items": []}
    return found


def _repositories(config_dir: Path) -> list[dict[str, Any]]:
    if not AuthManager(config_dir=config_dir)._detect_gh_cli_user():
        raise RemoteError(GITHUB_SIGN_IN)
    listed = run_gh_json(["repo", "list", "--limit", "200", "--json", "nameWithOwner"])
    return [{"id": str(r["nameWithOwner"]), "title": str(r["nameWithOwner"])} for r in listed]


# --- one step -------------------------------------------------------------------------


def set_up(
    registry: ProjectRegistry,
    project: str,
    service: Remote,
    mode: Mode,
    value: str = "",
    visibility: Visibility = "public",
) -> dict[str, Any]:
    """Create or pick one remote, sync it the first time and lock it.

    `value` is the name to create (the project's name if empty) or what to pick. Failures are
    returned, not raised, so the other steps still run: status is "done", "conflict" (resolve,
    then run the step again), "waiting" (for GitHub's conflicts) or "failed".
    """
    if service not in REMOTES or mode not in get_args(Mode):
        raise RemoteError(f"Unknown choice: {service} {mode}.")
    if visibility not in get_args(Visibility):
        raise RemoteError(f"The visibility is one of {', '.join(get_args(Visibility))}.")
    value = value.strip()
    if mode == "existing" and not value:
        raise RemoteError(f"Choose which {LABELS[service]} one to use.")
    proj = registry.get_project(project)
    if not proj.path.is_dir():
        raise RemoteError(f"{proj.local_path} is not available.")
    engine = SyncEngine(proj.path, proj.overleaf_id, proj.name)
    engine._ensure_gitignore_leafgit()  # the state file stays out of Git
    with FileLock(registry.config_dir / f"remotes-{proj.name}.lock"):
        entry = load_state(proj.path).get(service, {})
        if mode == "existing" and entry.get("id", value) != value:
            entry.pop("baseline", None)  # it described another project
        if entry.get("mode") not in (None, mode) or entry.get("value") not in (None, value):
            # Another choice: forget the old attempt, never the thing it may have made.
            entry = {k: v for k, v in entry.items() if k == "baseline" and entry.get("id") == value}
        entry.update(mode=mode, value=value)
        if service == "github" and mode == "create":  # an existing repository keeps its own
            entry["visibility"] = visibility

        def keep(**changes: Any) -> None:
            entry.update(changes)
            _save(proj.path, service, entry)

        try:
            steps = {"github": _github, "overleaf": _overleaf, "notebooklm": _notebooklm}
            outcome, message = steps[service](registry, proj, entry, keep)
        except _FAILURES as exc:
            outcome, message = "failed", str(exc)
        keep(status=outcome, message=message)
    return public(service, entry)


Keep = Callable[..., None]


def _net_git(git: GitManager, *args: str) -> None:
    """A Git command that talks to GitHub: without a terminal it must fail, not ask."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(git.repo_path), *args],
            capture_output=True,
            text=True,
            errors="replace",
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            stdin=subprocess.DEVNULL,
            timeout=PUSH_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise GitError(f"git {args[0]} took too long.") from exc
    if proc.returncode != 0:
        raise GitError(proc.stderr.strip() or f"git {args[0]} failed")


def _has(git: GitManager, ref: str) -> bool:
    return git.run_raw(["rev-parse", "--verify", "--quiet", ref]).returncode == 0


def _is_ancestor(git: GitManager, older: str, newer: str) -> bool:
    return git.run_raw(["merge-base", "--is-ancestor", older, newer]).returncode == 0


def _ignored_clashes(git: GitManager, theirs: str) -> list[str]:
    """Ignored files a merge of `theirs` would replace: Git would do that without a word."""
    listing = git._run(["ls-files", "-z", "--others", "--ignored", "--exclude-standard"])
    clashes = []
    for rel in filter(None, listing.split("\0")):
        blob = git.run_raw(["rev-parse", "--verify", "--quiet", f"{theirs}:{rel}"])
        mine = git.run_raw(["hash-object", "--", rel])
        if blob.returncode == 0 and blob.stdout != mine.stdout:
            clashes.append(rel)
    return clashes


def _origin(git: GitManager) -> str:
    return git.run_raw(["config", "--get", "remote.origin.url"]).stdout.strip()


def _branch(git: GitManager) -> str:
    branch = git.current_branch()
    if branch in ("HEAD", OVERLEAF_BRANCH):
        raise RemoteError(f"Check out your working branch first (now on {branch}).")
    return branch


def _create_repository(proj: ProjectConfig, entry: dict[str, Any], tried: bool, user: str) -> str:
    name = entry["value"] or proj.name
    if not _REPO_NAME.fullmatch(name):
        raise RemoteError("A repository name may only have letters, digits, '.', '_' and '-'.")
    if entry["visibility"] == "internal":
        owner = name.rpartition("/")[0]
        if not owner or owner.lower() == (user or "").lower():
            raise RemoteError(INTERNAL_NEEDS_ORG)
    if tried:  # did an earlier try make it, and only the answer got lost?
        try:
            seen = run_gh_json(["repo", "view", name, "--json", "nameWithOwner,isEmpty"])
        except GitHubError:
            pass
        else:
            if seen.get("isEmpty"):
                return check_slug(str(seen["nameWithOwner"]))
    printed = run_gh(["repo", "create", name, f"--{entry['visibility']}"])
    match = re.search(r"github\.com/([\w.-]+/[\w.-]+)", printed)
    if not match:
        raise GitHubError(f"gh did not say where the repository is: {printed.strip()[:200]}")
    return check_slug(match[1].removesuffix(".git"))


def _github(
    registry: ProjectRegistry, proj: ProjectConfig, entry: dict[str, Any], keep: Keep
) -> tuple[str, str]:
    auth = AuthManager(config_dir=registry.config_dir)
    if not auth._detect_gh_cli_user():
        raise RemoteError(GITHUB_SIGN_IN)
    user = auth.adopt_gh_login()  # Git pushes with the gh session, now and in later syncs
    git = GitManager(proj.path)
    branch = _branch(git)
    slug = entry.get("id") or ""
    if not slug:
        if entry["mode"] == "existing":
            slug = check_slug(entry["value"])
            run_gh_json(["repo", "view", slug, "--json", "nameWithOwner"])
        elif _origin(git):
            raise RemoteError("This repository already has an 'origin'; LeafGit keeps it.")
        else:
            tried = bool(entry.get("attempted"))
            keep(attempted=True)
            slug = _create_repository(proj, entry, tried, user)
        keep(id=slug)
    # So another computer that clones the paper knows its settings and links.
    if not (proj.path / manifest.MANIFEST).exists():
        manifest.record(proj)
    if not _origin(git):
        git._run(["remote", "add", "origin", f"https://github.com/{slug}.git"])
    elif repo_slug(proj.path).lower() != slug.lower():
        raise RemoteError(f"'origin' already points to {repo_slug(proj.path)}; LeafGit keeps it.")
    _net_git(git, "fetch", "origin")
    theirs = f"refs/remotes/origin/{branch}"
    refs = git._run(["for-each-ref", "--format=%(refname)", "refs/remotes/origin"]).split()
    empty = not refs
    if not empty and not _has(git, theirs):
        # The work branch starts on GitHub as their default one, so differences show up as a
        # conflict on this branch; their branches are not touched.
        info = run_gh_json(["repo", "view", slug, "--json", "defaultBranchRef"])
        default = f"refs/remotes/origin/{(info.get('defaultBranchRef') or {}).get('name')}"
        if not _has(git, default):
            raise GitHubError(f"Cannot find the default branch of {slug}.")
        _net_git(git, "push", "origin", f"{default}:refs/heads/{branch}")
        _net_git(git, "fetch", "origin")
    if _has(git, theirs) and not _is_ancestor(git, theirs, "HEAD"):
        git.auto_backup("pre-github-link")
        if hidden := _ignored_clashes(git, theirs):
            raise RemoteError(
                f"{slug} has files that Git ignores here and that differ: {', '.join(hidden)}. "
                "Move yours away, then retry; LeafGit overwrites nothing."
            )
        merge = git.run_raw(["merge", "--no-edit", "--allow-unrelated-histories", theirs])
        if merge.returncode != 0:
            files = git._run(["diff", "--name-only", "--diff-filter=U"]).split("\n")
            git.run_raw(["merge", "--abort"])
            if not any(files):
                raise GitError(merge.stderr.strip() or "git merge failed")
            return "conflict", (
                f"{slug} has other content in: {', '.join(files)}. Nothing was overwritten: "
                "resolve the conflicts (Web: Resolve conflicts, terminal: lgit resolve), "
                "then retry this step."
            )
    has_main = branch != "main" and _has(git, "refs/heads/main")
    if empty and has_main:
        _net_git(git, "push", "-u", "origin", "main")  # first, so GitHub makes it the default
    _net_git(git, "push", "-u", "origin", branch)
    main = "refs/remotes/origin/main"
    if has_main and _has(git, main) and _is_ancestor(git, "refs/heads/main", "HEAD"):
        git._run(["branch", "-f", "main", main])  # theirs; local main's commits are in HEAD
    return "done", f"Connected to {slug} and pushed '{branch}'."


def _find_or_create(
    entry: dict[str, Any],
    keep: Keep,
    title: str,
    listed: Callable[[], list[dict[str, Any]]],
    create: Callable[[str], str],
) -> tuple[str, bool]:
    """(id, just created). A try that lost the answer finds what it made instead of two."""
    if entry.get("id"):
        return str(entry["id"]), False
    now = listed()
    if entry.get("attempted"):
        before = set(entry.get("before", []))
        made = [c["id"] for c in now if c["title"] == title and c["id"] not in before]
        if len(made) == 1:
            keep(id=made[0])
            return made[0], False
    keep(attempted=True, before=[c["id"] for c in now])
    created = create(title)
    keep(id=created)
    return created, True


def _overleaf(
    registry: ProjectRegistry, proj: ProjectConfig, entry: dict[str, Any], keep: Keep
) -> tuple[str, str]:
    client = OverleafClient()
    linked = proj.overleaf_id if proj.overleaf_id not in UNLINKED else ""
    wanted = entry["value"] if entry["mode"] == "existing" else str(entry.get("id") or "")
    if linked and linked != wanted:
        raise RemoteError(
            f"'{proj.name}' is already linked to Overleaf '{proj.overleaf_name or linked}'. "
            f"Unlock it first: lgit unlock overleaf -p {proj.name}"
        )
    state = load_state(proj.path).get("github", {}).get("status")
    git = GitManager(proj.path)
    if entry["mode"] == "existing":
        if not any(c["id"] == wanted for c in choices(registry, "overleaf", client)):
            raise RemoteError(f"Your Overleaf account has no '{wanted}'.")
        keep(id=wanted)
        remote_id = wanted
    else:
        remote_id, created = _find_or_create(
            entry,
            keep,
            entry["value"] or proj.name,
            lambda: choices(registry, "overleaf", client),
            client.create_project,
        )
        if created:
            # What a new project holds on its own, so the first sync may replace it.
            fresh = SyncEngine(proj.path, remote_id, proj.name, client)
            keep(baseline=fresh._remote_hashes(set()))
    if state == "conflict" and not _github_resolved(git):
        return "waiting", "Resolve the GitHub conflicts first, then retry this step."
    engine = SyncEngine(proj.path, remote_id, proj.name, client)
    # After a failed GitHub step the sync must not merge origin: that step may have refused to.
    report = engine.first_sync(
        entry.get("baseline"), push_github=bool(_origin(git)) and state != "failed"
    )
    if not linked:
        link(registry, proj.name, "overleaf", remote_id, client)
        _share_link(git, state)
    if report.status == "conflict":
        return "conflict", report.message
    return "done", f"Linked and locked. {report.message}"


def _share_link(git: GitManager, github_state: str | None) -> None:
    """Linking commits `.config/leafgit.yaml`: send it to GitHub with the paper.

    After a failed or conflicting GitHub step nothing is pushed, and a refused push is left to
    the next sync.
    """
    if _origin(git) and github_state not in ("failed", "conflict"):
        with contextlib.suppress(GitError):
            _net_git(git, "push", "origin", _branch(git))


def _github_resolved(git: GitManager) -> bool:
    ref = f"refs/remotes/origin/{_branch(git)}"
    return _has(git, ref) and _is_ancestor(git, ref, "HEAD")


def _notebooklm(
    registry: ProjectRegistry, proj: ProjectConfig, entry: dict[str, Any], keep: Keep
) -> tuple[str, str]:
    bridge = NotebookLMBridge(proj.path)
    service: Service = "notebooklm"
    if entry["mode"] == "existing":
        remote_id = entry["value"]
        keep(id=remote_id)
    else:
        now = current(proj)[service]
        if now["locked"] and now["id"] != entry.get("id"):
            raise RemoteError(f"'{proj.name}' is already locked to notebook '{now['title']}'.")
        remote_id, _ = _find_or_create(
            entry,
            keep,
            entry["value"] or proj.name,
            lambda: choices(registry, service),
            bridge.create_notebook,
        )
    link(registry, proj.name, service, remote_id)
    _share_link(GitManager(proj.path), load_state(proj.path).get("github", {}).get("status"))
    result = bridge.sync_sources()
    if result["errors"]:
        first = result["errors"][0]
        raise NotebookLMError(
            f"Linked and locked, but {len(result['errors'])} source(s) did not sync: "
            f"{first.get('error') or first}. Retry this step."
        )
    return "done", f"Linked and locked. {result['total_synced']} source(s) in the notebook."
