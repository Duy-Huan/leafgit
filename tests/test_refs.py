"""`.ref/`: PDFs of the references that stay on this computer."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from leafgit import refs
from leafgit.bib_manager import BibEntry, BibManager
from leafgit.export import export_zip
from leafgit.overleaf_wrapper import is_ignored_path, is_local_only
from leafgit.ref_pdf import PdfFacts
from leafgit.refs import RefError, RefItem, RefNotebook, RefStore
from leafgit.repo_layout import check_layout, init_layout
from tests.qa.tiny_pdf import fake_poppler, paper

FPGA = "Low Power Acceleration of Efficient Transformers"
GRAPH = "Graph Networks for Traffic Forecasting at Scale"
NEW = "A Paper That Is Not in the Bibliography Yet"
BIB = f"""@article{{smith2024low,
  title={{{FPGA}}},
  doi={{10.1109/TCSI.2024.1}},
  year={{2024}}
}}
@article{{DBLP:conf/x/Lee23,
  title={{{GRAPH}}},
  eprint={{2301.00001}},
  year={{2023}}
}}
"""


@pytest.fixture(autouse=True)
def poppler(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(fake_poppler(tmp_path / "poppler")), prepend=":")

    def _identify(path: Path) -> PdfFacts:
        """The registers know one paper, and a second spelling of another."""
        text = refs.head_text(path)
        for title, doi in ((NEW, "10.1000/new"), (f"{FPGA}: Extended Notes", "")):
            if refs.title_on_page(title, text):
                raw = f"@article{{lee2025paper,\n  title={{{title}}},\n  doi={{{doi}}}\n}}"
                return PdfFacts(title=title, doi=doi, bibtex=raw, source="crossref", verified=True)
        return PdfFacts(bibtex="@misc{ref,\n  title={}\n}", warnings=["Fill in by hand."])

    monkeypatch.setattr(refs, "identify", _identify)


@pytest.fixture
def repo(sample_git_repo: Path) -> Path:
    (sample_git_repo / "refs.bib").write_text(BIB, encoding="utf-8")
    subprocess.run(["git", "commit", "-qam", "refs"], cwd=sample_git_repo, check=True)
    return sample_git_repo


@pytest.fixture
def store(repo: Path) -> RefStore:
    return RefStore(repo)


def entry(repo: Path, key: str) -> BibEntry:
    return next(e for e in BibManager().list_entries(repo / "refs.bib") if e.cite_key == key)


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout


def file_fpga(store: RefStore, tmp_path: Path) -> RefItem:
    pdf = paper(tmp_path / "09876543.pdf", FPGA, doi="10.1109/TCSI.2024.1")
    draft = store.draft(pdf, store.root / "refs.bib")
    assert (draft.kind, draft.matched_citekey) == ("attach", "smith2024low")
    return store.commit(draft.temp_id, store.root / "refs.bib", draft.matched_citekey)


def test_a_pdf_never_reaches_github_or_overleaf(
    repo: Path, store: RefStore, tmp_path: Path
) -> None:
    before = (repo / "refs.bib").read_text()
    item = file_fpga(store, tmp_path)
    assert item.pdf_path == ".ref/pdfs/smith2024low.pdf" and item.verified
    assert (repo / item.pdf_path).is_file() and (repo / "refs.bib").read_text() == before
    # GitHub: ignored by the paper's .gitignore, and here also on branches that lack that line
    assert ".ref/" in (repo / ".gitignore").read_text().splitlines()
    git(repo, "checkout", "-q", "-b", "old")
    (repo / ".gitignore").unlink()
    git(repo, "add", "-A")
    assert ".ref" not in git(repo, "status", "--porcelain")
    # Overleaf: never sent, never deleted by a mirror pull, not in the zip
    for rel in (item.pdf_path, ".ref/index.json", ".ref/inbox/a.txt"):
        assert is_ignored_path(rel) and is_local_only(rel)
    assert not any(".ref" in rel for rel in export_zip(repo, tmp_path / "out.zip"))


def test_layout_ignores_the_store_and_reports_a_committed_one(repo: Path) -> None:
    init_layout(repo)
    assert ".ref/" in (repo / ".gitignore").read_text().splitlines()
    (repo / ".ref").mkdir()
    (repo / ".ref" / "x.pdf").write_bytes(b"%PDF-1.4")
    assert not [f for f in check_layout(repo) if ".ref" in f.path]
    git(repo, "add", "-f", ".ref/x.pdf")
    found = [f for f in check_layout(repo) if f.path == ".ref/"]
    assert found and "git rm -r --cached .ref" in found[0].message


def test_a_worktree_shares_the_store_and_its_deletion_keeps_the_pdfs(
    repo: Path, store: RefStore, tmp_path: Path
) -> None:
    file_fpga(store, tmp_path)
    tree = tmp_path / "tree"
    git(repo, "worktree", "add", "-q", str(tree), "-b", "wt")
    there = RefStore(tree)
    assert there.folder == store.folder and there.pdf(entry(repo, "smith2024low"))
    git(repo, "worktree", "remove", "--force", str(tree))
    assert store.pdf(entry(repo, "smith2024low"))


def test_a_folder_without_git_works(tmp_path: Path) -> None:
    folder = tmp_path / "plain"
    folder.mkdir()
    (folder / ".gitignore").write_text("*.aux")
    store = RefStore(folder)
    store.ensure()
    store.ensure()
    assert (folder / ".gitignore").read_text() == "*.aux\n.ref/\n"
    assert store.waiting() == [] and store.items() == {}


def test_a_linked_store_is_refused(repo: Path, tmp_path: Path) -> None:
    (repo / ".ref").symlink_to(tmp_path)
    with pytest.raises(RefError, match="is a link"):
        RefStore(repo).ensure()


def test_arxiv_id_attaches_and_odd_keys_get_a_file_name(
    repo: Path, store: RefStore, tmp_path: Path
) -> None:
    pdf = paper(tmp_path / "a.pdf", GRAPH, arxiv="2301.00001")
    draft = store.draft(pdf, repo / "refs.bib")
    assert (draft.kind, draft.matched_citekey) == ("attach", "DBLP:conf/x/Lee23")
    item = store.commit(draft.temp_id, repo / "refs.bib", draft.matched_citekey)
    assert item.pdf_path.startswith(".ref/pdfs/DBLP_conf_x_Lee23-")
    assert store.pdf(entry(repo, "DBLP:conf/x/Lee23"))
    assert store.pdf(BibEntry(cite_key="k", fields={"eprint": "2301.00001v2"}))


def test_a_title_alone_is_only_a_suggestion(repo: Path, store: RefStore, tmp_path: Path) -> None:
    pdf = paper(tmp_path / "a.pdf", FPGA)
    draft = store.draft(pdf, repo / "refs.bib")
    assert store.draft(pdf, repo / "refs.bib") == draft
    assert (draft.kind, draft.matched_citekey, draft.verified) == ("suggest", "smith2024low", False)
    # The register's title has a subtitle the .bib lacks: still the same paper.
    longer = store.draft(paper(tmp_path / "b.pdf", f"{FPGA}: Extended Notes"), repo / "refs.bib")
    assert longer.matched_citekey == "smith2024low"


def test_same_paper_under_another_title_on_the_page(
    repo: Path, store: RefStore, tmp_path: Path
) -> None:
    bib = repo / "refs.bib"
    bib.write_text(BIB.replace(FPGA, f"{FPGA}: Extended Notes on Hardware"), encoding="utf-8")
    draft = store.draft(paper(tmp_path / "b.pdf", f"{FPGA}: Extended Notes"), bib)
    assert (draft.kind, draft.matched_citekey) == ("suggest", "smith2024low")


def test_a_new_paper_goes_through_the_bib(repo: Path, store: RefStore, tmp_path: Path) -> None:
    bib = repo / "refs.bib"
    bib.write_text(BIB + "@misc{lee2025paper,\n  title={Taken by Something Else}\n}\n")
    draft = store.draft(paper(tmp_path / "a.pdf", NEW), bib)
    assert (draft.kind, draft.suggested_citekey) == ("new", "lee2025papera")
    assert "journal" in draft.missing_fields and not draft.is_duplicate
    assert "lee2025papera" not in bib.read_text()  # a draft writes nothing
    item = store.commit(draft.temp_id, bib, "lee2025new", draft.raw_bibtex, added_by="agent")
    assert (item.citekey, item.added_by, item.source) == ("lee2025new", "agent", "crossref")
    assert "@article{lee2025new," in bib.read_text()
    with pytest.raises(RefError, match="expired"):
        store.commit(draft.temp_id, bib, "lee2025new", draft.raw_bibtex)


def test_duplicates_by_file_and_by_paper(repo: Path, store: RefStore, tmp_path: Path) -> None:
    bib = repo / "refs.bib"
    file_fpga(store, tmp_path)
    again = store.draft(tmp_path / "09876543.pdf", bib)
    assert again.is_duplicate and "already the PDF of 'smith2024low'" in again.warnings[0]
    # IEEE stamps the date on every download: the bytes differ, the paper does not.
    stamped = paper(tmp_path / "b.pdf", FPGA, doi="10.1109/TCSI.2024.1", note="downloaded today")
    draft = store.draft(stamped, bib)
    assert (draft.kind, draft.matched_citekey) == ("duplicate", "smith2024low")
    with pytest.raises(RefError, match="already has a PDF"):
        store.commit(draft.temp_id, bib, "smith2024low")
    with pytest.raises(RefError, match="already has a PDF"):
        store.commit(draft.temp_id, bib, "smith2024low", draft.raw_bibtex)
    old = store.items()["smith2024low"].sha256
    store.commit(draft.temp_id, bib, "smith2024low", replace=True)
    assert store.items()["smith2024low"].sha256 != old


def test_commit_refuses_what_it_cannot_file(repo: Path, store: RefStore, tmp_path: Path) -> None:
    bib = repo / "refs.bib"
    draft = store.draft(paper(tmp_path / "a.pdf", NEW), bib)
    for temp_id in ("../../etc", "0" * 64):
        with pytest.raises(RefError, match="expired"):
            store.commit(temp_id, bib, "k")
    with pytest.raises(RefError, match="not a valid citation key"):
        store.commit(draft.temp_id, bib, "a, b")
    with pytest.raises(RefError, match="not in refs.bib"):
        store.commit(draft.temp_id, bib, "nobody")
    with pytest.raises(RefError, match="exactly one"):
        store.commit(draft.temp_id, bib, "k", BIB)
    store.discard("../x")
    store.discard(draft.temp_id)
    assert not list(store.tmp.iterdir())


def test_the_inbox(repo: Path, store: RefStore, tmp_path: Path) -> None:
    store.ensure()
    dropped = paper(store.inbox / "ieee.PDF", FPGA, doi="10.1109/TCSI.2024.1")
    loose = paper(store.pdfs / "by-hand.pdf", GRAPH, arxiv="2301.00001")
    (store.inbox / "notes.txt").write_text("x")
    (store.inbox / "link.pdf").symlink_to(dropped)
    assert store.waiting() == [dropped, loose]
    for path in store.waiting():
        draft = store.draft(path, repo / "refs.bib", from_folder=True)
        store.commit(draft.temp_id, repo / "refs.bib", draft.matched_citekey)
    assert store.waiting() == [] and len(store.items()) == 2
    assert not dropped.exists() and not loose.exists()
    kept = paper(store.inbox / "new.pdf", NEW)
    store.discard(store.draft(kept, repo / "refs.bib", from_folder=True).temp_id)
    assert kept.is_file()  # "Cancel" does not throw the author's file away


def test_drafts_are_forgotten_after_a_day(repo: Path, store: RefStore, tmp_path: Path) -> None:
    draft = store.draft(paper(tmp_path / "a.pdf", NEW), repo / "refs.bib")
    (store.tmp / "folder").mkdir()
    for path in store.tmp.glob(f"{draft.temp_id}.*"):
        os.utime(path, (0, 0))
    store.clean_drafts()
    assert [p.name for p in store.tmp.iterdir()] == ["folder"]


def test_a_broken_index_is_rebuilt_from_the_files(
    repo: Path, store: RefStore, tmp_path: Path
) -> None:
    file_fpga(store, tmp_path)
    for broken in ("{", "[]", '{"items": {"a": {"citekey": 1}}}', '{"items": [1]}'):
        store.index_path.write_text(broken)
        assert store.items() == {}
    (path,) = store.waiting()
    draft = store.draft(path, repo / "refs.bib", from_folder=True)
    assert draft.kind == "attach"
    store.commit(draft.temp_id, repo / "refs.bib", draft.matched_citekey)
    assert store.pdf(entry(repo, "smith2024low")) and store.waiting() == []


def test_a_key_changed_anywhere_keeps_its_pdf(repo: Path, store: RefStore, tmp_path: Path) -> None:
    assert store.realign([]) == {}
    file_fpga(store, tmp_path)
    bib = repo / "refs.bib"
    bib.write_text(BIB.replace("smith2024low", "smith2024better"), encoding="utf-8")
    entries = BibManager().list_entries(bib)
    assert store.pdf(entries[0])  # found before anything is renamed
    assert store.realign(entries) == {"smith2024low": "smith2024better"}
    assert (store.pdfs / "smith2024better.pdf").is_file()
    assert store.realign(entries) == {}
    # the entry left the .bib, or its file is gone: nothing to rename
    assert store.realign(entries[1:]) == {}
    (store.pdfs / "smith2024better.pdf").unlink()
    bib.write_text(BIB, encoding="utf-8")
    assert store.realign(BibManager().list_entries(bib)) == {}


def test_a_reused_key_does_not_show_another_papers_pdf(
    repo: Path, store: RefStore, tmp_path: Path
) -> None:
    file_fpga(store, tmp_path)
    other = BibEntry(cite_key="smith2024low", title=GRAPH, doi="10.1000/other")
    assert store.find(other) is None
    by_title = BibEntry(cite_key="k", title=FPGA)
    assert store.pdf(by_title) and store.pdf(BibEntry(cite_key="k", title="Unknown")) is None


def test_replacing_a_pdf_under_a_new_key_removes_the_old_file(
    repo: Path, store: RefStore, tmp_path: Path
) -> None:
    file_fpga(store, tmp_path)
    store.update_notebook("smith2024low", source_id="s1", synced=True)
    renamed = BibEntry(cite_key="new", title=FPGA, doi="10.1109/TCSI.2024.1")
    same = store.pdfs / "smith2024low.pdf"
    copy = tmp_path / "copy.pdf"
    copy.write_bytes(same.read_bytes())
    item = store.adopt(copy, renamed)
    assert item.notebooklm.source_id == "s1"  # the same file stays uploaded
    assert [p.name for p in store.pdfs.iterdir()] == ["new.pdf"]
    changed = paper(tmp_path / "v2.pdf", FPGA, note="v2")
    assert store.adopt(changed, renamed, replace=True).notebooklm == RefNotebook()


def test_filing_the_file_already_in_place(store: RefStore) -> None:
    store.ensure()
    here = paper(store.pdfs / "k.pdf", FPGA)
    assert store.adopt(here, BibEntry(cite_key="k", title=FPGA)).citekey == "k"
    assert here.is_file()


def test_remove_and_notes(repo: Path, store: RefStore, tmp_path: Path) -> None:
    file_fpga(store, tmp_path)
    store.update_notebook("nobody", synced=True)
    store.remove("smith2024low")
    assert store.items() == {} and not list(store.pdfs.iterdir())
    with pytest.raises(RefError, match="no PDF here"):
        store.remove("smith2024low")
    store._save({"gone": RefItem(citekey="gone", pdf_path=".ref/pdfs/../../refs.bib")})
    assert store.path_of(store.items()["gone"]) is None
    store.remove("gone")
    assert json.loads(store.index_path.read_text()) == {"version": "1.1", "items": {}}
