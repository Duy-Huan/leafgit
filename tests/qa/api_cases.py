"""Web matrix without a browser: every route, WebSocket and MCP tool, success and refusal."""

from __future__ import annotations

import contextlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from collections.abc import Iterator
from dataclasses import asdict
from pathlib import Path
from typing import Any

import fake_code_server
import httpx
import sandbox
from cli_cases import NO, OK, Result, free_port
from sandbox import OL_ID, git, link_notebook, make_paper
from tiny_pdf import paper as pdf_paper
from websockets.sync.client import connect as ws_connect

REFUSALS = (400, 401, 403, 404, 405, 409, 413, 422, 502, 503, 504)


@contextlib.contextmanager
def web(base: Path, env: dict[str, str]) -> Iterator[tuple[str, Path]]:
    port, hits = free_port(), base / "hits.jsonl"
    log = (base / "web.log").open("w")
    proc = subprocess.Popen(
        [sys.executable, str(Path(__file__).with_name("qa_server.py")), str(port), str(hits)],
        env=env,
        cwd=base,
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(150):
            try:
                httpx.get(url, timeout=1, trust_env=False)
                break
            except httpx.HTTPError:
                time.sleep(0.2)
        yield url, hits
    finally:
        proc.terminate()
        proc.wait(20)
        subprocess.run(["tmux", "-L", "leafgit", "kill-server"], env=env, capture_output=True)


class Api:
    def __init__(self, url: str, base: Path, env: dict[str, str]) -> None:
        self.base, self.env, self.url = base, env, url
        self.http = httpx.Client(base_url=url, timeout=90, trust_env=False)
        self.results: list[Result] = []

    def call(
        self,
        method: str,
        path: str,
        want: str = OK,
        status: int | None = None,
        name: str = "",
        **kwargs: Any,
    ) -> Any:
        try:
            res = self.http.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            self.results.append(
                Result("route", f"{method} {path}", name or path, want, False, repr(exc))
            )
            return {}
        route = res.headers.get("x-qa-route", f"{method} {path}")
        if status is not None:
            good = res.status_code == status
        elif want == OK:
            good = res.status_code < 400
        else:
            good = res.status_code in REFUSALS
        label = name or f"{method} {path.split('?')[0]} -> {res.status_code}"
        detail = "" if good else f"{res.status_code} {res.text[:300]}"
        self.results.append(Result("route", route, label, want, good, detail))
        try:
            return res.json()
        except ValueError:
            return res.text

    def tool(self, tool_name: str, want: str = OK, says: str = "", **arguments: Any) -> Any:
        name = tool_name
        res = self.http.post("/api/mcp/call", json={"tool": name, "arguments": arguments})
        if want == OK:
            good = res.status_code == 200
        else:
            good = res.status_code in REFUSALS or (res.status_code == 200 and bool(says))
        good = good and says.lower() in res.text.lower()
        detail = "" if good else f"{res.status_code} {res.text[:300]}"
        shown = ", ".join(f"{k}={str(v)[:20]!r}" for k, v in arguments.items())
        self.results.append(Result("mcp-tool", name, f"{name}({shown})", want, good, detail))
        try:
            return res.json().get("result", {})
        except ValueError:
            return {}

    def check(self, item: str, name: str, good: bool, want: str = OK, detail: str = "") -> None:
        self.results.append(Result("route", item, name, want, good, "" if good else detail[:300]))


def reference_pdfs(api: Api, paper: Path) -> None:
    """`/api/refs`: from an uploaded PDF to a file in `.ref/`, without a network."""
    g = api.call
    pdfs = paper.parent.parent / "pdfs"
    entry = (
        "@misc{known2020, title={A Known Paper on Attention}, year={2020}, doi={10.1234/known.1}}\n"
    )
    (paper / "pdfs.bib").write_text(entry, encoding="utf-8")
    bib = "bib_file=pdfs.bib"

    def upload(path: Path, want: str = OK, name: str = "", query: str = bib) -> dict[str, Any]:
        files = {"file": (path.name, path.read_bytes(), "application/pdf")}
        return g("POST", f"/api/refs/draft?{query}", want, files=files, name=name)

    g("GET", f"/api/refs?{bib}")
    g("GET", "/api/refs?bib_file=../x.bib", NO)
    g("GET", "/api/refs?bib_file=main.tex", NO)
    known = pdf_paper(pdfs / "known.pdf", "A Known Paper on Attention", doi="10.1234/known.1")
    other = pdf_paper(pdfs / "other.pdf", "Unknown Work on Pruning")
    page = pdfs / "page.pdf"
    page.write_text("<html>Sign in</html>", encoding="utf-8")
    upload(page, NO, "a web page named .pdf")
    upload(known, NO, "a .bib outside the paper", "bib_file=../x.bib")
    draft = upload(known, name="the PDF of an entry")
    sure = draft.get("kind") == "attach" and draft.get("matched_citekey") == "known2020"
    api.check("POST /api/refs/draft", "finds the entry by its DOI", sure, detail=str(draft))
    body = {"temp_id": draft.get("temp_id", ""), "citekey": "known2020", "bib_file": "pdfs.bib"}
    g("POST", "/api/refs/commit", NO, json={**body, "citekey": "ghost"}, name="unknown key")
    g("POST", "/api/refs/commit", NO, json={**body, "temp_id": "../../x"}, name="a path as ID")
    g("POST", "/api/refs/commit", json=body)
    g("POST", "/api/refs/commit", NO, json=body, name="filed already")
    g("GET", "/api/refs/pdf?citekey=known2020")
    g("GET", "/api/refs/pdf?citekey=../../refs", NO)
    new = upload(other, name="a paper the .bib does not have")
    raw = "@misc{kim2025, title={Unknown Work on Pruning}, author={Kim, A}, year={2025}}"
    parsed = g("POST", "/api/refs/parse", json={"bibtex": raw, "bib_file": "pdfs.bib"})
    api.check("POST /api/refs/parse", "a free key", parsed.get("key_taken") is False)
    g("POST", "/api/refs/parse", NO, json={"bibtex": "@misc{broken"})
    filed = {"temp_id": new.get("temp_id", ""), "citekey": "kim2025", "bibtex": raw}
    g("POST", "/api/refs/commit", json={**filed, "bib_file": "pdfs.bib"}, name="a new entry")
    text = (paper / "pdfs.bib").read_text(encoding="utf-8")
    api.check("POST /api/refs/commit", "writes the entry", "kim2025" in text, detail=text)
    pdf_paper(paper / ".ref" / "inbox" / "mine.pdf", "Another Unknown Work")
    waiting = g("POST", "/api/refs/draft-waiting", json={"name": "mine.pdf"})
    g("POST", "/api/refs/draft-waiting", NO, json={"name": "../index.json"})
    g("DELETE", f"/api/refs/draft/{waiting.get('temp_id')}")
    g("DELETE", "/api/refs/pdf?citekey=known2020")
    g("DELETE", "/api/refs/pdf?citekey=known2020", NO)
    g("POST", "/api/refs/pull", json={"bib_file": "pdfs.bib"}, name="pull without a network")
    g("POST", "/api/refs/pull", NO, json={"bib_file": "../x.bib"})
    g("POST", "/api/refs/stop/pull")
    g("POST", "/api/refs/stop/ghost", NO)
    g("POST", "/api/refs/sync", NO, json={}, name="sync without a notebook")
    g("POST", "/api/refs/link", NO, json={"source_id": "x", "citekey": "ghost"})
    source = {"source_id": "ghost", "citekey": "kim2025", "bib_file": "pdfs.bib"}
    g("POST", "/api/refs/link", NO, json=source, name="link a source that is gone")
    status = git(paper, "status", "--short")
    api.check("POST /api/refs/commit", ".ref/ never shows up in Git", ".ref" not in status)
    (paper / "pdfs.bib").unlink()


def checked_claims(api: Api, paper: Path) -> None:
    """Sentences that their paper does not support, over HTTP and for agents over MCP."""
    g, tool, main = api.call, api.tool, paper / "main.tex"
    good = main.read_text(encoding="utf-8")
    signed_in = paper.parent.parent / "notebooks" / "signed-in"
    g("GET", "/api/refs/claims")
    g("GET", "/api/refs/claims?bib_file=../x.bib", NO)
    g("POST", "/api/refs/claims/check", NO, json={}, name="check without a notebook")
    g("POST", "/api/refs/claims/accept", NO, json={"id": "vaswani2017:x", "reason": "Mine"})
    tool("ref_search", query="91.2 percent accuracy", says="degraded")
    tool("ref_check", says="not in NotebookLM")
    link_notebook(paper, vaswani2017="src-1")
    signed_in.touch()
    wrong = "A wrong claim~\\cite{vaswani2017}.\n\\end{document}"
    main.write_text(good.replace("\\end{document}", wrong), encoding="utf-8")
    g("POST", "/api/refs/claims/check", json={}, name="check the paper")
    for _ in range(100):
        if not g("GET", "/api/refs")["jobs"]["check"]["running"]:
            break
        time.sleep(0.1)
    state = g("GET", "/api/refs/claims", name="after the check")
    blocked = [f for f in state.get("findings", []) if f["blocks"]]
    fair = state.get("ok") == 1 and len(blocked) == 1 and blocked[0]["file"] == "main.tex"
    api.check("GET /api/refs/claims", "finds the wrong sentence only", fair, detail=str(state))
    tool("ref_check", says="problems")
    tool("ref_check", file="main.tex", says="The number is 91.2")
    tool("ref_check", text="Fine~\\cite{vaswani2017}.", says='"ok":1')
    copied = "Here the signal passes nine small gates in a row before it reaches the reader"
    tool("ref_check", text=f"{copied}~\\cite{{vaswani2017}}.", says='"verdict":"copied"')
    aside = f"Gates are common~\\cite{{vaswani2017}}. {copied}."
    tool("ref_check", text=aside, says='"verdict":"copied"')
    tool("ref_check", NO, text="x", file="main.tex", says="not both")
    tool("ref_check", NO, file="../../x.tex", says="Not a .tex file")
    tool("orchestra_get_stage_prompt", NO, stage="writing", says="Literature step is not done")
    tool("ref_query", cite_keys=["vaswani2017"], question="How good?", each=True, says="answers")
    tool("ref_search", NO, query=" ", says="what to look for")
    tool("notebooklm_query", says="Which paper is the most accurate?")
    talk = {"question": "Is it fair?", "cite_keys": ["vaswani2017"]}
    said = tool("notebooklm_query", **talk, says="Paper 1 says so [vaswani2017]")
    tool("notebooklm_query", question="Why?", after=said.get("id", ""), says="[vaswani2017]")
    tool("notebooklm_query", NO, question="Why?", after="gone", says="to go on from")
    tool("notebooklm_query", NO, question="Why?", cite_keys=["ghost"], says="Not in refs.bib")
    word = {"id": blocked[0]["id"] if blocked else "none", "reason": "Table 2 says so"}
    g("POST", "/api/refs/claims/accept", json=word, name="the author keeps the sentence")
    tool("orchestra_get_stage_prompt", stage="writing", says="Step 4")
    undo = g(
        "POST", "/api/refs/claims/accept", json={**word, "reason": ""}, name="and takes it back"
    )
    api.check("POST /api/refs/claims/accept", "is undone", undo.get("accepted") == "")
    g("POST", "/api/refs/stop/check")
    signed_in.unlink()
    main.write_text(good, encoding="utf-8")
    shutil.rmtree(paper / ".paper_materials" / "claim_checks")
    (paper / ".paper_materials" / "notebooklm_config.json").unlink()
    g("POST", "/api/orchestra/reset", name="after the gate")


def _settled(g: Any) -> dict[str, Any]:
    """The state of the background open-project job once it has stopped."""
    state: dict[str, Any] = {}
    for _ in range(100):
        state = g.http.get("/api/host/open-project").json()
        if state.get("state") not in ("pending", "running", "waiting"):
            break
        time.sleep(0.1)
    return state


def setup_paper(base: Path) -> Path:
    paper = make_paper(base / "papers" / "matrix")
    (paper / "figure.txt").write_text("figure\n", encoding="utf-8")
    git(paper, "add", "-A")
    git(paper, "commit", "-qm", "figure")
    git(paper, "branch", "side")
    memory = paper / ".agents" / "memory"
    memory.mkdir(parents=True)
    (memory / "DECISIONS.md").write_text("## 2026-12-01 Use booktabs\nVenue rule.\n", "utf-8")
    return paper


def conflict_cases(api: Api, paper: Path) -> None:
    """Both sides change the end of main.tex, then the author picks both."""
    g, base = api.call, api.base
    remote = base / "overleaf" / OL_ID / "main.tex"
    g("POST", "/api/sync/3way", json={"push_github": False}, name="sync before the conflict")
    for path, who in ((paper / "main.tex", "mine"), (remote, "theirs")):
        path.write_text(path.read_text(encoding="utf-8") + f"% {who}\n", encoding="utf-8")
    report = g("POST", "/api/sync/3way", json={"push_github": False}, name="sync that conflicts")
    api.check("POST /api/sync/3way", "names the conflict", report.get("status") == "conflict")
    found = g("GET", "/api/conflicts")
    g("GET", "/api/conflicts?source=svn", NO, status=422)
    hunks = [s for f in found["files"] for s in f["segments"] if s["type"] == "hunk"]
    body = {
        "source": "overleaf",
        "token": found["token"],
        "choices": {h["id"]: {"take": "local-remote"} for h in hunks},
    }
    g("POST", "/api/conflicts/preview", json=body)
    g("POST", "/api/conflicts/preview", NO, json={**body, "token": "old"})
    g("POST", "/api/conflicts/apply", NO, json={**body, "token": "old"}, name="apply: moved")
    g("POST", "/api/conflicts/apply", NO, json={**body, "choices": {}}, name="apply: open hunk")
    g("POST", "/api/conflicts/apply", json=body)
    text = remote.read_text(encoding="utf-8")
    kept = "% mine" in text and "% theirs" in text
    api.check("POST /api/conflicts/apply", "both versions reach Overleaf", kept, detail=text)


def cases(api: Api, paper: Path) -> None:
    g, tool, base = api.call, api.tool, api.base
    # Pages and projects
    g("GET", "/")
    g("GET", "/api/projects")
    g("GET", "/api/git/status", NO, name="no active project yet")
    g("POST", "/api/projects", json={"name": "matrix", "local_path": str(paper)})
    g("POST", "/api/projects", NO, json={"name": "matrix", "local_path": str(paper)})
    g("POST", "/api/projects", NO, json={"name": "x", "local_path": str(base / "nowhere")})
    other = make_paper(base / "papers" / "other")
    g("POST", "/api/projects", json={"name": "other", "local_path": str(other)})
    g("POST", "/api/projects/matrix/activate")
    g("POST", "/api/projects/ghost/activate", NO)
    g("GET", "/api/templates")
    new = {"name": "from-api", "parent": str(base / "papers"), "template": "article"}
    g("POST", "/api/projects/new", json=new)
    g("POST", "/api/projects/new", NO, json=new)
    g("POST", "/api/projects/new", NO, json={**new, "name": "x2", "template": "novel"})
    zipped = io.BytesIO()
    with zipfile.ZipFile(zipped, "w") as zf:
        zf.writestr("main.tex", "\\documentclass{article}\n")
    form = {"name": "from-zip", "parent": str(base / "papers")}
    upload = {"file": ("t.zip", zipped.getvalue(), "application/zip")}
    g("POST", "/api/projects/new-zip", data=form, files=upload)
    g("POST", "/api/projects/new-zip", NO, data=form, files=upload)
    bad = {"file": ("t.zip", b"not a zip", "application/zip")}
    g("POST", "/api/projects/new-zip", NO, data={**form, "name": "x3"}, files=bad)
    g("DELETE", "/api/projects/from-zip")
    # Online remotes (fake GitHub and Overleaf; NotebookLM signed out: the step fails)
    g("GET", "/api/remotes/options")
    steps = "/api/projects/from-api/remotes"
    g("POST", f"{steps}/github", NO, json={"mode": "create"})  # not ticked
    ticked = {"mode": "create", "confirm": True}
    g("POST", f"{steps}/github", json={**ticked, "visibility": "private"})
    g("POST", f"{steps}/overleaf", json=ticked)
    g("POST", f"{steps}/notebooklm", json=ticked, name="remotes: NotebookLM signed out")
    g("GET", steps)
    seen = "/api/projects/from-api/visibility"
    g("GET", f"{seen}?refresh=1")
    g("POST", f"{seen}/private", NO, json={})
    g("POST", f"{seen}/private", NO, json={"confirm": True})  # it is private already
    g("GET", "/api/projects/ghost/visibility", NO)
    g("GET", "/api/projects/ghost/remotes", NO)
    ghost = {"mode": "existing", "value": "matrix/x"}
    g("POST", "/api/projects/ghost/remotes/github", NO, json=ghost)
    cloned = {"name": "from-gh", "parent": str(base / "papers"), "github_repo": "matrix/from-api"}
    g("POST", "/api/projects/new", json=cloned)
    g("DELETE", "/api/projects/from-gh")
    g("POST", "/api/projects/matrix/activate")
    g("DELETE", "/api/projects/from-api")
    g("DELETE", "/api/projects/ghost", NO)
    # Track A: Project Lifecycle (browse, import local/GitHub, import jobs, delete-check, delete)
    g("GET", f"/api/fs/browse?path={base / 'papers'}")
    g("GET", "/api/fs/browse?path=relative", NO)
    plain_imp = base / "papers" / "plain-imp"
    plain_imp.mkdir(parents=True)
    (plain_imp / "paper.tex").write_text("\\documentclass{article}\n", encoding="utf-8")
    g(
        "POST",
        "/api/projects/import/local",
        NO,
        json={"path": str(plain_imp), "init_git_if_missing": False},
    )
    g(
        "POST",
        "/api/projects/import/local",
        json={"path": str(plain_imp), "init_git_if_missing": True, "project_name": "plain-imp"},
    )
    g("POST", "/api/projects/import/local", NO, json={"path": str(plain_imp)})
    g("GET", "/api/github/repos")
    g("POST", "/api/projects/import/github", NO, json={"repo_url": "not-a-url"})
    gh_imp_dest = base / "papers" / "gh-imp-dest"
    r_gh = g(
        "POST",
        "/api/projects/import/github",
        status=202,
        json={
            "repo_url": "https://github.com/matrix/from-api.git",
            "target_dir": str(gh_imp_dest),
            "project_name": "gh-imp",
        },
    )
    jid = r_gh["import_job_id"]
    for _ in range(80):
        polled = g("GET", f"/api/import-jobs/{jid}")
        if polled["status"] != "running":
            break
        time.sleep(0.05)
    g("GET", "/api/import-jobs/missing", NO)
    g("DELETE", f"/api/import-jobs/{jid}")
    g("DELETE", "/api/import-jobs/missing", NO)
    g("GET", "/api/projects/plain-imp/delete-check")
    g("GET", "/api/projects/ghost/delete-check", NO)
    g("DELETE", "/api/projects/plain-imp?mode=bad", NO)
    g("DELETE", "/api/projects/plain-imp?mode=unregister")
    g(
        "POST",
        "/api/projects/import/local",
        json={"path": str(plain_imp), "project_name": "plain-imp"},
    )
    g("DELETE", "/api/projects/plain-imp?mode=trash")
    g("DELETE", "/api/projects/gh-imp?mode=permanent")
    g("POST", "/api/projects/matrix/activate")
    g("GET", "/api/system/info")
    g("GET", "/api/system/node")
    g("POST", "/api/system/node", json={"device_name": "box", "node_role": "primary"})
    g("POST", "/api/system/node", NO, json={"node_role": "king"})
    g("GET", "/api/system/update")
    g("POST", "/api/system/update/check", name="update check without network")
    g("GET", "/api/host/status")
    g("GET", "/api/host/folders")
    g("GET", f"/api/host/folders?path={base / 'nowhere'}", NO)
    g("GET", f"/api/host/folders?path={base}&files=pdf", name="folders and PDF files")
    g("GET", "/api/host/folders?files=key", NO)
    g("GET", "/api/host/open-project")
    g("POST", "/api/host/open-project", json={"path": str(other), "name": "opened"})
    _settled(api)
    g("POST", "/api/host/open-project", status=202, json={"path": str(base / "nowhere")})
    state = _settled(api)
    api.check(
        "POST /api/host/open-project",
        "a folder that does not exist ends in an error",
        state.get("state") == "error",
        detail=str(state),
    )

    # Files
    g("GET", "/api/files")
    g("POST", "/api/files", json={"path": "sections/a.tex", "kind": "file"})
    g("POST", "/api/files", NO, json={"path": "../escape.tex", "kind": "file"})
    g("POST", "/api/files", NO, json={"path": ".git/hooks/pre-commit", "kind": "file"})
    g("PUT", "/api/files/content", json={"path": "sections/a.tex", "content": "hello\n"})
    g("PUT", "/api/files/content", NO, json={"path": "../x", "content": ""})
    g("GET", "/api/files/content?path=sections/a.tex")
    g("GET", "/api/files/content?path=../../etc/passwd", NO)
    g("PATCH", "/api/files", json={"path": "sections/a.tex", "new_path": "sections/b.tex"})
    g("PATCH", "/api/files", NO, json={"path": "ghost.tex", "new_path": "c.tex"})
    g("POST", "/api/files/upload?folder=images", files={"file": ("p.png", b"\x89PNG", "image/png")})
    g("POST", "/api/files/upload?folder=images", NO, files={"file": ("p.png", b"x", "image/png")})
    g(
        "POST",
        "/api/files/upload?folder=images&overwrite=true",
        files={"file": ("p.png", b"y", "image/png")},
    )
    g("POST", "/api/files/upload?folder=../..", NO, files={"file": ("p", b"x", "text/plain")})
    g("GET", "/api/files/download?path=images/p.png")
    g("GET", "/api/files/download?path=ghost", NO)
    g("GET", "/api/files/raw?path=images/p.png")
    g("GET", "/api/files/raw?path=ghost", NO)
    g("DELETE", "/api/files?path=sections/b.tex")
    g("DELETE", "/api/files?path=ghost", NO)
    g("POST", "/api/search/grep", json={"query": "Attention"})
    g("POST", "/api/search/grep", NO, json={"query": "(", "regex": True})
    g("POST", "/api/search/replace", json={"query": "study", "replacement": "examine"})
    g("POST", "/api/search/replace", NO, json={"query": "", "replacement": "x"})

    # TikZ blocks and preview
    tikz_doc = "\\begin{tikzpicture}\\draw (0,0)--(1,1);\\end{tikzpicture}"
    g("POST", "/api/tikz/blocks", json={"text": tikz_doc})
    g("POST", "/api/tikz/blocks", NO, json={})
    g("POST", "/api/tikz/render", json={"code": tikz_doc, "text": "", "dpi": 60})
    g(
        "POST",
        "/api/tikz/render",
        json={"code": "\\undefinedmacro"},
        name="a broken block is reported",
    )
    g("POST", "/api/tikz/render", NO, json={})

    # Compile and Git
    g("GET", "/api/pdf", NO, name="no PDF before the first compile")
    g("POST", "/api/compile", json={})
    g("POST", "/api/compile", NO, json={"engine": "word"})
    g("POST", "/api/clean")
    g("POST", "/api/compile", json={"clean": True})
    g("POST", "/api/spelling", json={"file": "main.tex", "text": "a reciever"})
    g("POST", "/api/spelling/words", json={"word": "reciever"})
    g("POST", "/api/spelling/words", NO, json={"word": "two words"})
    g("GET", "/api/project/language?project=ghost", NO)
    form = {"name": "from-ol", "overleaf_id": OL_ID}
    g("POST", "/api/templates", data=form)
    g("POST", "/api/templates", NO, data=form)
    g("DELETE", "/api/templates/from-ol")
    g("DELETE", "/api/templates/article", NO)
    g("GET", "/api/compile/options")
    g("POST", "/api/compile/options", json={"highlight": True})
    g("POST", "/api/compile", json={})
    g("POST", "/api/compile/options", json={"highlight": False})
    g("POST", "/api/compile/options", NO, json={})
    g("GET", "/api/latex/outline")
    g("GET", "/api/latex/problems")
    g("GET", "/api/help")
    g("GET", "/api/guide")
    g("GET", "/api/git/tree?limit=5")
    g("GET", "/api/git/tree?limit=0", NO)
    g("GET", "/api/project/language")
    g("PUT", "/api/project/language", json={"language": "en"})
    g("PUT", "/api/project/language", NO, json={"language": "fr"})
    g("GET", "/api/latex/wordcount")
    g("GET", "/api/latex/completions")
    g("POST", "/api/ai/suggest", json={"provider": "claude", "before": "We show"})
    g("POST", "/api/ai/suggest", NO, json={"before": "x" * 2001})
    g("POST", "/api/ai/suggest/cancel")
    g("POST", "/api/latex/lint", json={"file": "main.tex", "text": "a}"})
    g("POST", "/api/latex/lint", NO, json={"file": "main.tex"})
    g("POST", "/api/latex/synctex-forward", json={"file": "main.tex", "line": 6})
    g("POST", "/api/latex/synctex-forward", NO, json={"line": 6})
    g("GET", "/api/pdf")
    g("GET", "/api/export-zip")
    g("GET", "/api/git/status")
    g("GET", "/api/git/tree")
    g("GET", "/api/ide/diff?path=main.tex")
    diff = g("GET", "/api/ide/diff?path=main.tex")
    hunks = diff.get("hunks") or [{}]
    hunk = str(hunks[0].get("hunk_id") or hunks[0].get("id") or "none")
    g("GET", "/api/ide/diff?path=../x", NO)
    g("POST", "/api/ide/diff/revert-hunk", json={"path": "main.tex", "hunk_id": hunk})
    g("POST", "/api/ide/diff/revert-hunk", NO, json={"path": "main.tex", "hunk_id": "none"})
    g("POST", "/api/git/commit", json={"message": "matrix", "push": False})
    g("POST", "/api/git/commit", NO, json={"message": ""})
    g("POST", "/api/git/commit", NO, json={"message": "x", "paths": []})
    g("POST", "/api/git/push", NO, name="push without an origin")
    git(paper.parent, "init", "--bare", "-q", "apiremote.git")
    git(paper, "remote", "add", "origin", str(paper.parent / "apiremote.git"))
    g("POST", "/api/git/commit", json={"message": "and push", "push": True})
    g("POST", "/api/git/push", name="push with nothing new")
    g("POST", "/api/git/fetch")
    g("POST", "/api/versions", json={"name": "v-api", "message": "matrix"})
    g("POST", "/api/versions", NO, json={"name": "v-api"})
    g("GET", "/api/versions")
    g("POST", "/api/versions/fetch")
    g("GET", "/api/versions/v-api/changes")
    g("GET", "/api/versions/v9/changes", NO)
    g("POST", "/api/versions/v9/restore", NO)
    g("POST", "/api/versions/v9/release", NO)
    g("GET", "/api/account")
    g("POST", "/api/account/sync", NO)
    g("POST", "/api/account/setup", NO, json={})
    g("POST", "/api/account/setup", json={"confirm": True})
    g("POST", "/api/account/sync")
    g("POST", "/api/account/clone", NO, json={"name": "../bad", "github": "me/x"})
    g("POST", "/api/account/off")
    g("GET", "/api/project/config")
    g("POST", "/api/project/config", json={"action": "keep"})
    g("POST", "/api/project/config", NO, json={"action": "other"})
    g("POST", "/api/git/pull")
    git(paper, "remote", "remove", "origin")
    g("POST", "/api/git/pull", NO, name="pull without an origin")
    sha = git(paper, "rev-parse", "HEAD")
    g("GET", f"/api/git/commit/{sha}/diff")
    g("GET", "/api/git/commit/zzzz/diff", NO)
    g("GET", "/api/git/worktrees")
    g("GET", "/api/git/file-freshness?path=main.tex")
    g("GET", "/api/git/file-freshness?path=../x", name="outside path: compared as text only")
    g("GET", "/api/git/worktree-diff?branch=side")
    g("GET", "/api/git/worktree-diff?branch=--evil", NO)
    g("POST", "/api/git/merge-branch", json={"branch": "side"})
    g("POST", "/api/git/merge-branch", NO, json={"branch": "ghost"})

    # VS Code extension: files at a ref, changes, history, branches, GitHub, the package
    g("GET", "/api/scm/files?ref=HEAD")
    g("GET", "/api/scm/files?ref=--evil", NO)
    g("GET", "/api/scm/file?path=main.tex&ref=HEAD")
    g("GET", "/api/scm/file?path=main.tex&ref=WORKTREE")
    g("GET", "/api/scm/file?path=../x&ref=HEAD", NO)
    g("GET", "/api/scm/changes")
    g("GET", "/api/scm/branches")
    g("GET", "/api/scm/history?limit=5")
    g("GET", "/api/scm/history?path=../x", NO)
    g("GET", f"/api/scm/commit?ref={sha}")
    g("GET", "/api/scm/commit?ref=ghost", NO)
    g("POST", "/api/scm/branches/switch", json={"name": "side"})
    g("POST", "/api/scm/branches/switch", json={"name": "main"})
    g("POST", "/api/scm/branches/switch", NO, json={"name": "ghost"})
    g("POST", "/api/scm/branches", json={"name": "scm-idea"})
    g("POST", "/api/scm/branches/switch", json={"name": "main"}, name="back to main")
    g("POST", "/api/scm/branches", NO, json={"name": "-x"})
    g("GET", "/api/github/repo", NO, name="no GitHub origin")
    git(paper, "remote", "add", "origin", "https://github.com/matrix/paper.git")
    g("GET", "/api/github/repo")
    g("GET", "/api/github/issues")
    g("GET", "/api/github/issues?state=bogus", NO)
    g("GET", "/api/github/issues/1")
    g("POST", "/api/github/issues", json={"title": "Question", "body": "b"})
    g("POST", "/api/github/issues", NO, json={"title": " "})
    g("GET", "/api/github/pulls")
    g("GET", "/api/github/pulls/1")
    g("POST", "/api/github/pulls", json={"title": "T", "head": "side", "base": "main"})
    g("POST", "/api/github/pulls", NO, json={"title": "T", "head": "--web", "base": "main"})
    git(paper, "remote", "remove", "origin")
    g("GET", "/api/vscode/info")
    g("GET", "/api/vscode/extension.vsix")

    # Accounts, links, Overleaf and sync
    g("GET", "/api/auth/status")
    g("POST", "/api/auth/test")
    g("POST", "/api/auth/overleaf", json={"cookie": "overleaf_session2=good"})
    g("POST", "/api/auth/overleaf", NO, json={"cookie": "overleaf_session2=bad"})
    g("POST", "/api/overleaf/login", json={"cookie": "overleaf_session2=good"})
    g("POST", "/api/overleaf/login", NO, json={"cookie": "overleaf_session2=bad"})
    g("POST", "/api/auth/browser-login", NO, json={"provider": "dropbox"})
    g("POST", "/api/auth/browser-login", NO, json={"provider": "overleaf"}, name="no desktop")
    g("GET", "/api/auth/browser-login/overleaf")
    g("GET", "/api/auth/browser-login/dropbox", NO)
    g("DELETE", "/api/auth/github")
    g("GET", "/api/links/overleaf")
    g("GET", "/api/links/dropbox", NO)
    g("POST", "/api/links/overleaf", NO, json={"remote_id": "c" * 24})
    g("POST", "/api/links/overleaf", json={"remote_id": OL_ID})
    g("GET", "/api/overleaf/parity")
    g("POST", "/api/sync/3way", json={"dry_run": True, "push_github": False})
    g("POST", "/api/sync/3way", json={"push_github": False})
    g("POST", "/api/overleaf/pull", json={})
    g("POST", "/api/overleaf/push")
    signed_out = base / "overleaf" / "signed-out"
    signed_out.touch()
    for path, body in (
        ("/api/overleaf/pull", {}),
        ("/api/overleaf/push", None),
        ("/api/sync/3way", {"push_github": False}),
    ):
        said = g("POST", path, NO, json=body, name=f"{path} with an expired session")
        api.check(
            f"POST {path}", f"{path}: names the sign-in", "sign" in str(said).lower(), NO, str(said)
        )
    g("GET", "/api/overleaf/parity", NO, name="parity with an expired session")
    signed_out.unlink()
    conflict_cases(api, paper)
    g("GET", "/api/daemon/status")
    g("POST", "/api/daemon/start", json={"interval_seconds": 3600, "push_github": False})
    g("POST", "/api/daemon/stop")
    g("POST", "/api/daemon/start", NO, json={"interval_seconds": -1})
    g("DELETE", "/api/links/overleaf/lock")
    g("DELETE", "/api/links/dropbox/lock", NO)

    # Bibliography, materials, orchestra, skills, reviews
    g("GET", "/api/bib")
    g("GET", "/api/bib?bib_file=../x.bib", NO)
    g("GET", "/api/bib/verify")
    g("GET", "/api/bib/verify?bib_file=ghost.bib", name="reports the missing .bib")
    g("POST", "/api/bib/enrich", name="enrich without network")
    g("POST", "/api/bib/enrich?bib_file=../x", NO)
    for key, label, why in (
        ("vaswani2017", "read without network", "could not be reached"),
        ("ghost", "read an unknown key", "is not in"),
    ):
        said = g("GET", f"/api/bib/{key}/read", name=label)
        api.check("GET /api/bib/{cite_key}/read", f"{label}: says why", why in str(said), NO)
    g("POST", "/api/bib/search", NO, json={"query": "attention"}, name="search without network")
    entry = "@article{doe2020, title={T}, author={Doe}, year={2020}}"
    g("POST", "/api/bib/add", json={"raw_bibtex": entry})
    g("POST", "/api/bib/add", NO, json={"raw_bibtex": "not bibtex"})
    g("POST", "/api/bib/normalize", json={"sync_scholar": False})
    g("POST", "/api/bib/normalize", NO, json={"bib_file": "../x", "sync_scholar": False})
    pasted = "@article{doe2020, title={t}, author={Doe, J}, booktitle={X}, year={2020}}"
    g("POST", "/api/bib/paste", json={"raw_bibtex": pasted}, name="Scholar BibTeX replaces")
    g("POST", "/api/bib/paste", NO, json={"raw_bibtex": "not bibtex"})
    g("GET", "/api/bib/sync-cites")
    g("GET", "/api/bib/sync-cites?bib_file=../x.bib", NO)
    g("POST", "/api/bib/sync-cites", json={})
    g("POST", "/api/bib/sync-cites", NO, json={"mapping": {"a": "not-in-bib"}})
    g("DELETE", "/api/bib/doe2020")
    g("DELETE", "/api/bib/doe2020", NO)
    # A .bib locked against AI agents: the author's own screens keep working
    g("POST", "/api/bib/lock", json={"bib_file": "refs.bib", "locked": True})
    g("POST", "/api/bib/lock", NO, json={"bib_file": "ghost.bib", "locked": True})
    g("POST", "/api/bib/lock", NO, json={"bib_file": "../x.bib", "locked": True})
    shown = g("GET", "/api/bib")
    api.check(
        "GET /api/bib", "says refs.bib is locked", shown.get("locked") is True, OK, str(shown)
    )
    tree = g("GET", "/api/files")
    api.check(
        "GET /api/files", "lists the locked files", "refs.bib" in tree.get("locked_files", [])
    )
    edit = {"file_path": "refs.bib", "start_line": 1, "end_line": 1, "instruction": "x"}
    said = g(
        "POST", "/api/ide/scoped-edit/request", NO, json=edit, name="Edit with AI on a locked .bib"
    )
    api.check(
        "POST /api/ide/scoped-edit/request",
        "Edit with AI says the file is locked",
        "locked by the author" in str(said),
        NO,
        str(said),
    )
    g(
        "POST",
        "/api/bib/normalize",
        json={"sync_scholar": False},
        name="the author can still normalize",
    )
    g("POST", "/api/bib/lock", json={"bib_file": "refs.bib", "locked": False})
    reference_pdfs(api, paper)
    checked_claims(api, paper)
    g("POST", "/api/materials/text", json={"kind": "idea", "name": "i.md", "content": "idea"})
    g("POST", "/api/materials/text", NO, json={"kind": "nonsense", "name": "i.md", "content": ""})
    g(
        "POST",
        "/api/materials/upload?kind=experiment",
        files={"file": ("e.csv", b"a,1", "text/csv")},
    )
    g("POST", "/api/materials/upload?kind=nonsense", NO, files={"file": ("e", b"1", "text/csv")})
    g("GET", "/api/materials")
    g("GET", "/api/materials?kind=nonsense", NO)
    g("GET", "/api/materials/content?kind=idea&name=i.md")
    g("GET", "/api/materials/content?kind=idea&name=../x", NO)
    g("DELETE", "/api/materials/idea/i.md", NO, name="a wrong name must not delete the idea")
    g("DELETE", "/api/materials/experiment/e.csv")
    g("DELETE", "/api/materials/experiment/e.csv", NO)
    g("GET", "/api/orchestra/status")
    g(
        "POST",
        "/api/orchestra/outline",
        json={"sections": [{"title": "Intro"}]},
        name="save outline",
    )
    g(
        "POST",
        "/api/orchestra/outline",
        NO,
        content=b"not json",
        headers={"content-type": "application/json"},
    )
    g("POST", "/api/orchestra/review", json={"verdict": "improvement", "feedback": "ok"})
    g("POST", "/api/orchestra/review", NO, json={"verdict": "maybe", "feedback": ""})
    g("POST", "/api/orchestra/reset")
    g("GET", "/api/skills")
    # The agent's own skills for the chat's `/` (MN01): each agent its folders, no LeafGit skill
    for agent, own in (
        ("claude", "academic-prose-guard"),
        ("codex", "codex-review-helper"),
        ("agy", "agy-figure-helper"),
        ("ollama", ""),
    ):
        got = g("GET", f"/api/agent/skills?agent={agent}")
        names = [s.get("name") for s in got.get("skills", [])] if isinstance(got, dict) else []
        mine = own in names if own else names == []
        api.check(
            "GET /api/agent/skills",
            f"{agent} lists its own skills, none of LeafGit's",
            mine and not any(str(n).startswith("ieee-") for n in names),
            detail=str(got)[:300],
        )
    g("GET", "/api/agent/skills?agent=gpt", NO)
    g("PUT", "/api/skills/mine", json={"content": "# Mine"})
    g("PUT", "/api/skills/bad..name", NO, json={"content": "x"})
    g("GET", "/api/skills/mine")
    g("GET", "/api/skills/ghost", NO)
    g("DELETE", "/api/skills/mine")
    g("DELETE", "/api/skills/mine", NO)
    files = "/api/skill-files"
    made = g("POST", f"{files}/skill", json={"name": "abc", "folder": "w", "description": "D"})
    g("POST", f"{files}/skill", NO, json={"name": "abc", "folder": "w"})
    g("POST", f"{files}/skill", NO, json={"name": "ieee_conference"})
    g("POST", f"{files}/folder", json={"path": "later"})
    g("POST", f"{files}/folder", NO, json={"path": "../later"})
    g("GET", f"{files}?path=skills/w/abc/SKILL.md")
    g("GET", f"{files}?path=../refs.bib", NO)
    edit = {"path": "skills/w/abc/SKILL.md", "content": "# A", "expected": made.get("hash", "")}
    g("PUT", files, json=edit)
    g("PUT", files, NO, json=edit)  # the file is no longer the one that was opened
    g("POST", f"{files}/move", json={"path": "skills/w/abc", "new_path": "skills/w/xyz"})
    g("POST", f"{files}/move", NO, json={"path": "skills/w/abc", "new_path": "skills/w/x"})
    g("GET", f"{files}/deletion?path=skills/w", NO)
    g("GET", f"{files}/deletion?path=skills/w/xyz")
    g("POST", f"{files}/delete", NO, json={"path": "skills/w/xyz", "files": []})
    g("POST", f"{files}/delete", json={"path": "skills/w/xyz", "files": ["skills/w/xyz/SKILL.md"]})
    review = "# Reviewer 1\n1. Fix the wording of the introduction.\n"
    g("POST", "/api/reviews", json={"name": "r1.md", "content": review})
    g("POST", "/api/reviews", NO, json={"name": "../r.md", "content": "x"})
    g("POST", "/api/reviews/upload", files={"files": ("r2.md", review.encode(), "text/markdown")})
    g(
        "POST",
        "/api/reviews/upload",
        files={"files": ("r.exe", b"x", "application/x-exe")},
        name="another extension is stored as .md text",
    )
    g("GET", "/api/reviews")
    parsed = g("POST", "/api/reviews/r1.md/parse")
    g("POST", "/api/reviews/ghost.md/parse", NO)
    g("GET", "/api/reviews/r1.md/matrix")
    g("GET", "/api/reviews/ghost.md/matrix", NO)
    item_id = str((parsed.get("rows") or [{}])[0].get("item_id", "R1-C1"))
    g("GET", "/api/skills/suggest")
    wish = {"prompt": "draw a diagram of the system"}
    off = g("POST", "/api/skills/auto", json=wish)
    assert off == {"on": False, "skills": []}, off
    g("PUT", "/api/settings/ai", json={"skill_auto": True})
    on = g("POST", "/api/skills/auto", json=wish)
    assert on["on"] and on["skills"][0]["id"] == "ieee-tikz-design-system", on
    g("PUT", "/api/settings/ai", json={"skill_auto": False})
    g("GET", "/api/skills/suggest?worktree=wt-outline")
    g("GET", "/api/skills/ieee_conference")
    g("POST", "/api/reviews/r1.md/auto-fix", NO, json={"item_id": item_id, "provider": "claude"})
    item = {"review_file": "r1.md", "item_id": item_id}
    tool("review_check", says="Nobody has read this comment")
    tool("update_review_item", NO, **item, severity="Huge", says="Invalid severity")
    tool("update_review_item", NO, **item, changes=["Not there"], says="not in the paper")
    plan = {"action_type": "text_edit", "severity": "Major", "concern": "Unclear"}
    tool("update_review_item", **item, **plan, says='"needs_approval":true')
    g("GET", "/api/reviews/r1.md/check")
    g("GET", "/api/reviews/ghost.md/check", NO)
    g("POST", "/api/reviews/r1.md/auto-fix", NO, json={"item_id": item_id}, name="not agreed yet")
    g("POST", "/api/reviews/r1.md/approve", NO, json={"item_ids": ["NOPE"]})
    g("POST", "/api/reviews/ghost.md/approve", NO, json={})
    g("POST", "/api/reviews/r1.md/approve", json={"note": "Keep it short"})
    g("PATCH", f"/api/reviews/r1.md/items/{item_id}", NO, json={"target_location": "none.tex:L1"})
    g("PATCH", "/api/reviews/r1.md/items/NOPE", NO, json={"target_location": "main.tex:L1"})
    g("PATCH", f"/api/reviews/r1.md/items/{item_id}", json={"target_location": "main.tex:L1"})
    g("POST", "/api/reviews/r1.md/auto-fix", json={"item_id": item_id, "provider": "claude"})
    g("POST", "/api/reviews/ghost.md/auto-fix", NO, json={})
    g("POST", "/api/reviews/link-diff", json={"review_file": "r1.md", "item_id": item_id})
    asks = [{"ask": "Fix the wording", "answered_by": "words that are nowhere in the paper"}]
    tool("resolve_review_item", **item, asks=asks, says='"closed":false')
    tool("resolve_review_item", NO, review_file="ghost.md", item_id=item_id, asks=asks)
    ends = "/api/reviews/r1.md/close"
    g("POST", ends, NO, json={"item_ids": ["NOPE"]})
    g("POST", ends, NO, json={"how": "finished"}, name="only resolved or closed")
    g("POST", ends, json={"item_ids": [item_id], "how": "closed", "reason": "Out of scope"})
    tool("resolve_review_item", **item, asks=asks, says="The author closed this comment")
    g("POST", ends, json={"item_ids": [item_id], "undo": True}, name="open it again")
    drop = "/api/reviews/r1.md/delete-items"
    g("POST", drop, json={"item_ids": [item_id]})
    g("POST", drop, NO, json={"item_ids": [item_id]}, name="deleted twice")
    g("POST", drop, json={"item_ids": [item_id], "undo": True}, name="put it back")
    g("DELETE", "/api/reviews/r2.md")
    g("DELETE", "/api/reviews/r2.md", NO)
    g("GET", "/vendor/tailwindcss.js")
    g("GET", "/vendor/missing.js", NO)
    g(
        "POST",
        "/api/reviews/import-pdf-comments",
        NO,
        files={"file": ("bad.pdf", b"not-a-pdf", "application/pdf")},
    )
    g("GET", "/api/reviews/advisor-pack-zip", NO)
    g("POST", "/api/reviews/advisor-pack")
    g("GET", "/api/reviews/advisor-pack-zip")
    g("GET", "/api/remote/share")
    g("POST", "/api/remote/share", json={"on": True})
    g("POST", "/api/remote/share", json={"on": False})
    g("POST", "/api/remote/share", NO, json={}, status=422)
    g("POST", "/api/reviews/link-diff", NO, json={"review_file": "ghost.md", "item_id": "C1"})
    g("GET", "/api/reviews/rebuttal-pdf", NO)
    g(
        "POST",
        "/api/reviews/export-rebuttal",
        json={"review_files": ["r1.md"], "compile_pdf": True},
    )
    g("GET", "/api/reviews/rebuttal-pdf")
    g("POST", "/api/reviews/export-rebuttal", NO, json={"review_files": ["ghost.md"]})

    # Tickets and memory
    ticket = {
        "source": "R1-C1",
        "type": "minor-wording",
        "target": "main.tex#L8-L8",
        "request": "Reword.",
    }
    g("POST", "/api/issues", json=ticket)
    g("POST", "/api/issues", NO, json={**ticket, "type": "bogus"})
    g("GET", "/api/issues")
    g("GET", "/api/issues?status=nonsense", NO)
    g("GET", "/api/issues/REV-001")
    g("GET", "/api/issues/REV-999", NO)
    g("PUT", "/api/issues/REV-001/guidance", json={"text": "Be brief."})
    g("PUT", "/api/issues/REV-999/guidance", NO, json={"text": "x"})
    g("GET", "/api/issues/REV-001/diff", NO, name="diff before a fix")
    g("POST", "/api/issues/REV-001/approve", NO, name="approve before a fix")
    git(paper, "add", "-A")
    git(paper, "commit", "-qm", "work")
    head = git(paper, "rev-parse", "HEAD")
    tool("leafgit_issue_submit_fix", issue_id="REV-001", commit=head, response="Done.")
    g("GET", "/api/issues/REV-001/diff")
    g("POST", "/api/issues/REV-001/reject", json={"note": "again"})
    g("POST", "/api/issues/REV-001/reject", NO, json={"note": "x"})
    tool("leafgit_issue_submit_fix", issue_id="REV-001", commit=head, response="Done.")
    g("POST", "/api/issues/REV-001/approve")
    g("GET", "/api/memory")

    # Paper Submission Lifecycle & Revise Mode
    g("GET", "/api/submissions")
    g("POST", "/api/submissions/submit", NO, json={"venue": "IEEE", "tag_name": "no-prefix"})
    g(
        "POST",
        "/api/submissions/submit",
        json={"venue": "IEEE TITS", "note": "R1", "auto_commit": True},
    )
    g("POST", "/api/submissions/decision", NO, json={"decision": "bogus"})
    g(
        "POST",
        "/api/submissions/decision",
        json={"decision": "major_revision", "note": "Revise intro"},
    )
    g("PATCH", "/api/submissions/revise-mode", NO, json={"color_hex": "invalid"})
    g(
        "PATCH",
        "/api/submissions/revise-mode",
        json={"enabled": True, "color_hex": "#dc2626", "show_deletions": True},
    )
    g("POST", "/api/compile", json={"mode": "revise"})
    g("GET", "/api/pdf?mode=revise")
    g("POST", "/api/compile", json={"mode": "clean"})
    g("GET", "/api/pdf?mode=clean")
    g("PATCH", "/api/submissions/revise-mode", json={"enabled": False, "show_deletions": False})
    g("POST", "/api/submissions/decision", json={"decision": "accepted", "note": "Accepted"})
    g("POST", "/api/submissions/precheck", json={"venue_preset": "neurips", "double_blind": True})
    g("POST", "/api/latex/synctex-inverse", json={"page": 1, "x_pt": 100.0, "y_pt": 100.0})
    g("POST", "/api/latex/synctex-inverse", NO, json={"page": 0, "x_pt": 0.0, "y_pt": 0.0})
    g("POST", "/api/latex/ocr", NO, files={"file": ("bad.bmp", b"123", "image/bmp")})
    g("GET", "/api/presentation/pdf?kind=poster", NO)
    g(
        "POST",
        "/api/presentation/generate",
        json={"kind": "slides", "theme": "Madrid", "compile_pdf": False},
    )
    g("POST", "/api/presentation/generate", json={"kind": "poster", "compile_pdf": True})
    g("GET", "/api/presentation/pdf?kind=poster")

    # Chat, agents and selection edits
    g("GET", "/api/agent/models")
    g("GET", "/api/agent/scanner")
    g("GET", "/api/agent/scanner?wait=false")
    g("GET", "/api/agent/context/999")
    g("GET", "/api/ide/dirty-files")
    g("POST", "/api/ide/dirty-files", json={"files": ["main.tex"]})
    g("GET", "/api/popup/transcript")
    g("GET", "/api/agent/usage?refresh=true")
    g("POST", "/api/projects/matrix/protect-main", json={"protect_main_branch": True})
    g("POST", "/api/projects/ghost/protect-main", NO, json={"protect_main_branch": True})
    g("POST", "/api/worktrees/undo-checkpoint", json={"checkpoint_sha": ""})
    g("POST", "/api/worktrees/undo-checkpoint", NO, json={"checkpoint_sha": "--bad"})
    session = {
        "agent_name": "claude",
        "session_title": "m",
        "user_intent": "",
        "agent_response_summary": "",
    }
    sid = g("POST", "/api/agent/sessions", json=session).get("id", 0)
    g("POST", "/api/agent/sessions", NO, json={"agent_name": "claude"})
    g("GET", "/api/agent/sessions")
    g("POST", "/api/agent/sessions/hydrate")
    s = f"/api/agent/sessions/{sid}"
    missing = "/api/agent/sessions/999999"
    for suffix in ("", "/handoff", "/context"):
        g("GET", s + suffix)
        g("GET", missing + suffix, NO)
    g("POST", s + "/compact", json={"summary": "short"})
    g("POST", missing + "/compact", NO, json={})
    g("PUT", s + "/pins", json={"pinned_files": ["main.tex"]})
    g("PUT", missing + "/pins", NO, json={"pinned_files": []})
    g("POST", s + "/messages", json={"content": "hello"})
    g("POST", missing + "/messages", NO, json={"content": "x"})
    g("PATCH", s + "/remote", json={"remote_url": "https://claude.ai/code/session_1"})
    g("PATCH", s + "/remote", NO, json={"remote_url": "javascript:alert(1)"})
    g("PATCH", s + "/model", json={"agent_name": "agy", "model_name": "gemini-4-neon-medium"})
    g("PATCH", missing + "/model", NO, json={"agent_name": "agy", "model_name": "m1"})
    g("PATCH", s + "/model", NO, json={"agent_name": "not-a-provider"})
    g("PATCH", s + "/title", json={"session_title": "Renamed Matrix Chat"})
    g("PATCH", s + "/title", NO, json={"session_title": "   "})
    g("PATCH", missing + "/title", NO, json={"session_title": "Ghost"})
    att = g("POST", "/api/agent/attachments", files={"file": ("a.png", b"\x89PNG", "image/png")})
    g("POST", "/api/agent/attachments", NO)
    g("GET", f"/api/agent/attachments/{att.get('filename', 'x')}")
    g("GET", "/api/agent/attachments/ghost", NO)
    g("GET", "/api/agent/actions")
    g("GET", "/api/agent/actions?limit=0", NO)
    g("GET", "/api/agent/remotes")
    published = {"provider": "claude", "url": "https://claude.ai/code/session_2"}
    g("POST", "/api/agent/remotes/publish", json=published)
    g("POST", "/api/agent/remotes/publish", NO, json={"provider": "claude"})
    g("POST", "/api/remote-sync/event", json={"provider": "claude", "assistant_message": "hi"})
    g(
        "POST",
        "/api/remote-sync/event",
        NO,
        content=b"[]",
        headers={"content-type": "application/json"},
    )
    g("POST", "/api/remote-sync/install", json={})
    g("POST", "/api/remote-sync/install", NO, json={"leafgit_url": "ftp://x"})
    g("POST", "/api/remote-sync/dispatch", json={"prompt": "queued"})
    g("GET", "/api/remote-sync/pending")

    def reply_to(
        prompt: str, label: str, want: str = OK, expect: str = "", **extra: Any
    ) -> dict[str, Any]:
        before = len(api.http.get(s).json()["messages"])
        sent = g(
            "POST",
            "/api/remote-sync/dispatch",
            name=f"chat {label}: sent",
            json={"prompt": prompt, "run": True, "session_id": sid, **extra},
        )
        reply_to.sent = sent  # type: ignore[attr-defined]
        for _ in range(200):
            messages = api.http.get(s).json()["messages"]
            if len(messages) > before:
                break
            time.sleep(0.1)
        last = messages[-1] if messages else {}
        api.check(
            "POST /api/remote-sync/dispatch",
            f"chat {label}",
            expect.lower() in str(last.get("content", "")).lower(),
            want,
            str(last),
        )
        return last

    reply_to("/leafgit-ask what is this?", "/leafgit-ask answers", expect="fake agent")
    reply_to("/ask what is this?", "the old /ask spelling answers", expect="fake agent")
    fixed = reply_to("add a comment", "an agent turn edits and reports the diff", expect="changed")
    change = (fixed.get("attachments") or [{}])[0].get("change_id", "none")
    g("POST", f"/api/chat/changes/{change}/undo")
    g("POST", f"/api/chat/changes/{change}/undo", NO)
    g("POST", "/api/chat/changes/zzz/undo", NO)
    reply_to(
        "/leafgit-ask", "/leafgit-ask with nothing to ask is refused", NO, "write what you want"
    )
    # --- `?` review items and `!` tickets attached to a message ---
    reviews = g("GET", "/api/agent/refs", params={"kind": "review"})
    api.check(
        "GET /api/agent/refs",
        "lists the review items of the paper",
        any(r["id"] == item_id for r in reviews["refs"]),
        detail=str(reviews),
    )
    tickets = g("GET", "/api/agent/refs", params={"kind": "ticket", "q": "rev-001"})
    api.check(
        "GET /api/agent/refs",
        "finds a ticket by id",
        [r["id"] for r in tickets["refs"]] == ["REV-001"],
        detail=str(tickets),
    )
    g("GET", "/api/agent/refs", NO, params={"kind": "bogus"})
    attached = [{"kind": "ticket", "id": "REV-001"}, {"kind": "review", "id": item_id}]
    reply_to(
        "/leafgit-ask what do they want?", "refs are attached", expect="fake agent", refs=attached
    )
    api.check(
        "POST /api/remote-sync/dispatch",
        "the dispatch answers with the refs it read",
        reply_to.sent["refs"] == attached and reply_to.sent["warnings"] == [],  # type: ignore[attr-defined]
        detail=str(reply_to.sent),  # type: ignore[attr-defined]
    )
    unknown = [{"kind": "ticket", "id": "REV-998"}]
    reply_to(
        "/leafgit-ask and now?", "an unknown ref is not sent", expect="fake agent", refs=unknown
    )
    api.check(
        "POST /api/remote-sync/dispatch",
        "an unknown ref is a warning",
        reply_to.sent["refs"] == [] and "REV-998" in str(reply_to.sent["warnings"]),  # type: ignore[attr-defined]
        detail=str(reply_to.sent),  # type: ignore[attr-defined]
    )
    g(
        "POST",
        "/api/remote-sync/dispatch",
        NO,
        json={"prompt": "x", "run": True, "session_id": sid, "refs": [{"kind": "note", "id": "x"}]},
    )
    reply_to("boom", "a failing agent says why", NO, "fake agent failure")
    g("POST", "/api/remote-sync/dispatch", NO, json={"prompt": "x", "run": True})

    # --- messages written while an agent works wait in a queue; Steer hands one over (1.31.0) ---
    def hold(agent: str) -> tuple[int, str]:
        """A chat whose agent is busy with a long turn; returns its id and queue URL."""
        made = {**session, "agent_name": agent, "session_title": f"queue {agent}"}
        chat_id = g("POST", "/api/agent/sessions", json=made)["id"]
        url = f"/api/agent/sessions/{chat_id}/queue"
        g("POST", f"/api/agent/sessions/{chat_id}/messages", json={"content": "HOLDTURN"})
        g(
            "POST",
            "/api/remote-sync/dispatch",
            name=f"queue: a long {agent} turn starts",
            json={"prompt": "HOLDTURN", "run": True, "session_id": chat_id, "provider": agent},
        )
        for _ in range(100):
            if g("GET", url, name=f"queue: {agent} turn is running").get("running"):
                break
            time.sleep(0.1)
        return int(chat_id), url

    def last_message(chat_id: int, want: str) -> str:
        for _ in range(150):
            texts = [
                m["content"]
                for m in api.http.get(f"/api/agent/sessions/{chat_id}").json()["messages"]
            ]
            if any(want in t for t in texts):
                return want
            time.sleep(0.1)
        return ""

    qchat, q = hold("claude")
    g("GET", "/api/agent/sessions/999999/queue", NO)
    g("POST", "/api/agent/sessions/999999/queue", NO, json={"prompt": "x"})
    g("POST", q, NO, json={"prompt": "   "})
    g("POST", q, NO, json={"prompt": "x", "skills": [{"id": "no-such-skill"}]})
    first = g("POST", q, json={"prompt": "second message", "provider": "claude"})["item"]
    other = g("POST", q, json={"prompt": "third message", "provider": "claude"})["item"]
    g("PATCH", f"{q}/{other['id']}", json={"prompt": "third, edited", "position": 0})
    g("PATCH", f"{q}/{other['id']}", NO, json={"prompt": "  "})
    g("PATCH", f"{q}/ghost", NO, json={"prompt": "x"})
    g("DELETE", f"{q}/{other['id']}")
    g("DELETE", f"{q}/{other['id']}", NO)
    g("POST", f"{q}/ghost/steer", NO)
    g("POST", "/api/agent/sessions/999999/queue/x/steer", NO)
    taken = g("POST", f"{q}/{first['id']}/steer")
    api.check(
        "POST /api/agent/sessions/{session_id}/queue/{item_id}/steer",
        "Claude takes the message into the running turn (mode live)",
        (taken.get("status"), taken.get("mode")) == ("steered", "live"),
        detail=str(taken),
    )
    api.check(
        "POST /api/agent/sessions/{session_id}/queue/{item_id}/steer",
        "the steered message is in the same turn's answer",
        bool(last_message(qchat, "Steered: second message")),
    )
    cchat, cq = hold("codex")
    redo = g("POST", cq, json={"prompt": "do this instead", "provider": "codex"})["item"]
    swapped = g("POST", f"{cq}/{redo['id']}/steer")
    api.check(
        "POST /api/agent/sessions/{session_id}/queue/{item_id}/steer",
        "codex cannot take live input: the turn stops and the message goes next (restart)",
        (swapped.get("status"), swapped.get("mode")) == ("steered", "restart"),
        detail=str(swapped),
    )
    api.check(
        "GET /api/agent/sessions/{session_id}/queue",
        "the restarted turn answers the steered message",
        bool(last_message(cchat, "Reply from the fake agent")),
    )
    bchat, bq = hold("claude")
    g("POST", bq, json={"prompt": "runs when the turn ends", "provider": "claude"})
    g("POST", f"/api/agent/sessions/{bchat}/stop")
    for _ in range(100):
        if not g("GET", bq, name="queue: stopped turn is over").get("running"):
            break
        time.sleep(0.1)
    kept = g("GET", bq, name="queue: a stopped turn leaves the queue alone")
    api.check(
        "GET /api/agent/sessions/{session_id}/queue",
        "a stopped turn does not start the queue",
        len(kept.get("queue", [])) == 1,
        detail=str(kept),
    )
    g("POST", f"{bq}/{kept['queue'][0]['id']}/steer", name="queue: steer on an idle chat starts it")

    # --- interactive commands in the chat's terminal (/api/chat-terminal) ---
    body = {"agent_name": "claude", "session_title": "Terminal", "user_intent": ""}
    chat = g("POST", "/api/agent/sessions", json={**body, "agent_response_summary": ""})["id"]
    ask = {"command": "/leafgit-remote", "chat_id": chat, "install": True}
    started = g("POST", "/api/chat-terminal/run", json=ask)
    where = {"chat_id": chat, "provider": "claude", "remote": True}
    for _ in range(100):
        found = g("GET", "/api/chat-terminal/status", params=where)
        if found.get("state") == "connected":
            break
        time.sleep(0.1)
    api.check(
        "GET /api/chat-terminal/status",
        "the fake claude's Remote Control link is stored on the chat",
        str(found.get("url", "")).startswith("https://"),
        detail=str((started, found)),
    )
    held = {"prompt": "x", "run": True, "session_id": chat, "provider": "claude"}
    g("POST", "/api/remote-sync/dispatch", NO, json=held)  # the terminal holds the session
    no_rc = {"command": "/remote-control", "provider": "codex"}
    lacks = g("POST", "/api/chat-terminal/run", json=no_rc)
    api.check(
        "POST /api/chat-terminal/run",
        "codex has no remote-control",
        lacks.get("state") == "unavailable",
        NO,
    )
    g("POST", "/api/chat-terminal/run", NO, json={"command": "/x\ny"})
    g("GET", "/api/chat-terminal/status", NO, params={**where, "chat_id": 999999})
    g("DELETE", f"/api/pty/sessions/{started.get('terminal')}")

    span = {"file_path": "main.tex", "start_line": 8, "end_line": 8, "instruction": "polish"}

    def propose(label: str, **extra: Any) -> str:
        res = g(
            "POST",
            "/api/ide/scoped-edit/request",
            name=f"selection edit: {label}",
            json={**span, "run_agent": True, **extra},
        )
        edit = res.get("task", {}).get("edit_id", "none")
        for _ in range(200):
            task = api.http.get(f"/api/ide/scoped-edit/{edit}").json().get("task", {})
            if task.get("status") != "pending" or task.get("explanation") or task.get("error"):
                break
            time.sleep(0.1)
        api.check(
            "GET /api/ide/scoped-edit/{edit_id}",
            f"selection edit answered: {label}",
            bool(task.get("explanation") or task.get("error")),
            OK,
            str(task),
        )
        return str(edit)

    edit = propose("propose")
    g("GET", "/api/ide/scoped-edit/ghost", NO)
    again = propose("follow-up", previous_edit_id=edit, instruction="shorter")
    g("POST", f"/api/ide/scoped-edit/{edit}/accept", NO, json={"recompile": False})
    g("POST", f"/api/ide/scoped-edit/{again}/accept", json={"recompile": False})
    g("POST", f"/api/ide/scoped-edit/{again}/reject", NO)
    asked = propose("question only", instruction="question: what is this?")
    g("POST", f"/api/ide/scoped-edit/{asked}/reject")
    propose("agent failure", instruction="boom")
    manual = g("POST", "/api/ide/scoped-edit/request", json=span)["task"]["edit_id"]
    g("POST", "/api/ide/scoped-edit/request", NO, json={**span, "start_line": 999, "end_line": 999})
    g("POST", f"/api/ide/scoped-edit/{manual}/propose", json={"replacement_latex": "x"})
    g("POST", "/api/ide/scoped-edit/ghost/propose", NO, json={"replacement_latex": "x"})
    g("POST", f"/api/ide/scoped-edit/{manual}/reject")
    g("POST", "/api/ide/scoped-edit/ghost/reject", NO)
    g("POST", "/api/ide/scoped-edit/ghost/accept", NO, json={})
    point = {"page": 1, "x_pt": 100, "y_pt": 100, "selected_text": "Attention"}
    g("POST", "/api/ide/resolve-selection", json=point)
    g("POST", "/api/ide/resolve-selection", NO, json={"page": "x"})

    # Terminals and events
    ws = api.url.replace("http", "ws")
    with ws_connect(f"{ws}/ws/events", origin=api.url, proxy=None) as events:  # type: ignore[arg-type]
        g("POST", "/api/git/commit", json={"message": "event", "push": False}, name="make an event")
        try:
            api.check("WS /ws/events", "events reach a subscriber", bool(events.recv(timeout=10)))
        except TimeoutError:
            api.check("WS /ws/events", "events reach a subscriber", False)
    for path, label in (("/ws/events", "events"), ("/ws/pty?cmd=bash&session_id=bad", "terminal")):
        try:
            with ws_connect(ws + path, origin="http://evil.example", proxy=None) as bad:  # type: ignore[arg-type]
                bad.recv(timeout=5)
            refused = False
        except Exception:
            refused = True
        api.check(f"WS {path.split('?')[0]}", f"{label}: foreign Origin refused", refused, NO)
    with ws_connect(f"{ws}/ws/pty?cmd=bash&session_id=qa", origin=api.url, proxy=None) as term:  # type: ignore[arg-type]
        term.send("echo matrix-$((40+2))\n")
        seen, end = "", time.time() + 20
        while "matrix-42" not in seen and time.time() < end:
            with contextlib.suppress(TimeoutError):
                data = term.recv(timeout=2)
                seen += data if isinstance(data, str) else data.decode(errors="replace")
        api.check("WS /ws/pty", "terminal runs a command", "matrix-42" in seen, detail=seen[-200:])
    g("GET", "/api/pty/sessions")
    g("DELETE", "/api/pty/sessions/qa")
    g("DELETE", "/api/pty/sessions/qa", NO)
    g("GET", "/api/events")
    g("GET", "/api/events?limit=-1", NO)

    # NotebookLM (signed out) and Orca (not running)
    g("GET", "/api/notebooklm/status")
    g("POST", "/api/notebooklm/bind", NO, json={"notebook_id": "-bad"})
    g(
        "POST",
        "/api/notebooklm/bind",
        NO,
        json={"notebook_id": "made-up"},
        name="bind a notebook the account cannot list",
    )
    g("GET", "/api/links/notebooklm", NO, name="list notebooks while signed out")
    g("POST", "/api/notebooklm/sync-sources", NO, json={})
    g("DELETE", "/api/notebooklm/sources?source_key=ghost", NO)
    said = g(
        "POST",
        "/api/notebooklm/query",
        json={"question": "what is attention"},
        name="degraded answer from local sources",
    )
    api.check("POST /api/notebooklm/query", "says it is degraded", "degraded" in str(said), NO)
    g("POST", "/api/notebooklm/query", NO, json={"question": ""})
    note = g("POST", "/api/notebooklm/notes", json={"title": "n", "content": "c"})
    g("POST", "/api/notebooklm/notes", NO, json={"content": ""})
    note_id = note.get("id") or note.get("note", {}).get("id") or "none"
    g("DELETE", f"/api/notebooklm/notes/{note_id}")
    g("DELETE", "/api/notebooklm/notes/ghost", NO)
    g("GET", "/api/worktrees")
    g("POST", "/api/worktrees", json={"name": "qa-api-wt"})
    g("POST", "/api/worktrees", NO, json={"name": "qa-api-wt"})
    g("GET", "/api/worktrees/wt-qa-api-wt/diff")
    g("GET", "/api/worktrees/main/diff", NO)
    g("POST", "/api/worktrees/wt-qa-api-wt/sync-from-main")
    g("POST", "/api/worktrees/main/sync-from-main", NO)
    g("POST", "/api/worktrees/wt-qa-api-wt/resolve-conflicts", json={})
    g("POST", "/api/worktrees/main/resolve-conflicts", NO, json={})
    g(
        "POST",
        "/api/worktrees/wt-qa-api-wt/apply-resolutions",
        json={"resolutions": {}, "commit": False},
    )
    g(
        "POST",
        "/api/worktrees/main/apply-resolutions",
        NO,
        json={"resolutions": {}, "commit": False},
    )
    g("POST", "/api/worktrees/wt-qa-api-wt/commit", json={"message": "qa wt commit"})
    g("POST", "/api/worktrees/main/commit", NO, json={"message": "qa main commit"})
    g("POST", "/api/worktrees/wt-qa-api-wt/abort-merge")
    g("POST", "/api/worktrees/main/abort-merge", NO)
    g("POST", "/api/worktrees/wt-qa-api-wt/validate", json={"compile_check": False})
    g("POST", "/api/worktrees/main/validate", NO, json={"compile_check": False})
    g("GET", "/api/worktrees/wt-qa-api-wt/conflicts")
    g("GET", "/api/worktrees/main/conflicts", NO)
    g("POST", "/api/worktrees/wt-qa-api-wt/resolve-regions", json={"choices": {}, "commit": False})
    g("POST", "/api/worktrees/wt-qa-api-wt/resolve-regions", NO, json={"choices": {"x": []}})
    g("GET", "/api/worktrees/wt-qa-api-wt/merge-preview")
    g("GET", "/api/worktrees/main/merge-preview", NO)
    g("POST", "/api/worktrees/wt-qa-api-wt/merge-selected", NO, json={"selection": {}})
    g(
        "POST",
        "/api/worktrees/wt-qa-api-wt/merge-selected",
        NO,
        json={"selection": {"ghost.tex": "all"}},
    )
    g("POST", "/api/worktrees/wt-nope/merge-selected", NO, json={"selection": {"a": "all"}})
    g("POST", "/api/worktrees/wt-qa-api-wt/merge", json={"compile_check": False})
    g("POST", "/api/worktrees/wt-nope/merge", NO, json={"compile_check": False})
    # Main has uncommitted work (MD01/MD02): it is kept, and a conflict with it is asked.
    for name in ("qa-api-dirty", "qa-api-dirty2"):
        (paper / f"{name}.tex").write_text("one\ntwo\nthree\n", encoding="utf-8")
    git(paper, "add", "-A")
    git(paper, "commit", "-q", "-m", "files for the dirty-main cases")
    g("POST", "/api/worktrees", json={"name": "qa-api-dirty"})
    g("POST", "/api/worktrees", json={"name": "qa-api-dirty2"})
    for name in ("qa-api-dirty", "qa-api-dirty2"):
        wt = paper / ".leafgit" / "worktrees" / name
        (wt / f"{name}.tex").write_text("one\nWT two\nthree\n", encoding="utf-8")
        git(wt, "commit", "-q", "-am", "worktree edit")
        (paper / f"{name}.tex").write_text("one\nMAIN two\nthree\n", encoding="utf-8")
    (paper / "qa-note.json").write_text("{}\n", encoding="utf-8")
    preview = g("GET", "/api/worktrees/wt-qa-api-dirty/merge-preview")
    api.check(
        "GET /api/worktrees/{id}/merge-preview",
        "lists main's uncommitted files and marks the one the worktree changes",
        {"path": "qa-api-dirty.tex", "touched": True} in preview.get("main_dirty_files", [])
        and any(f.get("main_local") for f in preview.get("files", [])),
    )
    check = g("POST", "/api/worktrees/wt-qa-api-dirty/validate", json={})
    api.check(
        "POST /api/worktrees/{id}/validate",
        "main's uncommitted work is no error",
        check.get("ok") is True and check.get("main_dirty_count", 0) >= 2,
    )
    asked = g("POST", "/api/worktrees/wt-qa-api-dirty/merge", json={}, name="asks about a conflict")
    conflicts = asked.get("local_conflicts") or [{}]
    api.check(
        "POST /api/worktrees/{id}/merge",
        "returns local_conflicts and writes nothing",
        asked.get("merged") is False
        and conflicts[0].get("path") == "qa-api-dirty.tex"
        and "MAIN two" in (paper / "qa-api-dirty.tex").read_text(encoding="utf-8"),
    )
    g(
        "POST",
        "/api/worktrees/wt-qa-api-dirty/merge",
        json={"local_resolutions": {"qa-api-dirty.tex": {"take": "ours", "fingerprint": "stale"}}},
        name="a stale fingerprint is asked again",
    )
    done = g(
        "POST",
        "/api/worktrees/wt-qa-api-dirty/merge",
        json={
            "local_resolutions": {
                "qa-api-dirty.tex": {"take": "ours", "fingerprint": conflicts[0].get("fingerprint")}
            }
        },
        name="settled with the author's choice",
    )
    api.check(
        "POST /api/worktrees/{id}/merge",
        "keeps the uncommitted edit and the other files",
        done.get("merged") is True
        and "qa-note.json" in done.get("kept_local", [])
        and "MAIN two" in (paper / "qa-api-dirty.tex").read_text(encoding="utf-8"),
    )
    asked2 = g(
        "POST",
        "/api/worktrees/wt-qa-api-dirty2/merge-selected",
        json={"selection": {"qa-api-dirty2.tex": "all"}},
        name="selected merge asks about a conflict",
    )
    api.check(
        "POST /api/worktrees/{id}/merge-selected",
        "returns local_conflicts",
        asked2.get("merged") is False and bool(asked2.get("local_conflicts")),
    )
    head = git(paper, "rev-parse", "HEAD")
    asked3 = g(
        "POST", "/api/git/merge-branch", json={"branch": "leafgit/wt/qa-api-dirty2"}, name="asks"
    )
    api.check(
        "POST /api/git/merge-branch",
        "returns local_conflicts, commits nothing of main",
        asked3.get("merged") is False and git(paper, "rev-parse", "HEAD") == head,
    )
    api.check(
        "POST /api/worktrees/{id}/merge",
        "commits nothing: HEAD stays, the merged files wait uncommitted",
        done.get("commit") is None and done.get("head") == head,
    )
    git(paper, "checkout", "--", "qa-api-dirty2.tex")
    (paper / "qa-note.json").unlink()
    g("POST", "/api/worktrees/main/activate")
    g("POST", "/api/worktrees/wt-nope/activate", NO)
    g("DELETE", "/api/worktrees/wt-qa-api-wt")
    g("DELETE", "/api/worktrees/wt-qa-api-wt", NO)

    # Other computers
    g("GET", "/api/hosts")
    g("POST", "/api/hosts/scan")
    host = {"name": "pc", "address": "192.0.2.1", "user": "me"}
    g("POST", "/api/hosts", json=host)
    g("POST", "/api/hosts", NO, json={**host, "name": "-oProxyCommand=x"})
    g("POST", "/api/hosts/pc/connect", NO, name="SSH refuses the connection")
    g("POST", "/api/hosts/ghost/connect", NO)
    g("POST", "/api/hosts/pc/disconnect")
    g("POST", "/api/hosts/ghost/disconnect", NO)
    g("POST", "/api/hosts/pc/login/overleaf", NO, name="sign-in needs a connection")
    g("POST", "/api/hosts/pc/login/dropbox", NO)
    g("GET", "/api/hosts/pc/login/overleaf")
    g("GET", "/api/hosts/ghost/login/overleaf", NO)
    g("DELETE", "/api/hosts/pc")
    g("DELETE", "/api/hosts/ghost", NO)

    # VS Code under /vscode/ (a fake code-server: no download here)
    g("GET", "/api/vscode/server")
    g("POST", "/api/vscode/start", NO, name="not installed")
    g("GET", "/vscode/", NO, name="not running")
    fake_code_server.plant(api.base / "app")
    g("POST", "/api/vscode/start")
    g("GET", "/vscode?folder=x", status=307)
    for method in ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
        g(method, "/vscode/echo?token=zzz")
    g("POST", "/vscode/echo", NO, headers={"origin": "http://evil.example"})
    ws = api.url.replace("http://", "ws://")
    with ws_connect(f"{ws}/vscode/ws", origin=api.url, proxy=None) as socket:  # type: ignore[arg-type]
        hello_ws = socket.recv(timeout=10)
        socket.send("ping")
        api.check(
            "WS /vscode/{path:path}",
            "echo",
            socket.recv(timeout=10) == "ping",
            detail=str(hello_ws),
        )
    try:
        with ws_connect(f"{ws}/vscode/ws", origin="http://evil.example", proxy=None) as bad:  # type: ignore[arg-type]
            bad.recv(timeout=5)
        refused = False
    except Exception:
        refused = True
    api.check("WS /vscode/{path:path}", "another site's page", refused, NO)

    # The MCP transports
    hello = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "matrix", "version": "1"},
        },
    }
    accept = {"accept": "application/json, text/event-stream"}
    g("POST", "/mcp", json=hello, headers=accept)
    g("POST", "/mcp", NO, content=b"nope", headers={**accept, "content-type": "application/json"})
    with api.http.stream("GET", "/mcp/sse?agent=matrix") as stream:
        first = next(stream.iter_text(), "")
        api.check("MCP /mcp/sse", "SSE announces its message endpoint", "endpoint" in first)
        route = stream.headers.get("x-qa-route", "")
        api.check(route or "MCP /mcp/sse", "SSE stream opens", stream.status_code == 200)
    g("GET", "/mcp/sse/nothing", NO)
    g("GET", "/api/mcp/tools")
    g("POST", "/api/mcp/call", NO, json={"tool": "ghost", "arguments": {}})

    # Track B (v1.27.0): AI settings, Ollama diagnose, chat turn Stop, pre-terminal launch
    g("GET", "/api/settings/ai")
    g(
        "PUT",
        "/api/settings/ai",
        json={"idle_timeout_seconds": 600, "max_wall_seconds": 14400, "ollama_url": ""},
    )
    g("PUT", "/api/settings/ai", NO, json={"ollama_url": "javascript:alert(1)"})
    g("PUT", "/api/settings/ai", json={"ollama_num_ctx": 8192, "ollama_url": "127.0.0.1:11434"})
    g("PUT", "/api/settings/ai", json={"ollama_num_ctx": 0, "ollama_url": ""})
    g("GET", "/api/agent/ollama/diagnose")
    g("GET", "/api/agent/ollama/context?model=ghost&num_ctx=8192")
    g("GET", "/api/agent/ollama/context?num_ctx=-1", NO)
    g("POST", "/api/agent/sessions/999/stop")
    shell = {"provider": "sh", "worktree_id": "main"}
    opened = g("POST", "/api/chat-terminal/launch", json=shell)["terminal"]
    g("POST", "/api/chat-terminal/launch", NO, json={"provider": "rm"})
    api.call("DELETE", f"/api/pty/sessions/{opened}", name="clean launched terminal")


def mcp_cases(api: Api, paper: Path) -> None:
    """Every MCP tool once more than it needs: a call that works and one that is refused."""
    tool = api.tool
    tool("list_projects")
    tool("switch_project", name="matrix")
    tool("switch_project", NO, name="ghost")
    tool("list_project_files")
    tool("list_project_files", NO, project="ghost")
    tool("read_latex_file", rel_path="main.tex")
    tool("read_latex_file", NO, rel_path="../../etc/passwd")
    tool("write_latex_file", rel_path="sections/m.tex", content="x\n")
    tool("write_latex_file", NO, rel_path=".git/config", content="x")
    tool("write_latex_file", NO, rel_path=".agents/issues/REV-001.md", content="x")
    tool("write_latex_file", NO, rel_path=".paper_materials/claim_checks/s1.json", content="{}")
    tool("grep_project", query="Attention")
    tool("grep_project", NO, query="(", regex=True)
    tool("compile_project")
    tool("compile_project", NO, engine="word")
    tool("latex_outline")
    tool("latex_outline", NO, project="ghost")
    tool("latex_problems")
    tool("latex_problems", NO, project="ghost")
    tool("latex_word_count")
    tool("latex_word_count", NO, project="ghost")
    tool("export_zip")
    tool("export_zip", NO, project="ghost")
    tool("check_repo_layout")
    tool("check_repo_layout", NO, project="ghost")
    tool("init_repo_layout", title="T", kind="paper")
    tool("init_repo_layout", NO, kind="novel")
    tool("git_status_and_diff")
    tool("git_status_and_diff", NO, project="ghost")
    tool("git_commit_and_push", message="mcp", push_remote=False)
    tool("git_commit_and_push", NO, message="")
    tool("git_worktrees_status")
    tool("git_worktrees_status", NO, project="ghost")
    tool("sync_3way", dry_run=True, push_github=False)
    tool("sync_3way", NO, project="ghost")
    api.call("POST", "/api/links/overleaf", json={"remote_id": OL_ID}, name="link for MCP sync")
    tool("sync_pull_overleaf")
    tool("sync_pull_overleaf", NO, project="ghost")
    tool("sync_push_overleaf")
    tool("sync_push_overleaf", NO, project="ghost")
    tool("check_worktree_parity")
    tool("check_worktree_parity", NO, project="other")
    tool("daemon_sync_once", push_github=False)
    tool("daemon_sync_once", NO, project="ghost")
    tool("list_references")
    tool("list_references", NO, bib_file="../x.bib")
    tool("normalize_references", sync_scholar=False)
    tool("normalize_references", NO, bib_file="../x.bib", sync_scholar=False)
    tool("enrich_bib_metadata")
    tool("enrich_bib_metadata", NO, bib_file="../x.bib")
    api.call("POST", "/api/bib/lock", json={"bib_file": "refs.bib", "locked": True}, name="lock")
    lock_says = "locked by the author"
    tool("write_latex_file", NO, lock_says, rel_path="refs.bib", content="x")
    tool("normalize_references", NO, lock_says, sync_scholar=False)
    tool("enrich_bib_metadata", NO, lock_says)
    tool("list_references", says="locked")
    api.call("POST", "/api/bib/lock", json={"bib_file": "refs.bib", "locked": False}, name="unlock")
    tool("read_cited_paper", NO, cite_key="vaswani2017", says="could not be reached")
    tool("read_cited_paper", NO, cite_key="ghost", says="is not in")
    tool("verify_citations")
    tool("verify_citations", NO, bib_file="ghost.bib", says="bib_missing")
    pdf_paper(paper / "others" / "attention.pdf", "Attention Is All You Need")
    tool("ref_list", says="no-pdf")
    tool("ref_list", NO, bib_file="../x.bib")
    drafted = tool("ref_draft_pdf", source="others/attention.pdf", says="suggest")
    tool("ref_draft_pdf", NO, source="../../outside.pdf")
    tool("ref_draft_pdf", NO, source="10.1234/nothing.here")  # no network
    key = drafted.get("matched_citekey", "")
    tool("ref_commit_pdf", NO, temp_id="ghost", citekey=key)
    tool("ref_commit_pdf", temp_id=drafted.get("temp_id", ""), citekey=key, says=f"{key}.pdf")
    index = (paper / ".ref" / "index.json").read_text(encoding="utf-8")
    marked = '"added_by": "agent"' in index
    api.check("POST /api/mcp/call", "a PDF an agent filed is marked so", marked, detail=index)
    tool("ref_list", status="pending-sync", says=key)
    tool("ref_query", cite_keys=[key], question="91.2 percent accuracy", says="passages")
    tool("ref_query", cite_keys=[key], says="Abstract")
    tool("ref_query", NO, cite_keys=["ghost"], question="x", says="Not in refs.bib")
    tool("ref_query", NO, cite_keys=[key], question="x", mode="all", says="verify")
    tool("list_paper_skills")
    tool("list_paper_skills", NO, project="ghost")
    tool("save_paper_skill", skill_name="mcp-skill", content="# S")
    tool("save_paper_skill", NO, skill_name="../x", content="x")
    tool("save_paper_skill", skill_name="mcp-two", content="# T", folder="writing")
    tool("save_paper_skill", NO, skill_name="mcp-two", content="x", folder="../x")
    tool("get_paper_skill", skill_name="mcp-skill")
    tool("get_paper_skill", NO, skill_name="ghost")
    tool(
        "create_and_compile_tikz_figure",
        figure_name="box",
        tikz_code="\\draw (0,0) rectangle (1,1);",
    )
    tool("create_and_compile_tikz_figure", NO, figure_name="../x", tikz_code="x")
    tool("orchestra_status")
    tool("orchestra_status", NO, project="ghost")
    tool("orchestra_get_materials")
    tool("orchestra_get_materials", NO, kind="nonsense")
    tool("orchestra_save_outline", outline_json={"sections": [{"title": "I"}]})
    tool("orchestra_save_outline", NO, outline_json="not json")
    tool("orchestra_register_figure", path="images/box.pdf", caption="Box")
    tool("orchestra_register_figure", NO, path="../x.png", caption="x")
    tool("orchestra_get_stage_prompt", stage="outline")
    tool("orchestra_get_stage_prompt", NO, stage="nonsense")
    tool("orchestra_record_review", verdict="improvement", feedback="ok")
    tool("orchestra_record_review", NO, verdict="maybe", feedback="x")
    parsed = tool("ingest_and_parse_review", review_file="r1.md")
    tool("ingest_and_parse_review", NO, review_file="ghost.md")
    item = str((parsed.get("rows") or [{}])[0].get("item_id", "R1-C1"))
    tool("update_review_item", review_file="r1.md", item_id=item, status="in_progress")
    tool("update_review_item", NO, review_file="r1.md", item_id="ghost")
    made = tool(
        "create_review_scoped_edit",
        review_file="r1.md",
        item_id=item,
        file_path="main.tex",
        start_line=1,
        end_line=1,
        instruction="x",
    )
    tool(
        "create_review_scoped_edit",
        NO,
        review_file="r1.md",
        item_id=item,
        file_path="ghost.tex",
        start_line=1,
        end_line=1,
        instruction="x",
    )
    edit = made.get("task", {}).get("edit_id") or made.get("edit_id") or "ghost"
    tool("list_reviews")
    tool("list_reviews", NO, project="ghost")
    tool("list_selection_edits")
    tool("list_selection_edits", NO, project="ghost")
    tool("pre_submit_check", venue_preset="custom")
    tool("pre_submit_check", NO, project="ghost")
    tool("link_review_to_revise_diff", review_file="r1.md", item_id=item)
    tool("link_review_to_revise_diff", NO, review_file="ghost.md", item_id="C1")
    tool("generate_paper_presentation", kind="slides", compile_pdf=False)
    tool("generate_paper_presentation", NO, project="ghost")
    tool("build_advisor_review_pack")
    tool("build_advisor_review_pack", NO, project="ghost")
    tool("get_scoped_edit_task", edit_id=edit)
    tool("get_scoped_edit_task", NO, edit_id="ghost")
    tool("apply_scoped_edit", edit_id=edit, replacement_latex="\\documentclass{article}")
    tool("apply_scoped_edit", NO, edit_id="ghost", replacement_latex="x")
    tool("apply_reviewer_revision", paper_name="matrix", review_file="r1.md")
    tool("apply_reviewer_revision", NO, paper_name="ghost", review_file="r1.md")
    tool("export_rebuttal_letter")
    tool("export_rebuttal_letter", NO, review_files=["ghost.md"])
    tool(
        "log_agent_session",
        agent_name="claude",
        session_title="t",
        user_intent="u",
        agent_response_summary="a",
    )
    tool(
        "log_agent_session",
        NO,
        agent_name="claude",
        session_title="t",
        user_intent="u",
        agent_response_summary="a",
        remote_url="javascript:x",
    )
    for name, extra in (
        ("get_session_handoff", {}),
        ("get_session_context", {}),
        ("compact_session_context", {"summary": "s"}),
        ("update_session_pins", {"pinned_files": ["main.tex"]}),
    ):
        tool(name, **extra)
        # An unknown session: refused, or answered with an empty result that says so.
        soft = {"get_session_handoff": '"project"', "get_session_context": '"session":null'}
        tool(name, NO, session_uid="ghost", says=soft.get(name, ""), **extra)
    bound = tool(
        "bind_remote_session", provider="claude", remote_url="https://claude.ai/code/session_3"
    )
    tool("bind_remote_session", NO, remote_url="javascript:x")
    uid = bound.get("session_uid", "x")
    tool("push_remote_turn", session_uid=uid, assistant_message="hi")
    tool("push_remote_turn", NO, session_uid=uid, project="ghost")
    tool("poll_pending_prompts")
    tool("poll_pending_prompts", NO, project="ghost")
    tool("notebooklm_status")
    tool("notebooklm_status", NO, project="ghost")
    tool("notebooklm_sync_sources", NO)
    tool("notebooklm_sync_sources", NO, project="ghost")
    tool("notebooklm_delete_source", NO, source_key="ghost")
    tool("notebooklm_query", question="what is attention", says="degraded")
    tool("notebooklm_query", NO, question="")

    tool("leafgit_issue_list")
    tool("leafgit_issue_list", NO, status="nonsense")
    tool("leafgit_issue_create", source="R2", type="minor-wording", target="main.tex#L1-L1")
    tool("leafgit_issue_create", NO, source="R2", type="bogus", target="main.tex#L1-L1")
    tool("leafgit_issue_get", issue_id="REV-001")
    tool("leafgit_issue_get", NO, issue_id="REV-999")
    tool("leafgit_issue_submit_fix", NO, issue_id="REV-999", commit="x", response="y")


def main(out: Path) -> int:
    with tempfile.TemporaryDirectory(prefix="lgit-matrix-api-") as tmp:
        base = Path(tmp)
        env = sandbox.make(base)
        paper = setup_paper(base)
        with web(base, env) as (url, hits):
            api = Api(url, base, env)
            for step in (cases, mcp_cases):
                try:
                    step(api, paper)
                except Exception as exc:  # report it as a failed case, keep the rest
                    import traceback

                    traceback.print_exc()
                    api.check("matrix", f"{step.__name__} ran to the end", False, detail=repr(exc))
            routes = json.loads(hits.with_suffix(".inventory").read_text())
            used = {json.loads(line)["route"] for line in hits.read_text().splitlines()}
            tool_file = hits.with_suffix(".mcp")
            tools_used = set(tool_file.read_text().split())
        log = (base / "web.log").read_text(errors="replace")
    from leafgit.mcp_server import MCP_TOOL_FUNCTIONS

    tools = sorted(MCP_TOOL_FUNCTIONS)
    errors = log.count("Traceback (most recent call last)")
    api.check("server", "no traceback in the server log", errors == 0, detail=log[-3000:])
    out.write_text(
        json.dumps(
            {
                "routes": routes,
                "routes_used": sorted(used),
                "tools": tools,
                "tools_used": sorted(tools_used),
                "results": [asdict(r) for r in api.results],
            }
        ),
        encoding="utf-8",
    )
    failed = [r for r in api.results if not r.passed]
    missing = [r for r in routes if r not in used]
    unused = [t for t in tools if t not in tools_used]
    print(
        f"API/MCP: {len(api.results)} cases, {len(failed)} failed, "
        f"{len(missing)}/{len(routes)} routes not hit, {len(unused)}/{len(tools)} tools not run"
    )
    for r in failed:
        print(f"  FAIL [{r.item}] {r.case}: {r.detail}")
    for item in [*missing, *unused]:
        print(f"  NOT RUN {item}")
    if errors:
        print(log[-4000:])
    return 1 if failed or missing or unused else 0


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1])))
