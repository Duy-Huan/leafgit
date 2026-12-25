"""Minor errors: the feature works, a detail is wrong (qa/MINOR.md).

    python tests/qa/minor_cases.py results.json [--screenshots DIR] [--only M1,M2,M3,M4]

The other surfaces check that every command, route and handler is reached and that nothing
overlaps or errors. This one checks the details found by hand so far, as whole classes:

- M1, the chat box: which menu `/`, `@` and `?` open in each place and for each agent, and
  what the box holds after a pick (MN01: `/` after text listed LeafGit's skills).
- M2, late answers: every panel, modal and menu is opened while its requests answer 800 ms
  late and every control in it is changed meanwhile; an answer that undoes the change is a
  finding (NC06, NC07).
- M3, raw text: no traceback, Git "fatal:", `[object Object]`, `undefined`, `NaN`, raw JSON
  error or escaped HTML reaches the author, on any panel, toast or CLI output (NC09).
- M4, degraded states: read-only commands and routes on a missing folder, a folder that is
  no Git repository, a repository without commits, a detached HEAD, a broken sync state and
  a broken projects.yaml answer with a sentence, never a 5xx or a traceback (NC05, NC09).

The server runs in the sandbox (fake accounts, no network), like the other surfaces; with
`LEAFGIT_LIB=/usr/lib/leafgit` it runs the installed package (M5a in qa/MINOR.md).
"""

from __future__ import annotations

import argparse
import json
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

import httpx
from playwright.sync_api import Page, sync_playwright
from raw_text import answer_text, raw_findings
from sandbox import AGENT_SKILLS, REPO, git, make, make_paper
from tiny_pdf import paper as pdf_paper
from ui_audit import MODALS, PANELS
from ui_cases import CDNS, free_port, setup
from ui_kit import Result

CLASSES = {
    "M1": "chat box: menu per trigger, place and agent",
    "M2": "late answers never undo the author's change",
    "M3": "no raw error text reaches the author",
    "M4": "read-only commands and routes on degraded states",
}

# ── M3: raw text (patterns in raw_text.py) ──────────────────────────────────────────────
# Text the author typed or the paper holds is theirs, not the product's.
TEXT = r"""
() => {
  const skip = '.cm-editor, .xterm, #pdfBox, .pdfViewer, textarea, input, script, style, ' +
    '#agentChatTimeline .chat-md, pre, code';
  const out = [];
  const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = walk.nextNode(); n; n = walk.nextNode()) {
    const el = n.parentElement;
    if (!el || el.closest(skip)) continue;
    if (!el.checkVisibility || !el.checkVisibility()) continue;
    const t = n.textContent.trim();
    if (t) out.push(t);
  }
  for (const t of (window.__minorToasts || [])) out.push(t);
  return out.join('\n');
}
"""
TOASTS = r"""
() => {
  if (window.__minorToastsOn) return;
  window.__minorToastsOn = true;
  window.__minorToasts = [];
  new MutationObserver(() => {
    const toast = document.getElementById('toast');
    if (toast && !toast.classList.contains('hidden'))
      window.__minorToasts.push(toast.textContent);
  }).observe(document.body,
    {subtree: true, childList: true, attributes: true, characterData: true});
}
"""
# ── M1: the chat box ──────────────────────────────────────────────────────────────────────
PROVIDERS = ("claude", "codex", "agy", "ollama")
PLACES = {
    "start": ("", ""),
    "after a space": ("polish this ", ""),
    "inside a word": ("hadhsh", ""),
    "on a new line": ("line one\n", ""),
    "caret in the middle": ("polish ", " and more"),
}
TRIGGERS = ("/", "@", "?", "!")
AGENT_FOLDERS = {
    "claude": (".claude/skills",),
    "codex": (".codex/skills", ".agents/skills"),
    "agy": (".gemini/config/skills", ".agents/skills"),
    "ollama": (),
}


def agent_skills(provider: str) -> set[str]:
    return {name for folder, name, _ in AGENT_SKILLS if folder in AGENT_FOLDERS[provider]}


def expect_menu(trigger: str, place: str, provider: str) -> dict[str, Any]:
    """The oracle: which menu opens, with what. Written from the user's rule (MN01)."""
    start = place == "start"
    if trigger == "/":
        skills = agent_skills(provider)
        # `/` at the start also offers the CLI's commands; LeafGit's `/leafgit-ask` always.
        return {"menu": "slash" if skills or start else None, "commands": start, "skills": skills}
    if trigger == "@":
        return {"menu": "skill", "commands": False, "skills": set()}
    # `?` a review item, `!` a ticket: after a space or at the start only. With nothing to list the
    # menu says why (MN14).
    return {
        "menu": "ref" if place != "inside a word" else None,
        "commands": False,
        "skills": set(),
    }


STATE = r"""
() => {
  const shown = id => { const m = document.getElementById(id);
    return !!m && !m.classList.contains('hidden'); };
  const q = sel => [...document.querySelectorAll(sel)];
  return {
    slash: shown('slashCommandMenu'), skill: shown('skillMenu'), ref: shown('refMenu'),
    commands: shown('slashCommandMenu')
      ? q('#slashCommandMenu [data-slash-cmd]').map(b => b.dataset.slashCmd) : [],
    agent: shown('slashCommandMenu')
      ? q('#slashCommandMenu [data-agent-skill]').map(b => b.dataset.agentSkill) : [],
    leafgit: q('#slashCommandMenu [data-skill-pick], #skillMenu [data-skill-pick]')
      .filter(b => b.closest('#slashCommandMenu')).map(b => b.dataset.skillPick),
    refText: shown('refMenu') ? document.getElementById('refMenu').innerText : '',
    skillItems: q('#skillMenu [data-skill-pick]').length,
    value: document.getElementById('chatComposerInput').value,
  };
}
"""


class Minor:
    def __init__(self, page: Page, url: str, shots: Path) -> None:
        self.page, self.url, self.shots = page, url, shots
        self.results: list[Result] = []
        self.ran: dict[str, int] = dict.fromkeys(CLASSES, 0)
        self.errors: list[str] = []
        page.on("pageerror", lambda exc: self.errors.append(str(exc)))
        page.on("dialog", self._answer)

    def _answer(self, dialog: Any) -> None:
        """Leave a page whose fields this script changed; say no to every other question."""
        dialog.accept() if dialog.type == "beforeunload" else dialog.dismiss()

    def add(self, cls: str, item: str, case: str, good: bool, detail: str = "") -> None:
        self.ran[cls] += 1
        self.results.append(Result("minor", f"{cls} {item}", case, "ok", good, detail[:600]))

    def home(self) -> None:
        p = self.page
        p.goto(self.url + "/", wait_until="domcontentloaded")
        p.wait_for_function(
            "document.getElementById('wsBadge').textContent.includes('live')", timeout=20000
        )
        p.wait_for_function("Boolean(window.cmView)", timeout=30000)
        p.evaluate(TOASTS)
        p.wait_for_timeout(300)

    def scan(self, where: str) -> None:
        """M3 on what the author sees now."""
        found = raw_findings(self.page.evaluate(TEXT))
        self.add("M3", "page text", where, not found, "; ".join(found))

    # ── M1 ──
    def composer(self) -> None:
        p = self.page
        self.home()
        p.evaluate("switchTab('agents')")
        p.wait_for_timeout(300)
        if p.locator("#btnNewAgentChat").count():
            p.evaluate("document.getElementById('btnNewAgentChat').click()")
        box = p.locator("#chatComposerInput")
        box.wait_for(state="visible", timeout=10000)
        for provider in PROVIDERS:
            p.evaluate(f"syncModelPickerDisplay('{provider}', '')")
            for trigger in TRIGGERS:
                for place, (before, after) in PLACES.items():
                    self.one_menu(provider, trigger, place, before, after)
            self.scan(f"chat box, {provider}")
        p.evaluate("syncModelPickerDisplay('claude', '')")
        for place, (before, after) in PLACES.items():
            self.one_pick("claude", place, before, after)
        p.evaluate("syncModelPickerDisplay('claude', '')")

    def _type(self, before: str, trigger: str, after: str) -> None:
        caret = len(before) + len(trigger)
        self.page.evaluate(
            """([value, caret]) => { const c = document.getElementById('chatComposerInput');
            c.focus(); c.value = value; c.setSelectionRange(caret, caret);
            c.dispatchEvent(new Event('input', {bubbles: true})); }""",
            [before + trigger + after, caret],
        )

    def _settle(self, ready: Callable[[dict[str, Any]], bool]) -> dict[str, Any]:
        state: dict[str, Any] = {}
        for _ in range(20):
            self.page.wait_for_timeout(100)
            state = self.page.evaluate(STATE)
            if ready(state):
                break
        return state

    def one_menu(self, provider: str, trigger: str, place: str, before: str, after: str) -> None:
        want = expect_menu(trigger, place, provider)
        self._type(before, trigger, after)

        def ready(s: dict[str, Any]) -> bool:
            if want["menu"] == "slash":
                return s["slash"] and (not want["skills"] or bool(s["agent"]))
            return want["menu"] is None or s[str(want["menu"])]

        s = self._settle(ready)
        problems = []
        if trigger == "/":
            if want["menu"] == "slash" and not s["slash"]:
                problems.append("the / menu did not open")
            if want["menu"] is None and s["slash"]:
                problems.append(f"a / menu opened with {s['commands'] + s['agent']}")
            if set(s["agent"]) != (want["skills"] if s["slash"] else set()):
                problems.append(f"agent skills {sorted(s['agent'])}, want {sorted(want['skills'])}")
            if bool(s["commands"]) != (want["commands"] and s["slash"]):
                problems.append(f"commands {s['commands']} (only at the very start)")
            if s["leafgit"] or s["skill"]:
                problems.append("LeafGit's skills showed for / (they are under @)")
            if provider == "ollama" and any(c != "/leafgit-ask" for c in s["commands"]):
                problems.append(f"Ollama has no CLI commands, got {s['commands']}")
        elif trigger == "@":
            if not s["skill"] or not s["skillItems"]:
                problems.append("the @ menu did not list LeafGit's skills")
            if s["slash"]:
                problems.append("the / menu opened for @")
        else:
            if s["slash"] or s["skill"]:
                problems.append(f"a skill menu opened for {trigger}")
            if want["menu"] is None and s["ref"]:
                problems.append(f"the {trigger} menu opened inside a word")
            if want["menu"] and not s["refText"].strip():
                problems.append(f"a bare {trigger} shows neither items nor why there are none")
        self.page.keyboard.press("Escape")
        self._type("", "", "")
        self.add(
            "M1",
            f"{trigger} {place}",
            f"{provider}: {trigger} {place}",
            not problems,
            "; ".join(problems),
        )

    def one_pick(self, provider: str, place: str, before: str, after: str) -> None:
        """Enter on the first item: `/name ` (or the command) goes where the `/` was."""
        self._type(before, "/", after)
        s = self._settle(lambda st: bool(st["slash"] and (st["agent"] or st["commands"])))
        if not s["slash"]:
            self.add(
                "M1",
                f"/ pick {place}",
                f"{provider}: pick after / {place}",
                False,
                "no menu to pick from",
            )
            return
        first = (s["commands"] or [None])[0] if place == "start" else None
        self.page.locator("#chatComposerInput").press("Enter")
        value = self.page.evaluate("document.getElementById('chatComposerInput').value")
        rest = after.lstrip(" \t")
        if first:
            want = f"{first} {rest}"
        else:
            name = sorted(agent_skills(provider))[0]
            lead = before if not before or before[-1].isspace() else before + " "
            want = f"{lead}/{name} {rest}"
        self.add(
            "M1",
            f"/ pick {place}",
            f"{provider}: Enter after / {place}",
            value == want,
            f"box holds {value!r}, want {want!r}",
        )
        self.page.keyboard.press("Escape")
        self._type("", "", "")

    # ── M2 ──
    def late_answers(self) -> None:
        openers: list[tuple[str, str, str]] = [
            (f"panel {name}", f"switchTab('{name}')", f"#{PANEL_IDS.get(name, 'tabIde')}")
            for name in PANELS
        ]
        openers += [(f"modal {name}", opener, sel) for name, opener, sel in MODALS]
        for section in SETTINGS_SECTIONS:
            openers.append(
                (
                    f"settings {section}",
                    "document.getElementById('btnOpenSettings').click();"
                    f"document.getElementById('settingsNav-{section}').click()",
                    "#authModal",
                )
            )
        openers.append(
            (
                "compile menu",
                "document.getElementById('btnCompileMenu').click()",
                "#compileDropdownMenu",
            )
        )
        for where, opener, scope in openers:
            self.late_one(where, opener, scope)
        self.page_box()

    def page_box(self) -> None:
        """The PDF page box shows the page in view, except while the author types in it."""
        p = self.page
        self.home()
        p.evaluate(HOLD_GETS)
        p.evaluate("switchTab('ide')")
        p.wait_for_timeout(1500)
        box = p.locator("#pdfPageInput")
        box.click()
        p.evaluate("refreshPdf()")
        box.press("ControlOrMeta+a")
        p.keyboard.type("7")
        p.wait_for_timeout(2600)
        shown = box.input_value()
        p.evaluate("window.__minorHold = false")
        self.add(
            "M2",
            "PDF page box",
            "PDF page box: typed while the PDF loads again",
            shown == "7",
            f'typed "7", now "{shown}"',
        )

    def _change_and_reread(self, opener: str, scope: str, hold: bool) -> tuple[int, set[str]]:
        p = self.page
        self.home()
        p.evaluate(HOLD_GETS)
        p.evaluate(f"window.__minorHold = {str(hold).lower()}")
        p.evaluate(opener)
        p.wait_for_timeout(120)
        changed = p.evaluate(CHANGE_ALL, scope)
        p.wait_for_timeout(2600)  # every held answer lands
        reverted = set(p.evaluate(REREAD, changed))
        p.evaluate("window.__minorHold = false")
        return len(changed), reverted

    def late_one(self, where: str, opener: str, scope: str) -> None:
        """Differential: what reverts with late answers and not with prompt ones is the bug.

        Changing every control at once can make one control reset another; that happens in
        the prompt run too and is left out, so only the late answer is blamed.
        """
        _n, prompt = self._change_and_reread(opener, scope, hold=False)
        self.scan(where)
        count, late = self._change_and_reread(opener, scope, hold=True)
        ids = {r.split(":")[0] for r in prompt}
        blamed = [r for r in sorted(late) if r.split(":")[0] not in ids | LATE_EXPECTED]
        self.add(
            "M2",
            where,
            f"{where}: {count} control(s) changed while it loaded",
            not blamed,
            "a late answer undid the author's change: " + "; ".join(blamed),
        )

    # ── M4, the API part (the CLI part needs no browser) ──
    def degraded_routes(self, env: dict[str, str], paths: dict[str, Path]) -> None:
        http = httpx.Client(base_url=self.url, timeout=30)
        for state, prepare in degraded_states(paths):
            try:
                name = prepare(env)
            except Refused:
                continue  # the CLI part checks the refusal itself
            for route in DEGRADED_ROUTES:
                try:
                    res = http.get(route)
                    text = res.text
                    found = raw_findings(answer_text(text))
                    good = res.status_code < 500 and not found
                    detail = f"{res.status_code} {'; '.join(found)} | {text[:300]}"
                except httpx.HTTPError as exc:
                    good, detail = False, repr(exc)
                self.add("M4", f"GET {route}", f"{state}: GET {route}", good, detail)
            restore(env, name)
        registry = Path(env["LEAFGIT_CONFIG_DIR"]) / "projects.yaml"
        saved = registry.read_text(encoding="utf-8")
        registry.write_text("projects: [unclosed\n", encoding="utf-8")
        try:
            for route in DEGRADED_ROUTES:
                res = http.get(route)
                found = raw_findings(answer_text(res.text))
                self.add(
                    "M4",
                    f"GET {route}",
                    f"broken projects.yaml: GET {route}",
                    res.status_code < 500 and not found,
                    f"{res.status_code} {'; '.join(found)} | {res.text[:300]}",
                )
        finally:
            registry.write_text(saved, encoding="utf-8")
        http.close()


PANEL_IDS = {
    "ide": "tabIde",
    "sync": "tabSync",
    "worktrees": "tabWorktrees",
    "mcp": "tabMcp",
    "bib": "tabBib",
    "agents": "tabAgents",
    "orchestra": "tabOrchestra",
    "skills": "tabSkills",
    "reviews": "tabReviews",
    "notebooklm": "tabNotebookLM",
    "issues": "tabIssues",
    "memory": "tabMemory",
}
SETTINGS_SECTIONS = (
    "paper",
    "projects",
    "accounts",
    "agents",
    "sync",
    "templates",
    "remote",
    "updates",
    "appearance",
    "info",
)
# Ids whose reset after loading is what the author wants. The page box follows the page in view
# (CHANGE_ALL sets it without focus, which no author can do); `page_box` checks typing in it.
LATE_EXPECTED = {"pdfPageInput"}

# Every GET answers 800 ms late while __minorHold is on; nothing else changes.
HOLD_GETS = r"""
() => {
  window.__minorHold = true;
  if (window.__minorHeld) return;
  window.__minorHeld = true;
  const real = window.fetch;
  window.fetch = (url, opts) => {
    const method = ((opts && opts.method) || 'GET').toUpperCase();
    if (!window.__minorHold || method !== 'GET') return real(url, opts);
    return real(url, opts).then(r => new Promise(done => setTimeout(() => done(r), 800)));
  };
}
"""
# Change every visible control that has an id, the way the author would; return what was set.
CHANGE_ALL = r"""
(scope) => {
  const root = document.querySelector(scope) || document.body;
  const out = [];
  const skip = '.cm-editor, .xterm, #chatComposerInput, [data-minor-skip]';
  for (const el of root.querySelectorAll('select[id], input[id], textarea[id]')) {
    if (el.closest(skip) || el.disabled || el.readOnly) continue;
    if (!el.checkVisibility || !el.checkVisibility()) continue;
    const type = (el.type || '').toLowerCase();
    const kinds = ['hidden', 'file', 'password', 'submit', 'button', 'range', 'color'];
    if (kinds.includes(type)) continue;
    if (el.tagName === 'SELECT') {
      const other = [...el.options].find(o => o.value !== el.value && !o.disabled);
      if (!other) continue;
      el.value = other.value;
      el.dispatchEvent(new Event('change', {bubbles: true}));
      out.push({id: el.id, kind: 'value', want: other.value});
    } else if (type === 'checkbox' || type === 'radio') {
      if (type === 'radio' && el.checked) continue;
      el.click();
      out.push({id: el.id, kind: 'checked', want: el.checked});
    } else {
      const want = type === 'number' ? '7' : 'qa-minor';
      el.value = want;
      el.dispatchEvent(new Event('input', {bubbles: true}));
      out.push({id: el.id, kind: 'value', want});
    }
  }
  return out;
}
"""
REREAD = r"""
(changed) => changed.filter(c => {
  const el = document.getElementById(c.id);
  if (!el || !el.checkVisibility || !el.checkVisibility()) return false;
  return el[c.kind] !== c.want;
}).map(c => `${c.id}: set ${JSON.stringify(c.want)}, now ` +
  JSON.stringify(document.getElementById(c.id)[c.kind]))
"""

# ── M4: degraded states ───────────────────────────────────────────────────────────────────
READ_COMMANDS = (
    ["status"],
    ["project", "list"],
    ["info"],
    ["skills", "list"],
    ["bib", "list"],
    ["ref", "list"],
    ["ref", "check"],
    ["materials", "list"],
    ["issue", "list"],
    ["worktrees"],
    ["repo", "check"],
)
DEGRADED_ROUTES = (
    "/api/projects",
    "/api/git/status",
    "/api/skills",
    "/api/agent/skills?agent=claude",
    "/api/files",
    "/api/worktrees",
    "/api/refs",
    "/api/refs/claims",
)


def _lgit(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "leafgit.cli", *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        stdin=subprocess.DEVNULL,
    )


class Refused(Exception):
    """LeafGit would not register the folder: that refusal is the case to check."""


def restore(env: dict[str, str], name: str) -> None:
    _lgit(env, "project", "use", "matrix")
    if name:
        _lgit(env, "project", "remove", name)


def degraded_states(
    paths: dict[str, Path],
) -> list[tuple[str, Callable[[dict[str, str]], str]]]:
    base = Path(tempfile.mkdtemp(prefix="degraded-", dir=paths["base"]))

    def use(env: dict[str, str], name: str, folder: Path) -> str:
        added = _lgit(env, "project", "add", name, str(folder))
        if added.returncode != 0:
            raise Refused(added.stdout + added.stderr)
        _lgit(env, "project", "use", name)
        return name

    def missing(env: dict[str, str]) -> str:
        folder = make_paper(base / "gone")
        name = use(env, "deg-gone", folder)
        shutil.rmtree(folder)
        return name

    def not_git(env: dict[str, str]) -> str:
        folder = make_paper(base / "nogit")
        shutil.rmtree(folder / ".git")
        return use(env, "deg-nogit", folder)

    def no_commits(env: dict[str, str]) -> str:
        folder = make_paper(base / "empty")
        shutil.rmtree(folder / ".git")
        git(folder, "init", "-q", "-b", "main")
        return use(env, "deg-empty", folder)

    def detached(env: dict[str, str]) -> str:
        folder = make_paper(base / "detached")
        (folder / "main.tex").write_text("changed\n", encoding="utf-8")
        git(folder, "commit", "-qam", "two")
        git(folder, "checkout", "-q", "HEAD~1")
        return use(env, "deg-detached", folder)

    def bad_sync_state(env: dict[str, str]) -> str:
        folder = make_paper(base / "badsync")
        (folder / ".leafgit").mkdir()
        (folder / ".leafgit" / "sync_state.json").write_text("{not json", encoding="utf-8")
        return use(env, "deg-badsync", folder)

    def bad_ref_index(env: dict[str, str]) -> str:
        folder = make_paper(base / "badrefs")
        pdf_paper(folder / ".ref" / "pdfs" / "vaswani2017.pdf", "Attention Is All You Need")
        (folder / ".ref" / "index.json").write_text("{not json", encoding="utf-8")
        return use(env, "deg-badrefs", folder)

    states = [
        ("active folder missing", missing),
        ("folder is no Git repository", not_git),
        ("repository without commits", no_commits),
        ("detached HEAD", detached),
        ("broken sync_state.json", bad_sync_state),
        ("broken .ref/index.json", bad_ref_index),
    ]
    return states


def degraded_cli(env: dict[str, str], paths: dict[str, Path], add: Callable[..., None]) -> None:
    for state, prepare in degraded_states(paths):
        try:
            name = prepare(env)
        except Refused as refused:
            found = raw_findings(str(refused))
            add(
                "M4",
                "lgit project add",
                f"{state}: registering it is refused in words",
                bool(str(refused).strip()) and not found,
                "; ".join(found) + f" | {refused}",
            )
            continue
        for args in READ_COMMANDS:
            one_command(env, state, args, add)
        restore(env, name)
    # A broken registry: every command says so, nothing crashes.
    registry = Path(env["LEAFGIT_CONFIG_DIR"]) / "projects.yaml"
    saved = registry.read_text(encoding="utf-8")
    registry.write_text("projects: [unclosed\n", encoding="utf-8")
    try:
        for args in READ_COMMANDS:
            one_command(env, "broken projects.yaml", args, add)
    finally:
        registry.write_text(saved, encoding="utf-8")
    kept_words(env, paths, add)


# Words in square brackets look like a colour to the library that prints them (MN10).
ODD_NAME = "[t]alk"
NAMING = (
    ("bib", "read"),
    ("guide",),
    ("latex", "lint"),
    ("orchestra", "prompt"),
    ("project", "use"),
    ("ref", "ask"),
    ("ref", "check"),
    ("remote", "open"),
    ("skills", "show"),
)


def kept_words(env: dict[str, str], paths: dict[str, Path], add: Callable[..., None]) -> None:
    """What the author named, or wrote in the paper, is printed with its brackets."""
    folder = make_paper(Path(tempfile.mkdtemp(prefix="odd-", dir=paths["base"])) / "p")
    (folder / "refs.bib").write_text("@article{one,\n  title={[t]alk of the day}\n}\n", "utf-8")
    git(folder, "commit", "-qam", ODD_NAME)
    (folder / "skills").mkdir(exist_ok=True)
    (folder / "skills" / "odd.md").write_text(f"# Odd\n\\begin{{figure}}{ODD_NAME}\n", "utf-8")
    _lgit(env, "project", "add", "deg-odd", str(folder))
    _lgit(env, "project", "use", "deg-odd")
    given = [((*command, ODD_NAME), "a name") for command in NAMING]
    held = [(("bib", "list"), "a title"), (("skills", "show", "odd"), "LaTeX")]
    for args, what in [*given, *held]:
        done = _lgit(env, *args)
        out = done.stdout + done.stderr
        shown = f"lgit {' '.join(args)}"
        kept = ODD_NAME in out and "alk" not in out.replace(ODD_NAME, "").replace("%5Bt%5Dalk", "")
        add("M3", shown, f"{what} in brackets is printed whole: {shown}", kept, out.strip()[-300:])
    restore(env, "deg-odd")


def one_command(env: dict[str, str], state: str, args: list[str], add: Callable[..., None]) -> None:
    done = _lgit(env, *args)
    out = done.stdout + done.stderr
    found = raw_findings(out)
    problems = list(found)
    if done.returncode not in (0, 1):
        problems.append(f"exit {done.returncode}")
    if done.returncode != 0 and not out.strip():
        problems.append("failed without a word")
    add(
        "M4",
        f"lgit {' '.join(args)}",
        f"{state}: lgit {' '.join(args)}",
        not problems,
        "; ".join(problems) + f" | {out.strip()[-300:]}",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--screenshots", type=Path)
    parser.add_argument("--only", default="M1,M2,M3,M4")
    args = parser.parse_args()
    only = set(args.only.split(","))
    shots = args.screenshots or args.out.parent / "minor-screenshots"
    shots.mkdir(parents=True, exist_ok=True)
    results: list[Result] = []
    ran: dict[str, int] = dict.fromkeys(CLASSES, 0)

    with tempfile.TemporaryDirectory(prefix="lgit-matrix-minor-") as tmp:
        base = Path(tmp)
        env = make(base)
        paths = setup(base, env)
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
            with sync_playwright() as p:
                browser = p.chromium.launch(
                    executable_path=shutil.which("google-chrome") or shutil.which("chromium"),
                    headless=True,
                    args=["--no-sandbox", "--disable-dev-shm-usage"],
                )
                context = browser.new_context(viewport={"width": 1366, "height": 768})
                context.route(
                    "**/*",
                    lambda route: (
                        route.continue_()
                        if route.request.url.startswith((url, *CDNS))
                        else route.abort()
                    ),
                )
                page = context.new_page()
                context.on("page", lambda popup: popup.close() if popup != page else None)
                minor = Minor(page, url, shots)
                steps: list[tuple[str, Callable[[], None]]] = []
                if "M1" in only:
                    steps.append(("M1", minor.composer))
                if "M2" in only or "M3" in only:
                    steps.append(("M2", minor.late_answers))
                if "M4" in only:
                    steps.append(("M4", lambda: minor.degraded_routes(env, paths)))
                for cls, step in steps:
                    try:
                        step()
                    except Exception as exc:  # one broken step must not hide the others
                        page.screenshot(path=str(shots / f"minor-{cls}-crash.png"))
                        minor.add(cls, "run", f"{cls} ran to the end", False, repr(exc))
                for error in minor.errors:
                    minor.add("M3", "page error", "no page error", False, error)
                browser.close()
            if "M4" in only:
                try:
                    degraded_cli(env, paths, minor.add)
                except Exception as exc:  # report it, keep what the browser found
                    minor.add("M4", "run", "M4 (CLI) ran to the end", False, repr(exc))
            results, ran = minor.results, minor.ran
        finally:
            server.terminate()
            server.wait(timeout=20)
            subprocess.run(["tmux", "-L", "leafgit", "kill-server"], env=env, capture_output=True)
            log.close()

    wanted = [c for c in CLASSES if c in only]
    gaps = [f"{c} ({CLASSES[c]}) ran no case" for c in wanted if not ran.get(c)]
    failed = [r for r in results if not r.passed]
    args.out.write_text(
        json.dumps(
            {
                "inventory": [f"{c}: {CLASSES[c]}" for c in wanted],
                "missing": gaps,
                "results": [asdict(r) for r in results],
            }
        ),
        encoding="utf-8",
    )
    print(f"Minor: {len(results)} cases, {len(failed)} failed, {len(gaps)} gaps")
    for r in failed:
        print(f"  FAIL [{r.item}] {r.case}: {r.detail[:400]}")
    return 1 if failed or gaps else 0


if __name__ == "__main__":
    raise SystemExit(main())
