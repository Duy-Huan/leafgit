"""M5b of qa/MINOR.md: a read-only pass on the author's own machine and configuration.

    python tests/qa/minor_real.py [--lgit-bin /usr/bin/lgit] [--url http://127.0.0.1:8765]
                                  [--report-json FILE]

It runs a fixed list of commands that only read, and GETs a fixed list of routes of a server
that is already running, with the author's real configuration, and looks for text that must
never reach the author (`raw_text.py`): a traceback, Git's "fatal:", `[object Object]`, ...
NC09 was found this way. It writes nothing, signs in nowhere and starts nothing:
`tests/test_qa_minor_real.py` pins both lists, so adding a command is a reviewed change.
A token for the server is read from `LEAFGIT_AUTH_TOKEN` and never printed. Stdlib only.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from raw_text import answer_text, raw_findings  # noqa: E402

READ_ONLY_COMMANDS: tuple[tuple[str, ...], ...] = (
    ("--version",),
    ("status",),
    ("info",),
    ("project", "list"),
    ("skills", "list"),
    ("bib", "list"),
    ("materials", "list"),
    ("issue", "list"),
    ("worktrees",),
    ("repo", "check"),
    ("help",),
)
READ_ONLY_ROUTES: tuple[str, ...] = (
    "/api/projects",
    "/api/git/status",
    "/api/files",
    "/api/worktrees",
    "/api/skills",
    "/api/agent/skills?agent=claude",
    "/api/agent/skills?agent=codex",
    "/api/agent/skills?agent=agy",
    "/api/compile/options",
)


def run_command(lgit: str, args: tuple[str, ...]) -> dict[str, object]:
    if args not in READ_ONLY_COMMANDS:
        raise ValueError(f"not a read-only command: {args}")
    env = {**os.environ, "COLUMNS": "200", "NO_COLOR": "1"}
    try:
        done = subprocess.run(
            [lgit, *args],
            capture_output=True,
            text=True,
            timeout=120,
            stdin=subprocess.DEVNULL,
            env=env,
        )
        out, code = done.stdout + done.stderr, done.returncode
    except (OSError, subprocess.TimeoutExpired) as exc:
        out, code = repr(exc), -1
    problems = raw_findings(out)
    if code not in (0, 1):
        problems.append(f"exit {code}")
    if code != 0 and not out.strip():
        problems.append("failed without a word")
    return {"what": "lgit " + " ".join(args), "code": code, "problems": problems}


def get_route(url: str, route: str) -> dict[str, object]:
    if route not in READ_ONLY_ROUTES:
        raise ValueError(f"not a read-only route: {route}")
    request = urllib.request.Request(url.rstrip("/") + route, method="GET")
    token = os.environ.get("LEAFGIT_AUTH_TOKEN", "")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=30) as res:  # noqa: S310 (local server)
            code, text = res.status, res.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        code, text = exc.code, exc.read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as exc:
        code, text = -1, repr(exc)
    problems = raw_findings(answer_text(text))
    if code >= 500 or code < 0:
        problems.append(f"HTTP {code}")
    return {"what": f"GET {route}", "code": code, "problems": problems}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lgit-bin", default="/usr/bin/lgit")
    parser.add_argument("--url", default="", help="a LeafGit server that is already running")
    parser.add_argument("--report-json", type=Path)
    args = parser.parse_args()
    checks = [run_command(args.lgit_bin, c) for c in READ_ONLY_COMMANDS]
    if args.url:
        checks += [get_route(args.url, r) for r in READ_ONLY_ROUTES]
    bad = [c for c in checks if c["problems"]]
    for c in checks:
        mark = "FAIL" if c["problems"] else "PASS"
        print(f"[{mark}] {c['what']} (exit {c['code']})")
        for problem in c["problems"]:  # type: ignore[attr-defined]
            print(f"       {problem}")
    if args.report_json:
        args.report_json.write_text(json.dumps(checks, indent=2), encoding="utf-8")
    print(f"=== MINOR REAL PASS: {len(checks) - len(bad)} passed, {len(bad)} with findings ===")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
