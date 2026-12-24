"""A merge into main writes files only; main's history changes when the author commits (1.31.1).

Every merge (Merge Center, selected hunks, Worktrees tab, Git tab) leaves HEAD where it was and
records what it wrote in `.git/leafgit/pending-merge.json`. The Git tab ticks those files and
offers the message; the commit that takes them all gets the worktree branch as a parent, so Git
knows it is merged. Real Git repositories throughout.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from leafgit import worktree_merge
from leafgit.git_ops import GitManager
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app
from leafgit.worktree_manager import WorktreeError, create_worktree
from leafgit.worktree_merge import (
    merge_preview,
    merge_selected,
    merge_state,
    merge_to_main,
    pending_merge,
    record_merged_commit,
    validate_merge,
    worktree_diff,
)

BASE = [f"line {i}" for i in range(1, 21)]


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, text=True, capture_output=True, check=True
    ).stdout.strip()


def _text(lines: list[str]) -> str:
    return "\n".join(lines) + "\n"


def _commit(cwd: Path, msg: str) -> None:
    _git(cwd, "add", "-A")
    _git(cwd, "commit", "-q", "-m", msg)


def _lines(**edits: str) -> str:
    lines = list(BASE)
    for key, txt in edits.items():
        lines[int(key[1:])] = txt
    return _text(lines)


def _parents(repo: Path) -> list[str]:
    return _git(repo, "rev-list", "--parents", "-n1", "HEAD").split()[1:]


def _pending_file(repo: Path) -> Path:
    return repo / ".git" / "leafgit" / "pending-merge.json"


@pytest.fixture
def world(sample_git_repo: Path) -> tuple[Path, Path, str]:
    repo = sample_git_repo
    (repo / "body.tex").write_text(_text(BASE), encoding="utf-8")
    (repo / "keep.tex").write_text("keep\n", encoding="utf-8")
    _commit(repo, "base")
    rec = create_worktree(repo, "intro")
    wt = repo / rec.rel_path
    (wt / "body.tex").write_text(_lines(i2="WT three v1"), encoding="utf-8")
    (wt / "new.tex").write_text("new from worktree\n", encoding="utf-8")
    _commit(wt, "worktree v1")
    return repo, wt, rec.worktree_id


def test_merge_writes_files_and_commits_nothing(world: tuple[Path, Path, str]) -> None:
    repo, wt, wid = world
    head = _git(repo, "rev-parse", "HEAD")
    (repo / "keep.tex").write_text("my edit\n", encoding="utf-8")
    (repo / "others" / "data").mkdir(parents=True)
    (repo / "others" / "data" / "r.json").write_text("{}\n", encoding="utf-8")

    res = merge_to_main(repo, wid)

    assert res["merged"] and res["commit"] is None and res["head"] == head
    assert _git(repo, "rev-parse", "HEAD") == head
    assert _git(repo, "rev-parse", "main") == head  # the branch did not move either
    assert res["landed_files"] == ["body.tex", "new.tex"]
    assert res["commit_message"] == "Merge worktree intro into main"
    assert (repo / "body.tex").read_bytes() == (wt / "body.tex").read_bytes()
    # merged files are ordinary uncommitted changes: nothing staged
    assert _git(repo, "diff", "--cached", "--name-only") == ""
    pm = pending_merge(repo)
    assert pm is not None
    assert pm["files"] == ["body.tex", "new.tex"]
    assert pm["message"] == "Merge worktree intro into main"
    row = json.loads(_pending_file(repo).read_text(encoding="utf-8"))["merges"][0]
    assert row["full"] == _git(wt, "rev-parse", "HEAD") and row["what"] == "worktree intro"

    # the author commits only the merged files; their edit and the JSON stay uncommitted
    GitManager(repo).commit(pm["message"], paths=pm["files"])
    assert _parents(repo) == [head, _git(wt, "rev-parse", "HEAD")]
    assert _git(repo, "log", "-1", "--format=%s") == "Merge worktree intro into main"
    assert _git(repo, "status", "--porcelain", "-uall").splitlines() == [
        "M keep.tex",  # (the first line's leading space is stripped)
        "?? others/data/r.json",
    ]
    assert pending_merge(repo) is None and not _pending_file(repo).exists()
    # the branch is merged now: nothing left to bring in
    again = merge_to_main(repo, wid)
    assert again["landed_files"] == [] and again["kept_local"] == ["keep.tex", "others/data/r.json"]


def test_merging_again_before_the_commit_changes_nothing(world: tuple[Path, Path, str]) -> None:
    repo, _wt, wid = world
    first = merge_to_main(repo, wid)
    disk = (repo / "body.tex").read_bytes()
    again = merge_to_main(repo, wid)
    assert again["merged"] and again["landed_files"] == [] and again["backup"] is None
    assert set(again["kept_local"]) == set(first["landed_files"])
    assert (repo / "body.tex").read_bytes() == disk
    assert validate_merge(repo, wid)["local_conflicts"] == []


def test_newer_worktree_work_lands_on_top_of_the_uncommitted_merge(
    world: tuple[Path, Path, str],
) -> None:
    """The base of the second merge is what the first one brought, not main's commit."""
    repo, wt, wid = world
    merge_to_main(repo, wid)
    # the author edits the merged file elsewhere; the worktree rewrites the line it brought
    lines = (repo / "body.tex").read_text(encoding="utf-8").splitlines()
    lines[15] = "MAIN sixteen"
    (repo / "body.tex").write_text(_text(lines), encoding="utf-8")
    (wt / "body.tex").write_text(_lines(i2="WT three v2"), encoding="utf-8")
    (wt / "new.tex").unlink()  # and takes back the file it added
    _commit(wt, "worktree v2")

    check = validate_merge(repo, wid)
    assert check["ok"] and check["local_conflicts"] == []
    res = merge_to_main(repo, wid)

    assert res["merged"] and res["commit"] is None
    got = (repo / "body.tex").read_text(encoding="utf-8").splitlines()
    assert got[2] == "WT three v2" and got[15] == "MAIN sixteen"
    assert not (repo / "new.tex").exists()
    assert set(res["landed_files"]) == {"body.tex", "new.tex"}
    pm = pending_merge(repo)
    assert pm is not None and pm["files"] == ["body.tex"]  # new.tex is gone again
    GitManager(repo).commit(pm["message"])
    assert _parents(repo)[1] == _git(wt, "rev-parse", "HEAD")


def test_a_gone_blob_falls_back_to_mains_commit(world: tuple[Path, Path, str]) -> None:
    repo, wt, wid = world
    merge_to_main(repo, wid)
    path = _pending_file(repo)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["merges"][0]["incoming"]["body.tex"] = "0" * 40  # as if git gc had pruned it
    path.write_text(json.dumps(data), encoding="utf-8")
    (wt / "body.tex").write_text(_lines(i2="WT three v2"), encoding="utf-8")
    _commit(wt, "worktree v2")
    # merged against main's commit instead: v1 and v2 rewrote the same line
    res = merge_to_main(repo, wid)
    assert res["merged"] is False
    assert [c["path"] for c in res["local_conflicts"]] == ["body.tex"]


def test_selected_hunks_wait_in_the_files_too(world: tuple[Path, Path, str]) -> None:
    repo, wt, wid = world
    (wt / "body.tex").write_text(_lines(i2="WT three v1", i17="WT eighteen"), encoding="utf-8")
    _commit(wt, "two hunks")
    head = _git(repo, "rev-parse", "HEAD")
    res = merge_selected(repo, wid, {"body.tex": [1]})
    assert res["commit"] is None and _git(repo, "rev-parse", "HEAD") == head
    assert res["commit_message"] == "Merge selected changes of worktree intro into main"
    preview = merge_preview(repo, wid)
    hunks = preview["files"][0]["hunks"]
    assert [h["in_main"] for h in hunks] == [False, True]
    assert preview["held_uncommitted"] == []  # body.tex still has a hunk to merge
    with pytest.raises(WorktreeError, match="already in the files of main"):
        merge_selected(repo, wid, {"body.tex": [1]})
    # a commit of a selection does not mark the branch as merged
    GitManager(repo).commit(res["commit_message"])
    assert _parents(repo) == [head]
    assert pending_merge(repo) is None
    # new.tex, a whole file, also shows in main while it waits uncommitted
    merge_selected(repo, wid, {"new.tex": "all"})
    preview = merge_preview(repo, wid)
    files = {f["path"]: f for f in preview["files"]}
    assert files["new.tex"]["in_main"] is True and files["new.tex"]["conflict"] is False
    assert preview["held_uncommitted"] == ["new.tex"]  # the picker leaves it out


def test_several_merges_add_up_and_one_commit_records_both(sample_git_repo: Path) -> None:
    repo = sample_git_repo
    (repo / "a.tex").write_text("a\n", encoding="utf-8")
    _commit(repo, "a")
    one, two = create_worktree(repo, "one"), create_worktree(repo, "two")
    for rec, name in ((one, "one.tex"), (two, "two.tex")):
        (repo / rec.rel_path / name).write_text(f"{name}\n", encoding="utf-8")
        _commit(repo / rec.rel_path, name)
    merge_to_main(repo, one.worktree_id)
    merge_to_main(repo, two.worktree_id)
    pm = pending_merge(repo)
    assert pm is not None
    assert pm["files"] == ["one.tex", "two.tex"]
    assert pm["message"] == "Merge worktree one, worktree two into main"
    assert [m["what"] for m in pm["merges"]] == ["worktree one", "worktree two"]
    # committing one of them records only that worktree
    GitManager(repo).commit("first", paths=["one.tex"])
    assert _parents(repo)[1:] == [_git(repo, "rev-parse", one.branch)]
    pm = pending_merge(repo)
    assert pm is not None and pm["message"] == "Merge worktree two into main"
    GitManager(repo).commit("second")
    assert _parents(repo)[1:] == [_git(repo, "rev-parse", two.branch)]


def test_git_tab_merge_names_a_plain_branch(world: tuple[Path, Path, str]) -> None:
    repo, _wt, _wid = world
    _git(repo, "branch", "side")
    _git(repo, "checkout", "-q", "side")
    (repo / "side.tex").write_text("side\n", encoding="utf-8")
    _commit(repo, "side")
    _git(repo, "checkout", "-q", "main")
    res = GitManager(repo).merge_branch("side")
    assert res["committed"] is False and res["landed_files"] == ["side.tex"]
    assert res["commit_message"] == "Merge branch side into main"
    again = GitManager(repo).merge_branch("side")
    assert again["landed_files"] == [] and "already hold" in str(again["summary"])


def test_a_commit_outside_leafgit_leaves_the_record_to_the_next_one(
    world: tuple[Path, Path, str],
) -> None:
    repo, wt, wid = world
    head = _git(repo, "rev-parse", "HEAD")
    merge_to_main(repo, wid)
    _commit(repo, "by hand")  # git commit in a terminal: no parent added
    assert _parents(repo) == [head] and pending_merge(repo) is None
    assert _pending_file(repo).exists()  # reading the status never rewrites the record
    # the next commit made through LeafGit finds the merge done and records the branch
    (repo / "keep.tex").write_text("later\n", encoding="utf-8")
    GitManager(repo).commit("later")
    assert _parents(repo)[1] == _git(wt, "rev-parse", "HEAD")
    assert not _pending_file(repo).exists()


def test_a_merge_put_back_is_dropped_without_recording_the_branch(
    world: tuple[Path, Path, str],
) -> None:
    repo, _wt, wid = world
    head = _git(repo, "rev-parse", "HEAD")
    res = merge_to_main(repo, wid)
    assert sorted(res["landed_files"]) == ["body.tex", "new.tex"]
    # the author changes their mind: the merged files go back as they were
    _git(repo, "checkout", "--", "body.tex")
    (repo / "new.tex").unlink()
    (repo / "keep.tex").write_text("mine\n", encoding="utf-8")
    GitManager(repo).commit("mine")
    assert _parents(repo) == [head]  # the branch is not recorded as merged
    assert not _pending_file(repo).exists()


def test_record_merged_commit_edges(
    world: tuple[Path, Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, wt, wid = world
    start = _git(repo, "rev-parse", "HEAD")
    assert record_merged_commit(repo, None) == []  # nothing pending
    merge_to_main(repo, wid)
    _commit(repo, "by hand")
    # without the commit it was made on (an unborn branch) nothing is rewritten
    assert record_merged_commit(repo, None) == []
    assert not _pending_file(repo).exists()
    # a branch already contained in HEAD is not added twice
    merge_to_main(repo, wid)
    tip = _git(wt, "rev-parse", "HEAD")
    worktree_merge._record_pending(
        repo,
        branch="x",
        what="worktree x",
        into="main",
        base=start,
        new=tip,
        files=["body.tex"],
        full=tip,
    )
    _git(repo, "merge", "-q", "--no-ff", "-m", "real merge", tip)
    assert record_merged_commit(repo, _git(repo, "rev-parse", "HEAD~1")) == []
    # a branch commit that no longer exists is skipped
    worktree_merge._record_pending(
        repo,
        branch="y",
        what="worktree y",
        into="main",
        base=start,
        new=tip,
        files=["body.tex"],
        full=tip,
    )
    path = _pending_file(repo)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["merges"][0]["full"] = "1" * 40
    path.write_text(json.dumps(data), encoding="utf-8")
    assert record_merged_commit(repo, _git(repo, "rev-parse", "HEAD")) == []
    # a failing record never fails the commit itself
    (repo / "keep.tex").write_text("again\n", encoding="utf-8")

    def broken(*_a: Any, **_k: Any) -> list[str]:
        raise WorktreeError("no")

    monkeypatch.setattr(worktree_merge, "record_merged_commit", broken)
    assert GitManager(repo).commit("still made")


GOOD_ROW = {
    "branch": "b",
    "what": "w",
    "into": "main",
    "message": "m",
    "base": "a" * 40,
    "files": ["a.tex"],
    "incoming": {},
    "full": None,
}


def _rows(**change: Any) -> str:
    return json.dumps({"merges": [{**GOOD_ROW, **change}]})


def test_a_valid_record_is_read(sample_git_repo: Path) -> None:
    """The control for the hostile records below: each of them differs from this in one key."""
    repo = sample_git_repo
    path = _pending_file(repo)
    path.parent.mkdir(parents=True)
    path.write_text(_rows(), encoding="utf-8")
    (repo / "a.tex").write_text("dirty\n", encoding="utf-8")
    pm = pending_merge(repo)
    assert pm is not None and pm["files"] == ["a.tex"] and pm["message"] == "m"


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        "[]",
        '{"merges": {}}',
        '{"merges": [1]}',
        _rows(files=["../../etc/passwd"]),
        _rows(incoming={"/abs": None}),
        _rows(incoming={"a.tex": "--output=x"}),
        _rows(files=[".git/config"]),
        _rows(files=["a//b"]),
        _rows(files=[""]),
        _rows(files=[7]),
        _rows(files=[]),
        _rows(full="HEAD"),
        _rows(branch=1),
        _rows(files="a.tex"),
        _rows(incoming=[]),
        _rows(base="HEAD"),
        _rows(base="--output=x"),
        _rows(base=None),
    ],
)
def test_a_broken_or_hostile_record_is_ignored(sample_git_repo: Path, content: str) -> None:
    repo = sample_git_repo
    path = _pending_file(repo)
    path.parent.mkdir(parents=True)
    path.write_text(content, encoding="utf-8")
    (repo / "a.tex").write_text("dirty\n", encoding="utf-8")
    assert pending_merge(repo) is None
    assert worktree_merge._load_pending(repo) == []


def test_pending_blob_and_tree_blobs(world: tuple[Path, Path, str]) -> None:
    repo, _wt, _wid = world
    assert worktree_merge._pending_blob(repo, None, b"x") is None
    assert worktree_merge._pending_blob(repo, "2" * 40, b"x") == b"x"
    blobs = worktree_merge._tree_blobs(repo, "HEAD", ["body.tex", "nothing.tex"])
    assert blobs["nothing.tex"] is None and blobs["body.tex"]
    assert worktree_merge._disk_side(repo, "nothing.tex") == (None, None)
    (repo / "link.tex").symlink_to("body.tex")
    assert worktree_merge._disk_side(repo, "link.tex") == (None, None)


def test_status_route_offers_the_pending_merge(
    world: tuple[Path, Path, str], config_dir: Path
) -> None:
    repo, wt, wid = world
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper", local_path=repo, overleaf_id="local_only")
    reg.set_active("paper")
    head = _git(repo, "rev-parse", "HEAD")
    (repo / "keep.tex").write_text("my edit\n", encoding="utf-8")
    with TestClient(create_app(config_dir=config_dir)) as client:
        assert client.post("/api/worktrees/main/activate").status_code == 200
        assert client.get("/api/git/status").json()["pending_merge"] is None
        merged = client.post(f"/api/worktrees/{wid}/merge", json={}).json()
        assert merged["merged"] and merged["commit"] is None
        assert _git(repo, "rev-parse", "HEAD") == head
        status = client.get("/api/git/status").json()
        assert status["pending_merge"]["files"] == ["body.tex", "new.tex"]
        assert status["pending_merge"]["message"] == "Merge worktree intro into main"
        assert set(status["status"]["modified"]) >= {"body.tex", "keep.tex"}
        listed = client.get("/api/git/worktrees").json()
        assert listed["attention_count"] == 0  # merged, not newer than main
        done = client.post(
            "/api/git/commit",
            json={"message": "Merge worktree intro into main", "paths": ["body.tex", "new.tex"]},
        ).json()
        assert done["commit"]
        assert client.get("/api/git/status").json()["pending_merge"] is None
    assert _parents(repo) == [head, _git(wt, "rev-parse", "HEAD")]
    assert _git(repo, "status", "--porcelain") == "M keep.tex"


def test_the_worktree_list_shows_a_merge_waiting_for_its_commit(
    world: tuple[Path, Path, str],
) -> None:
    repo, wt, wid = world
    gm = GitManager(repo)

    def entry() -> dict[str, Any]:
        return next(w for w in gm.list_worktrees() if not w["is_current"])

    assert entry()["freshness"] == "ahead" and entry()["merged_pending"] is False
    assert gm.file_freshness("body.tex")["is_stale"] is True
    merge_to_main(repo, wid)
    assert entry()["freshness"] == "merged" and entry()["merged_pending"] is True
    assert gm.file_freshness("body.tex")["is_stale"] is False  # main's files hold it
    # newer work of the worktree is ahead again
    (wt / "body.tex").write_text(_lines(i2="WT three v2"), encoding="utf-8")
    _commit(wt, "v2")
    assert entry()["freshness"] == "ahead" and entry()["merged_pending"] is False
    assert gm.file_freshness("body.tex")["is_stale"] is True


def test_the_status_answers_when_git_cannot_read_the_pending_record(
    world: tuple[Path, Path, str], config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NC05: a worktree deleted while the page polls its status gave HTTP 500."""
    repo, _wt, _wid = world
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper", local_path=repo, overleaf_id="local_only")
    reg.set_active("paper")

    def gone(_repo: Path) -> None:
        raise WorktreeError("fatal: Unable to read current working directory")

    monkeypatch.setattr(worktree_merge, "pending_merge", gone)
    with TestClient(create_app(config_dir=config_dir)) as client:
        assert client.post("/api/worktrees/main/activate").status_code == 200
        res = client.get("/api/git/status")
        assert res.status_code == 200 and res.json()["pending_merge"] is None


# --- what is left to merge -----------------------------------------------------------------------


def _left(repo: Path, wid: str) -> tuple[str, dict[str, bool]]:
    found = worktree_diff(repo, wid)
    rec = worktree_merge.WorktreeRegistry(repo).get(wid)
    assert rec is not None
    assert merge_state(repo, rec.rel_path, rec.branch) == found["merge_state"]
    assert merge_preview(repo, wid)["merge_state"] == found["merge_state"]
    return found["merge_state"], {f["path"]: f["in_main"] for f in found["files"]}


def test_nothing_is_left_once_main_holds_it(world: tuple[Path, Path, str]) -> None:
    repo, wt, wid = world
    assert _left(repo, wid)[0] == "left"
    merge_to_main(repo, wid)
    state, files = _left(repo, wid)
    assert state == "in_main" and files and all(files.values())
    found = worktree_diff(repo, wid)
    assert found["main_uncommitted"] == sorted(files) and found["added"] == 0
    # the next edit in the worktree shows alone, not with what main took already
    old = (wt / "body.tex").read_bytes()
    (wt / "body.tex").write_bytes(b"% next\n" + old)
    body = next(f for f in worktree_diff(repo, wid)["files"] if f["path"] == "body.tex")
    assert (body["added"], body["deleted"]) == (1, 0) and "+% next" in body["patch"]
    (wt / "body.tex").write_bytes(old)
    # main goes on from there: still merged
    text = (repo / "body.tex").read_text("utf-8")
    (repo / "body.tex").write_text(text + "main's own line\n", encoding="utf-8")
    assert _left(repo, wid)[0] == "in_main"
    # a new edit in the worktree, not even committed, is what is left, and only that
    lines = (wt / "body.tex").read_text("utf-8")
    (wt / "body.tex").write_text("% new\n" + lines, encoding="utf-8")
    found = worktree_diff(repo, wid)
    body = next(f for f in found["files"] if f["path"] == "body.tex")
    assert found["merge_state"] == "left" and (body["added"], body["deleted"]) == (1, 0)
    assert "+% new" in body["patch"] and "own line" not in body["patch"].replace(" main's", "")
    # main drops the merge: everything is left again
    _git(repo, "checkout", "-q", "--", "body.tex")
    (repo / "new.tex").unlink()
    (wt / "body.tex").write_text(lines, encoding="utf-8")
    assert _left(repo, wid) == ("left", dict.fromkeys(files, False))


def test_an_edit_of_a_new_file_that_waits_in_main_shows_alone(
    world: tuple[Path, Path, str],
) -> None:
    repo, wt, wid = world
    merge_to_main(repo, wid)
    (wt / "new.tex").write_bytes((wt / "new.tex").read_bytes() + b"% next\n")
    assert _left(repo, wid)[0] == "left"
    found = next(f for f in worktree_diff(repo, wid)["files"] if f["path"] == "new.tex")
    assert (found["added"], found["deleted"]) == (1, 0) and "+% next" in found["patch"]


def test_after_the_commit_and_without_a_change_nothing_differs(
    world: tuple[Path, Path, str],
) -> None:
    repo, _, wid = world
    res = merge_to_main(repo, wid)
    GitManager(repo).commit(res["commit_message"])
    assert _left(repo, wid) == ("none", {})


def test_files_copied_by_hand_count_as_merged(world: tuple[Path, Path, str]) -> None:
    repo, wt, wid = world
    name = "hình một.tex"
    (wt / name).write_text("mới\n", encoding="utf-8")
    assert _left(repo, wid)[1][name] is False
    for file in ("body.tex", "new.tex", name):
        (repo / file).write_bytes((wt / file).read_bytes())
    assert _left(repo, wid)[0] == "in_main"
    (wt / name).chmod(0o755)
    assert _left(repo, wid)[1][name] is False
    (wt / name).chmod(0o644)
    # a folder in the way, or a conflict, is never "merged"
    (repo / name).unlink()
    (repo / name).mkdir()
    assert _left(repo, wid)[1][name] is False
    (repo / "body.tex").write_text(_lines(i2="MAIN three"), encoding="utf-8")
    (wt / "body.tex").write_text(_lines(i2="WT other"), encoding="utf-8")
    assert _left(repo, wid)[1]["body.tex"] is False


def test_a_worktree_that_git_cannot_read_is_not_called_merged(
    world: tuple[Path, Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, wt, _ = world
    rel = wt.relative_to(repo).as_posix()
    assert merge_state(repo, "gone", "x") == "none"

    def broken(*args: Any, **kwargs: Any) -> bytes:
        raise WorktreeError("no")

    monkeypatch.setattr(worktree_merge, "_git_bytes", broken)
    assert merge_state(repo, rel, "x") == "left"
