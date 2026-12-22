"""Merging a worktree while `main` has uncommitted work (MD01, MD02).

The author's uncommitted edits, staged changes and untracked files are kept as they are: a
merge only touches the files it changes, merges an edit made there with the incoming change,
and asks about a conflict. Since 1.31.1 a merge commits nothing: what it brings stays in main's
files until the author commits (`_author_commits`). Real Git repositories throughout.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from leafgit import worktree_merge
from leafgit.git_ops import GitError, GitManager
from leafgit.worktree_manager import WorktreeError, create_worktree
from leafgit.worktree_merge import (
    _land,
    merge_preview,
    merge_selected,
    merge_to_main,
    validate_merge,
)

BASE = [f"line {i}" for i in range(1, 31)]
Setup = tuple[Path, Path, str]


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, text=True, capture_output=True, check=True
    ).stdout.strip()


def _text(lines: list[str]) -> str:
    return "\n".join(lines) + "\n"


def _commit(cwd: Path, msg: str) -> None:
    _git(cwd, "add", "-A")
    _git(cwd, "commit", "-q", "-m", msg)


def _wt_lines(**edits: str) -> str:
    lines = list(BASE)
    for key, txt in edits.items():
        lines[int(key[1:])] = txt
    return _text(lines)


@pytest.fixture
def setup(sample_git_repo: Path) -> Setup:
    """main with several files and a worktree that changes five of them."""
    repo = sample_git_repo
    (repo / "body.tex").write_text(_text(BASE), encoding="utf-8")
    (repo / "other.tex").write_text("other\n", encoding="utf-8")
    (repo / "gone.tex").write_text("gone\n", encoding="utf-8")
    (repo / "bin.dat").write_bytes(b"\x00\x01base")
    (repo / "note.tex").write_text("note\n", encoding="utf-8")
    (repo / "staged.tex").write_text("staged\n", encoding="utf-8")
    (repo / "part.tex").write_text(_text(BASE), encoding="utf-8")
    _commit(repo, "base files")
    rec = create_worktree(repo, "feat")
    wt = repo / rec.rel_path
    (wt / "body.tex").write_text(_wt_lines(i2="WT three", i26="WT twenty-seven"), encoding="utf-8")
    (wt / "other.tex").write_text("other from worktree\n", encoding="utf-8")
    (wt / "gone.tex").unlink()
    (wt / "bin.dat").write_bytes(b"\x00\x02worktree")
    (wt / "added.tex").write_text("added in worktree\n", encoding="utf-8")
    _commit(wt, "worktree work")
    return repo, wt, rec.worktree_id


def _status(repo: Path, *paths: str) -> list[str]:
    out = subprocess.run(
        ["git", "status", "--porcelain=v1", "-uall", "--", *paths],
        cwd=repo,
        text=True,
        capture_output=True,
        check=True,
    ).stdout
    return out.splitlines()


def _state(repo: Path) -> dict[str, str]:
    """HEAD, index and status: everything a refused or failed merge must leave alone."""
    return {
        "head": _git(repo, "rev-parse", "HEAD"),
        "index": _git(repo, "ls-files", "-s"),
        "status": _git(repo, "status", "--porcelain=v1", "-uall"),
    }


def _parents(repo: Path) -> int:
    return len(_git(repo, "rev-list", "--parents", "-n1", "HEAD").split()) - 1


def _author_commits(repo: Path, res: dict[str, Any]) -> None:
    """Commit what a merge wrote, as the author does in the Git tab (only those files)."""
    assert res["commit"] is None and res["landed_files"]
    GitManager(repo).commit(res["commit_message"], paths=res["landed_files"])


def _conflict(res: dict[str, Any], path: str) -> dict[str, Any]:
    return next(c for c in res["local_conflicts"] if c["path"] == path)


def _conflicting_edit(repo: Path) -> None:
    lines = list(BASE)
    lines[2] = "MAIN three"
    (repo / "body.tex").write_text(_text(lines), encoding="utf-8")


def _settle(repo: Path, wid: str, path: str, **answer: Any) -> dict[str, Any]:
    fp = _conflict(merge_to_main(repo, wid), path)["fingerprint"]
    return merge_to_main(repo, wid, local_resolutions={path: {**answer, "fingerprint": fp}})


def test_unrelated_work_survives_byte_for_byte(setup: Setup) -> None:
    repo, _wt, wid = setup
    (repo / "note.tex").write_text("note edited\n", encoding="utf-8")
    (repo / "staged.tex").write_text("staged edit\n", encoding="utf-8")
    _git(repo, "add", "staged.tex")
    lines = list(BASE)
    lines[5] = "staged part"
    (repo / "part.tex").write_text(_text(lines), encoding="utf-8")
    _git(repo, "add", "part.tex")
    lines[7] = "unstaged part"
    (repo / "part.tex").write_text(_text(lines), encoding="utf-8")
    (repo / "others" / "data").mkdir(parents=True)
    (repo / "others" / "data" / "result.json").write_text('{"acc": 0.9}\n', encoding="utf-8")
    before = _state(repo)
    names = ("note.tex", "staged.tex", "part.tex", "others/data/result.json")
    kept = {p: (repo / p).read_bytes() for p in names}
    own = _status(repo, *names)

    res = merge_to_main(repo, wid)

    assert res["merged"] is True and res["backup"] is None and res["merged_local"] == []
    assert set(res["kept_local"]) == set(names)
    for rel, data in kept.items():
        assert (repo / rel).read_bytes() == data
    # nothing is committed: HEAD stays, and the merge is uncommitted changes in main's files
    assert _state(repo)["head"] == before["head"] and _parents(repo) == 1
    assert res["landed_files"] == ["added.tex", "bin.dat", "body.tex", "gone.tex", "other.tex"]
    merged = ("added.tex", "bin.dat", "body.tex", "gone.tex", "other.tex")
    assert _status(repo, *merged) == [
        " M bin.dat",
        " M body.tex",
        " D gone.tex",
        " M other.tex",
        "?? added.tex",
    ]
    # the same files, with the same staged / partly staged / untracked status as before
    assert _status(repo, *names) == own
    assert "MM part.tex" in own and "?? others/data/result.json" in own
    assert (repo / "added.tex").read_text(encoding="utf-8") == "added in worktree\n"
    assert not (repo / "gone.tex").exists()
    # the author commits the merged files only; their own work stays as it was
    _author_commits(repo, res)
    assert _parents(repo) == 2 and _status(repo, *merged) == []
    assert _status(repo, *names) == own


def test_local_edit_elsewhere_in_a_changed_file_merges_and_stays_uncommitted(setup: Setup) -> None:
    repo, _wt, wid = setup
    lines = list(BASE)
    lines[9] = "MAIN ten"
    (repo / "body.tex").write_text(_text(lines), encoding="utf-8")
    (repo / "body.tex").chmod(0o755)
    check = validate_merge(repo, wid)
    assert check["ok"] and check["checks"]["main_clean"] is False
    assert check["main_local_files"] == ["body.tex"] and check["local_conflicts"] == []

    res = merge_to_main(repo, wid)

    assert res["merged"] and res["merged_local"] == ["body.tex"]
    # the file was rewritten, so what was on disk is copied inside .git first
    assert "MAIN ten" in (Path(res["backup"]) / "body.tex").read_text(encoding="utf-8")
    merged = (repo / "body.tex").read_text(encoding="utf-8").splitlines()
    assert merged[2] == "WT three" and merged[9] == "MAIN ten" and merged[26] == "WT twenty-seven"
    assert os.access(repo / "body.tex", os.X_OK)
    # nothing committed: the incoming change and the local edit are both uncommitted
    assert _git(repo, "show", "HEAD:body.tex").splitlines()[2] == "line 3"
    assert "body.tex" in _git(repo, "diff", "--name-only").splitlines()
    diff = _git(repo, "diff", "body.tex")
    assert "+MAIN ten" in diff and "+WT three" in diff


def test_conflict_with_a_local_edit_is_asked_and_writes_nothing(setup: Setup) -> None:
    repo, _wt, wid = setup
    _conflicting_edit(repo)
    (repo / "staged.tex").write_text("s\n", encoding="utf-8")
    _git(repo, "add", "staged.tex")
    before = _state(repo)
    disk = (repo / "body.tex").read_bytes()

    res = merge_to_main(repo, wid)

    assert res["merged"] is False and "kept_local" not in res
    conflict = _conflict(res, "body.tex")
    assert conflict["whole_file"] is False and conflict["binary"] is False
    assert conflict["local_deleted"] is False and conflict["incoming_deleted"] is False
    assert len(conflict["regions"]) == 1
    assert conflict["regions"][0]["ours"] == ["MAIN three"]
    assert conflict["regions"][0]["theirs"] == ["WT three"]
    assert _state(repo) == before and (repo / "body.tex").read_bytes() == disk
    assert not (repo / ".git" / "leafgit").exists()


CHOICE_CASES = [
    ({"take": "ours"}, "MAIN three"),
    ({"take": "theirs"}, "WT three"),
    ({"take": "both"}, "MAIN three\nWT three"),
    ({"take": "both_theirs_first"}, "WT three\nMAIN three"),
    ({"take": "base"}, "line 3"),
    ({"take": "custom", "text": "my own"}, "my own"),
]


@pytest.mark.parametrize(("pick", "line"), CHOICE_CASES)
def test_each_region_choice_gives_its_disk_content_and_commit(
    setup: Setup, pick: dict[str, str], line: str
) -> None:
    repo, _wt, wid = setup
    _conflicting_edit(repo)

    res = _settle(repo, wid, "body.tex", regions=[pick])

    assert res["merged"] is True
    disk = (repo / "body.tex").read_text(encoding="utf-8").splitlines()
    assert "\n".join(disk[2 : 2 + len(line.splitlines())]) == line
    assert "WT twenty-seven" in disk  # the rest of the incoming change
    assert _git(repo, "show", "HEAD:body.tex").splitlines()[2] == "line 3"  # nothing committed
    assert _parents(repo) == 1 and "body.tex" in res["landed_files"]
    assert res["backup"]  # line 27 came in too, so the file was rewritten
    # the author's commit takes the file as settled and records the branch as merged
    _author_commits(repo, res)
    assert _parents(repo) == 2
    assert _git(repo, "show", "HEAD:body.tex").splitlines() == disk


@pytest.mark.parametrize(("take", "line"), [("ours", "MAIN three"), ("theirs", "WT three")])
def test_whole_side_choice(setup: Setup, take: str, line: str) -> None:
    repo, _wt, wid = setup
    _conflicting_edit(repo)
    res = _settle(repo, wid, "body.tex", take=take)
    assert res["merged"] is True
    disk = (repo / "body.tex").read_text(encoding="utf-8").splitlines()
    assert disk[2] == line and (disk[26] == "WT twenty-seven") is (take == "theirs")
    if take == "ours":
        assert res["backup"] is None and "body.tex" in res["kept_local"]
        assert not list((repo / ".git" / "leafgit" / "merge-backup").iterdir())
    else:
        backup = Path(res["backup"])
        assert backup.is_relative_to(repo / ".git")
        assert "MAIN three" in (backup / "body.tex").read_text(encoding="utf-8")


def test_stale_or_incomplete_resolution_is_asked_again(setup: Setup) -> None:
    repo, _wt, wid = setup
    _conflicting_edit(repo)
    fp = _conflict(merge_to_main(repo, wid), "body.tex")["fingerprint"]
    choice = {"regions": [{"take": "theirs"}], "fingerprint": fp}
    # edited while the popup was open: the fingerprint no longer matches
    lines = list(BASE)
    lines[2] = "MAIN three, edited again"
    (repo / "body.tex").write_text(_text(lines), encoding="utf-8")
    before = _state(repo)
    res = merge_to_main(repo, wid, local_resolutions={"body.tex": choice})
    assert res["merged"] is False
    new_fp = _conflict(res, "body.tex")["fingerprint"]
    assert new_fp != fp and _state(repo) == before
    # a missing fingerprint, an unknown take and an empty answer are not applied either
    for bad in ({"regions": [{"take": "theirs"}]}, {"take": "maybe", "fingerprint": new_fp}, {}):
        assert merge_to_main(repo, wid, local_resolutions={"body.tex": bad})["merged"] is False
    ok = merge_to_main(repo, wid, local_resolutions={"body.tex": {**choice, "fingerprint": new_fp}})
    assert ok["merged"] is True


def test_wrong_number_of_choices_is_an_error_not_a_write(setup: Setup) -> None:
    repo, _wt, wid = setup
    _conflicting_edit(repo)
    fp = _conflict(merge_to_main(repo, wid), "body.tex")["fingerprint"]
    before = _state(repo)
    with pytest.raises(WorktreeError, match="1 conflict"):
        merge_to_main(repo, wid, local_resolutions={"body.tex": {"regions": [], "fingerprint": fp}})
    assert _state(repo) == before


def test_untracked_file_in_the_way_of_an_incoming_file(setup: Setup) -> None:
    repo, _wt, wid = setup
    (repo / "added.tex").write_text("my own added.tex\n", encoding="utf-8")
    asked = merge_to_main(repo, wid)
    assert asked["merged"] is False and _conflict(asked, "added.tex")["whole_file"] is False
    assert _status(repo, "added.tex") == ["?? added.tex"]
    res = _settle(repo, wid, "added.tex", take="theirs")
    assert res["merged"] and (repo / "added.tex").read_text() == "added in worktree\n"
    assert (Path(res["backup"]) / "added.tex").read_text() == "my own added.tex\n"
    assert _status(repo, "added.tex") == ["?? added.tex"]  # a new file, not committed yet


def test_identical_untracked_file_in_the_way_needs_no_choice(setup: Setup) -> None:
    repo, _wt, wid = setup
    (repo / "added.tex").write_text("added in worktree\n", encoding="utf-8")
    res = merge_to_main(repo, wid)
    assert res["merged"] and res["backup"] is None
    assert (repo / "added.tex").read_text() == "added in worktree\n"


def test_local_delete_against_incoming_change(setup: Setup) -> None:
    repo, _wt, wid = setup
    (repo / "other.tex").unlink()
    conflict = _conflict(merge_to_main(repo, wid), "other.tex")
    assert conflict["local_deleted"] is True and conflict["whole_file"] is True
    assert conflict["ours_lines"] is None  # deleted: no lines
    assert conflict["theirs_lines"] == ["other from worktree"]
    kept = _settle(repo, wid, "other.tex", take="ours")
    assert kept["merged"] and not (repo / "other.tex").exists()
    assert _status(repo, "other.tex") == [" D other.tex"]
    assert "other.tex" not in kept["landed_files"] and "other.tex" in kept["kept_local"]
    assert _git(repo, "show", "HEAD:other.tex") == "other"


def test_local_delete_taking_the_incoming_file(setup: Setup) -> None:
    repo, _wt, wid = setup
    (repo / "other.tex").unlink()
    res = _settle(repo, wid, "other.tex", take="theirs")
    assert res["merged"] and (repo / "other.tex").read_text() == "other from worktree\n"
    assert _status(repo, "other.tex") == [" M other.tex"]


def test_incoming_delete_against_a_local_edit(setup: Setup) -> None:
    repo, _wt, wid = setup
    (repo / "gone.tex").write_text("my edit\n", encoding="utf-8")
    conflict = _conflict(merge_to_main(repo, wid), "gone.tex")
    assert conflict["incoming_deleted"] is True and conflict["whole_file"] is True
    res = _settle(repo, wid, "gone.tex", take="ours")
    assert res["merged"] and (repo / "gone.tex").read_text() == "my edit\n"
    assert _status(repo, "gone.tex") == [" M gone.tex"]  # still in main's commit


def test_incoming_delete_taken_removes_the_local_edit_after_a_backup(setup: Setup) -> None:
    repo, _wt, wid = setup
    (repo / "gone.tex").write_text("my edit\n", encoding="utf-8")
    res = _settle(repo, wid, "gone.tex", take="theirs")
    assert res["merged"] and not (repo / "gone.tex").exists()
    assert (Path(res["backup"]) / "gone.tex").read_text() == "my edit\n"


def test_both_sides_deleted_the_file_stays_deleted(setup: Setup) -> None:
    repo, _wt, wid = setup
    (repo / "gone.tex").unlink()
    res = merge_to_main(repo, wid)
    assert res["merged"] and not (repo / "gone.tex").exists()
    assert "gone.tex" in res["kept_local"] and res["backup"] is None


def test_binary_files_are_whole_side_only(setup: Setup) -> None:
    repo, _wt, wid = setup
    (repo / "bin.dat").write_bytes(b"\x00\x09mine")
    conflict = _conflict(merge_to_main(repo, wid), "bin.dat")
    assert conflict["binary"] is True and conflict["whole_file"] is True
    assert conflict["regions"] == [] and conflict["ours_lines"] is None
    res = _settle(repo, wid, "bin.dat", take="ours")
    assert res["merged"] and (repo / "bin.dat").read_bytes() == b"\x00\x09mine"


def test_filtered_text_file_is_whole_side_only(setup: Setup) -> None:
    repo, _wt, wid = setup
    (repo / ".gitattributes").write_text("body.tex filter=lfs-like\n", encoding="utf-8")
    _commit(repo, "attributes")
    lines = list(BASE)
    lines[2] = "MAIN three"
    (repo / "body.tex").write_text(_text(lines), encoding="utf-8")
    conflict = _conflict(merge_to_main(repo, wid), "body.tex")
    assert conflict["whole_file"] is True and conflict["binary"] is False
    assert conflict["regions"] == [] and "MAIN three" in conflict["ours_lines"]
    assert "WT three" in conflict["theirs_lines"]
    # a region answer is not accepted for a whole-side file; a side is
    fp = conflict["fingerprint"]
    wrong = {"regions": [{"take": "ours"}], "fingerprint": fp}
    assert merge_to_main(repo, wid, local_resolutions={"body.tex": wrong})["merged"] is False
    assert _settle(repo, wid, "body.tex", take="theirs")["merged"] is True


@pytest.mark.parametrize("name", ["MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD"])
def test_main_in_the_middle_of_something_is_refused(setup: Setup, name: str) -> None:
    repo, _wt, wid = setup
    (repo / ".git" / name).write_text(_git(repo, "rev-parse", "HEAD") + "\n", encoding="utf-8")
    before = _state(repo)
    check = validate_merge(repo, wid)
    assert not check["ok"] and "middle of a merge" in check["errors"][0]
    with pytest.raises(WorktreeError, match="middle of a merge"):
        merge_to_main(repo, wid)
    assert _state(repo) == before


def test_rebase_directory_is_refused(setup: Setup) -> None:
    repo, _wt, wid = setup
    (repo / ".git" / "rebase-merge").mkdir()
    with pytest.raises(WorktreeError, match="rebase"):
        merge_to_main(repo, wid)


def test_unmerged_entries_are_refused(setup: Setup) -> None:
    repo, _wt, wid = setup
    _git(repo, "checkout", "-q", "-b", "side")
    (repo / "note.tex").write_text("side\n", encoding="utf-8")
    _commit(repo, "side")
    _git(repo, "checkout", "-q", "main")
    (repo / "note.tex").write_text("main\n", encoding="utf-8")
    _commit(repo, "main")
    subprocess.run(["git", "merge", "side"], cwd=repo, capture_output=True, check=False)
    (repo / ".git" / "MERGE_HEAD").unlink()
    with pytest.raises(WorktreeError, match="unmerged files"):
        merge_to_main(repo, wid)


def test_folder_or_link_in_the_way_is_refused(setup: Setup) -> None:
    repo, _wt, wid = setup
    (repo / "added.tex").mkdir()
    (repo / "added.tex" / "x").write_text("x\n", encoding="utf-8")
    before = _state(repo)
    with pytest.raises(WorktreeError, match="folder or a link"):
        merge_to_main(repo, wid)
    assert _state(repo) == before
    (repo / "added.tex" / "x").unlink()
    (repo / "added.tex").rmdir()
    (repo / "added.tex").symlink_to("body.tex")
    with pytest.raises(WorktreeError, match="folder or a link"):
        merge_to_main(repo, wid)


def test_file_where_an_incoming_folder_is_needed_is_refused(sample_git_repo: Path) -> None:
    repo = sample_git_repo
    rec = create_worktree(repo, "deep")
    wt = repo / rec.rel_path
    (wt / "figs").mkdir()
    (wt / "figs" / "a.tex").write_text("a\n", encoding="utf-8")
    _commit(wt, "folder")
    (repo / "figs").write_text("a file in main\n", encoding="utf-8")
    before = _state(repo)
    check = validate_merge(repo, rec.worktree_id)
    assert not check["ok"] and "needs a folder" in check["errors"][0]
    with pytest.raises(WorktreeError, match="needs a folder"):
        merge_to_main(repo, rec.worktree_id)
    assert _state(repo) == before and (repo / "figs").read_text() == "a file in main\n"


def test_folder_replacing_a_tracked_file_is_not_refused(sample_git_repo: Path) -> None:
    repo = sample_git_repo
    (repo / "figs").write_text("file\n", encoding="utf-8")
    _commit(repo, "figs file")
    rec = create_worktree(repo, "swap")
    wt = repo / rec.rel_path
    (wt / "figs").unlink()
    (wt / "figs").mkdir()
    (wt / "figs" / "a.tex").write_text("a\n", encoding="utf-8")
    _commit(wt, "file becomes folder")
    res = merge_to_main(repo, rec.worktree_id)
    assert res["merged"] and (repo / "figs" / "a.tex").is_file()


def test_submodule_in_the_way_is_refused(sample_git_repo: Path) -> None:
    repo = sample_git_repo
    rec = create_worktree(repo, "gitlink")
    wt = repo / rec.rel_path
    _git(wt, "update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},vendor")
    _git(wt, "commit", "-q", "-m", "gitlink")
    (repo / "vendor").write_text("my file\n", encoding="utf-8")
    with pytest.raises(WorktreeError, match="submodule"):
        merge_to_main(repo, rec.worktree_id)


@pytest.mark.parametrize("fail_at", ["read-tree", "unstage", "write"])
def test_failure_during_the_move_rolls_back(
    setup: Setup, monkeypatch: pytest.MonkeyPatch, fail_at: str
) -> None:
    repo, _wt, wid = setup
    lines = list(BASE)
    lines[9] = "MAIN ten"
    (repo / "body.tex").write_text(_text(lines), encoding="utf-8")
    (repo / "note.tex").write_text("note edited\n", encoding="utf-8")
    disk = {"body.tex": (repo / "body.tex").read_bytes(), "note.tex": b"note edited\n"}
    head = _git(repo, "rev-parse", "HEAD")

    real_bytes = worktree_merge._git_bytes
    real_apply = worktree_merge._apply_outcome
    real_tree = worktree_merge._read_tree
    seen = {"apply": 0, "tree": 0}

    def boom_bytes(cwd: Path, *args: str, **kw: Any) -> bytes:
        if fail_at == "unstage" and "reset" in args[:2]:
            raise WorktreeError("reset refused")
        return real_bytes(cwd, *args, **kw)

    def boom_apply(*args: Any) -> None:
        seen["apply"] += 1
        if fail_at == "write" and seen["apply"] == 1:
            raise OSError("disk full")
        real_apply(*args)

    def boom_tree(root: Path, old: str, new: str) -> None:
        seen["tree"] += 1
        if fail_at == "read-tree" and seen["tree"] == 1:
            raise WorktreeError("read-tree refused")
        real_tree(root, old, new)

    monkeypatch.setattr(worktree_merge, "_git_bytes", boom_bytes)
    monkeypatch.setattr(worktree_merge, "_apply_outcome", boom_apply)
    monkeypatch.setattr(worktree_merge, "_read_tree", boom_tree)

    with pytest.raises(WorktreeError, match="put back as it was") as err:
        merge_to_main(repo, wid)
    assert "copies are in" in str(err.value)
    monkeypatch.undo()

    assert _git(repo, "rev-parse", "HEAD") == head
    for rel, data in disk.items():
        assert (repo / rel).read_bytes() == data
    assert not (repo / "added.tex").exists() and (repo / "gone.tex").exists()
    assert (repo / "other.tex").read_text() == "other\n"
    assert _git(repo, "diff", "--name-only", "HEAD").splitlines() == ["body.tex", "note.tex"]
    assert _git(repo, "diff", "--cached", "--name-only") == ""


def test_landing_refuses_when_main_moved(setup: Setup) -> None:
    repo, _wt, _wid = setup
    with pytest.raises(WorktreeError, match="moved"):
        _land(repo, "0" * 40, _git(repo, "rev-parse", "HEAD"))


def test_staged_only_difference_needs_no_backup(setup: Setup) -> None:
    repo, _wt, wid = setup
    (repo / "other.tex").write_text("other edited\n", encoding="utf-8")
    _git(repo, "add", "other.tex")
    (repo / "other.tex").write_text("other\n", encoding="utf-8")  # the disk equals HEAD again
    res = merge_to_main(repo, wid)
    assert res["merged"] is True and res["backup"] is None
    assert (repo / "other.tex").read_text() == "other from worktree\n"


def test_up_to_date_branch_changes_nothing(setup: Setup) -> None:
    repo, _wt, wid = setup
    first = merge_to_main(repo, wid)
    assert first["merged"] is True
    _author_commits(repo, first)
    (repo / "note.tex").write_text("edited\n", encoding="utf-8")
    head = _git(repo, "rev-parse", "HEAD")
    again = merge_to_main(repo, wid)
    assert again["merged"] and again["kept_local"] == ["note.tex"]
    assert _git(repo, "rev-parse", "HEAD") == head


def test_merge_preview_lists_main_work(setup: Setup) -> None:
    repo, _wt, wid = setup
    (repo / "note.tex").write_text("edited\n", encoding="utf-8")
    (repo / "other.tex").write_text("edited too\n", encoding="utf-8")
    prev = merge_preview(repo, wid)
    assert prev["main_dirty_files"] == [
        {"path": "note.tex", "touched": False},
        {"path": "other.tex", "touched": True},
    ]
    flags = {f["path"]: f["main_local"] for f in prev["files"]}
    assert flags["other.tex"] is True and flags["body.tex"] is False


def test_merge_selected_keeps_main_work(setup: Setup) -> None:
    repo, _wt, wid = setup
    (repo / "note.tex").write_text("note edited\n", encoding="utf-8")
    lines = list(BASE)
    lines[9] = "MAIN ten"
    (repo / "body.tex").write_text(_text(lines), encoding="utf-8")
    res = merge_selected(repo, wid, {"body.tex": "all", "added.tex": "all"})
    assert res["merged"] is True and res["partial"] is True
    assert res["kept_local"] == ["note.tex"] and res["merged_local"] == ["body.tex"]
    assert _status(repo) == [" M body.tex", " M note.tex", "?? added.tex"]
    assert _parents(repo) == 1 and res["landed_files"] == ["added.tex", "body.tex"]


def test_merge_selected_asks_about_conflicts_then_settles_them(setup: Setup) -> None:
    repo, _wt, wid = setup
    lines = list(BASE)
    lines[26] = "MAIN 27"
    (repo / "body.tex").write_text(_text(lines), encoding="utf-8")
    pick = {"body.tex": "all", "other.tex": "all"}
    before = _state(repo)
    asked = merge_selected(repo, wid, pick)
    assert asked["merged"] is False and asked["partial"] is True
    conflict = _conflict(asked, "body.tex")
    assert _state(repo) == before and (repo / "other.tex").read_text() == "other\n"
    answer = {"regions": [{"take": "both"}], "fingerprint": conflict["fingerprint"]}
    done = merge_selected(repo, wid, pick, local_resolutions={"body.tex": answer})
    assert done["merged"] is True
    text = (repo / "body.tex").read_text()
    assert "MAIN 27\nWT twenty-seven" in text and "WT three" in text


def test_merge_selected_taking_everything_goes_through_the_full_merge(setup: Setup) -> None:
    repo, _wt, wid = setup
    (repo / "note.tex").write_text("note edited\n", encoding="utf-8")
    everything = {f["path"]: "all" for f in merge_preview(repo, wid)["files"]}
    res = merge_selected(repo, wid, everything)
    assert res["merged"] is True and res["partial"] is False
    assert res["kept_local"] == ["note.tex"] and _parents(repo) == 1
    _author_commits(repo, res)
    assert _parents(repo) == 2 and _status(repo) == [" M note.tex"]


def test_merge_branch_does_not_commit_main_work(setup: Setup) -> None:
    """MD02: the Git tab merge used to commit everything uncommitted in main first."""
    repo, wt, _wid = setup
    branch = _git(wt, "rev-parse", "--abbrev-ref", "HEAD")
    (repo / "note.tex").write_text("note edited\n", encoding="utf-8")
    (repo / "others").mkdir()
    (repo / "others" / "r.json").write_text("{}\n", encoding="utf-8")
    head = _git(repo, "rev-parse", "HEAD")
    res = GitManager(repo).merge_branch(branch)
    assert res["merged"] is True and res["backup_sha"] is None and res["committed"] is False
    assert res["kept_local"] == ["note.tex", "others/r.json"] and res["backup"] is None
    assert res["commit_message"] == "Merge worktree feat into main"
    assert _git(repo, "rev-parse", "HEAD") == head and "not committed" in str(res["summary"])
    assert _git(repo, "show", "HEAD:note.tex") == "note"
    assert "auto-backup" not in _git(repo, "log", "--format=%s", "-n5")
    assert _status(repo, "note.tex", "others") == [" M note.tex", "?? others/r.json"]
    assert " M body.tex" in _status(repo)


def test_merge_branch_asks_and_then_settles_a_conflict(setup: Setup) -> None:
    repo, wt, _wid = setup
    branch = _git(wt, "rev-parse", "--abbrev-ref", "HEAD")
    _conflicting_edit(repo)
    before = _state(repo)
    asked = GitManager(repo).merge_branch(branch)
    assert asked["merged"] is False and asked["merged_branch"] == branch
    assert _state(repo) == before
    fp = _conflict(asked, "body.tex")["fingerprint"]
    res = GitManager(repo).merge_branch(branch, {"body.tex": {"take": "theirs", "fingerprint": fp}})
    assert res["merged"] is True and res["head_sha"]
    assert (repo / "body.tex").read_text().splitlines()[2] == "WT three"


def test_merge_branch_errors(setup: Setup) -> None:
    repo, wt, _wid = setup
    branch = _git(wt, "rev-parse", "--abbrev-ref", "HEAD")
    # a real conflict between the two commits keeps its message and changes nothing
    (repo / "other.tex").write_text("main commit\n", encoding="utf-8")
    _commit(repo, "main edits other")
    before = _state(repo)
    with pytest.raises(GitError, match="Merge conflict while integrating"):
        GitManager(repo).merge_branch(branch)
    assert _state(repo) == before
    # main in the middle of a merge is refused, as a git error
    _git(repo, "checkout", "-q", "-b", "plain", "HEAD~1")
    (repo / "plain.tex").write_text("p\n", encoding="utf-8")
    _commit(repo, "plain")
    _git(repo, "checkout", "-q", "main")
    (repo / ".git" / "MERGE_HEAD").write_text(before["head"] + "\n", encoding="utf-8")
    with pytest.raises(GitError, match="middle of a merge"):
        GitManager(repo).merge_branch("plain")


def test_routes_ask_then_settle_with_local_resolutions(setup: Setup, config_dir: Path) -> None:
    from fastapi.testclient import TestClient

    from leafgit.registry import ProjectRegistry
    from leafgit.web.app import create_app

    repo, wt, wid = setup
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper", local_path=repo, overleaf_id="local_only")
    reg.set_active("paper")
    branch = _git(wt, "rev-parse", "--abbrev-ref", "HEAD")
    _conflicting_edit(repo)
    before = _state(repo)
    with TestClient(create_app(config_dir=config_dir)) as client:
        for url, body in (
            (f"/api/worktrees/{wid}/merge", {}),
            (f"/api/worktrees/{wid}/merge-selected", {"selection": {"body.tex": "all"}}),
            ("/api/git/merge-branch", {"branch": branch}),
        ):
            res = client.post(url, json=body)
            assert res.status_code == 200 and res.json()["merged"] is False, url
            conflict = res.json()["local_conflicts"][0]
            assert conflict["path"] == "body.tex" and _state(repo) == before
        asked = client.post(
            f"/api/worktrees/{wid}/merge-selected", json={"selection": {"body.tex": "all"}}
        )
        answer = {
            "take": "theirs",
            "fingerprint": asked.json()["local_conflicts"][0]["fingerprint"],
        }
        done = client.post(
            f"/api/worktrees/{wid}/merge-selected",
            json={"selection": {"body.tex": "all"}, "local_resolutions": {"body.tex": answer}},
        )
        assert done.status_code == 200 and done.json()["merged"] is True
        assert done.json()["kept_local"] == [] and done.json()["backup"]
        pv = client.get(f"/api/worktrees/{wid}/merge-preview").json()
        assert {f["path"] for f in pv["main_dirty_files"]} == set(done.json()["landed_files"])
        held = {f["path"]: f["in_main"] for f in pv["files"]}
        assert held["body.tex"] is True and held["other.tex"] is False  # what main's files hold
        _author_commits(repo, done.json())
        pv = client.get(f"/api/worktrees/{wid}/merge-preview").json()
        assert pv["main_dirty_files"] == []
        # the Git tab route: a worktree that is still ahead of main
        rec2 = create_worktree(repo, "second")
        (repo / rec2.rel_path / "z.tex").write_text("z\n", encoding="utf-8")
        _commit(repo / rec2.rel_path, "z")
        (repo / "note.tex").write_text("keep me\n", encoding="utf-8")
        ok = client.post("/api/git/merge-branch", json={"branch": rec2.branch})
        assert ok.status_code == 200 and ok.json()["kept_local"] == ["note.tex"]
        again = client.post(f"/api/worktrees/{wid}/merge", json={"local_resolutions": {}})
        assert again.status_code == 200 and again.json()["merged"] is True
