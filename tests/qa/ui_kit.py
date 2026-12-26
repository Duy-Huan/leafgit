"""The browser side of the matrix: cases, what they must observe, and which handlers fired."""

from __future__ import annotations

import html
import re
import time
import traceback
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sandbox import REPO

INDEX = REPO / "leafgit" / "web" / "static" / "index.html"
EVENTS = ("click", "change", "input", "keydown", "submit", "paste")
OK, NO, STUB = "ok", "refused", "ok (stubbed service)"

MORE_MENU = ("#btnOpenAuthModal", "#btnThemeToggle", "#btnCommandPalette")

# Every on* attribute and every listener bound from script must fire at least once.
RECORDER = """
(() => {
  window.__toasts = [];
  for (const type of EVENTS) {
    window.addEventListener(type, event => {
      let node = event.target;
      while (node && node.getAttribute) {
        const code = node.getAttribute('on' + type);
        if (code) window.__qaHit(type, code);
        node = node.parentElement;
      }
    }, true);
  }
  new MutationObserver(() => {
    const toast = document.getElementById('toast');
    if (toast && !toast.classList.contains('hidden')) {
      const text = toast.textContent;
      if (window.__toasts[window.__toasts.length - 1] !== text) window.__toasts.push(text);
    }
  }).observe(document, {subtree: true, childList: true, attributes: true, characterData: true});
})();
""".replace("EVENTS", str(list(EVENTS)))

# Actions that share one template button: each of them is a handler of its own.
GENERIC = {
    "hostButton": ["openHost", "disconnectHost", "removeHost"],
    "folderButton": ["chooseFolder", "chooseParent", "browseFolders"],
}

# Listeners bound from script: found by hand, each needs a case that names it.
LISTENERS = [
    "key: Ctrl+K opens the command palette",
    "key: Escape closes palette, sync menu and project picker",
    "key: Ctrl+I opens the AI popup",
    "key: Ctrl+S saves and compiles",
    "key: Ctrl+F opens the find bar",
    "click outside closes the project picker",
    "file tree: click opens a file or folder",
    "file tree: actions button",
    "file tree: context menu",
    "file tree: drag and drop moves",
    "file tree: drop of a computer file uploads",
    "file tree: click on empty space",
    "entry menu: items",
    "PDF: mouse up on the page",
    "PDF: click puts the cursor on the word",
    "PDF: double click jumps to the source",
    "PDF: Ctrl + wheel zooms around the pointer",
    "PDF: Ctrl +, - and 0 zoom while the pointer is over it",
    "PDF: scrolling updates the page number",
    "PDF: a fitted page follows the size of the pane",
    "editor: selecting text offers the AI button",
    "MCP: tool list item",
    "chat: drag and drop a file",
    "chat: Enter sends",
    "resizer: dragging resizes the PDF pane",
    "key: Ctrl+Alt+J shows the line in the PDF",
    "editor: typing schedules auto-compile",
    "editor: typing marks problems",
    "editor: completion",
    "editor: ghost",
    "problems panel: dragging, double click and arrows resize it",
    "layout: dragging the file tree splitter resizes the tree",
    "layout: Ctrl+\\ hides the rail and Ctrl+B hides the file tree",
    "layout: Escape and a click outside close the rail group menu",
    "conflicts: keys move, pick, edit and close",
    "references: dropping PDFs on the tab",
]


def handlers() -> list[tuple[int, str, str]]:
    """(line, event, code) of every on* attribute in the page, templates included."""
    source = INDEX.read_text(encoding="utf-8")
    pattern = re.compile(
        r'\son(EVENTS)\s*=\s*"((?:[^"\\]|\\.)*)"'.replace("EVENTS", "|".join(EVENTS)), re.S
    )
    found = []
    for match in pattern.finditer(source):
        line = source[: match.start()].count("\n") + 1
        code = html.unescape(match.group(2))
        if code.startswith("event.stopPropagation(); ${action}"):
            names = GENERIC["hostButton"]
            found += [
                (line, match.group(1), f"event.stopPropagation(); {n}(${{x}})") for n in names
            ]
        elif code.startswith("${action}("):
            found += [(line, match.group(1), f"{n}(${{x}})") for n in GENERIC["folderButton"]]
        else:
            found.append((line, match.group(1), code))
    return found


def matches(template: str, code: str) -> bool:
    pattern = ".*?".join(
        re.escape(part) for part in re.split(r"\$\{(?:[^{}]|\{[^{}]*\})*\}", template)
    )
    return re.fullmatch(pattern, code, re.S) is not None


@dataclass
class Result:
    surface: str
    item: str
    case: str
    path: str
    passed: bool
    detail: str = ""


class UI:
    def __init__(self, page: Any, url: str, shots: Path) -> None:
        self.page, self.url, self.shots = page, url, shots
        self.results: list[Result] = []
        self.fired: set[tuple[str, str]] = set()
        self.listeners: set[str] = set()
        self.responses: list[tuple[str, str, int]] = []
        self.errors: list[str] = []
        self.mark = 0
        self.toast_mark = 0
        self.accept_dialogs = True
        self.answer = ""  # typed into the next questions of the browser (`window.prompt`)
        self.dialogs: list[str] = []
        page.expose_function("__qaHit", lambda kind, code: self.fired.add((kind, code)))
        page.add_init_script(RECORDER)
        page.on("pageerror", lambda error: self.errors.append(f"JS: {error}"))
        page.on("response", self._response)
        page.on("dialog", self._dialog)

    def _response(self, response: Any) -> None:
        if not response.url.startswith(self.url):
            return
        path = response.url[len(self.url) :].split("?")[0]
        method = response.request.method
        self.responses.append((method, path, response.status))
        if response.status == 500:
            self.errors.append(f"HTTP 500 from {method} {path}")

    def _dialog(self, dialog: Any) -> None:
        self.dialogs.append(dialog.message)
        if self.accept_dialogs:
            dialog.accept(self.answer) if dialog.type == "prompt" else dialog.accept()
        else:
            dialog.dismiss()

    # What a case may observe -------------------------------------------------------
    def until(self, check: Callable[[], Any], what: str, timeout: float = 10) -> None:
        end = time.monotonic() + timeout
        while True:
            try:
                if check():
                    return
            except Exception:  # the page is still changing
                pass
            if time.monotonic() > end:
                recent = self.responses[self.mark :][-6:]
                toasts = self.toasts()[-3:]
                raise AssertionError(f"never saw {what}; requests={recent}; toasts={toasts}")
            self.page.wait_for_timeout(100)

    def api(self, method: str, path: str, status: int | None = 200, timeout: float = 10) -> None:
        """A request since the case began. `path` is a regex; status None means any 4xx/5xx."""

        def seen() -> bool:
            for m, p, s in self.responses[self.mark :]:
                if m == method and re.fullmatch(path, p):
                    wanted = 200 <= s < 300 if status == 200 else s == status
                    if (status is None and s >= 400) or wanted:
                        return True
            return False

        self.until(seen, f"{method} {path} -> {status or 'refused'}", timeout)

    def toasts(self) -> list[str]:
        return self.page.evaluate("window.__toasts || []")[self.toast_mark :]

    def toast(self, text: str, timeout: float = 10) -> None:
        self.until(lambda: any(text in t for t in self.toasts()), f"toast {text!r}", timeout)

    def has(self, selector: str, text: str = "", timeout: float = 10) -> None:
        self.until(
            lambda: text in (self.page.locator(selector).first.text_content(timeout=500) or ""),
            f"{text!r} in {selector}",
            timeout,
        )

    def shown(self, selector: str, timeout: float = 10) -> None:
        self.until(
            lambda: self.page.locator(selector).first.is_visible(), f"{selector} shown", timeout
        )

    def gone(self, selector: str, timeout: float = 10) -> None:
        self.until(
            lambda: not self.page.locator(selector).first.is_visible(),
            f"{selector} hidden",
            timeout,
        )

    def js(self, expression: str, arg: Any = None) -> Any:
        return self.page.evaluate(expression, arg)

    def true(self, expression: str, timeout: float = 10) -> None:
        self.until(lambda: self.page.evaluate(expression), expression, timeout)

    # Actions ------------------------------------------------------------------------
    def click(self, selector: str, **kwargs: Any) -> None:
        if selector.startswith("#tabBtn"):
            # a tab switch still on its way closes the menu of a group: open it once more
            self.reveal_tab(selector)
            try:
                return self.page.locator(selector).first.click(timeout=2000, **kwargs)
            except Exception:
                self.reveal_tab(selector)
        elif selector in MORE_MENU:
            self.reveal_more()
        self.page.locator(selector).first.click(timeout=5000, **kwargs)

    def reveal_more(self) -> None:
        """Accounts, command palette and theme sit in the ⋯ menu of the header."""
        if self.js("document.getElementById('layoutMoreMenu').classList.contains('hidden')"):
            self.page.locator("#layoutMoreBtn").click(timeout=5000)

    def reveal_tab(self, selector: str) -> None:
        """Tabs grouped in the rail sit in a menu: open the menu of the group first."""
        group = self.js(
            """(sel) => { const el = document.querySelector(sel);
            const fly = el && el.closest('[data-layout-flyout]');
            return fly && fly.classList.contains('hidden') ? fly.dataset.layoutGroup : ''; }""",
            selector,
        )
        if group:
            self.page.locator(f"#layoutGroup-{group}").click(timeout=5000)

    def fill(self, selector: str, value: str) -> None:
        self.page.locator(selector).first.fill(value, timeout=5000)

    def on(self, attribute: str) -> str:
        """The element whose handler starts with this code."""
        return f'[onclick^="{attribute}"]'

    def home(self) -> None:
        """Back to a clean IDE: reload closes every popup a failed case left open."""
        self.page.goto(self.url + "/", wait_until="domcontentloaded")
        self.true("document.getElementById('wsBadge').textContent.includes('live')", 20)
        self.true(
            "document.getElementById('currentFileLabel').textContent !== 'No file selected'", 20
        )
        self.true("Boolean(window.cmView)", 30)  # the editor's modules come from a CDN
        self.page.wait_for_timeout(500)
        self.toast_mark = 0  # a reload empties the page's toast record
        self.js("window.__toasts.push('')")

    def where(self) -> list[str]:
        """The tab and the settings section that are open, as buttons that lead back there."""
        return self.js(
            """() => { const shown = el => el && !el.classList.contains('hidden');
            const tab = ['Sync','Vscode','Mcp','Bib','Agents',
              'Orchestra','NotebookLM','Memory','Issues']
              .find(name => shown(document.getElementById('tab' + name)));
            const out = tab ? ['#tabBtn' + tab] : [];
            if (shown(document.getElementById('authModal'))) {
              const section = [...document.querySelectorAll('[id^="settings-"]')].find(shown);
              out.push('#btnOpenSettings');
              if (section) out.push('#settingsNav-' + section.id.slice(9));
            }
            return out; }"""
        )

    @contextmanager
    def case(
        self, group: str, name: str, expect: str = OK, listener: str = "", allow: str = ""
    ) -> Iterator[None]:
        self.mark, errors = len(self.responses), len(self.errors)
        self.toast_mark = len(self.js("window.__toasts || []"))
        # The recorder skips a toast equal to the last one: a marker lets a case see it again.
        self.js("(window.__toasts = window.__toasts || []).push('')")
        before = self.where()
        detail = ""
        try:
            yield
            self.page.wait_for_timeout(150)
            new = [e for e in self.errors[errors:] if not allow or allow not in e]
            detail = "; ".join(new)
        except Exception as exc:
            detail = f"{type(exc).__name__}: {str(exc)[:500]}"
            if not isinstance(exc, AssertionError):
                detail += " @ " + traceback.format_exc().strip().splitlines()[-3].strip()
        self.results.append(Result("ui", group, name, expect, not detail, detail))
        if listener:
            assert listener in LISTENERS, listener
            if not detail:
                self.listeners.add(listener)
        if detail:
            print(f"  FAIL [{group}] {name}: {detail}", flush=True)
            self.page.screenshot(path=str(self.shots / f"fail-{len(self.results)}.png"))
            self.accept_dialogs = True
            self.page.unroute_all()
            self.page.context.set_offline(False)
            self.home()
            for button in before:  # one failure must not take the next cases with it
                self.click(button)
                self.page.wait_for_timeout(300)

    def missing(self) -> list[str]:
        gaps = [
            f"line {line}: on{kind}={code[:90]}"
            for line, kind, code in handlers()
            if not any(k == kind and matches(code, c) for k, c in self.fired)
        ]
        return gaps + [f"listener: {name}" for name in LISTENERS if name not in self.listeners]
