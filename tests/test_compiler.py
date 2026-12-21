"""TDD tests for leafgit.compiler."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from leafgit.compiler import LatexCompiler, parse_latex_log


def test_parse_latex_log_extracts_errors_and_warnings() -> None:
    sample_log = """
This is pdfTeX, Version 3.141592653
./main.tex:12: Undefined control sequence.
l.12 \\badmacro
! Missing $ inserted.
l.25 x_1
LaTeX Warning: Reference `fig:missing' on page 1 undefined on input line 30.
Package natbib Warning: Citation `unknown2025' on page 2 undefined on input line 42.
"""
    errors, warnings = parse_latex_log(sample_log)
    assert len(errors) == 2
    assert errors[0].file == "main.tex"
    assert errors[0].line == 12
    assert "Undefined control sequence" in errors[0].message
    assert errors[1].line == 25
    assert "Missing $ inserted" in errors[1].message

    assert len(warnings) == 2
    assert warnings[0].line == 30
    assert warnings[1].line == 42


def test_compile_success_with_latexmk_and_pdflatex(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "main.tex").write_text("\\documentclass{article}\\begin{document}Hi\\end{document}")

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        (tmp_path / "main.pdf").write_bytes(b"%PDF-1.4\n%fake\n")
        return subprocess.CompletedProcess(
            args=cmd, returncode=0, stdout="Output written on main.pdf (1 page).", stderr=""
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    compiler = LatexCompiler()

    res_pdf = compiler.compile(tmp_path, main_tex="main.tex", engine="pdflatex")
    assert res_pdf.success is True
    assert res_pdf.pdf_path == str(tmp_path / "main.pdf")
    assert res_pdf.engine == "pdflatex"
    assert res_pdf.errors == []

    res_mk = compiler.compile(tmp_path, main_tex="main.tex", engine="latexmk")
    assert res_mk.success is True
    assert res_mk.engine == "latexmk"


def test_compile_failure_parses_log_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\\oops\\end{document}"
    )

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        (tmp_path / "main.log").write_text(
            "./main.tex:1: Undefined control sequence.\n", encoding="utf-8"
        )
        return subprocess.CompletedProcess(
            args=cmd, returncode=1, stdout="", stderr="Compile failed"
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    compiler = LatexCompiler()
    res = compiler.compile(tmp_path, main_tex="main.tex", engine="xelatex")
    assert res.success is False
    assert res.pdf_path is None
    assert len(res.errors) == 1
    assert res.errors[0].line == 1


def test_compile_missing_tex_unsupported_engine_binary_missing_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    compiler = LatexCompiler()

    # Missing main.tex
    res_missing = compiler.compile(tmp_path, main_tex="missing.tex")
    assert res_missing.success is False
    assert "not found" in res_missing.errors[0].message

    (tmp_path / "main.tex").write_text("hi", encoding="utf-8")

    # Unsupported engine
    with pytest.raises(ValueError, match="Unsupported LaTeX engine"):
        compiler.compile(tmp_path, main_tex="main.tex", engine="unknown_engine")

    # Binary not installed
    monkeypatch.setattr(subprocess, "run", MagicMock(side_effect=FileNotFoundError("pdflatex")))
    res_bin = compiler.compile(tmp_path, main_tex="main.tex", engine="lualatex")
    assert res_bin.success is False
    assert "not installed" in res_bin.errors[0].message

    # Timeout
    monkeypatch.setattr(
        subprocess,
        "run",
        MagicMock(side_effect=subprocess.TimeoutExpired(cmd="pdflatex", timeout=5)),
    )
    res_to = compiler.compile(tmp_path, main_tex="main.tex", engine="pdflatex", timeout=5)
    assert res_to.success is False
    assert "timed out" in res_to.errors[0].message


def test_parse_latex_log_reports_overfull_boxes() -> None:
    log = (
        "Overfull \\hbox (12.5pt too wide) in paragraph at lines 40--42\n"
        "Overfull \\vbox (3.0pt too high) has occurred while \\output is active []\n"
        "Overfull \\hbox (7.1pt too wide) detected at line 88\n"
        "Underfull \\hbox (badness 10000) in paragraph at lines 5--6\n"
    )
    errors, warnings = parse_latex_log(log)
    assert errors == []
    assert [w.line for w in warnings] == [40, None, 88]
    assert all(w.message.startswith("Overfull") for w in warnings)


def test_each_warning_is_reported_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A single engine pass prints to stdout what it also writes to the .log."""
    line = "LaTeX Warning: Reference `x' on page 1 undefined on input line 5."
    (tmp_path / "main.tex").write_text("x", encoding="utf-8")

    def fake_run(cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        (tmp_path / "main.log").write_text(line + "\n", encoding="utf-8")
        (tmp_path / "main.pdf").write_bytes(b"%PDF")
        return subprocess.CompletedProcess(cmd, 0, line + "\n", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    result = LatexCompiler().compile(project_dir=tmp_path, main_tex="main.tex", engine="pdflatex")
    assert [w.line for w in result.warnings] == [5]


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def test_clean_build_files_deletes_only_untracked_build_outputs(tmp_path: Path) -> None:
    from leafgit.compiler import clean_build_files

    repo = tmp_path / "paper"
    (repo / "sections").mkdir(parents=True)
    (repo / "figs").mkdir()
    (repo / "others").mkdir()
    (repo / ".git-like").mkdir()
    (repo / "main.tex").write_text("\\includegraphics{figs/plot.pdf}\n", encoding="utf-8")
    (repo / "refs.bib").write_text("@misc{a, title={x}}\n", encoding="utf-8")
    (repo / "tracked.aux").write_text("committed", encoding="utf-8")
    (repo / "figs" / "plot.tex").write_text("standalone", encoding="utf-8")
    (repo / "figs" / "plot.pdf").write_text("figure", encoding="utf-8")  # included: kept
    (repo / "other.tex").write_text("x", encoding="utf-8")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    stale = {
        "main.aux": "a",
        "main.bbl": "bbl",
        "main.blg": "b",
        "main.log": "l",
        "main.synctex.gz": "s",
        "main.pdf": "pdf",
        "sections/part.aux": "a",
        "other.pdf": "built",  # a sibling .tex, not included anywhere
    }
    for name, text in stale.items():
        (repo / name).write_text(text, encoding="utf-8")
    (repo / "others" / "keep.aux").write_text("data", encoding="utf-8")
    (repo / "notes.pdf").write_text("no sibling tex", encoding="utf-8")
    (repo / "_minted-main").mkdir()
    (repo / "_minted-main" / "x.pyg").write_text("cache", encoding="utf-8")
    (repo / "link.aux").symlink_to(repo / "refs.bib")
    (repo / "adir.aux").mkdir()  # a folder named like a build file

    done = clean_build_files(repo)

    assert set(done["removed"]) == {*stale, "_minted-main/"}  # type: ignore[call-overload]
    assert done["count"] == len(stale) + 1 and done["bytes"] > 0
    for kept in (
        "tracked.aux",
        "figs/plot.pdf",
        "others/keep.aux",
        "notes.pdf",
        "refs.bib",
        "main.tex",
        "link.aux",
    ):
        assert (repo / kept).exists(), kept
    assert (repo / "adir.aux").is_dir()


def test_clean_build_files_keeps_bbl_without_bib_and_works_outside_git(tmp_path: Path) -> None:
    from leafgit.compiler import clean_build_files

    (tmp_path / "main.tex").write_text("x", encoding="utf-8")
    (tmp_path / "main.bbl").write_text("the only bibliography", encoding="utf-8")
    (tmp_path / "main.aux").write_text("a", encoding="utf-8")
    done = clean_build_files(tmp_path)  # not a Git repository: nothing is tracked
    assert done["removed"] == ["main.aux"]
    assert (tmp_path / "main.bbl").exists()


def test_clean_build_files_survives_a_missing_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from leafgit import compiler

    (tmp_path / "main.aux").write_text("a", encoding="utf-8")

    def boom(*_a: object, **_k: object) -> None:
        raise OSError("no git")

    monkeypatch.setattr(compiler.subprocess, "run", boom)
    assert compiler.clean_build_files(tmp_path)["removed"] == ["main.aux"]


def test_compile_clean_runs_the_clean_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "main.tex").write_text("\\documentclass{article}", encoding="utf-8")
    (tmp_path / "main.aux").write_text("stale", encoding="utf-8")
    seen: list[bool] = []

    def fake_run(cmd: list[str], **kwargs: object) -> MagicMock:
        if cmd[0] == "git":  # `git ls-files` fails (not a repository): nothing is tracked
            return MagicMock(returncode=128, stdout=b"")
        seen.append((tmp_path / "main.aux").exists())
        (tmp_path / "main.pdf").write_bytes(b"%PDF")
        return MagicMock(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    result = LatexCompiler().compile(tmp_path, clean=True)
    assert result.success and seen == [False]


def test_compile_writes_everything_into_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from leafgit.compiler import build_dir, log_path_for, pdf_path_for

    (tmp_path / "sections").mkdir()
    (tmp_path / "sections" / "a.tex").write_text("a", encoding="utf-8")
    (tmp_path / "others").mkdir()
    (tmp_path / "others" / "x.tex").write_text("x", encoding="utf-8")
    (tmp_path / "paper").mkdir()
    (tmp_path / "paper" / "main.tex").write_text("\\documentclass{article}", encoding="utf-8")
    seen: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        seen.append(cmd)
        (tmp_path / "build" / "main.pdf").write_bytes(b"%PDF-1.4\n")
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr("shutil.which", lambda name: None)  # the engine alone

    res = LatexCompiler().compile(tmp_path, main_tex="paper/main.tex", engine="pdflatex")

    assert res.success and res.pdf_path == str(tmp_path / "build" / "main.pdf")
    assert "-output-directory=build" in seen[0]
    assert (tmp_path / "build" / "sections").is_dir()  # \include writes sections/a.aux there
    assert not (tmp_path / "build" / "others").exists()
    assert build_dir(tmp_path) == tmp_path / "build"
    assert pdf_path_for(tmp_path, "paper/main.tex") == tmp_path / "build" / "main.pdf"
    assert log_path_for(tmp_path, "paper/main.tex") == tmp_path / "build" / "main.log"
    # With nothing built yet the path is still in build/
    assert pdf_path_for(tmp_path, "other.tex") == tmp_path / "build" / "other.pdf"


def test_compile_uses_outdir_with_latexmk_and_reads_an_older_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from leafgit.compiler import pdf_path_for

    (tmp_path / "main.tex").write_text("x", encoding="utf-8")
    (tmp_path / "main.pdf").write_bytes(b"old")  # built by an earlier release, beside the sources
    assert pdf_path_for(tmp_path, "main.tex") == tmp_path / "main.pdf"
    seen: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        seen.append(cmd)
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    LatexCompiler().compile(tmp_path, engine="latexmk")
    assert "-outdir=build" in seen[0]


def test_clean_build_files_empties_build_but_keeps_tracked_files(tmp_path: Path) -> None:
    from leafgit.compiler import clean_build_files

    repo = tmp_path / "paper"
    (repo / "build" / "sections").mkdir(parents=True)
    (repo / "build" / "kept").mkdir()
    (repo / "main.tex").write_text("x", encoding="utf-8")
    (repo / "build" / "kept" / "note.txt").write_text("tracked", encoding="utf-8")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-f", "-A")
    _git(repo, "commit", "-qm", "base")
    (repo / "build" / "main.pdf").write_text("pdf", encoding="utf-8")
    (repo / "build" / "sections" / "a.aux").write_text("aux", encoding="utf-8")

    done = clean_build_files(repo)

    assert set(done["removed"]) == {"build/main.pdf", "build/sections/a.aux"}  # type: ignore[call-overload]
    assert (repo / "build" / "kept" / "note.txt").exists()
    assert not (repo / "build" / "sections").exists()
    # A tidy build folder goes away completely
    (repo / "build" / "kept" / "note.txt").unlink()
    _git(repo, "rm", "-q", "--cached", "build/kept/note.txt")
    (repo / "build" / "x.log").write_text("l", encoding="utf-8")
    assert clean_build_files(repo)["count"] == 1
    assert not (repo / "build").exists()


def test_build_folder_ignores_itself_in_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "paper"
    repo.mkdir()
    (repo / "main.tex").write_text("x", encoding="utf-8")
    _git(repo, "init", "-q", "-b", "main")  # no .gitignore at all

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        (repo / "build" / "main.pdf").write_bytes(b"%PDF-1.4\n")
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    LatexCompiler().compile(repo, engine="pdflatex")
    monkeypatch.undo()

    status = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "build" not in status


def test_compile_auto_cleans_stale_aux_and_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "paper_stale"
    repo.mkdir()
    (repo / "main.tex").write_text("\\documentclass{article}\n\\begin{document}Hi\\end{document}\n")
    (repo / "build").mkdir()
    (repo / "build" / "main.aux").write_text("corrupt aux\n", encoding="utf-8")

    calls = {"n": 0}

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[object]:
        if cmd and cmd[0] == "git":
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout=b"", stderr=b"")
        calls["n"] += 1
        if calls["n"] == 1:
            return subprocess.CompletedProcess(
                args=cmd,
                returncode=1,
                stdout="(build/main.aux:1: Undefined control sequence.)",
                stderr="",
            )
        (repo / "build" / "main.pdf").write_bytes(b"%PDF-1.4\n")
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    res = LatexCompiler().compile(repo, engine="pdflatex", clean=False)
    assert res.success is True and calls["n"] == 2
