"""Round 5 of the bug hunt: import, removal, remotes and servers (BH240 and on)."""

from __future__ import annotations

import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from leafgit import project_lifecycle as pl
from leafgit import remote, scaffold
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app
from leafgit.worktree_registry import WorktreeRegistry


@pytest.fixture
def origin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """A repository that git clones for `https://github.com/u/paper.git`."""
    bare = tmp_path / "remotes" / "paper.git"
    seed = tmp_path / "seed"
    seed.mkdir()
    (seed / "main.tex").write_text("\\documentclass{article}\n", encoding="utf-8")
    pl._init_git(seed)
    subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(bare)], check=True)
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", f"url.{bare.parent}/.insteadOf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "https://github.com/u/")
    return "https://github.com/u/paper.git"


def test_a_second_import_into_the_same_folder_leaves_the_first_alone(
    tmp_path: Path, config_dir: Path, origin: str
) -> None:
    """BH240: it failed because the folder was not empty, and then deleted that folder."""
    target = tmp_path / "papers" / "paper"
    first = pl.GitHubCloneJob(ProjectRegistry(config_dir), origin, target)
    second = pl.GitHubCloneJob(ProjectRegistry(config_dir), origin, target)
    first.start()
    first.join(30)
    assert first.status == "done"
    second.start()
    second.join(30)
    assert second.status == "failed" and "not an empty directory" in second.error
    assert (target / "main.tex").is_file() and (target / ".git").is_dir()


def test_one_folder_takes_one_import_at_a_time(
    tmp_path: Path, config_dir: Path, origin: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BH240: both started while the folder was still empty."""
    go = threading.Event()
    monkeypatch.setattr(pl.GitHubCloneJob, "_run", lambda self: (go.wait(20), None)[1])
    jobs = pl.JobRegistry()
    target = tmp_path / "paper"
    registry = ProjectRegistry(config_dir)
    first = jobs.add(pl.GitHubCloneJob(registry, origin, target))
    with pytest.raises(pl.LifecycleError, match="already being imported"):
        jobs.add(pl.GitHubCloneJob(registry, origin, target))
    jobs.add(pl.GitHubCloneJob(registry, origin, tmp_path / "other"))
    first.status = "failed"
    jobs.add(pl.GitHubCloneJob(registry, origin, target))
    go.set()


def test_an_import_ends_when_its_name_was_taken_meanwhile(
    tmp_path: Path, config_dir: Path, origin: str
) -> None:
    """BH241: a project of that name registered during the clone: the import ran for ever."""
    job = pl.GitHubCloneJob(ProjectRegistry(config_dir), origin, tmp_path / "in" / "paper")
    ProjectRegistry(config_dir).add_project("paper", tmp_path / "seed", "local_only")
    job.start()
    job.join(30)
    assert (job.status, job.project.get("name")) == ("done", "paper-2")
    assert ProjectRegistry(config_dir).get_project("paper").path == tmp_path / "seed"


def test_a_folder_imported_twice_at_once_is_one_project(tmp_path: Path, config_dir: Path) -> None:
    """BH245: both requests had read the list before either was in it."""
    folder = tmp_path / "mới 2"
    folder.mkdir()
    first, second = ProjectRegistry(config_dir), ProjectRegistry(config_dir)
    pl.bootstrap_project(first, str(folder), init_git=True)
    with pytest.raises(pl.LifecycleError, match="Already a project: 'm-i-2'"):
        pl.bootstrap_project(second, str(folder))
    assert len(ProjectRegistry(config_dir).list_projects()) == 1


def test_an_import_that_cannot_be_registered_says_so(
    tmp_path: Path, config_dir: Path, origin: str
) -> None:
    job = pl.GitHubCloneJob(ProjectRegistry(config_dir), origin, tmp_path / "in" / "paper")
    (config_dir / "projects.yaml").write_text("projects: [", encoding="utf-8")
    job.start()
    job.join(30)
    assert job.status == "failed" and "cannot be read" in job.error


@pytest.mark.parametrize("fails", ["record", "move"])
def test_a_failed_move_to_the_trash_keeps_paper_and_project(
    tmp_path: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch, fails: str
) -> None:
    """BH242: the folder was moved, its record could not be written: the project came back
    pointing at a folder that was gone, and nothing told where the paper was."""
    paper = tmp_path / "paper"
    paper.mkdir()
    (paper / "main.tex").write_text("text", encoding="utf-8")
    registry = ProjectRegistry(config_dir)
    registry.add_project("a", tmp_path, "local_only")
    registry.add_project("paper", paper, "local_only")
    registry.set_active("paper")

    def refuse(*_a: Any, **_k: Any) -> None:
        raise OSError("No space left on device")

    if fails == "record":
        monkeypatch.setattr(Path, "write_text", refuse)
        monkeypatch.setattr(pl, "atomic_write_text", refuse)
    else:
        monkeypatch.setattr(pl.shutil, "move", refuse)
    with pytest.raises(pl.LifecycleError, match="No space left"):
        pl.delete_project(registry, "paper", "trash", config_dir)
    assert (paper / "main.tex").is_file()
    again = ProjectRegistry(config_dir)
    assert again.get_project("paper").path == paper
    active = again.get_active()
    assert active is not None and active.name == "paper"
    assert not list(pl.trash_dir(config_dir).glob("*"))


def test_servers_added_and_removed_at_once_all_count(
    config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BH243: each wrote back the list it had read, without what the other had just saved."""
    remote.add_remote(config_dir, "old", "10.0.0.9", "u")
    save = remote._save

    def slowly(folder: Path | None, remotes: list[remote.Remote]) -> None:
        time.sleep(0.05)
        save(folder, remotes)

    monkeypatch.setattr(remote, "_save", slowly)
    work = [
        threading.Thread(target=remote.add_remote, args=(config_dir, f"pc{i}", f"10.0.0.{i}", "u"))
        for i in range(1, 4)
    ]
    work.append(threading.Thread(target=remote.remove_remote, args=(config_dir, "old")))
    for thread in work:
        thread.start()
    for thread in work:
        thread.join()
    found = remote.list_remotes(config_dir)
    assert [r.name for r in found] == ["pc1", "pc2", "pc3"]
    assert len({r.port for r in found}) == 3


def test_a_branch_made_from_a_worktree_leads_to_the_main_folder(
    config_dir: Path, sample_git_repo: Path
) -> None:
    """BH253: the branch was made in the main folder, the page stayed in the worktree."""
    ProjectRegistry(config_dir).add_project("paper", sample_git_repo, "local_only")
    client = TestClient(create_app(config_dir=config_dir))
    assert client.post("/api/scm/branches", json={"name": "first"}).status_code == 201
    made = client.post("/api/worktrees", json={"name": "side", "activate": True}).json()
    assert WorktreeRegistry(sample_git_repo).active() is not None
    assert client.post("/api/scm/branches", json={"name": "mới"}).json() == {"current": "mới"}
    assert WorktreeRegistry(sample_git_repo).active() is None
    assert client.post("/api/scm/branches", json={"name": "again"}).status_code == 201
    assert made["worktree"]["worktree_id"]


def test_one_folder_takes_one_new_paper_at_a_time(
    tmp_path: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BH259: two requests for one empty folder undid each other, and neither made the paper."""
    folder = tmp_path / "papers" / "new"
    folder.mkdir(parents=True)
    fill = scaffold._fill
    refused: list[str] = []

    def filled(*args: Any) -> dict[str, str]:
        with pytest.raises(scaffold.ScaffoldError) as second:
            scaffold.create_project("new", folder.parent, config_dir)
        refused.append(str(second.value))
        return fill(*args)

    monkeypatch.setattr(scaffold, "_fill", filled)
    scaffold.create_project("new", folder.parent, config_dir)
    assert "already being created" in refused[0]
    assert (folder / "main.tex").is_file()
    assert not scaffold._creating


def test_a_worktree_whose_folder_is_gone_is_not_the_workspace(
    config_dir: Path, sample_git_repo: Path
) -> None:
    """BH260: the page said the worktree was open, and what was typed went into main."""
    ProjectRegistry(config_dir).add_project("paper", sample_git_repo, "local_only")
    client = TestClient(create_app(config_dir=config_dir))
    made = client.post("/api/worktrees", json={"name": "side", "activate": True}).json()
    wid = made["worktree"]["worktree_id"]
    assert client.get("/api/worktrees").json()["active_worktree_id"] == wid
    shutil.rmtree(sample_git_repo / made["worktree"]["rel_path"])
    found = client.get("/api/worktrees").json()
    assert found["active_worktree_id"] is None
    assert [(w["active"], w["exists"]) for w in found["worktrees"]] == [(False, False)]
    refused = client.post(f"/api/worktrees/{wid}/activate")
    assert refused.status_code == 404 and "is gone from the disk" in refused.json()["detail"]
    assert client.post("/api/worktrees/main/activate").status_code == 200


def test_a_clone_that_fails_says_why(tmp_path: Path, config_dir: Path, origin: str) -> None:
    """BH261: the page showed the end of Git's advice, "and the repository exists."."""
    url = origin.replace("paper.git", "none.git")
    job = pl.GitHubCloneJob(ProjectRegistry(config_dir), url, tmp_path / "in" / "none")
    job.start()
    job.join(30)
    assert job.status == "failed" and job.error.startswith("fatal:")
