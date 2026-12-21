"""Worktree Merge Center & `main` -> Worktree sync with 3-way AI LaTeX conflict resolution."""

from __future__ import annotations

import difflib
import re
import subprocess
import threading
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
        ["git", *args],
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


def _unmerged_conflicts(wt_path: Path) -> list[dict[str, str]]:
    names = _git(wt_path, "diff", "--name-only", "--diff-filter=U", check=False).stdout.splitlines()
    items: list[dict[str, str]] = []
    for rel in [n.strip() for n in names if n.strip()]:
        base = _git(wt_path, "show", f":1:{rel}", check=False).stdout
        ours = _git(wt_path, "show", f":2:{rel}", check=False).stdout
        theirs = _git(wt_path, "show", f":3:{rel}", check=False).stdout
        items.append({"path": rel, "base": base, "ours": ours, "theirs": theirs})
    return items


def sync_from_main(repo_path: Path, worktree_id: str) -> dict[str, Any]:
    """Run `git merge main --no-commit` inside the worktree; return conflicts if any."""
    root = repo_path.resolve()
    wt_path, is_main, rec = resolve_workspace_path(root, worktree_id)
    if is_main or rec is None:
        raise WorktreeError("Sync from main requires a worktree ID.")
    main_br = _main_branch(root)
    proc = _git(wt_path, "merge", main_br, "--no-commit", "--no-ff", check=False)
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


def _blocking_main_dirty(root: Path, wt_branch: str, main_br: str) -> list[str]:
    """Return uncommitted paths on `main` that would actually conflict with merging `wt_branch`.

    Tracked edits/stages on `main` always block merge. Non-colliding untracked files (such as
    LeafGit metadata under `.agents/`, `.claude/`, `.paper_materials/`, or local notes) never
    interfere with `git merge` and must not prevent merging a worktree into `main`.
    """
    incoming_out = _git(root, "diff", "--name-only", f"{main_br}...{wt_branch}", check=False).stdout
    incoming = {line.strip() for line in incoming_out.splitlines() if line.strip()}
    status_out = _git(root, "status", "--porcelain", check=False).stdout
    blocking: list[str] = []
    for raw in status_out.splitlines():
        code = raw[:2]
        path_part = raw[3:].strip()
        if " -> " in path_part:
            path_part = path_part.split(" -> ", 1)[1].strip()
        rel = path_part.strip('"')
        if code != "??":
            blocking.append(rel)
            continue
        # Untracked path blocks only if it collides with a file introduced by the worktree branch.
        prefix = rel if rel.endswith("/") else f"{rel}/"
        if rel in incoming or any(inc.startswith(prefix) for inc in incoming):
            blocking.append(rel)
    return blocking


def validate_merge(
    repo_path: Path,
    worktree_id: str,
    *,
    compile_check: bool = False,
    auto_commit: bool = False,
    main_tex: str = "main.tex",
    engine: str = "pdflatex",
) -> dict[str, Any]:
    """Run Pre-Merge Validation: clean trees, conflict dry-run, optional LaTeX compile gate."""
    root = repo_path.resolve()
    wt_path, is_main, rec = resolve_workspace_path(root, worktree_id)
    if is_main or rec is None:
        raise WorktreeError("Merge validation requires a worktree ID.")
    main_br = _main_branch(root)
    wt_stats = worktree_diff_stats(wt_path, base_ref=main_br)
    wt_dirty_files: list[str] = list(wt_stats.get("dirty_files") or [])
    main_dirty_files = _blocking_main_dirty(root, rec.branch, main_br)

    errors: list[str] = []
    if wt_stats["dirty"] > 0 and not auto_commit:
        preview = _format_dirty_preview(wt_dirty_files)
        errors.append(
            f"Worktree has uncommitted changes ({preview}); "
            "commit them or enable auto-commit before merging."
        )
    if main_dirty_files:
        preview = _format_dirty_preview(main_dirty_files)
        errors.append(
            f"Main repository has uncommitted changes ({preview}); commit or stash them first."
        )

    dry = _git(root, "merge-tree", "--write-tree", main_br, rec.branch, check=False)
    no_conflicts = dry.returncode == 0
    if not no_conflicts:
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
            "main_clean": len(main_dirty_files) == 0,
            "no_conflicts": no_conflicts,
            "compile_ok": compile_ok,
        },
        "wt_dirty_files": wt_dirty_files,
        "main_dirty_files": main_dirty_files,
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
) -> dict[str, Any]:
    """Exclusively merge a validated worktree into `main` without auto-deleting the worktree."""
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
        _git(
            root,
            *_identity_args(root),
            "merge",
            "--no-ff",
            rec.branch,
            "-m",
            f"Merge worktree {rec.name} into {main_br}",
        )
        head = _git(root, "rev-parse", "--short", "HEAD").stdout.strip()
    return {
        "merged": True,
        "auto_committed": auto_committed,
        "worktree_id": rec.worktree_id,
        "branch": rec.branch,
        "into": main_br,
        "commit": head,
    }
