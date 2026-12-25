"""Git operations manager for local paper repositories."""

from __future__ import annotations

import contextlib
import os
import re
import subprocess
from pathlib import Path

from pydantic import BaseModel, Field


class GitError(Exception):
    """Raised when a git command fails."""


# Git writes "k\\341\\272\\277t.tex" for a name with accents otherwise, and no file has that name.
PLAIN_NAMES = ("-c", "core.quotePath=false")


def english() -> dict[str, str]:
    """The environment for Git: its answers are read here, so they must not be translated."""
    return {**os.environ, "LANGUAGE": "en"}


_URL_CREDS = re.compile(r"(https?://)[^/\s@]+@")


def _redact(text: str) -> str:
    """Git echoes remote URLs; a token in one must not reach a page or a log."""
    return _URL_CREDS.sub(r"\1<redacted>@", text)


_GIT_PREFIX = re.compile(r"(?m)^(fatal|error): ")


def explain(message: str, repo: Path) -> str:
    """Git's own words, said plainly: no "fatal:", and a sentence for a folder that is gone,
    is no repository or has no commit yet (MN02), the states an author meets most."""
    low = message.lower()
    if not repo.is_dir() or "cannot change to" in low:
        return f"The folder {repo} is missing: it was moved or deleted outside LeafGit."
    if "not a git repository" in low:
        return f"{repo} is not a Git repository. Run `git init` there, or pick the right folder."
    if "does not have any commits yet" in low:
        return "This repository has no commit yet: commit once (Git tab, or `git commit`)."
    return _GIT_PREFIX.sub("", message)


class GitStatus(BaseModel):
    """Structured working tree status for a Git repository."""

    branch: str
    clean: bool
    modified: list[str] = Field(default_factory=list)
    untracked: list[str] = Field(default_factory=list)
    staged: list[str] = Field(default_factory=list)


_LATEX_SUFFIXES = (".tex", ".bib", ".cls", ".sty")


def _latex_only(files: list[str]) -> list[str]:
    return [f for f in files if f.endswith(_LATEX_SUFFIXES)]


def _split_nul(raw: str) -> list[str]:
    return [part for part in raw.split("\0") if part]


def parse_porcelain_z(raw: str) -> list[tuple[str, str]]:
    """Parse `git status --porcelain -z` into (XY, path) pairs; paths are never quoted."""
    fields = iter(raw.split("\0"))
    entries: list[tuple[str, str]] = []
    for field in fields:
        if len(field) <= 3:
            continue
        xy, path = field[:2], field[3:]
        entries.append((xy, path))
        if "R" in xy or "C" in xy:
            next(fields, None)  # the rename/copy source follows as its own field
    return entries


_MARK_RE = re.compile(r"^(<{7}|={7}|>{7})", re.MULTILINE)


def has_conflict_marks(path: Path) -> bool:
    """Whether a file still holds a whole conflict as Git writes it."""
    if not path.is_file():
        return False
    found = {mark[:1] for mark in _MARK_RE.findall(path.read_text("utf-8", errors="replace"))}
    return found == {"<", "=", ">"}


def _reject_option(value: str) -> str:
    """Refuse user-supplied refs/remotes that git would parse as command-line options."""
    if value.startswith("-"):
        raise GitError(f"Invalid git argument: {value!r}")
    return value


class GitManager:
    """Wrapper around local git CLI operations for a single paper repository."""

    def __init__(self, repo_path: Path) -> None:
        self.repo_path = repo_path.resolve()

    def run_raw(self, args: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        """Run git without raising; undecodable bytes (e.g. latin-1 sources) are replaced."""
        return subprocess.run(
            # --no-optional-locks: the status the Web UI polls must not take index.lock
            # from a commit that is running at the same moment.
            ["git", "--no-optional-locks", *PLAIN_NAMES, "-C", str(cwd or self.repo_path), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=english(),
            check=False,
        )

    def _checked(self, args: list[str], cwd: Path | None = None) -> str:
        proc = self.run_raw(args, cwd)
        if proc.returncode != 0:
            text = proc.stderr.strip() or proc.stdout.strip() or f"git {args} failed"
            raise GitError(explain(text, cwd or self.repo_path))
        return proc.stdout

    def _run(self, args: list[str]) -> str:
        return self._checked(args).strip()

    def is_repo(self) -> bool:
        """Return True if repo_path is inside a valid Git working tree."""
        proc = self.run_raw(["rev-parse", "--is-inside-work-tree"])
        return proc.returncode == 0 and proc.stdout.strip() == "true"

    def current_branch(self) -> str:
        """Return the branch name (even before the first commit), or 'HEAD' when detached."""
        proc = self.run_raw(["symbolic-ref", "--quiet", "--short", "HEAD"])
        if proc.returncode == 0:
            return proc.stdout.strip()
        return self._run(["rev-parse", "--abbrev-ref", "HEAD"])

    def status(self) -> GitStatus:
        """Return structured branch and file status."""
        branch = self.current_branch()
        modified: list[str] = []
        untracked: list[str] = []
        staged: list[str] = []

        for xy, filename in parse_porcelain_z(self._checked(["status", "--porcelain", "-z"])):
            if xy == "??":
                untracked.append(filename)
                continue
            if xy[0] != " ":
                staged.append(filename)
            if xy[1] != " ":
                modified.append(filename)

        return GitStatus(
            branch=branch,
            clean=not (modified or untracked or staged),
            modified=modified,
            untracked=untracked,
            staged=staged,
        )

    def refuse_half_merge(self) -> None:
        """Stop where files still wait for the author's answer to a conflict: `git add` would
        take the conflict marks for it."""
        if unmerged := self._run(["diff", "--name-only", "--diff-filter=U"]):
            what = self._half_done()
            undo = f" or undo it (`git {what} --abort`)" if what else ""
            raise GitError(
                f"A Git {what or 'merge'} is half done here ({', '.join(unmerged.splitlines())}): "
                f"finish it{undo} first. Nothing was changed."
            )

    def _half_done(self) -> str:
        """The Git command that stopped at a conflict; "" for one without a way to undo it
        (`git stash pop`)."""
        marks = {
            "rebase-merge": "rebase",
            "rebase-apply": "rebase",
            "CHERRY_PICK_HEAD": "cherry-pick",
            "REVERT_HEAD": "revert",
            "MERGE_HEAD": "merge",
        }
        for name, command in marks.items():
            if (self.repo_path / self._run(["rev-parse", "--git-path", name])).exists():
                return command
        return ""

    def refuse_conflict_marks(self) -> None:
        """A commit must not take a conflict nobody settled for text."""
        unmerged = _split_nul(self._checked(["diff", "--name-only", "-z", "--diff-filter=U"]))
        if left := [rel for rel in unmerged if has_conflict_marks(self.repo_path / rel)]:
            raise GitError(f"Still with conflict markers: {', '.join(left)}. Settle them first.")

    def abort_merge(self) -> None:
        """Undo a merge that stopped at a conflict."""
        if self.run_raw(["merge", "--abort"]).returncode != 0:
            # Git gives up where one side made a file of the other side's folder: what the merge
            # itself put there is in the way. Both versions are in commits.
            unmerged = _split_nul(self._checked(["diff", "--name-only", "-z", "--diff-filter=U"]))
            if unmerged:
                self._run(["--literal-pathspecs", "rm", "-q", "-f", "--", *unmerged])
                self._run(["merge", "--abort"])

    def auto_backup(self, label: str = "pre-pull") -> str | None:
        """Create a safety commit if the working tree has uncommitted changes."""
        st = self.status()
        if st.clean:
            return None
        self.refuse_half_merge()
        return self.commit(f"chore(leafgit): auto-backup ({label})", add_all=True)

    def commit(
        self, message: str, add_all: bool = True, paths: list[str] | None = None
    ) -> str | None:
        """Stage and commit changes, returning the commit SHA or None if clean.

        With `paths`, only those files go into the commit; the rest stays as it is.
        """
        self.refuse_conflict_marks()
        only = ["--", *paths] if paths else []
        # The names come from a file list: git must not read them as patterns.
        literal = ["--literal-pathspecs"] if paths else []
        if paths:
            self._run([*literal, "add", "-A", *only])
        elif add_all:
            self._run(["add", "-A"])
        staged_check = self.run_raw([*literal, "diff", "--cached", "--quiet", *only])
        if staged_check.returncode == 0:
            return None
        before = self.run_raw(["rev-parse", "--verify", "--quiet", "HEAD"]).stdout.strip()
        self._run([*literal, "commit", "-m", message, *only])
        from leafgit.worktree_manager import WorktreeError
        from leafgit.worktree_merge import record_merged_commit

        # A worktree merged into these files is recorded as merged once they are all in.
        with contextlib.suppress(WorktreeError):
            record_merged_commit(self.repo_path, before or None)
        return self._run(["rev-parse", "--short", "HEAD"])

    def remote_state(self) -> dict[str, object]:
        """Where the branch stands against origin. No network: as of the last fetch or push."""
        branch = self.current_branch()
        state: dict[str, object] = {"branch": branch, "remote": False, "upstream": ""}
        state.update(ahead=0, behind=0)
        if self.run_raw(["remote", "get-url", "origin"]).returncode != 0:
            return state
        state["remote"] = True
        ref = f"refs/remotes/origin/{branch}"
        if self.run_raw(["rev-parse", "--verify", "--quiet", ref]).returncode == 0:
            state["upstream"] = f"origin/{branch}"
            counts = self._run(["rev-list", "--left-right", "--count", f"{ref}...HEAD"])
            behind, ahead = counts.split()
            state.update(ahead=int(ahead), behind=int(behind))
        elif self.run_raw(["rev-parse", "--verify", "--quiet", "HEAD"]).returncode == 0:
            # A branch origin does not have yet: what no remote branch holds is unpushed.
            count = self._run(["rev-list", "--count", "HEAD", "--not", "--remotes=origin"])
            state["ahead"] = int(count)
        return state

    def publish(self) -> dict[str, object]:
        """Push the current branch to origin and track it there. Never forced."""
        state = self.remote_state()
        branch = str(state["branch"])
        if branch == "HEAD":
            raise GitError("HEAD is detached: switch to a branch before pushing.")
        if not state["remote"]:
            raise GitError("This repository has no 'origin' remote to push to.")
        # Without a terminal git must fail, not wait for a password.
        proc = subprocess.run(
            ["git", "-C", str(self.repo_path), "push", "-u", "origin", _reject_option(branch)],
            capture_output=True,
            text=True,
            errors="replace",
            env={**english(), "GIT_TERMINAL_PROMPT": "0"},
            stdin=subprocess.DEVNULL,
            check=False,
        )
        if proc.returncode != 0:
            text = _redact(proc.stderr.strip() or "git push failed")
            raise GitError(explain(text, self.repo_path))
        return {"branch": branch, "pushed": int(str(state["ahead"]))}

    def push(self, remote: str = "origin", branch: str | None = None, tags: bool = False) -> str:
        """Push commits (and optionally tags) to the remote repository."""
        target_branch = branch or self.status().branch
        args = ["push", _reject_option(remote), _reject_option(target_branch)]
        if tags:
            args.append("--tags")
        return self._run(args)

    def pull(self, remote: str = "origin", branch: str | None = None) -> str:
        """Pull latest commits from the remote repository."""
        target_branch = branch or self.status().branch
        return self._run(["pull", _reject_option(remote), _reject_option(target_branch)])

    def diff(self, staged: bool = False, file_path: str | None = None) -> str:
        """Return git diff output for working tree or staged changes."""
        args = ["diff"]
        if staged:
            args.append("--cached")
        if file_path:
            args.extend(["--", file_path])
        return self._run(args)

    def log(self, limit: int = 10) -> list[dict[str, str]]:
        """Return recent commit history entries."""
        fmt = "%h%x1f%an%x1f%ad%x1f%s"
        raw = self._run(["log", "-z", f"-n{limit}", "--date=short", f"--pretty=format:{fmt}"])
        entries: list[dict[str, str]] = []
        for line in _split_nul(raw):  # a message may hold what Python takes for a line end
            sha, author, date, message = line.split("\x1f", 3)
            entries.append({"sha": sha, "author": author, "date": date, "message": message})
        return entries

    def create_branch(self, name: str, checkout: bool = True) -> str:
        """Create a new Git branch, optionally checking it out."""
        _reject_option(name)
        if checkout:
            self._run(["checkout", "-b", name])
        else:
            self._run(["branch", name])
        return name

    def create_tag(self, tag: str, message: str | None = None) -> str:
        """Create a lightweight or annotated Git version tag."""
        _reject_option(tag)
        if message:
            self._run(["tag", "-a", tag, "-m", message])
        else:
            self._run(["tag", tag])
        return tag

    def graph(self, limit: int = 30) -> list[dict[str, object]]:
        """Return Git commit graph entries with ASCII topology, refs, and parent SHAs."""
        marker = "__LGIT__"
        fmt = f"{marker}%h%x1f%p%x1f%D%x1f%an%x1f%ad%x1f%s"
        raw = self._run(
            [
                "log",
                "--all",
                "--graph",
                "--date-order",
                f"-n{limit}",
                "--date=short",
                f"--format={fmt}",
            ]
        )
        entries: list[dict[str, object]] = []
        for line in raw.split("\n"):
            if marker not in line:
                continue
            graph_part, rest = line.split(marker, 1)
            sha, parents_str, refs, author, date, message = rest.split("\x1f", 5)
            entries.append(
                {
                    "graph": graph_part,
                    "sha": sha,
                    "parents": parents_str.split() if parents_str else [],
                    "refs": refs,
                    "author": author,
                    "date": date,
                    "message": message,
                }
            )
        return entries

    def branches_and_tags(self) -> dict[str, object]:
        """Return current branch, all local branches, and all Git tags."""
        current = self._run(["rev-parse", "--abbrev-ref", "HEAD"])
        branches_raw = self._run(["branch", "--format=%(refname:short)"])
        tags_raw = self._run(["tag", "--sort=-creatordate"])
        return {
            "current_branch": current,
            "branches": [b for b in branches_raw.splitlines() if b],
            "tags": [t for t in tags_raw.splitlines() if t],
        }

    def worktree_tree(self) -> list[dict[str, str]]:
        """Return all repository files with their Git worktree status."""
        st = self.status()
        staged_set = set(st.staged)
        modified_set = set(st.modified)
        untracked_set = set(st.untracked)

        items: list[dict[str, str]] = []
        for path in sorted(self.repo_path.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(self.repo_path)
            if ".git" in rel.parts:
                continue
            rel_posix = rel.as_posix()
            if rel_posix in staged_set:
                file_status = "staged"
            elif rel_posix in modified_set:
                file_status = "modified"
            elif rel_posix in untracked_set or any(
                f"{parent.as_posix()}/" in untracked_set for parent in rel.parents
            ):  # Git names only the folder when everything in it is new
                file_status = "untracked"
            else:
                file_status = "clean"
            items.append({"path": rel_posix, "status": file_status})
        return items

    def _dirty_files(self, worktree: Path) -> list[str]:
        proc = self.run_raw(["status", "--porcelain", "-z"], cwd=worktree)
        return [path for _, path in parse_porcelain_z(proc.stdout)]

    def _compare_with_head(self, branch: str) -> tuple[int, int, list[str]]:
        """Return (ahead, behind, changed_files) of branch relative to the current HEAD."""
        ahead = behind = 0
        changed: list[str] = []
        counts = self.run_raw(["rev-list", "--left-right", "--count", f"HEAD...{branch}"])
        if counts.returncode == 0 and "\t" in counts.stdout.strip():
            left, right = counts.stdout.strip().split("\t", 1)
            behind, ahead = int(left), int(right)
        diff = self.run_raw(["diff", "--name-only", "-z", f"HEAD...{branch}"])
        if diff.returncode == 0:
            changed = _split_nul(diff.stdout)
        return ahead, behind, changed

    def list_worktrees(self) -> list[dict[str, object]]:
        """Inspect attached Git worktrees with ahead/behind counts and changed .tex files.

        A worktree whose commit this checkout's files hold from a merge not committed yet is
        `merged` (`merged_pending`), not ahead.
        """
        from leafgit.worktree_manager import WorktreeError
        from leafgit.worktree_merge import pending_merge

        raw = self._run(["worktree", "list", "--porcelain"])
        current_branch = self.current_branch()
        held: dict[str, str] = {}
        with contextlib.suppress(WorktreeError):
            pm = pending_merge(self.repo_path)
            held = {m["branch"]: m["full"] for m in (pm or {}).get("merges", []) if m["full"]}
        entries: list[dict[str, object]] = []
        blocks = [b.strip() for b in raw.split("\n\n") if b.strip()]
        for idx, block in enumerate(blocks):
            wt_path_str = ""
            head_full = ""
            branch_name = ""
            for line in block.splitlines():
                if line.startswith("worktree "):
                    wt_path_str = line[len("worktree ") :].strip()
                elif line.startswith("HEAD "):
                    head_full = line[len("HEAD ") :].strip()
                elif line.startswith("branch refs/heads/"):
                    branch_name = line[len("branch refs/heads/") :].strip()
                elif line == "detached":
                    branch_name = f"detached@{head_full[:7]}"
            wt_path = Path(wt_path_str).resolve()
            is_current = wt_path == self.repo_path
            dirty_files = self._dirty_files(wt_path)

            ahead = behind = 0
            changed_files: list[str] = []
            if branch_name and not branch_name.startswith("detached@") and not is_current:
                ahead, behind, changed_files = self._compare_with_head(branch_name)

            last_msg = self.run_raw(["log", "-1", "--pretty=format:%s"], cwd=wt_path)
            merged_pending = bool(head_full) and held.get(branch_name) == head_full

            if dirty_files:
                freshness = "dirty"
            elif merged_pending:
                freshness = "merged"
            elif ahead > 0 and behind > 0:
                freshness = "diverged"
            elif ahead > 0:
                freshness = "ahead"
            else:
                freshness = "synced"

            entries.append(
                {
                    "path": str(wt_path),
                    "name": wt_path.name,
                    "branch": branch_name or current_branch,
                    "head_sha": head_full[:7],
                    "is_main": idx == 0,
                    "is_current": is_current,
                    "ahead": ahead,
                    "behind": behind,
                    "dirty_files": dirty_files,
                    "dirty_tex_files": _latex_only(dirty_files),
                    "changed_files": changed_files,
                    "changed_tex_files": _latex_only(changed_files),
                    "last_commit": last_msg.stdout.strip() if last_msg.returncode == 0 else "",
                    "freshness": freshness,
                    "merged_pending": merged_pending,
                }
            )
        return entries

    def file_freshness(self, file_path: str) -> dict[str, object]:
        """Check if any sibling Git worktree has newer commits or active edits for file_path."""
        norm = file_path.strip().removeprefix("./").lstrip("/")
        worktrees = self.list_worktrees()
        warnings: list[dict[str, object]] = []
        for wt in worktrees:
            if wt["is_current"]:
                continue
            dirty_list = list(wt["dirty_files"]) if isinstance(wt["dirty_files"], list) else []
            changed_list = (
                list(wt["changed_files"]) if isinstance(wt["changed_files"], list) else []
            )
            ahead_cnt = int(wt["ahead"]) if isinstance(wt["ahead"], int) else 0
            in_dirty = norm in dirty_list
            # a merge not committed yet: this checkout's files already hold the worktree's edits
            in_ahead = ahead_cnt > 0 and norm in changed_list and not wt["merged_pending"]
            if in_dirty or in_ahead:
                warnings.append(
                    {
                        "worktree": wt["name"],
                        "path": wt["path"],
                        "branch": wt["branch"],
                        "ahead": ahead_cnt,
                        "dirty": in_dirty,
                        "freshness": wt["freshness"],
                        "last_commit": wt["last_commit"],
                    }
                )
        return {
            "path": norm,
            "is_stale": bool(warnings),
            "warning_count": len(warnings),
            "warnings": warnings,
        }

    def worktree_diff(self, target_branch: str, file_path: str | None = None) -> str:
        """Return git diff between current HEAD and a sibling worktree branch."""
        args = ["diff", f"HEAD...{target_branch}"]
        if file_path:
            args.extend(["--", file_path])
        return self._run(args)

    def merge_branch(
        self, branch: str, local_resolutions: dict[str, object] | None = None
    ) -> dict[str, object]:
        """Write the merge of a sibling worktree branch into the files of this checkout.

        Nothing is committed: the merged files wait for the author's commit, which then records
        the branch as merged. Uncommitted work in the checkout is never committed or stashed:
        it stays as it is, and is merged with the incoming change only on files the branch
        also changes. A conflict with it is returned (`merged` False, `local_conflicts`) until
        `local_resolutions` settles it, and nothing is written meanwhile.
        """
        from leafgit.fsutil import writing
        from leafgit.worktree_manager import WorktreeError
        from leafgit.worktree_merge import (
            CommittedConflict,
            merge_branch_into_main,
        )
        from leafgit.worktree_registry import WorktreeRegistry

        clean_branch = branch.strip()
        if not clean_branch:
            raise GitError("Branch name cannot be empty.")
        _reject_option(clean_branch)
        if self.run_raw(
            ["rev-parse", "--verify", "--quiet", f"{clean_branch}^{{commit}}"]
        ).returncode:
            raise GitError(f"No such branch: '{clean_branch}'.")
        rec = next(
            (
                r
                for r in WorktreeRegistry(self.repo_path).list_records()
                if r.branch == clean_branch
            ),
            None,
        )
        what = f"worktree {rec.name}" if rec else f"branch {clean_branch}"
        try:
            with writing(self.repo_path):  # one merge into this checkout at a time
                res = merge_branch_into_main(
                    self.repo_path, clean_branch, local_resolutions, what=what
                )
        except CommittedConflict as exc:
            raise GitError(
                f"Merge conflict while integrating '{clean_branch}' (auto-aborted cleanly): {exc}"
            ) from exc
        except WorktreeError as exc:
            raise GitError(str(exc)) from exc
        if not res["merged"]:
            return {"merged": False, "merged_branch": clean_branch, **res}
        head = self._run(["rev-parse", "--short", "HEAD"])
        landed = list(res["landed_files"])
        summary = (
            f"Merged '{clean_branch}' into the files of the current branch; not committed."
            if landed
            else f"The files of the current branch already hold '{clean_branch}'."
        )
        return {
            "merged_branch": clean_branch,
            "backup_sha": None,
            "head_sha": head,
            "summary": summary,
            "merged": True,
            "committed": False,
            "landed_files": landed,
            "commit_message": res["commit_message"],
            "kept_local": res["kept_local"],
            "merged_local": res["merged_local"],
            "backup": res["backup"],
        }
