"""Tests for native Git worktrees: registry, manager, lifecycle, CLI, and Web API."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from leafgit.cli import app as cli_app
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app
from leafgit.worktree_lifecycle import WorkspacePinRegistry, cleanup_worktree, transcripts_dir
from leafgit.worktree_manager import (
    WorktreeError,
    create_worktree,
    ensure_git_exclude,
    git_common_dir,
    guard_git_clean,
    list_git_worktrees,
    read_main_file,
    remove_worktree,
    resolve_workspace_path,
    slugify_name,
    worktree_diff_stats,
    worktree_status_summary,
)
from leafgit.worktree_registry import WorktreeRecord, WorktreeRegistry, WorktreeRegistryError

runner = CliRunner()


def _client(config_dir: Path, repo: Path) -> TestClient:
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper", local_path=repo, overleaf_id="local_only")
    reg.set_active("paper")
    return TestClient(create_app(config_dir=config_dir))


def test_slugify_and_git_clean_guard(tmp_path: Path) -> None:
    assert slugify_name("Intro / Revision 2!") == "intro-revision-2"
    with pytest.raises(WorktreeError, match="letter or digit"):
        slugify_name("!!!")
    guard_git_clean(["-fd"], tmp_path, tmp_path)
    guard_git_clean(["-fd", "--", "-x"], tmp_path, tmp_path)
    guard_git_clean(["-fdx"], tmp_path / "sub", tmp_path)
    for bad in (["-x"], ["-X"], ["-fdx"], ["-fdX"]):
        with pytest.raises(WorktreeError, match="Refused"):
            guard_git_clean(bad, tmp_path, tmp_path)


def test_worktree_registry_crud_and_errors(tmp_path: Path) -> None:
    reg = WorktreeRegistry(tmp_path)
    assert reg.list_records() == []
    assert reg.active() is None
    assert reg.set_active(None) is None
    assert reg.set_active("main") is None

    rec = WorktreeRecord(
        worktree_id="wt-a",
        name="a",
        branch="leafgit/wt/a",
        rel_path=".leafgit/worktrees/a",
        created_at="2026-12-13T00:00:00+00:00",
    )
    reg.register(rec, activate=False)
    assert reg.active() is None
    assert reg.set_active("wt-a") == rec
    assert reg.active() == rec
    with pytest.raises(WorktreeRegistryError, match="already exists"):
        reg.register(rec)
    with pytest.raises(WorktreeRegistryError, match="not registered"):
        reg.set_active("wt-missing")

    updated = reg.set_sessions("wt-a", primary_session_id=10, popup_session_id=11)
    assert (updated.primary_session_id, updated.popup_session_id) == (10, 11)
    updated2 = reg.set_sessions("wt-a")
    assert (updated2.primary_session_id, updated2.popup_session_id) == (10, 11)
    with pytest.raises(WorktreeRegistryError, match="not registered"):
        reg.set_sessions("wt-missing", primary_session_id=1)

    removed = reg.remove("wt-a")
    assert removed.worktree_id == "wt-a" and reg.active() is None
    # Removing a non-active worktree keeps active intact
    rec_b = rec.model_copy(update={"worktree_id": "wt-b", "name": "b"})
    reg.register(rec, activate=True)
    reg.register(rec_b, activate=False)
    reg.remove("wt-b")
    assert reg.active() == rec

    with pytest.raises(WorktreeRegistryError, match="not registered"):
        reg.remove("wt-missing")

    reg.registry_file.write_text("{broken", encoding="utf-8")
    with pytest.raises(WorktreeRegistryError, match="Corrupted"):
        reg.load()


def test_worktree_lifecycle_and_git_operations(sample_git_repo: Path) -> None:
    repo = sample_git_repo
    # Ensure git exclude is idempotent and does not touch .gitignore
    gitignore_before = (
        (repo / ".gitignore").read_text(encoding="utf-8")
        if (repo / ".gitignore").exists()
        else None
    )
    exc_file = ensure_git_exclude(repo)
    assert ".leafgit/" in exc_file.read_text(encoding="utf-8")
    ensure_git_exclude(repo)  # idempotent
    assert exc_file.read_text(encoding="utf-8").count(".leafgit/") == 1
    if gitignore_before is not None:
        assert (repo / ".gitignore").read_text(encoding="utf-8") == gitignore_before

    # Create worktree
    rec = create_worktree(repo, "Intro Polish")
    assert rec.worktree_id == "wt-intro-polish"
    assert rec.branch == "leafgit/wt/intro-polish"
    wt_path = repo / rec.rel_path
    assert wt_path.is_dir()
    assert git_common_dir(wt_path) == git_common_dir(repo)
    with pytest.raises(WorktreeError, match="already exists"):
        create_worktree(repo, "Intro Polish")

    # List porcelain
    wts = list_git_worktrees(repo)
    assert len(wts) >= 2

    # Resolve workspace path
    p_wt, is_main, r_wt = resolve_workspace_path(repo)
    assert p_wt == wt_path.resolve() and not is_main and r_wt == rec
    p_main, is_main2, r_main = resolve_workspace_path(repo, "main")
    assert p_main == repo.resolve() and is_main2 and r_main is None
    with pytest.raises(WorktreeError, match="not found"):
        resolve_workspace_path(repo, "wt-nope")

    # Edit inside worktree and commit -> diff stats + read_main_file
    (wt_path / "main.tex").write_text("changed line\n", encoding="utf-8")
    subprocess.run(["git", "add", "main.tex"], cwd=wt_path, check=True)
    subprocess.run(["git", "commit", "-m", "edit in wt"], cwd=wt_path, check=True)
    (wt_path / "untracked.txt").write_text("dirty\n", encoding="utf-8")
    main_branch = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=repo,
        text=True,
        capture_output=True,
        check=True,
    ).stdout.strip()
    stats = worktree_diff_stats(wt_path, base_ref=main_branch)
    assert (
        stats["files"] == 2
        and stats["added"] >= 2
        and stats["dirty"] == 1
        and stats["dirty_files"] == ["untracked.txt"]
    )
    assert "documentclass" in read_main_file(repo, "main.tex", ref=main_branch)
    with pytest.raises(WorktreeError, match="Invalid repository path"):
        read_main_file(repo, "../secret", ref=main_branch)
    with pytest.raises(WorktreeError, match="Invalid Git ref"):
        read_main_file(repo, "main.tex", ref="--evil")

    summary = worktree_status_summary(repo)
    assert summary["active_worktree_id"] == rec.worktree_id
    assert len(summary["worktrees"]) == 1 and summary["worktrees"][0]["active"]

    # Pin blocks cleanup
    pins = WorkspacePinRegistry()
    pins.pin("run-1", rec.worktree_id)
    assert pins.worktree_of("run-1") == rec.worktree_id
    assert pins.has_active_runs(rec.worktree_id)
    with pytest.raises(WorktreeError, match="active"):
        cleanup_worktree(repo, rec.worktree_id, pins)
    assert pins.unpin("run-1") == rec.worktree_id

    # Cleanup removes worktree, branch, and transcripts
    tdir = transcripts_dir(repo, rec.worktree_id)
    tdir.mkdir(parents=True)
    (tdir / "transcript.jsonl").write_text("{}\n", encoding="utf-8")
    res = cleanup_worktree(repo, rec.worktree_id, pins, force=True)
    assert res["removed_transcripts"] is True and not wt_path.exists() and not tdir.exists()

    # Fallback to main when no active worktree
    p_def, is_main3, r_def = resolve_workspace_path(repo)
    assert p_def == repo.resolve() and is_main3 and r_def is None

    # Removing missing worktree errors
    with pytest.raises(WorktreeError, match="not found"):
        remove_worktree(repo, "wt-missing")

    # Missing folder on disk error
    rec2 = create_worktree(repo, "Gone Dir")
    import shutil

    shutil.rmtree(repo / rec2.rel_path)
    with pytest.raises(WorktreeError, match="missing on disk"):
        resolve_workspace_path(repo, rec2.worktree_id)
    summary2 = worktree_status_summary(repo)
    assert summary2["worktrees"][0]["exists"] is False
    res2 = cleanup_worktree(repo, rec2.worktree_id, pins)
    assert res2["removed_transcripts"] is False

    # Corrupted registry propagates as WorktreeError
    WorktreeRegistry(repo).registry_file.write_text("{bad", encoding="utf-8")
    with pytest.raises(WorktreeError, match="Corrupted"):
        worktree_status_summary(repo)


def test_worktree_cli_and_web_api(config_dir: Path, sample_git_repo: Path) -> None:
    with _client(config_dir, sample_git_repo) as client:
        # Web API CRUD
        res = client.get("/api/worktrees")
        assert res.status_code == 200 and res.json()["worktrees"] == []

        created = client.post("/api/worktrees", json={"name": "Draft Sec 2"})
        assert created.status_code == 201
        wid = created.json()["worktree"]["worktree_id"]
        assert client.post("/api/worktrees", json={"name": "Draft Sec 2"}).status_code == 400

        listed = client.get("/api/worktrees").json()
        assert listed["active_worktree_id"] == wid and len(listed["worktrees"]) == 1

        assert client.post("/api/worktrees/main/activate").json()["active_worktree_id"] is None
        assert client.post(f"/api/worktrees/{wid}/activate").json()["active_worktree_id"] == wid
        assert client.post("/api/worktrees/wt-nope/activate").status_code == 404

        assert client.delete("/api/worktrees/wt-nope").status_code == 400
        assert client.delete(f"/api/worktrees/{wid}").status_code == 200

        # Corrupted registry gives 400 on GET
        WorktreeRegistry(sample_git_repo).registry_file.write_text("{bad", encoding="utf-8")
        assert client.get("/api/worktrees").status_code == 400
        WorktreeRegistry(sample_git_repo).registry_file.unlink()

    # CLI commands
    assert runner.invoke(cli_app, ["worktree", "create", "CLI WT"]).exit_code == 0
    assert runner.invoke(cli_app, ["worktree", "create", "CLI WT"]).exit_code == 1
    out = runner.invoke(cli_app, ["worktree", "list"]).stdout
    assert "wt-cli-wt" in out
    assert runner.invoke(cli_app, ["worktree", "switch", "main"]).exit_code == 0
    assert runner.invoke(cli_app, ["worktree", "switch", "wt-nope"]).exit_code == 1
    assert runner.invoke(cli_app, ["worktree", "remove", "wt-cli-wt"]).exit_code == 0
    assert runner.invoke(cli_app, ["worktree", "remove", "wt-cli-wt"]).exit_code == 1

    WorktreeRegistry(sample_git_repo).registry_file.write_text("{bad", encoding="utf-8")
    assert runner.invoke(cli_app, ["worktree", "list"]).exit_code == 1


def test_worktree_delete_returns_409_when_pinned(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from leafgit import worktree_lifecycle

    monkeypatch.setattr(
        worktree_lifecycle.WorkspacePinRegistry,
        "active_runs",
        lambda _self, _wid: ["run-live"],
    )
    with _client(config_dir, sample_git_repo) as client:
        wid = client.post("/api/worktrees", json={"name": "Pinned"}).json()["worktree"][
            "worktree_id"
        ]
        assert client.delete(f"/api/worktrees/{wid}").status_code == 409


def test_exclude_adds_newline_and_diff_handles_binary(sample_git_repo: Path) -> None:
    repo = sample_git_repo
    exc = git_common_dir(repo) / "info" / "exclude"
    exc.write_text("*.tmp", encoding="utf-8")  # no trailing newline
    ensure_git_exclude(repo)
    assert exc.read_text(encoding="utf-8") == "*.tmp\n.leafgit/\n"
    rec = create_worktree(repo, "Bin")
    wt = repo / rec.rel_path
    (wt / "img.bin").write_bytes(b"\x00\x01\x02")
    subprocess.run(["git", "add", "img.bin"], cwd=wt, check=True)
    subprocess.run(["git", "commit", "-m", "bin"], cwd=wt, check=True)
    main_branch = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=repo,
        text=True,
        capture_output=True,
        check=True,
    ).stdout.strip()
    stats = worktree_diff_stats(wt, base_ref=main_branch)
    assert stats["files"] == 1 and stats["added"] == 0 and stats["deleted"] == 0
    assert worktree_diff_stats(wt, base_ref="nonexistent-ref")["files"] == 0
    assert json.loads((repo / ".leafgit/registry/worktrees.json").read_text())["version"] == 1
    with pytest.raises(WorktreeError):
        read_main_file(repo, "does-not-exist.tex", ref=main_branch)


def test_git_worktree_legacy_routes_mcp_and_remote_bridge(
    config_dir: Path, sample_git_repo: Path
) -> None:
    from leafgit import mcp_server
    from leafgit.agent_sessions import AgentSessionStore
    from leafgit.remote_bridge import process_remote_sync_event

    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper", local_path=sample_git_repo, overleaf_id="local_only")
    reg.set_active("paper")

    # MCP git_worktrees_status
    st = mcp_server.git_worktrees_status()
    assert st["project"] == "paper" and isinstance(st["worktrees"], list)

    # remote_bridge sync with assistant-only message (no user_msg)
    store = AgentSessionStore(config_dir=config_dir)
    process_remote_sync_event(
        {"provider": "claude", "assistant_message": "assistant only"},
        session_store=store,
        repo_path=sample_git_repo,
        project="paper",
    )

    rec = create_worktree(sample_git_repo, "Git Route WT")
    with TestClient(create_app(config_dir=config_dir)) as client:
        assert client.get("/api/git/worktrees").status_code == 200
        assert client.get("/api/git/file-freshness", params={"path": "main.tex"}).status_code == 200
        assert (
            client.get("/api/git/worktree-diff", params={"branch": rec.branch}).status_code == 200
        )
        assert client.get("/api/git/worktree-diff", params={"branch": "no-such"}).status_code == 400
        assert client.post("/api/git/merge-branch", json={"branch": rec.branch}).status_code == 200
        assert client.post("/api/git/merge-branch", json={"branch": "no-such"}).status_code == 400


def test_cli_worktrees_and_git_ops_branches(config_dir: Path, sample_git_repo: Path) -> None:
    from leafgit.agent_sessions import AgentSessionStore
    from leafgit.git_ops import GitError, GitManager
    from leafgit.remote_bridge import process_remote_sync_event

    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper", local_path=sample_git_repo, overleaf_id="local_only")
    reg.set_active("paper")

    store = AgentSessionStore(config_dir=config_dir)
    for payload in (
        {"provider": "claude", "session_uid": "u1", "user_message": "first"},
        {"provider": "claude", "session_uid": "u1", "user_message": "user only"},
    ):
        process_remote_sync_event(
            payload,
            session_store=store,
            repo_path=sample_git_repo,
            project="paper",
        )

    gm = GitManager(sample_git_repo)
    assert runner.invoke(cli_app, ["worktrees"]).exit_code == 0

    rec = create_worktree(sample_git_repo, "Ahead WT")
    wt = sample_git_repo / rec.rel_path
    (wt / "main.tex").write_text("ahead edit\n", encoding="utf-8")
    subprocess.run(["git", "add", "main.tex"], cwd=wt, check=True)
    subprocess.run(["git", "commit", "-m", "ahead"], cwd=wt, check=True)
    assert gm.file_freshness("main.tex")["is_stale"] is True
    assert gm.worktree_diff(rec.branch, file_path="main.tex")

    det = sample_git_repo / ".leafgit" / "worktrees" / "det"
    subprocess.run(
        ["git", "worktree", "add", "--detach", str(det), "HEAD"],
        cwd=sample_git_repo,
        check=True,
    )
    (sample_git_repo / "main.tex").write_text("diverged main\n", encoding="utf-8")
    subprocess.run(["git", "add", "main.tex"], cwd=sample_git_repo, check=True)
    subprocess.run(["git", "commit", "-m", "main diverge"], cwd=sample_git_repo, check=True)
    assert any(w["freshness"] == "diverged" for w in gm.list_worktrees())
    with pytest.raises(GitError, match="empty"):
        gm.merge_branch("   ")
    with pytest.raises(GitError, match="conflict"):
        gm.merge_branch(rec.branch)
    subprocess.run(
        ["git", "worktree", "remove", "--force", str(det)],
        cwd=sample_git_repo,
        check=True,
    )


def test_workspace_info_falls_back_to_main_when_active_worktree_dir_missing(
    config_dir: Path, sample_git_repo: Path
) -> None:
    """Deleting an active worktree directory mid-request never causes HTTP 500."""
    import shutil

    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="wt-fallback", local_path=sample_git_repo, overleaf_id="local_only")
    reg.set_active("wt-fallback")
    rec = create_worktree(sample_git_repo, "vanish-wt")
    WorktreeRegistry(sample_git_repo).set_active(rec.worktree_id)
    shutil.rmtree(sample_git_repo / rec.rel_path)

    with TestClient(create_app(config_dir=config_dir)) as client:
        r = client.get("/api/files/content?path=main.tex")
        assert r.status_code == 200
        assert "content" in r.json()


def test_remove_retries_when_the_folder_is_busy(
    sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from leafgit import worktree_manager as wm

    monkeypatch.setattr(wm.time, "sleep", lambda _s: None)
    real = wm._git
    busy = subprocess.CompletedProcess([], 1, "", "error: failed to delete: Directory not empty")

    def flaky(cwd: Path, *args: str, check: bool = True) -> Any:
        if args[:2] == ("worktree", "remove") and flaky.left:
            flaky.left -= 1
            return busy
        return real(cwd, *args, check=check)

    flaky.left = 2  # type: ignore[attr-defined]
    monkeypatch.setattr(wm, "_git", flaky)
    rec = create_worktree(sample_git_repo, "busy-one")
    remove_worktree(sample_git_repo, rec.worktree_id)
    assert not (sample_git_repo / rec.rel_path).exists()

    # Always busy: refused without force, cleared by hand with force, other errors pass through.
    rec = create_worktree(sample_git_repo, "busy-two")
    flaky.left = 99  # type: ignore[attr-defined]
    with pytest.raises(WorktreeError, match="not empty"):
        remove_worktree(sample_git_repo, rec.worktree_id)
    remove_worktree(sample_git_repo, rec.worktree_id, force=True)
    assert not (sample_git_repo / rec.rel_path).exists()

    rec = create_worktree(sample_git_repo, "other-err")
    busy.stderr = ""
    flaky.left = 1  # type: ignore[attr-defined]
    with pytest.raises(WorktreeError, match="remove failed"):
        remove_worktree(sample_git_repo, rec.worktree_id)
