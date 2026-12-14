"""Phase 3 tests: Worktree Merge Center, main->worktree sync, AI 3-way conflict resolution."""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from leafgit import mcp_server, worktree_merge
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app
from leafgit.worktree_manager import WorktreeError, create_worktree
from leafgit.worktree_merge import (
    ai_resolve_conflicts,
    apply_conflict_resolutions,
    merge_to_main,
    sync_from_main,
    validate_merge,
    worktree_diff,
)


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, text=True, capture_output=True, check=True
    ).stdout.strip()


def test_worktree_diff_sync_ai_resolve_validate_and_merge(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = sample_git_repo
    main_br = _git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper", local_path=repo, overleaf_id="local_only")
    reg.set_active("paper")

    # MCP read_latex_file with ref=main
    read_main = mcp_server.read_latex_file("main.tex", ref=main_br)
    assert read_main["ref"] == main_br and "documentclass" in read_main["content"]

    # Create worktree & verify up-to-date sync + empty diff
    rec = create_worktree(repo, "Merge Test")
    wt = repo / rec.rel_path
    assert sync_from_main(repo, rec.worktree_id)["status"] == "up_to_date"
    assert worktree_diff(repo, rec.worktree_id)["files"] == []
    assert ai_resolve_conflicts(repo, rec.worktree_id) == {"proposals": []}

    # Clean non-conflicting update on main -> sync_from_main commits cleanly
    (repo / "extra.tex").write_text("from main\n", encoding="utf-8")
    _git(repo, "add", "extra.tex")
    _git(repo, "commit", "-m", "add extra on main")
    assert sync_from_main(repo, rec.worktree_id)["status"] == "synced"
    assert (wt / "extra.tex").read_text(encoding="utf-8") == "from main\n"

    # Conflicting edits on main.tex in main vs worktree
    (repo / "main.tex").write_text("line from main\n", encoding="utf-8")
    _git(repo, "add", "main.tex")
    _git(repo, "commit", "-m", "main edit")

    (wt / "main.tex").write_text("line from worktree\n", encoding="utf-8")
    _git(wt, "add", "main.tex")
    _git(wt, "commit", "-m", "wt edit")

    # Validate detects conflict before sync
    bad_val = validate_merge(repo, rec.worktree_id)
    assert not bad_val["ok"] and not bad_val["checks"]["no_conflicts"]
    with pytest.raises(WorktreeError, match="conflict"):
        merge_to_main(repo, rec.worktree_id)

    # Sync from main -> returns 3-way conflict
    synced = sync_from_main(repo, rec.worktree_id)
    assert synced["status"] == "conflicts" and synced["conflicts"][0]["path"] == "main.tex"

    # AI resolution that still has markers is refused
    monkeypatch.setattr(worktree_merge, "run_agent", lambda *_a, **_kw: "<<<<<<< HEAD\nbad")
    with pytest.raises(WorktreeError, match="conflict markers"):
        ai_resolve_conflicts(repo, rec.worktree_id)

    # Good AI resolution returns clean proposal + unified diff
    monkeypatch.setattr(
        worktree_merge,
        "run_agent",
        lambda *_a, **_kw: "<merged>\ncombined main + worktree\n</merged>",
    )
    proposed = ai_resolve_conflicts(repo, rec.worktree_id)
    assert len(proposed["proposals"]) == 1
    assert proposed["proposals"][0]["content"] == "combined main + worktree"
    assert "combined main + worktree" in proposed["proposals"][0]["diff"]

    # Refusing markers or traversal on apply
    with pytest.raises(WorktreeError, match="conflict markers"):
        apply_conflict_resolutions(repo, rec.worktree_id, {"main.tex": ">>>>>>> bad"})
    with pytest.raises(WorktreeError, match="outside worktree"):
        apply_conflict_resolutions(repo, rec.worktree_id, {"../escape.tex": "x"})

    # Apply approved resolution -> commits sync
    applied = apply_conflict_resolutions(
        repo, rec.worktree_id, {"main.tex": "combined main + worktree\n"}
    )
    assert applied == {"applied": ["main.tex"], "committed": True}

    # Diff shows main.tex changed
    d = worktree_diff(repo, rec.worktree_id)
    assert any(f["path"] == "main.tex" for f in d["files"])

    # Dirty worktree / dirty main / compile gate failure checks
    (wt / "scratch.txt").write_text("dirty\n", encoding="utf-8")
    (repo / "main_dirty.txt").write_text("dirty\n", encoding="utf-8")
    monkeypatch.setattr(
        worktree_merge.LatexCompiler,
        "compile",
        lambda *_a, **_kw: SimpleNamespace(success=False),
    )
    dirty_val = validate_merge(repo, rec.worktree_id, compile_check=True)
    assert not dirty_val["ok"] and dirty_val["checks"]["compile_ok"] is False
    (wt / "scratch.txt").unlink()
    (repo / "main_dirty.txt").unlink()

    # Passing compile gate + exclusive merge into main (worktree NOT auto-deleted)
    monkeypatch.setattr(
        worktree_merge.LatexCompiler,
        "compile",
        lambda *_a, **_kw: SimpleNamespace(success=True),
    )
    merged = merge_to_main(repo, rec.worktree_id, compile_check=True)
    assert merged["merged"] is True and merged["into"] == main_br
    assert (repo / "main.tex").read_text(encoding="utf-8") == "combined main + worktree\n"
    assert wt.is_dir()  # cleanup is independent!


def test_worktree_merge_error_guards_and_web_routes(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = sample_git_repo
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper", local_path=repo, overleaf_id="local_only")
    reg.set_active("paper")

    for fn in (worktree_diff, sync_from_main, ai_resolve_conflicts, validate_merge):
        with pytest.raises(WorktreeError):
            fn(repo, "main")
    with pytest.raises(WorktreeError):
        apply_conflict_resolutions(repo, "main", {})
    with pytest.raises(WorktreeError, match="not found"):
        merge_to_main(repo, "wt-missing")

    # Non-conflict merge failure branch (e.g. git merge returns error with no unmerged files)
    rec = create_worktree(repo, "Err Branch")
    orig_git = worktree_merge._git

    def fake_git(cwd: Path, *args: str, check: bool = True) -> Any:
        if args and args[0] == "merge":
            return SimpleNamespace(returncode=1, stdout="", stderr="fatal: merge error")
        return orig_git(cwd, *args, check=check)

    monkeypatch.setattr(worktree_merge, "_git", fake_git)
    with pytest.raises(WorktreeError, match="fatal: merge error"):
        sync_from_main(repo, rec.worktree_id)
    monkeypatch.setattr(worktree_merge, "_git", orig_git)

    # Non-git error on _git(check=True)
    with pytest.raises(WorktreeError):
        worktree_merge._git(repo, "rev-parse", "no-such-ref")

    # Web routes exercise both 200 and 400 paths
    with TestClient(create_app(config_dir=config_dir)) as client:
        wid = rec.worktree_id
        assert client.get(f"/api/worktrees/{wid}/diff").status_code == 200
        assert client.get("/api/worktrees/main/diff").status_code == 400
        assert client.post(f"/api/worktrees/{wid}/sync-from-main").status_code == 200
        assert client.post("/api/worktrees/main/sync-from-main").status_code == 400
        assert client.post(f"/api/worktrees/{wid}/resolve-conflicts", json={}).status_code == 200
        assert client.post("/api/worktrees/main/resolve-conflicts", json={}).status_code == 400
        assert (
            client.post(
                f"/api/worktrees/{wid}/apply-resolutions", json={"resolutions": {}, "commit": False}
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/worktrees/main/apply-resolutions", json={"resolutions": {}, "commit": False}
            ).status_code
            == 400
        )
        assert client.post(f"/api/worktrees/{wid}/validate", json={}).status_code == 200
        assert client.post("/api/worktrees/main/validate", json={}).status_code == 400
        assert client.post(f"/api/worktrees/{wid}/merge", json={}).status_code == 200
        assert client.post("/api/worktrees/wt-missing/merge", json={}).status_code == 400


def test_ide_workspace_routes_follow_active_worktree_and_per_file_diff(
    config_dir: Path, sample_git_repo: Path
) -> None:
    repo = sample_git_repo
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="ide_wt_paper", local_path=repo, overleaf_id="local_only")
    reg.set_active("ide_wt_paper")
    rec = create_worktree(repo, "ide-view")
    wt_path = repo / rec.rel_path

    with TestClient(create_app(config_dir=config_dir)) as client:
        # Activate worktree -> IDE file content reads & writes inside the worktree
        assert client.post(f"/api/worktrees/{rec.worktree_id}/activate").status_code == 200
        updated = (wt_path / "main.tex").read_text(encoding="utf-8") + "% wt-only line\n"
        put = client.put("/api/files/content", json={"path": "main.tex", "content": updated})
        assert put.status_code == 200
        assert "% wt-only line" in (wt_path / "main.tex").read_text(encoding="utf-8")
        assert "% wt-only line" not in (repo / "main.tex").read_text(encoding="utf-8")

        # Per-file diff includes uncommitted worktree edits with status and patch
        diff_res = client.get(f"/api/worktrees/{rec.worktree_id}/diff")
        assert diff_res.status_code == 200
        diff_data = diff_res.json()
        assert diff_data["added"] >= 1
        assert diff_data["files"][0]["path"] == "main.tex"
        assert diff_data["files"][0]["status"] == "M"
        assert "+% wt-only line" in diff_data["files"][0]["patch"]

        # Switch back to main -> IDE file content reads main.tex from primary repo
        assert client.post("/api/worktrees/main/activate").status_code == 200
        main_content = client.get("/api/files/content", params={"path": "main.tex"}).json()
        assert "% wt-only line" not in main_content["content"]
