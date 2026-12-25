"""Worktree Merge Center & `main` -> Worktree sync with 3-way AI LaTeX conflict resolution."""

from __future__ import annotations

import contextlib
import difflib
import hashlib
import json
import os
import re
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from leafgit.agent_runner import run_agent
from leafgit.compiler import LatexCompiler
from leafgit.fsutil import atomic_write_bytes, atomic_write_text, save_source, writing
from leafgit.git_ops import PLAIN_NAMES, GitError, GitManager, english, has_conflict_marks
from leafgit.worktree_manager import (
    WorktreeError,
    resolve_workspace_path,
    worktree_diff_stats,
)
from leafgit.worktree_registry import WorktreeRegistry

_MARKER_RE = re.compile(r"^(<{7}|={7}|>{7})", re.MULTILINE)


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        # --no-optional-locks: the status and diff the page polls must not hold index.lock
        # while Update from main or a merge runs in the same worktree.
        ["git", "--no-optional-locks", *PLAIN_NAMES, *args],
        cwd=str(cwd),
        text=True,
        errors="replace",
        capture_output=True,
        env=english(),
        check=False,
    )
    if check and proc.returncode != 0:
        raise WorktreeError((proc.stderr or proc.stdout).strip() or f"git {' '.join(args)} failed")
    return proc


def _identity_args(cwd: Path) -> list[str]:
    """Supply fallback Git author identity only when the user has not configured one."""
    args: list[str] = []
    if not _git(cwd, "config", "user.name", check=False).stdout.strip():
        args.extend(["-c", "user.name=LeafGit"])
    if not _git(cwd, "config", "user.email", check=False).stdout.strip():
        args.extend(["-c", "user.email=leafgit@local"])
    return args


def _main_branch(repo_path: Path) -> str:
    return _git(repo_path, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip() or "main"


def _untracked_file_diff(wt_path: Path, rel: str) -> tuple[int, str]:
    target = wt_path / rel
    try:
        if not target.is_file() or target.stat().st_size > 512_000:
            return 0, ""
        raw = target.read_bytes()
    except OSError:
        return 0, ""
    if b"\0" in raw:
        return 0, ""
    lines = raw.decode("utf-8", errors="replace").splitlines()
    header = f"diff --git a/{rel} b/{rel}\nnew file mode 100644\n--- /dev/null\n+++ b/{rel}\n"
    if not lines:
        return 0, header
    body = "\n".join(f"+{ln}" for ln in lines) + "\n"
    return len(lines), f"{header}@@ -0,0 +1,{len(lines)} @@\n{body}"


def _changed_in(wt_path: Path, base_ref: str, folder: str = ".") -> list[str]:
    """Every path of the worktree that differs from `base_ref`, uncommitted and untracked too."""
    where = ("--", folder)
    changed = _git_bytes(wt_path, "diff", "--name-only", "--no-renames", "-z", base_ref, *where)
    new = _git_bytes(wt_path, "ls-files", "--others", "--exclude-standard", "-z", *where)
    return sorted({*_nul_names(changed), *_nul_names(new)})


def _merge_base(wt_path: Path, main_br: str) -> str:
    return _git(wt_path, "merge-base", main_br, "HEAD", check=False).stdout.strip() or main_br


def _left_of_file(
    root: Path, wt_path: Path, base_ref: str, pending: dict[str, str | None], rel: str
) -> bytes | None | bool:
    """What a merge would still change in main's file `rel`, from the files as they are now.

    False: nothing, main's file holds the worktree's change already. True: all of it, or it
    needs the author. Bytes: main holds a part, and this is its text with the rest. Reads only.
    """
    sides: list[bytes | None] = []
    for folder in (root, wt_path):
        target = folder / rel
        if os.path.lexists(target) and (target.is_symlink() or not target.is_file()):
            return True
        sides.append(target.read_bytes() if target.is_file() else None)
    ours, theirs = sides
    if ours == theirs:
        return ours is not None and len({os.access(d / rel, os.X_OK) for d in (root, wt_path)}) > 1
    head = _blob_at(root, "HEAD", rel)
    landed = rel in pending and ours != (head[1] if head else None)
    found = _blob_at(root, base_ref, rel)
    base = found[1] if found else None
    if landed:
        # A merge wrote this file and nobody committed it: main may have gone on from there.
        # What the merge brought holds main's own commits too, so the worktree's side needs them.
        if head and theirs is not None and _is_text(head[1], base, theirs):
            segs = conflict_segments(head[1], base or b"", theirs)
            if _has_conflict(segs):
                return True
            theirs = b"".join(seg["text"] for seg in segs)
        base = _pending_blob(root, pending[rel], None)
    if theirs == base:
        return False
    if ours is None or theirs is None or not _is_text(ours, base, theirs):
        return True
    if ours == base:
        return theirs if landed else True
    segs = conflict_segments(ours, base or b"", theirs)
    if _has_conflict(segs):
        return True
    merged = b"".join(seg["text"] for seg in segs)
    return merged if merged != ours else False


def merge_state(repo_path: Path, rel_path: str, branch: str) -> str:
    """`none` (the worktree changed nothing), `in_main` (main's files hold all of it, committed
    or not) or `left` (there is something to merge)."""
    root = repo_path.resolve()
    wt_path = root / rel_path
    if not wt_path.is_dir():
        return "none"
    try:
        base_ref = _merge_base(wt_path, _main_branch(root))
        changed = _changed_in(wt_path, base_ref)
        waiting = _pending_blobs(root, branch)
        for rel in changed:
            if _left_of_file(root, wt_path, base_ref, waiting, rel) is not False:
                return "left"
    except (WorktreeError, OSError):  # it cannot be told: never claim that it is merged
        return "left"
    return "in_main" if changed else "none"


def unmerged_files(repo_path: Path, rel_path: str, branch: str, folder: str) -> list[str]:
    """The files under `folder` that the worktree added or changed and main does not hold yet."""
    root = repo_path.resolve()
    wt_path = root / rel_path
    base_ref = _merge_base(wt_path, _main_branch(root))
    waiting = _pending_blobs(root, branch)
    return [
        rel
        for rel in _changed_in(wt_path, base_ref, folder)
        if (wt_path / rel).is_file()
        and _left_of_file(root, wt_path, base_ref, waiting, rel) is not False
    ]


def _mark_what_is_left(
    root: Path, wt_path: Path, base_ref: str, branch: str, files: list[dict[str, Any]]
) -> None:
    """Set `in_main` on each file of a diff; one that main holds in part shows only the rest."""
    pending = _pending_blobs(root, branch)
    for info in files:
        left = _left_of_file(root, wt_path, base_ref, pending, info["path"])
        info["in_main"] = left is False
        if isinstance(left, bytes):
            ours = (root / info["path"]).read_bytes().decode("utf-8", "replace").splitlines()
            rest = left.decode("utf-8", "replace").splitlines()
            lines = list(difflib.unified_diff(ours, rest, "main", "merged", lineterm=""))
            info["patch"] = "\n".join(lines) + "\n"
            info["added"] = sum(ln.startswith("+") for ln in lines[2:])
            info["deleted"] = sum(ln.startswith("-") for ln in lines[2:])


def worktree_diff(repo_path: Path, worktree_id: str) -> dict[str, Any]:
    """Return per-file stats, statuses, patches, and unified diff of a worktree against `main`.

    `in_main` marks what main's files hold already; the totals count what is left to merge."""
    root = repo_path.resolve()
    wt_path, is_main, rec = resolve_workspace_path(root, worktree_id)
    if is_main or rec is None:
        raise WorktreeError("Diff requires a worktree ID, not 'main'.")
    main_br = _main_branch(root)
    base_ref = _merge_base(wt_path, main_br)
    listed = _git_bytes(wt_path, "diff", "--name-status", "--no-renames", "-z", base_ref)
    names = _nul_names(listed)
    statuses = {rel: st[:1] for st, rel in zip(names[::2], names[1::2], strict=True)}
    files: list[dict[str, Any]] = []
    seen: set[str] = set()
    numstat = _git_bytes(wt_path, "diff", "--numstat", "--no-renames", "-z", base_ref)
    for line in _nul_names(numstat):
        parts = line.split("\t", 2)
        rel = parts[2]
        seen.add(rel)
        file_patch = _git(wt_path, "diff", "--no-renames", base_ref, "--", rel, check=False).stdout
        files.append(
            {
                "path": rel,
                "status": statuses.get(rel, "M"),
                "untracked": False,
                "added": int(parts[0]) if parts[0].isdigit() else 0,
                "deleted": int(parts[1]) if parts[1].isdigit() else 0,
                "patch": file_patch,
            }
        )
    patch_chunks: list[str] = []
    base_patch = _git(wt_path, "diff", "--no-renames", base_ref, check=False).stdout
    if base_patch:
        patch_chunks.append(base_patch)
    untracked = _git_bytes(wt_path, "ls-files", "--others", "--exclude-standard", "-z")
    for rel in sorted(set(_nul_names(untracked)) - seen):
        line_cnt, u_patch = _untracked_file_diff(wt_path, rel)
        files.append(
            {
                "path": rel,
                "status": "A",
                "untracked": True,
                "added": line_cnt,
                "deleted": 0,
                "patch": u_patch,
            }
        )
        if u_patch:
            patch_chunks.append(u_patch)
    wt_stats = worktree_diff_stats(wt_path, base_ref=main_br)
    _mark_what_is_left(root, wt_path, base_ref, rec.branch, files)
    left = [f for f in files if not f["in_main"]]
    dirty_main = set(main_dirty_paths(root))
    return {
        "worktree_id": rec.worktree_id,
        "branch": rec.branch,
        "base": main_br,
        "files": files,
        "merge_state": "left" if left else "in_main" if files else "none",
        "main_uncommitted": [f["path"] for f in files if f["in_main"] and f["path"] in dirty_main],
        "added": sum(f["added"] for f in left),
        "deleted": sum(f["deleted"] for f in left),
        "dirty": wt_stats["dirty"],
        "dirty_files": wt_stats["dirty_files"],
        "merging": _is_merging(wt_path),
        "conflicts": _unmerged_paths(wt_path),
        "diff": "\n".join(patch_chunks),
    }


def _stage(wt_path: Path, n: int, rel: str) -> bytes | None:
    proc = subprocess.run(
        ["git", "show", f":{n}:{rel}"], cwd=str(wt_path), capture_output=True, check=False
    )
    return proc.stdout if proc.returncode == 0 else None


def _is_merging(wt_path: Path) -> bool:
    return _git(wt_path, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode == 0


def _unmerged_paths(wt_path: Path) -> list[str]:
    listed = _git(wt_path, "diff", "--name-only", "--diff-filter=U", "-z", check=False).stdout
    return [rel for rel in listed.split("\0") if rel]


_MARK_LINE_RE = re.compile(rb"^([<|>])\1{6}(?: [^\r\n]*)?(?=\r?$)", re.MULTILINE)


def _left_by_git(wt_path: Path, rel: str) -> bytes | None:
    """A conflicted text file as the merge wrote it, before anybody edited it; None: unknown."""
    git_dir = _git(wt_path, "rev-parse", "--absolute-git-dir").stdout.strip()
    with tempfile.TemporaryDirectory(prefix="lgit-conflict-") as tmp:
        index, tree = Path(tmp) / "index", Path(tmp) / "tree"
        tree.mkdir()
        index.write_bytes((Path(git_dir) / "index").read_bytes())
        env = {**os.environ, "GIT_INDEX_FILE": str(index)}
        where = (f"--git-dir={git_dir}", f"--work-tree={tree}", "--literal-pathspecs")
        try:
            _git_bytes(tree, *where, "checkout", "--merge", "--", rel, env=env)
            return (tree / rel).read_bytes()
        except (WorktreeError, OSError):  # one side deleted it: there are no marks to look for
            return None


def _with_edits_since(wt_path: Path, rel: str, settled: bytes) -> bytes:
    """`settled` with what was changed in the file, beside its conflicts, since the merge."""
    target = wt_path / rel
    if target.is_symlink() or not target.is_file():
        return settled
    left, disk = _left_by_git(wt_path, rel), target.read_bytes()
    if left is None or not _is_text(left, disk, settled):
        return settled
    left, disk = (_MARK_LINE_RE.sub(rb"\1" * 7, data) for data in (left, disk))
    if disk in (left, settled):
        return settled
    segs = conflict_segments(disk, left, settled)
    if _has_conflict(segs):
        raise WorktreeError(
            f"{rel} was edited at a conflict since Update from main. "
            "Settle its marks in the editor and commit, or abort the update."
        )
    return b"".join(seg["text"] for seg in segs)


def _unmerged_conflicts(wt_path: Path) -> list[dict[str, Any]]:
    """Files left conflicted by Update from main; ours = the worktree, theirs = main.

    `regions` lists each conflict inside a text file so it can be settled on its own; it is
    empty when one side deleted the file or it is binary (then only a whole side can win).
    """
    items: list[dict[str, Any]] = []
    for rel in _unmerged_paths(wt_path):
        base, ours, theirs = (_stage(wt_path, n, rel) for n in (1, 2, 3))
        regions: list[dict[str, Any]] = []
        if ours is not None and theirs is not None and _is_text(base, ours, theirs):
            regions = regions_view(conflict_segments(ours, base or b"", theirs))
        items.append(
            {
                "path": rel,
                "base": (base or b"").decode("utf-8", "replace"),
                "ours": (ours or b"").decode("utf-8", "replace"),
                "theirs": (theirs or b"").decode("utf-8", "replace"),
                "ours_deleted": ours is None,
                "theirs_deleted": theirs is None,
                "regions": regions,
            }
        )
    return items


def list_conflicts(repo_path: Path, worktree_id: str) -> dict[str, Any]:
    """The conflicts an unfinished Update from main left in a worktree."""
    root = repo_path.resolve()
    wt_path, is_main, rec = resolve_workspace_path(root, worktree_id)
    if is_main or rec is None:
        raise WorktreeError("Listing conflicts requires a worktree ID.")
    return {
        "worktree_id": rec.worktree_id,
        "merging": _is_merging(wt_path),
        "ours_label": rec.name,
        "theirs_label": _main_branch(root),
        "conflicts": _unmerged_conflicts(wt_path),
    }


def resolve_conflict_regions(
    repo_path: Path,
    worktree_id: str,
    choices: dict[str, Any],
    *,
    commit: bool = True,
) -> dict[str, Any]:
    """Settle Update-from-main conflicts one region at a time, then commit the sync.

    `choices` maps each conflicted path to a list with one choice per region (see
    `resolve_segments`; ours is the worktree, theirs is main), or to `{"take": "ours" |
    "theirs"}` for the whole file, which is the only way when a side deleted it.
    """
    root = repo_path.resolve()
    wt_path, is_main, rec = resolve_workspace_path(root, worktree_id)
    if is_main or rec is None:
        raise WorktreeError("Resolving conflicts requires a worktree ID.")
    pending = {c["path"] for c in _unmerged_conflicts(wt_path)}
    unknown = sorted(set(choices) - pending)
    if unknown:
        raise WorktreeError(f"{unknown[0]} has no conflict to resolve.")
    contents: dict[str, bytes] = {}
    removed: list[str] = []
    for rel, pick in sorted(choices.items()):
        base, ours, theirs = (_stage(wt_path, n, rel) for n in (1, 2, 3))
        if isinstance(pick, dict) and pick.get("take") in ("ours", "theirs"):
            data = ours if pick["take"] == "ours" else theirs
        elif ours is None or theirs is None or not _is_text(base, ours, theirs):
            raise WorktreeError(f"{rel}: pick a whole side (take ours or theirs).")
        else:
            data = resolve_segments(conflict_segments(ours, base or b"", theirs), pick, rel)
        if data is None:
            removed.append(rel)
        else:
            contents[rel] = _with_edits_since(wt_path, rel, data)
    for rel in removed:
        _git(wt_path, "--literal-pathspecs", "rm", "-q", "--", rel)
    for rel, data in contents.items():
        # `rel` is one of the paths git itself reported as conflicted.
        target = wt_path / rel
        atomic_write_bytes(target, data)
        _git(wt_path, "--literal-pathspecs", "add", "--", rel)
    left = sorted(pending - set(choices))
    committed = False
    if commit and not left:
        _git(wt_path, *_identity_args(wt_path), "commit", "--no-edit")
        committed = True
    return {
        "resolved": sorted(choices),
        "removed": removed,
        "remaining": left,
        "committed": committed,
    }


def sync_from_main(repo_path: Path, worktree_id: str) -> dict[str, Any]:
    """Run `git merge main --no-commit` inside the worktree; return conflicts if any."""
    root = repo_path.resolve()
    wt_path, is_main, rec = resolve_workspace_path(root, worktree_id)
    if is_main or rec is None:
        raise WorktreeError("Sync from main requires a worktree ID.")
    main_br = _main_branch(root)
    # git merge wants an identity even with --no-commit; use the fallback like the commit does.
    ident = _identity_args(wt_path)
    proc = _git(wt_path, *ident, "merge", main_br, "--no-commit", "--no-ff", check=False)
    if proc.returncode == 0:
        if "Already up to date" in proc.stdout:
            return {"status": "up_to_date", "conflicts": []}
        _git(wt_path, *_identity_args(wt_path), "commit", "-m", f"Sync {rec.name} from {main_br}")
        return {"status": "synced", "conflicts": []}
    conflicts = _unmerged_conflicts(wt_path)
    if not conflicts:
        raise WorktreeError((proc.stderr or proc.stdout).strip() or "Merge from main failed.")
    return {"status": "conflicts", "conflicts": conflicts}


def _merge_prompt(conflict: dict[str, str]) -> str:
    return (
        "Resolve this 3-way LaTeX merge conflict semantically, keeping every valid edit from "
        "both sides and leaving NO git conflict markers.\n"
        "Return ONLY the merged file wrapped in <merged>...</merged>.\n\n"
        f"<file>{conflict['path']}</file>\n"
        f"<base>\n{conflict['base']}\n</base>\n"
        f"<ours>\n{conflict['ours']}\n</ours>\n"
        f"<theirs>\n{conflict['theirs']}\n</theirs>\n"
    )


def ai_resolve_conflicts(
    repo_path: Path,
    worktree_id: str,
    *,
    provider: str = "claude",
    model: str | None = None,
) -> dict[str, Any]:
    """Ask an AI agent to propose semantic 3-way LaTeX conflict resolutions for user review."""
    root = repo_path.resolve()
    wt_path, is_main, _rec = resolve_workspace_path(root, worktree_id)
    if is_main:
        raise WorktreeError("Conflict resolution requires a worktree ID.")
    conflicts = _unmerged_conflicts(wt_path)
    if not conflicts:
        return {"proposals": []}
    proposals: list[dict[str, str]] = []
    for conflict in conflicts:
        reply = run_agent(provider, _merge_prompt(conflict), wt_path, model=model, mode="text")
        found = re.search(r"<merged>\n?(.*?)\n?</merged>", reply, re.DOTALL)
        resolved = found.group(1) if found else reply.strip()
        if _MARKER_RE.search(resolved):
            raise WorktreeError(
                f"AI resolution for {conflict['path']} still contains conflict markers."
            )
        if found is None:
            raise WorktreeError(
                f"The AI did not return a merged file for {conflict['path']}. "
                "Try again or pick another model."
            )
        diff = "".join(
            difflib.unified_diff(
                conflict["ours"].splitlines(keepends=True),
                resolved.splitlines(keepends=True),
                fromfile=f"ours/{conflict['path']}",
                tofile=f"resolved/{conflict['path']}",
            )
        )
        proposals.append({"path": conflict["path"], "content": resolved, "diff": diff})
    return {"proposals": proposals}


def apply_conflict_resolutions(
    repo_path: Path,
    worktree_id: str,
    resolutions: dict[str, str],
    *,
    commit: bool = True,
) -> dict[str, Any]:
    """Write user-approved conflict resolutions into the worktree and commit the sync."""
    root = repo_path.resolve()
    wt_path, is_main, rec = resolve_workspace_path(root, worktree_id)
    if is_main or rec is None:
        raise WorktreeError("Applying resolutions requires a worktree ID.")
    in_conflict = set(_unmerged_paths(wt_path))
    for rel, content in resolutions.items():
        if _MARKER_RE.search(content):
            raise WorktreeError(f"Resolution for {rel} still contains conflict markers.")
        if not (wt_path / rel).resolve().is_relative_to(wt_path):
            raise WorktreeError(f"Invalid path outside worktree: {rel}")
        if rel not in in_conflict:  # settled meanwhile, or made for another worktree
            raise WorktreeError(f"{rel} has no conflict to resolve.")
    for rel, content in resolutions.items():
        target = (wt_path / rel).resolve()
        disk = target.read_bytes() if target.is_file() else b""
        if b"\r\n" in disk and b"\n" not in disk.replace(b"\r\n", b""):
            content = re.sub(r"\r?\n", "\r\n", content)
        settled = content.encode()
        if (merged := _with_edits_since(wt_path, rel, settled)) == settled:
            save_source(target, content)
        else:
            atomic_write_bytes(target, merged)
        _git(wt_path, "--literal-pathspecs", "add", "--", rel)
    if commit:
        _git(
            wt_path,
            *_identity_args(wt_path),
            "commit",
            "-m",
            f"Resolve sync conflicts in {rec.name}",
        )
    return {"applied": sorted(resolutions), "committed": commit}


def commit_worktree(repo_path: Path, worktree_id: str, message: str) -> dict[str, Any]:
    """Stage and commit all working-tree edits inside the given worktree."""
    root = repo_path.resolve()
    wt_path, is_main, rec = resolve_workspace_path(root, worktree_id)
    if is_main or rec is None:
        raise WorktreeError("Committing requires a worktree ID, not 'main'.")
    clean_msg = message.strip()
    if not clean_msg:
        raise WorktreeError("Commit message cannot be empty.")
    unmerged = _git(wt_path, "diff", "--name-only", "-z", "--diff-filter=U").stdout.split("\0")
    left = [rel for rel in unmerged if rel and has_conflict_marks(wt_path / rel)]
    if left:
        raise WorktreeError(f"Still with conflict markers: {', '.join(left)}. Settle them first.")
    _git(wt_path, "add", "-A")
    staged = _git(wt_path, "diff", "--cached", "--quiet", check=False)
    if staged.returncode == 0:
        return {
            "committed": False,
            "worktree_id": rec.worktree_id,
            "branch": rec.branch,
            "commit": None,
        }
    _git(wt_path, *_identity_args(wt_path), "commit", "-m", clean_msg)
    sha = _git(wt_path, "rev-parse", "--short", "HEAD").stdout.strip()
    return {
        "committed": True,
        "worktree_id": rec.worktree_id,
        "branch": rec.branch,
        "commit": sha,
    }


def abort_worktree_merge(repo_path: Path, worktree_id: str) -> dict[str, Any]:
    """Abort an in-progress merge inside the given worktree."""
    root = repo_path.resolve()
    wt_path, is_main, rec = resolve_workspace_path(root, worktree_id)
    if is_main or rec is None:
        raise WorktreeError("Aborting a merge requires a worktree ID, not 'main'.")
    in_progress = _git(wt_path, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False)
    if in_progress.returncode != 0:
        return {"aborted": False, "worktree_id": rec.worktree_id}
    try:
        GitManager(wt_path).abort_merge()
    except GitError as exc:
        raise WorktreeError(str(exc)) from exc
    return {"aborted": True, "worktree_id": rec.worktree_id}


def _format_dirty_preview(paths: list[str]) -> str:
    shown = ", ".join(paths[:5])
    return f"{shown} (+{len(paths) - 5} more)" if len(paths) > 5 else shown


class CommittedConflict(WorktreeError):
    """The committed sides of a merge conflict with each other (not main's uncommitted work)."""


def _nul_names(raw: bytes) -> list[str]:
    return [n.decode("utf-8", "surrogateescape") for n in raw.split(b"\0") if n]


def main_dirty_paths(root: Path) -> list[str]:
    """Every uncommitted path of the main checkout: edits, staged changes, untracked files."""
    raw = _git_bytes(
        root, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames"
    )
    return sorted({n[3:] for n in _nul_names(raw)})


def _git_path(root: Path, name: str) -> Path:
    # git prints a path relative to `root`, or an absolute one (a linked worktree)
    return root / _git(root, "rev-parse", "--git-path", name).stdout.strip()


def _refuse_unsafe_state(root: Path) -> None:
    for name in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply"):
        if _git_path(root, name).exists():
            raise WorktreeError(
                "Main is in the middle of a merge, rebase or cherry-pick; "
                "finish or abort it first, then merge the worktree."
            )
    if _git_bytes(root, "ls-files", "-u", "-z"):
        raise WorktreeError("Main has unmerged files; settle them first, then merge the worktree.")


def _blob_at(root: Path, rev: str, rel: str) -> tuple[str, bytes] | None:
    entry = _tree_entry(root, rev, rel)
    if entry is None:
        return None
    if entry[0] == _SUBMODULE:
        raise WorktreeError(f"{rel} is a submodule; merge it by hand.")
    return entry[1], _git_bytes(root, "cat-file", "blob", entry[1])


def _is_filtered(root: Path, rel: str) -> bool:
    out = _git_bytes(root, "check-attr", "-z", "filter", "--", rel).split(b"\0")
    return out[2] not in (b"unspecified", b"unset")


def _fingerprint(ours_sha: str | None, theirs_sha: str | None) -> str:
    return hashlib.sha256(f"{ours_sha or '-'}\0{theirs_sha or '-'}".encode()).hexdigest()[:24]


Outcome = tuple[str, bytes | None]


def _shown_lines(data: bytes | None) -> list[str] | None:
    """The lines of a side for the page; None when that side does not exist."""
    return None if data is None else [_show(x) for x in _lines(data)]


def _written(result: bytes, ours: bytes | None) -> Outcome:
    return ("ours", None) if result == ours else ("write", result)


def _decide(root: Path, rel: str, v: dict[str, Any], fp: str, res: Any) -> Outcome | dict[str, Any]:
    """Outcome for one path edited in main and changed by the merge, or the conflict to settle.

    ("ours", None) keeps the file on disk, ("theirs", None) takes the incoming version and
    ("write", data) writes `data`; a dict is a conflict that needs the author's choice.
    """
    ours, base, theirs = v["ours"], v["base"], v["theirs"]
    if ours == theirs:
        return ("ours", None)
    if ours == base:
        return ("theirs", None)
    settled = isinstance(res, dict) and res.get("fingerprint") == fp
    if settled and res.get("take") in ("ours", "theirs"):
        return (res["take"], None)
    shown = _is_text(ours, base, theirs)
    mergeable = shown and None not in (ours, theirs) and not _is_filtered(root, rel)
    regions: list[dict[str, Any]] = []
    if mergeable:
        segs = conflict_segments(ours or b"", base or b"", theirs or b"")
        if not _has_conflict(segs):
            return _written(b"".join(seg["text"] for seg in segs), ours)
        if settled and "regions" in res:
            return _written(resolve_segments(segs, res["regions"], rel), ours)
        regions = regions_view(segs)
    return {
        "path": rel,
        "fingerprint": fp,
        "regions": regions,
        "whole_file": not mergeable,
        "local_deleted": ours is None,
        "incoming_deleted": theirs is None,
        "binary": not shown,
        "ours_lines": _shown_lines(ours) if shown and not mergeable else None,
        "theirs_lines": _shown_lines(theirs) if shown and not mergeable else None,
    }


def _changed_local(
    root: Path, old: str, new: str, also: set[str] | None = None
) -> tuple[list[str], list[str]]:
    """(paths the merge changes, those of them main has uncommitted work on).

    These are the paths that differ between old and new, and those of `also` (what an earlier
    merge of the branch wrote and did not commit, which `new` brings in otherwise) that main's
    files still hold differently from `old`.
    """
    moved = set(_nul_names(_git_bytes(root, "diff", "--name-only", "--no-renames", "-z", old, new)))
    wanted = moved | (also or set())
    local = set()
    for extra in ((), ("--cached",)):
        raw = _git_bytes(root, "diff", *extra, "--name-only", "--no-renames", "-z", old)
        local |= set(_nul_names(raw)) & wanted
    in_old = set(_nul_names(_git_bytes(root, "ls-tree", "-r", "--name-only", "-z", old)))
    local |= {n for n in wanted - in_old if os.path.lexists(root / n)}
    return sorted(moved | (wanted & local)), sorted(local)


def _refuse_in_the_way(root: Path, new: str, changed: list[str], local: list[str]) -> None:
    for rel in local:
        target = root / rel
        if os.path.lexists(target) and (target.is_symlink() or not target.is_file()):
            raise WorktreeError(f"{rel} is a folder or a link in main; move it away, then merge.")
    in_new = set(_nul_names(_git_bytes(root, "ls-tree", "-r", "--name-only", "-z", new)))
    for rel in sorted(set(changed) & in_new):
        for parent in Path(rel).parents:
            name = str(parent)
            if name == "." or not (root / parent).is_file():
                continue
            if name not in changed or name in local:
                raise WorktreeError(
                    f"{rel} needs a folder where main has the file {name}; move it away, "
                    "then merge."
                )


def _plan_landing(
    root: Path,
    old: str,
    new: str,
    resolutions: dict[str, Any] | None,
    pending: dict[str, str | None] | None = None,
) -> dict[str, Any]:
    """Work out how to write the merge `new` into main's files (at `old`) and keep its work.

    Writes no file of main. Raises when main is in a state the move would damage. `local` are
    the changed paths main has uncommitted work on; `conflicts` those the author must settle.
    `pending` maps what an earlier merge of the same branch wrote and nobody committed yet to
    the blob it brought (None: it deleted the file): that is the base of the 3-way merge, so
    the branch's newer work lands on top of what main took then.
    """
    _refuse_unsafe_state(root)
    pending = pending or {}
    also = {rel for rel, sha in pending.items() if _entry_sha(root, new, rel) != sha}
    changed, local = _changed_local(root, old, new, also)
    _refuse_in_the_way(root, new, changed, local)
    versions: dict[str, dict[str, Any]] = {}
    actions: dict[str, Outcome] = {}
    conflicts: list[dict[str, Any]] = []
    for rel in local:
        target = root / rel
        disk = target.read_bytes() if os.path.lexists(target) else None
        ours_sha = ours = None
        if disk is not None:
            put = ("hash-object", "-w", f"--path={rel}", "--stdin")
            ours_sha = _git_bytes(root, *put, data=disk).decode().strip()
            ours = _git_bytes(root, "cat-file", "blob", ours_sha)
        base, theirs = _blob_at(root, old, rel), _blob_at(root, new, rel)
        base_data = base[1] if base else None
        if rel in pending:
            base_data = _pending_blob(root, pending[rel], base_data)
        v = {
            "disk": disk,
            "mode": target.stat().st_mode & 0o777 if disk is not None else None,
            "ours": ours,
            "base": base_data,
            "theirs": theirs[1] if theirs else None,
        }
        versions[rel] = v
        out = _decide(
            root,
            rel,
            v,
            _fingerprint(ours_sha, theirs[0] if theirs else None),
            (resolutions or {}).get(rel),
        )
        if isinstance(out, dict):
            conflicts.append(out)
        else:
            actions[rel] = out
    return {
        "changed": changed,
        "local": local,
        "versions": versions,
        "actions": actions,
        "conflicts": conflicts,
    }


def _reset_path(root: Path, rev: str, rel: str) -> None:
    """Put one path back to `rev` in the index and on disk."""
    if _tree_entry(root, rev, rel) is not None:
        _git_bytes(root, "--literal-pathspecs", "checkout", rev, "--", rel)
        return
    _git_bytes(root, "--literal-pathspecs", "rm", "--cached", "-q", "--ignore-unmatch", "--", rel)
    with contextlib.suppress(FileNotFoundError):
        os.remove(root / rel)


def _read_tree(root: Path, old: str, new: str) -> None:
    _git_bytes(root, "read-tree", "-m", "-u", old, new)


def _write_file(root: Path, rel: str, data: bytes, mode: int) -> None:
    atomic_write_bytes(root / rel, data, mode=mode)


def _working_form(root: Path, rel: str, clean: bytes) -> bytes:
    put = ("hash-object", "-w", f"--path={rel}", "--stdin")
    sha = _git_bytes(root, *put, data=clean).decode().strip()
    return _git_bytes(root, "cat-file", "--filters", f"--path={rel}", sha)


def _apply_outcome(root: Path, rel: str, v: dict[str, Any], out: Outcome) -> None:
    action, data = out
    if action == "theirs":
        return  # the move already put the incoming version there
    if action == "write":
        assert data is not None
        _write_file(root, rel, _working_form(root, rel, data), v["mode"])
    elif v["disk"] is None:
        with contextlib.suppress(FileNotFoundError):
            os.remove(root / rel)
    else:
        _write_file(root, rel, v["disk"], v["mode"])


def _unstage(root: Path, rev: str, paths: list[str]) -> None:
    """Put the index entries of `paths` back to `rev`: the merge stays in the files only."""
    names = b"".join(p.encode("utf-8", "surrogateescape") + b"\0" for p in paths)
    spec = ("--pathspec-from-file=-", "--pathspec-file-nul")
    _git_bytes(root, "--literal-pathspecs", "reset", "-q", *spec, rev, data=names)


def _undo_landing(root: Path, old: str, stage: int, plan: dict[str, Any]) -> None:
    """Best effort: put the paths the merge changed back to `old`, then the local files."""
    if stage >= 2:
        for rel in plan["changed"]:
            with contextlib.suppress(WorktreeError, OSError):
                _reset_path(root, old, rel)
    for rel, v in plan["versions"].items():
        with contextlib.suppress(WorktreeError, OSError):
            _apply_outcome(root, rel, v, ("ours", None))


def _land(
    root: Path,
    old: str,
    new: str,
    local_resolutions: dict[str, Any] | None = None,
    pending: dict[str, str | None] | None = None,
) -> dict[str, Any]:
    """Write the merge `new` into the files of main, whose commit `old` stays where it is.

    Nothing is committed: HEAD and the branch stay at `old`, and the paths the merge changes
    become uncommitted changes (a new file is untracked) for the author to commit
    (`pending_merge`). main's own edits, staged changes and untracked files stay as they are,
    except on the paths `new` changes: there the edit is merged with the incoming change (or
    the author's choice from `local_resolutions` is used). Nothing is written while a conflict
    is unsettled: the result then holds `local_conflicts` and no `kept_local`. A path whose
    staged state was reset becomes an unstaged change. The disk content of every file that
    was overwritten is copied to `.git/leafgit/merge-backup/<time>/` first. `landed_files`
    are the paths whose content changed; none when main's files hold the merge already.
    """
    if _git(root, "rev-parse", "HEAD").stdout.strip() != old:
        raise WorktreeError("Main moved while the merge was prepared; try again.")
    dirty = main_dirty_paths(root)
    plan = _plan_landing(root, old, new, local_resolutions, pending)
    if plan["conflicts"]:
        return {"merged": False, "local_conflicts": plan["conflicts"]}
    versions, actions = plan["versions"], plan["actions"]
    kept = sorted(
        set(dirty) - set(plan["local"]) | {r for r in plan["local"] if actions[r][0] == "ours"}
    )
    landed = [r for r in plan["changed"] if r not in actions or actions[r][0] != "ours"]
    if not landed:
        return {
            "merged": True,
            "landed_files": [],
            "kept_local": kept,
            "merged_local": [],
            "backup": None,
        }
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S-%f")
    backup_dir = _git_path(root, f"leafgit/merge-backup/{stamp}")
    for rel, v in versions.items():
        if v["disk"] is not None:
            copy = backup_dir / rel
            copy.parent.mkdir(parents=True, exist_ok=True)
            copy.write_bytes(v["disk"])
    stage = 0
    try:
        for rel in plan["local"]:
            _reset_path(root, old, rel)
        stage = 1
        _read_tree(root, old, new)
        stage = 2
        _unstage(root, old, plan["changed"])
        for rel, v in versions.items():
            _apply_outcome(root, rel, v, actions[rel])
    except (WorktreeError, OSError) as exc:
        _undo_landing(root, old, stage, plan)
        raise WorktreeError(
            f"Could not write the merge into main's files ({exc}). Main was put back as it was "
            f"and your uncommitted files were restored; copies are in {backup_dir}."
        ) from exc
    lost = [
        rel
        for rel, v in versions.items()
        if actions[rel][0] != "ours" and v["disk"] is not None and v["ours"] != v["base"]
    ]
    for rel in set(versions) - set(lost):
        (backup_dir / rel).unlink(missing_ok=True)
    if backup_dir.exists():
        for folder, _dirs, _files in os.walk(backup_dir, topdown=False):
            with contextlib.suppress(OSError):
                os.rmdir(folder)
    return {
        "merged": True,
        "landed_files": landed,
        "kept_local": kept,
        "merged_local": [r for r in plan["local"] if actions[r][0] != "ours"],
        "backup": str(backup_dir) if lost else None,
    }


def _merge_commit(root: Path, old: str, branch: str, message: str) -> str:
    """A two-parent commit of `branch` into `old`, made without touching any file."""
    if _git(root, "merge-base", "--is-ancestor", branch, old, check=False).returncode == 0:
        return old
    proc = _git(root, "merge-tree", "--write-tree", old, branch, check=False)
    if proc.returncode != 0:
        raise CommittedConflict((proc.stdout or proc.stderr).strip())
    tree = proc.stdout.splitlines()[0].strip()
    ident = _identity_args(root)
    return _git(
        root, *ident, "commit-tree", tree, "-p", old, "-p", branch, "-m", message
    ).stdout.strip()


# ── A merge waits in main's files until the author commits it ──
#
# `.git/leafgit/pending-merge.json` lists, per branch, the files its merges wrote into main
# (`files`), the blob each brought (`incoming`, the base of the branch's next merge) and the
# branch commit last merged whole (`full`). The Git tab ticks those files and offers the
# message. A commit made through LeafGit that leaves none of a branch's files uncommitted gets
# `full` as one more parent, so Git knows the branch is merged and its next merge starts
# there. The file is LeafGit's own and never synced, but it is read as untrusted.

PENDING_MERGE = "leafgit/pending-merge.json"
_SHA_RE = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


def _entry_sha(root: Path, rev: str, rel: str) -> str | None:
    entry = _tree_entry(root, rev, rel)
    return entry[1] if entry else None


def _pending_blob(root: Path, sha: str | None, fallback: bytes | None) -> bytes | None:
    """The blob an earlier merge brought (None: it deleted the file), or `fallback` if gone."""
    if sha is None:
        return None
    try:
        return _git_bytes(root, "cat-file", "blob", sha)
    except WorktreeError:  # pruned by git gc: merge against main's commit instead
        return fallback


def _safe_rel(rel: Any) -> bool:
    if not isinstance(rel, str) or not rel or "\0" in rel or rel.startswith("/"):
        return False
    parts = rel.split("/")
    return "" not in parts and ".." not in parts and parts[0] != ".git"


def _valid_pending(row: Any) -> bool:
    if not isinstance(row, dict):
        return False
    files, incoming, full = row.get("files"), row.get("incoming"), row.get("full")
    return (
        all(isinstance(row.get(k), str) for k in ("branch", "what", "into", "message", "base"))
        and bool(_SHA_RE.fullmatch(row["base"]))
        and isinstance(files, list)
        and bool(files)
        and all(_safe_rel(f) for f in files)
        and isinstance(incoming, dict)
        and all(
            _safe_rel(k) and (v is None or (isinstance(v, str) and _SHA_RE.fullmatch(v)))
            for k, v in incoming.items()
        )
        and (full is None or (isinstance(full, str) and bool(_SHA_RE.fullmatch(full))))
    )


def _load_pending(root: Path) -> list[dict[str, Any]]:
    try:
        data = json.loads(_git_path(root, PENDING_MERGE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = data.get("merges") if isinstance(data, dict) else None
    return [r for r in rows if _valid_pending(r)] if isinstance(rows, list) else []


def _save_pending(root: Path, rows: list[dict[str, Any]]) -> None:
    path = _git_path(root, PENDING_MERGE)
    if not rows:
        path.unlink(missing_ok=True)
        return
    atomic_write_text(path, json.dumps({"merges": rows}, indent=2) + "\n")


def _pending_blobs(root: Path, branch: str) -> dict[str, str | None]:
    row = next((r for r in _load_pending(root) if r["branch"] == branch), None)
    return dict(row["incoming"]) if row else {}


def _tree_blobs(root: Path, rev: str, paths: list[str]) -> dict[str, str | None]:
    """path -> blob at `rev` (None when `rev` has no such file)."""
    found: dict[str, str | None] = dict.fromkeys(paths)
    for entry in _nul_names(_git_bytes(root, "ls-tree", "-r", "-z", rev)):
        meta, _, path = entry.partition("\t")
        if path in found:
            found[path] = meta.split(" ")[2]
    return found


def _record_pending(
    root: Path,
    *,
    branch: str,
    what: str,
    into: str,
    base: str,
    new: str,
    files: list[str],
    full: str | None,
) -> str:
    """Note what a merge wrote into main's files; return the commit message to offer.

    `base` is main's commit the files were written on; a later merge of the same branch keeps
    the first one.
    """
    rows = _load_pending(root)
    row = next((r for r in rows if r["branch"] == branch), None)
    if row is None:
        row = {"branch": branch, "files": [], "incoming": {}, "full": None, "base": base}
        rows.append(row)
    row["files"] = sorted(set(row["files"]) | set(files))
    row["incoming"] = {**row["incoming"], **_tree_blobs(root, new, files)}
    row["full"] = full or row["full"]
    row["what"], row["into"] = what, into
    row["message"] = f"Merge {'' if row['full'] else 'selected changes of '}{what} into {into}"
    row["at"] = datetime.now(UTC).isoformat(timespec="seconds")
    _save_pending(root, rows)
    return str(row["message"])


def pending_merge(repo_path: Path) -> dict[str, Any] | None:
    """The merges main's files hold that nobody has committed: the files and a message.

    Only files that are still uncommitted are listed; None when there are none.
    """
    root = repo_path.resolve()
    rows = _load_pending(root)
    if not rows:
        return None
    dirty = set(main_dirty_paths(root))
    open_rows = [{**r, "files": [f for f in r["files"] if f in dirty]} for r in rows]
    open_rows = [r for r in open_rows if r["files"]]
    if not open_rows:
        return None
    if len(open_rows) == 1:
        message = open_rows[0]["message"]
    else:
        names = ", ".join(r["what"] for r in open_rows)
        message = f"Merge {names} into {open_rows[0]['into']}"
    return {
        "files": sorted({f for r in open_rows for f in r["files"]}),
        "message": message,
        "merges": [
            {"what": r["what"], "branch": r["branch"], "files": r["files"], "full": r["full"]}
            for r in open_rows
        ],
    }


def _is_ancestor(root: Path, sha: str, head: str) -> bool | None:
    """True or False; None when Git cannot tell (a commit that no longer exists)."""
    code = _git(root, "merge-base", "--is-ancestor", sha, head, check=False).returncode
    return {0: True, 1: False}.get(code)


def _committed_since(root: Path, row: dict[str, Any], head: str) -> bool:
    """Whether main's history changed the merge's files since it wrote them.

    False when they were put back as they were (the merge was dropped, not committed), or when
    Git cannot tell (that commit is gone).
    """
    proc = _git(
        root,
        "--literal-pathspecs",
        "diff",
        "--quiet",
        row["base"],
        head,
        "--",
        *row["files"],
        check=False,
    )
    return proc.returncode == 1


def record_merged_commit(repo_path: Path, before: str | None) -> list[str]:
    """After a commit in main: the merges it completed are recorded as merged.

    A branch none of whose merged files is uncommitted any more is done. When it was merged
    whole, main's history changed those files since (they were committed, not put back), and
    the new commit does not contain that branch commit yet, the new commit is made again with
    it as one more parent (same tree, message, author and dates), so Git knows the branch is
    merged. Returns those branch commits.
    """
    root = repo_path.resolve()
    rows = _load_pending(root)
    if not rows:
        return []
    dirty = set(main_dirty_paths(root))
    head = _git(root, "rev-parse", "HEAD").stdout.strip()
    open_rows = [r for r in rows if set(r["files"]) & dirty]
    parents: list[str] = []
    for row in rows:
        sha = row["full"]
        done = row not in open_rows and sha is not None and sha not in parents
        if done and _committed_since(root, row, head) and _is_ancestor(root, sha, head) is False:
            parents.append(sha)
    own = _git(root, "rev-parse", f"{head}^@").stdout.split()
    if parents and before and own == [before]:
        fmt = "%an%x00%ae%x00%ad%x00%cn%x00%ce%x00%cd%x00%B"
        info = _git(root, "log", "-1", "--date=raw", f"--format={fmt}", head).stdout
        an, ae, ad, cn, ce, cd, body = info.split("\0", 6)
        env = {
            **os.environ,
            "GIT_AUTHOR_NAME": an,
            "GIT_AUTHOR_EMAIL": ae,
            "GIT_AUTHOR_DATE": ad,
            "GIT_COMMITTER_NAME": cn,
            "GIT_COMMITTER_EMAIL": ce,
            "GIT_COMMITTER_DATE": cd,
        }
        tree = _git(root, "rev-parse", f"{head}^{{tree}}").stdout.strip()
        args = ["commit-tree", tree, "-p", before]
        for sha in parents:
            args += ["-p", sha]
        made = _git_bytes(root, *args, "-F", "-", data=body.encode(), env=env).decode().strip()
        _git_bytes(
            root, "update-ref", "-m", "leafgit: record the merged worktree", "HEAD", made, head
        )
    else:
        parents = []
    _save_pending(root, open_rows)
    return parents


def merge_branch_into_main(
    root: Path,
    branch: str,
    local_resolutions: dict[str, Any] | None = None,
    *,
    what: str | None = None,
) -> dict[str, Any]:
    """Write the merge of `branch` into the files of `root`'s checkout; commit nothing.

    main's uncommitted work stays (see `_land`). What was written waits for the author's commit
    (`pending_merge`), and `commit_message` is the message offered for it. `what` names the
    branch in that message ("worktree intro").
    """
    into = _main_branch(root)
    label = what or f"branch {branch}"
    old = _git(root, "rev-parse", "HEAD").stdout.strip()
    tip = _git(root, "rev-parse", "--verify", f"{branch}^{{commit}}").stdout.strip()
    message = f"Merge {label} into {into}"
    new = _merge_commit(root, old, tip, message)
    if new == old:
        kept = main_dirty_paths(root)
        landed: dict[str, Any] = {
            "merged": True,
            "landed_files": [],
            "kept_local": kept,
            "merged_local": [],
            "backup": None,
        }
    else:
        landed = _land(root, old, new, local_resolutions, _pending_blobs(root, branch))
    if landed.get("landed_files"):
        message = _record_pending(
            root,
            branch=branch,
            what=label,
            into=into,
            base=old,
            new=new,
            files=landed["landed_files"],
            full=tip,
        )
    return {**landed, "head": old, "commit": None, "commit_message": message}


def _landing_summary(
    root: Path, old: str, new: str, pending: dict[str, str | None]
) -> tuple[list[str], list[dict[str, Any]], str | None]:
    """(main's uncommitted paths the merge touches, conflicts to settle, why it cannot land)."""
    try:
        plan = _plan_landing(root, old, new, None, pending)
    except WorktreeError as exc:
        return [], [], str(exc)
    return plan["local"], plan["conflicts"], None


def validate_merge(
    repo_path: Path,
    worktree_id: str,
    *,
    compile_check: bool = False,
    auto_commit: bool = False,
    main_tex: str = "main.tex",
    engine: str = "pdflatex",
) -> dict[str, Any]:
    """Run Pre-Merge Validation: clean worktree, conflict dry-run, optional LaTeX compile gate.

    Uncommitted work in `main` never blocks a merge: it is kept (`main_dirty_files`), and only
    a path the merge also changes (`main_local_files`) may need the author's choice
    (`local_conflicts`).
    """
    root = repo_path.resolve()
    wt_path, is_main, rec = resolve_workspace_path(root, worktree_id)
    if is_main or rec is None:
        raise WorktreeError("Merge validation requires a worktree ID.")
    main_br = _main_branch(root)
    wt_stats = worktree_diff_stats(wt_path, base_ref=main_br)
    wt_dirty_files: list[str] = list(wt_stats.get("dirty_files") or [])
    main_dirty_files = main_dirty_paths(root)

    errors: list[str] = []
    if wt_stats["dirty"] > 0 and not auto_commit:
        preview = _format_dirty_preview(wt_dirty_files)
        errors.append(
            f"Worktree has uncommitted changes ({preview}); "
            "commit them or enable auto-commit before merging."
        )

    dry = _git(root, "merge-tree", "--write-tree", main_br, rec.branch, check=False)
    no_conflicts = dry.returncode == 0
    local_files: list[str] = []
    local_conflicts: list[dict[str, Any]] = []
    if no_conflicts:
        head = _git(root, "rev-parse", "HEAD").stdout.strip()
        local_files, local_conflicts, refusal = _landing_summary(
            root, head, dry.stdout.splitlines()[0].strip(), _pending_blobs(root, rec.branch)
        )
        if refusal:
            errors.append(refusal)
    else:
        errors.append("Merge conflict detected against main; run Update from main first.")

    compile_ok: bool | None = None
    if compile_check:
        res = LatexCompiler().compile(wt_path, main_tex=main_tex, engine=engine)
        compile_ok = bool(res.success)
        if not compile_ok:
            errors.append("LaTeX compile gate failed in worktree.")

    return {
        "ok": len(errors) == 0,
        "checks": {
            "worktree_clean": wt_stats["dirty"] == 0,
            "main_clean": not local_files,
            "no_conflicts": no_conflicts,
            "compile_ok": compile_ok,
        },
        "wt_dirty_files": wt_dirty_files,
        "main_dirty_files": main_dirty_files,
        "main_dirty_count": len(main_dirty_files),
        "main_local_files": local_files,
        "local_conflicts": local_conflicts,
        "errors": errors,
    }


def merge_to_main(
    repo_path: Path,
    worktree_id: str,
    *,
    compile_check: bool = False,
    auto_commit: bool = False,
    main_tex: str = "main.tex",
    engine: str = "pdflatex",
    local_resolutions: dict[str, Any] | None = None,
    expect_head: str | None = None,
) -> dict[str, Any]:
    """Write a validated worktree's work into `main`'s files; commit nothing, delete nothing.

    The merged files wait for the author's commit (`pending_merge`). Main's uncommitted work
    is kept. Where the merge changes a file main has edited, the two
    are merged; a conflict is returned (`merged` False, `local_conflicts`) until
    `local_resolutions` settles it, and nothing is written meanwhile.
    """
    root = repo_path.resolve()
    rec = WorktreeRegistry(root).get(worktree_id)
    if rec is None:
        raise WorktreeError(f"Worktree '{worktree_id}' not found.")
    auto_committed = False
    if auto_commit:
        snap = commit_worktree(
            root, worktree_id, f"Worktree {rec.name}: commit changes before merge"
        )
        auto_committed = bool(snap["committed"])
    seen = expect_head or _git(root, "rev-parse", rec.branch).stdout.strip()
    if compile_check:  # it takes its time, and the author goes on saving
        compiled = validate_merge(
            root, worktree_id, compile_check=True, main_tex=main_tex, engine=engine
        )
        if not compiled["ok"]:
            raise WorktreeError(" ".join(compiled["errors"]))
    with writing(root):
        if _git(root, "rev-parse", rec.branch).stdout.strip() != seen:
            raise WorktreeError("The worktree changed meanwhile; check it and merge again.")
        check = validate_merge(root, worktree_id, main_tex=main_tex, engine=engine)
        if not check["ok"]:
            raise WorktreeError(" ".join(check["errors"]))
        main_br = _main_branch(root)
        landed = merge_branch_into_main(
            root, rec.branch, local_resolutions, what=f"worktree {rec.name}"
        )
    return {
        **landed,
        "auto_committed": auto_committed,
        "worktree_id": rec.worktree_id,
        "branch": rec.branch,
        "into": main_br,
    }


# ── Selective merge: pick the files and hunks of a worktree to bring into `main` ──
#
# Hunks are the base -> worktree changes of one file, grouped with HUNK_CONTEXT lines of
# context; `base` is the merge base of `main` and the worktree branch. Taking only some of
# them writes them into `main`'s files (built as a one-parent commit that no branch points
# to), so what was left out stays in the worktree, and a later preview marks what `main`
# already has, committed or not (`in_main`).

HUNK_CONTEXT = 3
MAX_HUNK_FILE = 2_000_000
_SUBMODULE = "160000"

Opcode = tuple[str, int, int, int, int]
Plan = tuple[str, bytes | None, str | None]


def _git_bytes(
    cwd: Path, *args: str, data: bytes | None = None, env: dict[str, str] | None = None
) -> bytes:
    proc = subprocess.run(
        ["git", "--no-optional-locks", *args],
        cwd=str(cwd),
        input=data,
        capture_output=True,
        env=env,
        check=False,
    )
    if proc.returncode != 0:
        msg = proc.stderr.decode("utf-8", "replace").strip()
        raise WorktreeError(msg or f"git {' '.join(args)} failed")
    return proc.stdout


def _tree_entry(root: Path, rev: str, rel: str) -> tuple[str, str] | None:
    """Return (mode, object sha) of `rel` at `rev`, or None when the path is absent there."""
    out = _git_bytes(root, "ls-tree", "-z", rev, "--", rel).decode("utf-8", "replace")
    for entry in out.split("\0"):
        meta, _, path = entry.partition("\t")
        if path == rel:
            mode, _kind, sha = meta.split(" ")
            return mode, sha
    return None


def _is_text(*contents: bytes | None) -> bool:
    return all(c is None or (b"\0" not in c and len(c) <= MAX_HUNK_FILE) for c in contents)


def _lines(data: bytes | None) -> list[bytes]:
    return (data or b"").splitlines(keepends=True)


def _opcodes(base: list[bytes], theirs: list[bytes]) -> difflib.SequenceMatcher[bytes]:
    return difflib.SequenceMatcher(None, base, theirs, autojunk=False)


def _hunk_groups(base: list[bytes], theirs: list[bytes]) -> list[list[Opcode]]:
    return [list(g) for g in _opcodes(base, theirs).get_grouped_opcodes(HUNK_CONTEXT)]


def _show(line: bytes) -> str:
    return line.decode("utf-8", "replace").rstrip("\r\n")


def _render_hunk(
    index: int, group: list[Opcode], base: list[bytes], theirs: list[bytes]
) -> dict[str, Any]:
    a0, a1, b0, b1 = group[0][1], group[-1][2], group[0][3], group[-1][4]
    lines: list[dict[str, str]] = []
    added = deleted = 0
    for tag, i1, i2, j1, j2 in group:
        if tag == "equal":
            lines.extend({"t": " ", "text": _show(ln)} for ln in base[i1:i2])
            continue
        lines.extend({"t": "-", "text": _show(ln)} for ln in base[i1:i2])
        lines.extend({"t": "+", "text": _show(ln)} for ln in theirs[j1:j2])
        deleted += i2 - i1
        added += j2 - j1
    old_start = a0 + 1 if a1 > a0 else a0
    new_start = b0 + 1 if b1 > b0 else b0
    return {
        "id": index,
        "header": f"@@ -{old_start},{a1 - a0} +{new_start},{b1 - b0} @@",
        "lines": lines,
        "added": added,
        "deleted": deleted,
        "in_main": False,
        "conflict": False,
    }


def _apply_hunks(base: list[bytes], theirs: list[bytes], selected: set[int]) -> bytes:
    """Rebuild `base` with only the chosen hunks of the base -> theirs diff applied."""
    chosen: set[tuple[int, int]] = set()
    for index, group in enumerate(_hunk_groups(base, theirs)):
        if index in selected:
            chosen.update((i1, j1) for tag, i1, _i2, j1, _j2 in group if tag != "equal")
    out: list[bytes] = []
    for tag, i1, i2, j1, j2 in _opcodes(base, theirs).get_opcodes():
        take = tag != "equal" and (i1, j1) in chosen
        out.extend(theirs[j1:j2] if take else base[i1:i2])
    return b"".join(out)


# Conflict regions: `git merge-file --diff3` with long markers, parsed into plain text and
# regions, so the author can settle each region on its own (ours, theirs, both, base, or text).
MARKER_SIZE = 31
CHOICES = ("ours", "theirs", "both", "both_theirs_first", "base", "custom")
Segment = dict[str, bytes]


def conflict_segments(ours: bytes, base: bytes, theirs: bytes) -> list[Segment]:
    """Split a 3-way merge into `{"text"}` runs and `{"ours", "base", "theirs"}` regions."""
    with tempfile.TemporaryDirectory(prefix="lgit-merge-") as tmp:
        names = []
        for name, data in (("ours", ours), ("base", base), ("theirs", theirs)):
            target = Path(tmp) / name
            target.write_bytes(data)
            names.append(str(target))
        proc = subprocess.run(
            ["git", "merge-file", "-p", "--diff3", f"--marker-size={MARKER_SIZE}"]
            + ["-L", "ours", "-L", "base", "-L", "theirs", *names],
            capture_output=True,
            check=False,
        )
    if proc.returncode < 0 or proc.returncode > 127:
        raise WorktreeError(proc.stderr.decode("utf-8", "replace").strip() or "merge-file failed")
    marks = {
        b"<" * MARKER_SIZE + b" ours": ("ours", None),
        b"|" * MARKER_SIZE + b" base": ("base", "ours"),
        b"=" * MARKER_SIZE: ("theirs", "base"),
        b">" * MARKER_SIZE + b" theirs": (None, "theirs"),
    }
    segs: list[Segment] = []
    text: list[bytes] = []
    region: Segment = {}
    state: str | None = None
    for line in proc.stdout.splitlines(keepends=True):
        mark = marks.get(line.rstrip(b"\r\n"))
        if mark is not None and mark[1] == state:
            if state is None:
                if text:
                    segs.append({"text": b"".join(text)})
                    text = []
                region = {"ours": b"", "base": b"", "theirs": b""}
            elif mark[0] is None:
                segs.append(region)
            state = mark[0]
        elif state is None:
            text.append(line)
        else:
            region[state] += line
    if text:
        segs.append({"text": b"".join(text)})
    return segs


def _has_conflict(segs: list[Segment]) -> bool:
    return any("ours" in seg for seg in segs)


def regions_view(segs: list[Segment]) -> list[dict[str, Any]]:
    """The conflict regions of `conflict_segments` as text lines, for the page."""
    view: list[dict[str, Any]] = []
    for seg in segs:
        if "ours" in seg:
            view.append(
                {
                    "id": len(view),
                    **{k: [_show(ln) for ln in _lines(seg[k])] for k in ("ours", "base", "theirs")},
                }
            )
    return view


def resolve_segments(segs: list[Segment], choices: Any, where: str) -> bytes:
    """Rebuild a file from its segments with one choice per conflict region."""
    regions = [seg for seg in segs if "ours" in seg]
    if not isinstance(choices, list) or len(choices) != len(regions):
        got = len(choices) if isinstance(choices, list) else 0
        raise WorktreeError(
            f"{where} has {len(regions)} conflict(s) but {got} choice(s) came; reload it."
        )
    out: list[bytes] = []
    whole = b"".join(part for seg in segs for part in seg.values())
    windows = b"\r\n" in whole and b"\n" not in whole.replace(b"\r\n", b"")
    picks = iter(choices)
    for seg in segs:
        if "text" in seg:
            out.append(seg["text"])
            continue
        pick = next(picks)
        take = pick.get("take") if isinstance(pick, dict) else None
        if take not in CHOICES:
            raise WorktreeError(f"{where}: each conflict needs one of {', '.join(CHOICES)}.")
        if take == "custom":
            custom = pick.get("text")
            if not isinstance(custom, str):
                raise WorktreeError(f"{where}: a custom resolution needs its text.")
            if _MARKER_RE.search(custom):
                raise WorktreeError(f"{where}: the custom text still has conflict markers.")
            if custom and not custom.endswith("\n"):
                custom += "\n"
            if windows:  # the page sends plain line ends; the file keeps its own
                custom = re.sub(r"\r?\n", "\r\n", custom)
            out.append(custom.encode("utf-8"))
        elif take == "both":
            out.append(seg["ours"] + seg["theirs"])
        elif take == "both_theirs_first":
            out.append(seg["theirs"] + seg["ours"])
        else:
            out.append(seg[take])
    return b"".join(out)


def _plan_whole(v: dict[str, Any], res: dict[str, Any] | None) -> Plan | None:
    want, want_mode = v["theirs"], v["theirs_mode"]
    ours, ours_mode, base, base_mode = v["ours"], v["ours_mode"], v["base"], v["base_mode"]
    if (ours, ours_mode) == (want, want_mode) or (want, want_mode) == (base, base_mode):
        return ("keep", None, None)
    if (ours, ours_mode) == (base, base_mode):
        result, mode = want, want_mode
    elif res is not None and res.get("take") == "ours":
        return ("keep", None, None)
    elif res is not None and res.get("take") == "theirs":
        result, mode = want, want_mode
    elif None in (ours, want) or not _is_text(ours, base, want):
        return None
    else:
        mode = want_mode if ours_mode == base_mode else ours_mode
        segs = conflict_segments(ours, base or b"", want)
        if _has_conflict(segs):
            if res is None or "regions" not in res:
                return None
            result = resolve_segments(segs, res["regions"], "This file")
        else:
            result = b"".join(seg["text"] for seg in segs)
        if (result, mode) == (ours, ours_mode):
            return ("keep", None, None)
    if result is None or mode is None:
        return ("delete", None, None)
    return ("write", result, mode)


def _plan(
    v: dict[str, Any], hunks: set[int] | None, res: dict[str, Any] | None = None
) -> Plan | None:
    """What `main` should hold for one file: (keep|write|delete, data, mode); None: conflict.

    `hunks` None takes the file whole. Otherwise the hunks are merged into `main` one after
    the other, and a hunk that conflicts is settled by `res[str(hunk id)]`, one choice per
    conflict region; `res["take"]` ("ours" or "theirs") settles the whole file.
    """
    if hunks is None:
        return _plan_whole(v, res)
    ours, base = v["ours"], v["base"]
    b_lines, t_lines = _lines(base), _lines(v["theirs"])
    if res is not None and res.get("take") in ("ours", "theirs"):
        if res["take"] == "ours":
            return ("keep", None, None)
        return ("write", _apply_hunks(b_lines, t_lines, hunks), v["theirs_mode"])
    if (ours, v["ours_mode"]) == (base, v["base_mode"]):
        return ("write", _apply_hunks(b_lines, t_lines, hunks), v["theirs_mode"])
    if ours is None or not _is_text(ours):
        return None
    result = ours
    for i in sorted(hunks):
        segs = conflict_segments(result, base, _apply_hunks(b_lines, t_lines, {i}))
        if _has_conflict(segs):
            pick = (res or {}).get(str(i))
            if pick is None:
                return None
            result = resolve_segments(segs, pick, f"Hunk {i + 1}")
        else:
            result = b"".join(seg["text"] for seg in segs)
    if result == ours:
        return ("keep", None, None)
    return ("write", result, v["ours_mode"])


def _changed_paths(root: Path, base_ref: str, head: str) -> list[tuple[str, str]]:
    raw = _git_bytes(root, "diff", "--name-status", "--no-renames", "-z", base_ref, head)
    parts = raw.decode("utf-8", "replace").split("\0")
    pairs = [(parts[i][:1], parts[i + 1]) for i in range(0, len(parts) - 1, 2)]
    return sorted(pairs, key=lambda p: p[1])


def _selective_context(root: Path, worktree_id: str) -> dict[str, Any]:
    wt_path, is_main, rec = resolve_workspace_path(root, worktree_id)
    if is_main or rec is None:
        raise WorktreeError("Selective merge requires a worktree ID, not 'main'.")
    head = _git(root, "rev-parse", rec.branch).stdout.strip()
    main_head = _git(root, "rev-parse", "HEAD").stdout.strip()
    base = _git(root, "merge-base", main_head, head).stdout.strip()
    return {
        "wt_path": wt_path,
        "rec": rec,
        "main_br": _main_branch(root),
        "head": head,
        "main_head": main_head,
        "merge_base": base,
    }


def _file_versions(root: Path, ctx: dict[str, Any], rel: str) -> dict[str, Any]:
    vers: dict[str, Any] = {}
    for side, rev in (
        ("base", ctx["merge_base"]),
        ("theirs", ctx["head"]),
        ("ours", ctx["main_head"]),
    ):
        entry = _tree_entry(root, rev, rel)
        vers[f"{side}_mode"] = entry[0] if entry else None
        vers[side] = None
        if entry is not None and entry[0] != _SUBMODULE:
            vers[side] = _git_bytes(root, "cat-file", "blob", entry[1])
    return vers


def _describe_file(status: str, rel: str, v: dict[str, Any]) -> dict[str, Any]:
    text = _is_text(v["base"], v["theirs"])
    hunked = (
        status == "M"
        and text
        and v["base_mode"] == v["theirs_mode"]
        and v["base"] is not None
        and v["theirs"] is not None
    )
    main_changed = (v["ours"], v["ours_mode"]) != (v["base"], v["base_mode"])
    hunks: list[dict[str, Any]] = []
    regions: list[dict[str, Any]] = []
    if hunked:
        b_lines, t_lines = _lines(v["base"]), _lines(v["theirs"])
        for i, group in enumerate(_hunk_groups(b_lines, t_lines)):
            hunk = _render_hunk(i, group, b_lines, t_lines)
            hunk["regions"] = []
            if main_changed:
                plan = _plan(v, {i})
                hunk["conflict"] = plan is None
                hunk["in_main"] = plan is not None and plan[0] == "keep"
                if plan is None and v["ours"] is not None and _is_text(v["ours"]):
                    want = _apply_hunks(b_lines, t_lines, {i})
                    hunk["regions"] = regions_view(conflict_segments(v["ours"], v["base"], want))
            hunks.append(hunk)
        added = sum(h["added"] for h in hunks)
        deleted = sum(h["deleted"] for h in hunks)
        in_main = all(h["in_main"] for h in hunks)
        conflict = any(h["conflict"] for h in hunks)
    else:
        added = len(_lines(v["theirs"])) if text else 0
        deleted = len(_lines(v["base"])) if text else 0
        plan = _plan(v, None)
        in_main = plan is not None and plan[0] == "keep"
        conflict = plan is None
        if conflict and None not in (v["ours"], v["theirs"]) and _is_text(v["ours"], v["theirs"]):
            segs = conflict_segments(v["ours"], v["base"] or b"", v["theirs"])
            regions = regions_view(segs)
    return {
        "path": rel,
        "status": status,
        "binary": not text,
        "whole_file": not hunked,
        "main_changed": main_changed,
        "in_main": in_main,
        "conflict": conflict,
        "added": added,
        "deleted": deleted,
        "hunks": hunks,
        "regions": regions,
    }


def _disk_side(root: Path, rel: str) -> tuple[bytes | None, str | None]:
    """main's file on disk as Git stores it: (content, mode); (None, None) when it is absent."""
    target = root / rel
    if target.is_symlink() or not target.is_file():
        return None, None
    put = ("hash-object", "-w", f"--path={rel}", "--stdin")
    sha = _git_bytes(root, *put, data=target.read_bytes()).decode().strip()
    mode = "100755" if os.access(target, os.X_OK) else "100644"
    return _git_bytes(root, "cat-file", "blob", sha), mode


def _mark_in_files(root: Path, ctx: dict[str, Any], info: dict[str, Any]) -> None:
    """Mark as in main what main's uncommitted files already hold (a merge not committed yet)."""
    ours, mode = _disk_side(root, info["path"])
    v = {**_file_versions(root, ctx, info["path"]), "ours": ours, "ours_mode": mode}

    def held(ids: set[int] | None) -> bool:
        plan = _plan(v, ids)
        return plan is not None and plan[0] == "keep"

    parts = info["hunks"] if not info["whole_file"] else [info]
    for part in parts:
        if not part["in_main"] and held(None if part is info else {part["id"]}):
            part.update(in_main=True, conflict=False, regions=[])
    info["in_main"] = all(h["in_main"] for h in parts)
    info["conflict"] = any(h["conflict"] for h in parts)


def merge_preview(repo_path: Path, worktree_id: str) -> dict[str, Any]:
    """List the worktree's committed changes against `main` as files and selectable hunks."""
    root = repo_path.resolve()
    ctx = _selective_context(root, worktree_id)
    wt_stats = worktree_diff_stats(ctx["wt_path"], base_ref=ctx["main_br"])
    files = [
        _describe_file(status, rel, _file_versions(root, ctx, rel))
        for status, rel in _changed_paths(root, ctx["merge_base"], ctx["head"])
    ]
    touched = {f["path"] for f in files}
    dirty_main = main_dirty_paths(root)
    for info in files:
        info["main_local"] = info["path"] in dirty_main
        if info["main_local"]:
            _mark_in_files(root, ctx, info)
    return {
        "worktree_id": ctx["rec"].worktree_id,
        "branch": ctx["rec"].branch,
        "into": ctx["main_br"],
        "main_dirty_files": [{"path": p, "touched": p in touched} for p in dirty_main],
        # files whose every change main's uncommitted files hold: nothing left to merge there
        "held_uncommitted": [f["path"] for f in files if f["main_local"] and f["in_main"]],
        "merge_state": merge_state(root, ctx["rec"].rel_path, ctx["rec"].branch),
        "head": ctx["head"],
        "main_head": ctx["main_head"],
        "merge_base": ctx["merge_base"],
        "dirty": wt_stats["dirty"],
        "dirty_files": wt_stats["dirty_files"],
        "files": files,
    }


def _normalise_selection(
    preview: dict[str, Any], selection: dict[str, Any]
) -> dict[str, set[int] | None]:
    """Validate a request: path -> hunk ids taken, None meaning the whole file."""
    by_path = {f["path"]: f for f in preview["files"]}
    chosen: dict[str, set[int] | None] = {}
    for rel, pick in selection.items():
        info = by_path.get(rel)
        if info is None:
            raise WorktreeError(f"{rel} has no change in this worktree.")
        if pick == "all":
            chosen[rel] = None
            continue
        if info["whole_file"]:
            raise WorktreeError(f"{rel} can only be merged as a whole file.")
        if not isinstance(pick, list) or not all(
            isinstance(i, int) and not isinstance(i, bool) for i in pick
        ):
            raise WorktreeError(f"Selection for {rel} must be 'all' or a list of hunk numbers.")
        ids = set(pick)
        known = {h["id"] for h in info["hunks"]}
        if not ids <= known:
            raise WorktreeError(f"{rel} has no hunk {min(ids - known)}.")
        if ids:
            chosen[rel] = None if ids == known else ids
    if not chosen:
        raise WorktreeError("Pick at least one file or hunk to merge.")
    return chosen


def _selection_note(chosen: dict[str, set[int] | None]) -> str:
    rows = []
    for rel, hunks in sorted(chosen.items()):
        picked = "all" if hunks is None else "hunks " + ", ".join(str(i + 1) for i in sorted(hunks))
        rows.append(f"{rel}: {picked}")
    return "\n".join(rows)


def _skipped(preview: dict[str, Any], chosen: dict[str, set[int] | None]) -> dict[str, int]:
    files = hunks = 0
    for info in preview["files"]:
        if info["path"] not in chosen:
            files += 1
            hunks += len(info["hunks"])
        else:
            picked = chosen[info["path"]]
            hunks += 0 if picked is None else len(info["hunks"]) - len(picked)
    return {"skipped_files": files, "skipped_hunks": hunks}


def _commit_plans(root: Path, main_head: str, plans: dict[str, Plan], message: str) -> str:
    """Write the planned files onto `main_head` in a private index; return the new commit."""
    with tempfile.TemporaryDirectory(prefix="lgit-index-") as tmp:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(tmp) / "index")}
        _git_bytes(root, "read-tree", main_head, env=env)
        for rel, (action, data, mode) in plans.items():
            if action == "delete":
                _git_bytes(root, "update-index", "--force-remove", "--", rel, env=env)
            else:
                sha = _git_bytes(root, "hash-object", "-w", "--stdin", data=data).decode().strip()
                entry = f"{mode},{sha},{rel}"
                _git_bytes(root, "update-index", "--add", "--cacheinfo", entry, env=env)
        tree = _git_bytes(root, "write-tree", env=env).decode().strip()
    ident = _identity_args(root)
    return _git(root, *ident, "commit-tree", tree, "-p", main_head, "-m", message).stdout.strip()


def merge_selected(
    repo_path: Path,
    worktree_id: str,
    selection: dict[str, Any],
    *,
    resolutions: dict[str, Any] | None = None,
    expect_head: str | None = None,
    expect_main: str | None = None,
    compile_check: bool = False,
    main_tex: str = "main.tex",
    engine: str = "pdflatex",
    local_resolutions: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Bring only the chosen files and hunks of a worktree into `main`.

    `resolutions` settles conflicts with `main`, per path: `{"<hunk id>": [choice per
    conflict region]}` for a file merged by hunks, `{"regions": [...]}` for a whole file, or
    `{"take": "ours" | "theirs"}` for the whole file (ours is `main`). A choice is
    `{"take": one of CHOICES}`, with `"text"` for `custom`.

    Uncommitted work in `main` is kept (see `_land`); `local_resolutions` settles a conflict
    with it, per path.

    Taking every change of a worktree that `main` has none of is an ordinary
    `merge_to_main`. Otherwise the pick is written into `main`'s files, uncommitted, like any
    merge; what was left out stays in the worktree. Nothing is written when a chosen change
    conflicts with `main`, when either side moved since the list was loaded (`expect_head`,
    `expect_main`), or when the chosen changes are all in `main` already.
    """
    root = repo_path.resolve()

    def load() -> tuple[dict[str, Any], dict[str, set[int] | None], bool]:
        preview = merge_preview(root, worktree_id)
        if (expect_head and expect_head != preview["head"]) or (
            expect_main and expect_main != preview["main_head"]
        ):
            raise WorktreeError(
                "Main or the worktree changed since the list was loaded; reload it."
            )
        if preview["dirty"]:
            shown = _format_dirty_preview(preview["dirty_files"])
            raise WorktreeError(
                f"Worktree has uncommitted changes ({shown}); commit them first "
                "so the merge list shows them."
            )
        chosen = _normalise_selection(preview, selection)
        takes_all = len(chosen) == len(preview["files"]) and all(v is None for v in chosen.values())
        untouched_main = not any(f["main_changed"] for f in preview["files"])
        return preview, chosen, takes_all and untouched_main

    settle = resolutions or {}
    if not all(isinstance(r, dict) for r in settle.values()):
        raise WorktreeError("Each resolution must be an object per file.")
    if compile_check:
        preview, _, ordinary = load()
        if not ordinary:  # it takes its time, and the author goes on saving
            expect_head = preview["head"]
            wt_path = resolve_workspace_path(root, worktree_id)[0]
            res = LatexCompiler().compile(wt_path, main_tex=main_tex, engine=engine)
            if not res.success:
                raise WorktreeError("LaTeX compile gate failed in worktree.")
    with writing(root):
        preview, chosen, ordinary = load()
        by_path = {f["path"]: f for f in preview["files"]}
        if not ordinary:
            ctx = _selective_context(root, worktree_id)
            plans: dict[str, Plan] = {}
            conflicts: list[str] = []
            for rel, hunks in sorted(chosen.items()):
                info = by_path[rel]
                ids = None if info["whole_file"] else hunks or {h["id"] for h in info["hunks"]}
                plan = _plan(_file_versions(root, ctx, rel), ids, settle.get(rel))
                if plan is None:
                    conflicts.append(rel)
                elif plan[0] != "keep":
                    plans[rel] = plan
            if conflicts:
                raise WorktreeError(
                    f"The chosen changes conflict with {preview['into']} in "
                    f"{_format_dirty_preview(conflicts)}: choose how to settle each conflict, "
                    "or run Update from main first."
                )
            if not plans:
                raise WorktreeError(f"The chosen changes are already in {preview['into']}.")
            rec = ctx["rec"]
            message = (
                f"Merge selected changes of worktree {rec.name} into {preview['into']}\n\n"
                f"{_selection_note(chosen)}\n\nFrom {rec.branch} {ctx['head'][:12]}."
                + (f"\nConflicts settled in: {', '.join(sorted(settle))}." if settle else "")
            )
            commit = _commit_plans(root, ctx["main_head"], plans, message)
            landed = _land(root, ctx["main_head"], commit, local_resolutions)
            if not landed["merged"]:
                return {**landed, "worktree_id": preview["worktree_id"], "partial": True}
            if not landed["landed_files"]:
                raise WorktreeError(
                    f"The chosen changes are already in the files of {preview['into']}; "
                    "commit them in the Git tab."
                )
            offered = _record_pending(
                root,
                branch=rec.branch,
                what=f"worktree {rec.name}",
                into=preview["into"],
                base=ctx["main_head"],
                new=commit,
                files=landed["landed_files"],
                full=None,
            )
            return {
                **landed,
                "partial": True,
                "auto_committed": False,
                "worktree_id": preview["worktree_id"],
                "branch": preview["branch"],
                "into": preview["into"],
                "commit": None,
                "commit_message": offered,
                "head": ctx["main_head"],
                "files": sorted(plans),
                **_skipped(preview, chosen),
            }
    full = merge_to_main(
        root,
        worktree_id,
        compile_check=compile_check,
        main_tex=main_tex,
        engine=engine,
        local_resolutions=local_resolutions,
        expect_head=preview["head"],
    )
    return {**full, "partial": False, "files": sorted(chosen), **_skipped(preview, chosen)}
