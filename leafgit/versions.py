"""Versions of a paper: annotated Git tags, shared with GitHub.

A tag is never moved or forced. Going back to a version is a new commit with that version's
files, so history stays and a push never needs force. A GitHub Release carries the repository
and an Overleaf upload as ZIP files, never the compiled PDF. There is no MCP tool.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from leafgit.compiler import pdf_path_for
from leafgit.export import export_zip
from leafgit.git_ops import GitManager, english
from leafgit.github_repo import repo_slug, run_gh
from leafgit.registry import ProjectConfig

NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]{0,58}[A-Za-z0-9_-])?")
NETWORK_TIMEOUT = 120
# Never part of a version that is gone back to: the links and this computer's own state.
# Nor is what happened to the paper since: its submissions, tickets and reviews.
_KEPT = (
    ":(exclude).config",
    ":(exclude).leafgit",
    ":(exclude).agents/submissions.yaml",
    ":(exclude).agents/issues",
    ":(exclude).paper_materials/reviews",
)


class VersionError(ValueError):
    """The version cannot be made or used; the message is for the author."""


def _remote_git(git: GitManager, *args: str) -> subprocess.CompletedProcess[str]:
    """A Git command that talks to GitHub: without a terminal it must fail, not ask."""
    try:
        return subprocess.run(
            ["git", "-C", str(git.repo_path), *args],
            capture_output=True,
            text=True,
            errors="replace",
            env={**english(), "GIT_TERMINAL_PROMPT": "0"},
            stdin=subprocess.DEVNULL,
            timeout=NETWORK_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise VersionError(f"git {args[0]} took too long.") from exc


def _has_origin(git: GitManager) -> bool:
    return git.run_raw(["remote", "get-url", "origin"]).returncode == 0


def _local_tags(git: GitManager) -> dict[str, dict[str, str]]:
    shape = "%(refname:short)%00%(objectname)%00%(creatordate:iso-strict)%00%(contents:subject)%01"
    found = {}
    listed = git._run(["for-each-ref", f"--format={shape}", "refs/tags"])
    for line in listed.split("\x01")[:-1]:  # a message may hold what Python takes for a line end
        name, sha, date, message = line.lstrip("\n").split("\0")
        found[name] = {"sha": sha, "date": date, "message": message}
    return found


def _github_tags(git: GitManager) -> dict[str, str] | None:
    """Tag objects on GitHub, or None when GitHub cannot be read."""
    if not _has_origin(git):
        return None
    listed = _remote_git(git, "ls-remote", "--tags", "origin")
    if listed.returncode != 0:
        return None
    found = {}
    for line in listed.stdout.splitlines():
        sha, _, ref = line.partition("\t")
        if ref.startswith("refs/tags/") and not ref.endswith("^{}"):
            found[ref.removeprefix("refs/tags/")] = sha
    return found


def listing(repo: Path) -> list[dict[str, str]]:
    """The versions, newest first. `state`: shared, local, differs, github or unknown."""
    git = GitManager(repo)
    mine, theirs = _local_tags(git), _github_tags(git)
    found = []
    for name, tag in mine.items():
        if theirs is None:
            state = "unknown" if _has_origin(git) else "local"
        elif name not in theirs:
            state = "local"
        else:
            state = "shared" if theirs[name] == tag["sha"] else "differs"
        found.append({"name": name, "date": tag["date"], "message": tag["message"], "state": state})
    found.sort(key=lambda v: v["date"], reverse=True)
    for name in sorted(set(theirs or {}) - set(mine)):
        found.append({"name": name, "date": "", "message": "", "state": "github"})
    return found


def fetch(repo: Path) -> None:
    """Take the tags GitHub has; one that differs here is left as it is."""
    git = GitManager(repo)
    done = _remote_git(git, "fetch", "origin", "--tags")
    if done.returncode != 0 and "would clobber" not in done.stderr:
        raise VersionError(f"Cannot read GitHub: {done.stderr.strip()}")


def tracked_pdfs(repo: Path, main_tex: str) -> list[str]:
    """The compiled paper, if Git tracks it: it would travel to GitHub with every version."""
    built = pdf_path_for(repo, main_tex)
    wanted = {Path(main_tex).with_suffix(".pdf").as_posix(), f"{Path(main_tex).stem}.pdf"}
    wanted.add(Path(os.path.relpath(built, repo)).as_posix())
    return GitManager(repo)._run(["ls-files", "--", *sorted(wanted)]).splitlines()


def _existing(git: GitManager, name: str) -> str:
    if not NAME.fullmatch(name) or ".." in name or name.endswith(".lock"):
        raise VersionError("A version name has letters, digits, '.', '_' and '-' (e.g. v1.0).")
    ref = f"refs/tags/{name}"
    return ref if git.run_raw(["rev-parse", "--verify", "--quiet", ref]).returncode == 0 else ""


def _branch(git: GitManager) -> str:
    branch = git.status().branch
    if branch == "HEAD" or branch.startswith("leafgit/"):
        raise VersionError(f"Check out your working branch first (now on {branch}).")
    return branch


def create(proj: ProjectConfig, name: str, message: str = "") -> dict[str, Any]:
    """Commit what is open, tag it and share both with GitHub."""
    git = GitManager(proj.path)
    if _existing(git, name):
        raise VersionError(f"There is already a version '{name}'. A version is never moved.")
    branch = _branch(git)
    git.auto_backup(f"version-{name}")
    git._run(["tag", "-a", name, "-m", message.strip() or name])
    pushed, error = False, ""
    if _has_origin(git):
        sent = _remote_git(git, "push", "-u", "origin", branch, f"refs/tags/{name}")
        pushed = sent.returncode == 0
        error = "" if pushed else sent.stderr.strip()
    pdfs = tracked_pdfs(proj.path, proj.main_tex)
    return {"name": name, "pushed": pushed, "error": error, "tracked_pdfs": pdfs}


def _worktree_tree(git: GitManager) -> str:
    """The files as they are now, uncommitted ones too, without touching the author's index."""
    with tempfile.TemporaryDirectory(prefix="leafgit_idx_") as tmp:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(tmp) / "index")}
        for args in (["read-tree", "HEAD"], ["add", "-A"], ["write-tree"]):
            done = subprocess.run(
                ["git", "-C", str(git.repo_path), *args],
                capture_output=True,
                text=True,
                env=env,
                check=True,
            )
    return done.stdout.strip()


def changes(repo: Path, name: str) -> list[dict[str, str]]:
    """What going back to the version would change in the files."""
    git = GitManager(repo)
    ref = _existing(git, name)
    if not ref:
        raise VersionError(f"There is no version '{name}' here.")
    now = _worktree_tree(git)
    diff = ["diff", "--name-status", "--no-renames", "-z", now, ref, "--", ".", *_KEPT]
    parts = git._run(diff).split("\0")
    words = {"A": "added back", "D": "deleted", "M": "changed"}
    return [
        {"change": words.get(status, "changed"), "path": path}
        for status, path in zip(parts[::2], parts[1::2], strict=False)
        if status
    ]


def restore(repo: Path, name: str) -> list[dict[str, str]]:
    """A new commit on this branch with the version's files; only the author may ask."""
    git = GitManager(repo)
    ref = _existing(git, name)
    _branch(git)
    git.auto_backup(f"before-restore-{name}")
    found = changes(repo, name)
    if not found:
        raise VersionError(f"The files are already as in '{name}'.")
    git._run(["restore", f"--source={ref}", "--staged", "--worktree", "--", ".", *_KEPT])
    git._run(["commit", "-m", f"restore: version {name}"])
    return found


def release(proj: ProjectConfig, name: str, *, title: str | None = None) -> str:
    """A GitHub Release of a shared version with its two source ZIPs; return gh's answer."""
    git = GitManager(proj.path)
    state = {v["name"]: v for v in listing(proj.path)}.get(name, {})
    if not _existing(git, name) or state.get("state") != "shared":
        raise VersionError(f"Share '{name}' with GitHub first: it is not there as it is here.")
    slug = repo_slug(proj.path)
    with tempfile.TemporaryDirectory(prefix="leafgit_release_") as tmp:
        copy = Path(tmp) / "paper"
        git._run(["clone", "-q", "--branch", name, "--", str(proj.path), str(copy)])
        whole = Path(tmp) / f"{proj.name}-leafgit.zip"
        hidden = [f":(exclude){rel}" for rel in tracked_pdfs(copy, proj.main_tex)]
        archive = ["archive", "--format=zip", f"--prefix={proj.name}/", "-o", str(whole), name]
        GitManager(copy)._run([*archive, "--", ".", *hidden])
        upload = Path(tmp) / f"{proj.name}-overleaf.zip"
        export_zip(copy, upload)
        args = ["release", "create", name, str(whole), str(upload), "--repo", slug]
        return run_gh(
            [
                *args,
                "--verify-tag",
                "--title",
                (title or "").strip() or name,
                "--notes",
                state["message"] or name,
            ]
        ).strip()
