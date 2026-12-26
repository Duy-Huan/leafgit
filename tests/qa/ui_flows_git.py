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
from ui_flows import OTHER_ID, Paths, fast, flow, listed, settings, stub, tab
from ui_kit import NO, STUB, UI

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
        ui.page.wait_for_timeout(2500)  # the page has reloaded after the merge before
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


@flow
def projects_hunt(ui: UI, paths: Paths) -> None:
    """BH244 to BH250."""
    paper = own_paper(ui, paths, "hunt-project")
    hold = """([path, answer]) => {
      const real = window.fetch;
      window.fetch = async (...args) => {
        const url = String(args[0]);
        if (!url.includes(path)) return real(...args);
        if (answer) return new Response(JSON.stringify(answer), {status: 500});
        return new Promise(() => {});
      };
      window.__realFetch = real;
    }"""
    release = "window.fetch = window.__realFetch"

    def danger(name: str, button: str) -> None:
        ui.js("openSettings('paper')")
        ui.true(
            "[...document.getElementById('settingsProject').options]"
            f".some(o => o.value === {json.dumps(name)})"
        )
        ui.page.locator("#settingsProject").select_option(name)
        ui.click(button)

    with ui.case("Danger zone", "a check that fails deletes nothing unseen (BH247)", NO):
        ui.js(hold, ["/delete-check", {"detail": "git is missing"}])
        danger("hunt-project", "#btnDangerDeleteProject")
        ui.toast("git is missing")
        ui.gone("#deleteProjectModal")
        ui.js(release)
        ui.js("closeAuthModal()")
    with ui.case("Danger zone", "what is typed stays in the files that are kept (BH244)"):
        typed(ui, TEXT, "typed before removing\n")
        danger("hunt-project", "#btnDangerRemoveProject")
        ui.js("confirmDeleteProject(); confirmDeleteProject()")
        ui.toast("Removed hunt-project")
        ui.true("shownPaper !== 'hunt-project'")
        assert (paper / TEXT).read_text("utf-8").endswith("typed before removing\n")
        assert not [t for t in ui.toasts() if "not found" in t], ui.toasts()
        ui.js("closeAuthModal()")
    with ui.case("Import Project", "a second press registers the folder once (BH245)"):
        ui.js("openImportProject()")
        listed(ui)
        ui.fill("#importLocalPath", str(paper))
        ui.click("#btnImportLocalBrowse")
        ui.has("#importLocalStatus", "Git repository")
        ui.js("submitImportLocal(); submitImportLocal()")
        ui.gone("#importProjectModal")
        ui.true("shownPaper === 'hunt-project'")
        found = call(ui, "GET", "/api/projects")["projects"]
        assert [p["name"] for p in found if p["local_path"] == str(paper)] == ["hunt-project"]
    with ui.case("Import Project", "an import of another tab leaves this window open (BH248)"):
        ui.js("openImportProject()")
        done = {"id": "other-tab", "status": "done", "percent": 100, "project": {"name": "x"}}
        ui.js("payload => handleImportProgressEvent(payload)", done)
        ui.toast("Imported x")
        ui.shown("#importProjectModal")
        ui.click("#btnCloseImportModal")
    with ui.case("New project", "steps that a reload cut off can be gone on with (BH249)"):
        ui.js("openNewProject()")
        ui.true("!document.getElementById('npMode-github').disabled", 30)
        ui.fill("#npName", "hunt-halfway")
        ui.fill("#npParent", str(paths["papers"]))
        for service in ("github", "overleaf"):
            ui.page.locator(f"#npMode-{service}").select_option("create")
        ui.click("#npConfirm")
        ui.js(hold, ["/remotes/github", None])
        ui.click("#npCreate")
        ui.has('#npRemoteList [data-step="github"]', "working", 60)
        ui.has("#projectPickerName", "hunt-halfway")
        ui.home()
        for service in ("github", "overleaf"):
            step = f'#npRemoteList [data-step="{service}"]'
            ui.has(step, "Not finished")
            ui.click(f'{step} button:has-text("Retry")')
            ui.has(step, "done", 60)
        ui.click('#npRemotePanel button:has-text("Close")')
        ui.home()
        ui.gone("#npRemotePanel")
    with ui.case("New project", "Resolve conflicts opens those of the panel's paper (BH250)"):
        step = {"service": "overleaf", "mode": "create", "value": "", "status": "conflict"}
        ui.js("steps => { npRun = {project: 'hunt-project', steps}; npRenderRemotes(); }", [step])
        ui.click('#npRemoteList button:has-text("Resolve conflicts")')
        ui.has("#projectPickerName", "hunt-project")
        ui.toast("No conflict with Overleaf")
        ui.click('#npRemotePanel button:has-text("Close")')
    with ui.case("Danger zone", "after the last project nothing of it stays (BH246)", NO):
        ui.js("openFile('main.tex')")
        ui.has("#currentFileLabel", "main.tex")
        ui.js(
            """async () => {
              const real = window.fetch;
              window.fetch = (...args) => args[0] === '/api/projects'
                ? Promise.resolve(new Response('{"projects": [], "active_project": null}'))
                : args[0] === '/api/files' ? Promise.resolve(new Response('{}', {status: 404}))
                : real(...args);
              try { await loadProjects(); } finally { window.fetch = real; }
            }"""
        )
        ui.has("#currentFileLabel", "No file selected")
        ui.true("currentFile === null && window.getEditorValue() === ''")
    call(ui, "POST", "/api/projects/matrix/activate")
    ui.home()


@flow
def sync_hunt(ui: UI, paths: Paths) -> None:
    """BH251 to BH256."""
    paper = own_paper(ui, paths, "hunt-sync")
    git(paper, "branch", "nhánh")
    with ui.case("Git & Sync", "a sync without an answer says so (BH251)", NO):
        ui.click("#tabBtnSync")
        ui.page.route("**/api/sync/3way", lambda route: route.abort())
        ui.js("run3WaySync(false)")
        ui.has("#sync3WayOutput", "did not answer")
        ui.page.unroute("**/api/sync/3way")
        ui.page.route("**/api/overleaf/pull", lambda route: route.fulfill(status=404, body="no"))
        ui.js("overleafPull()")
        ui.toast("Overleaf pull failed: HTTP 404")
        ui.page.unroute("**/api/overleaf/pull")
    with ui.case("Header", "text typed while a branch opens stays (BH252)"):
        typed(ui, TEXT, "")
        ui.js(
            """async () => {
              const real = window.fetch;
              window.fetch = async (...args) => {
                const answer = await real(...args);
                if (String(args[0]).endsWith('/branches/switch'))
                  window.setEditorValue('typed meanwhile');
                return answer;
              };
              try { await switchHeaderBranch('nhánh'); } finally { window.fetch = real; }
            }"""
        )
        ui.true(f"currentFile === {json.dumps(TEXT)}")
        ui.true("window.getEditorValue() === 'typed meanwhile'")
        assert git(paper, "branch", "--show-current") == "nhánh"
        ui.js("saveOpenFile()")
        assert (paper / TEXT).read_text("utf-8") == "typed meanwhile"
        git(paper, "checkout", "-q", "--", TEXT)
        ui.js("switchHeaderBranch('main')")
        ui.home()
    with ui.case("Header", "a new branch made from a worktree opens in the page (BH253)"):
        wid, _ = worktree(ui, paper, "side", {"body.tex": "in side\n"})
        ui.js(f"switchActiveWorktree({json.dumps(wid)})")
        ui.js("document.getElementById('headerNewBranchInput').value = 'fresh'")
        ui.js("createBranchFromHeader()")
        ui.true("window.v17ActiveWorktree === 'main'")
        assert git(paper, "branch", "--show-current") == "fresh"
        ui.js("openFile('body.tex')")
        ui.true("window.getEditorValue() === '-- old\\nHi.\\n'")
    with ui.case("Header", "a file opened while the workspace reloads stays open (BH282)"):
        ui.js("openFile('body.tex')")
        ui.true("currentFile === 'body.tex'")
        ui.js(  # the list of files of the reload answers late
            """() => { const real = window.fetch; let first = true;
              window.fetch = async (...args) => {
                const answer = await real(...args);
                if (first && args[0] === '/api/files') {
                  first = false; await new Promise(r => setTimeout(r, 1500)); }
                return answer; };
              window.fastFetch = real; }"""
        )
        ui.js("() => { showWorkspaceFiles('main'); }")
        ui.page.wait_for_timeout(300)
        ui.js(f"openFile({json.dumps(TEXT)})")
        ui.page.wait_for_timeout(2500)
        fast(ui)
        ui.true(f"currentFile === {json.dumps(TEXT)}")
        ui.js("openFile('body.tex')")
    with ui.case("Header", "another branch can be made while the page still reloads (BH270)"):
        ui.js(  # the status asked for first answers late, the later ones never
            """() => { const real = window.fetch; let first = true, go;
              const held = new Promise(r => { go = r; }); window.releaseStatus = () => go();
              window.fetch = async (...args) => {
                if (!String(args[0]).includes('/api/git/status')) return real(...args);
                if (!first) return new Promise(() => {});
                first = false; const answer = await real(...args); await held; return answer; };
              window.lateStatus = loadGitStatus(); }"""
        )
        ui.page.wait_for_timeout(700)  # that answer names the branch that is about to be left
        for name in ("slow-one", "slow-two"):
            ui.js(f"document.getElementById('headerNewBranchInput').value = '{name}'")
            ui.js("void createBranchFromHeader()")
            ui.has("#branchBadge", name)
        assert git(paper, "branch", "--show-current") == "slow-two"
        ui.js("() => { window.releaseStatus(); return window.lateStatus; }")
        assert "slow-two" in ui.page.inner_text("#branchBadge")
        git(paper, "checkout", "-q", "fresh")
        ui.home()
    with ui.case("Project links", "a late answer is not shown for another paper (BH254)"):
        ui.js(
            """async () => {
              const real = window.fetch;
              let late;
              const slow = 'links/overleaf?project=hunt-sync';
              window.fetch = (...args) => String(args[0]).includes(slow)
                ? new Promise(done => { late = () => done(real(...args)); }) : real(...args);
              try {
                await loadProjectLinks('hunt-sync');
                await loadProjectLinks('matrix');
                late();
              } finally { window.fetch = real; }
            }"""
        )
        ui.page.wait_for_timeout(800)
        ui.true("document.getElementById('linksProject').textContent === 'matrix'")
    remote = paths["base"] / "overleaf" / OTHER_ID
    there = {path.name: path.read_bytes() for path in remote.iterdir() if path.is_file()}
    clash = make_paper(paths["papers"] / "hunt-clash", {"main.tex": "one\n", "b.tex": "two\n"})
    for name in ("main.tex", "b.tex"):
        (remote / name).write_bytes((clash / name).read_bytes())
    linked = {"name": "hunt-clash", "local_path": str(clash), "overleaf_id": OTHER_ID}
    call(ui, "POST", "/api/projects", linked)
    call(ui, "POST", "/api/projects/hunt-clash/activate")
    call(ui, "POST", "/api/sync/3way", {"push_github": False})
    (clash / "main.tex").write_text("mine\n", "utf-8")
    (remote / "main.tex").write_text("theirs\n", "utf-8")
    (clash / "b.tex").unlink()
    (remote / "b.tex").write_text("two, edited\n", "utf-8")
    ui.home()
    ui.click("#tabBtnSync")
    ui.js("run3WaySync(false)")
    ui.js("openConflicts()")
    ui.shown("#cfMain article")
    with ui.case("Conflicts", "the note of a deleted file never becomes its text (BH255)"):
        ui.has("#cfMain h3", "b.tex")
        ui.click('#cfMain [data-take="local"]')
        box = ui.page.locator("#cfMain textarea")
        assert box.get_attribute("placeholder") == "(the file will be deleted)"
        box.press_sequentially("mine again")
        ui.true("Object.values(cfChoices)[0].text === 'mine again'")
    with ui.case("Conflicts", "choices and written text outlive a reload (BH256)"):
        ui.home()
        ui.js("openConflicts()")
        ui.has("#cfProgress", "1/2 resolved")
        ui.true("document.querySelector('#cfMain textarea').value === 'mine again'")
        ui.click('[onclick="cfSelectFile(1)"]')
        ui.click('#cfMain [data-take="local-remote"]')
        ui.click("#cfReview")
        ui.click("#cfApply")
        ui.toast("Conflicts resolved", 60)
        assert (clash / "b.tex").read_text("utf-8") == "mine again\n"
        assert (clash / "main.tex").read_text("utf-8") == "mine\ntheirs\n"
        ui.until(lambda: (remote / "b.tex").read_text("utf-8") == "mine again\n", "sent")
        ui.true("sessionStorage.getItem('leafgit-conflicts:hunt-clash') === null")
    for path in remote.iterdir():
        if path.is_file() and path.name not in there:
            path.unlink()
    for name, data in there.items():
        (remote / name).write_bytes(data)
    call(ui, "POST", "/api/projects/matrix/activate")
    ui.home()


@flow
def versions_hunt(ui: UI, paths: Paths) -> None:
    """BH257 and BH258."""
    paper = own_paper(ui, paths, "hunt-versions")
    with ui.case("Versions", "a tag from another computer runs no code here (BH257)", NO):
        git(paper, "tag", "a');window.ranFromTag=1;('b")
        ui.click("#tabBtnSync")
        ui.js("loadVersions()")
        ui.has("#versionList", "ranFromTag")
        ui.click('#versionList button:has-text("Go back")')
        ui.toast("A version name has letters")
        assert ui.js("window.ranFromTag") is None
    with ui.case("Submissions", "the round that the author typed is locked (BH258)"):
        ui.click("#btnHeaderSubmission")
        ui.shown("#headerSubmissionPopover")
        ui.fill("#subRoundInput", "3")
        ui.fill("#subVenueInput", "Hội nghị")
        ui.js("loadSubmissionState()")
        ui.true("document.getElementById('subRoundInput').value === '3'")
        ui.page.locator("#subAutoCommitChk").check()
        ui.click("#btnSubmitLock")
        ui.toast("Locked submit-r3")
        ui.true("document.getElementById('subRoundInput').value === '4'")
        ui.fill("#subRoundInput", "")  # the next one, not round 1
        ui.click("#btnSubmitLock")
        ui.toast("Locked submit-r4")
    call(ui, "POST", "/api/projects/matrix/activate")
    ui.home()


@flow
def worktrees_hunt(ui: UI, paths: Paths) -> None:
    """BH260 and BH262."""
    paper = own_paper(ui, paths, "hunt-worktrees")
    with ui.case("Worktrees tab", "a second press on Create reports no error (BH262)"):
        ui.click("#tabBtnWorktrees")
        ui.fill("#wtTabNewInput", "Bản nháp")
        ui.js("createWorktreeFromTab(); createWorktreeFromTab()")
        ui.toast("Created worktree Bản nháp")
        assert not [t for t in ui.toasts() if "already exists" in t], ui.toasts()
    with ui.case("Worktrees tab", "one whose folder is gone is left for main (BH260)"):
        found = call(ui, "GET", "/api/worktrees")["worktrees"][0]
        ui.true(f"ideWorkspace === {json.dumps(found['worktree_id'])}")
        shutil.rmtree(paper / found["rel_path"])
        ui.home()
        ui.true("ideWorkspace === 'main' && window.v17ActiveWorktree === 'main'")
        ui.js(f"switchActiveWorktree({json.dumps(found['worktree_id'])})")
        ui.toast("is gone from the disk")
        ui.true("window.v17ActiveWorktree === 'main'")
    call(ui, "POST", "/api/projects/matrix/activate")
    ui.home()


@flow
def accounts_hunt(ui: UI, paths: Paths) -> None:
    """BH263 and BH264."""
    settings(ui, "accounts")
    with ui.case("Accounts", "a refused cookie says why (BH263)", NO):
        ui.fill("#authOlCookieInput", "wrong")
        ui.click("#btnSaveOverleafAuth")
        ui.toast("Overleaf rejected this cookie", 30)
        ui.fill("#authOlCookieInput", "")
    with ui.case("Accounts", "the test names the GitHub user (BH263)"):
        ui.click("#btnTestAuth")
        ui.has("#authTestResult", "GitHub: ✓ (matrix)", 60)
    with ui.case("Accounts", "a reload keeps the code of a running sign-in (BH264)", STUB):
        address = "**/api/auth/browser-login/github"
        answer = {"provider": "github", "state": "waiting", "message": "", "user_code": "AB12-CD34"}
        stub(ui, address, answer)
        ui.home()
        settings(ui, "accounts")
        ui.has("#loginStatusGithub", "AB12-CD34")
        ui.until(lambda: ui.page.locator("#btnLoginGithub").is_disabled(), "disabled")
        ui.page.unroute(address)
        ui.home()
    with ui.case("Remote", "a second press on Add and Remove reports no error (BH268)"):
        settings(ui, "remote")
        for field, value in (("Name", "twice"), ("Address", "100.64.0.9"), ("User", "me")):
            ui.fill(f"#host{field}", value)
        ui.js(
            """() => { const form = document.getElementById('hostName').form;
            form.requestSubmit(); form.requestSubmit(); }"""
        )
        ui.has("#remoteList", "me@100.64.0.9")
        ui.js("removeHost('twice'); removeHost('twice')")
        ui.has("#remoteList", "No servers yet")
        ui.page.wait_for_timeout(700)
        said = " ".join(ui.toasts())
        assert "already exists" not in said and "No server named" not in said, said
