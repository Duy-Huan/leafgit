"""A click in the PDF lands on the clicked word in the .tex source (line AND column).

Real compile of a two-file, two-column paper (skipped when no `pdflatex`/`synctex`), plus
unit tests of the mapping with a synthetic synctex answer so the logic never goes untested.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from leafgit import synctex_mapper as sm
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app

MAIN = (
    "\\documentclass[twocolumn]{article}\n\\begin{document}\n\\section{Intro}\n"
    "Alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi.\n\n"
    "\\input{sections/body}\n\\end{document}\n"
)
BODY = (
    "\\section{Body}\n"
    "The quick brown fox jumps over the lazy dog and \\textbf{bold words} here. "
    "Second sentence has zebra quokka narwhal axolotl pangolin.\n"
    "Third line mentions platypus and wombat repeatedly.\n"
)
needs_tex = pytest.mark.skipif(
    not (shutil.which("pdflatex") and shutil.which("synctex") and shutil.which("pdftotext")),
    reason="pdflatex, synctex and pdftotext are needed for the real compile",
)


def _paper(tmp: Path) -> Path:
    (tmp / "sections").mkdir()
    (tmp / "main.tex").write_text(MAIN, encoding="utf-8")
    (tmp / "sections" / "body.tex").write_text(BODY, encoding="utf-8")
    return tmp


def _compile(root: Path) -> None:
    (root / "build").mkdir(exist_ok=True)
    subprocess.run(
        [
            "pdflatex",
            "-synctex=1",
            "-interaction=nonstopmode",
            "-output-directory=build",
            "main.tex",
        ],
        cwd=root,
        check=True,
        capture_output=True,
    )


def _word_box(root: Path, word: str) -> tuple[int, float, float]:
    """Page and centre (pt, origin top-left) of `word` as drawn in the PDF."""
    out = subprocess.run(
        ["pdftotext", "-bbox", str(root / "build" / "main.pdf"), "-"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    page = 0
    for ln in out.splitlines():
        if "<page " in ln:
            page += 1
        if f">{word}<" in ln:
            a = {k: float(v) for k, v in re.findall(r'(\w+)="([\d.]+)"', ln)}
            return page, (a["xMin"] + a["xMax"]) / 2, (a["yMin"] + a["yMax"]) / 2
    raise AssertionError(word)


@needs_tex
@pytest.mark.parametrize(
    ("word", "file", "line", "needle"),
    [
        ("quokka", "sections/body.tex", 2, "quokka"),
        ("wombat", "sections/body.tex", 3, "wombat"),
        ("kappa", "main.tex", 4, "kappa"),
    ],
)
def test_real_compile_click_lands_on_the_word(
    tmp_path: Path, word: str, file: str, line: int, needle: str
) -> None:
    root = _paper(tmp_path)
    _compile(root)
    page, x, y = _word_box(root, word)
    for extra in ({"selected_text": word}, {"word": word}):
        got = sm.synctex_inverse(root, "main.tex", page, x, y, **extra)  # type: ignore[arg-type]
        assert (got["file"], got["line"]) == (file, line)
        src = (root / file).read_text().splitlines()[line - 1]
        assert src[got["column"] : got["end_column"]] == needle  # type: ignore[index]
        assert got["stale"] is False
    resolved = sm.resolve_pdf_selection(root, "main.tex", page, x, y, word)
    assert (resolved.file_path, resolved.start_line, resolved.column) == (
        file,
        line,
        src.index(needle),
    )


@needs_tex
def test_real_compile_without_a_word_gives_the_line_and_a_stale_source_is_flagged(
    tmp_path: Path,
) -> None:
    root = _paper(tmp_path)
    _compile(root)
    page, x, y = _word_box(root, "wombat")
    got = sm.synctex_inverse(root, "main.tex", page, x, y)
    assert (got["file"], got["line"], got["column"]) == ("sections/body.tex", 3, None)
    # an edit after the compile moves the lines: the word is still found, the answer says stale
    body = root / "sections" / "body.tex"
    body.write_text("% new\n% lines\n" + BODY, encoding="utf-8")
    future = time.time() + 30
    os.utime(body, (future, future))
    got = sm.synctex_inverse(root, "main.tex", page, x, y, word="wombat")
    assert (got["line"], got["stale"]) == (5, True)


# ---- unit tests with a synthetic synctex answer ----------------------------------------


def _tex(tmp: Path, name: str = "a.tex", text: str = "one two three\nfour five six\n") -> Path:
    path = tmp / name
    path.write_text(text, encoding="utf-8")
    return path


def test_clean_word() -> None:
    assert sm.clean_word("“Hello,”") == "Hello"
    assert sm.clean_word("e\ufb03cient") == "efficient"
    assert sm.clean_word("two words") == ""
    assert sm.clean_word("...") == ""


def test_locate_word_prefers_exact_whole_word_nearest_the_anchor(tmp_path: Path) -> None:
    tex = _tex(
        tmp_path,
        text="the cat\n% the comment\nThe the\n\\theory the\nfoo\nbarn\nbar\n",
    )
    assert sm.locate_word(tex, "the", 1) == (1, 0, 3)
    assert sm.locate_word(tex, "the", 4) == (4, 8, 11)  # \theory is a command, not "the"
    assert sm.locate_word(tex, "The", 3) == (3, 0, 3)  # case-exact first
    assert sm.locate_word(tex, "THE", 3) == (3, 0, 3)  # then any case
    assert sm.locate_word(tex, "bar", 6) == (7, 0, 3)  # whole word beats "barn"
    assert sm.locate_word(tex, "ar", 6) == (6, 1, 3)  # a fragment (hyphenated word) last
    assert sm.locate_word(tex, "absent", 1) is None
    assert sm.locate_word(tex, "two words", 1) is None
    assert sm.locate_word(tex, "cat", None) == (1, 4, 7)


def test_locate_word_far_match_is_the_last_resort(tmp_path: Path) -> None:
    far = "\n" * 60 + "needle here\n"
    tex = _tex(tmp_path, text=far)
    assert sm.locate_word(tex, "needle", 1, window=5) == (61, 0, 6)
    tex2 = _tex(tmp_path, "b.tex", "\n" * 60 + "needle\n" + "\n" * 60 + "NEEDLE\n")
    assert sm.locate_word(tex2, "NEEDLE", 1, window=5) == (122, 0, 6)


def test_is_stale_handles_a_missing_file(tmp_path: Path) -> None:
    tex = _tex(tmp_path)
    assert sm._is_stale(tex, tmp_path / "nope.pdf") is False


def test_parse_maps_a_foreign_absolute_input_back_into_the_project(tmp_path: Path) -> None:
    _tex(tmp_path / "sections" if (tmp_path / "sections").mkdir() is None else tmp_path, "b.tex")
    out = "Input:/old/place/./sections/b.tex\nLine:2\n"
    got = sm._parse_synctex_output(out, tmp_path)
    assert got == ((tmp_path / "sections" / "b.tex").resolve(), 2)
    assert sm._parse_synctex_output("Input:/old/zzz.tex\nLine:2\n", tmp_path) is None


def _fake_hit(monkeypatch: pytest.MonkeyPatch, tex: Path, line: int) -> None:
    monkeypatch.setattr(sm, "_run_synctex_edit", lambda *_a: (tex.resolve(), line))


def test_resolve_with_word_gives_column_and_stale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tex = _tex(tmp_path)
    pdf = tmp_path / "build" / "a.pdf"
    pdf.parent.mkdir()
    pdf.write_bytes(b"%PDF")
    os.utime(pdf, (1, 1))
    _fake_hit(monkeypatch, tex, 2)
    got = sm.resolve_pdf_selection(tmp_path, "a.tex", 1, 1, 1, word="five")
    assert (got.start_line, got.column, got.end_column, got.stale) == (2, 5, 9, True)
    # a multi-word selection keeps the old line alignment; the anchor path keeps `stale`
    got = sm.resolve_pdf_selection(tmp_path, "a.tex", 1, 1, 1, selected_text="four five")
    assert (got.method, got.column) == ("synctex", None)
    got = sm.resolve_pdf_selection(tmp_path, "a.tex", 1, 1, 1, selected_text="qqqqqqqqqqqq")
    assert (got.method, got.stale) == ("anchor", True)


def test_resolve_fuzzy_fallback_adds_the_column(tmp_path: Path) -> None:
    _tex(tmp_path, "m.tex", "intro line\nthe unusual sentence about quokkas here\n")
    got = sm.resolve_pdf_selection(tmp_path, "m.tex", 1, 1, 1, selected_text="quokkas")
    assert (got.method, got.start_line, got.column, got.end_column) == ("fuzzy", 2, 27, 34)
    got = sm.resolve_pdf_selection(tmp_path, "m.tex", 1, 1, 1, selected_text="unusual sentence")
    assert (got.method, got.column) == ("fuzzy", None)


def test_inverse_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tex = _tex(tmp_path)
    _fake_hit(monkeypatch, tex, 1)
    got = sm.synctex_inverse(tmp_path, "a.tex", 1, 1, 1, word="six")
    assert (got["line"], got["column"], got["end_column"]) == (2, 10, 13)
    got = sm.synctex_inverse(tmp_path, "a.tex", 1, 1, 1, selected_text="one two")
    assert (got["line"], got["column"]) == (1, None)
    got = sm.synctex_inverse(tmp_path, "a.tex", 1, 1, 1, selected_text="qqqqqqqqqqqqqq")
    assert (got["line"], got["column"]) == (1, None)
    got = sm.synctex_inverse(tmp_path, "a.tex", 1, 1, 1)
    assert got["line"] == 1


def test_inverse_revise_pdf_maps_back_to_the_author_source_with_a_column(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tex(tmp_path, "main.tex", "intro\nThe \\DIFadd{shiny} result holds.\n")
    gen = _tex(
        tmp_path / "build" if (tmp_path / "build").mkdir() is None else tmp_path,
        "main_revise.tex",
        "x\nThe \\DIFadd{shiny} result holds.\n",
    )
    (tmp_path / "build" / "main_revise.pdf").write_bytes(b"%PDF")
    _fake_hit(monkeypatch, gen, 2)
    got = sm.synctex_inverse(tmp_path, "main.tex", 1, 1, 1, mode="revise", word="result")
    assert (got["file"], got["line"], got["method"]) == ("main.tex", 2, "revise_mapped")
    assert got["column"] == 19


def test_inverse_falls_back_when_synctex_has_no_hit(tmp_path: Path) -> None:
    _tex(tmp_path, "m.tex", "first\nthe quokka sentence\n")
    got = sm.synctex_inverse(tmp_path, "m.tex", 1, 1, 1, word="quokka")
    assert (got["file"], got["line"], got["column"], got["method"]) == ("m.tex", 2, 4, "fuzzy")


def test_routes_pass_the_word(
    tmp_path: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _tex(tmp_path / "p" if (tmp_path / "p").mkdir() is None else tmp_path, "main.tex").parent
    ProjectRegistry(config_dir=config_dir).add_project(
        name="p", local_path=root, overleaf_id="65f0a1b2c3d4e5f6a7b8c9d0", main_tex="main.tex"
    )
    monkeypatch.setattr(sm, "_run_synctex_edit", lambda *_a: ((root / "main.tex").resolve(), 1))
    client = TestClient(create_app(config_dir=config_dir))
    body = {"page": 1, "x_pt": 1, "y_pt": 1, "word": "six"}
    inv = client.post("/api/latex/synctex-inverse", json=body).json()
    assert (inv["line"], inv["column"]) == (2, 10)
    res = client.post("/api/ide/resolve-selection", json=body).json()
    assert (res["start_line"], res["column"], res["end_column"]) == (2, 10, 13)
