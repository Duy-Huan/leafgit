"""An isolated machine for the test matrix: own HOME, fake accounts and tools, no network."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
OL_ID = "a" * 24  # the fake Overleaf project
OTHER_ID = "b" * 24

MAIN_TEX = r"""\documentclass{article}
\usepackage{hyperref}
\title{Matrix paper}
\begin{document}
\maketitle
\section{Introduction}
Attention is useful~\cite{vaswani2017}.
We study it here.
\bibliographystyle{plain}
\bibliography{refs}
\end{document}
"""

BIB = """@article{vaswani2017,
  title={Attention Is All You Need},
  author={Vaswani, Ashish},
  journal={NeurIPS},
  year={2017}
}
"""

FAKE_OVERLEAF = """
import json, os, sys, zipfile, hashlib
from pathlib import Path
root = Path(os.environ["QA_OVERLEAF"])
args = sys.argv[1:]
cmd = args[0] if args else ""
if (root / "signed-out").exists() and cmd != "login":
    sys.exit("Session expired. Please run: overleaf login")
def opt(name):
    return args[args.index(name) + 1] if name in args else None
def eid(path):
    return hashlib.sha1(path.encode()).hexdigest()[:24]
made = root / "created.json"
created = json.loads(made.read_text()) if made.is_file() else []
if cmd == "projects":
    listed = [("a" * 24, "matrix"), ("b" * 24, "other"), *created]
    print(json.dumps([{"_id": i, "id": i, "name": n} for i, n in listed]))
    sys.exit(0)
if cmd == "create-project":
    if (root / "no-create").exists():
        sys.exit("Failed to create project: 500")
    new = eid("project:%d:%s" % (len(created), args[1]))
    (root / new).mkdir()
    (root / new / "main.tex").write_text("\\\\documentclass{article}\\n% blank project\\n")
    made.write_text(json.dumps([*created, [new, args[1]]]))
    print(json.dumps({"project_id": new}))
    sys.exit(0)
if cmd == "login":
    cookie = sys.stdin.read()
    if "good" not in cookie:
        sys.exit("401 Unauthorized: bad cookie")
    (root / "signed-out").unlink(missing_ok=True)
    print("Logged in")
    sys.exit(0)
proj = root / args[1]
if not proj.is_dir():
    sys.exit("Project not found")
files = {p.relative_to(proj).as_posix(): p for p in sorted(proj.rglob("*")) if p.is_file()}
dirs = [p.relative_to(proj).as_posix() for p in sorted(proj.rglob("*")) if p.is_dir()]
def folder(fid):
    return next((d for d in dirs if eid(d) == fid), "")
if cmd == "tree":
    entries = [{"path": d, "type": "folder", "id": eid(d)} for d in dirs]
    entries += [{"path": f, "type": "doc" if f.endswith((".tex", ".bib")) else "file",
                 "id": eid(f)} for f in files]
    print(json.dumps({"rootFolderId": "root", "entries": entries}))
elif cmd == "files":
    print(json.dumps({"entities": [{"path": "/" + f, "type": "doc"} for f in files]}))
elif cmd == "zip":
    with zipfile.ZipFile(opt("-o"), "w") as z:
        for name, p in files.items():
            z.write(p, name)
elif cmd == "upload":
    src = Path(args[2])
    (proj / folder(opt("--parent")) / src.name).write_bytes(src.read_bytes())
    print(json.dumps({"success": True}))
elif cmd == "create-doc":
    (proj / folder(opt("--parent")) / args[2]).write_text("")
elif cmd == "edit":
    target = proj / args[2]
    expect = opt("--expect-file")
    if expect and target.read_bytes() != Path(expect).read_bytes():
        sys.exit("CHANGED_ON_OVERLEAF")
    target.write_bytes(sys.stdin.buffer.read())
elif cmd == "create-folder":
    path = proj / folder(opt("--parent")) / args[2]
    path.mkdir()
    print(json.dumps({"_id": eid(path.relative_to(proj).as_posix())}))
elif cmd in ("delete-doc", "delete-file"):
    for name, p in files.items():
        if eid(name) == args[2]:
            p.unlink()
else:
    sys.exit("Unknown command: " + cmd)
"""

FAKE_AGENT = """
import sys, json, os
from pathlib import Path
if sys.argv[1:2] == ["app-server"]:  # codex usage limits over JSON-RPC
    for line in sys.stdin:
        msg = json.loads(line)
        if msg.get("method") == "initialize":
            print(json.dumps({"id": msg["id"], "result": {}}), flush=True)
        elif msg.get("method") == "account/rateLimits/read":
            window = {"usedPercent": 12, "windowDurationMins": 300, "resetsAt": 4102444800}
            limits = {"primary": window}
            print(json.dumps({"id": msg["id"], "result": {"rateLimits": limits}}), flush=True)
    sys.exit(0)
if sys.argv[1:2] == ["usage"]:  # agy quota
    print(json.dumps({"response": "Gemini\\tWeekly\\t75%\\t2100-01-01T00:00:00Z\\n"}))
    sys.exit(0)
if "-p" not in sys.argv and sys.argv[1:2] != ["exec"]:  # a terminal: draw the CLI's screen
    import importlib.util
    spec = importlib.util.spec_from_file_location("fake_tui", __FAKE_TUI__)
    fake = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fake)
    sys.exit(fake.main())
import time
steers = []  # a Claude chat turn: stream-json on stdin, echoed back as the real CLI does
live = "--input-format" in sys.argv
def take(raw):
    steers.append(json.loads(raw)["message"]["content"])
    echo = {"type": "user", "isReplay": True, "message": {"content": steers[-1]}}
    print(json.dumps(echo), flush=True)
if live:
    import threading
    take(sys.stdin.readline())
    prompt = steers[0]
    threading.Thread(target=lambda: [take(raw) for raw in sys.stdin], daemon=True).start()
elif Path(sys.argv[0]).name == "agy":
    prompt = sys.argv[sys.argv.index("-p") + 1]
else:
    prompt = sys.argv[-1]
if live and Path(sys.argv[0]).name == "claude":  # the context, reported as the real CLI does
    def tell(kind, **more):
        print(json.dumps({"type": kind, **more}), flush=True)
    window = {"claude-fake": {"contextWindow": 1000000}}
    if prompt.split()[:1] == ["/compact"]:
        sizes = {"pre_tokens": 420000, "post_tokens": 9000}
        tell("system", subtype="compact_boundary", compact_metadata=sizes)
        tell("result", subtype="success", result="", usage={}, modelUsage=window)
        sys.exit(0)
    flags = [i for i, a in enumerate(sys.argv) if a in ("--session-id", "--resume")]
    if flags:
        named = sys.argv[flags[0] + 1]
        saved = Path.home() / ".claude" / "projects" / "fake" / (named + ".jsonl")
        saved.parent.mkdir(parents=True, exist_ok=True)
        saved.write_text("{}")
    usage = {"input_tokens": 20000, "cache_creation_input_tokens": 400000}
    begun = {"type": "message_start", "message": {"model": "claude-fake", "usage": usage}}
    tell("stream_event", event=begun)
asked = prompt.split("Instruction from the author:")[-1]  # not the earlier turns
if "boom" in asked:
    sys.exit("fake agent failure")
if "<before>" in prompt:
    import time
    time.sleep(8 if "slowly" in prompt else 0)
    reply = "<insert> suggested words</insert>"
elif "<selected" in prompt:
    selected = prompt.split("<selected", 1)[1].split(">\\n", 1)[1].split("\\n</selected>")[0]
    reply = ("<note>Only an answer</note>" if "question" in asked else
             "<replacement>\\n" + selected + " Revised.\\n</replacement><note>Revised</note>")
elif "live edit" in asked and Path(sys.argv[0]).name == "claude":
    import time
    def emit(obj):
        print(json.dumps(obj), flush=True)
    target = Path("main.tex").resolve()
    tool = {"type": "tool_use", "id": "toolu_live", "name": "Edit"}
    emit({"type": "stream_event", "event": {"type": "content_block_start",
          "content_block": {**tool, "input": {}}}})
    time.sleep(1.5)
    named = {**tool, "input": {"file_path": str(target)}}
    emit({"type": "assistant", "message": {"content": [named]}})
    time.sleep(1.5)
    target.write_text(target.read_text() + "% live edit by fake agent\\n")
    done = {"type": "tool_result", "tool_use_id": "toolu_live", "content": "ok"}
    emit({"type": "user", "message": {"content": [done]}})
    time.sleep(6)
    emit({"type": "result", "result": "Edited main.tex live."})
    sys.exit(0)
elif "add a comment" in asked or "Revise the paper" in asked:
    Path("main.tex").write_text(Path("main.tex").read_text() + "% fixed by fake agent\\n")
    reply = "I changed main.tex."
elif "HOLDTURN" in asked:  # a long turn: Claude ends as soon as it is steered, others when stopped
    started = time.time()
    while time.time() - started < 20 and not (live and len(steers) > 1):
        time.sleep(0.05)
    reply = "Held turn done." + (" Steered: " + steers[1] if len(steers) > 1 else "")
else:
    reply = "Reply from the fake agent."
if Path(sys.argv[0]).name == "agy":
    reply = json.dumps({"response": reply, "conversation_id": "c1"})
if live:
    done = {"type": "result", "subtype": "success", "result": reply}
    if Path(sys.argv[0]).name == "claude":
        done["modelUsage"] = window
    print(json.dumps(done), flush=True)
else:
    print(reply)
"""

# (folder under HOME, name, description): skills of the agents themselves, not LeafGit's.
AGENT_SKILLS = (
    (".claude/skills", "academic-prose-guard", "Removes AI boilerplate from LaTeX prose"),
    (".claude/skills", "paper-workflow-orchestrator", "Gated order for writing a paper"),
    (".codex/skills", "codex-review-helper", "Reviews a diff the Codex way"),
    (".gemini/config/skills", "agy-figure-helper", "Figures for Antigravity"),
)
# Everything that would leave the sandbox answers with a refusal.
REFUSING = {
    "ssh": "Permission denied (publickey).",
    "ssh-keyscan": "no route to host",
    "scp": "no route to host",
    "sudo": "sudo: a password is required",
    "dnf": "dnf: not available in the matrix",
    "flatpak-spawn": "no host in the matrix",
    "flatpak": "no host in the matrix",
    "firefox": "no display",
    "zenity": "cannot open display",
    "xdg-open": "no display",
    "orca": "orca: not running",
    "orca-ide": "orca: not running",
    "tailscale": "tailscale is stopped",
    "zerotier-cli": "zerotier is stopped",
    "podman": "no podman",
    "toolbox": "no toolbox",
    "systemctl": "no systemd",
    "loginctl": "no systemd",
}

# NotebookLM is signed out until <QA_NOTEBOOKS>/signed-in exists.
FAKE_NOTEBOOKLM = """
import json, os, sys
from pathlib import Path
root = Path(os.environ["QA_NOTEBOOKS"])
args = sys.argv[1:]
if not (root / "signed-in").exists():
    sys.exit("AUTH_REQUIRED: run notebooklm login")
store = root / "notebooks.json"
books = json.loads(store.read_text()) if store.is_file() else [{"id": "nb-old", "title": "Reading"}]
if args[0] == "list":
    print(json.dumps({"notebooks": books}))
elif args[0] == "create":
    book = {"id": "nb-%d" % len(books), "title": args[1]}
    store.write_text(json.dumps([*books, book]))
    print(json.dumps({"notebook": book}))
elif args[0] == "source" and args[1] in ("list", "add", "rename", "delete"):
    def opt(name):
        return args[args.index(name) + 1] if name in args else ""
    kept = root / ("sources-%s.json" % opt("--notebook"))
    sources = json.loads(kept.read_text()) if kept.is_file() else []
    answer = {"sources": sources}
    if args[1] == "add":
        if (root / "no-sources").exists():
            sys.exit("source add failed")
        new = {"id": "src-%d" % (len(sources) + 1), "title": opt("--title") or args[2]}
        answer = {"source": dict(new)}
        if args[2].startswith("http"):
            new["url"] = args[2]
        elif Path(args[2]).is_file():
            # Like the real one: it confirms the title, and lists the name of the file.
            new["title"] = Path(args[2]).name
        else:
            sys.exit("source add: no such file: " + args[2])
        sources.append(new)
    elif args[1] == "rename":
        answer = next(s for s in sources if s["id"] == args[2])
        answer["title"] = args[3]
    elif args[1] == "delete":
        sources = [s for s in sources if s["id"] != args[2]]
    kept.write_text(json.dumps(sources))
    print(json.dumps(answer))
elif args[0] == "source" and args[1] == "guide":
    print(json.dumps({"summary": "**Summary** of " + args[-1], "keywords": ["one", "two"]}))
elif args[0] == "source" and args[1] == "fulltext":
    print(json.dumps({"content": "It reaches 91.2 percent accuracy. "
        "The signal passes nine small gates in a row before it reaches the reader."}))
elif args[0] == "source" and args[1] == "search":
    kept = root / "searched.json"  # source IDs, for the cases that search
    ids = json.loads(kept.read_text()) if kept.is_file() else []
    print(json.dumps([{"source_id": one, "text": "It reaches 91.2 percent."} for one in ids]))
elif args[0] == "suggest-next-steps":
    print(json.dumps({"suggestions": [{"question": "Which paper is the most accurate?"}]}))
elif args[0] == "ask" and len(args[-1].encode()) > 4300:  # like the real one
    sys.exit("Error: Chat request was rejected by the server (status 3).")
elif args[0] == "ask" and args[-1].startswith("Check statements"):
    # A sentence with the word "wrong" is wrong, and no paper says anything about memory.
    said = []
    for line in args[-1].splitlines():
        number, _, text = line.partition(". [")
        if number.isdigit():
            wrong = "CONTRADICTED | It reaches 91.2 percent | The number is 91.2"
            fine = "NOT FOUND" if text.endswith("of memory.") else "GENERAL"
            said.append(number + " | " + (wrong if "wrong" in text else fine + " | none | none"))
    print(json.dumps({"answer": "\\n".join(said)}))
elif args[0] == "ask" and "-s" in args:  # a whole-notebook question stays unanswered
    asked = [args[i + 1] for i, arg in enumerate(args) if arg == "-s"]
    cited = [{"source_id": one, "citation_number": n} for n, one in enumerate(asked, 1)]
    marks = " ".join("Paper %d says so [%d]." % (n, n) for n in range(1, len(asked) + 1))
    print(json.dumps({"answer": "**Answer.** " + marks, "references": cited}))
else:
    sys.exit("notebooklm: not available in the matrix")
"""


def link_notebook(paper: Path, **sources: str) -> None:
    """Tie a paper to the notebook above, as `lgit link notebooklm` does: citekey=source ID."""
    synced = [
        {"source": f".ref/pdfs/{key}.pdf", "remote_id": one, "title": key, "cite_key": key}
        for key, one in sources.items()
    ]
    config = {"notebook_id": "nb-old", "notebook_title": "Reading", "synced_sources": synced}
    path = paper / ".paper_materials" / "notebooklm_config.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(config), encoding="utf-8")


# Only "reciever" is misspelt.
FAKE_HUNSPELL = """
import sys
words = [w.lstrip("^") for w in sys.stdin.read().split()]
if sys.argv[-1] == "-l":
    print("\\n".join(w for w in words if w == "reciever"))
else:
    print("@(#) fake\\n& reciever 1 0: receiver")
"""

# Repositories are bare Git folders in <QA_GITHUB>; Git reaches them through url.insteadOf.
FAKE_GH = """
import json, os, subprocess, sys
from pathlib import Path
args = sys.argv[1:]
hub = Path(os.environ.get("QA_GITHUB") or "/nonexistent")
def slug_of(name):
    return name if "/" in name else "matrix/" + name
def bare(name):
    return hub / (slug_of(name) + ".git")
def git(path, *cmd):
    done = subprocess.run(["git", "-C", str(path), *cmd], capture_output=True, text=True)
    return done.stdout.strip()
if args[:2] == ["repo", "create"]:
    path = bare(args[2])
    if path.exists():
        sys.exit("GraphQL: Name already exists on this account (createRepository)")
    path.mkdir(parents=True)
    git(path, "init", "-q", "--bare", "-b", "main")
    (path / "visibility").write_text(args[3])
    print("https://github.com/" + slug_of(args[2]))
    sys.exit(0)
if args[:2] == ["repo", "view"] and bare(args[2]).exists():
    path = bare(args[2])
    heads = git(path, "for-each-ref", "--format=%(refname:short)", "refs/heads").split()
    head = git(path, "symbolic-ref", "--short", "HEAD")
    default = head if head in heads else (heads or [""])[0]
    seen = path / "visibility"  # a test may change it, as the author would on github.com
    kind = seen.read_text()[2:] if seen.is_file() else "private"
    print(json.dumps({"nameWithOwner": slug_of(args[2]), "isEmpty": not heads,
                      "visibility": kind.upper(),
                      "defaultBranchRef": {"name": default}}))
    sys.exit(0)
if args[:2] == ["repo", "view"] and "stargazerCount" not in args[-1]:
    sys.exit("GraphQL: Could not resolve to a Repository with the name " + args[2])
if args[:2] == ["repo", "edit"] and bare(args[2]).exists():
    if "--accept-visibility-change-consequences" not in args:
        sys.exit("accept the consequences")
    (bare(args[2]) / "visibility").write_text("--" + args[args.index("--visibility") + 1])
    sys.exit(0)
if args[:2] == ["repo", "list"]:
    names = sorted(p.relative_to(hub).as_posix()[:-4] for p in hub.glob("*/*.git"))
    print(json.dumps([{"nameWithOwner": n} for n in names]))
    sys.exit(0)
if args[:2] == ["repo", "clone"]:
    url = "https://github.com/%s.git" % args[2]
    sys.exit(subprocess.run(["git", "clone", "-q", url, args[3]]).returncode)
if args[:2] == ["auth", "status"]:
    print("github.com\\n  ✓ Logged in to github.com account matrix (keyring)")
elif args[:2] == ["api", "user"]:
    print("matrix" if "--jq" in args else '{"login": "matrix", "id": 1, "name": "Matrix"}')
elif args[:2] == ["auth", "token"]:
    print("gho_fake")
elif args[:2] in (["auth", "login"], ["auth", "setup-git"]):
    print("ok")
elif args[:2] == ["auth", "logout"]:
    print("Logged out")
elif args[:2] == ["repo", "view"]:
    print('{"name": "paper", "url": "https://github.com/matrix/paper", "isPrivate": true}')
elif args[:2] in (["issue", "list"], ["pr", "list"]):
    print('[{"number": 1, "title": "Fix intro", "state": "OPEN"}]')
elif args[:2] in (["issue", "view"], ["pr", "view"]):
    print('{"number": 1, "title": "Fix intro", "state": "OPEN", "body": "b", "comments": []}')
elif args[:2] in (["issue", "create"], ["pr", "create"]):
    print("https://github.com/matrix/paper/issues/2")
else:
    sys.exit("gh: not available in the matrix")
"""


def _script(path: Path, body: str) -> None:
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(0o755)


def git(cwd: Path, *args: str) -> str:
    # The runner's Git may have no identity (CI): give every commit of the matrix one.
    who = {"NAME": "QA Matrix", "EMAIL": "qa@example.invalid"}
    env = {**os.environ}
    for role in ("AUTHOR", "COMMITTER"):
        for key, value in who.items():
            env.setdefault(f"GIT_{role}_{key}", value)
    done = subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=env
    )
    return done.stdout.strip()


def make_paper(path: Path, files: dict[str, str] | None = None) -> Path:
    path.mkdir(parents=True)
    for name, text in (files or {"main.tex": MAIN_TEX, "refs.bib": BIB}).items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(text, encoding="utf-8")
    (path / ".gitignore").write_text(
        "*.aux\n*.log\n*.pdf\n*.bbl\n*.blg\n*.out\n*.fls\n*.fdb_latexmk\n*.synctex.gz\n.leafgit/\n",
        encoding="utf-8",
    )
    git(path, "init", "-q", "-b", "main")
    git(path, "add", "-A")
    git(path, "commit", "-qm", "init")
    return path


def make(base: Path) -> dict[str, str]:
    """Create the sandbox under `base` and return the environment that stays inside it."""
    home, fake, overleaf = base / "home", base / "fakebin", base / "overleaf"
    github, notebooks = base / "github", base / "notebooks"
    dirs = (home, fake, overleaf / OL_ID, overleaf / OTHER_ID, base / "tmux", github, notebooks)
    for directory in dirs:
        directory.mkdir(parents=True, exist_ok=True)
    (overleaf / OL_ID / "main.tex").write_text(MAIN_TEX, encoding="utf-8")
    (overleaf / OL_ID / "refs.bib").write_text(BIB, encoding="utf-8")
    (overleaf / OTHER_ID / "main.tex").write_text(MAIN_TEX, encoding="utf-8")
    _script(fake / "overleaf", FAKE_OVERLEAF)
    _script(fake / "gh", FAKE_GH)
    _script(fake / "notebooklm", FAKE_NOTEBOOKLM)
    _script(fake / "hunspell", FAKE_HUNSPELL)
    for name in ("claude", "agy", "codex"):
        tui = repr(str(REPO / "tests" / "fake_tui.py"))
        _script(fake / name, FAKE_AGENT.replace("__FAKE_TUI__", tui))
    for name, message in REFUSING.items():
        _script(fake / name, f"import sys\nsys.exit({message!r})\n")
    # The agents' own skills, which the chat's `/` lists (LeafGit's skills are under `@`).
    for folder, name, text in AGENT_SKILLS:
        skill = home / folder / name / "SKILL.md"
        skill.parent.mkdir(parents=True, exist_ok=True)
        skill.write_text(f"---\nname: {name}\ndescription: {text}\n---\n# {name}\n", "utf-8")
    (home / ".gitconfig").write_text(
        "[user]\n\tname = Matrix\n\temail = matrix@example.invalid\n"
        "[init]\n\tdefaultBranch = main\n"
        f'[url "{github}/"]\n\tinsteadOf = https://github.com/\n',
        encoding="utf-8",
    )
    library = str(REPO)
    if installed := os.environ.get("LEAFGIT_LIB"):
        # Without `bin/` and `lgit.py`: an installed LeafGit puts its real `overleaf` and
        # `notebooklm` first on PATH, where they would hide the fakes. qa/run_installed_qa.py
        # has those.
        library = str(base / "installed")
        if not Path(library).exists():
            without = shutil.ignore_patterns("bin", "lgit.py", "plugins", "__pycache__")
            shutil.copytree(installed, library, ignore=without)
    dead = "http://127.0.0.1:9"
    return {
        "HOME": str(home),
        "PATH": f"{fake}{os.pathsep}/usr/bin{os.pathsep}/bin",
        "PYTHONPATH": library,
        "LEAFGIT_CONFIG_DIR": str(base / "config"),
        "LEAFGIT_APP_DIR": str(base / "app"),
        "TMUX_TMPDIR": str(base / "tmux"),
        "QA_OVERLEAF": str(overleaf),
        "QA_GITHUB": str(github),
        "QA_NOTEBOOKS": str(notebooks),
        "GIT_CONFIG_NOSYSTEM": "1",
        "LANG": "C.UTF-8",
        "TERM": "xterm-256color",
        "COLUMNS": "200",
        "HTTP_PROXY": dead,
        "HTTPS_PROXY": dead,
        "http_proxy": dead,
        "https_proxy": dead,
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
    }
