"""Round 5 of the bug hunt, "papers": references, reviews, skills, materials and tickets."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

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
from leafgit.cli import app as cli
from leafgit.file_locks import FileLockError, lock
from leafgit.mcp_server import notebooklm_sync_sources
from leafgit.notebooklm_bridge import NotebookLMBridge
from leafgit.ref_query import RefQuery
from leafgit.registry import ProjectRegistry
from leafgit.reviews_manager import ReviewsManager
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


# -- BH189, BH192, BH193: NotebookLM ---------------------------------------------------------------


def test_no_studio_note_is_dropped(tmp_path: Path) -> None:
    bridge = NotebookLMBridge(tmp_path)
    for i in range(52):
        bridge.save_note(f"note {i}", "text")
    assert len(bridge.status()["studio_notes"]) == 52


def _ask(self: NotebookLMBridge, *_args: object, **_more: object) -> tuple[str, list[object]]:
    cited = [{"source_id": "src-1", "citation_number": 1, "cited_text": "It reaches 91."}]
    return "It is good [1].", cited


def test_an_earlier_answer_names_a_paper_by_its_new_key(
    paper: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(NotebookLMBridge, "_ask", _ask)
    bridge = NotebookLMBridge(paper)
    bridge.bind_notebook("nb", "Reading")
    source = {"source": "a.pdf", "title": "a", "remote_id": "src-1", "cite_key": SLASH}
    bridge.change_sources(lambda sources: sources.append(source) or True)
    bib = paper / "refs.bib"
    assert RefQuery(paper, bib).ask([SLASH], "Good?").answer == f"It is good [{SLASH}]."
    assert bridge.query("Good?").for_agent()["answer"] == f"It is good [{SLASH}]."
    old = RefQuery(paper, bib).answers_path
    BibManager().add_or_rename_entry(
        bib, BIB.replace(SLASH, "gates"), replace_cite_key=SLASH, repo_path=paper
    )
    for text in (old.read_text("utf-8"), old.read_text("utf-8").replace('"keys"', '"none"')):
        old.write_text(text, "utf-8")  # also one that a version before 1.38 kept
        found = RefQuery(paper, bib).ask(["gates"], "Good?")
        assert (found.backend, found.answer) == ("cache", "It is good [gates].")
        assert [p.citekey for p in found.evidence] == ["gates"]
    again = bridge.query("Good?")
    assert again.cached and again.named == "It is good [gates]."
    assert again.evidence == ["[gates] It reaches 91."]


def test_no_agent_syncs_into_a_locked_bib(paper: Path, config_dir: Path) -> None:
    registry = ProjectRegistry(config_dir)
    registry.add_project("paper", paper, "")
    lock(registry, "paper", "refs.bib")
    with pytest.raises(FileLockError):
        notebooklm_sync_sources(pull_to_bib=True, project="paper")
    done = CliRunner().invoke(cli, ["nlm", "sync", "--pull-to-bib", "-p", "paper"])
    assert done.exit_code == 1 and "locked by the author" in done.output


def test_bh195_letter_with_characters_that_latex_lacks(paper: Path) -> None:
    from leafgit.reviews_manager import ReviewsManager, _not_shown

    reviews = ReviewsManager(paper)
    reviews.save_review("a.md", "# Reviewer 1\n\n1. The method is unclear 🙂.\n")
    reviews.parse_review_markdown("a.md")
    reviews.export_rebuttal_letter()
    letter = (paper / ".paper_materials/reviews/Response_to_Reviewers.tex").read_text("utf-8")
    assert "UTFviii@undefined@err" in letter and "🙂" in letter
    log = paper / "x.log"
    assert _not_shown(log) == ""
    log.write_text(
        "LeafGit has no character for \\u8:🙂\nLeafGit has no character for u8:请\n"
        "LeafGit has no character for \\u8:🙂\n",
        "utf-8",
    )
    assert _not_shown(log).startswith("🙂")


def test_bh197_material_is_never_saved_cut_or_over_a_change(paper: Path, client) -> None:
    from leafgit.materials import MaterialsManager

    logs = paper / ".paper_materials/02_experimental_logs"
    MaterialsManager(paper).ensure_structure()
    long = "step,loss\n" * 3000
    (logs / "run.csv").write_text(long, "utf-8")
    where = {"kind": "experiment", "name": "run.csv"}
    shown = client.get("/api/materials/content", params=where).json()
    assert shown["content"] == long and shown["editable"]
    for name, data in (("fig.dat", b"a\0b"), ("old.txt", b"caf\xe9")):
        (logs / name).write_bytes(data)
        got = client.get("/api/materials/content", params=where | {"name": name}).json()
        assert got["editable"] is False
    (logs / "run.csv").write_text("by the agent\n", "utf-8")
    mine = where | {"content": "mine\n", "base": shown["hash"]}
    assert client.post("/api/materials/text", json=mine).status_code == 409
    assert (logs / "run.csv").read_text("utf-8") == "by the agent\n"
    saved = client.post("/api/materials/text", json=where | {"content": "mine\n"}).json()
    again = mine | {"base": saved["hash"], "content": "mine 2\n"}
    assert client.post("/api/materials/text", json=again).status_code == 200
    (logs / "run.csv").unlink()
    assert client.post("/api/materials/text", json=again).status_code == 409


def test_bh197_upload_asks_before_it_replaces(paper: Path, client) -> None:
    def send(kind: str, data: bytes, ask: str = "true") -> int:
        files = {"file": ("x.md", data)}
        params = {"kind": kind, "ask": ask}
        return client.post("/api/materials/upload", params=params, files=files).status_code

    assert send("idea", b"my idea") == 200  # over the skeleton
    assert send("idea", b"my idea") == 200  # the same
    assert send("idea", b"another") == 409
    assert (paper / ".paper_materials/01_idea_summary.md").read_bytes() == b"my idea"
    assert send("idea", b"another", "false") == 200


def test_bh199_edited_slides_are_kept(paper: Path) -> None:
    from leafgit.presentation import generate_presentation

    first = generate_presentation(paper, compile_pdf=False)
    slides = paper / first["tex_path"]
    assert first["kept"] == ""
    assert generate_presentation(paper, compile_pdf=False, theme="Boadilla")["kept"] == ""
    slides.write_text(slides.read_text("utf-8").replace("Questions", "Câu hỏi"), "utf-8")
    kept = generate_presentation(paper, compile_pdf=False)["kept"]
    assert "Câu hỏi" in (paper / kept).read_text("utf-8")
    assert "Câu hỏi" not in slides.read_text("utf-8")


def test_bh199_main_without_protection_is_no_lasting_difference(
    paper: Path, config_dir: Path, client
) -> None:
    from leafgit import manifest

    registry = ProjectRegistry(config_dir)
    proj = registry.get_project("paper")
    assert manifest.record(proj)
    file = paper / manifest.MANIFEST
    text = file.read_text("utf-8")
    file.write_text(text.replace("branch: true", "branch: false"), "utf-8")
    assert [(d["repo"], d["here"]) for d in manifest.differences(proj)] == [("off", "on")]
    manifest.apply(registry, "paper")
    assert manifest.differences(registry.get_project("paper")) == []


def test_bh200_comments_after_number_99_are_comments() -> None:
    from leafgit.review_parser import split_review

    lines = [f"{n}. Please explain point {n} in detail.\n" for n in range(1, 121)]
    found = split_review("# Reviewer 1\n\n" + "\n".join(lines), "A")
    assert len(found) == 120 and not any(one.remark for one in found)
    assert found[-1].text == "Please explain point 120 in detail."


def test_bh201_template_added_twice_at_once(tmp_path: Path, monkeypatch) -> None:
    import io
    import zipfile

    from leafgit import template_store
    from leafgit.scaffold import ScaffoldError

    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as bundle:
        bundle.writestr("main.tex", "\\documentclass{article}")
    target = tmp_path / "templates/mine"
    target.mkdir(parents=True)
    monkeypatch.setattr(template_store, "_new_template", lambda *_a: target)
    with pytest.raises(ScaffoldError, match="already have a template 'mine'"):
        template_store.add_template(tmp_path, "mine", data)


def test_bh209_only_what_was_on_the_screen_is_agreed_to(paper: Path, client) -> None:
    reviews = ReviewsManager(paper)
    reviews.save_review(
        "r.md", "# Reviewer 1\n\n1. The novelty is unclear.\n\n2. Table 2 lacks the deviation.\n"
    )
    reviews.parse_review_markdown("r.md")
    rows = client.get("/api/reviews/r.md/matrix").json()["rows"]
    ids = [row["item_id"] for row in rows]
    for ident in ids:
        reviews.update_item(
            "r.md", ident, concern="c", action_type="rebuttal_only", response_plan="Plan A"
        )
    rows = client.get("/api/reviews/r.md/matrix").json()["rows"]
    seen = {row["item_id"]: row["direction"] for row in rows}
    reviews.update_item("r.md", ids[1], response_plan="Plan B")
    res = client.post("/api/reviews/r.md/approve", json={"item_ids": ids, "seen": seen})
    assert res.status_code == 400 and "Read it again" in res.json()["detail"]
    assert not any(row.get("approved") for row in reviews.get_matrix("r.md"))
    assert client.post("/api/reviews/r.md/approve", json={"item_ids": ids}).json()["items"] == ids
    undo = {"item_ids": ids, "seen": seen, "undo": True}
    assert client.post("/api/reviews/r.md/approve", json=undo).status_code == 200


def test_bh212_a_template_without_a_name_is_told_so(client: TestClient) -> None:
    res = client.post("/api/templates", data={"name": "", "overleaf_id": "a" * 24})
    assert res.status_code == 400 and "name" in res.json()["detail"]
