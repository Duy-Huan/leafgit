"""Random merges, checked against Git itself and against "no word is ever lost" (fixed seeds)."""

from __future__ import annotations

import random
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

from leafgit import conflicts
from leafgit import worktree_merge as wm
from leafgit.git_ops import GitManager
from leafgit.worktree_manager import WorktreeError, create_worktree, worktree_diff_stats

LINES = [b"a", b"b", b"c", b"", b"=======", b"<<<<<<< x", b"\xc3\xa9", b"lone\rcr", b"\\end{x}"]


def some_file(rng: random.Random) -> bytes:
    end = rng.choice([b"\n", b"\n", b"\r\n"])
    data = b"".join(line + end for line in rng.choices(LINES, k=rng.randrange(9)))
    return data if rng.random() < 0.7 else data.removesuffix(end)


def changed(rng: random.Random, data: bytes) -> bytes:
    lines = data.splitlines(keepends=True)
    for _ in range(rng.randrange(3)):
        at = rng.randrange(len(lines) + 1)
        lines[at : at + rng.randrange(3)] = [rng.choice([b"X\n", b"Y\n", b"Z"])] * rng.randrange(3)
    return b"".join(lines)


def git_merge(folder: Path, how: str, ours: bytes, base: bytes, theirs: bytes) -> bytes:
    for name, data in (("o", ours), ("b", base), ("t", theirs)):
        (folder / name).write_bytes(data)
    args = ["git", "merge-file", "-p", *([how] if how else []), "o", "b", "t"]
    return subprocess.run(args, cwd=folder, capture_output=True, check=False).stdout


def same(left: bytes | None, right: bytes) -> bool:
    return (left or b"") == right


@pytest.mark.parametrize("seed", range(3))
def test_picking_one_side_everywhere_is_what_git_does(tmp_path: Path, seed: int) -> None:
    rng = random.Random(seed)
    for _ in range(120):
        base = some_file(rng)
        ours, theirs = changed(rng, base), changed(rng, base)
        segs = wm.conflict_segments(ours, base, theirs)
        parts = conflicts._split_hunks("x", base, ours, theirs)
        count = sum("ours" in s for s in segs)
        assert count == sum(isinstance(p, conflicts.Unit) for p in parts)
        file = conflicts.FileConflict("x", "edit", False, base, ours, theirs, "", "", parts)
        for how, take, name in (("--ours", "ours", "local"), ("--theirs", "theirs", "remote")):
            want = git_merge(tmp_path, how, ours, base, theirs)
            got = wm.resolve_segments(segs, [{"take": take}] * count, "x")
            # a settled conflict at the very end always ends with a line break
            assert got.rstrip(b"\r\n") == want.rstrip(b"\r\n"), (take, base, ours, theirs)
            if count:
                picks = {u.id: conflicts.Choice(take=name) for u in file.units}  # type: ignore[arg-type]
                assert same(conflicts.build(file, picks), want), (name, base, ours, theirs)
        every = {i for i, _ in enumerate(wm._hunk_groups(wm._lines(base), wm._lines(theirs)))}
        assert wm._apply_hunks(wm._lines(base), wm._lines(theirs), every) == theirs
        assert wm._apply_hunks(wm._lines(base), wm._lines(theirs), set()) == base


TOKEN = re.compile(rb"T\d+")
FILES = ["main.tex", "sections/kết quả.tex", "sections/a b.tex", "it's 100%.tex", "refs[1].bib"]


def tokens(data: bytes) -> set[bytes]:
    return set(TOKEN.findall(data))


def held(root: Path) -> dict[str, set[bytes]]:
    return {n: tokens((root / n).read_bytes()) for n in FILES if (root / n).is_file()}


def both(found: list[dict[str, Any]]) -> dict[str, list[dict[str, str]]]:
    return {c["path"]: [{"take": "both"}] * len(c["regions"]) for c in found}


def settle(res: dict[str, Any], again: Any) -> dict[str, Any]:
    """Answer every conflict with main's uncommitted work with "both", as the page would."""
    if res["merged"]:
        return res
    picks = {
        c["path"]: {
            "fingerprint": c["fingerprint"],
            "regions": [{"take": "both"}] * len(c["regions"]),
        }
        for c in res["local_conflicts"]
    }
    done: dict[str, Any] = again(picks)
    assert done["merged"], done
    return done


@pytest.mark.parametrize("seed", range(5))
def test_no_line_is_lost_between_main_and_a_worktree(sample_git_repo: Path, seed: int) -> None:
    """Lines are only added, each with its own token, and every conflict is answered "both":
    whatever the order of edits, commits, updates and merges, every token must stay."""
    rng = random.Random(seed)
    main = sample_git_repo
    for name in FILES[1:]:
        (main / name).parent.mkdir(exist_ok=True)
        (main / name).write_text("".join(f"line {i}\n" for i in range(8)), encoding="utf-8")
    GitManager(main).commit("start")
    rec = create_worktree(main, name="draft")
    wid, folder = rec.worktree_id, main / rec.rel_path
    sides = {main: {n: set[bytes]() for n in FILES}, folder: {n: set[bytes]() for n in FILES}}
    for step in range(45):
        action = rng.choice(
            ["edit", "edit", "edit", "edit", "commit", "commit", "update", "merge", "some"]
        )
        side = rng.choice([main, folder])
        note = f"{seed}/{step} {action} {side.name}"
        if action == "edit":
            name = rng.choice(FILES)
            lines = (side / name).read_bytes().splitlines(keepends=True)
            lines.insert(rng.randrange(len(lines) + 1), f"T{step}\n".encode())
            (side / name).write_bytes(b"".join(lines))
            sides[side][name].add(f"T{step}".encode())
        elif action == "commit":
            GitManager(side).commit(note)
        elif action == "update":
            GitManager(folder).commit(note)
            res = wm.sync_from_main(main, wid)
            if res["conflicts"]:
                assert {c["path"] for c in res["conflicts"]} <= set(FILES), note
                done = wm.resolve_conflict_regions(main, wid, both(res["conflicts"]))
                assert done["committed"], note
            committed = {
                n: tokens(
                    subprocess.run(
                        ["git", "show", f"HEAD:{n}"], cwd=main, capture_output=True, check=True
                    ).stdout
                )
                for n in FILES
            }
            for name in FILES:
                sides[folder][name] |= committed[name]
        elif action == "merge":
            GitManager(folder).commit(note)
            try:
                res = settle(
                    wm.merge_to_main(main, wid),
                    lambda picks: wm.merge_to_main(main, wid, local_resolutions=picks),
                )
            except WorktreeError as exc:
                assert "Merge conflict" in str(exc), note
                continue
            for name in FILES:
                sides[main][name] |= sides[folder][name]
            assert wm.merge_state(main, rec.rel_path, rec.branch) != "left", note
            assert all(f["in_main"] for f in wm.worktree_diff(main, wid)["files"]), note
        else:
            GitManager(folder).commit(note)
            view = wm.merge_preview(main, wid)
            pick = {
                f["path"]: "all" if f["whole_file"] or rng.random() < 0.5 else [0]
                for f in view["files"]
                if rng.random() < 0.6 and not f["conflict"]
            }
            try:
                settle(
                    wm.merge_selected(main, wid, pick),
                    lambda picks, p=pick: wm.merge_selected(main, wid, p, local_resolutions=picks),
                )
            except WorktreeError as exc:
                assert re.search("Pick at least|already in|conflict", str(exc)), (note, str(exc))
                continue
            for name in (n for n, how in pick.items() if how == "all"):
                sides[main][name] |= sides[folder][name]
        for root, want in sides.items():
            now = held(root)
            for name in FILES:
                assert want[name] <= now[name], (note, name, want[name] - now[name])
        assert set(worktree_diff_stats(folder)["dirty_files"]) <= set(FILES), note
