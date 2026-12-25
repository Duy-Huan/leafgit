"""Round 5 of the bug hunt: Merge Center, worktrees, sync, projects (BH160 to BH179)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from leafgit import worktree_merge as wm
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
