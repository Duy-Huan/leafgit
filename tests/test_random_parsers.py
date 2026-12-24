"""Random text through what reads and writes a paper: nothing may get lost (fixed seeds)."""

from __future__ import annotations

import random
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from leafgit.bib_manager import BibManager, parse_bibtex, rewrite_cite_keys_in_tex
from leafgit.claims import claims_in, copied_from, is_quote_of
from leafgit.diff_hunks import compute_minor_hunks, revert_single_hunk
from leafgit.fsutil import lines_of, save_source
from leafgit.latex_lint import lint
from leafgit.registry import ProjectRegistry
from leafgit.review_parser import split_review
from leafgit.scoped_edit import ScopedEditStore
from leafgit.web.app import create_app

VALUES = [
    "{A {Nested} Title}",
    '"Quoted, with comma"',
    "{Nguyễn, Văn and Trần, B.}",
    "2024",
    "jan",
    "tip",
    'tip # " Letters"',
    '"1~" # jan',
    "{50\\% of {\\'e}}",
    '"a {"} b"',
]
BETWEEN = [
    '@string{tip = "IEEE Trans. Image Process."}',
    '@string{x = "A, B"}',
    "% ---- Attention ----",
    "@comment{jabref-meta: databaseType:bibtex;}",
    '@preamble{ "\\newcommand{\\x}{y}" }',
]


def a_bib(rng: random.Random, count: int) -> tuple[str, dict[str, list[str]], list[str]]:
    """(file, the values of each entry, what stands between them)."""
    out: list[str] = []
    entries: dict[str, list[str]] = {}
    between = rng.sample(BETWEEN, rng.randrange(len(BETWEEN)))
    for n in range(count):
        if between and rng.random() < 0.6:
            out.append(between[len(entries) % len(between)])
        names = rng.sample(["title", "author", "journal", "month", "year", "note"], 4)
        values = {name: rng.choice(VALUES) for name in names}
        entries[f"k{n}"] = list(values.values())
        body = ",\n  ".join(f"{k} = {v}" for k, v in values.items())
        close = "\n" if rng.random() < 0.1 else "\n}"  # a brace that somebody forgot
        out.append(f"@article{{k{n},\n  {body}{rng.choice(['', ','])}{close}")
    kept = [b for b in between if b in out]
    return "\n\n".join(out) + rng.choice(["", "\n"]), entries, kept


def bare(text: str) -> str:
    """The words of BibTeX without the braces and quotes, which may change their form."""
    return re.sub(r'[\s{}"]+', "", text)


@pytest.mark.parametrize("seed", range(4))
def test_adding_and_deleting_references_keeps_the_rest_of_the_file(
    tmp_path: Path, seed: int
) -> None:
    rng, bib = random.Random(seed), tmp_path / "refs.bib"
    for _ in range(40):
        text, entries, between = a_bib(rng, rng.randrange(1, 6))
        bib.write_text(text, encoding="utf-8")
        assert [e.cite_key for e in parse_bibtex(text)] == list(entries), text
        gone = rng.choice([*entries, None])
        BibManager().add_entry(bib, "@book{new, title={Something Else}, month=feb}")
        if gone:
            assert BibManager().delete_entry(bib, gone)
        now = bib.read_text(encoding="utf-8")
        assert [e.cite_key for e in parse_bibtex(now)] == [k for k in entries if k != gone] + [
            "new"
        ]
        for part in between:
            assert part in now, (part, text, now)
        for entry in parse_bibtex(now)[:-1]:
            for value in entries[entry.cite_key]:
                assert bare(value) in bare(entry.raw_bibtex), (value, text, now)
                if value in ("jan", "tip"):  # a macro stays one
                    assert re.search(rf"=\s*{value}\b", entry.raw_bibtex), (text, now)
        assert re.search(r"month\s*=\s*feb\b", now)
        BibManager().add_entry(bib, "@book{new, title={Something Else}, month=feb}")
        assert bib.read_text(encoding="utf-8") == now


def test_a_new_key_leaves_every_other_byte_of_the_sources(tmp_path: Path) -> None:
    source = b"caf\xe9 \\cite{old}\r\n\x0c\\citep[see][]{a, old}\r\n"
    (tmp_path / "a.tex").write_bytes(source)
    assert rewrite_cite_keys_in_tex(tmp_path, {"old": "new"}) == {"a.tex": 2}
    assert (tmp_path / "a.tex").read_bytes() == source.replace(b"old", b"new")


def test_saving_through_a_link_keeps_the_link(tmp_path: Path) -> None:
    (tmp_path / "shared.bib").write_text("old", encoding="utf-8")
    (tmp_path / "refs.bib").symlink_to("shared.bib")
    save_source(tmp_path / "refs.bib", "new")
    assert (tmp_path / "refs.bib").is_symlink()
    assert (tmp_path / "shared.bib").read_text(encoding="utf-8") == "new"


REVIEW = [
    "Reviewer 1:",
    "## Referee #2",
    "**Associate Editor**",
    "Dear authors,",
    "1. The method is unclear in Section 3.",
    "   - see also Table 2",
    "- Minor: typo in line 4",
    "Major concerns:",
    "# Strengths",
    "Weaknesses",
    "Why is $\\alpha = 0.5$?",
    "Phản biện 2",
    "Câu hỏi 1: tại sao?",
    "",
    "",
    "2) Compare with [12].",
    "ok",
    "Thank you.",
]


@pytest.mark.parametrize("seed", range(3))
def test_no_word_of_a_review_is_lost(seed: int) -> None:
    rng = random.Random(seed)
    for _ in range(300):
        lines = rng.choices(REVIEW, k=rng.randrange(12))
        found = split_review(rng.choice(["\n", "\r\n"]).join(lines), "R1")
        text = "\n".join(c.text for c in found)
        for line in lines:  # headings and names become labels; every sentence must stay
            if line.endswith((".", "?")) and line[:1] not in "#*":
                words = re.sub(r"^\s*(?:\d[.)]|-)\s+", "", line)
                assert words in text, (lines, text)
        assert all(c.text.strip() for c in found)


def test_a_paragraph_that_ends_with_a_colon_is_no_heading() -> None:
    text = "Major concerns: the proof is wrong.\nI also doubt the following:"
    assert [c.text for c in split_review(text + "\n\n1. Table 2 has no units.", "R1")] == [
        text,
        "Table 2 has no units.",
    ]


TEX = [
    "\\section{A}",
    "\\begin{itemize}",
    "\\end{itemize}",
    "\\item b",
    "{",
    "}",
    "$x$",
    "$",
    "\\(",
    "\\]",
    "%",
    "% \\cite{x}",
    "\\verb|{$|",
    "\\begin{verbatim}",
    "\\end{verbatim}",
    "\\cite{smith2020}",
    "We gain 28.4 BLEU~\\cite{a,b}.",
    "Tiếng Việt.",
    "\\begin{",
    "\\\\",
    "\\",
    "\x0c",
    "\u2028",
]


@pytest.mark.parametrize("seed", range(3))
def test_readers_of_latex_stand_any_text(tmp_path: Path, seed: int) -> None:
    rng = random.Random(seed)
    for _ in range(12):
        text = rng.choice(["\n", " ", "\r\n", ""]).join(rng.choices(TEX, k=rng.randrange(14)))
        (tmp_path / "main.tex").write_text(text, encoding="utf-8", newline="")
        count = len(re.split(r"\r\n|\r|\n", text))
        for problem in lint(tmp_path, "main.tex", "main.tex", text):
            assert 1 <= problem["line"] <= count, (text, problem)
        for claim in claims_in(text):
            assert 1 <= claim.line <= count, (text, claim)
        copied_from(text, text)
        is_quote_of(text, text)


ODD_LINES = ["a", "b", "", "x\x0cy", "x\u2028y", "x\x85y", "é", "c", "d", "\\end{x}"]


@pytest.mark.parametrize("seed", range(3))
def test_edits_of_lines_touch_only_those_lines(sample_git_repo: Path, seed: int) -> None:
    """The editor counts lines as TeX does; a form feed or U+2028 (text from a PDF) is no line."""
    rng, file = random.Random(seed), sample_git_repo / "main.tex"
    store = ScopedEditStore(sample_git_repo)
    for _ in range(12):
        lines = rng.choices(ODD_LINES, k=rng.randrange(1, 8))
        end = rng.choice(["\n", "\r\n"])
        file.write_bytes("".join(line + end for line in lines).encode())
        at = rng.randrange(len(lines))
        task = store.create_task("p", "main.tex", at + 1, at + 1, "x")
        assert task.original_latex == lines[at]
        store.submit_proposal(task.edit_id, "new one")
        store.accept_task(task.edit_id)
        lines[at] = "new one"
        assert file.read_bytes() == "".join(line + end for line in lines).encode()
        assert lines_of(end.join(lines) + end) == lines
        # taking back every change ends at the committed text
        for _ in range(40):
            hunks = compute_minor_hunks(sample_git_repo, "main.tex")["hunks"]
            if not hunks:
                break
            revert_single_hunk(sample_git_repo, "main.tex", rng.choice(hunks)["hunk_id"])
        assert "Hello LeafGit!" in file.read_text(encoding="utf-8") and not hunks


def test_the_editor_keeps_line_ends_letters_and_what_others_wrote(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ProjectRegistry(config_dir).add_project("paper", sample_git_repo, "")
    api, url = TestClient(create_app(config_dir=config_dir)), "/api/files/content"
    file = sample_git_repo / "win.tex"

    def save(content: str, **more: str) -> int:
        return api.put(url, json={"path": "win.tex", "content": content, **more}).status_code

    file.write_bytes(b"one\r\ntwo\r\n")
    opened = api.get(url, params={"path": "win.tex"}).json()["content"]
    assert save(opened + "three\n", base=opened) == 200
    assert file.read_bytes() == b"one\r\ntwo\r\nthree\r\n"
    assert save("mine", base=opened) == 409 and b"three" in file.read_bytes()
    assert save("one\ntwo\nthree\n", base="older") == 200  # it holds that text already
    file.write_bytes(b"caf\xe9\n")
    shown = api.get(url, params={"path": "win.tex"}).json()["content"]
    refused = api.put(url, json={"path": "win.tex", "content": shown + "x"})
    assert refused.status_code == 400 and "not UTF-8" in refused.json()["detail"]
    assert file.read_bytes() == b"caf\xe9\n"
    assert save("café x\n") == 200 and file.read_text(encoding="utf-8") == "café x\n"
    save_source(file, "\ufffd")  # in a file that is UTF-8 it is a letter like any other
    assert api.put(url, json={"path": "", "content": "x"}).status_code == 400

    def full(*_a: object) -> None:
        raise OSError(28, "No space left on device")

    file.write_text("the only copy", encoding="utf-8")
    monkeypatch.setattr("leafgit.fsutil.os.replace", full)
    answer = api.put(url, json={"path": "win.tex", "content": "new"})
    assert answer.status_code == 400 and "No space left" in answer.json()["detail"]
    assert file.read_text(encoding="utf-8") == "the only copy"
