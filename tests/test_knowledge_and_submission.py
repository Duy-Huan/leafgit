"""The paper's knowledge and its submission: reviews, references, versions and packages, in the
shapes that real papers bring and from a worktree."""

from __future__ import annotations

import io
import subprocess
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.annotations import Text

from leafgit import advisor, mcp_server, presentation, repo_layout, scaffold, submissions, versions
from leafgit.bib_manager import (
    BibEntry,
    BibManager,
    cited_key_counts,
    parse_bibtex,
    rewrite_cite_keys_in_tex,
)
from leafgit.git_ops import GitManager
from leafgit.issues import IssueStore
from leafgit.orchestra import PaperOrchestra
from leafgit.pre_submit import run_pre_submit_check
from leafgit.ref_sync import link
from leafgit.refs import RefStore
from leafgit.registry import ProjectConfig, ProjectRegistry
from leafgit.review_check import find_passage
from leafgit.review_parser import split_review
from leafgit.reviews_manager import ReviewsManager, _text_to_latex
from leafgit.web.app import create_app
from leafgit.worktree_manager import create_worktree, resolve_workspace_path

TEX = "\\documentclass{article}\n\\begin{document}\nOld sentence here.\n\\end{document}\n"
SAME = (
    "# Reviewer 1\n1. Please improve the English.\n2. Explain the method in detail.\n\n"
    "# Reviewer 2\n1. Please improve the English.\n2. Add a table of results.\n"
)
OTHER = "# Reviewer 1\n1. Wholly new comment.\n# Reviewer 2\n1. Another new comment.\n"


@pytest.fixture
def paper(config_dir: Path, sample_git_repo: Path) -> Path:
    (sample_git_repo / "main.tex").write_text(TEX)
    GitManager(sample_git_repo).commit("start")
    ProjectRegistry(config_dir).add_project("paper", sample_git_repo, "local_only")
    return sample_git_repo


def _project() -> ProjectConfig:
    return ProjectRegistry().get_project("paper")


def _worktree(repo: Path) -> Path:
    create_worktree(repo, name="draft")
    return resolve_workspace_path(repo, None)[0]


def _answers(manager: ReviewsManager, name: str) -> dict[str, tuple[str, str]]:
    """The comment and the answer by ID; two rows with one ID fail."""
    rows = manager.get_matrix(name)
    found = {
        r["item_id"]: (r["reviewer_comment"].rstrip("."), r.get("rebuttal_response", ""))
        for r in rows
    }
    assert len(found) == len(rows)
    return found


def _answer(manager: ReviewsManager, name: str, item: str, text: str) -> None:
    manager.update_item(name, item, action_type="text_edit", rebuttal_response=text)


def _read(manager: ReviewsManager, text: str, name: str = "r.md") -> str:
    saved = str(manager.save_review(name, text)["name"])
    manager.parse_review_markdown(saved)
    return saved


# -- the main folder and its worktrees ----------------------------------------------------


def test_the_advisor_pack_of_a_worktree_has_the_submission_and_the_letter(paper: Path) -> None:
    submissions.submit_paper(_project(), venue="X", auto_commit=True)
    submissions.log_decision(paper, decision="major_revision")
    letter = ReviewsManager(paper).rebuttal_pdf_path()
    letter.parent.mkdir(parents=True)
    letter.write_bytes(b"%PDF-1")
    root = _worktree(paper)
    (root / "main.tex").write_text(TEX.replace("Old", "New"))
    GitManager(root).commit("revise")
    done = mcp_server.build_advisor_review_pack()
    assert "paper_Response_to_Reviewers.pdf" in done["files"]
    summary = zipfile.ZipFile(root / done["zip_path"]).read("SUMMARY_FOR_ADVISOR.md").decode()
    assert "revising" in summary
    assert "`main.tex`" in summary


def test_a_comment_is_linked_to_the_change_in_the_worktree(paper: Path) -> None:
    _read(ReviewsManager(paper), SAME)
    (_worktree(paper) / "main.tex").write_text(TEX.replace("Old", "New"))
    item = mcp_server.link_review_to_revise_diff("r.md", "R1-C1")["item"]
    assert item["linked_diff_excerpt"] == "New sentence here."


def test_a_comment_is_edited_in_the_worktree(paper: Path) -> None:
    manager = ReviewsManager(paper)
    _read(manager, SAME)
    manager.update_item("r.md", "R1-C1", action_type="text_edit")
    (_worktree(paper) / "main.tex").write_text(TEX.replace("Old", "One\nNew"))
    task = mcp_server.create_review_scoped_edit("r.md", "R1-C1", "main.tex", 4, 5, "shorter")
    assert task["task"]["original_latex"] == "New sentence here.\n\\end{document}"


def test_a_pdf_of_the_worktree_is_drafted(paper: Path) -> None:
    (paper / "others").mkdir(exist_ok=True)
    (paper / "others" / "main.pdf").write_bytes(b"%PDF-1.4 main")
    root = _worktree(paper)
    (root / "others").mkdir(exist_ok=True)
    (root / "others" / "mine.pdf").write_bytes(b"%PDF-1.4 mine")
    for name in ("mine.pdf", "main.pdf"):
        assert mcp_server.ref_draft_pdf(f"others/{name}")["original_filename"] == name


def test_a_bad_draft_of_a_worktree_is_rolled_back_there(paper: Path) -> None:
    root = _worktree(paper)
    (root / "main.tex").write_text(TEX.replace("Old", "Good"))
    mcp_server.orchestra_record_review("improvement", "ok")
    (paper / "main.tex").write_text(TEX.replace("Old", "Author's"))
    GitManager(paper).commit("author")
    (root / "main.tex").write_text(TEX.replace("Old", "Bad"))
    assert mcp_server.orchestra_record_review("degradation", "bad")["rolled_back"]
    assert "Good" in (root / "main.tex").read_text()
    assert "Author's" in (paper / "main.tex").read_text()
    # The checkpoint of the worktree says nothing about the text of the main folder.
    entry = PaperOrchestra(paper).record_review("degradation", "bad")
    assert not entry["rolled_back"]
    assert "another worktree" in entry["note"]
    assert "Author's" in (paper / "main.tex").read_text()


def test_a_roll_back_keeps_tickets_and_submissions(paper: Path) -> None:
    orchestra = PaperOrchestra(paper)
    orchestra.record_review("improvement", "ok")
    IssueStore(paper).create("R1", "figure", "main.tex", "x")
    submissions.submit_paper(_project(), venue="v", auto_commit=True)
    (paper / "main.tex").write_text(TEX + "% bad\n")
    assert orchestra.record_review("degradation", "bad")["rolled_back"]
    assert (paper / "main.tex").read_text() == TEX
    assert len(IssueStore(paper).list()) == 1
    assert len(submissions.load_state(paper).history) == 1


def test_going_back_to_a_version_keeps_what_happened_since(paper: Path) -> None:
    submissions.submit_paper(_project(), venue="v", auto_commit=True)
    IssueStore(paper).create("R1", "figure", "main.tex", "x")
    _read(ReviewsManager(paper), SAME)
    (paper / "main.tex").write_text(TEX + "% later\n")
    versions.restore(paper, "submit-r1-v-v1.0")
    assert (paper / "main.tex").read_text() == TEX
    assert len(submissions.load_state(paper).history) == 1
    assert len(IssueStore(paper).list()) == 1
    assert [r["name"] for r in ReviewsManager(paper).list_reviews()] == ["r.md"]
    assert submissions.submit_paper(_project(), venue="v", auto_commit=True)["record"]["round"] == 2


# -- reviews ------------------------------------------------------------------------------


def test_two_reviewers_with_the_same_words_keep_their_answers(paper: Path) -> None:
    manager = ReviewsManager(paper)
    _read(manager, SAME)
    _answer(manager, "r.md", "R2-C1", "to R2")
    manager.parse_review_markdown("r.md")
    _answer(manager, "r.md", "R1-C1", "to R1")
    manager.parse_review_markdown("r.md")
    found = _answers(manager, "r.md")
    assert found["R1-C1"] == ("Please improve the English", "to R1")
    assert found["R2-C1"] == ("Please improve the English", "to R2")
    assert len(found) == 4


def test_a_deleted_comment_takes_no_other_reviewers_comment_along(paper: Path) -> None:
    manager = ReviewsManager(paper)
    _read(manager, SAME)
    manager.delete_items("r.md", ["R1-C1"])
    manager.parse_review_markdown("r.md")
    assert sorted(_answers(manager, "r.md")) == ["R1-C2", "R2-C1", "R2-C2"]


def test_a_comment_added_to_a_review_gets_an_id_of_its_own(paper: Path) -> None:
    manager = ReviewsManager(paper)
    _read(manager, SAME)
    _answer(manager, "r.md", "R1-C2", "method")
    text = SAME.replace("2. Explain", "2. A comment that was forgotten.\n3. Explain")
    assert _read(manager, text) == "r.md"
    found = _answers(manager, "r.md")
    assert found["R1-C2"] == ("Explain the method in detail", "method")
    assert ("A comment that was forgotten", "") in found.values()
    assert len(found) == 5


def test_the_parts_of_a_comment_replace_only_that_comment(paper: Path) -> None:
    manager = ReviewsManager(paper)
    text = "# Reviewer 1\n1. Fix the table. Fix the plot.\n2. Fix the table.\n" + OTHER[12:]
    text = text.replace("# Reviewer 1\n1. Wholly new comment.\n", "")
    _read(manager, text)
    manager.split_item("r.md", "R1-C1", ["Fix the table.", "Fix the plot."])
    for item in ("R1-C1a", "R1-C1b"):
        _answer(manager, "r.md", item, item)
    manager.parse_review_markdown("r.md")
    found = _answers(manager, "r.md")
    assert found["R1-C1a"][1] == "R1-C1a"
    assert found["R1-C1b"][1] == "R1-C1b"
    assert found["R1-C2"] == ("Fix the table", "")


def test_a_part_that_nobody_answered_keeps_its_words(paper: Path) -> None:
    manager = ReviewsManager(paper)
    _read(manager, SAME.replace("in detail.", "in detail. Name the data."))
    manager.split_item("r.md", "R1-C2", ["Explain the method in detail.", "Name the data."])
    _answer(manager, "r.md", "R1-C2a", "method")
    manager.parse_review_markdown("r.md")
    found = _answers(manager, "r.md")
    assert found["R1-C2a"] == ("Explain the method in detail", "method")
    assert found["R1-C2b"] == ("Name the data", "")


def test_the_letter_of_the_next_round_does_not_replace_the_first(
    config_dir: Path, paper: Path
) -> None:
    manager = ReviewsManager(paper)
    web = TestClient(create_app(config_dir=config_dir))

    def upload(text: str) -> str:
        files = [("files", ("reviews.txt", text.encode()))]
        return str(web.post("/api/reviews/upload", files=files).json()["uploaded"][0]["name"])

    first = upload(SAME)
    _answer(manager, first, "R1-C2", "kept")
    assert upload(SAME) == first  # the same letter again
    second = upload(OTHER)
    assert second != first
    assert _answers(manager, first)["R1-C2"][1] == "kept"
    assert len(_answers(manager, second)) == 2


def test_a_name_in_use_with_an_unreadable_table_is_simply_written(paper: Path) -> None:
    manager = ReviewsManager(paper)
    manager.save_review("r.md", SAME)
    assert manager.save_review("r.md", OTHER)["name"] == "r.md"
    manager._matrix_path("r.md").write_text("{broken")
    assert manager.save_review("r.md", SAME)["name"] == "r.md"


def test_reviews_that_differ_in_the_ending_have_tables_of_their_own(paper: Path) -> None:
    manager = ReviewsManager(paper)
    _read(manager, SAME, "decision.md")
    _answer(manager, "decision.md", "R1-C2", "kept")
    manager.save_review("decision.txt", OTHER)
    assert [r["has_matrix"] for r in manager.list_reviews()] == [True, False]
    manager.parse_review_markdown("decision.txt")
    manager.parse_review_markdown("decision.txt")
    assert _answers(manager, "decision.md")["R1-C2"][1] == "kept"
    assert len(_answers(manager, "decision.txt")) == 2
    (manager.reviews_dir / "decision_matrix.json").write_text("{broken")
    manager._matrix_path("decision.txt").unlink()
    assert manager._matrix_path("decision.txt").name == "decision_matrix.json"


def test_a_reviewer_who_starts_on_the_line_of_the_name(paper: Path) -> None:
    text = (
        "Reviewer #1: This paper proposes a method for the segmentation of images.\n\n"
        "1. The novelty is not clear.\n\nReviewer #2: The experiments are weak and old.\n"
        "- Add ablation studies please.\n"
    )
    pieces = split_review(text, "R")
    assert [(c.reviewer, c.remark) for c in pieces] == [
        ("R1", True), ("R1", False), ("R2", True), ("R2", False)
    ]  # fmt: skip
    assert pieces[0].text.startswith("This paper proposes")


STEPS = "The method now takes three clear steps to work."


def _with(text: str) -> str:
    return TEX.replace("\\end{d", f"{text}\n\\end{{d")


def test_a_comment_stays_done_when_the_revised_paper_is_submitted(paper: Path) -> None:
    submissions.submit_paper(_project(), venue="v", auto_commit=True)
    submissions.log_decision(paper, decision="major_revision")
    manager = ReviewsManager(paper)
    _read(manager, SAME)
    (paper / "main.tex").write_text(_with(STEPS))
    GitManager(paper).commit("revise")
    manager.update_item(
        "r.md",
        "R1-C2",
        action_type="text_edit",
        rebuttal_response="We explain the method in the text.",
        changes=[STEPS],
    )
    asks = [{"ask": "Explain the method", "answered_by": STEPS}]
    assert mcp_server.resolve_review_item("r.md", "R1-C2", asks)["state"] == "done"
    submissions.submit_paper(_project(), venue="v", auto_commit=True)
    assert manager.states("r.md")["R1-C2"]["state"] == "done"
    # A review of the second round is about the second submission.
    _read(manager, OTHER, "second.md")
    with pytest.raises(ValueError, match="already read"):
        manager.update_item("second.md", _first(manager, "second.md"), changes=[STEPS])


def _first(manager: ReviewsManager, name: str) -> str:
    return str(manager.get_matrix(name)[0]["item_id"])


def test_words_in_a_latex_comment_answer_nobody(paper: Path) -> None:
    manager = ReviewsManager(paper)
    _read(manager, SAME)
    (paper / "main.tex").write_text(_with(f"% {STEPS}"))
    with pytest.raises(ValueError, match="not in the paper"):
        manager.update_item("r.md", "R1-C2", changes=[STEPS])
    (paper / "main.tex").write_text(_with(STEPS.replace("three", "5\\% % why?\nmore")))
    given = STEPS.replace("three", "5\\% % why?\nmore")
    assert manager.update_item("r.md", "R1-C2", changes=[given])["changes"] == [given]


def test_a_note_of_the_author_is_no_text_the_reviewers_read(paper: Path) -> None:
    (paper / "others").mkdir(exist_ok=True)
    (paper / "others" / "plan.tex").write_text(STEPS)
    GitManager(paper).commit("notes")
    manager = ReviewsManager(paper)
    _read(manager, SAME)
    (paper / "main.tex").write_text(_with(STEPS))
    assert manager.update_item("r.md", "R1-C2", changes=[STEPS])["changes"] == [STEPS]


def test_a_table_says_which_rows_belong_to_no_comment(paper: Path) -> None:
    manager = ReviewsManager(paper)
    _read(manager, SAME)

    def row(comment: str, plan: str) -> dict[str, str]:
        return {"reviewer_comment": comment, "severity": "Minor", "response_plan": plan}

    english = "Please improve the English."
    given = [row(english, "one"), row(english, "two"), row("Said in other words", "lost")]
    done = mcp_server.apply_reviewer_revision("paper", "r.md", given)
    assert done["not_saved"] == ["Said in other words"]
    plans = {r["item_id"]: r["response_plan"] for r in manager.get_matrix("r.md")}
    assert plans == {"R1-C1": "one", "R2-C1": "two", "R1-C2": "", "R2-C2": ""}


def test_the_letter_names_the_section_with_a_short_title() -> None:
    text = "\\section{One}\n\\section[Short]{The long one}\nWords here.\n"
    assert find_passage({"main.tex": text}, "Words here.") == ("main.tex", 3, "The long one")


@pytest.mark.parametrize(
    ("said", "tex"),
    [
        ("R^2 and {x \\alpha", r"R\textasciicircum{}2 and \{x \textbackslash{}alpha"),
        ("costs $5, then $10 more", r"costs \$5, then \$10 more"),
        ("the $x_i^2$ term", "the $x_i^2$ term"),
        ("p ≤ 3°", r"p \ensuremath{\leq} 3\ensuremath{^\circ}"),
    ],
)
def test_the_words_of_a_reviewer_are_typeset_as_they_are(said: str, tex: str) -> None:
    assert _text_to_latex(said, plain=True) == tex


@pytest.mark.parametrize(
    ("said", "tex"),
    [
        (r"See \ref{a} for R^2, 5\% of α_1", None),
        (r"\(x_i^2\) and \[y_i\] and $$z_i$$", r"\(x_i^2\) and \[y_i\] and $$z_i$$"),
        ("\\begin{align}a_i^2\\end{align}", "\\begin{align}a_i^2\\end{align}"),
    ],
)
def test_an_answer_keeps_its_commands(said: str, tex: str | None) -> None:
    known = r"See \ref{a} for R\textasciicircum{}2, 5\% of \ensuremath{\alpha}\_1"
    assert _text_to_latex(said) == (tex or known)


def _pdf(password: str | None) -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(200, 200)
    writer.add_annotation(0, Text(rect=(1, 1, 20, 20), text="Explain the method."))
    if password is not None:
        writer.encrypt(user_password=password, owner_password="o")
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_a_pdf_with_a_password_is_refused_in_words() -> None:
    assert len(advisor.extract_pdf_comments(_pdf(""))) == 1
    with pytest.raises(ValueError, match="protected by a password"):
        advisor.extract_pdf_comments(_pdf("secret"))


# -- the bibliography -----------------------------------------------------------------------

TWO = (
    "@article{a,\n title={First paper of all}, year={2020}}\n"
    "@article{a,\n title={Second other work}, year={2021}}\n@article{c,\n title={Third thing}}\n"
)
FIRST = "@article{z, title={First paper of all}, year={2020}}"
SECOND = "@article{z, title={Second other work}, year={2021}}"


def _entries(bib: Path) -> list[tuple[str, str]]:
    return [(e.cite_key, e.title.split()[0]) for e in BibManager().list_entries(bib)]


def test_of_two_papers_under_one_key_only_one_is_touched(sample_git_repo: Path) -> None:
    bib, tex = sample_git_repo / "refs.bib", sample_git_repo / "main.tex"
    manager = BibManager()
    bib.write_text(TWO)
    assert manager.delete_entry(bib, "a")
    assert _entries(bib) == [("a", "First"), ("c", "Third")]
    bib.write_text(TWO)
    manager.add_or_rename_entry(bib, FIRST, replace_cite_key="a")
    assert _entries(bib) == [("z", "First"), ("a", "Second"), ("c", "Third")]
    # BibTeX prints the first of them, so \cite{a} never moves to the second.
    for raw, moved in ((FIRST, "z"), (SECOND, "a")):
        bib.write_text(TWO)
        tex.write_text("\\cite{a}")
        manager.apply_pasted(bib, raw, repo_path=sample_git_repo)
        assert tex.read_text() == f"\\cite{{{moved}}}"


def test_the_lookup_moves_no_citation_to_the_second_paper(sample_git_repo: Path) -> None:
    bib, tex = sample_git_repo / "refs.bib", sample_git_repo / "main.tex"
    bib.write_text(TWO)
    tex.write_text("\\cite{a}")

    def find(query: str) -> SimpleNamespace | None:
        return SimpleNamespace(bibtex=SECOND, paper_url="") if "Second" in query else None

    client = SimpleNamespace(search_and_fetch_bibtex=find)
    manager = BibManager(scholar_client=client)  # type: ignore[arg-type]
    manager.normalize_file(bib, sync_cite_keys=True, repo_path=sample_git_repo)
    assert _entries(bib) == [("a", "First"), ("z", "Second"), ("c", "Third")]
    assert tex.read_text() == "\\cite{a}"


def test_a_second_entry_in_the_text_is_not_lost_without_a_word(sample_git_repo: Path) -> None:
    bib = sample_git_repo / "refs.bib"
    bib.write_text(TWO)
    with pytest.raises(ValueError, match="2 BibTeX entries"):
        BibManager().add_entry(bib, FIRST + SECOND)
    assert bib.read_text() == TWO


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("\\cite {a}", "\\cite {NEW}"),
        ("\\citep\n  [see][p.~3] {a, b}", "\\citep\n  [see][p.~3] {NEW, b}"),
        ("\\cite[{[x]}]{a}", "\\cite[{[x]}]{NEW}"),
        ("\\cite{%\n  a,% a\n  b}", "\\cite{%\n  NEW,% a\n  b}"),
        ("\\cite{b% a\n,a}", "\\cite{b% a\n,NEW}"),
        ("\\parencites[{[x]}]{a}[see] {b,a}", "\\parencites[{[x]}]{NEW}[see] {b,NEW}"),
        ("\\cite{aa,a b}", "\\cite{aa,a b}"),
    ],
)
def test_a_new_key_reaches_every_shape_of_citation(tmp_path: Path, before: str, after: str) -> None:
    (tmp_path / "main.tex").write_text(before)
    rewrite_cite_keys_in_tex(tmp_path, {"a": "NEW"})
    assert (tmp_path / "main.tex").read_text() == after


def test_a_citation_with_a_space_is_counted(tmp_path: Path) -> None:
    (tmp_path / "main.tex").write_text("\\cite {a} \\cite[{[x]}]{a}")
    assert cited_key_counts(tmp_path) == {"a": 2}
    assert parse_bibtex(TWO)[0].cite_key == "a"


# -- the PDFs and sources of the references -------------------------------------------------

WHALES = "@article{%s, title={Deep learning of whale songs in the sea}%s}"
TRAFFIC = "@article{%s, title={Graph transformers for traffic forecasts}%s}"


def _file(store: RefStore, entry: BibEntry) -> bytes:
    file = store.root / "new.pdf"
    file.write_bytes(f"%PDF {entry.title}".encode())
    store.adopt(file, entry)
    return f"%PDF {entry.title}".encode()


def test_a_key_given_to_another_paper_costs_no_pdf(sample_git_repo: Path) -> None:
    store = RefStore(sample_git_repo)
    whales = _file(store, parse_bibtex(WHALES % ("a", ", doi={10.1/x}"))[0])
    renamed = parse_bibtex(WHALES % ("b", ", doi={10.1/x}"))[0]
    traffic = parse_bibtex(TRAFFIC % ("a", ", doi={10.1/y}"))[0]
    written = _file(store, traffic)
    for entry, content in ((renamed, whales), (traffic, written)):
        path = store.pdf(entry)
        assert path is not None
        assert path.read_bytes() == content
    assert store.realign([renamed, traffic]) == {"aa": "b"}


def test_without_a_doi_the_title_tells_that_a_key_is_another_papers(sample_git_repo: Path) -> None:
    store = RefStore(sample_git_repo)
    _file(store, parse_bibtex(WHALES % ("a", ""))[0])
    assert store.pdf(parse_bibtex(TRAFFIC % ("a", ""))[0]) is None
    other = "@article{a, title={Glacier songs of the violin in deserts}}"  # letters in common
    assert store.pdf(parse_bibtex(other)[0]) is None
    for corrected in ("Learning whale songs", "Why AI?"):  # too little to tell in the second
        assert store.pdf(parse_bibtex(f"@article{{a, title={{{corrected}}}}}")[0]) is not None


def test_a_source_does_not_follow_its_key_to_another_paper() -> None:
    def source() -> dict[str, str]:
        title = "[a] Deep learning of whale songs in the sea"
        return {"cite_key": "a", "doi": "10.1/x", "title": title, "remote_id": "1"}

    traffic = parse_bibtex(TRAFFIC % ("a", ", doi={10.1/y}"))[0]
    sources = [source()]
    assert link(sources, [traffic], {})
    assert sources[0]["cite_key"] == ""
    sources = [source()]
    link(sources, [traffic, parse_bibtex(WHALES % ("b", ", doi={10.1/x}"))[0]], {})
    assert sources[0]["cite_key"] == "b"
    # Without a DOI the title says so, on a source that LeafGit uploaded and named.
    unknown = parse_bibtex(TRAFFIC % ("a", ""))[0]
    for origin, key in ((".ref/pdfs/a.pdf", ""), ("https://x.example", "a")):
        sources = [source() | {"source": origin}]
        link(sources, [unknown], {})
        assert sources[0]["cite_key"] == key
    sources = [source()]
    assert link(sources, [parse_bibtex(WHALES % ("a", ", doi={10.1/z}"))[0]], {})
    assert sources[0] == source() | {"doi": "10.1/z"}  # only the DOI was corrected


# -- before the submission ------------------------------------------------------------------


def _item(root: Path, name: str, **options: bool) -> tuple[str, list[str]]:
    report = run_pre_submit_check(root, "main.tex", **options)  # type: ignore[arg-type]
    return next((i.status, i.locations) for i in report.items if i.id == name)


def test_figures_are_looked_for_where_latex_finds_them(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "img").mkdir()
    (tmp_path / "img" / "plot.v1.pdf").write_bytes(b"%PDF")
    (tmp_path / "img" / "b.pdf").write_bytes(b"%PDF")
    text = (
        "\\documentclass{article}\n% \\graphicspath{{old/}}\n\\graphicspath{{img/}}\n"
        "\\includegraphics{{plot.v1}.pdf}\\includegraphics* [width=1cm] {b}\n"
        "\\includegraphics{example-image-a}\\includegraphics{\\dir/x}\n"
    )
    (tmp_path / "main.tex").write_text(text)
    assert _item(tmp_path, "figure_quality") == ("pass", [])
    found = [f.message for f in repo_layout.check_layout(tmp_path) if "includes" in f.message]
    assert found == ["includes 'example-image-a', which does not exist"]
    (tmp_path / "main.tex").write_text(text + "\\includegraphics{gone}")
    assert _item(tmp_path, "figure_quality") == ("fail", ["main.tex: missing 'gone'"])


@pytest.mark.parametrize(
    "leak",
    [
        "\\author[1]{Jane Doe}",
        "\\author{Anonymous}\\author{Jane Doe}",
        "\\author {Jane Doe}",
        "\\begin{acks}Thanks\\end{acks}",
    ],
)
def test_a_name_is_found_however_it_is_written(tmp_path: Path, leak: str) -> None:
    (tmp_path / "main.tex").write_text(f"\\documentclass{{article}}\n{leak}\n")
    assert _item(tmp_path, "anonymity", double_blind=True)[0] == "fail"
    (tmp_path / "main.tex").write_text("\\author{Anonymous}\\author[2]{}\n")
    assert _item(tmp_path, "anonymity", double_blind=True)[0] == "pass"


@pytest.mark.parametrize(
    "warning",
    [
        "LaTeX Warning: Citation `averyveryverylongcitationkey2024withmanywordsinside' on "
        "page 1 undefined on input line 4.",
        "LaTeX Warning: Citation 'short' on page 1 undefined on input line 4.",
        "Package biblatex Warning: The following entry could not be found",
    ],
)
def test_an_undefined_citation_is_seen_in_every_log(tmp_path: Path, warning: str) -> None:
    (tmp_path / "main.tex").write_text(TEX)
    log = tmp_path / "build" / "main.log"
    log.parent.mkdir()
    broken = "\n".join(warning[at : at + 79] for at in range(0, len(warning), 79))
    log.write_text(f"start\n{broken}\nend\n")
    status, places = _item(tmp_path, "unresolved_refs")
    assert status == "fail"
    assert places == [warning]


def test_what_was_never_compiled_has_not_passed(tmp_path: Path) -> None:
    (tmp_path / "main.tex").write_text(TEX)
    report = run_pre_submit_check(tmp_path, "main.tex", max_pages=8)
    found = {i.id: (i.status, i.detail) for i in report.items}
    assert found["unresolved_refs"] == (
        "warn",
        "Not checked: the paper is not compiled yet",
    )
    assert found["page_word_limits"] == (
        "warn",
        "The limit of 8 pages was not checked: PDF not compiled",
    )


# -- slides and new papers ------------------------------------------------------------------


def test_slides_keep_formulas_and_leave_out_what_is_no_sentence(tmp_path: Path) -> None:
    (tmp_path / "main.tex").write_text(
        "\\documentclass{article}\n\\newcommand{\\R}{\\mathbb{R}}\n% \\title{Old}\n"
        "\\title{A \\emph{new \\textbf{title}}\\\\Part two}\\author{J. Doe}\n\\begin{document}\n"
        "\\begin{abstract}We get $x^2 + y_i$ in $\\R$ for 5\\% of all~\\citep[see]{a}."
        "\\end{abstract}\n\\section[Short]{The \\texttt{foo} method}\n"
        "The loss is small here.\n\\begin{equation}a_i^2\\end{equation}\n\\[b_i\\]\n"
        "\\begin{figure}\\includegraphics{{p.v1}.png}"
        f"\\caption{{{'w' * 58} $x$ and more}}\\end{{figure}}\n\\end{{document}}\n"
    )
    found = presentation.extract_paper_structure(tmp_path)
    assert found["title"] == "A new title Part two"
    assert found["abstract"] == ["We get $x^2 + y_i$ in \\(\\ldots\\) for 5\\% of all~."]
    assert found["sections"] == [
        {"title": "The foo method", "bullets": ["The loss is small here."]}
    ]
    slides = presentation._render_beamer_tex(found, "Madrid", "169")
    assert f"\\begin{{frame}}{{{'w' * 58} }}" in slides


def test_a_drawing_is_not_taken_for_the_paper(config_dir: Path, tmp_path: Path) -> None:
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        archive.writestr("fig.tex", "\\documentclass[tikz]{standalone}\n")
        archive.writestr("paper.tex", TEX)
    packed.seek(0)
    scaffold.create_project("new", tmp_path, config_dir, zip_file=packed)
    assert ProjectRegistry(config_dir).get_project("new").main_tex == "paper.tex"
