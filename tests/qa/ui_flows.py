"""What the Web IDE matrix does, area by area. Each case states what must be observed."""

# Browser snippets and case names read better unwrapped.
# ruff: noqa: E501

from __future__ import annotations

import io
import json
import shutil
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import fake_code_server
from sandbox import OL_ID, OTHER_ID, git, link_notebook, make_paper
from tiny_pdf import paper as pdf_paper
from tiny_pdf import write_pdf
from ui_kit import NO, STUB, UI

Paths = dict[str, Path]
FLOWS: list[Callable[[UI, Paths], None]] = []


def flow(function: Callable[[UI, Paths], None]) -> Callable[[UI, Paths], None]:
    FLOWS.append(function)
    return function


def tab(ui: UI, name: str) -> None:
    ui.click(f"#tabBtn{name}")


def settings(ui: UI, section: str) -> None:
    if not ui.page.locator("#authModal").is_visible():
        ui.click("#btnOpenSettings")
    ui.click(f"#settingsNav-{section}")


def listed(ui: UI) -> None:
    """The Import window has put its folder into the box. Typed before that, a path would be
    appended to it when the list lands in the middle of the typing."""
    ui.until(lambda: ui.page.locator("#importLocalPath").input_value(), "the folder in the box")


def open_file(ui: UI, path: str) -> None:
    ui.click(f'#fileList button[data-file="{path}"]')
    ui.has("#currentFileLabel", path)


def select_text(ui: UI, needle: str) -> None:
    ui.until(
        lambda: ui.js(
            """needle => {
              const doc = window.cmView.state.doc.toString();
              const at = doc.indexOf(needle);
              if (at < 0) return false;
              window.cmView.dispatch({selection: {anchor: at, head: at + needle.length}});
              return true;
            }""",
            needle,
        ),
        f"{needle!r} in the editor",
    )


def stub(ui: UI, pattern: str, body: Any, status: int = 200) -> None:
    ui.page.route(
        pattern,
        lambda route: route.fulfill(
            status=status, content_type="application/json", body=json.dumps(body)
        ),
    )


@flow
def navigation(ui: UI, paths: Paths) -> None:
    for name in (
        "Sync",
        "Mcp",
        "Bib",
        "Agents",
        "Orchestra",
        "Skills",
        "Reviews",
        "NotebookLM",
        "Memory",
        "Issues",
        "Ide",
    ):
        with ui.case("Navigation", f"tab {name}"):
            tab(ui, name)
            ui.shown(f"#tab{name}")
    for theme in ("light", "dark"):
        with ui.case("Navigation", f"theme button switches to {theme}"):
            ui.click("#btnThemeToggle")
            wanted = "true" if theme == "light" else "false"
            ui.true(f"document.documentElement.classList.contains('light') === {wanted}")
    with ui.case("Navigation", "project picker opens, filters and says when nothing matches"):
        ui.click("#btnProjectPicker")
        ui.shown("#projectPicker")
        ui.fill("#projectPickerSearch", "zzz")
        ui.has("#projectPickerList", "No projects")
    with ui.case(
        "Navigation",
        "click outside closes the picker",
        listener="click outside closes the project picker",
    ):
        ui.click("#wsBadge")
        ui.gone("#projectPicker")
    with ui.case("Navigation", "switch to another project and back"):
        for name in ("other", "matrix"):
            ui.click("#btnProjectPicker")
            ui.click(f'#projectPickerList button:has-text("{name}")')
            ui.has("#projectPickerName", name)
            ui.api("POST", f"/api/projects/{name}/activate")
    with ui.case(
        "Navigation",
        "Escape closes palette, sync menu and picker",
        listener="key: Escape closes palette, sync menu and project picker",
    ):
        ui.click("#btnProjectPicker")
        ui.click("#btnSyncMenu")
        ui.page.keyboard.press("Escape")
        ui.gone("#projectPicker")
        ui.gone("#syncDropdownMenu")
    with ui.case("Navigation", "picker: + Add server opens the Remote settings"):
        ui.click("#btnProjectPicker")
        ui.click(ui.on("openRemoteSettings()"))
        ui.shown("#settings-remote")
        ui.click(ui.on("closeAuthModal()"))
        ui.gone("#authModal")
    with ui.case("Navigation", "picker: Scan network opens Remote and scans"):
        ui.click("#btnProjectPicker")
        ui.click(ui.on("openRemoteSettings(); scanHosts()"))
        ui.api("POST", "/api/hosts/scan")
    ui.home()
    with ui.case(
        "Command palette", "Ctrl+K opens it", listener="key: Ctrl+K opens the command palette"
    ):
        ui.page.keyboard.press("Control+k")
        ui.shown("#commandPaletteModal")
    with ui.case("Command palette", "typing filters; nonsense shows no match"):
        ui.fill("#cmdPaletteInput", "zzzz")
        ui.has("#cmdPaletteList", "No matching commands")
    with ui.case("Command palette", "click outside closes it"):
        ui.page.mouse.click(5, 900)
        ui.gone("#commandPaletteModal")
    ui.click("#btnCommandPalette")
    labels = ui.js(
        "[...document.querySelectorAll('#cmdPaletteList button span:first-child')].map(e => e.textContent)"
    )
    ui.page.keyboard.press("Escape")
    for label in labels:
        ui.home()
        with ui.case("Command palette", f"run: {label}"):
            ui.click("#btnCommandPalette")
            ui.fill("#cmdPaletteInput", label)
            ui.click("#cmdPaletteList button")
            ui.gone("#commandPaletteModal")
            ui.page.wait_for_timeout(700)


@flow
def new_project(ui: UI, paths: Paths) -> None:
    def open_form() -> None:
        ui.click("#btnProjectPicker")
        ui.click("#btnNewProject")
        ui.shown("#newProjectModal")

    for how, close in (
        ("✕", lambda: ui.click('#newProjectModal button:has-text("✕")')),
        ("a click outside", lambda: ui.page.mouse.click(5, 900)),
        ("Escape", lambda: ui.page.locator("#npName").press("Escape")),
    ):
        with ui.case("New project", f"close with {how}"):
            open_form()
            close()
            ui.gone("#newProjectModal")

    def choose(selector: str, value: str) -> None:
        ui.page.locator(selector).select_option(value, timeout=15000)

    def accounts_checked() -> None:
        ui.true("!document.getElementById('npMode-github').disabled", 30)

    with ui.case("New project", "an existing project offers its own files; why one is off"):
        open_form()
        accounts_checked()
        ui.true("document.getElementById('npMode-notebooklm').disabled")
        ui.has("#npWhy-notebooklm", "not signed in")
        choose("#npMode-overleaf", "existing")
        ui.shown("#npPick-overleaf")
        ui.true("document.getElementById('npTemplate').value === ''")
        choose("#npMode-overleaf", "none")
        ui.true("document.getElementById('npTemplate').value !== ''")
    with ui.case("New project", "a new repository is public unless chosen; a tick is needed", NO):
        choose("#npMode-github", "create")
        ui.fill("#npName", "online")
        ui.has("#npConfirmText", "PUBLIC repository: anyone can read it")
        ui.has("#npPublicWarn", "Double-blind")
        ui.shown("#npPublicWarn")
        choose("#npVisibility", "private")
        ui.gone("#npPublicWarn")
        ui.has("#npConfirmText", "a private GitHub repository (online)")
        choose("#npVisibility", "internal")
        ui.true("!document.getElementById('npName-github').checkValidity()")
        ui.fill("#npName-github", "lab/online")
        ui.true("document.getElementById('npName-github').checkValidity()")
        ui.fill("#npName-github", "")
        choose("#npVisibility", "private")
        ui.click("#npCreate")  # not ticked: the browser keeps the form
        ui.shown("#newProjectModal")
        ui.true("!document.getElementById('npConfirm').validity.valid")
        choose("#npMode-github", "none")  # the next case uses this dialog
    with ui.case("New project", "a folder with files is refused", NO):
        ui.fill("#npName", "matrix")
        ui.fill("#npParent", str(paths["papers"]))
        ui.click("#npCreate")
        ui.api("POST", "/api/projects/new", None)
        ui.until(lambda: ui.page.locator("#npError").inner_text().strip(), "an error text")
    with ui.case("New project", "create from a template"):
        ui.fill("#npName", "from-ui")
        ui.click("#npCreate")
        ui.api("POST", "/api/projects/new", 200, timeout=40)
        ui.until(lambda: (paths["papers"] / "from-ui" / "main.tex").is_file(), "the new paper")
    ui.home()
    with ui.case("New project", "Browse walks the folders and picks one"):
        open_form()
        ui.fill("#npParent", str(paths["papers"]))
        ui.click("#npBrowse")
        ui.shown('#npBrowser [onclick^="chooseParent"]')
        ui.click('#npBrowser button:has-text("↑ Up")')
        ui.click(f'#npBrowser button:has-text("📁 {paths["papers"].name}")')
        ui.click('#npBrowser button:has-text("Create it here")')
        ui.gone("#npBrowser")
        ui.true(f"document.getElementById('npParent').value === '{paths['papers']}'")
    with ui.case("New project", "Browse starts at home for a missing folder, and closes"):
        ui.fill("#npParent", str(paths["papers"] / "nowhere"))
        ui.click("#npBrowse")
        ui.shown("#npBrowser button")
        ui.click("#npBrowse")
        ui.gone("#npBrowser")
    template = io.BytesIO()
    with zipfile.ZipFile(template, "w") as zf:
        zf.writestr(
            "conf/main.tex", "\\documentclass{article}\n\\begin{document}x\\end{document}\n"
        )
        zf.writestr("conf/CLAUDE.md", "x\n")
    upload = {"name": "My Conf.zip", "mimeType": "application/zip", "buffer": template.getvalue()}
    with ui.case("New project", "a ZIP switches the other sources off, Clear brings them back"):
        ui.page.locator("#npZip").set_input_files(upload)
        ui.true("document.getElementById('npTemplate').disabled")
        ui.click("#npSaveTemplate")
        ui.true("document.getElementById('npTemplateName').value === 'My-Conf'")
        ui.click("#npZipClear")
        ui.gone("#npZipOptions")
        ui.true("!document.getElementById('npTemplate').disabled")
    with ui.case("New project", "import a ZIP, keep it as a template, show what was left out"):
        ui.fill("#npName", "from-zip-ui")
        ui.fill("#npParent", str(paths["papers"]))
        ui.page.locator("#npZip").set_input_files(upload)
        ui.click("#npSaveTemplate")
        ui.click("#npCreate")
        ui.api("POST", "/api/projects/new-zip", 201, timeout=40)
        ui.has("#npNoticeText", "conf/CLAUDE.md")
        ui.click('#npNotice button:has-text("Close")')
        ui.gone("#npNotice")
    ui.home()
    refuse = paths["base"] / "overleaf" / "no-create"
    with ui.case("New project", "GitHub and Overleaf; a failed step is retried alone"):
        refuse.touch()
        open_form()
        accounts_checked()
        ui.fill("#npName", "online-ui")
        ui.fill("#npParent", str(paths["papers"]))
        choose("#npMode-github", "create")
        choose("#npMode-overleaf", "create")
        ui.click("#npConfirm")
        ui.click("#npCreate")
        ui.has('#npRemoteList [data-step="github"]', "done", 60)
        ui.has('#npRemoteList [data-step="overleaf"]', "failed", 60)
        refuse.unlink()
        ui.click('#npRemoteList [data-step="overleaf"] button:has-text("Retry")')
        ui.has('#npRemoteList [data-step="overleaf"]', "done", 60)
        ui.click('#npRemotePanel button:has-text("Close")')
        ui.gone("#npRemotePanel")
    with ui.case("New project", "the repository shows as public, follows GitHub, goes private"):
        seen = paths["base"] / "github" / "matrix" / "online-ui.git" / "visibility"
        ui.click("#tabBtnSync")
        ui.has("#repoVisibility", "⚠ public", 30)
        seen.write_text("--private")  # changed on github.com
        ui.click("#repoRefresh")
        ui.has("#repoVisibility", "private", 30)
        ui.gone("#repoMakePrivate")
        seen.write_text("--public")
        ui.click("#repoRefresh")
        ui.click("#repoMakePrivate")  # the harness accepts the confirmation
        ui.api("POST", "/api/projects/online-ui/visibility/private", 200, timeout=30)
        ui.has("#repoVisibility", "private", 30)
    ui.home()
    with ui.case("New project", "an existing project that differs goes to the resolver"):
        open_form()
        accounts_checked()
        ui.fill("#npName", "differs-ui")
        ui.fill("#npParent", str(paths["papers"]))
        choose("#npMode-overleaf", "existing")
        choose("#npPick-overleaf", OTHER_ID)
        choose("#npTemplate", "article")
        ui.click("#npCreate")
        ui.has('#npRemoteList [data-step="overleaf"]', "conflict", 60)
        ui.click('#npRemoteList button:has-text("Resolve conflicts")')
        ui.shown("#conflictModal")
        ui.click("#cfCancel")
        ui.gone("#conflictModal")
        ui.click('#npRemotePanel button:has-text("Close")')
    ui.home()
    ui.click("#btnProjectPicker")
    ui.click('#projectPickerList button:has-text("matrix")')
    ui.has("#projectPickerName", "matrix")


@flow
def files(ui: UI, paths: Paths) -> None:
    paper = paths["paper"]

    def menu(path: str, action: str) -> None:
        ui.page.locator(f'[data-menu="{path}"]').click(timeout=5000)
        ui.click(f'#entryMenu button[data-action="{action}"]')

    with ui.case(
        "Files", "click a file opens it", listener="file tree: click opens a file or folder"
    ):
        open_file(ui, "refs.bib")
        open_file(ui, "main.tex")
        ui.click('#fileList button[data-folder="sections"]')
        ui.shown('#fileList button[data-file="sections/intro.tex"]')
    with ui.case("Files", "new file, then Cancel"):
        ui.click("#newFileBtn")
        ui.shown("#newEntryForm")
        ui.click('#newEntryForm button:has-text("Cancel")')
        ui.gone("#newEntryForm")
    with ui.case("Files", "new file, then Escape"):
        ui.click("#newFileBtn")
        ui.page.locator("#newEntryInput").press("Escape")
        ui.gone("#newEntryForm")
    with ui.case("Files", "create a file at the root", listener="file tree: click on empty space"):
        ui.page.locator("#fileList").click(position={"x": 20, "y": 500})
        ui.click("#newFileBtn")
        ui.fill("#newEntryInput", "notes.tex")
        ui.page.locator("#newEntryInput").press("Enter")
        ui.until(lambda: (paper / "notes.tex").is_file(), "notes.tex on disk")
    with ui.case("Files", "an empty name is refused", NO):
        ui.click("#newFileBtn")
        ui.page.locator("#newEntryInput").press("Enter")
        ui.toast("Enter a name")
        ui.page.locator("#newEntryInput").press("Escape")
    with ui.case("Files", "a name outside the paper is refused", NO):
        ui.click("#newFileBtn")
        ui.fill("#newEntryInput", "../escape.tex")
        ui.page.locator("#newEntryInput").press("Enter")
        ui.api("POST", "/api/files", None)
        ui.until(lambda: not (paper.parent / "escape.tex").exists(), "no file outside")
        ui.page.locator("#newEntryInput").press("Escape")
    with ui.case("Files", "create a folder"):
        ui.click("#newFolderBtn")
        ui.fill("#newEntryInput", "images")
        ui.page.locator("#newEntryInput").press("Enter")
        ui.until(lambda: (paper / "images").is_dir(), "images/ on disk")
    with ui.case("Files", "upload from the toolbar", listener="entry menu: items"):
        with ui.page.expect_file_chooser() as chooser:
            ui.click("#uploadBtn")
        chooser.value.set_files(
            files=[{"name": "up.csv", "mimeType": "text/csv", "buffer": b"a,b\n"}]
        )
        ui.api("POST", "/api/files/upload")
        ui.until(lambda: list(paper.rglob("up.csv")), "up.csv on disk")
    with ui.case("Files", "refresh the tree"):
        (paper / "fresh.tex").write_text("x\n", encoding="utf-8")
        ui.click(ui.on("loadFiles()"))
        ui.shown('#fileList button[data-file="fresh.tex"]')
    with ui.case(
        "Files", "folder menu: new file and new folder", listener="file tree: actions button"
    ):
        menu("images", "New file")
        ui.fill("#newEntryInput", "cap.tex")
        ui.page.locator("#newEntryInput").press("Enter")
        ui.until(lambda: (paper / "images" / "cap.tex").is_file(), "images/cap.tex")
        menu("images", "New folder")
        ui.fill("#newEntryInput", "raw")
        ui.page.locator("#newEntryInput").press("Enter")
        ui.until(lambda: (paper / "images" / "raw").is_dir(), "images/raw")
    with ui.case("Files", "folder menu: upload into it"):
        with ui.page.expect_file_chooser() as chooser:
            menu("images", "Upload")
        chooser.value.set_files(
            files=[{"name": "p.png", "mimeType": "image/png", "buffer": b"\x89PNG"}]
        )
        ui.until(lambda: (paper / "images" / "p.png").is_file(), "images/p.png")
    with ui.case(
        "Files", "Overleaf-style inline preview for PNG, SVG (with source toggle) and PDF"
    ):
        import base64

        tiny_png = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
        )
        (paper / "images" / "p.png").write_bytes(tiny_png)
        (paper / "images" / "diag.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="80" height="40">'
            '<rect width="80" height="40" fill="#10b981"/></svg>',
            encoding="utf-8",
        )
        min_pdf = (
            b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
            b"2 0 obj<</Type/Pages/Count 1/Kids[3 0 R]>>endobj\n"
            b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 100 100]>>endobj\n"
            b"xref\n0 4\n0000000000 65535 f \n0000000009 00000 n \n"
            b"0000000054 00000 n \n0000000105 00000 n \n"
            b"trailer<</Size 4/Root 1 0 R>>\nstartxref\n170\n%%EOF\n"
        )
        (paper / "images" / "fig.pdf").write_bytes(min_pdf)
        ui.js("openFolders.add('images'), loadFiles()")  # whatever the case before it did
        ui.click('#fileList button[data-file="images/p.png"]')
        ui.shown("#ideAssetPreview")
        ui.shown("#assetPreviewImg")
        ui.click("#btnAssetZoomIn")
        ui.click("#btnAssetZoomOut")
        ui.click("#btnAssetZoomFit")
        ui.click("#btnAssetBgWhite")
        ui.click("#btnAssetBgDark")
        ui.click("#btnAssetBgChecker")
        ui.click("#btnCopyIncludeGraphics")
        ui.toast("includegraphics")
        ui.click('#fileList button[data-file="images/diag.svg"]')
        ui.shown("#ideAssetPreview")
        ui.shown("#btnAssetSvgSource")
        ui.click("#btnAssetSvgSource")
        ui.gone("#ideAssetPreview")
        ui.shown("#svgSourceBackBar")
        ui.click("#btnBackToSvgPreview")
        ui.shown("#ideAssetPreview")
        ui.click('#fileList button[data-file="images/fig.pdf"]')
        ui.shown("#ideAssetPreview")
        ui.shown("#assetPreviewPdfNav")
        ui.click("#btnAssetPdfNext")
        ui.click("#btnAssetPdfPrev")
        ui.click('#fileList button[data-file="main.tex"]')
        ui.gone("#ideAssetPreview")
    with ui.case("Files", "file menu: download", listener="file tree: context menu"):
        ui.page.locator('#fileList button[data-file="notes.tex"]').click(button="right")
        ui.shown("#entryMenu")
        ui.click('#entryMenu button[data-action="Download"]')
        ui.gone("#entryMenu")
    with ui.case("Files", "rename"):
        menu("notes.tex", "Rename")
        ui.fill("#newEntryInput", "renamed.tex")
        ui.page.locator("#newEntryInput").press("Enter")
        ui.until(lambda: (paper / "renamed.tex").is_file(), "renamed.tex")
    with ui.case("Files", "drag a file into a folder", listener="file tree: drag and drop moves"):
        ui.page.drag_and_drop(
            '#fileList button[data-file="renamed.tex"]', '#fileList button[data-folder="images"]'
        )
        ui.until(lambda: (paper / "images" / "renamed.tex").is_file(), "images/renamed.tex")
    with ui.case(
        "Files",
        "drop a file from the computer",
        listener="file tree: drop of a computer file uploads",
    ):
        ui.js(
            """() => { const data = new DataTransfer(); data.items.add(new File(['d'], 'dropped.txt'));
            document.getElementById('fileList').dispatchEvent(new DragEvent('drop',
              {dataTransfer: data, bubbles: true, cancelable: true})); }"""
        )
        ui.until(lambda: (paper / "dropped.txt").is_file(), "dropped.txt")
    with ui.case("Files", "drop a folder from the computer keeps its structure"):
        ui.js(
            """() => { const entry = (name, children) => ({ name, isFile: !children, isDirectory: !!children,
              file: ok => ok(new File(['x'], name)),
              createReader: () => { let done = false; return { readEntries: ok => { ok(done ? [] : children); done = true; } }; } });
              const tree = entry('dropdir', [entry('inner.txt'), entry('deeper', [entry('leaf.txt')])]);
              const data = { files: [], types: ['Files'], items: [{ webkitGetAsEntry: () => tree }], getData: () => '' };
              const event = new Event('drop', { bubbles: true, cancelable: true });
              event.dataTransfer = data;
              document.getElementById('fileList').dispatchEvent(event); }"""
        )
        ui.until(
            lambda: (paper / "dropdir" / "deeper" / "leaf.txt").is_file(), "dropdir/deeper/leaf.txt"
        )
        assert (paper / "dropdir" / "inner.txt").is_file()
    with ui.case("Files", "a dropped file that exists is replaced only after asking"):
        (paper / "dropped.txt").write_text("old", encoding="utf-8")
        ui.page.once("dialog", lambda dialog: dialog.accept())
        ui.js(
            """() => { const data = new DataTransfer(); data.items.add(new File(['new'], 'dropped.txt'));
            document.getElementById('fileList').dispatchEvent(new DragEvent('drop',
              {dataTransfer: data, bubbles: true, cancelable: true})); }"""
        )
        ui.until(lambda: (paper / "dropped.txt").read_text() == "new", "dropped.txt replaced")
    with ui.case("Files", "delete needs a second click"):
        menu("fresh.tex", "Delete")
        ui.has("#entryMenu", "Click again to delete")
        ui.until(lambda: (paper / "fresh.tex").is_file(), "still there")
        ui.click('#entryMenu button[data-action="Delete"]')
        ui.until(lambda: not (paper / "fresh.tex").exists(), "fresh.tex deleted")
    for leftover in ("images", "dropdir", "dropped.txt", "up.csv"):
        target = paper / leftover
        if target.is_dir():
            import shutil

            shutil.rmtree(target)
        else:
            target.unlink(missing_ok=True)


@flow
def editor_and_pdf(ui: UI, paths: Paths) -> None:
    paper = paths["paper"]
    original = (paper / "main.tex").read_text(encoding="utf-8")
    with ui.case("Find", "button opens and ✕ closes the bar"):
        ui.click("#btnToggleFind")
        ui.shown("#findReplaceBar")
        ui.click(ui.on("toggleFindBar(false)"))
        ui.gone("#findReplaceBar")
    with ui.case("Find", "Ctrl+F opens it", listener="key: Ctrl+F opens the find bar"):
        ui.page.keyboard.press("Control+f")
        ui.shown("#findReplaceBar")
    with ui.case("Find", "empty pattern is refused", NO):
        ui.click("#btnGrepAll")
        ui.toast("Enter a search pattern")
        ui.click("#btnReplaceAll")
        ui.toast("Enter a search pattern")
    with ui.case("Find", "find in this file"):
        ui.fill("#findQueryInput", "Attention")
        ui.click("#btnFindFile")
        ui.api("POST", "/api/search/grep")
        ui.has("#grepResultsBox", "main.tex")
    with ui.case("Find", "grep the project and jump to a match"):
        ui.fill("#findQueryInput", "Attention")
        ui.click("#btnGrepAll")
        ui.has("#grepResultsBox", "refs.bib")
        ui.click('[onclick^="jumpToMatch(\\"refs.bib"]')
        ui.has("#currentFileLabel", "refs.bib")
        open_file(ui, "main.tex")
    with ui.case("Find", "a broken regular expression is refused", NO):
        ui.click("#findRegexCheck")
        ui.fill("#findQueryInput", "(")
        ui.click("#btnGrepAll")
        ui.api("POST", "/api/search/grep", None)
        ui.click("#findRegexCheck")
    with ui.case("Find", "replace in file and in project"):
        ui.click("#findCaseCheck")
        ui.fill("#findQueryInput", "study")
        ui.fill("#replaceValueInput", "examine")
        ui.click("#btnReplaceFile")
        ui.true("window.getEditorValue().includes('We examine it here.')")
        ui.fill("#findQueryInput", "examine")
        ui.fill("#replaceValueInput", "study")
        ui.click("#btnReplaceAll")
        ui.true("window.getEditorValue().includes('We study it here.')")
    with ui.case("Find", "Escape closes the bar"):
        ui.page.keyboard.press("Escape")
        ui.gone("#findReplaceBar")

    with ui.case("Compile", "button compiles and renders the PDF"):
        ui.click("#btnCompile")
        ui.has("#compileStatusLabel", "Compiled in", 90)
        ui.shown("#pdfCanvasContainer canvas", 30)
    with ui.case("Compile", "Recompile from scratch deletes the old build files, then compiles"):
        (paper / "old-build.aux").write_text("stale", encoding="utf-8")
        ui.click("#btnCompileMenu")
        ui.shown("#compileDropdownMenu")
        ui.click("#btnCompileScratch")
        ui.api("POST", "/api/compile", 200, 90)
        ui.has("#compileStatusLabel", "Compiled in", 90)
        ui.until(lambda: not (paper / "old-build.aux").exists(), "the stale file is gone")
        ui.gone("#compileDropdownMenu")
    with ui.case("Editor", "undo and redo keep to the file on screen"):
        before = ui.js("getEditorValue()")
        ui.js(
            "window.cmView.dispatch({changes: {from: 0, insert: '% typed\\n'}, userEvent: 'input.type'})"
        )
        ui.click("#btnUndo")
        ui.true(f"getEditorValue() === {json.dumps(before)}")
        ui.click("#btnRedo")
        ui.true("getEditorValue().startsWith('% typed')")
        ui.click("#btnUndo")
        first = ui.js("currentFile")
        ui.js("() => openFile('refs.bib')")
        ui.true("currentFile === 'refs.bib' && getEditorValue() !== ''")
        other = ui.js("getEditorValue()")
        ui.click("#btnUndo")
        ui.true(f"getEditorValue() === {json.dumps(other)}")
        ui.js("(name) => openFile(name)", first)
        ui.true(f"getEditorValue() === {json.dumps(before)}")
        ui.click("#btnRedo")  # the history of the first file came back with it
        ui.true("getEditorValue().startsWith('% typed')")
        ui.click("#btnUndo")
    with ui.case("Editor", "a misspelt word is underlined, fixed and added to the dictionary"):
        ui.js(
            "window.cmView.dispatch({changes: {from: getEditorValue().indexOf('\\\\end{document}'), insert: 'We built a reciever.\\n'}, userEvent: 'input.type'})"
        )
        ui.shown(".cm-lintRange.cm-spell", 20)
        ui.page.wait_for_timeout(2000)  # a check still running would close the tooltip
        ui.page.locator(".cm-lintRange.cm-spell").first.hover()
        ui.click(".cm-tooltip button:has-text('receiver')")
        ui.true("getEditorValue().includes('We built a receiver.')")
        ui.click("#btnUndo")
        ui.shown(".cm-lintRange.cm-spell", 20)
        ui.page.wait_for_timeout(1500)  # a new check closes the tooltip of the old one
        ui.page.mouse.move(0, 0)
        ui.page.locator(".cm-lintRange.cm-spell").first.hover()
        ui.click(".cm-tooltip button:has-text('Add to dictionary')")
        ui.api("POST", "/api/spelling/words", 200)
        ui.gone(".cm-lintRange.cm-spell", 20)
        ui.click("#btnUndo")
    with ui.case("Editor", "spell checking can be switched off and on"):
        ui.click("#btnSpell")
        ui.true("document.getElementById('btnSpell').getAttribute('aria-pressed') === 'false'")
        settings(ui, "appearance")
        ui.click("#chkSpelling")
        ui.true("document.getElementById('btnSpell').getAttribute('aria-pressed') === 'true'")
        ui.click(ui.on("closeAuthModal()"))
    with ui.case("Compile", "highlight citations is remembered and recompiles"):
        for wanted in (True, False):
            ui.mark = len(ui.responses)
            ui.click("#btnCompileMenu")
            ui.api("GET", "/api/compile/options")
            ui.click("#chkHighlight")
            ui.api("POST", "/api/compile/options", 200)
            ui.api("POST", "/api/compile", 200, 90)
            ui.has("#compileStatusLabel", "Compiled in", 90)
            ui.true(f"document.getElementById('chkHighlight').checked === {str(wanted).lower()}")
            ui.click("#btnCompileMenu")
    with ui.case("Compile", "a read of the options that answers after a click keeps the click"):
        # Each toggle of the menu reads the options; an answer that comes after the author's
        # click still holds the old value and must not tick the box back (NC06).
        before = ui.js("document.getElementById('chkHighlight').checked")
        ui.js(
            """async () => {
              const real = window.fetch;
              window.fetch = (url, opts) => {
                if (!String(url).endsWith('/api/compile/options') || (opts && opts.method))
                  return real(url, opts);
                return real(url, opts).then(r => new Promise(done => setTimeout(() => done(r), 800)));
              };
              try {
                const read = loadCompileOptions();
                await new Promise(done => setTimeout(done, 50));
                document.getElementById('chkHighlight').click();
                await read;
              } finally {
                window.fetch = real;
              }
            }"""
        )
        ui.api("POST", "/api/compile/options", 200)
        ui.true(f"document.getElementById('chkHighlight').checked === {str(not before).lower()}")
        ui.api("POST", "/api/compile", 200, 90)
        ui.has("#compileStatusLabel", "Compiled in", 90)
        ui.mark = len(ui.responses)
        ui.js("document.getElementById('chkHighlight').click()")  # back as it was
        ui.api("POST", "/api/compile/options", 200)
        ui.true(f"document.getElementById('chkHighlight').checked === {str(before).lower()}")
        ui.api("POST", "/api/compile", 200, 90)
    with ui.case("Compile", "Clear cached files deletes the build files and says which"):
        (paper / "old-build.log").write_text("stale", encoding="utf-8")
        ui.click("#btnCompileMenu")
        ui.click("#btnClearCache")
        ui.api("POST", "/api/clean", 200)
        ui.toast("Cleared")
        ui.has("#diagnosticsPanel", "old-build.log")
        assert not (paper / "old-build.log").exists()
        ui.click("#btnCompile")
        ui.has("#compileStatusLabel", "Compiled in", 90)
    with ui.case("Compile", "Ctrl+S saves and compiles", listener="key: Ctrl+S saves and compiles"):
        ui.js(
            "window.cmView.dispatch({changes: "
            "{from: window.cmView.state.doc.length, insert: '% typed\\n'}})"
        )
        ui.page.keyboard.press("Control+s")
        ui.api("PUT", "/api/files/content")
        ui.api("POST", "/api/compile", 200, 90)
        ui.has("#compileStatusLabel", "Compiled in", 90)
    with ui.case("Compile", "a LaTeX error shows diagnostics", NO):
        ui.js(
            "t => window.setEditorValue(t)", original.replace("We study it here.", r"\nosuchmacro")
        )
        ui.click("#btnCompile")
        ui.has("#compileStatusLabel", "Compile failed", 90)
        ui.has("#diagnosticsPanel", "Undefined control sequence")
    ui.js("t => window.setEditorValue(t)", original)
    ui.click("#btnCompile")
    ui.has("#compileStatusLabel", "Compiled in", 90)
    with ui.case("PDF", "zoom out and in"):
        ui.click(ui.on("changeZoom(-0.15)"))
        ui.has("#pdfZoomLabel", "85%")
        ui.click(ui.on("changeZoom(0.15)"))
        ui.has("#pdfZoomLabel", "100%")
    with ui.case("PDF", "typing a page number goes to that page"):
        page_box = ui.page.locator("#pdfPageInput")
        page_box.fill("1")
        page_box.dispatch_event("change")
        ui.true("document.getElementById('pdfPageInput').value === '1'")
    label = lambda: ui.page.locator("#pdfZoomLabel").text_content() or ""  # noqa: E731
    with ui.case("PDF", "the zoom list: a percentage, fit page and fit width"):
        ui.page.select_option("#pdfZoomSelect", "2")
        ui.has("#pdfZoomLabel", "200%")
        ui.page.select_option("#pdfZoomSelect", "page")
        ui.until(lambda: label() != "200%", "fit page changes the zoom")
        ui.page.select_option("#pdfZoomSelect", "width")
        ui.has("#pdfZoomLabel", "100%")
        ui.shown("#pdfCanvasContainer canvas", 30)
    with ui.case("PDF", "the zoom reaches 25% and 400%, no more"):
        ui.page.select_option("#pdfZoomSelect", "0.25")
        ui.click(ui.on("changeZoom(-0.15)"))
        ui.has("#pdfZoomLabel", "25%")
        ui.page.select_option("#pdfZoomSelect", "4")
        ui.click(ui.on("changeZoom(0.15)"))
        ui.has("#pdfZoomLabel", "400%")
        ui.page.select_option("#pdfZoomSelect", "width")
        ui.has("#pdfZoomLabel", "100%")
    with ui.case(
        "PDF",
        "Ctrl + wheel zooms with the mouse",
        listener="PDF: Ctrl + wheel zooms around the pointer",
    ):
        box = ui.page.locator("#pdfViewport").bounding_box()
        assert box is not None
        ui.page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        ui.page.keyboard.down("Control")
        for _ in range(3):
            ui.page.mouse.wheel(0, -200)
        ui.page.keyboard.up("Control")
        ui.until(lambda: int(label().rstrip("%")) > 100, "the wheel zoomed in")
        ui.page.keyboard.down("Control")
        for _ in range(8):
            ui.page.mouse.wheel(0, 300)
        ui.page.keyboard.up("Control")
        ui.until(lambda: int(label().rstrip("%")) < 100, "the wheel zoomed out")
        ui.shown("#pdfCanvasContainer canvas", 30)
    with ui.case(
        "PDF",
        "Ctrl +, - and 0 zoom while over the PDF",
        listener="PDF: Ctrl +, - and 0 zoom while the pointer is over it",
    ):
        ui.page.select_option("#pdfZoomSelect", "width")
        ui.has("#pdfZoomLabel", "100%")
        ui.page.mouse.move(box["x"] + 40, box["y"] + 40)
        ui.page.keyboard.press("Control+=")
        ui.has("#pdfZoomLabel", "115%")
        ui.page.keyboard.press("Control+-")
        ui.page.keyboard.press("Control+-")
        ui.has("#pdfZoomLabel", "85%")
        ui.page.keyboard.press("Control+0")
        ui.has("#pdfZoomLabel", "100%")
    with ui.case("PDF", "the page number box and the previous and next buttons"):
        ui.until(lambda: "/ " in (ui.page.locator("#pdfPageInfo").text_content() or ""), "count")
        ui.click("#btnPdfNext")
        ui.click("#btnPdfPrev")
        ui.fill("#pdfPageInput", "1")
        ui.page.locator("#pdfPageInput").press("Enter")
        ui.page.locator("#pdfPageInput").blur()
        ui.until(lambda: ui.page.locator("#pdfPageInput").input_value() == "1", "page 1")
        assert ui.page.locator("#pdfDownloadBtn").get_attribute("download") == "paper.pdf"
    with ui.case(
        "PDF",
        "scrolling updates the page number",
        listener="PDF: scrolling updates the page number",
    ):
        ui.page.mouse.move(box["x"] + 60, box["y"] + 60)
        ui.page.mouse.wheel(0, 400)
        ui.until(lambda: ui.js("document.getElementById('pdfViewport').scrollTop") > 0, "scrolled")
        ui.js("document.getElementById('pdfViewport').scrollTop = 0")
    with ui.case(
        "PDF",
        "a fitted page follows the size of the pane",
        listener="PDF: a fitted page follows the size of the pane",
    ):
        width = lambda: ui.js(  # noqa: E731
            "document.querySelector('#pdfCanvasContainer canvas')?.getBoundingClientRect().width"
        )
        before = width()
        ui.page.set_viewport_size({"width": 1100, "height": 800})
        ui.until(lambda: width() != before, "the page was fitted again", 20)
        ui.page.set_viewport_size({"width": 1600, "height": 950})
        ui.until(lambda: abs(width() - before) < 2, "the page grew back", 20)
    with ui.case(
        "PDF", "double click jumps to the source", listener="PDF: double click jumps to the source"
    ):
        ui.shown("#pdfCanvasContainer canvas", 30)
        ui.page.locator("#pdfCanvasContainer .pdf-page-wrap").first.dblclick(
            position={"x": 200, "y": 150}
        )
        ui.api("POST", "/api/latex/synctex-inverse")
    with ui.case(
        "PDF",
        "click puts the cursor on the word",
        listener="PDF: click puts the cursor on the word",
    ):
        ui.shown("#pdfCanvasContainer canvas", 30)
        ui.page.evaluate("() => getSelection().removeAllRanges()")
        ui.page.locator("#pdfCanvasContainer .pdf-page-wrap").first.click(
            position={"x": 200, "y": 150}
        )
        ui.api("POST", "/api/latex/synctex-inverse")
    with ui.case(
        "PDF", "selected text on the page offers an AI edit", listener="PDF: mouse up on the page"
    ):
        wrap = ui.page.locator("#pdfCanvasContainer .pdf-page-wrap")
        if not wrap.count():  # the preview was cleared by an earlier case: render it again
            ui.click("#btnCompile")
        ui.until(lambda: wrap.count() > 0, "the PDF page", 90)
        ui.js(
            """() => { const wrap = document.querySelector('#pdfCanvasContainer .pdf-page-wrap');
            const span = document.createElement('span'); span.textContent = 'Attention is useful';
            wrap.appendChild(span); const range = document.createRange(); range.selectNodeContents(span);
            getSelection().removeAllRanges(); getSelection().addRange(range);
            span.dispatchEvent(new MouseEvent('mouseup', {bubbles: true, clientX: 900, clientY: 300})); }"""
        )
        ui.api("POST", "/api/ide/resolve-selection")
        ui.shown("#inlineAiFloatTrigger")
    with ui.case("Layout", "drag the divider", listener="resizer: dragging resizes the PDF pane"):
        before = ui.page.locator("#pdfPane").bounding_box()["width"]
        box = ui.page.locator("#splitResizer").bounding_box()
        ui.page.mouse.move(box["x"] + 1, box["y"] + 600)
        ui.page.mouse.down()
        ui.page.mouse.move(box["x"] - 120, box["y"] + 600, steps=5)
        ui.page.mouse.up()
        ui.until(lambda: ui.page.locator("#pdfPane").bounding_box()["width"] > before + 60, "wider")
    with ui.case("Layout", "the split is remembered after a reload"):
        share = ui.js("localStorage.getItem('leafgit_layout_pdf_share')")
        assert share, "the PDF share was not stored"
        # ui.home() loads the page again; a location.reload() before it raced that navigation
        # and Chromium sometimes aborted one of them (net::ERR_ABORTED, PR #44).
        ui.home()
        assert ui.js("document.getElementById('pdfPane').style.width").endswith("%")
    with ui.case(
        "Layout",
        "drag the file tree splitter",
        listener="layout: dragging the file tree splitter resizes the tree",
    ):
        before = ui.page.locator("#layoutTree").bounding_box()["width"]
        box = ui.page.locator("#layoutTreeSplitter").bounding_box()
        ui.page.mouse.move(box["x"] + 2, box["y"] + 600)
        ui.page.mouse.down()
        ui.page.mouse.move(box["x"] + 122, box["y"] + 600, steps=5)
        ui.page.mouse.up()
        ui.until(
            lambda: ui.page.locator("#layoutTree").bounding_box()["width"] > before + 60, "wider"
        )
        assert ui.js("localStorage.getItem('leafgit_layout_tree_w')")
    with ui.case("Layout", "the tree toggle hides and shows the file tree"):
        ui.click(ui.on("layoutToggleTree"))
        ui.gone("#layoutTree")
        ui.click(ui.on("layoutToggleTree"))
        ui.shown("#layoutTree")
    with ui.case(
        "Layout",
        "keys hide the rail and the file tree",
        listener="layout: Ctrl+\\ hides the rail and Ctrl+B hides the file tree",
    ):
        ui.page.keyboard.press("Control+Backslash")
        ui.gone("#layoutRail")
        ui.page.keyboard.press("Control+Backslash")
        ui.shown("#layoutRail")
        ui.page.keyboard.press("Control+b")
        ui.gone("#layoutTree")
        ui.page.keyboard.press("Control+b")
        ui.shown("#layoutTree")
    with ui.case("Layout", "the rail toggle in the header hides the rail"):
        ui.click(ui.on("layoutToggleRail"))
        ui.gone("#layoutRail")
        assert ui.js("localStorage.getItem('leafgit_layout_rail_hidden')") == "1"
        ui.click(ui.on("layoutToggleRail"))
        ui.shown("#layoutRail")
    with ui.case("Layout", "view modes: LaTeX only, PDF only, both"):
        ui.click("#layoutModeLatex")
        ui.gone("#pdfPane")
        ui.shown("#editorPane")
        ui.click("#layoutModePdf")
        ui.gone("#editorPane")
        ui.shown("#pdfPane")
        ui.shown("#pdfZoomLabel")
        ui.click("#layoutModeBoth")
        ui.shown("#editorPane")
        ui.shown("#pdfPane")
        assert ui.js("localStorage.getItem('leafgit_layout_mode')") == "both"
    with ui.case("Layout", "the view mode is remembered after a reload"):
        ui.click("#layoutModePdf")
        ui.home()
        ui.gone("#editorPane")
        ui.click("#layoutModeBoth")
    with ui.case(
        "Layout",
        "a group menu opens, closes on Escape and on a click outside",
        listener="layout: Escape and a click outside close the rail group menu",
    ):
        ui.click("#layoutGroup-agents")
        ui.shown("#tabBtnOrchestra")
        ui.page.keyboard.press("Escape")
        ui.gone("#tabBtnOrchestra")
        ui.click("#layoutGroup-research")
        ui.shown("#tabBtnBib")
        ui.click("#layoutGroup-research")  # a second click closes it
        ui.gone("#tabBtnBib")
        ui.click("#layoutGroup-research")
        ui.page.mouse.click(700, 400)
        ui.gone("#tabBtnBib")
    with ui.case("Layout", "the more menu holds accounts, palette and theme"):
        ui.gone("#btnThemeToggle")
        ui.click("#layoutMoreBtn")
        ui.shown("#btnOpenAuthModal")
        ui.page.keyboard.press("Escape")
        ui.gone("#btnOpenAuthModal")
        ui.click("#layoutMoreBtn")
        ui.page.mouse.click(700, 500)
        ui.gone("#btnThemeToggle")
    with ui.case("Layout", "storage blocked: the layout still works"):
        ui.js(
            """() => { const get = Storage.prototype.getItem, set = Storage.prototype.setItem;
            Storage.prototype.getItem = Storage.prototype.setItem = () => { throw new Error('blocked'); };
            layoutSetMode('latex'); layoutToggleTree(); layoutToggleTree(); layoutSetMode('both');
            Storage.prototype.getItem = get; Storage.prototype.setItem = set; }"""
        )
        ui.shown("#pdfPane")


@flow
def help_window(ui: UI, paths: Paths) -> None:
    def open_help() -> None:
        ui.click("#layoutMoreBtn")
        ui.click("#btnHelp")

    with ui.case("Help", "the ? button explains commands and skills"):
        open_help()
        ui.api("GET", "/api/help")
        ui.has("#helpBody", "latex-figure-craft")
        ui.has("#helpBody", "/leafgit-remote")
    with ui.case("Help", "the user guide has a table of contents"):
        ui.click("#helpTabGuide")
        ui.api("GET", "/api/guide")
        ui.shown("#helpToc button")
        ui.click("#helpToc button")
        ui.shown("#helpBody section")
        ui.fill("#helpSearch", "zzzzzz")
        ui.has("#helpBody", "Nothing found")
        ui.fill("#helpSearch", "")
        ui.click("#helpTabSkills")
        ui.has("#helpBody", "latex-figure-craft")
    with ui.case("Help", "search narrows the list"):
        ui.fill("#helpSearch", "tikz_diagram")
        ui.has("#helpBody", "tikz_diagram")
        ui.true("!document.getElementById('helpBody').textContent.includes('acm_sigconf')")
        ui.fill("#helpSearch", "zzzz")
        ui.has("#helpBody", "Nothing found")
    with ui.case("Help", "the close button, Escape and the backdrop close it"):
        ui.click(ui.on("closeHelp()"))
        ui.gone("#helpModal")
        open_help()
        ui.shown("#helpModal")
        ui.page.keyboard.press("Escape")
        ui.gone("#helpModal")
        open_help()
        ui.shown("#helpModal")
        ui.page.mouse.click(5, 300)
        ui.gone("#helpModal")


@flow
def writing_language(ui: UI, paths: Paths) -> None:
    main = paths["paper"] / "main.tex"
    original = main.read_bytes()
    with ui.case("Language", "choosing Vietnamese is saved and offers the packages"):
        settings(ui, "paper")
        ui.api("GET", "/api/projects")
        ui.page.select_option(
            "#settingsProject", ui.js("document.getElementById('projectPickerName').textContent")
        )
        ui.api("GET", "/api/project/language")
        ui.page.select_option("#paperLanguage", "vi")
        ui.api("PUT", "/api/project/language")
        ui.shown("#btnAddVietnamese")
    with ui.case("Language", "the button adds the packages to the main file"):
        ui.click("#btnAddVietnamese")
        ui.toast("Added to main.tex")
        ui.until(lambda: b"[vietnamese]{babel}" in main.read_bytes(), "packages in main.tex")
        ui.gone("#btnAddVietnamese")
    main.write_bytes(original)
    ui.page.select_option("#paperLanguage", "en")


@flow
def latex_workshop(ui: UI, paths: Paths) -> None:
    original = (paths["paper"] / "main.tex").read_text(encoding="utf-8")

    def edit() -> None:
        ui.js(
            """() => { if (window.cmView) window.cmView.dispatch({changes: {from: 0, insert: ' '}});
            else { const ta = document.getElementById('fallbackEditor'); ta.value += ' ';
              ta.dispatchEvent(new Event('input', {bubbles: true})); } }"""
        )

    with ui.case("Outline", "the button lists the sections"):
        ui.click("#lwOutlineBtn")
        ui.api("GET", "/api/latex/outline")
        ui.shown("#lwOutlinePanel")
        ui.has("#lwOutlineList", "Introduction")
    with ui.case("Outline", "filters: labels and figures are empty, All shows the section"):
        ui.click("#lwOutlineFilter-label")
        ui.has("#lwOutlineList", "Nothing to show")
        ui.click("#lwOutlineFilter-float")
        ui.has("#lwOutlineList", "Nothing to show")
        ui.click("#lwOutlineFilter-all")
        ui.has("#lwOutlineList", "Introduction")
        ui.click("#lwOutlineFilter-section")
    with ui.case("Outline", "reload and click a row jumps to its line"):
        ui.click(ui.on("lwLoadOutline()"))
        ui.api("GET", "/api/latex/outline")
        ui.click("#lwOutlineList button")
        ui.true("lwCursorLine() === 6")
    with ui.case("Outline", "the close button hides the panel"):
        ui.click(ui.on("lwToggleOutline(false)"))
        ui.gone("#lwOutlinePanel")
    with ui.case("Words", "the button counts the prose"):
        ui.click("#lwWordBtn")
        ui.api("GET", "/api/latex/wordcount")
        ui.toast("words")
        ui.true("/Words: [1-9]/.test(document.getElementById('lwWordBtn').textContent)")

    with ui.case("Problems", "a clean compile lists no errors"):
        ui.click("#btnCompile")
        ui.has("#compileStatusLabel", "Compiled in", 90)
        ui.api("GET", "/api/latex/problems")
        ui.has("#diagnosticsPanel", "Problems")
        ui.has("#diagnosticsPanel", "Compiled successfully")
    with ui.case("Problems", "an error is listed and a click jumps to its line", NO):
        ui.js(
            "t => window.setEditorValue(t)", original.replace("We study it here.", r"\nosuchmacro")
        )
        ui.click("#btnCompile")
        ui.has("#compileStatusLabel", "Compile failed", 90)
        ui.api("GET", "/api/latex/problems")
        ui.has("#diagnosticsPanel", "Undefined control sequence")
        open_file(ui, "refs.bib")
        ui.click("#diagnosticsPanel .text-rose-400 .lw-problem-row")
        ui.has("#currentFileLabel", "main.tex")
        ui.true("lwCursorLine() === 8")
    with ui.case("Problems", "the filters and the reload button"):
        ui.click("#lwProblemsFilter-warning")
        ui.true(
            "document.getElementById('lwProblemsFilter-warning').classList.contains('lw-chip-on')"
        )
        ui.click("#lwProblemsFilter-badbox")
        ui.click("#lwProblemsFilter-error")
        ui.has("#diagnosticsPanel", "Undefined control sequence")
        ui.click("#lwProblemsFilter-all")
        ui.click(ui.on("lwLoadProblems()"))
        ui.api("GET", "/api/latex/problems")
    with ui.case("Problems", "no compile log yet says so", STUB):
        stub(
            ui,
            "**/api/latex/problems",
            {"log_found": False, "problems": [], "errors": 0, "warnings": 0, "badboxes": 0},
        )
        ui.click(ui.on("lwLoadProblems()"))
        ui.has("#diagnosticsPanel", "No compile log yet")
        ui.page.unroute("**/api/latex/problems")
    ui.js("t => window.setEditorValue(t)", original)
    ui.click("#btnCompile")
    ui.has("#compileStatusLabel", "Compiled in", 90)

    broken = original.replace("We study it here.", r"We study $x \ref{sec:nope}")
    with ui.case(
        "Problems",
        "typing a mistake marks it in the editor and lists it",
        listener="editor: typing marks problems",
    ):
        ui.js("t => window.setEditorValue(t)", broken)
        ui.has("#diagnosticsPanel", "While typing", 30)
        ui.has("#diagnosticsPanel", "Math mode opened with $ is never closed")
        ui.has("#diagnosticsPanel", "Label 'sec:nope' is not defined")
        ui.shown(".cm-lintRange")
        ui.shown(".cm-lint-marker")
    with ui.case("Problems", "a live problem: click jumps to its line"):
        ui.click("#diagnosticsPanel button[onclick*=\"'go'\"]")
        ui.true("lwCursorLine() === 8")
    with ui.case("Problems", "✨ AI asks for a correction of that line"):
        ui.click("#diagnosticsPanel button[onclick*=\"'ai'\"]")
        ui.shown("#inlineAiPopup")
        ui.true(
            "document.getElementById('inlineAiPromptInput').value.startsWith('Fix this LaTeX problem on line 8')"
        )
        ui.page.keyboard.press("Escape")
        ui.js("window.closeInlineAiPopup && closeInlineAiPopup()")
    with ui.case("Problems", "Fix puts the mistake right"):
        ui.click("#diagnosticsPanel button[onclick*=\"'fix'\"]")
        ui.until(lambda: ui.js("window.getEditorValue()").count("$") == 2, "the $ is closed")
    with ui.case(
        "Problems",
        "the panel is resized by dragging, double click and arrows",
        listener="problems panel: dragging, double click and arrows resize it",
    ):
        height = "document.getElementById('diagnosticsPanel').getBoundingClientRect().height"
        before = ui.js(height)
        box = ui.page.locator("#lwDiagResizer").bounding_box()
        assert box
        ui.page.mouse.move(box["x"] + 60, box["y"] + 3)
        ui.page.mouse.down()
        ui.page.mouse.move(box["x"] + 60, box["y"] - 120, steps=4)
        ui.page.mouse.up()
        assert ui.js(height) > before + 80
        ui.page.locator("#lwDiagResizer").press("ArrowDown")
        ui.page.locator("#lwDiagResizer").press("ArrowUp")
        ui.page.locator("#lwDiagResizer").dblclick()
        assert ui.js(height) < 40
        ui.page.locator("#lwDiagResizer").dblclick()
        assert ui.js(height) > 100
    with ui.case("Problems", "LaTeX only keeps the panel under the editor"):
        ui.click("#layoutModeLatex")
        ui.shown("#editorPane #diagnosticsPanel")
        ui.click("#layoutModeBoth")
        ui.shown("#pdfPane #diagnosticsPanel")
    with ui.case("Problems", "✨ AI on an error of the compile log", NO):
        ui.js(
            "t => window.setEditorValue(t)", original.replace("We study it here.", r"\nosuchmacro")
        )
        ui.click("#btnCompile")
        ui.has("#compileStatusLabel", "Compile failed", 90)
        ui.click('#diagnosticsPanel button[onclick^="lwAiForCompile"]')
        ui.shown("#inlineAiPopup")
        ui.js("window.closeInlineAiPopup && closeInlineAiPopup()")
    ui.js("t => window.setEditorValue(t)", original)
    ui.click("#btnCompile")
    ui.has("#compileStatusLabel", "Compiled in", 90)

    with ui.case("SyncTeX", "the button shows the line in the PDF"):
        ui.shown("#pdfCanvasContainer canvas", 30)
        ui.click("#lwSyncBtn")
        ui.api("POST", "/api/latex/synctex-forward")
        ui.true(
            "document.querySelector('.lw-sync-mark') !== null || window.__toasts.some(t => /PDF|synctex/i.test(t))"
        )
    with ui.case(
        "SyncTeX", "Ctrl+Alt+J does the same", listener="key: Ctrl+Alt+J shows the line in the PDF"
    ):
        ui.page.keyboard.press("Control+Alt+j")
        ui.api("POST", "/api/latex/synctex-forward")
    with ui.case("SyncTeX", "an unavailable synctex is explained", NO):
        stub(
            ui,
            "**/api/latex/synctex-forward",
            {"available": False, "reason": "synctex is not installed (texlive-synctex)."},
        )
        ui.click("#lwSyncBtn")
        ui.toast("synctex is not installed")
        ui.page.unroute("**/api/latex/synctex-forward")

    with ui.case("Completion", "commands, environments and keys are offered"):
        ui.js("() => window.lwSetRefs({labels: [], cites: []})")
        ui.js("() => lwLoadRefs()")
        ui.api("GET", "/api/latex/completions")
        ui.true(
            r"window.lwCompleteOptions(window.lwCompletionContext('See \\cite{vas')).some(o => o.label === 'vaswani2017')"
        )
        ui.true(
            r"window.lwCompleteOptions(window.lwCompletionContext('\\sec')).some(o => o.label === '\\section')"
        )
        ui.true(
            r"window.lwCompleteOptions(window.lwCompletionContext('\\begin{fig')).some(o => o.label === 'figure')"
        )
        ui.true(
            r"window.lwSetRefs({labels: [{key: 'sec:x', file: 'main.tex', line: 1}], cites: []}) || window.lwCompleteOptions(window.lwCompletionContext('\\ref{sec')).length === 1"
        )
        ui.true("window.lwCompletionContext('plain text') === null")
    if ui.js("() => !!window.cmView"):
        with ui.case("Completion", "typing \\cite{ opens the key list in the editor", STUB):
            ui.js("() => lwLoadRefs()")
            ui.click(".cm-content")
            ui.page.keyboard.press("Control+End")
            ui.page.keyboard.type(r"\cite{vas")
            ui.shown(".cm-tooltip-autocomplete", 10)
            ui.page.keyboard.press("Escape")
            ui.js("t => window.setEditorValue(t)", original)

    with ui.case("Auto-compile", "is off by default"):
        ui.true("!document.getElementById('lwAutoCompile').checked")
    with ui.case(
        "Auto-compile",
        "compiles after the editor changes once turned on",
        listener="editor: typing schedules auto-compile",
    ):
        ui.click("#lwAutoCompile")
        ui.toast("Auto-compile on")
        edit()
        ui.api("POST", "/api/compile", 200, 30)
        ui.has("#compileStatusLabel", "Compiled in", 90)
    with ui.case("Auto-compile", "waits while any compile runs, then compiles once"):
        ui.js("() => { window.compileInFlight += 1; }")  # as a Revise or from-scratch run
        before = len([r for r in ui.responses if r[1] == "/api/compile"])
        edit()
        ui.page.wait_for_timeout(3500)
        assert len([r for r in ui.responses if r[1] == "/api/compile"]) == before
        ui.js("() => { window.compileInFlight -= 1; }")
        ui.api("POST", "/api/compile", 200, 30)
        ui.has("#compileStatusLabel", "Compiled in", 90)
    with ui.case("Auto-compile", "turned off, a change compiles nothing", NO):
        ui.click("#lwAutoCompile")
        ui.toast("Auto-compile off")
        before = len([r for r in ui.responses if r[1] == "/api/compile"])
        edit()
        ui.page.wait_for_timeout(3500)
        assert len([r for r in ui.responses if r[1] == "/api/compile"]) == before
    ui.js("t => window.setEditorValue(t)", original)


# ---- Completion typed key by key, and AI ghost text -----------------------------------
TYPING_DOC = r"""\documentclass{article}
\newcommand{\vect}[1]{\mathbf{#1}}
\begin{document}
\section{Intro}\label{sec:intro}

\end{document}
"""


@flow
def completion_typing(ui: UI, paths: Paths) -> None:
    ready = "!!(window.lwCompletionOpen && window.lwGhostShow)"  # editor modules from the CDN
    ui.true(ready, 30)
    keys = ui.page.keyboard
    original = (paths["paper"] / "main.tex").read_text(encoding="utf-8")
    popup = ".cm-tooltip-autocomplete"

    def start() -> None:
        """The test document, with the cursor on the empty line of the body."""
        ui.js(
            """t => { window.setEditorValue(t); const v = window.cmView;
            v.dispatch({selection: {anchor: t.indexOf('\\n\\\\end{document}')}}); v.focus(); }""",
            TYPING_DOC,
        )

    def typed() -> str:
        """What now stands between the section line and the end of the document."""
        text = ui.js("window.getEditorValue()")
        return text.split("{sec:intro}\n", 1)[1].rsplit("\n\\end{document}", 1)[0]

    def type_(text: str) -> None:
        keys.type(text, delay=15)

    def offered(label: str) -> None:
        ui.until(
            lambda: label in ui.page.locator(f"{popup} .cm-completionLabel").all_text_contents(),
            f"{label!r} offered",
        )

    def accept(label: str, key: str = "Tab") -> None:
        offered(label)
        # After each key CodeMirror keeps the list on screen but disabled until it has asked
        # again; Tab or Enter then indents or breaks the line (a slow CI runner hits this), so
        # press only once the list is live again.
        live = f"{popup}:not(.cm-tooltip-autocomplete-disabled) li[aria-selected]"
        ui.until(
            lambda: label in (ui.page.locator(live).first.text_content(timeout=500) or ""),
            f"{label!r} selected",
        )
        keys.press(key)

    def expect(text: str) -> None:
        ui.until(lambda: typed() == text, f"{text!r}, got {typed()!r}", 5)

    ui.js("() => lwLoadRefs()")
    ui.api("GET", "/api/latex/completions")
    with ui.case("Completion", "typing a backslash opens the list", listener="editor: completion"):
        start()
        type_("\\")
        offered("\\section")
        ui.page.screenshot(path=str(ui.shots / "completion-backslash.png"))
        keys.press("Escape")
        ui.gone(popup)
    with ui.case("Completion", "Tab accepts, Tab leaves the braces"):
        start()
        type_("\\sec")
        accept("\\section")
        type_("Title")
        keys.press("Tab")
        type_("x")
        expect("\\section{Title}x")
    with ui.case("Completion", "Tab and Shift-Tab move between placeholders"):
        start()
        type_("\\fra")
        accept("\\frac")
        type_("a")
        keys.press("Tab")
        type_("b")
        keys.press("Shift+Tab")
        type_("c")
        keys.press("Tab")
        keys.press("Tab")
        type_("!")
        expect("\\frac{c}{b}!")
    with ui.case("Completion", "an environment name brings its \\end and one brace"):
        start()
        type_("\\begin{itemi")
        accept("itemize", "Enter")
        type_("one")
        expect("\\begin{itemize}\n  \\item one\n\\end{itemize}")
    with ui.case("Completion", "a typed \\begin{x} gets its \\end{x} with Enter"):
        start()
        type_("\\begin{claim}")
        keys.press("Enter")
        type_("body")
        expect("\\begin{claim}\n  body\n\\end{claim}")
    with ui.case("Completion", "\\fig offers the whole figure, Tab goes to the caption"):
        (paths["paper"] / "plot.png").write_bytes(b"png")
        ui.js("() => lwLoadRefs()")
        start()
        type_("\\figu")
        accept("\\begin{figure}")
        ui.page.screenshot(path=str(ui.shots / "completion-figure.png"))
        accept("plot.png")  # the list of image files opens by itself
        keys.press("Tab")
        type_("Cap")
        text = typed()
        assert "\\includegraphics[width=\\linewidth]{plot.png}" in text, text
        assert "\\caption{Cap}" in text and text.endswith("\\end{figure}"), text
        (paths["paper"] / "plot.png").unlink()
    with ui.case("Completion", "\\end{ offers the open environment"):
        start()
        type_("\\begin{center}")
        keys.press("Enter")
        type_("x")
        # The editor adds the \end itself; remove it only once it is there (a slow CI runner
        # could otherwise delete other text).
        ui.until(lambda: "\\end{center}" in typed(), "\\end{center} added by the editor")
        ui.js(
            "() => { const v = window.cmView, at = v.state.selection.main.head;"
            " v.dispatch({changes: {from: at, to: at + '\\n\\\\end{center}'.length}}); }"
        )
        keys.press("Enter")
        type_("\\end{cen")
        accept("center")
        assert typed().endswith("\\end{center}"), typed()
    with ui.case("Completion", "Enter after a complete command is a new line"):
        start()
        type_("\\alpha")
        offered("\\alpha")
        keys.press("Enter")
        type_("y")
        expect("\\alpha\ny")
    with ui.case("Completion", "a line break \\\\ offers nothing", NO):
        start()
        type_("a \\\\")
        ui.page.wait_for_timeout(300)
        ui.gone(popup)
        keys.press("Enter")
        type_("b")
        expect("a \\\\\nb")
    with ui.case("Completion", "labels inside \\ref{ and keys inside \\cite"):
        start()
        type_("\\ref{")
        accept("sec:intro", "Enter")
        expect("\\ref{sec:intro}")
        start()
        type_("\\cit")
        accept("\\cite")
        accept("vaswani2017")  # the key list opens by itself
        keys.press("Tab")
        type_(".")
        expect("\\cite{vaswani2017}.")
    with ui.case("Completion", "files inside \\input{ and packages inside \\usepackage{"):
        start()
        type_("\\input{sec")
        accept("sections/intro")
        expect("\\input{sections/intro}")
        start()
        type_("\\usepackage{amsma")
        accept("amsmath")
        expect("\\usepackage{amsmath}")
    with ui.case("Completion", "commands of the paper are offered with their braces"):
        start()
        type_("\\vect")
        accept("\\vect")
        type_("v")
        keys.press("Tab")
        type_(".")
        expect("\\vect{v}.")
    with ui.case("Completion", "Tab and Shift-Tab indent when nothing is open"):
        start()
        keys.press("Tab")
        type_("z")
        expect("  z")
        keys.press("Shift+Tab")
        expect("z")

    asked: list[str] = []
    ui.page.on(
        "request",
        lambda r: asked.append(r.url) if r.url.endswith("/api/ai/suggest") else None,
    )
    ghost = ".cm-lw-ghost"

    def sentence(text: str = "We show") -> None:
        ui.page.wait_for_timeout(2100)  # the server accepts one request every 2 s
        start()
        type_(text)

    with ui.case("AI suggest", "off by default: typing sends nothing", NO):
        assert (
            ui.js("document.getElementById('btnAiSuggest').getAttribute('aria-pressed')") == "false"
        )
        sentence()
        ui.page.wait_for_timeout(2000)
        assert not asked and ui.js(f"!document.querySelector('{ghost}')")
    with ui.case("AI suggest", "on: the bar says what is sent and to which model"):
        ui.click("#btnAiSuggest")
        ui.shown("#aiSuggestBar")
        ui.has("#aiSuggestBar", "Text near the cursor is sent to")
        ui.toast("text near the cursor is sent")
        ui.until(lambda: ui.page.locator("#aiSuggestModel option").count() > 3, "model list")
        ui.page.locator("#aiSuggestModel").select_option("claude|haiku")
    with ui.case("AI suggest", "a pause shows grey text, Tab accepts it", listener="editor: ghost"):
        sentence()
        ui.has(ghost, "suggested words", 20)
        ui.api("POST", "/api/ai/suggest")
        expect("We show")  # only shown, not yet part of the document
        ui.page.screenshot(path=str(ui.shots / "ai-ghost.png"))
        keys.press("Tab")
        expect("We show suggested words")
    with ui.case("AI suggest", "Esc dismisses it"):
        sentence()
        ui.shown(ghost, 20)
        keys.press("Escape")
        ui.gone(ghost)
        expect("We show")
    with ui.case("AI suggest", "it never covers the completion list", NO):
        sentence()
        ui.shown(ghost, 20)
        type_(" \\sec")
        ui.shown(popup)
        ui.page.wait_for_timeout(2500)
        assert ui.js(f"!document.querySelector('{ghost}')")
    with ui.case("AI suggest", "remembered after a reload"):
        ui.home()
        ui.true(ready, 30)
        ui.shown("#aiSuggestBar")
        assert (
            ui.js("document.getElementById('btnAiSuggest').getAttribute('aria-pressed')") == "true"
        )
    with ui.case("AI suggest", "no model available is said once", STUB):
        stub(
            ui,
            "**/api/ai/suggest",
            {"status": "unavailable", "suggestion": "", "message": "no model here"},
        )
        sentence()
        ui.toast("AI suggestions unavailable: no model here")
        before = len(asked)
        sentence()
        ui.page.wait_for_timeout(2000)
        assert len(asked) == before and ui.js(f"!document.querySelector('{ghost}')")
        ui.page.unroute("**/api/ai/suggest")
    with ui.case("AI suggest", "typing on drops the request in flight"):
        ui.page.locator("#aiSuggestModel").select_option("agy|")  # also ends the back-off
        sentence("We go slowly")
        # asked as soon as the typing paused; the next key cancels it
        ui.until(lambda: ui.js("!!lwAiRequest"), "a request in flight")
        type_(" more")
        ui.api("POST", "/api/ai/suggest/cancel")
    with ui.case("AI suggest", "turned off again"):
        ui.click("#btnAiSuggest")
        ui.gone("#aiSuggestBar")
        ui.toast("AI suggestions off")
    ui.js("() => localStorage.removeItem('lwAiSuggestModel')")
    ui.js("t => window.setEditorValue(t)", original)


@flow
def ai_popup(ui: UI, paths: Paths) -> None:
    paper = paths["paper"]
    popup = "#inlineAiPopup"

    def ask(instruction: str, by_enter: bool = False) -> None:
        ui.fill("#inlineAiPromptInput", instruction)
        if by_enter:
            ui.page.locator("#inlineAiPromptInput").press("Enter")
        else:
            ui.click("#btnSendInlineAi")

    open_file(ui, "main.tex")
    with ui.case("AI edit", "without a selection the current line is locked"):
        ui.js("window.cmView.dispatch({selection: {anchor: 0}})")
        ui.click("#btnOpenInlineAi")
        ui.shown(popup)
        ui.has("#inlineAiOriginalPreview", "documentclass")
        ui.until(lambda: ui.page.locator("#inlineAiModel option").count() > 1, "live model list")
        ui.click(ui.on("closeInlineAiPopup()"))
    with ui.case(
        "AI edit", "right after the page loads the list says it is loading, never a short one", STUB
    ):
        answers = {"n": 0}

        def first_scans_are_slow(route: Any) -> None:
            answers["n"] += 1
            if answers["n"] <= 2:  # the server's first scan has not finished
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps({"providers": {}, "cached": False, "loading": True}),
                )
            else:
                route.continue_()

        ui.page.route("**/api/agent/scanner*", first_scans_are_slow)
        ui.js("window.v17ScannerData = null; renderInlineAiModels('claude|')")
        ui.click("#btnOpenInlineAi")
        ui.shown(popup)
        ui.true(
            "document.querySelectorAll('#inlineAiModel option[data-loading=\"1\"]').length === 1", 5
        )
        # the choice is kept, and no default list of three stands in for the real one
        ui.true("document.getElementById('inlineAiModel').value === 'claude|'")
        ui.true("document.querySelectorAll('#inlineAiModel optgroup').length === 0")
        ui.until(
            lambda: (
                ui.page.locator('#inlineAiModel option[data-loading="1"]').count() == 0
                and ui.page.locator("#inlineAiModel option").count() > 3
            ),
            "the full list once the scan answered",
            30,
        )
        ui.true("document.getElementById('inlineAiModel').value === 'claude|'")
        ui.page.unroute("**/api/agent/scanner*")
        ui.click(ui.on("closeInlineAiPopup()"))
    with ui.case("AI edit", "it lists the same providers and models as the chat and popup pickers"):
        ui.js("scanAgentModels(true)")
        ui.until(lambda: ui.js("Boolean(window.v17ScannerData)"), "scanner data")
        ui.click("#btnOpenInlineAi")
        ui.shown(popup)
        mismatches = ui.js(
            """() => {
              const bad = [];
              const providers = Object.values(window.v17ScannerData.providers)
                .filter(p => p.status !== 'missing_cli');
              const count = (selector, provider) =>
                [...document.querySelectorAll(`${selector} option`)]
                  .filter(o => o.value.startsWith(provider + '|') && o.value !== provider + '|').length;
              for (const p of providers) {
                const n = (p.models || []).length;
                if (count('#inlineAiModel', p.provider) !== n) bad.push(['edit', p.provider]);
                if (count('#popupModelSelect', p.provider) !== n) bad.push(['popup', p.provider]);
                pickScannerProvider(p.provider);
                if (document.querySelectorAll('#modelPickerModels button').length !== n)
                  bad.push(['picker', p.provider]);
              }
              const listed = [...document.querySelectorAll('#inlineAiModel optgroup')].length;
              if (providers.filter(p => (p.models || []).length).length !== listed) bad.push(['groups']);
              return bad;
            }"""
        )
        assert mismatches == [], mismatches
        ui.click(ui.on("closeInlineAiPopup()"))
    with ui.case("AI edit", "the toolbar button opens the popup; ✕ closes it"):
        select_text(ui, "We study it here.")
        ui.click("#btnOpenInlineAi")
        ui.shown(popup)
        ui.click(ui.on("closeInlineAiPopup()"))
        ui.gone(popup)
    with ui.case(
        "AI edit", "Ctrl+I opens it; Escape closes it", listener="key: Ctrl+I opens the AI popup"
    ):
        select_text(ui, "We study it here.")
        ui.page.keyboard.press("Control+i")
        ui.shown(popup)
        ui.page.locator("#inlineAiPromptInput").press("Escape")
        ui.gone(popup)
    with ui.case(
        "AI edit",
        "selecting with the mouse offers the button",
        listener="editor: selecting text offers the AI button",
    ):
        line = ui.page.locator("#editorHost .cm-line", has_text="We study it here.").first
        line.click(click_count=3)
        ui.shown("#inlineAiFloatTrigger")
        ui.click("#inlineAiFloatTrigger")
        ui.shown(popup)
        ui.click(ui.on("closeInlineAiPopup()"))
    with ui.case("AI edit", "each preset fills the instruction"):
        select_text(ui, "We study it here.")
        ui.click("#btnOpenInlineAi")
        presets = ui.page.locator("#inlineAiPresets button")
        for index in range(presets.count()):
            ui.fill("#inlineAiPromptInput", "")
            presets.nth(index).click()
            ui.until(lambda: ui.page.locator("#inlineAiPromptInput").input_value(), "filled")
        ui.click("#btnSendInlineAi")
        ui.shown("#inlineAiDiffSection", 30)
    with ui.case("AI edit", "Reject keeps the file"):
        before = (paper / "main.tex").read_text(encoding="utf-8")
        ui.click("#btnRejectScopedEdit")
        ui.gone(popup)
        ui.toast("Rejected")
        ui.until(lambda: (paper / "main.tex").read_text(encoding="utf-8") == before, "unchanged")
    with ui.case("AI edit", "an empty instruction is refused", NO):
        select_text(ui, "We study it here.")
        ui.click("#btnOpenInlineAi")
        ask("")
        ui.toast("Enter an edit instruction")
    with ui.case("AI edit", "a question gets an answer and no diff"):
        ask("question: what is this?")
        ui.has("#inlineAiLog", "Only an answer", 30)
        ui.gone("#inlineAiDiffSection")
    with ui.case("AI edit", "an agent failure is shown", NO):
        ask("boom")
        ui.has("#inlineAiLog", "fake agent failure", 30)
    with ui.case("AI edit", "Enter sends; Approve writes the change"):
        ask("tighten", by_enter=True)
        ui.shown("#inlineAiDiffSection", 30)
        ui.click("#btnAcceptScopedEdit")
        ui.until(lambda: "Revised." in (paper / "main.tex").read_text(encoding="utf-8"), "written")
    git(paper, "checkout", "-q", "--", "main.tex")
    ui.home()
    with ui.case("AI edit", "unsaved typing is saved first and survives Approve"):
        ui.js("window.setEditorValue(window.getEditorValue() + '% typed, not saved\\n')")
        select_text(ui, "We study it here.")
        ui.click("#btnOpenInlineAi")
        ask("tighten")
        ui.shown("#inlineAiDiffSection", 30)
        ui.click("#btnAcceptScopedEdit")
        ui.until(lambda: "Revised." in (paper / "main.tex").read_text("utf-8"), "written")
        assert "% typed, not saved" in (paper / "main.tex").read_text("utf-8")
    git(paper, "checkout", "-q", "--", "main.tex")
    ui.home()
    with ui.case("AI edit", "if the file cannot be saved, nothing is sent", NO):
        stub(ui, "**/api/files/content", {"detail": "disk full"}, 500)
        ui.js(
            "window.cmView.dispatch({changes: "
            "{from: window.cmView.state.doc.length, insert: '% typed\\n'}})"
        )
        select_text(ui, "We study it here.")
        ui.click("#btnOpenInlineAi")
        before = len(ui.responses)
        ask("tighten")
        ui.toast("Could not save")
        assert not [r for r in ui.responses[before:] if r[1] == "/api/ide/scoped-edit/request"]
        ui.errors.clear()
        ui.page.unroute("**/api/files/content")


@flow
def diff_and_stale(ui: UI, paths: Paths) -> None:
    paper = paths["paper"]
    text = (paper / "main.tex").read_text(encoding="utf-8")
    (paper / "main.tex").write_text(
        text.replace("\\maketitle", "\\maketitle\n% local note"), "utf-8"
    )
    ui.home()
    with ui.case("Live diff", "open, refresh, close"):
        ui.click("#btnToggleLiveDiff")
        ui.shown("#ideLiveDiffList [data-hunk-id]")
        ui.click(ui.on("loadIdeLiveDiff()"))
        ui.api("GET", "/api/ide/diff")
        ui.click(ui.on("toggleLiveDiff(false)"))
        ui.gone("#ideLiveDiffPanel")
    with ui.case("Live diff", "show the lines of a hunk in the editor"):
        ui.click("#btnToggleLiveDiff")
        ui.click('#ideLiveDiffList [onclick^="selectLinesInEditor"]')
        ui.true("window.cmView.state.selection.main.from > 0")
    with ui.case("Live diff", "revert one hunk"):
        ui.click('#ideLiveDiffList [onclick^="revertSingleDiffHunk"]')
        ui.toast("Reverted")
        ui.until(lambda: "% local note" not in (paper / "main.tex").read_text("utf-8"), "reverted")
    ui.home()
    with ui.case("Stale warning", "a newer worktree is announced; ✕ dismisses it"):
        ui.shown("#staleTexBanner", 20)
        ui.click("#staleTexBanner button[title=Dismiss]")
        ui.gone("#staleTexBanner")
    ui.home()
    with ui.case("Stale warning", "view the difference"):
        ui.shown("#staleTexBanner", 20)
        ui.click("#btnStaleViewDiff")
        ui.api("GET", "/api/git/worktree-diff")
        ui.shown("#diffModal")
        ui.has("#diffModalFiles", "main.tex")
        ui.true("document.querySelectorAll('#diffModalBody article').length >= 1")
    with ui.case("Diff popup", "side by side, one file, unified again"):
        ui.click("#btnDiffSplit")
        ui.shown("#diffModalBody .grid-cols-2")
        ui.click('#diffModalFiles [data-diff-file="main.tex"]')
        ui.true("document.querySelectorAll('#diffModalBody article').length === 1")
        ui.click("#btnDiffUnified")
        ui.gone("#diffModalBody .grid-cols-2")
    with ui.case("Diff popup", "Tab stays inside; Esc closes and returns the focus"):
        ui.page.keyboard.press("Tab")
        ui.page.keyboard.press("Tab")
        ui.page.keyboard.press("Tab")
        ui.page.keyboard.press("Tab")
        ui.page.keyboard.press("Tab")
        ui.true("document.getElementById('diffModal').contains(document.activeElement)")
        ui.page.keyboard.press("Escape")
        ui.gone("#diffModal")
    with ui.case("Diff popup", "the close button and a click outside close it"):
        ui.js("openDiffModal({title: 'x', files: [{path: 'a.tex', patch: ''}]})")
        ui.shown("#diffModal")
        ui.has("#diffModalBody", "Binary or empty diff")
        ui.click("#btnDiffClose")
        ui.gone("#diffModal")
        ui.js("openDiffModal({title: 'x', files: []})")
        ui.page.locator("#diffModal").click(position={"x": 2, "y": 2})
        ui.gone("#diffModal")
    with ui.case("Stale warning", "the header pill leads to Git & Sync"):
        ui.home()
        ui.shown("#worktreeAlertPill", 20)
        ui.click("#worktreeAlertPill")
        ui.shown("#tabSync")


@flow
def vscode_card(ui: UI, paths: Paths) -> None:
    tab(ui, "Sync")
    with ui.case("VS Code", "the card names the package and links to it"):
        ui.shown("#gitsyncVscodeCard")
        ui.has("#gitsyncVscodeVersion", "v0.")
        ui.true(
            "document.getElementById('gitsyncVscodeDownload').getAttribute('href') === '/api/vscode/extension.vsix'"
        )
        ui.has("#gitsyncVscodeInstall", "code --install-extension leafgit-")
    with ui.case("VS Code", "the open link opens the paper's folder, not the window in front"):
        ui.true(
            "document.getElementById('gitsyncVscodeOpen').href.startsWith('vscode://file/')"
            " && document.getElementById('gitsyncVscodeOpen').href.endsWith('/matrix/?windowId=_blank')"
        )
    with ui.case("VS Code", "the extension link carries this server"):
        ui.true(
            "decodeURIComponent(document.getElementById('gitsyncVscodeConnect').href.split('server=')[1]) === location.origin"
        )


@flow
def vscode_tab(ui: UI, paths: Paths) -> None:
    frame = "document.getElementById('vscodeFrame')"
    shows = frame + ".contentDocument?.getElementById('folder')?.textContent.endsWith('{}')"
    with ui.case("VS Code tab", "not installed: the command to run"):
        tab(ui, "Vscode")
        ui.has("#vscodeCommand", "lgit vscode install")
        ui.gone("#vscodeFrame")
    fake_code_server.plant(paths["base"] / "app")
    with ui.case("VS Code tab", "installed: opens on the active paper", STUB):
        ui.click('button[onclick="openVscodeTab()"]')
        ui.shown("#vscodeFrame")
        ui.true(shows.format("/matrix"), 20)
    with ui.case("VS Code tab", "reload", STUB):
        ui.click("#vscodeReload")
        ui.true(shows.format("/matrix"), 20)
    with ui.case("VS Code tab", "follows the active project", STUB):
        ui.js("switchProject('other')")
        ui.true(shows.format("/other"), 20)
        ui.js("switchProject('matrix')")
        ui.true(shows.format("/matrix"), 20)
    main_tex = paths["paper"] / "main.tex"
    original = main_tex.read_text(encoding="utf-8")
    try:
        ui.home()
        open_file(ui, "main.tex")
        with ui.case("VS Code tab", "a file changed there is reloaded in the editor"):
            tab(ui, "Vscode")
            ui.page.wait_for_timeout(800)
            main_tex.write_text(original + "% from VS Code\n", encoding="utf-8")
            tab(ui, "Ide")
            ui.true("window.getEditorValue().includes('% from VS Code')")
            ui.has("#currentFileLabel", "main.tex")
        with ui.case(
            "VS Code tab", "typing is saved first; Compile there keeps what VS Code wrote"
        ):
            ui.js("window.setEditorValue(window.getEditorValue() + '% typed in the IDE\\n')")
            tab(ui, "Vscode")
            ui.until(lambda: "% typed in the IDE" in main_tex.read_text("utf-8"), "typing on disk")
            main_tex.write_text(original + "% newer\n", encoding="utf-8")
            ui.click("#btnCompile")
            ui.api("POST", "/api/compile", timeout=60)
            assert main_tex.read_text("utf-8").endswith("% newer\n")
            tab(ui, "Ide")
            ui.true("window.getEditorValue().endsWith('% newer\\n')")
    finally:
        main_tex.write_text(original, encoding="utf-8")


@flow
def git_and_sync(ui: UI, paths: Paths) -> None:
    paper = paths["paper"]
    tab(ui, "Sync")
    with ui.case("Git", "refresh status and graph"):
        ui.click(ui.on("loadGitStatus()"))
        ui.api("GET", "/api/git/status")
        ui.click(ui.on("loadGitTree()"))
        ui.api("GET", "/api/git/tree")
    with ui.case("Git", "the graph draws lanes and a commit opens its files"):
        ui.shown("#gitTreeGraph .gt-row svg circle")
        ui.click("#gitTreeGraph button.gt-row:not([disabled])")
        ui.api("GET", "/api/scm/commit")
        ui.has("#gitTreeGraph", "file")
        ui.click("#gitTreeGraph button.gt-row:not([disabled])")
        ui.true("document.querySelectorAll('[id^=gtFiles-]:not(.hidden)').length === 0")
    with ui.case("Git", "a long history offers to load more commits"):
        ui.js("() => { gtLimit = 1; return loadGitTree(); }")
        ui.click(ui.on("gtMore()"))
        ui.true("gtLimit === 3")
        ui.js("() => { gtLimit = 150; return loadGitTree(); }")
    with ui.case("Git", "an empty commit message is refused", NO):
        ui.fill("#commitMessage", "")
        ui.click("#btnGitCommit")
        ui.toast("Enter a commit message")
    with ui.case("Git", "commit only the chosen files"):
        (paper / "added.tex").write_text("new\n", encoding="utf-8")
        (paper / "other.tex").write_text("other\n", encoding="utf-8")
        ui.click(ui.on("loadGitStatus()"))
        ui.shown('#gitFiles input[value="other.tex"]')
        ui.page.locator('#gitFiles input[value="other.tex"]').uncheck()
        ui.fill("#commitMessage", "only one file")
        ui.click("#btnGitCommit")
        ui.toast("Committed", 30)
        ui.until(lambda: "other.tex" in git(paper, "status", "--porcelain"), "left out")
    with ui.case("Git", "commit and push"):
        ui.click(ui.on("loadGitStatus()"))
        ui.fill("#commitMessage", "from the matrix")
        ui.click("#btnGitCommitPush")
        ui.toast("pushed", 30)
        ui.until(
            lambda: "from the matrix" in git(paper, "log", "origin/main", "-1", "--format=%s"),
            "pushed",
        )
    with ui.case("Git", "push what is committed but not pushed"):
        (paper / "later.tex").write_text("later\n", encoding="utf-8")
        git(paper, "add", "later.tex")
        git(paper, "commit", "-m", "kept local")
        ui.click(ui.on("loadGitStatus()"))
        ui.until(lambda: ui.page.locator("#btnGitPush").is_enabled(), "push enabled")
        ui.click("#btnGitPush")
        ui.toast("Pushed", 30)
        ui.until(
            lambda: "kept local" in git(paper, "log", "origin/main", "-1", "--format=%s"), "up"
        )
    with ui.case("Worktrees", "refresh and preview a branch"):
        ui.click("#btnRefreshWorktrees")
        ui.api("GET", "/api/git/worktrees")
        ui.click('[onclick^="previewWorktreeDiff"]')
        ui.shown("#diffModal")
        ui.click("#btnDiffClose")
    with ui.case("Sync", "dry run reports without changing"):
        head = git(paper, "rev-parse", "HEAD")
        ui.click("#btnDryRun")
        ui.api("POST", "/api/sync/3way", 200, 60)
        ui.until(lambda: git(paper, "rev-parse", "HEAD") == head, "HEAD unchanged")
    with ui.case("Sync", "run the 3-way sync from the tab"):
        ui.click(ui.on("run3WaySync(false)"))
        ui.api("POST", "/api/sync/3way", 200, 60)
    with ui.case("Sync", "check parity"):
        ui.click("#btnCheckParity")
        ui.api("GET", "/api/overleaf/parity", 200, 60)
    with ui.case("Sync", "Auto-sync settings link"):
        ui.click(ui.on("openSettings('sync')"))
        ui.shown("#settings-sync")
        ui.click(ui.on("closeAuthModal()"))
    with ui.case("Worktrees", "merge a branch"):
        ui.click("#btnRefreshWorktrees")
        ui.click('[onclick^="mergeWorktreeBranch"]')
        ui.api("POST", "/api/git/merge-branch", 200, 30)
        ui.until(lambda: "We study it there." in (paper / "main.tex").read_text("utf-8"), "merged")
    for button, path in (
        ("#btnSync3Way", "/api/sync/3way"),
        ("#btnPullOverleaf", "/api/overleaf/pull"),
        ("#btnPushOverleaf", "/api/overleaf/push"),
    ):
        with ui.case("Sync menu", f"{button[4:]}"):
            ui.click("#btnSyncMenu")
            ui.click(button)
            ui.gone("#syncDropdownMenu")
            ui.api("POST", path, 200, 60)
    with ui.case("Sync menu", "download the zip"):
        ui.click("#btnSyncMenu")
        with ui.page.expect_download() as download:
            ui.click("#btnExportZip")
        assert download.value.suggested_filename.endswith(".zip")
    signed_out = paths["base"] / "overleaf" / "signed-out"
    signed_out.touch()
    for button, path in (
        ("#btnPullOverleaf", "/api/overleaf/pull"),
        ("#btnPushOverleaf", "/api/overleaf/push"),
    ):
        with ui.case("Sync menu", f"{button[4:]} with an expired sign-in says so", NO):
            ui.click("#btnSyncMenu")
            ui.click(button)
            ui.api("POST", path, None, 60)
    signed_out.unlink()


@flow
def versions_and_account(ui: UI, paths: Paths) -> None:
    paper = paths["paper"]
    tab(ui, "Sync")
    with ui.case("Git", "pull from GitHub"):
        ui.click("#btnGitPull")
        ui.api("POST", "/api/git/pull", 200, 60)
    manifest = paper / ".config" / "leafgit.yaml"
    manifest.parent.mkdir(exist_ok=True)
    for button, name in (("#btnConfigKeep", "keep"), ("#btnConfigApply", "apply")):
        manifest.write_text("name: paper\nlanguage: vi\n", encoding="utf-8")
        ui.click(ui.on("loadGitStatus()"))
        with ui.case("Git", f"settings from the repository: {name}"):
            ui.click(button)
            ui.api("POST", "/api/project/config", 200, 30)
    with ui.case("Versions", "create a version"):
        ui.fill("#versionName", "ui-v1")
        ui.click("#btnVersionCreate")
        ui.toast("Created ui-v1", 60)
    with ui.case("Versions", "get the versions from GitHub"):
        ui.click("#btnVersionFetch")
        ui.api("POST", "/api/versions/fetch", 200, 60)
    with ui.case("Versions", "a release needs a GitHub repository", NO):
        ui.click("#versionList [onclick=\"releaseVersion('ui-v1')\"]")
        ui.api("POST", "/api/versions/ui-v1/release", None, 60)
    (paper / "after-version.tex").write_text("later\n", encoding="utf-8")
    with ui.case("Versions", "go back to a version"):
        ui.click("#versionList [onclick=\"restoreVersion('ui-v1')\"]")
        ui.toast("as in ui-v1", 60)
        assert not (paper / "after-version.tex").exists()

    settings(ui, "accounts")
    with ui.case("Accounts", "set up the LeafGit account"):
        ui.click("#btnAccountSetup")
        ui.has("#accountBadge", "leafgit-config", 30)
    with ui.case("Accounts", "sync the account"):
        ui.click("#btnAccountSync")
        ui.has("#accountResult", "Synced with", 60)
    with ui.case("Accounts", "stop using the account"):
        ui.click("#btnAccountOff")
        ui.has("#accountBadge", "Not set up")
    ui.click(ui.on("closeAuthModal()"))


@flow
def templates(ui: UI, paths: Paths) -> None:
    with ui.case("Templates", "list, and open the Overleaf Gallery"):
        settings(ui, "templates")  # in the case: the list may answer before the next line
        ui.api("GET", "/api/templates")
        ui.has("#templateList", "article (built-in)")
        ui.api("GET", "/api/remotes/options", 200, 60)
        with ui.page.context.expect_page() as opened:
            ui.click("#btnGallery")
        opened.value.close()
        ui.click("#btnGalleryRefresh")
        ui.api("GET", "/api/remotes/options", 200, 60)
    with ui.case("Templates", "save an Overleaf project as my template, then remove it"):
        ui.fill("#tplName", "ui-template")
        ui.until(
            lambda: ui.page.locator(f'#tplOverleaf option[value="{OL_ID}"]').count() == 1,
            "the project",
            30,
        )
        ui.page.select_option("#tplOverleaf", OL_ID)
        ui.click("#btnTemplateAdd")
        ui.toast("Added the template ui-template", 60)
        ui.has("#templateList", "ui-template (user)")
        ui.click('#templateList li:has-text("ui-template") button')
        ui.toast("Removed the template ui-template", 30)
    with ui.case("Templates", "create a paper from an Overleaf project"):
        ui.until(
            lambda: ui.page.locator(f'#tplOverleaf option[value="{OL_ID}"]').count() == 1,
            "the project",
            30,
        )
        ui.page.select_option("#tplOverleaf", OL_ID)
        ui.click("#btnTemplatePaper")
        ui.shown("#newProjectModal")
        ui.true(f"document.getElementById('npPick-overleaf').value === '{OL_ID}'", 60)
    with ui.case("Templates", "New Project links to the templates tab"):
        ui.click("#npGallery")
        ui.shown("#settings-templates")
    ui.click(ui.on("closeAuthModal()"))


@flow
def stale_merge(ui: UI, paths: Paths) -> None:
    side = paths["papers"] / "matrix-side"
    text = (side / "main.tex").read_text(encoding="utf-8")
    (side / "main.tex").write_text(text.replace("there.", "elsewhere."), encoding="utf-8")
    git(side, "commit", "-qam", "newer again")
    ui.home()
    with ui.case("Stale warning", "merge the newer version"):
        ui.shown("#staleTexBanner", 20)
        ui.click("#btnStaleMergeLatest")
        ui.api("POST", "/api/git/merge-branch", 200, 30)
        ui.until(lambda: "elsewhere." in (paths["paper"] / "main.tex").read_text("utf-8"), "merged")


@flow
def accounts_and_links(ui: UI, paths: Paths) -> None:
    with ui.case("Settings", "Accounts button and a click outside"):
        ui.click("#btnOpenAuthModal")
        ui.shown("#authModal")
        ui.page.mouse.click(5, 940)
        ui.gone("#authModal")
    for section in (
        "accounts",
        "paper",
        "projects",
        "remote",
        "sync",
        "agents",
        "appearance",
        "updates",
        "info",
    ):
        with ui.case("Settings", f"section {section}"):
            settings(ui, section)
            ui.shown(f"#settings-{section}")
    settings(ui, "accounts")
    for name in ("Overleaf", "NotebookLM"):
        with ui.case("Accounts", f"without the host's Firefox the {name} sign-in is off", NO):
            ui.until(lambda b=name: ui.page.locator(f"#btnLogin{b}").is_disabled(), "disabled")
    for service, label in (
        ("github", "Github"),
        ("overleaf", "Overleaf"),
        ("notebooklm", "NotebookLM"),
    ):
        if service == "github":
            with ui.case("Accounts", "sign in to GitHub by device code"):
                ui.click(f"#btnLogin{label}")
                ui.api("POST", "/api/auth/browser-login")
            continue
        with ui.case("Accounts", f"{service} sign-in that cannot start reports why", STUB):
            stub(ui, "**/api/host/status", {"bridge": True})
            ui.js("refreshHostBridgeStatus()")
            ui.click(f"#btnLogin{label}")
            ui.api("POST", "/api/auth/browser-login", None)
            ui.page.unroute("**/api/host/status")
    with ui.case("Accounts", "an empty cookie is refused", NO):
        ui.fill("#authOlCookieInput", "")
        ui.click("#btnSaveOverleafAuth")
        ui.toast("Paste your Overleaf session cookie")
    with ui.case("Accounts", "a bad cookie is refused", NO):
        ui.fill("#authOlCookieInput", "wrong")
        ui.click("#btnSaveOverleafAuth")
        ui.api("POST", "/api/auth/overleaf", None, 30)
    with ui.case("Accounts", "a good cookie is saved"):
        ui.fill("#authOlCookieInput", "good-cookie")
        ui.click("#btnSaveOverleafAuth")
        ui.toast("Overleaf cookie saved", 30)
    with ui.case("Accounts", "test connections"):
        ui.click("#btnTestAuth")
        ui.api("POST", "/api/auth/test", 200, 60)
        ui.until(lambda: ui.page.locator("#authTestResult").inner_text().strip(), "a result")
    with ui.case("Accounts", "disconnect GitHub"):
        ui.click(ui.on("disconnectGithubAuth()"))
        ui.api("DELETE", "/api/auth/github")

    settings(ui, "paper")
    row = "#linkRow-overleaf"
    with ui.case("Links", "link without choosing is refused", NO):
        ui.page.locator(f"{row} select").select_option("")
        ui.click(f'{row} button:has-text("Link & lock")')
        ui.toast("Choose one first")
    with ui.case("Links", "link and lock the chosen project"):
        ui.page.locator(f"{row} select").select_option(OL_ID)
        ui.click(f'{row} button:has-text("Link & lock")')
        ui.api("POST", "/api/links/overleaf")
        ui.shown(f'{row} button:has-text("Unlock")')
    with ui.case("Links", "unlock asks first; refusing keeps the lock", NO):
        ui.accept_dialogs = False
        ui.click(f'{row} button:has-text("Unlock")')
        ui.shown(f'{row} button:has-text("Unlock")')
        ui.accept_dialogs = True
    with ui.case("Links", "unlock after confirming"):
        ui.click(f'{row} button:has-text("Unlock")')
        ui.api("DELETE", "/api/links/overleaf/lock")
        ui.shown(f"{row} select")


@flow
def settings_projects(ui: UI, paths: Paths) -> None:
    papers = paths["papers"]
    settings(ui, "paper")
    with ui.case("Settings", "a late reload of the project list keeps the project picked there"):
        ui.true("document.getElementById('settingsProject').options.length > 1", 15)
        # Opening the section reloads the list; an answer that comes after the author picked
        # another project must not put the active one back, or Remove would take it (NC07).
        other = ui.js(
            """() => { const s = document.getElementById('settingsProject');
            return [...s.options].map(o => o.value).find(v => v !== s.value); }"""
        )
        assert other, "the sandbox has a second project"
        ui.js(
            """async (other) => {
              const real = window.fetch;
              let first = true;
              window.fetch = (url, opts) => {
                if (!String(url).endsWith('/api/projects') || (opts && opts.method) || !first)
                  return real(url, opts);
                first = false;
                return real(url, opts).then(r => new Promise(done => setTimeout(() => done(r), 800)));
              };
              try {
                const reload = loadProjectLinks();
                await new Promise(done => setTimeout(done, 50));
                const select = document.getElementById('settingsProject');
                select.value = other;
                select.dispatchEvent(new Event('change'));
                await reload;
              } finally {
                window.fetch = real;
              }
            }""",
            other,
        )
        ui.page.wait_for_timeout(300)
        ui.true(f"document.getElementById('settingsProject').value === {json.dumps(other)}")
    settings(ui, "projects")
    with ui.case("Settings projects", "add without name and folder is refused", NO):
        ui.click(ui.on("addProject()"))
        ui.toast("Enter a name and a folder")
    with ui.case("Settings projects", "add a folder that is not there is refused", NO):
        ui.fill("#newProjName", "ghost")
        ui.fill("#newProjPath", str(papers / "ghost"))
        ui.click(ui.on("addProject()"))
        ui.api("POST", "/api/projects", None)
    with ui.case("Settings projects", "add a repository"):
        ui.fill("#newProjName", "added")
        ui.fill("#newProjPath", str(papers / "unregistered"))
        ui.click(ui.on("addProject()"))
        ui.toast("Added project")
    settings(ui, "projects")
    with ui.case("Settings projects", "Browse… lists folders for the path field"):
        ui.fill("#newProjPath", str(papers))
        ui.click("#btnBrowseProjPath")
        ui.shown('#folderBrowser button:has-text("unregistered")')
        ui.click("#btnBrowseProjPath")
        ui.gone("#folderBrowser")
    with ui.case("Settings projects", "Open Project browses folders when no window can open"):
        ui.fill("#newProjPath", "")
        ui.fill("#newProjName", "")
        ui.click("#btnOpenProject")
        ui.shown("#folderBrowser button", 30)
    with ui.case("Settings projects", "walk into a folder and open a repository"):
        stub(
            ui,
            "**/api/host/folders**",
            {
                "path": str(papers),
                "parent": str(papers.parent),
                "git": False,
                "folders": [
                    {"name": "unregistered", "path": str(papers / "unregistered"), "git": True}
                ],
            },
        )
        ui.click('#folderBrowser [onclick^="browseFolders"]')
        ui.shown('#folderBrowser [onclick^="chooseFolder"]')
        ui.click('#folderBrowser [onclick^="chooseFolder"]')
        ui.api("POST", "/api/host/open-project")
        ui.page.unroute("**/api/host/folders**")
    ui.home()
    settings(ui, "projects")
    with ui.case("Settings projects", "+ New Project from settings"):
        ui.click(ui.on("closeAuthModal(); openNewProject()"))
        ui.shown("#newProjectModal")
        ui.gone("#authModal")
    ui.home()
    ui.click("#btnProjectPicker")
    ui.click('#projectPickerList button:has-text("matrix")')
    ui.has("#projectPickerName", "matrix")


@flow
def settings_remote(ui: UI, paths: Paths) -> None:
    settings(ui, "remote")
    with ui.case("Remote", "a scan with nothing says so"):
        ui.click("#btnScanHosts")
        ui.has("#scanResults", "Nothing found", 60)
    with ui.case("Remote", "use a found machine fills the form", STUB):
        stub(
            ui,
            "**/api/hosts/scan",
            {
                "found": [
                    {
                        "name": "pc.local",
                        "address": "100.64.0.2",
                        "network": "tailscale",
                        "os": "linux",
                        "online": True,
                        "ssh": "open",
                        "leafgit": "",
                        "user": "me",
                    }
                ]
            },
        )
        ui.click("#btnScanHosts")
        ui.click('#scanResults [onclick^="useFoundHost"]')
        ui.true("document.getElementById('hostAddress').value === '100.64.0.2'")
        ui.page.unroute("**/api/hosts/scan")
    with ui.case("Remote", "an address with spaces is refused", NO):
        ui.fill("#hostName", "pc")
        ui.fill("#hostAddress", "bad address")
        ui.fill("#hostUser", "me")
        ui.page.locator("#hostToolbox").press("Enter")
        ui.api("POST", "/api/hosts", None)
    with ui.case("Remote", "add a server"):
        ui.fill("#hostName", "pc")
        ui.fill("#hostAddress", "100.64.0.2")
        ui.fill("#hostUser", "me")
        ui.page.locator("#hostToolbox").press("Enter")
        ui.toast("Added")
        ui.has("#remoteList", "pc")
    with ui.case("Remote", "connect to a server that refuses SSH", NO):
        ui.click('#remoteList button:has-text("Connect")')
        ui.api("POST", "/api/hosts/pc/connect", None, 60)
    with ui.case("Remote", "disconnect a connected server", STUB):
        listed = ui.js("fetch('/api/hosts').then(r => r.json())")
        for host in listed["remotes"]:
            host.update(connected=True, url="http://127.0.0.1:1", version="0.0.1", error="")
        stub(ui, "**/api/hosts", listed)
        stub(ui, "**/api/hosts/pc/disconnect", {"ok": True})
        settings(ui, "accounts")
        settings(ui, "remote")
        ui.js("loadHosts()")
        ui.has("#remoteList", "0.0.1")
        ui.click('#remoteList button:has-text("Disconnect")')
        ui.api("POST", "/api/hosts/pc/disconnect")
        ui.page.unroute("**/api/hosts")
        ui.page.unroute("**/api/hosts/pc/disconnect")
        ui.js("loadHosts()")
    with ui.case("Remote", "New Project and Open Project can pick a server", STUB):
        listed = ui.js("fetch('/api/hosts').then(r => r.json())")
        for host in listed["remotes"]:
            host.update(connected=True, url="http://127.0.0.1:1", version="0.0.1", error="")
        stub(ui, "**/api/hosts", listed)
        ui.js("loadHosts()")
        ui.page.route(
            "http://127.0.0.1:1/**",
            lambda route: route.fulfill(status=200, content_type="text/html", body="<p>server</p>"),
        )
        settings(ui, "projects")
        ui.has("#opWhere", "Server: pc")
        ui.page.select_option("#opWhere", "pc")
        ui.until(lambda: "127.0.0.1:1" in ui.page.url and "dialog=open" in ui.page.url, "server")
        ui.home()
        ui.js("openNewProject()")
        ui.shown("#newProjectModal")
        ui.has("#npWhere", "Server: pc")
        ui.page.select_option("#npWhere", "pc")
        ui.until(lambda: "127.0.0.1:1" in ui.page.url and "dialog=new" in ui.page.url, "server")
        ui.page.unroute("http://127.0.0.1:1/**")
        ui.page.unroute("**/api/hosts")
        ui.home()
    with ui.case("Remote", "a server's pages open the requested dialog"):
        for dialog, shown in (("new", "#newProjectModal"), ("open", "#settings-projects")):
            ui.page.goto(f"{ui.url}/?dialog={dialog}", referer="http://127.0.0.1:1/")
            ui.shown(shown, 20)
            ui.home()
    with ui.case("Remote", "the Where list starts with this computer"):
        ui.js("openNewProject()")
        ui.shown("#newProjectModal")
        ui.has("#npWhere", "This computer")
        ui.click("#newProjectModal button:has-text('✕')")
    with ui.case("Remote", "remove asks first; refusing keeps it", NO):
        settings(ui, "accounts")
        settings(ui, "remote")
        ui.accept_dialogs = False
        ui.click('#remoteList button:has-text("Remove")')
        ui.has("#remoteList", "pc")
        ui.accept_dialogs = True
    with ui.case("Remote", "remove after confirming"):
        ui.click('#remoteList button:has-text("Remove")')
        ui.api("DELETE", "/api/hosts/pc")
        ui.has("#remoteList", "No servers yet")


@flow
def settings_rest(ui: UI, paths: Paths) -> None:
    settings(ui, "sync")
    with ui.case("Auto-sync", "start and stop the daemon"):
        ui.fill("#daemonInterval", "600")
        ui.click("#btnToggleDaemon")
        ui.api("POST", "/api/daemon/start")
        ui.has("#btnToggleDaemon", "Stop")
        ui.click("#btnToggleDaemon")
        ui.api("POST", "/api/daemon/stop")
        ui.has("#btnToggleDaemon", "Start")
    settings(ui, "agents")
    with ui.case("Agents", "save the node name and role"):
        ui.fill("#nodeName", "matrix-box")
        ui.page.locator("#nodeRole").select_option("secondary")
        ui.click("#btnSaveNode")
        ui.api("POST", "/api/system/node")
    with ui.case("Agents", "copy both MCP configs"):
        ui.until(lambda: "mcpServers" in ui.page.locator("#mcpConfigLocal").inner_text(), "config")
        ui.click(ui.on("copyTextToClipboard(document.getElementById('mcpConfigHttp')"))
        ui.toast("Copied MCP config")
        ui.click(ui.on("copyMcpConfig()"))
        ui.toast("Copied MCP JSON config")
    settings(ui, "appearance")
    with ui.case("Appearance", "switch the theme twice"):
        was = ui.js("document.documentElement.classList.contains('light')")
        for wanted in (not was, was):
            ui.click("#settings-appearance button")
            ui.true(
                f"document.documentElement.classList.contains('light') === {str(wanted).lower()}"
            )
    settings(ui, "updates")
    with ui.case("Updates", "outside an RPM install the check is off", NO):
        ui.until(lambda: ui.page.locator("#btnCheckUpdate").is_disabled(), "disabled")
    with ui.case("Updates", "checking without network reports it", STUB):
        real = ui.js("fetch('/api/system/update').then(r => r.json())")
        real["managed"] = True
        stub(ui, "**/api/system/update", real)
        ui.js("loadUpdateStatus()")
        ui.until(lambda: ui.page.locator("#btnCheckUpdate").is_enabled(), "enabled")
        ui.page.unroute("**/api/system/update")
        ui.click("#btnCheckUpdate")
        ui.api("POST", "/api/system/update/check", 200, 40)
    with ui.case("Updates", "copy the command (shown when an update exists)", STUB):
        ui.js("document.getElementById('updHow').classList.remove('hidden')")
        ui.click("#updHow button")
        ui.toast("Copied")
    settings(ui, "info")
    with ui.case("Info", "copy the system information"):
        ui.until(lambda: "LeafGit" in ui.page.locator("#systemInfo").inner_text(), "info", 30)
        ui.click("#btnCopyInfo")
        ui.until(lambda: "LeafGit" in ui.js("navigator.clipboard.readText()"), "clipboard")


@flow
def mcp_tab(ui: UI, paths: Paths) -> None:
    tab(ui, "Mcp")
    with ui.case("MCP tab", "the first tool is selected on arrival and runs"):
        name = ui.page.locator("#mcpSelectedToolName")
        ui.until(lambda: name.inner_text() != "Select an MCP tool", "a selected tool")
        ui.click("#btnRunMcpTool")
        ui.api("POST", "/api/mcp/call")
    with ui.case("MCP tab", "every tool can be selected", listener="MCP: tool list item"):
        items = ui.page.locator("#mcpToolList li")
        ui.until(lambda: items.count() > 50, "the tool list")
        for index in range(items.count()):
            items.nth(index).click()
            name = ui.page.locator("#mcpSelectedToolName").inner_text()
            assert name in items.nth(index).inner_text(), name
    ui.click('#mcpToolList li:has-text("list_projects")')
    with ui.case("MCP tab", "run a tool"):
        ui.fill("#mcpArgsInput", "{}")
        ui.click("#btnRunMcpTool")
        ui.has("#mcpToolOutput", "matrix")
    with ui.case("MCP tab", "invalid JSON is refused", NO):
        ui.fill("#mcpArgsInput", "{")
        ui.click("#btnRunMcpTool")
        ui.toast("Invalid JSON")


@flow
def references(ui: UI, paths: Paths) -> None:
    paper = paths["paper"]
    (paper / "extra.bib").write_text(
        "@misc{extra2020, title={Extra}, year={2020}}\n"
        "@misc{second2021, title={Second}, year={2021}}\n"
        "@misc{third2022, title={Third}, year={2022}}\n",
        "utf-8",
    )
    ui.home()
    tab(ui, "Bib")
    with ui.case("References", "choose another .bib file"):
        ui.page.locator("#bibFileSelect").select_option("extra.bib")
        ui.has("#bibCardList", "extra2020")
    with ui.case("References", "cards are numbered 1, 2, 3 in file order, also when filtered"):
        ui.has("#bibCardList", "third2022")
        ui.true(
            "[...document.querySelectorAll('#bibCardList [data-bib-no]')]"
            ".map(n => n.textContent.trim()).join(' ') === '1. 2. 3.'"
        )
        ui.fill("#bibFilterInput", "third")
        ui.until(
            lambda: ui.page.locator("#bibCardList [data-bib-no]").count() == 1, "filtered to one"
        )
        ui.true("document.querySelector('#bibCardList [data-bib-no]').textContent.trim() === '3.'")
        ui.fill("#bibFilterInput", "")
    with ui.case("References", "choose the .bib file back"):
        ui.page.locator("#bibFileSelect").select_option("refs.bib")
        ui.has("#bibCardList", "vaswani2017")
    with ui.case("References", "filter and refresh"):
        ui.fill("#bibFilterInput", "zzzz")
        ui.until(
            lambda: "vaswani2017" not in ui.page.locator("#bibCardList").inner_text(), "filtered"
        )
        ui.fill("#bibFilterInput", "")
        ui.click(ui.on("loadBibEntries()"))
        ui.has("#bibCardList", "vaswani2017")
    (paper / "empty.bib").write_text("", "utf-8")
    ui.click(ui.on("loadBibEntries()"))
    ui.page.locator("#bibFileSelect").select_option("empty.bib")
    ui.has("#bibDetailTitle", "No reference")
    for button, needs in (
        ("#btnBibSyncOne", "Select a reference first"),
        ("#btnBibDelete", "Select a reference first"),
        ("#btnBibReadPaper", "Select a reference first"),
    ):
        with ui.case("References", f"{button[4:]} without a selection is refused", NO):
            ui.click(button)
            ui.toast(needs)
    ui.page.locator("#bibFileSelect").select_option("refs.bib")
    ui.has("#bibCardList", "vaswani2017")
    with ui.case("References", "lock refs.bib: badge and button"):
        ui.click("#btnBibLock")
        ui.toast("is locked")
        ui.shown("#bibLockedBadge")
        ui.has("#btnBibLock", "Unlock")
        ui.api("GET", "/api/files", 200, 20)
    with ui.case("References", "a locked file has a lock icon in the file tree"):
        ui.true("document.querySelectorAll('#fileList [data-lock-icon]').length === 1")
        ui.true(
            "document.querySelector('#fileList [data-lock-icon]').closest('button').title === 'refs.bib'"
        )
    with ui.case("References", "the lock stays when the file is chosen again"):
        ui.page.locator("#bibFileSelect").select_option("extra.bib")
        ui.true("document.getElementById('bibLockedBadge').classList.contains('hidden')")
        ui.page.locator("#bibFileSelect").select_option("refs.bib")
        ui.true("!document.getElementById('bibLockedBadge').classList.contains('hidden')")
    with ui.case("References", "select a card and copy its key"):
        ui.click('[onclick^="selectBibByKey"]')
        ui.has("#bibDetailTitle", "Attention")
        ui.click('#bibCardList [onclick^="copyCiteKey"]')
        ui.toast("Copied")
        ui.click('#bibDetailLinks [onclick^="copyCiteKey"]')
        ui.toast("Copied")
    with ui.case("References", "a copy the browser refuses is not reported as copied", NO):
        ui.js(
            """() => { navigator.clipboard.writeText = () => Promise.reject(new Error('denied'));
            document.execCommand = () => false; }"""
        )
        ui.click('#bibCardList [onclick^="copyCiteKey"]')
        ui.toast("Could not copy")
        assert not any("Copied" in t for t in ui.toasts()), ui.toasts()
        ui.js("delete navigator.clipboard.writeText; delete document.execCommand")
    with ui.case("References", "links inside a card do not select it"):
        ui.page.locator('#bibCardList [onclick^="event.stopPropagation()"]').first.click()
    with ui.case("References", "save an edited entry"):
        raw = ui.page.locator("#bibRawEditor").input_value()
        ui.fill("#bibRawEditor", raw.replace("NeurIPS", "NIPS"))
        ui.click("#btnBibSaveEntry")
        ui.toast("Saved reference")
    with ui.case("References", "an empty editor is refused", NO):
        ui.fill("#bibRawEditor", "")
        ui.click("#btnBibSaveEntry")
        ui.toast("empty")
    with ui.case("References", "format locally"):
        ui.click("#btnBibFormatLocal")
        ui.toast("Normalized", 30)
    with ui.case("References", "Scholar normalise without network is refused", NO):
        ui.click("#btnBibNormalizeScholar")
        ui.api("POST", "/api/bib/normalize", None, 60)
    with ui.case("References", "enrich without network", NO):
        ui.click("#btnBibEnrich")
        ui.api("POST", "/api/bib/enrich", 200, 90)
    with ui.case("References", "verify citations"):
        ui.click("#btnBibVerify")
        ui.api("GET", "/api/bib/verify", 200, 60)
        ui.shown("#bibVerifyBox")
    with ui.case("References", "unlock refs.bib"):
        ui.click("#btnBibLock")
        ui.toast("is unlocked")
        ui.true("document.getElementById('bibLockedBadge').classList.contains('hidden')")
        ui.has("#btnBibLock", "Lock")
        ui.true("document.querySelectorAll('#fileList [data-lock-icon]').length === 0")
    with ui.case("References", "Scholar search needs a query", NO):
        ui.fill("#scholarQueryInput", "")
        ui.page.locator("#scholarQueryInput").press("Enter")
        ui.click("#btnScholarFetch")
        ui.toast("Enter a paper title")
    with ui.case("References", "Scholar search without network", NO):
        ui.fill("#scholarQueryInput", "attention")
        ui.click("#btnScholarFetch")
        ui.api("POST", "/api/bib/search", None, 60)
    ui.click('[onclick^="selectBibByKey"]')
    with ui.case("References", "read the paper without network"):
        ui.click("#btnBibReadPaper")
        ui.api("GET", "/api/bib/vaswani2017/read", 200, 60)
    with ui.case("References", "sync one entry without network", NO):
        ui.click("#btnBibSyncOne")
        ui.api("POST", "/api/bib/normalize", None, 60)
    with ui.case("References", "delete the selected entry"):
        ui.click("#btnBibDelete")
        ui.toast("Deleted")
        ui.until(lambda: "vaswani2017" not in (paper / "refs.bib").read_text("utf-8"), "removed")
    git(paper, "checkout", "-q", "--", "refs.bib")
    ui.click(ui.on("loadBibEntries()"))
    main_before = (paper / "main.tex").read_text("utf-8")
    with ui.case("References", "a reference's Paste Scholar BibTeX button opens the box for it"):
        ui.click('[onclick^="selectBibByKey"]')
        ui.click(ui.on("openBibPaste(selectedBibEntry, true)"))
        ui.shown("#bibPasteModal")
        ui.has("#bibPasteTitle", "Paste Scholar BibTeX for")
        ui.true(
            "document.getElementById('bibPasteScholarLink').href.startsWith('https://scholar.google.com/')"
        )
    with ui.case("References", "Paste clipboard fills the box, the ✕ and Close buttons close it"):
        ui.js("(text) => navigator.clipboard.writeText(text)", "@misc{clip2020, title={Clip}}")
        ui.click("#btnBibPasteClipboard")
        ui.true("document.getElementById('bibPasteText').value.includes('clip2020')")
        ui.click('#bibPasteModal header [onclick="closeBibPaste()"]')
        ui.gone("#bibPasteModal")
        ui.click("#btnBibPasteScholar")
        ui.shown("#bibPasteModal")
        ui.click('#bibPasteModal footer [onclick="closeBibPaste()"]')
        ui.gone("#bibPasteModal")
    with ui.case("References", "a paste with no BibTeX is refused", NO):
        ui.click("#btnBibPasteScholar")
        ui.shown("#bibPasteModal")
        ui.fill("#bibPasteText", "")
        ui.click("#btnBibPasteApply")
        ui.toast("Paste the BibTeX")
        ui.fill("#bibPasteText", "just words")
        ui.click("#btnBibPasteApply")
        ui.toast("No BibTeX entry")
    with ui.case("References", "Scholar BibTeX pasted replaces the entry and renames \\cite{}"):
        ui.fill(
            "#bibPasteText",
            "@inproceedings{vaswani2017attention,\n  title={Attention is all you need},\n"
            "  author={Vaswani, Ashish},\n  booktitle={NeurIPS},\n  year={2017}\n}\n",
        )
        ui.click("#btnBibPasteApply")
        ui.has("#bibPasteResult", "vaswani2017 → vaswani2017attention")
        ui.has("#bibCardList", "vaswani2017attention")
        ui.until(
            lambda: "\\cite{vaswani2017attention}" in (paper / "main.tex").read_text("utf-8"),
            "cite renamed",
        )
        ui.page.locator("#bibPasteText").press("Escape")
        ui.gone("#bibPasteModal")
    git(paper, "checkout", "-q", "--", "refs.bib")
    (paper / "main.tex").write_text(main_before, "utf-8")
    ui.click(ui.on("loadBibEntries()"))
    ui.has("#bibCardList", "vaswani2017")
    with ui.case("References", "Save with another paper's BibTeX keeps the selected entry", NO):
        ui.click('[data-bib-key="vaswani2017"]')
        ui.fill(
            "#bibRawEditor",
            "@article{devlin2019bert,\n  title={BERT: Pre-training of deep bidirectional"
            " transformers},\n  author={Devlin, Jacob},\n  year={2019}\n}\n",
        )
        ui.click("#btnBibSaveEntry")
        ui.toast("another paper")
        ui.has("#bibCardList", "devlin2019bert")
        assert "\\cite{vaswani2017}" in (paper / "main.tex").read_text("utf-8")
        assert "@article{vaswani2017," in (paper / "refs.bib").read_text("utf-8")
    git(paper, "checkout", "-q", "--", "refs.bib")
    ui.click(ui.on("loadBibEntries()"))
    ui.has("#bibCardList", "vaswani2017")
    with ui.case("References", "Save of a new key offers Sync \\cite{} with paper"):
        ui.page.locator("#chkBibSyncCiteKeys").uncheck()
        ui.click('[data-bib-key="vaswani2017"]')
        ui.fill(
            "#bibRawEditor",
            "@inproceedings{vaswani2017attention,\n  title={Attention is all you need},\n"
            "  author={Vaswani, Ashish},\n  booktitle={NeurIPS},\n  year={2017}\n}\n",
        )
        ui.click("#btnBibSaveEntry")
        ui.shown("#bibCiteSyncBox #btnBibCiteSyncApply")
        ui.has("#bibCiteSyncBox", "vaswani2017attention")
        assert "\\cite{vaswani2017}" in (paper / "main.tex").read_text("utf-8")
        ui.click("#btnBibCiteSyncApply")
        ui.toast("Updated")
        ui.until(
            lambda: "\\cite{vaswani2017attention}" in (paper / "main.tex").read_text("utf-8"),
            "cite replaced in the paper",
        )
        ui.gone("#bibCiteSyncBox")
        ui.page.locator("#chkBibSyncCiteKeys").check()
    with ui.case("References", "Sync \\cite{} with paper says when all keys are in the .bib"):
        ui.click("#btnBibSyncCites")
        ui.has("#bibCiteSyncBox", "Every")
        ui.click('#bibCiteSyncBox [onclick="closeCiteSync()"]')
        ui.gone("#bibCiteSyncBox")
    cited = (paper / "main.tex").read_text("utf-8")
    (paper / "main.tex").write_text(
        cited.replace(
            "\\end{document}", "\\cite{vaswani2017attentio} \\cite{nosuchkey123}\n\\end{document}"
        ),
        "utf-8",
    )
    with ui.case("References", "Sync \\cite{} offers a close key and names a missing one"):
        ui.click("#btnBibSyncCites")
        ui.has("#bibCiteSyncBox", "nosuchkey123")
        ui.shown('#bibCiteSyncBox select[data-cite-select="vaswani2017attentio"]')
        assert "\\cite{nosuchkey123}" in (paper / "main.tex").read_text("utf-8")
        ui.click('#bibCiteSyncBox div.justify-end [onclick="closeCiteSync()"]')
        ui.gone("#bibCiteSyncBox")
    with ui.case("References", "Sync \\cite{} replaces a ticked close key only"):
        ui.click("#btnBibSyncCites")
        ui.page.locator(
            '#bibCiteSyncBox input[data-cite-pick][data-cite-old="vaswani2017attentio"]'
        ).check()
        ui.click("#btnBibCiteSyncApply")
        ui.until(
            lambda: (
                "\\cite{vaswani2017attention}" in (paper / "main.tex").read_text("utf-8")
                and "\\cite{vaswani2017attentio}" not in (paper / "main.tex").read_text("utf-8")
            ),
            "the ticked close key replaced",
        )
        assert "\\cite{nosuchkey123}" in (paper / "main.tex").read_text("utf-8")
    git(paper, "checkout", "-q", "--", "refs.bib")
    (paper / "main.tex").write_text(main_before, "utf-8")
    (paper / ".leafgit" / "bib_renames.json").unlink(missing_ok=True)


REF_BIB = """@inproceedings{smith2024known,
  title={A Known Paper on Attention},
  author={Smith, Jane},
  booktitle={ICML},
  year={2024},
  doi={10.1234/known.1}
}

@misc{doe2023sparse,
  title={Sparse Routing in Transformers},
  author={Doe, John},
  year={2023}
}

@article{lee2022closed,
  title={A Paper behind a Paywall},
  author={Lee, Min},
  journal={IEEE Transactions on Tests},
  year={2022},
  doi={10.1109/closed.7}
}
"""


def checked_sentences(ui: UI, paper: Path, signed_in: Path) -> None:
    """The sentences that their paper does not support, in the References tab."""
    box = "#refClaimsBox"
    (paper / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n"
        "A wrong claim~\\cite{smith2024known}.\nIt is known~\\cite{doe2023sparse}.\n"
        "\\end{document}\n",
        "utf-8",
    )
    signed_in.unlink()
    with ui.case("Checked sentences", "signed out: the check says how to sign in", NO):
        ui.js("loadRefs()")
        ui.has("#btnRefCheck", "Check 2 sentences")
        ui.click("#btnRefCheck")
        ui.has("#refJobBox", "Sign in under Settings", 20)
        ui.gone(box)
        ui.click(ui.on("hideRefJobs()"))
        ui.gone("#refJobBox")
    signed_in.touch()
    with ui.case("Checked sentences", "NotebookLM finds the sentence its paper does not support"):
        ui.click("#btnRefCheck")
        ui.has(box, "1 to correct", 20)
        ui.has(box, "1 citation agrees with its paper")
        ui.has(box, "The number is 91.2")
        ui.gone("#btnRefCheck")
    with ui.case("Checked sentences", "the citation key shows the reference"):
        ui.click(f"{box} [data-claim] {ui.on('showBibCard(')}")
        ui.page.wait_for_function(
            "document.getElementById('bibRawEditor').value.includes('smith2024known')"
        )
    with ui.case("Checked sentences", "its place opens the line in the editor"):
        ui.click(f"{box} {ui.on('openCitation(')}")
        ui.has("#currentFileLabel", "main.tex")
        # The file changed on disk after the editor opened it.
        ui.page.wait_for_function(
            "(() => { const { state } = window.cmView, { from, to } = state.selection.main;"
            " return state.sliceDoc(from, to).startsWith('A wrong claim'); })()"
        )
        tab(ui, "Bib")
        ui.has(box, "1 to correct", 20)
    with ui.case("Checked sentences", "without a reason nothing is kept", NO):
        ui.click(f"{box} {ui.on('acceptRefClaim(')}")
        ui.page.wait_for_timeout(300)
        ui.has(box, "1 to correct")
    with ui.case("Checked sentences", "the author keeps a sentence, and takes that back"):
        ui.answer = "Table 2 says so"
        ui.click(f"{box} {ui.on('acceptRefClaim(')}")
        ui.has(box, "1 kept by you", 20)
        ui.answer = ""
        ui.click(f"{box} details[data-part='accepted'] summary")
        ui.has(box, "You kept it: Table 2 says so")
        ui.click(f"{box} {ui.on('acceptRefClaim(')}")
        ui.has(box, "1 to correct", 20)
    with ui.case("Checked sentences", "a corrected sentence is asked about again"):
        text = (paper / "main.tex").read_text("utf-8").replace("A wrong", "A true")
        (paper / "main.tex").write_text(text, "utf-8")
        ui.js("loadRefs()")
        ui.has("#btnRefCheck", "Check 1 sentence")
        ui.click("#btnRefCheck")
        ui.has(box, "2 citations agree with their papers", 20)
    with ui.case("Checked sentences", "a number that nobody cited is pointed out, no more"):
        text = text.replace("sparse}.", "sparse}. It takes 8 GB of memory.")
        (paper / "main.tex").write_text(text, "utf-8")
        ui.js("loadRefs()")
        ui.click("#btnRefCheck")
        ui.has(box, "1 to cite, unless the numbers are yours", 20)
        ui.click(f"{box} details[data-part='uncited'] summary")
        ui.has(box, "It takes 8 GB of memory.")
        ui.gone(f"{box} {ui.on('acceptRefClaim(')}")
    with ui.case("Checked sentences", "a sentence in the paper's words has to be written anew"):
        copied = (
            "It is good. The signal passes nine small gates in a row before it reaches the reader."
        )
        (paper / "main.tex").write_text(text.replace("It takes 8 GB of memory.", copied), "utf-8")
        ui.js("loadRefs()")
        ui.has("#btnRefCheck", "Check 1 sentence")
        ui.click("#btnRefCheck")
        ui.has(box, "The words of the paper", 20)
        ui.has(box, "keep the citation")


@flow
def reference_pdfs(ui: UI, paths: Paths) -> None:
    """PDFs of the references: `.ref/`, the import window, NotebookLM IDs."""
    paper, downloads = paths["paper"], paths["base"] / "downloads"
    notebooks = paths["base"] / "notebooks"
    bib, card = paper / "pdfs.bib", "#bibCardList"
    bib.write_text(REF_BIB, "utf-8")

    def pdf(name: str, title: str, **more: str) -> str:
        return str(pdf_paper(downloads / name, title, **more))

    def add(*files: str) -> None:
        with ui.page.expect_file_chooser() as chosen:
            ui.click("#btnRefAdd")
        chosen.value.set_files(list(files))

    def badge(key: str, wanted: str) -> None:
        ui.shown(f"{card} [data-bib-key='{key}'] [data-ref-status='{wanted}']", 20)

    ui.home()
    tab(ui, "Bib")
    ui.page.locator("#bibFileSelect").select_option("pdfs.bib")
    ui.has(card, "lee2022closed")
    with ui.case("Reference PDFs", "the bar counts the papers without a PDF"):
        ui.has("#btnRefPull", "Get 3 missing PDFs")
        ui.has("#refCounts", "3 no PDF")
        ui.has("#refCounts", "No NotebookLM notebook linked")
        badge("smith2024known", "no-pdf")
        ui.shown(f"{card} a:has-text('Get PDF')")
    with ui.case("Reference PDFs", "a PDF with the DOI of an entry is filed at once"):
        before = bib.read_text("utf-8")
        add(pdf("known.pdf", "A Known Paper on Attention", doi="10.1234/known.1"))
        badge("smith2024known", "pending-sync")
        ui.has(card, "PDF here")
        ui.gone("#refImportModal")
        assert (paper / ".ref" / "pdfs" / "smith2024known.pdf").is_file()
        assert bib.read_text("utf-8") == before
        assert ".ref" not in git(paper, "status", "--porcelain")
    with ui.case("Reference PDFs", "open the PDF"):
        kind = ui.js(
            "fetch('/api/refs/pdf?citekey=smith2024known').then(r => r.headers.get('content-type'))"
        )
        assert kind == "application/pdf", kind
        ui.click(f"{card} a[href^='/api/refs/pdf']")
        ui.has("#refPreviewTitle", "A Known Paper on Attention")
        ui.shown("#refPreviewPages [data-ref-page='1'] canvas", 20)
        ui.has("#refPreviewPage", "1 / 2")
        ui.gone("#bibInspector")
    with ui.case("Reference PDFs", "zoom the PDF, and open it in a new tab"):
        wide = "document.querySelector('[data-ref-page]').offsetWidth"
        before_zoom = ui.js(wide)
        ui.click("#refPreview [aria-label='Zoom in']")
        ui.true(f"{wide} > {before_zoom}")
        ui.click("#refPreview [aria-label='Zoom out']")
        ui.true(f"{wide} === {before_zoom}")
        ui.true("document.querySelector('#refPreviewOpen').href.includes('smith2024known')")
    with ui.case(
        "Reference PDFs", "the preview follows the selected paper; Close brings BibTeX back"
    ):
        ui.click(f"{card} [data-bib-key='lee2022closed']")
        ui.has("#refPreviewPages", "No PDF of this paper")
        ui.click("#btnRefPreviewClose")
        ui.gone("#refPreview")
        ui.true("document.getElementById('bibRawEditor').value.includes('lee2022closed')")
    with ui.case("Reference PDFs", "a PDF that is gone says so in the preview", NO):
        filed = paper / ".ref" / "pdfs" / "smith2024known.pdf"
        filed.rename(downloads / "away.pdf")
        ui.click(f"{card} [data-bib-key='smith2024known'] a[href^='/api/refs/pdf']")
        ui.has("#refPreviewPages", "Could not show the PDF")
        (downloads / "away.pdf").rename(filed)
        ui.click("#btnRefPreviewClose")
    with ui.case("References", "a missing citation opens its line, an unused reference its card"):
        (paper / "cites.tex").write_text(
            "One.\nTwo \\cite{ghost2020}.\n% \\cite{commented}\n", encoding="utf-8"
        )
        ui.click("#btnBibVerify")
        ui.has("#bibVerifyBox [data-missing-key='ghost2020']", "cites.tex:2")
        ui.gone("#bibVerifyBox [data-missing-key='commented']")
        ui.click("#bibVerifyBox [data-unused-key='doe2023sparse']")
        ui.has("#bibDetailTitle", "Sparse Routing")
        ui.click("#bibVerifyBox [data-missing-key='ghost2020'] button")
        ui.has("#currentFileLabel", "cites.tex")
        ui.true("cmView.state.doc.lineAt(cmView.state.selection.main.from).number === 2", 15)
        open_file(ui, "main.tex")
        (paper / "cites.tex").unlink()
        tab(ui, "Bib")
        ui.click("#bibVerifyBox [aria-label='Close']")
        ui.gone("#bibVerifyBox")
    with ui.case("Reference PDFs", "a PDF that matches by title is proposed, then accepted"):
        add(pdf("sparse.pdf", "Sparse Routing in Transformers"))
        ui.has("#refDraftNote", "Looks like the PDF of doe2023sparse")
        ui.gone("#refDraftForm")
        ui.click("#btnRefAccept")
        ui.gone("#refImportModal")
        badge("doe2023sparse", "pending-sync")
    new = pdf("new.pdf", "Unknown Work on Pruning")
    with ui.case("Reference PDFs", "an unknown PDF asks for its fields; form and BibTeX agree"):
        add(new)
        ui.has("#refDraftNote", "No official metadata")
        ui.true("document.getElementById('refField_title').value.includes('Pruning')")
        ui.page.locator("#refField_type").select_option("article")
        ui.fill("#refField_author", "Kim, Ana")
        ui.fill("#refField_venue", "Journal of Tests")
        ui.fill("#refField_year", "2025")
        ui.true("document.getElementById('refField_citekey').value === 'kim2025unknown'")
        ui.fill("#refField_citekey", "kim2025pruning")
        raw = ui.page.locator("#refRawBib").input_value()
        assert raw.startswith("@article{kim2025pruning,"), raw
        assert "journal={Journal of Tests}" in raw, raw
        ui.fill("#refRawBib", raw.replace("Kim, Ana", "Kim, Anna"))
        ui.true("document.getElementById('refField_author').value === 'Kim, Anna'")
    with ui.case("Reference PDFs", "broken BibTeX and a taken key are said while typing", NO):
        raw = ui.page.locator("#refRawBib").input_value()
        ui.fill("#refRawBib", "@article{broken")
        ui.has("#refRawError", "exactly one BibTeX entry")
        ui.true("document.getElementById('btnRefSaveChanges').disabled")
        ui.fill("#refRawBib", raw.replace("kim2025pruning", "smith2024known"))
        ui.has("#refRawError", "already in pdfs.bib")
        ui.fill("#refRawBib", raw)
        ui.gone("#refRawError")
    with ui.case("Reference PDFs", "Save Changes writes the entry and files the PDF"):
        ui.click("#btnRefSaveChanges")
        ui.gone("#refImportModal")
        badge("kim2025pruning", "pending-sync")
        assert "author={Kim, Anna}" in bib.read_text("utf-8")
    with ui.case("Reference PDFs", "the same paper again is a duplicate; its PDF can be replaced"):
        again = pdf("known-2.pdf", "A Known Paper on Attention", doi="10.1234/known.1", note="v2")
        add(again)
        ui.has("#refDraftList", "Duplicate")
        ui.has("#btnRefAccept", "Replace the PDF")
        ui.click("#btnRefAccept")
        ui.gone("#refImportModal")
        kept = (paper / ".ref" / "pdfs" / "smith2024known.pdf").read_bytes()
        assert kept == Path(again).read_bytes()
    with ui.case("Reference PDFs", "a file that is no PDF is refused with a reason", NO):
        fake = downloads / "page.pdf"
        fake.write_text("<html>Sign in to download</html>", "utf-8")
        add(str(fake))
        ui.has("#refDraftList", "Failed")
        ui.has("#refDraftNote", "not a PDF")
        ui.click('#refImportModal button[aria-label="Close"]')
        ui.gone("#refImportModal")
    with ui.case("Reference PDFs", "skip a PDF"):
        add(pdf("skip.pdf", "Another Unknown Work"))
        ui.shown("#refDraftForm")
        ui.click("#btnRefSkip")
        ui.api("DELETE", "/api/refs/draft/.*")
        ui.gone("#refImportModal")
    with ui.case(
        "Reference PDFs", "several found papers: Accept All Valid, the rest stays open", STUB
    ):
        # What Crossref would have answered; the matrix has no network.
        ui.js(
            """() => { const real = window.__realFetch = window.fetch;
            window.fetch = async (url, options) => {
              const answer = await real(url, options);
              if (!String(url).startsWith('/api/refs/draft?')) return answer;
              const draft = await answer.json(), title = draft.parsed_fields.title;
              if (title.includes('Verified')) {
                const key = 'found' + title.split(' ').pop();
                Object.assign(draft, {verified: true, source: 'crossref', warnings: [],
                  missing_fields: [], suggested_citekey: key,
                  raw_bibtex: `@misc{${key},\n  title={${title}},\n  year={2025}\n}`});
              }
              return new Response(JSON.stringify(draft), {status: 200});
            }; }"""
        )
        names = ("Verified Paper One", "Verified Paper Two", "A Strange Paper")
        add(*(pdf(f"many-{i}.pdf", title) for i, title in enumerate(names)))
        ui.has("#btnRefAcceptAll", "Accept All Valid (2)", 20)
        ui.click('#refDraftList [data-ref-draft="ready"] >> nth=1')
        ui.has("#refDraftNote", "Found on crossref")
        ui.click("#btnRefAcceptAll")
        ui.toast("2 saved")
        ui.has(card, "foundTwo")
        ui.has("#refDraftNote", "many-2.pdf")
        ui.page.keyboard.press("Escape")
        ui.gone("#refImportModal")
        ui.js("window.fetch = window.__realFetch")
    with ui.case("Reference PDFs", "without Save PDF only the entry is added"):
        add(pdf("entry-only.pdf", "Only the Entry Please"))
        ui.shown("#refDraftForm")
        ui.fill("#refField_citekey", "entryonly2025")
        ui.page.locator("#chkRefSavePdf").uncheck()
        ui.click("#btnRefSaveChanges")
        ui.gone("#refImportModal")
        badge("entryonly2025", "no-pdf")
        ui.js("document.getElementById('chkRefSavePdf').checked = true")
    with ui.case(
        "Reference PDFs",
        "drop PDFs on the tab",
        listener="references: dropping PDFs on the tab",
    ):
        data = list(Path(pdf("dropped.pdf", "Only the Entry Please", note="d")).read_bytes())
        ui.js(
            """bytes => { const dt = new DataTransfer(), tab = document.getElementById('tabBib');
            dt.items.add(new File([new Uint8Array(bytes)], 'dropped.pdf', {type: 'application/pdf'}));
            const fire = kind => tab.dispatchEvent(
              new DragEvent(kind, {dataTransfer: dt, bubbles: true, cancelable: true}));
            fire('dragover');
            window.__overlay = !document.getElementById('refDropOverlay').classList.contains('hidden');
            fire('drop'); }""",
            data,
        )
        ui.true("window.__overlay")
        ui.has("#refDraftNote", "Looks like the PDF of entryonly2025")
        ui.click("#btnRefAccept")
        badge("entryonly2025", "pending-sync")
    with ui.case("Reference PDFs", "a PDF copied into .ref/inbox/ waits for a click"):
        pdf_paper(paper / ".ref" / "inbox" / "mine.pdf", "A Paper behind a Paywall", note="own")
        ui.click(ui.on("loadBibEntries()"))
        ui.has("#btnRefInbox", "File 1 new PDF from .ref/")
        ui.click("#btnRefInbox")
        ui.has("#refDraftNote", "Looks like the PDF of lee2022closed")
        ui.click("#btnRefAccept")
        badge("lee2022closed", "pending-sync")
        assert not list((paper / ".ref" / "inbox").iterdir())
    with ui.case("Reference PDFs", "delete the PDF from this computer; the entry stays"):
        ui.click(f"{card} [data-bib-key='lee2022closed']")
        ui.click(ui.on("deleteRefPdf("))
        badge("lee2022closed", "no-pdf")
        assert "lee2022closed" in bib.read_text("utf-8")
    with ui.case("Reference PDFs", "get missing PDFs: one without a free copy names its publisher"):
        ui.click("#btnRefPull")
        ui.has("#refJobBox", "lee2022closed", 60)
        ui.shown('#refJobBox a[href="https://doi.org/10.1109/closed.7"]')
        ui.click(ui.on("hideRefJobs()"))
        ui.gone("#refJobBox")
    with ui.case("Reference PDFs", "unsaved BibTeX survives the refresh of the badges"):
        typed = ui.page.locator("#bibRawEditor").input_value() + "\n% mine"
        ui.fill("#bibRawEditor", typed)
        ui.js("loadRefs()")
        ui.page.wait_for_timeout(800)
        assert ui.page.locator("#bibRawEditor").input_value() == typed
    with ui.case("Reference PDFs", "stop a running download", STUB):
        real = ui.js("fetch('/api/refs?bib_file=pdfs.bib').then(r => r.json())")
        real["jobs"]["pull"] = {
            "kind": "pull",
            "started_at": "now",
            "running": True,
            "total": 9,
            "steps": [],
            "error": "",
        }
        stub(ui, "**/api/refs?**", real)
        ui.js("loadRefs()")
        ui.has("#refJobBox", "Fetching PDFs 0/9")
        ui.click("#btnRefStop")
        ui.api("POST", "/api/refs/stop/pull")
        ui.page.unroute("**/api/refs?**")

    # The notebook of the paper, with a web page of a paper and a source nobody can match.
    (notebooks / "signed-in").touch()
    sources = notebooks / "sources-nb-old.json"
    known_page = "https://doi.org/10.1234/known.1"
    sources.write_text(
        json.dumps(
            [
                {"id": "web-1", "title": "A Known Paper on Attention", "url": known_page},
                {"id": "odd-1", "title": "scan_0231.pdf"},
            ]
        ),
        "utf-8",
    )
    bound = ui.js(
        """fetch('/api/notebooklm/bind', {method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({notebook_id: 'nb-old', notebook_title: 'Reading'})})
        .then(r => r.status)"""
    )
    assert bound == 200, bound
    with ui.case("Reference PDFs", "opening the tab matches the notebook's sources by itself"):
        ui.click(ui.on("loadBibEntries()"))
        ui.has("#refCounts", "NotebookLM: Reading")
        ui.has("#refUnlinkedBox", "scan_0231.pdf", 20)
        assert len(json.loads(sources.read_text("utf-8"))) == 2  # nothing was uploaded
    with ui.case("Reference PDFs", "sync uploads the PDFs with their citekeys"):
        ui.click("#btnRefSync")
        for key in ("smith2024known", "doe2023sparse", "kim2025pruning", "foundOne"):
            badge(key, "synced")
        titles = [s["title"] for s in json.loads(sources.read_text("utf-8"))]
        assert "[smith2024known] A Known Paper on Attention" in titles, titles
        assert len(titles) == len(set(titles)), titles
        tracked = (paper / ".paper_materials" / "notebooklm_config.json").read_text("utf-8")
        assert '"cite_key": "smith2024known"' in tracked, tracked
    with ui.case("Reference PDFs", "the author says which paper a source is"):
        ui.click("#refUnlinkedBox summary")
        ui.page.locator('#refUnlinkedBox select[onchange^="linkRefSource"]').select_option(
            "lee2022closed"
        )
        ui.toast("Linked to lee2022closed")
        badge("lee2022closed", "remote-only")
        ui.gone("#refUnlinkedBox")
    with ui.case("Reference PDFs", "remove the web page of a paper whose PDF is uploaded"):
        ui.click(f"{card} [data-bib-key='smith2024known']")
        ui.click(ui.on("removeRefWebSource("))
        ui.toast("Web link removed")
        ids = [s["id"] for s in json.loads(sources.read_text("utf-8"))]
        assert "web-1" not in ids, ids
        badge("smith2024known", "synced")
    with ui.case("Reference PDFs", "an upload that fails says why on the badge", NO):
        (notebooks / "no-sources").touch()
        add(pdf("late.pdf", "Another Unknown Work", note="late"))
        ui.fill("#refField_citekey", "late2025")
        ui.click("#btnRefSaveChanges")
        badge("late2025", "pending-sync")
        ui.shown(f"{card} [data-ref-status='pending-sync'][title*='source add failed']", 20)
        (notebooks / "no-sources").unlink()
    checked_sentences(ui, paper, notebooks / "signed-in")
    (notebooks / "signed-in").unlink()
    git(paper, "clean", "-qfd", ".paper_materials")
    git(paper, "checkout", "-q", "--", ".")
    shutil.rmtree(paper / ".ref")
    bib.unlink()


@flow
def chat(ui: UI, paths: Paths) -> None:
    paper = paths["paper"]
    composer = "#chatComposerInput"

    # sent, answered and drawn: a message of a turn still on its way would be given back
    turn_over = (
        "!chatWaiting.has(selectedAgentSessionId) && !chatSending.has(selectedAgentSessionId)"
    )

    def send(text: str) -> None:
        # While a turn runs the send button is the Stop button: wait for the last one to end
        # (in CI a click right after a reply could stop that turn instead of sending).
        ui.true(turn_over, 40)
        ui.fill(composer, text)
        ui.click("#btnSendChatMessage")

    tab(ui, "Agents")
    ui.until(  # the chat that the tab opens by itself has arrived
        lambda: ui.js("!selectedAgentSessionId || Boolean(currentSessionUid)"), "the open chat"
    )
    for provider in ("agy", "codex", "claude"):
        with ui.case("Sessions", f"provider switch {provider} preserves session list"):
            ui.js(f"selectScannerModel('{provider}', '', 'Auto')")
            ui.true(f"document.getElementById('activeChatAgentSelect').value === '{provider}'")
    with ui.case("Model picker", "a model picked while the chat loads is kept (BH281)"):
        make = """async title => (await (await fetch('/api/agent/sessions', {method: 'POST',
          headers: {'Content-Type': 'application/json'}, body: JSON.stringify(
            {agent_name: 'claude', session_title: title, user_intent: 'x', agent_response_summary: 'y'})})).json()).id"""
        older = ui.js(make, "slow chat")
        newer = ui.js(make, "newer chat")
        ui.page.wait_for_timeout(700)  # the list that the new chats bring has arrived
        ui.js(f"selectAgentSession({newer})")
        ui.has("#agentDetailTitle", "newer chat")
        ui.js(  # read before the pick, answered after it
            """id => { const now = window.fetch; window.fastFetch = window.fastFetch || now;
              window.fetch = async (url, how) => { const answer = await now(url, how);
                if (!how && String(url).endsWith(`/api/agent/sessions/${id}`)) await new Promise(r => setTimeout(r, 1500));
                return answer; }; }""",
            older,
        )
        ui.js(f"() => {{ selectAgentSession({older}); }}")
        ui.page.wait_for_timeout(400)  # the server has answered with the model it had
        ui.js("selectScannerModel('codex', '', 'Auto')")
        ui.has("#agentDetailTitle", "slow chat")
        fast(ui)
        assert ui.js("document.getElementById('activeChatAgentSelect').value") == "codex"
        ui.js("selectScannerModel('claude', '', 'Auto')")
    with ui.case("Chat", "new chat"):
        ui.click("#btnNewAgentChat")
        ui.has("#agentDetailTitle", "New")
    prompts = ui.page.locator('#agentChatTimeline [onclick^="fillQuickPrompt"]')
    with ui.case("Chat", "each suggested prompt fills the composer"):
        ui.until(lambda: prompts.count() == 4, "four suggestions")
        for index in range(4):
            prompts.nth(index).click()
            ui.until(lambda: ui.page.locator(composer).input_value(), "filled")
            ui.fill(composer, "")
    with ui.case("Chat", "slash menu lists /leafgit-ask; picking fills the composer"):
        ui.fill(composer, "/")
        ui.shown('#slashCommandMenu [data-slash-cmd="/leafgit-ask"]')
        ui.click('#slashCommandMenu [data-slash-cmd="/leafgit-ask"]')
        ui.true("document.getElementById('chatComposerInput').value === '/leafgit-ask '")
    with ui.case("Chat", "the / button opens the menu; Escape closes it"):
        ui.fill(composer, "")
        ui.click("#btnSlashPalette")
        ui.shown("#slashCommandMenu")
        ui.page.locator(composer).press("Escape")
        ui.gone("#slashCommandMenu")
    with ui.case("Chat", "@ lists Core and Repo skills and filters as you type"):
        ui.fill(composer, "polish this @ieee-acad")
        ui.shown('#skillMenu [data-skill-pick="ieee-academic-style"]')
        ui.has("#skillMenu", "CORE")
        ui.gone('#skillMenu [data-skill-pick="acm_sigconf"]')
    with ui.case("Chat", "arrow keys move and Enter turns the match into a chip"):
        ui.page.locator(composer).press("ArrowDown")
        ui.page.locator(composer).press("ArrowUp")
        ui.page.locator(composer).press("Enter")
        ui.shown('#skillChipStrip [data-skill-chip="ieee-academic-style"][data-mode="once"]')
        ui.gone("#skillMenu")
        ui.true("document.getElementById('chatComposerInput').value === 'polish this '")
        ui.click('#skillChipStrip [data-skill-remove="ieee-academic-style"]')
        ui.gone('#skillChipStrip [data-skill-chip="ieee-academic-style"]')
        ui.fill(composer, "")
    with ui.case("Chat", "Skill auto shows what it picks, follows the text and stays on"):
        auto = "document.getElementById('btnSkillAuto').getAttribute('aria-checked')"
        assert ui.js(auto) == "false"
        ui.click("#btnSkillAuto")
        ui.true(f"{auto} === 'true'")
        ui.fill(composer, "vẽ sơ đồ kiến trúc hệ thống")
        ui.shown('#skillSuggestStrip [data-skill-auto="ieee-tikz-design-system"]')
        ui.fill(composer, "cảm ơn")
        ui.gone("#skillSuggestStrip [data-skill-auto]")
        ui.js(
            "fetch('/api/settings/ai').then(r => r.json()).then(d => { window.savedAuto = d.skill_auto; })"
        )
        ui.true("window.savedAuto === true")
        ui.click("#btnSkillAuto")
        ui.true(f"{auto} === 'false'")
        ui.fill(composer, "")
    with ui.case("Chat", "a skill is attached once; Escape closes the menu and typing stays"):
        ui.fill(composer, "@tikz")
        ui.shown("#skillMenu")
        ui.page.locator(composer).press("Escape")
        ui.gone("#skillMenu")
        ui.true("document.getElementById('chatComposerInput').value === '@tikz'")
        ui.fill(composer, "")
    with ui.case("Chat", "an @ that matches no skill opens nothing", NO):
        ui.fill(composer, "mail me @zzzzqq")
        ui.gone("#skillMenu")
        ui.fill(composer, "")
    with ui.case("Chat", "@ after typed text lists LeafGit skills anywhere in the message"):
        for typed in ("xin chào@ieee-acad", "polish this,@ieee-acad", "line one\n@ieee-acad"):
            ui.fill(composer, typed)
            ui.shown('#skillMenu [data-skill-pick="ieee-academic-style"]')
            ui.gone("#slashCommandMenu")
        ui.page.locator(composer).press("Enter")
        ui.shown('#skillChipStrip [data-skill-chip="ieee-academic-style"]')
        ui.true("document.getElementById('chatComposerInput').value === 'line one\\n'")
        ui.click('#skillChipStrip [data-skill-remove="ieee-academic-style"]')
        ui.fill(composer, "polish this @ieee-acad and more")
        ui.page.locator(composer).evaluate("el => el.setSelectionRange(22, 22)")
        ui.page.locator(composer).dispatch_event("input")
        ui.shown('#skillMenu [data-skill-pick="ieee-academic-style"]')
        ui.page.locator(composer).press("Enter")
        ui.true("document.getElementById('chatComposerInput').value === 'polish this and more'")
        ui.click('#skillChipStrip [data-skill-remove="ieee-academic-style"]')
        ui.fill(composer, "")
    with ui.case("Chat", "/ anywhere lists the agent's own skills, never LeafGit's (MN01)"):
        # The author's report: "hadhsh /" listed LeafGit's CORE skills instead of the agent's.
        for typed in ("hadhsh /", "xin chào/", "abc/", "line one\n/", "/"):
            ui.fill(composer, typed)
            ui.shown('#slashCommandMenu [data-agent-skill="academic-prose-guard"]')
            ui.has("#slashCommandMenu", "AGENT")
            ui.gone("#skillMenu")
            assert not ui.page.locator("#slashCommandMenu [data-skill-pick]").count(), typed
            menu = ui.page.locator("#slashCommandMenu").inner_text()
            assert "ieee-academic-style" not in menu, (typed, menu)
        # commands only at the very start, where the CLI reads them
        ui.fill(composer, "hadhsh /")
        ui.shown('#slashCommandMenu [data-agent-skill="academic-prose-guard"]')
        assert not ui.page.locator("#slashCommandMenu [data-slash-cmd]").count(), "commands"
        ui.fill(composer, "/")
        ui.shown('#slashCommandMenu [data-slash-cmd="/leafgit-ask"]')
        ui.fill(composer, "/leaf")
        ui.shown('#slashCommandMenu [data-slash-cmd="/leafgit-ask"]')
        assert not ui.page.locator("#slashCommandMenu [data-agent-skill]").count(), "skills"
        # a LeafGit skill name after / finds nothing: it is under @
        ui.fill(composer, "polish /ieee-acad")
        ui.gone("#slashCommandMenu")
        ui.gone("#skillMenu")
        # pick with Enter: `/name ` goes where the / was, the rest of the text stays
        ui.fill(composer, "polish /acad and more")
        ui.page.locator(composer).evaluate("el => el.setSelectionRange(12, 12)")
        ui.page.locator(composer).dispatch_event("input")
        ui.shown('#slashCommandMenu [data-agent-skill="academic-prose-guard"]')
        ui.page.locator(composer).press("Enter")
        ui.true(
            "document.getElementById('chatComposerInput').value"
            " === 'polish /academic-prose-guard and more'"
        )
        ui.gone("#slashCommandMenu")
        # pick with a click, right after a word
        ui.fill(composer, "hadhsh/pap")
        ui.click('#slashCommandMenu [data-agent-skill="paper-workflow-orchestrator"]')
        ui.true(
            "document.getElementById('chatComposerInput').value"
            " === 'hadhsh /paper-workflow-orchestrator '"
        )
        ui.page.locator(composer).press("Escape")
        ui.fill(composer, "")
    with ui.case("Chat", "the / menu follows the agent picked for the chat"):
        before = ui.js("document.getElementById('activeChatAgentSelect').value")
        for agent, own, other in (
            ("codex", "codex-review-helper", "academic-prose-guard"),
            ("agy", "agy-figure-helper", "codex-review-helper"),
            ("claude", "academic-prose-guard", "agy-figure-helper"),
        ):
            ui.js(f"syncModelPickerDisplay('{agent}', '')")
            ui.fill(composer, "hadhsh /")
            ui.shown(f'#slashCommandMenu [data-agent-skill="{own}"]')
            assert not ui.page.locator(f'#slashCommandMenu [data-agent-skill="{other}"]').count()
            ui.page.locator(composer).press("Escape")
        ui.js(f"syncModelPickerDisplay({json.dumps(before)}, '')")
        ui.fill(composer, "")
    with ui.case("Chat", "a skill menu opened right after leaving the box stays open"):
        # The box closes its menu 150 ms after it loses focus; an author back in it by then
        # (a click on a chip's ×, then `abc@`) keeps the menu they opened.
        ui.js(
            "() => { const c = document.getElementById('chatComposerInput'); c.focus(); c.blur(); }"
        )
        ui.fill(composer, "abc@")
        ui.page.wait_for_timeout(400)
        ui.shown("#skillMenu [data-skill-pick]", 1)
        ui.page.locator(composer).press("Escape")
        ui.fill(composer, "")
    with ui.case("Chat", "a / in a path, and/or or an e-mail address opens nothing", NO):
        for typed in ("see sections/intro", "and/or", "mail a@gmail.com"):
            ui.fill(composer, typed)
            ui.gone("#skillMenu")
            ui.gone("#slashCommandMenu")
        ui.fill(composer, "")
    with ui.case("Chat", "an old skill name finds its new skill"):
        ui.fill(composer, "@tikz_diagram")
        ui.shown('#skillMenu [data-skill-pick="ieee-tikz-design-system"]')
        ui.click('#skillMenu [data-skill-pick="ieee-tikz-design-system"]')
        ui.shown('#skillChipStrip [data-skill-chip="ieee-tikz-design-system"]')
    with ui.case("Chat", "a chip can be pinned and removed"):
        ui.click('#skillChipStrip [data-skill-pin="ieee-tikz-design-system"]')
        ui.shown('#skillChipStrip [data-skill-chip="ieee-tikz-design-system"][data-mode="pinned"]')
        ui.click('#skillChipStrip [data-skill-remove="ieee-tikz-design-system"]')
        ui.gone('#skillChipStrip [data-skill-chip="ieee-tikz-design-system"]')
    with ui.case("Chat", "the stage suggests skills; one click attaches one"):
        ui.shown("#skillSuggestStrip [data-skill-suggest]", 15)
        ui.click("#skillSuggestStrip [data-skill-suggest]")
        ui.shown("#skillChipStrip [data-skill-chip]")
        ui.gone("#skillSuggestStrip")
        ui.click("#skillChipStrip [data-skill-remove]")
    with ui.case("Chat", "more than two skills on a local model warn without blocking"):
        ui.js("selectScannerModel('ollama', '', 'Auto')")
        for name in ("ieee-academic-style", "ieee-math-notation", "ieee-abstract-craft"):
            ui.js(f"attachSkillChip('{name}', 'once')")
        ui.shown("#skillWarning", 10)
        ui.js("selectScannerModel('claude', '', 'Auto')")
        ui.gone("#skillWarning", 10)
        for name in ("ieee-academic-style", "ieee-math-notation", "ieee-abstract-craft"):
            ui.js(f"removeSkillChip('{name}')")
    with ui.case("Chat", "a skill deleted since it was pinned is dropped before sending", NO):
        ui.js("composerSkills = [{ id: 'ghost-skill', mode: 'pinned' }]; renderSkillChips()")
        before = len(ui.responses)
        send("/leafgit-ask what is this?")
        ui.toast("no longer exists")
        assert not [
            r for r in ui.responses[before:] if r[:2] == ("POST", "/api/remote-sync/dispatch")
        ]
        ui.until(lambda: not ui.js("composerSkills.length"), "chip dropped")
        ui.fill(composer, "")
    with ui.case("Chat", "a skill is sent once and logged in the Execution Stream"):
        ui.js("attachSkillChip('ieee-academic-style', 'once')")
        ui.shown('#skillChipStrip [data-skill-chip="ieee-academic-style"]')
        ui.mark = len(ui.responses)
        send("/leafgit-ask what is the title?")
        ui.api("POST", "/api/remote-sync/dispatch", 200, 30)
        ui.gone("#skillChipStrip [data-skill-chip]", 15)
        ui.until(
            lambda: ui.js(
                "(async () => { await loadAgentProcesses(); return document.getElementById('liveProcessFeed').textContent.includes('skill_injected'); })()"
            ),
            "logged",
            20,
        )
        ui.has("#liveProcessFeed", "ieee-academic-style (once)")
    with ui.case("Chat", "a pinned skill stays for the next message"):
        ui.js("attachSkillChip('ieee-math-notation', 'pinned')")
        ui.shown('#skillChipStrip [data-skill-chip="ieee-math-notation"][data-mode="pinned"]')
        send("/leafgit-ask and the abstract?")
        ui.api("POST", "/api/remote-sync/dispatch", 200, 30)
        ui.shown('#skillChipStrip [data-skill-chip="ieee-math-notation"]')
        ui.click('#skillChipStrip [data-skill-remove="ieee-math-notation"]')
        ui.fill(composer, "")
    # --- `?` review items and `!` tickets: chips for one message, read live by the agent ---
    from leafgit.issues import IssueStore
    from leafgit.reviews_manager import ReviewsManager

    kept = paper.with_name("kept-reviews")
    moved = []
    for folder in (paper / ".paper_materials" / "reviews", paper / ".agents" / "issues"):
        if folder.exists():
            moved.append((folder, folder.rename(kept.with_name(f"kept-{folder.name}"))))
    with ui.case("Chat", "a bare ? or ! says why there is nothing to list", NO):
        for sign, words in (("?", "no reviews yet"), ("now !", "no revision tickets yet")):
            ui.fill(composer, sign)
            ui.has("#refMenu", words)
            ui.page.locator(composer).press("Escape")
            ui.gone("#refMenu")
        ui.true("document.getElementById('chatComposerInput').value === 'now !'")
    with ui.case("Chat", "a review that was not read into comments is named, and opened"):
        ReviewsManager(paper).save_review("chatref.md", "1. Not read yet by anyone.\n")
        ui.fill(composer, "?")
        ui.has("#refMenu", "1 review is not read into comments yet")
        ui.click("#refMenu [data-ref-hint] button")
        ui.shown("#reviewRoundList")
        ui.gone("#refMenu")
        ui.js("switchTab('agents')")
        ui.fill(composer, "")
    for folder in (paper / ".paper_materials" / "reviews", paper / ".agents" / "issues"):
        shutil.rmtree(folder, ignore_errors=True)
    for folder, copy in moved:
        copy.rename(folder)
    ReviewsManager(paper).save_review(
        "chatref.md",
        "1. The proof of Theorem 1 has a gap that needs the Lipschitz assumption.\n"
        "2. Figure 2 is hard to read in grayscale.\n",
    )
    ReviewsManager(paper).parse_review_markdown("chatref.md")
    ticket = (
        IssueStore(paper)
        .create(
            "Reviewer 2 - Comment 4", "figure", "main.tex#L3", "Please fix the legend of Figure 2."
        )
        .id
    )
    ref_strip, ref_menu = "#refChipStrip", "#refMenu"
    with ui.case("Chat", "? lists the review items and picking one adds a chip"):
        ui.fill(composer, "please handle ?")
        ui.shown(f'{ref_menu} [data-ref-pick="CHATREF-C1"]')
        ui.has(ref_menu, "CHATREF")
        ui.has(ref_menu, "Lipschitz")
        ui.shown(f'{ref_menu} [data-ref-pick="CHATREF-C2"]')
        ui.click(f'{ref_menu} [data-ref-pick="CHATREF-C2"]')
        ui.shown(f'{ref_strip} [data-ref-chip="CHATREF-C2"][data-kind="review"]')
        ui.has(ref_strip, "💬 CHATREF-C2")
        ui.gone(ref_menu)
        ui.true("document.getElementById('chatComposerInput').value === 'please handle '")
    with ui.case("Chat", "a comment that was cut in parts is attached by its id, too"):
        parts = ["The proof of Theorem 1 has a gap", "that needs the Lipschitz assumption."]
        ReviewsManager(paper).split_item("chatref.md", "CHATREF-C1", parts)
        ui.fill(composer, "and ?chatref-c1b ")
        ui.shown(f'{ref_strip} [data-ref-chip="CHATREF-C1b"]')
        ui.click(f'{ref_strip} [data-ref-remove="CHATREF-C1b"]')
        (paper / ".paper_materials" / "reviews" / "chatref_matrix.json").unlink()
        ReviewsManager(paper).parse_review_markdown("chatref.md")
    with ui.case("Chat", "the ✕ on a chip removes it"):
        ui.click(f'{ref_strip} [data-ref-remove="CHATREF-C2"]')
        ui.gone(f"{ref_strip} [data-ref-chip]")
        ui.fill(composer, "")
    with ui.case("Chat", "? filters by words of the comment; arrows and Enter pick"):
        ui.fill(composer, "?lipschitz")
        ui.shown(f'{ref_menu} [data-ref-pick="CHATREF-C1"]')
        ui.gone(f'{ref_menu} [data-ref-pick="CHATREF-C2"]')
        ui.fill(composer, "?chatref")
        ui.shown(f'{ref_menu} [data-ref-pick="CHATREF-C2"]')
        ui.page.locator(composer).press("ArrowDown")
        ui.page.locator(composer).press("ArrowUp")
        ui.page.locator(composer).press("ArrowDown")
        ui.page.locator(composer).press("Enter")
        ui.shown(f'{ref_strip} [data-ref-chip="CHATREF-C2"]')
        ui.true("document.getElementById('chatComposerInput').value === ''")
        ui.click(f'{ref_strip} [data-ref-remove="CHATREF-C2"]')
    with ui.case("Chat", "! lists the tickets and picking one adds a chip"):
        ui.fill(composer, "now !")
        ui.shown(f'{ref_menu} [data-ref-pick="{ticket}"]')
        ui.has(ref_menu, "Please fix the legend")
        ui.click(f'{ref_menu} [data-ref-pick="{ticket}"]')
        ui.shown(f'{ref_strip} [data-ref-chip="{ticket}"][data-kind="ticket"]')
        ui.has(ref_strip, f"🎫 {ticket}")
        ui.true("document.getElementById('chatComposerInput').value === 'now '")
        ui.click(f'{ref_strip} [data-ref-remove="{ticket}"]')
        ui.fill(composer, "")
    with ui.case("Chat", "Escape closes the ref menu and the typing stays"):
        ui.fill(composer, "!")
        ui.shown(ref_menu)
        ui.page.locator(composer).press("Escape")
        ui.gone(ref_menu)
        ui.true("document.getElementById('chatComposerInput').value === '!'")
        ui.fill(composer, "")
    with ui.case("Chat", "a ? or ! right after a word, or matching nothing, opens nothing", NO):
        for typed in ("sao vậy?", "Hi!", "a?b", "x!REV", "!=", "a != b", "!zzzzqqq", "?zzzzqqq"):
            ui.fill(composer, typed)
            ui.page.wait_for_timeout(250)
            ui.gone(ref_menu)
        ui.fill(composer, "")
        ui.true("composerRefs.length === 0")
    with ui.case("Chat", "a typed full id and a space becomes a chip"):
        ui.fill(composer, "look at !" + ticket + " ")
        ui.shown(f'{ref_strip} [data-ref-chip="{ticket}"]')
        ui.true("document.getElementById('chatComposerInput').value === 'look at '")
        ui.fill(composer, "and ?chatref-c1 ")
        ui.shown(f'{ref_strip} [data-ref-chip="CHATREF-C1"]')
        ui.true("document.getElementById('chatComposerInput').value === 'and '")
        ui.click(f'{ref_strip} [data-ref-remove="CHATREF-C1"]')
        ui.click(f'{ref_strip} [data-ref-remove="{ticket}"]')
        ui.fill(composer, "")
    with ui.case("Chat", "an id the paper does not have stays as text", NO):
        ui.fill(composer, "!REV-777 ")
        ui.page.wait_for_timeout(300)
        ui.true(
            "composerRefs.length === 0 && document.getElementById('chatComposerInput').value === '!REV-777 '"
        )
        ui.fill(composer, "")
    with ui.case("Chat", "the ref menu, its chips and the skill menu do not overlap the composer"):
        for width, height in ((1366, 768), (390, 844)):
            ui.page.set_viewport_size({"width": width, "height": height})
            ui.js(
                f"attachRefChip('ticket', {json.dumps(ticket)}); attachRefChip('review', 'CHATREF-C1')"
            )
            ui.fill(composer, "now ?")
            ui.shown(f'{ref_menu} [data-ref-pick="CHATREF-C2"]')
            boxes = ui.js(
                "(() => { const r = id => document.getElementById(id).getBoundingClientRect();"
                " const m = r('refMenu'), c = r('chatComposerInput'), s = r('refChipStrip');"
                " const doc = document.documentElement;"
                " return { menuBottom: m.bottom, composerTop: c.top, stripBottom: s.bottom,"
                " stripOk: s.right <= doc.clientWidth + 1 && s.left >= -1, menuOk: m.left >= -1 && m.right <= doc.clientWidth + 1,"
                " skillHidden: document.getElementById('skillMenu').classList.contains('hidden'),"
                " slashHidden: document.getElementById('slashCommandMenu').classList.contains('hidden'),"
                " sideways: doc.scrollWidth > doc.clientWidth + 1 }; })()"
            )
            assert boxes["menuBottom"] <= boxes["composerTop"] + 1, (width, boxes)
            assert boxes["stripBottom"] <= boxes["composerTop"] + 1, (width, boxes)
            assert boxes["stripOk"] and boxes["menuOk"], (width, boxes)
            assert boxes["skillHidden"] and boxes["slashHidden"], (width, boxes)
            assert not boxes["sideways"], (width, boxes)
            ui.page.locator(composer).press("Escape")
            ui.js("clearRefChips()")
            ui.fill(composer, "")
        ui.page.set_viewport_size({"width": 1600, "height": 950})
    with ui.case("Chat", "Enter after a bare ? at the end of a message sends it, not a pick"):
        ui.true("!chatWaiting.has(selectedAgentSessionId)", 40)
        ui.fill(composer, "/leafgit-ask is this clear ?")
        ui.shown(ref_menu)
        ui.mark = len(ui.responses)
        ui.page.locator(composer).press("Enter")
        ui.api("POST", "/api/remote-sync/dispatch")
        ui.true("composerRefs.length === 0")
        ui.gone(ref_menu)
    with ui.case("Chat", "the dispatch carries the refs, the saved message shows the chips"):
        ui.true("!chatWaiting.has(selectedAgentSessionId)", 40)
        seen: list[str] = []

        def listen(request: Any) -> None:
            if request.url.endswith("/api/remote-sync/dispatch"):
                seen.append(request.post_data or "")

        ui.page.on("request", listen)
        ui.fill(composer, "!" + ticket + " ")
        ui.shown(f'{ref_strip} [data-ref-chip="{ticket}"]')
        ui.fill(composer, "/leafgit-ask what is wanted? ?CHATREF-C1 ")
        ui.shown(f'{ref_strip} [data-ref-chip="CHATREF-C1"]')
        ui.mark = len(ui.responses)
        ui.click("#btnSendChatMessage")
        ui.api("POST", "/api/remote-sync/dispatch", 200, 30)
        ui.page.remove_listener("request", listen)
        refs = json.loads(seen[-1])["refs"]
        assert refs == [{"kind": "ticket", "id": ticket}, {"kind": "review", "id": "CHATREF-C1"}], (
            seen
        )
        ui.gone(f"{ref_strip} [data-ref-chip]", 15)
        ui.has("#agentChatTimeline", f"🎫 {ticket}", 20)
        ui.has("#agentChatTimeline", "💬 CHATREF-C1")
        ui.has("#agentChatTimeline", "Reply from the fake agent", 40)
    with ui.case("Chat", "a chip alone, without words, still sends"):
        ui.true("!chatWaiting.has(selectedAgentSessionId)", 40)
        ui.js(f"attachRefChip('ticket', {json.dumps(ticket)})")
        ui.fill(composer, "")
        ui.mark = len(ui.responses)
        ui.click("#btnSendChatMessage")
        ui.api("POST", "/api/remote-sync/dispatch", 200, 30)
        ui.gone(f"{ref_strip} [data-ref-chip]", 15)
    ui.true("!chatWaiting.has(selectedAgentSessionId)", 40)
    (paper / ".paper_materials" / "reviews" / "chatref.md").unlink()
    (paper / ".paper_materials" / "reviews" / "chatref_matrix.json").unlink()
    IssueStore(paper).path(ticket).unlink()
    with ui.case("Chat", "an empty message does nothing", NO):
        before = len(ui.responses)
        send("")
        ui.page.wait_for_timeout(500)
        # the preview of Skill auto asks on a timer of its own
        posts = [r for r in ui.responses[before:] if r[0] == "POST" and r[1] != "/api/skills/auto"]
        assert not posts, posts
    with ui.case("Chat", "a question is answered and changes nothing"):
        head = (paper / "main.tex").read_bytes()
        send("What is this paper about?")
        ui.api("POST", "/api/remote-sync/dispatch", 200, 30)  # its own turn, not an older reply
        ui.has("#agentChatTimeline", "Reply from the fake agent", 40)
        assert (paper / "main.tex").read_bytes() == head
    with ui.case("Chat", "Enter sends /leafgit-ask", listener="chat: Enter sends"):
        ui.true(turn_over, 40)  # Enter would stop a running turn
        ui.fill(composer, "/leafgit-ask and the title?")
        ui.page.locator(composer).press("Enter")
        ui.api("POST", "/api/remote-sync/dispatch")
        ui.until(
            lambda: (
                ui.page.locator("#agentChatTimeline")
                .inner_text()
                .count("Reply from the fake agent")
                >= 2
            ),
            "reply",
            40,
        )
    with ui.case("Chat", "an agent turn shows what changed and keeps unsaved typing"):
        ui.js("window.setEditorValue(window.getEditorValue() + '% unsaved before fix\\n')")
        send("add a comment")
        ui.shown('[onclick^="undoChatChange"]', 40)
        ui.has("#agentChatTimeline", "main.tex")
        main_text = (paper / "main.tex").read_text("utf-8")
        assert "% unsaved before fix" in main_text
        assert "fixed by fake agent" not in main_text  # Protect main kept main checkout clean
        wt_candidates = sorted((paper / ".leafgit" / "worktrees").glob("chat-*/main.tex"))
        assert wt_candidates, "expected auto-created chat worktree under .leafgit/worktrees/"
        wt_main = wt_candidates[-1]
        wt_text = wt_main.read_text("utf-8")
        assert "fixed by fake agent" in wt_text
    with ui.case("Chat", "Undo puts the file back"):
        ui.click('[onclick^="undoChatChange"]')
        ui.toast("Undone")
        ui.until(lambda: "fixed by fake agent" not in wt_main.read_text("utf-8"), "undone")
    with ui.case(
        "Chat", "an edit shows as a live step with its diff, and the saved message keeps it"
    ):
        sid = ui.js("selectedAgentSessionId")
        send("live edit please")
        step = "#chatLiveToolsList [data-step-edit]"
        ui.shown("#chatLiveToolsList", 30)
        ui.has("#chatLiveToolsList", "Edit · main.tex", 30)  # while it runs, with its name
        ui.has(step, "+1", 30)  # the diff arrives as the file changes, before the turn ends
        ui.has(f"{step} [data-step-diff]", "% live edit by fake agent", 10)
        ui.true("chatWaiting.has(selectedAgentSessionId)")  # the turn is still running
        ui.shown(f"{step} [data-step-diff]")  # the latest edit is open
        ui.has("#agentChatTimeline", "Edited main.tex live.", 40)
        ui.true("!chatWaiting.has(selectedAgentSessionId)", 40)
        ui.home()
        tab(ui, "Agents")
        ui.js("sid => selectAgentSession(sid)", sid)
        ui.js("selectScannerModel('claude', '', 'Auto')")  # what the page forgot with the reload
        ui.has("#agentChatTimeline", "Model Process", 20)
        ui.js(
            "() => document.querySelectorAll('#agentChatTimeline details').forEach(d => d.open = true)"
        )
        ui.has("#agentChatTimeline [data-step-edit]", "Edit · main.tex", 20)
        ui.has("#agentChatTimeline [data-step-diff]", "% live edit by fake agent", 20)
        ui.shown('#agentChatTimeline [data-open-file="main.tex"]')
    with ui.case("Chat", "/leafgit-ask without words is refused", NO):
        send("/leafgit-ask")
        ui.has("#agentChatTimeline", "Write what you want", 40)
    with ui.case("Chat", "/remote-control opens the terminal and shows the link"):
        send("/remote-control")
        ui.has("#terminalStatus", "Open on claude.ai", 40)
        ui.has("#agentDetailLinks", "Open on claude.ai", 20)
        ui.click("#btnSessionViewChat")
    with ui.case("Chat", "the chat waits while the terminal holds the session", NO):
        ui.js(
            "() => { window.__confirm = window.confirm; window.confirm = text =>"
            " text.includes('Close that terminal') ? false : window.__confirm(text); }"
        )
        send("hello")
        ui.click("#btnSessionViewTerminal")
        ui.has("#terminalStatus", "open in the CLI Terminal", 20)
        ui.click("#btnSessionViewChat")
    with ui.case("Chat", "closing that terminal sends the message in the chat"):
        ui.js("() => { window.confirm = window.__confirm; }")
        send("hello again")
        ui.api("DELETE", "/api/pty/sessions/native_claude_.*")
        ui.has("#agentChatTimeline", "Reply from the fake agent", 40)
    with ui.case("Chat", "picking a terminal command in the menu runs it in the terminal"):
        ui.fill("#chatComposerInput", "/mod")
        ui.click('#slashCommandMenu [data-slash-cmd="/model"]')
        ui.has("#terminalStatus", "Sent /model", 40)
        ui.until(
            lambda: ui.page.locator("#chatComposerInput").input_value() == "", "composer empty"
        )
        ui.click(ui.on("killPty()"))
        ui.click("#btnSessionViewChat")
    with ui.case("Chat", "a terminal left waiting gives its session back without asking"):
        ui.js("document.getElementById('terminalStatus').textContent = ''")  # of the last case
        ui.fill(composer, "/mod")
        ui.click('#slashCommandMenu [data-slash-cmd="/model"]')
        ui.has("#terminalStatus", "Sent /model", 40)
        ui.click("#btnSessionViewChat")
        asked_before = len(ui.dialogs)
        send("after the terminal")
        ui.has("#agentChatTimeline", "after the terminal", 20)
        ui.true("!chatWaiting.has(selectedAgentSessionId)", 40)
        assert ui.dialogs[asked_before:] == [], ui.dialogs[asked_before:]
        ui.shown("#agentChatTimeline")
        listed = ui.js("fetch('/api/pty/sessions').then(r => r.json())")["sessions"]
        assert not [s for s in listed if s["session_id"].startswith("native_claude_")], listed
    with ui.case("Chat", "the ring follows the turn, and /compact stays in the chat"):
        ui.has("#usageRingPct", "42%", 20)
        send("/compact")
        ui.has("#agentChatTimeline", "Context compacted: 420,000 → about 9,000 tokens.", 40)
        ui.shown("#agentChatTimeline")
        ui.has("#usageRingPct", "~<1%", 20)
    with ui.case("Chat", "an agent failure appears in the chat", NO):
        send("boom")
        ui.has("#agentChatTimeline", "fake agent failure", 40)
    card = "#chatQueueList [data-queue-item]"

    def queue(text: str) -> None:
        ui.fill(composer, text)
        ui.page.locator(composer).press("Enter")
        ui.has("#chatQueueList", text)

    with ui.case(
        "Chat queue", "while a turn runs, Enter adds the message to a card above the composer"
    ):
        send("HOLDTURN")
        ui.true("chatWaiting.has(selectedAgentSessionId)", 20)
        ui.shown("#btnStopChatTurn")
        ui.mark = len(ui.responses)
        queue("first queued")
        ui.api("POST", "/api/agent/sessions/.*/queue", 201)
        ui.true("document.getElementById('chatComposerInput').value === ''")
        ui.true("document.getElementById('btnSendChatMessage').dataset.state === 'running'")
    with ui.case("Chat queue", "a queued message can be edited and the edit saved"):
        ui.click(f'{card} [data-queue-act="edit"]')
        ui.fill("#chatQueueList textarea[data-queue-edit]", "first queued, edited")
        ui.click(f'{card} [data-queue-act="save"]')
        ui.api("PATCH", "/api/agent/sessions/.*/queue/.*")
        ui.has("#chatQueueList", "first queued, edited")
    with ui.case("Chat queue", "editing can be cancelled and a refused edit says why", NO):
        ui.click(f'{card} [data-queue-act="edit"]')
        ui.fill("#chatQueueList textarea[data-queue-edit]", "   ")
        ui.click(f'{card} [data-queue-act="save"]')
        ui.toast("Could not change the message")
        ui.click(f'{card} [data-queue-act="cancel"]')
        ui.has("#chatQueueList", "first queued, edited")
    with ui.case("Chat queue", "a queued message can be removed"):
        queue("to remove")
        ui.click(f'{card}:has-text("to remove") [data-queue-act="remove"]')
        ui.api("DELETE", "/api/agent/sessions/.*/queue/.*")
        ui.until(lambda: "to remove" not in ui.page.locator("#chatQueueList").inner_text(), "gone")
    with ui.case(
        "Chat queue", "a ? or ! chip typed while the agent runs is queued with the message"
    ):
        queued_ticket = (
            IssueStore(paper)
            .create("Reviewer 3 - Comment 1", "figure", "main.tex", "Queued while running.")
            .id
        )
        ui.js(f"attachRefChip('ticket', {json.dumps(queued_ticket)})")
        ui.shown(f'{ref_strip} [data-ref-chip="{queued_ticket}"]')
        ui.mark = len(ui.responses)
        queue("check the ticket")
        ui.api("POST", "/api/agent/sessions/.*/queue", 201)
        ui.gone(f"{ref_strip} [data-ref-chip]")
        ui.has(f'{card}:has-text("check the ticket")', f"🎫 {queued_ticket}")
        ui.until(
            lambda: ui.js(
                "(async () => { const q = await (await fetch(`/api/agent/sessions/${selectedAgentSessionId}/queue`)).json();"
                " const it = q.queue.find(i => i.prompt === 'check the ticket');"
                f" return JSON.stringify(it.refs) === JSON.stringify([{{kind: 'ticket', id: {json.dumps(queued_ticket)}}}]); }})()"
            ),
            "the queue item keeps the ref",
        )
        ui.click(f'{card}:has-text("check the ticket") [data-queue-act="remove"]')
        ui.until(
            lambda: "check the ticket" not in ui.page.locator("#chatQueueList").inner_text(), "gone"
        )
        IssueStore(paper).path(queued_ticket).unlink()
    with ui.case("Chat queue", "the cards fit at 390 px wide and at 1366 px wide"):
        queue(("a long message " + "that wraps and has to be cut with an ellipsis " * 4).strip())
        shown_size = ui.page.viewport_size
        for width in (390, 1366):
            ui.page.set_viewport_size({"width": width, "height": 844})
            ui.page.wait_for_timeout(300)
            problems = ui.js(
                """() => {
                const out = [];
                if (document.documentElement.scrollWidth > innerWidth) out.push('page scrolls sideways');
                const box = document.getElementById('chatQueueList').getBoundingClientRect();
                for (const item of document.querySelectorAll('#chatQueueList [data-queue-item]')) {
                  const r = item.getBoundingClientRect();
                  if (r.right > box.right + 1 || r.left < box.left - 1) out.push('card leaves the list');
                  const text = item.querySelector('span.truncate').getBoundingClientRect();
                  for (const b of item.querySelectorAll('button')) {
                    const br = b.getBoundingClientRect();
                    if (br.left < text.right - 1) out.push('a button overlaps the text');
                    if (br.right > r.right + 1) out.push('a button leaves its card');
                  }
                }
                return out; }"""
            )
            assert not problems, f"{width}px: {problems}"
            ui.page.screenshot(path=str(ui.shots / f"chat-queue-{width}.png"))
        ui.page.set_viewport_size(shown_size)
        ui.click(f'{card}:has-text("a long message") [data-queue-act="remove"]')
    with ui.case(
        "Chat queue", "Steer gives the message to the running Claude turn, the next one follows"
    ):
        queue("last one")
        ui.mark = len(ui.responses)
        ui.click(f'{card}:has-text("first queued, edited") [data-queue-act="steer"]')
        ui.api("POST", "/api/agent/sessions/.*/queue/.*/steer")
        ui.has("#agentChatTimeline", "first queued, edited", 20)
        ui.has("#agentChatTimeline", "Steered: first queued, edited", 40)
        ui.has(
            "#agentChatTimeline", "Reply from the fake agent", 40
        )  # "last one" was sent by itself
        ui.gone(card, 20)
        ui.true("!chatWaiting.has(selectedAgentSessionId)", 40)
    with ui.case("Chat queue", "Stop still stops the turn and keeps the queue"):
        send("HOLDTURN")
        ui.true("chatWaiting.has(selectedAgentSessionId)", 20)
        queue("stays queued")
        ui.mark = len(ui.responses)
        ui.click("#btnStopChatTurn")
        ui.api("POST", "/api/agent/sessions/.*/stop")
        ui.has("#agentChatTimeline", "(stopped)", 40)
        ui.true("!chatWaiting.has(selectedAgentSessionId)", 20)
        ui.has("#chatQueueList", "stays queued")
    with ui.case(
        "Chat queue", "Escape stops a running turn; Steer on an idle chat sends the message"
    ):
        ui.click(f'{card} [data-queue-act="steer"]')
        ui.has("#agentChatTimeline", "Reply from the fake agent", 40)
        ui.gone(card, 20)
        send("HOLDTURN")
        ui.true("chatWaiting.has(selectedAgentSessionId)", 20)
        ui.page.locator(composer).press("Escape")
        ui.true("!chatWaiting.has(selectedAgentSessionId)", 40)
    with ui.case(
        "Chat queue", "an agent without live input stops its turn and sends the message next"
    ):
        ui.js("selectScannerModel('codex', '', 'Auto')")
        send("HOLDTURN")
        ui.true("chatWaiting.has(selectedAgentSessionId)", 20)
        queue("do this instead")
        ui.true(
            "document.querySelector('#chatQueueList [data-queue-act=steer]').title.includes('stops the running turn')"
        )
        ui.mark = len(ui.responses)
        ui.click(f'{card} [data-queue-act="steer"]')
        ui.api("POST", "/api/agent/sessions/.*/queue/.*/steer")
        ui.has("#agentChatTimeline", "(stopped)", 40)
        ui.has("#agentChatTimeline", "do this instead", 40)
        ui.true("!chatWaiting.has(selectedAgentSessionId)", 40)
        ui.js("selectScannerModel('claude', '', 'Auto')")
    with ui.case("Chat", "copy a code block", STUB):
        # The timeline redraws itself while polling: insert the block and press its button in one go.
        ui.js(
            """() => { const box = document.getElementById('agentChatTimeline');
               box.insertAdjacentHTML('beforeend', renderChatMarkdown('```tex\\n\\\\alpha\\n```'));
               box.querySelector('[onclick="copyCodeBlock(this)"]').click(); }"""
        )
        ui.until(lambda: "alpha" in ui.js("navigator.clipboard.readText()"), "clipboard")
    with ui.case("Chat", "answers show headings, lists, tables, quotes, links, math and code"):
        ui.true("!!window.katex", 40)  # the math library arrives from a CDN
        found = ui.js(
            """() => {
              const sample = [
                '# Title', '## Sub', 'A **bold**, *italic*, ~~gone~~ and `code` with [a link](https://example.org).',
                'Math $E=mc^2$.', '', '- one', '  - nested', '- [x] done', '', '1. first', '2. second', '',
                '> a quote', '', '| a | b |', '|:--|--:|', '| 1 | 2 |', '', '---', '',
                '```tex', '\\\\alpha <b>', '```', '<script>alert(1)</script> [bad](javascript:alert(1))'].join('\\n');
              const box = document.createElement('div');
              box.innerHTML = renderChatMarkdown(sample);
              const has = selector => box.querySelector(selector) !== null;
              return {
                heading: has('h1') && has('h2'), bold: has('strong'), italic: has('em'), strike: has('del'),
                code: has('.chat-code-wrap'), link: has('a[href="https://example.org"]'), math: has('.katex'),
                nested: has('ul ul'), task: has('input[type=checkbox]'), ordered: has('ol'), quote: has('blockquote'),
                table: has('table th') && has('td.text-right'), rule: has('hr'),
                safe: !has('script') && !has('a[href^="javascript"]'),
              };
            }"""
        )
        assert all(found.values()), found
    with ui.case("Chat", "a file name in an answer opens that file", STUB):
        ui.js(
            """() => { const box = document.getElementById('agentChatTimeline');
               box.insertAdjacentHTML('beforeend', renderChatMarkdown('See `refs.bib` for the keys.'));
               box.querySelector('[onclick^="openFile"][onclick*="refs.bib"]').click(); }"""
        )
        ui.has("#currentFileLabel", "refs.bib", 20)
    png = bytes.fromhex(
        "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
        "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"
    )
    with ui.case("Attachments", "attach a file and remove it"):
        with ui.page.expect_file_chooser() as chooser:
            ui.click("#btnChatAttachFile")
        chooser.value.set_files(files=[{"name": "n.txt", "mimeType": "text/plain", "buffer": b"n"}])
        ui.has("#chatAttachmentStrip", "n.txt")
        ui.click('#chatAttachmentStrip [onclick^="removePendingAttachment"]')
        ui.gone("#chatAttachmentStrip")
    with ui.case("Attachments", "attach an image and remove it"):
        ui.page.locator("#chatImageInput").set_input_files(
            files=[{"name": "i.png", "mimeType": "image/png", "buffer": png}]
        )
        ui.shown("#chatAttachmentStrip img")
        ui.page.locator('#chatAttachmentStrip [onclick^="removePendingAttachment"]').click()
        ui.gone("#chatAttachmentStrip")
    with ui.case("Attachments", "paste an image into the composer"):
        ui.js(
            """bytes => { const data = new DataTransfer();
            data.items.add(new File([new Uint8Array(bytes)], 'pasted.png', {type: 'image/png'}));
            document.getElementById('chatComposerInput').dispatchEvent(
              new ClipboardEvent('paste', {clipboardData: data, bubbles: true, cancelable: true})); }""",
            list(png),
        )
        ui.shown("#chatAttachmentStrip img")
    with ui.case("Attachments", "drop a file on the chat", listener="chat: drag and drop a file"):
        ui.js(
            """() => { const data = new DataTransfer(); data.items.add(new File(['x'], 'drop.txt'));
            const zone = document.getElementById('agentChatDropZone');
            for (const type of ['dragover', 'drop']) zone.dispatchEvent(new DragEvent(type,
              {dataTransfer: data, bubbles: true, cancelable: true})); }"""
        )
        ui.has("#chatAttachmentStrip", "drop.txt")
    with ui.case("Attachments", "send them; the picture opens large and closes"):
        send("see these")
        ui.click('#agentChatTimeline img[onclick^="openImageLightbox"]')
        ui.shown("#imageLightboxModal")
        ui.click("#imageLightboxModal", position={"x": 10, "y": 10})
        ui.gone("#imageLightboxModal")


@flow
def session_list(ui: UI, paths: Paths) -> None:
    paper = paths["paper"]
    sha = git(paper, "rev-parse", "HEAD")
    tab(ui, "Agents")
    with ui.case("Sessions", "on a phone the chat fills the viewport and sidebar stays collapsed"):
        try:
            ui.page.set_viewport_size({"width": 390, "height": 844})
            ui.true(
                "document.getElementById('agentChatDropZone').getBoundingClientRect().width > 300"
            )
            ui.true(
                "getComputedStyle(document.getElementById('agentSidebarPanel')).display === 'none'"
            )
        finally:
            ui.page.set_viewport_size({"width": 1500, "height": 900})
    created = ui.js(
        """sha => fetch('/api/agent/sessions', {method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({agent_name: 'claude', session_title: 'With a commit', user_intent: 'i',
        agent_response_summary: 's', commit_sha: sha, modified_files: ['main.tex']})}).then(r => r.json())""",
        sha,
    )
    ui.click(ui.on("loadAgentSessions()"))
    with ui.case("Sessions", "filter by provider"):
        ui.page.locator("#agentFilterSelect").select_option("codex")
        ui.api("GET", "/api/agent/sessions")
        ui.page.locator("#agentFilterSelect").select_option("")
        ui.has("#agentSessionList", "With a commit")
    with ui.case("Sessions", "only those with a commit"):
        ui.click("#agentHasCommitCheck")
        ui.has("#agentSessionList", "With a commit")
        ui.click("#agentHasCommitCheck")
    with ui.case("Sessions", "select a session"):
        ui.click(f'[onclick^="selectAgentSession({created["id"]})"]')
        ui.has("#agentDetailTitle", "With a commit")
    with ui.case("Sessions", "view the commit diff"):
        ui.click('[onclick^="viewCommitDiff"]')
        ui.api("GET", f"/api/git/commit/{sha[:7]}.*/diff")
        ui.shown("#agentCommitDiffBox")
        ui.shown("#diffModal")
        ui.click("#btnDiffClose")
    with ui.case("Sessions", "the palette compacts the selected session"):
        ui.click("#btnCommandPalette")
        ui.fill("#cmdPaletteInput", "compact")
        ui.click("#cmdPaletteList button")
        ui.api("POST", "/api/remote-sync/dispatch")
        ui.has("#agentChatTimeline", "Nothing to compact yet", 40)
        ui.true("!chatWaiting.has(selectedAgentSessionId)", 40)
    with ui.case("Sessions", "sync sessions from the repository"):
        ui.click("#btnHydrateSessions")
        ui.toast("Synced repo sessions")
    with ui.case("Sessions", "hide and show the list"):
        ui.click("#btnToggleChatSidebar")
        ui.gone("#agentSidebarPanel")
        ui.click("#btnToggleChatSidebar")
        ui.shown("#agentSidebarPanel")
    with ui.case("Sessions", "rename active chat session inline from header and sidebar"):
        ui.click("#btnRenameChatSession")
        ui.shown("#agentDetailTitleInput")
        ui.fill("#agentDetailTitleInput", "IEEE Draft Review")
        ui.page.keyboard.press("Enter")
        ui.gone("#agentDetailTitleInput")
        ui.has("#agentDetailTitle", "IEEE Draft Review")
        ui.page.locator("#agentSessionList [data-session-id]").first.hover()
        ui.click('#agentSessionList button[title="Rename session"]')
        ui.shown("#agentDetailTitleInput")
        ui.page.keyboard.press("Escape")
        ui.gone("#agentDetailTitleInput")
    with ui.case("Sessions", "1-click Retry with available fallback model after quota error"):
        sid = ui.js("selectedAgentSessionId")
        ui.page.evaluate(
            """async (sid) => {
                if (!window.v17ScannerData) await scanAgentModels(false);
                await fetch(`/api/agent/sessions/${sid}/messages`, {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({role: 'user', content: 'Summarize abstract'}),
                });
                await fetch(`/api/agent/sessions/${sid}/messages`, {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({
                        role: 'assistant',
                        content: '⚠️ Quota limit reached for agy · claude-opus-5-5-low: Third-party quota reached.',
                    }),
                });
                await selectAgentSession(sid);
            }""",
            sid,
        )
        ui.shown('#agentChatTimeline button[onclick^="retryWithSuggestedModel("]')
        ui.click('#agentChatTimeline button[onclick^="retryWithSuggestedModel("]')
        ui.until(
            lambda: (
                ui.js("document.getElementById('btnSendChatMessage')?.dataset?.state") == "idle"
            ),
            "retry turn settled",
        )
    with ui.case("Sessions", "1-click Switch to Full Access & Retry on headless permission denial"):
        sid = ui.js("selectedAgentSessionId")
        ui.page.evaluate(
            """async (sid) => {
                await fetch(`/api/agent/sessions/${sid}/messages`, {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({role: 'user', content: 'Write draft intro'}),
                });
                await fetch(`/api/agent/sessions/${sid}/messages`, {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({
                        role: 'assistant',
                        content: '⚠️ agy blocked tool permission (write_file) in headless mode. Switch chat permission to Full Access and retry.',
                    }),
                });
                await selectAgentSession(sid);
            }""",
            sid,
        )
        ui.shown('#agentChatTimeline button[onclick^="retryWithFullAccess("]')
        ui.click('#agentChatTimeline button[onclick^="retryWithFullAccess("]')
        ui.until(
            lambda: (
                ui.js("document.getElementById('btnSendChatMessage')?.dataset?.state") == "idle"
                and ui.js("window.v17Permission") == "full"
            ),
            "full-access retry settled",
        )
    ui.js("document.getElementById('sidebarRemoteToolsDetails').open = true;")
    for provider in ("claude", "agy", "codex"):
        with ui.case("Remote web", f"{provider}: open the connect window, launch, close"):
            ui.js("document.getElementById('sidebarRemoteToolsDetails').open = true;")
            ui.click(f"#btnRemote{provider.capitalize()}")
            ui.shown("#remoteConnectModal")
            ui.click(f"[onclick^=\"launchRemoteProvider('{provider}')\"]")
            ui.gone("#remoteConnectModal")
            ui.api("POST", "/api/chat-terminal/run", 200, 20)
    # Stop any background /remote-control terminal watcher launched above and switch to a clean
    # unbound session so an async remote_session_bound event cannot race with Bind Remote below.
    ui.js(
        """async () => {
            terminalWatch++;
            const created = await fetch('/api/agent/sessions', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({
                    agent_name: 'claude',
                    session_title: 'Remote bind test',
                    user_intent: 'bind',
                    agent_response_summary: '',
                }),
            }).then(r => r.json());
            await loadAgentSessions();
            await selectAgentSession(created.id);
            document.getElementById('sidebarRemoteToolsDetails').open = true;
        }"""
    )
    with ui.case("Remote web", "saving an empty address is refused; Cancel closes", NO):
        ui.js("document.getElementById('sidebarRemoteToolsDetails').open = true;")
        ui.click("#btnRemoteClaude")
        ui.fill("#remoteUrlInput", "")
        ui.click("#btnSaveRemoteUrl")
        ui.toast("Web URL")
        ui.click('#remoteConnectModal button:has-text("Cancel")')
        ui.gone("#remoteConnectModal")
    with ui.case("Remote web", "save an address"):
        ui.js("document.getElementById('sidebarRemoteToolsDetails').open = true;")
        ui.click('#agentDetailLinks [onclick^="openRemoteConnectModal"]')  # Bind Remote
        ui.shown("#remoteConnectModal")
        ui.click('#remoteConnectModal button:has-text("Cancel")')
        ui.gone("#remoteConnectModal")
        ui.click("#btnRemoteClaude")
        ui.fill("#remoteUrlInput", "https://claude.ai/code/session_matrix")
        ui.click("#btnSaveRemoteUrl")
        ui.toast("connected")
    with ui.case("Remote web", "open it again from the header and the sidebar"):
        ui.js("document.getElementById('sidebarRemoteToolsDetails').open = true;")
        ui.click("#activeRemoteWebLink")
        ui.click("#btnRemoteClaude")
        ui.shown("#remoteConnectModal")
        ui.click('#remoteConnectModal button:has-text("✕")')
    with ui.case("Remote web", "install the hooks"):
        ui.js("document.getElementById('sidebarRemoteToolsDetails').open = true;")
        ui.click("#btnInstallRemoteHooks")
        ui.toast("Installed /leafgit-remote")
        ui.until(lambda: (paper / ".claude").is_dir(), "hooks written")
    ui.js("document.getElementById('sidebarRemoteToolsDetails').open = true;")
    for provider in ("claude", "agy", "codex"):
        with ui.case("Sessions", f"copy the MCP address for {provider}"):
            ui.click(ui.on(f"copyMcpSseUrl('{provider}')"))
            ui.toast("Copied MCP URL")
            ui.until(lambda p=provider: p in ui.js("navigator.clipboard.readText()"), "clipboard")


@flow
def processes_and_terminal(ui: UI, paths: Paths) -> None:
    ui.js(
        """sha => fetch('/api/agent/sessions', {method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({agent_name: 'claude', session_title: 'With a commit', user_intent: 'i',
        agent_response_summary: 's', commit_sha: sha, modified_files: ['main.tex']})}).then(r => r.json())""",
        git(paths["paper"], "rev-parse", "HEAD"),
    )
    tab(ui, "Agents")
    with ui.case("Inspector", "open the drawer and refresh"):
        if ui.page.locator("#ptyDrawerPanel").is_visible():  # open by default: close it first
            ui.click("#btnTogglePtyDrawer")
            ui.gone("#ptyDrawerPanel")
        ui.click("#btnTogglePtyDrawer")
        ui.shown("#ptyDrawerPanel")
        ui.click(ui.on("loadAgentProcesses()"))
        ui.api("GET", "/api/agent/actions")
        ui.click(ui.on("loadAgentUsage(true)"))
        ui.api("GET", "/api/agent/usage")
        ui.shown('#agentUsageList [data-usage="codex"]')
        ui.has("#agentUsageList", "12% used")
    with ui.case("Inspector", "a touched file opens in the editor", STUB):
        stub(ui, "**/api/agent/sessions/*/context", {"modified_files": ["main.tex"]})
        ui.click('[onclick^="selectAgentSession"]')
        ui.click(ui.on("loadAgentProcesses()"))
        ui.js("loadAgentSessions()")
        ui.page.locator("#agentSessionList >> text=With a commit").first.click()
        ui.click(ui.on("loadAgentProcesses()"))
        ui.click('#processTouchedFiles [onclick^="switchTab"]')
        ui.has("#currentFileLabel", "main.tex")
        ui.shown("#tabIde")
        ui.page.unroute("**/api/agent/sessions/*/context")
        tab(ui, "Agents")
    if not ui.page.locator("#ptyDrawerPanel").is_visible():
        ui.click("#btnTogglePtyDrawer")
    ui.true("!!window.XtermTerminal", 40)  # xterm arrives last, from a CDN
    with ui.case("Terminal", "switch between processes and terminal"):
        ui.click("#btnSessionViewTerminal")
        ui.shown("#sessionTerminalPanel")
        ui.click("#btnSessionViewChat")
        ui.shown("#agentChatView")
        ui.click("#btnInspectorTerminal")
        ui.shown("#sessionTerminalPanel")
        ui.click("#btnInspectorProcesses")
        ui.shown("#agentProcessesPanel")
        ui.click("#btnInspectorTerminal")
    for provider, button in (
        ("shell", "#btnPtyBash"),
        ("claude", "#btnPtyClaude"),
        ("agy", "#btnPtyAgy"),
        ("codex", "#btnPtyCodex"),
    ):
        with ui.case("Terminal", f"start {provider}"):
            ui.click(button)
            ui.shown("#ptyTerminalHost .xterm", 20)
    ui.click("#btnPtyBash")
    ui.page.wait_for_timeout(1500)
    with ui.case("Terminal", "typing reaches the shell"):
        ui.page.locator("#ptyTerminalHost .xterm").click()
        ui.page.wait_for_timeout(2500)  # tmux's terminal queries are answered by now
        ui.page.keyboard.press("Control+u")
        ui.page.keyboard.type("echo mat''rix-ok", delay=40)
        ui.page.keyboard.press("Enter")
        ui.has("#ptyTerminalHost .xterm-rows", "matrix-ok", 20)
    with ui.case("Terminal", "/remote opens Remote Control, never typing into the shell"):
        ui.click(ui.on("sendRemoteControlCommand()"))
        ui.has("#terminalStatus", "Remote Control", 40)
        ui.has("#ptyTerminalHost .xterm-rows", "remote-control", 20)
    ui.click("#btnPtyBash")
    ui.page.wait_for_timeout(2500)
    with ui.case("Terminal", "the fallback input (used without xterm) sends", STUB):
        ui.js("document.getElementById('ptyFallbackControls').classList.remove('hidden')")
        ui.fill("#ptyFallbackInput", "echo fall''back-ok")
        ui.click(ui.on("sendPtyFallback()"))
        ui.has("#ptyTerminalHost .xterm-rows", "fallback-ok", 20)
    with ui.case("Terminal", "detach keeps the session; reattach"):
        ui.click(ui.on("detachPty()"))
        ui.toast("Detached")
        ui.click("#btnPtyBash")
        ui.has("#ptyTerminalHost .xterm-rows", "matrix-ok", 20)
    with ui.case("Terminal", "kill ends it"):
        ui.click(ui.on("killPty()"))
        ui.api("DELETE", "/api/pty/sessions/.*")
        ui.toast("Killed")
    with ui.case("Inspector", "✕ closes the drawer"):
        ui.click('#ptyDrawerPanel [onclick^="togglePtyDrawer()"]')
        ui.gone("#ptyDrawerPanel")
        ui.click("#btnSessionViewChat")


@flow
def orchestra(ui: UI, paths: Paths) -> None:
    paper = paths["paper"]
    tab(ui, "Orchestra")
    with ui.case("Orchestra", "refresh"):
        ui.click(ui.on("loadOrchestraAndMaterials()"))
        ui.api("GET", "/api/orchestra/status")
    with ui.case("Materials", "upload without a file is refused", NO):
        ui.click("#btnUploadMaterial")
        ui.toast("Choose a file")
    with ui.case("Materials", "upload an experiment log"):
        ui.page.locator("#materialKindSelect").select_option("experiment")
        ui.page.locator("#materialFileInput").set_input_files(
            files=[{"name": "run.csv", "mimeType": "text/csv", "buffer": b"acc\n0.9\n"}]
        )
        ui.click("#btnUploadMaterial")
        ui.toast("Uploaded material")
    with ui.case("Materials", "save without a selection is refused", NO):
        ui.click("#btnSaveMaterial")
        ui.toast("Select a material")
    with ui.case("Materials", "open, edit, save, delete"):
        ui.click('li:has-text("run.csv") [onclick^="openMaterial"]')
        ui.until(lambda: "acc" in ui.page.locator("#materialEditorText").input_value(), "content")
        ui.fill("#materialEditorText", "acc\n0.95\n")
        ui.click("#btnSaveMaterial")
        ui.toast("Saved")
        ui.click('li:has-text("run.csv") [onclick^="deleteMaterial"]')
        ui.toast("Deleted")
        ui.until(lambda: not list(paper.rglob("run.csv")), "gone")
    with ui.case("Orchestra", "an outline that is not JSON is refused", NO):
        ui.fill("#orchestraOutlineEditor", "{")
        ui.click(ui.on("saveOrchestraOutline()"))
        ui.toast("Invalid JSON outline")
    with ui.case("Orchestra", "save the outline and reset"):
        ui.fill("#orchestraOutlineEditor", '{"sections": [{"title": "Intro"}]}')
        ui.click(ui.on("saveOrchestraOutline()"))
        ui.toast("Saved PaperOrchestra")
        ui.click(ui.on("resetOrchestra()"))
        ui.toast("reset")


@flow
def skills(ui: UI, paths: Paths) -> None:
    paper = paths["paper"]
    own = "#skillsPillList"
    top = paper / "skills"

    def write(rel: str, text: str) -> Path:
        (top / rel).parent.mkdir(parents=True, exist_ok=True)
        (top / rel).write_text(text, "utf-8")
        return top / rel

    def text() -> str:
        return str(ui.page.locator("#skillEditorText").input_value())

    def in_menu(name: str) -> bool:
        return bool(ui.page.locator(f'#skillMenu [data-skill-pick="{name}"]').count())

    tab(ui, "Skills")
    with ui.case("Skills", "open the form and Cancel"):
        ui.click("#btnToggleAddSkill")
        ui.shown("#addRepoSkillBox")
        ui.click('#addRepoSkillBox button:has-text("Cancel")')
        ui.gone("#addRepoSkillBox")
    with ui.case("Skills", "a skill without a name is refused", NO):
        ui.click("#btnToggleAddSkill")
        ui.click("#btnCreateRepoSkill")
        ui.toast("skill name")
    with ui.case("Skills", "the name of a Core skill is refused", NO):
        ui.fill("#newRepoSkillName", "tikz_diagram")
        ui.click("#btnCreateRepoSkill")
        ui.toast("name of a Core skill")
    with ui.case("Skills", "create a skill in a folder, with a description"):
        ui.fill("#newRepoSkillName", "matrix_skill")
        ui.fill("#newRepoSkillFolder", "writing")
        ui.fill("#newRepoSkillDescription", "Our rules")
        ui.click("#btnCreateRepoSkill")
        ui.toast("Created skills/writing/matrix_skill/SKILL.md")
        ui.shown(f'{own} [data-skill="matrix_skill"]')
        assert 'description: "Our rules"' in (top / "writing/matrix_skill/SKILL.md").read_text()
    with ui.case("Skills", "edit, save and preview it"):
        ui.fill("#skillEditorText", "---\ndescription: Our rules\n---\n# Rule\n- keep it short\n")
        ui.shown("#skillDirtyBadge")
        ui.fill("#skillDescriptionInput", "Short rules")
        ui.page.locator("#skillDescriptionInput").press("Control+s")
        ui.toast("Saved skills/writing/matrix_skill/SKILL.md")
        ui.gone("#skillDirtyBadge")
        ui.until(lambda: 'description: "Short rules"' in text(), "description in the text")
        ui.click("#btnSkillPreviewToggle")
        ui.has("#skillPreview", "keep it short")
        ui.click("#btnSkillPreviewToggle")
        ui.shown("#skillEditorText")
    with ui.case("Skills", "a file that belongs to a skill"):
        ui.answer = "references/symbols.md"
        ui.click("#btnAddSkillFile")
        ui.answer = ""
        ui.toast("Created skills/writing/matrix_skill/references/symbols.md")
        ui.shown(f'{own} [data-skill-file$="symbols.md"]')
        ui.fill("#skillEditorText", "x is a vector")
        ui.click("#btnSaveRepoSkill")
        ui.toast("Saved")
    with ui.case("Skills", "Rename / Move takes the skill and its files along"):
        ui.click(f'{own} [data-skill="matrix_skill"]')
        ui.click("#btnRenameSkill")
        ui.click('#skillMoveBox button:has-text("Cancel")')
        ui.gone("#skillMoveBox")
        ui.click("#btnRenameSkill")
        ui.fill("#skillMoveName", "house_rules")
        ui.fill("#skillMoveFolder", "style/deep")
        ui.click("#btnMoveSkill")
        ui.toast("Moved to skills/style/deep/house_rules")
        ui.shown(f'{own} [data-skill="house_rules"]')
        assert (top / "style/deep/house_rules/references/symbols.md").is_file()
    with ui.case("Skills", "a late answer opens no skill that the author left"):
        house = "skills/style/deep/house_rules"
        ui.js(
            """house => { const real = window.fetch;
            window.fetch = async (url, how) => {
              if (decodeURIComponent(url).endsWith('SKILL.md')) await new Promise(r => setTimeout(r, 1000));
              return real(url, how); };
            openSkillFile(`${house}/SKILL.md`); openSkillFile(`${house}/references/symbols.md`);
            setTimeout(() => { window.fetch = real; }, 500); }""",
            house,
        )
        ui.until(lambda: "x is a vector" in text(), "the file that was opened last")
        ui.page.wait_for_timeout(1500)
        assert "x is a vector" in text() and ui.js("skillDoc.path").endswith("symbols.md")
    with ui.case("Skills", "+ Folder, and a folder that holds something is not deleted", NO):
        ui.click("#btnNewSkillFolder")
        ui.click('#skillFolderBox button:has-text("Cancel")')
        ui.click("#btnNewSkillFolder")
        ui.click("#btnCreateSkillFolder")
        ui.toast("folder name")
        ui.fill("#newSkillFolderPath", "later")
        ui.click("#btnCreateSkillFolder")
        ui.toast("Created skills/later/")
        ui.has(own, "later/")
        ui.js("deleteSkillEntry('skills/style')")
        ui.toast("not empty")
        ui.page.locator(f'{own} [title="Rename or move skills/later"]').click(force=True)
        ui.fill("#skillMoveName", "soon")
        ui.click("#btnMoveSkill")
        ui.toast("Moved to skills/soon")
        ui.page.locator(f'{own} [title="New skill in skills/soon"]').click(force=True)
        ui.until(
            lambda: ui.page.locator("#newRepoSkillFolder").input_value() == "soon", "the folder"
        )
        ui.js("toggleAddRepoSkillForm(false)")
        ui.page.locator(f'{own} [title="Delete skills/soon"]').click(force=True)
        ui.toast("Deleted skills/soon")
    with ui.case("Skills", "delete a skill with all its files"):
        ui.click(f'{own} [data-skill="house_rules"]')
        ui.click("#btnDeleteRepoSkill")
        ui.toast("Deleted skills/style/deep/house_rules")
        ui.gone(f'{own} [data-skill="house_rules"]')
        assert not (top / "style/deep/house_rules").exists()

    # The case of the author: files come, change and go outside the page.
    with ui.case("Live skills", "skill.md written by an editor appears without a reload"):
        path = write("live/abc/skill.md", "---\ndescription: Live one\n---\n# First text\n")
        ui.has(own, "live/", 8)
        ui.fill("#skillFilterInput", "abc")
        ui.click(f'{own} [data-skill="abc"]')
        ui.fill("#skillFilterInput", "")
        ui.until(lambda: "First text" in text(), "content")
    with ui.case("Live skills", "a change on disk shows in the open editor"):
        path.write_text("---\ndescription: Live one\n---\n# Second text\n", "utf-8")
        ui.until(lambda: "Second text" in text(), "the new text", 8)
    with ui.case("Live skills", "text being written is kept when the file changes", NO):
        ui.fill("#skillEditorText", "mine")
        path.write_text("# Third text\n", "utf-8")
        ui.has("#skillDiskText", "changed on disk", 8)
        assert text() == "mine"
        ui.click("#btnSaveRepoSkill")
        ui.toast("changed since you opened it")
        assert path.read_text("utf-8") == "# Third text\n"
    with ui.case("Live skills", "Show the new version, or Keep mine and save"):
        ui.click("#btnSkillTakeDisk")
        ui.until(lambda: "Third text" in text(), "the version of the disk")
        ui.fill("#skillEditorText", "# Mine again")
        path.write_text("# Fourth text\n", "utf-8")
        ui.has("#skillDiskText", "changed on disk", 8)
        ui.click("#btnSkillKeepMine")
        ui.gone("#skillDiskNotice")
        ui.click("#btnSaveRepoSkill")
        ui.toast("Saved")
        assert path.read_text("utf-8") == "# Mine again"
    with ui.case("Live skills", "the @ menu follows the files while it is open"):
        tab(ui, "Agents")
        ui.fill("#chatComposerInput", "@zz-live")
        ui.page.wait_for_timeout(300)
        write("zz-live.md", "# Z\n")
        ui.fill("#chatComposerInput", "")
        ui.page.wait_for_timeout(2100)
        ui.fill("#chatComposerInput", "@zz-live")
        ui.until(lambda: in_menu("zz-live"), "the new skill in the menu", 8)
        write("zz-live-two.md", "# Z\n")
        ui.until(lambda: in_menu("zz-live-two"), "a skill written while the menu is open", 8)
        (top / "zz-live-two.md").unlink()
        ui.until(lambda: not in_menu("zz-live-two"), "it went", 8)
        ui.fill("#chatComposerInput", "")
        (top / "zz-live.md").unlink()
        tab(ui, "Skills")
    with ui.case("Live skills", "a skill of the chat's worktree has its name on it"):
        made = ui.js(
            "fetch('/api/worktrees', {method: 'POST', headers: {'Content-Type': 'application/json'},"
            " body: JSON.stringify({name: 'skilltest'})}).then(r => r.json())"
        )
        wid = made.get("worktree_id") or made["worktree"]["worktree_id"]
        folder = paper / ".leafgit" / "worktrees" / "skilltest"
        ui.js(f"window.skillTestWas = window.v17ActiveWorktree; window.v17ActiveWorktree = '{wid}'")
        (folder / "skills").mkdir(exist_ok=True)
        (folder / "skills" / "agent_made.md").write_text("# Agent\n", "utf-8")
        ui.has(own, "agent_made", 10)
        ui.has(own, "skilltest")
        ui.has("#skillWorktreeNote", "skilltest")
        ui.click(f'{own} [data-skill="agent_made"]')
        ui.has("#skillLockBadge", "WORKTREE skilltest")
        ui.click("#btnToggleAddSkill")  # the author's own go there as well, until the merge
        ui.fill("#newRepoSkillName", "author_made")
        ui.click("#btnCreateRepoSkill")
        ui.toast("Created skills/author_made/SKILL.md")
        ui.has("#skillLockNotice", "when you merge it")
        assert (folder / "skills/author_made/SKILL.md").is_file()
        assert not (top / "author_made").exists()
        ui.js("window.v17ActiveWorktree = 'main'")
        ui.until(
            lambda: not ui.page.locator(f'{own} [data-skill="agent_made"]').count(),
            "main does not have it",
            8,
        )
        ui.js(f"fetch('/api/worktrees/{wid}?force=true', {{method: 'DELETE'}}).then(r => r.status)")
    with ui.case("Live skills", "a skill deleted on disk leaves the tree"):
        ui.fill("#skillFilterInput", "abc")
        ui.click(f'{own} [data-skill="abc"]')
        path.unlink()
        ui.gone(f'{own} [data-skill="abc"]')
        ui.fill("#skillFilterInput", "")
        ui.has("#skillInspectorName", "No skill selected", 8)
    with ui.case("Skills", "a file with a Core name says why it is not used", NO):
        write("acm_sigconf.md", "# Copy\n")
        ui.has(own, "acm_sigconf", 8)
        ui.click(f'{own} [data-skill-file$="acm_sigconf.md"]')
        ui.has("#skillProblem", "Not used")
        ui.gone("#btnInsertSkillRef")
        (top / "acm_sigconf.md").unlink()

    with ui.case("Skills", "the filter opens matching folders and marks the match"):
        ui.fill("#skillFilterInput", "tikz")
        ui.shown('#coreSkillsPillList [data-skill="ieee-tikz-design-system"]')
        ui.shown("#coreSkillsPillList mark")
        ui.gone('#coreSkillsPillList [data-skill="ieee-abstract-craft"]')
    with ui.case("Skills", "a filter with no match says so", NO):
        ui.fill("#skillFilterInput", "zzzz-no-such-skill")
        ui.has("#coreSkillsPillList", "No matching skills")
        ui.fill("#skillFilterInput", "tikz")
    with ui.case("Skills", "an old skill name finds its new skill"):
        ui.fill("#skillFilterInput", "tikz_diagram")
        ui.shown('#coreSkillsPillList [data-skill="ieee-tikz-design-system"]')
        ui.fill("#skillFilterInput", "tikz")
    with ui.case("Skills", "a core skill opens locked, with its path and badge", NO):
        ui.click('#coreSkillsPillList [data-skill="ieee-tikz-design-system"]')
        ui.has("#skillLockBadge", "LOCKED")
        ui.has("#skillBreadcrumb", "core / 03-visuals-tikz")
        ui.shown("#skillPreview")
        ui.has("#skillInspectorName", "ieee-tikz-design-system")
        ui.has("#skillLockNotice", "cannot be changed")
        ui.true(
            "document.getElementById('skillEditorText').readOnly || document.getElementById('btnSaveRepoSkill').disabled || document.getElementById('btnSaveRepoSkill').classList.contains('hidden')"
        )
    with ui.case("Skills", "a folder opens and closes"):
        ui.fill("#skillFilterInput", "")
        ui.click("#coreSkillsPillList summary")
        ui.click("#coreSkillsPillList summary")
    with ui.case("Skills", "Copy @skill puts the name on the clipboard"):
        ui.click("#btnCopySkillRef")
        ui.toast("@ieee-tikz-design-system")
    with ui.case("Skills", "Insert @skill attaches the skill to the chat"):
        ui.click("#btnInsertSkillRef")
        ui.shown("#tabAgents")
        ui.shown('#skillChipStrip [data-skill-chip="ieee-tikz-design-system"]')
        ui.js("removeSkillChip('ieee-tikz-design-system')")
        tab(ui, "Skills")
    with ui.case("Skills", "a Core skill is copied under a new name"):
        ui.fill("#skillFilterInput", "")
        ui.js("openSkill('ieee-tikz-design-system')")
        ui.click("#btnCopyCoreSkill")
        ui.fill("#newRepoSkillName", "our-tikz")
        ui.click("#btnCreateRepoSkill")
        ui.toast("Created skills/our-tikz/SKILL.md")
        ui.until(lambda: 'name: "our-tikz"' in text(), "the copy")
        ui.click("#btnDeleteRepoSkill")
        ui.toast("Deleted skills/our-tikz")


@flow
def reviews(ui: UI, paths: Paths) -> None:
    paper = paths["paper"]
    tab(ui, "Reviews")
    with ui.case("Reviews", "check without a file is refused", NO):
        ui.click("#btnCheckReview")
        ui.toast("Select or upload")
    with ui.case("Reviews", "parse without a file is refused", NO):
        ui.click("#btnParseActiveReview")
        ui.toast("Select or upload")
    with ui.case("Reviews", "upload a review"):
        with ui.page.expect_file_chooser() as chooser:
            ui.click("#btnUploadReviews")
        chooser.value.set_files(
            files=[
                {
                    "name": "round1.md",
                    "mimeType": "text/markdown",
                    "buffer": b"# Reviewer 1\n\n1. The introduction is unclear.\n2. Add a baseline.\n",
                }
            ]
        )
        ui.toast("Uploaded & parsed", 30)
    with ui.case("Reviews", "open its matrix and parse again"):
        ui.click('[onclick^="openReviewMatrix"]')
        ui.api("GET", "/api/reviews/round1.md/matrix")
        ui.click("#btnParseActiveReview")
        ui.toast("2 comment(s)")
        ui.has("#revisionMatrixBody", "Not read yet")
    with ui.case("Reviews", "a comment needs a way to be answered", NO):
        ui.click('#revisionMatrixBody [data-approve="ROUND1-C1"] button')
        ui.toast("Choose how this comment")
    with ui.case("Reviews", "the author chooses how comments are answered"):
        for ident, way in (("ROUND1-C1", "text_edit"), ("ROUND1-C2", "experiment_needed")):
            box = f'#revisionMatrixBody [data-approve="{ident}"]'
            ui.page.select_option(f"{box} select", way)
            ui.fill(f"{box} input", "Mind the length")
            ui.js("reviewShown = ''; openReviewMatrix(activeReviewFile)")  # drawn while they type
            ui.page.wait_for_timeout(300)
            ui.click(f"{box} button")
            ui.toast(f"Agreed: {ident}")
        ui.has("#revisionMatrixBody", "You: Mind the length")
    with ui.case("Reviews", "take an agreement back, and agree with all"):
        ui.click('#revisionMatrixBody [onclick*="undo"]')
        ui.toast("ROUND1-C1 is open again")
        ui.click('#revisionMatrixBody [onclick*="undo"]')  # the experiment
        ui.toast("ROUND1-C2 is open again")
        ui.has("#reviewWaiting", "1 comment waits for you")
        ui.click('#reviewWaiting [onclick="approveReview()"]')
        ui.gone("#reviewWaiting")
    with ui.case("Reviews", "the check says what is open"):
        ui.click("#btnCheckReview")
        ui.has("#reviewProblems", "0 of 2 comments answered")
        ui.has("#reviewProblems", "There is no answer to this comment")
    with ui.case("Reviews", "link revise diff and export the rebuttal letter"):
        ui.mark = len(ui.responses)
        ui.click('#revisionMatrixBody [onclick^="linkReviewDiff"]')
        ui.api("POST", "/api/reviews/link-diff")
        ui.click("#btnExportRebuttal")
        ui.toast("Exported")
        ui.shown("#rebuttalExportPreview")
    with ui.case("Reviews", "Auto-Fix stays off without a Target Span", NO):
        ui.shown('#revisionMatrixBody [data-autofix-state="target_unresolved"][disabled]')
    with ui.case("Reviews", "a Needs Exp item shows Awaiting Logs", NO):
        ui.shown('#revisionMatrixBody [data-autofix-state="needs_experiment"][disabled]')
        ui.has("#revisionMatrixBody", "Awaiting Logs")
    with ui.case("Reviews", "a Target Span that is not in the paper is refused", NO):
        ui.fill("#revisionMatrixBody [data-span-input]", "nowhere.tex:L9")
        ui.click("#revisionMatrixBody [data-span-input] + button")
        ui.api("PATCH", "/api/reviews/round1.md/items/ROUND1-C1", 400)
        ui.toast("Target Span")
    with ui.case("Reviews", "setting a Target Span turns Auto-Fix on"):
        ui.fill("#revisionMatrixBody [data-span-input]", "main.tex:L1")
        ui.click("#revisionMatrixBody [data-span-input] + button")
        ui.api("PATCH", "/api/reviews/round1.md/items/ROUND1-C1", 200)
        ui.shown('#revisionMatrixBody [data-autofix-state="ok"]')
    with ui.case("Reviews", "Auto-Fix sends a revision request to the chat"):
        ui.click('#revisionMatrixBody [onclick^="autoFixReviewItem"]')
        ui.shown("#tabAgents")
        ui.api("POST", "/api/remote-sync/dispatch", 200, 30)
        ui.shown('[onclick^="undoChatChange"]', 40)
    git(paper, "checkout", "-q", "--", "main.tex")
    tab(ui, "Reviews")
    row, state = '#revisionMatrixBody [data-review-item="ROUND1-C1"]', "[data-review-state='{}']"
    with ui.case("Reviews", "Resolve ends a comment and Reopen takes it back"):
        ui.has("#reviewProgress", "0 of 2 comments finished")
        ui.click(f'{row} [title^="It is done"]')
        ui.toast("Resolved: ROUND1-C1")
        ui.shown(f"{row} {state.format('resolved')}")
        ui.has("#reviewProgress", "1 of 2 comments finished")
        ui.click(f'{row} [title^="Open this comment again"]')
        ui.toast("Open again: ROUND1-C1")
        ui.shown(f"{row} {state.format('open')}")
    with ui.case("Reviews", "Close asks why, and the reason stays with the comment"):
        ui.answer = "Out of scope"
        ui.click(f'{row} [title^="Do not answer it"]')
        ui.toast("Closed: ROUND1-C1")
        ui.answer = ""
        ui.shown(f"{row} {state.format('closed')}")
        ui.has(row, "Out of scope")
        ui.click(f'{row} [title^="Open this comment again"]')
        ui.shown(f"{row} {state.format('open')}")
    with ui.case("Reviews", "a deleted comment leaves the table and can be put back"):
        ui.click(f'{row} [title^="Take it out"]')
        ui.toast("Deleted ROUND1-C1")
        ui.gone(row)
        ui.click("#btnParseActiveReview")  # reading the review again does not bring it back
        ui.toast("1 comment(s)")
        ui.gone(row)
        ui.click("#btnRestoreReviewItems")
        ui.toast("Put back: ROUND1-C1")
        ui.shown(row)
    with ui.case("Reviews", "Close all and Resolve all end what is still open"):
        ui.click("#btnCloseReview")
        ui.has("#reviewProgress", "2 of 2 comments finished")
        ui.gone("#btnResolveReview")
        ui.js("endReviewItems(null, { undo: true })")
        ui.has("#reviewProgress", "0 of 2 comments finished")
        ui.click("#btnResolveReview")
        ui.has("#reviewProgress", "2 of 2 comments finished")
    with ui.case("Reviews", "a refused change of a review says why", NO):
        stub(ui, "**/api/reviews/round1.md/close", {"detail": "The table is broken"}, 400)
        ui.js("endReviewItems(null, { undo: true })")
        ui.toast("The table is broken")
        ui.page.unroute("**/api/reviews/round1.md/close")
    with ui.case("Reviews", "Delete review moves the file and its table to the trash"):
        ui.click("#btnDeleteReview")
        ui.toast("Moved to .paper_materials/reviews/trash/")
        ui.gone("#btnDeleteReview")
        kept = sorted((paper / ".paper_materials" / "reviews" / "trash").glob("*/round1*"))
        assert [p.name for p in kept] == ["round1.md", "round1_matrix.json"], kept


@flow
def notebooklm(ui: UI, paths: Paths) -> None:
    tab(ui, "NotebookLM")
    with ui.case("NotebookLM", "bind without an ID is refused", NO):
        ui.click("#btnNlmBind")
        ui.toast("NotebookLM ID")
    with ui.case("NotebookLM", "bind without a sign-in is refused", NO):
        ui.fill("#nlmNotebookIdInput", "0000-made-up")
        ui.click("#btnNlmBind")
        ui.api("POST", "/api/notebooklm/bind", None, 40)
    with ui.case("NotebookLM", "show the add-source box; add and 2-way sync report why", NO):
        ui.click("#btnNlmToggleAddSource")
        ui.shown("#nlmAddSourceBox")
        stub(
            ui,
            "**/api/host/folders**",
            {
                "path": "/home/me",
                "parent": "",
                "git": False,
                "folders": [{"name": "refs", "path": "/home/me/refs", "git": False}],
                "files": [{"name": "a.pdf", "path": "/home/me/a.pdf"}],
            },
        )
        ui.click("#btnNlmBrowse")
        ui.click('#nlmBrowser button:has-text("refs")')
        ui.click('#nlmBrowser button:has-text("a.pdf")')
        ui.gone("#nlmBrowser")
        ui.true("document.getElementById('nlmManualSourceInput').value === '/home/me/a.pdf'")
        ui.page.unroute("**/api/host/folders**")
        ui.fill("#nlmManualSourceInput", "https://example.invalid/a.pdf")
        ui.click("#btnNlmPushSource")
        ui.api("POST", "/api/notebooklm/sync-sources", None, 40)
        ui.click("#btnNlmSync")
        ui.api("POST", "/api/notebooklm/sync-sources", None, 40)
    with ui.case("NotebookLM", "refresh"):
        ui.click(ui.on("loadNotebookLMStatus()"))
        ui.api("GET", "/api/notebooklm/status", 200, 40)
    presets = ui.page.locator('[onclick^="askNotebookLMPreset"]')
    for index in range(3):
        with ui.case("NotebookLM", f"suggested question {index + 1} answers from local files"):
            presets.nth(index).click()
            ui.api("POST", "/api/notebooklm/query", 200, 60)
    with ui.case("NotebookLM", "ask with the button and with Enter"):
        ui.fill("#nlmQueryInput", "attention?")
        ui.click("#btnNlmAsk")
        ui.api("POST", "/api/notebooklm/query", 200, 60)
        ui.fill("#nlmQueryInput", "attention again?")
        ui.page.locator("#nlmQueryInput").press("Enter")
        ui.api("POST", "/api/notebooklm/query", 200, 60)
    with ui.case("NotebookLM", "the question appears at once and three dots wait for the answer"):
        held: list[Any] = []  # the answer is held back: the page must show the question anyway
        ui.page.route("**/api/notebooklm/query", lambda route: held.append(route))
        ui.fill("#nlmQueryInput", "slow question?")
        ui.click("#btnNlmAsk")
        ui.until(lambda: ui.page.locator("#nlmQueryInput").input_value() == "", "input cleared")
        ui.has("#nlmQaHistory", "slow question?", 2)
        ui.shown("#nlmQaHistory [data-nlm-pending] .nlm-dots", 2)
        ui.until(lambda: len(held) == 1, "request held")
        held[0].continue_()
        ui.api("POST", "/api/notebooklm/query", 200, 60)
        ui.gone("#nlmQaHistory .nlm-dots", 20)
        ui.has("#nlmQaHistory", "slow question?")
        ui.page.unroute("**/api/notebooklm/query")
    with ui.case("NotebookLM", "a question asked again shows its answer where it was typed", STUB):
        old = {
            "question": "repeat me?",
            "answer": "old answer",
            "citations": [],
            "cached": False,
            "notebook_id": "n",
            "backend": "notebooklm-py",
            "degraded": "",
            "timestamp": "2026-01-01T00:00:00+00:00",
        }
        status = ui.js("fetch('/api/notebooklm/status').then(r => r.json())")
        status["recent_qa"] = [old]
        stub(ui, "**/api/notebooklm/status", status)
        # The history already holds this question; the new answer carries a newer timestamp
        stub(
            ui,
            "**/api/notebooklm/query",
            {
                **old,
                "answer": "fresh answer",
                "cached": True,
                "timestamp": "2026-01-03T00:00:00+00:00",
            },
        )
        ui.fill("#nlmQueryInput", "repeat me?")
        ui.click("#btnNlmAsk")
        ui.until(
            lambda: (
                "fresh answer"
                in (ui.page.locator("#nlmQaHistory [data-nlm-pending]").last.text_content() or "")
            ),
            "the repeated question shows its fresh answer at the end",
        )
        ui.page.unroute("**/api/notebooklm/query")
        ui.page.unroute("**/api/notebooklm/status")
    with ui.case("NotebookLM", "a failed question shows why and can be tried again", STUB):
        stub(ui, "**/api/notebooklm/query", {"detail": "NotebookLM is busy"}, 502)
        ui.fill("#nlmQueryInput", "will fail?")
        ui.click("#btnNlmAsk")
        ui.has("#nlmQaHistory", "NotebookLM is busy", 10)
        ui.page.unroute("**/api/notebooklm/query")
        ui.click('#nlmQaHistory [onclick^="retryNotebookLM"]')
        ui.api("POST", "/api/notebooklm/query", 200, 60)
        ui.gone("#nlmQaHistory .nlm-dots", 20)
    studio = ui.page.locator('[onclick^="runStudioPreset"]')
    for index, name in enumerate(("briefing", "table", "faq", "outline")):
        with ui.case("NotebookLM", f"studio preset: {name}"):
            studio.nth(index).click()
            ui.api("POST", "/api/notebooklm/query", 200, 60)
            ui.api("POST", "/api/notebooklm/notes", 200, 60)
    with ui.case("NotebookLM", "an empty note is refused", NO):
        ui.click("#btnNlmToggleAddNote")
        ui.shown("#nlmNewNoteBox")
        ui.click("#btnNlmSaveNote")
        ui.toast("note content")
    with ui.case("NotebookLM", "save a note and delete it"):
        ui.fill("#nlmNoteTitleInput", "Mine")
        ui.fill("#nlmNoteContentInput", "text")
        ui.click("#btnNlmSaveNote")
        ui.toast("Studio Note saved")
        ui.click('[onclick^="deleteStudioNote"]')
        ui.toast("Deleted Studio Note")
    with ui.case("NotebookLM", "sources and answers: remove, save, copy", STUB):
        real = ui.js("fetch('/api/notebooklm/status').then(r => r.json())")
        real["synced_sources"] = [
            {"remote_id": "s1", "title": "A paper", "source": "a.pdf", "origin": "notebooklm"}
        ]
        real["recent_qa"] = [
            {"question": "q", "answer": "grounded answer", "citations": ["c1"], "cached": True}
        ]
        stub(ui, "**/api/notebooklm/status**", real)
        stub(ui, "**/api/notebooklm/sources**", {"ok": True, "removed": True})
        ui.js("loadNotebookLMStatus()")
        ui.click('[onclick^="saveAnswerToStudioNote"]')
        ui.toast("Saved to Studio Notes")
        ui.click('#nlmQaHistory [onclick^="navigator.clipboard"]')
        ui.toast("Copied grounded answer")
        ui.click('[onclick^="deleteNotebookLMSource"]')
        ui.api("DELETE", "/api/notebooklm/sources")
        ui.page.unroute("**/api/notebooklm/status**")
        ui.page.unroute("**/api/notebooklm/sources**")


@flow
def memory(ui: UI, paths: Paths) -> None:
    tab(ui, "Memory")
    with ui.case("Memory", "shows files, timeline and counts"):
        ui.has("#memoryFiles", "DECISIONS")
        ui.has("#memoryTimeline", "Use booktabs")
    with ui.case("Memory", "refresh picks up a new entry"):
        target = paths["paper"] / ".agents" / "memory" / "DECISIONS.md"
        target.write_text(target.read_text("utf-8") + "## 2026-12-09 Second\nx\n", "utf-8")
        ui.click("#btnRefreshMemory")
        ui.has("#memoryTimeline", "Second")
    with ui.case("Memory", "open a memory file in the editor"):
        ui.click('#memoryFiles [onclick^="openMemoryFile"]')
        ui.shown("#tabIde")
        ui.has("#currentFileLabel", "DECISIONS.md")
    skill = paths["paper"] / ".agents" / "skills" / "mem_skill" / "SKILL.md"
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text("# Skill\n", encoding="utf-8")
    with ui.case("Memory", "open a project skill"):
        ui.home()
        tab(ui, "Memory")
        ui.click("#btnRefreshMemory")
        ui.shown('#memorySkills [onclick^="openMemoryFile"]')
        ui.click('#memorySkills [onclick^="openMemoryFile"]')
        ui.shown("#tabIde")


@flow
def tickets(ui: UI, paths: Paths) -> None:
    paper = paths["paper"]
    with ui.case("Issues", "a ticket from the selection pre-fills the form"):
        open_file(ui, "main.tex")
        ui.api("GET", "/api/files/content")
        ui.page.wait_for_timeout(500)  # the reload puts the text back before it is selected
        select_text(ui, "Attention is useful")
        ui.click("#btnTicketFromSelection")
        ui.shown("#issueForm")
        ui.true("document.getElementById('issueFormTarget').value.includes('main.tex')")
    with ui.case("Issues", "Cancel closes the form"):
        ui.click('#issueForm button:has-text("Cancel")')
        ui.gone("#issueForm")
    with ui.case("Issues", "a ticket without selection is refused", NO):
        ui.home()
        ui.true("!!window.cmView", 30)  # the editor comes from the CDN
        ui.js("window.cmView.dispatch({selection: {anchor: 0}})")
        ui.click("#btnTicketFromSelection")
        ui.toast("Select the LaTeX lines first")
    tab(ui, "Issues")
    with ui.case("Issues", "Browse… picks the target among the files of the paper"):
        ui.click(ui.on("showIssueForm()"))
        ui.click("#btnIssueBrowse")
        ui.fill("#issueTargetFilter", "intro")
        ui.page.locator("#issueTargetFilter").press("Enter")
        ui.click('#issueTargetList button:has-text("sections/intro.tex")')
        ui.gone("#issueTargetPicker")
        ui.true("document.getElementById('issueFormTarget').value === 'sections/intro.tex'")
        ui.click("#btnIssueBrowse")
        ui.shown("#issueTargetPicker")
        ui.click("#btnIssueBrowse")
        ui.gone("#issueTargetPicker")
    with ui.case("Issues", "create a ticket"):
        ui.click(ui.on("showIssueForm()"))
        ui.fill("#issueFormSource", "reviewer 1")
        ui.fill("#issueFormTarget", "main.tex")
        ui.fill("#issueFormRequest", "Clarify the introduction.")
        ui.page.locator("#issueFormSource").press("Enter")
        ui.toast("Created")
    with ui.case("Issues", "refresh and filter by status and source"):
        ui.click(ui.on("loadIssues()"))
        ui.api("GET", "/api/issues")
        ui.page.locator("#issueStatusFilter").select_option("resolved")
        ui.until(lambda: ui.page.locator('[onclick^="selectIssue"]').count() == 0, "none resolved")
        ui.page.locator("#issueStatusFilter").select_option("")
        ui.page.locator("#issueSourceFilter").select_option("reviewer 1")
        ui.shown('[onclick^="selectIssue"]')
    with ui.case("Issues", "select it and save guidance"):
        ui.click('[onclick^="selectIssue"]')
        ui.page.locator("#issueDetail textarea").first.fill("Keep it short.")
        ui.click('[onclick^="saveIssueGuidance()"]')
        ui.api("PUT", "/api/issues/.*")

    def submit_fix() -> None:
        listed = ui.js("fetch('/api/issues').then(r => r.json())")
        items = listed.get("issues", listed) if isinstance(listed, dict) else listed
        issue_id = next(i["id"] for i in items if i["status"] != "resolved")
        text = (paper / "main.tex").read_text(encoding="utf-8")
        (paper / "main.tex").write_text(text + f"% {issue_id} {len(ui.results)}\n", "utf-8")
        git(paper, "commit", "-qm", "reword", "--", "main.tex")
        done = ui.js(
            """args => fetch('/api/mcp/call', {method: 'POST', headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({tool: 'leafgit_issue_submit_fix', arguments: args})}).then(r => r.status)""",
            {
                "issue_id": issue_id,
                "commit": git(paper, "rev-parse", "HEAD"),
                "response": "Reworded.",
            },
        )
        assert done == 200, f"submit_fix -> {done}"
        ui.click(ui.on("loadIssues()"))
        ui.click(f'[onclick*="{issue_id}"]')

    with ui.case("Issues", "ask for changes needs words", NO):
        submit_fix()
        ui.click('[onclick^="requestIssueChanges()"]')
        ui.toast("Write what to change")
    with ui.case("Issues", "request changes sends it back"):
        ui.page.locator("#issueDetail textarea").last.fill("Shorter still.")
        ui.click('[onclick^="requestIssueChanges()"]')
        ui.api("POST", "/api/issues/.*/reject")
    with ui.case("Issues", "approve"):
        submit_fix()
        ui.click('[onclick^="approveIssue()"]')
        ui.api("POST", "/api/issues/.*/approve")


@flow
def tikz_editor(ui: UI, paths: Paths) -> None:
    main = paths["paper"] / "main.tex"
    original = main.read_text("utf-8")
    block = "\\begin{tikzpicture}\n\\draw[->] (0,0) -- (2,0);\n\\end{tikzpicture}"
    main.write_text(original + "\n" + block + "\n", "utf-8")  # on disk: a reload cannot undo it
    open_file(ui, "refs.bib")  # leave main.tex first so that opening it reads the new text
    open_file(ui, "main.tex")
    ui.true("window.getEditorValue().includes('tikzpicture')")
    with ui.case("TikZ", "the editor finds the block and previews it"):
        ui.click("#btnTikz")
        ui.shown("#tikzModal")
        ui.api("POST", "/api/tikz/blocks")
        ui.has("#tikzBlockSelect", "tikzpicture")
        ui.api("POST", "/api/tikz/render", 200, 60)
        ui.has("#tikzStatus", "Preview ✓", 60)
        ui.shown("#tikzPreview")
    with ui.case("TikZ", "typing renders again after a pause"):
        ui.fill("#tikzCode", block.replace("(2,0)", "(3,1)"))
        ui.api("POST", "/api/tikz/render", 200, 60)
        ui.has("#tikzStatus", "Preview ✓", 60)
    with ui.case("TikZ", "a palette snippet is added to the code"):
        ui.click("#tikzSnippet1")
        ui.true("document.getElementById('tikzCode').value.includes('circle')")
    with ui.case("TikZ", "a broken block shows the LaTeX error", NO):
        ui.fill("#tikzCode", "\\begin{tikzpicture}\\undefinedmacro\\end{tikzpicture}")
        ui.click(ui.on("tikzRenderNow()"))
        ui.has("#tikzErrors", "Undefined control sequence", 60)
        ui.has("#tikzStatus", "failed")
    with ui.case("TikZ", "a new block starts from a template"):
        ui.page.locator("#tikzBlockSelect").select_option("new")
        ui.true("document.getElementById('tikzCode').value.includes('\\\\node')")
        ui.has("#tikzInsertBtn", "Insert into document")
        ui.has("#tikzStatus", "Preview ✓", 60)
    with ui.case("TikZ", "Replace puts the edited block back into the document"):
        ui.page.locator("#tikzBlockSelect").select_option("0")
        ui.fill("#tikzCode", block.replace("(2,0)", "(5,5)"))
        ui.click(ui.on("tikzInsert()"))
        ui.gone("#tikzModal")
        ui.true("window.getEditorValue().includes('(5,5)')")
        ui.toast("TikZ block replaced")
    with ui.case("TikZ", "an empty block is not inserted", NO):
        ui.click("#btnTikz")
        ui.shown("#tikzModal")
        ui.fill("#tikzCode", "  ")
        ui.click(ui.on("tikzInsert()"))
        ui.toast("Nothing to insert")
    with ui.case("TikZ", "the ✕ button closes the editor"):
        ui.click(ui.on("tikzClose()"))
        ui.gone("#tikzModal")
    main.write_text(original, "utf-8")
    open_file(ui, "refs.bib")
    open_file(ui, "main.tex")


@flow
def conflicts(ui: UI, paths: Paths) -> None:
    paper = make_paper(paths["papers"] / "clash", {"main.tex": "one\n", "b.tex": "two\n"})
    remote = paths["base"] / "overleaf" / OTHER_ID
    for name in ("main.tex", "b.tex"):
        (remote / name).write_text((paper / name).read_text("utf-8"), "utf-8")
    post = """async ([url, body]) => (await fetch(url, {method: 'POST',
      headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)})).status"""
    project = {"name": "clash", "local_path": str(paper), "overleaf_id": OTHER_ID}
    ui.js(post, ["/api/projects", project])
    ui.js(post, ["/api/projects/clash/activate", {}])
    ui.js(post, ["/api/sync/3way", {"push_github": False}])
    ui.home()

    def collide(word: str) -> None:
        for name in ("main.tex", "b.tex"):
            (paper / name).write_text(f"mine {word}\n", "utf-8")
            (remote / name).write_text(f"theirs {word}\n", "utf-8")
        ui.home()
        tab(ui, "Sync")
        ui.click(ui.on("run3WaySync(false)"))
        ui.shown("#conflictBanner", 30)

    def pressed(take: str) -> str:
        return f'#cfMain [data-take="{take}"][aria-pressed="true"]'

    with ui.case("Conflicts", "nothing in conflict: the button says so", NO):
        tab(ui, "Sync")
        ui.click("#btnResolveConflicts")
        ui.toast("No conflict with Overleaf")
    with ui.case("Conflicts", "a conflicting sync shows the pill, which opens the resolver"):
        collide("first")
        ui.click("#conflictBanner")
        ui.shown("#cfMain article")
        ui.has("#cfProgress", "0/2 resolved")
    with ui.case("Conflicts", "the file list switches files"):
        ui.click('[onclick="cfSelectFile(1)"]')
        ui.has("#cfMain h3", "main.tex")
    with ui.case("Conflicts", "pick buttons and an edited result"):
        ui.click("#cfMain article h3")
        ui.click('#cfMain [data-take="local"]')
        ui.shown(pressed("local"))
        ui.click('#cfMain [data-take="edit"]')
        ui.fill("#cfMain textarea", "by hand")
        ui.shown(pressed("edit"))
        ui.has("#cfProgress", "1/2 resolved")
    keys = "conflicts: keys move, pick, edit and close"
    with ui.case("Conflicts", "keyboard: move, pick, edit and close", listener=keys):
        ui.click("#cfTitle")
        for key in ("[", "2"):
            ui.page.keyboard.press(key)
        ui.shown(pressed("remote"))
        for key in ("j", "k", "]", "n", "3"):
            ui.page.keyboard.press(key)
        ui.page.keyboard.press("e")
        ui.true("document.activeElement.tagName === 'TEXTAREA'")
        ui.page.keyboard.press("Escape")
        ui.page.keyboard.press("Escape")
        ui.gone("#conflictModal")
    with ui.case("Conflicts", "reload, cancel, and the sync card button"):
        ui.click("#btnResolveConflicts")
        ui.shown("#cfMain article")
        ui.click("#cfReload")
        ui.api("GET", "/api/conflicts")
        ui.click("#cfCancel")
        ui.gone("#conflictModal")
    with ui.case("Conflicts", "all Overleaf, all local, review and back"):
        ui.click("#conflictBanner")
        ui.click("#cfAllRemote")
        ui.has("#cfProgress", "2/2 resolved")
        ui.click("#cfAllLocal")
        ui.click("#cfReview")
        ui.shown("#cfApply")
        ui.click("#cfBack")
        ui.gone("#cfApply")
    with ui.case("Conflicts", "apply is refused when Overleaf moved", NO):
        (remote / "main.tex").write_text("theirs again\n", "utf-8")
        ui.click("#cfReview")
        ui.click("#cfApply")
        ui.api("POST", "/api/conflicts/apply", 409, 60)
        ui.toast("Overleaf changed")
    with ui.case("Conflicts", "apply merges and syncs the chosen versions"):
        ui.click("#cfAllLocal")
        ui.click("#cfReview")
        ui.click("#cfApply")
        ui.gone("#conflictModal", 60)
        ui.toast("Conflicts resolved", 60)
        ui.until(lambda: (remote / "main.tex").read_text("utf-8") == "mine first\n", "sent")
        ui.gone("#conflictBanner")
    with ui.case("Conflicts", "the other source is a link away"):
        other = {"source": "overleaf", "label": "Overleaf", "token": "t", "branch": "main"}
        file = {"path": "main.tex", "kind": "renamed", "binary": False, "segments": []}
        stub(ui, "**/api/conflicts*", {**other, "files": [file], "other_sources": ["github"]})
        tab(ui, "Sync")
        ui.click("#btnResolveConflicts")
        ui.click("#cfOtherSource")
        ui.api("GET", "/api/conflicts")
        ui.click("#cfCancel")  # first: an answer without the stub would close the window itself
        ui.gone("#conflictModal")
        ui.page.unroute_all()
    with ui.case("Conflicts", "unsaved text in the editor must be saved first", NO):
        collide("second")
        ui.has("#currentFileLabel", "main.tex")
        ui.js("window.setEditorValue('typed, not saved')")
        ui.click("#conflictBanner")
        ui.toast("Save main.tex first")
        ui.gone("#conflictModal")
    ui.js(post, ["/api/projects/matrix/activate", {}])


@flow
def v17_workspace(ui: UI, paths: Paths) -> None:
    tab(ui, "Agents")
    with ui.case("Control bar", "2-col Model Picker, search, refresh, effort and usage ring"):
        ui.click("#btnModelPicker")
        ui.shown("#modelPickerPopover")
        ui.api("GET", "/api/agent/scanner", 200, 20)
        ui.click("#btnRefreshScanner")
        ui.api("GET", "/api/agent/scanner", 200, 20)
        ui.fill("#modelPickerSearch", "opus")
        ui.fill("#modelPickerSearch", "")
        ui.page.locator("#modelPickerProviders button").first.click()
        ui.page.locator("#modelPickerModels button").first.click()
        ui.gone("#modelPickerPopover")
        ui.click("#btnModelPicker")
        ui.page.locator("#effortSlider").fill("2")
        ui.page.locator("#effortSlider").dispatch_event("input")
        ui.has("#effortValueLabel", "high")
        ui.click('#effortPoints [data-effort-point="medium"]')
        ui.has("#effortValueLabel", "medium")
        ui.click("#usageRingBtn")
        ui.shown("#usageRingPopover")
        ui.click("#usageRingBtn")
        ui.gone("#usageRingPopover")
    with ui.case(
        "Control bar", "the picker names Not logged in, Missing CLI and Rate-limited", STUB
    ):
        model = {"id": "m1", "label": "Model one", "tier": "Fast"}
        stub(
            ui,
            "**/api/agent/scanner*",
            {
                "providers": {
                    "claude": {"provider": "claude", "status": "available", "models": [model]},
                    "codex": {"provider": "codex", "status": "not_logged_in", "models": []},
                    "agy": {"provider": "agy", "status": "missing_cli", "models": []},
                    "gemini": {
                        "provider": "gemini",
                        "status": "rate_limited",
                        "cooldown_reason": "Rate limit (HTTP 429)",
                        "models": [],
                    },
                }
            },
        )
        ui.js("scanAgentModels(true)")
        ui.click("#btnModelPicker")
        ui.shown("#modelPickerPopover")
        ui.until(
            lambda: ui.page.locator("#modelPickerProviders [data-picker-status]").count() == 3,
            "three provider notes",
        )
        ui.has('#modelPickerProviders [data-picker-provider="codex"]', "Not logged in")
        ui.has('#modelPickerProviders [data-picker-provider="agy"]', "Missing CLI")
        ui.has('#modelPickerProviders [data-picker-provider="gemini"]', "Rate-limited")
        ui.gone('#modelPickerProviders [data-picker-provider="claude"] [data-picker-status]')
        ui.click("#btnModelPicker")
        ui.page.unroute("**/api/agent/scanner*")
        ui.js("scanAgentModels(true)")
    with ui.case(
        "Control bar", "the ring shows the context, turns amber and compacts on request", STUB
    ):
        # The ring is red while the scanner says the model is rate-limited, and earlier chat
        # cases leave a fake rate limit behind for a while: give the ring an available Claude.
        stub(
            ui,
            "**/api/agent/scanner*",
            {"providers": {"claude": {"provider": "claude", "status": "available", "models": []}}},
        )
        ui.js("scanAgentModels(true)")
        ui.true(
            "window.v17ScannerData?.providers?.claude?.status === 'available'"
            " && !window.v17ScannerData?.providers?.codex"
        )
        ui.js(
            """async () => {
              const s = await fetch('/api/agent/sessions', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({agent_name: 'claude', session_title: 'Ring', user_intent: '',
                                      agent_response_summary: ''}),
              }).then(r => r.json());
              await selectAgentSession(s.id);
            }"""
        )
        stub(
            ui,
            "**/api/agent/context/*",
            {"context_tokens": 160000, "max_tokens": 200000, "percent": 80, "checkpoint_sha": ""},
        )
        ui.js("refreshUsageRing()")
        ui.has("#usageRingPct", "80%")
        ui.true("document.getElementById('usageRingArc').getAttribute('stroke') === '#f59e0b'")
        stub(
            ui,
            "**/api/agent/context/*",
            {"context_tokens": 190000, "max_tokens": 200000, "percent": 95, "checkpoint_sha": ""},
        )
        ui.js("refreshUsageRing()")
        ui.true("document.getElementById('usageRingArc').getAttribute('stroke') === '#f43f5e'")
        ui.click("#usageRingBtn")
        ui.has("#usagePopoverBody", "190,000 / 200,000")
        ui.click("#btnUsageCompact")
        ui.api("POST", "/api/remote-sync/dispatch")
        ui.gone("#usageRingPopover")
        ui.has("#agentChatTimeline", "Nothing to compact yet", 40)
        ui.shown("#agentChatTimeline")  # not the terminal
        ui.page.unroute("**/api/agent/context/*")
        ui.js("refreshUsageRing()")
        ui.has("#usageRingPct", "—")
        ui.true("document.getElementById('usageRingArc').getAttribute('stroke') === '#10b981'")
    with ui.case(
        "Control bar", "a late answer of an older ring refresh does not paint over a newer one"
    ):
        # Two refreshes at once (opening a chat, a model change, a turn ending): the first
        # answer comes last. The ring must show the newer one (80%, amber), not "—".
        ui.js(
            """async () => {
              const real = window.fetch;
              let n = 0;
              window.fetch = (url, opts) => {
                if (!String(url).includes('/api/agent/context/')) return real(url, opts);
                n += 1;
                const body = n === 1 ? {percent: null}
                  : {context_tokens: 160000, max_tokens: 200000, percent: 80, checkpoint_sha: ''};
                const reply = new Response(JSON.stringify(body),
                  {status: 200, headers: {'Content-Type': 'application/json'}});
                return new Promise(r => setTimeout(() => r(reply), n === 1 ? 800 : 0));
              };
              try {
                const older = refreshUsageRing();
                await refreshUsageRing();
                await older;
              } finally {
                window.fetch = real;
              }
            }"""
        )
        ui.has("#usageRingPct", "80%")
        ui.true("document.getElementById('usageRingArc').getAttribute('stroke') === '#f59e0b'")
        ui.page.unroute("**/api/agent/scanner*")
        ui.js("scanAgentModels(true)")
        ui.js("refreshUsageRing()")
    with ui.case(
        "Control bar", "a chat reload that began before a model pick keeps the picked model"
    ):
        # The chat is reloaded (a turn ending, an event) and its answer, still naming Claude,
        # comes after the author picked Codex: the picker must stay on Codex (RA13).
        ui.js(
            """async () => {
              const real = window.fetch;
              const id = selectedAgentSessionId;
              await real(`/api/agent/sessions/${id}/model`, {method: 'PATCH',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({agent_name: 'claude', model_name: null})});
              window.fetch = (url, opts) => {
                if (!String(url).endsWith(`/api/agent/sessions/${id}`) || (opts && opts.method))
                  return real(url, opts);
                return real(url, opts).then(r => new Promise(done => setTimeout(() => done(r), 800)));
              };
              try {
                const reload = selectAgentSession(id);
                await new Promise(done => setTimeout(done, 50));
                selectScannerModel('codex', '', 'Auto');
                await reload;
              } finally {
                window.fetch = real;
              }
            }"""
        )
        ui.true("document.getElementById('activeChatAgentSelect').value === 'codex'")
        ui.js("selectScannerModel('claude', '', 'Auto')")
    with ui.case("Settings", "the account badges stay on one line after the status refresh"):
        settings(ui, "accounts")
        ui.has("#authGithubBadge", "Connected")
        for badge in ("authGithubBadge", "authOverleafBadge", "authNotebookLMBadge"):
            ui.true(f"getComputedStyle(document.getElementById('{badge}')).whiteSpace === 'nowrap'")
        ui.click(ui.on("closeAuthModal()"))
        tab(ui, "Agents")
    with ui.case("Permissions", "protect_main_branch toggle, Direct Mode badge and Undo Run"):
        settings(ui, "paper")
        ui.page.locator("#chkProtectMainBranch").uncheck()
        ui.api("POST", "/api/projects/.*/protect-main")
        ui.click(ui.on("closeAuthModal()"))
        tab(ui, "Agents")
        ui.shown("#directModeBadge")
        ui.page.locator("#permissionSelect").select_option("accept_edits")
        ui.click("#btnUndoDirectRun")
        ui.api("POST", "/api/worktrees/undo-checkpoint")
        settings(ui, "paper")
        ui.page.locator("#chkProtectMainBranch").check()
        ui.api("POST", "/api/projects/.*/protect-main")
        ui.click(ui.on("closeAuthModal()"))
    with ui.case("Worktrees", "create, switch, Merge Center, validate, sync, resolve and delete"):
        tab(ui, "Agents")
        ui.js("window.__origPrompt = window.prompt; window.prompt = () => 'ui-wt';")
        ui.click("#btnNewWorktree")
        ui.js("window.prompt = window.__origPrompt;")
        ui.api("POST", "/api/worktrees")
        ui.page.locator("#worktreeSelect").select_option("main")
        ui.api("POST", "/api/worktrees/main/activate")
        ui.page.locator("#worktreeSelect").select_option("wt-ui-wt")
        ui.api("POST", "/api/worktrees/wt-ui-wt/activate")
        ui.toast("Switched workspace to wt-ui-wt")
        ui.click("#btnOpenMergeCenter")
        ui.shown("#mergeCenterModal")
        ui.api("GET", "/api/worktrees/wt-ui-wt/merge-preview")
        ui.has("#mergePickFiles", "Nothing to merge")
        ui.click("#btnSyncFromMain")
        ui.api("POST", "/api/worktrees/wt-ui-wt/sync-from-main")
        ui.js(  # in one step: a preview that arrives in between hides the button again
            "() => { const b = document.getElementById('btnAiResolveConflicts'); b.classList.remove('hidden'); b.click(); }"
        )
        ui.api("POST", "/api/worktrees/wt-ui-wt/resolve-conflicts")
        # Nothing to merge: no button offers it. A change shows up by itself, and the button too.
        ui.gone("#btnMergeIntoMain")
        landed = paths["paper"] / "from-wt.tex"
        source = paths["paper"] / ".leafgit" / "worktrees" / "ui-wt" / "from-wt.tex"
        source.write_text("From the worktree.\n", encoding="utf-8")
        ui.shown("#btnMergeIntoMain")
        ui.click("#btnValidateMerge")
        ui.api("POST", "/api/worktrees/wt-ui-wt/validate")
        ui.click("#btnMergeIntoMain")
        ui.api("POST", "/api/worktrees/wt-ui-wt/merge")
        ui.gone("#mergeCenterModal")
        assert landed.is_file()
        ui.click("#btnHeaderWorktreeSwitcher")
        ui.shown('#headerWorktreeList > div:has-text("ui-wt") [data-in-main]')
        ui.click("#btnHeaderWorktreeSwitcher")
        ui.click("#btnOpenMergeCenter")
        ui.shown("#mergeCenterModal")
        ui.has("#mergePickFiles", "Nothing to merge")
        ui.gone("#btnMergeIntoMain")
        ui.gone("#btnMergeSelected")
        landed.unlink()  # dropped in main: it can be merged again
        ui.shown("#btnMergeIntoMain")
        ui.js("window.__origConfirm = window.confirm; window.confirm = () => true;")
        ui.click("#btnDeleteWorktreeCenter")
        ui.js("window.confirm = window.__origConfirm;")
        ui.api("DELETE", "/api/worktrees/wt-ui-wt")
        ui.gone("#mergeCenterModal")
        ui.click("#btnOpenMergeCenter")
        ui.toast("Switch to a Worktree")
        ui.js("document.getElementById('mergeCenterModal').classList.remove('hidden')")
        ui.click("#btnCloseMergeCenter")
        ui.gone("#mergeCenterModal")
    with ui.case(
        "Header Worktree Switcher",
        "refresh, create, switch, merge, and delete worktrees from top header bar",
    ):
        ui.click("#btnHeaderWorktreeSwitcher")
        ui.shown("#headerWorktreePopover")
        ui.click('#headerWorktreePopover button[title="Refresh worktrees"]')
        ui.api("GET", "/api/worktrees")
        ui.click("#btnHeaderCreateWorktree")
        ui.fill("#headerNewWorktreeInput", "hdr-wt")
        ui.page.locator("#headerNewWorktreeInput").press("Enter")
        ui.api("POST", "/api/worktrees")
        ui.has("#headerWorktreeLabel", "hdr-wt")
        ui.page.locator(
            '#headerWorktreeList > div:has-text("Primary repository") button:has-text("Switch")'
        ).first.click()
        ui.api("POST", "/api/worktrees/main/activate")
        ui.click("#btnHeaderWorktreeSwitcher")
        ui.shown("#headerWorktreePopover")
        ui.page.locator(
            '#headerWorktreeList > div:has-text("hdr-wt") button:has-text("Switch")'
        ).first.click()
        ui.api("POST", "/api/worktrees/wt-hdr-wt/activate")
        ui.click("#btnHeaderWorktreeSwitcher")
        ui.shown("#headerWorktreePopover")
        ui.page.locator(
            '#headerWorktreeList > div:has-text("hdr-wt") button[title="Open Merge Center"]'
        ).first.click()
        ui.shown("#mergeCenterModal")
        ui.click("#btnCloseMergeCenter")
        ui.gone("#mergeCenterModal")
        ui.click("#btnHeaderWorktreeSwitcher")
        ui.shown("#headerWorktreePopover")
        ui.js("window.__origConfirm = window.confirm; window.confirm = () => true;")
        ui.page.locator(
            '#headerWorktreeList > div:has-text("hdr-wt") button[title="Delete worktree"]'
        ).first.click()
        ui.js("window.confirm = window.__origConfirm;")
        ui.api("DELETE", "/api/worktrees/wt-hdr-wt")
        ui.click("#btnHeaderWorktreeSwitcher")
        ui.gone("#headerWorktreePopover")
    with ui.case(
        "Worktrees & Merge Tab",
        "dedicated tab with per-file Unified/Split diff, IDE switch, validate, sync, merge, delete",
    ):
        tab(ui, "Worktrees")
        ui.shown("#tabWorktrees")
        ui.click("#btnWtTabRefresh")
        ui.api("GET", "/api/worktrees")
        ui.fill("#wtTabNewInput", "diff-tab")
        ui.click("#btnWtTabCreate")
        ui.api("POST", "/api/worktrees")
        ui.page.locator('#wtTabList > div:has-text("diff-tab")').first.click()
        ui.api("GET", "/api/worktrees/wt-diff-tab/diff")
        # Make an edit inside wt-diff-tab via IDE API so per-file diff card renders
        ui.click("#btnWtTabOpenIde")
        ui.shown("#tabIde")
        ui.api("POST", "/api/worktrees/wt-diff-tab/activate")
        ui.js(
            "fetch('/api/files/content', {method:'PUT', headers:{'Content-Type':'application/json'},"
            " body: JSON.stringify({path:'main.tex', content: window.cmView.state.doc.toString() + '\\n% tab-diff-line\\n'})})"
        )
        ui.api("PUT", "/api/files/content")
        tab(ui, "Worktrees")
        ui.shown("#tabWorktrees")
        ui.api("GET", "/api/worktrees/wt-diff-tab/diff")
        ui.page.locator('#wtTabFileList button:has-text("main.tex")').first.click()
        ui.page.locator('#wtTabFileList button:has-text("All changed files")').first.click()
        ui.click("#btnWtDiffSplit")
        ui.click("#btnWtDiffUnified")
        ui.page.locator('#wtTabDiffViewer button:has-text("Edit in IDE")').first.click()
        ui.shown("#tabIde")
        tab(ui, "Worktrees")
        ui.shown("#tabWorktrees")
        ui.page.locator('#wtTabList button:has-text("Open IDE")').first.click()
        ui.shown("#tabIde")
        tab(ui, "Worktrees")
        ui.shown("#tabWorktrees")
        ui.page.locator(
            '#wtTabList > div:has-text("diff-tab") button:has-text("Open IDE")'
        ).first.click()
        ui.shown("#tabIde")
        tab(ui, "Worktrees")
        ui.shown("#tabWorktrees")
        ui.page.locator('#wtTabList > div:has-text("diff-tab")').first.click()
        ui.shown("#wtTabDirtyBar")
        ui.fill("#wtTabCommitInput", "commit diff-tab edit")
        ui.page.locator("#wtTabCommitInput").press("Shift")
        ui.mark = len(ui.responses)
        ui.click("#btnWtTabCommit")
        ui.api("POST", "/api/worktrees/wt-diff-tab/commit", 200)
        ui.gone("#wtTabDirtyBar")
        # Choose parts: untick everything, tick the one hunk back and merge only that.
        ui.click("#btnWtTabMergePick")
        ui.shown("#mergeCenterModal")
        ui.api("GET", "/api/worktrees/wt-diff-tab/merge-preview")
        ui.has("#mergePickFiles", "main.tex")
        ui.has("#mergePickHunks", "% tab-diff-line")
        ui.js("document.getElementById('mergePickDirty').classList.remove('hidden')")
        ui.click("#btnMergePickCommit")
        ui.api("POST", "/api/worktrees/wt-diff-tab/commit", 200)
        ui.page.locator('#mergePickFiles [data-merge-file="main.tex"]').click()
        ui.page.locator("#mergePickFiles [data-merge-file-check]").first.uncheck()
        ui.has("#mergePickCount", "0 of 1 part")
        ui.click("#btnMergePickAll")
        ui.has("#mergePickCount", "1 of 1 part")
        ui.click("#btnMergePickNone")
        ui.until(
            lambda: ui.js("document.getElementById('btnMergeSelected').disabled"),
            "Merge selected is disabled when nothing is picked",
        )
        ui.page.locator('#mergePickHunks [data-merge-hunk-check="0"]').check()
        ui.has("#mergePickCount", "1 of 1 part")
        ui.click("#btnMergeSelected")
        ui.api("POST", "/api/worktrees/wt-diff-tab/merge-selected", 200)
        ui.until(
            lambda: "% tab-diff-line" in (paths["paper"] / "main.tex").read_text("utf-8"),
            "picked hunk merged into main.tex",
        )
        ui.has("#mergePickFiles", "Nothing to merge")
        ui.click("#btnCloseMergeCenter")
        ui.gone("#mergeCenterModal")
        tab(ui, "Worktrees")
        ui.page.locator('#wtTabList > div:has-text("diff-tab")').first.click()
        # Merged, not committed: the page says so instead of offering the merge again.
        ui.has("#wtTabInMain", "1 file(s) are not committed yet")
        ui.gone("#btnWtTabMerge")
        ui.gone("#btnWtTabMergePick")
        ui.has("#wtTabFileList", "✓ in main")
        ui.has("#wtTabDiffViewer", "Nothing is left to merge")
        ui.has('#wtTabList > div:has-text("diff-tab")', "✓ In main")
        ui.page.locator('#wtTabFileList button:has-text("main.tex")').first.click()
        ui.has("#wtTabDiffViewer", "% tab-diff-line")
        ui.page.locator("#wtTabFileList button").first.click()
        ui.click("#btnWtTabGoCommit")
        ui.shown("#tabSync")
        tab(ui, "Worktrees")
        # An edit made by anyone shows without a refresh, and only what is new to main.
        tex = paths["paper"] / ".leafgit" / "worktrees" / "diff-tab" / "main.tex"
        tex.write_text("% live line\n" + tex.read_text("utf-8"), encoding="utf-8")
        ui.has("#wtTabDiffViewer", "% live line")
        ui.shown("#btnWtTabMerge")
        ui.gone("#wtTabInMain")
        assert "+% tab-diff-line" not in ui.js("window.wtTabDiffData.files[0].patch")
        ui.click("#btnWtTabSync")
        ui.api("POST", "/api/worktrees/wt-diff-tab/sync-from-main")
        ui.js("document.getElementById('btnWtTabAiResolve').classList.remove('hidden')")
        ui.click("#btnWtTabAiResolve")
        ui.api("POST", "/api/worktrees/wt-diff-tab/resolve-conflicts")
        ui.js("document.getElementById('wtTabConflictBox').classList.remove('hidden')")
        ui.click("#btnWtTabApplyResolutions")
        ui.api("POST", "/api/worktrees/wt-diff-tab/apply-resolutions", 200)
        ui.js("document.getElementById('btnWtTabAbortMerge').classList.remove('hidden')")
        ui.click("#btnWtTabAbortMerge")
        ui.api("POST", "/api/worktrees/wt-diff-tab/abort-merge", 200)
        ui.click("#btnWtTabValidate")
        ui.api("POST", "/api/worktrees/wt-diff-tab/validate")
        ui.click("#btnWtTabMerge")
        ui.api("POST", "/api/worktrees/wt-diff-tab/merge", 200)
        ui.until(
            lambda: "% live line" in (paths["paper"] / "main.tex").read_text("utf-8"),
            "worktree edit merged into main.tex",
        )
        ui.gone("#btnWtTabMerge")
        ui.shown("#wtTabInMain")
        ui.js("window.__origConfirm = window.confirm; window.confirm = () => true;")
        ui.click("#btnWtTabDelete")
        ui.js("window.confirm = window.__origConfirm;")
        ui.api("DELETE", "/api/worktrees/wt-diff-tab")
        git(paths["paper"], "checkout", "-q", "--", "main.tex")
    with ui.case(
        "Merge Center conflicts",
        "settle each conflict region when merging into main and after Update from main",
    ):
        repo = paths["paper"]
        lines = [f"line {i}" for i in range(1, 21)]
        (repo / "conf.tex").write_text("\n".join(lines) + "\n", encoding="utf-8")
        git(repo, "add", "conf.tex")
        git(repo, "commit", "-q", "-m", "conf base")
        ui.js(
            "fetch('/api/worktrees', {method:'POST', headers:{'Content-Type':'application/json'},"
            " body: JSON.stringify({name:'conf-wt', activate:false})})"
        )
        ui.api("POST", "/api/worktrees")
        wt = repo / ".leafgit" / "worktrees" / "conf-wt"
        ui.until(lambda: (wt / "conf.tex").is_file(), "worktree conf-wt checked out")

        def edit(where: Path, changes: dict[int, str], msg: str) -> None:
            text = (where / "conf.tex").read_text(encoding="utf-8").splitlines()
            for idx, value in changes.items():
                text[idx] = value
            (where / "conf.tex").write_text("\n".join(text) + "\n", encoding="utf-8")
            git(where, "commit", "-q", "-am", msg)

        edit(wt, {1: "WT two", 15: "WT sixteen"}, "wt edits")
        edit(repo, {1: "MAIN two"}, "main edit")
        ui.js("switchActiveWorktree('wt-conf-wt').then(() => openMergeCenter())")
        ui.shown("#mergeCenterModal")
        ui.api("GET", "/api/worktrees/wt-conf-wt/merge-preview")
        ui.has("#mergePickHunks", "Conflict 1")
        side = ui.page.locator('#mergePickHunks [data-side-take="theirs"]').first
        side.click()
        ui.has("#mergePickCount", "2 of 2 part")
        ui.page.locator('#mergePickHunks [data-side-take="theirs"]').first.click()
        hunk = '#mergePickHunks [data-merge-hunk="0"]'
        ui.page.locator(f'{hunk} [data-region-take="custom"]').click()
        ui.page.locator(f"{hunk} textarea").fill("HAND two")
        ui.click("#btnMergeSelected")
        ui.api("POST", "/api/worktrees/wt-conf-wt/merge-selected", 200)
        ui.until(
            lambda: (
                (repo / "conf.tex").read_text("utf-8").splitlines()[1:2] == ["HAND two"]
                and "WT sixteen" in (repo / "conf.tex").read_text("utf-8")
            ),
            "hand-settled conflict and the clean hunk are in main",
        )
        edit(wt, {5: "WT six", 18: "WT nineteen"}, "wt six")
        edit(repo, {5: "MAIN six", 18: "MAIN nineteen"}, "main six")
        ui.click("#btnSyncFromMain")
        ui.api("POST", "/api/worktrees/wt-conf-wt/sync-from-main")
        ui.shown("#mergeConflictBox")
        ui.api("GET", "/api/worktrees/wt-conf-wt/conflicts")
        ui.click("#btnAbortSyncMerge")
        ui.api("POST", "/api/worktrees/wt-conf-wt/abort-merge", 200)
        ui.gone("#mergeConflictBox")
        ui.click("#btnSyncFromMain")
        ui.api("POST", "/api/worktrees/wt-conf-wt/sync-from-main")
        ui.shown("#mergeConflictBox")
        ui.has("#mergeConflictCount", "left to settle")
        regions = "#mergeConflictList [data-region]"
        # Line 2 clashes too: the worktree still has its own text, main the hand-made one.
        ui.until(lambda: ui.page.locator(regions).count() == 3, "three conflict regions listed")
        for i, take in enumerate(("theirs", "theirs", "ours")):
            ui.page.locator(regions).nth(i).locator(f'[data-region-take="{take}"]').click()
        ui.has("#mergeConflictCount", "all settled")
        ui.click("#btnApplyConflictChoices")
        ui.api("POST", "/api/worktrees/wt-conf-wt/resolve-regions", 200)
        ui.gone("#mergeConflictBox")
        ui.until(
            lambda: (
                (wt / "conf.tex").read_text("utf-8").splitlines()[1:2] == ["HAND two"]
                and "MAIN six" in (wt / "conf.tex").read_text("utf-8")
                and "WT nineteen" in (wt / "conf.tex").read_text("utf-8")
            ),
            "each region settled as picked in the worktree",
        )
        ui.click("#btnCloseMergeCenter")
        tab(ui, "Worktrees")
        ui.page.locator('#wtTabList > div:has-text("conf-wt")').first.click()
        ui.js("document.getElementById('btnWtTabPickConflicts').classList.remove('hidden')")
        ui.click("#btnWtTabPickConflicts")
        ui.shown("#mergeCenterModal")
        ui.click("#btnCloseMergeCenter")
        ui.js("fetch('/api/worktrees/main/activate', {method:'POST'})")
        ui.api("POST", "/api/worktrees/main/activate")
        ui.js("fetch('/api/worktrees/wt-conf-wt?force=true', {method:'DELETE'})")
        ui.api("DELETE", "/api/worktrees/wt-conf-wt")
    with ui.case(
        "Merge with uncommitted work in main",
        "kept as it is; the conflicting file is settled in a popup, then merged",
    ):
        repo = paths["paper"]
        rows = [f"row {i}" for i in range(1, 11)]
        (repo / "dm.tex").write_text("\n".join(rows) + "\n", encoding="utf-8")
        git(repo, "add", "dm.tex")
        git(repo, "commit", "-q", "-m", "dm base")
        ui.js(
            "fetch('/api/worktrees', {method:'POST', headers:{'Content-Type':'application/json'},"
            " body: JSON.stringify({name:'dm-wt', activate:false})})"
        )
        ui.api("POST", "/api/worktrees")
        wt = repo / ".leafgit" / "worktrees" / "dm-wt"
        ui.until(lambda: (wt / "dm.tex").is_file(), "worktree dm-wt checked out")
        theirs = list(rows)
        theirs[1], theirs[7] = "WT two", "WT eight"
        (wt / "dm.tex").write_text("\n".join(theirs) + "\n", encoding="utf-8")
        git(wt, "commit", "-q", "-am", "wt edits")
        mine = list(rows)
        mine[1] = "MAIN two"
        (repo / "dm.tex").write_text("\n".join(mine) + "\n", encoding="utf-8")
        (repo / "others" / "data").mkdir(parents=True, exist_ok=True)
        (repo / "others" / "data" / "result.json").write_text('{"acc": 1}\n', encoding="utf-8")
        head = git(repo, "rev-parse", "HEAD")
        ui.js("switchActiveWorktree('wt-dm-wt').then(() => openMergeCenter())")
        ui.shown("#mergeCenterModal")
        ui.api("GET", "/api/worktrees/wt-dm-wt/merge-preview")
        ui.has("#mergePickMainDirty", "uncommitted file(s) in main are kept as they are")
        ui.has("#mergePickFiles", "main edited")
        ui.until(lambda: not ui.page.locator("#btnMergeIntoMain").is_disabled(), "button enabled")
        # Cancel in every way: nothing is written.
        ui.click("#btnMergeIntoMain")
        ui.api("POST", "/api/worktrees/wt-dm-wt/merge", 200)
        ui.shown("#localMergeModal")
        ui.has("#localMergeTitle", "Your uncommitted changes in main vs the worktree")
        ui.has("#localMergeBody", "main (uncommitted)")
        ui.has("#localMergeBody", "Keep my main edit")
        ui.has("#localMergeCount", "still to settle")
        assert ui.page.locator("#btnLocalMergeApply").is_disabled(), "apply waits for the choice"
        ui.click("#btnLocalMergeCancel")
        ui.gone("#localMergeModal")
        ui.click("#btnMergeIntoMain")
        ui.shown("#localMergeModal")
        ui.click("#btnLocalMergeClose")
        ui.gone("#localMergeModal")
        ui.click("#btnMergeIntoMain")
        ui.shown("#localMergeModal")
        ui.page.locator("#localMergeBody").press("Escape")
        ui.gone("#localMergeModal")
        ui.click("#btnMergeIntoMain")
        ui.shown("#localMergeModal")
        ui.page.locator("#localMergeModal").click(position={"x": 3, "y": 3})
        ui.gone("#localMergeModal")
        assert git(repo, "rev-parse", "HEAD") == head, "cancelling merged nothing"
        assert "MAIN two" in (repo / "dm.tex").read_text("utf-8")
        # Settle: keep both lines, apply.
        ui.click("#btnMergeIntoMain")
        ui.shown("#localMergeModal")
        region = "#localMergeBody [data-region]"
        ui.page.locator(region).first.locator('[data-region-take="both"]').click()
        ui.has("#localMergeCount", "All 1 file(s) settled")
        ui.click("#btnLocalMergeApply")
        ui.api("POST", "/api/worktrees/wt-dm-wt/merge", 200)
        ui.gone("#localMergeModal")
        ui.toast("uncommitted file(s)")
        ui.toast("not committed: commit them in the Git tab")
        text = (repo / "dm.tex").read_text("utf-8")
        assert "MAIN two\nWT two" in text and "WT eight" in text, text
        # The merge commits nothing (1.31.1): main's history waits for the author.
        assert git(repo, "rev-parse", "HEAD") == head, "the merge made no commit"
        assert git(repo, "show", "HEAD:dm.tex").splitlines()[1] == "row 2"
        assert (repo / "others" / "data" / "result.json").read_text("utf-8") == '{"acc": 1}\n'
        assert "?? others/data/result.json" in git(repo, "status", "--porcelain", "-uall")
        ui.js("fetch('/api/worktrees/main/activate', {method:'POST'})")
        ui.api("POST", "/api/worktrees/main/activate")
    with ui.case(
        "Merge with uncommitted work in main",
        "the Git tab ticks only the merged files, offers the message, and the commit records it",
    ):
        tab(ui, "Sync")
        ui.js("loadGitStatus()")
        ui.has("#gitPendingMerge", "Merged, not committed yet")
        ui.has("#gitPendingMerge", "worktree dm-wt")
        dm_card = '#worktreesMonitorList > div:has-text("dm-wt")'
        ui.js("loadWorktreesMonitor()")
        ui.has(f"{dm_card} [data-wt-merged]", "merged · not committed")  # not "+1 ahead"
        ui.true(
            "JSON.stringify([...document.querySelectorAll('#gitFiles .git-file')]"
            ".filter(b => b.checked).map(b => b.value)) === JSON.stringify(['dm.tex'])"
        )
        ui.true(
            "document.getElementById('commitMessage').value === 'Merge worktree dm-wt into main'"
        )
        ui.click("#btnGitCommit")
        ui.api("POST", "/api/git/commit", 200)
        ui.toast("Committed")
        ui.until(lambda: git(repo, "rev-parse", "HEAD") != head, "the author's commit")
        parents = git(repo, "rev-list", "--parents", "-n1", "HEAD").split()[1:]
        assert parents == [head, git(wt, "rev-parse", "HEAD")], parents  # the worktree is merged
        assert git(repo, "log", "-1", "--format=%s") == "Merge worktree dm-wt into main"
        assert "?? others/data/result.json" in git(repo, "status", "--porcelain", "-uall")
        ui.gone("#gitPendingMerge")
        ui.true("document.getElementById('commitMessage').value === ''")
        ui.js("loadWorktreesMonitor()")
        ui.gone(f"{dm_card} [data-wt-merged]")
        ui.js("fetch('/api/worktrees/wt-dm-wt?force=true', {method:'DELETE'})")
        ui.api("DELETE", "/api/worktrees/wt-dm-wt")
        (repo / "others" / "data" / "result.json").unlink()
    with ui.case(
        "Gemini, Ollama & MCP port",
        "Gemini/Ollama provider tabs, MCP SSE copy, PTY, and dynamic port",
    ):
        tab(ui, "Agents")
        ui.js("selectScannerModel('gemini', 'gemini-2.5-pro', 'Gemini 2.5 Pro')")
        ui.has("#activeModelLabel", "Gemini")
        ui.js("selectScannerModel('ollama', 'qwen2.5:0.5b', 'qwen2.5:0.5b')")
        ui.has("#activeModelLabel", "Ollama")
        ui.js("selectScannerModel('claude', '', 'Auto')")
        ui.js("document.getElementById('sidebarRemoteToolsDetails').open = true;")
        ui.has("#mcpSsePortLabel", "/mcp/sse")
        ui.click('button[title="Copy Gemini MCP SSE URL"]')
        ui.click("#btnSessionViewTerminal")
        ui.click("#btnPtyGemini")
        ui.click("#btnPtyOllama")
        ui.click("#btnSessionViewChat")
        ui.click("#btnInspectorProcesses")
    with ui.case(
        "Popup Chat", "open floating IDE Popup Chat, pick model/effort, and send a message"
    ):
        tab(ui, "Ide")
        ui.click("#btnTogglePopupChat")
        ui.shown("#idePopupChatPanel")
        ui.api("GET", "/api/popup/transcript")
        ui.shown("#popupModelSelect")
        ui.page.locator("#popupModelSelect").select_option(index=0)
        ui.page.locator("#popupModelSelect").dispatch_event("change")
        ui.page.locator("#popupEffortSelect").select_option("high")
        ui.fill("#popupChatInput", "Check intro")
        ui.click("#btnSendPopupChat")
        ui.api("POST", "/api/remote-sync/dispatch")
        ui.click("#btnClosePopupChat")
        ui.gone("#idePopupChatPanel")
    with ui.case(
        "Header Branch Switcher & Account Clone",
        "create/switch branches from header dropdown and clone from leafgit-config",
    ):
        ui.click("#btnHeaderBranchSwitcher")
        ui.shown("#headerBranchPopover")
        ui.api("GET", "/api/scm/branches")
        ui.click('#headerBranchPopover button[title="Refresh branches"]')
        ui.api("GET", "/api/scm/branches")
        ui.fill("#headerNewBranchInput", "qa-branch-enter")
        ui.page.locator("#headerNewBranchInput").press("Enter")
        ui.api("POST", "/api/scm/branches", 201)
        ui.has("#branchBadge", "qa-branch-enter")
        ui.click("#btnHeaderBranchSwitcher")
        ui.shown("#headerBranchPopover")
        ui.fill("#headerNewBranchInput", "qa-branch-btn")
        ui.click("#btnHeaderCreateBranch")
        ui.api("POST", "/api/scm/branches", 201)
        ui.has("#branchBadge", "qa-branch-btn")
        ui.click("#btnHeaderBranchSwitcher")
        ui.shown("#headerBranchPopover")
        ui.page.locator('#headerBranchList button:has-text("main")').first.click()
        ui.api("POST", "/api/scm/branches/switch")
        ui.has("#branchBadge", "main")
        # Exercise cloneAccountProject & Browse folder picker cleanly in Settings > Accounts
        ui.js(
            """(baseDir) => {
            const box = document.getElementById('accountRemoteProjects');
            if (!box) return;
            box.innerHTML = [
              `<input id="accountCloneParent" value="${baseDir}" />`,
              '<button id="btnAccountCloneBrowse" type="button" onclick="togglePathBrowser(\\'accountCloneBrowser\\', document.getElementById(\\'accountCloneParent\\').value)">Browse…</button>',
              '<div id="accountCloneBrowser" class="hidden"></div>',
              '<button id="qaCloneAccountBtn" type="button" onclick="cloneAccountProject(\\'qa-remote\\', \\'me/qa-remote\\', this)">Clone</button>',
            ].join('');
            box.classList.remove('hidden');
        }""",
            str(paths["base"]),
        )
        ui.click("#btnOpenSettings")
        ui.shown("#authModal")
        ui.click("#btnAccountCloneBrowse")
        ui.api("GET", "/api/host/folders", 200)
        ui.shown('#accountCloneBrowser button:has-text("Select")')
        ui.page.locator('#accountCloneBrowser button:has-text("Select")').first.click()
        ui.fill("#accountCloneParent", "/nonexistent-qa")
        ui.click("#qaCloneAccountBtn")
        ui.api("POST", "/api/account/clone", 400)
        ui.click('#authModal button[onclick="closeAuthModal()"]')


@flow
def submission_lifecycle_and_revise_mode(ui: UI, paths: Paths) -> None:
    with ui.case(
        "Submissions",
        "lock R1 and R2, toggle Revise Mode, switch baseline/color/deletions, dual PDFs, decisions, and version badges",
    ):
        tab(ui, "Ide")
        ui.mark = len(ui.responses)
        ui.click("#btnHeaderSubmission")
        ui.shown("#headerSubmissionPopover")
        ui.api("GET", "/api/submissions")
        ui.mark = len(ui.responses)
        ui.click("#btnSubRefresh")
        ui.api("GET", "/api/submissions")
        ui.fill("#subVenueInput", "IEEE TITS")
        ui.fill("#subNoteInput", "Initial submission")
        ui.page.locator("#subAutoCommitChk").check()
        ui.mark = len(ui.responses)
        ui.click("#btnSubmitLock")
        ui.api("POST", "/api/submissions/submit", 201)
        ui.has("#headerSubmissionLabel", "Submitted")
        # Edit main.tex after R1 lock so latexdiff has a real diff
        tex = paths["paper"] / "main.tex"
        tex.write_text(
            tex.read_text(encoding="utf-8").replace(
                "We study it here.", "We study it here with revised experimental evidence."
            ),
            encoding="utf-8",
        )
        # Lock R2 too so baseline selector has 2 locked rounds to switch between
        ui.fill("#subVenueInput", "IEEE TITS")
        ui.fill("#subNoteInput", "Round 2")
        ui.mark = len(ui.responses)
        ui.click("#btnSubmitLock")
        ui.api("POST", "/api/submissions/submit", 201)
        ui.has("#headerSubmissionLabel", "Submitted · R2")
        # Enable Revise Mode and select R1 baseline, color swatch, custom color picker, and deletions
        ui.mark = len(ui.responses)
        ui.page.locator("#chkReviseMode").check()
        ui.api("PATCH", "/api/submissions/revise-mode")
        ui.has("#headerSubmissionLabel", "Revising")
        ui.shown("#pdfReviseControls")
        ui.mark = len(ui.responses)
        ui.page.locator("#subReviseBaseline").select_option("sub-001")
        ui.api("PATCH", "/api/submissions/revise-mode")
        ui.mark = len(ui.responses)
        ui.page.locator("#subColorSwatches button").nth(1).click()
        ui.api("PATCH", "/api/submissions/revise-mode")
        ui.mark = len(ui.responses)
        ui.page.locator("#subReviseColor").fill("#059669")
        ui.api("PATCH", "/api/submissions/revise-mode")
        ui.page.wait_for_timeout(150)
        ui.mark = len(ui.responses)
        ui.page.locator("#chkReviseDeletions").check()
        ui.api("PATCH", "/api/submissions/revise-mode")
        # Close popover and compile both Revise Colored PDF and Clean PDF
        ui.click("#btnHeaderSubmission")
        ui.gone("#headerSubmissionPopover")
        ui.mark = len(ui.responses)
        ui.click("#btnCompile")
        ui.api("POST", "/api/compile", 200, 90)
        ui.click("#btnCompileMenu")
        ui.shown("#compileDropdownMenu")
        ui.mark = len(ui.responses)
        ui.click("#btnCompileCleanPdf")
        ui.api("POST", "/api/compile", 200, 90)
        # Toggle between Revise Colored and Clean PDF preview in the PDF bar
        ui.mark = len(ui.responses)
        ui.click("#btnPdfModeRevise")
        ui.api("GET", "/api/pdf")
        ui.mark = len(ui.responses)
        ui.click("#btnPdfModeClean")
        ui.api("GET", "/api/pdf")
        ui.shown("#pdfDownloadReviseBtn")
        ui.shown("#pdfDownloadCleanBtn")
        # Settings > Project Settings: Revise Mode Appearance
        settings(ui, "paper")
        ui.mark = len(ui.responses)
        ui.page.locator("#settingsReviseSwatches button").first.click()
        ui.api("PATCH", "/api/submissions/revise-mode")
        ui.mark = len(ui.responses)
        ui.page.locator("#settingsReviseColor").fill("#dc2626")
        ui.page.locator("#settingsReviseColor").dispatch_event("change")
        ui.api("PATCH", "/api/submissions/revise-mode")
        ui.mark = len(ui.responses)
        ui.page.locator("#chkSettingsReviseDeletions").uncheck()
        ui.api("PATCH", "/api/submissions/revise-mode")
        ui.click('#authModal button[onclick="closeAuthModal()"]')
        # Decision log buttons: major, minor, reject, accept
        ui.click("#btnHeaderSubmission")
        ui.shown("#headerSubmissionPopover")
        ui.fill("#subDecisionNote", "Reviewer feedback")
        ui.mark = len(ui.responses)
        ui.click("#btnDecisionMajor")
        ui.api("POST", "/api/submissions/decision")
        ui.mark = len(ui.responses)
        ui.click("#btnDecisionMinor")
        ui.api("POST", "/api/submissions/decision")
        ui.mark = len(ui.responses)
        ui.click("#btnDecisionReject")
        ui.api("POST", "/api/submissions/decision")
        ui.has("#headerSubmissionLabel", "Rejected")
        ui.mark = len(ui.responses)
        ui.click("#btnDecisionAccept")
        ui.api("POST", "/api/submissions/decision")
        ui.has("#headerSubmissionLabel", "Accepted")
        ui.click("#btnHeaderSubmission")
        ui.gone("#headerSubmissionPopover")
        # Sync tab Versions list displays ACCEPTED badge on submit-* tag
        tab(ui, "Sync")
        ui.has("#versionList", "ACCEPTED")
        tab(ui, "Ide")

        # Optional v1.25.0 PhD features: Pre-Submit Check, Slides/Poster, OCR modal, Link Diff
        ui.click("#btnHeaderSubmission")
        ui.shown("#headerSubmissionPopover")
        ui.mark = len(ui.responses)
        ui.click("#btnRunPreSubmitCheck")
        ui.api("POST", "/api/submissions/precheck")
        ui.shown("#precheckResults")
        ui.click("#btnOpenPresentationModal")
        ui.shown("#presentationModal")
        ui.page.locator("#presKind").select_option("poster")
        ui.mark = len(ui.responses)
        ui.click("#btnGeneratePresentation")
        ui.api("POST", "/api/presentation/generate", 200, 60)
        ui.click("#btnClosePresentation")
        ui.gone("#presentationModal")

        ui.click("#btnLatexOcr")
        ui.shown("#latexOcrModal")
        ui.click("#btnRunLatexOcr")
        ui.js(
            "() => { document.getElementById('latexOcrOutput').value = 'E=mc^2';"
            " document.getElementById('btnInsertLatexOcr').classList.remove('hidden'); }"
        )
        ui.click("#btnInsertLatexOcr")
        ui.gone("#latexOcrModal")
        ui.click("#btnLatexOcr")
        ui.shown("#latexOcrModal")
        ui.click("#btnCloseLatexOcr")
        ui.gone("#latexOcrModal")


@flow
def v126_features(ui: UI, _paths: Paths) -> None:
    with ui.case(
        "v1.26.0 Features",
        "Simple/Pro mode, Direct Tailscale/ZeroTier share links, and Advisor PDF/Pack",
    ):
        settings(ui, "appearance")
        ui.click("#btnUiModeSimple")
        ui.true("document.documentElement.dataset.uiMode === 'simple'")
        ui.click("#btnUiModePro")
        ui.true("document.documentElement.dataset.uiMode === 'pro'")

        settings(ui, "remote")
        ui.mark = len(ui.responses)
        ui.click("#btnRemoteShareRefresh")
        ui.api("GET", "/api/remote/share")
        ui.js(
            "() => renderRemoteShareState({ listening_all: true, port: 8765,"
            " links: [{ label: 'Tailscale', interface: 'tailscale0', ip: '100.64.0.1',"
            " url: 'http://100.64.0.1:8765' }] })"
        )
        ui.page.locator("#remoteShareLinks button").first.click()
        lan = (
            "{ network: 'lan', label: 'Local LAN', interface: 'wlan0', ip: '192.168.1.5',"
            " url: '%s', qr: '%s' }"
        )
        show = "() => renderRemoteShareState({ lan_shared: %s, port: 8765, links: [" + lan + "] })"
        ui.js(show % ("false", "", ""))
        assert ui.page.locator("#remoteShareLinks img").count() == 0
        ui.mark = len(ui.responses)
        ui.click("#remoteShareLinks button")  # Share on this Wi-Fi / LAN
        ui.api("POST", "/api/remote/share")
        picture = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 9 9"/>'
        for button in ("New link", "Stop sharing"):
            ui.js(show % ("true", "http://192.168.1.5:8765/?token=t", picture))
            ui.shown("#remoteShareLinks img")
            ui.mark = len(ui.responses)
            ui.click(f"#remoteShareLinks button:has-text('{button}')")
            ui.api("POST", "/api/remote/share")
        ui.click('#authModal button[onclick="closeAuthModal()"]')

        tab(ui, "Reviews")
        ui.mark = len(ui.responses)
        with ui.page.expect_file_chooser() as pdf_chooser:
            ui.click("#btnImportAdvisorPdf")
        pdf_chooser.value.set_files(
            files=[{"name": "bad.pdf", "mimeType": "application/pdf", "buffer": b"not-a-pdf"}]
        )
        ui.api("POST", "/api/reviews/import-pdf-comments", 400)
        ui.mark = len(ui.responses)
        ui.click("#btnAdvisorPack")
        ui.api("POST", "/api/reviews/advisor-pack")
        ui.shown("#btnDownloadAdvisorPack")
        tab(ui, "Ide")


@flow
def v127_project_lifecycle(ui: UI, paths: Paths) -> None:
    with ui.case(
        "v1.27.0 Project Lifecycle",
        "Import Local (plain -> init git), Import GitHub (browse/search/clone/cancel), Remove & Delete Local",
    ):
        plain = paths["papers"] / "ui-imp-local"
        plain.mkdir(parents=True, exist_ok=True)
        (plain / "main.tex").write_text(
            "\\documentclass{article}\n\\begin{document}Imported\\end{document}\n",
            encoding="utf-8",
        )
        # Seed a bare GitHub repo in the sandbox so Browse & Clone work offline
        gh_src = make_paper(paths["papers"] / "ui-gh-src")
        gh_bare = paths["base"] / "github" / "matrix" / "ui-gh-paper.git"
        gh_bare.parent.mkdir(parents=True, exist_ok=True)
        git(paths["base"], "clone", "-q", "--bare", str(gh_src), str(gh_bare))

        # 1. Open Import modal from Project Picker and import plain local folder
        ui.click("#btnProjectPicker")
        ui.mark = len(ui.responses)
        ui.click("#btnImportProject")
        ui.shown("#importProjectModal")
        ui.api("GET", "/api/fs/browse")
        listed(ui)
        ui.fill("#importLocalPath", str(plain))
        ui.mark = len(ui.responses)
        ui.click("#btnImportLocalBrowse")
        ui.api("GET", "/api/fs/browse")
        ui.shown("#importLocalInitGitRow")
        ui.fill("#importLocalName", "ui-imp-local")
        ui.mark = len(ui.responses)
        ui.click("#btnImportLocalSubmit")
        ui.api("POST", "/api/projects/import/local", 201)
        ui.gone("#importProjectModal")

        # 2. + New Project -> Import from GitHub + Choose Save in (location) via Browse, Clone & Import
        ui.click("#btnProjectPicker")
        ui.click(ui.on("openNewProject()"))
        ui.shown("#newProjectModal")
        ui.click("#btnNewProjectImportLocal")
        ui.shown("#importProjectModal")
        ui.shown("#importTabLocal")
        ui.click("#btnCloseImportModal")
        ui.click("#btnProjectPicker")
        ui.click(ui.on("openNewProject()"))
        ui.shown("#newProjectModal")
        ui.fill("#npParent", str(paths["papers"]))
        ui.mark = len(ui.responses)
        ui.click("#btnNewProjectImportGithub")
        ui.shown("#importProjectModal")
        ui.shown("#importTabGithub")
        ui.api("GET", "/api/github/repos")
        ui.mark = len(ui.responses)
        ui.click("#btnImportGithubBrowse")
        ui.api("GET", "/api/host/folders")
        ui.shown("#importGithubBrowser")
        ui.click("#btnImportGithubBrowse")
        ui.mark = len(ui.responses)
        ui.click("#btnLoadGithubRepos")
        ui.api("GET", "/api/github/repos")
        ui.fill("#importGithubSearch", "ui-gh")
        ui.fill("#importGithubUrl", "https://github.com/matrix/ui-gh-paper.git")
        ui.fill("#importGithubParent", str(paths["papers"]))
        ui.fill("#importGithubTarget", "")
        ui.fill("#importGithubName", "ui-gh-cloned")
        ui.mark = len(ui.responses)
        ui.click("#btnImportGithubSubmit")
        ui.api("POST", "/api/projects/import/github", 202)
        ui.gone("#importProjectModal")
        ui.toast("Imported ui-gh-cloned", 30)
        ui.has("#projectPickerName", "ui-gh-cloned", 20)

        # Exercise Cancel button, Local tab switch, and Close button deterministically
        ui.click("#btnProjectPicker")
        ui.click("#btnImportProject")
        ui.click("#btnImportTabGithub")
        ui.js("document.getElementById('importGithubProgressWrap').classList.remove('hidden')")
        ui.click("#btnCancelGithubImport")
        ui.click("#btnImportTabLocal")
        ui.shown("#importTabLocal")
        ui.click("#btnCloseImportModal")
        ui.gone("#importProjectModal")

        # 3. Danger Zone: Remove (cancel then confirm), Re-attach, Delete Local (name gate + trash)
        ui.mark = len(ui.responses)
        settings(ui, "paper")
        ui.api("GET", "/api/projects")
        ui.page.locator("#settingsProject").select_option("ui-imp-local")
        ui.true("document.getElementById('settingsProject').value === 'ui-imp-local'")
        ui.click("#btnDangerRemoveProject")
        ui.shown("#deleteProjectModal")
        ui.click("#btnCancelDeleteProject")
        ui.gone("#deleteProjectModal")
        ui.click("#btnDangerRemoveProject")
        ui.shown("#deleteProjectModal")
        ui.mark = len(ui.responses)
        ui.click("#btnConfirmDeleteProject")
        ui.api("DELETE", "/api/projects/ui-imp-local")
        ui.gone("#deleteProjectModal")
        assert plain.is_dir(), "Remove Project must keep local files intact"
        ui.click('#authModal button[onclick="closeAuthModal()"]')

        # Re-attach ui-imp-local, then Delete Local (trash) requiring exact project name
        ui.click("#btnProjectPicker")
        ui.click("#btnImportProject")
        listed(ui)
        ui.fill("#importLocalPath", str(plain))
        ui.click("#btnImportLocalBrowse")
        ui.fill("#importLocalName", "ui-imp-local")
        ui.mark = len(ui.responses)
        ui.click("#btnImportLocalSubmit")
        ui.api("POST", "/api/projects/import/local", 201)

        ui.mark = len(ui.responses)
        settings(ui, "paper")
        ui.api("GET", "/api/projects")
        ui.page.locator("#settingsProject").select_option("ui-imp-local")
        ui.true("document.getElementById('settingsProject').value === 'ui-imp-local'")
        ui.mark = len(ui.responses)
        ui.click("#btnDangerDeleteProject")
        ui.api("GET", "/api/projects/ui-imp-local/delete-check")
        ui.shown("#deleteProjectModal")
        ui.true("document.getElementById('btnConfirmDeleteProject').disabled === true")
        ui.fill("#deleteConfirmInput", "wrong-name")
        ui.true("document.getElementById('btnConfirmDeleteProject').disabled === true")
        ui.fill("#deleteConfirmInput", "ui-imp-local")
        ui.true("document.getElementById('btnConfirmDeleteProject').disabled === false")
        ui.mark = len(ui.responses)
        ui.click("#btnConfirmDeleteProject")
        ui.api("DELETE", "/api/projects/ui-imp-local")
        ui.gone("#deleteProjectModal")
        assert not plain.exists(), "Delete Local (trash) must remove folder from original path"

        # Wait for Settings > Project settings dropdown refresh before selecting ui-gh-cloned
        ui.true(
            "Array.from(document.getElementById('settingsProject').options).every(o => o.value !== 'ui-imp-local')"
        )
        ui.page.locator("#settingsProject").select_option("ui-gh-cloned")
        ui.mark = len(ui.responses)
        ui.click("#btnDangerDeleteProject")
        ui.api("GET", "/api/projects/ui-gh-cloned/delete-check")
        ui.shown("#deleteProjectModal")
        ui.fill("#deleteConfirmInput", "ui-gh-cloned")
        ui.mark = len(ui.responses)
        ui.click("#btnConfirmDeleteProject")
        ui.api("DELETE", "/api/projects/ui-gh-cloned")
        ui.gone("#deleteProjectModal")
        ui.click('#authModal button[onclick="closeAuthModal()"]')
        ui.js("switchProject('matrix')")
        ui.api("POST", "/api/projects/matrix/activate")


@flow
def v127_ai_chat_overhaul(ui: UI, _paths: Paths) -> None:
    with ui.case(
        "v1.27.0 AI Chat & Terminal Overhaul",
        "AI runtime settings, Ollama test connection, live Thinking, Send/Stop button, pre-terminal launcher, and sharp xterm",
    ):
        # Settings -> Agents: AI timeouts & Ollama Test connection
        settings(ui, "agents")
        ui.fill("#aiIdleTimeoutInput", "660")
        ui.fill("#aiMaxWallInput", "7200")
        ui.mark = len(ui.responses)
        ui.click("#btnSaveAiSettings")
        ui.api("PUT", "/api/settings/ai")
        ui.mark = len(ui.responses)
        ui.click("#btnTestOllama")
        ui.api("GET", "/api/agent/ollama/diagnose")
        ui.shown("#ollamaDiagnoseOutput")
        ui.mark = len(ui.responses)
        ui.fill("#aiOllamaCtxInput", "16384")
        ui.api("GET", "/api/agent/ollama/context")
        ui.shown("#ollamaContextReport")
        ui.has("#ollamaContextReport", "RAM:")
        ui.mark = len(ui.responses)
        ui.js(
            "() => document.getElementById('aiOllamaCtxModel').dispatchEvent(new Event('change'))"
        )
        ui.api("GET", "/api/agent/ollama/context")
        ui.fill("#aiOllamaCtxInput", "0")
        ui.click('#authModal button[onclick="closeAuthModal()"]')

        # Agents tab: branch · worktree badge, live Thinking stream, Send <-> Stop state
        tab(ui, "Agents")
        ui.shown("#chatWorktreeBadge")
        ui.true("document.getElementById('btnSendChatMessage')?.dataset?.state === 'idle'")
        # A reading of the chat that is still on its way would end the turn made up below.
        ui.until(lambda: ui.js("!selectedAgentSessionId || Boolean(currentSessionUid)"), "the chat")
        ui.page.wait_for_timeout(1500)
        ui.js(
            """() => {
            selectedAgentSessionId = selectedAgentSessionId || 1;
            handleAgentStreamEvent({
              session_id: selectedAgentSessionId,
              provider: 'claude',
              worktree_id: 'wt-chat-1',
              branch: 'leafgit/wt/chat-1',
              kind: 'thinking',
              text: 'Live reasoning check...'
            });
            }"""
        )
        ui.shown("#chatLiveThinkingBox")
        ui.has("#chatLiveThinkingText", "Live reasoning check")
        ui.has("#chatWorktreeBadge", "leafgit/wt/chat-1")
        ui.true("document.getElementById('btnSendChatMessage')?.dataset?.state === 'running'")
        ui.mark = len(ui.responses)
        ui.click("#btnStopChatTurn")
        ui.api("POST", "/api/agent/sessions/.*/stop")
        ui.js(
            """() => {
            chatWaiting.delete(selectedAgentSessionId);
            chatStreamState.delete(selectedAgentSessionId);
            renderLiveChatStream(selectedAgentSessionId);
            }"""
        )
        ui.true("document.getElementById('btnSendChatMessage')?.dataset?.state === 'idle'")

        # Multi-turn model switch persists across refreshes, does NOT arm agy->agy handoff,
        # while cross-provider switch (agy->claude) DOES arm handoff!
        ui.js(
            """async () => {
            const s = await fetch('/api/agent/sessions', {
              method: 'POST',
              headers: {'Content-Type': 'application/json'},
              body: JSON.stringify({
                agent_name: 'agy',
                model_name: 'claude-sonnet-5-5-medium',
                session_title: 'Switch Sync',
                user_intent: '',
                agent_response_summary: '',
              }),
            }).then(r => r.json());
            await selectAgentSession(s.id);
            selectScannerModel('agy', 'gemini-4-neon-medium', 'Gemini Neon (Medium)');
            await new Promise(r => setTimeout(r, 120));
            await selectAgentSession(s.id);
            }"""
        )
        ui.true("document.getElementById('activeChatModelId').value === 'gemini-4-neon-medium'")
        ui.has("#modelPickerLabel", "Gemini Neon (Medium)")
        ui.true("!window.v17PendingHandoff")
        ui.js("selectScannerModel('claude', 'claude-sonnet-4-6', 'Claude Sonnet 4.6')")
        ui.true("window.v17PendingHandoff === true && window.v17HandoffFrom?.provider === 'agy'")
        ui.true(
            "!document.getElementById('btnCopyHandoff') && !document.getElementById('btnTriggerHandoff')"
        )

        # CLI Terminal: pre-terminal settings launcher + sharp xterm CSS
        ui.click("#btnSessionViewTerminal")
        ui.shown("#terminalPreSettings")
        ui.page.locator("#termPreProvider").select_option("sh")
        ui.mark = len(ui.responses)
        ui.click("#btnLaunchConfiguredTerminal")
        ui.api("POST", "/api/chat-terminal/launch")
        ui.true(
            """(() => {
            const s = getComputedStyle(document.getElementById('ptyTerminalHost'));
            return s.opacity === '1' && (s.letterSpacing === '0px' || s.letterSpacing === 'normal');
            })()"""
        )
        ui.click("#btnSessionViewChat")
        tab(ui, "Ide")


# Visible controls whose box leaves the page sideways, outside a scrolling container.
OFF_SCREEN = """() => { const W = innerWidth; const bad = [];
  for (const e of document.querySelectorAll('button, a, input, select, textarea, h2, h3')) {
    const r = e.getBoundingClientRect(); if (!r.width || !r.height) continue;
    let p = e, hidden = false;
    while ((p = p.parentElement)) {
      const o = getComputedStyle(p);
      if (o.display === 'none' || o.visibility === 'hidden') { hidden = true; break; }
      if (/(auto|scroll)/.test(o.overflowX) && p !== document.body
          && p.scrollWidth > p.clientWidth + 1) { hidden = true; break; }
    }
    if (hidden) continue;
    if (r.right > W + 1 || r.left < -1)
      bad.push((e.id || e.textContent.trim().slice(0, 25) || e.tagName) + ':' + Math.round(r.left));
  }
  return bad.slice(0, 8); }"""


@flow
def regression_audit(ui: UI, paths: Paths) -> None:
    """Features of earlier releases that no other case watched (qa/REGRESSION_AUDIT.md)."""
    paper = paths["paper"]
    long_line = "word " * 120
    (paper / "wrapcheck.tex").write_text(long_line + "\n\\section{Colours}\n", "utf-8")
    ui.click(ui.on("loadFiles()"))
    listed = '#fileList button[data-file="wrapcheck.tex"]'

    def in_list() -> bool:
        # a busy runner may list the new file later than one refresh: ask again
        if ui.page.locator(listed).count():
            return True
        ui.js("loadFiles()")
        ui.page.wait_for_timeout(1000)
        return ui.page.locator(listed).count() > 0

    ui.until(in_list, "wrapcheck.tex in the file list", 30)
    open_file(ui, "wrapcheck.tex")
    with ui.case("Editor", "a long line wraps inside the pane, with no sideways scroll"):
        ui.true("document.querySelector('.cm-content').classList.contains('cm-lineWrapping')")
        ui.true(
            """(() => { const s = document.querySelector('.cm-scroller');
            const line = document.querySelector('.cm-line');
            return s.scrollWidth <= s.clientWidth + 1 && line.getBoundingClientRect().height > 40; })()"""
        )
    with ui.case("Editor", "LaTeX is coloured: a command differs from plain text"):
        ui.true(
            """(() => { const lines = [...document.querySelectorAll('.cm-line')];
            const cmd = lines.find(l => l.textContent.includes('\\\\section'));
            const spans = cmd ? [...cmd.querySelectorAll('span')] : [];
            const colours = new Set(spans.map(s => getComputedStyle(s).color));
            const plain = getComputedStyle(lines[0]).color;
            return colours.size > 0 && [...colours].some(c => c !== plain); })()"""
        )
    open_file(ui, "main.tex")
    (paper / "wrapcheck.tex").unlink()
    with ui.case("Layout", "Simple mode hides the developer controls, Pro mode brings them back"):
        settings(ui, "appearance")
        ui.click("#btnUiModeSimple")
        ui.true("document.documentElement.dataset.uiMode === 'simple'")
        ui.true("getComputedStyle(document.getElementById('btnTikz')).display === 'none'")
        ui.true("getComputedStyle(document.getElementById('tabBtnWorktrees')).display === 'none'")
        ui.true("document.getElementById('btnCompile') !== null")
        ui.page.reload(wait_until="domcontentloaded")
        ui.true("document.documentElement.dataset.uiMode === 'simple'")
        settings(ui, "appearance")
        ui.click("#btnUiModePro")
        ui.true("getComputedStyle(document.getElementById('btnTikz')).display !== 'none'")
        ui.click('#authModal button[onclick="closeAuthModal()"]')
    with ui.case(
        "Compile", "outputs go to build/: the paper's root stays clean and Git ignores them"
    ):
        ui.click("#btnCompile")
        ui.until(lambda: (paper / "build" / "main.pdf").exists(), "build/main.pdf", 90)
        ui.until(lambda: (paper / "build" / "main.synctex.gz").exists(), "build/main.synctex.gz")
        stray = [p.name for p in paper.glob("main.*") if p.suffix not in (".tex",)]
        assert not stray, f"build files in the paper's root: {stray}"
        assert "build" not in git(paper, "status", "--porcelain"), "build/ shows in git status"
    with ui.case(
        "Layout", "on a phone every tab fits the width, the titles and Git buttons stay on one line"
    ):
        ui.page.set_viewport_size({"width": 390, "height": 844})
        try:
            tab(ui, "Bib")
            ui.shown("#bibFileSelect")
            ui.true(
                """(() => { const h = document.querySelector('#bibFileSelect').parentElement
                  .querySelector('h2'); return h.getBoundingClientRect().height < 50; })()"""
            )
            for name in (
                "Sync",
                "Worktrees",
                "Vscode",
                "Bib",
                "NotebookLM",
                "Issues",
                "Memory",
                "Mcp",
            ):
                tab(ui, name)
                ui.page.wait_for_timeout(500)
                off = ui.js(OFF_SCREEN)
                assert not off, f"{name}: controls off the screen on a phone: {off}"
            tab(ui, "Sync")
            ui.true(
                """['btnGitPull', 'btnGitPush', 'btnGitCommit', 'btnGitCommitPush'].every(
                  id => document.getElementById(id).getBoundingClientRect().height < 40)"""
            )
        finally:
            ui.page.set_viewport_size({"width": 1600, "height": 950})
            ui.home()
    with ui.case("Issues", "without a PDF the tab says so instead of showing a white page"):
        ui.page.route("**/api/pdf?*missing_ok=1*", lambda route: route.fulfill(status=204))
        tab(ui, "Bib")
        tab(ui, "Issues")
        ui.shown("#issuePdfEmpty")
        ui.true("document.getElementById('issuePdfFrame').classList.contains('hidden')")
        ui.page.unroute("**/api/pdf?*missing_ok=1*")
    with ui.case("Issues", "with a compiled PDF the frame shows it"):
        ui.home()
        tab(ui, "Issues")
        ui.until(
            lambda: (
                not ui.js("document.getElementById('issuePdfFrame').classList.contains('hidden')")
            ),
            "frame shown",
        )
        ui.gone("#issuePdfEmpty")


@flow
def unsaved_text(ui: UI, paths: Paths) -> None:
    """BH series: what was typed is never dropped, and what was only read is never written back."""
    paper = paths["paper"]
    main, intro = paper / "main.tex", paper / "sections" / "intro.tex"

    def type_text(text: str) -> None:
        ui.js(
            "t => window.cmView.dispatch({changes: {from: window.cmView.state.doc.length, insert: t}})",
            text,
        )

    def shown() -> str:
        return str(ui.js("window.getEditorValue()"))

    ui.js("revealFolder('sections'); loadFiles()")
    with ui.case("Unsaved text", "opening another file saves what was typed"):
        ui.js("openFile('main.tex')")
        ui.until(lambda: "\\documentclass" in shown(), "main.tex")
        type_text("% typed one\n")
        open_file(ui, "sections/intro.tex")
        assert "% typed one" in main.read_text("utf-8")
    with ui.case("Unsaved text", "compiling does not undo a change made on disk"):
        intro.write_text("Written by an agent.\n", "utf-8")
        ui.click("#btnCompile")
        ui.api("POST", "/api/compile", timeout=60)
        assert intro.read_text("utf-8") == "Written by an agent.\n"
        ui.until(lambda: "Written by an agent." in shown(), "the new text in the editor")
    with ui.case("Unsaved text", "searching does not undo it either"):
        intro.write_text("Written by git pull.\n", "utf-8")
        ui.js("document.getElementById('findQueryInput').value = 'git pull'")
        ui.js("runSearch(false)")
        ui.api("POST", "/api/search/grep")
        assert intro.read_text("utf-8") == "Written by git pull.\n"
        ui.until(lambda: "git pull" in shown(), "the new text in the editor")
        ui.js("toggleFindBar(false)")
    with ui.case("Unsaved text", "both sides changed: Cancel keeps both", NO):
        type_text("% mine\n")
        intro.write_text("Theirs.\n", "utf-8")
        ui.accept_dialogs = False
        ui.js("saveAndCompile()")
        ui.toast("changed on disk")
        ui.accept_dialogs = True
        assert "changed on disk while you were writing" in ui.dialogs[-1]
        assert intro.read_text("utf-8") == "Theirs.\n" and "% mine" in shown()
    with ui.case("Unsaved text", "closing or reloading the tab asks while text is unsaved", NO):
        ui.page.mouse.click(700, 400)  # browsers ask only where the author did something
        seen: list[str] = []

        def stay(dialog: Any) -> None:
            seen.append(dialog.type)

        ui.page.on("dialog", stay)
        ui.accept_dialogs = False
        ui.js("setTimeout(() => location.reload(), 0)")
        ui.until(lambda: "beforeunload" in seen, "the browser's question")
        ui.accept_dialogs = True
        ui.page.remove_listener("dialog", stay)
        assert "% mine" in shown()
    with ui.case("Unsaved text", "both sides changed: OK saves the author's text"):
        ui.js("saveAndCompile()")
        ui.until(lambda: "% mine" in intro.read_text("utf-8"), "the author's text on disk")
    with ui.case("Unsaved text", "nothing is asked once the text is saved"):
        assert ui.js(
            "() => { const e = new Event('beforeunload', {cancelable: true});"
            " window.dispatchEvent(e); return !e.defaultPrevented; }"
        )
    with ui.case("Unsaved text", "a late answer opens no file that the author left"):
        ui.js(
            """() => { const real = window.fetch;
            window.fetch = async (url, how) => {
              if (String(url).endsWith('content?path=main.tex')) await new Promise(r => setTimeout(r, 1000));
              return real(url, how); };
            openFile('main.tex'); openFile('refs.bib');
            setTimeout(() => { window.fetch = real; }, 500); }"""
        )
        ui.until(lambda: "@article" in shown(), "refs.bib")
        ui.page.wait_for_timeout(1500)
        assert "@article" in shown() and ui.js("currentFile") == "refs.bib"
    with ui.case("Unsaved text", "switching the paper saves what was typed"):
        type_text("% typed two\n")
        ui.js("switchProject('other')")
        ui.until(lambda: "% typed two" in (paper / "refs.bib").read_text("utf-8"), "saved")
        ui.until(lambda: ui.js("currentFile") == "main.tex", "the other paper")
        ui.js("switchProject('matrix')")
        ui.has("#projectPickerName", "matrix")
        ui.page.wait_for_timeout(500)
    with ui.case("Unsaved text", "a file that is not UTF-8 keeps its letters", NO, allow="400"):
        old = b"caf\xe9\n"
        (paper / "old.tex").write_bytes(old)
        ui.js("openFile('old.tex')")
        ui.until(lambda: "caf" in shown(), "old.tex")
        ui.js("saveAndCompile()")
        ui.page.wait_for_timeout(500)
        type_text("more\n")
        ui.js("saveAndCompile()")
        ui.toast("not UTF-8")
        assert (paper / "old.tex").read_bytes() == old
        ui.js("window.setEditorValue(window.ideBaseline)")
    with ui.case("Skills", "a skill with accents is found in the @ menu while its name is typed"):
        (paper / "skills").mkdir(exist_ok=True)
        (paper / "skills" / "viết-luận.md").write_text("# Viết\n", "utf-8")
        tab(ui, "Agents")
        ui.page.wait_for_timeout(2100)
        ui.fill("#chatComposerInput", "@viết-l")
        ui.shown('#skillMenu [data-skill-pick="viết-luận"]')
        ui.fill("#chatComposerInput", "")
    (paper / "skills" / "viết-luận.md").unlink()
    (paper / "old.tex").unlink()
    git(paper, "checkout", "-q", "--", "main.tex", "refs.bib", "sections/intro.tex")


@flow
def hostile_names(ui: UI, paths: Paths) -> None:
    """A collaborator's names and texts are shown as they are: none of them runs as HTML or code."""
    paper = paths["paper"]
    bad = "<img src=x onerror=hit()>\"');hit();('"
    ui.js("() => { window.ran = 0; window.hit = () => { window.ran += 1; }; }")
    folder, tex = paper / f"dir {bad}", f"text {bad}.tex"
    folder.mkdir()
    branch = "x<img/src=x/onerror=hit()>\"');hit();('"
    held = [
        (folder / tex, f"\\section{{{bad}}}\nWords {bad} \\cite{{none}}.\n"),
        (paper / f"new {bad}.tex", "New.\n"),
        (paper / "more.bib", f"@misc{{bad1, title={{{bad}}}, author={{{bad}}}, note={{{bad}}}}}\n"),
        (
            paper / "skills" / f"skill {bad}.md",
            f"---\ndescription: {bad}\n---\n# {bad}\n[a](javascript:hit())\n",
        ),
        (paper / ".paper_materials" / "reviews" / f"R {bad}.md", f"# Reviewer 1\n1. Why {bad}?\n"),
        (paper / ".agents" / "memory" / f"NOTE {bad}.md", f"## {bad}\n{bad}\n"),
    ]
    for path, text in held:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, "utf-8")
    git(paper, "branch", branch)
    main = (paper / "main.tex").read_text("utf-8")
    (paper / "main.tex").write_text(f"{main}% \\section{{{bad}}}\n", "utf-8")

    def quiet() -> None:
        ui.page.wait_for_timeout(600)
        assert not ui.js("window.ran"), "a name or a text ran as code"
        assert not ui.js("document.querySelectorAll('img[onerror^=hit]').length")

    with ui.case("Escaping", "files and folders", allow="4"):
        ui.js("d => { revealFolder(d); return loadFiles(); }", folder.name)
        ui.has("#fileList", "onerror=hit()")
        ui.js("p => openFile(p)", f"{folder.name}/{tex}")
        ui.has("#currentFileLabel", "onerror=hit()")
        quiet()
    for name, shown in (
        ("Sync", "onerror=hit()"),
        ("Worktrees", ""),
        ("Bib", ""),
        ("Agents", ""),
        ("Orchestra", ""),
        ("Skills", "onerror=hit()"),
        ("Reviews", "onerror=hit()"),
        ("NotebookLM", ""),
        ("Issues", ""),
        ("Memory", ""),
    ):
        with ui.case("Escaping", f"tab {name}"):
            ui.js("t => switchTab(t)", name.lower())
            ui.has(f"#tab{name}", shown)
            quiet()
    with ui.case("Escaping", "a skill and its preview"):
        ui.js("switchTab('skills')")
        ui.js("p => openSkillFile(p)", f"skills/skill {bad}.md")
        ui.until(lambda: "onerror" in ui.page.locator("#skillEditorText").input_value(), "skill")
        ui.click("#btnSkillPreviewToggle")
        ui.has("#skillPreview", "onerror=hit()")
        assert not ui.js("document.querySelectorAll('#skillPreview a[href^=javascript]').length")
        quiet()
    with ui.case("Escaping", "the comments of a review"):
        ui.js("switchTab('reviews')")
        ui.js(
            "f => fetch(`/api/reviews/${encodeURIComponent(f)}/parse`, {method: 'POST'})",
            f"R {bad}.md",
        )
        ui.js("loadReviews()")
        quiet()
    with ui.case("Escaping", "a revision ticket"):
        body = {
            "source": f"Reviewer {bad}",
            "type": "figure",
            "target": f"main.tex {bad}",
            "request": bad,
        }
        ui.js(
            "b => fetch('/api/issues', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(b)})",
            body,
        )
        ui.js("switchTab('issues')")
        ui.has("#tabIssues", "onerror=hit()")
        quiet()
    with ui.case("Escaping", "a message, the agent's answer and its links"):
        tab(ui, "Agents")
        ui.click("#btnNewAgentChat")
        ui.fill("#chatComposerInput", f"{bad} `{bad}` **{bad}** [a](javascript:hit()) ${bad}$")
        ui.click("#btnSendChatMessage")
        ui.has("#agentChatTimeline", "onerror=hit()")
        ui.true("!chatWaiting.has(selectedAgentSessionId)", 40)
        assert not ui.js(
            "document.querySelectorAll('#agentChatTimeline a[href^=javascript]').length"
        )
        quiet()
    with ui.case("Escaping", "errors and the list of branches", allow="4"):
        ui.js("b => { showToast(b, true); return openFile(b); }", bad)
        ui.js("loadHeaderBranches()")
        quiet()
    for path, _text in held:
        path.unlink(missing_ok=True)
    folder.rmdir()
    git(paper, "branch", "-D", branch)
    git(paper, "checkout", "-q", "--", "main.tex")


PNG_DOT = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d49444154789c6360000002000001e221bc330000000049454e44ae426082"
)


def add_text(ui: UI, text: str) -> None:
    ui.js(
        "t => window.cmView.dispatch({changes: {from: window.cmView.state.doc.length, insert: t}})",
        text,
    )


def editor(ui: UI) -> str:
    return str(ui.js("window.getEditorValue()"))


def slow(ui: UI, pattern: str, ms: int, method: str = "GET") -> None:
    """Answers to these requests of the page come late, until `fast`."""
    ui.js(
        """([re, ms, method]) => {
          const now = window.fetch;
          window.fastFetch = window.fastFetch || now;
          window.fetch = async (url, how) => {
            if (new RegExp(re).test(String(url)) && ((how && how.method) || 'GET') === method) await new Promise(r => setTimeout(r, ms));
            return now(url, how);
          };
        }""",
        [pattern, ms, method],
    )


def fast(ui: UI) -> None:
    ui.js(
        "() => { if (window.fastFetch) window.fetch = window.fastFetch; window.fastFetch = null; }"
    )


OVERLEAF_ID = """fetch('/api/projects').then(r => r.json()).then(d =>
  d.projects.find(p => p.name === d.active_project).overleaf_id)"""


def second_tab(ui: UI) -> UI:
    """The same LeafGit in another tab of the browser."""
    context = ui.page.context.browser.new_context(viewport={"width": 1600, "height": 950})
    other = UI(context.new_page(), ui.url, ui.shots)
    other.home()
    return other


@flow
def pinned_skills_two_tabs(ui: UI, paths: Paths) -> None:
    """BH278: two tabs on one chat share its pinned skills; neither puts an older list back."""
    chip = "#skillChipStrip [data-skill-chip='{}']"
    pinned = chip + "[data-mode='pinned']"
    tab(ui, "Agents")
    sid = ui.js(
        """async () => (await (await fetch('/api/agent/sessions', {method: 'POST',
          headers: {'Content-Type': 'application/json'}, body: JSON.stringify(
            {agent_name: 'claude', session_title: 'two tabs', user_intent: 'x', agent_response_summary: 'y'})})).json()).id"""
    )
    side = UI(ui.page.context.new_page(), ui.url, ui.shots)  # the same browser: one storage
    side.home()
    tab(side, "Agents")
    for one in (ui, side):
        one.js(f"selectAgentSession('{sid}')")
        one.until(
            lambda one=one: str(one.js("skillScopeSeen || ''")).startswith(f"{sid}|"),
            "the chat in both tabs",
        )
    with ui.case("Skills", "a skill pinned in one tab of a chat shows in the other (BH278)"):
        ui.js("attachSkillChip('tikz_diagram', 'pinned')")
        side.shown(pinned.format("ieee-tikz-design-system"))
    with ui.case("Skills", "attaching and removing in the other tab keeps that pin (BH278)"):
        side.js("attachSkillChip('notebooklm-query-protocol', 'once')")
        side.shown(chip.format("notebooklm-query-protocol"))
        side.js("removeSkillChip('notebooklm-query-protocol')")
        assert "ieee-tikz-design-system" in str(ui.js("JSON.stringify(readPinnedSkills())"))
    with ui.case("Skills", "unpinned in one tab is gone from the other, a single use stays"):
        ui.js("attachSkillChip('notebooklm-query-protocol', 'once')")
        side.js("removeSkillChip('ieee-tikz-design-system')")
        ui.gone(chip.format("ieee-tikz-design-system"))
        ui.shown(chip.format("notebooklm-query-protocol"))
        ui.js("removeSkillChip('notebooklm-query-protocol')")
    side.page.close()
    ui.js("startNewAgentChat(false)")


@flow
def two_papers(ui: UI, paths: Paths) -> None:
    """BH40, BH41, BH51, BH52: a page works on the paper that it shows, whatever another tab opened."""
    paper, other = paths["paper"], paths["other"]
    main, main_other = paper / "main.tex", other / "main.tex"
    before = main_other.read_text("utf-8")
    side = second_tab(ui)
    with ui.case("Two papers", "saving in one tab never writes into the paper of the other"):
        side.js("switchProject('other')")
        side.has("#projectPickerName", "other")
        side.page.wait_for_timeout(500)
        add_text(ui, "% typed in tab A\n")
        ui.js("saveOpenFile()")
        ui.until(lambda: "typed in tab A" in main.read_text("utf-8"), "the text in its paper")
        assert main_other.read_text("utf-8") == before
    with ui.case("Two papers", "a proposal for the other paper opens nothing here"):
        side.js("switchTab('ide')")
        side.js(
            "() => { window.cmView.dispatch({selection: {anchor: 0, head: 20}}); openInlineAiFromEditorSelection(); }"
        )
        side.fill("#inlineAiPromptInput", "shorter")
        side.js("submitInlineAiEdit()")
        side.shown("#inlineAiDiffBox", 40)
        ui.page.wait_for_timeout(500)
        assert not ui.page.locator("#inlineAiPopup").is_visible()
    side.page.context.close()
    ui.js("switchProject('matrix')")
    ui.page.wait_for_timeout(500)
    with ui.case("Two papers", "a chat list answered after a switch selects nothing (BH273)"):
        tab(ui, "Agents")
        mine = ui.js(  # the newest chat of this paper: the one the late list would choose
            """async () => (await (await fetch('/api/agent/sessions', {method: 'POST',
              headers: {'Content-Type': 'application/json'}, body: JSON.stringify(
                {agent_name: 'claude', session_title: 'late list', user_intent: 'x', agent_response_summary: 'y'})})).json()).id"""
        )
        ui.js("startNewAgentChat(false)")
        ui.page.wait_for_timeout(700)
        ui.js(  # the list is asked for in this paper and answered in the other one
            """() => { const real = window.fetch; let go; const held = new Promise(r => { go = r; });
              window.releaseList = () => go();
              window.fetch = async (url, how) => { const late = String(url)
                  .includes('/api/agent/sessions?'); if (late) window.fetch = real;
                const answer = await real(url, how); if (late) await held; return answer; };
              window.lateList = loadAgentSessions(); }"""
        )
        ui.js("switchProject('other')")
        ui.has("#projectPickerName", "other")
        ui.page.wait_for_timeout(700)
        ui.js("startNewAgentChat(false)")
        ui.js("() => { window.releaseList(); return window.lateList; }")
        ui.page.wait_for_timeout(500)
        assert ui.js("selectedAgentSessionId") != mine, mine
    ui.js("switchProject('matrix')")
    ui.has("#projectPickerName", "matrix")
    with ui.case("Two papers", "a message after a switch starts a chat in the paper on screen"):
        tab(ui, "Agents")
        ui.click("#btnNewAgentChat")
        ui.fill("#chatComposerInput", "chat of matrix")
        ui.click("#btnSendChatMessage")
        ui.true("selectedAgentSessionId && !chatWaiting.has(selectedAgentSessionId)", 40)
        first = ui.js("selectedAgentSessionId")
        ui.js("switchProject('other')")
        ui.has("#projectPickerName", "other")
        ui.true(f"selectedAgentSessionId !== {first}")
        ui.fill("#chatComposerInput", "chat of other")
        ui.click("#btnSendChatMessage")
        ui.true("selectedAgentSessionId && !chatWaiting.has(selectedAgentSessionId)", 40)
        said = "fetch('/api/agent/sessions/' + selectedAgentSessionId).then(r => r.json()).then(d => d.session.project)"
        assert ui.js(said) == "other"
    with ui.case("Two papers", "each paper has its own terminal"):
        read = """() => { const b = ptyTerm.buffer.active; let s = '';
          for (let i = 0; i < b.length; i++) s += b.getLine(i).translateToString(true); return s; }"""
        ui.js("switchProject('matrix')")
        ui.has("#projectPickerName", "matrix")
        ui.js("connectPty('sh')")
        ui.has("#ptyStatusBadge", "live")
        ui.js("switchProject('other')")
        ui.has("#projectPickerName", "other")
        ui.js("connectPty('sh')")
        ui.has("#ptyStatusBadge", "live")
        ui.page.wait_for_timeout(500)
        ui.js("ptySocket.send('pwd\\n')")
        ui.until(
            lambda: "/papers/other" in ui.js(read).replace("\n", ""), "the folder of the paper"
        )
        ui.js("killPty()")
        ui.page.wait_for_timeout(300)
    with ui.case("Two papers", "a picture of the paper before does not stay open"):
        (other / "dot.png").write_bytes(PNG_DOT)
        ui.js("switchTab('ide'); loadFiles().then(() => openFile('dot.png'))")
        ui.true("currentAssetPath === 'dot.png'")
        ui.js("switchProject('matrix')")
        ui.true("currentAssetPath === null && currentFile === 'main.tex'")
    (other / "dot.png").unlink()
    git(paper, "checkout", "-q", "--", "main.tex")
    git(other, "checkout", "-q", "--", "main.tex")


@flow
def typed_text_stays(ui: UI, paths: Paths) -> None:
    """BH42 to BH45, BH53, BH54: what is typed is neither dropped nor written over someone else's text."""
    paper = paths["paper"]
    main, intro = paper / "main.tex", paper / "sections" / "intro.tex"
    with ui.case("Typed text", "a click on the open file keeps it"):
        add_text(ui, "% typed one\n")
        ui.click('#fileList button[data-file="main.tex"]')
        ui.page.wait_for_timeout(500)
        assert "% typed one" in editor(ui)
    with ui.case("Typed text", "a change on disk at the end of a turn keeps it"):
        ui.js("saveOpenFile()")
        ui.until(lambda: "typed one" in main.read_text("utf-8"), "saved")
        add_text(ui, "% typed two\n")
        main.write_text(main.read_text("utf-8") + "% by an agent\n", "utf-8")
        ui.js("reloadChangedFile(['main.tex'])")
        ui.toast("Your unsaved text stays")
        assert "% typed two" in editor(ui)
    with ui.case("Typed text", "opening VS Code asks before it writes over a change on disk"):
        ui.accept_dialogs, asked = False, len(ui.dialogs)
        ui.js("switchTab('vscode')")
        ui.page.wait_for_timeout(1000)
        ui.accept_dialogs = True
        assert "% by an agent" in main.read_text("utf-8")
        assert any("changed on disk" in text for text in ui.dialogs[asked:])
    git(paper, "checkout", "-q", "--", "main.tex")
    ui.js("window.ideBaseline = window.getEditorValue()")
    ui.home()
    with ui.case("Typed text", "a second save during the first asks nothing"):
        asked = len(ui.dialogs)
        slow(ui, "api/files/content", 500, "PUT")
        add_text(ui, "% first\n")
        ui.js("() => { saveOpenFile(); }")
        add_text(ui, "% second\n")
        ui.js("saveOpenFile()")
        fast(ui)
        ui.until(lambda: "% second" in main.read_text("utf-8"), "saved")
        assert len(ui.dialogs) == asked, ui.dialogs[asked:]
    with ui.case("Typed text", "words typed while the file before is being saved are saved too"):
        add_text(ui, "% third\n")
        slow(ui, "api/files/content", 400, "PUT")
        ui.js("() => { openFile('sections/intro.tex'); }")
        ui.page.wait_for_timeout(200)
        add_text(ui, "% fourth\n")
        ui.page.wait_for_timeout(450)
        add_text(ui, "% fifth\n")
        ui.has("#currentFileLabel", "sections/intro.tex")
        fast(ui)
        assert "% fourth\n% fifth" in main.read_text("utf-8")
    with ui.case(
        "Typed text", "Replace in this file leaves the paper alone while a picture is open"
    ):
        (paper / "dot.png").write_bytes(PNG_DOT)
        text = intro.read_text("utf-8")
        ui.js("loadFiles().then(() => openFile('dot.png'))")
        ui.true("currentAssetPath === 'dot.png'")
        ui.js("toggleFindBar(true)")
        ui.fill("#findQueryInput", text.split()[0])
        ui.fill("#replaceValueInput", "REPLACED")
        ui.js("runReplace(true)")
        ui.page.wait_for_timeout(500)
        assert intro.read_text("utf-8") == text
        ui.toast("Open a text file first")
    with ui.case("Typed text", "a picture that is moved or deleted does not stay open"):
        ui.js("moveEntry('dot.png', 'point.png')")
        ui.true("currentAssetPath === 'point.png'")
        ui.js("deleteEntry('point.png')")
        ui.true("currentAssetPath === null")
    ui.home()
    with ui.case("Typed text", "an upload over the open file shows the new text"):
        ui.js("uploadFiles([new File(['Uploaded text.\\n'], 'main.tex')], '')")
        ui.until(lambda: editor(ui) == "Uploaded text.\n", "the uploaded text")
    git(paper, "checkout", "-q", "--", "main.tex")
    ui.home()
    with ui.case("Typed text", "a new worktree leaves it in the files it was typed in"):
        add_text(ui, "% typed in main\n")
        ui.answer = "typed text"
        ui.js("createNewWorktreePrompt()")
        ui.toast("Created worktree")
        ui.answer = ""
        assert "% typed in main" in main.read_text("utf-8")
    with ui.case("Typed text", "a worktree deleted elsewhere: the editor goes back to main"):
        wid = "fetch('/api/worktrees').then(r => r.json()).then(d => d.active_worktree_id)"
        ui.js(f"{wid}.then(id => switchActiveWorktree(id))")
        ui.toast("Switched workspace")
        ui.js(f"{wid}.then(id => fetch(`/api/worktrees/${{id}}?force=true`, {{method: 'DELETE'}}))")
        ui.until(lambda: "% typed in main" in editor(ui), "the text of main")
    with ui.case("Typed text", "deleting a worktree tells how to bring its work back"):
        made = """n => fetch('/api/worktrees', {method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({name: n, activate: false})}).then(r => r.json()).then(d => d.worktree)"""
        record = ui.js(made, "kept one")
        folder = paper / record["rel_path"]
        (folder / "main.tex").write_text("only in this worktree\n", "utf-8")
        ui.js("id => deleteWorktreeFromHeader(id)", record["worktree_id"])
        ui.toast(f"Bring it back: git branch {record['branch']} ")
        assert "are kept in Git" in ui.dialogs[-1]
        command = next(t for t in ui.toasts() if "Bring it back" in t).split(": git ")[1]
        git(paper, *command.split())
        assert git(paper, "show", f"{record['branch']}:main.tex") == "only in this worktree"
        git(paper, "branch", "-D", record["branch"])
    git(paper, "checkout", "-q", "--", "main.tex")
    with ui.case("Typed text", "a sync in another tab shows the new text of the open file"):
        ui.home()
        side = second_tab(ui)
        remote = paths["base"] / "overleaf" / ui.js(OVERLEAF_ID) / "main.tex"
        remote.write_text(main.read_text("utf-8"), "utf-8")
        side.js("run3WaySync(false)")  # the first sync: both sides hold the same text
        ui.page.wait_for_timeout(1500)
        remote.write_text(main.read_text("utf-8") + "% from Overleaf\n", "utf-8")
        side.js("run3WaySync(false)")
        ui.until(lambda: "% from Overleaf" in editor(ui), "the synced text", 60)
        side.page.context.close()
    with ui.case("Typed text", "a pull from GitHub shows the new text of the open file"):
        git(paper, "push", "-q", "origin", "HEAD:main")
        git(paper, "reset", "-q", "--hard", "HEAD~1")
        ui.home()
        assert "% from Overleaf" not in editor(ui)
        ui.js("gitPull()")
        ui.until(lambda: "% from Overleaf" in editor(ui), "the pulled text")
    with ui.case("Typed text", "another PaperOrchestra material does not take its place"):
        put = """([kind, name, content]) => fetch('/api/materials/text', {method: 'POST',
          headers: {'Content-Type': 'application/json'}, body: JSON.stringify({kind, name, content})})"""
        idea, venue = ("idea", "01_idea_summary.md"), ("guideline", "04_conference_guideline.md")
        ui.js(put, [*idea, "an idea"])
        ui.js(put, [*venue, "a venue"])
        tab(ui, "Orchestra")
        ui.true("document.getElementById('orchestraOutlineEditor').value.startsWith('{')")
        ui.fill("#orchestraOutlineEditor", '{"typed": "outline"}')
        ui.js("switchTab('ide'); switchTab('orchestra')")
        ui.page.wait_for_timeout(700)
        kept = ui.js("document.getElementById('orchestraOutlineEditor').value")
        assert "typed" in kept, kept
        ui.js("resetOrchestra()")
        ui.toast("pipeline reset")
        ui.js("m => openMaterial(...m)", list(idea))
        ui.has("#materialEditorLabel", idea[1])
        ui.fill("#materialEditorText", "typed material")
        ui.js("m => openMaterial(...m)", list(venue))
        ui.has("#materialEditorLabel", venue[1])
        text = (paper / ".paper_materials" / idea[1]).read_text("utf-8")
        assert text == "typed material", text

    with ui.case("Typed text", "BibTeX that is not saved stays, and another reference asks"):
        bib = paper / "refs.bib"
        bib.write_text(bib.read_text("utf-8") + "@misc{two, title={Two}}\n", "utf-8")
        tab(ui, "Bib")
        raw = "document.getElementById('bibRawEditor').value"
        ui.click('[data-bib-key="vaswani2017"]')
        ui.true(f"{raw}.includes('vaswani2017')")
        ui.fill("#bibRawEditor", "@misc{vaswani2017, title={Typed}}")
        ui.js("switchTab('ide'); switchTab('bib')")
        ui.page.wait_for_timeout(700)
        assert "Typed" in ui.js(raw)
        ui.accept_dialogs = False
        ui.click('[data-bib-key="two"]')
        assert "Typed" in ui.js(raw)
        ui.accept_dialogs = True
        ui.click('[data-bib-key="two"]')
        ui.true(f"{raw}.includes('Two')")
    git(paper, "checkout", "-q", "--", "refs.bib")


@flow
def chat_races(ui: UI, _paths: Paths) -> None:
    """BH46 to BH48: a message and its answer stay in their chat, whatever is pressed meanwhile."""
    tab(ui, "Agents")
    said = "i => fetch(`/api/agent/sessions/${i}`).then(r => r.json()).then(d => d.messages.map(m => m.role + ':' + m.content))"
    count = "fetch('/api/agent/sessions').then(r => r.json()).then(d => d.sessions.length)"
    idle = "selectedAgentSessionId && !chatWaiting.has(selectedAgentSessionId)"
    ids: list[int] = []
    for text in ("race one", "race two"):
        ui.click("#btnNewAgentChat")
        ui.fill("#chatComposerInput", text)
        ui.click("#btnSendChatMessage")
        ui.true(idle, 40)
        ids.append(ui.js("selectedAgentSessionId"))
    one, two = ids
    with ui.case("Chat races", "a message on its way stays in its chat when another one is opened"):
        ui.js("i => selectAgentSession(i)", one)
        ui.has("#agentDetailTitle", "race one")
        slow(ui, "/messages$", 600, "POST")
        ui.fill("#chatComposerInput", "for chat one")
        ui.js("() => { sendChatMessage(); }")
        ui.js("i => selectAgentSession(i)", two)
        ui.until(lambda: len(ui.js(said, one)) == 4, "the answer in the first chat", 40)
        fast(ui)
        assert len(ui.js(said, two)) == 2
        assert ui.js("selectedAgentSessionId") == two
    with ui.case("Chat races", "a late answer does not show another chat"):
        slow(ui, f"/api/agent/sessions/{one}$", 600)
        ui.js("([a, b]) => { selectAgentSession(a); selectAgentSession(b); }", [one, two])
        ui.page.wait_for_timeout(1000)
        fast(ui)
        ui.has("#agentDetailTitle", "race two")
    with ui.case("Chat races", "New Chat stays open while another chat ends"):
        ui.fill("#chatComposerInput", "HOLDTURN")
        ui.click("#btnSendChatMessage")
        ui.shown("#btnStopChatTurn", 20)
        ui.click("#btnNewAgentChat")
        ui.gone("#btnStopChatTurn", 2)
        ui.fill("#chatComposerInput", "not sent yet")
        ui.js("i => stopChatTurn(i)", two)
        ui.true(f"!chatWaiting.has({two})", 20)
        ui.page.wait_for_timeout(500)
        assert ui.js("selectedAgentSessionId") is None
    with ui.case("Chat races", "two presses of Enter during a turn queue one message"):
        ui.js("i => selectAgentSession(i)", two)
        ui.has("#agentDetailTitle", "race two")
        ui.fill("#chatComposerInput", "HOLDTURN")
        ui.click("#btnSendChatMessage")
        ui.shown("#btnStopChatTurn", 20)
        ui.fill("#chatComposerInput", "queued once")
        ui.js("() => { sendChatMessage(); sendChatMessage(); }")
        ui.true(f"(chatQueues.get({two}) || []).length > 0")
        ui.page.wait_for_timeout(500)
        assert ui.js(f"chatQueues.get({two}).length") == 1
    with ui.case("Chat races", "the queue of a chat never shows in another one"):
        ui.js("i => selectAgentSession(i)", two)
        for text in ("queued two", "queued three"):
            ui.fill("#chatComposerInput", text)
            ui.click("#btnSendChatMessage")
            ui.true(f"(chatQueues.get({two}) || []).some(q => q.prompt === '{text}')")
        slow(ui, "/queue/", 400, "DELETE")
        ui.js("() => { chatQueueRemove(chatQueues.get(selectedAgentSessionId)[0].id); }")
        ui.js("i => selectAgentSession(i)", one)
        ui.page.wait_for_timeout(1000)
        fast(ui)
        assert not ui.js(f"(chatQueues.get({one}) || []).length")
    ui.js("i => stopChatTurn(i)", two)
    ui.page.wait_for_timeout(500)
    with ui.case("Chat races", "a turn that died with the server does not wait for ever"):
        ui.js("i => { chatWaiting.set(i, 'claude'); showChatWaiting(i); connectWs(); }", one)
        ui.true(f"!chatWaiting.has({one})")
        ui.gone("#btnStopChatTurn")

    with ui.case("Chat races", "Retry leaves what is typed in the box"):
        ui.js("i => selectAgentSession(i)", one)
        ui.has("#agentDetailTitle", "race one")
        ui.fill("#chatComposerInput", "my draft")
        before = len(ui.js(said, one))
        ui.js("retryWithFullAccess('once more')")
        ui.until(lambda: len(ui.js(said, one)) == before + 2, "the answer", 40)
        assert ui.js("document.getElementById('chatComposerInput').value") == "my draft"
        ui.fill("#chatComposerInput", "")
    with ui.case("Chat races", "two presses of Enter in a new chat make one chat"):
        before = ui.js(count)
        ui.click("#btnNewAgentChat")
        ui.fill("#chatComposerInput", "race three")
        ui.js("() => { sendChatMessage(); sendChatMessage(); }")
        ui.true(idle, 40)
        ui.page.wait_for_timeout(500)
        assert ui.js(count) == before + 1


@flow
def server_says_no(ui: UI, paths: Paths) -> None:
    """BH49, BH50: a failed request is told, no button stays off, no PDF worker stays behind."""

    def refuse(route: Any) -> None:
        if route.request.method == "GET":
            return route.continue_()
        route.fulfill(status=400, content_type="application/json", body='{"detail": "Not now."}')

    def drop(route: Any) -> None:
        route.continue_() if route.request.method == "GET" else route.abort()

    for how in ("no answer", "refused"):
        told = "Not now." if how == "refused" else "did not answer"

        def broken(how: str = how) -> None:
            ui.page.unroute_all()
            ui.page.route("**/api/**", refuse if how == "refused" else drop)

        for call in (
            "saveAndCompile()",
            "resetOrchestra()",
            "deleteMaterial('reference', 'none.md')",
            "disconnectGithubAuth()",
            "toggleDaemon()",
        ):
            with ui.case("Server errors", f"{call}: {how}", NO):
                broken()
                ui.js(f"() => {{ {call}; }}")
                ui.toast(told)
        with ui.case("Server errors", f"the AI popup can send again: {how}", NO):
            broken()
            ui.js("switchTab('ide')")
            ui.js(
                "() => { window.cmView.dispatch({selection: {anchor: 0, head: 20}}); openInlineAiFromEditorSelection(); }"
            )
            ui.fill("#inlineAiPromptInput", "shorter")
            ui.js("() => { submitInlineAiEdit(); }")
            ui.page.wait_for_timeout(400)
            ui.true("!document.getElementById('btnSendInlineAi').disabled")
        ui.js("closeInlineAiPopup()")
        with ui.case("Server errors", f"a clone from GitHub can be tried again: {how}", NO):
            broken()
            ui.js(
                "() => { document.getElementById('importGithubUrl').value = 'https://github.com/a/b'; submitImportGithub(); }"
            )
            ui.page.wait_for_timeout(300)
            ui.true("!document.getElementById('btnImportGithubSubmit').disabled")
        with ui.case("Server errors", f"the connection test ends: {how}", NO):
            broken()
            ui.js("() => { testAuthConnections(); }")
            ui.has("#authTestResult", "Test failed")
        ui.page.unroute_all()
    ui.home()
    with ui.case("PDF", "opening the PDF again leaves no worker behind"):
        ui.js("saveAndCompile()")
        ui.until(lambda: len(ui.page.workers) == 1, "one worker", 60)
        for _ in range(3):
            ui.js("refreshPdf()")
        ui.page.route(
            "**/api/pdf?*",
            lambda route: route.fulfill(body="%PDF-1.5 half", content_type="application/pdf"),
        )
        ui.js("refreshPdf()")
        ui.page.unroute_all()
        ui.js("refreshPdf()")
        ui.until(lambda: len(ui.page.workers) == 1, "one worker", 3)
    paper = paths["paper"]
    with ui.case("PDF", "a slow file does not take the place of the one opened after it"):
        write_pdf(paper / "one.pdf", [(12, "a")])
        write_pdf(paper / "two.pdf", [(12, "b")], [(12, "c")])
        ui.js("loadFiles()")
        slow(ui, "one\\.pdf", 700)
        ui.js("() => { openFile('one.pdf'); setTimeout(() => openFile('two.pdf'), 100); }")
        ui.page.wait_for_timeout(1800)
        fast(ui)
        assert ui.js("[currentAssetPath, assetPdfDoc.numPages]") == ["two.pdf", 2]
        ui.js("openFile('main.tex')")
    for name in ("one.pdf", "two.pdf"):
        (paper / name).unlink()


COMPOSER = "#chatComposerInput"
IDLE = """selectedAgentSessionId && !chatSending.size
  && !chatWaiting.has(selectedAgentSessionId)"""
SAID = "i => fetch(`/api/agent/sessions/${i}`).then(r => r.json()).then(d => d.messages)"
PROTECT = """on => fetch('/api/projects/matrix/protect-main', {method: 'POST',
  headers: {'Content-Type': 'application/json'}, body: JSON.stringify({protect_main_branch: on})})"""
PINNED = "composerSkills.map(c => c.id + ':' + c.mode)"


def typed(ui: UI) -> str:
    return str(ui.js("document.getElementById('chatComposerInput').value"))


def new_chat(ui: UI, text: str) -> int:
    ui.click("#btnNewAgentChat")
    ui.fill(COMPOSER, text)
    ui.click("#btnSendChatMessage")
    ui.true("selectedAgentSessionId", 20)
    return int(ui.js("selectedAgentSessionId"))


@flow
def chat_draft(ui: UI, _paths: Paths) -> None:
    """BH145, BH146, BH148, BH149: what the author has written, attached or changed is not lost."""
    tab(ui, "Agents")
    quick = "Polish the abstract."
    with ui.case(
        "Chat draft", "a quick prompt goes behind what is typed; the next one replaces it"
    ):
        ui.click("#btnNewAgentChat")
        ui.fill(COMPOSER, "my own words")
        ui.js("t => fillQuickPrompt(t)", quick)
        assert typed(ui) == f"my own words\n\n{quick}"
        ui.js("fillQuickPrompt('Another.')")
        assert typed(ui) == "my own words\n\nAnother."
    with ui.case("Chat draft", "the / button opens the menu in front of what is typed"):
        ui.js("selectScannerModel('claude', '', 'Auto')")
        ui.fill(COMPOSER, "why is this so")
        ui.js("openSlashPalette()")
        ui.shown("#slashCommandMenu")
        ui.click('[data-slash-cmd="/leafgit-ask"]')
        assert typed(ui) == "/leafgit-ask why is this so"
    with ui.case("Chat draft", "a terminal command that does not open gives the text back", NO):
        stub(ui, "**/api/chat-terminal/run", {"detail": "The chat is still working."}, 409)
        ui.fill(COMPOSER, "keep these words")
        ui.js("openSlashPalette()")
        ui.click('[data-slash-cmd="/model"]')
        ui.toast("still working")
        assert typed(ui) == "keep these words"
        ui.fill(COMPOSER, "/model opus")
        ui.js("hideSlashMenu()")
        ui.js("sendChatMessage()")
        assert typed(ui) == "/model opus"
        ui.page.unroute_all()
    upload = """name => { const d = new DataTransfer(); d.items.add(new File(['x'], name));
      const i = document.getElementById('chatFileInput'); i.files = d.files;
      i.dispatchEvent(new Event('change')); }"""
    with ui.case("Chat draft", "Send waits for a file that is still on its way"):
        ui.click("#btnNewAgentChat")
        slow(ui, "/attachments$", 700, "POST")
        ui.fill(COMPOSER, "see the file")
        ui.js(upload, "late.txt")
        ui.click("#btnSendChatMessage")
        ui.true(IDLE, 40)
        fast(ui)
        first = ui.js(SAID, ui.js("selectedAgentSessionId"))[0]
        assert [a["original_name"] for a in first["attachments"]] == ["late.txt"]
        assert ui.js("pendingAttachments.length") == 0
    with ui.case("Chat draft", "a file that does not arrive keeps the message in the box", NO):
        stub(ui, "**/api/agent/attachments", {"detail": "The disk is full."}, 507)
        ui.fill(COMPOSER, "without it")
        ui.js(f"() => {{ ({upload})('no.txt'); sendChatMessage(); }}")
        ui.toast("The disk is full.")
        ui.page.wait_for_timeout(300)
        assert typed(ui) == "without it"
        ui.page.unroute_all()
    with ui.case("Chat draft", "New Chat and Retry leave the attached file in the draft"):
        ui.js(upload, "draft.txt")
        ui.true("pendingAttachments.length === 1")
        ui.click("#btnNewAgentChat")
        assert ui.js("pendingAttachments.length") == 1 and typed(ui) == "without it"
        ui.js("retryWithFullAccess('the old question')")
        ui.true(IDLE, 40)
        assert not ui.js(SAID, ui.js("selectedAgentSessionId"))[0]["attachments"]
        assert ui.js("pendingAttachments.length") == 1 and typed(ui) == "without it"
        ui.js("removePendingAttachment(0)")
    with ui.case("Chat draft", "a change to a queued message is kept when the message is sent"):
        one = new_chat(ui, "HOLDTURN")
        ui.shown("#btnStopChatTurn", 20)
        ui.fill(COMPOSER, "first wording")
        ui.click("#btnSendChatMessage")
        ui.click('[data-queue-act="edit"]')
        ui.fill("textarea[data-queue-edit]", "better wording")
        ui.js("i => selectAgentSession(i)", one - 1)
        ui.gone("textarea[data-queue-edit]")
        ui.js("i => selectAgentSession(i)", one)
        ui.true("document.querySelector('textarea[data-queue-edit]')?.value === 'better wording'")
        ui.js("chatQueueSteer(chatQueues.get(selectedAgentSessionId)[0].id)")
        ui.toast("left the queue before")
        assert typed(ui) == "better wording"
        ui.fill(COMPOSER, "")
        ui.true(IDLE, 40)


@flow
def chat_reading(ui: UI, paths: Paths) -> None:
    """BH147, BH150, BH152, BH153: the page shows the chat as it is and tells what failed."""
    tab(ui, "Agents")
    sid = new_chat(ui, "first turn")
    ui.true(IDLE, 40)
    with ui.case("Chat page", "a skill pinned before the first turn is still pinned after it"):
        ui.home()
        tab(ui, "Agents")
        ui.click("#btnNewAgentChat")
        skill = ui.js("ensureSkillCatalog(true).then(c => c[0].id)")
        ui.js(
            "id => { composerSkills = [{ id, mode: 'pinned' }]; savePinnedSkills(); renderSkillChips(); }",
            skill,
        )
        ui.fill(COMPOSER, "with a skill")
        ui.click("#btnSendChatMessage")
        ui.true(IDLE, 40)
        ui.page.wait_for_timeout(1500)
        assert ui.js(PINNED) == [f"{skill}:pinned"]
    with ui.case("Chat page", "another chat never has the skills of the one before"):
        assert ui.js("i => { selectAgentSession(i); return composerSkills.length; }", sid) == 0
        assert ui.js("() => { startNewAgentChat(); return composerSkills.length; }") == 0
    with ui.case("Chat page", "a new chat does not show the context of the one before"):
        ui.js("i => selectAgentSession(i)", sid)
        ui.true("/\\d/.test(document.getElementById('usageRingPct').textContent)")
        ui.click("#btnNewAgentChat")
        ui.has("#usageRingPct", "—", 2)
    with ui.case("Chat page", "reading older messages is not interrupted by the running turn"):
        ui.js(
            """i => fetch(`/api/agent/sessions/${i}/messages`, {method: 'POST',
              headers: {'Content-Type': 'application/json'},
              body: JSON.stringify({role: 'assistant', content: 'line\\n\\n'.repeat(400)})})""",
            sid,
        )
        ui.js("i => selectAgentSession(i)", sid)
        area = "document.getElementById('agentChatScrollArea')"
        ui.true(f"{area}.scrollTop > 1000")
        ui.fill(COMPOSER, "HOLDTURN")
        ui.click("#btnSendChatMessage")
        ui.shown("#btnStopChatTurn", 20)
        ui.page.wait_for_timeout(3000)  # the answers to the send are in: they go to the end
        ui.true("chatAtEnd()")
        ui.js(f"{area}.scrollTop = 100")
        ui.js(
            "i => handleAgentStreamEvent({session_id: i, kind: 'text', text: 'more', provider: 'claude'})",
            sid,
        )
        look = f"[{area}.scrollTop, {area}.scrollHeight, {area}.clientHeight, chatSending.size]"
        assert ui.js(f"{area}.scrollTop") == 100, ("after text", ui.js(look))
        ui.js("i => selectAgentSession(i)", sid)
        assert ui.js(f"{area}.scrollTop") == 100, ("after select", ui.js(look))
    with ui.case("Chat page", "a Stop that fails says so", NO):
        stub(ui, "**/stop", {"detail": "Not now."}, 500)
        ui.errors.clear()
        ui.click("#btnStopChatTurn")
        ui.toast("Could not stop it: Not now.")
        assert "Stopping" not in ui.js("chatStreamState.get(selectedAgentSessionId).status")
        ui.page.unroute_all()
        ui.errors.clear()  # the answer 500 above was made here
    ui.click("#btnStopChatTurn")
    ui.true(IDLE, 40)
    with ui.case("Chat page", "a late rename does not change the title of another chat"):
        slow(ui, "/title$", 600, "PATCH")
        ui.js(
            """i => { startRenameActiveSession();
              document.getElementById('agentDetailTitleInput').value = 'Renamed late';
              commitRenameActiveSession(); selectAgentSession(i); }""",
            sid + 1,
        )
        ui.toast("Session renamed")
        fast(ui)
        ui.has("#agentDetailTitle", "with a skill")
        ui.has(f'[data-session-id="{sid}"]', "Renamed late")
    with ui.case("Chat page", "a refused web address is not called connected", NO):
        ui.js("openRemoteConnectModal('claude')")
        ui.fill("#remoteUrlInput", "javascript:alert(1)")
        ui.js("saveRemoteSessionUrl()")
        ui.toast("Could not connect it")
        assert not any("connected!" in t for t in ui.toasts())
        ui.js("closeRemoteConnectModal()")
    with ui.case("Chat page", "a message is given back when the terminal keeps the chat", NO):
        stub(ui, "**/api/remote-sync/dispatch", {"detail": "open in the CLI Terminal"}, 409)
        ui.accept_dialogs = False
        ui.fill(COMPOSER, "not lost")
        ui.click("#btnSendChatMessage")
        ui.toast("open in the CLI Terminal")
        ui.accept_dialogs = True
        ui.page.unroute_all()
        assert typed(ui) == "not lost"
        ui.fill(COMPOSER, "")
    with ui.case("Chat page", "more than fifty chats are listed"):
        ui.js(
            """async () => { for (let n = 0; n < 55; n++) await fetch('/api/agent/sessions', {method: 'POST',
              headers: {'Content-Type': 'application/json'}, body: JSON.stringify({agent_name: 'claude',
              session_title: `many ${n}`, user_intent: '', agent_response_summary: ''})});
              await loadAgentSessions(false); }"""
        )
        assert ui.js("document.querySelectorAll('#agentSessionList [data-session-id]').length") > 55
    main = paths["paper"] / "main.tex"
    ui.js("switchTab('ide')")
    open_file(ui, "main.tex")
    with ui.case("Popup chat", "the editor's text is saved before the agent reads it"):
        ui.js("togglePopupChat()")
        add_text(ui, "% typed before asking\n")
        ui.fill("#popupChatInput", "what is new?")
        ui.js("sendPopupChatMessage()")
        assert "typed before asking" in main.read_text("utf-8")
        ui.has("#popupChatTimeline", "what is new?", 40)
        git(paths["paper"], "checkout", "-q", "--", "main.tex")
        ui.js("openFile('main.tex')")
    with ui.case("Popup chat", "question and answer show, and /leafgit-ask changes nothing"):
        ui.home()
        ui.js("switchTab('ide')")
        open_file(ui, "main.tex")
        ui.js("togglePopupChat()")
        ui.fill("#popupChatInput", "asked in the popup")
        ui.js("sendPopupChatMessage()")
        ui.has("#popupChatTimeline", "Reply from the fake agent", 40)
        ui.has("#popupChatTimeline", "asked in the popup")
        folder = paths["paper"] / ".leafgit" / "worktrees"
        there = len(list(folder.iterdir()))
        ui.fill("#popupChatInput", "/leafgit-ask please add a comment?")
        ui.js("sendPopupChatMessage()")
        ui.has("#popupChatTimeline", "please add a comment?", 40)
        assert len(list(folder.iterdir())) == there  # an answer needs no worktree
    with ui.case("Popup chat", "a question that is not sent stays in the box", NO):
        ui.page.route("**/api/agent/sessions", lambda route: route.abort())
        ui.fill("#popupChatInput", "do not lose me")
        ui.js("sendPopupChatMessage()")
        ui.toast("did not answer")
        assert ui.js("document.getElementById('popupChatInput').value") == "do not lose me"
        ui.page.unroute_all()
    with ui.case("Popup chat", "a failed answer is told when the popup is closed", NO):
        ui.fill("#popupChatInput", "boom")
        ui.js("sendPopupChatMessage()")
        ui.js("togglePopupChat()")
        ui.toast("fake agent failure", 40)


@flow
def chat_worktrees(ui: UI, paths: Paths) -> None:
    """BH155: every chat works in its own worktree, also when several are used in one visit."""
    tab(ui, "Agents")
    folder = paths["paper"] / ".leafgit" / "worktrees"
    with ui.case("Chat worktrees", "a second chat does not write into the worktree of the first"):
        one = new_chat(ui, "please add a comment")
        ui.true(IDLE, 40)
        two = new_chat(ui, "please add a comment")
        ui.true(IDLE, 40)
        for chat in (one, two):
            text = (folder / f"chat-{chat}" / "main.tex").read_text("utf-8")
            assert text.count("fixed by") == 1, chat
    with ui.case("Chat worktrees", "going back to a chat shows its worktree again"):
        ui.js("i => selectAgentSession(i)", one)
        ui.true(f"document.getElementById('worktreeSelect').value === 'wt-chat-{one}'")
        ui.js("i => selectAgentSession(i)", two)
        ui.true(f"document.getElementById('worktreeSelect').value === 'wt-chat-{two}'")
    with ui.case("Chat worktrees", "a message on its way keeps the worktree of its chat"):
        slow(ui, "/messages$", 500, "POST")
        ui.fill(COMPOSER, "please add a comment")
        ui.js("() => { sendChatMessage(); }")
        ui.js("i => selectAgentSession(i)", one)
        ui.until(lambda: len(ui.js(SAID, two)) == 4, "the answer", 40)
        fast(ui)
        text = (folder / f"chat-{one}" / "main.tex").read_text("utf-8")
        assert text.count("fixed by") == 1
    with ui.case("Chat worktrees", "a chat whose worktree was deleted shows main"):
        ui.js("i => selectAgentSession(i)", two)
        ui.js(f"fetch('/api/worktrees/wt-chat-{one}?force=true', {{method: 'DELETE'}})")
        ui.js("loadNativeWorktrees()")
        ui.js("i => selectAgentSession(i)", one)
        assert ui.js("document.getElementById('worktreeSelect').value") == "main"
    with ui.case("Chat worktrees", "what was undone still says so after a reload"):
        ui.js("i => selectAgentSession(i)", two)
        cards = ui.page.locator("#agentChatTimeline [data-undo]")
        ui.until(lambda: cards.count() == 2, "both changes")
        cards.last.click()
        ui.has("#agentChatTimeline", "Undone.")
        ui.home()
        tab(ui, "Agents")
        ui.js("i => selectAgentSession(i)", two)
        ui.has("#agentChatTimeline", "Undone.")
        assert cards.count() == 1


@flow
def direct_mode(ui: UI, paths: Paths) -> None:
    """BH143, BH144: Direct Mode shows what the server has, and Undo Run undoes only the run."""
    main, intro = paths["paper"] / "main.tex", paths["paper"] / "sections" / "intro.tex"
    before, intro_before = main.read_text("utf-8"), intro.read_text("utf-8")
    box = "document.getElementById('chkProtectMainBranch').checked"
    with ui.case("Direct Mode", "the page shows the protection the paper has"):
        ui.js(PROTECT, False)
        ui.home()
        ui.true("window.v17ProtectMain === false")
        settings(ui, "paper")
        ui.true(f"!{box}")
        ui.page.locator("#settingsProject").select_option("other")
        ui.true(box)
        ui.page.locator("#chkProtectMainBranch").uncheck()
        ui.toast("Direct AI Edit enabled")
        ui.page.locator("#chkProtectMainBranch").check()
        ui.toast("main branch protected")
        assert ui.js("window.v17ProtectMain") is False  # the open paper is another one
    with ui.case("Revise Mode", "the settings of another paper change that paper only"):
        ui.page.locator("#settingsProject").select_option("other")
        ui.page.wait_for_timeout(500)
        ui.js(  # a colour the open paper does not have, or the two could not be told apart
            """() => { const rgb = c => { const x = document.createElement('i'); x.style.color = c;
                return x.style.color; };
              const open = rgb(document.getElementById('subReviseColor').value);
              [...document.querySelectorAll('#settingsReviseSwatches button')]
                .find(b => b.style.backgroundColor !== open).click(); }"""
        )
        ui.toast("Revise color set to")
        color = ui.js("document.getElementById('settingsReviseColor').value")
        saved = {
            name: ui.js(
                """async name => (await (await plainFetch('/api/submissions',
                  {headers: {'X-LeafGit-Paper': name}})).json()).revise.color_hex""",
                name,
            )
            for name in ("other", "matrix")
        }
        assert saved["other"] == color != saved["matrix"], (saved, color)
        assert ui.js("document.getElementById('subReviseColor').value") == saved["matrix"]
        ui.page.locator("#settingsProject").select_option("matrix")
        ui.true(f"document.getElementById('settingsReviseColor').value === '{saved['matrix']}'")
        ui.page.locator("#settingsProject").select_option("other")
        ui.true(f"document.getElementById('settingsReviseColor').value === '{color}'")
        assert ui.js("document.getElementById('subReviseColor').value") == saved["matrix"]
    with ui.case("Direct Mode", "a refused change puts the box back", NO):
        stub(ui, "**/protect-main", {"detail": "Not now."}, 409)
        ui.page.locator("#chkProtectMainBranch").click()
        ui.toast("Not now.")
        ui.true(box)
        ui.page.unroute_all()
        ui.click(ui.on("closeAuthModal()"))
    with ui.case("Direct Mode", "Undo Run without a run leaves the author's work"):
        tab(ui, "Agents")
        main.write_text(before + "% not committed\n", "utf-8")
        ui.click("#btnNewAgentChat")
        ui.click("#btnUndoDirectRun")
        ui.toast("No agent run to undo")
        assert "% not committed" in main.read_text("utf-8")
    with ui.case("Direct Mode", "Undo Run leaves what was typed in another file since"):
        new_chat(ui, "please add a comment")
        ui.true(IDLE, 40)
        assert main.read_text("utf-8") != before + "% not committed\n"
        intro.write_text(intro_before + "typed after the run\n", "utf-8")
        ui.click("#btnUndoDirectRun")
        ui.toast("Restored main")
        assert main.read_text("utf-8") == before + "% not committed\n"
        assert "typed after the run" in intro.read_text("utf-8")
    main.write_text(before, "utf-8")
    intro.write_text(intro_before, "utf-8")
    ui.js(PROTECT, True)
    ui.home()


@flow
def settings_failures(ui: UI, paths: Paths) -> None:
    """BH154: Settings, the MCP page and Memory say what went wrong."""
    with ui.case("Settings failures", "a refused AI setting gives its reason", NO):
        settings(ui, "agents")
        ui.true("document.getElementById('aiIdleTimeoutInput').value")
        ui.fill("#aiOllamaUrlInput", "ftp://x")
        ui.js("saveAiSettings()")
        ui.toast("must look like")
        ui.fill("#aiOllamaUrlInput", "")
    with ui.case("Settings failures", "an update check without an answer ends", NO):
        settings(ui, "updates")
        ui.page.wait_for_timeout(1500)  # the answer the tab asked for on opening is in
        ui.page.route("**/api/system/**", lambda route: route.abort())
        ui.js("checkForUpdate()")
        ui.has("#updMessage", "Could not check")
        settings(ui, "info")
        ui.has("#systemInfo", "Could not read")
        ui.page.unroute_all()
    with ui.case("Settings failures", "a refused interval says which values are fine", NO):
        settings(ui, "sync")
        ui.fill("#daemonInterval", "0")
        ui.click("#btnToggleDaemon")
        ui.toast("greater than")
        ui.fill("#daemonInterval", "300")
        ui.click(ui.on("closeAuthModal()"))
    with ui.case("Settings failures", "a refused language is not shown as chosen", NO):
        settings(ui, "paper")
        ui.page.route(
            "**/api/project/language*",
            lambda route: (
                route.continue_()
                if route.request.method == "GET"
                else route.fulfill(
                    status=409, content_type="application/json", body='{"detail": "No."}'
                )
            ),
        )
        ui.page.wait_for_timeout(800)  # the section has read the language by then
        saved = ui.js("document.getElementById('paperLanguage').value")
        ui.page.locator("#paperLanguage").select_option("vi" if saved == "en" else "en")
        ui.toast("No.")
        ui.true(f"document.getElementById('paperLanguage').value === '{saved}'")
        ui.page.unroute_all()
        ui.click(ui.on("closeAuthModal()"))
    with ui.case("Accounts", "a sign-in begun before a reload shows its code again", STUB):
        settings(ui, "accounts")
        code = {"state": "waiting", "message": "Type this code", "user_code": "AB12-CD34"}
        stub(ui, "**/api/auth/browser-login/github", code)
        stub(ui, "**/api/auth/browser-login", {"detail": "This is already in progress."}, 503)
        ui.errors.clear()
        ui.click("#btnLoginGithub")
        ui.has("#loginStatusGithub", "AB12-CD34")
        ui.page.unroute_all()
        ui.js("stopBrowserLoginPoll('github')")
        ui.errors.clear()  # the answer 503 above was made here
    with ui.case("Accounts", "a refused cookie gives its reason", NO):
        ui.fill("#authOlCookieInput", "wrong")
        ui.click("#btnSaveOverleafAuth")
        ui.toast("Overleaf rejected this cookie")
        ui.fill("#authOlCookieInput", "")
    with ui.case("Accounts", "the connection test names the account"):
        ui.click("#btnTestAuth")
        ui.has("#authTestResult", "GitHub: ✓ (matrix)", 20)
    with ui.case("Accounts", "after signing out, the last sign-in is not shown as valid"):
        ui.js("renderBrowserLoginStatus('github', 'success', 'Signed in as matrix.', null)")
        ui.shown("#loginStatusGithub")
        ui.click(ui.on("disconnectGithubAuth()"))
        ui.toast("Signed out of GitHub")
        ui.gone("#loginStatusGithub")
    with ui.case("Templates", "a template without a name is refused in words", NO):
        settings(ui, "templates")
        ui.click("#btnTemplateAdd")
        ui.toast("Enter a name")
        ui.click(ui.on("closeAuthModal()"))
    with ui.case("Appearance", "the compile menu keeps its text inside"):
        ui.click("#btnCompileMenu")
        menu = "document.getElementById('compileDropdownMenu')"
        assert ui.js(f"{menu}.scrollWidth <= {menu}.clientWidth")
        ui.click("#btnCompileMenu")
    with ui.case("Appearance", "a blue button keeps white text in the light theme"):
        ui.js("toggleThemeMode()")
        color = "getComputedStyle(document.getElementById('btnSubmitLock')).color"
        assert ui.js(color) == "rgb(255, 255, 255)"
        ui.js("toggleThemeMode()")
    with ui.case("Appearance", "the terminal's status line can be read in the light theme"):
        ui.js("document.documentElement.classList.contains('light') || toggleThemeMode()")
        for part in ("terminalStatus", "ptyFallbackInput"):
            back = f"getComputedStyle(document.getElementById('{part}')).backgroundColor"
            assert ui.js(back) == "rgb(255, 255, 255)", (part, ui.js(back))
        ui.js("toggleThemeMode()")
    with ui.case("Model picker", "a search without a match and a failed refresh say so", NO):
        tab(ui, "Agents")
        ui.js("toggleModelPicker()")
        ui.fill("#modelPickerSearch", "no such model")
        ui.true("document.body.innerText.includes('No model with this name')")
        ui.page.route("**/api/agent/scanner*", lambda route: route.abort())
        ui.js("scanAgentModels(true)")
        ui.toast("Could not refresh the models")
        ui.page.unroute_all()
        ui.home()
    with ui.case("MCP page", "wrong arguments and a silent server are told", NO):
        tab(ui, "Mcp")
        ui.click("#mcpToolList button")
        ui.fill("#mcpArgsInput", "[]")
        ui.click("#btnRunMcpTool")
        ui.toast("MCP tool call failed")
        assert not any("[object" in t for t in ui.toasts())
        ui.fill("#mcpArgsInput", "{}")
        ui.page.route("**/api/mcp/call", lambda route: route.abort())
        ui.click("#btnRunMcpTool")
        ui.has("#mcpToolOutput", "did not answer")
        ui.page.unroute_all()
    note = paths["paper"] / ".agents" / "memory" / "windows.md"
    with ui.case("Memory", "a file from a Windows editor shows its entries"):
        note.write_bytes(b"\xef\xbb\xbf## 2026-01-02 Kept\r\ntext\r\n")
        tab(ui, "Memory")
        ui.has("#memoryFiles", "2026-01-02 Kept")
        note.unlink()
    with ui.case("Memory", "a server that does not answer is not an empty memory", NO):
        ui.page.route("**/api/memory", lambda route: route.abort())
        ui.js("loadMemory()")
        ui.has("#memoryFiles", "Could not read the memory")
        ui.page.unroute_all()


@flow
def papers_round5(ui: UI, paths: Paths) -> None:
    """BH180 to BH199: references, reviews, skills, materials and tickets."""
    paper = paths["paper"]
    bib = paper / "round5.bib"
    slash = "DBLP:conf/nips/X17"
    bib.write_text(
        f"@article{{{slash}, title={{A Paper About Gates}}, year={{2017}}}}\n"
        "@misc{two, title={Second thing}, year={2022}}\n"
        "@misc{three, title={Third thing}, year={2023}}\n",
        "utf-8",
    )
    ui.home()
    tab(ui, "Bib")
    ui.page.locator("#bibFileSelect").select_option("round5.bib")
    ui.has("#bibCardList", slash)
    raw = "document.getElementById('bibRawEditor').value"

    def asked(what: str) -> bool:
        return any(what in d for d in ui.dialogs)

    with ui.case("References", "delete asks first, so that a second click deletes no other", NO):
        ui.js("selectBibByKey('two')")
        ui.accept_dialogs = False
        ui.dialogs.clear()
        ui.click("#btnBibDelete")
        ui.until(lambda: asked("Delete 'two'"), "the question")
        ui.page.wait_for_timeout(300)
        ui.accept_dialogs = True
        assert "{two," in bib.read_text("utf-8")
    with ui.case("References", "a key with a slash is deleted"):
        ui.js("k => selectBibByKey(k)", slash)
        ui.click("#btnBibDelete")
        ui.until(lambda: slash not in bib.read_text("utf-8"), "the entry gone")
    with ui.case("References", "an entry that changed on disk is not overwritten unasked", NO):
        ui.js("selectBibByKey('two')")
        ui.fill("#bibRawEditor", "@misc{two, title={Second thing}, year={2024}}")
        text = bib.read_text("utf-8").replace("Third thing", "Third")
        bib.write_text(text.replace("year={2022}", "year={2022}, note={By the agent}"), "utf-8")
        ui.accept_dialogs = False
        ui.dialogs.clear()
        ui.click("#btnBibSaveEntry")
        ui.until(lambda: asked("changed on disk"), "the question")
        ui.accept_dialogs = True
        assert "By the agent" in bib.read_text("utf-8") and "2024" in ui.js(raw)
        ui.click("#btnBibSaveEntry")
        ui.until(lambda: "2024" in bib.read_text("utf-8"), "saved over it")
        ui.toast("Saved reference 'two'")  # this save is over: the next press is not held back
    with ui.case("References", "a second press of Save adds no second entry"):
        ui.js("selectBibByKey('two')")
        ui.fill("#bibRawEditor", "@misc{cats, title={A Whole New Work On Cats}, year={2021}}")
        ui.js("() => { saveBibEntry(); saveBibEntry(); }")
        ui.toast("another paper than 'two'")
        ui.page.wait_for_timeout(500)
        assert bib.read_text("utf-8").count("Cats}") == 1
    with ui.case("References", "a lookup never replaces typed text unasked", NO):
        found = {"title": "Found", "bibtex": "@misc{found, title={Found}}", "source": "crossref"}
        stub(ui, "**/api/bib/search", found)
        slow(ui, "/api/bib/search", 600, "POST")
        ui.js("selectBibByKey('two')")
        ui.fill("#scholarQueryInput", "10.1000/x")
        ui.accept_dialogs = False
        ui.js("() => { fetchScholarBibtex(); }")
        ui.fill("#bibRawEditor", "typed meanwhile")
        ui.page.wait_for_timeout(1200)
        assert ui.js(raw) == "typed meanwhile"
        ui.js("fetchScholarBibtex()")
        assert ui.js(raw) == "typed meanwhile"
        ui.js("selectBibByKey('three')")
        assert ui.js(raw) == "typed meanwhile"
        ui.accept_dialogs = True
        ui.js("fetchScholarBibtex()")
        ui.true(f"{raw}.includes('{{found,')")
        fast(ui)
        ui.page.unroute_all()
    ui.fill("#bibRawEditor", "")
    bib.unlink()
    notebooks = paths["base"] / "notebooks"
    signed_in = notebooks / "signed-in"
    config = paper / ".paper_materials" / "notebooklm_config.json"
    kept = config.read_text("utf-8") if config.is_file() else ""
    link_notebook(paper)
    sources = notebooks / "sources-nb-old.json"
    before = sources.read_text("utf-8") if sources.is_file() else ""
    sources.write_text(
        '[{"id": "s1", "title": "One", "url": "https://ex.org/1"},'
        ' {"id": "s2", "title": "Two", "url": "https://ex.org/2"}]'
    )
    tab(ui, "NotebookLM")
    with ui.case("NotebookLM", "a sync that failed says why and keeps the typed source", NO):
        signed_in.unlink(missing_ok=True)
        ui.js(
            "() => { document.getElementById('nlmManualSourceInput').value = 'https://ex.org/3'; }"
        )
        ui.js("syncNotebookLMSources(true)")
        ui.toast("NotebookLM is not signed in")
        assert ui.js("document.getElementById('nlmManualSourceInput').value")
        ui.js("() => { document.getElementById('nlmManualSourceInput').value = ''; }")
        signed_in.touch()
    with ui.case("NotebookLM", "removing a source or a note asks first", NO):
        ui.js("() => { document.getElementById('nlmPullToBibCheck').checked = false; }")
        ui.js("syncNotebookLMSources(false)")
        ui.has("#nlmSourcesList", "Two")
        ui.accept_dialogs = False
        ui.dialogs.clear()
        ui.click("#nlmSourcesList button")
        ui.until(lambda: asked("Remove this source"), "the question")
        ui.js("deleteStudioNote('x')")
        ui.accept_dialogs = True
        assert asked("Delete this note") and '"s1"' in sources.read_text("utf-8")
    with ui.case("NotebookLM", "a question belongs to the paper it was asked in"):
        ui.js(
            "() => ['first', 'second'].forEach(q => { askNotebookLMPreset(q + ' of this paper'); })"
        )
        ui.js("switchProject('other')")
        ui.true("nlmPending.length && nlmPending.every(x => x.state === 'done')", 30)
        ui.js("switchTab('notebooklm')")
        ui.page.wait_for_timeout(300)
        assert "of this paper" not in (ui.page.locator("#nlmQaHistory").text_content() or "")
        assert ui.js("document.getElementById('nlmNotebookIdInput').value") == ""
        assert ui.js("document.getElementById('nlmOpenLink').classList.contains('hidden')")
        assert ui.js("nlmPending.every(x => x.paper === 'matrix')")
        ui.js("switchProject('matrix')")
        ui.has("#nlmQaHistory", "second of this paper")
    if kept:
        config.write_text(kept, "utf-8")
    else:
        config.unlink()
    if before:
        sources.write_text(before, "utf-8")
    else:
        sources.unlink()
    # --- reviews ---
    from pypdf import PdfWriter
    from pypdf.annotations import Text

    from leafgit.reviews_manager import ReviewsManager

    kept = paper / ".paper_materials" / "reviews"
    aside = paper.with_name("round5-reviews")
    if kept.exists():
        kept.rename(aside)
    reviews = ReviewsManager(paper)
    reviews.save_review(
        "r5a.md",
        "# Associate Editor\n\n1. Shorten the paper 🙂.\n\n# Reviewer 1\n\n1. 请解释方法 of the paper.\n",
    )
    reviews.parse_review_markdown("r5a.md")
    reviews.save_review(
        "r5b.md", "# Reviewer 8\n\n1. Add a figure.\n\n# Reviewer 9\n\n1. Add it.\n"
    )
    reviews.parse_review_markdown("r5b.md")
    for ident in ("AE-C1", "R1-C1"):
        reviews.update_item(
            "r5a.md",
            ident,
            concern="Worry",
            severity="Minor",
            action_type="text_edit",
            rebuttal_response="An answer",
        )
    tab(ui, "Reviews")
    ui.has("#revisionMatrixBody", "AE-C1")
    with ui.case(
        "Reviews", "a typed place and an open answer stay when an agent changes the table"
    ):
        ui.fill('[data-span-input="AE-C1"]', "main.tex:L1-L2")
        unfolded = "document.querySelector('[data-review-item=\"R1-C1\"] details').open"
        ui.js(f"() => {{ {unfolded} = true; }}")
        reviews.update_item("r5a.md", "R1-C1", concern="Another worry")
        ui.js("openReviewMatrix(activeReviewFile)")
        ui.has("#revisionMatrixBody", "Another worry")
        assert ui.page.locator('[data-span-input="AE-C1"]').input_value() == "main.tex:L1-L2"
        assert ui.js(unfolded)
    with ui.case("Reviews", "while another review is read no button of the last one is left", NO):
        slow(ui, "/api/reviews/r5b.md/matrix", 700)
        ui.js("() => { openReviewMatrix('r5b.md'); }")
        ui.gone("#btnResolveReview")
        assert "AE-C1" not in ui.page.locator("#revisionMatrixBody").inner_text()
        ui.has("#revisionMatrixBody", "R8-C1")
        fast(ui)
    with ui.case(
        "Reviews", "Agree saves the way that was chosen, and nothing that changed since", NO
    ):
        manager = ReviewsManager(paper)
        body = "".join(f"{n}. Please explain point {n}.\n\n" for n in (1, 2))
        manager.save_review("r5c.md", "# Reviewer 7\n\n" + body)
        manager.parse_review_markdown("r5c.md")
        one, two = (row["item_id"] for row in manager.get_matrix("r5c.md"))
        for ident in (one, two):
            manager.update_item(
                "r5c.md",
                ident,
                concern="c",
                severity="Major",
                action_type="text_edit",
                response_plan="Plan A",
            )
        ui.js("loadReviews()")
        ui.js("openReviewMatrix('r5c.md')")
        ui.has("#revisionMatrixBody", "Plan A")
        box = f'[data-approve="{one}"]'
        ui.page.locator(f"{box} select").select_option("rebuttal_only")
        ui.page.locator(f'[data-approve="{two}"] select').focus()
        manager.update_item("r5c.md", two, response_plan="Plan B")
        ui.js("openReviewMatrix('r5c.md')")
        ui.has("#revisionMatrixBody", "Plan B")
        assert ui.page.locator(f"{box} select").input_value() == "rebuttal_only"
        ui.click("#reviewWaiting button")
        ui.toast("press its own Agree first")
        ui.click(f"{box} button")
        ui.toast(f"Agreed: {one}")
        manager.update_item("r5c.md", two, response_plan="Plan C")
        ui.click("#reviewWaiting button")
        ui.toast("changed while you read")
        ui.has("#revisionMatrixBody", "Plan C")
        done = {row["item_id"]: row for row in manager.get_matrix("r5c.md")}
        assert done[one]["action_type"] == "rebuttal_only" and not done[two].get("approved")
        manager.delete_review("r5c.md")
        ui.js("openReviewMatrix('r5b.md')")
        ui.has("#revisionMatrixBody", "R8-C1")
    with ui.case("Reviews", "comments of an advisor's PDF show at once; a wrong file says so"):
        annotated = paths["base"] / "advisor r5.pdf"
        writer = PdfWriter()
        writer.add_blank_page(600, 800)
        writer.add_annotation(0, Text(rect=(50, 50, 70, 70), text="Làm rõ câu này"))
        writer.write(annotated)
        ui.page.locator("#advisorPdfInput").set_input_files(str(annotated))
        ui.has("#revisionMatrixBody", "Làm rõ câu này")
        annotated.write_bytes(b"no pdf")
        ui.page.locator("#advisorPdfInput").set_input_files(str(annotated))
        ui.until(
            lambda: "bg-rose-950" in ui.js("document.getElementById('toast').className"), "red"
        )
    with ui.case("Reviews", "a letter with emoji and Chinese has a PDF, and says what it lacks"):
        ui.click("#btnExportRebuttal")
        ui.until(lambda: any("[?] for: " in t and "🙂" in t for t in ui.toasts()), "toast", 40)
        ui.shown("#btnDownloadRebuttalPdf")
    with ui.case("Reviews", "another paper shows no letter of this one", NO):
        ui.js("switchProject('other')")
        ui.gone("#rebuttalExportPreview")
        ui.gone("#btnDownloadRebuttalPdf")
        ui.js("switchProject('matrix')")
        ui.toast("Switched to matrix")
    shutil.rmtree(kept, ignore_errors=True)
    if aside.exists():
        aside.rename(kept)
    # --- materials ---
    logs = paper / ".paper_materials" / "02_experimental_logs"
    logs.mkdir(parents=True, exist_ok=True)
    for name in ("r5a.csv", "r5b.csv"):
        (logs / name).write_text("step,loss\n" * 3000, "utf-8")
    pdf_paper(logs / "r5c.pdf", "A Log")
    tab(ui, "Orchestra")
    ui.has("#materialsList", "r5a.csv")
    with ui.case("PaperOrchestra", "a long log is saved whole, a PDF is shown read only"):
        ui.js("openMaterial('experiment', 'r5a.csv')")
        ui.until(lambda: len(ui.js("materialText()")) == 30000, "the whole log")
        ui.js("() => { document.getElementById('materialEditorText').value += 'end\\n'; }")
        ui.click("#btnSaveMaterial")
        ui.until(lambda: (logs / "r5a.csv").read_text("utf-8").endswith("end\n"), "saved")
        assert len((logs / "r5a.csv").read_text("utf-8")) == 30004
        before = (logs / "r5c.pdf").read_bytes()
        ui.js("openMaterial('experiment', 'r5c.pdf')")
        ui.has("#materialEditorLabel", "read only")
        ui.click("#btnSaveMaterial")
        ui.toast("shown read only")
        assert (logs / "r5c.pdf").read_bytes() == before
    with ui.case("PaperOrchestra", "a log with Windows line ends keeps them"):
        (logs / "r5d.csv").write_bytes(b"step,loss\r\n1,2\r\n")
        ui.js("openMaterial('experiment', 'r5d.csv')")
        ui.has("#materialEditorLabel", "r5d.csv")
        ui.js("() => { document.getElementById('materialEditorText').value += '2,1\\n'; }")
        ui.click("#btnSaveMaterial")
        ui.until(lambda: (logs / "r5d.csv").read_bytes() == b"step,loss\r\n1,2\r\n2,1\r\n", "saved")
        (logs / "r5d.csv").unlink()
    with ui.case("PaperOrchestra", "a material and an outline that an agent changed: asks", NO):
        ui.js("openMaterial('experiment', 'r5b.csv')")
        ui.has("#materialEditorLabel", "r5b.csv")
        ui.fill("#materialEditorText", "mine")
        (logs / "r5b.csv").write_text("by the agent", "utf-8")
        ui.accept_dialogs = False
        ui.dialogs.clear()
        ui.click("#btnSaveMaterial")
        ui.until(lambda: asked("changed on disk"), "the question")
        assert (logs / "r5b.csv").read_text("utf-8") == "by the agent"
        assert ui.js("materialText()") == "mine"
        from leafgit.orchestra import PaperOrchestra

        ui.fill("#orchestraOutlineEditor", '{"mine": 1}')
        PaperOrchestra(paper).save_outline({"agent": 1})
        ui.dialogs.clear()
        ui.click(ui.on("saveOrchestraOutline()"))
        ui.until(lambda: asked("The outline changed"), "the question")
        ui.page.wait_for_timeout(300)
        assert PaperOrchestra(paper).status().outline_json == {"agent": 1}
        ui.accept_dialogs = True
        ui.js("() => { saveMaterialText(); saveMaterialText(); }")
        ui.until(lambda: (logs / "r5b.csv").read_text("utf-8") == "mine", "saved over it")
        ui.click(ui.on("saveOrchestraOutline()"))
        ui.until(lambda: PaperOrchestra(paper).status().outline_json == {"mine": 1}, "saved")
    with ui.case("PaperOrchestra", "delete, reset and an upload over a log ask first", NO):
        ui.accept_dialogs = False
        ui.dialogs.clear()
        ui.click('li:has-text("r5a.csv") [onclick^="deleteMaterial"]')
        ui.until(lambda: asked("Delete experiment/r5a.csv"), "the question")
        ui.click(ui.on("resetOrchestra()"))
        ui.until(lambda: asked("Reset the pipeline"), "the question")
        (paths["base"] / "r5a.csv").write_text("other", "utf-8")
        ui.page.locator("#materialKindSelect").select_option("experiment")
        ui.page.locator("#materialFileInput").set_input_files(str(paths["base"] / "r5a.csv"))
        ui.click(ui.on("uploadMaterialFile()"))
        ui.until(lambda: asked("r5a.csv is there already"), "the question")
        ui.page.wait_for_timeout(300)
        ui.accept_dialogs = True
        assert len((logs / "r5a.csv").read_text("utf-8")) == 30004
        assert PaperOrchestra(paper).status().outline_json == {"mine": 1}
        ui.js("resetOrchestra()")
        ui.until(lambda: not PaperOrchestra(paper).status().outline_json, "reset")
    # --- tickets ---
    from leafgit.issues import IssueStore

    store = IssueStore(paper)
    head = git(paper, "rev-parse", "HEAD")
    one = store.create("Reviewer 7", "minor-wording", "main.tex", "Reword it").id
    two = store.create("Reviewer 7", "minor-wording", "main.tex", "Another one").id
    for ident in (one, two):
        store.submit_fix(ident, head, f"Done {ident}")
    tab(ui, "Issues")
    ui.has("#issueList", two)
    with ui.case("Tickets", "typed guidance and notes stay with their ticket"):
        ui.js("id => selectIssue(id)", one)
        ui.has("#issueDetail", "Reword it")
        ui.fill("#issueGuidance", "Keep it short")
        ui.fill("#issueRejectNote", "Still too long")
        ui.js("id => selectIssue(id)", two)
        ui.has("#issueDetail", "Another one")
        tab(ui, "Ide")
        tab(ui, "Issues")
        ui.js("id => selectIssue(id)", one)
        ui.has("#issueDetail", "Reword it")
        assert ui.page.locator("#issueGuidance").input_value() == "Keep it short"
        ui.js("saveIssueGuidance()")
        ui.toast("Guidance saved")
        ui.until(lambda: store.get(one).guidance == "Keep it short", "saved")
        ui.page.wait_for_timeout(400)
        assert ui.page.locator("#issueRejectNote").input_value() == "Still too long"
        ui.js("requestIssueChanges()")
        ui.until(lambda: store.get(one).note == "Still too long", "sent back")
    with ui.case("Tickets", "while a ticket is read no button of the last one is left", NO):
        ui.js("id => selectIssue(id)", two)
        ui.has("#issueDetail", "Another one")
        slow(ui, f"/api/issues/{one}", 700)
        ui.js("id => { selectIssue(id); }", one)
        ui.gone("#issueDetail button:has-text('Approve')")
        ui.has("#issueDetail", "Reword it")
        fast(ui)
    with ui.case("Tickets", "a second click makes no second ticket", NO):
        ui.js("showIssueForm()")
        ui.fill("#issueFormSource", "Reviewer 8")
        ui.fill("#issueFormTarget", "main.tex")
        ui.js(
            "() => { for (const _ of [1, 2]) document.getElementById('issueForm').requestSubmit(); }"
        )
        ui.toast("Created REV-")
        ui.page.wait_for_timeout(500)
        assert len(store.list(source="Reviewer 8")) == 1
    for ticket in store.list(source="Reviewer"):
        store.path(ticket.id).unlink()
    # --- small ones ---
    with ui.case("References", "a reference that another tab adds shows at once"):
        bib.write_text("@misc{two, title={Second thing}, year={2022}}\n", "utf-8")
        ui.home()  # nothing typed is left from the cases above
        tab(ui, "Bib")
        ui.page.locator("#bibFileSelect").select_option("round5.bib")
        ui.has("#bibCountBadge", "entries")
        add = """bibtex => fetch('/api/bib/add', {method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({raw_bibtex: bibtex, bib_file: 'round5.bib'})}).then(r => r.status)"""
        assert ui.js(add, "@misc{fromtab, title={From Another Tab}, year={2020}}") == 200
        ui.has("#bibCardList", "fromtab")
        gone = (
            "fetch('/api/bib/fromtab?bib_file=round5.bib', {method: 'DELETE'}).then(r => r.status)"
        )
        assert ui.js(gone) == 200
        ui.true("!document.getElementById('bibCardList').innerText.includes('fromtab')")
    with ui.case("Language", "the box shows the saved language when the server is silent", NO):
        settings(ui, "paper")
        ui.until(lambda: ui.js("document.getElementById('paperLanguage').dataset.saved"), "saved")
        saved = ui.js("document.getElementById('paperLanguage').dataset.saved")
        away = "**/api/project/language*"
        ui.page.route(away, lambda r: r.abort() if r.request.method == "PUT" else r.continue_())
        ui.page.select_option("#paperLanguage", "vi" if saved == "en" else "en")
        ui.toast("Could not reach LeafGit")
        ui.true(f"document.getElementById('paperLanguage').value === '{saved}'")
        ui.page.unroute(away)
        ui.js("closeAuthModal()")
    with ui.case("Skills", "text typed while a skill moves or another is made stays", NO):
        for name in ("r5-one", "r5-two"):
            (paper / "skills" / name).mkdir(parents=True)
            (paper / "skills" / name / "SKILL.md").write_text(
                f"---\nname: {name}\ndescription: d\n---\nBody\n", "utf-8"
            )
        ui.home()
        tab(ui, "Skills")
        ui.until(
            lambda: ui.js("skillTreeData.files.some(f => f.path === 'skills/r5-one/SKILL.md')"),
            "listed",
        )
        ui.js("openSkillFile('skills/r5-one/SKILL.md')")
        ui.has("#skillBreadcrumb", "r5-one")
        ui.js("() => { skillPreviewMode = false; showSkillBody(); }")
        value = "document.getElementById('skillEditorText').value"
        slow(ui, "/api/skill-files/", 900, "POST")
        ui.js("openSkillMove('skills/r5-one')")
        ui.fill("#skillMoveName", "r5-new")
        ui.js("() => { moveSkillEntry(); }")
        ui.page.locator("#skillEditorText").press("Control+End")
        ui.page.locator("#skillEditorText").type("typed on")
        ui.has("#skillBreadcrumb", "r5-new")
        ui.true(f"{value}.includes('typed on')")
        ui.js("saveSelectedSkill()")
        assert "typed on" in (paper / "skills" / "r5-new" / "SKILL.md").read_text("utf-8")
        ui.js("toggleAddRepoSkillForm(true)")
        ui.fill("#newRepoSkillName", "r5-made")
        ui.js("() => { createRepoCustomSkill(); }")
        ui.page.locator("#skillEditorText").press("Control+End")
        ui.page.locator("#skillEditorText").type("typed more")
        ui.toast("Created skills/r5-made")
        ui.true(f"{value}.includes('typed more')")
        fast(ui)
        for name in ("r5-new", "r5-two", "r5-made"):
            shutil.rmtree(paper / "skills" / name)
        ui.home()
    with ui.case("Links", "a late answer of the paper picked before does not show", NO):
        settings(ui, "paper")
        ui.has("#linkRow-notebooklm", "Link & lock", 20)
        first, second = ui.js(
            """() => { const s = document.getElementById('settingsProject');
            return [s.value, [...s.options].map(o => o.value).find(v => v !== s.value)]; }"""
        )
        slow(ui, f"links/notebooklm\\?project={first}", 1500)
        slow(ui, f"project/language\\?project={first}", 1500)
        ui.js("name => { loadProjectLinks(name); }", first)
        ui.page.wait_for_timeout(300)
        ui.js("name => { loadProjectLinks(name); }", second)
        ui.page.wait_for_timeout(2500)
        fast(ui)
        assert ui.page.locator("#settingsProject").input_value() == second
        assert ui.page.locator("#linksProject").inner_text() == second
        ui.js("closeAuthModal()")
    with ui.case("NotebookLM", "a note that the server refuses is told", NO):
        tab(ui, "NotebookLM")
        full = {"detail": "Disk is full."}
        stub(ui, "**/api/notebooklm/notes**", full, 400)
        ui.js("() => { deleteStudioNote('x'); }")
        ui.toast("Could not delete the note")
        ui.js("() => { window._nlmRecentQa = [{question: 'q', answer: 'a'}]; }")
        ui.js("() => { saveAnswerToStudioNote(0); }")
        ui.toast("Could not save Studio Note")
        ui.js("() => showToast('')")
        ui.js("() => { runStudioPreset('faq', 'FAQ', 'attention?'); }")
        ui.toast("Could not save Studio Note", 30)
        ui.page.unroute("**/api/notebooklm/notes**")
    with ui.case("Papers", "a late answer of the paper left does not show in the next one", NO):
        ui.home()
        ui.js(
            """paper => { const now = window.fetch; window.fetch = async (url, how) => {
              const [mine, res] = [shownPaper === paper, await now(url, how)];
              const read = /^.api.(bib|reviews|materials|orchestra|notebooklm.status)/.test(url);
              if (mine && read) await new Promise(r => setTimeout(r, 2500));
              return res; }; }""",
            paths["paper"].name,
        )
        ui.js(
            """() => { loadBibEntries(); loadReviews(); loadOrchestraAndMaterials();
            loadNotebookLMStatus(); switchProject('other'); }"""
        )
        ui.true("shownPaper === 'other'", 15)
        for load in ("loadBibEntries", "loadReviews", "loadOrchestraAndMaterials"):
            ui.js(f"{load}()")
        shown = """['bibCardList', 'reviewRoundList', 'materialsList', 'nlmQaHistory']
          .map(id => document.getElementById(id).innerHTML).join('|')"""
        before = ui.js(shown)
        ui.page.wait_for_timeout(3500)
        assert ui.js(shown) == before
        ui.home()
        ui.js(f"switchProject('{paths['paper'].name}')")
        ui.true(f"shownPaper === '{paths['paper'].name}'", 15)
    # --- small screens ---
    with ui.case(
        "Layout", "on a phone and a tablet the chat has room, and its list opens and closes"
    ):
        shown_size = ui.page.viewport_size
        try:
            for width, height in ((360, 740), (768, 1024), (820, 1180)):
                ui.page.set_viewport_size({"width": width, "height": height})
                ui.home()
                for opener, menu, inside in (
                    ("#btnProjectPicker", "#projectPicker", "#btnNewProject"),
                    ("#btnCompileMenu", "#compileDropdownMenu", "#btnClearCache"),
                ):
                    ui.click(opener)
                    ui.shown(menu)
                    # On top at both ends: nothing cuts the menu or covers it
                    ui.true(
                        f"""(() => {{ const e = document.querySelector('{inside}');
                        const r = e.getBoundingClientRect(), y = r.top + r.height / 2;
                        return [r.left + 3, r.right - 3].every(x => e.contains(document.elementFromPoint(x, y)));
                        }})()"""
                    )
                    ui.click(opener)
                    ui.gone(menu)
                ui.js("switchTab('agents')")
                box = "document.getElementById('chatComposerInput').getBoundingClientRect().width"
                ui.true(f"{box} > {width * 0.7}")
                ui.fill("#chatComposerInput", f"Hello at {width}")
                ui.click("[onclick='sendChatMessage()']")
                ui.has("#agentDetailLinks", "Bind Remote")
                ui.click("#btnToggleChatSidebar")
                ui.shown("#agentSidebarPanel")
                ui.click("#btnToggleChatSidebar")
                ui.gone("#agentSidebarPanel")
                ui.click("#btnToggleChatSidebar")
                ui.click("#agentSidebarPanel [data-session-id]")
                ui.gone("#agentSidebarPanel")
                ui.click("#btnTogglePtyDrawer")
                ui.shown("#ptyDrawerPanel")
                ui.click("#ptyDrawerPanel [title='Hide inspector drawer']")
                ui.gone("#ptyDrawerPanel")
                ui.true(
                    """(() => { const [left, right] = document.querySelector('body > header').children;
                    return innerWidth < 640 || [...left.children].every(e => e.getBoundingClientRect().right
                      <= right.getBoundingClientRect().left + 1); })()"""
                )
        finally:
            ui.page.set_viewport_size(shown_size)
            ui.home()
    with ui.case("Layout", "Fit width shows the whole width of a page on a phone"):
        ui.page.set_viewport_size({"width": 360, "height": 740})
        try:
            tab(ui, "Ide")
            ui.click("#btnCompile")
            ui.toast("Compiled successfully", 60)
            ui.click("#layoutModePdf")
            ui.true(
                """(() => { const page = document.querySelector('#pdfCanvasContainer canvas');
                const pane = document.getElementById('pdfViewport');
                return page && page.getBoundingClientRect().width > 100
                  && pane.scrollWidth <= pane.clientWidth; })()""",
                20,
            )
        finally:
            ui.page.set_viewport_size(shown_size)
            ui.click("#layoutModeBoth")  # the layout is remembered: later flows need the PDF
            ui.home()
