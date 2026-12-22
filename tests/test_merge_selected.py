"""Selective merge of a worktree into `main`: pick files and hunks (Merge Center).

Every subset of three hunks is merged against four states of `main` and the result is checked
against an oracle; then whole-file kinds (added, deleted, binary, mode change), repeated partial
merges until nothing is left, the routes, and every refusal.
"""

from __future__ import annotations

import itertools
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from leafgit import worktree_merge
from leafgit.git_ops import GitManager
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app
from leafgit.worktree_manager import WorktreeError, create_worktree
from leafgit.worktree_merge import merge_preview, merge_selected

BASE = [f"line {i}" for i in range(1, 31)]
CHANGED = {2: "WT three", 14: "WT fifteen", 26: "WT twenty-seven"}  # index -> worktree text
HUNK_LINE = [2, 14, 26]  # hunk id -> changed index


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, text=True, capture_output=True, check=True
    ).stdout.strip()


def _text(lines: list[str]) -> str:
    return "\n".join(lines) + "\n"


def _commit(cwd: Path, msg: str) -> None:
    _git(cwd, "add", "-A")
    _git(cwd, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", msg)


def _commit_merge(repo: Path, res: dict[str, Any]) -> None:
    """Commit what a merge wrote into main, as the author does in the Git tab."""
    assert res["commit"] is None
    GitManager(repo).commit(res["commit_message"], paths=res["landed_files"])


def _setup(repo: Path) -> tuple[str, Path]:
    (repo / "body.tex").write_text(_text(BASE), encoding="utf-8")
    _commit(repo, "base body")
    rec = create_worktree(repo, "sel")
    wt = repo / rec.rel_path
    lines = list(BASE)
    for idx, txt in CHANGED.items():
        lines[idx] = txt
    (wt / "body.tex").write_text(_text(lines), encoding="utf-8")
    _commit(wt, "worktree edits")
    return rec.worktree_id, wt


MAIN_STATES = ("untouched", "elsewhere", "same_as_hunk1", "conflicts_hunk0")


def _apply_main_state(repo: Path, state: str) -> list[str]:
    lines = list(BASE)
    if state == "elsewhere":
        lines[8] = "MAIN nine"
    elif state == "same_as_hunk1":
        lines[14] = CHANGED[14]
    elif state == "conflicts_hunk0":
        lines[2] = "MAIN three"
    if state != "untouched":
        (repo / "body.tex").write_text(_text(lines), encoding="utf-8")
        _commit(repo, f"main {state}")
    return lines


CASES = [
    (state, subset)
    for state in MAIN_STATES
    for r in range(4)
    for subset in itertools.combinations(range(3), r)
]


@pytest.fixture
def project(config_dir: Path, sample_git_repo: Path) -> Path:
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper", local_path=sample_git_repo, overleaf_id="local_only")
    reg.set_active("paper")
    return sample_git_repo


@pytest.mark.parametrize(("state", "subset"), CASES, ids=[f"{s}|{list(c)}" for s, c in CASES])
def test_every_hunk_subset_against_every_main_state(
    project: Path, state: str, subset: tuple[int, ...]
) -> None:
    repo = project
    wid, wt = _setup(repo)
    main_lines = _apply_main_state(repo, state)
    before = _git(repo, "rev-parse", "HEAD")

    preview = merge_preview(repo, wid)
    body = next(f for f in preview["files"] if f["path"] == "body.tex")
    assert [h["id"] for h in body["hunks"]] == [0, 1, 2]
    assert not body["whole_file"] and body["added"] == 3 and body["deleted"] == 3
    assert body["main_changed"] is (state != "untouched")
    assert [h["in_main"] for h in body["hunks"]] == [False, state == "same_as_hunk1", False]
    assert [h["conflict"] for h in body["hunks"]] == [state == "conflicts_hunk0", False, False]
    assert body["hunks"][0]["header"] == "@@ -1,6 +1,6 @@"
    assert {"t": "+", "text": "WT three"} in body["hunks"][0]["lines"]

    sel: dict[str, Any] = {"body.tex": list(subset)}
    if not subset:
        with pytest.raises(WorktreeError, match="at least one"):
            merge_selected(repo, wid, sel)
        return
    if state == "conflicts_hunk0" and 0 in subset:
        with pytest.raises(WorktreeError, match="conflict with"):
            merge_selected(repo, wid, sel)
        assert _git(repo, "rev-parse", "HEAD") == before
        return
    if state == "same_as_hunk1" and subset == (1,):
        with pytest.raises(WorktreeError, match="already in"):
            merge_selected(repo, wid, sel)
        return

    res = merge_selected(repo, wid, sel, expect_head=preview["head"])
    expected = list(main_lines)
    for hid in subset:
        expected[HUNK_LINE[hid]] = CHANGED[HUNK_LINE[hid]]
    assert (repo / "body.tex").read_text(encoding="utf-8") == _text(expected)
    assert res["merged"] and res["into"] == preview["into"]
    full = len(subset) == 3 and state == "untouched"
    assert res["partial"] is not full
    # Nothing is committed: the merge waits in main's files for the author's commit.
    assert _git(repo, "rev-parse", "HEAD") == before and res["head"] == before
    assert res["landed_files"] == ["body.tex"]
    assert _git(repo, "status", "--porcelain", "--", "body.tex") == "M body.tex"
    whole = "" if full else "selected changes of "
    assert res["commit_message"] == f"Merge {whole}worktree sel into {res['into']}"
    assert res["skipped_hunks"] == 3 - len(subset)
    # The worktree itself is untouched.
    assert (wt / "body.tex").read_text(encoding="utf-8").count("WT ") == 3
    # What main's files hold is in main, committed or not.
    after = merge_preview(repo, wid)
    flags = [h["in_main"] for h in after["files"][0]["hunks"]]
    for hid in subset:
        assert flags[hid] is True
    _commit_merge(repo, res)
    parents = _git(repo, "rev-list", "--parents", "-n", "1", "HEAD").split()
    assert len(parents) == (3 if full else 2)  # a whole merge records the branch as merged
    assert parents[1] == before
    assert _git(repo, "status", "--porcelain", "--", "body.tex") == ""


def test_partial_merges_until_nothing_is_left_then_full_merge_is_clean(project: Path) -> None:
    repo = project
    wid, wt = _setup(repo)
    for hid in (2, 0):
        merge_selected(repo, wid, {"body.tex": [hid]})
    pv = merge_preview(repo, wid)
    assert [h["in_main"] for h in pv["files"][0]["hunks"]] == [True, False, True]
    with pytest.raises(WorktreeError, match="already in"):
        merge_selected(repo, wid, {"body.tex": [0, 2]})
    # main's commit still has none of the worktree: taking all of it is the whole merge,
    # on top of the hunks main's files took already.
    res = merge_selected(repo, wid, {"body.tex": "all"})
    assert res["partial"] is False and res["skipped_hunks"] == 0
    assert (repo / "body.tex").read_bytes() == (wt / "body.tex").read_bytes()
    assert merge_preview(repo, wid)["files"][0]["in_main"] is True
    _commit_merge(repo, res)
    # The commit records the branch as merged: git has nothing left to merge.
    branch = f"leafgit/wt/{wid.removeprefix('wt-')}"
    assert _git(repo, "merge-base", "--is-ancestor", branch, "HEAD") == ""
    assert (repo / "body.tex").read_bytes() == (wt / "body.tex").read_bytes()


def test_adjacent_hunk_merged_earlier_does_not_block_the_rest(project: Path) -> None:
    repo = project
    (repo / "near.tex").write_text(_text(BASE), encoding="utf-8")
    _commit(repo, "near")
    rec = create_worktree(repo, "near-hunks")
    wt = repo / rec.rel_path
    lines = list(BASE)
    lines[5], lines[13] = "A", "B"  # one line between their contexts: two hunks
    (wt / "near.tex").write_text(_text(lines), encoding="utf-8")
    _commit(wt, "near edits")
    hunks = merge_preview(repo, rec.worktree_id)["files"][0]["hunks"]
    assert len(hunks) == 2
    merge_selected(repo, rec.worktree_id, {"near.tex": [1]})
    merge_selected(repo, rec.worktree_id, {"near.tex": [0]})
    assert (repo / "near.tex").read_bytes() == (wt / "near.tex").read_bytes()


def test_whole_file_kinds_and_file_level_selection(project: Path) -> None:
    repo = project
    (repo / "gone.tex").write_text("old\n", encoding="utf-8")
    (repo / "fig.bin").write_bytes(b"\0\1\2")
    (repo / "run.sh").write_text("echo hi\n", encoding="utf-8")
    _commit(repo, "files")
    rec = create_worktree(repo, "kinds")
    wt = repo / rec.rel_path
    (wt / "new.tex").write_text("brand new\nfile\n", encoding="utf-8")
    (wt / "gone.tex").unlink()
    (wt / "fig.bin").write_bytes(b"\0\x09\x09")
    (wt / "run.sh").chmod(0o755)
    (wt / "empty.tex").write_text("", encoding="utf-8")
    _commit(wt, "kinds")
    pv = merge_preview(repo, rec.worktree_id)
    by = {f["path"]: f for f in pv["files"]}
    assert set(by) == {"new.tex", "gone.tex", "fig.bin", "run.sh", "empty.tex"}
    assert all(f["whole_file"] and f["hunks"] == [] for f in by.values())
    assert by["new.tex"]["status"] == "A" and by["new.tex"]["added"] == 2
    assert by["gone.tex"]["status"] == "D" and by["gone.tex"]["deleted"] == 1
    assert by["fig.bin"]["binary"] and by["fig.bin"]["added"] == 0
    with pytest.raises(WorktreeError, match="whole file"):
        merge_selected(repo, rec.worktree_id, {"new.tex": [0]})

    res = merge_selected(repo, rec.worktree_id, {"new.tex": "all", "gone.tex": "all"})
    assert res["partial"] and res["files"] == ["gone.tex", "new.tex"]
    assert res["skipped_files"] == 3
    assert (repo / "new.tex").read_text(encoding="utf-8") == "brand new\nfile\n"
    assert not (repo / "gone.tex").exists()
    merge_selected(repo, rec.worktree_id, {"fig.bin": "all", "run.sh": "all"})
    assert (repo / "fig.bin").read_bytes() == b"\0\x09\x09"
    assert os.access(repo / "run.sh", os.X_OK)
    left = merge_preview(repo, rec.worktree_id)["files"]
    assert {f["path"]: f["in_main"] for f in left}["empty.tex"] is False
    assert all(f["in_main"] for f in left if f["path"] != "empty.tex")


def test_whole_file_conflicts_with_main(project: Path) -> None:
    repo = project
    (repo / "fig.bin").write_bytes(b"\0base")
    (repo / "t.tex").write_text("a\n", encoding="utf-8")
    _commit(repo, "files")
    rec = create_worktree(repo, "wf-conflict")
    wt = repo / rec.rel_path
    (wt / "fig.bin").write_bytes(b"\0theirs")
    (wt / "t.tex").unlink()
    (wt / "both.tex").write_text("wt\n", encoding="utf-8")
    _commit(wt, "wt")
    (repo / "fig.bin").write_bytes(b"\0ours")
    (repo / "t.tex").write_text("a\nmain edit\n", encoding="utf-8")
    (repo / "both.tex").write_text("main\n", encoding="utf-8")
    _commit(repo, "main")
    by = {f["path"]: f for f in merge_preview(repo, rec.worktree_id)["files"]}
    assert by["fig.bin"]["conflict"] and by["t.tex"]["conflict"] and by["both.tex"]["conflict"]
    for rel in by:
        with pytest.raises(WorktreeError, match="conflict with"):
            merge_selected(repo, rec.worktree_id, {rel: "all"})


def test_whole_text_file_merges_with_main_edits(project: Path) -> None:
    repo = project
    (repo / "w.tex").write_text(_text(BASE), encoding="utf-8")
    (repo / "x.sh").write_text("x\n", encoding="utf-8")
    _commit(repo, "w")
    rec = create_worktree(repo, "wf-merge")
    wt = repo / rec.rel_path
    lines = list(BASE)
    lines[25] = "WT"
    (wt / "w.tex").write_text(_text(lines), encoding="utf-8")
    (wt / "x.sh").write_text("x\ny\n", encoding="utf-8")
    (wt / "x.sh").chmod(0o755)  # mode + content: a whole-file change
    _commit(wt, "wt")
    main = list(BASE)
    main[1] = "MAIN"
    (repo / "w.tex").write_text(_text(main), encoding="utf-8")
    (repo / "x.sh").write_text("x\nmain\n", encoding="utf-8")
    _commit(repo, "main")
    by = {f["path"]: f for f in merge_preview(repo, rec.worktree_id)["files"]}
    assert by["x.sh"]["whole_file"] and by["x.sh"]["conflict"]
    merge_selected(repo, rec.worktree_id, {"w.tex": "all"})
    out = (repo / "w.tex").read_text(encoding="utf-8").splitlines()
    assert out[1] == "MAIN" and out[25] == "WT"


def test_refusals_leave_main_alone(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = project
    wid, wt = _setup(repo)
    head = _git(repo, "rev-parse", "HEAD")
    with pytest.raises(WorktreeError, match="not 'main'"):
        merge_preview(repo, "main")
    with pytest.raises(WorktreeError, match="no change"):
        merge_selected(repo, wid, {"nope.tex": "all"})
    with pytest.raises(WorktreeError, match="no hunk 7"):
        merge_selected(repo, wid, {"body.tex": [0, 7]})
    for bad in ("some", [True], ["1"], 3):
        with pytest.raises(WorktreeError, match="'all' or a list"):
            merge_selected(repo, wid, {"body.tex": bad})
    with pytest.raises(WorktreeError, match="changed since"):
        merge_selected(repo, wid, {"body.tex": [0]}, expect_head="0" * 40)
    with pytest.raises(WorktreeError, match="changed since"):
        merge_selected(repo, wid, {"body.tex": [0]}, expect_main="0" * 40)
    (wt / "body.tex").write_text("dirty\n", encoding="utf-8")
    with pytest.raises(WorktreeError, match="uncommitted changes"):
        merge_selected(repo, wid, {"body.tex": [0]})
    _git(wt, "checkout", "--", "body.tex")
    (repo / "body.tex").write_text("dirty main\n", encoding="utf-8")
    # Main's uncommitted edit is kept, not a refusal: here it conflicts, so it is asked about
    asked = merge_selected(repo, wid, {"body.tex": [0]})
    assert asked["merged"] is False and asked["local_conflicts"][0]["path"] == "body.tex"
    assert (repo / "body.tex").read_text(encoding="utf-8") == "dirty main\n"
    _git(repo, "checkout", "--", "body.tex")

    fails = SimpleNamespace(success=False)
    monkeypatch.setattr(worktree_merge.LatexCompiler, "compile", lambda *a, **k: fails)
    with pytest.raises(WorktreeError, match="compile gate"):
        merge_selected(repo, wid, {"body.tex": [0]}, compile_check=True)
    assert _git(repo, "rev-parse", "HEAD") == head
    ok = SimpleNamespace(success=True)
    monkeypatch.setattr(worktree_merge.LatexCompiler, "compile", lambda *a, **k: ok)
    res = merge_selected(repo, wid, {"body.tex": [0]}, compile_check=True)
    assert res["partial"] and res["files"] == ["body.tex"]


def test_git_helpers_report_errors(project: Path) -> None:
    with pytest.raises(WorktreeError, match="ls-tree|Not a valid|bad"):
        worktree_merge._git_bytes(project, "ls-tree", "no-such-rev")
    with pytest.raises(WorktreeError, match="git cat-file -e 0+ failed"):
        worktree_merge._git_bytes(project, "cat-file", "-e", "0" * 40)
    assert worktree_merge._tree_entry(project, "HEAD", "missing.tex") is None
    assert worktree_merge._apply_hunks([b"a\n"], [b"b\n"], set()) == b"a\n"


def test_routes_preview_and_merge(project: Path, config_dir: Path) -> None:
    repo = project
    wid, _wt = _setup(repo)
    with TestClient(create_app(config_dir=config_dir)) as client:
        pv = client.get(f"/api/worktrees/{wid}/merge-preview")
        assert pv.status_code == 200 and pv.json()["project"] == "paper"
        assert client.get("/api/worktrees/main/merge-preview").status_code == 400
        bad = client.post(f"/api/worktrees/{wid}/merge-selected", json={"selection": {}})
        assert bad.status_code == 400 and "at least one" in bad.json()["detail"]
        body = {"selection": {"body.tex": [1]}, "expect_head": pv.json()["head"]}
        ok = client.post(f"/api/worktrees/{wid}/merge-selected", json=body)
        assert ok.status_code == 200 and ok.json()["partial"] is True
        rest = client.post(
            f"/api/worktrees/{wid}/merge-selected", json={"selection": {"body.tex": [0, 2]}}
        )
        assert rest.status_code == 200 and rest.json()["skipped_hunks"] == 1
    events = (config_dir / "events.jsonl").read_text(encoding="utf-8")
    assert "Merged selected changes of" in events


def test_route_full_pick_records_a_real_merge(project: Path, config_dir: Path) -> None:
    repo = project
    wid, _wt = _setup(repo)
    with TestClient(create_app(config_dir=config_dir)) as client:
        assert client.post("/api/worktrees/main/activate").status_code == 200
        res = client.post(
            f"/api/worktrees/{wid}/merge-selected", json={"selection": {"body.tex": "all"}}
        )
        assert res.status_code == 200 and res.json()["partial"] is False
        assert len(_git(repo, "rev-list", "--parents", "-n", "1", "HEAD").split()) == 2
        status = client.get("/api/git/status").json()
        assert status["pending_merge"]["files"] == ["body.tex"]
        committed = client.post(
            "/api/git/commit", json={"message": status["pending_merge"]["message"]}
        )
        assert committed.status_code == 200 and committed.json()["commit"]
        assert client.get("/api/git/status").json()["pending_merge"] is None
    assert len(_git(repo, "rev-list", "--parents", "-n", "1", "HEAD").split()) == 3
    events = (config_dir / "events.jsonl").read_text(encoding="utf-8")
    assert f"Merged {wid} into main's files; not committed" in events


# ── Settling conflicts region by region ──

TAKES = ("ours", "theirs", "both", "both_theirs_first", "base", "custom")


def _expect(take: str, ours: str, base: str, theirs: str) -> str:
    return {
        "ours": ours,
        "theirs": theirs,
        "both": ours + theirs,
        "both_theirs_first": theirs + ours,
        "base": base,
        "custom": "hand made\n",
    }[take]


def _choice(take: str) -> dict[str, str]:
    return {"take": take, "text": "hand made"} if take == "custom" else {"take": take}


def test_segments_parse_regions_and_keep_text() -> None:
    segs = worktree_merge.conflict_segments(
        b"a\nO\nc\nd\nO2\n", b"a\nB\nc\nd\nB2\n", b"a\nT\nc\nd\nT2\n"
    )
    assert [("text" in s) for s in segs] == [True, False, True, False]
    assert segs[1] == {"ours": b"O\n", "base": b"B\n", "theirs": b"T\n"}
    view = worktree_merge.regions_view(segs)
    assert view[1] == {"id": 1, "ours": ["O2"], "base": ["B2"], "theirs": ["T2"]}
    clean = worktree_merge.conflict_segments(b"x\n", b"x\n", b"x\ny\n")
    assert clean == [{"text": b"x\ny\n"}]
    # Lines that look like Git's default 7-character markers are plain text here.
    looks = worktree_merge.conflict_segments(b"=======\n", b"=======\n", b"=======\n")
    assert looks == [{"text": b"=======\n"}]


@pytest.mark.parametrize(("t0", "t1"), list(itertools.product(TAKES, TAKES)))
def test_resolve_segments_every_pair_of_choices(t0: str, t1: str) -> None:
    segs = worktree_merge.conflict_segments(
        b"a\nO\nc\nd\ne\nO2\n", b"a\nB\nc\nd\ne\nB2\n", b"a\nT\nc\nd\ne\nT2\n"
    )
    out = worktree_merge.resolve_segments(segs, [_choice(t0), _choice(t1)], "f")
    assert out.decode() == "a\n" + _expect(t0, "O\n", "B\n", "T\n") + "c\nd\ne\n" + _expect(
        t1, "O2\n", "B2\n", "T2\n"
    )


def test_resolve_segments_refusals() -> None:
    segs = worktree_merge.conflict_segments(b"O\n", b"B\n", b"T\n")
    for bad, msg in (
        ([], "1 conflict"),
        ("ours", "0 choice"),
        ([{"take": "mine"}], "one of"),
        (["ours"], "one of"),
        ([{"take": "custom"}], "needs its text"),
        ([{"take": "custom", "text": "<<<<<<< x\n"}], "markers"),
    ):
        with pytest.raises(WorktreeError, match=msg):
            worktree_merge.resolve_segments(segs, bad, "f")
    assert worktree_merge.resolve_segments(segs, [{"take": "custom", "text": ""}], "f") == b""


def test_segments_report_a_broken_merge_file(monkeypatch: pytest.MonkeyPatch) -> None:
    real = subprocess.run

    def broken(cmd: list[str], **kw: Any) -> Any:
        if cmd[:2] == ["git", "merge-file"]:
            return SimpleNamespace(returncode=255, stdout=b"", stderr=b"")
        return real(cmd, **kw)

    monkeypatch.setattr(worktree_merge.subprocess, "run", broken)
    with pytest.raises(WorktreeError, match="merge-file failed"):
        worktree_merge.conflict_segments(b"a\n", b"b\n", b"c\n")


@pytest.mark.parametrize("take", TAKES)
def test_merge_selected_settles_a_conflicting_hunk(project: Path, take: str) -> None:
    repo = project
    wid, wt = _setup(repo)
    main_lines = _apply_main_state(repo, "conflicts_hunk0")
    pv = merge_preview(repo, wid)
    hunk = pv["files"][0]["hunks"][0]
    assert hunk["conflict"] and hunk["regions"] == [
        {"id": 0, "ours": ["MAIN three"], "base": ["line 3"], "theirs": ["WT three"]}
    ]
    assert pv["files"][0]["hunks"][1]["regions"] == []
    with pytest.raises(WorktreeError, match="choose how to settle"):
        merge_selected(repo, wid, {"body.tex": [0, 2]})
    res = {"body.tex": {"0": [_choice(take)]}}
    out = merge_selected(repo, wid, {"body.tex": [0, 2]}, resolutions=res)
    expected = list(main_lines)
    expected[26] = CHANGED[26]
    got = (repo / "body.tex").read_text(encoding="utf-8")
    region = _expect(take, "MAIN three\n", "line 3\n", "WT three\n")
    want = _text(expected).replace("MAIN three\n", region, 1)
    assert got == want
    assert out["partial"] and out["commit"] is None and out["landed_files"] == ["body.tex"]


def test_merge_selected_take_a_whole_side_of_a_hunked_file(project: Path) -> None:
    repo = project
    wid, wt = _setup(repo)
    _apply_main_state(repo, "conflicts_hunk0")
    with pytest.raises(WorktreeError, match="already in"):
        merge_selected(repo, wid, {"body.tex": "all"}, resolutions={"body.tex": {"take": "ours"}})
    merge_selected(repo, wid, {"body.tex": "all"}, resolutions={"body.tex": {"take": "theirs"}})
    assert (repo / "body.tex").read_bytes() == (wt / "body.tex").read_bytes()


def test_merge_selected_settles_whole_files(project: Path) -> None:
    repo = project
    (repo / "fig.bin").write_bytes(b"\0base")
    (repo / "t.tex").write_text("a\n", encoding="utf-8")
    _commit(repo, "files")
    rec = create_worktree(repo, "wf-settle")
    wt = repo / rec.rel_path
    (wt / "fig.bin").write_bytes(b"\0theirs")
    (wt / "t.tex").unlink()
    (wt / "both.tex").write_text("wt\n", encoding="utf-8")
    _commit(wt, "wt")
    (repo / "fig.bin").write_bytes(b"\0ours")
    (repo / "t.tex").write_text("a\nmain edit\n", encoding="utf-8")
    (repo / "both.tex").write_text("main\n", encoding="utf-8")
    _commit(repo, "main")
    by = {f["path"]: f for f in merge_preview(repo, rec.worktree_id)["files"]}
    assert by["both.tex"]["regions"] == [{"id": 0, "ours": ["main"], "base": [], "theirs": ["wt"]}]
    assert by["fig.bin"]["regions"] == [] and by["t.tex"]["regions"] == []
    wid = rec.worktree_id
    with pytest.raises(WorktreeError, match="object per file"):
        merge_selected(repo, wid, {"both.tex": "all"}, resolutions={"both.tex": []})
    with pytest.raises(WorktreeError, match="choose how"):
        merge_selected(repo, wid, {"both.tex": "all"}, resolutions={"both.tex": {}})
    merge_selected(
        repo, wid, {"both.tex": "all"}, resolutions={"both.tex": {"regions": [{"take": "both"}]}}
    )
    assert (repo / "both.tex").read_text(encoding="utf-8") == "main\nwt\n"
    with pytest.raises(WorktreeError, match="already in"):
        merge_selected(repo, wid, {"fig.bin": "all"}, resolutions={"fig.bin": {"take": "ours"}})
    merge_selected(
        repo,
        wid,
        {"fig.bin": "all", "t.tex": "all"},
        resolutions={"fig.bin": {"take": "theirs"}, "t.tex": {"take": "theirs"}},
    )
    assert (repo / "fig.bin").read_bytes() == b"\0theirs"
    assert not (repo / "t.tex").exists()


def test_merge_selected_whole_file_region_choice_equal_to_main(project: Path) -> None:
    repo = project
    (repo / "x.sh").write_text("x\n", encoding="utf-8")
    _commit(repo, "x")
    rec = create_worktree(repo, "wf-mode")
    wt = repo / rec.rel_path
    (wt / "x.sh").write_text("x\ny\n", encoding="utf-8")
    (wt / "x.sh").chmod(0o755)
    _commit(wt, "wt")
    (repo / "x.sh").write_text("x\nmain\n", encoding="utf-8")
    _commit(repo, "main")
    wid = rec.worktree_id
    f = merge_preview(repo, wid)["files"][0]
    assert f["conflict"] and len(f["regions"]) == 1
    # Main's text with the worktree's executable bit is still a change.
    merge_selected(
        repo, wid, {"x.sh": "all"}, resolutions={"x.sh": {"regions": [{"take": "ours"}]}}
    )
    assert (repo / "x.sh").read_text(encoding="utf-8") == "x\nmain\n"
    assert os.access(repo / "x.sh", os.X_OK)


def test_mode_only_edit_on_main_keeps_whole_text_merge(project: Path) -> None:
    repo = project
    (repo / "m.tex").write_text(_text(BASE), encoding="utf-8")
    _commit(repo, "m")
    rec = create_worktree(repo, "wf-same")
    wt = repo / rec.rel_path
    (wt / "m.tex").write_text(_text(BASE[:-1]), encoding="utf-8")
    (wt / "n.tex").write_text("n\n", encoding="utf-8")
    _commit(wt, "wt")
    lines = list(BASE)
    lines[0] = "MAIN"
    (repo / "m.tex").write_text(_text(lines), encoding="utf-8")
    (repo / "n.tex").write_text("n\n", encoding="utf-8")
    _commit(repo, "main")
    by = {f["path"]: f for f in merge_preview(repo, rec.worktree_id)["files"]}
    assert by["n.tex"]["in_main"]
    merge_selected(repo, rec.worktree_id, {"m.tex": "all"})
    assert (repo / "m.tex").read_text(encoding="utf-8") == _text(lines[:-1])


def _sync_conflict(repo: Path) -> tuple[str, Path]:
    (repo / "c.tex").write_text("a\nX\nb\nc\nd\ne\nY\n", encoding="utf-8")
    (repo / "gone.tex").write_text("g\n", encoding="utf-8")
    (repo / "pic.bin").write_bytes(b"\0p")
    _commit(repo, "base")
    rec = create_worktree(repo, "sync-regions")
    wt = repo / rec.rel_path
    (wt / "c.tex").write_text("a\nWT1\nb\nc\nd\ne\nWT2\n", encoding="utf-8")
    (wt / "gone.tex").write_text("g wt\n", encoding="utf-8")
    (wt / "pic.bin").write_bytes(b"\0wt")
    _commit(wt, "wt")
    (repo / "c.tex").write_text("a\nM1\nb\nc\nd\ne\nM2\n", encoding="utf-8")
    (repo / "gone.tex").unlink()
    (repo / "pic.bin").write_bytes(b"\0main")
    _commit(repo, "main")
    return rec.worktree_id, wt


def test_update_from_main_conflicts_are_settled_region_by_region(project: Path) -> None:
    repo = project
    wid, wt = _sync_conflict(repo)
    assert worktree_merge.sync_from_main(repo, wid)["status"] == "conflicts"
    listed = worktree_merge.list_conflicts(repo, wid)
    assert listed["merging"] and listed["theirs_label"] == "main"
    by = {c["path"]: c for c in listed["conflicts"]}
    assert [r["ours"] for r in by["c.tex"]["regions"]] == [["WT1"], ["WT2"]]
    assert [r["theirs"] for r in by["c.tex"]["regions"]] == [["M1"], ["M2"]]
    assert by["gone.tex"]["theirs_deleted"] and by["gone.tex"]["regions"] == []
    assert by["pic.bin"]["regions"] == []

    with pytest.raises(WorktreeError, match="no conflict"):
        worktree_merge.resolve_conflict_regions(repo, wid, {"other.tex": []})
    with pytest.raises(WorktreeError, match="whole side"):
        worktree_merge.resolve_conflict_regions(repo, wid, {"gone.tex": []})
    with pytest.raises(WorktreeError, match="2 conflict"):
        worktree_merge.resolve_conflict_regions(repo, wid, {"c.tex": [{"take": "ours"}]})
    part = worktree_merge.resolve_conflict_regions(
        repo, wid, {"c.tex": [{"take": "theirs"}, {"take": "custom", "text": "Z"}]}
    )
    assert part == {
        "resolved": ["c.tex"],
        "removed": [],
        "remaining": ["gone.tex", "pic.bin"],
        "committed": False,
    }
    assert (wt / "c.tex").read_text(encoding="utf-8") == "a\nM1\nb\nc\nd\ne\nZ\n"
    done = worktree_merge.resolve_conflict_regions(
        repo, wid, {"gone.tex": {"take": "theirs"}, "pic.bin": {"take": "ours"}}
    )
    assert done["removed"] == ["gone.tex"] and done["committed"] is True
    assert not (wt / "gone.tex").exists()
    assert (wt / "pic.bin").read_bytes() == b"\0wt"
    assert not worktree_merge.list_conflicts(repo, wid)["merging"]
    with pytest.raises(WorktreeError, match="worktree ID"):
        worktree_merge.list_conflicts(repo, "main")
    with pytest.raises(WorktreeError, match="worktree ID"):
        worktree_merge.resolve_conflict_regions(repo, "main", {})


def test_conflict_routes(project: Path, config_dir: Path) -> None:
    repo = project
    wid, wt = _sync_conflict(repo)
    with TestClient(create_app(config_dir=config_dir)) as client:
        assert client.post(f"/api/worktrees/{wid}/sync-from-main").json()["status"] == "conflicts"
        got = client.get(f"/api/worktrees/{wid}/conflicts")
        assert got.status_code == 200 and len(got.json()["conflicts"]) == 3
        assert client.get("/api/worktrees/main/conflicts").status_code == 400
        bad = client.post(f"/api/worktrees/{wid}/resolve-regions", json={"choices": {"x": []}})
        assert bad.status_code == 400
        ok = client.post(
            f"/api/worktrees/{wid}/resolve-regions",
            json={
                "choices": {
                    "c.tex": [{"take": "both"}, {"take": "base"}],
                    "gone.tex": {"take": "ours"},
                    "pic.bin": {"take": "theirs"},
                }
            },
        )
        assert ok.status_code == 200 and ok.json()["committed"] is True
    assert (wt / "c.tex").read_text(encoding="utf-8") == "a\nWT1\nM1\nb\nc\nd\ne\nY\n"
    assert (wt / "pic.bin").read_bytes() == b"\0main"
    assert (wt / "gone.tex").read_text(encoding="utf-8") == "g wt\n"


def test_whole_file_with_mode_change_merges_or_settles_to_main(project: Path) -> None:
    repo = project
    (repo / "run.sh").write_text(_text(BASE), encoding="utf-8")
    (repo / "two.sh").write_text("x\n", encoding="utf-8")
    _commit(repo, "scripts")
    rec = create_worktree(repo, "wf-mode-merge")
    wt = repo / rec.rel_path
    wt_lines = list(BASE)
    wt_lines[29] = "WT end"
    (wt / "run.sh").write_text(_text(wt_lines), encoding="utf-8")
    (wt / "run.sh").chmod(0o755)
    (wt / "two.sh").write_text("x\nwt\n", encoding="utf-8")
    (wt / "two.sh").chmod(0o755)
    _commit(wt, "wt")
    main_lines = list(BASE)
    main_lines[0] = "MAIN start"
    (repo / "run.sh").write_text(_text(main_lines), encoding="utf-8")
    (repo / "two.sh").write_text("x\nmain\n", encoding="utf-8")
    (repo / "two.sh").chmod(0o755)
    _commit(repo, "main")
    wid = rec.worktree_id
    by = {f["path"]: f for f in merge_preview(repo, wid)["files"]}
    assert by["run.sh"]["whole_file"] and not by["run.sh"]["conflict"]
    assert by["two.sh"]["conflict"]
    merge_selected(repo, wid, {"run.sh": "all"})
    out = (repo / "run.sh").read_text(encoding="utf-8").splitlines()
    assert out[0] == "MAIN start" and out[29] == "WT end"
    assert os.access(repo / "run.sh", os.X_OK)
    # Both made it executable; keeping main's text is then exactly main: nothing to do.
    with pytest.raises(WorktreeError, match="already in"):
        merge_selected(
            repo, wid, {"two.sh": "all"}, resolutions={"two.sh": {"regions": [{"take": "ours"}]}}
        )


def test_hunks_of_a_file_main_deleted(project: Path) -> None:
    repo = project
    wid, wt = _setup(repo)
    (repo / "body.tex").unlink()
    _commit(repo, "main drops body")
    f = merge_preview(repo, wid)["files"][0]
    assert all(h["conflict"] and h["regions"] == [] for h in f["hunks"])
    with pytest.raises(WorktreeError, match="choose how"):
        merge_selected(repo, wid, {"body.tex": [1]})
    merge_selected(repo, wid, {"body.tex": [1]}, resolutions={"body.tex": {"take": "theirs"}})
    got = (repo / "body.tex").read_text(encoding="utf-8").splitlines()
    assert got[14] == "WT fifteen" and got[2] == "line 3"


def test_update_from_main_works_without_a_git_identity(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = project
    for var in (
        "EMAIL",
        "GIT_AUTHOR_NAME",
        "GIT_AUTHOR_EMAIL",
        "GIT_COMMITTER_NAME",
        "GIT_COMMITTER_EMAIL",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    subprocess.run(["git", "config", "--unset", "user.name"], cwd=repo, check=False)
    subprocess.run(["git", "config", "--unset", "user.email"], cwd=repo, check=False)
    wid, wt = _sync_conflict(repo)
    assert worktree_merge.sync_from_main(repo, wid)["status"] == "conflicts"
    choices = {
        "c.tex": [{"take": "ours"}, {"take": "theirs"}],
        "gone.tex": {"take": "ours"},
        "pic.bin": {"take": "ours"},
    }
    assert worktree_merge.resolve_conflict_regions(repo, wid, choices)["committed"] is True
    assert (wt / "c.tex").read_text(encoding="utf-8") == "a\nWT1\nb\nc\nd\ne\nM2\n"
