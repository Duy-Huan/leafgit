"""CLI matrix: every `lgit` command, success and refusal paths, run as real processes."""

from __future__ import annotations

import json
import os
import pty
import select
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path

import fake_code_server
import sandbox
import typer
from sandbox import OL_ID, git, link_notebook, make_paper
from tiny_pdf import paper as pdf_paper

OK, NO = "ok", "refused"


@dataclass
class Result:
    surface: str
    item: str
    case: str
    path: str  # "ok" or "refused"
    passed: bool
    detail: str = ""


def commands() -> list[str]:
    from leafgit.cli import app

    def walk(command: object, prefix: str = "") -> list[str]:
        found = getattr(command, "commands", None)
        if found is None:
            return [prefix]
        return [n for k, c in sorted(found.items()) for n in walk(c, f"{prefix} {k}".strip())]

    return walk(typer.main.get_command(app))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class Cli:
    def __init__(self, base: Path) -> None:
        self.base = base
        self.env = sandbox.make(base)
        self.cwd = base
        self.results: list[Result] = []

    def argv(self, args: list[str]) -> list[str]:
        return [sys.executable, "-m", "leafgit.cli", *args]

    def run(
        self, args: list[str], answer: str | None = None, timeout: int = 120
    ) -> tuple[int, str]:
        if answer is None:
            done = subprocess.run(
                self.argv(args),
                cwd=self.cwd,
                env=self.env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            return done.returncode, done.stdout + done.stderr
        # A real terminal, for the commands that ask before they act.
        main_fd, child_fd = pty.openpty()
        proc = subprocess.Popen(
            self.argv(args),
            cwd=self.cwd,
            env=self.env,
            stdin=child_fd,
            stdout=child_fd,
            stderr=child_fd,
            start_new_session=True,
        )
        os.close(child_fd)
        out, sent, end = b"", False, time.time() + timeout
        while time.time() < end:
            ready, _, _ = select.select([main_fd], [], [], 0.2)
            if ready:
                try:
                    chunk = os.read(main_fd, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                out += chunk
            if not sent and any(mark in out for mark in (b"?", b":", b"]")) and not ready:
                os.write(main_fd, (answer + "\n").encode())
                sent = True
            if proc.poll() is not None and not ready:
                break
        if proc.poll() is None:
            proc.kill()
        os.close(main_fd)
        return proc.wait(), out.decode("utf-8", errors="replace")

    def case(
        self,
        command: str,
        extra: list[str],
        path: str = OK,
        says: str = "",
        answer: str | None = None,
        name: str = "",
    ) -> str:
        args = [*command.split(), *extra]
        try:
            code, out = self.run(args, answer)
        except subprocess.TimeoutExpired:
            code, out = -9, "timed out"
        good = (code == 0) if path == OK else code > 0
        good = good and "Traceback" not in out and says.lower() in " ".join(out.split()).lower()
        label = name or " ".join(["lgit", *args]).replace(str(self.base), "$QA")
        detail = "" if good else f"rc={code} {' '.join(out.split())[-400:]}"
        self.results.append(Result("cli", command, label, path, good, detail))
        return out

    def check(self, command: str, name: str, good: bool, path: str = OK, detail: str = "") -> None:
        self.results.append(Result("cli", command, name, path, good, "" if good else detail[-400:]))

    def serve(self, command: str, args: list[str], port: int, name: str) -> None:
        """A command that stays running: it must answer, then stop on request."""
        proc = subprocess.Popen(
            self.argv(args),
            cwd=self.cwd,
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        good = False
        for _ in range(100):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=1) as res:
                    good = res.status == 200
                    break
            except OSError:
                time.sleep(0.2)
        proc.terminate()
        out = proc.communicate(timeout=20)[0].decode(errors="replace")
        self.check(command, name, good and "Traceback" not in out, detail=out)


def claim_cases(cli: Cli, paper: Path) -> None:
    """Sentences that their paper does not support: found, corrected or kept by the author."""
    c, main = cli.case, paper / "main.tex"
    good = main.read_text(encoding="utf-8")
    signed_in = cli.base / "notebooks" / "signed-in"
    c("ref check", [], says="not checked", name="lgit ref check (no notebook)")
    c("ref check", ["../main.tex"], NO, "Not a .tex file")
    link_notebook(paper, vaswani2017="src-1")
    c("ref check", [], NO, "sign in", name="lgit ref check (signed out)")
    c("orchestra prompt", ["writing"], says="could not be checked", name="signed out: no gate")
    signed_in.touch()
    c("ref check", [], says="1 right, 0 to correct")
    c("orchestra prompt", ["writing"], says="Step 4", name="the gate is open")
    wrong = "A wrong claim~\\cite{vaswani2017}.\n\\end{document}"
    main.write_text(good.replace("\\end{document}", wrong), encoding="utf-8")
    c("orchestra prompt", ["writing"], NO, "Literature step is not done", name="the gate is closed")
    out = c("ref check", ["main.tex"], NO, "1 to correct", name="lgit ref check (a wrong sentence)")
    c("ref check", ["--json"], NO, '"problems"')
    ident = next((line.split()[-1] for line in out.splitlines() if "ID: " in line), "none")
    c("ref accept", [ident, "-r", "Table 2"], NO, "terminal", name="lgit ref accept (no terminal)")
    c("ref accept", ["vaswani2017:x"], NO, "nothing to accept", answer="y")
    accepts = [ident, "-r", "Table 2"]
    c("ref accept", accepts, NO, "Aborted", answer="n", name="lgit ref accept (declined)")
    c("ref accept", accepts, says="Accepted", answer="y", name="lgit ref accept")
    c("ref check", [], says="1 accepted by you", name="lgit ref check (a sentence was kept)")
    c("orchestra prompt", ["writing"], says="Step 4", name="the gate after the author kept it")
    c("ref accept", [ident, "--undo"], says="problem again", answer="", name="ref accept --undo")
    talk = c("nlm ask", ["Is it fair?", "-k", "vaswani2017"], says="[vaswani2017]")
    then = ["Why?", "--after", talk.rsplit("--after ", 1)[-1].strip()]
    c("nlm ask", then, says="[vaswani2017]", name="lgit nlm ask --after (go on from an answer)")
    c("nlm ask", ["Why?", "--after", "gone"], NO, "to go on from")
    signed_in.unlink()
    main.write_text(good, encoding="utf-8")
    # Not there when the bundled, real `notebooklm` answered instead of the fake one.
    shutil.rmtree(paper / ".paper_materials" / "claim_checks", ignore_errors=True)
    (paper / ".paper_materials" / "notebooklm_config.json").unlink()
    c("orchestra reset", [], name="lgit orchestra reset (after the gate)")


def run_matrix(base: Path) -> list[Result]:
    cli = Cli(base)
    c = cli.case
    paper = make_paper(base / "papers" / "matrix")
    cli.cwd = paper

    # Projects
    c("ps", [], says="")
    c("status", [], says="Active project: none")
    c("register", [str(paper), "--name", "matrix"], says="matrix")
    c("register", [str(base / "nowhere")], NO)
    c("project add", ["second", str(make_paper(base / "papers" / "second"))])
    c("project add", ["second", str(paper)], NO, "already")
    c("project add", ["bad", str(base / "nowhere")], NO)
    c("project list", [], says="second")
    c("project use", ["matrix"])
    c("project use", ["ghost"], NO, "not found")
    c("project config", [], says="matches")
    c("ps", ["--json"], says="matrix")
    c("status", [], says="main")
    c("config", [], says="")
    c("config", ["--device", "box", "--role", "secondary"])
    c("config", ["--role", "king"], NO)
    c("config", ["--role", "primary"])
    c("info", [], says="LeafGit")
    c("mcp-config", [], says="mcp")
    c("worktrees", [])
    c("monitor", ["--events", "5"])

    # Writing
    c("compile", ["--clean"], says="Compiled")
    c("compile", ["--highlight"], says="Compiled")
    c("template list", [], says="built-in")
    c("template add", ["from-ol", "--from-overleaf", OL_ID], says="Added")
    c("template add", ["from-ol", "--from-overleaf", OL_ID], NO, "already")
    c("template add", ["article", "--from-overleaf", OL_ID], NO, "built-in")
    c("template remove", ["from-ol"], NO, "terminal")
    c("template remove", ["from-ol"], says="Removed", answer="y")
    c("template remove", ["article"], NO, "no template", answer="y")
    c("latex spell", [], says="misspelt")
    c("latex spell", ["--add", "beamforming"], says="Added")
    c("latex spell", ["ghost.tex"], NO, "not found")
    c("compile", ["--no-highlight"], says="Compiled")
    c("clean", [], says="Deleted")
    c("compile", [], says="Compiled")
    c("compile", ["--engine", "word"], NO)
    c("latex outline", [], says="Introduction")
    c("latex outline", ["-p", "ghost"], NO)
    c("latex wordcount", [], says="total")
    c("latex wordcount", ["-p", "ghost"], NO)
    c("latex problems", [], says="0 error(s)")
    c("latex lint", [], says="0 error(s)")
    c("help", [], says="latex-figure-craft")
    c("help", ["nope"], NO)
    c("guide", [])
    c("guide", ["zzzz"], NO)
    c("language", ["en"], says="English")
    c("language", ["fr"], NO)
    c("attach", ["ghost"], NO)
    c("latex lint", ["ghost.tex"], NO)
    c("latex problems", ["-p", "ghost"], NO)
    c("export-zip", ["--output", str(base / "out.zip")])
    c("export-zip", ["--output", str(paper / "main.tex" / "x.zip")], NO)
    c("bib list", [], says="vaswani2017")
    c("bib list", ["--bib", "missing.bib"], NO)
    c("bib verify", [])
    c("bib verify", ["--bib", "missing.bib"], NO)
    c("bib normalize", ["--no-scholar"])
    scholar = base / "scholar.bib"
    scholar.write_text(
        "@inproceedings{vaswani2017,\n  title={Attention is all you need},\n"
        "  author={Vaswani, Ashish},\n  booktitle={NeurIPS},\n  year={2017}\n}\n",
        encoding="utf-8",
    )
    c("bib paste", ["--file", str(scholar)], says="1 replaced, 0 added")
    c("bib paste", ["--file", str(base / "nope.bib")], NO)
    # Normalising and pasting rewrite refs.bib: put it back, or the first sync below sees a
    # local file that differs from the fake Overleaf copy and (rightly) stops in the resolver.
    git(paper, "checkout", "-q", "--", "refs.bib", "main.tex")
    c("bib sync-cites", ["--dry-run"])
    c("bib sync-cites", ["--map", "nonsense"], NO, "OLD=NEW")
    c("bib normalize", ["--bib", "missing.bib", "--no-scholar"], NO)
    c("bib enrich", [], name="lgit bib enrich (no network: reports, does not crash)")
    c("bib enrich", ["--bib", "missing.bib"], NO)
    c("bib read", ["vaswani2017"], NO, "could not be reached", name="lgit bib read (no network)")
    c("bib read", ["ghost"], NO)
    c("bib locks", [], says="No locked files")
    c("bib lock", ["--bib", "missing.bib"], NO)
    c("bib lock", [], says="Locked refs.bib")
    c("bib locks", [], says="refs.bib")
    c("bib locks", ["--json"], says='"locked"')
    c("bib normalize", ["--no-scholar"], NO, "locked by the author")
    c("bib enrich", [], NO, "locked by the author")
    c("bib unlock", [], NO, "terminal")
    c("bib unlock", [], says="Unlocked", answer="y")
    c("bib search", ["attention"], NO, name="lgit bib search (no network)")
    c("bib search", [""], NO)

    # PDFs of the references. Nobody answers here (no terminal), and nothing is on the network.
    attention = pdf_paper(base / "pdfs" / "attention.pdf", "Attention Is All You Need")
    unknown = pdf_paper(base / "pdfs" / "unknown.pdf", "Unknown Work on Pruning")
    page = base / "pdfs" / "page.pdf"
    page.write_text("<html>Sign in</html>", encoding="utf-8")
    c("ref list", [], says="no-pdf")
    c("ref list", ["--status", "synced"])
    c("ref list", ["--status", "ghost"], NO, "is one of")
    c("ref list", ["--bib", "../x.bib"], NO)
    c("ref add", [str(attention)], NO, "--yes")
    c("ref add", [str(page), "--yes"], NO, "not a PDF")
    c("ref add", [str(attention), "--yes"], says="vaswani2017")
    c("ref add", [str(attention), "--yes"], NO, "already", name="lgit ref add (the same PDF)")
    c("ref add", [str(unknown)], NO, "--yes", name="lgit ref add (a new paper, no terminal)")
    c("ref add", [str(unknown)], NO, "File it as", answer="n", name="lgit ref add (declined)")
    c("ref list", ["--json"], says='"pending-sync"')
    c("ref ask", ["vaswani2017", "-q", "91.2 percent accuracy"], says="p. 2")
    c("ref ask", ["vaswani2017"], says="Abstract", name="lgit ref ask (no question: a card)")
    c("ref ask", ["vaswani2017", "-q", "91.2", "--verify", "--json"], says='"page": 2')
    c("ref ask", ["ghost", "-q", "x"], NO, "Not in refs.bib")
    c("ref ask", ["vaswani2017", "-q", "91.2 percent", "--each"], says="p. 2")
    c("ref ask", ["vaswani2017", "--each", "--verify"], NO, "not both")
    c("ref search", ["91.2 percent accuracy"], says="p. 2", name="lgit ref search (the PDFs here)")
    c("ref search", ["91.2 percent", "-k", "vaswani2017", "--json"], says='"page": 2')
    c("ref search", ["x1", "-k", "ghost"], NO, "Not in refs.bib")
    claim_cases(cli, paper)
    c("ref scan", [], says="inbox")
    shutil.copy(unknown, paper / ".ref" / "inbox" / "copied.pdf")
    c("ref scan", ["--yes"], says="unknown", name="lgit ref scan --yes (a PDF in the inbox)")
    c("ref pull", [], says="here already", name="lgit ref pull (nothing is missing)")
    c("ref pull", ["ghost"], NO, "not in refs.bib")
    c("ref sync", [], NO, "notebook")
    c("ref sync", ["--ids-only"], NO, "notebook")
    c("ref remove", ["vaswani2017"], NO, "terminal")
    c("ref remove", ["vaswani2017"], says="Deleted", answer="y")
    c("ref remove", ["vaswani2017"], NO, answer="y", name="lgit ref remove (no PDF any more)")
    c("ref pull", ["vaswani2017"], name="lgit ref pull (no network: names what is left)")
    cli.check("ref add", ".ref/ never shows up in Git", ".ref" not in git(paper, "status", "-s"))
    git(paper, "checkout", "-q", "--", "refs.bib", ".gitignore")
    data = base / "log.txt"
    data.write_text("acc 0.9\n", encoding="utf-8")
    c("materials import", [str(data), "--kind", "experiment"])
    c("materials import", [str(base / "nothing")], NO)
    c("materials list", [], says="log.txt")
    c("materials list", ["--kind", "nonsense"], NO)
    c("materials remove", ["experiment", "log.txt"])
    c("materials remove", ["experiment", "log.txt"], NO)
    c("orchestra status", [])
    c("orchestra prompt", ["outline"])
    c("orchestra prompt", ["nonsense"], NO)
    c("orchestra reset", [])
    c("skills init", [])
    c("skills add", ["mine", "--content", "# Mine\nBe brief."])
    c("skills add", ["../evil", "--content", "x"], NO)
    c("skills list", [], says="mine")
    c("skills show", ["mine"], says="Be brief")
    c("skills show", ["ghost"], NO)
    c("skills auto", [], says="off")
    c("skills auto", ["on"], says="on")
    c("skills auto", ["maybe"], NO)
    c("skills auto", ["off"], says="off")
    c("skills pick", ["vẽ sơ đồ kiến trúc hệ thống"], says="ieee-tikz-design-system")
    c("skills pick", ["thanks"], says="No skill needed")
    c("skills pick", ["polish the abstract", "--text"], says="### Skill: ieee-abstract-craft")
    c("skills remove", ["mine"])
    c("skills remove", ["mine"], NO)
    c("skills add", ["ours", "--folder", "writing", "--content", "# Ours"], says="writing/ours")
    c("skills add", ["ours", "--folder", "../x", "--content", "x"], NO)
    (paper / "skills" / "writing" / "ours" / "more.md").write_text("x", "utf-8")
    c("skills remove", ["ours"], NO, says="more.md")
    c("skills remove", ["ours", "--whole"])
    review = base / "reviewer1.md"
    review.write_text("# Reviewer 1\n1. Fix the wording of the introduction.\n", encoding="utf-8")
    c("review import", [str(review)])
    c("review import", [str(base / "nothing.md")], NO)
    c("review list", [], says="reviewer1")
    c("review plan", ["reviewer1.md"], says="not read yet")
    c("review plan", ["ghost.md"], NO, "not found")
    c("review approve", ["reviewer1.md"], NO, "terminal")
    c("review approve", ["reviewer1.md", "R9-C9", "--as", "rebut"], says="Nothing", answer="y")
    one = ["reviewer1.md", "REVIEWER1-C1", "--as", "rebut", "-n", "Be kind"]
    c("review approve", one, says="1 agreed", answer="y", name="lgit review approve (another way)")
    c("review check", [], NO, "no_answer")
    c("review check", ["--json"], NO, '"problems"')
    c("review letter", [], says="A draft")
    c("review resolve", ["reviewer1.md"], NO, "Only the author")
    c("review resolve", ["reviewer1.md", "R9-C9"], NO, "R9-C9", answer="y")
    c("review resolve", ["reviewer1.md"], NO, "Aborted", answer="n", name="review resolve (no)")
    c("review resolve", ["reviewer1.md"], says="1 resolved", answer="y")
    c("review plan", ["reviewer1.md"], says="resolved by you", name="review plan (resolved)")
    c("review resolve", ["reviewer1.md", "--undo"], says="1 open again", answer="y")
    first = ["reviewer1.md", "REVIEWER1-C1"]
    c("review close", first, NO, "Only the author")
    c("review close", [*first, "-r", "Out of scope"], says="1 closed", answer="y")
    c("review plan", ["reviewer1.md"], says="closed by you", name="review plan (closed)")
    c("review close", [*first, "--undo"], says="1 open again", answer="y")
    c("review delete", first, NO, "Only the author")
    c("review delete", first, says="1 deleted", answer="y")
    c("review delete", ["reviewer1.md", "--undo"], NO, "Name the comments", answer="y")
    c("review delete", [*first, "--undo"], says="1 put back", answer="y")
    c("review delete", ["reviewer1.md"], says="trash", answer="y", name="review delete (all of it)")
    c("review delete", ["reviewer1.md"], NO, "not found", answer="y", name="review delete (gone)")

    # Repo layout
    bare = base / "papers" / "layout"
    bare.mkdir()
    c("repo init", [str(bare)], NO, "git init")
    git(bare, "init", "-q")
    c("repo init", [str(bare), "--title", "T", "--type", "paper"])
    c("repo init", [str(paper), "--type", "novel"], NO)
    c("repo check", [str(base / "papers" / "layout")])
    c("repo check", ["--all"], name="lgit repo check --all")
    c("repo check", [str(base / "nowhere")], NO)
    c("repo init-lfs", [])
    c("repo init-lfs", ["-p", "ghost"], NO)

    # Memory
    c("memory", [], says="no .agents")
    memory = paper / ".agents" / "memory"
    memory.mkdir(parents=True)
    (memory / "DECISIONS.md").write_text("## 2026-12-01 Use booktabs\nVenue rule.\n", "utf-8")
    c("memory", [], says="Timeline")
    c("memory", ["DECISIONS"], says="booktabs")
    c("memory", ["--json"], says='"present": true')
    c("memory", ["ghost"], NO, "no memory file")

    # Tickets
    c("issue list", [])
    new = ["--source", "R1-C1", "--type", "minor-wording", "--target", "main.tex#L8-L8"]
    c("issue new", [*new, "--request", "Reword."], says="REV-001")
    c("issue new", ["--source", "x", "--type", "bogus", "--target", "main.tex#L1-L1"], NO)
    c("issue new", [*new[:4], "--target", "../etc/passwd#L1-L1"], NO)
    c("issue list", ["--status", "open"], says="REV-001")
    c("issue show", ["REV-001"], says="Reword")
    c("issue show", ["REV-999"], NO)
    c("issue approve", ["REV-001"], NO, "terminal")
    c("issue reject", ["REV-001", "--note", "again"], NO, "terminal")
    c("issue approve", ["REV-001"], NO, answer="y", name="issue approve: nothing submitted")

    def submit() -> None:
        from_env = {**cli.env}
        code = (
            "from leafgit.mcp_server import leafgit_issue_submit_fix as s;"
            f"s('REV-001', '{git(paper, 'rev-parse', 'HEAD')}', 'Done.')"
        )
        subprocess.run([sys.executable, "-c", code], env=from_env, cwd=paper, check=True)

    git(paper, "add", "-A")
    git(paper, "commit", "-qm", "work")
    submit()
    c("issue reject", ["REV-001", "--note", "again"], says="", answer="y")
    submit()
    c("issue approve", ["REV-001"], says="resolved", answer="y")
    c("issue export-rebuttal", [], says="response_to_reviewers")
    c("issue export-rebuttal", ["--with-latexdiff", "HEAD"], says="manuscript_diff")
    c("issue export-rebuttal", ["--with-latexdiff", "nope"], NO)

    # Paper Submission Lifecycle & Revise Mode
    c("submit status", [], says="Status: draft")
    c("submit status", ["-p", "ghost"], NO)
    c("submit lock", ["IEEE TITS"], NO, "uncommitted")
    c("submit lock", ["IEEE TITS", "--auto-commit", "--tag", "bad-prefix"], NO, "submit-")
    c(
        "submit lock",
        ["IEEE TITS", "--auto-commit", "--note", "R1"],
        says="submit-r1-ieee-tits-v1.0",
    )
    c("submit status", [], says="submit-r1-ieee-tits-v1.0")
    c("submit decision", ["bogus"], NO)
    c("submit decision", ["major", "--note", "Revise method"], says="revising")
    c("submit revise", ["--color", "bad"], NO)
    c("submit revise", ["--on", "--color", "#dc2626", "--deletions"], says="#dc2626")
    c("submit revise", ["--off", "--no-deletions"], says="Revise Mode: OFF")
    c("submit decision", ["accept", "--note", "Camera ready"], says="accepted")
    c("submit check", ["--preset", "ieee_conf"], says="Pre-Submit Check")
    c("submit check", ["-p", "ghost"], NO)
    c("submit advisor-pack", [], says="Advisor Review Pack")
    c("submit advisor-pack", ["-p", "ghost"], NO)
    c("present slides", ["--no-compile"], says="presentation.tex")
    c("present slides", ["-p", "ghost"], NO)
    c("present poster", ["--no-compile"], says="poster.tex")
    c("present poster", ["-p", "ghost"], NO)

    # New papers
    made = base / "made"
    made.mkdir()
    for template in (
        "article",
        "ieee",
        "leafgit-ieee-conf-50-50",
        "leafgit-ieee-journal-50-50",
        "leafgit-ieee-journal-100",
        "leafgit-conference-beamer-slide",
        "thesis",
        "leafgit-thesis",
    ):
        c("new", [f"t-{template}", "-t", template, "--parent", str(made)])
    c("new", ["t-article", "-t", "article", "--parent", str(made)], NO, "already")
    c("new", ["t-bad", "-t", "novel", "--parent", str(made)], NO)
    c("new", ["../escape", "-t", "article", "--parent", str(made)], NO)
    c("new", ["copy", "--from-overleaf", OL_ID, "--parent", str(made)], says="Not linked")
    c("new", ["copy2", "--from-overleaf", "c" * 24, "--parent", str(made)], NO)
    c("new", ["bare", "-t", "article", "--no-memory", "--parent", str(made)])
    zipped = made / "template.zip"
    with zipfile.ZipFile(zipped, "w") as zf:
        zf.writestr("t/main.tex", "\\documentclass{article}\n")
        zf.writestr("t/latexmkrc", "system('x')\n")
    from_zip = ["--from-zip", str(zipped), "--parent", str(made)]
    c("new", ["unzipped", *from_zip, "--save-template", "conf"], says="Left out")
    c("new", ["two", *from_zip, "-t", "article"], NO, "only one")
    evil = made / "evil.zip"
    with zipfile.ZipFile(evil, "w") as zf:
        zf.writestr("../main.tex", "\\documentclass{article}\n")
    c("new", ["evil", "--from-zip", str(evil), "--parent", str(made)], NO, "Unsafe")
    cli.check(
        "new", "lgit new --no-memory writes no .agents/", not (made / "bare/.agents").exists()
    )
    # Online remotes of a new paper (fake GitHub and Overleaf; NotebookLM signed out)
    into = ["--parent", str(made)]
    c("new", ["on1", "--github", "create", *into], NO, "terminal")
    internal = ["--github", "create", "--visibility", "internal"]
    c("new", ["on2", *internal, *into], NO, "organization/name", answer="y")
    both = ["--github", "create", "--overleaf", "create"]
    c("new", ["on3", *both, *into], says="Overleaf: done", answer="y")
    hidden = ["--github", "create:on4-repo", "--private"]
    c("new", ["on4", *hidden, *into], says="private GitHub", answer="y")
    c("new", ["on5", "--notebooklm", "create", *into], NO, "retry", answer="y")
    c("new", [], NO, "terminal", name="lgit new (guided, no terminal)")
    c("remotes", ["-p", "on3"], says="Overleaf: done")
    c("remotes", ["-p", "on5", "--retry"], NO, "terminal")
    c("remotes", ["-p", "on5", "--retry"], NO, "NotebookLM: failed", answer="y")
    (cli.base / "notebooks" / "signed-in").touch()
    c("remotes", ["-p", "on5", "--retry"], says="NotebookLM: done", answer="y")
    (cli.base / "notebooks" / "signed-in").unlink()
    c("remotes", ["-p", "on5", "--github", "matrix/ghost"], NO, answer="y")
    c("remotes", ["-p", "ghost"], NO)
    c("remotes visibility", ["-p", "on3"], says="PUBLIC")
    c("remotes visibility", ["private", "-p", "on3"], NO, "terminal")
    c("remotes visibility", ["private", "-p", "on3"], says="private", answer="y")
    c("remotes visibility", ["private", "-p", "on3"], NO, "only a public", answer="y")
    c("remotes visibility", ["public", "-p", "on3"], NO, "only makes")
    c("remotes visibility", ["-p", "on1"], NO)
    c("project use", ["matrix"])

    # Accounts and links
    c("auth status", [], says="GitHub")
    c("auth github", [], name="lgit auth github (gh already signed in)")
    c("auth github", ["--logout"])
    c("auth notebooklm", [], NO, answer="", name="lgit auth notebooklm (no browser)")
    c("auth overleaf", ["--cookie", "overleaf_session2=good"])
    c("auth overleaf", ["--cookie", "overleaf_session2=bad"], NO)
    c("login", ["--cookie", "overleaf_session2=good"])
    c("login", ["--cookie", "overleaf_session2=bad"], NO)
    c("overleaf list", [], says="matrix")
    c("overleaf list", ["--json"], says=OL_ID)
    c("link", ["overleaf", OL_ID], NO, "terminal")
    c("link", ["overleaf", "c" * 24], NO, answer="y")
    c("link", ["dropbox", OL_ID], NO, answer="y")
    c("link", ["overleaf", OL_ID], says="", answer="y")
    c("unlock", ["overleaf"], NO, "terminal")
    c("unlock", ["dropbox"], NO, answer="y")

    # Commit and push to GitHub (a bare repository stands in for it)
    c("git", [], NO, "Usage")
    c("git commit", ["-m", " "], NO, "commit message")
    git(paper, "add", "-A")
    git(paper, "commit", "-qm", "tidy")
    c("git commit", ["-m", "nothing yet"], says="Nothing to commit")
    c("git push", [], NO, "origin")
    (paper / "gitcase.tex").write_text("one\n", encoding="utf-8")
    (paper / "gitcase2.tex").write_text("two\n", encoding="utf-8")
    c("git commit", ["gitcase.tex", "-m", "one file"], says="Committed")
    c("git commit", ["*.zzz", "-m", "no such file"], NO, "did not match")
    git(cli.base, "init", "--bare", "-q", "gitremote.git")
    git(paper, "remote", "add", "origin", str(cli.base / "gitremote.git"))
    c("status", [], says="GitHub")
    c("git commit", ["-m", "the rest", "--push"], says="Pushed")
    (paper / "gitcase3.tex").write_text("three\n", encoding="utf-8")
    c("git commit", ["-m", "kept here"], says="not on GitHub yet")
    c("git push", [], says="Pushed")
    c("git push", ["-p", "ghost"], NO)
    c("version create", ["v1.0", "-m", "first"], says="Created version v1.0")
    c("version create", ["v1.0"], NO, "never moved")
    c("version list", [], says="shared")
    c("version fetch", [], says="Fetched")
    (paper / "after-v1.tex").write_text("later\n", encoding="utf-8")
    git(paper, "add", "after-v1.tex")
    git(paper, "commit", "-m", "after v1.0")
    c("version restore", ["v1.0"], says="new commit", answer="y")
    c("account status", [], says="No account")
    c("account sync", [], NO, "setup")
    c("account setup", [], NO, "terminal")
    c("account setup", [], says="Account ready", answer="y")
    c("account sync", [], says="Synced with")
    c("account off", [], says="no longer")
    c("version restore", ["v9"], NO, "no version")
    c("version release", ["v1.0"], NO, "terminal")
    c("git pull", [], says="Already up to date")
    c("git pull", ["-p", "ghost"], NO)
    git(paper, "remote", "set-url", "origin", str(cli.base / "missing.git"))
    (paper / "gitcase4.tex").write_text("four\n", encoding="utf-8")
    c("git commit", ["-m", "push fails", "--push"], NO, "Error")
    git(paper, "remote", "remove", "origin")

    # Sync (fake Overleaf, no GitHub remote)
    git(paper, "add", "-A")
    c("sync", ["--dry-run", "--no-github"])
    c("sync", ["--no-github"])
    c("sync", ["--direction", "sideways"], NO)

    # Both sides change the end of main.tex: list, show, resolve
    remote = cli.base / "overleaf" / OL_ID / "main.tex"
    for path, who in ((paper / "main.tex", "mine"), (remote, "theirs")):
        path.write_text(path.read_text(encoding="utf-8") + f"% {who}\n", encoding="utf-8")
    c("sync", ["--no-github"], NO, "lgit resolve", name="lgit sync that conflicts")
    c("conflicts", [], says="main.tex")
    c("conflicts show", [], says="theirs")
    c("conflicts show", ["ghost.tex"], NO, "not in conflict")
    c("resolve", [], NO, "terminal")
    c("resolve", ["--local", "--overleaf"], NO)
    c("resolve", ["--local"], NO, "terminal", name="lgit resolve --local without a terminal")
    c("resolve", ["--both", "--no-github"], says="Merged", answer="y")
    text = remote.read_text(encoding="utf-8")
    cli.check("resolve", "both versions on Overleaf", "mine" in text and "theirs" in text)
    c("pull", [])
    c("push", ["--no-github"])
    (cli.base / "overleaf" / "signed-out").touch()
    c("pull", [], NO, name="lgit pull (Overleaf session expired)")
    c("push", ["--no-github"], NO, name="lgit push (Overleaf session expired)")
    c("sync", ["--no-github"], NO, name="lgit sync (Overleaf session expired)")
    c("overleaf list", [], NO)
    c("auth overleaf", ["--cookie", "overleaf_session2=good"])
    c("pull", ["-p", "ghost"], NO)
    c("push", ["-p", "second", "--no-github"], NO, name="lgit push (paper without Overleaf)")
    c("daemon", ["--once", "--no-github"])
    c("daemon", ["--interval", "-1", "--once"], NO)
    c("unlock", ["overleaf"], answer="matrix")

    # NotebookLM (signed out: degraded paths)
    c("nlm status", [])
    c("nlm bind", ["made-up-notebook"], NO, answer="y")
    c("nlm bind", ["-bad"], NO)
    c("nlm list", [], NO)
    c("nlm ask", ["what is attention"], name="lgit nlm ask (degraded: local sources)")
    c("nlm ask", [""], NO)
    c("nlm sync", [], NO)
    c("nlm status", ["-p", "ghost"], NO)

    # Remote bridge and agents
    c("remote init-hooks", [])
    c("remote init-hooks", ["--url", "ftp://x"], NO)
    c("remote publish", ["claude", "https://claude.ai/code/session_1"])
    c("remote publish", ["claude", "javascript:alert(1)"], NO)
    c("remote list", [], says="claude")
    c("remote open", ["claude"], name="lgit remote open (no display: prints the link)")
    c("remote open", ["nobody"], NO)

    # Orca (no runtime)
    c("worktree list", [])
    c("worktree create", ["qa-wt"])
    c("worktree create", ["qa-wt"], NO)
    c("worktree switch", ["main"])
    c("worktree switch", ["wt-nope"], NO)
    c("worktree remove", ["wt-qa-wt"])
    c("worktree remove", ["wt-qa-wt"], NO)

    # Bootstrap
    c("bootstrap", [str(paper), "--dir", str(base / "boot"), "--name", "boot"])
    c("bootstrap", [str(base / "nowhere"), "--dir", str(base / "boot2")], NO)

    # Plugins and updates (no network)
    c("plugin list", [], says="overleaf")
    c("plugin update", ["overleaf"], NO, answer="n", name="lgit plugin update (no network)")
    c("plugin update", ["ghost"], NO)
    c("plugin reset", ["overleaf"])
    c("plugin reset", ["ghost"], NO)
    c("update", ["--check"], NO, name="lgit update --check (no network)")
    c("update", [], NO, "development checkout", name="lgit update from a source checkout")

    # Server on this machine
    port = free_port()
    cli.serve("ui", ["ui", "--port", str(port)], port, "lgit ui serves the Web IDE")
    c("ui", ["--port", "99999"], NO)
    c("up", ["--port", str(port)])
    c("logs", [])
    c("up", ["--port", str(port)], name="lgit up twice")
    c("down", [])
    c("down", [], name="lgit down when stopped")
    c("up", ["--port", "0"], NO)
    follow = subprocess.Popen(
        cli.argv(["logs", "--follow"]), env=cli.env, cwd=paper, stdout=subprocess.PIPE
    )
    time.sleep(2)
    cli.check("logs", "lgit logs --follow keeps running", follow.poll() is None)
    follow.terminate()
    follow.wait(10)

    # Remote machines
    c("serve status", [])
    c("serve status", ["--json"], says="{")
    c("serve token", [], NO, name="lgit serve token while off")
    c("up", ["--port", str(port)], name="lgit up before serve on")
    c("serve on", [])
    c("serve share", [])
    c("serve share", ["on"], NO, says="yours to decide")
    c("serve share", ["maybe"], NO, says="lgit serve share on")
    c("serve token", [])
    c("serve projects", [], says="matrix")
    c("serve open", [], name="lgit serve open (no display: prints the link)")
    c("serve import-cookies", ["overleaf"], NO, name="serve import-cookies: empty stdin")
    c("serve import-cookies", ["dropbox"], NO)
    c("serve off", [])
    c("serve off", [], name="lgit serve off twice")
    c("down", [])
    c("connect scan", [])
    c("connect list", [])
    c("connect add", ["pc", "--address", "192.0.2.1", "--user", "me"], says="ssh-copy-id")
    c("connect add", ["pc", "--address", "192.0.2.2", "--user", "me"], NO, "already")
    c("connect add", ["-oProxyCommand=x", "--address", "h", "--user", "u"], NO)
    c("connect add", ["pc", "--address", "-oProxyCommand=x", "--user", "u"], NO)
    for command in ("connect open", "connect stop", "connect remove"):
        c(command, ["ghost"], NO)
    c("connect login", ["ghost", "overleaf"], NO)
    c("connect list", [], says="pc")
    c("connect open", ["pc"], NO, name="connect open: SSH refused")
    c("connect stop", ["pc"], name="connect stop when not connected")
    c("connect login", ["pc", "overleaf"], NO, name="connect login: not connected")
    c("connect login", ["pc", "dropbox"], NO)
    c("connect remove", ["pc"], answer="y")

    # MCP over stdio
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
    for text, name, path in (
        (json.dumps(hello) + "\n", "lgit mcp answers initialize over stdio", OK),
        ("not json\n", "lgit mcp survives a broken line", NO),
    ):
        proc = subprocess.Popen(
            cli.argv(["mcp"]),
            env=cli.env,
            cwd=paper,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert proc.stdin and proc.stdout
        proc.stdin.write(text)
        proc.stdin.flush()
        if path == OK:
            ready, _, _ = select.select([proc.stdout], [], [], 20)
            reply = proc.stdout.readline() if ready else ""
            cli.check("mcp", name, "serverInfo" in reply, path, reply)
        else:
            time.sleep(2)
            cli.check("mcp", name, proc.poll() is None, path, "server exited")
        proc.kill()
        proc.wait(10)

    # VS Code: nothing is downloaded without a person, and the sandbox has no network
    c("vscode status", [], says="Not installed")
    c("vscode install", [], NO, "terminal")
    c("vscode install", [], NO, answer="n", name="lgit vscode install <declined>")
    c("vscode install", [], NO, "download", answer="y", name="lgit vscode install <no network>")
    fake_code_server.plant(base / "app")
    c("vscode install", [], says="already installed")
    c("vscode status", [], says="Not running")
    c("vscode remove", [], NO, "terminal")
    c("vscode remove", [], says="Removed", answer="y")

    # Project lifecycle: import (plain -> init-git, re-attach) & delete (unregister/trash/permanent)
    imp_plain = base / "papers" / "imp-plain"
    imp_plain.mkdir(parents=True)
    (imp_plain / "main.tex").write_text("\\documentclass{article}\n", encoding="utf-8")
    c("project import", [str(imp_plain)], NO, "not a Git")
    c("project import", [str(imp_plain), "--init-git", "--name", "imp-cli"])
    c("project delete", ["imp-cli", "--mode", "bad"], NO, "Unknown mode")
    c("project delete", ["imp-cli", "--mode", "trash"], NO, "--confirm")
    c("project delete", ["imp-cli", "--mode", "unregister"])
    c("project import", [str(imp_plain), "--name", "imp-cli"], says="Re-attached")
    c("project delete", ["imp-cli", "--mode", "trash", "--confirm", "imp-cli"])
    imp_perm = make_paper(base / "papers" / "imp-perm")
    c("project import", [str(imp_perm), "--name", "imp-perm"])
    c("project delete", ["imp-perm", "--mode", "permanent", "--confirm", "imp-perm"])
    c("project use", ["matrix"])

    # Removal
    c("project remove", ["second"])
    c("project remove", ["second"], NO)
    c("unregister", [str(base / "boot")], name="lgit unregister <bootstrapped>")
    c("unregister", [str(base / "nowhere")], NO)
    return cli.results


def main(out: Path) -> int:
    with tempfile.TemporaryDirectory(prefix="lgit-matrix-cli-") as tmp:
        base = Path(tmp)
        results = run_matrix(base)
        env = sandbox.make(base)
        subprocess.run(["tmux", "-L", "leafgit", "kill-server"], env=env, capture_output=True)
    ran = {r.item for r in results}
    missing = [name for name in commands() if name not in ran]
    out.write_text(
        json.dumps({"inventory": commands(), "results": [asdict(r) for r in results]}),
        encoding="utf-8",
    )
    failed = [r for r in results if not r.passed]
    print(f"CLI: {len(results)} cases, {len(failed)} failed, {len(missing)} commands not run")
    for r in failed:
        print(f"  FAIL {r.case}: {r.detail}")
    for name in missing:
        print(f"  NOT RUN lgit {name}")
    return 1 if failed or missing else 0


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1])))
