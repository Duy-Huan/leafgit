"""Tests for Track A: Project Lifecycle Management (domain, API, CLI)."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from leafgit import platforms
from leafgit import project_lifecycle as pl
from leafgit.agent_sessions import AgentSessionStore
from leafgit.cli import app as cli_app
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app
from leafgit.web.project_routes import count_active_runs


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def _bare_remote(tmp_path: Path, name: str = "paper-remote") -> Path:
    src = tmp_path / f"{name}-src"
    src.mkdir(parents=True)
    (src / "manuscript.tex").write_text(
        "\\documentclass{article}\n\\begin{document}Hi\\end{document}\n", encoding="utf-8"
    )
    _git(src, "init", "-b", "main")
    _git(src, "add", "-A")
    _git(src, "commit", "-m", "initial")
    bare = tmp_path / f"{name}.git"
    _git(tmp_path, "clone", "--bare", str(src), str(bare))
    return bare


# ---------------------------------------------------------------------------
# Path safety, inspection, folder browsing, bootstrap
# ---------------------------------------------------------------------------


def test_blocked_reason_guards(tmp_path: Path) -> None:
    assert "system" in pl.blocked_reason(Path("/")).lower()
    assert "system" in pl.blocked_reason(Path.home().resolve()).lower()
    assert "installation" in pl.blocked_reason(platforms.ROOT.resolve()).lower()
    assert "installation" in pl.blocked_reason((platforms.ROOT / "leafgit").resolve()).lower()
    wt = tmp_path / "proj" / ".leafgit" / "worktrees" / "wt1"
    wt.mkdir(parents=True)
    assert "worktree" in pl.blocked_reason(wt.resolve()).lower()
    ok = tmp_path / "good-paper"
    ok.mkdir()
    assert pl.blocked_reason(ok.resolve()) == ""


def test_find_main_tex_and_inspect_and_browse(
    config_dir: Path, sample_git_repo: Path, tmp_path: Path
) -> None:
    reg = ProjectRegistry(config_dir)

    # main.tex detection: explicit main.tex, else \documentclass scan, else fallback
    assert pl.find_main_tex(sample_git_repo) == "main.tex"
    alt = tmp_path / "alt-paper"
    alt.mkdir()
    (alt / "a_notes.tex").write_text("% just notes\n", encoding="utf-8")
    (alt / "b_draft.tex").write_text("\\documentclass{IEEEtran}\n", encoding="utf-8")
    assert pl.find_main_tex(alt) == "b_draft.tex"
    empty = tmp_path / "empty-paper"
    empty.mkdir()
    assert pl.find_main_tex(empty) == "main.tex"

    # inspect missing folder
    with pytest.raises(pl.LifecycleError, match="No such folder"):
        pl.inspect_folder(reg, str(tmp_path / "missing"))

    # inspect git repo with origin remote and .leafgit dir
    bare = _bare_remote(tmp_path)
    _git(sample_git_repo, "remote", "add", "origin", str(bare))
    (sample_git_repo / ".leafgit").mkdir()
    info = pl.inspect_folder(reg, str(sample_git_repo))
    assert info["is_git_repo"] is True
    assert info["has_tex_files"] is True
    assert info["has_leafgit_dir"] is True
    assert info["already_registered"] == ""
    assert info["blocked"] == ""
    assert info["branch"] == "main"
    assert info["remote"] == str(bare)
    assert info["main_tex"] == "main.tex"

    # inspect plain folder with nested .tex
    nested = tmp_path / "nested-tex"
    (nested / "sections").mkdir(parents=True)
    (nested / "sections" / "intro.tex").write_text("hi\n", encoding="utf-8")
    ninfo = pl.inspect_folder(reg, str(nested))
    assert ninfo["is_git_repo"] is False
    assert ninfo["has_tex_files"] is True
    assert ninfo["has_leafgit_dir"] is False

    # register sample_git_repo and browse parent folder
    reg.add_project("paper1", sample_git_repo, "local_only")
    listed = pl.browse_folders(reg, str(tmp_path))
    by_name = {f["name"]: f for f in listed["folders"]}
    assert by_name[sample_git_repo.name]["is_git_repo"] is True
    assert by_name[sample_git_repo.name]["has_tex_files"] is True
    assert by_name[sample_git_repo.name]["already_registered"] == "paper1"
    assert by_name[alt.name]["is_git_repo"] is False
    assert by_name[alt.name]["has_tex_files"] is True

    # invalid relative path -> LifecycleError
    with pytest.raises(pl.LifecycleError, match="full path"):
        pl.browse_folders(reg, "relative/path")


def test_bootstrap_project_all_states_and_guards(
    config_dir: Path, sample_git_repo: Path, tmp_path: Path
) -> None:
    reg = ProjectRegistry(config_dir)

    # Missing, blocked, invalid explicit name
    with pytest.raises(pl.LifecycleError, match="No such folder"):
        pl.bootstrap_project(reg, str(tmp_path / "nope"))
    with pytest.raises(pl.LifecycleError, match="system folder"):
        pl.bootstrap_project(reg, str(Path.home()))
    with pytest.raises(pl.LifecycleError, match="project name"):
        pl.bootstrap_project(reg, str(sample_git_repo), name="../bad name")

    # Plain folder without init_git refused; with init_git=True succeeds
    plain = tmp_path / "---"
    plain.mkdir()
    (plain / "article.tex").write_text("\\documentclass{article}\n", encoding="utf-8")
    with pytest.raises(pl.LifecycleError, match="not a Git repository"):
        pl.bootstrap_project(reg, str(plain), init_git=False)

    res = pl.bootstrap_project(reg, str(plain), init_git=True)
    assert res["name"] == "paper"  # fallback when sanitized folder name is empty
    assert res["initialized"] is True
    assert res["reattached"] is False
    assert res["main_tex"] == "article.tex"
    assert res["branch"] == "main"
    assert not (plain / ".gitignore").exists()  # never creates or touches .gitignore
    exclude = plain / ".git" / "info" / "exclude"
    assert ".leafgit/" in exclude.read_text(encoding="utf-8").splitlines()

    # Already registered -> refused
    with pytest.raises(pl.LifecycleError, match="Already a project"):
        pl.bootstrap_project(reg, str(plain))

    # Existing .git repo + existing .leafgit/ -> re-attach preserves state and .gitignore
    (sample_git_repo / ".gitignore").write_text("*.aux\n", encoding="utf-8")
    (sample_git_repo / ".leafgit").mkdir(exist_ok=True)
    sentinel = sample_git_repo / ".leafgit" / "sync_state.json"
    sentinel.write_text('{"keep": true}', encoding="utf-8")
    # Pre-seed .git/info/exclude with .leafgit/ to exercise idempotent branch
    excl_path = sample_git_repo / ".git" / "info" / "exclude"
    excl_path.write_text(".leafgit/\n", encoding="utf-8")
    # Force duplicate name collision so suffixing (-2) is exercised
    res2 = pl.bootstrap_project(reg, str(sample_git_repo), name="paper")
    assert res2["name"] == "paper-2"
    assert res2["reattached"] is True
    assert res2["initialized"] is False
    assert sentinel.read_text(encoding="utf-8") == '{"keep": true}'
    assert (sample_git_repo / ".gitignore").read_text(encoding="utf-8") == "*.aux\n"
    assert excl_path.read_text(encoding="utf-8").splitlines().count(".leafgit/") == 1

    # _git_path absolute output branch + _init_git failure branch
    abs_excl = sample_git_repo / ".git" / "info" / "exclude"
    with patch.object(pl.GitManager, "run_raw") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess([], 0, str(abs_excl) + "\n", "")
        assert pl._git_path(sample_git_repo, "info/exclude") == abs_excl
    bad_plain = tmp_path / "bad-init"
    bad_plain.mkdir()
    with patch.object(pl.GitManager, "run_raw") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess([], 1, "", "init boom")
        with pytest.raises(pl.LifecycleError, match="git init failed"):
            pl.bootstrap_project(reg, str(bad_plain), init_git=True)


# ---------------------------------------------------------------------------
# delete_check, delete_project, purge_trash
# ---------------------------------------------------------------------------


def test_delete_check_and_delete_modes_and_trash_purge(
    config_dir: Path, sample_git_repo: Path, tmp_path: Path
) -> None:
    reg = ProjectRegistry(config_dir)
    bare = _bare_remote(tmp_path, "keep-remote")
    _git(sample_git_repo, "remote", "add", "origin", str(bare))
    _git(sample_git_repo, "push", "-u", "origin", "main", "--force")

    # Add a worktree, dirty file, and unpushed commit
    pl._exclude_leafgit(sample_git_repo)
    wt = sample_git_repo / ".leafgit" / "worktrees" / "wt-a"
    wt.parent.mkdir(parents=True, exist_ok=True)
    _git(sample_git_repo, "worktree", "add", "-b", "wt-branch", str(wt))
    (sample_git_repo / "dirty.txt").write_text("untracked\n", encoding="utf-8")
    (sample_git_repo / "main.tex").write_text("% edit\n", encoding="utf-8")
    _git(sample_git_repo, "commit", "-am", "local unpushed")
    (wt / "wt_dirty.txt").write_text("dirty wt\n", encoding="utf-8")

    proj = reg.add_project("paper1", sample_git_repo, "local_only")
    chk = pl.delete_check(proj, active_runs=2)
    assert chk["active_runs"] == 2
    assert chk["worktrees_count"] == 1
    assert chk["dirty_files_count"] == 2
    assert chk["unpushed_commits"] == 1

    # Invalid mode
    with pytest.raises(pl.LifecycleError, match="Unknown mode"):
        pl.delete_project(reg, "paper1", "nuke", config_dir)

    # Blocked when active runs > 0
    with pytest.raises(pl.LifecycleError, match="still running"):
        pl.delete_project(reg, "paper1", "trash", config_dir, active_runs=1)

    # Unregister leaves 100% of files intact and allows re-attach
    unreg = pl.delete_project(reg, "paper1", "unregister", config_dir)
    assert unreg == {"removed": "paper1", "mode": "unregister"}
    assert sample_git_repo.is_dir() and (sample_git_repo / "main.tex").is_file()

    # Re-attach succeeds
    reattached = pl.bootstrap_project(reg, str(sample_git_repo), name="paper1")
    assert reattached["reattached"] is True

    # Trash mode calls before_delete, removes from registry, moves to config_dir/trash
    hook_called: list[str] = []
    trashed = pl.delete_project(
        reg,
        "paper1",
        "trash",
        config_dir,
        before_delete=lambda p: hook_called.append(p.name),
    )
    assert hook_called == ["paper1"]
    assert trashed["mode"] == "trash"
    trash_dest = Path(trashed["trash_path"])
    assert trash_dest.is_dir()
    assert not sample_git_repo.exists()
    # Remote bare repo is 100% untouched
    assert bare.is_dir() and _git(bare, "rev-parse", "main").stdout.strip()

    # purge_trash: empty dir, recent kept, old deleted, corrupt ignored
    assert pl.purge_trash(tmp_path / "no-trash") == 0
    assert pl.purge_trash(config_dir, days=7) == 0  # fresh entry kept
    meta_file = pl.trash_dir(config_dir) / f"{trash_dest.name}.json"
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    meta["deleted_at"] = time.time() - 8 * 86400
    meta_file.write_text(json.dumps(meta), encoding="utf-8")
    (pl.trash_dir(config_dir) / "corrupt.json").write_text("{bad", encoding="utf-8")
    assert pl.purge_trash(config_dir, days=7) == 1
    assert not trash_dest.exists() and not meta_file.exists()

    # Permanent delete + rollback on OSError + already-missing folder + blocked path
    p2 = tmp_path / "p2"
    p2.mkdir()
    reg.add_project("p2", p2, "local_only")
    with (
        patch("leafgit.project_lifecycle.shutil.rmtree", side_effect=OSError("disk busy")),
        pytest.raises(pl.LifecycleError, match="Could not remove"),
    ):
        pl.delete_project(reg, "p2", "permanent", config_dir)
    assert reg.get_project("p2").path == p2.resolve()  # restored on OSError!

    perm = pl.delete_project(reg, "p2", "permanent", config_dir)
    assert perm == {"removed": "p2", "mode": "permanent"}
    assert not p2.exists()

    # Missing folder on disk: delete_check returns 0s and delete_project cleans registry
    p3 = tmp_path / "p3"
    p3.mkdir()
    proj3 = reg.add_project("p3", p3, "local_only")
    p3.rmdir()
    assert pl.delete_check(proj3, 0) == {
        "active_runs": 0,
        "dirty_files_count": 0,
        "unpushed_commits": 0,
        "worktrees_count": 0,
    }
    assert pl.delete_project(reg, "p3", "permanent", config_dir) == {
        "removed": "p3",
        "mode": "permanent",
    }

    # Blocked path registered manually -> delete_project refuses
    reg.add_project("homeproj", Path.home(), "local_only")
    with pytest.raises(pl.LifecycleError, match="system folder"):
        pl.delete_project(reg, "homeproj", "permanent", config_dir)


# ---------------------------------------------------------------------------
# GitHub repos listing, URL/target validation, GitHubCloneJob
# ---------------------------------------------------------------------------


def test_github_repos_and_clone_validation(config_dir: Path, tmp_path: Path) -> None:
    assert pl.valid_clone_url("https://github.com/u/r.git") is True
    assert pl.valid_clone_url("ssh://git@github.com/u/r.git") is True
    assert pl.valid_clone_url("git@github.com:u/r.git") is True
    assert pl.valid_clone_url("http://insecure/repo.git") is False
    assert pl.valid_clone_url("--upload-pack=evil") is False
    assert pl.repo_name("https://github.com/u/my-paper.git") == "my-paper"
    assert pl.repo_name("git@github.com:u/.git") == "paper"

    reg = ProjectRegistry(config_dir)
    with pytest.raises(pl.LifecycleError, match="repository URL"):
        pl.prepare_clone_target(reg, "not-a-url", "", tmp_path)
    with pytest.raises(pl.LifecycleError, match="system folder"):
        pl.prepare_clone_target(reg, "https://github.com/u/r.git", str(Path.home()), tmp_path)

    occupied = tmp_path / "occupied"
    occupied.mkdir()
    (occupied / "f.txt").write_text("x", encoding="utf-8")
    with pytest.raises(pl.LifecycleError, match="not empty"):
        pl.prepare_clone_target(reg, "https://github.com/u/r.git", str(occupied), tmp_path)

    file_target = tmp_path / "afile"
    file_target.write_text("x", encoding="utf-8")
    with pytest.raises(pl.LifecycleError, match="not empty"):
        pl.prepare_clone_target(reg, "https://github.com/u/r.git", str(file_target), tmp_path)

    unwritable_parent = tmp_path / "ro-parent"
    unwritable_parent.mkdir()
    with (
        patch("leafgit.project_lifecycle.os.access", return_value=False),
        pytest.raises(pl.LifecycleError, match="Cannot write"),
    ):
        pl.prepare_clone_target(
            reg, "https://github.com/u/r.git", str(unwritable_parent / "sub"), tmp_path
        )

    existing_empty = tmp_path / "already-reg"
    existing_empty.mkdir()
    reg.add_project("already-reg", existing_empty, "local_only")
    with pytest.raises(pl.LifecycleError, match="already a project"):
        pl.prepare_clone_target(reg, "https://github.com/u/r.git", str(existing_empty), tmp_path)

    # list_github_repos: success, token passed via GH_TOKEN, auth error, OSError, bad JSON
    seen_env: dict[str, str] = {}

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen_env.clear()
        seen_env.update(kwargs["env"])
        assert "secret-pat" not in " ".join(cmd)
        return subprocess.CompletedProcess(
            cmd,
            0,
            json.dumps([{"nameWithOwner": "alice/paper"}, {"nameWithOwner": ""}]),
            "",
        )

    with patch("leafgit.project_lifecycle.subprocess.run", side_effect=fake_run):
        rows = pl.list_github_repos(token="secret-pat")
    assert seen_env["GH_TOKEN"] == "secret-pat"
    assert rows[0]["url"] == "https://github.com/alice/paper.git"
    assert rows[1]["url"] == ""

    with (
        patch("leafgit.project_lifecycle.subprocess.run", side_effect=OSError("no gh")),
        pytest.raises(pl.LifecycleError, match="not available"),
    ):
        pl.list_github_repos()

    with (
        patch(
            "leafgit.project_lifecycle.subprocess.run",
            return_value=subprocess.CompletedProcess([], 1, "", ""),
        ),
        pytest.raises(pl.GitHubAuthError, match="gh auth login"),
    ):
        pl.list_github_repos()

    with (
        patch(
            "leafgit.project_lifecycle.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0, "{invalid", ""),
        ),
        pytest.raises(pl.LifecycleError, match="unreadable"),
    ):
        pl.list_github_repos()


def test_github_clone_job_progress_pat_cancel_and_failures(
    config_dir: Path, tmp_path: Path
) -> None:
    reg = ProjectRegistry(config_dir)
    bare = _bare_remote(tmp_path, "clone-src")
    events: list[dict[str, Any]] = []

    # 1. Successful clone with PAT (askpass script cleaned up) and branch flag
    target = tmp_path / "cloned-ok"
    captured: dict[str, Any] = {}
    real_popen = subprocess.Popen

    def spy_popen(argv: list[str], **kwargs: Any) -> Any:
        if argv[:2] != ["git", "clone"]:
            return real_popen(argv, **kwargs)
        captured["argv"] = list(argv)
        captured["env"] = dict(kwargs["env"])
        captured["askpass_exists"] = os.path.exists(kwargs["env"]["GIT_ASKPASS"])
        # Rewrite fake https URL to local bare path so real git clone runs offline
        rewritten = [str(bare) if a == "https://github.com/u/clone-src.git" else a for a in argv]
        return real_popen(rewritten, **kwargs)

    with patch("leafgit.project_lifecycle.subprocess.Popen", side_effect=spy_popen):
        job = pl.GitHubCloneJob(
            reg,
            "https://github.com/u/clone-src.git",
            target,
            branch="main",
            token="ghp_supersecret123",
            name="cloned-paper",
            on_event=events.append,
        )
        job.start()
        job.join(timeout=15)

    assert job.status == "done"
    assert job.percent == 100
    assert job.project["name"] == "cloned-paper"
    assert job.project["main_tex"] == "manuscript.tex"
    assert "ghp_supersecret123" not in " ".join(captured["argv"])
    assert captured["askpass_exists"] is True
    assert not os.path.exists(captured["env"]["GIT_ASKPASS"])  # cleaned up in finally
    assert captured["env"]["LGIT_PAT"] == "ghp_supersecret123"
    assert any(ev["event_type"] == "import_progress" and ev["status"] == "done" for ev in events)
    assert not (target / ".gitignore").exists()
    assert ".leafgit/" in (target / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    # cancel after done is a safe no-op
    job.cancel()

    # 2. Cancel during clone -> cleans up partial folder
    partial = tmp_path / "cancelled-dir"
    partial.mkdir()
    (partial / "half.tmp").write_text("partial", encoding="utf-8")

    class SlowProc:
        def __init__(self) -> None:
            self.terminated = False
            self._chunks = iter(["Receiving objects:  42% (1/2)\r", "Receiving objects:  80%\r"])
            self.stderr = self

        def read(self, _n: int) -> str:
            try:
                val = next(self._chunks)
                if "80%" in val:
                    slow_job.cancel()
                return val
            except StopIteration:
                return ""

        def poll(self) -> int | None:
            return None if not self.terminated else -15

        def terminate(self) -> None:
            self.terminated = True

        def wait(self) -> int:
            return -15

    slow_job = pl.GitHubCloneJob(reg, "https://github.com/u/slow.git", partial)
    with patch("leafgit.project_lifecycle.subprocess.Popen", return_value=SlowProc()):
        slow_job.start()
        slow_job.join(timeout=5)
    assert slow_job.status == "cancelled"
    assert slow_job.percent == 80
    assert not partial.exists()

    # 3. Cancel before Popen starts, and cancel right as Popen returns
    pre_dir = tmp_path / "pre-cancel"
    pre_job = pl.GitHubCloneJob(reg, "https://github.com/u/pre.git", pre_dir)
    pre_job.cancel()
    pre_job._run()
    assert pre_job.status == "cancelled"

    race_dir = tmp_path / "race-cancel"
    race_proc = SlowProc()
    race_proc._chunks = iter([])
    race_job = pl.GitHubCloneJob(reg, "https://github.com/u/race.git", race_dir)

    def race_popen(*_a: Any, **_kw: Any) -> SlowProc:
        race_job._cancel.set()
        return race_proc

    with patch("leafgit.project_lifecycle.subprocess.Popen", side_effect=race_popen):
        race_job._run()
    assert race_proc.terminated is True
    assert race_job.status == "cancelled"

    # 4. Popen OSError, non-zero exit (with stderr redacting PAT & empty stderr), bootstrap error
    with patch("leafgit.project_lifecycle.subprocess.Popen", side_effect=OSError("missing git")):
        err_job = pl.GitHubCloneJob(reg, "https://github.com/u/err.git", tmp_path / "e1")
        err_job._run()
    assert err_job.status == "failed" and "missing git" in err_job.error

    class FailProc:
        def __init__(self, msg: str) -> None:
            self._it = iter([msg] if msg else [])
            self.stderr = self

        def read(self, _n: int) -> str:
            return next(self._it, "")

        def wait(self) -> int:
            return 128

    with patch(
        "leafgit.project_lifecycle.subprocess.Popen",
        return_value=FailProc("fatal: auth failed for ghp_leak"),
    ):
        f1 = pl.GitHubCloneJob(
            reg, "https://github.com/u/f1.git", tmp_path / "f1", token="ghp_leak"
        )
        f1._run()
    assert f1.status == "failed" and "ghp_leak" not in f1.error and "<redacted>" in f1.error

    with patch("leafgit.project_lifecycle.subprocess.Popen", return_value=FailProc("")):
        f2 = pl.GitHubCloneJob(reg, "https://github.com/u/f2.git", tmp_path / "f2")
        f2._run()
    assert f2.status == "failed" and f2.error == "clone failed"

    class OkProc:
        stderr = None

        def __init__(self) -> None:
            self.stderr = self  # type: ignore[assignment]

        def read(self, _n: int) -> str:
            return ""

        def wait(self) -> int:
            return 0

    with (
        patch("leafgit.project_lifecycle.subprocess.Popen", return_value=OkProc()),
        patch(
            "leafgit.project_lifecycle.bootstrap_project",
            side_effect=pl.LifecycleError("bootstrap boom"),
        ),
    ):
        f3 = pl.GitHubCloneJob(reg, "https://github.com/u/f3.git", tmp_path / "f3")
        f3._run()
    assert f3.status == "failed" and "bootstrap boom" in f3.error

    jobs = pl.JobRegistry()
    with pytest.raises(pl.LifecycleError, match="No such import job"):
        jobs.get("missing")


# ---------------------------------------------------------------------------
# Active runs counter + Web API routes + lifespan trash purge
# ---------------------------------------------------------------------------


def test_count_active_runs_pty_and_agent_locks(
    config_dir: Path, sample_git_repo: Path, tmp_path: Path
) -> None:
    reg = ProjectRegistry(config_dir)
    proj = reg.add_project("paper1", sample_git_repo, "local_only")
    store = AgentSessionStore(config_dir)
    sess = store.log_session(
        project="paper1",
        agent_name="claude",
        session_title="t1",
        user_intent="i1",
        agent_response_summary="s1",
        session_uid="uid-1",
    )
    other_sess = store.log_session(
        project="other",
        agent_name="claude",
        session_title="t2",
        user_intent="i2",
        agent_response_summary="s2",
        session_uid="uid-2",
    )
    assert sess.session_uid == "uid-1" and other_sess.session_uid == "uid-2"

    class FakePty:
        def list_sessions(self) -> list[dict[str, Any]]:
            return [
                {"alive": True, "cwd": str(sample_git_repo)},
                {"alive": False, "cwd": str(sample_git_repo)},
                {"alive": True, "cwd": str(tmp_path)},
                {"alive": True, "cwd": ""},
            ]

    async def _exercise() -> tuple[int, int]:
        l_fix_in = asyncio.Lock()
        l_fix_out = asyncio.Lock()
        l_uid_in = asyncio.Lock()
        l_uid_out = asyncio.Lock()
        l_idle = asyncio.Lock()
        locks = {
            f"fix:{sample_git_repo}": l_fix_in,
            f"fix:{tmp_path}": l_fix_out,
            "uid-1": l_uid_in,
            "uid-2": l_uid_out,
            "idle": l_idle,
        }
        empty_count = count_active_runs(proj, FakePty(), {"idle": l_idle}, store)
        async with l_fix_in, l_fix_out, l_uid_in, l_uid_out:
            busy_count = count_active_runs(proj, FakePty(), locks, store)
        return empty_count, busy_count

    empty_count, busy_count = asyncio.run(_exercise())
    assert empty_count == 1  # 1 alive PTY in sample_git_repo
    assert busy_count == 3  # 1 PTY + 1 fix lock + 1 session lock


def test_project_lifecycle_web_api_and_lifespan_purge(
    config_dir: Path, sample_git_repo: Path, tmp_path: Path
) -> None:
    # Seed an expired trash entry to verify lifespan purges it on startup
    tdir = pl.trash_dir(config_dir)
    old_folder = tdir / "stale-1"
    old_folder.mkdir(parents=True)
    (tdir / "stale-1.json").write_text(
        json.dumps({"name": "stale", "original_path": "/tmp/x", "deleted_at": 1.0}),
        encoding="utf-8",
    )

    app = create_app(config_dir=config_dir)
    with TestClient(app) as client:
        assert not old_folder.exists()  # purged on server startup!

        # GET /api/fs/browse (ok and 400)
        r = client.get("/api/fs/browse", params={"path": str(sample_git_repo)})
        assert r.status_code == 200
        assert r.json()["is_git_repo"] is True
        assert client.get("/api/fs/browse", params={"path": "relative"}).status_code == 400

        # POST /api/projects/import/local (201, 409 duplicate, 400 invalid)
        r = client.post(
            "/api/projects/import/local",
            json={"path": str(sample_git_repo), "project_name": "p1"},
        )
        assert r.status_code == 201 and r.json()["name"] == "p1"
        dup = client.post("/api/projects/import/local", json={"path": str(sample_git_repo)})
        assert dup.status_code == 409
        bad = client.post("/api/projects/import/local", json={"path": str(tmp_path / "missing")})
        assert bad.status_code == 400

        # GET /api/github/repos (200, 401, 503)
        with patch(
            "leafgit.web.project_routes.list_github_repos",
            return_value=[{"nameWithOwner": "u/r", "url": "https://github.com/u/r.git"}],
        ):
            gh_ok = client.get("/api/github/repos", headers={"X-GitHub-Token": "tok"})
            assert gh_ok.status_code == 200 and len(gh_ok.json()["repos"]) == 1
        with patch(
            "leafgit.web.project_routes.list_github_repos",
            side_effect=pl.GitHubAuthError("login"),
        ):
            assert client.get("/api/github/repos").status_code == 401
        with patch(
            "leafgit.web.project_routes.list_github_repos",
            side_effect=pl.LifecycleError("missing"),
        ):
            assert client.get("/api/github/repos").status_code == 503

        # POST /api/projects/import/github + GET/DELETE /api/import-jobs/{id}
        assert (
            client.post("/api/projects/import/github", json={"repo_url": "bad"}).status_code == 400
        )
        assert client.get("/api/import-jobs/missing").status_code == 404
        assert client.delete("/api/import-jobs/missing").status_code == 404

        bare = _bare_remote(tmp_path, "web-gh")
        dest = tmp_path / "web-cloned"
        real_popen = subprocess.Popen

        def fake_popen(argv: list[str], **kwargs: Any) -> Any:
            if argv[:2] != ["git", "clone"]:
                return real_popen(argv, **kwargs)
            rewritten = [str(bare) if a == "https://github.com/u/web-gh.git" else a for a in argv]
            return real_popen(rewritten, **kwargs)

        with patch("leafgit.project_lifecycle.subprocess.Popen", side_effect=fake_popen):
            started = client.post(
                "/api/projects/import/github",
                json={
                    "repo_url": "https://github.com/u/web-gh.git",
                    "target_dir": str(dest),
                    "project_name": "gh-proj",
                },
            )
            assert started.status_code == 202
            jid = started.json()["import_job_id"]
            for _ in range(50):
                polled = client.get(f"/api/import-jobs/{jid}")
                assert polled.status_code == 200
                if polled.json()["status"] == "done":
                    break
                time.sleep(0.05)
            assert polled.json()["status"] == "done"
            cancelled = client.delete(f"/api/import-jobs/{jid}")
            assert cancelled.status_code == 200

        # Failed web clone emits non-done import_progress event
        with patch("leafgit.project_lifecycle.subprocess.Popen", side_effect=OSError("no git")):
            fail_start = client.post(
                "/api/projects/import/github",
                json={
                    "repo_url": "https://github.com/u/fail-gh.git",
                    "target_dir": str(tmp_path / "web-fail"),
                },
            )
            assert fail_start.status_code == 202
            fjid = fail_start.json()["import_job_id"]
            for _ in range(50):
                fp = client.get(f"/api/import-jobs/{fjid}")
                if fp.json()["status"] == "failed":
                    break
                time.sleep(0.05)
            assert fp.json()["status"] == "failed"

        # GET /api/projects/{name}/delete-check & DELETE /api/projects/{name}?mode=...
        assert client.get("/api/projects/ghost/delete-check").status_code == 404
        dc = client.get("/api/projects/gh-proj/delete-check")
        assert dc.status_code == 200 and dc.json()["active_runs"] == 0

        assert client.delete("/api/projects/ghost").status_code == 404
        assert client.delete("/api/projects/gh-proj?mode=bad").status_code == 400
        with patch("leafgit.web.project_routes.count_active_runs", return_value=1):
            assert client.delete("/api/projects/gh-proj?mode=trash").status_code == 409

        # unregister keeps files
        assert client.delete("/api/projects/p1").status_code == 200
        assert sample_git_repo.is_dir()

        # trash moves folder off disk
        tr = client.delete("/api/projects/gh-proj?mode=trash")
        assert tr.status_code == 200 and Path(tr.json()["trash_path"]).is_dir()
        assert not dest.exists()


# ---------------------------------------------------------------------------
# CLI: lgit project import & lgit project delete
# ---------------------------------------------------------------------------


def test_cli_project_import_and_delete(
    config_dir: Path,
    sample_git_repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = CliRunner()

    # 1. Import plain folder with --init-git
    plain = tmp_path / "cli-plain"
    plain.mkdir()
    (plain / "main.tex").write_text("\\documentclass{article}\n", encoding="utf-8")
    r_fail = runner.invoke(cli_app, ["project", "import", str(plain)])
    assert r_fail.exit_code == 1
    r_ok = runner.invoke(cli_app, ["project", "import", str(plain), "--init-git", "--name", "cp1"])
    assert r_ok.exit_code == 0 and "Imported" in r_ok.stdout

    # 2. Remove & re-attach
    r_rm = runner.invoke(cli_app, ["project", "delete", "cp1", "--mode", "unregister"])
    assert r_rm.exit_code == 0 and plain.is_dir()
    r_re = runner.invoke(cli_app, ["project", "import", str(plain), "--name", "cp1"])
    assert r_re.exit_code == 0 and "Re-attached" in r_re.stdout

    # 3. Delete guards & trash/permanent modes
    assert runner.invoke(cli_app, ["project", "delete", "cp1", "--mode", "bad"]).exit_code == 1
    assert runner.invoke(cli_app, ["project", "delete", "cp1", "--mode", "trash"]).exit_code == 1
    r_tr = runner.invoke(
        cli_app, ["project", "delete", "cp1", "--mode", "trash", "--confirm", "cp1"]
    )
    assert r_tr.exit_code == 0 and "trash" in r_tr.stdout.lower() and not plain.exists()

    # Permanent delete
    runner.invoke(cli_app, ["project", "import", str(sample_git_repo), "--name", "cp2"])
    r_pm = runner.invoke(
        cli_app, ["project", "delete", "cp2", "--mode", "permanent", "--confirm", "cp2"]
    )
    assert r_pm.exit_code == 0 and not sample_git_repo.exists()

    # 4. Import GitHub URL (success and failure)
    bare = _bare_remote(tmp_path, "cli-gh")
    dest = tmp_path / "cli-cloned"
    real_popen = subprocess.Popen

    def fake_popen(argv: list[str], **kwargs: Any) -> Any:
        if argv[:2] != ["git", "clone"]:
            return real_popen(argv, **kwargs)
        rewritten = [str(bare) if a == "https://github.com/u/cli-gh.git" else a for a in argv]
        return real_popen(rewritten, **kwargs)

    with patch("leafgit.project_lifecycle.subprocess.Popen", side_effect=fake_popen):
        r_gh = runner.invoke(
            cli_app,
            [
                "project",
                "import",
                "https://github.com/u/cli-gh.git",
                "--target-dir",
                str(dest),
                "--name",
                "cli-gh-proj",
            ],
        )
    assert r_gh.exit_code == 0 and dest.is_dir()

    with patch("leafgit.project_lifecycle.subprocess.Popen", side_effect=OSError("no git")):
        r_gh_fail = runner.invoke(
            cli_app,
            [
                "project",
                "import",
                "https://github.com/u/cli-gh-fail.git",
                "--target-dir",
                str(tmp_path / "cli-fail"),
            ],
        )
    assert r_gh_fail.exit_code == 1

    # Uncreated $HOME fallback in browse_folders("") (CI sandbox safety)
    monkeypatch.setenv("HOME", str(tmp_path / "uncreated-ci-home"))
    browsed = pl.browse_folders(ProjectRegistry(config_dir), "")
    assert Path(browsed["path"]).is_dir()
