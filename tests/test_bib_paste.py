"""Scholar BibTeX pasted from a browser, Scholar-style keys, `\\cite{}` renames (RF01-RF03)."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from typer.testing import CliRunner

from leafgit import bib_manager, cli
from leafgit.bib_manager import (
    BibManager,
    ScholarBibClient,
    ScholarRateLimitError,
    ScholarResult,
    _ascii_fold,
    _make_cite_key,
    _match_existing,
    parse_bibtex,
    rewrite_cite_keys_in_tex,
    scholar_style_key,
)

runner = CliRunner()

BIB = (
    "@article{draft1, title={Attention Is All You Need}, author={Vaswani, A.}, year={2017},"
    " url={https://example.org/a}}\n"
    "@misc{bert, title={Some BERT Paper}, doi={10.1/BERT}, year={2019}}\n"
    "@misc{keyonly, year={2001}}\n"  # a stub: no title, no DOI, so the key decides
)

SCHOLAR = (
    "@inproceedings{vaswani2017attention,\n"
    "  title={Attention is all you need},\n"
    "  author={Vaswani, Ashish and Shazeer, Noam},\n"
    "  booktitle={NeurIPS},\n"
    "  year={2017}\n}\n"
    "@article{devlin2019bert,\n  title={Pre-training of deep bidirectional transformers},\n"
    "  doi={10.1/bert},\n  year={2019}\n}\n"
    "@misc{keyonly,\n  title={Something else entirely},\n  year={2001}\n}\n"
    "@book{new2020book,\n  title={A brand new book},\n  year={2020}\n}\n"
)


def _write(tmp_path: Path) -> tuple[Path, Path]:
    bib = tmp_path / "refs.bib"
    bib.write_text(BIB, encoding="utf-8")
    (tmp_path / "main.tex").write_text(
        "\\cite{draft1} \\citep{bert, keyonly} \\parencites{draft1}[2]{bert}\n", encoding="utf-8"
    )
    return bib, tmp_path / "main.tex"


def test_keys_are_written_the_way_scholar_writes_them() -> None:
    assert _ascii_fold("Nguy{\\~e}n Đặng") == "Nguyen Dang"
    assert _make_cite_key("Nguyễn, Văn", "2024", "Đánh giá mô hình") == "nguyen2024danh"
    entry = parse_bibtex("@a{X_1, author={Le, B and Tran, C}, title={The Model}, year={2020}}")[0]
    assert scholar_style_key(entry) == "le2020model"
    assert scholar_style_key(parse_bibtex("@a{x, title={On Things}}")[0]) == "refndthings"


def test_cite_rewrite_covers_capitalised_and_multicite_commands(tmp_path: Path) -> None:
    (tmp_path / "a.tex").write_text(
        "\\Citep[p.~2]{x, a} \\parencites[see][]{a}[3]{b,a} \\textcites(p)(q){a}{c} \\cites{z}\n",
        encoding="utf-8",
    )
    assert rewrite_cite_keys_in_tex(tmp_path, {"a": "b", "b": "c"}) == {"a.tex": 5}
    assert (tmp_path / "a.tex").read_text(encoding="utf-8") == (
        "\\Citep[p.~2]{x, b} \\parencites[see][]{b}[3]{c,b} \\textcites(p)(q){b}{c} \\cites{z}\n"
    )


def test_pasted_scholar_bibtex_replaces_matching_entries_and_renames_cites(
    tmp_path: Path,
) -> None:
    bib, tex = _write(tmp_path)
    report = BibManager().apply_pasted(bib, SCHOLAR, repo_path=tmp_path)
    assert report["replaced"] == {
        "draft1": "vaswani2017attention",  # same title
        "bert": "devlin2019bert",  # same DOI, other title
        "keyonly": "keyonly",  # same key only
    }
    assert report["added"] == ["new2020book"]
    assert report["renamed_keys"] == {"draft1": "vaswani2017attention", "bert": "devlin2019bert"}
    assert report["tex_updates"] == {"main.tex": 4}
    assert tex.read_text(encoding="utf-8") == (
        "\\cite{vaswani2017attention} \\citep{devlin2019bert, keyonly} "
        "\\parencites{vaswani2017attention}[2]{devlin2019bert}\n"
    )
    entries = BibManager().list_entries(bib)
    assert [e.cite_key for e in entries] == [
        "vaswani2017attention",
        "devlin2019bert",
        "keyonly",
        "new2020book",
    ]
    assert entries[0].fields["url"] == "https://example.org/a"  # kept from the old entry
    assert entries[0].fields["booktitle"] == "NeurIPS"


def test_paste_keeps_keys_when_asked_and_never_clashes(tmp_path: Path) -> None:
    bib, tex = _write(tmp_path)
    before = tex.read_text(encoding="utf-8")
    kept = BibManager().apply_pasted(bib, SCHOLAR, sync_cite_keys=False, repo_path=tmp_path)
    assert kept["replaced"] == {"draft1": "draft1", "bert": "bert", "keyonly": "keyonly"}
    assert kept["renamed_keys"] == {} and tex.read_text(encoding="utf-8") == before

    # the pasted key is taken by another entry: the renamed one gets a suffix
    bib.write_text(
        "@misc{old, title={Graph Networks Revisited}}\n@misc{gnn2020graph, title={Other}}\n",
        encoding="utf-8",
    )
    clash = BibManager().apply_pasted(
        bib,
        "@misc{gnn2020graph, title={Graph networks revisited}}\n"
        "@misc{gnn2020graph, title={Totally new}}\n",
    )
    # the first takes `old` by title; the second is another paper than the existing
    # gnn2020graph ("Other"), so it is added under a key of its own and replaces nothing
    assert clash["replaced"] == {"old": "gnn2020grapha"}
    assert clash["added"] == ["gnn2020graphb"]
    added = BibManager().apply_pasted(bib, "@misc{zz, title={Alpha}}\n@misc{zz, title={Beta}}")
    assert added["added"] == ["zz", "zza"]
    assert clash["tex_updates"] == {}  # no repo_path: .tex files are left alone

    with pytest.raises(ValueError, match="No BibTeX entry"):
        BibManager().apply_pasted(bib, "not bibtex")


def test_match_skips_entries_already_taken() -> None:
    existing = parse_bibtex("@misc{a, title={Same Title}, doi={10.1/x}}")
    pasted = parse_bibtex("@misc{b, title={Same Title}, doi={10.1/X}}")[0]
    assert _match_existing(pasted, existing, set()) == 0
    assert _match_existing(pasted, existing, {0}) is None


def test_scholar_block_is_reported_and_fallback_keys_follow_scholar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = ScholarBibClient(delay_range=(0, 0))
    fallback = ScholarResult(
        title="Attention",
        bibtex="@inproceedings{Vaswani_2017, title={Attention Is All You Need},"
        " author={Vaswani, Ashish}, year={2017}}",
        scholar_url="https://scholar.google.com/scholar?q=a",
        source="crossref",
    )
    monkeypatch.setattr(client, "_get_checked", MagicMock(side_effect=ScholarRateLimitError("429")))
    monkeypatch.setattr(client, "_fallback_official_apis", MagicMock(return_value=fallback))
    assert client.scholar_blocked is False
    assert client.search_and_fetch_bibtex("Attention") is fallback
    assert client.scholar_blocked is True
    client.scholar_blocked = False
    assert client.search_and_fetch_bibtex("Attention") is fallback  # during the cooldown
    assert client.scholar_blocked is True

    bib, tex = _write(tmp_path)
    report = BibManager(scholar_client=client).normalize_file(
        bib, cite_key="draft1", sync_cite_keys=True, repo_path=tmp_path
    )
    assert report["scholar_blocked"] is True
    assert report["renamed_keys"] == {"draft1": "vaswani2017attention"}
    assert "\\cite{vaswani2017attention}" in tex.read_text(encoding="utf-8")


def _project(config_dir: Path, repo: Path) -> None:
    from leafgit.registry import ProjectRegistry

    ProjectRegistry(config_dir).add_project("paper", repo, overleaf_id="ol")


def test_paste_route_and_search_say_when_scholar_blocked(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    from leafgit.web.app import create_app

    _write(sample_git_repo)
    _project(config_dir, sample_git_repo)
    client = TestClient(create_app(config_dir))
    res = client.post("/api/bib/paste", json={"raw_bibtex": SCHOLAR})
    assert res.status_code == 200
    data = res.json()
    assert data["renamed_keys"]["draft1"] == "vaswani2017attention"
    assert data["tex_updates"] == {"main.tex": 4} and data["bib_file"] == "refs.bib"
    assert client.post("/api/bib/paste", json={"raw_bibtex": "junk"}).status_code == 400
    bad = client.post("/api/bib/paste", json={"raw_bibtex": SCHOLAR, "bib_file": "../x.bib"})
    assert bad.status_code == 400

    def fake_search(self: ScholarBibClient, query: str) -> ScholarResult:
        self.scholar_blocked = True
        return ScholarResult(title="t", bibtex="@misc{k, title={t}}", scholar_url="u")

    monkeypatch.setattr(ScholarBibClient, "search_and_fetch_bibtex", fake_search)
    found = client.post("/api/bib/search", json={"query": "t"}).json()
    assert found["scholar_blocked"] is True


def test_cli_paste_and_normalize_rename_cites(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(sample_git_repo)
    _project(config_dir, sample_git_repo)
    tex = sample_git_repo / "main.tex"

    res = runner.invoke(cli.app, ["bib", "paste"], input=SCHOLAR)
    assert res.exit_code == 0, res.output
    assert "3 replaced, 1 added" in res.output and "draft1 -> vaswani2017attention" in res.output
    assert "Updated 4" in res.output and "\\cite{vaswani2017attention}" in tex.read_text("utf-8")

    pasted = sample_git_repo / "scholar.bib"
    pasted.write_text("@misc{renamed, title={A brand new book}}\n", encoding="utf-8")
    kept = runner.invoke(cli.app, ["bib", "paste", "--file", str(pasted), "--keep-keys"])
    assert kept.exit_code == 0 and "1 replaced, 0 added" in kept.output
    missing = runner.invoke(cli.app, ["bib", "paste", "--file", str(sample_git_repo / "nope")])
    assert missing.exit_code == 1
    junk = runner.invoke(cli.app, ["bib", "paste"], input="nothing here")
    assert junk.exit_code == 1 and "No BibTeX entry" in junk.output

    monkeypatch.setattr(cli, "_stdin_is_tty", lambda: True)
    prompted = runner.invoke(cli.app, ["bib", "paste"])
    assert "press Ctrl+D" in prompted.output

    fake = MagicMock(spec=ScholarBibClient)
    fake.scholar_blocked = True
    fake.search_and_fetch_bibtex.return_value = ScholarResult(
        title="t",
        bibtex="@misc{x, title={Pre-training of deep bidirectional transformers},"
        " author={Devlin, Jacob}, year={2019}}",
        scholar_url="u",
        source="crossref",
    )
    monkeypatch.setattr(bib_manager, "ScholarBibClient", MagicMock(return_value=fake))
    norm = runner.invoke(cli.app, ["bib", "normalize", "--key", "devlin2019bert"])
    assert norm.exit_code == 0, norm.output
    assert "devlin2019bert -> devlin2019pre" in norm.output
    assert "blocked the automatic request" in norm.output
    assert "\\citep{devlin2019pre" in tex.read_text("utf-8")
    same = runner.invoke(cli.app, ["bib", "normalize", "--key", "keyonly", "--keep-keys"])
    assert same.exit_code == 0 and "keyonly ->" not in same.output


def test_mcp_normalize_renames_cites_by_default(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from leafgit import mcp_server

    _write(sample_git_repo)
    _project(config_dir, sample_git_repo)
    fake = MagicMock(spec=ScholarBibClient)
    fake.search_and_fetch_bibtex.return_value = ScholarResult(
        title="t",
        bibtex="@misc{x, title={Zzz}, author={Kim, Lee}, year={2001}}",
        scholar_url="u",
        source="openalex",
    )
    monkeypatch.setattr(bib_manager, "ScholarBibClient", MagicMock(return_value=fake))
    out: dict[str, Any] = mcp_server.normalize_references(sync_scholar=True, cite_key="keyonly")
    assert out["renamed_keys"] == {"keyonly": "kim2001zzz"}
    assert "kim2001zzz" in (sample_git_repo / "main.tex").read_text("utf-8")


def test_paste_edge_cases_for_keys_and_dois(tmp_path: Path) -> None:
    # pasted `smith` is taken by another entry, so the unique key comes back to `smitha` itself
    bib = tmp_path / "refs.bib"
    bib.write_text(
        "@misc{smitha, title={Deep Things}}\n@misc{smith, title={Other}, doi={10.9/o}}\n",
        encoding="utf-8",
    )
    report = BibManager().apply_pasted(bib, "@misc{smith, title={Deep things}}")
    assert report["replaced"] == {"smitha": "smitha"} and report["renamed_keys"] == {}
    # a DOI that differs from the first entry's is matched with the second
    existing = parse_bibtex("@misc{a, title={A}, doi={10.1/a}}\n@misc{b, title={B}, doi={10.1/b}}")
    assert _match_existing(parse_bibtex("@misc{x, doi={10.1/B}}")[0], existing, set()) == 1


def test_same_paper_is_strict() -> None:
    from leafgit.bib_manager import same_paper

    def e(body: str) -> Any:
        return parse_bibtex(f"@misc{{k, {body}}}")[0]

    assert same_paper(e("doi={10.1/A}, title={X}"), e("doi={10.1/a}, title={Y}"))
    assert not same_paper(e("doi={10.1/a}, title={Same}"), e("doi={10.1/b}, title={Same}"))
    assert same_paper(
        e("title={Attention Is All You Need}"), e("title={Attention is all you need.}")
    )
    # a subtitle added or dropped, at least four words in common
    assert same_paper(
        e("title={BERT: Pre-training of deep bidirectional transformers}"),
        e("title={BERT: Pre-training of deep bidirectional transformers for language}"),
    )
    assert not same_paper(e("title={Attention}"), e("title={Attention is all you need}"))
    assert not same_paper(
        e("title={Same Title Here}, year={2019}"), e("title={Same Title Here}, year={2020}")
    )
    assert same_paper(
        e("title={Graph neural networks for remote sensing images}"),
        e("title={Graph neural network for remote sensing images}"),
    )
    assert not same_paper(e("title={Attention Is All You Need}"), e("title={BERT: Pre-training}"))
    assert not same_paper(e("year={2001}"), e("title={Zzz}"))


def test_save_on_the_selected_entry_never_moves_cites_to_another_paper(tmp_path: Path) -> None:
    # The bug the author hit: Attention was selected, BERT was pasted and saved, and every
    # \cite of Attention was renamed to the BERT key.
    bib, tex = _write(tmp_path)
    entry, renamed, tex_upd = BibManager().add_or_rename_entry(
        bib,
        "@article{devlin2019bert, title={BERT: Pre-training of deep bidirectional transformers},"
        " doi={10.1/bert}, year={2019}}",
        replace_cite_key="draft1",
        repo_path=tmp_path,
    )
    assert entry.cite_key == "devlin2019bert" and renamed == {} and tex_upd == {}
    assert "\\cite{draft1}" in tex.read_text("utf-8")
    keys = [e.cite_key for e in BibManager().list_entries(bib)]
    assert keys == ["draft1", "bert", "keyonly", "devlin2019bert"]
    # adding another paper under a key in use gives it its own key, the old one stays
    other = BibManager().add_entry(bib, "@misc{bert, title={Something else}, year={2001}}")
    assert other.cite_key == "berta"
    assert BibManager().list_entries(bib)[1].title == "Some BERT Paper"
    # a stub with no title may be replaced by the real BibTeX of its paper
    stub, ren, _ = BibManager().add_or_rename_entry(
        bib, "@misc{real2001, title={Real}, year={2001}}", replace_cite_key="keyonly"
    )
    assert stub.cite_key == "real2001" and ren == {"keyonly": "real2001"}


def test_sync_with_scholar_skips_a_lookup_that_found_another_paper(tmp_path: Path) -> None:
    bib, tex = _write(tmp_path)
    fake = MagicMock(spec=ScholarBibClient)
    fake.search_and_fetch_bibtex.return_value = ScholarResult(
        title="BERT",
        bibtex="@misc{devlin2019bert, title={BERT: deep transformers}, year={2017}}",
        scholar_url="u",
    )
    report = BibManager(scholar_client=fake).normalize_file(
        bib, cite_key="draft1", sync_cite_keys=True, repo_path=tmp_path
    )
    assert report["skipped_other_paper"] == ["draft1"] and report["renamed_keys"] == {}
    assert "\\cite{draft1}" in tex.read_text("utf-8")


def test_sync_keeps_the_key_when_the_unique_form_of_the_new_key_is_its_own(
    tmp_path: Path,
) -> None:
    # The lookup's key `smith2020` belongs to another paper; its unique form `smith2020a` is
    # the entry's own key, so nothing is renamed and \cite{smith2020a} stays.
    bib = tmp_path / "refs.bib"
    bib.write_text(
        "@article{smith2020, title={Another study of graphs}, author={Smith, A}, year={2020}}\n"
        "@article{smith2020a, title={Deep nets for maps}, author={Smith, B}, year={2020}}\n",
        "utf-8",
    )
    tex = tmp_path / "main.tex"
    tex.write_text("\\cite{smith2020a} \\cite{smith2020}\n", "utf-8")
    fake = MagicMock(spec=ScholarBibClient)
    fake.search_and_fetch_bibtex.return_value = ScholarResult(
        title="Deep nets for maps",
        bibtex="@article{smith2020, title={Deep nets for maps}, author={Smith, B}, year={2020}}",
        scholar_url="u",
    )
    report = BibManager(scholar_client=fake).normalize_file(
        bib, cite_key="smith2020a", sync_cite_keys=True, repo_path=tmp_path
    )
    assert report["renamed_keys"] == {}
    assert tex.read_text("utf-8") == "\\cite{smith2020a} \\cite{smith2020}\n"
    text = bib.read_text("utf-8")
    assert "@article{smith2020a," in text and "@article{smith2020," in text
