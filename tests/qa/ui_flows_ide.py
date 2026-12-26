"""Flows of the Web IDE found by the fifth round of the bug hunt (BH58, BH59, BH125-BH139).

Importing this module adds them to `ui_flows.FLOWS`; `ui_cases.py` does.
"""

from __future__ import annotations

import functools
import re
import shutil
from collections.abc import Callable
from pathlib import Path

import fake_code_server
from sandbox import BIB, MAIN_TEX, git
from ui_flows import fast, flow, second_tab, select_text, slow
from ui_kit import NO, UI

Paths = dict[str, Path]

LABEL = "document.getElementById('compileStatusLabel').textContent"


def fresh_paper(run: Callable[[UI, Paths], None]) -> Callable[[UI, Paths], None]:
    """The flow starts from the paper as it was made, whatever earlier flows left in it."""

    def put(paper: Path, files: dict[str, str]) -> None:
        for name, text in files.items():
            (paper / name).write_text(text, "utf-8")
        git(paper, "add", *files)
        git(paper, "commit", "-qm", "paper for a flow", "--allow-empty")

    @functools.wraps(run)
    def inner(ui: UI, paths: Paths) -> None:
        paper = paths["paper"]
        left = {name: (paper / name).read_text("utf-8") for name in ("main.tex", "refs.bib")}
        put(paper, {"main.tex": MAIN_TEX, "refs.bib": BIB})
        try:
            run(ui, paths)
        finally:
            put(paper, left)
            ui.home()

    return inner


def type_at(ui: UI, at: int, text: str) -> None:
    """Text put in as the author's typing does."""
    ui.js(
        """([at, t]) => window.cmView.dispatch(
          {changes: {from: at, insert: t}, userEvent: 'input.type'})""",
        [at, text],
    )


def slow_answer(ui: UI, method: str, ms: int) -> None:
    """The server does it at once, and says so late, until `fast`."""
    ui.js(
        """([re, ms]) => {
          const now = window.fetch;
          window.fastFetch = window.fastFetch || now;
          window.fetch = async (url, how) => {
            const answer = await now(url, how);
            const ours = new RegExp(re).test((how && how.method) || 'GET');
            if (ours) await new Promise(r => setTimeout(r, ms));
            return answer;
          };
        }""",
        [method, ms],
    )


@flow
def compile_and_problems(ui: UI, paths: Paths) -> None:
    ui.home()
    with ui.case("Editor", "a compile of the paper that was left says nothing in the next one"):
        ui.until(lambda: ui.js("currentFile") == "main.tex", "the paper is open")

        def late(route) -> None:  # type: ignore[no-untyped-def]
            answer = route.fetch()
            ui.page.wait_for_timeout(1500)
            route.fulfill(response=answer)

        ui.page.route(re.compile(r"/api/compile$"), late)
        ui.js("() => { saveAndCompile(); }")
        ui.js("() => { switchProject('other'); }")
        ui.until(lambda: ui.js("shownPaper") == "other", "the other paper", 30)
        ui.until(lambda: ui.js("window.compileInFlight") == 0, "the compile ended", 90)
        ui.page.wait_for_timeout(300)
        assert ui.js(LABEL) == "Ready", ui.js(LABEL)
        assert "Compiled" not in ui.page.inner_text("#diagnosticsPanel")
        ui.page.unroute_all()
        ui.js("switchProject('matrix')")
        ui.until(lambda: ui.js("shownPaper") == "matrix", "the paper is back", 30)
        ui.until(lambda: ui.js("currentFile") == "main.tex", "its file is open")
    with ui.case("Editor", "problems, outline and words of the paper that was left come too late"):
        ui.js("saveAndCompile()")
        ui.until(lambda: ui.js("lwProblemsReport !== null"), "the problems are listed", 60)
        slow(ui, "latex/(problems|outline|wordcount|completions)", 100)
        slow_answer(ui, "GET", 1500)
        ui.js("() => { lwLoadProblems(); lwLoadOutline(); lwRefreshWords(); lwLoadRefs(); }")
        ui.page.wait_for_timeout(300)
        fast(ui)
        ui.js("switchProject('other')")
        ui.js("() => { lwOutlineItems = []; }")
        ui.page.wait_for_timeout(1700)
        assert ui.js("lwProblemsReport") is None
        assert "vaswani" not in ui.page.inner_text("#diagnosticsPanel")
        ui.js("switchProject('matrix')")
        ui.until(lambda: ui.js("shownPaper") == "matrix", "the paper is back", 30)
        ui.until(lambda: ui.js("currentFile") == "main.tex", "its file is open")
    with ui.case("Editor", "Fix changes the line of the problem after lines were added above it"):
        before = ui.js("window.getEditorValue()")
        ui.js("switchTab('ide')")
        text = "\\begin{document}\n\\begin{itemize}\n\\item a\n\\end{enumerate}\n\\end{document}\n"
        ui.js("t => window.setEditorValue(t)", text)
        ui.has("#diagnosticsPanel", "has no matching")
        type_at(ui, 0, "% one\n% two\n")
        ui.page.locator("#diagnosticsPanel .lw-fix-btn", has_text="Fix").first.click()
        fixed = "% one\n% two\n" + text.replace("enumerate", "itemize")
        ui.until(lambda: ui.js("window.getEditorValue()") == fixed, "the right line is fixed")
        ui.js("t => window.setEditorValue(t)", before)


@flow
@fresh_paper
def live_diff(ui: UI, paths: Paths) -> None:
    """BH126, BH127: Revert keeps what is being typed, and never writes into another file."""
    paper = paths["paper"]
    main, bib = paper / "main.tex", paper / "refs.bib"
    before, refs = main.read_text("utf-8"), bib.read_text("utf-8")
    ui.home()
    ui.js("switchTab('ide')")
    changed = before.replace("We study it here.", "We study it now.")
    revert = ui.page.locator("[data-revert-hunk]").last

    def change() -> None:
        main.write_text(changed, "utf-8")
        ui.js("openFile('main.tex')")
        ui.js("toggleLiveDiff(true)")
        ui.has("#ideLiveDiffList", "now.")

    with ui.case("Live diff", "Revert keeps text that is not saved yet"):
        change()
        type_at(ui, 0, "% typed\n")
        revert.click()
        ui.toast("Reverted selected minor hunk")
        assert main.read_text("utf-8") == "% typed\n" + before
        assert ui.js("window.getEditorValue()") == "% typed\n" + before
        assert ui.js("window.getEditorValue() === window.ideBaseline")
    with ui.case("Live diff", "a file opened while a hunk is reverted keeps its own text"):
        main.write_text(before, "utf-8")
        ui.js("openFile('main.tex')")
        change()
        slow(ui, "revert-hunk", 900, "POST")
        revert.click()
        ui.js("openFile('refs.bib')")
        ui.page.wait_for_timeout(1500)
        fast(ui)
        assert ui.js("window.getEditorValue()") == refs
        assert ui.js("saveOpenFile()") and bib.read_text("utf-8") == refs
        assert main.read_text("utf-8") == before
    with ui.case("Live diff", "a late answer about another file is not shown"):
        main.write_text(changed, "utf-8")
        ui.js("openFile('main.tex')")
        ui.has("#ideLiveDiffList", "now.")
        slow(ui, "ide/diff.path=main", 900)
        ui.js("() => { loadIdeLiveDiff(); openFile('refs.bib'); }")
        ui.page.wait_for_timeout(1500)
        fast(ui)
        assert "now." not in ui.page.inner_text("#ideLiveDiffList")
    ui.js("toggleLiveDiff(false)")
    bib.write_text(refs, "utf-8")
    main.write_text(before, "utf-8")


DROPPED = """() => {
  const file = (name, text) =>
    ({isFile: true, isDirectory: false, name, file: ok => ok(new File([text], name))});
  const folder = (name, inside) => ({isFile: false, isDirectory: true, name, createReader: () => {
    const left = [...inside];
    return {readEntries: ok => ok(left.splice(0, 2))};
  }});
  window.dropped = folder('d\u1eef li\u1ec7u', [file('a.tex', 'A'), file('b c.csv', '1,2'),
    folder('s\u00e2u', [file('\u00ea.txt', 'x'), file('d.tex', 'D')]), file('z.tex', 'Z')]);
}"""


@flow
def file_tree_races(ui: UI, paths: Paths) -> None:
    """BH128 to BH130: the file tree while the server is slow and the author goes on."""
    paper, other = paths["paper"], paths["other"]
    folder = "d\u1eef li\u1ec7u"
    ui.home()
    ui.js("switchTab('ide')")
    ui.js(DROPPED)
    with ui.case("File tree", "a dropped folder stays in its paper when another one is opened"):
        slow(ui, "api/files/upload", 400, "POST")
        ui.js("() => { uploadEntries([window.dropped], ''); }")
        ui.page.wait_for_timeout(600)
        ui.js("switchProject('other')")
        ui.until(lambda: (paper / folder / "z.tex").exists(), "the last file arrived", 15)
        fast(ui)
        assert not (other / folder).exists()
        assert len([p for p in (paper / folder).rglob("*") if p.is_file()]) == 5
        ui.js("switchProject('matrix')")
        shutil.rmtree(paper / folder)
    with ui.case("File tree", "a failed upload is named at the end", NO, allow="HTTP 500"):
        count = [0]

        def second(route) -> None:  # type: ignore[no-untyped-def]
            count[0] += 1
            if count[0] == 2:
                route.fulfill(status=500, json={"detail": "disk full"})
            else:
                route.continue_()

        ui.page.route(re.compile("files/upload"), second)
        ui.js("uploadEntries([window.dropped], '')")
        ui.page.unroute_all()
        ui.toast("Uploaded 4 file(s), 1 failed: b c.csv")
        shutil.rmtree(paper / folder)
    for what, call in (
        ("moved", "moveEntry('one.tex', 'two.tex')"),
        ("deleted", "deleteEntry('one.tex')"),
    ):
        with ui.case("File tree", f"a save while the file is being {what} does not bring it back"):
            (paper / "one.tex").write_text("one\n", "utf-8")
            ui.js("openFile('one.tex')")
            slow_answer(ui, "PATCH|DELETE", 800)
            ui.js(f"() => {{ window.job = {call}; }}")
            ui.page.wait_for_timeout(200)
            type_at(ui, 4, "typed\n")
            ui.js("saveOpenFile()")
            ui.js("window.job")
            fast(ui)
            assert not (paper / "one.tex").exists()
            if what == "moved":
                assert (paper / "two.tex").read_text("utf-8") == "one\ntyped\n"
                ui.js("openFile('main.tex')")
                (paper / "two.tex").unlink()
    ui.js("loadFiles()")


@flow
@fresh_paper
def ai_edit(ui: UI, paths: Paths) -> None:
    """BH131 to BH133: the mini chat about selected lines while the author goes on."""
    paper = paths["paper"]
    main = paper / "main.tex"
    before = main.read_text("utf-8")
    study, attention = "We study it here.", "Attention is useful"
    popup = "#inlineAiPopup"
    ui.home()
    ui.js("switchTab('ide')")

    def ask(text: str) -> None:
        ui.fill("#inlineAiPromptInput", text)
        ui.js("submitInlineAiEdit()")

    def start() -> None:
        ui.js("closeInlineAiPopup()")
        main.write_text(before, "utf-8")
        ui.js("openFile('main.tex')")
        select_text(ui, study)
        ui.js("openInlineAiFromEditorSelection()")
        ask("tighten")
        ui.shown("#inlineAiDiffSection", 30)

    with ui.case("AI edit", "Approve works after lines were added above"):
        start()
        type_at(ui, 0, "% one\n% two\n")
        ui.js("acceptScopedEdit(false)")
        expected = "% one\n% two\n" + before.replace(study, f"{study} Revised.")
        assert main.read_text("utf-8") == expected
        assert ui.js("window.getEditorValue()") == expected
    with ui.case("AI edit", "a follow-up is about the same lines, moved or with others selected"):
        start()
        type_at(ui, 0, "% one\n")
        select_text(ui, attention)
        ui.js(
            """() => document.getElementById('editorHost').dispatchEvent(
              new MouseEvent('mouseup', {bubbles: true, clientX: 500, clientY: 300}))"""
        )
        first = ui.js("activeScopedEditId")
        ask("again")
        ui.until(
            lambda: ui.js("activeScopedEditId") != first and ui.page.is_visible("#inlineAiDiffBox"),
            "the second proposal",
            30,
        )
        ui.js("acceptScopedEdit(false)")
        assert main.read_text("utf-8") == "% one\n" + before.replace(study, f"{study} Revised.")
    side = second_tab(ui)
    with ui.case("AI edit", "closing it in another tab does not reject it here"):
        start()
        side.shown(popup, 10)
        side.js("closeInlineAiPopup()")
        side.page.wait_for_timeout(400)
        ui.js("acceptScopedEdit(false)")
        assert f"{study} Revised." in main.read_text("utf-8")
    with ui.case("AI edit", "approved here, it is settled in the other tab too"):
        start()
        side.shown(popup, 10)
        ui.js("acceptScopedEdit(false)")
        side.until(lambda: not side.page.is_visible(popup), "closed there", 5)
        side.until(lambda: "Revised." in side.js("window.getEditorValue()"), "read again", 5)
    with ui.case("AI edit", "Reject in another tab still rejects"):
        start()
        side.shown(popup, 10)
        side.js("rejectScopedEdit()")
        ui.page.wait_for_timeout(500)
        ui.js("() => { acceptScopedEdit(false); }")
        ui.toast("already rejected")
        assert main.read_text("utf-8") == before
    side.page.context.close()
    with ui.case("AI edit", "closed before the server answered, it stays closed"):
        ui.js("closeInlineAiPopup()")
        select_text(ui, study)
        ui.js("openInlineAiFromEditorSelection()")
        ui.fill("#inlineAiPromptInput", "tighten")
        # The server takes the request and says so late: the proposal itself comes first (BH280).
        ui.js(
            """() => { const now = window.fetch; window.fastFetch = window.fastFetch || now;
              window.askedEdit = false;
              window.fetch = async (url, how) => { const answer = await now(url, how);
                if (String(url).includes('scoped-edit/request')) {
                  window.askedEdit = (await answer.clone().json()).task.edit_id;
                  await new Promise(r => setTimeout(r, 4000)); }
                return answer; }; }"""
        )
        ui.js("() => { submitInlineAiEdit(); }")
        ui.true("window.askedEdit", 30)
        ui.js("closeInlineAiPopup()")
        fast(ui)
        ui.js(  # the proposal comes over the WebSocket after the close, before the answer does
            """async () => { for (let i = 0; i < 100; i++) {
              const answer = await fetch(`/api/ide/scoped-edit/${window.askedEdit}`);
              const { task } = await answer.json();
              if (task.status === 'ready') return renderInlineAiDiff(task);
              await new Promise(r => setTimeout(r, 100)); } }"""
        )
        assert not ui.page.is_visible(popup), "the late proposal opened the mini chat again"
        ui.page.wait_for_timeout(5000)
        assert not ui.page.is_visible(popup), "the closed mini chat opened again"
        assert ui.js("activeScopedEditId") is None
    main.write_text(before, "utf-8")


@flow
@fresh_paper
def pdf_clicks(ui: UI, paths: Paths) -> None:
    """BH134: a click in the PDF lands on its word, whatever was typed or opened since."""
    main = paths["paper"] / "main.tex"
    before = main.read_text("utf-8")
    ui.home()
    ui.js("switchTab('ide')")
    ui.js("saveAndCompile()")
    ui.has("#pdfCanvasContainer", "Attention is useful", 60)
    ui.page.wait_for_timeout(1500)  # an earlier PDF holds these words too: let the new one draw
    selected = """() => {
      const { state } = window.cmView, at = state.selection.main;
      return [currentFile, state.doc.lineAt(at.from).text, state.sliceDoc(at.from, at.to)];
    }"""

    def click(word: str) -> None:
        spot = ui.js(
            """word => {
              for (const span of document.querySelectorAll('.pdf-text-layer span')) {
                const at = span.textContent.indexOf(word);
                if (at < 0) continue;
                span.scrollIntoView({block: 'center', inline: 'center'});  // a zoom may hide it
                const range = document.createRange();
                range.setStart(span.firstChild, at);
                range.setEnd(span.firstChild, at + word.length);
                const box = range.getBoundingClientRect();
                return [box.x + box.width / 2, box.y + box.height / 2];
              }
            }""",
            word,
        )
        ui.page.mouse.click(spot[0], spot[1])

    with ui.case("PDF", "a click finds its word below lines that are not saved yet"):
        type_at(ui, 0, "% one\n% two\n% three\n")

        def landed() -> bool:  # a page that is being drawn again takes no click: try once more
            click("Attention")
            ui.page.wait_for_timeout(700)
            return ui.js(selected)[2] == "Attention"

        ui.until(landed, "the word is selected", 15)
        assert ui.js(selected)[1].startswith("Attention is useful")
    with ui.case("PDF", "a click that is answered after another paper was opened does nothing"):
        slow(ui, "synctex-inverse", 1200, "POST")
        click("Attention")
        ui.js("switchProject('other')")
        ui.until(lambda: ui.js("currentFile") == "main.tex", "its file is open")
        ui.js("() => window.cmView.dispatch({selection: {anchor: 0}})")
        ui.page.wait_for_timeout(1500)
        fast(ui)
        assert ui.js(selected)[2] == ""
        ui.js("switchProject('matrix')")
        ui.until(lambda: ui.js("shownPaper") == "matrix", "the paper is back", 30)
        ui.until(lambda: ui.js("currentFile") == "main.tex", "its file is open")
    main.write_text(before, "utf-8")
    ui.js("openFile('main.tex')")


@flow
def places_in_the_text(ui: UI, paths: Paths) -> None:
    """BH135, BH136: jumps and marks fit the text on screen, not the one on disk."""
    main = paths["paper"] / "main.tex"
    before = main.read_text("utf-8")
    where = """() => {
      const { state } = window.cmView;
      return state.doc.lineAt(state.selection.main.head).text;
    }"""
    ui.home()
    ui.js("switchTab('ide')")
    with ui.case("Outline", "a row finds its section below lines that are not saved yet"):
        ui.js("document.getElementById('lwOutlinePanel').classList.remove('hidden')")
        ui.js("lwLoadOutline()")
        ui.has("#lwOutlineList", "Introduction")
        type_at(ui, 0, "% one\n% two\n% three\n")
        ui.page.locator(".lw-outline-row", has_text="Introduction").first.click()
        ui.until(lambda: ui.js(where) == "\\section{Introduction}", "the line of the section", 5)
        ui.js("document.getElementById('lwOutlinePanel').classList.add('hidden')")
    with ui.case("Editor", "a problem after an emoji is marked where it is"):
        text = "\\begin{document}\n\U0001f600\U0001f600 word \\begin{itemize}\n\\end{document}\n"
        ui.js("t => window.setEditorValue(t)", text)
        ui.until(
            lambda: (
                ui.js("[...document.querySelectorAll('.cm-lintRange')].map(x => x.textContent)")
                == ["\\begin{itemize}"]
            ),
            "the mark",
            8,
        )
    with ui.case("TikZ", "the second of two equal blocks is replaced, not the first"):
        block = "\\begin{tikzpicture}\n\\draw (0,0)--(1,0);\n\\end{tikzpicture}"
        text = f"\U0001f600\n{block}\nbetween\n{block}\n"
        ui.js("t => window.setEditorValue(t)", text)
        ui.js(
            "at => window.cmView.dispatch({selection: {anchor: at}})",
            len(f"{block}\nbetween\n") + 9,
        )
        ui.js("tikzOpen()")
        ui.fill("#tikzCode", block.replace("1,0", "9,9"))
        ui.js("tikzInsert()")
        changed = f"\U0001f600\n{block}\nbetween\n{block.replace('1,0', '9,9')}\n"
        assert ui.js("window.getEditorValue()") == changed
    ui.js("t => window.setEditorValue(t)", before)
    ui.js("saveOpenFile()")


@flow
def links_of_two_papers(ui: UI, paths: Paths) -> None:
    """BH137: pictures, downloads and tools of the paper on screen, not of the one opened last."""
    paper, other = paths["paper"], paths["other"]
    sizes = {paper: 11, other: 22}
    for where, size in sizes.items():
        svg = f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}"/>'
        (where / "plot.svg").write_text(svg, "utf-8")
        (where / "note.md").write_text(f"{size}\n", "utf-8")
    ui.home()
    ui.js("switchTab('ide')")
    side = second_tab(ui)
    side.js("switchProject('other')")
    side.until(lambda: side.js("shownPaper") == "other", "the other paper", 30)
    with ui.case("Two papers", "a picture is the one of this paper"):
        ui.js("openFile('plot.svg')")
        ui.until(
            lambda: ui.js("document.getElementById('assetPreviewImg').naturalWidth") == 11,
            "this paper's picture",
        )
        ui.js("openFile('main.tex')")
    with ui.case("Two papers", "a link downloads from this paper"):
        got = ui.js(
            """() => {
              const link = document.createElement('a');
              link.href = '/api/files/download?path=note.md';
              document.body.append(link);
              link.addEventListener('click', event => event.preventDefault());
              link.click();
              link.click();
              link.remove();
              return new Promise(done => {
                const ask = new XMLHttpRequest();
                ask.onload = () => done(ask.responseText);
                ask.open('GET', link.href);
                ask.send();
              });
            }"""
        )
        assert got == "11\n", got
    with ui.case("Two papers", "a tool of the MCP page works on this paper"):
        ui.js("switchTab('mcp')")
        ui.js("() => { selectedMcpTool = {name: 'read_latex_file'}; }")
        ui.js("document.getElementById('mcpArgsInput').value = '{\"rel_path\": \"note.md\"}'")
        ui.js("runSelectedMcpTool()")
        ui.has("#mcpToolOutput", "11")
    side.page.context.close()
    ui.js("switchTab('ide')")
    ui.js("switchProject('matrix')")
    for where in sizes:
        (where / "plot.svg").unlink()
        (where / "note.md").unlink()


@flow
def compile_of_a_worktree(ui: UI, paths: Paths) -> None:
    """BH58 again, for worktrees; and BH138, a panel height kept from a larger screen."""
    paper = paths["paper"]
    ui.home()
    ui.js("switchTab('ide')")
    with ui.case("Editor", "errors of a worktree are not listed in main"):
        made = ui.js(
            """fetch('/api/worktrees', {
              method: 'POST', headers: {'Content-Type': 'application/json'},
              body: JSON.stringify({name: 'compile here'})}).then(r => r.json())"""
        )["worktree"]
        ui.js("w => switchActiveWorktree(w)", made["worktree_id"])
        ui.until(lambda: ui.js("currentFile") == "main.tex", "its file is open")
        ui.js("() => window.setEditorValue('\\\\undefinedthing\\n' + window.getEditorValue())")
        ui.js("saveAndCompile()")
        ui.has("#compileStatusLabel", "Compile failed", 60)
        ui.has("#diagnosticsPanel", "Undefined control sequence")
        ui.js("switchActiveWorktree('main')")
        assert ui.js(LABEL) == "Ready"
        assert "Undefined control" not in ui.page.inner_text("#diagnosticsPanel")
        assert "undefinedthing" not in (paper / "main.tex").read_text("utf-8")
        ui.js(
            "w => fetch(`/api/worktrees/${w}?force=true`, {method: 'DELETE'}).then(r => r.status)",
            made["worktree_id"],
        )
    with ui.case("Layout", "a tall problems panel leaves room for the PDF on a small screen"):
        ui.js("localStorage.setItem('lgitDiagHeight', '1050')")
        ui.page.set_viewport_size({"width": 1366, "height": 768})
        ui.home()
        ui.js("switchTab('ide')")
        ui.js("layoutSetMode('both')")
        share = """() => document.getElementById('diagnosticsPanel').offsetHeight
          / document.getElementById('pdfPane').offsetHeight"""
        assert ui.js(share) < 0.76, ui.js(share)
        ui.js("localStorage.removeItem('lgitDiagHeight')")
        ui.page.set_viewport_size({"width": 1600, "height": 950})
        ui.home()


@flow
def vscode_races(ui: UI, paths: Paths) -> None:
    """BH139: the VS Code tab while the server is slow or away."""
    main = paths["paper"] / "main.tex"
    before = main.read_text("utf-8")
    fake_code_server.plant(paths["base"] / "app")
    ui.home()
    ui.js("switchTab('ide')")
    ui.until(lambda: ui.js("currentFile") == "main.tex", "its file is open")
    with ui.case("VS Code tab", "typing after a lost answer is kept", NO, allow="Failed to fetch"):
        ui.js("switchTab('vscode')")
        ui.shown("#vscodeFrame", 20)
        ui.page.route("**/api/files**", lambda route: route.abort())
        ui.js("switchTab('ide')")
        ui.page.wait_for_timeout(600)
        ui.page.unroute_all()
        type_at(ui, 0, "% typed\n")
        ui.js("saveOpenFile()")
        assert main.read_text("utf-8") == "% typed\n" + before
        main.write_text(before, "utf-8")
        ui.js("openFile('main.tex')")
    with ui.case("VS Code tab", "a paper opened while VS Code starts is the one it shows"):
        ui.js("delete document.getElementById('vscodeFrame').dataset.folder")
        ui.js(
            """() => {
              const now = window.fetch;
              let first = true;
              window.fastFetch = now;
              window.fetch = async (url, how) => {
                const answer = await now(url, how);
                if (String(url).includes('vscode/start') && first) {
                  first = false;
                  await new Promise(r => setTimeout(r, 2500));
                }
                return answer;
              };
            }"""
        )
        ui.js("switchTab('vscode')")
        ui.page.wait_for_timeout(300)
        ui.js("switchProject('other')")
        ui.page.wait_for_timeout(3500)
        fast(ui)
        assert ui.page.inner_text("#vscodeFolder").endswith("/other")
        ui.js("switchTab('ide')")
        ui.js("switchProject('matrix')")
        ui.until(lambda: ui.js("shownPaper") == "matrix", "the paper is back", 30)


@flow
def search_and_replace(ui: UI, paths: Paths) -> None:
    """BH125 on the page: what Find lists is what Replace changes, once, in its own paper."""
    main = paths["paper"] / "main.tex"
    before = main.read_text("utf-8")
    ui.home()
    ui.js("switchTab('ide')")
    ui.until(lambda: ui.js("currentFile") == "main.tex", "its file is open")

    def fill(query: str, value: str, regex: bool = False) -> None:
        ui.js("toggleFindBar(true)")
        ui.fill("#findQueryInput", query)
        ui.fill("#replaceValueInput", value)
        ui.js("on => { document.getElementById('findRegexCheck').checked = on; }", regex)

    with ui.case("Search", "a regular expression with ^ replaces the lines that Find lists"):
        fill(r"^\\(begin|end)\{document\}", r"%\g<0>", True)
        ui.js("runSearch(true)")
        ui.has("#findCountLabel", "2 matches")
        ui.js("runReplace(true)")
        ui.toast("Replaced 2 occurrence(s) in 1 file(s)")
        assert main.read_text("utf-8").count("%\\") == 2
        main.write_text(before, "utf-8")
        ui.js("openFile('main.tex')")
    with ui.case("Search", "Replace pressed twice replaces once"):
        fill("Matrix", "Matrix2")
        ui.js("() => { runReplace(true); runReplace(true); }")
        ui.toast("Replaced 1 occurrence(s)")
        ui.page.wait_for_timeout(700)
        assert "Matrix2 paper" in main.read_text("utf-8")
        main.write_text(before, "utf-8")
        ui.js("openFile('main.tex')")
    with ui.case("Search", "an error without a message is still told", NO, allow="HTTP 500"):
        ui.page.route("**/api/search/*", lambda route: route.fulfill(status=500, body="oops"))
        ui.js("runReplace(true)")
        ui.toast("Replace failed")
        ui.js("runSearch(true)")
        ui.toast("Search failed")
        ui.page.unroute_all()
    with ui.case("Search", "matches of the paper that was left are not listed in the next one"):
        fill("Attention", "")
        slow(ui, "search/grep", 1500, "POST")
        ui.js("() => { runSearch(false); }")
        ui.js("switchProject('other')")
        ui.page.wait_for_timeout(1800)
        fast(ui)
        ui.gone("#grepResultsBox")
        ui.js("switchProject('matrix')")
        ui.until(lambda: ui.js("shownPaper") == "matrix", "the paper is back", 30)
    ui.js("toggleFindBar(false)")
    ui.js("document.getElementById('findRegexCheck').checked = false")


@flow
def file_opened_while_leaving(ui: UI, paths: Paths) -> None:
    """BH58: a file still being opened never lands in the paper that is opened after it."""
    main = paths["paper"] / "main.tex"
    before, bib = main.read_text("utf-8"), paths["other"] / "refs.bib"
    bib_before = bib.read_text("utf-8")
    ui.home()
    ui.js("switchTab('ide')")
    ui.until(lambda: ui.js("currentFile") == "main.tex", "its file is open")
    with ui.case("Two papers", "a file being opened does not arrive in the next paper"):
        slow(ui, "files/content.path=refs", 1000)
        slow(ui, "/activate$", 400, "POST")
        slow(ui, "files/content$", 1500, "PUT")
        ui.js("() => { openFile('refs.bib'); switchProject('other'); }")
        ui.page.wait_for_timeout(200)
        type_at(ui, 0, "% typed\n")
        ui.until(lambda: ui.js("shownPaper") == "other", "the other paper", 15)
        ui.page.wait_for_timeout(1500)
        fast(ui)
        assert ui.js("currentFile") == "main.tex", ui.js("currentFile")
        text = (paths["other"] / "main.tex").read_text("utf-8")
        assert ui.js("window.getEditorValue()") == text
        assert main.read_text("utf-8") == "% typed\n" + before
        assert bib.read_text("utf-8") == bib_before
    ui.js("switchProject('matrix')")
    ui.until(lambda: ui.js("shownPaper") == "matrix", "the paper is back", 30)
    main.write_text(before, "utf-8")
    ui.js("openFile('main.tex')")


@flow
def long_session(ui: UI, _paths: Paths) -> None:
    """A page that stays open all day does not collect every event of the day."""
    ui.home()
    with ui.case("Events", "the list keeps the newest 200"):
        ui.js(
            """() => {
              for (let i = 0; i < 500; i++) appendEvent({event_type: 'x', message: `event ${i}`});
            }"""
        )
        shown = "[...document.getElementById('eventLog').children].map(li => li.textContent)"
        listed = ui.js(shown)
        assert len(listed) == 200
        assert "event 499" in listed[0] and "event 300" in listed[-1]


@flow
def saved_while_reading(ui: UI, paths: Paths) -> None:
    """BH59: the file is read again (an event, a click) while what was typed is being saved."""
    main = paths["paper"] / "main.tex"
    before = main.read_text("utf-8")
    ui.home()
    ui.js("switchTab('ide')")
    ui.until(lambda: ui.js("currentFile") == "main.tex", "its file is open")
    with ui.case("Typed text", "an answer from before a save does not take the typed text away"):
        type_at(ui, 0, "% typed\n")
        slow_answer(ui, "GET", 900)
        ui.js("() => { openFile('main.tex'); }")
        ui.page.wait_for_timeout(200)
        ui.js("saveOpenFile()")
        ui.page.wait_for_timeout(1200)
        fast(ui)
        assert ui.js("window.getEditorValue()") == "% typed\n" + before
        assert main.read_text("utf-8") == "% typed\n" + before
        assert ui.js("window.getEditorValue() === window.ideBaseline")
    main.write_text(before, "utf-8")
    ui.js("openFile('main.tex')")


@flow
def click_beats_refresh(ui: UI, paths: Paths) -> None:
    """The author's click on a file is not undone by an event about the file on screen."""
    main = paths["paper"] / "main.tex"
    before = main.read_text("utf-8")
    ui.home()
    ui.js("switchTab('ide')")
    ui.until(lambda: ui.js("currentFile") == "main.tex", "its file is open")
    with ui.case("Files", "a file that was clicked opens although the old one changes meanwhile"):
        type_at(ui, 0, "% typed\n")
        slow(ui, "files/content.path=refs", 900)
        ui.js("() => { openFile('refs.bib'); }")
        ui.page.wait_for_timeout(400)
        ui.js("() => { reloadChangedFile(['main.tex']); }")  # an agent's turn ended
        ui.page.wait_for_timeout(1300)
        fast(ui)
        assert ui.js("currentFile") == "refs.bib", ui.js("currentFile")
    main.write_text(before, "utf-8")
    ui.js("openFile('main.tex')")
