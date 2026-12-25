"""Phase 3 tests: Worktree Merge Center, main->worktree sync, AI 3-way conflict resolution."""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from leafgit import mcp_server, worktree_merge
from leafgit.git_ops import GitManager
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

    # Dirty worktree / tracked dirty main / compile gate failure checks
    (wt / "scratch.txt").write_text("dirty\n", encoding="utf-8")
    orig_extra = (repo / "extra.tex").read_text(encoding="utf-8")
    (repo / "extra.tex").write_text("dirty on main\n", encoding="utf-8")
    # Non-colliding untracked metadata on main (e.g. .agents/issues) must NOT block merge!
    (repo / ".agents" / "issues").mkdir(parents=True, exist_ok=True)
    (repo / ".agents" / "issues" / "note.md").write_text("issue\n", encoding="utf-8")
    monkeypatch.setattr(
        worktree_merge.LatexCompiler,
        "compile",
        lambda *_a, **_kw: SimpleNamespace(success=False),
    )
    dirty_val = validate_merge(repo, rec.worktree_id, compile_check=True)
    assert not dirty_val["ok"] and dirty_val["checks"]["compile_ok"] is False
    # Uncommitted work in main is kept and never an error (MD01)
    assert "extra.tex" in dirty_val["main_dirty_files"]
    assert dirty_val["main_dirty_count"] == len(dirty_val["main_dirty_files"])
    assert dirty_val["checks"]["main_clean"] is True
    assert not any("Main repository" in e for e in dirty_val["errors"])
    (wt / "scratch.txt").unlink()
    (repo / "extra.tex").write_text(orig_extra, encoding="utf-8")
    before = (repo / "main.tex").read_bytes()
    with pytest.raises(WorktreeError, match="(?i)compil"):
        merge_to_main(repo, rec.worktree_id, compile_check=True)
    assert (repo / "main.tex").read_bytes() == before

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


def test_worktree_untracked_diff_commit_abort_auto_commit_and_git_routes(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from leafgit.worktree_manager import _untracked_line_count
    from leafgit.worktree_merge import (
        _format_dirty_preview,
        _identity_args,
        _untracked_file_diff,
        abort_worktree_merge,
        commit_worktree,
    )

    repo = sample_git_repo
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper_wt2", local_path=repo, overleaf_id="local_only")
    reg.set_active("paper_wt2")

    # Helper edge cases: untracked binary/missing/OSError, preview >5
    assert _format_dirty_preview(["a", "b", "c", "d", "e", "f"]) == "a, b, c, d, e (+1 more)"
    bin_f = repo / "bin.dat"
    bin_f.write_bytes(b"\x00\x01\x02")
    assert _untracked_line_count(bin_f) == 0
    assert _untracked_line_count(repo / "missing.txt") == 0
    assert _untracked_file_diff(repo, "bin.dat") == (0, "")
    assert _untracked_file_diff(repo, "missing.txt") == (0, "")
    empty_f = repo / "empty.txt"
    empty_f.write_text("", encoding="utf-8")
    assert _untracked_file_diff(repo, "empty.txt")[0] == 0
    bin_f.unlink()
    empty_f.unlink()

    orig_read = Path.read_bytes
    monkeypatch.setattr(
        Path,
        "read_bytes",
        lambda self: (
            (_ for _ in ()).throw(OSError("io")) if self.name == "io.txt" else orig_read(self)
        ),
    )
    io_f = repo / "io.txt"
    io_f.write_text("hi\n", encoding="utf-8")
    assert _untracked_line_count(io_f) == 0
    assert _untracked_file_diff(repo, "io.txt") == (0, "")
    monkeypatch.setattr(Path, "read_bytes", orig_read)
    io_f.unlink()

    # _identity_args fallback when git config user.name/user.email are unset
    orig_git = worktree_merge._git
    monkeypatch.setattr(
        worktree_merge,
        "_git",
        lambda cwd, *a, check=True: SimpleNamespace(returncode=1, stdout="", stderr=""),
    )
    assert _identity_args(repo) == ["-c", "user.name=LeafGit", "-c", "user.email=leafgit@local"]
    monkeypatch.setattr(worktree_merge, "_git", orig_git)

    # Create worktree with untracked text + binary files -> visible in worktree_diff & API
    rec = create_worktree(repo, "auto-merge")
    wt = repo / rec.rel_path
    (wt / "new_section.tex").write_text("\\section{New}\nLine 2\n", encoding="utf-8")
    (wt / "img.bin").write_bytes(b"\x00PNG")
    # Also exercise dedup when an untracked path already appears in seen
    d = worktree_diff(repo, rec.worktree_id)
    assert any(
        f["path"] == "new_section.tex" and f["untracked"] and f["added"] == 2 for f in d["files"]
    )
    assert any(f["path"] == "img.bin" and f["untracked"] and f["added"] == 0 for f in d["files"])
    assert "+\\section{New}" in d["diff"]

    # Error guards on commit_worktree & abort_worktree_merge
    with pytest.raises(WorktreeError):
        commit_worktree(repo, "main", "msg")
    with pytest.raises(WorktreeError):
        commit_worktree(repo, rec.worktree_id, "   ")
    with pytest.raises(WorktreeError):
        abort_worktree_merge(repo, "main")
    assert abort_worktree_merge(repo, rec.worktree_id)["aborted"] is False

    # Web routes: commit, abort-merge, git/status, git/commit (with push guard), git/worktree-diff,
    # merge_to_main(auto_commit=True), and git/merge-branch auto-snapshot
    with TestClient(create_app(config_dir=config_dir)) as client:
        wid = rec.worktree_id
        client.post(f"/api/worktrees/{wid}/activate")
        gs = client.get("/api/git/status").json()
        assert gs["worktree_id"] == wid and gs["is_main"] is False
        assert "new_section.tex" in gs["status"]["untracked"]

        # Live git/worktree-diff includes uncommitted/untracked edits (with and without path)
        gd_all = client.get("/api/git/worktree-diff", params={"branch": rec.branch}).json()
        assert "+\\section{New}" in gd_all["diff"]
        gd_one = client.get(
            "/api/git/worktree-diff", params={"branch": rec.branch, "path": "new_section.tex"}
        ).json()
        assert "+\\section{New}" in gd_one["diff"]
        assert [f["path"] for f in gd_one["files"]] == ["new_section.tex"]
        assert any(f["path"] == "new_section.tex" for f in gd_all["files"])
        # Non-worktree branch falls through to GitManager.worktree_diff
        plain = client.get("/api/git/worktree-diff", params={"branch": "HEAD"})
        assert plain.status_code == 200 and plain.json()["files"] == []

        # Committing inside active worktree with push=True commits locally and explains why no push
        gc = client.post("/api/git/commit", json={"message": "wt commit", "push": True}).json()
        assert gc["commit"] and gc["pushed"] is False and "stay local" in gc["push_error"]
        assert (
            client.post(f"/api/worktrees/{wid}/commit", json={"message": "noop"}).json()[
                "committed"
            ]
            is False
        )
        assert client.post("/api/worktrees/main/commit", json={"message": "bad"}).status_code == 400
        assert client.post(f"/api/worktrees/{wid}/abort-merge").json()["aborted"] is False
        assert client.post("/api/worktrees/main/abort-merge").status_code == 400

        # Uncommitted edit -> validate(auto_commit=True) passes & merge(auto_commit=True) merges!
        (wt / "draft2.tex").write_text("auto committed\n", encoding="utf-8")
        val = client.post(f"/api/worktrees/{wid}/validate", json={"auto_commit": True}).json()
        assert val["ok"] is True
        mrg = client.post(f"/api/worktrees/{wid}/merge", json={"auto_commit": True}).json()
        assert mrg["merged"] is True and mrg["auto_committed"] is True
        assert (repo / "draft2.tex").read_text(encoding="utf-8") == "auto committed\n"
        # nothing is committed in main until the author commits the merged files
        assert mrg["commit"] is None and "draft2.tex" in mrg["landed_files"]
        assert "draft2.tex" in _git(repo, "status", "--porcelain")
        GitManager(repo).commit(mrg["commit_message"], paths=mrg["landed_files"])

        # An untracked file on main that collides is kept and asked about, never a refusal (MD01)
        (wt / "collide.tex").write_text("from wt\n", encoding="utf-8")
        commit_worktree(repo, wid, "add collide")
        (repo / "collide.tex").write_text("untracked on main\n", encoding="utf-8")
        (repo / "harmless_note.txt").write_text("ok\n", encoding="utf-8")
        col_val = validate_merge(repo, wid)
        assert col_val["ok"] and col_val["main_local_files"] == ["collide.tex"]
        assert col_val["checks"]["main_clean"] is False
        assert [c["path"] for c in col_val["local_conflicts"]] == ["collide.tex"]
        (repo / "collide.tex").unlink()
        # A staged rename lists both paths as uncommitted
        _git(repo, "mv", "draft2.tex", "draft2_moved.tex")
        ren_val = validate_merge(repo, wid)
        assert "draft2_moved.tex" in ren_val["main_dirty_files"]
        _git(repo, "reset", "--hard", "HEAD")

        # Abort-merge on an actual conflict inside worktree
        (repo / "main.tex").write_text("main conflict v2\n", encoding="utf-8")
        _git(repo, "add", "main.tex")
        _git(repo, "commit", "-m", "main v2")
        (wt / "main.tex").write_text("wt conflict v2\n", encoding="utf-8")
        _git(wt, "add", "main.tex")
        _git(wt, "commit", "-m", "wt v2")
        assert sync_from_main(repo, wid)["status"] == "conflicts"
        assert client.post(f"/api/worktrees/{wid}/abort-merge").json()["aborted"] is True

        # POST /api/git/merge-branch auto-snapshots dirty worktree edits before merging
        rec2 = create_worktree(repo, "git-tab-merge")
        wt2 = repo / rec2.rel_path
        (wt2 / "from_git_tab.tex").write_text("live edit\n", encoding="utf-8")
        mb = client.post("/api/git/merge-branch", json={"branch": rec2.branch})
        assert mb.status_code == 200
        assert (repo / "from_git_tab.tex").read_text(encoding="utf-8") == "live edit\n"
