"""Worktree Merge Center & `main` -> Worktree sync with 3-way AI LaTeX conflict resolution."""

from __future__ import annotations

import contextlib
import difflib
import hashlib
import os
import re
import subprocess
import tempfile
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from leafgit.agent_runner import run_agent
from leafgit.compiler import LatexCompiler
from leafgit.worktree_manager import WorktreeError, resolve_workspace_path, worktree_diff_stats
from leafgit.worktree_registry import WorktreeRegistry

_LOCK_GUARD = threading.Lock()
_MERGE_LOCKS: dict[str, threading.Lock] = {}
_MARKER_RE = re.compile(r"^(<{7}|={7}|>{7})", re.MULTILINE)


def _merge_lock(repo_path: Path) -> threading.Lock:
    key = str(repo_path.resolve())
    with _LOCK_GUARD:
        lock = _MERGE_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _MERGE_LOCKS[key] = lock
        return lock


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        # --no-optional-locks: the status and diff the page polls must not hold index.lock
        # while Update from main or a merge runs in the same worktree.
        ["git", "--no-optional-locks", *args],
        cwd=str(cwd),
        text=True,
        errors="replace",
        capture_output=True,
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


def worktree_diff(repo_path: Path, worktree_id: str) -> dict[str, Any]:
    """Return per-file stats, statuses, patches, and unified diff of a worktree against `main`."""
    root = repo_path.resolve()
    wt_path, is_main, rec = resolve_workspace_path(root, worktree_id)
    if is_main or rec is None:
        raise WorktreeError("Diff requires a worktree ID, not 'main'.")
    main_br = _main_branch(root)
    base_ref = _git(wt_path, "merge-base", main_br, "HEAD", check=False).stdout.strip() or main_br
    status_out = _git(
        wt_path, "diff", "--name-status", "--no-renames", base_ref, check=False
    ).stdout
    statuses: dict[str, str] = {}
    for line in status_out.splitlines():
        parts = line.split("\t")
        statuses[parts[-1]] = parts[0][:1]
    numstat = _git(wt_path, "diff", "--numstat", "--no-renames", base_ref, check=False).stdout
    files: list[dict[str, Any]] = []
    seen: set[str] = set()
    for line in numstat.splitlines():
        parts = line.split("\t")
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
    untracked_out = _git(wt_path, "ls-files", "--others", "--exclude-standard", check=False).stdout
    for rel in sorted({r.strip() for r in untracked_out.splitlines() if r.strip()} - seen):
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
    return {
        "worktree_id": rec.worktree_id,
        "branch": rec.branch,
        "base": main_br,
        "files": files,
        "added": sum(f["added"] for f in files),
        "deleted": sum(f["deleted"] for f in files),
        "dirty": wt_stats["dirty"],
        "dirty_files": wt_stats["dirty_files"],
        "diff": "\n".join(patch_chunks),
    }


def _stage(wt_path: Path, n: int, rel: str) -> bytes | None:
    proc = subprocess.run(
        ["git", "show", f":{n}:{rel}"], cwd=str(wt_path), capture_output=True, check=False
    )
    return proc.stdout if proc.returncode == 0 else None


def _unmerged_conflicts(wt_path: Path) -> list[dict[str, Any]]:
    """Files left conflicted by Update from main; ours = the worktree, theirs = main.

    `regions` lists each conflict inside a text file so it can be settled on its own; it is
    empty when one side deleted the file or it is binary (then only a whole side can win).
    """
    names = _git(wt_path, "diff", "--name-only", "--diff-filter=U", check=False).stdout.splitlines()
    items: list[dict[str, Any]] = []
    for rel in [n.strip() for n in names if n.strip()]:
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
    merging = _git(wt_path, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False)
    return {
        "worktree_id": rec.worktree_id,
        "merging": merging.returncode == 0,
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
            contents[rel] = data
    for rel in removed:
        _git(wt_path, "rm", "-q", "--", rel)
    for rel, data in contents.items():
        # `rel` is one of the paths git itself reported as conflicted.
        target = wt_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        _git(wt_path, "add", "--", rel)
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
    for rel, content in resolutions.items():
        if _MARKER_RE.search(content):
            raise WorktreeError(f"Resolution for {rel} still contains conflict markers.")
        target = (wt_path / rel).resolve()
        if not target.is_relative_to(wt_path):
            raise WorktreeError(f"Invalid path outside worktree: {rel}")
        target.write_text(content, encoding="utf-8")
        _git(wt_path, "add", rel)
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
    _git(wt_path, "merge", "--abort")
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


def _changed_local(root: Path, old: str, new: str) -> tuple[list[str], list[str]]:
    """(paths that differ between old and new, those of them main has uncommitted work on)."""
    changed = _nul_names(_git_bytes(root, "diff", "--name-only", "--no-renames", "-z", old, new))
    wanted = set(changed)
    local = set()
    for extra in ((), ("--cached",)):
        raw = _git_bytes(root, "diff", *extra, "--name-only", "--no-renames", "-z", old)
        local |= set(_nul_names(raw)) & wanted
    in_old = set(_nul_names(_git_bytes(root, "ls-tree", "-r", "--name-only", "-z", old)))
    local |= {n for n in wanted - in_old if os.path.lexists(root / n)}
    return changed, sorted(local)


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
    root: Path, old: str, new: str, resolutions: dict[str, Any] | None
) -> dict[str, Any]:
    """Work out how to move main from `old` to `new` and keep its uncommitted work.

    Writes no file of main. Raises when main is in a state the move would damage. `local` are
    the changed paths main has uncommitted work on; `conflicts` those the author must settle.
    """
    _refuse_unsafe_state(root)
    changed, local = _changed_local(root, old, new)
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
        v = {
            "disk": disk,
            "mode": target.stat().st_mode & 0o777 if disk is not None else None,
            "ours": ours,
            "base": base[1] if base else None,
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
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    os.chmod(target, mode)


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


def _undo_landing(root: Path, old: str, new: str, stage: int, plan: dict[str, Any]) -> None:
    """Best effort: put main back as it was before the move and restore the local files."""
    with contextlib.suppress(WorktreeError, OSError):
        if stage >= 3:
            _git_bytes(root, "update-ref", "HEAD", old, new)
        if stage >= 2:
            for rel in plan["local"]:
                _reset_path(root, new, rel)
            _read_tree(root, new, old)
    for rel, v in plan["versions"].items():
        with contextlib.suppress(WorktreeError, OSError):
            _apply_outcome(root, rel, v, ("ours", None))


def _land(
    root: Path, old: str, new: str, local_resolutions: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Move the branch checked out in `root` from commit `old` to `new`, keeping uncommitted work.

    main's own edits, staged changes and untracked files stay as they are, except on the paths
    `new` changes: there the edit is merged with the incoming change (or the author's choice
    from `local_resolutions` is used). Nothing is written while a conflict is unsettled: the
    result then holds `local_conflicts` and no `kept_local`. A path whose staged state was
    reset becomes an unstaged change. The disk content of every file that was overwritten is
    copied to `.git/leafgit/merge-backup/<time>/` first.
    """
    if _git(root, "rev-parse", "HEAD").stdout.strip() != old:
        raise WorktreeError("Main moved while the merge was prepared; try again.")
    dirty = main_dirty_paths(root)
    plan = _plan_landing(root, old, new, local_resolutions)
    if plan["conflicts"]:
        return {"merged": False, "local_conflicts": plan["conflicts"]}
    versions, actions = plan["versions"], plan["actions"]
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
        _git_bytes(root, "update-ref", "-m", "leafgit: merge worktree", "HEAD", new, old)
        stage = 3
        for rel, v in versions.items():
            _apply_outcome(root, rel, v, actions[rel])
    except (WorktreeError, OSError) as exc:
        _undo_landing(root, old, new, stage, plan)
        raise WorktreeError(
            f"Could not move main to the merge ({exc}). Main was put back as it was and your "
            f"uncommitted files were restored; copies are in {backup_dir}."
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
    kept = sorted(
        set(dirty) - set(plan["local"]) | {r for r in plan["local"] if actions[r][0] == "ours"}
    )
    return {
        "merged": True,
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


def merge_branch_into_main(
    root: Path, branch: str, message: str, local_resolutions: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Merge `branch` into the checked-out branch of `root`; main's uncommitted work stays."""
    old = _git(root, "rev-parse", "HEAD").stdout.strip()
    new = _merge_commit(root, old, branch, message)
    if new == old:
        kept = main_dirty_paths(root)
        return {"merged": True, "kept_local": kept, "merged_local": [], "backup": None, "head": old}
    return {**_land(root, old, new, local_resolutions), "head": new}


def _landing_summary(
    root: Path, old: str, new: str
) -> tuple[list[str], list[dict[str, Any]], str | None]:
    """(main's uncommitted paths the merge touches, conflicts to settle, why it cannot land)."""
    try:
        plan = _plan_landing(root, old, new, None)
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
            root, head, dry.stdout.splitlines()[0].strip()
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
) -> dict[str, Any]:
    """Exclusively merge a validated worktree into `main` without auto-deleting the worktree.

    Main's uncommitted work is kept. Where the merge changes a file main has edited, the two
    are merged; a conflict is returned (`merged` False, `local_conflicts`) until
    `local_resolutions` settles it, and nothing is written meanwhile.
    """
    root = repo_path.resolve()
    rec = WorktreeRegistry(root).get(worktree_id)
    if rec is None:
        raise WorktreeError(f"Worktree '{worktree_id}' not found.")
    auto_committed = False
    with _merge_lock(root):
        if auto_commit:
            snap = commit_worktree(
                root, worktree_id, f"Worktree {rec.name}: commit changes before merge"
            )
            auto_committed = bool(snap["committed"])
        check = validate_merge(
            root, worktree_id, compile_check=compile_check, main_tex=main_tex, engine=engine
        )
        if not check["ok"]:
            raise WorktreeError(" ".join(check["errors"]))
        main_br = _main_branch(root)
        landed = merge_branch_into_main(
            root, rec.branch, f"Merge worktree {rec.name} into {main_br}", local_resolutions
        )
        head = _git(root, "rev-parse", "--short", "HEAD").stdout.strip()
    return {
        **landed,
        "auto_committed": auto_committed,
        "worktree_id": rec.worktree_id,
        "branch": rec.branch,
        "into": main_br,
        "commit": head,
    }


# ── Selective merge: pick the files and hunks of a worktree to bring into `main` ──
#
# Hunks are the base -> worktree changes of one file, grouped with HUNK_CONTEXT lines of
# context; `base` is the merge base of `main` and the worktree branch. Taking only some of
# them commits a new single-parent commit on `main`, so what was left out stays in the
# worktree, and a later preview marks what `main` already has (`in_main`).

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
    return {
        "worktree_id": ctx["rec"].worktree_id,
        "branch": ctx["rec"].branch,
        "into": ctx["main_br"],
        "main_dirty_files": [{"path": p, "touched": p in touched} for p in dirty_main],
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
    `merge_to_main`. Otherwise the pick becomes one commit on top of `main`; what was left
    out stays in the worktree. Nothing is written when a chosen change conflicts with
    `main`, when either side moved since the list was loaded (`expect_head`,
    `expect_main`), or when the chosen changes are all in `main` already.
    """
    root = repo_path.resolve()
    with _merge_lock(root):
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
        by_path = {f["path"]: f for f in preview["files"]}
        settle = resolutions or {}
        if not all(isinstance(r, dict) for r in settle.values()):
            raise WorktreeError("Each resolution must be an object per file.")
        if not (takes_all and untouched_main):
            if compile_check:
                wt_path = resolve_workspace_path(root, worktree_id)[0]
                res = LatexCompiler().compile(wt_path, main_tex=main_tex, engine=engine)
                if not res.success:
                    raise WorktreeError("LaTeX compile gate failed in worktree.")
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
            head = _git(root, "rev-parse", "--short", "HEAD").stdout.strip()
            return {
                **landed,
                "partial": True,
                "auto_committed": False,
                "worktree_id": preview["worktree_id"],
                "branch": preview["branch"],
                "into": preview["into"],
                "commit": head,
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
    )
    return {**full, "partial": False, "files": sorted(chosen), **_skipped(preview, chosen)}
