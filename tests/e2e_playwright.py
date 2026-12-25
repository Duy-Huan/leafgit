"""End-to-end Playwright test suite for LeafGit Web IDE & local LaTeX PDF rendering.

Run directly with:
    .venv/bin/python tests/e2e_playwright.py --screenshots-dir <output_dir>
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import uvicorn
from playwright.sync_api import sync_playwright

from leafgit.notebooklm_bridge import NotebookLMBridge
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app

DEMO_MAIN_TEX = r"""\documentclass[11pt,a4paper]{article}
\usepackage[margin=1in]{geometry}
\usepackage{amsmath,amssymb}
\usepackage{hyperref}

\title{\textbf{LeafGit: Local-First LaTeX Authoring \& Overleaf Free Sync}}
\author{Duy-Huan \and LeafGit Research Team}
\date{\today}

\begin{document}
\maketitle

\begin{abstract}
LeafGit bridges local GitHub repositories with Overleaf Free inside a rootless
Fedora Toolbx. It provides a real-time split-pane Web IDE, a CLI (\texttt{lgit}),
and a FastMCP server for AI-assisted scientific writing.
\end{abstract}

\section{Introduction}
Managing scientific manuscripts across GitHub and Overleaf Free often requires
manual archive exports. LeafGit automates local TeX Live compilation, Git
auto-backups before Overleaf pulls, and bidirectional synchronization.

\section{System Architecture}
The synchronization objective minimizes divergence between local state $L_t$ and
remote Overleaf state $R_t$ subject to version-controlled Git snapshots:
\begin{equation}
  \mathcal{J}(L_t, R_t) = \sum_{i=1}^{N} \left\| \phi(L_{t,i}) - \phi(R_{t,i}) \right\|_2^2
\end{equation}

\subsection{Key Capabilities}
\begin{itemize}
  \item \textbf{Local TeX Live Engine}: Instant \texttt{Ctrl+S} PDF preview with zero cloud latency.
  \item \textbf{Git Auto-Backup}: Safety commit created automatically before every Overleaf pull.
  \item \textbf{AI Agent Ready}: Native FastMCP tools for reading, editing, and compiling LaTeX.
\end{itemize}

\end{document}
"""

# Stands in for the user's `claude`, `codex` and `agy`: E2E must never reach a real account.
# Without `-p` they are the terminal screens of tests/fake_tui.py.
FAKE_CLAUDE = r"""
import sys

if "-p" not in sys.argv and sys.argv[1:2] != ["exec"]:
    import importlib.util

    spec = importlib.util.spec_from_file_location("fake_tui", FAKE_TUI)
    fake = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fake)
    sys.exit(fake.main())
prompt = sys.argv[-1]
if "<selected" not in prompt:
    print("Reply from the fake agent")
elif "Earlier turns" in prompt:
    print("<replacement>\n\\author{Duy-Huan, LeafGit AI-Mode}\n</replacement><note>Named</note>")
else:
    print("<replacement>\n\\author{Duy-Huan}\n</replacement><note>Polished</note>")
"""

DEMO_BIB = """@article{leafgit2026,
  title={LeafGit: Local-First LaTeX Synchronization},
  author={Duy-Huan},
  journal={Journal of Open Research Software},
  year={2026}
}
"""


def open_tab(page, name: str) -> None:
    """Open a tab; tabs grouped in the rail sit in a menu that opens first."""
    group = page.evaluate(
        """(sel) => { const fly = document.querySelector(sel).closest('[data-layout-flyout]');
        return fly && fly.classList.contains('hidden') ? fly.dataset.layoutGroup : ''; }""",
        f"#tabBtn{name}",
    )
    if group:
        page.click(f"#layoutGroup-{group}")
    page.click(f"#tabBtn{name}")


def _setup_demo_repo(base_dir: Path) -> Path:
    repo = base_dir / "icml2026"
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "huan@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Duy-Huan"], cwd=repo, check=True)
    (repo / "main.tex").write_text(DEMO_MAIN_TEX, encoding="utf-8")
    (repo / "refs.bib").write_text(DEMO_BIB, encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "Initial ICML 2026 manuscript"], cwd=repo, check=True)
    return repo


def run_e2e(screenshots_dir: Path) -> None:
    screenshots_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="leafgit_e2e_") as tmp:
        tmp_path = Path(tmp)
        cfg_dir = tmp_path / "config"
        repo_dir = _setup_demo_repo(tmp_path)

        reg = ProjectRegistry(config_dir=cfg_dir)
        reg.add_project(
            name="icml2026",
            local_path=repo_dir,
            overleaf_id="65f0a1b2c3d4e5f6a7b8c9d0",
            main_tex="main.tex",
            engine="pdflatex",
        )

        # No Google account here: the server runs in this process, so stand one in.
        NotebookLMBridge.list_notebooks = lambda self: [  # type: ignore[method-assign]
            {"id": "nb-icml-2026-demo", "title": "ICML 2026 References"}
        ]
        app = create_app(config_dir=cfg_dir)
        port = 8769
        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()

        for _ in range(50):
            if server.started:
                break
            time.sleep(0.1)
        assert server.started, "Uvicorn server failed to start"

        chrome_path = shutil.which("google-chrome") or shutil.which("chromium")
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(
                    executable_path=chrome_path,
                    headless=True,
                    args=["--no-sandbox", "--disable-dev-shm-usage"],
                )
                page = browser.new_page(viewport={"width": 1440, "height": 900})
                page.goto(f"http://127.0.0.1:{port}/", wait_until="networkidle")

                # 1. Verify WebSocket live, project loaded, and files listed
                page.wait_for_function(
                    "document.getElementById('wsBadge').textContent.includes('WS: live')",
                    timeout=10000,
                )
                page.wait_for_function(
                    "document.getElementById('currentFileLabel').textContent === 'main.tex'",
                    timeout=10000,
                )
                assert page.locator("#fileList button[data-file='main.tex']").is_visible()
                assert page.locator("#fileList button[data-file='refs.bib']").is_visible()

                # Wait briefly for CodeMirror 6 + PDF.js ESM modules to initialize if online
                page.wait_for_timeout(1500)

                # 2. Edit LaTeX content in the live editor
                updated_tex = DEMO_MAIN_TEX.replace(
                    r"\end{document}",
                    (
                        "\n\\section{Live Playwright Verification}\n"
                        "This section was edited directly inside the LeafGit Web IDE and "
                        "compiled locally via \\texttt{pdflatex}:\n"
                        "\\begin{equation}\n"
                        "  \\text{Speedup} = \\frac{T_{\\text{cloud}}}{T_{\\text{local}}} \\gg 1\n"
                        "\\end{equation}\n\n"
                        "\\end{document}"
                    ),
                )
                page.evaluate("(txt) => window.setEditorValue(txt)", updated_tex)

                # 3. Trigger Save & Compile via Ctrl+S
                page.keyboard.press("Control+s")
                page.wait_for_function(
                    "document.getElementById('compileStatusLabel')"
                    ".textContent.startsWith('Compiled in')",
                    timeout=25000,
                )

                # Verify real PDF rendered (PDF.js canvas or fallback iframe)
                page.wait_for_function(
                    "document.querySelectorAll('#pdfCanvasContainer canvas').length > 0 "
                    "|| !document.getElementById('pdfFrame').classList.contains('hidden')",
                    timeout=15000,
                )
                page.wait_for_timeout(600)

                # Screenshot 1: Tab 1 (LaTeX IDE + Live Rendered PDF)
                shot_ide = screenshots_dir / "leafgit_ide_pdf.png"
                page.screenshot(path=str(shot_ide), full_page=False)
                print(f"[PASS] Tab 1 IDE + Live PDF rendered -> {shot_ide}")

                # 2b. A click and a double click in the PDF put the editor cursor on the word
                # (line and column), not just on the line.
                for target, gesture in (("divergence", "dblclick"), ("bidirectional", "click")):
                    page.evaluate("() => window.cmView.dispatch({selection: {anchor: 0}})")
                    box = page.evaluate(
                        """(word) => {
                          const spans = [...document.querySelectorAll(
                            '#pdfCanvasContainer .pdf-text-layer span')];
                          for (const sp of spans) {
                            const i = sp.textContent.indexOf(word);
                            if (i < 0) continue;
                            const r = document.createRange();
                            r.setStart(sp.firstChild, i); r.setEnd(sp.firstChild, i + word.length);
                            const b = r.getBoundingClientRect();
                            sp.scrollIntoView({block: 'center'});
                            const b2 = r.getBoundingClientRect();
                            return {x: b2.x + b2.width / 2, y: b2.y + b2.height / 2};
                          }
                          return null;
                        }""",
                        target,
                    )
                    assert box, f"{target} is not in the PDF text layer"
                    getattr(page.mouse, gesture if gesture == "dblclick" else "click")(
                        box["x"], box["y"]
                    )
                    page.wait_for_function(
                        "(w) => { const s = window.cmView.state; const r = s.selection.main;"
                        " return s.sliceDoc(r.from, r.to) === w; }",
                        arg=target,
                        timeout=8000,
                    )
                    got = page.evaluate(
                        """() => { const s = window.cmView.state; const r = s.selection.main;
                          const ln = s.doc.lineAt(r.from);
                          return {line: ln.number, col: r.from - ln.from}; }"""
                    )
                    src = updated_tex.splitlines()
                    want_line = next(i for i, t in enumerate(src, 1) if target in t)
                    assert got["line"] == want_line, (target, got, want_line)
                    assert got["col"] == src[want_line - 1].index(target), (target, got)
                    print(f"[PASS] PDF {gesture} on {target!r} -> L{got['line']}:{got['col'] + 1}")

                # 3b. Test Overleaf-style Find, Grep Project & Replace
                page.click("#btnToggleFind")
                page.fill("#findQueryInput", "LeafGit")
                page.click("#btnGrepAll")
                page.wait_for_function(
                    "document.getElementById('grepResultsBox').textContent.includes('refs.bib')",
                    timeout=10000,
                )
                shot_find = screenshots_dir / "leafgit_find_grep.png"
                page.screenshot(path=str(shot_find), full_page=False)
                print(f"[PASS] Find / Project Grep bar verified -> {shot_find}")

                page.fill("#findQueryInput", "zero cloud latency")
                page.fill("#replaceValueInput", "instant local latency")
                page.click("#btnReplaceFile")
                page.wait_for_function(
                    "window.getEditorValue().includes('instant local latency')",
                    timeout=10000,
                )
                page.keyboard.press("Escape")
                print("[PASS] In-file Replace verified!")

                # 4. Verify live compile error diagnostics
                broken_tex = updated_tex.replace(
                    r"\section{Live Playwright Verification}",
                    r"\section{Live Playwright Verification}\undefinedmacrotest",
                )
                page.evaluate("(txt) => window.setEditorValue(txt)", broken_tex)
                page.click("#btnCompile")
                page.wait_for_function(
                    "document.getElementById('compileStatusLabel')"
                    ".textContent === 'Compile failed'",
                    timeout=20000,
                )
                diag_text = page.locator("#diagnosticsPanel").inner_text()
                assert "Undefined control sequence" in diag_text, f"Unexpected diag: {diag_text}"
                shot_err = screenshots_dir / "leafgit_compile_error.png"
                page.screenshot(path=str(shot_err), full_page=False)
                print(f"[PASS] Error diagnostics verified -> {shot_err}")

                # Restore valid LaTeX and recompile
                page.evaluate("(txt) => window.setEditorValue(txt)", updated_tex)
                page.click("#btnCompile")
                page.wait_for_function(
                    "document.getElementById('compileStatusLabel')"
                    ".textContent.startsWith('Compiled in')",
                    timeout=25000,
                )

                # 4b. Test v0.9.0 Overleaf AI-Mode (Pinpoint Scoped Inline Edit + Live Diff Review)
                page.evaluate(
                    """() => {
                        const doc = window.cmView.state.doc;
                        const targetLine = doc.line(Math.min(6, doc.lines));
                        window.cmView.dispatch({
                            selection: { anchor: targetLine.from, head: targetLine.to }
                        });
                    }"""
                )
                page.click("#btnOpenInlineAi")
                page.wait_for_function(
                    "!document.getElementById('inlineAiPopup').classList.contains('hidden')",
                    timeout=10000,
                )
                page.fill("#inlineAiPromptInput", "Polish this line for ICML clarity.")
                page.click("#btnSendInlineAi")
                page.wait_for_selector("#inlineAiDiffBox ins", state="attached", timeout=20000)
                page.evaluate("document.getElementById('inlineAiDiffBox')?.scrollIntoView()")
                # A follow-up in the same mini chat replaces the first proposal.
                page.fill("#inlineAiPromptInput", "Name the mode too.")
                page.click("#btnSendInlineAi")
                page.wait_for_function(
                    "document.getElementById('inlineAiDiffBox').textContent.includes('AI-Mode')",
                    timeout=20000,
                )
                shot_aimode = screenshots_dir / "leafgit_overleaf_ai_mode.png"
                page.screenshot(path=str(shot_aimode), full_page=False)
                print(f"[PASS] Overleaf AI-Mode Scoped Diff Pop-up -> {shot_aimode}")
                page.click("#btnAcceptScopedEdit")
                page.wait_for_function(
                    "window.getEditorValue().includes('LeafGit AI-Mode')",
                    timeout=20000,
                )
                print("[PASS] Overleaf AI-Mode Accept & Auto-Recompile verified!")

                # 4c. Test v1.0.0 Pillar 1 (Real-Time Minor Diff + Per-Hunk Revert) & Pillar 2 Auth
                page.click("#btnToggleLiveDiff")
                page.wait_for_function(
                    "document.querySelectorAll('#ideLiveDiffList [data-hunk-id]').length >= 1",
                    timeout=10000,
                )
                shot_diff = screenshots_dir / "leafgit_live_minor_diff.png"
                page.screenshot(path=str(shot_diff), full_page=False)
                print(f"[PASS] Real-Time Minor Diff & Per-Hunk Revert Drawer -> {shot_diff}")
                before_hunks = page.locator("#ideLiveDiffList [data-hunk-id]").count()
                page.locator("#ideLiveDiffList [data-revert-hunk]").first.click()
                page.wait_for_function(
                    "document.querySelectorAll('#ideLiveDiffList [data-hunk-id]').length "
                    f"< {before_hunks}",
                    timeout=10000,
                )
                page.click("#btnToggleLiveDiff")
                print("[PASS] Single Minor Hunk Revert verified!")

                page.click("#layoutMoreBtn")
                page.click("#btnOpenAuthModal")
                page.wait_for_function(
                    "!document.getElementById('authModal').classList.contains('hidden')",
                    timeout=10000,
                )
                for section in (
                    "accounts",
                    "paper",
                    "projects",
                    "sync",
                    "agents",
                    "appearance",
                    "updates",
                ):
                    page.click(f"#settingsNav-{section}")
                    assert page.locator(f"#settings-{section}").is_visible(), section
                page.wait_for_function(
                    "document.getElementById('updMessage').textContent.includes('with git')",
                    timeout=10000,
                )
                page.click("#settingsNav-agents")
                page.wait_for_function(
                    f"document.getElementById('mcpConfigHttp').textContent.includes(':{port}/mcp')",
                    timeout=10000,
                )
                page.screenshot(path=str(screenshots_dir / "leafgit_settings.png"))
                page.click("#settingsNav-info")
                page.wait_for_function(
                    "document.getElementById('systemInfo').textContent.includes('TeX Live')",
                    timeout=30000,
                )
                page.evaluate("closeAuthModal()")
                print("[PASS] Settings: accounts, paper, projects, sync, agents, theme, updates")
                print("[PASS] Settings: info")

                # 5. Switch to Tab 2 (Git & Sync Monitor)
                open_tab(page, "Sync")
                page.wait_for_function(
                    "document.getElementById('gitDiff')"
                    ".textContent.includes('Live Playwright Verification')",
                    timeout=10000,
                )
                assert page.locator("#eventLog li").count() >= 2
                shot_sync = screenshots_dir / "leafgit_git_sync.png"
                page.screenshot(path=str(shot_sync), full_page=False)
                print(f"[PASS] Tab 2 Git Diff & WebSocket Event Log -> {shot_sync}")

                # 6. Commit directly from Web UI (without pushing to non-existent remote)
                page.fill("#commitMessage", "feat: add Playwright verification section")
                page.click("#btnGitCommit")
                page.wait_for_function(
                    "document.getElementById('gitLog')"
                    ".textContent.includes('Playwright verification')",
                    timeout=10000,
                )
                assert "(working tree clean)" in page.locator("#gitDiff").inner_text()
                print("[PASS] Git commit from Web UI verified!")

                # 7. Switch to Tab 3 (MCP Server Inspector & Playground)
                open_tab(page, "Mcp")
                page.wait_for_function(
                    "document.querySelectorAll('#mcpToolList button').length >= 10",
                    timeout=10000,
                )
                page.click("#mcpToolList button[data-mcp-tool='git_status_and_diff']")
                page.click("#btnRunMcpTool")
                page.wait_for_function(
                    "document.getElementById('mcpToolOutput').textContent.includes('icml2026')",
                    timeout=10000,
                )
                shot_mcp = screenshots_dir / "leafgit_mcp_server.png"
                page.screenshot(path=str(shot_mcp), full_page=False)
                print(f"[PASS] Tab 3 MCP Server Playground verified -> {shot_mcp}")

                # 8. Switch to Tab 4 (Visual Reference Manager)
                open_tab(page, "Bib")
                page.wait_for_function(
                    "document.querySelectorAll('#bibCardList [data-bib-key]').length >= 1",
                    timeout=10000,
                )
                assert page.locator("#bibDetailLinks a[href*='scholar.google.com']").is_visible()
                shot_bib = screenshots_dir / "leafgit_references_bib.png"
                page.screenshot(path=str(shot_bib), full_page=False)
                print(f"[PASS] Tab 4 Reference Manager -> {shot_bib}")

                # 9. Switch to Tab 5 (Claude/Gemini Web-Style AI Sessions + Multimodal + PTY)
                page.evaluate(
                    """async () => {
                        await fetch('/api/agent/sessions', {
                            method: 'POST',
                            headers: {'Content-Type': 'application/json'},
                            body: JSON.stringify({
                                agent_name: 'claude',
                                session_title: 'Draft Methodology & TikZ Architecture',
                                user_intent: 'Write Sec. 2 equations and draw TikZ figure.',
                                agent_response_summary: 'Added Eq. (1) and compiled fig_arch.pdf.',
                                remote_url: 'https://claude.ai/code/leafgit_demo'
                            })
                        });
                        await fetch('/api/agent/sessions', {
                            method: 'POST',
                            headers: {'Content-Type': 'application/json'},
                            body: JSON.stringify({
                                agent_name: 'agy',
                                session_title: 'Antigravity Related Work Synthesis',
                                user_intent: 'Read BibTeX papers and draft Section 2.',
                                agent_response_summary: 'Synthesized 4 Semantic Scholar papers.',
                                remote_url: 'https://antigravity.google/session/demo'
                            })
                        });
                    }"""
                )
                open_tab(page, "Agents")
                page.wait_for_function(
                    "document.querySelectorAll('#agentSessionList [data-session-id]').length >= 2",
                    timeout=10000,
                )
                # Select the Claude session, attach a real PNG image, and send a multimodal turn
                page.locator(
                    "#agentSessionList [data-session-id]", has_text="Draft Methodology"
                ).click()
                page.wait_for_function(
                    "document.getElementById('activeRemoteWebLink')"
                    "?.textContent.includes('Open on claude.ai')",
                    timeout=10000,
                )
                # Attach a real tiny PNG screenshot into the composer
                sample_png = (
                    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x02\x00\x00\x00\x02"
                    b"\x08\x02\x00\x00\x00\xfd\xd4\x9as\x00\x00\x00\x14IDATx\x9cc\xf8\xcf"
                    b"\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
                )
                page.set_input_files(
                    "#chatImageInput",
                    [{"name": "ablation_plot.png", "mimeType": "image/png", "buffer": sample_png}],
                )
                page.wait_for_function(
                    "!document.getElementById('chatAttachmentStrip').classList.contains('hidden')",
                    timeout=10000,
                )
                page.fill(
                    "#chatComposerInput",
                    "Please convert this ablation plot into a standalone TikZ figure in images/.",
                )
                page.click("#btnSendChatMessage")
                page.wait_for_function(
                    "document.getElementById('agentChatTimeline')"
                    ".textContent.includes('ablation plot')",
                    timeout=10000,
                )
                page.wait_for_function(
                    "document.getElementById('agentChatTimeline')"
                    ".textContent.includes('Reply from the fake agent')",
                    timeout=20000,
                )
                # Switch session view to full-width Terminal and verify live PTY
                page.click("#btnSessionViewTerminal")
                page.click("#btnPtyBash")
                page.wait_for_function(
                    "document.getElementById('ptyStatusBadge').textContent.includes('live')",
                    timeout=10000,
                )
                page.wait_for_timeout(400)
                shot_agents = screenshots_dir / "leafgit_ai_sessions_pty.png"
                page.screenshot(path=str(shot_agents), full_page=False)
                print(f"[PASS] Tab 5 Thin CLI Chat + Image Attachment + PTY -> {shot_agents}")

                # 9b. Switch right inspector back to Usage & Activity Stream
                page.click("#btnInspectorProcesses")
                page.wait_for_function(
                    "document.getElementById('agentUsageList').textContent.includes('Claude')",
                    timeout=10000,
                )
                page.wait_for_function(
                    "document.getElementById('liveProcessFeed')"
                    ".textContent.includes('git_status_and_diff')",
                    timeout=10000,
                )
                shot_proc = screenshots_dir / "leafgit_agent_processes.png"
                page.screenshot(path=str(shot_proc), full_page=False)
                print(f"[PASS] Live Agent Processes Monitor verified -> {shot_proc}")

                # 9d. Test /leafgit-remote 1-click Hook Setup + Live Real-Time WebSocket Sync
                page.evaluate("document.getElementById('sidebarRemoteToolsDetails').open = true;")
                page.click("#btnInstallRemoteHooks")
                page.wait_for_timeout(400)
                assert (repo_dir / ".claude" / "commands" / "leafgit-remote.md").is_file()
                assert (
                    repo_dir / ".paper_materials" / "agent_sessions" / "leafgit_hook_sync.py"
                ).is_file()
                md_reply = (
                    "### Theorem 1 Updated\n\n"
                    "Compiled cleanly in `main.tex` via native Claude CLI:\n"
                    "```latex\n"
                    "\\begin{theorem}\n"
                    "  \\mathcal{L}_{\\text{sync}} = 0 \\quad (\\text{zero-conflict})\n"
                    "\\end{theorem}\n"
                    "```\n"
                    "- Synced live to **Tab 5**\n"
                    "- Native `/compact`, `/cost`, `/status` pass through verbatim."
                )
                page.evaluate(
                    """async (reply) => {
                        await fetch('/api/remote-sync/event', {
                            method: 'POST',
                            headers: {'Content-Type': 'application/json'},
                            body: JSON.stringify({
                                provider: 'claude',
                                native_session_id: 'e2e-live-remote-1',
                                session_title: 'Live /leafgit-remote Stream',
                                user_message: '/leafgit-remote https://claude.ai/code/e2e_live_1',
                                assistant_message: reply
                            })
                        });
                    }""",
                    md_reply,
                )
                page.wait_for_function(
                    "document.getElementById('agentSessionList')"
                    ".textContent.includes('Live /leafgit-remote Stream')",
                    timeout=10000,
                )
                page.wait_for_function(
                    "document.getElementById('activeRemotesHub')"
                    ".innerHTML.includes('claude.ai/code/e2e_live_1')",
                    timeout=10000,
                )
                page.locator("#agentSessionList [data-session-id]").first.click()
                page.wait_for_function(
                    "document.getElementById('agentChatTimeline')"
                    ".textContent.includes('Theorem 1 Updated')",
                    timeout=10000,
                )
                # Verify native / slash-command palette & Single-Session Focus toggle
                page.click("#btnSlashPalette")
                page.wait_for_function(
                    "!document.getElementById('slashCommandMenu').classList.contains('hidden')",
                    timeout=10000,
                )
                shot_slash = screenshots_dir / "leafgit_chatbot_shell_slash.png"
                page.screenshot(path=str(shot_slash), full_page=False)
                print(f"[PASS] Thin CLI Chatbot Shell + / Commands -> {shot_slash}")

                page.click("#slashCommandMenu button[data-slash-cmd='/status']")
                page.wait_for_function(
                    "!document.getElementById('terminalStatus').classList.contains('hidden')",
                    timeout=20000,
                )
                page.click("#btnToggleChatSidebar")
                assert page.locator("#agentSidebarPanel").is_hidden()
                page.click("#btnToggleChatSidebar")
                assert page.locator("#agentSidebarPanel").is_visible()
                print("[PASS] /leafgit-remote Hook Install, Native / Commands & Live WS Sync!")

                # 10. Switch to Tab 6 (PaperOrchestra & .paper_materials/)
                open_tab(page, "Orchestra")
                page.wait_for_function(
                    "document.querySelectorAll('#materialsList li').length >= 2",
                    timeout=10000,
                )
                page.evaluate(
                    """async () => {
                        await fetch('/api/orchestra/outline', {
                            method: 'POST',
                            headers: {'Content-Type': 'application/json'},
                            body: JSON.stringify({
                                title: 'LeafGit: Local-First LaTeX Authoring',
                                writing_plan: ['Intro', 'Related Work', 'Method', 'Experiments']
                            })
                        });
                        await fetch('/api/orchestra/review', {
                            method: 'POST',
                            headers: {'Content-Type': 'application/json'},
                            body: JSON.stringify({
                                verdict: 'improvement',
                                score: 8.8,
                                feedback: 'Clear contributions and verified citations.'
                            })
                        });
                        await fetch('/api/reviews', {
                            method: 'POST',
                            headers: {'Content-Type': 'application/json'},
                            body: JSON.stringify({
                                name: 'round_1_stanford.md',
                                content: '# Stanford Reviewer\\n1. [Major] Clarify ablation.\\n'
                            })
                        });
                        await fetch('/api/mcp/call', {
                            method: 'POST',
                            headers: {'Content-Type': 'application/json'},
                            body: JSON.stringify({
                                tool: 'apply_reviewer_revision',
                                arguments: {
                                    paper_name: 'icml2026',
                                    review_file: 'round_1_stanford.md',
                                    revision_matrix: [
                                        {
                                            reviewer_comment: 'Clarify ablation table in Sec. 4',
                                            severity: 'Major',
                                            target_location: 'main.tex:L20-L35',
                                            response_plan: 'Added Table II with ablation breakdown'
                                        },
                                        {
                                            reviewer_comment: 'Add TikZ architecture figure',
                                            severity: 'Minor',
                                            target_location: 'images/fig_arch.tex',
                                            response_plan: 'Generated standalone TikZ PDF'
                                        }
                                    ]
                                }
                            })
                        });
                    }"""
                )
                open_tab(page, "Orchestra")
                page.wait_for_function(
                    "document.getElementById('orchestraReviewList')"
                    ".textContent.includes('Round 1')",
                    timeout=10000,
                )
                shot_orch = screenshots_dir / "leafgit_paper_orchestra.png"
                page.screenshot(path=str(shot_orch), full_page=False)
                open_tab(page, "Skills")
                page.wait_for_function(
                    "document.querySelectorAll('#coreSkillsPillList [data-skill]').length >= 20",
                    timeout=10000,
                )
                page.click("#btnToggleAddSkill")
                page.fill("#newRepoSkillName", "icml_custom_style")
                page.fill("#newRepoSkillFolder", "writing")
                page.click("#btnCreateRepoSkill")
                page.wait_for_function(
                    "document.getElementById('skillsPillList')"
                    ".textContent.includes('icml_custom_style')",
                    timeout=10000,
                )
                page.screenshot(path=str(screenshots_dir / "leafgit_skills.png"))
                open_tab(page, "Reviews")
                page.wait_for_function(
                    "document.getElementById('revisionMatrixBody')"
                    ".textContent.includes('Clarify ablation table')",
                    timeout=10000,
                )
                page.click("#btnExportRebuttal")
                page.wait_for_function(
                    "!document.getElementById('rebuttalExportPreview').classList.contains('hidden')",
                    timeout=10000,
                )
                page.screenshot(path=str(screenshots_dir / "leafgit_reviews.png"))
                print(f"[PASS] Tabs Orchestra, Skills and Reviews -> {shot_orch}")

                # 11. Switch to Tab 7 (Google NotebookLM Web-Style 3-Pane Studio)
                open_tab(page, "NotebookLM")
                page.fill("#nlmNotebookIdInput", "nb-icml-2026-demo")
                page.click("#btnNlmBind")
                page.wait_for_function(
                    "document.getElementById('nlmBoundBadge')"
                    ".textContent.includes('ICML 2026 References')",
                    timeout=10000,
                )
                page.click("#btnNlmToggleAddNote")
                page.fill("#nlmNoteTitleInput", "Baseline Comparison Matrix")
                page.fill(
                    "#nlmNoteContentInput",
                    "Vaswani2017 uses O(n^2) attention; LeafGit grounds citations with "
                    "90% fewer tokens.",
                )
                page.click("#btnNlmSaveNote")
                page.wait_for_function(
                    "document.getElementById('nlmStudioNotesList')"
                    ".textContent.includes('Baseline Comparison Matrix')",
                    timeout=10000,
                )
                shot_nlm = screenshots_dir / "leafgit_notebooklm_studio.png"
                page.screenshot(path=str(shot_nlm), full_page=False)
                print(f"[PASS] Tab 7 NotebookLM 3-Pane Studio -> {shot_nlm}")

                # 12. Test v1.4.0 Active Worktrees Monitor (Tab 2) & Stale-TeX Guard (Tab 1)
                child_wt = Path(tmp) / "wt_codex_ablation"
                subprocess.run(
                    [
                        "git",
                        "-C",
                        str(repo_dir),
                        "worktree",
                        "add",
                        "-b",
                        "orca/codex-ablation",
                        str(child_wt),
                    ],
                    check=True,
                    capture_output=True,
                )
                (child_wt / "main.tex").write_text(
                    (child_wt / "main.tex").read_text(encoding="utf-8")
                    + "\n% Codex ablation table update\n",
                    encoding="utf-8",
                )
                subprocess.run(
                    ["git", "-C", str(child_wt), "add", "-A"], check=True, capture_output=True
                )
                subprocess.run(
                    ["git", "-C", str(child_wt), "commit", "-m", "feat: add ablation table"],
                    check=True,
                    capture_output=True,
                )
                open_tab(page, "Sync")
                page.wait_for_function(
                    "document.getElementById('worktreesMonitorList')"
                    ".textContent.includes('orca/codex-ablation')",
                    timeout=10000,
                )
                shot_wt = screenshots_dir / "leafgit_git_sync.png"
                page.screenshot(path=str(shot_wt), full_page=False)
                print(f"[PASS] Tab 2 GitTree Active Worktrees Monitor -> {shot_wt}")

                open_tab(page, "Ide")
                page.evaluate("openFile('main.tex')")
                page.wait_for_function(
                    "!document.getElementById('staleTexBanner').classList.contains('hidden')",
                    timeout=10000,
                )
                shot_stale = screenshots_dir / "leafgit_stale_tex_guard.png"
                page.screenshot(path=str(shot_stale), full_page=False)
                print(f"[PASS] Tab 1 Stale-TeX Guard Warning Banner -> {shot_stale}")

                browser.close()
        finally:
            server.should_exit = True
            thread.join(timeout=5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--screenshots-dir",
        type=Path,
        default=Path(os.environ.get("SCREENSHOTS_DIR", "artifacts")),
    )
    args = parser.parse_args()
    # Terminals run in tmux: keep this run away from the developer's own sessions.
    with tempfile.TemporaryDirectory(prefix="lgit-e2e-tmux-") as tmux_dir:
        os.environ["TMUX_TMPDIR"] = tmux_dir
        os.environ.pop("TMUX", None)
        bin_dir = Path(tmux_dir) / "bin"
        bin_dir.mkdir()
        tui = repr(str(Path(__file__).resolve().parent / "fake_tui.py"))
        for name in ("claude", "codex", "agy"):
            fake = bin_dir / name
            fake.write_text(
                f"#!{sys.executable}\nFAKE_TUI = {tui}\n{FAKE_CLAUDE}", encoding="utf-8"
            )
            fake.chmod(0o755)
        os.environ["PATH"] = f"{bin_dir}{os.pathsep}{os.environ['PATH']}"
        os.environ["CLAUDE_CONFIG_DIR"] = str(Path(tmux_dir) / "claude")
        try:
            run_e2e(args.screenshots_dir)
        finally:
            if shutil.which("tmux"):
                subprocess.run(["tmux", "-L", "leafgit", "kill-server"], capture_output=True)
