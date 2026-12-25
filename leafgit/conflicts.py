"""Resolve a sync conflict by picking: local, Overleaf (or GitHub), both, or hand-edited.

A sync that conflicts aborts its merge and leaves the other side on a ref
(`leafgit/overleaf-remote`, or `origin/<branch>` for GitHub). Everything here is read from Git
objects, so listing and previewing never touch the working tree. Applying builds the merge
commit in a temporary index and fast-forwards to it, after checking that neither side moved.

No MCP tool may call `apply`: choosing between two versions is the author's decision.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from itertools import takewhile
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from leafgit.diff_hunks import _compute_word_tokens
from leafgit.event_bus import SyncEvent
from leafgit.fsutil import atomic_write_text
from leafgit.git_ops import GitError
from leafgit.overleaf_wrapper import OverleafError
from leafgit.sync_engine import OVERLEAF_BRANCH, SyncEngine, SyncReport

Source = Literal["overleaf", "github"]
SOURCES: tuple[Source, ...] = ("github", "overleaf")  # the order a sync meets them
LABELS = {"overleaf": "Overleaf", "github": "GitHub"}
Take = Literal["local", "remote", "local-remote", "remote-local", "edit"]

_MARKER = 40  # long enough that no line of a paper is taken for one
_LINES = re.compile(rb"[^\n]*\n|[^\n]+$")
_REGULAR = {"100644", "100755"}
_OURS, _THEIRS = "~HEAD", "~theirs"
_DRAFT = Path(".leafgit") / "resolve_draft.json"


class ConflictError(Exception):
    """A resolution that cannot be applied; the message is for the author."""


class ConflictMoved(ConflictError):
    """One side changed since the conflicts were listed."""


class Choice(BaseModel):
    """What to do with one conflicting hunk or whole file; `remote` is Overleaf or GitHub."""

    take: Take
    text: str | None = None  # for "edit"


@dataclass
class Unit:
    """One decision: a hunk of a text file, or a whole file (binary, deleted on one side)."""

    id: str
    index: int
    whole: bool
    base: bytes | None
    local: bytes | None  # None: deleted there (whole files only)
    remote: bytes | None


@dataclass
class FileConflict:
    path: str
    kind: str  # edit | add-add | deleted-local | deleted-remote | binary | renamed
    binary: bool
    base: bytes | None
    local: bytes | None
    remote: bytes | None
    local_mode: str
    remote_mode: str
    segments: list[bytes | Unit] = field(default_factory=list)  # shared text and hunks

    @property
    def units(self) -> list[Unit]:
        return [s for s in self.segments if isinstance(s, Unit)]

    @property
    def crlf(self) -> bool:
        return not self.binary and b"\r\n" in (self.local or self.remote or b"")


@dataclass
class ConflictSet:
    source: Source
    token: str  # identifies both sides as listed
    branch: str
    theirs: str  # commit holding the other side
    local_commit: str  # HEAD plus uncommitted edits
    tree: str  # git's merge of the two, conflicts marked
    files: list[FileConflict] = field(default_factory=list)
    other_sources: list[str] = field(default_factory=list)

    def unit_ids(self) -> list[str]:
        return [u.id for f in self.files for u in f.units]


def _git(engine: SyncEngine, args: list[str], data: bytes | None = None) -> bytes:
    proc = subprocess.run(
        ["git", "-C", str(engine.repo_path), *args], capture_output=True, input=data, check=False
    )
    if proc.returncode != 0:
        raise GitError(proc.stderr.decode(errors="replace").strip() or f"git {args} failed")
    return proc.stdout


def _ref(engine: SyncEngine, name: str) -> str | None:
    proc = engine.git.run_raw(["rev-parse", "--verify", "--quiet", f"{name}^{{commit}}"])
    return proc.stdout.strip() if proc.returncode == 0 else None


def _their_ref(source: Source, branch: str) -> str:
    return OVERLEAF_BRANCH if source == "overleaf" else f"refs/remotes/origin/{branch}"


def _check_repo(engine: SyncEngine) -> str:
    """The branch being synced, or why conflicts cannot be worked on now."""
    branch = engine.git.current_branch()
    if branch in ("HEAD", OVERLEAF_BRANCH):
        raise ConflictError(f"Check out your working branch first (now on {branch}).")
    try:
        engine.git.refuse_half_merge()
    except GitError as exc:
        raise ConflictError(str(exc)) from exc
    if _ref(engine, "MERGE_HEAD") or engine.git.run_raw(["ls-files", "-u"]).stdout:
        raise ConflictError("A Git merge is half done here: finish it or `git merge --abort`.")
    if _ref(engine, "HEAD") is None:
        raise ConflictError("This repository has no commit yet.")
    return branch


def _local_commit(engine: SyncEngine) -> tuple[str, str]:
    """(commit, tree) of the working tree as a backup commit would record it."""
    try:
        return _read_local(engine)
    except GitError:  # a sync at work can hold back or move what is read here for a moment
        time.sleep(0.3)
        return _read_local(engine)


def _read_local(engine: SyncEngine) -> tuple[str, str]:
    head_tree = engine.git._run(["rev-parse", "HEAD^{tree}"])
    with tempfile.TemporaryDirectory(prefix="leafgit_idx_") as tmp:
        index = Path(tmp) / "index"
        engine._git_with_index(index, ["read-tree", "HEAD"])
        engine._git_with_index(index, ["add", "-A"])
        tree = engine._git_with_index(index, ["write-tree"])
    if tree == head_tree:
        return engine.git._run(["rev-parse", "HEAD"]), tree
    args = ["commit-tree", tree, "-p", "HEAD", "-m", "leafgit: working tree"]
    return engine.git._run(args), tree


def _merge_tree(engine: SyncEngine, ours: str, theirs: str) -> tuple[str, dict[str, dict]]:
    """Merge two commits in memory: (tree, {conflicted path: {stage: (mode, oid)}})."""
    proc = subprocess.run(
        ["git", "-C", str(engine.repo_path), "merge-tree", "--write-tree", "-z"]
        + ["--allow-unrelated-histories", ours, theirs],
        capture_output=True,
        check=False,
    )
    if proc.returncode not in (0, 1) or not proc.stdout:  # a bad ref also exits 1
        raise GitError(proc.stderr.decode(errors="replace").strip() or "git merge-tree failed")
    fields = proc.stdout.split(b"\0")
    stages: dict[str, dict] = {}
    if proc.returncode == 1:
        for entry in takewhile(bool, fields[1:]):  # informational messages follow
            meta, path = entry.split(b"\t", 1)
            mode, oid, stage = meta.decode().split()
            # A file in the way of a folder is listed as "name~<commit>", another one every time.
            name = os.fsdecode(path).replace(f"~{ours}", _OURS).replace(f"~{theirs}", _THEIRS)
            stages.setdefault(name, {})[int(stage)] = (mode, oid)
        if not stages:
            raise ConflictError("Git cannot merge these histories file by file; use Git.")
    return fields[0].decode(), stages


def _is_binary(data: bytes | None) -> bool:
    if data is None:
        return False
    if b"\0" in data:
        return True
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return True
    return False


def _unit(path: str, index: int, whole: bool, *sides: bytes | None) -> Unit:
    digest = hashlib.sha256(f"{path}\0{index}\0{whole}".encode(errors="surrogateescape"))
    for side in sides:
        digest.update(b"\1" if side is None else b"\2" + hashlib.sha256(side).digest())
    return Unit(digest.hexdigest()[:12], index, whole, sides[0], sides[1], sides[2])


def _split_hunks(path: str, base: bytes, local: bytes, remote: bytes) -> list[bytes | Unit]:
    """`git merge-file`: shared text interleaved with the hunks both sides changed."""
    with tempfile.TemporaryDirectory(prefix="leafgit_merge_") as tmp:
        names = []
        for name, data in (("local", local), ("base", base), ("remote", remote)):
            (Path(tmp) / name).write_bytes(data)
            names.append(name)
        labels = [part for name in names for part in ("-L", name)]
        proc = subprocess.run(
            ["git", "merge-file", "-p", "--diff3", f"--marker-size={_MARKER}", *labels, *names],
            cwd=tmp,
            capture_output=True,
            check=False,
        )
    if not 0 <= proc.returncode < 128:
        raise GitError(proc.stderr.decode(errors="replace").strip() or "git merge-file failed")
    segments: list[bytes | Unit] = []
    shared: list[bytes] = []
    parts: list[list[bytes]] = []
    count = 0
    for line in _LINES.findall(proc.stdout):
        if line.startswith(b"<" * _MARKER):
            segments.append(b"".join(shared))
            shared, parts = [], [[]]
        elif parts and (
            (len(parts) == 1 and line.startswith(b"|" * _MARKER))
            or (len(parts) == 2 and line.startswith(b"=" * _MARKER))
        ):
            parts.append([])
        elif len(parts) == 3 and line.startswith(b">" * _MARKER):
            count += 1
            ours, old, theirs = (b"".join(p) for p in parts)
            segments.append(_unit(path, count, False, old, ours, theirs))
            parts = []
        elif parts:
            parts[-1].append(line)
        else:
            shared.append(line)
    segments.append(b"".join(shared))
    return [s for s in segments if s != b""]


def _file_conflict(engine: SyncEngine, path: str, stages: dict[int, tuple[str, str]]) -> Any:
    if any(mode not in _REGULAR for mode, _ in stages.values()):
        raise ConflictError(f"{path}: a link or submodule conflicts; resolve it with Git.")
    blobs = {n: _git(engine, ["cat-file", "blob", oid]) for n, (_, oid) in stages.items()}
    base, local, remote = blobs.get(1), blobs.get(2), blobs.get(3)
    binary = any(_is_binary(side) for side in (base, local, remote))
    conflict = FileConflict(
        path=path,
        kind="binary" if binary else "edit",
        binary=binary,
        base=base,
        local=local,
        remote=remote,
        local_mode=stages[2][0] if 2 in stages else "100644",
        remote_mode=stages[3][0] if 3 in stages else "100644",
    )
    if local is None and remote is None:
        conflict.kind = "renamed"  # both renamed it: nothing to decide about the old name
        return conflict
    if local is None or remote is None:
        conflict.kind = "deleted-local" if local is None else "deleted-remote"
    elif base is None and not binary:
        conflict.kind = "add-add"
    if local is not None and remote is not None and not binary:
        segments = _split_hunks(path, base or b"", local, remote)
        if any(isinstance(s, Unit) for s in segments):
            conflict.segments = segments
            return conflict
    conflict.segments = [_unit(path, 1, True, base, local, remote)]
    return conflict


def _has_conflicts(engine: SyncEngine, ours: str, theirs: str | None) -> bool:
    return theirs is not None and bool(_merge_tree(engine, ours, theirs)[1])


def scan(engine: SyncEngine, source: Source | None = None) -> ConflictSet:
    """The conflicts as of the last sync. Reads Git only: no network, no working tree change.

    Without `source`, GitHub's come first (a sync meets them first), then Overleaf's.
    """
    branch = _check_repo(engine)
    local, local_tree = _local_commit(engine)
    sides = {s: _ref(engine, _their_ref(s, branch)) for s in SOURCES}
    conflicting = [s for s in SOURCES if _has_conflicts(engine, local, sides[s])]
    chosen: Source = source or (conflicting[0] if conflicting else "overleaf")
    theirs = sides[chosen] or ""
    result = ConflictSet(
        source=chosen,
        token=hashlib.sha256(f"{chosen}:{local_tree}:{theirs}".encode()).hexdigest()[:20],
        branch=branch,
        theirs=theirs,
        local_commit=local,
        tree="",
        other_sources=[s for s in conflicting if s != chosen],
    )
    if chosen in conflicting:
        result.tree, stages = _merge_tree(engine, local, theirs)
        result.files = [_file_conflict(engine, p, stages[p]) for p in sorted(stages)]
    return result


# Choosing ---------------------------------------------------------------------------


def _edited(file: FileConflict, unit: Unit, text: str) -> bytes:
    text = text.replace("\r\n", "\n")
    if unit.whole:
        wanted = any(s is None or s.endswith(b"\n") for s in (unit.local, unit.remote))
    else:
        wanted = True  # shared text may follow: the edit must not run into it
    if text and wanted and not text.endswith("\n"):
        text += "\n"
    if file.crlf:
        text = text.replace("\n", "\r\n")
    return text.encode("utf-8")


def _chosen(file: FileConflict, unit: Unit, choice: Choice) -> bytes | None:
    """The content a choice stands for; None deletes the file."""
    if choice.take == "edit":
        if file.binary:
            raise ConflictError(f"{file.path} is binary: take one side.")
        if choice.text is None:
            raise ConflictError(f"{file.path}: an edit needs its text.")
        return _edited(file, unit, choice.text)
    if choice.take in ("local", "remote"):
        return unit.local if choice.take == "local" else unit.remote
    if unit.whole or unit.local is None or unit.remote is None:
        raise ConflictError(f"{file.path} is decided as a whole file: take one side.")
    first, second = unit.local, unit.remote
    if choice.take == "remote-local":
        first, second = second, first
    return first + second


def _strip_added_newline(file: FileConflict, choice: Choice, data: bytes) -> bytes:
    """merge-file ends a hunk with a newline the side it came from may not have had."""
    original = {
        "local": file.local,
        "remote": file.remote,
        "local-remote": file.remote,  # the side that now ends the file
        "remote-local": file.local,
        "edit": file.local,
    }[choice.take]
    if original and not original.endswith(b"\n"):
        return data.removesuffix(b"\n").removesuffix(b"\r")
    return data


def _parts(file: FileConflict, choices: Mapping[str, Choice]) -> list[tuple[bytes, bool]]:
    """The resolved text file in pieces: (content, whether a choice put it there)."""
    parts: list[tuple[bytes, bool]] = []
    for segment in file.segments:
        if isinstance(segment, bytes):
            parts.append((segment, False))
            continue
        data = _chosen(file, segment, choices[segment.id]) or b""
        if segment is file.segments[-1] and data:
            data = _strip_added_newline(file, choices[segment.id], data)
        parts.append((data, True))
    return parts


def build(file: FileConflict, choices: Mapping[str, Choice]) -> bytes | None:
    """The resolved file (None: deleted). Every unit must have a choice."""
    if file.kind == "renamed":
        return None
    if file.units[0].whole:
        return _chosen(file, file.units[0], choices[file.units[0].id])
    return b"".join(data for data, _ in _parts(file, choices))


def _text(data: bytes | None) -> str | None:
    return None if data is None else data.decode("utf-8", errors="replace").replace("\r\n", "\n")


def preview(found: ConflictSet, choices: Mapping[str, Choice]) -> list[dict[str, Any]]:
    """Each conflicted file as the choices so far would leave it."""
    result = []
    for file in found.files:
        open_ids = [u.id for u in file.units if u.id not in choices]
        entry: dict[str, Any] = {"path": file.path, "unresolved": open_ids, "deleted": False}
        entry.update(binary=file.binary, content=None, size=None, parts=[])
        if not open_ids:
            data = build(file, choices)
            entry.update(deleted=data is None, size=None if data is None else len(data))
            if not file.binary and data is not None:
                entry["content"] = _text(data)
                whole = file.units and file.units[0].whole
                pieces = [(data, True)] if whole else _parts(file, choices)
                entry["parts"] = [{"text": _text(d), "chosen": c} for d, c in pieces]
        result.append(entry)
    return result


def words(reference: str, side: str) -> list[tuple[str, bool]]:
    """`side` in pieces, each marked if it differs from `reference`."""
    return [(t.text, t.op == "ins") for t in _compute_word_tokens(reference, side) if t.op != "del"]


def unit_view(file: FileConflict, unit: Unit) -> dict[str, Any]:
    base, local, remote = (None, None, None)
    if not file.binary:
        base, local, remote = _text(unit.base), _text(unit.local), _text(unit.remote)
    view: dict[str, Any] = {"id": unit.id, "index": unit.index, "whole": unit.whole}
    view.update(base=base, local=local, remote=remote)
    view.update(local_deleted=unit.local is None, remote_deleted=unit.remote is None)
    view.update(local_size=len(unit.local or b""), remote_size=len(unit.remote or b""))
    # Highlight against the common ancestor; without one, the two sides against each other.
    for name, text, other in (("local", local, remote), ("remote", remote, local)):
        reference = base or other
        marked = words(reference, text) if text is not None and reference is not None else None
        view[f"{name}_words"] = marked
    return view


def describe(found: ConflictSet) -> dict[str, Any]:
    """The conflicts as JSON for the front ends."""
    files = []
    for file in found.files:
        segments = [
            {"type": "hunk", **unit_view(file, s)}
            if isinstance(s, Unit)
            else {"type": "context", "text": _text(s)}
            for s in file.segments
        ]
        files.append(
            {"path": file.path, "kind": file.kind, "binary": file.binary, "segments": segments}
        )
    return {
        "source": found.source,
        "label": LABELS[found.source],
        "token": found.token,
        "branch": found.branch,
        "other_sources": found.other_sources,
        "files": files,
    }


# The CLI's saved choices ------------------------------------------------------------


def load_draft(engine: SyncEngine, found: ConflictSet) -> dict[str, Choice]:
    """Choices saved earlier that still fit: a hunk whose sides changed gets a new id."""
    try:
        raw = json.loads((engine.repo_path / _DRAFT).read_text(encoding="utf-8"))
        saved = {key: Choice.model_validate(value) for key, value in raw.items()}
    except (OSError, ValueError, AttributeError):
        return {}
    return {key: saved[key] for key in found.unit_ids() if key in saved}


def save_draft(engine: SyncEngine, choices: Mapping[str, Choice]) -> None:
    path = engine.repo_path / _DRAFT
    if not choices:
        path.unlink(missing_ok=True)
        return
    engine._ensure_gitignore_leafgit()
    atomic_write_text(path, json.dumps({k: v.model_dump() for k, v in choices.items()}, indent=2))


# Applying ---------------------------------------------------------------------------


def _in_index(engine: SyncEngine, index: Path, path: str) -> bool:
    """Whether the index holds this file, or a folder of this name."""
    return bool(engine._git_with_index(index, ["--literal-pathspecs", "ls-files", "--", path]))


def _merge_commit(
    engine: SyncEngine, found: ConflictSet, resolved: dict[str, tuple[str, bytes | None]]
) -> str:
    """A merge of HEAD and the other side holding the chosen content; nothing is checked out."""
    local, _ = _local_commit(engine)  # HEAD itself, after the backup commit
    tree, stages = _merge_tree(engine, local, found.theirs)
    if set(stages) != set(resolved):
        raise ConflictMoved("The conflicts changed; list them again.")
    with tempfile.TemporaryDirectory(prefix="leafgit_idx_") as tmp:
        index = Path(tmp) / "index"
        engine._git_with_index(index, ["read-tree", tree])
        # Removals first, so a file can take the place of a folder.
        for name, (mode, data) in sorted(resolved.items(), key=lambda item: item[1][1] is not None):
            path = name.replace(_OURS, f"~{local}").replace(_THEIRS, f"~{found.theirs}")
            moved = path != name and _in_index(engine, index, path)
            path = path if moved else name
            if data is None or moved:
                engine._git_with_index(index, ["update-index", "--force-remove", "--", path])
            if data is None:
                continue
            if moved:  # its own name again, unless the folder in its way stays
                plain = name.removesuffix(_OURS).removesuffix(_THEIRS)
                path = name if _in_index(engine, index, plain) else plain
            oid = _git(engine, ["hash-object", "-w", "--stdin"], data).decode().strip()
            engine._git_with_index(
                index, ["update-index", "--add", "--cacheinfo", f"{mode},{oid},{path}"]
            )
        merged = engine._git_with_index(index, ["write-tree"])
    message = f"merge(leafgit): resolve conflicts with {LABELS[found.source]}"
    return engine.git._run(["commit-tree", merged, "-p", local, "-p", found.theirs, "-m", message])


def _refresh_remote(engine: SyncEngine, found: ConflictSet) -> None:
    """Read the other side again; refuse if it is not what the author chose from."""
    label = LABELS[found.source]
    moved = (
        f"{label} changed since the conflicts were listed. Nothing was merged: "
        "check them again and apply."
    )
    if found.source == "github":
        if engine.git.run_raw(["fetch", "origin", found.branch]).returncode != 0:
            raise ConflictError("Cannot reach GitHub to check it did not move; try again.")
        if _ref(engine, _their_ref("github", found.branch)) != found.theirs:
            raise ConflictMoved(moved)
        return
    tree = ["rev-parse", f"{OVERLEAF_BRANCH}^{{tree}}"]
    before = engine.git._run(tree)
    engine._pull_snapshot()
    if engine.git._run(tree) != before:
        raise ConflictMoved(moved)
    found.theirs = engine.git._run(["rev-parse", OVERLEAF_BRANCH])


def _push_only(engine: SyncEngine, branch: str, push_github: bool) -> SyncReport:
    """A paper without Overleaf has nothing else to sync once the merge is made."""
    if push_github:
        engine.git.push(branch=branch)
    return SyncReport(
        status="synced",
        project=engine.project_name,
        message="Merged and pushed to GitHub." if push_github else "Merged here.",
    )


def apply(
    engine: SyncEngine,
    token: str,
    choices: Mapping[str, Choice],
    source: Source,
    push_github: bool = True,
) -> dict[str, Any]:
    """Merge with the chosen content, then run the normal verified sync.

    `token` is the one `scan` gave: if either side moved since, nothing is merged.
    """
    with engine._lock():
        found = scan(engine, source)
        if found.token != token:
            raise ConflictMoved(
                f"The paper or {LABELS[source]} changed since the conflicts were listed. "
                "Nothing was merged: check them again and apply."
            )
        if not found.files:
            raise ConflictError("There is no conflict to resolve.")
        left = [key for key in found.unit_ids() if key not in choices]
        if left:
            raise ConflictError(f"{len(left)} conflict(s) still have no choice.")
        resolved: dict[str, tuple[str, bytes | None]] = {}
        for file in found.files:  # every choice is checked before anything changes
            take = choices[file.units[0].id].take if file.units else "local"
            mode = file.remote_mode if take == "remote" else file.local_mode
            resolved[file.path] = (mode, build(file, choices))

        engine._ensure_gitignore_leafgit()
        engine.git.auto_backup("pre-resolve")
        _refresh_remote(engine, found)
        commit = _merge_commit(engine, found, resolved)
        engine.git._run(["merge", "--ff-only", "--no-overwrite-ignore", "--no-edit", commit])

        # Send every resolved path again, even one that matches what was sent last time.
        state = engine.load_sync_state()
        if state.file_hashes.keys() & resolved.keys():
            engine.save_sync_state(
                {k: v for k, v in state.file_hashes.items() if k not in resolved}
            )
        save_draft(engine, {})

        # A paper may have Overleaf and no GitHub: there is nothing to push to then.
        push_github = (
            push_github and engine.git.run_raw(["remote", "get-url", "origin"]).returncode == 0
        )
        report: SyncReport | None = None
        error = ""
        try:
            if engine.overleaf_id in ("", "none", "local_only"):  # GitHub only
                report = _push_only(engine, found.branch, push_github)
            else:
                report = engine._sync_rounds(push_github)
        except (OverleafError, GitError) as exc:
            error = str(exc)  # the resolution is committed; only the sync is left to do
    result = {
        "commit": commit[:7],
        "files": sorted(resolved),
        "report": report.model_dump() if report else None,
        "error": error,
    }
    engine.bus.publish_sync(
        SyncEvent(
            event_type="conflicts_resolved",
            project=engine.project_name,
            message=f"Resolved {len(resolved)} conflicted file(s) with {LABELS[source]}",
            payload={"commit": result["commit"], "files": result["files"]},
        )
    )
    return result
