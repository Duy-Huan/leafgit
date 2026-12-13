"""The paper's GitHub repository through the user's own `gh` login (`/api/github/*`).

LeafGit never stores a GitHub token for this: `gh` holds the session (see `desktop.py`).
Every call is non-interactive and bounded in time. Creating an issue or a pull request
publishes text, so front ends must confirm with the user first.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from leafgit.git_ops import GitError, GitManager, _reject_option

TIMEOUT = 40
_REMOTE = re.compile(r"github\.com[:/]([\w.-]+)/([\w.-]+?)(?:\.git)?/?$")
_ISSUE_FIELDS = "number,title,state,author,url,createdAt,labels"
_PR_FIELDS = "number,title,state,author,url,createdAt,headRefName,baseRefName,isDraft"


class GitHubError(GitError):
    """gh is missing, signed out, or refused; the message is for the user."""


def repo_slug(repo_path: Path) -> str:
    """`owner/name` of the `origin` remote, read from the config so no rewrite applies."""
    proc = GitManager(repo_path).run_raw(["config", "--get", "remote.origin.url"])
    match = _REMOTE.search(proc.stdout.strip()) if proc.returncode == 0 else None
    if not match:
        raise GitHubError("This repository's origin is not a GitHub repository.")
    return f"{match.group(1)}/{match.group(2)}"


def _gh(args: list[str]) -> str:
    env = {**os.environ, "GH_PROMPT_DISABLED": "1", "NO_COLOR": "1", "GH_NO_UPDATE_NOTIFIER": "1"}
    try:
        proc = subprocess.run(
            ["gh", *args],
            capture_output=True,
            text=True,
            errors="replace",
            env=env,
            stdin=subprocess.DEVNULL,
            timeout=TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise GitHubError(f"gh could not run: {exc}") from exc
    if proc.returncode != 0:
        message = (proc.stderr.strip() or proc.stdout.strip() or "gh failed").splitlines()[0]
        raise GitHubError(message)
    return proc.stdout


def run_gh(args: list[str]) -> str:
    """`gh` without a prompt, bounded in time; leafgit/remotes.py creates repositories."""
    return _gh(args)


def run_gh_json(args: list[str]) -> Any:
    return _json(args)


def _json(args: list[str]) -> Any:
    raw = _gh(args)
    try:
        return json.loads(raw)
    except ValueError as exc:
        raise GitHubError("gh returned something that is not JSON.") from exc


class GitHubRepo:
    def __init__(self, repo_path: Path) -> None:
        self.slug = repo_slug(repo_path)

    def info(self) -> Any:
        fields = "name,description,url,isPrivate,defaultBranchRef,stargazerCount,pushedAt"
        return _json(["repo", "view", self.slug, "--json", fields])

    def issues(self, state: str = "open") -> Any:
        args = ["issue", "list", "-R", self.slug, "--state", _state(state, "open", "closed")]
        return _json([*args, "--limit", "30", "--json", _ISSUE_FIELDS])

    def issue(self, number: int) -> Any:
        fields = f"{_ISSUE_FIELDS},body,comments"
        return _json(["issue", "view", str(int(number)), "-R", self.slug, "--json", fields])

    def create_issue(self, title: str, body: str) -> str:
        _need_title(title)
        return _gh(["issue", "create", "-R", self.slug, "-t", title, "-b", body]).strip()

    def pulls(self, state: str = "open") -> Any:
        args = ["pr", "list", "-R", self.slug, "--state", _state(state, "open", "closed", "merged")]
        return _json([*args, "--limit", "30", "--json", _PR_FIELDS])

    def pull(self, number: int) -> Any:
        fields = f"{_PR_FIELDS},body,comments"
        return _json(["pr", "view", str(int(number)), "-R", self.slug, "--json", fields])

    def create_pull(self, title: str, body: str, head: str, base: str) -> str:
        _need_title(title)
        args = ["pr", "create", "-R", self.slug, "-t", title, "-b", body]
        args += ["-H", _reject_option(head), "-B", _reject_option(base)]
        return _gh(args).strip()


def _state(value: str, *allowed: str) -> str:
    if value not in allowed:
        raise GitHubError(f"State must be one of {', '.join(allowed)}.")
    return value


def _need_title(title: str) -> None:
    if not title.strip():
        raise GitHubError("Write a title.")
