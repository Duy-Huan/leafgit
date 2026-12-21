"""LaTeX Workshop style helpers: outline, problems, word count, refs, SyncTeX, front ends."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from leafgit import cli, latex_tools
from leafgit.mcp_server import MCP_TOOL_FUNCTIONS
from leafgit.registry import ProjectRegistry
from leafgit.web import app as web_app_module

MAIN = r"""\documentclass{article}
\usepackage{graphicx}
\begin{document}
\section{Intro \textbf{here}}\label{sec:intro}
We study the problem of citing \cite{key1} as in Section~\ref{sec:intro}. % hidden comment words
\input{sections/method}
\include{chapters/two}
\input{missing}
\input{sections/method}
\begin{figure}
  \includegraphics{a.png}
  \caption[short]{A {nested} caption}
  \label{fig:a}
\end{figure}
\begin{table*}
  tab without caption
\end{table*}
\begin{figure}
unterminated
\paragraph{Para}
\end{document}
"""
METHOD = "\\subsection*{Method}\nEquation $x+y$ and \\begin{equation}a=b\\end{equation} ok.\n"


@pytest.fixture
def paper(tmp_path: Path) -> Path:
    root = tmp_path / "p"
    (root / "sections").mkdir(parents=True)
    (root / "chapters").mkdir()
    (root / "main.tex").write_text(MAIN, encoding="utf-8")
    (root / "sections" / "method.tex").write_text(METHOD, encoding="utf-8")
    (root / "chapters" / "two.tex").write_text(
        "\\chapter{Two}\n\\input{sections/method}\n", "utf-8"
    )
    (root / "refs.bib").write_text(
        "@article{key1, title={Good Paper}, author={A. Author}, year={2020}}\n", "utf-8"
    )
    (root / ".leafgit").mkdir()
    (root / ".leafgit" / "x.bib").write_text("@article{hidden, title={x}}\n", "utf-8")
    return root


def test_source_files_follow_inputs_once_and_skip_unsafe(paper: Path) -> None:
    files = latex_tools.source_files(paper, "main.tex")
    assert files == ["main.tex", "sections/method.tex", "chapters/two.tex"]
    assert latex_tools.source_files(paper, "ghost.tex") == []
    (paper / "evil.tex").write_text("\\input{../outside}\n", encoding="utf-8")
    (paper.parent / "outside.tex").write_text("x", encoding="utf-8")
    assert latex_tools.source_files(paper, "evil.tex") == ["evil.tex"]


def test_outline_lists_sections_floats_and_labels(paper: Path) -> None:
    items = latex_tools.outline(paper, "main.tex")
    summary = [(i["kind"], i["title"], i["file"], i["line"]) for i in items]
    assert ("section", "Intro here", "main.tex", 4) in summary
    assert ("label", "sec:intro", "main.tex", 4) in summary
    assert ("figure", "A nested caption", "main.tex", 10) in summary
    assert ("table", "", "main.tex", 15) in summary
    assert ("figure", "", "main.tex", 18) in summary
    assert ("label", "fig:a", "main.tex", 13) in summary
    assert ("section", "Method", "sections/method.tex", 1) in summary
    assert ("section", "Two", "chapters/two.tex", 1) in summary
    assert items[0]["file"] == "main.tex" and items[0]["level"] == 2
    assert next(i for i in items if i["title"] == "Two")["level"] == 1


def test_word_count_counts_prose_only(paper: Path) -> None:
    report = latex_tools.word_count(paper, "main.tex")
    assert report["method"] == "builtin"
    assert report["files"]["main.tex"] >= 12
    assert "hidden" not in str(report)
    assert report["files"]["sections/method.tex"] == 4
    assert report["words"] == sum(report["files"].values())
    assert latex_tools._count_words("no document env here, only 5 words") == 7


LOG = r"""This is pdfTeX
(./main.tex (./sections/method.tex
main.tex:7: Undefined control sequence.
! Undefined control sequence.
<recently read> \foo

l.7 \foo
          x
)
! LaTeX Error: Something broke.

See the LaTeX manual.
l.12 text
LaTeX Warning: Reference `x' on page 1 undefined on input line 22.
Package hyperref Warning: Token not allowed
(hyperref)                 in a PDF string on input line 30.
Overfull \hbox (3.0pt too wide) in paragraph at lines 5--6
Underfull \vbox (badness 10000) has occurred while \output is active
LaTeX Warning: Reference `x' on page 1 undefined on input line 22.
) )
"""


def test_parse_problems_tracks_files_and_dedups() -> None:
    items = latex_tools.parse_problems(LOG, "main.tex")
    by_msg = {i["message"][:20]: i for i in items}
    first = items[0]
    assert first == {
        "severity": "error",
        "message": "Undefined control sequence.",
        "file": "main.tex",
        "line": 7,
    }
    assert sum(1 for i in items if i["severity"] == "error") == 2  # the `!` twin is dropped
    broke = by_msg["LaTeX Error: Somethi"]
    assert (broke["file"], broke["line"]) == ("main.tex", 12)
    ref = by_msg["Reference `x' on pag"]
    assert (ref["severity"], ref["line"]) == ("warning", 22)
    assert sum(1 for i in items if "Reference" in i["message"]) == 1
    token = by_msg["Token not allowed in"]
    assert token["line"] == 30 and "PDF string" in token["message"]
    boxes = [i for i in items if i["severity"] == "badbox"]
    assert [b["line"] for b in boxes] == [5, None]
    assert latex_tools.parse_problems("! Oops\nplain\n", "m.tex")[0]["line"] is None


def test_problems_reads_the_log_beside_the_main_file(paper: Path) -> None:
    missing = latex_tools.problems(paper, "main.tex")
    assert missing["log_found"] is False and missing["problems"] == []
    (paper / "main.log").write_text(LOG, encoding="utf-8")
    report = latex_tools.problems(paper, "main.tex")
    assert report["log_found"] and report["errors"] == 2
    assert report["warnings"] == 2 and report["badboxes"] == 2


def test_completions_give_labels_and_cites_of_the_project(paper: Path) -> None:
    got = latex_tools.completions(paper, "main.tex")
    assert {label["key"] for label in got["labels"]} == {"sec:intro", "fig:a"}
    assert got["cites"] == [
        {"key": "key1", "title": "Good Paper", "author": "A. Author", "year": "2020"}
    ]


def _fake_run(stdout: str, calls: list[Any] | None = None) -> Any:
    def run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if calls is not None:
            calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout, "")

    return run


def test_synctex_forward_degrades_and_parses(paper: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    forward = latex_tools.synctex_forward
    assert forward(paper, "main.tex", "ghost.tex", 1)["available"] is False
    assert forward(paper, "main.tex", "../p.tex", 1)["available"] is False
    assert "Compile first" in forward(paper, "main.tex", "main.tex", 1)["reason"]
    (paper / "main.pdf").write_bytes(b"%PDF")
    monkeypatch.setattr(latex_tools.shutil, "which", lambda name: None)
    assert "not installed" in forward(paper, "main.tex", "main.tex", 1)["reason"]
    monkeypatch.setattr(latex_tools.shutil, "which", lambda name: "/usr/bin/synctex")

    def timeout(*args: Any, **kwargs: Any) -> None:
        raise subprocess.TimeoutExpired("synctex", 10)

    monkeypatch.setattr(latex_tools.subprocess, "run", timeout)
    assert "timed out" in forward(paper, "main.tex", "main.tex", 1)["reason"]
    monkeypatch.setattr(
        latex_tools.subprocess, "run", _fake_run("SyncTeX result begin\nSyncTeX result end\n")
    )
    assert "No PDF position" in forward(paper, "main.tex", "main.tex", 1)["reason"]
    calls: list[Any] = []
    out = (
        "SyncTeX result begin\nOutput:x.pdf\nPage:2\nx:72.0\ny:100.5\n"
        "h:70.0\nv:101.0\nW:300.0\nH:11.0\n"
    )
    monkeypatch.setattr(
        latex_tools.subprocess, "run", _fake_run(out + "SyncTeX result end\n", calls)
    )
    got = forward(paper, "main.tex", "sections/method.tex", 0, -3)
    assert got == {
        "available": True,
        "page": 2,
        "x": 72.0,
        "y": 100.5,
        "h": 70.0,
        "v": 101.0,
        "width": 300.0,
        "height": 11.0,
    }
    assert calls[0][3] == "1:0:sections/method.tex"
    only_page = "SyncTeX result begin\nPage:1\nSyncTeX result end\n"
    monkeypatch.setattr(latex_tools.subprocess, "run", _fake_run(only_page))
    assert forward(paper, "main.tex", "main.tex", 1)["x"] == 0.0
    # Multi-box output across pages MUST keep the FIRST Page block, not the trailing one
    multi_page = (
        "SyncTeX result begin\nPage:1\nx:50.0\ny:120.0\nh:48.0\nv:121.0\nW:200.0\nH:10.0\n"
        "Page:2\nx:99.0\ny:300.0\nh:90.0\nv:301.0\nW:100.0\nH:10.0\nSyncTeX result end\n"
    )
    monkeypatch.setattr(latex_tools.subprocess, "run", _fake_run(multi_page))
    first_box = forward(paper, "main.tex", "main.tex", 1)
    assert first_box["page"] == 1 and first_box["h"] == 48.0 and first_box["v"] == 121.0


def test_front_ends(config_dir: Path, paper: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ProjectRegistry(config_dir=config_dir).add_project(
        name="p", local_path=paper, overleaf_id="ol_p", main_tex="main.tex"
    )
    (paper / "main.log").write_text(LOG, encoding="utf-8")
    client = TestClient(web_app_module.create_app(config_dir=config_dir))
    assert any(i["kind"] == "section" for i in client.get("/api/latex/outline").json()["outline"])
    assert client.get("/api/latex/problems").json()["errors"] == 2
    assert client.get("/api/latex/wordcount").json()["words"] > 0
    assert client.get("/api/latex/completions").json()["cites"][0]["key"] == "key1"
    res = client.post("/api/latex/synctex-forward", json={"file": "main.tex", "line": 4})
    assert res.json()["available"] is False
    assert client.post("/api/latex/synctex-forward", json={"line": 4}).status_code == 422

    assert MCP_TOOL_FUNCTIONS["latex_outline"]()["project"] == "p"
    assert MCP_TOOL_FUNCTIONS["latex_problems"]()["errors"] == 2
    assert MCP_TOOL_FUNCTIONS["latex_word_count"]()["words"] > 0

    runner = CliRunner()
    out = runner.invoke(cli.app, ["latex", "outline"])
    assert out.exit_code == 0 and "section: Intro here  [main.tex:4]" in out.output
    out = runner.invoke(cli.app, ["latex", "wordcount"])
    assert out.exit_code == 0 and "total" in out.output
    out = runner.invoke(cli.app, ["latex", "problems"])
    assert out.exit_code == 1 and "2 error(s)" in out.output
    (paper / "main.log").write_text("all fine\n", encoding="utf-8")
    out = runner.invoke(cli.app, ["latex", "problems"])
    assert out.exit_code == 0 and "0 error(s)" in out.output
    (paper / "main.log").unlink()
    out = runner.invoke(cli.app, ["latex", "problems"])
    assert out.exit_code == 1 and "lgit compile" in out.output


def test_explicit_extension_and_unclosed_group(paper: Path) -> None:
    (paper / "odd.tex").write_text("\\input{sections/method.tex}\n\\section{Unclosed\n", "utf-8")
    items = latex_tools.outline(paper, "odd.tex")
    assert [i["title"] for i in items if i["kind"] == "section"] == ["Unclosed", "Method"]


def test_build_paths_are_in_the_build_folder_with_an_older_build_as_fallback(paper: Path) -> None:
    assert latex_tools._build_path("log", paper, "main.tex") == paper / "build" / "main.log"
    assert latex_tools._build_path("pdf", paper, "main.tex") == paper / "build" / "main.pdf"
    (paper / "main.log").write_text(LOG, encoding="utf-8")  # built by an earlier release
    assert latex_tools.problems(paper, "main.tex")["errors"] == 2
