"""UI/UX audit: click every visible control at four screen sizes and report what is wrong.

    python tests/qa/ui_audit.py results.json [--screenshots DIR] [--viewport 390x844] [--no-click]

Per viewport and per panel (and per modal a click opens) it records:
console errors, page errors, HTTP 4xx/5xx the page did not ask to be refused, interactive
elements that overlap or sit under another element (modal, toast), text that spills out of its
box, horizontal scroll of the page, and buttons whose click changes nothing.
The server runs in the sandbox (fake accounts, no network). The result file has the same shape
as the other matrix surfaces, so `run_matrix.py` runs it as the `audit` surface.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from playwright.sync_api import Page, sync_playwright
from sandbox import REPO, make
from tiny_pdf import paper
from ui_cases import CDNS, free_port, setup
from ui_kit import Result

VIEWPORTS = [(1920, 1080), (1366, 768), (1024, 768), (390, 844)]
PANELS = [
    "ide",
    "sync",
    "worktrees",
    "mcp",
    "bib",
    "agents",
    "orchestra",
    "skills",
    "reviews",
    "notebooklm",
    "issues",
    "memory",
]


def _unknown_pdf() -> str:
    """A PDF that matches no reference, as a JavaScript string: its form opens."""
    with tempfile.TemporaryDirectory() as folder:
        return json.dumps(paper(Path(folder) / "a.pdf", "Unknown Work").read_text("latin-1"))


# Opened by a function of the page: (name, expression that opens it, selector that must show).
MODALS = [
    ("settings", "document.getElementById('btnOpenSettings').click()", "#authModal"),
    ("new project", "openNewProject()", "#newProjectModal"),
    ("help", "openHelp()", "#helpModal"),
    (
        "diff",
        "openDiffModal({title:'audit',files:[{path:'main.tex',status:'M',added:2,deleted:1,"
        "patch:'diff --git a/main.tex b/main.tex\\n--- a/main.tex\\n+++ b/main.tex\\n"
        "@@ -1,2 +1,3 @@\\n keep\\n-old\\n+new\\n+newer\\n'}]})",
        "#diffModal",
    ),
    ("add PDFs", f"addRefPdfs([new File([{_unknown_pdf()}], 'audit.pdf')])", "#refImportModal"),
]
# A click on these would end the sandbox's own server or leave the page: not a bug to find.
SKIP_TEXT = ("sign out", "log out", "shutdown", "restart server")
SETTLE_MS = 250
# Answers the page asks for on purpose: (status, path). No PDF before the first compile, and
# services the sandbox cannot reach (graceful degradation), actions that need a linked account.
EXPECTED = [
    ["404", "/api/pdf"],
    ["502", "/api/links/notebooklm"],
    ["502", "/api/bib/normalize"],  # Google Scholar is not reachable from the sandbox
    ["400", "/api/notebooklm/sync-sources"],  # no notebook is linked to the sandbox paper
    # The resolver says why it cannot list (no conflict, not on the working branch); the page
    # shows that text. Which one depends on what earlier panels left behind.
    ["400", "/api/conflicts"],
    # A tool that needs arguments, run with the empty ones it is shown with: the page says so.
    ["400", "/api/mcp/call"],
]

COLLECT = r"""
(root) => {
  const scope = root ? document.querySelector(root) : document;
  const vw = innerWidth, vh = innerHeight;
  const visible = el => {
    const cs = getComputedStyle(el);
    if (cs.visibility === 'hidden' || cs.display === 'none') return null;
    if (Number(cs.opacity) === 0) return null;
    // Inside a closed <details> the boxes still exist, but nobody can see or click them.
    if (el.checkVisibility && !el.checkVisibility({contentVisibilityAuto: true})) return null;
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return null;
    let x1 = r.left, y1 = r.top, x2 = r.right, y2 = r.bottom;
    for (let p = el.parentElement; p; p = p.parentElement) {
      const ps = getComputedStyle(p);
      if (ps.display === 'none') return null;
      if (ps.overflowX !== 'visible' || ps.overflowY !== 'visible') {
        const pr = p.getBoundingClientRect();
        x1 = Math.max(x1, pr.left); y1 = Math.max(y1, pr.top);
        x2 = Math.min(x2, pr.right); y2 = Math.min(y2, pr.bottom);
      }
    }
    x1 = Math.max(x1, 0); y1 = Math.max(y1, 0); x2 = Math.min(x2, vw); y2 = Math.min(y2, vh);
    if (x2 - x1 < 2 || y2 - y1 < 2) return null;
    return {x1, y1, x2, y2, full: r};
  };
  const label = el => (el.getAttribute('aria-label') || el.title || el.innerText || el.value ||
    el.id || el.tagName).trim().replace(/\s+/g, ' ').slice(0, 50);
  const out = [];
  let n = 0;
  for (const el of scope.querySelectorAll(
      'button, a[href], [role=button], [role=tab], [role=menuitem], select, ' +
      'input:not([type=hidden]), textarea, summary')) {
    const box = visible(el);
    if (!box) continue;
    if (el.closest('.xterm, .cm-editor, #pdfBox, .pdfViewer')) continue;
    el.setAttribute('data-audit', String(n));
    const cx = (box.x1 + box.x2) / 2, cy = (box.y1 + box.y2) / 2;
    const top = document.elementFromPoint(cx, cy);
    // A sticky heading over the list that scrolls under it is how such a list works.
    let sticky = false;
    for (let t = top; t && t !== document.body; t = t.parentElement) {
      if (getComputedStyle(t).position === 'sticky') sticky = true;
    }
    const covered = !!top && !el.contains(top) && !top.contains(el) && !sticky;
    const cs = getComputedStyle(el);
    const spill = ['button', 'a', 'summary'].includes(el.tagName.toLowerCase()) &&
      cs.overflowX === 'visible' && el.scrollWidth > el.clientWidth + 2 && el.clientWidth > 0;
    const clipped = el.scrollWidth > el.clientWidth + 2 && cs.overflowX === 'hidden' &&
      cs.textOverflow !== 'ellipsis' && !['INPUT','TEXTAREA','SELECT'].includes(el.tagName);
    out.push({
      n: n++, tag: el.tagName.toLowerCase(), id: el.id, label: label(el),
      box: [box.x1, box.y1, box.x2, box.y2],
      full: [box.full.left, box.full.top, box.full.right, box.full.bottom],
      covered,
      coveredBy: covered
        ? (top.id || top.tagName.toLowerCase()) + ':' + label(top).slice(0, 30) : '',
      spill, clipped, disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true',
      nested: el.parentElement && !!el.parentElement.closest('button, a[href]'),
    });
  }
  return {items: out, hscroll: document.documentElement.scrollWidth - innerWidth};
}
"""

OVERLAYS = r"""
() => [...document.querySelectorAll('body *')].filter(el => {
  const cs = getComputedStyle(el);
  if (cs.position !== 'fixed' || cs.display === 'none' || cs.visibility === 'hidden') return false;
  const r = el.getBoundingClientRect();
  return r.width >= innerWidth * 0.5 && r.height >= innerHeight * 0.5 && Number(cs.opacity) > 0;
}).map(el => el.id || el.className.toString().slice(0, 40))
"""

PROBE = r"""
() => {
  if (!window.__audit) {
    window.__audit = {mut: 0, req: 0};
    new MutationObserver(m => { window.__audit.mut += m.length; })
      .observe(document.body,
        {subtree: true, childList: true, attributes: true, characterData: true});
    const f = window.fetch;
    window.fetch = (...a) => { window.__audit.req++; return f(...a); };
  }
  return window.__audit.mut + window.__audit.req;
}
"""


def inter(a: list[float], b: list[float]) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return w * h if w > 0 and h > 0 else 0.0


class Audit:
    def __init__(self, page: Page, url: str, shots: Path) -> None:
        self.page, self.url, self.shots = page, url, shots
        self.found: dict[str, list[str]] = {}
        self.where = ""
        self.size = ""
        self.clicked = 0
        self.done = set()
        page.on("console", self._console)
        page.on("pageerror", lambda e: self.add("page error", str(e)[:200]))
        page.on("response", self._response)
        page.on("dialog", lambda d: d.dismiss() if d.type == "prompt" else d.accept())

    def add(self, kind: str, text: str) -> None:
        if kind == "http error" and text.split(" ", 2)[::2] in EXPECTED:
            return
        entry = f"[{self.size} {self.where}] {text}"
        self.found.setdefault(kind, [])
        if entry not in self.found[kind]:
            self.found[kind].append(entry)

    def _console(self, msg: Any) -> None:
        if msg.type != "error":
            return
        text = msg.text
        # A refused request is logged by the browser too; the HTTP check reports it with its URL.
        if text.startswith("Failed to load resource") or "ERR_" in text:
            return
        self.add("console error", text[:200])

    def _response(self, response: Any) -> None:
        if response.url.startswith(self.url) and response.status >= 400:
            path = response.url[len(self.url) :].split("?")[0]
            self.add("http error", f"{response.status} {response.request.method} {path}")

    def home(self) -> None:
        p = self.page
        p.goto(self.url + "/", wait_until="domcontentloaded")
        p.wait_for_function(
            "document.getElementById('wsBadge').textContent.includes('live')", timeout=20000
        )
        p.wait_for_function("Boolean(window.cmView)", timeout=30000)
        p.evaluate(PROBE)
        p.wait_for_timeout(400)

    def open_panel(self, name: str) -> None:
        self.page.evaluate("(t) => switchTab(t)", name)
        self.page.wait_for_timeout(SETTLE_MS)

    def static(self, root: str | None, what: str) -> list[dict[str, Any]]:
        """Overlap, covered, spill: no click needed. Returns the items for the click pass."""
        self.where = what
        data = self.page.evaluate(COLLECT, root)
        items = data["items"]
        if data["hscroll"] > 1 and root is None:
            self.add("page overflow", f"the page scrolls sideways by {data['hscroll']}px")
        for it in items:
            if it["covered"] and not it["disabled"]:
                self.add("covered", f"{it['tag']} '{it['label']}' is under {it['coveredBy']}")
            if it["spill"] or it["clipped"]:
                self.add("text overflow", f"{it['tag']} '{it['label']}' text does not fit its box")
            if it["nested"]:
                self.add("nested control", f"'{it['label']}' is a button/link inside a button/link")
        for i, a in enumerate(items):
            for b in items[i + 1 :]:
                area = inter(a["box"], b["box"])
                if area < 30:
                    continue
                af, bf = a["box"], b["box"]
                contains = (
                    af[0] <= bf[0] + 1
                    and af[1] <= bf[1] + 1
                    and af[2] >= bf[2] - 1
                    and af[3] >= bf[3] - 1
                ) or (
                    bf[0] <= af[0] + 1
                    and bf[1] <= af[1] + 1
                    and bf[2] >= af[2] - 1
                    and bf[3] >= af[3] - 1
                )
                if contains or a["covered"] or b["covered"]:
                    continue
                self.add(
                    "overlap",
                    f"'{a['label']}' and '{b['label']}' overlap by {area:.0f}px²",
                )
        return items

    def close_overlays(self) -> None:
        p = self.page
        for _ in range(3):
            if not p.evaluate(OVERLAYS):
                return
            p.keyboard.press("Escape")
            p.wait_for_timeout(120)

    def reopen(self) -> None:
        self.home()
        if self.panel != "ide":
            self.open_panel(self.panel)

    def still_covered(self, loc: Any) -> bool:
        """Whether a control another element took the click from is still under it.

        A click before may change the page a moment later (Open in IDE switches the tab once
        main is active): the control is then hidden or free, which is not a layout bug.
        """
        self.page.wait_for_timeout(SETTLE_MS)
        try:
            loc.click(timeout=700, no_wait_after=True, trial=True)
        except Exception as exc:
            return "intercepts pointer events" in str(exc)
        return False

    def click_all(self, items: list[dict[str, Any]], what: str, scoped: bool = False) -> None:
        """Click each control once. A modal it opens is checked in place, then closed.

        Controls seen at an earlier panel (the header, the rail) are not clicked again.
        """
        p = self.page
        for it in items:
            key = (self.size, it["id"] or it["label"], it["tag"])
            if it["disabled"] or any(t in it["label"].lower() for t in SKIP_TEXT):
                continue
            if it["tag"] in ("input", "textarea", "select") or key in self.done:
                continue
            self.done.add(key)
            self.where = f"{what} > '{it['label']}'"
            loc = p.locator(f'[data-audit="{it["n"]}"]').first
            before = p.evaluate(PROBE)
            overlays = set(p.evaluate(OVERLAYS))
            try:
                loc.click(timeout=700, no_wait_after=True)
            except Exception as exc:
                if "intercepts pointer events" in str(exc) and self.still_covered(loc):
                    line = next(x for x in str(exc).splitlines() if "intercepts pointer" in x)
                    tag = re.search(r"<\w+[^>]*>", line)
                    self.add(
                        "covered",
                        f"'{it['label']}' cannot be clicked: covered by "
                        f"{tag.group(0)[:90] if tag else line[:90]}",
                    )
                continue  # gone, moved or animating: not a finding
            self.clicked += 1
            p.wait_for_timeout(100)
            after = p.evaluate(PROBE)
            new = [o for o in p.evaluate(OVERLAYS) if o not in overlays]
            toast = p.evaluate("!document.getElementById('toast').classList.contains('hidden')")
            if after == before and not new and not toast and it["tag"] != "a":
                self.add(
                    "does nothing", f"'{it['label']}' ({it['id'] or it['tag']}) changed nothing"
                )
            if new and new[0] and not scoped:
                p.wait_for_timeout(SETTLE_MS)
                self.static(f"#{new[0]}", f"{what} > '{it['label']}' opened #{new[0]}")
            self.close_overlays()
            if p.evaluate("location.pathname") != "/" or p.evaluate(OVERLAYS):
                self.reopen()
                self.where = what
                fresh = p.evaluate(COLLECT, None)["items"]
                return self.click_all(
                    [
                        i
                        for i in fresh
                        if (self.size, i["id"] or i["label"], i["tag"]) not in self.done
                    ],
                    what,
                    scoped,
                )

    panel = "ide"
    done: set[tuple[str, str, str]]


def run(url: str, shots: Path, viewports: list[tuple[int, int]], click: bool) -> list[Result]:
    results: list[Result] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=shutil.which("google-chrome") or shutil.which("chromium"),
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        for width, height in viewports:
            context = browser.new_context(viewport={"width": width, "height": height})
            context.route(
                "**/*",
                lambda route: (
                    route.continue_()
                    if route.request.url.startswith((url, *CDNS))
                    else route.abort()
                ),
            )
            page = context.new_page()
            audit = Audit(page, url, shots)
            audit.size = f"{width}x{height}"
            audit.home()
            context.on("page", lambda popup, pg=page: popup.close() if popup != pg else None)
            for name in PANELS:
                audit.panel = name
                audit.home()
                audit.open_panel(name)
                items = audit.static(None, f"panel {name}")
                page.screenshot(path=str(shots / f"audit-panel-{name}-{width}x{height}.png"))
                if click:
                    audit.click_all(items, f"panel {name}")
            for name, opener, selector in MODALS:
                audit.home()
                audit.where = f"modal {name}"
                page.evaluate(opener)
                page.wait_for_timeout(SETTLE_MS)
                if not page.locator(selector).first.is_visible():
                    audit.add("does nothing", f"the {name} modal did not open")
                    continue
                items = audit.static(selector, f"modal {name}")
                page.screenshot(
                    path=str(shots / f"audit-{name.replace(' ', '-')}-{width}x{height}.png")
                )
                if click:
                    audit.panel = "ide"
                    audit.click_all(items, f"modal {name}", scoped=True)
            context.close()
            for kind, entries in audit.found.items():
                for entry in entries:
                    results.append(Result("audit", kind, entry, "ok", False, entry))
            results.append(
                Result("audit", "run", f"{audit.size}: {audit.clicked} clicks", "ok", True, "")
            )
        browser.close()
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--screenshots", type=Path)
    parser.add_argument("--viewport", action="append", help="WIDTHxHEIGHT, repeatable")
    parser.add_argument("--no-click", action="store_true", help="only the static checks")
    args = parser.parse_args()
    shots = args.screenshots or args.out.parent / "audit-screenshots"
    shots.mkdir(parents=True, exist_ok=True)
    viewports = (
        [tuple(int(v) for v in s.split("x")) for s in args.viewport] if args.viewport else VIEWPORTS
    )
    with tempfile.TemporaryDirectory(prefix="lgit-audit-") as tmp:
        base = Path(tmp)
        env = make(base)
        setup(base, env)
        port = free_port()
        url = f"http://127.0.0.1:{port}"
        log = (base / "web.log").open("w")
        server = subprocess.Popen(
            [sys.executable, str(REPO / "tests/qa/qa_server.py"), str(port), str(base / "hits")],
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            cwd=base,
        )
        try:
            for _ in range(150):
                with socket.socket() as sock:
                    if sock.connect_ex(("127.0.0.1", port)) == 0:
                        break
                time.sleep(0.1)
            results = run(url, shots, viewports, not args.no_click)  # type: ignore[arg-type]
        finally:
            server.terminate()
            server.wait(timeout=20)
            subprocess.run(["tmux", "-L", "leafgit", "kill-server"], env=env, capture_output=True)
            log.close()
    failed = [r for r in results if not r.passed]
    args.out.write_text(
        json.dumps(
            {
                "inventory": [f"{w}x{h}" for w, h in viewports],
                "missing": [],
                "results": [asdict(r) for r in results],
            }
        ),
        encoding="utf-8",
    )
    print(f"UI audit: {len(results)} results, {len(failed)} findings")
    for r in failed:
        print(f"  FINDING [{r.item}] {r.detail[:300]}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
