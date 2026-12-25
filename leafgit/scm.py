"""Read-only Git views and a few safe writes for the VS Code extension (`/api/scm/*`).

Everything goes through `GitManager`. Refs and paths come from a client, so they are
validated here: a ref must resolve to a commit and never starts with `-`, a path stays
inside the repository and out of `.git`. Nothing here discards work, deletes a branch or
forces a push; the extension has no such action either.
"""

from __future__ import annotations

from pathlib import PurePosixPath

from leafgit.fsutil import atomic_write_bytes
from leafgit.git_ops import GitError, GitManager, parse_porcelain_z

MAX_FILE_BYTES = 2 * 1024 * 1024
WORKTREE = "WORKTREE"  # the pseudo ref for the files as they are on disk now

_STATUS = {"M": "modified", "A": "added", "D": "deleted", "R": "renamed", "C": "copied"}


class ScmError(GitError):
    """A refused or failed request; the message is for the user."""


def clean_path(path: str) -> str:
    """A repo-relative POSIX path, or ScmError when it could leave the repo or touch .git."""
    if not path or "\0" in path or path.startswith(("/", "\\")) or "\\" in path:
        raise ScmError(f"Invalid path: {path!r}")
    parts = PurePosixPath(path).parts
    if ".." in parts or ".git" in parts:
        raise ScmError(f"Invalid path: {path!r}")
    return PurePosixPath(path).as_posix()


def resolve_ref(gm: GitManager, ref: str) -> str:
    """The full SHA of a branch, tag or commit; ScmError when there is none."""
    if not ref or ref.startswith("-") or "\0" in ref:
        raise ScmError(f"Unknown ref: {ref!r}")
    proc = gm.run_raw(["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"])
    if proc.returncode != 0:
        raise ScmError(f"Unknown ref: {ref}")
    return proc.stdout.strip()


def list_files(gm: GitManager, ref: str) -> list[str]:
    """Every tracked file at `ref`."""
    sha = resolve_ref(gm, ref)
    raw = gm._checked(["ls-tree", "-r", "-z", "--name-only", sha])
    return sorted(p for p in raw.split("\0") if p)


def read_file(gm: GitManager, ref: str, path: str) -> str:
    """The text of `path` at `ref`. Binary or very large files are refused."""
    sha = resolve_ref(gm, ref)
    rel = clean_path(path)
    size = gm.run_raw(["cat-file", "-s", f"{sha}:{rel}"])
    if size.returncode != 0:
        raise ScmError(f"{rel} does not exist at {ref}")
    if int(size.stdout.strip()) > MAX_FILE_BYTES:
        raise ScmError(f"{rel} is larger than {MAX_FILE_BYTES // 1024 // 1024} MB")
    text = gm._checked(["show", f"{sha}:{rel}"])
    if "\0" in text:
        raise ScmError(f"{rel} is a binary file")
    return text


def changes(gm: GitManager) -> list[dict[str, object]]:
    """Files that differ from HEAD: path, status word, and whether the change is staged."""
    out: list[dict[str, object]] = []
    for xy, path in parse_porcelain_z(gm._checked(["status", "--porcelain", "-z"])):
        if xy == "??":
            out.append({"path": path, "status": "untracked", "staged": False})
            continue
        code = xy[0] if xy[0] != " " else xy[1]
        out.append({"path": path, "status": _STATUS.get(code, "modified"), "staged": xy[0] != " "})
    return out


def branches(gm: GitManager) -> dict[str, object]:
    """Current branch, local branches and remote-tracking branches."""

    def names(prefix: str) -> list[str]:
        raw = gm._checked(["for-each-ref", "--format=%(refname)", prefix]).split()
        return [r.removeprefix(prefix) for r in raw if not r.endswith("/HEAD")]

    local, remote = names("refs/heads/"), names("refs/remotes/")
    dirty = bool(gm.run_raw(["status", "--porcelain"]).stdout.strip())
    return {"current": gm.current_branch(), "local": local, "remote": remote, "dirty": dirty}


def switch_branch(gm: GitManager, name: str, *, stash: bool = False) -> str:
    """Check out an existing local branch; optionally stash dirty changes first."""
    if not name or name.startswith("-"):
        raise ScmError(f"Unknown branch: {name!r}")
    if gm.run_raw(["show-ref", "--verify", "--quiet", f"refs/heads/{name}"]).returncode != 0:
        raise ScmError(f"Unknown branch: {name}")
    if stash and gm.run_raw(["status", "--porcelain"]).stdout.strip():
        sub_file = gm.repo_path / ".agents" / "submissions.yaml"
        sub_backup = sub_file.read_bytes() if sub_file.is_file() else None
        gm._run(["stash", "push", "-u", "-m", f"leafgit: auto-stash before switching to {name}"])
        try:
            gm._run(["checkout", name, "--"])
        except GitError:  # e.g. a worktree has that branch: the work comes back
            gm._run(["stash", "pop", "--index"])
            raise
        if sub_backup is not None:
            atomic_write_bytes(sub_file, sub_backup)
        return name
    gm._run(["checkout", name, "--"])
    return name


def new_branch(gm: GitManager, name: str) -> str:
    """Create a branch from HEAD and check it out."""
    if not name or name.startswith("-") or not _valid_branch(gm, name):
        raise ScmError(f"Invalid branch name: {name!r}")
    return gm.create_branch(name, checkout=True)


def _valid_branch(gm: GitManager, name: str) -> bool:
    return gm.run_raw(["check-ref-format", "--branch", name]).returncode == 0


def history(
    gm: GitManager, ref: str = "HEAD", path: str | None = None, skip: int = 0, limit: int = 30
) -> list[dict[str, str]]:
    """Commits reachable from `ref`, newest first, optionally only those touching `path`."""
    sha = resolve_ref(gm, ref)
    fmt = "%H%x1f%h%x1f%an%x1f%ad%x1f%s"
    args = ["log", "-z", sha, f"--skip={max(skip, 0)}", f"-n{min(max(limit, 1), 200)}"]
    args += ["--date=short", f"--pretty=format:{fmt}"]
    if path:
        args += ["--", clean_path(path)]
    entries = []
    for line in filter(None, gm._checked(args).split("\0")):
        full, short, author, date, subject = line.split("\x1f", 4)
        entries.append(
            {"sha": full, "short": short, "author": author, "date": date, "message": subject}
        )
    return entries


def commit_files(gm: GitManager, ref: str) -> dict[str, object]:
    """Files a commit changed against its first parent, and that parent (empty at the root)."""
    sha = resolve_ref(gm, ref)
    parent = gm.run_raw(["rev-parse", "--verify", "--quiet", f"{sha}^"])
    raw = gm._checked(["show", "--format=", "--name-status", "-z", "--first-parent", sha])
    fields = [f for f in raw.split("\0") if f]
    files: list[dict[str, str]] = []
    i = 0
    while i < len(fields):
        code = fields[i][0]
        if code in "RC":
            files.append({"status": _STATUS[code], "path": fields[i + 2], "old": fields[i + 1]})
            i += 3
        else:
            files.append({"status": _STATUS.get(code, "modified"), "path": fields[i + 1]})
            i += 2
    return {
        "sha": sha,
        "parent": parent.stdout.strip() if parent.returncode == 0 else "",
        "files": files,
    }
