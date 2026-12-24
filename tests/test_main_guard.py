"""CR05: the protect-main guard puts back only what an agent changed in the main folder.

The author's own changes made through the Web IDE during the turn, LeafGit's state files and
the files of a commit that landed on main meanwhile stay as they are.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from leafgit import agent_context, chat_changes
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture(autouse=True)
def _no_watches() -> None:
    agent_context._WATCHES.clear()


def test_leafgit_state_and_landed_commits_are_not_put_back(sample_git_repo: Path) -> None:
    repo = sample_git_repo
    watch = agent_context.watch_main(repo)
    assert agent_context.watched_mains() == [repo]
    # LeafGit's own state: a ticket the author or an MCP tool wrote, a review item
    ticket = repo / ".agents" / "issues" / "REV-1.md"
    ticket.parent.mkdir(parents=True)
    ticket.write_text("guidance written mid-turn\n", "utf-8")
    review = repo / ".paper_materials" / "reviews" / "r1.json"
    review.parent.mkdir(parents=True)
    review.write_text('{"status": "fixed"}\n', "utf-8")
    # A commit landed on main meanwhile (a merge, a sync): its files are what main holds now
    (repo / "landed.tex").write_text("from a merge\n", "utf-8")
    _git(repo, "add", "landed.tex")
    _git(repo, "-c", "user.email=a@b.c", "-c", "user.name=t", "commit", "-qm", "landed")
    # A real leak of the agent
    (repo / "leak.tex").write_text("agent wrote into main\n", "utf-8")
    agent_context.unwatch_main(watch)
    assert agent_context.watched_mains() == []
    reverted = agent_context.revert_main_leaks(repo, watch.before, watch.head)
    assert reverted == ["leak.tex"]
    assert not (repo / "leak.tex").exists()
    assert ticket.read_text("utf-8") == "guidance written mid-turn\n"
    assert review.exists() and (repo / "landed.tex").read_text("utf-8") == "from a merge\n"


def test_what_the_guard_puts_back_can_still_be_found(sample_git_repo: Path) -> None:
    """The author may have written it in another editor while the agent worked."""
    repo, copies = sample_git_repo, sample_git_repo / ".leafgit" / "put-back" / "1"
    watch = agent_context.watch_main(repo)
    (repo / "main.tex").write_text("an hour of work\n", "utf-8")
    (repo / "images").mkdir()
    (repo / "images" / "big.png").write_bytes(b"x" * (chat_changes.MAX_FILE + 1))
    (repo / "refs.bib").unlink()
    agent_context.unwatch_main(watch)
    put_back = agent_context.revert_main_leaks(repo, watch.before, watch.head, copies)
    assert put_back == ["images/big.png", "main.tex", "refs.bib"]
    assert (repo / "refs.bib").is_file() and not (repo / "images" / "big.png").exists()
    assert (copies / "main.tex").read_text("utf-8") == "an hour of work\n"
    assert (copies / "images" / "big.png").stat().st_size > chat_changes.MAX_FILE
    assert "`.leafgit/x`" in agent_context.format_main_leak_warning(put_back, ".leafgit/x")


def test_moved_paths_needs_a_head_that_moved(sample_git_repo: Path, tmp_path: Path) -> None:
    head = agent_context._head(sample_git_repo)
    assert agent_context._moved_paths(sample_git_repo, "") == set()
    assert agent_context._moved_paths(sample_git_repo, head) == set()
    empty = tmp_path / "empty"
    empty.mkdir()
    _git(empty, "init", "-q")
    assert agent_context._head(empty) == ""
    assert agent_context._moved_paths(empty, head) == set()


def test_author_changes_become_the_turn_start(sample_git_repo: Path, tmp_path: Path) -> None:
    repo = sample_git_repo
    watch = agent_context.watch_main(repo)
    other_repo = tmp_path / "other"
    other_repo.mkdir()
    _git(other_repo, "init", "-q")
    (other_repo / "x.tex").write_text("x\n", "utf-8")
    other = agent_context.watch_main(other_repo)
    assert agent_context.watched_mains() == [repo, other_repo]
    before = chat_changes.snapshot(repo)
    (repo / "main.tex").write_text("the author's edit\n", "utf-8")
    (repo / "author-new.tex").write_text("new by the author\n", "utf-8")
    gone = "refs.bib"
    (repo / gone).unlink()
    changed = agent_context.author_changed(repo, before, chat_changes.snapshot(repo))
    assert set(changed) == {"main.tex", "author-new.tex", gone}
    assert watch.before["main.tex"] == b"the author's edit\n" and gone not in watch.before
    assert "main.tex" not in other.before
    # The agent then overwrites the author's file: it is put back to the author's version
    (repo / "main.tex").write_text("agent overwrote it\n", "utf-8")
    assert agent_context.revert_main_leaks(repo, watch.before, watch.head) == ["main.tex"]
    assert (repo / "main.tex").read_text("utf-8") == "the author's edit\n"
    assert (repo / "author-new.tex").exists() and not (repo / gone).exists()
    agent_context.unwatch_main(other)
    agent_context.unwatch_main(other)  # twice: nothing left to remove
    agent_context.unwatch_main(None)
    assert agent_context.watched_mains() == [repo]


def test_web_saves_during_a_protected_turn_are_kept(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = sample_git_repo
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper", local_path=repo, overleaf_id="local_only")
    reg.set_active("paper")
    with TestClient(create_app(config_dir=config_dir)) as client:
        # No turn running: nothing is watched and the save is an ordinary request
        save = {"path": "main.tex", "content": "before any turn\n"}
        assert client.put("/api/files/content", json=save).status_code == 200
        watch = agent_context.watch_main(repo)
        save = {"path": "main.tex", "content": "saved by the author\n"}
        assert client.put("/api/files/content", json=save).status_code == 200
        assert watch.before["main.tex"] == b"saved by the author\n"
        # Reading, and requests that run agents, are not the author's changes
        assert client.get("/api/files/content", params={"path": "main.tex"}).status_code == 200
        (repo / "main.tex").write_text("agent leak\n", "utf-8")
        client.post("/api/agent/sessions", json={"agent_name": "claude"})
        assert watch.before["main.tex"] == b"saved by the author\n"
        # A main folder that cannot be read is skipped, not counted as a change
        monkeypatch.setattr(chat_changes, "snapshot", _broken_snapshot)
        save = {"path": "notes.tex", "content": "unseen\n"}
        assert client.put("/api/files/content", json=save).status_code == 200
        assert "notes.tex" not in watch.before
        monkeypatch.undo()
    agent_context.unwatch_main(watch)
    assert agent_context.revert_main_leaks(repo, watch.before, watch.head) == [
        "main.tex",
        "notes.tex",
    ]
    assert (repo / "main.tex").read_text("utf-8") == "saved by the author\n"


def _broken_snapshot(_repo: Path) -> chat_changes.Snapshot:
    raise ValueError("no Git")


def test_a_merge_during_a_protected_turn_is_kept(config_dir: Path, sample_git_repo: Path) -> None:
    """1.31.1: a merge writes into main's files without a commit; the guard keeps them."""
    repo = sample_git_repo
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper", local_path=repo, overleaf_id="local_only")
    reg.set_active("paper")
    _git(repo, "checkout", "-q", "-b", "side")
    (repo / "side.tex").write_text("from the branch\n", "utf-8")
    _git(repo, "add", "side.tex")
    _git(repo, "commit", "-q", "-m", "side")
    _git(repo, "checkout", "-q", "-")
    head = _git(repo, "rev-parse", "HEAD")
    with TestClient(create_app(config_dir=config_dir)) as client:
        watch = agent_context.watch_main(repo)
        res = client.post("/api/git/merge-branch", json={"branch": "side"})
        assert res.status_code == 200 and res.json()["committed"] is False
        assert _git(repo, "rev-parse", "HEAD") == head
        (repo / "leak.tex").write_text("agent leak\n", "utf-8")
    agent_context.unwatch_main(watch)
    assert agent_context.revert_main_leaks(repo, watch.before, watch.head) == ["leak.tex"]
    assert (repo / "side.tex").read_text("utf-8") == "from the branch\n"
    assert not (repo / "leak.tex").exists()
