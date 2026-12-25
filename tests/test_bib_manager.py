"""TDD tests for leafgit.bib_manager (BibTeX parser, normalizer, Google Scholar Cite->BibTeX)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest

from leafgit.bib_manager import (
    BibManager,
    ScholarBibClient,
    ScholarRateLimitError,
    format_bibtex_entry,
    parse_bibtex,
)

SAMPLE_BIB = """@article{smith2025,
  title = {Local-First {LaTeX} Workflows},
  author = {Smith, Jane and Doe, John},
  journal = {Journal of Systems},
  year = {2025},
  url = {https://example.org/paper}
}

@inproceedings{huan2026leafgit,
  title="LeafGit: Syncing GitHub and Overleaf",
  author="Duy-Huan",
  booktitle="ICML",
  year="2026"
}
"""


def test_parse_and_serialize_bibtex_roundtrip() -> None:
    entries = parse_bibtex(SAMPLE_BIB)
    assert len(entries) == 2
    assert entries[0].cite_key == "smith2025"
    assert entries[0].entry_type == "article"
    assert entries[0].title == "Local-First {LaTeX} Workflows"
    assert entries[0].venue == "Journal of Systems"
    assert entries[0].url == "https://example.org/paper"
    assert "scholar.google.com" in entries[0].scholar_url

    assert entries[1].cite_key == "huan2026leafgit"
    assert entries[1].venue == "ICML"

    serialized = "\n\n".join(format_bibtex_entry(e) for e in entries)
    reparsed = parse_bibtex(serialized)
    assert [e.cite_key for e in reparsed] == ["smith2025", "huan2026leafgit"]

    # Bare numeric field + trailing incomplete field + dangling equals
    edge = parse_bibtex("@misc{bare2024, year = 2024, brokenfield}\n@misc{eq2024, a =}")
    assert edge[0].year == "2024"
    assert edge[1].cite_key == "eq2024"


def test_scholar_polite_sleep_invokes_random_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    slept: list[float] = []
    monkeypatch.setattr(time, "sleep", lambda s: slept.append(s))
    client = ScholarBibClient(delay_range=(2.0, 4.0))
    client._polite_sleep()
    assert len(slept) == 1
    assert 2.0 <= slept[0] <= 4.0


def test_scholar_client_fetches_cite_bibtex_flow(monkeypatch: pytest.MonkeyPatch) -> None:
    search_html = (
        '<div class="gs_r gs_or gs_scl" data-cid="AbCd1234EfGh">'
        '<h3 class="gs_rt">'
        '<a href="https://arxiv.org/abs/2501.00001">Attention Is All You Need</a>'
        "</h3></div>"
    )
    cite_html = (
        '<a class="gs_citi" href="https://scholar.googleusercontent.com/scholar.bib?q=info:AbCd1234EfGh">'
        "BibTeX</a>"
    )
    bib_text = (
        "@inproceedings{vaswani2017attention,\n"
        "  title={Attention is all you need},\n"
        "  author={Vaswani, Ashish and others},\n"
        "  booktitle={NeurIPS},\n"
        "  year={2017}\n"
        "}\n"
    )

    responses = [
        httpx.Response(200, text=search_html),
        httpx.Response(200, text=cite_html),
        httpx.Response(200, text=bib_text),
    ]
    call_idx = {"i": 0}

    def fake_get(self: httpx.Client, url: str, **kwargs: object) -> httpx.Response:
        resp = responses[call_idx["i"]]
        call_idx["i"] += 1
        return resp

    monkeypatch.setattr(httpx.Client, "get", fake_get)

    client = ScholarBibClient(delay_range=(0.0, 0.0))
    res = client.search_and_fetch_bibtex("Attention is all you need")
    assert res is not None
    assert "vaswani2017attention" in res.bibtex
    assert res.paper_url == "https://arxiv.org/abs/2501.00001"
    assert "scholar.google.com" in res.scholar_url


def test_scholar_client_rate_limit_and_no_results(monkeypatch: pytest.MonkeyPatch) -> None:
    # HTTP 429 raises ScholarRateLimitError
    monkeypatch.setattr(
        httpx.Client,
        "get",
        MagicMock(return_value=httpx.Response(429, text="Too Many Requests")),
    )
    client = ScholarBibClient(delay_range=(0.0, 0.0), proxy="http://127.0.0.1:8080")
    with pytest.raises(ScholarRateLimitError):
        client.search_and_fetch_bibtex("test")

    # CAPTCHA page raises ScholarRateLimitError
    monkeypatch.setattr(
        httpx.Client,
        "get",
        MagicMock(
            return_value=httpx.Response(200, text="Please show you're not a robot / captcha")
        ),
    )
    with pytest.raises(ScholarRateLimitError):
        client.search_and_fetch_bibtex("test")

    # No data-cid match returns None
    monkeypatch.setattr(
        httpx.Client,
        "get",
        MagicMock(return_value=httpx.Response(200, text="<html>No results</html>")),
    )
    assert client.search_and_fetch_bibtex("nonexistent paper") is None

    # data-cid found but no BibTeX link in cite dialog returns None
    resps = [
        httpx.Response(200, text='<div data-cid="XYZ999"></div>'),
        httpx.Response(200, text="<div>No bib link</div>"),
    ]
    it = iter(resps)
    monkeypatch.setattr(
        httpx.Client, "get", lambda self, url, **kw: next(it, httpx.Response(404, text=""))
    )
    assert client.search_and_fetch_bibtex("missing bib link") is None


def test_bib_manager_crud_and_scholar_normalize(tmp_path: Path) -> None:
    bib_file = tmp_path / "refs.bib"
    bib_file.write_text(SAMPLE_BIB, encoding="utf-8")

    fake_scholar = MagicMock(spec=ScholarBibClient)
    from leafgit.bib_manager import ScholarResult

    fake_scholar.search_and_fetch_bibtex.return_value = ScholarResult(
        title="Local-First LaTeX Workflows",
        bibtex=(
            "@article{smith2025local,\n"
            "  title={Local-First LaTeX Workflows},\n"
            "  author={Smith, Jane and Doe, John},\n"
            "  journal={ACM Transactions on Systems},\n"
            "  year={2025}\n"
            "}"
        ),
        scholar_url="https://scholar.google.com/scholar?q=Local-First+LaTeX+Workflows",
        paper_url="https://dl.acm.org/doi/10.1145/12345",
    )

    mgr = BibManager(scholar_client=fake_scholar)
    entries = mgr.list_entries(bib_file)
    assert len(entries) == 2

    # Normalize single entry with Google Scholar — MUST preserve original cite_key `smith2025`!
    report = mgr.normalize_file(bib_file, sync_scholar=True, cite_key="smith2025")
    assert report["updated"] == ["smith2025"]
    updated_entries = {e.cite_key: e for e in mgr.list_entries(bib_file)}
    assert "smith2025" in updated_entries
    assert updated_entries["smith2025"].venue == "ACM Transactions on Systems"

    # Normalize formatting only (no Scholar)
    report_local = mgr.normalize_file(bib_file, sync_scholar=False)
    assert report_local["total"] == 2

    # Add new entry & duplicate update
    added = mgr.add_entry(
        bib_file,
        "@misc{new2026,\n  title={New Preprint},\n  author={Alice},\n  year={2026}\n}",
    )
    assert added.cite_key == "new2026"
    assert len(mgr.list_entries(bib_file)) == 3

    # Delete entry
    assert mgr.delete_entry(bib_file, "new2026") is True
    assert mgr.delete_entry(bib_file, "nonexistent") is False

    # Missing file returns empty list
    assert mgr.list_entries(tmp_path / "missing.bib") == []

    # Invalid BibTeX raises ValueError
    with pytest.raises(ValueError, match="No valid BibTeX"):
        mgr.add_entry(bib_file, "not valid bibtex")


def test_semantic_scholar_crossref_paper_reader_and_verify_citations(
    sample_git_repo: Path, config_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from leafgit import ref_sync
    from leafgit.bib_manager import (
        CrossrefClient,
        PaperReader,
        SemanticScholarClient,
        verify_citations,
    )
    from tests.qa.tiny_pdf import fake_poppler, paper

    # Mock Semantic Scholar Graph API response
    s2_payload = {
        "data": [
            {
                "paperId": "s2_12345",
                "title": "Local First LaTeX",
                "year": 2025,
                "venue": "ICML",
                "citationCount": 42,
                "abstract": "We present a local-first LaTeX synchronization framework.",
                "tldr": {"text": "A local-first LaTeX sync tool."},
                "openAccessPdf": {"url": "https://arxiv.org/pdf/2501.00001.pdf"},
                "externalIds": {"DOI": "10.1145/99999", "ArXiv": "2501.00001"},
                "authors": [{"name": "Jane Smith"}],
                "citationStyles": {"bibtex": "@article{smith2025, title={Local First LaTeX}}"},
            }
        ]
    }

    def fake_get(self: httpx.Client, url: str, **kwargs: object) -> httpx.Response:
        if "semanticscholar.org" in url:
            return httpx.Response(200, json=s2_payload)
        if "crossref.org" in url:
            return httpx.Response(200, text="@article{doi2025, title={DOI Paper}, year={2025}}")
        return httpx.Response(404, text="not found")

    monkeypatch.setattr(httpx.Client, "get", fake_get)

    s2 = SemanticScholarClient(api_key="test-key")
    paper_meta = s2.search_paper("Local First LaTeX")
    assert paper_meta is not None
    assert paper_meta.citation_count == 42
    assert paper_meta.tldr == "A local-first LaTeX sync tool."
    assert paper_meta.arxiv_id == "2501.00001"

    cr = CrossrefClient()
    doi_bib = cr.fetch_bibtex_by_doi("10.1145/99999")
    assert doi_bib is not None and "doi2025" in doi_bib

    # Enrich & read cited paper via PaperReader
    reader = PaperReader(repo_path=sample_git_repo, cache_dir=config_dir / "paper_cache")
    enriched = reader.enrich_bib(sample_git_repo / "refs.bib")
    assert enriched["enriched"] == ["smith2025"]
    assert (sample_git_repo / ".paper_materials" / "bib_knowledge.json").exists()

    monkeypatch.setenv("PATH", str(fake_poppler(tmp_path / "poppler")), prepend=":")
    monkeypatch.setattr(
        ref_sync, "download", lambda _url, target: paper(target, "Local First LaTeX")
    )
    read_out = reader.read_paper("smith2025", sample_git_repo / "refs.bib")
    assert read_out["cite_key"] == "smith2025"
    assert "local-first LaTeX" in read_out["abstract"]
    assert read_out["citation_count"] == 42
    assert read_out["pdf_cached"] is True

    # Verify citations across .tex files (including ignored .paper_materials/*.tex)
    ignored_dir = sample_git_repo / ".paper_materials" / "03_latex_template"
    ignored_dir.mkdir(parents=True, exist_ok=True)
    (ignored_dir / "template.tex").write_text("\\cite{ignored_tpl}\n", encoding="utf-8")
    (sample_git_repo / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n"
        "See \\cite{smith2025} and \\citep{hallucinated2099}.\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    ver = verify_citations(sample_git_repo, sample_git_repo / "refs.bib")
    assert ver["valid_keys"] == ["smith2025"]
    assert ver["missing_in_bib"] == ["hallucinated2099"]
    assert ver["all_valid"] is False

    # Edge cases: non-200, empty data, corrupt knowledge, arxiv_id fallback
    monkeypatch.setattr(
        httpx.Client, "get", MagicMock(return_value=httpx.Response(500, text="err"))
    )
    assert s2.search_paper("fail") is None
    assert cr.fetch_bibtex_by_doi("10.0000/bad") is None

    monkeypatch.setattr(
        httpx.Client, "get", MagicMock(return_value=httpx.Response(200, json={"data": []}))
    )
    assert s2.search_paper("empty") is None

    reader.knowledge_path.write_text("bad-json", encoding="utf-8")
    assert reader.load_knowledge() == {}
    assert reader.enrich_bib(sample_git_repo / "refs.bib", cite_key="other_key")["enriched"] == []

    # read_paper auto-enriches & falls back to arxiv_id PDF URL when open_access_pdf is empty
    reader.save_knowledge({"arxivonly": {"title": "ArXiv Paper", "arxiv_id": "2501.99999"}})
    monkeypatch.setattr(httpx.Client, "get", MagicMock(return_value=httpx.Response(404, text="no")))
    out_ax = reader.read_paper("arxivonly", sample_git_repo / "refs.bib")
    assert out_ax["pdf_url"] == "https://arxiv.org/pdf/2501.99999.pdf"
    assert (
        reader.read_paper("unknown_key", sample_git_repo / "refs.bib")["cite_key"] == "unknown_key"
    )


def test_official_api_helpers_and_clients(monkeypatch: pytest.MonkeyPatch) -> None:
    from leafgit.bib_manager import (
        ArxivClient,
        CrossrefClient,
        OpenAlexClient,
        _extract_arxiv_id,
        _extract_doi,
        _make_cite_key,
        _normalize_fetched_bibtex,
        _reconstruct_openalex_abstract,
        _title_similarity,
    )

    assert _extract_doi("https://doi.org/10.1109/CVPR.2016.90.") == "10.1109/CVPR.2016.90"
    assert _extract_doi("no doi here") == ""
    assert _extract_arxiv_id("https://arxiv.org/abs/1706.03762v7") == "1706.03762v7"
    assert _extract_arxiv_id("1706.03762") == "1706.03762"
    assert _extract_arxiv_id("plain title") == ""
    assert _title_similarity("", "Attention") == 0.0
    assert _title_similarity("Attention Is All You Need", "Attention is all you need") > 0.99
    assert _make_cite_key("Vaswani, Ashish", "2017", "The Attention Mechanism") == (
        "vaswani2017attention"
    )
    assert _make_cite_key("", "", "the of") == "refndpaper"
    assert (
        _reconstruct_openalex_abstract({"hello": [0], "world": [1], "bad": "x", "skip": ["y"]})
        == "hello world"
    )
    assert _reconstruct_openalex_abstract(None) == ""
    assert _normalize_fetched_bibtex("not bibtex") == "not bibtex"
    norm_cr = _normalize_fetched_bibtex(
        "@inproceedings{He_2016,\n"
        "  title={Deep &amp; Residual},\n"
        "  pages={770\u2013778},\n"
        "  year={2016}\n"
        "}"
    )
    assert "pages={770--778}" in norm_cr
    assert "title={Deep & Residual}" in norm_cr

    # CrossrefClient.search_bibtex: verified match, low similarity, bad json, http error, empty bib
    cr = CrossrefClient()
    cr_items = {
        "message": {
            "items": [
                "bad",
                {"DOI": "", "title": ["Missing DOI"]},
                {"DOI": "10.1/low", "title": ["Completely Unrelated Paper"]},
                {"DOI": "10.1109/CVPR.2016.90", "title": ["Deep Residual Learning"]},
            ]
        }
    }

    def fake_cr_get(self: httpx.Client, url: str, **kw: object) -> httpx.Response:
        if "transform/application/x-bibtex" in url:
            return httpx.Response(
                200,
                text=(
                    "@inproceedings{He_2016, title={Deep Residual Learning}, "
                    "pages={770\u2013778}, year={2016}}"
                ),
            )
        return httpx.Response(200, json=cr_items)

    monkeypatch.setattr(httpx.Client, "get", fake_cr_get)
    cr_res = cr.search_bibtex("Deep Residual Learning")
    assert cr_res is not None
    assert cr_res.source == "crossref"
    assert "pages={770--778}" in cr_res.bibtex

    # Crossref search_bibtex edge cases: missing DOI bib, low sim, bad payload, HTTP error
    monkeypatch.setattr(
        httpx.Client,
        "get",
        lambda self, url, **kw: (
            httpx.Response(404, text="")
            if "transform" in url
            else httpx.Response(200, json=cr_items)
        ),
    )
    assert cr.search_bibtex("Deep Residual Learning") is None
    assert cr.search_bibtex("Quantum Gravity In Curved Spacetime") is None

    monkeypatch.setattr(
        httpx.Client, "get", MagicMock(return_value=httpx.Response(200, json={"message": {}}))
    )
    assert cr.search_bibtex("Deep Residual Learning") is None
    monkeypatch.setattr(
        httpx.Client, "get", MagicMock(return_value=httpx.Response(503, text="err"))
    )
    assert cr.search_bibtex("Deep Residual Learning") is None
    monkeypatch.setattr(httpx.Client, "get", MagicMock(side_effect=httpx.ConnectError("offline")))
    assert cr.search_bibtex("Deep Residual Learning") is None

    # OpenAlexClient: DOI lookup + search ranking + edge cases
    oa_work = {
        "id": "https://openalex.org/W1",
        "title": "Attention Is All You Need",
        "publication_year": 2017,
        "type": "article",
        "cited_by_count": 136000,
        "doi": "https://doi.org/10.48550/arxiv.1706.03762",
        "authorships": [{"author": {"display_name": "Ashish Vaswani"}}],
        "primary_location": {"source": {"display_name": "neural information processing systems"}},
        "open_access": {"oa_url": "https://arxiv.org/abs/1706.03762"},
        "biblio": {"volume": "30", "issue": "1", "first_page": "5998", "last_page": "6008"},
        "abstract_inverted_index": {"Transformers": [0], "work.": [1]},
    }
    oa = OpenAlexClient()
    monkeypatch.setattr(
        httpx.Client, "get", MagicMock(return_value=httpx.Response(200, json=oa_work))
    )
    oa_doi_meta = oa.search_paper("Attention Is All You Need", doi="10.48550/arxiv.1706.03762")
    assert oa_doi_meta is not None
    assert oa_doi_meta.venue == "Neural Information Processing Systems"
    assert oa_doi_meta.abstract == "Transformers work."
    assert "volume={30}" in oa_doi_meta.bibtex and "number={1}" in oa_doi_meta.bibtex

    # The file itself is preferred to the page of the article, wherever OpenAlex knows one.
    located = {**oa_work, "best_oa_location": {"pdf_url": None}, "locations": [None, {}]}
    located["locations"].append({"pdf_url": "https://oa.example.org/a.pdf"})
    assert oa._work_to_metadata(located).open_access_pdf == "https://oa.example.org/a.pdf"

    # OpenAlex search_paper with mixed results (invalid item, low sim, lower cited vs higher cited)
    oa_results = {
        "results": [
            "bad",
            {"title": "Unrelated Topic", "cited_by_count": 999999},
            {**oa_work, "cited_by_count": 10},
            {**oa_work, "cited_by_count": 136000},
            {**oa_work, "cited_by_count": 50},
        ]
    }
    monkeypatch.setattr(
        httpx.Client, "get", MagicMock(return_value=httpx.Response(200, json=oa_results))
    )
    oa_search = oa.search_paper("Attention Is All You Need")
    assert oa_search is not None and oa_search.citation_count == 136000

    # DOI returns 404 then search returns non-200 / empty / error / no-title DOI
    monkeypatch.setattr(
        httpx.Client, "get", MagicMock(return_value=httpx.Response(200, json={"results": []}))
    )
    assert oa.search_paper("Attention", doi="10.1/notitle") is None
    monkeypatch.setattr(
        httpx.Client, "get", MagicMock(return_value=httpx.Response(500, text="err"))
    )
    assert oa.search_paper("Attention", doi="10.1/fail") is None
    monkeypatch.setattr(httpx.Client, "get", MagicMock(side_effect=httpx.ConnectError("offline")))
    assert oa.search_paper("Attention") is None

    # Minimal OpenAlex work (missing optional fields)
    min_meta = oa._work_to_metadata({"title": "Minimal Work"})
    assert min_meta.title == "Minimal Work" and "title={Minimal Work}" in min_meta.bibtex

    # ArxivClient: fetch_by_id, search_paper, malformed XML, empty/low sim, errors
    single_atom_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">'
        "<entry>"
        "<id>http://arxiv.org/abs/1706.03762v7</id>"
        "<published>2017-06-12T17:57:34Z</published>"
        "<title>Attention Is All You Need</title>"
        "<summary>The dominant sequence models.</summary>"
        "<author><name>Ashish Vaswani</name></author>"
        '<arxiv:primary_category term="cs.CL"/>'
        "</entry>"
        "</feed>"
    )
    atom_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">'
        "<entry><title></title></entry>"
        "<entry><title>Unrelated Preprint</title></entry>"
        "<entry>"
        "<id>http://arxiv.org/abs/1706.03762v7</id>"
        "<published>2017-06-12T17:57:34Z</published>"
        "<title>Attention Is All You Need</title>"
        "<summary>The dominant sequence models.</summary>"
        "<author><name>Ashish Vaswani</name></author>"
        '<arxiv:primary_category term="cs.CL"/>'
        "</entry>"
        "<entry>"
        "<id>http://arxiv.org/abs/1706.03762v1</id>"
        "<published>2017-06-12</published>"
        "<title>Attention Is All You Need Again</title>"
        "</entry>"
        "</feed>"
    )
    ax = ArxivClient()
    monkeypatch.setattr(
        httpx.Client, "get", MagicMock(return_value=httpx.Response(200, text=single_atom_xml))
    )
    ax_id = ax.fetch_by_id("1706.03762")
    assert ax_id is not None and ax_id.arxiv_id == "1706.03762v7" and "cs.CL" in ax_id.bibtex
    monkeypatch.setattr(
        httpx.Client, "get", MagicMock(return_value=httpx.Response(200, text=atom_xml))
    )
    ax_q = ax.search_paper("Attention Is All You Need")
    assert ax_q is not None and ax_q.title == "Attention Is All You Need"
    assert ax.search_paper('   ""  ') is None
    assert ax._parse_atom("<not-xml") is None
    assert ax._parse_atom(atom_xml, query="Quantum Mechanics Completely Different") is None

    # Minimal arXiv entry (no author, no published, no id, no category)
    min_atom = (
        '<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Bare Entry</title></entry></feed>'
    )
    min_ax = ax._parse_atom(min_atom)
    assert min_ax is not None and min_ax.venue == "arXiv"

    monkeypatch.setattr(
        httpx.Client, "get", MagicMock(return_value=httpx.Response(500, text="err"))
    )
    assert ax.fetch_by_id("1706.03762") is None
    assert ax.search_paper("Attention") is None
    monkeypatch.setattr(httpx.Client, "get", MagicMock(side_effect=httpx.ConnectError("offline")))
    assert ax.fetch_by_id("1706.03762") is None
    assert ax.search_paper("Attention") is None


def test_scholar_429_fallback_cooldown_and_paper_reader_fallback(
    sample_git_repo: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from leafgit.bib_manager import (
        ArxivClient,
        CrossrefClient,
        OpenAlexClient,
        PaperMetadata,
        PaperReader,
        ScholarError,
        ScholarResult,
        SemanticScholarClient,
    )

    # 1. Direct DOI -> Crossref fast path, then OpenAlex fallback when Crossref misses
    sc = ScholarBibClient(delay_range=(0.0, 0.0))
    monkeypatch.setattr(
        CrossrefClient,
        "fetch_bibtex_by_doi",
        lambda self, doi: "@article{k, title={DOI Hit}, year={2024}}",
    )
    res_doi = sc.search_and_fetch_bibtex("10.1109/CVPR.2016.90")
    assert res_doi is not None and res_doi.source == "crossref"

    monkeypatch.setattr(CrossrefClient, "fetch_bibtex_by_doi", lambda self, doi: None)
    monkeypatch.setattr(
        OpenAlexClient,
        "search_paper",
        lambda self, q, *, doi="", arxiv_id="": PaperMetadata(
            title="OA DOI Hit",
            doi=doi,
            bibtex="@article{oa1, title={OA DOI Hit}, year={2024}}",
            source="openalex",
        ),
    )
    res_oa_doi = sc.search_and_fetch_bibtex("10.1109/CVPR.2016.90")
    assert res_oa_doi is not None and res_oa_doi.source == "openalex"

    # 2. Direct arXiv ID -> ArxivClient fast path
    monkeypatch.setattr(
        ArxivClient,
        "fetch_by_id",
        lambda self, aid: PaperMetadata(
            title="ArXiv Hit",
            arxiv_id=aid,
            bibtex="@article{ax1, title={ArXiv Hit}, year={2024}}",
            source="arxiv",
        ),
    )
    res_ax = sc.search_and_fetch_bibtex("arXiv:1706.03762")
    assert res_ax is not None and res_ax.source == "arxiv"

    # 3. Google Scholar HTTP 429 -> automatic OpenAlex -> Crossref publisher BibTeX + cooldown!
    scholar_calls = {"n": 0}

    def fake_scholar_429(self: httpx.Client, url: str, **kw: object) -> httpx.Response:
        scholar_calls["n"] += 1
        return httpx.Response(429, text="Too Many Requests")

    monkeypatch.setattr(httpx.Client, "get", fake_scholar_429)
    monkeypatch.setattr(
        OpenAlexClient,
        "search_paper",
        lambda self, q, *, doi="", arxiv_id="": PaperMetadata(
            title="ResNet",
            doi="10.1109/CVPR.2016.90",
            open_access_pdf="https://example.org/resnet.pdf",
            bibtex="@inproceedings{he2016, title={ResNet}, year={2016}}",
            source="openalex",
        ),
    )
    monkeypatch.setattr(
        CrossrefClient,
        "fetch_bibtex_by_doi",
        lambda self, doi: (
            "@inproceedings{He_2016, title={ResNet}, pages={770\u2013778}, year={2016}}"
        ),
    )
    res_429 = sc.search_and_fetch_bibtex("Deep Residual Learning")
    assert res_429 is not None and res_429.source == "crossref" and "770--778" in res_429.bibtex
    assert scholar_calls["n"] == 1
    # Second call uses 5-min cooldown and skips Google Scholar completely!
    res_cd = sc.search_and_fetch_bibtex("Deep Residual Learning")
    assert res_cd is not None and scholar_calls["n"] == 1

    # 4. Fallback chain: OpenAlex (arXiv DOI & publisher DOI miss) -> Crossref -> arXiv -> S2
    sc2 = ScholarBibClient(delay_range=(0.0, 0.0))
    monkeypatch.setattr(
        httpx.Client, "get", MagicMock(side_effect=httpx.ConnectError("scholar down"))
    )
    monkeypatch.setattr(CrossrefClient, "fetch_bibtex_by_doi", lambda self, doi: None)
    assert sc2.search_and_fetch_bibtex("Deep Residual Learning") is not None  # OpenAlex (CR miss)
    monkeypatch.setattr(
        OpenAlexClient,
        "search_paper",
        lambda self, q, *, doi="", arxiv_id="": PaperMetadata(
            title="ArXiv OA",
            doi="10.48550/arxiv.1706.03762",
            bibtex="@article{oa_ax, title={ArXiv OA}, year={2017}}",
            source="openalex",
        ),
    )
    r_oa_ax = sc2.search_and_fetch_bibtex("Attention Is All You Need")
    assert r_oa_ax is not None and r_oa_ax.source == "openalex"

    monkeypatch.setattr(OpenAlexClient, "search_paper", lambda self, q, **kw: None)
    monkeypatch.setattr(ArxivClient, "fetch_by_id", lambda self, aid: None)
    monkeypatch.setattr(CrossrefClient, "search_bibtex", lambda self, q: None)
    monkeypatch.setattr(ArxivClient, "search_paper", lambda self, q: None)
    monkeypatch.setattr(SemanticScholarClient, "search_paper", lambda self, q: None)
    # Direct DOI/arXiv fast-path misses all official APIs and falls through to Scholar (offline)
    with pytest.raises(ScholarError):
        sc2.search_and_fetch_bibtex("10.1109/UNKNOWN.0000")
    with pytest.raises(ScholarError):
        sc2.search_and_fetch_bibtex("arXiv:9999.99999")

    monkeypatch.setattr(
        CrossrefClient,
        "search_bibtex",
        lambda self, q: ScholarResult(
            title="CR",
            bibtex="@article{cr1, title={CR}}",
            scholar_url="https://s",
            source="crossref",
        ),
    )
    r_cr = sc2.search_and_fetch_bibtex("CrossRef Paper")
    assert r_cr is not None and r_cr.source == "crossref"

    monkeypatch.setattr(CrossrefClient, "search_bibtex", lambda self, q: None)
    monkeypatch.setattr(
        ArxivClient,
        "search_paper",
        lambda self, q: PaperMetadata(
            title="AX", bibtex="@article{ax2, title={AX}}", source="arxiv"
        ),
    )
    r_ax2 = sc2.search_and_fetch_bibtex("ArXiv Search Paper")
    assert r_ax2 is not None and r_ax2.source == "arxiv"

    monkeypatch.setattr(ArxivClient, "search_paper", lambda self, q: None)
    monkeypatch.setattr(
        SemanticScholarClient,
        "search_paper",
        lambda self, q: PaperMetadata(
            title="S2",
            doi="10.1/s2",
            bibtex="@article{s2k, title={S2}, year={2025}}",
            source="semantic_scholar",
        ),
    )
    r_s2 = sc2.search_and_fetch_bibtex("S2 Paper")
    assert r_s2 is not None and r_s2.source == "semantic_scholar"

    # When Scholar errors and ALL fallbacks fail, ScholarError propagates
    monkeypatch.setattr(SemanticScholarClient, "search_paper", lambda self, q: None)
    with pytest.raises(ScholarError):
        sc2.search_and_fetch_bibtex("Unreachable Paper")

    # 5. BibManager.normalize_file preserves original doi/eprint/cite_key + records source
    bib = sample_git_repo / "preserve.bib"
    bib.write_text(
        "@article{mykey2024,\n"
        "  title={My Paper},\n"
        "  eprint={2401.00001},\n"
        "  archivePrefix={arXiv},\n"
        "  year={2024}\n"
        "}\n",
        encoding="utf-8",
    )
    fake_sc = MagicMock(spec=ScholarBibClient)
    fake_sc.search_and_fetch_bibtex.return_value = ScholarResult(
        title="My Paper",
        bibtex=(
            "@inproceedings{fetched2024,\n  title={My Paper},\n"
            "  booktitle={ICML},\n  year={2024}\n}"
        ),
        scholar_url="https://scholar.google.com/scholar?q=My+Paper",
        paper_url="https://example.org/my.pdf",
        source="crossref",
    )
    rep = BibManager(scholar_client=fake_sc).normalize_file(bib, sync_scholar=True)
    assert rep["sources"] == {"mykey2024": "crossref"}
    synced = BibManager().list_entries(bib)[0]
    assert synced.cite_key == "mykey2024"
    assert synced.fields["eprint"] == "2401.00001"
    assert synced.url == "https://example.org/my.pdf"

    # 6. PaperReader.enrich_bib falls back: S2 429 -> OpenAlex -> arXiv eprint -> arXiv title
    s2_mock = MagicMock(spec=SemanticScholarClient)
    s2_mock.search_paper.return_value = None
    s2_mock.last_error = "Semantic Scholar rate limit (HTTP 429)"
    reader = PaperReader(repo_path=sample_git_repo, cache_dir=config_dir / "pc", s2_client=s2_mock)

    monkeypatch.setattr(
        OpenAlexClient,
        "search_paper",
        lambda self, q, **kw: PaperMetadata(title="From OA", citation_count=9, source="openalex"),
    )
    enr_oa = reader.enrich_bib(bib)
    assert enr_oa["enriched"] == ["mykey2024"] and enr_oa["sources"] == {"mykey2024": "openalex"}

    monkeypatch.setattr(OpenAlexClient, "search_paper", lambda self, q, **kw: None)
    monkeypatch.setattr(
        ArxivClient,
        "fetch_by_id",
        lambda self, aid: PaperMetadata(title="From ArXiv ID", arxiv_id=aid, source="arxiv"),
    )
    enr_ax1 = reader.enrich_bib(bib)
    assert enr_ax1["enriched"] == ["mykey2024"] and enr_ax1["sources"] == {"mykey2024": "arxiv"}

    monkeypatch.setattr(ArxivClient, "fetch_by_id", lambda self, aid: None)
    monkeypatch.setattr(
        ArxivClient,
        "search_paper",
        lambda self, q: PaperMetadata(title="From ArXiv Title", source="arxiv"),
    )
    enr_ax2 = reader.enrich_bib(bib)
    assert enr_ax2["enriched"] == ["mykey2024"] and enr_ax2["sources"] == {"mykey2024": "arxiv"}


def test_bib_cite_key_sync_and_worktree_aware_api(
    sample_git_repo: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    from leafgit import bib_manager
    from leafgit.bib_manager import (
        PaperReader,
        ScholarResult,
        _unique_cite_key,
        migrate_knowledge_keys,
        rewrite_cite_keys_in_tex,
    )
    from leafgit.web.app import create_app
    from leafgit.worktree_manager import create_worktree

    # _unique_cite_key: unique, a..z suffix, and numeric suffix when all letters are taken
    assert _unique_cite_key("smith2025", set()) == "smith2025"
    assert _unique_cite_key("smith2025", {"smith2025"}) == "smith2025a"
    all_letters = {"k", *(f"k{ch}" for ch in "abcdefghijklmnopqrstuvwxyz"), "k_2"}
    assert _unique_cite_key("k", all_letters) == "k_3"

    # rewrite_cite_keys_in_tex: empty map, ignored dir, multi-key cite, biblatex, unchanged file
    assert rewrite_cite_keys_in_tex(sample_git_repo, {}) == {}
    ignored = sample_git_repo / ".paper_materials"
    ignored.mkdir(parents=True, exist_ok=True)
    (ignored / "skip.tex").write_text("\\cite{old2024}\n", encoding="utf-8")
    (sample_git_repo / "untouched.tex").write_text("No citations here.\n", encoding="utf-8")
    (sample_git_repo / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n"
        "See \\cite{other2020, old2024, old2024extra} and \\parencite[Sec.~2]{old2024}.\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    updates = rewrite_cite_keys_in_tex(sample_git_repo, {"old2024": "new2024canon"})
    assert updates == {"main.tex": 2}
    main_txt = (sample_git_repo / "main.tex").read_text(encoding="utf-8")
    assert "\\cite{other2020, new2024canon, old2024extra}" in main_txt
    assert "\\parencite[Sec.~2]{new2024canon}" in main_txt
    assert "\\cite{old2024}" in (ignored / "skip.tex").read_text(encoding="utf-8")

    # migrate_knowledge_keys: empty knowledge, non-matching, matching
    migrate_knowledge_keys(sample_git_repo, {"old2024": "new2024canon"})
    reader = PaperReader(sample_git_repo, cache_dir=config_dir / "pc2")
    reader.save_knowledge({"old2024": {"title": "Old"}, "stay": {"title": "Stay"}})
    migrate_knowledge_keys(sample_git_repo, {"missing": "x"})
    migrate_knowledge_keys(sample_git_repo, {"old2024": "new2024canon"})
    assert "new2024canon" in reader.load_knowledge() and "old2024" not in reader.load_knowledge()

    # BibManager.add_or_rename_entry replaces in-place (deduping target, preserving others) & syncs
    bib = sample_git_repo / "refs.bib"
    bib.write_text(
        "@article{a1, title={A}, year={2024}}\n\n"
        "@article{b2, title={B}, year={2024}}\n\n"
        "@article{c3, title={C}, year={2024}}\n",
        encoding="utf-8",
    )
    (sample_git_repo / "main.tex").write_text("\\cite{a1} and \\cite{b2}\n", encoding="utf-8")
    # Another paper than the selected a1: added beside it, a1 and its \cite{} untouched
    entry, renamed, tex_upd = BibManager().add_or_rename_entry(
        bib,
        "@article{b2, title={A renamed to B2}, year={2024}}",
        replace_cite_key="a1",
        repo_path=sample_git_repo,
    )
    assert entry.cite_key == "b2a" and renamed == {} and tex_upd == {}
    assert [e.cite_key for e in BibManager().list_entries(bib)] == ["a1", "b2", "c3", "b2a"]
    # The same paper under the key of another entry: never deletes that entry (b2 stays)
    bib.write_text(
        "@article{a1, title={A}, year={2024}}\n\n"
        "@article{b2, title={B}, year={2024}}\n\n"
        "@article{c3, title={C}, year={2024}}\n",
        encoding="utf-8",
    )
    entry, renamed, tex_upd = BibManager().add_or_rename_entry(
        bib,
        "@article{b2, title={A}, author={Ann}, year={2024}}",
        replace_cite_key="a1",
        repo_path=sample_git_repo,
    )
    assert entry.cite_key == "b2a" and renamed == {"a1": "b2a"} and tex_upd == {"main.tex": 1}
    assert [e.cite_key for e in BibManager().list_entries(bib)] == ["b2a", "b2", "c3"]
    assert (sample_git_repo / "main.tex").read_text("utf-8") == "\\cite{b2a} and \\cite{b2}\n"

    # Worktree-aware /api/bib: sync_cite_keys updates ONLY the active worktree's refs.bib & .tex!
    rec = create_worktree(sample_git_repo, "bib-wt")
    wt = sample_git_repo / rec.rel_path
    (wt / "refs.bib").write_text(
        "@misc{draftref, title={Attention Is All You Need}, year={2017}}\n", encoding="utf-8"
    )
    (wt / "main.tex").write_text("Worktree cites \\cite{draftref}.\n", encoding="utf-8")
    (sample_git_repo / "main.tex").write_text(
        "Main still cites \\cite{draftref}.\n", encoding="utf-8"
    )

    fake_sc = MagicMock(spec=ScholarBibClient)
    fake_sc.search_and_fetch_bibtex.return_value = ScholarResult(
        title="Attention Is All You Need",
        bibtex=(
            "@inproceedings{vaswani2017attention,\n"
            "  title={Attention Is All You Need},\n"
            "  year={2017}\n"
            "}"
        ),
        scholar_url="https://scholar.google.com/scholar?q=Attention",
        source="crossref",
    )
    monkeypatch.setattr(bib_manager, "ScholarBibClient", lambda **kw: fake_sc)

    with TestClient(create_app(config_dir=config_dir)) as client:
        client.post(
            "/api/projects",
            json={"name": "paper", "local_path": str(sample_git_repo), "overleaf_id": "ol"},
        )
        client.post(f"/api/worktrees/{rec.worktree_id}/activate")
        listed = client.get("/api/bib").json()
        assert listed["worktree_id"] == rec.worktree_id and listed["branch"] == rec.branch
        norm = client.post(
            "/api/bib/normalize",
            json={"bib_file": "refs.bib", "sync_scholar": True, "sync_cite_keys": True},
        )
        assert norm.status_code == 200
        nd = norm.json()
        assert nd["renamed_keys"] == {"draftref": "vaswani2017attention"}
        assert nd["tex_updates"] == {"main.tex": 1}
        assert "\\cite{vaswani2017attention}" in (wt / "main.tex").read_text(encoding="utf-8")
        # Primary main repo was NOT touched!
        assert "\\cite{draftref}" in (sample_git_repo / "main.tex").read_text(encoding="utf-8")
        # Collision where unique key resolves back to original key (e.g. key 'k_a' when 'k' exists)
        (wt / "refs.bib").write_text(
            "@article{vaswani2017attention, title={T1}, year={2017}}\n\n"
            "@article{vaswani2017attentiona, title={T2}, year={2017}}\n",
            encoding="utf-8",
        )
        rep_same = client.post(
            "/api/bib/normalize",
            json={
                "bib_file": "refs.bib",
                "sync_scholar": True,
                "cite_key": "vaswani2017attentiona",
                "sync_cite_keys": True,
            },
        )
        assert rep_same.status_code == 200 and rep_same.json()["renamed_keys"] == {}

    # Batch Sync All resilience: if entry #1 hits 429 but entry #2 succeeds, do NOT abort batch!
    batch_bib = sample_git_repo / "batch.bib"
    batch_bib.write_text(
        "@misc{unindexed1, title={Local Report 1}, year={2025}}\n\n"
        "@misc{valid2, title={Attention Is All You Need}, year={2017}}\n",
        encoding="utf-8",
    )
    partial_sc = MagicMock(spec=ScholarBibClient)
    partial_sc.search_and_fetch_bibtex.side_effect = [
        ScholarRateLimitError("429 on unindexed1"),
        ScholarResult(
            title="Attention Is All You Need",
            bibtex="@article{vaswani2017, title={Attention Is All You Need}, year={2017}}",
            scholar_url="https://scholar.google.com/scholar?q=Attention",
            source="openalex",
        ),
    ]
    rep_partial = BibManager(scholar_client=partial_sc).normalize_file(batch_bib, sync_scholar=True)
    assert rep_partial["updated"] == ["valid2"]
    assert rep_partial["skipped_rate_limit"] == ["unindexed1"]
