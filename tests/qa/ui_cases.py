"""The Web IDE matrix: every handler of the page, clicked in a real browser.

    python tests/qa/ui_cases.py results.json [--screenshots DIR]

The server runs inside the sandbox (fake accounts, no network). The browser may load the
page's own CDN libraries and nothing else. Needs `pdflatex`, `tmux` and Chromium.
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
from dataclasses import asdict
from pathlib import Path

import ui_flows
import ui_flows_git  # noqa: F401  (adds its flows to ui_flows.FLOWS)
import ui_flows_ide  # noqa: F401  (adds its flows)
from playwright.sync_api import sync_playwright
from sandbox import OL_ID, REPO, git, make, make_paper
from ui_kit import UI, handlers

CDNS = (
    "https://cdn.tailwindcss.com",
    "https://cdnjs.cloudflare.com",
    "https://cdn.jsdelivr.net",
    "https://unpkg.com",
    "https://esm.sh",
    "https://fonts.googleapis.com",
    "https://fonts.gstatic.com",
)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def setup(base: Path, env: dict[str, str]) -> dict[str, Path]:
    papers = base / "papers"
    paper = make_paper(papers / "matrix")
    (paper / "sections").mkdir()
    (paper / "sections" / "intro.tex").write_text("Intro text.\n", encoding="utf-8")
    memory = paper / ".agents" / "memory"
    memory.mkdir(parents=True)
    (memory / "DECISIONS.md").write_text("## 2026-12-01 Use booktabs\nVenue rule.\n", "utf-8")
    git(paper, "add", "-A")
    git(paper, "commit", "-qm", "sections")
    bare = base / "origin.git"
    git(base, "init", "-q", "--bare", "-b", "main", str(bare))
    git(paper, "remote", "add", "origin", str(bare))
    git(paper, "push", "-q", "-u", "origin", "main")
    # A sibling worktree with a newer main.tex, as an agent working elsewhere leaves it.
    side = papers / "matrix-side"
    git(paper, "worktree", "add", "-q", "-b", "side", str(side))
    text = (side / "main.tex").read_text(encoding="utf-8")
    (side / "main.tex").write_text(text.replace("We study it here.", "We study it there."), "utf-8")
    git(side, "commit", "-qam", "side change")
    other = make_paper(papers / "other")
    for name, path, extra in (("other", other, []), ("matrix", paper, ["--overleaf-id", OL_ID])):
        subprocess.run(
            [sys.executable, "-m", "leafgit.cli", "project", "add", name, str(path), *extra],
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
    subprocess.run(
        [sys.executable, "-m", "leafgit.cli", "project", "use", "matrix"],
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    make_paper(papers / "unregistered")
    return {"base": base, "papers": papers, "paper": paper, "other": other}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--screenshots", type=Path)
    parser.add_argument("--only", default="", help="run only the flows whose name contains this")
    args = parser.parse_args()
    shots = args.screenshots or args.out.parent / "ui-screenshots"
    shots.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="lgit-matrix-ui-") as tmp:
        base = Path(tmp)
        env = make(base)
        paths = setup(base, env)
        port = free_port()
        url = f"http://127.0.0.1:{port}"
        log = (base / "web.log").open("w")
        server = subprocess.Popen(
            [
                sys.executable,
                str(REPO / "tests" / "qa" / "qa_server.py"),
                str(port),
                str(base / "hits.jsonl"),
            ],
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
                context = browser.new_context(
                    viewport={"width": 1600, "height": 950}, accept_downloads=True
                )
                context.grant_permissions(["clipboard-read", "clipboard-write"], origin=url)
                # Anything but this server and the page's libraries stays unreached.
                context.route(
                    "**/*",
                    lambda route: (
                        route.continue_()
                        if route.request.url.startswith((url, *CDNS))
                        else route.abort()
                    ),
                )
                page = context.new_page()
                ui = UI(page, url, shots)
                page.on("popup", lambda popup: popup.close())  # a tab that a case opens stays
                ui.home()
                for flow in ui_flows.FLOWS:
                    if args.only and args.only not in flow.__name__:
                        continue
                    print(f"UI flow: {flow.__name__}", flush=True)
                    try:
                        ui.home()
                        flow(ui, paths)
                    except Exception as exc:  # report it, keep the other flows
                        with ui.case("matrix", f"{flow.__name__} ran to the end"):
                            raise AssertionError(repr(exc)[:600]) from exc
                context.close()
                browser.close()
        finally:
            server.terminate()
            server.wait(timeout=20)
            subprocess.run(["tmux", "-L", "leafgit", "kill-server"], env=env, capture_output=True)
            log.close()
        server_log = (base / "web.log").read_text(errors="replace")

    with_traceback = "Traceback (most recent call last)" in server_log
    ui.results.append(
        type(ui.results[0])(
            "ui",
            "server",
            "no traceback in the server log",
            "ok",
            not with_traceback,
            server_log[-3000:] if with_traceback else "",
        )
    )
    missing = [] if args.only else ui.missing()
    inventory = [f"line {line}: on{kind}={code}" for line, kind, code in handlers()]
    args.out.write_text(
        json.dumps(
            {"inventory": inventory, "missing": missing, "results": [asdict(r) for r in ui.results]}
        ),
        encoding="utf-8",
    )
    failed = [r for r in ui.results if not r.passed]
    print(f"UI: {len(ui.results)} cases, {len(failed)} failed, {len(missing)} handlers not run")
    for r in failed:
        print(f"  FAIL [{r.item}] {r.case}: {r.detail[:400]}")
    for item in missing:
        print(f"  NOT RUN {item}")
    return 1 if failed or missing else 0


if __name__ == "__main__":
    raise SystemExit(main())
