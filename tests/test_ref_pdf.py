"""Reading a reference's PDF: whose paper it is, and where an open copy may come from."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from leafgit import ref_pdf
from leafgit.bib_manager import BibEntry, PaperMetadata, ScholarError, ScholarResult
from tests.qa.tiny_pdf import fake_poppler, paper, write_pdf

TITLE = "Low Power Acceleration of Efficient Transformers"
DOI = "10.1109/TCSI.2024.1234567"


def bibtex(title: str = TITLE, doi: str = DOI, extra: str = "") -> str:
    return (
        f"@article{{smith2024low,\n  title = {{{title}}},\n  author = {{Smith, Jane}},\n"
        f"  journal = {{IEEE TCAS-I}},\n  year = {{2024}},\n  doi = {{{doi}}}{extra}\n}}"
    )


def found(raw: str, source: str) -> ScholarResult:
    return ScholarResult(title=TITLE, bibtex=raw, scholar_url="", source=source)


@pytest.fixture(autouse=True)
def poppler(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(fake_poppler(tmp_path / "poppler")), prepend=":")


@pytest.fixture(autouse=True)
def registers(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Every register answers "unknown" unless a test fills it in."""
    known: dict[str, Any] = {"crossref": {}, "openalex": {}, "arxiv": {}, "title": {}, "s2": {}}
    monkeypatch.setattr(
        ref_pdf.CrossrefClient, "fetch_bibtex_by_doi", lambda _s, doi: known["crossref"].get(doi)
    )
    monkeypatch.setattr(
        ref_pdf.OpenAlexClient,
        "search_paper",
        lambda _s, query, *, doi="", arxiv_id="": known["openalex"].get(doi or query),
    )
    monkeypatch.setattr(ref_pdf.ArxivClient, "fetch_by_id", lambda _s, i: known["arxiv"].get(i))
    monkeypatch.setattr(ref_pdf.ArxivClient, "search_paper", lambda _s, q: known["arxiv"].get(q))
    monkeypatch.setattr(
        ref_pdf.SemanticScholarClient, "search_paper", lambda _s, q: known["s2"].get(q)
    )
    monkeypatch.setattr(
        ref_pdf.ScholarBibClient,
        "_fallback_official_apis",
        lambda _s, query, **_: known["title"].get(query),
    )
    monkeypatch.setattr(
        ref_pdf.ScholarBibClient,
        "search_and_fetch_bibtex",
        lambda _s, query: known.get("scholar", lambda _q: None)(query),
    )
    return known


def test_check_pdf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    good = paper(tmp_path / "a.pdf", TITLE)
    ref_pdf.check_pdf(good)
    bad = tmp_path / "page.pdf"
    bad.write_text("<html>Sign in to IEEE Xplore</html>")
    with pytest.raises(ref_pdf.RefError, match="not a PDF"):
        ref_pdf.check_pdf(bad)
    monkeypatch.setattr(ref_pdf, "MAX_PDF_BYTES", 10)
    with pytest.raises(ref_pdf.RefError, match="larger than"):
        ref_pdf.check_pdf(good)


def test_the_papers_own_doi_comes_first() -> None:
    text = f"see 10.1000/cited and doi: 10.1000/other\nDigital Object Identifier {DOI}."
    assert ref_pdf.find_dois(text) == [DOI, "10.1000/other", "10.1000/cited"]


def test_title_on_page_survives_line_breaks_but_not_short_titles() -> None:
    assert ref_pdf.title_on_page(
        "{FPGA} Transformers for {3D} Vision", "FPGA Trans-\nformers\nfor 3D Vision"
    )
    assert not ref_pdf.title_on_page("BERT", "BERT: Pre-training")
    assert not ref_pdf.title_on_page(TITLE, f"Another paper\f[1] {TITLE}")  # only cited, page 2


def test_identify_uses_the_doi_and_protects_capitals(
    tmp_path: Path, registers: dict[str, Any]
) -> None:
    title = "FPGA Acceleration of ResNet for 3D Vision"
    registers["crossref"][DOI] = bibtex(title)
    facts = ref_pdf.identify(paper(tmp_path / "a.pdf", title, doi=DOI))
    assert facts.verified and facts.source == "crossref" and facts.doi == DOI
    assert "title={{FPGA} Acceleration of {ResNet} for {3D} Vision}" in facts.bibtex
    assert facts.warnings == ["Missing: volume, pages."]


def test_the_doi_of_a_cited_paper_never_names_the_file(
    tmp_path: Path, registers: dict[str, Any]
) -> None:
    registers["crossref"]["10.1000/cited"] = bibtex("Another Paper That Is Only Cited Here")
    registers["title"][TITLE] = found(bibtex(), "openalex")
    facts = ref_pdf.identify(paper(tmp_path / "a.pdf", TITLE, cites="10.1000/cited"))
    assert (facts.title, facts.source) == (TITLE, "openalex")


def test_arxiv_stamp_openalex_and_arxiv_dois(tmp_path: Path, registers: dict[str, Any]) -> None:
    meta = PaperMetadata(
        title=TITLE,
        bibtex=bibtex(doi="", extra=",\n  eprint = {2401.12345}"),
        arxiv_id="2401.12345",
    )
    registers["arxiv"]["2401.12345v1"] = registers["arxiv"]["2401.12345"] = meta
    facts = ref_pdf.identify(paper(tmp_path / "a.pdf", TITLE, arxiv="2401.12345"))
    assert (facts.source, facts.arxiv_id, facts.warnings) == ("arxiv", "2401.12345", [])
    assert ref_pdf.lookup("10.48550/arXiv.2401.12345") == meta.bibtex
    assert ref_pdf.lookup("arXiv:2401.12345") == meta.bibtex
    registers["openalex"][DOI] = PaperMetadata(title=TITLE, bibtex=bibtex())
    assert ref_pdf.lookup(f"https://doi.org/{DOI}") == bibtex()
    assert ref_pdf.lookup("10.1000/nobody") == "" == ref_pdf.lookup("just words")


def test_google_scholar_is_asked_last_and_may_fail(
    tmp_path: Path, registers: dict[str, Any]
) -> None:
    pdf = paper(tmp_path / "a.pdf", TITLE)
    assert not ref_pdf.identify(pdf).verified  # nobody knows it
    registers["scholar"] = lambda _q: found(bibtex(), "google_scholar")
    assert ref_pdf.identify(pdf).source == "google_scholar"

    def _blocked(_query: str) -> None:
        raise ScholarError("blocked")

    registers["scholar"] = _blocked
    facts = ref_pdf.identify(pdf)
    assert not facts.verified and facts.title == TITLE
    assert facts.bibtex.startswith("@misc{") and "by hand" in facts.warnings[0]
    registers["title"][TITLE] = found("not bibtex", "x")
    assert not ref_pdf.identify(pdf).verified


def test_a_scan_has_no_text(tmp_path: Path) -> None:
    facts = ref_pdf.identify(write_pdf(tmp_path / "scan.pdf", []))
    assert "a scan?" in facts.warnings[0] and facts.title == ""


def test_the_title_in_the_properties_must_be_on_the_page(tmp_path: Path) -> None:
    lines = [(12, TITLE), (12, "x")]
    good = write_pdf(tmp_path / "a.pdf", lines, title=TITLE)
    junk = write_pdf(tmp_path / "b.pdf", lines, title="Microsoft Word - final_v3.docx")
    assert ref_pdf.guess_titles(good, ref_pdf.head_text(good))[0] == TITLE
    assert "final_v3" not in str(ref_pdf.guess_titles(junk, ref_pdf.head_text(junk)))


def test_the_stamp_in_the_margin_is_no_title(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines = '<line xMin="9" yMin="100" xMax="30" yMax="500"><word>arXiv:2401.12345v1</word></line>'
    lines += f'<line xMin="9" yMin="10" xMax="300" yMax="30"><word>{TITLE}</word></line>'
    page = f'<html xmlns="http://www.w3.org/1999/xhtml">{lines}</html>'
    monkeypatch.setattr(ref_pdf, "_poppler", lambda *_a: page)
    assert ref_pdf._big_lines(tmp_path) == [TITLE]


def test_poppler_may_be_missing_slow_or_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = paper(tmp_path / "a.pdf", TITLE)
    locked = tmp_path / "locked.pdf"
    locked.write_bytes(b"%PDF-1.4 LOCKED")
    with pytest.raises(ref_pdf.RefError, match="password"):
        ref_pdf.head_text(locked)

    def _slow(*_a: Any, **_k: Any) -> None:
        raise subprocess.TimeoutExpired("pdftotext", 1)

    monkeypatch.setattr(ref_pdf.subprocess, "run", _slow)
    assert ref_pdf.head_text(pdf) == "" and ref_pdf.guess_titles(pdf, "") == []


def test_protect_capitals_leaves_braces_and_shouting_alone() -> None:
    assert ref_pdf.protect_capitals("{FPGA} and ResNet") == "{FPGA} and ResNet"
    assert ref_pdf.protect_capitals("ALL IN CAPITALS") == "ALL IN CAPITALS"
    assert ref_pdf.protect_capitals("Low-Power mRNA") == "Low-Power {mRNA}"


def test_open_copies_come_from_registers_only(registers: dict[str, Any]) -> None:
    entry = BibEntry(
        cite_key="k", title=f"{{{TITLE}}}", doi=DOI, year="2024", url="https://evil.example/x.pdf"
    )
    registers["openalex"][DOI] = PaperMetadata(title=TITLE, open_access_pdf="http://oa.org/a.pdf")
    registers["arxiv"][TITLE] = PaperMetadata(
        title=TITLE, year="2023", open_access_pdf="https://arxiv.org/pdf/1"
    )
    registers["s2"][TITLE] = PaperMetadata(
        title="Another Work Entirely", open_access_pdf="https://x.org/b.pdf"
    )
    assert list(ref_pdf.open_copies(entry)) == [
        ("https://oa.org/a.pdf", "openalex"),
        ("https://arxiv.org/pdf/1", "arxiv"),
    ]
    # A register that knows the preprint saves asking arXiv for it by title.
    registers["openalex"][DOI].arxiv_id = "2401.12345"
    registers["arxiv"][TITLE] = PaperMetadata(title=TITLE, arxiv_id="2401.12345v2")
    assert list(ref_pdf.open_copies(entry)) == [
        ("https://arxiv.org/pdf/2401.12345", "arxiv"),
        ("https://oa.org/a.pdf", "openalex"),
    ]
    by_doi = BibEntry(cite_key="k", doi="10.48550/arXiv.2401.12345")
    assert ref_pdf.arxiv_id_of(by_doi) == "2401.12345"
    stamped = BibEntry(cite_key="k", url="https://arxiv.org/abs/2401.12345v2")
    assert list(ref_pdf.open_copies(stamped)) == [("https://arxiv.org/pdf/2401.12345", "arxiv")]


@pytest.fixture
def web(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Answer downloads from a function, with every host at a given address."""
    real = httpx.Client

    def _serve(
        handler: Callable[[httpx.Request], httpx.Response], address: str = "93.184.215.14"
    ) -> None:
        monkeypatch.setattr(
            ref_pdf.httpx,
            "Client",
            lambda **k: real(transport=httpx.MockTransport(handler), **k),
        )
        monkeypatch.setattr(
            ref_pdf.socket, "getaddrinfo", lambda *_a, **_k: [(2, 1, 6, "", (address, 443))]
        )

    return _serve


def test_download_follows_checked_redirects(tmp_path: Path, web: Callable[..., None]) -> None:
    def _answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/a":
            return httpx.Response(302, headers={"location": "/b"})
        return httpx.Response(200, content=b"%PDF-1.4 body")

    web(_answer)
    target = tmp_path / "new" / "x.pdf"
    ref_pdf.download("https://oa.org/a", target)
    assert target.read_bytes() == b"%PDF-1.4 body"


@pytest.mark.parametrize(
    ("answer", "address", "message"),
    [
        (httpx.Response(200, content=b"<html>login</html>"), "93.184.215.14", "not a PDF"),
        (httpx.Response(403), "93.184.215.14", "HTTP 403"),
        (httpx.Response(302, headers={"location": "http://oa.org/x"}), "93.184.215.14", "https"),
        (httpx.Response(302, headers={"location": "/a"}), "93.184.215.14", "too often"),
        (httpx.Response(200, content=b"%PDF-" + b"x" * 99), "93.184.215.14", "larger than"),
        (httpx.Response(200, content=b"%PDF-"), "192.168.1.1", "not a public address"),
    ],
)
def test_download_refuses(
    tmp_path: Path,
    web: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    answer: httpx.Response,
    address: str,
    message: str,
) -> None:
    web(
        lambda _r: httpx.Response(
            answer.status_code, headers=answer.headers, content=answer.content
        ),
        address,
    )
    if message == "larger than":
        monkeypatch.setattr(ref_pdf, "MAX_PDF_BYTES", 50)
    with pytest.raises(ref_pdf.RefError, match=message):
        ref_pdf.download("https://oa.org/a", tmp_path / "x.pdf")
    assert not (tmp_path / "x.pdf").exists()


def test_download_without_network(
    tmp_path: Path, web: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    def _down(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    web(_down)
    with pytest.raises(ref_pdf.RefError, match="could not be reached"):
        ref_pdf.download("https://oa.org/a", tmp_path / "x.pdf")

    def _no_dns(*_a: Any, **_k: Any) -> None:
        raise OSError("no DNS")

    monkeypatch.setattr(ref_pdf.socket, "getaddrinfo", _no_dns)
    with pytest.raises(ref_pdf.RefError, match="could not be reached"):
        ref_pdf.download("https://oa.org/a", tmp_path / "x.pdf")
