"""Bidirectional 3-way Git merge sync engine, SHA-256 incremental hashing, and AutoSyncDaemon."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import re
import subprocess
import tempfile
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from leafgit.event_bus import EventBus, FileLock, SyncEvent
from leafgit.fsutil import atomic_write_bytes, atomic_write_text, writing
from leafgit.git_ops import GitError, GitManager
from leafgit.overleaf_wrapper import (
    MAX_DOC_CHARS,
    TEXT_SUFFIXES,
    OverleafAuthError,
    OverleafClient,
    OverleafError,
    is_ignored_path,
    is_local_only,
    prune_empty_dirs,
    referenced_pdfs,
    withheld_files,
)
from leafgit.registry import ProjectRegistry

OVERLEAF_BRANCH = "leafgit/overleaf-remote"
_LINKS = {"120000", "160000"}  # Git's modes of a symbolic link and a submodule
_UNLINKED = ("", "none", "local_only")
STALE_RETRIES = 2  # extra rounds when Overleaf is edited while a sync writes to it
# The last synced Overleaf state travels with the paper on GitHub, one hidden ref per project, so
# a second computer merges from the same base instead of guessing.
_SHARED_BASE = "refs/leafgit/overleaf/"
_REF_SAFE_ID = re.compile(r"[A-Za-z0-9_-]+")


class SyncState(BaseModel):
    """Persisted SHA-256 hash snapshot for incremental Overleaf syncing."""

    last_synced_at: str | None = None
    file_hashes: dict[str, str] = Field(default_factory=dict)
    overleaf_id: str = ""  # the project these hashes and the tracking branch describe


class SyncPlan(BaseModel):
    """Dry-run preview of incremental changes between local Git worktree and Overleaf."""

    to_push: list[str] = Field(default_factory=list)
    to_delete_remote: list[str] = Field(default_factory=list)
    only_remote: list[str] = Field(default_factory=list)


class SyncReport(BaseModel):
    """Result of a 3-way bidirectional sync run."""

    status: Literal["synced", "conflict", "auth_error"]
    project: str
    pulled_files: list[str] = Field(default_factory=list)
    pushed_files: list[str] = Field(default_factory=list)
    deleted_remote: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    source: Literal["", "overleaf", "github"] = ""  # who the conflicts are with
    changed_on_overleaf: list[str] = Field(default_factory=list)  # not overwritten
    ignored_on_overleaf: list[str] = Field(default_factory=list)  # to delete there by hand
    message: str = ""
    timestamp: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


def _remote_index(remote_files: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {
        str(item.get("path", "")).lstrip("/"): item for item in remote_files if item.get("path")
    }


def _changed_since(
    prev: dict[str, str], curr: dict[str, str], remote: dict[str, dict[str, Any]]
) -> list[str]:
    return sorted(
        rel for rel, digest in curr.items() if prev.get(rel) != digest or rel not in remote
    )


def _is_within(rel: str, places: set[str]) -> bool:
    """Whether a path is one of these places or lies in one."""
    return rel in places or any(p.as_posix() in places for p in Path(rel).parents)


def _lf(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n")


def _file_hash(path: Path, data: bytes) -> str:
    if path.suffix.lower() in TEXT_SUFFIXES:
        data = _lf(data)  # Overleaf stores documents with LF line endings
    return hashlib.sha256(data).hexdigest()


def compute_file_hashes(repo_root: Path) -> dict[str, str]:
    """Compute SHA-256 hashes for all tracked/source files in repo_root."""
    root = repo_root.resolve()
    hashes: dict[str, str] = {}
    figures = referenced_pdfs(root)
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if not is_ignored_path(rel) or rel in figures:
            hashes[rel] = _file_hash(path, path.read_bytes())
    return hashes


def _read_files(root: Path, rels: list[str]) -> dict[str, bytes]:
    return {rel: path.read_bytes() for rel in rels if (path := root / rel).is_file()}


class SyncEngine:
    """Coordinates 3-way Git merge + incremental SHA-256 sync with Overleaf."""

    def __init__(
        self,
        repo_path: Path,
        overleaf_id: str,
        project_name: str,
        overleaf_client: OverleafClient | None = None,
        event_bus: EventBus | None = None,
    ) -> None:
        self.repo_path = repo_path.resolve()
        self.overleaf_id = overleaf_id
        self.project_name = project_name
        self.overleaf = overleaf_client if overleaf_client is not None else OverleafClient()
        self.bus = event_bus if event_bus is not None else EventBus()
        self.git = GitManager(self.repo_path)
        # What the last one-way push did not do, for the front ends to report.
        self.kept_remote: list[str] = []  # remote-only files it left alone
        self.changed_on_overleaf: list[str] = []  # edited or deleted there: not overwritten
        self.not_synced: list[str] = []  # sent or due, but not on Overleaf afterwards
        self.too_large: list[str] = []
        self.ignored_on_overleaf: list[str] = []  # Git ignores them here, Overleaf has them
        self.verified = True
        # Overleaf's hash of each Git-ignored file the last download also found here.
        self._ignored_on_remote: dict[str, str] = {}
        self._seen: dict[str, bytes] = {}  # Overleaf's files at the last download of a sync
        self._already_there: set[str] = set()  # unchanged since that download, so not sent
        self._verified_remote: dict[str, str] = {}  # Overleaf's hashes at the last verification
        self.stale: list[str] = []  # changed there while syncing: not overwritten
        self.deleted_any = False
        self.state_path = self.repo_path / ".leafgit" / "sync_state.json"

    def load_sync_state(self) -> SyncState:
        """Load persisted SHA-256 sync state from .leafgit/sync_state.json."""
        if not self.state_path.exists():
            return SyncState()
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
            return SyncState.model_validate(raw)
        except (json.JSONDecodeError, ValueError):
            return SyncState()

    def save_sync_state(self, file_hashes: dict[str, str]) -> SyncState:
        """Persist updated SHA-256 file hashes."""
        state = SyncState(
            last_synced_at=datetime.now(UTC).isoformat(),
            file_hashes=file_hashes,
            overleaf_id=self.overleaf_id,
        )
        atomic_write_text(self.state_path, state.model_dump_json(indent=2))
        return state

    def _local_hashes(self) -> dict[str, str]:
        """Hashes of the files that belong on Overleaf."""
        hashes = compute_file_hashes(self.repo_path)
        for rel in withheld_files(self.repo_path):
            hashes.pop(rel, None)
        return hashes

    def dry_run_plan(self) -> SyncPlan:
        """Compute incremental push/delete/pull preview without modifying files."""
        prev_hashes = self.load_sync_state().file_hashes
        curr_hashes = self._local_hashes()
        remote = _remote_index(self.overleaf.list_files(self.overleaf_id))
        only_remote = sorted(
            rel for rel in remote if rel not in curr_hashes and not is_ignored_path(rel)
        )
        ignored = self._git_ignored(only_remote)
        return SyncPlan(
            to_push=_changed_since(prev_hashes, curr_hashes, remote),
            to_delete_remote=[r for r in only_remote if r not in ignored] if prev_hashes else [],
            only_remote=only_remote,
        )

    def _branch_exists(self, branch_name: str) -> bool:
        return self.git.run_raw(["rev-parse", "--verify", branch_name]).returncode == 0

    def _ensure_gitignore_leafgit(self) -> None:
        gitignore = self.repo_path / ".gitignore"
        existing = gitignore.read_text(encoding="utf-8") if gitignore.exists() else ""
        if ".leafgit/" not in existing.splitlines():
            sep = "" if (not existing or existing.endswith("\n")) else "\n"
            atomic_write_text(gitignore, f"{existing}{sep}.leafgit/\n")

    def _publish(self, event_type: str, message: str, payload: dict[str, Any]) -> None:
        self.bus.publish_sync(
            SyncEvent(
                event_type=event_type,
                project=self.project_name,
                message=message,
                payload=payload,
            )
        )

    def _ignored_files(self) -> set[str]:
        """Files Git ignores here, that a pull must neither replace nor delete."""
        listing = self.git._run(["ls-files", "-z", "--others", "--ignored", "--exclude-standard"])
        figures = referenced_pdfs(self.repo_path)
        return {
            rel
            for rel in listing.split("\0")
            if rel
            and (not is_ignored_path(rel) or rel in figures)
            and (self.repo_path / rel).is_file()
        }

    def _remote_hashes(
        self, wanted: set[str], contents: dict[str, bytes] | None = None
    ) -> dict[str, str]:
        """Download Overleaf and hash its files, including any of `wanted` it holds."""
        with tempfile.TemporaryDirectory(prefix="leafgit_verify_") as tmp:
            self.overleaf.pull(self.overleaf_id, Path(tmp), mirror=False)
            remote = compute_file_hashes(Path(tmp))
            for rel in wanted - set(remote):
                if (path := Path(tmp) / rel).is_file():
                    remote[rel] = _file_hash(path, path.read_bytes())
            if contents is not None:
                contents.update(_read_files(Path(tmp), list(remote)))
        return remote

    def _moved(self, rels: list[str]) -> set[str]:
        """Which of these files Overleaf no longer holds as this sync downloaded them."""
        if not rels:
            return set()
        now = self._remote_hashes(set(rels))
        return {
            rel
            for rel in rels
            if now.get(rel)
            != (_file_hash(Path(rel), self._seen[rel]) if rel in self._seen else None)
        }

    def _unverified(self, hashes: dict[str, str]) -> list[str]:
        """Download Overleaf again and list local files it does not hold as they are here.

        The CLI can report success for a change the server refused; trusting it would make
        the next merge treat the missing file as deleted on Overleaf.
        """
        remote = self._verified_remote = self._remote_hashes(set(hashes))
        return [
            rel
            for rel, digest in hashes.items()
            if remote.get(rel) != digest and (rel in remote or not is_local_only(rel))
        ]

    def _pull_snapshot(self) -> list[str]:
        """Commit the Overleaf snapshot on the tracking branch, without touching the paper's files.

        The download takes its time: the author and agents go on writing, and the process may
        be killed. So it goes to a temporary folder with an index of its own.
        """
        exists = self._branch_exists(OVERLEAF_BRANCH)
        # A first snapshot shares no history with the user branch: differing files then
        # conflict instead of silently replacing newer local work with Overleaf's copy.
        base = OVERLEAF_BRANCH if exists else "HEAD"
        ignored = self._ignored_files()
        with tempfile.TemporaryDirectory(prefix="leafgit_pull_") as tmp:
            index, folder = Path(tmp) / "index", Path(tmp) / "files"
            folder.mkdir()
            pulled = self.overleaf.pull(self.overleaf_id, folder, mirror=True)
            self._git_with_index(index, ["read-tree", base])
            held = {
                path: meta.split()[0]
                for meta, _, path in (
                    entry.partition("\t")
                    for entry in self._git_with_index(index, ["ls-files", "-s", "-z"]).split("\0")
                    if entry
                )
            }
            here = [rel for rel in pulled if (folder / rel).is_file()]
            for rel in here:
                self._as_it_was_here(folder / rel, rel, held.get(rel, ""), base)
            self._ignored_on_remote = {
                rel: _file_hash(Path(rel), (folder / rel).read_bytes())
                for rel in ignored.intersection(here)
            }
            self._seen = _read_files(folder, here)
            # Never commit locally ignored paths on the tracking branch, or the merge refuses them.
            hidden = ignored | self._git_ignored([rel for rel in here if rel not in held])
            links = {rel for rel, mode in held.items() if mode in _LINKS}
            linked = {rel for rel in here if _is_within(rel, links)}
            # Git merges the link, not what it leads to: like an ignored figure, a copy that
            # someone else changed there is reported and never replaced.
            self._ignored_on_remote |= {
                rel: _file_hash(Path(rel), self._seen[rel]) for rel in linked
            }
            taken = [rel for rel in here if rel not in hidden | linked]
            sent = self.load_sync_state().file_hashes
            gone = [
                rel
                for rel in held
                if rel not in pulled
                and not is_ignored_path(rel)
                and not is_local_only(rel)
                # A link to a folder and a submodule are never on Overleaf.
                and (rel not in links or rel in sent)
            ]
            names = "\0"
            self._git_with_index(
                index, ["update-index", "--force-remove", "-z", "--stdin"], names.join(gone)
            )
            if taken:
                listed = ["--pathspec-from-file=-", "--pathspec-file-nul"]
                add = [f"--work-tree={folder}", "--literal-pathspecs", "add", "-f", *listed]
                self._git_with_index(index, add, names.join(taken), folder)
            tree = self._git_with_index(index, ["write-tree"])
            for rel in hidden.difference(ignored):  # Git cannot bring these along
                if not os.path.lexists(self.repo_path / rel) and not self._elsewhere(rel):
                    atomic_write_bytes(self.repo_path / rel, self._seen[rel])
        if not exists or tree != self.git._run(["rev-parse", f"{OVERLEAF_BRANCH}^{{tree}}"]):
            parent = ["-p", OVERLEAF_BRANCH] if exists else []
            message = "sync(overleaf): pull snapshot from Overleaf"
            sha = self.git._run(["commit-tree", tree, *parent, "-m", message])
            self.git._run(["update-ref", f"refs/heads/{OVERLEAF_BRANCH}", sha])
        return pulled

    def _edge(self, rel: str) -> str:
        """The link or the repository of its own that a path leads through, else the path."""
        for parent in reversed(Path(rel).parents[:-1]):
            folder = self.repo_path / parent
            if folder.is_symlink() or os.path.lexists(folder / ".git"):
                return parent.as_posix()
        return rel

    def _elsewhere(self, rel: str) -> bool:
        """Whether writing this path would change something that no commit here can restore."""
        return self._edge(rel) != rel or (self.repo_path / rel).is_symlink()

    def _as_it_was_here(self, path: Path, rel: str, mode: str, base: str) -> None:
        """Give a downloaded file the line ends and the mode that `base` has it with.

        Overleaf returns every document with LF, which would otherwise rewrite all lines of
        a Windows-style file and conflict with any local edit.
        """
        if mode == "100755":
            path.chmod(0o755)
        if mode and path.suffix.lower() in TEXT_SUFFIXES:
            before = subprocess.run(
                ["git", "-C", str(self.repo_path), "cat-file", "blob", f"{base}:{rel}"],
                capture_output=True,
                check=False,
            )
            if b"\r\n" in before.stdout:
                path.write_bytes(_lf(path.read_bytes()).replace(b"\n", b"\r\n"))

    def _abort_conflicted_merge(self, pulled: list[str], error_detail: str = "") -> SyncReport:
        conflict_out = self.git._run(["diff", "--name-only", "--diff-filter=U"])
        conflicts = [line for line in conflict_out.splitlines() if line]
        self.git.run_raw(["merge", "--abort"])
        if not conflicts:
            raise GitError(error_detail or f"git merge {OVERLEAF_BRANCH} failed")
        report = SyncReport(
            status="conflict",
            project=self.project_name,
            pulled_files=pulled,
            conflicts=conflicts,
            source="overleaf",
            message=(
                f"Merge conflict in: {', '.join(conflicts)}. Local changes preserved. "
                "The author picks each version in the Web UI (Resolve conflicts) or with "
                "`lgit resolve`."
            ),
        )
        self._publish("sync_conflict", report.message, {"conflicts": conflicts})
        return report

    def _merge_github(self, branch: str) -> SyncReport | None:
        """Bring in commits pushed from other machines; return a report on conflict."""
        if self.git.run_raw(["fetch", "origin", branch]).returncode != 0:
            return None  # nothing to fetch yet; a real remote problem surfaces on push
        with writing(self.repo_path):
            self.git.auto_backup("pre-github-pull")  # what was saved during the fetch
            proc = self.git.run_raw(["merge", "--no-edit", "FETCH_HEAD"])
            if proc.returncode == 0:
                return None
            conflicts = [
                line
                for line in self.git._run(["diff", "--name-only", "--diff-filter=U"]).splitlines()
                if line
            ]
            self.git.run_raw(["merge", "--abort"])
            if not conflicts:
                raise GitError(proc.stderr.strip() or proc.stdout.strip() or "git merge failed")
        report = SyncReport(
            status="conflict",
            project=self.project_name,
            conflicts=conflicts,
            source="github",
            message=(
                f"Conflict with GitHub in: {', '.join(conflicts)}. Local changes preserved. "
                "The author picks each version in the Web UI (Resolve conflicts) or with "
                "`lgit resolve --source github`."
            ),
        )
        self._publish("sync_conflict", report.message, {"conflicts": conflicts})
        return report

    def _adopt_shared_base(self) -> None:
        """Move the tracking branch to the base another computer left on GitHub.

        Only forwards: a local base that does not lead to it stays, and the 3-way merge then
        asks about differences as it would without a shared base.
        """
        if not _REF_SAFE_ID.fullmatch(self.overleaf_id):
            return
        fetched = f"refs/leafgit/fetched/{self.overleaf_id}"
        wanted = f"+{_SHARED_BASE}{self.overleaf_id}:{fetched}"
        if self.git.run_raw(["fetch", "origin", wanted]).returncode != 0:
            return  # no GitHub, or no computer has shared a base yet
        forwards = ["merge-base", "--is-ancestor", OVERLEAF_BRANCH, fetched]
        if not self._branch_exists(OVERLEAF_BRANCH) or self.git.run_raw(forwards).returncode == 0:
            self.git._run(["branch", "-f", OVERLEAF_BRANCH, fetched])

    def _share_base(self) -> None:
        """Best effort and never forced: GitHub refuses a base that would go back."""
        if _REF_SAFE_ID.fullmatch(self.overleaf_id) and self._branch_exists(OVERLEAF_BRANCH):
            ref = f"refs/heads/{OVERLEAF_BRANCH}:{_SHARED_BASE}{self.overleaf_id}"
            self.git.run_raw(["push", "origin", ref])

    def _is_git_ignored(self, rel: str) -> bool:
        return self.git.run_raw(["check-ignore", "--", rel]).returncode == 0

    def _snapshot_blob(self, source: str | None, rel: str) -> tuple[str, str] | None:
        if source is None:
            return None
        raw = self.git.run_raw(["ls-tree", "-r", "-z", source, "--", rel]).stdout
        for entry in (part for part in raw.split("\0") if part):
            meta, path = entry.split("\t", 1)
            if path == rel:
                parts = meta.split()
                return parts[0], parts[2]
        return None

    def _git_with_index(
        self, index_file: Path, args: list[str], given: str = "", folder: Path | None = None
    ) -> str:
        env = {**os.environ, "GIT_INDEX_FILE": str(index_file)}
        where = ["-C", str(self.repo_path)]
        if folder:  # files that are not in the repository's folder
            git_dir = self.git._run(["rev-parse", "--absolute-git-dir"])
            where = ["-C", str(folder), f"--git-dir={git_dir}"]
        proc = subprocess.run(
            ["git", *where, *args],
            input=given,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            check=False,
        )
        if proc.returncode != 0:
            raise GitError(proc.stderr.strip() or f"git {args[0]} failed")
        return proc.stdout.strip()

    def _is_current_base(self, tree: str) -> bool:
        """True if the tracking branch already holds this tree and HEAD has merged it."""
        if not self._branch_exists(OVERLEAF_BRANCH):
            return False
        merged = ["merge-base", "--is-ancestor", OVERLEAF_BRANCH, "HEAD"]
        return (
            self.git.run_raw(merged).returncode == 0
            and self.git._run(["rev-parse", f"{OVERLEAF_BRANCH}^{{tree}}"]) == tree
        )

    def _advance_overleaf_base(
        self, unsynced: list[str], source: str | None = OVERLEAF_BRANCH
    ) -> None:
        """Make HEAD the next merge base, taking the `unsynced` paths from `source` instead."""
        tracked = [rel for rel in unsynced if not self._is_git_ignored(rel)]
        if not tracked:
            # Overleaf now matches HEAD: make it the base of the next 3-way merge.
            self.git._run(["branch", "-f", OVERLEAF_BRANCH, "HEAD"])
            return

        with tempfile.TemporaryDirectory(prefix="leafgit_idx_") as tmp:
            index_file = Path(tmp) / "index"
            self._git_with_index(index_file, ["read-tree", "HEAD"])
            to_add: list[tuple[str, str, str]] = []
            for rel in tracked:
                blob = self._snapshot_blob(source, rel)
                if blob is None:
                    self._git_with_index(index_file, ["update-index", "--force-remove", "--", rel])
                else:
                    to_add.append((blob[0], blob[1], rel))
            for mode, oid, rel in to_add:
                self._git_with_index(
                    index_file, ["update-index", "--add", "--cacheinfo", f"{mode},{oid},{rel}"]
                )
            tree = self._git_with_index(index_file, ["write-tree"])

        if tree == self.git._run(["rev-parse", "HEAD^{tree}"]):
            self.git._run(["branch", "-f", OVERLEAF_BRANCH, "HEAD"])
            return

        if self._is_current_base(tree):
            return  # Nothing moved since the last sync: adding commits would only pile up.

        base = self.git._run(
            ["commit-tree", tree, "-p", "HEAD", "-m", "sync(overleaf): advance base for unsynced"]
        )
        # Make base an ancestor of both branches while keeping HEAD's tree untouched locally.
        self.git._run(["merge", "-s", "ours", "--no-ff", "--no-edit", base])
        self.git._run(["branch", "-f", OVERLEAF_BRANCH, base])

    def _git_ignored(self, paths: list[str]) -> set[str]:
        """Which of these paths Git ignores, whether or not they exist locally."""
        if not paths:
            return set()
        # Git stops at the first path behind a link and says nothing about the others.
        asked = {rel: self._edge(rel) for rel in paths}
        proc = subprocess.run(
            ["git", "-C", str(self.repo_path), "check-ignore", "--no-index", "-z", "--stdin"],
            input="\0".join(asked.values()),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="surrogateescape",
            check=False,
        )
        found = set(proc.stdout.split("\0"))
        return {rel for rel, edge in asked.items() if edge in found}

    def _push_to_overleaf(
        self, pulled: list[str]
    ) -> tuple[list[str], list[str], dict[str, str], list[str]]:
        """Push changes and mirror deletions; return (pushed, deleted, hashes, unsynced)."""
        prev_hashes = self.load_sync_state().file_hashes
        curr_hashes = self._local_hashes()
        remote = _remote_index(self.overleaf.list_files(self.overleaf_id))

        # Git cannot merge an ignored figure: never replace a copy someone else put there.
        self.changed_on_overleaf = sorted(
            rel
            for rel, there in self._ignored_on_remote.items()
            if rel in curr_hashes and there not in (curr_hashes[rel], prev_hashes.get(rel))
        )
        # What just came from Overleaf is already there: do not send it back.
        self._already_there = {
            rel
            for rel, data in self._seen.items()
            if rel in remote and curr_hashes.get(rel) == _file_hash(Path(rel), data)
        }
        changed = [
            rel
            for rel in _changed_since(prev_hashes, curr_hashes, remote)
            if rel not in self.changed_on_overleaf and rel not in self._already_there
        ]
        # An upload replaces a file whatever it holds, so look at Overleaf again first.
        stale = self._moved(
            [r for r in changed if r in remote and Path(r).suffix.lower() not in TEXT_SUFFIXES]
        )
        changed = [rel for rel in changed if rel not in stale]
        pushed: list[str] = []
        if changed:
            pushed = self.overleaf.push(
                self.overleaf_id,
                self.repo_path,
                files=changed,
                mirror=False,
                expected=self._seen,
            )
            stale |= set(getattr(self.overleaf, "stale", []))

        unsynced: list[str] = list(getattr(self.overleaf, "skipped", []))
        for rel in [*unsynced, *self.changed_on_overleaf, *stale]:
            curr_hashes.pop(rel, None)  # retry on the next sync
        # The mirror never deletes local-only files, so failing to send one is harmless.
        unsynced = [r for r in unsynced if r in remote or not is_local_only(r)]

        # Only what this sync has seen and merged can count as deleted here: a file added on
        # Overleaf since the download, or one Git ignores, is absent for another reason.
        # Ignored files are never hashed locally, so their absence is not a deletion either.
        # A submodule or a link's target may just not be on this computer.
        seen = set(pulled)
        listing = self.git._run(["ls-tree", "-r", "-z", "HEAD"]).split("\0")
        links = {e.split("\t", 1)[1] for e in listing if e[:6] in _LINKS}
        gone = [
            path
            for path in remote
            if path in seen
            and path not in curr_hashes
            and path not in unsynced
            and path not in stale
            and not is_ignored_path(path)
            and not _is_within(path, links)
            # A link removed here to take the version that someone else put there.
            and self._ignored_on_remote.get(path) in (None, prev_hashes.get(path))
        ]
        absent = [p for p in remote if p not in curr_hashes and not is_ignored_path(p)]
        ignored = self._git_ignored(absent)
        self.ignored_on_overleaf = sorted(ignored)
        deleted: list[str] = []
        edited = self._moved([path for path in gone if path not in ignored])
        stale |= edited
        self.stale = sorted(stale)
        for remote_path in gone:
            if remote_path in ignored or remote_path in edited:
                continue
            args = OverleafClient.delete_args(self.overleaf_id, remote[remote_path])
            if args is None:
                unsynced.append(remote_path)  # no id from the CLI, so it cannot be deleted
                continue
            self.overleaf._run(args)
            deleted.append(remote_path)
        return pushed, sorted(deleted), curr_hashes, sorted({*unsynced, *stale})

    @contextlib.contextmanager
    def _lock(self) -> Iterator[None]:
        # Web requests, the daemon and the CLI all switch branches: allow one sync per repo.
        repo_key = hashlib.sha256(str(self.repo_path).encode()).hexdigest()[:16]
        with FileLock(self.bus.config_dir / f"sync-{repo_key}.lock"):
            known = self.load_sync_state().overleaf_id
            if known not in ("", self.overleaf_id) and self.overleaf_id not in _UNLINKED:
                self.forget_history()  # a sync still ran while the author linked another project
            yield

    def forget_history(self) -> None:
        """The merge base describes another Overleaf project: kept, it could delete files."""
        self.state_path.unlink(missing_ok=True)
        self.git.run_raw(["branch", "-D", OVERLEAF_BRANCH])  # absent before the first sync

    @staticmethod
    def _remember_sent(hashes: dict[str, str], prev: dict[str, str], keep: set[str]) -> None:
        """Keep the last-sent hash of `keep` paths that did not reach Overleaf this time."""
        hashes.update({rel: prev[rel] for rel in keep if rel in prev and rel not in hashes})

    def _record_synced(self, unsynced: list[str], local_only_copies: set[str]) -> None:
        """After a one-way pull, make HEAD the base of the next 3-way merge.

        `local_only_copies` were left as they are here, so Overleaf may hold another version.
        """
        hashes = self._local_hashes()
        for rel in [*unsynced, *local_only_copies]:
            hashes.pop(rel, None)
        self._remember_sent(hashes, self.load_sync_state().file_hashes, local_only_copies)
        self.save_sync_state(hashes)
        if self.git.status().branch != OVERLEAF_BRANCH:
            self._advance_overleaf_base([r for r in unsynced if not is_local_only(r)])

    def _untracked_files(self) -> set[str]:
        listing = self.git._run(["ls-files", "-z", "--others", "--exclude-standard"])
        return {rel for rel in listing.split("\0") if rel and not is_ignored_path(rel)}

    def _oversized_documents(self) -> set[str]:
        """Documents Overleaf cannot hold, so their absence there says nothing."""
        found: set[str] = set()
        for rel in compute_file_hashes(self.repo_path):
            path = self.repo_path / rel
            if path.suffix.lower() in TEXT_SUFFIXES and path.stat().st_size > MAX_DOC_CHARS:
                data = path.read_bytes()
                if len(_lf(data).decode("utf-8", errors="replace")) > MAX_DOC_CHARS:
                    found.add(rel)
        return found

    def mirror_pull(self, backup: bool = True) -> tuple[str | None, list[str]]:
        """Make the worktree match Overleaf; return (backup commit, pulled files).

        Files no commit could restore are left alone: Git-ignored ones, and without a backup
        the untracked ones Overleaf does not have. So are documents too large for Overleaf, and
        what a link or a submodule holds.
        """
        with self._lock():
            if backup:
                self.git.refuse_half_merge()
            backup_sha = None
            if backup:
                self._ensure_gitignore_leafgit()
                backup_sha = self.git.auto_backup("pre-pull")
            with tempfile.TemporaryDirectory(prefix="leafgit_pull_") as tmp:
                files = self.overleaf.pull(self.overleaf_id, Path(tmp), mirror=True)
                with writing(self.repo_path):
                    if backup:  # what was saved while Overleaf answered
                        backup_sha = self.git.auto_backup("pre-pull") or backup_sha
                    repo = self.git.is_repo()
                    ignored = self._ignored_files() if repo else set()
                    untracked = self._untracked_files() if repo and not backup else set()
                    oversized = {rel for rel in self._oversized_documents() if rel not in files}
                    linked = {rel for rel in files if self._elsewhere(rel)}
                    self._mirror(
                        Path(tmp), files, ignored | linked, ignored | untracked | oversized
                    )
                    if backup:
                        # The pulled .gitignore may differ: never commit what was ignored here.
                        bare = sorted(ignored - self._git_ignored(sorted(ignored)))
                        self.git._run(
                            ["add", "-A", "--", ".", *(f":(exclude,literal){r}" for r in bare)]
                        )
                        self.git.commit(
                            "chore(leafgit): auto-backup (overleaf-pull)", add_all=False
                        )
            if backup:
                self._record_synced(sorted(oversized), ignored | linked)
            return backup_sha, files

    def _mirror(self, source: Path, files: list[str], mine: set[str], kept: set[str]) -> None:
        """Make the paper's folder hold `files` from `source`; `mine` are not replaced, `kept`
        not deleted."""
        here = {
            path.relative_to(self.repo_path).as_posix()
            for path in self.repo_path.rglob("*")
            if path.is_file()
        }
        away = {
            rel
            for rel in here - set(files) - kept
            if not is_ignored_path(rel) and not is_local_only(rel) and self._edge(rel) == rel
        }
        for rel in set(files) - mine:  # a file where Overleaf has a folder, or the reverse
            places = {parent.as_posix() for parent in Path(rel).parents}
            for held in sorted(here - away):
                if held in places or held.startswith(f"{rel}/"):
                    raise GitError(
                        f"{held} is only here and in the way of {rel} from Overleaf. "
                        "Nothing was changed: move or rename it, then pull again."
                    )
        for rel in away:
            (self.repo_path / rel).unlink()
        # Without its folder, a submodule that is not on this computer would count as deleted.
        listing = self.git.run_raw(["ls-files", "-s", "-z"]).stdout.split("\0")
        prune_empty_dirs(
            self.repo_path, {e.split("\t", 1)[1] for e in listing if e.startswith("160000")}
        )
        for rel in files:
            target = self.repo_path / rel
            if rel in mine or not (source / rel).is_file():
                continue
            data = (source / rel).read_bytes()
            is_text = target.suffix.lower() in TEXT_SUFFIXES and target.is_file()
            if is_text and b"\r\n" in target.read_bytes():
                data = _lf(data).replace(b"\n", b"\r\n")
            atomic_write_bytes(target, data)

    def _merged_base(self) -> str | None:
        """The last Overleaf state merged here, or None before the first sync.

        The merge base, not the tracking branch: after a conflict that branch also holds
        changes from Overleaf that never reached the user.
        """
        base = self.git.run_raw(["merge-base", "HEAD", OVERLEAF_BRANCH])
        return base.stdout.strip() if base.returncode == 0 else None

    def _synced_paths(self, base: str | None) -> set[str]:
        if base is None:
            return set()
        listing = self.git._run(["ls-tree", "-r", "-z", "--name-only", base])
        return {path for path in listing.split("\0") if path}

    def _base_hash(self, base: str | None, rel: str) -> str | None:
        if base is None:
            return None
        blob = subprocess.run(
            ["git", "-C", str(self.repo_path), "cat-file", "blob", f"{base}:{rel}"],
            capture_output=True,
            check=False,
        )
        return _file_hash(Path(rel), blob.stdout) if blob.returncode == 0 else None

    def _changed_on_overleaf(
        self, base: str | None, local: dict[str, str], remote: dict[str, str]
    ) -> set[str]:
        """Local files whose Overleaf copy someone else has edited or deleted."""
        sent = self.load_sync_state().file_hashes
        changed: set[str] = set()
        for rel, digest in local.items():
            there = remote.get(rel)
            if there == digest:
                continue
            known = {sent.get(rel), self._base_hash(base, rel)} - {None}
            if there is None:
                # Gone there and untouched here: sending it would undo the deletion.
                if digest in known and not is_local_only(rel):
                    changed.add(rel)
            elif there not in known:
                changed.add(rel)
        return changed

    def _delete_removed(
        self, base: str | None, remote_hashes: dict[str, str], force: bool
    ) -> list[str]:
        """Delete synced files that are gone locally; list the other remote-only files."""
        remote = _remote_index(self.overleaf.list_files(self.overleaf_id))
        local = self._local_hashes()
        extra = [path for path in remote if path not in local and not is_ignored_path(path)]
        ignored = self._git_ignored(extra)
        synced = self._synced_paths(base)
        sent = self.load_sync_state().file_hashes
        kept: list[str] = []
        deleted = False
        self.ignored_on_overleaf = sorted(ignored)
        for path in sorted(set(extra) - ignored):
            args = OverleafClient.delete_args(self.overleaf_id, remote[path])
            if path not in synced or not args:
                kept.append(path)
            elif not force and remote_hashes.get(path) not in (
                sent.get(path),
                self._base_hash(base, path),
            ):
                self.changed_on_overleaf.append(path)  # edited there since it was removed here
            else:
                self.overleaf._run(args)
                deleted = True
        self.deleted_any = deleted
        return kept

    def push_report(self) -> dict[str, Any]:
        """What the last mirror_push() left undone."""
        return {
            "kept_remote": self.kept_remote,
            "changed_on_overleaf": self.changed_on_overleaf,
            "not_synced": self.not_synced,
            "too_large": self.too_large,
            "ignored_on_overleaf": self.ignored_on_overleaf,
            "verified": self.verified,
        }

    def mirror_push(self, force: bool = False) -> list[str]:
        """Send the worktree's changes to Overleaf and commit them; return the sent files.

        Changes made on Overleaf are not overwritten or deleted unless `force` is set, and
        only files removed here since the last sync are deleted. What was left undone is in
        `changed_on_overleaf`, `kept_remote`, `not_synced`, `too_large` and `verified`.
        """
        with self._lock():
            self.git.refuse_half_merge()
            self._ensure_gitignore_leafgit()
            # Overleaf first: if it cannot be read, nothing may be sent.
            seen: dict[str, bytes] = {}
            remote = self._remote_hashes(set(compute_file_hashes(self.repo_path)), seen)
            local = self._local_hashes()
            base = self._merged_base()
            blocked = set() if force else self._changed_on_overleaf(base, local, remote)
            due = sorted(r for r, d in local.items() if remote.get(r) != d and r not in blocked)
            files: list[str] = []
            skipped: list[str] = []
            stale: set[str] = set()
            self.too_large = []
            if due:
                files = self.overleaf.push(
                    self.overleaf_id,
                    self.repo_path,
                    files=due,
                    mirror=False,
                    expected=None if force else seen,
                )
                stale = set(getattr(self.overleaf, "stale", []))
                blocked |= stale
                skipped = list(getattr(self.overleaf, "skipped", []))
                self.too_large = list(getattr(self.overleaf, "too_large", []))
            self.changed_on_overleaf = sorted(blocked)
            self.kept_remote = self._delete_removed(base, remote, force)
            self.changed_on_overleaf.sort()
            expected = {r: d for r, d in local.items() if r not in blocked and r not in skipped}
            self.verified, missing = True, []
            if files or self.deleted_any:
                try:
                    missing = self._unverified(expected)
                except OverleafError:
                    self.verified = False  # unknown what arrived: keep the old base
            else:
                missing = [r for r, d in expected.items() if remote.get(r) != d]
            self.not_synced = sorted(
                r for r in {*skipped, *missing} if r in remote or not is_local_only(r)
            )
            if not self.verified:
                return files
            self.git.auto_backup("overleaf-push")
            # What did not happen keeps its old merge base and last-sent hash, so a later
            # sync still merges Overleaf's version instead of seeing a conflict or a deletion.
            still_there = self._synced_paths(base).intersection(self.kept_remote)
            held = {*self.changed_on_overleaf, *self.not_synced, *still_there}
            sent = {r: d for r, d in expected.items() if r not in self.not_synced}
            self._remember_sent(sent, self.load_sync_state().file_hashes, held)
            self.save_sync_state(sent)
            if self.git.status().branch != OVERLEAF_BRANCH:
                # Including local-only names: a held README must still conflict later.
                self._advance_overleaf_base(sorted(held), base)
            return files

    def pull_github(self) -> SyncReport:
        """Merge what other computers pushed to GitHub; Overleaf is not touched.

        Uncommitted work is committed first, and a conflict leaves everything as it was.
        """
        with self._lock():
            branch = self.git.status().branch
            if branch in ("HEAD", OVERLEAF_BRANCH):
                raise GitError(f"Check out your working branch before pulling (now on {branch}).")
            fetched = self.git.run_raw(["fetch", "origin", branch])
            if fetched.returncode != 0:
                raise GitError(f"Cannot pull '{branch}' from GitHub: {fetched.stderr.strip()}")
            new = int(self.git._run(["rev-list", "--count", "HEAD..FETCH_HEAD"]))
            if new:
                self._ensure_gitignore_leafgit()
                self.git.auto_backup("pre-github-pull")
                if conflict := self._merge_github(branch):
                    return conflict
            self._adopt_shared_base()
            message = f"Pulled {new} commit(s) from GitHub." if new else "Already up to date."
            report = SyncReport(
                status="synced", project=self.project_name, source="github", message=message
            )
            self._publish("git_pull", message, report.model_dump())
            return report

    def sync_bidirectional(self, push_github: bool = True) -> SyncReport:
        """Perform 3-way Git merge between local branch and Overleaf, then incremental push."""
        with self._lock():
            return self._sync_rounds(push_github)

    def first_sync(self, baseline: dict[str, str] | None, push_github: bool) -> SyncReport:
        """The sync right after linking.

        `baseline` is what Overleaf held when the local copy was made from it, or when the
        project was just created. If it still holds exactly that, the local copy wins; else
        this is an ordinary first sync, where files that differ conflict.
        """
        with self._lock():
            if baseline is not None and (
                not self._branch_exists(OVERLEAF_BRANCH) or self._merged_base() is None
            ):
                self._ensure_gitignore_leafgit()
                branch = self.git.status().branch
                if branch in ("HEAD", OVERLEAF_BRANCH):
                    raise GitError(f"Check out your working branch first (now on {branch}).")
                self.git.auto_backup("pre-first-sync")
                self._pull_snapshot()
                seen = {
                    rel: _file_hash(Path(rel), data)
                    for rel, data in self._seen.items()
                    if not is_ignored_path(rel)
                }
                if seen == {r: d for r, d in baseline.items() if not is_ignored_path(r)}:
                    ours = ["merge", "-s", "ours", "--no-edit", "--allow-unrelated-histories"]
                    self.git._run([*ours, OVERLEAF_BRANCH])
            return self._sync_rounds(push_github)

    def _sync_rounds(self, push_github: bool) -> SyncReport:
        """A sync under a lock the caller holds, repeated while Overleaf moves under it."""
        report = self._sync_locked(push_github, None)
        for _ in range(STALE_RETRIES):
            if report.status != "synced" or not self.stale or not self.verified:
                break
            # Overleaf was edited under us: download it again, merge, and send the rest.
            report = self._sync_locked(push_github, report)
        return report

    def _sync_locked(self, push_github: bool, earlier: SyncReport | None) -> SyncReport:
        self.stale = []
        self._ensure_gitignore_leafgit()
        user_branch = self.git.status().branch
        if user_branch in ("HEAD", OVERLEAF_BRANCH):
            raise GitError(f"Check out your working branch before syncing (now on {user_branch}).")
        self.git.auto_backup("pre-3way-sync")
        if push_github:
            if conflict := self._merge_github(user_branch):
                return conflict
            self._adopt_shared_base()

        try:
            pulled = self._pull_snapshot()
        except OverleafError as exc:
            saved = ""
            if push_github:
                try:
                    self.git.push(branch=user_branch)
                    saved = " Your commits were pushed to GitHub."
                except GitError as git_exc:  # must not hide what happened to Overleaf
                    saved = f" Pushing to GitHub failed too: {git_exc}"
            raise type(exc)(
                f"{exc}{saved} Without Overleaf you can still compile, and `lgit export-zip` "
                "packs the paper to upload by hand."
            ) from exc
        merge = ["merge", "--no-edit", "--allow-unrelated-histories", OVERLEAF_BRANCH]
        with writing(self.repo_path):
            self.git.auto_backup("pre-3way-sync")  # what was saved while Overleaf answered
            merge_proc = self.git.run_raw(merge)
            if merge_proc.returncode != 0:
                return self._abort_conflicted_merge(
                    pulled, merge_proc.stderr.strip() or merge_proc.stdout.strip()
                )

        if push_github:
            self.git.push(branch=user_branch)

        prev_hashes = self.load_sync_state().file_hashes
        pushed, deleted, hashes, unsynced = self._push_to_overleaf(pulled)
        try:
            missing = self._unverified(hashes)
            verified = True
        except OverleafError:
            missing, verified = [], False
        self.verified = verified
        for rel in missing:
            del hashes[rel]  # push it again next time
        # Not sent because Overleaf had it, and now it holds something else: edited meanwhile.
        moved = {r for r in self._already_there.intersection(missing) if r in self._verified_remote}
        self.stale = sorted({*self.stale, *moved})
        unsynced = sorted({*unsynced, *missing})
        self._remember_sent(hashes, prev_hashes, set(self._ignored_on_remote))
        self.save_sync_state(hashes)
        if verified:
            head = self.git._run(["rev-parse", "HEAD"])
            self._advance_overleaf_base(unsynced)
            if push_github:
                if self.git._run(["rev-parse", "HEAD"]) != head:
                    self.git.push(branch=user_branch)
                self._share_base()
        large = [r for r in getattr(self.overleaf, "too_large", []) if r in unsynced]
        changed, leaked = self.changed_on_overleaf, self.ignored_on_overleaf
        unsynced = [r for r in unsynced if r not in self.stale]
        if earlier:
            pulled = sorted({*earlier.pulled_files, *pulled})
            pushed = sorted({*earlier.pushed_files, *pushed})
            deleted = sorted({*earlier.deleted_remote, *deleted})
        report = SyncReport(
            status="synced",
            project=self.project_name,
            changed_on_overleaf=sorted({*changed, *self.stale}),
            ignored_on_overleaf=leaked,
            pulled_files=pulled,
            pushed_files=pushed,
            deleted_remote=deleted,
            message=(
                f"3-way synced: pulled={len(pulled)}, pushed={len(pushed)}, "
                f"deleted_remote={len(deleted)}"
                + (f"; not synced (do it on Overleaf): {', '.join(unsynced)}" if unsynced else "")
                + (f"; too large for Overleaf (2 MB): {', '.join(large)}" if large else "")
                + (
                    f"; CONFLICT, changed on Overleaf and not overwritten: {', '.join(changed)} "
                    "(take theirs: delete the local file and sync; keep yours: push --force)"
                    if changed
                    else ""
                )
                + (
                    "; edited on Overleaf during the sync and not overwritten "
                    f"(sync again): {', '.join(self.stale)}"
                    if self.stale
                    else ""
                )
                + (
                    f"; git-ignored here but on Overleaf (delete there): {', '.join(leaked)}"
                    if leaked
                    else ""
                )
            ),
        )
        self._publish("sync_completed", report.message, report.model_dump())
        return report


class AutoSyncDaemon:
    """Background async daemon that periodically runs 3-way sync for the active project."""

    def __init__(
        self,
        config_dir: Path | None = None,
        event_bus: EventBus | None = None,
        overleaf_client_factory: Callable[[], OverleafClient] = OverleafClient,
    ) -> None:
        self.config_dir = config_dir
        self.bus = event_bus if event_bus is not None else EventBus(config_dir=config_dir)
        self._ol_factory = overleaf_client_factory
        self._task: asyncio.Task[None] | None = None
        self.interval_seconds: int = 300
        self.push_github: bool = True
        self.last_report: SyncReport | None = None

    def run_once(self, push_github: bool | None = None) -> SyncReport | None:
        """Execute one 3-way sync cycle for the currently active project."""
        reg = ProjectRegistry(config_dir=self.config_dir)
        proj = reg.get_active()
        if proj is None:
            return None
        engine = SyncEngine(
            repo_path=proj.path,
            overleaf_id=proj.overleaf_id,
            project_name=proj.name,
            overleaf_client=self._ol_factory(),
            event_bus=self.bus,
        )
        use_gh = self.push_github if push_github is None else push_github
        try:
            report = engine.sync_bidirectional(push_github=use_gh)
        except OverleafAuthError as exc:
            report = SyncReport(
                status="auth_error",
                project=proj.name,
                message=f"Overleaf session expired: {exc}",
            )
            self.bus.publish_sync(
                SyncEvent(
                    event_type="session_expired",
                    project=proj.name,
                    message=report.message,
                )
            )
        self.last_report = report
        return report

    async def _loop(self) -> None:
        while True:
            try:
                # Sync is blocking subprocess work; keep the web server's event loop responsive.
                await asyncio.to_thread(self.run_once)
            except Exception as exc:  # one failed cycle must not end auto-sync silently
                self.bus.publish_sync(
                    SyncEvent(event_type="sync_error", message=f"Auto-sync failed: {exc}")
                )
            await asyncio.sleep(self.interval_seconds)

    def start(self, interval_seconds: int = 300, push_github: bool = True) -> None:
        """Start the periodic auto-sync background loop."""
        self.interval_seconds = interval_seconds
        self.push_github = push_github
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        """Stop the background auto-sync loop gracefully."""
        if self._task is None:
            return
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        self._task = None

    def status(self) -> dict[str, Any]:
        """Return current daemon state and last sync report."""
        running = self._task is not None and not self._task.done()
        return {
            "running": running,
            "interval_seconds": self.interval_seconds,
            "push_github": self.push_github,
            "last_report": self.last_report.model_dump() if self.last_report else None,
        }
