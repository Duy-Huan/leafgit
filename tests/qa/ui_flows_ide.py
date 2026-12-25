"""Flows of the Web IDE found by the fifth round of the bug hunt (BH58, BH59, BH125-BH139).

Importing this module adds them to `ui_flows.FLOWS`; `ui_cases.py` does.
"""

from __future__ import annotations

import re
from pathlib import Path

from ui_flows import flow
from ui_kit import UI

Paths = dict[str, Path]

LABEL = "document.getElementById('compileStatusLabel').textContent"


def type_at(ui: UI, at: int, text: str) -> None:
    """Text put in as the author's typing does."""
    ui.js(
        """([at, t]) => window.cmView.dispatch(
          {changes: {from: at, insert: t}, userEvent: 'input.type'})""",
        [at, text],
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
