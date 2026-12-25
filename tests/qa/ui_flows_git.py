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


@flow
def merge_again_hunt(ui: UI, paths: Paths) -> None:
    """BH168: a file that changes while the author settles the others is asked on its own."""
    paper = own_paper(ui, paths, "hunt-again")
    new = {TEXT: five("W five"), "body.tex": "-- worktree\nHi.\n", "chương/mới.tex": "new\n"}
    a, in_a = worktree(ui, paper, "aa", new)
    ui.home()
    with ui.case(
        "Merge Center", "the button works again when the server did not answer (BH168)", NO
    ):
        center(ui, a)
        ui.page.route("**/merge-selected", lambda route: route.abort())
        ui.click("#btnMergeSelected")
        ui.toast("did not answer")
        ui.true("!document.getElementById('btnMergeSelected').disabled")
        ui.page.unroute_all()
    with ui.case(
        "Merge Center", "settled files keep their answer when another one changes (BH168)"
    ):
        (paper / TEXT).write_text(five("My five"), "utf-8")
        (paper / "body.tex").write_text("-- mine\nHi.\n", "utf-8")
        ui.click("#btnMergeIntoMain")
        ui.click(f'[data-local-file="{TEXT}"] [data-side-take="ours"]')
        ui.click('[data-local-file="body.tex"] [data-side-take="ours"]')
        (paper / "body.tex").write_text("-- mine again\nHi.\n", "utf-8")
        ui.click("#btnLocalMergeApply")
        ui.gone(f'[data-local-file="{TEXT}"]')
        ui.click('[data-local-file="body.tex"] [data-side-take="ours"]')
        ui.click("#btnLocalMergeApply")
        ui.toast("Merged into main")
        ui.gone("#localMergeModal")
        assert (paper / "body.tex").read_text("utf-8") == "-- mine again\nHi.\n"
        assert (paper / TEXT).read_text("utf-8") == five("My five")
        assert (paper / "chương" / "mới.tex").is_file()
    with ui.case("Merge Center", "a second press does not merge again (BH168)"):
        (in_a / "body.tex").write_text("-- newer\nHi.\n", "utf-8")
        git(in_a, "commit", "-qam", "newer")
        git(paper, "checkout", "-q", "--", ".")
        center(ui, a)
        ui.js("[1, 2].forEach(() => document.getElementById('btnMergeIntoMain').click())")
        ui.toast("Merged into main")
        ui.page.wait_for_timeout(700)
        assert not any("Nothing new" in said for said in ui.toasts()), ui.toasts()
    with ui.case("Merge Center", "nothing is said to be left after the rest is merged too (BH168)"):
        (in_a / TEXT).write_text(five("W five").replace("line 40\n", "W 40\n"), "utf-8")
        git(in_a, "commit", "-qam", "two parts")
        git(paper, "checkout", "-q", "--", ".")
        center(ui, a)
        ui.true("window.mergePick.preview.files.length === 2")
        ui.js("mergePickSetAll(false)")
        ui.click('[data-merge-file="body.tex"] input')
        ui.click("#btnMergeSelected")
        ui.toast("2 part(s) left in the worktree")
        ui.true("window.mergePick.preview.files.length === 1")
        ui.js("mergePickSetAll(true)")
        ui.click("#btnMergeSelected")
        ui.true("window.mergePick.preview.files.length === 0")
        last = ui.toasts()[-1]
        assert "Merged into main" in last and "left in the worktree" not in last, last
        assert (paper / TEXT).read_bytes() == (in_a / TEXT).read_bytes()


def typed(ui: UI, path: str, text: str) -> None:
    """Text in the editor that nobody has saved."""
    ui.js("switchTab('ide')")
    ui.js(f"openFile({json.dumps(path)})")
    ui.true(f"currentFile === {json.dumps(path)}")
    ui.js(
        """text => { const v = window.cmView;
        v.dispatch({changes: {from: v.state.doc.length, insert: text}}); }""",
        text,
    )


@flow
def git_page_hunt(ui: UI, paths: Paths) -> None:
    """BH170 to BH177: the Git tab, versions and the submission lock."""
    paper = own_paper(ui, paths, "hunt-git")
    with ui.case("Git", "typed text is a change to commit as the tab opens (BH172)"):
        typed(ui, "main.tex", "% typed, not saved\n")
        ui.js("switchTab('sync')")
        ui.shown('.git-file[value="main.tex"]')
    with ui.case("Git", "an unticked file stays unticked through a refresh (BH170)"):
        (paper / "private.txt").write_text("not for GitHub\n", "utf-8")
        ui.js("loadGitStatus()")
        ui.page.locator('.git-file[value="private.txt"]').uncheck()
        ui.fill("#commitMessage", "only the paper")
        for _ in range(2):
            mark = len(ui.responses)
            ui.js("loadGitStatus()")
            ui.until(
                lambda n=mark: any(p == "/api/git/tree" for _m, p, _s in ui.responses[n:]),
                "a refresh",
            )
        assert not ui.page.locator('.git-file[value="private.txt"]').is_checked()
        ui.js("gitCommit(false); gitCommit(false)")
        ui.toast("Committed")
        ui.page.wait_for_timeout(700)
        assert not any("nothing to commit" in said.lower() for said in ui.toasts()), ui.toasts()
        assert git(paper, "show", "--format=", "--name-only", "HEAD") == "main.tex"
        ui.true("document.querySelector('.git-file[value=\"private.txt\"]').checked")
    with ui.case("Versions", "going back shows the version's text in the editor (BH174)"):
        git(paper, "tag", "-a", "before", "-m", "before")
        (paper / "later.tex").write_text("later\n", "utf-8")
        (paper / "main.tex").write_text("% all new\n", "utf-8")
        git(paper, "add", "main.tex", "later.tex")
        git(paper, "commit", "-qm", "later")
        ui.home()
        ui.true("getEditorValue().includes('all new')")
        ui.js("switchTab('sync')")
        ui.js("restoreVersion('before')")
        ui.toast("The files are as in before")
        ui.true("getEditorValue().includes('typed, not saved')")
        ui.true("!treeData.files.some(f => f.path === 'later.tex')")
    with ui.case(
        "Submission",
        "the lock holds what is typed, and says that the push failed (BH172, BH175)",
        NO,
    ):
        git(paper, "remote", "add", "origin", "/nonexistent/paper.git")
        typed(ui, "body.tex", "typed before the lock\n")
        ui.click("#btnHeaderSubmission")
        ui.page.locator("#subAutoCommitChk").set_checked(True)
        ui.js("submitPaperLock(); submitPaperLock()")
        ui.toast("but the push failed")
        assert not any("already exists" in said for said in ui.toasts()), ui.toasts()
        tag = git(paper, "tag", "-l", "submit-*")
        assert "typed before the lock" in git(paper, "show", f"{tag}:body.tex")
    with ui.case("Branches", "only uncommitted changes offer the stash (BH177)", NO):
        ui.dialogs.clear()
        ui.js("switchHeaderBranch('nowhere')")
        ui.toast("Unknown branch: nowhere")
        assert not ui.dialogs, ui.dialogs
