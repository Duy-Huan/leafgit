"""Round 5 of the bug hunt, "papers": references, reviews, skills, materials and tickets."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from leafgit.bib_manager import (
    BibManager,
    ChangedEntryError,
    _extract_arxiv_id,
    _extract_doi,
    parse_bibtex,
    rewrite_cite_keys_in_tex,
    same_paper,
    verify_citations,
)
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app

SLASH = "DBLP:conf/nips/X17"
BIB = f"@article{{{SLASH},\n  title={{Gates That Learn}},\n  year={{2020}}\n}}\n"


@pytest.fixture
def paper(sample_git_repo: Path) -> Path:
    (sample_git_repo / "refs.bib").write_text(BIB, "utf-8")
    return sample_git_repo


@pytest.fixture
def client(paper: Path, config_dir: Path) -> TestClient:
    ProjectRegistry(config_dir).add_project("paper", paper, "")
    return TestClient(create_app(config_dir=config_dir), base_url="http://127.0.0.1:8765")


# -- BH180: a key with a slash, as DBLP gives them ------------------------------------------------


def test_a_key_with_a_slash_is_deleted_and_read(client: TestClient, paper: Path) -> None:
    key = SLASH.replace("/", "%2F")
    assert client.get(f"/api/bib/{key}/read").json()["cite_key"] == SLASH
    assert client.delete(f"/api/bib/{key}").json() == {"deleted": SLASH}
    assert "Gates" not in (paper / "refs.bib").read_text("utf-8")


# -- BH182: an entry that changed while the author edited it ---------------------------------------


def test_saving_an_entry_that_changed_meanwhile_is_refused(client: TestClient, paper: Path) -> None:
    seen = client.get("/api/bib").json()["entries"][0]["raw_bibtex"]
    changed = BIB.replace("  year={2020}", "  year={2020},\n  note={By the agent}")
    (paper / "refs.bib").write_text(changed, "utf-8")
    body = {"raw_bibtex": seen.replace("Gates", "Doors"), "replace_cite_key": SLASH, "base": seen}
    answer = client.post("/api/bib/add", json=body)
    assert answer.status_code == 409 and SLASH in answer.json()["detail"]
    assert (paper / "refs.bib").read_text("utf-8") == changed
    assert client.post("/api/bib/add", json={**body, "base": None}).status_code == 200
    now = client.get("/api/bib").json()["entries"][0]["raw_bibtex"]
    again = {**body, "base": now, "raw_bibtex": now.replace("Doors", "Windows")}
    assert client.post("/api/bib/add", json=again).status_code == 200


def test_an_entry_that_is_gone_is_not_written_back_unasked(tmp_path: Path) -> None:
    bib = tmp_path / "refs.bib"
    bib.write_bytes(BIB.replace("\n", "\r\n").encode())
    seen = BIB.strip()
    BibManager().add_or_rename_entry(bib, seen, replace_cite_key=SLASH, base=seen)
    BibManager().delete_entry(bib, SLASH)
    with pytest.raises(ChangedEntryError):
        BibManager().add_or_rename_entry(bib, seen, replace_cite_key=SLASH, base=seen)


# -- BH184: DOI and arXiv links as authors paste them ----------------------------------------------

LORENZ = "10.1175/1520-0469(1963)020<0130:DNF>2.0.CO;2"


@pytest.mark.parametrize(
    ("asked", "doi"),
    [
        ("https://doi.org/10.1000/gates.1?utm_source=x&utm_medium=y", "10.1000/gates.1"),
        ("https://dl.acm.org/doi/pdf/10.1000/gates.1#page=3", "10.1000/gates.1"),
        ("<https://doi.org/10.1000/gates.1>", "10.1000/gates.1"),
        ("<https://doi.org/10.1000/gates.1?utm_source=x>", "10.1000/gates.1"),
        (LORENZ, LORENZ),
        ("https://doi.org/10.1175/1520-0469(1963)020%3C0130:DNF%3E2.0.CO;2", LORENZ),
        (
            "doi:10.1002/x(199806)49:8<693::AID>3.0.CO;2-#",
            "10.1002/x(199806)49:8<693::AID>3.0.CO;2-#",
        ),
        ("no identifier", ""),
    ],
)
def test_the_doi_of_what_the_author_pastes(asked: str, doi: str) -> None:
    assert _extract_doi(asked) == doi


@pytest.mark.parametrize(
    ("asked", "found"),
    [
        ("https://arxiv.org/html/1706.03762v7", "1706.03762v7"),
        ("https://arxiv.org/abs/hep-th/9711200", "hep-th/9711200"),
        ("arXiv:math.GT/0309136v1", "math.GT/0309136v1"),
        ("hep-th/9711200", "hep-th/9711200"),
        ("https://arxiv.org/abs/1706.03762", "1706.03762"),
        ("gates/1234567 and more", ""),
    ],
)
def test_the_arxiv_id_of_what_the_author_pastes(asked: str, found: str) -> None:
    assert _extract_arxiv_id(asked) == found


def test_a_doi_written_as_a_link_is_the_same_doi() -> None:
    text = "@article{a, title={One Title Here Now}, doi={%s}}"
    link = parse_bibtex(text % r"https://doi.org/10.1007/978-3\_24")[0]
    plain = parse_bibtex(text % "10.1007/978-3_24")[0]
    assert link.doi == plain.doi == "10.1007/978-3_24"
    assert link.fields["doi"] == r"https://doi.org/10.1007/978-3\_24"
    assert same_paper(link, plain)


# -- BH185: `@book(...)`, BH186: biblatex names ----------------------------------------------------


def test_an_entry_in_round_brackets(tmp_path: Path) -> None:
    bib = tmp_path / "refs.bib"
    bib.write_text(
        "% written @home (first, second)\n@string(tip = {Trans. (Image)})\n"
        "@book(knuth,\n  title={The {\\TeX}book (new)},\n  year = 1984)\n\n"
        '@misc(odd, title = "a" # b)\n@misc{last, year={2020}}\n',
        "utf-8",
    )
    book, odd, last = BibManager().list_entries(bib)
    assert (book.cite_key, book.year, book.title) == ("knuth", "1984", "The {\\TeX}book (new)")
    assert odd.verbatim and odd.raw_bibtex == '@misc(odd, title = "a" # b)'
    BibManager().add_or_rename_entry(
        bib, odd.raw_bibtex.replace("odd", "even"), replace_cite_key="odd"
    )
    text = bib.read_text("utf-8")
    assert "% written @home (first, second)\n@string(tip = {Trans. (Image)})" in text
    assert '@misc(even, title = "a" # b)' in text and last.cite_key in text


def test_biblatex_date_and_journaltitle() -> None:
    text = "@article{a, title={T}, journaltitle={J. Dates}, date={%s}}"
    entry = parse_bibtex(text % "2020-05-01")[0]
    assert (entry.year, entry.venue) == ("2020", "J. Dates")
    assert "year" not in entry.fields and entry.fields["date"] == "2020-05-01"
    assert parse_bibtex(text % "in press")[0].year == ""


# -- BH187: `\bibentry` ----------------------------------------------------------------------------


def test_a_new_key_reaches_bibentry(tmp_path: Path) -> None:
    tex = tmp_path / "main.tex"
    tex.write_text("\\nobibliography*\\bibentry{old}, \\cite{old}, \\bibentryx{old}", "utf-8")
    (tmp_path / "refs.bib").write_text("@misc{new, title={T}}", "utf-8")
    rewrite_cite_keys_in_tex(tmp_path, {"old": "new"})
    assert tex.read_text("utf-8").endswith("\\bibentry{new}, \\cite{new}, \\bibentryx{old}")
    tex.write_text("\\bibentry{gone}", "utf-8")
    assert verify_citations(tmp_path, tmp_path / "refs.bib")["missing_in_bib"] == ["gone"]
