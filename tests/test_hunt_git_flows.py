"""Round 5 of the bug hunt: Merge Center, worktrees, sync, projects (BH160 to BH179)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from leafgit import scm, versions
from leafgit import worktree_merge as wm
from leafgit.git_ops import GitError, GitManager
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app
from leafgit.worktree_manager import WorktreeError, create_worktree

BODY = "".join(f"line {i}\n" for i in range(60))


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)
    return done.stdout.strip()


def half_merged(repo: Path, name: str = "intro", eol: str = "\n") -> tuple[str, Path]:
    """A worktree whose Update from main stopped at a conflict in `đoạn 1.tex`, line 5."""
    text = repo / "đoạn 1.tex"
    if not text.exists():
        text.write_bytes(BODY.replace("\n", eol).encode())
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "body")
    rec = create_worktree(repo, name)
    folder = repo / rec.rel_path
    for where, line in ((folder, f"{name} five"), (repo, f"main five {name}")):
        target = where / text.name
        lines = target.read_bytes().decode().split(eol)
        lines[5] = line
        target.write_bytes(eol.join(lines).encode())
        git(where, "commit", "-qam", line)
    assert wm.sync_from_main(repo, rec.worktree_id)["status"] == "conflicts"
    return rec.worktree_id, folder / text.name


def edit(path: Path, old: str, new: str) -> None:
    data = path.read_bytes().decode()
    assert old in data
    path.write_bytes(data.replace(old, new).encode())


@pytest.mark.parametrize("eol", ["\n", "\r\n"])
def test_an_edit_beside_a_conflict_stays_when_the_conflict_is_settled(
    sample_git_repo: Path, eol: str
) -> None:
    """BH163: settling it in the Merge Center wrote the file anew, without what was typed since."""
    wid, tex = half_merged(sample_git_repo, eol=eol)
    found = wm.worktree_diff(sample_git_repo, wid)
    assert found["merging"] and found["conflicts"] == [tex.name]
    edit(tex, "line 40", "line 40, typed meanwhile")
    wm.resolve_conflict_regions(sample_git_repo, wid, {tex.name: [{"take": "both"}]})
    lines = tex.read_bytes().decode().split(eol)
    assert lines[5:7] == ["intro five", "main five intro"]
    assert "line 40, typed meanwhile" in lines and not any("<<<" in ln for ln in lines)
    assert not wm.worktree_diff(sample_git_repo, wid)["merging"]


def test_a_conflict_edited_by_hand_is_not_overwritten(sample_git_repo: Path) -> None:
    wid, tex = half_merged(sample_git_repo)
    edit(tex, "intro five\n", "intro five, better\n")
    with pytest.raises(WorktreeError, match="edited at a conflict"):
        wm.resolve_conflict_regions(sample_git_repo, wid, {tex.name: [{"take": "ours"}]})
    assert "intro five, better" in tex.read_text("utf-8")


def test_the_same_choice_by_hand_and_in_the_page(sample_git_repo: Path) -> None:
    wid, tex = half_merged(sample_git_repo)
    settled = BODY.replace("line 5\n", "intro five\n")
    tex.write_text(settled, "utf-8")
    wm.resolve_conflict_regions(sample_git_repo, wid, {tex.name: {"take": "ours"}})
    assert tex.read_text("utf-8") == settled


def test_a_side_that_deleted_the_file_or_a_file_that_is_gone(sample_git_repo: Path) -> None:
    repo = sample_git_repo
    (repo / "a.tex").write_text("a\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "a")
    rec = create_worktree(repo, "del")
    folder = repo / rec.rel_path
    (folder / "a.tex").write_text("changed\n")
    git(folder, "commit", "-qam", "change")
    git(repo, "rm", "-q", "a.tex")
    git(repo, "commit", "-qm", "gone")
    assert wm.sync_from_main(repo, rec.worktree_id)["status"] == "conflicts"
    (folder / "a.tex").write_text("changed again\n")
    wm.resolve_conflict_regions(repo, rec.worktree_id, {"a.tex": {"take": "ours"}})
    assert (folder / "a.tex").read_text() == "changed\n"
    wid, tex = half_merged(repo)
    tex.unlink()
    wm.resolve_conflict_regions(repo, wid, {tex.name: {"take": "theirs"}})
    assert "main five intro\n" in tex.read_text("utf-8")


def test_a_proposal_changes_only_a_file_in_conflict(sample_git_repo: Path) -> None:
    """BH161: a proposal made for one worktree was written into another one and committed."""
    repo = sample_git_repo
    wid, tex = half_merged(repo, eol="\r\n")
    calm = create_worktree(repo, "calm")
    other = repo / calm.rel_path / tex.name
    before = other.read_bytes()
    with pytest.raises(WorktreeError, match="no conflict"):
        wm.apply_conflict_resolutions(repo, calm.worktree_id, {tex.name: "from the other\n"})
    assert other.read_bytes() == before
    edit(tex, "line 40", "line 40, typed meanwhile")
    proposal = BODY.replace("line 5\n", "both fives\n")
    wm.apply_conflict_resolutions(repo, wid, {tex.name: proposal})
    lines = tex.read_bytes().decode().split("\r\n")
    assert lines[5] == "both fives" and "line 40, typed meanwhile" in lines


def test_a_typed_resolution_has_the_line_ends_of_its_file(sample_git_repo: Path) -> None:
    """BH169: text typed for a conflict gave a file with Windows line ends mixed ones."""
    wid, tex = half_merged(sample_git_repo, eol="\r\n")
    typed = [{"take": "custom", "text": "one\ntwo"}]
    wm.resolve_conflict_regions(sample_git_repo, wid, {tex.name: typed})
    data = tex.read_bytes()
    assert b"\r\none\r\ntwo\r\n" in data and b"\n" not in data.replace(b"\r\n", b"")


# --- Git and versions --------------------------------------------------------------------------


def stopped(repo: Path, command: str) -> None:
    """`repo` in the middle of a Git command that stopped at a conflict in a.tex."""
    (repo / "a.tex").write_text("base\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    here = git(repo, "branch", "--show-current")
    git(repo, "checkout", "-qb", "other")
    (repo / "a.tex").write_text("theirs\n")
    git(repo, "commit", "-qam", "theirs")
    git(repo, "checkout", "-q", here)
    (repo / "a.tex").write_text("mine\n")
    if command == "stash":
        git(repo, "stash")
        (repo / "a.tex").write_text("newer\n")
    git(repo, "commit", "-qam", "mine")
    args = {"stash": ["stash", "pop"], "revert": ["revert", "HEAD~1"]}.get(
        command, [command, "other"]
    )
    if command == "revert":
        (repo / "a.tex").write_text("newest\n")
        git(repo, "commit", "-qam", "newest")
    done = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
    assert done.returncode, done.stdout


@pytest.mark.parametrize("command", ["merge", "rebase", "cherry-pick", "revert", "stash"])
def test_the_advice_in_a_half_done_git_command_works(sample_git_repo: Path, command: str) -> None:
    """During a rebase the message advised `git merge --abort`, which does nothing there."""
    stopped(sample_git_repo, command)
    gm = GitManager(sample_git_repo)
    with pytest.raises(GitError, match="Nothing was changed") as told:
        gm.auto_backup("sync")
    if command == "stash":
        assert "undo it" not in str(told.value)
    else:
        assert f"`git {command} --abort`" in str(told.value)
        git(sample_git_repo, command, "--abort")


def test_a_commit_takes_no_conflict_marks(sample_git_repo: Path) -> None:
    """BH171: a commit in the Git tab during a half done merge committed the marks."""
    stopped(sample_git_repo, "merge")
    gm = GitManager(sample_git_repo)
    with pytest.raises(GitError, match="Still with conflict markers: a.tex"):
        gm.commit("take it")
    (sample_git_repo / "a.tex").write_text("settled\n")
    assert gm.commit("take it")
    assert len(git(sample_git_repo, "log", "-1", "--format=%p").split()) == 2


def test_merging_a_half_updated_worktree_says_why_not(
    config_dir: Path, sample_git_repo: Path
) -> None:
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper", local_path=sample_git_repo, overleaf_id="local_only")
    half_merged(sample_git_repo)
    with TestClient(create_app(config_dir=config_dir)) as client:
        answer = client.post("/api/git/merge-branch", json={"branch": "leafgit/wt/intro"})
    assert answer.status_code == 400 and "conflict markers" in answer.json()["detail"]


def test_a_message_copied_from_a_pdf_breaks_no_list(sample_git_repo: Path) -> None:
    """BH173: with U+2028 or a form feed in a commit message the Git page stayed empty."""
    said = "a title\u2028from a PDF\x0cpage 2"
    (sample_git_repo / "a.tex").write_text("a\n")
    gm = GitManager(sample_git_repo)
    gm.commit(said)
    git(sample_git_repo, "tag", "-a", "v1", "-m", said)
    git(sample_git_repo, "tag", "-a", "v2", "-m", "second")
    assert gm.log()[0]["message"] == said
    assert gm.graph()[0]["message"] == said
    assert scm.history(gm)[0]["message"] == said
    assert {v["name"]: v["message"] for v in versions.listing(sample_git_repo)} == {
        "v1": said,
        "v2": "second",
    }


def test_new_files_in_a_new_folder_show_as_new(sample_git_repo: Path) -> None:
    """BH178"""
    (sample_git_repo / "chương 1" / "a").mkdir(parents=True)
    (sample_git_repo / "chương 1" / "a" / "é.tex").write_text("x")
    listed = {i["path"]: i["status"] for i in GitManager(sample_git_repo).worktree_tree()}
    assert listed["chương 1/a/é.tex"] == "untracked"


def test_git_that_speaks_vietnamese(sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """BH179: "Already up to date" was looked for in Git's translated answer."""
    monkeypatch.setenv("LANGUAGE", "vi")
    rec = create_worktree(sample_git_repo, "vi")
    assert wm.sync_from_main(sample_git_repo, rec.worktree_id)["status"] == "up_to_date"
    assert GitManager(sample_git_repo).run_raw(["status"]).stdout.startswith("On branch")
