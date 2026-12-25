"""Flows of the Git side found by round 5 of the bug hunt (BH160 to BH179).

`ui_cases.py` imports this file: its flows run after those of `ui_flows.py`, on a paper of
their own.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from sandbox import git, make_paper
from ui_flows import Paths, flow, tab
from ui_kit import NO, UI

BODY = "".join(f"line {i}\n" for i in range(60))
TEXT = "đoạn 1.tex"
CONFLICT = f'[data-conflict-file="{TEXT}"]'


def call(ui: UI, method: str, path: str, body: Any = None) -> Any:
    answer = ui.page.request.fetch(ui.url + path, method=method, data=body, timeout=60000)
    assert answer.ok, (method, path, answer.status, answer.text())
    return answer.json()


def own_paper(ui: UI, paths: Paths, name: str) -> Path:
    """A new paper with one long file, open in the page."""
    tex = "\\documentclass{article}\\begin{document}\\input{body}\\end{document}\n"
    files = {"main.tex": tex, "body.tex": "-- old\nHi.\n", TEXT: BODY}
    paper = make_paper(paths["papers"] / name, files)
    call(ui, "POST", "/api/projects", {"name": name, "local_path": str(paper)})
    call(ui, "POST", f"/api/projects/{name}/activate")
    ui.home()
    ui.has("#projectPickerName", name)
    return paper


def worktree(ui: UI, paper: Path, name: str, files: dict[str, str]) -> tuple[str, Path]:
    made = call(ui, "POST", "/api/worktrees", {"name": name, "activate": False})["worktree"]
    folder = paper / made["rel_path"]
    for rel, text in files.items():
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_text(text, "utf-8")
    git(folder, "add", "-A")
    git(folder, "commit", "-qm", name)
    return made["worktree_id"], folder


def five(text: str) -> str:
    return BODY.replace("line 5\n", f"{text}\n")


def center(ui: UI, wid: str) -> None:
    ui.js(f"openMergeCenterForWorktree({json.dumps(wid)})")
    ui.shown("#mergeCenterModal")
    ui.true(f"window.mergePick?.preview?.worktree_id === {json.dumps(wid)}")


@flow
def merge_center_hunt(ui: UI, paths: Paths) -> None:
    """BH160 to BH167."""
    paper = own_paper(ui, paths, "hunt-merge")
    a, in_a = worktree(ui, paper, "aa", {TEXT: five("A five")})
    b, in_b = worktree(ui, paper, "bb", {TEXT: five("B five")})
    (paper / TEXT).write_text(five("main five"), "utf-8")
    git(paper, "commit", "-qam", "main five")
    ui.home()
    with ui.case("Merge Center", "a choice for one conflict settles no later one (BH160)"):
        center(ui, a)
        ui.click("#btnSyncFromMain")
        ui.shown(CONFLICT)
        ui.click(f'{CONFLICT} [data-side-take="theirs"]')
        ui.has("#mergeConflictCount", "all settled")
        ui.click("#btnAbortSyncMerge")
        ui.gone("#mergeConflictBox")
        ui.gone("#btnAiResolveConflicts")
        center(ui, b)
        ui.click("#btnSyncFromMain")
        ui.has("#mergeConflictCount", "1 left to settle")
        assert ui.js("document.getElementById('btnApplyConflictChoices').disabled")
    with ui.case(
        "Merge Center", "text typed beside a conflict stays; the editor follows (BH163, BH165)"
    ):
        ui.js(f"openFile({json.dumps(TEXT)})")
        ui.true("getEditorValue().includes('<<<<<<<')")
        text = (in_b / TEXT).read_text("utf-8")
        (in_b / TEXT).write_text(text.replace("line 40\n", "line 40 typed\n"), "utf-8")
        ui.click(f'{CONFLICT} [data-region-take="both"]')
        ui.click("#btnApplyConflictChoices")
        ui.gone("#mergeConflictBox")
        settled = (in_b / TEXT).read_text("utf-8")
        assert "B five\nmain five\n" in settled and "line 40 typed\n" in settled
        assert "<<<" not in settled
        ui.true("getEditorValue().includes('line 40 typed') && !getEditorValue().includes('<<<<')")
        ui.js("closeMergeCenter()")
    with ui.case("Merge Center", "a refused switch opens no other worktree instead (BH162)", NO):
        ui.page.route(
            "**/api/worktrees/*/activate",
            lambda route: route.fulfill(status=404, json={"detail": "busy"}),
        )
        ui.js(f"openMergeCenterForWorktree({json.dumps(a)})")
        ui.toast("Could not switch worktree")
        ui.page.wait_for_timeout(300)
        assert not ui.page.locator("#mergeCenterModal").is_visible()
        ui.page.unroute_all()
    tab(ui, "Worktrees")
    with ui.case("Worktrees tab", "a reload keeps Settle and Abort of a half done update (BH164)"):
        ui.js(f"selectWorktreeInTab({json.dumps(a)})")
        ui.has("#wtTabTitle", "aa")
        ui.click("#btnWtTabSync")
        ui.shown("#btnWtTabAbortMerge")
        ui.home()
        tab(ui, "Worktrees")
        ui.js(f"selectWorktreeInTab({json.dumps(b)})")
        ui.has("#wtTabTitle", "bb")
        ui.gone("#btnWtTabAbortMerge")
        ui.js(f"selectWorktreeInTab({json.dumps(a)})")
        ui.shown("#btnWtTabAbortMerge")
        ui.shown("#btnWtTabPickConflicts")
    with ui.case("Worktrees tab", "a proposal is not applied to another worktree (BH161)"):
        proposal = {"path": TEXT, "content": "FROM A\n", "diff": "+FROM A"}
        ui.page.route(
            "**/resolve-conflicts", lambda route: route.fulfill(json={"proposals": [proposal]})
        )
        ui.click("#btnWtTabAiResolve")
        ui.has("#wtTabConflictPreview", "FROM A")
        before = (in_b / TEXT).read_text("utf-8")
        ui.js(f"selectWorktreeInTab({json.dumps(b)})")
        ui.has("#wtTabTitle", "bb")
        ui.gone("#wtTabConflictBox")
        ui.js("wtTabApplyResolutions()")
        ui.toast("Applied 0")
        assert (in_b / TEXT).read_text("utf-8") == before
        ui.page.unroute_all()
        ui.js(f"selectWorktreeInTab({json.dumps(a)})")
        ui.click("#btnWtTabAbortMerge")
        ui.gone("#btnWtTabAbortMerge")
        assert (in_a / TEXT).read_text("utf-8") == five("A five")
    with ui.case("Worktrees tab", "deleted lines that begin with two dashes show (BH166)"):
        (in_a / "body.tex").write_text("++ new\nHi.\n", "utf-8")
        git(in_a, "commit", "-qam", "dashes")
        ui.has("#wtTabDiffViewer", "-- old")
        ui.has("#wtTabDiffViewer", "++ new")
    with ui.case(
        "Worktrees tab", "a worktree without its folder shows no other's changes (BH167)", NO
    ):
        ui.js(f"selectWorktreeInTab({json.dumps(b)})")
        ui.has("#wtTabDiffViewer", "line 40 typed")
        shutil.rmtree(in_a)
        ui.js(f"selectWorktreeInTab({json.dumps(a)})")
        ui.has("#wtTabDiffViewer", "missing on disk")
        ui.has("#wtTabTitle", "aa")
        ui.gone("#btnWtTabMerge")
