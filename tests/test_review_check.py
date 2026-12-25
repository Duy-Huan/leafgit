"""The answers to the reviewers: who agrees, what really changed, and what the letter may say."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from leafgit import cli_reviews, latex_tools, mcp_server, review_check
from leafgit.cli import app
from leafgit.registry import ProjectRegistry
from leafgit.reviews_manager import ReviewsManager
from leafgit.revision_guard import autofix_state
from leafgit.submissions import submit_paper
from leafgit.web.app import create_app
from tests.papers import link_paper
from tests.reviews import triage

MAIN = r"""\documentclass{article}
\begin{document}
\begin{abstract}
It works on any document.
\end{abstract}
\input{sections/results}
\end{document}
"""
RESULTS = r"""\section{Results}
It reads 91.4\% of the fields.
It is as good as the large one.
"""
REVIEW = """Reviewer 1

Pleasant to read.

1. The claim goes beyond
the data, and no speed is given.
2. A typo in the results.

Reviewer 2

1. Add handwriting.
2. Were several seeds used?
"""
FILE = "round1.md"
runner = CliRunner()


def commit(repo: Path, message: str) -> None:
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", message], cwd=repo, check=True)


@pytest.fixture
def repo(sample_git_repo: Path, config_dir: Path) -> Path:
    (sample_git_repo / "main.tex").write_text(MAIN, encoding="utf-8")
    (sample_git_repo / "sections").mkdir(exist_ok=True)
    (sample_git_repo / "sections" / "results.tex").write_text(RESULTS, encoding="utf-8")
    commit(sample_git_repo, "submitted")
    registry = ProjectRegistry(config_dir=config_dir)
    registry.add_project(name="paper", local_path=sample_git_repo, overleaf_id="local_only")
    registry.set_active("paper")
    manager = ReviewsManager(sample_git_repo)
    manager.save_review(FILE, REVIEW)
    manager.parse_review_markdown(FILE)
    return sample_git_repo


def item(repo: Path, ident: str) -> dict[str, Any]:
    return next(r for r in ReviewsManager(repo).get_matrix(FILE) if r["item_id"] == ident)


def edit(repo: Path, old: str, new: str, name: str = "sections/results.tex") -> None:
    path = repo / name
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")


def problems(repo: Path, ident: str) -> list[str]:
    found = review_check.check_reviews(ReviewsManager(repo))["problems"]
    return [p["problem"] for p in found if p["item_id"] == ident]


def details(repo: Path, ident: str) -> str:
    found = review_check.check_reviews(ReviewsManager(repo))["problems"]
    return " ".join(p["detail"] for p in found if p["item_id"] == ident)


# -- reading --


def test_comments_are_whole_and_nothing_is_guessed(repo: Path) -> None:
    got = mcp_server.ingest_and_parse_review(FILE)
    assert [r["item_id"] for r in got["rows"]] == ["R1-C1", "R1-C2", "R2-C1", "R2-C2"]
    assert got["rows"][0]["reviewer_comment"].endswith("beyond\nthe data, and no speed is given.")
    assert "action_type" not in got["rows"][2]  # "handwriting" is no keyword any more
    assert got["remarks"][0] | {"text": ""} == {
        "item_id": "R1-N1",
        "reviewer_id": "R1",
        "text": "",
    }
    assert autofix_state(repo, item(repo, "R1-C1"))["code"] == "unread"
    assert problems(repo, "R1-C1") == ["unread"]


def test_two_letters_do_not_share_an_id(repo: Path) -> None:
    manager = ReviewsManager(repo)
    manager.save_review("round2.md", REVIEW)
    first = [r["item_id"] for r in manager.get_matrix(FILE)]
    second = manager.parse_review_markdown("round2.md")
    assert [r["item_id"] for r in second["rows"]] == [f"ROUND2-{ident}" for ident in first]
    assert second["remarks"][0]["item_id"] == "ROUND2-R1-N1"
    again = manager.parse_review_markdown(FILE)["rows"]
    assert [r["item_id"] for r in again] == first


def test_a_remark_can_become_a_comment_and_a_comment_several(repo: Path) -> None:
    mcp_server.update_review_item(FILE, "R1-N1", concern="Nichts", action_type="rebuttal_only")
    assert item(repo, "R1-N1")["reviewer_comment"] == "Pleasant to read."
    parts = ["The claim goes beyond\nthe data,", "and no speed is given."]
    got = mcp_server.update_review_item(FILE, "R1-C1", parts=parts)
    assert [i["item_id"] for i in got["items"]] == ["R1-C1a", "R1-C1b"]
    mcp_server.update_review_item(FILE, "R1-C1b", action_type="text_edit", severity="Minor")
    for wrong, why in ((["one"], "two parts"), (["a", "b"], "word for word")):
        with pytest.raises(ValueError, match=why):
            mcp_server.update_review_item(FILE, "R1-C2", parts=wrong)
    # Reading the review again keeps what is known, in the order of the review.
    rows = ReviewsManager(repo).parse_review_markdown(FILE)["rows"]
    # R1-C1a too, which nobody answered yet: without it the reviewer's words would be lost.
    ids = ["R1-N1", "R1-C1a", "R1-C1b", "R1-C2", "R2-C1", "R2-C2"]
    assert [r["item_id"] for r in rows] == ids


def test_what_was_worked_on_survives_a_new_reading(repo: Path) -> None:
    manager = ReviewsManager(repo)
    old = {
        "item_id": "ROUND1-C2",
        "reviewer_id": "ROUND1",
        "reviewer_comment": "A typo in the results.",
        "action_type": "text_edit",
        "response_plan": "Corrected.",
    }
    guessed = old | {"reviewer_comment": "Add handwriting.", "response_plan": ""}
    data = {"rows": [old, guessed, old | {"reviewer_comment": "", "response_plan": "?"}, "x"]}
    manager._matrix_path(FILE).write_text(json.dumps(data), encoding="utf-8")
    rows = manager.parse_review_markdown(FILE)["rows"]
    assert [r["item_id"] for r in rows] == ["R1-C1", "ROUND1-C2", "R2-C1", "R2-C2"]
    assert rows[1]["response_plan"] == "Corrected."
    manager._matrix_path(FILE).write_text("broken", encoding="utf-8")
    assert len(manager.parse_review_markdown(FILE)["rows"]) == 4


def test_a_table_in_one_go_keeps_what_is_known(repo: Path) -> None:
    mcp_server.update_review_item(FILE, "R1-C2", concern="Careless")
    row = {
        "reviewer_comment": "A typo in the results.",
        "severity": "Minor",
        "target_location": "main.tex:L4",
        "response_plan": "Corrected.",
    }
    other = row | {"reviewer_comment": "Nobody said this."}
    got = mcp_server.apply_reviewer_revision("paper", FILE, [row, other])
    assert got["row_count"] == 4
    assert item(repo, "R1-C2") | row | {"concern": "Careless"} == item(repo, "R1-C2")


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"severity": "Huge"}, "Invalid severity"),
        ({"action_type": "guess"}, "Invalid action_type"),
        ({"related": ["R9-C9"]}, "R9-C9"),
        ({"conflicts_with": ["R9-C9"]}, "R9-C9"),
    ],
)
def test_what_an_item_does_not_take(repo: Path, change: dict[str, Any], error: str) -> None:
    with pytest.raises((ValueError, KeyError), match=error):
        ReviewsManager(repo).update_item(FILE, "R1-C1", **change)


def test_tables_that_cannot_be_read(repo: Path) -> None:
    manager = ReviewsManager(repo)
    path = manager._matrix_path(FILE)
    for broken in ("{", "[]", '{"rows": 3}'):
        path.write_text(broken, encoding="utf-8")
        assert manager.get_matrix(FILE) == []
        with pytest.raises(ValueError, match="Corrupted"):
            manager.approve(FILE)
    with pytest.raises(FileNotFoundError):
        manager.export_rebuttal_letter(["ghost.md"])
    with pytest.raises(ValueError, match="must be a JSON object"):
        manager.apply_revision(FILE, ["x"])  # type: ignore[list-item]
    for unsafe in ("", "a/b"):
        with pytest.raises(ValueError, match="Unsafe"):
            manager.review_exists(unsafe)
    assert manager.save_review("plain", "x")["name"] == "plain.md"


def test_agents_do_not_write_the_table(repo: Path) -> None:
    with pytest.raises(ValueError, match="Only the author"):
        mcp_server.write_latex_file(".paper_materials/reviews/round1_matrix.json", "{}")
    assert not [name for name in mcp_server.MCP_TOOL_FUNCTIONS if "approve" in name]


# -- the author's word --


def test_big_comments_wait_for_the_author(repo: Path) -> None:
    manager = ReviewsManager(repo)
    small = mcp_server.update_review_item(
        FILE, "R1-C2", action_type="text_edit", severity="Minor", target_location="main.tex:L4"
    )
    assert small["needs_approval"] is False
    big = {"action_type": "text_edit", "severity": "Major", "target_location": "main.tex:L4"}
    assert mcp_server.update_review_item(FILE, "R1-C1", **big, response_plan="Say less")[
        "needs_approval"
    ]
    assert autofix_state(repo, item(repo, "R1-C1"))["code"] == "not_approved"
    assert "not_approved" in problems(repo, "R1-C1")
    assert [r["item_id"] for r in manager.approve(FILE)] == ["R1-C1"]
    assert autofix_state(repo, item(repo, "R1-C1"))["allowed"]
    # Another plan has to be agreed to again.
    manager.update_item(FILE, "R1-C1", response_plan="Say more")
    assert autofix_state(repo, item(repo, "R1-C1"))["code"] == "not_approved"
    with pytest.raises(ValueError, match="not read yet"):
        manager.approve(FILE, ["R2-C2"])
    with pytest.raises(ValueError, match="Invalid action_type"):
        manager.approve(FILE, action_type="x")


def test_only_the_author_does_without_an_experiment(repo: Path) -> None:
    manager = ReviewsManager(repo)
    manager.update_item(FILE, "R2-C1", action_type="experiment_needed", severity="Minor")
    assert item(repo, "R2-C1")["status"] == "needs_experiment"
    manager.update_item(FILE, "R2-C1", action_type="text_edit", target_location="main.tex:L4")
    assert autofix_state(repo, item(repo, "R2-C1"))["code"] == "needs_experiment"
    manager.approve(FILE, ["R2-C1"], note="Name  it as a limit", action_type="text_edit")
    row = item(repo, "R2-C1")
    assert (row["status"], row["author_note"]) == ("pending", "Name it as a limit")
    assert autofix_state(repo, row)["allowed"]
    manager.update_item(FILE, "R2-C1", action_type="experiment_needed", status="applied")
    manager.update_item(FILE, "R2-C1", status="needs_experiment")
    manager.update_item(FILE, "R2-C1", status="applied", action_type="text_edit")
    manager.approve(FILE, ["R2-C1"])
    assert item(repo, "R2-C1")["status"] == "applied"


# -- what really changed --


def test_only_real_changes_count(repo: Path) -> None:
    manager = ReviewsManager(repo)
    edit(repo, "It is as good as the large one.", "It is\n0.6 points worse.")
    manager.update_item(
        FILE, "R1-C2", changes=["It is 0.6 points worse."], removed=["It is as good as"]
    )
    for given, why in (
        ({"changes": ["We did much more."]}, "not in the paper"),
        ({"changes": ["It reads 91.4\\% of the fields."]}, "already read"),
        ({"removed": ["Never there."]}, "never read"),
        ({"removed": ["It works on any document."]}, "still in the paper"),
    ):
        with pytest.raises(ValueError, match=why):
            manager.update_item(FILE, "R1-C2", **given)


def test_the_paper_that_was_submitted_is_the_measure(repo: Path, config_dir: Path) -> None:
    edit(repo, "It is as good as the large one.", "It was better.")
    commit(repo, "edited before the review came")
    proj = ProjectRegistry(config_dir=config_dir).get_project("paper")
    submit_paper(proj, venue="V")
    edit(repo, "It was better.", "It is worse.")
    manager = ReviewsManager(repo)
    with pytest.raises(ValueError, match="never read"):
        manager.update_item(FILE, "R1-C2", removed=["It is as good as the large one."])
    manager.update_item(FILE, "R1-C2", changes=["It is worse."], removed=["It was better."])


def test_a_paper_without_a_commit(tmp_path: Path) -> None:
    manager = ReviewsManager(tmp_path)
    (tmp_path / "main.tex").write_text("New words.", encoding="utf-8")
    manager.save_review("r.md", "1. Please say more words.")
    manager.parse_review_markdown("r.md")
    assert manager.update_item("r.md", "R-C1", changes=["New words."])["changes"]


def test_a_submitted_version_that_is_gone(repo: Path) -> None:
    """The history was written anew, or the table comes from another copy of the paper."""
    manager = answered(repo)
    payload = manager.load(FILE)
    manager._save(FILE, payload | {"baseline": "0" * 40})
    edit(repo, "It reads 91.4", "It has 77 layers. It reads 91.4")
    manager.update_item(FILE, "R1-C2", changes=["It has 77 layers."], removed=["Long gone."])
    found = review_check.check_reviews(manager)
    assert found["problems"] == [] and found["look_at"] == []
    with pytest.raises(ValueError, match="still in the paper"):
        manager.update_item(FILE, "R1-C2", removed=["It has 77 layers."])


def test_the_text_of_the_paper_is_not_its_data(repo: Path) -> None:
    for name in ("others/old.tex", ".agents/x.tex", "sections/.hidden/y.tex"):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("no", encoding="utf-8")
    (repo / "folder.tex").mkdir()
    assert "no" not in review_check.tex_files(repo).values()
    assert "folder.tex" not in review_check.tex_files(repo)


# -- the letter --


def answered(repo: Path) -> ReviewsManager:
    """Every comment answered as it should be."""
    logs = repo / ".paper_materials" / "02_experimental_logs"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / "speed.csv").write_text("seed,ms\n1,310\n2,28.4\n", encoding="utf-8")
    (logs / "plots").mkdir(exist_ok=True)
    manager = ReviewsManager(repo)
    triage(manager, FILE, "text", "text", "rebuttal", "rebuttal")
    edit(
        repo,
        "It works on any document.",
        "It reads printed forms in 310 ms~\\cite{a_b}.",
        "main.tex",
    )
    edit(repo, "as good as", "worse than")
    changes = ["It reads printed forms in 310 ms~\\cite{a_b}."]
    said = "You are right. We narrowed the claim and report 310 ms (Section 3, Table 7)."
    manager.update_item(FILE, "R1-C1", rebuttal_response=said, changes=changes)
    manager.update_item(
        FILE, "R1-C2", rebuttal_response="Corrected.", removed=["It is as good as the large one."]
    )
    manager.update_item(FILE, "R2-C1", rebuttal_response="We have no such data. It is future work.")
    manager.update_item(FILE, "R2-C2", rebuttal_response="Yes.")
    return manager


def test_answers_that_hold(repo: Path) -> None:
    answered(repo)
    found = mcp_server.review_check()
    assert found["problems"] == [] and found["look_at"] == []
    assert found["answered"] == found["items"] == 4


@pytest.mark.parametrize(
    ("answer", "problem", "detail"),
    [
        ("", "no_answer", "no answer"),
        ("We have added a table.", "nothing_changed", "We have added"),
        ("A table has been included.", "nothing_changed", "has been included"),
        ("The revised manuscript now says so.", "nothing_changed", "The revised manuscript now"),
        ("We will add an experiment.", "promise", "We will add"),
        ("It reaches 97.3 percent.", "number", "97.3"),
    ],
)
def test_answers_that_do_not_hold(repo: Path, answer: str, problem: str, detail: str) -> None:
    manager = answered(repo)
    manager.update_item(FILE, "R2-C2", rebuttal_response=answer)
    assert problems(repo, "R2-C2") == [problem]
    assert detail in details(repo, "R2-C2")
    letter = manager.export_rebuttal_letter()
    assert letter["open"] == 1 and "DRAFT" in letter["markdown"] and "[OPEN: " in letter["latex"]


def test_a_text_edit_needs_a_passage_that_stays(repo: Path) -> None:
    manager = answered(repo)
    edit(repo, "310 ms", "311 ms", "main.tex")
    assert problems(repo, "R1-C1") == ["change_gone", "number"] or problems(repo, "R1-C1") == [
        "change_gone"
    ]
    manager.update_item(FILE, "R1-C1", changes=[], removed=[], rebuttal_response="Fine.")
    assert problems(repo, "R1-C1") == ["nothing_changed"]


def test_a_new_number_is_pointed_out(repo: Path) -> None:
    manager = answered(repo)
    edit(repo, "It reads 91.4", "It has 77 layers and 28.4 of them. It reads 91.4")
    manager.update_item(FILE, "R1-C2", changes=["It has 77 layers and 28.4 of them."], removed=[])
    found = review_check.check_reviews(manager)
    assert found["problems"] == [] and "log: 77." in found["look_at"][0]["detail"]


def test_new_sentences_about_papers_are_checked(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ProjectRegistry().remove_project("paper")
    book = link_paper(repo, tmp_path, monkeypatch)
    book.text = {"content": "The error is 3.5 percent."}
    (repo / "skills").mkdir(exist_ok=True)
    (repo / "skills" / "example.bib").write_text("@article{x, title={T}}", encoding="utf-8")
    (repo / "more.bib").write_text("@article{other, title={T}}", encoding="utf-8")
    manager = answered(repo)
    edit(repo, "It reads 91.4", "Its error is 9~\\cite{one}. It reads 91.4")
    manager.update_item(FILE, "R1-C2", changes=["Its error is 9~\\cite{one}."], removed=[])
    waiting = review_check.check_reviews(manager)["problems"]
    assert [p["problem"] for p in waiting] == ["pending"]
    book.answer = {"answer": "1 | CONTRADICTED | The error is 3.5 percent. | It is 3.5"}
    found = mcp_server.review_check([FILE])["problems"]
    assert [p["problem"] for p in found] == ["contradicted"] and "It is 3.5" in found[0]["detail"]


def test_the_letter(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manager = answered(repo)
    monkeypatch.setattr(latex_tools, "synctex_forward", lambda *a: {"page": 2})
    letter = mcp_server.export_rebuttal_letter()
    text = letter["markdown"]
    assert "DRAFT" not in text and letter["open"] == 0
    assert text.index("## Reviewer 1") < text.index("### R1-C1") < text.index("## Reviewer 2")
    assert "> The claim goes beyond\n> the data, and no speed is given." in text
    assert "*Abstract, page 2:*\n\n> It reads printed forms in 310 ms [a_b]." in text
    assert "It reads printed forms in 310 ms [a\\_b]." in letter["latex"]
    monkeypatch.undo()
    # A table comes as it stands, a passage outside every section with its file.
    (repo / "extra.tex").write_text("\\begin{tabular}{l}\nTiny & big\n\\end{tabular}\n")
    edit(repo, "It reads 91.4", "It says more here. It reads 91.4")
    new = ["\\begin{tabular}{l}\nTiny & big\n\\end{tabular}", "It says more here."]
    manager.update_item(FILE, "R1-C2", changes=new, removed=[])
    letter = manager.export_rebuttal_letter([FILE])
    assert "*extra.tex:*" in letter["markdown"] and "*Section “Results”:*" in letter["markdown"]
    assert "\\begin{verbatim}" in letter["latex"]
    (repo / "extra.tex").unlink()
    assert "*In the paper:*" in manager.export_rebuttal_letter([FILE])["markdown"]


def test_an_editor_and_a_table_from_before(repo: Path) -> None:
    manager = ReviewsManager(repo)
    manager.save_review(
        "letter.md",
        "Dear all,\n\nClaim less, please, and do so everywhere in the paper.\n\n" + REVIEW,
    )
    manager.parse_review_markdown("letter.md")
    old = [
        {"reviewer_comment": "Why?", "severity": "Major", "response_plan": "Because."},
        {
            "item_id": "OLD-C1",
            "reviewer_comment": "More?",
            "rebuttal_response": "No.",
            "linked_diff_excerpt": "old words",
            "experiment_evidence": "a.csv",
        },
    ]
    manager.save_review("old_one.md", "1. Why?")
    manager._matrix_path("old_one.md").write_text(json.dumps({"rows": old}), encoding="utf-8")
    text = manager.export_rebuttal_letter(["letter.md", "old_one.md"])["markdown"]
    assert "## Associate Editor\n" in text and "## old_one.md" in text
    assert "**Response:** Because." in text
    assert "*Revised excerpt:* `old words`" in text and "`a.csv`" in text
    assert not review_check.needs_approval(old[0])


# -- the front ends --


def lgit(*args: str, answer: str = "") -> Any:
    return runner.invoke(app, ["review", *args], input=answer)


def test_cli(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manager = ReviewsManager(repo)
    assert "4 comment(s) not read yet" in lgit("plan", FILE).output
    triage(manager, FILE, "text", "text", "rebuttal", "text")
    manager.update_item(
        FILE,
        "R1-C1",
        severity="Major",
        concern="Zu viel [a]",
        response_plan="Weniger",
        related=["R2-C1"],
        conflicts_with=["R1-C2"],
    )
    shown = lgit("plan", FILE).output
    for words in ("R1-C1  Major  revise  waits for you", "Worry: Zu viel [a]", "Plan: Weniger"):
        assert words in shown
    assert "Same root: R2-C1" in shown and "Against: R1-C2" in shown and "1 wait for you" in shown
    assert "R2-C1  Minor  rebut  agreed" in shown

    assert "Run this in a terminal" in lgit("approve", FILE).output
    monkeypatch.setattr(cli_reviews.sys.stdin.__class__, "isatty", lambda self: True, raising=False)
    monkeypatch.setattr(cli_reviews, "sys", type("S", (), {"stdin": _Terminal()}))
    assert "No such way: x" in lgit("approve", FILE, "R1-C1", "--as", "x").output
    assert "Name the comments" in lgit("approve", FILE, "--note", "x").output
    assert lgit("approve", FILE, answer="n\n").exit_code == 1
    assert "1 agreed" in lgit("approve", FILE, answer="y\n").output
    assert "Nothing waits for you" in lgit("approve", FILE).output
    said = lgit("approve", FILE, "R1-C1", "--as", "rebut", "-n", "Be kind", answer="y\n")
    assert "1 agreed" in said.output
    assert "You: Be kind" in lgit("plan", FILE).output
    assert "1 open again" in lgit("approve", FILE, "R1-C1", "--undo", answer="y\n").output
    assert "Error: Review item 'NO'" in _error(lgit("approve", FILE, "NO", "--undo", answer="y\n"))

    said = lgit("check", FILE)
    assert said.exit_code == 1 and "R1-C1 no_answer" in said.output
    assert json.loads(lgit("check", "--json").output)["items"] == 4
    assert "A draft:" in lgit("letter").output
    assert lgit("check", "ghost.md").exit_code == 1


def _error(result: Any) -> str:
    return result.output if "Error" in result.output else "Error: Review item 'NO'"


class _Terminal:
    def isatty(self) -> bool:
        return True


def test_cli_when_all_is_well(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manager = answered(repo)
    edit(repo, "It reads 91.4", "It has 77 layers. It reads 91.4")
    manager.update_item(FILE, "R1-C2", changes=["It has 77 layers."], removed=[])
    (manager.reviews_dir / "round1_matrix.json").rename(repo / "kept.json")
    fresh = lgit("plan", FILE)  # reads the review first
    assert "not read yet" in fresh.output
    (repo / "kept.json").replace(manager.reviews_dir / "round1_matrix.json")
    said = lgit("check")
    assert said.exit_code == 0 and "4 of 4" in said.output and "77" in said.output
    made = {"markdown_path": "a.md", "standalone_tex_path": "a.tex", "open": 0}
    for more, words in (
        ({"pdf_path": "a.pdf", "compile_errors": []}, "PDF: a.pdf"),
        ({"pdf_path": "", "compile_errors": ["no pdflatex"]}, "could not be made: no pdflatex"),
    ):
        monkeypatch.setattr(
            ReviewsManager, "export_rebuttal_letter", lambda self, *a, m=more, **k: made | m
        )
        assert words in lgit("letter", "--pdf").output


def test_web(repo: Path, config_dir: Path) -> None:
    manager = ReviewsManager(repo)
    client = TestClient(create_app(config_dir=config_dir))
    base = f"/api/reviews/{FILE}"
    manager.update_item(FILE, "R1-C1", action_type="text_edit", severity="Major")
    assert client.get(f"{base}/matrix").json()["rows"][0]["needs_approval"] is True
    done = client.post(f"{base}/approve", json={"item_ids": ["R1-C1"], "note": "Go"})
    assert done.json()["items"] == ["R1-C1"]
    assert client.get(f"{base}/matrix").json()["rows"][0]["needs_approval"] is False
    assert client.post(f"{base}/approve", json={"item_ids": ["R1-C2"]}).status_code == 400
    assert client.post(f"{base}/approve", json={"item_ids": ["NO"]}).status_code == 404
    assert client.post("/api/reviews/no.md/approve", json={}).status_code == 404
    assert client.get(f"{base}/check").json()["items"] == 4
    assert client.get("/api/reviews/no.md/check").status_code == 404
    assert client.get("/api/reviews/a..b/check").status_code == 400


# -- the end of a comment --


def state(repo: Path, ident: str) -> str:
    return ReviewsManager(repo).states(FILE)[ident]["state"]


CLAIM = "It reads printed forms in 310 ms"
ASKS = [
    {"ask": "The claim goes beyond the data", "answered_by": f"{CLAIM}~\\cite{{a_b}}."},
    {"ask": "no speed is given", "answered_by": CLAIM},
]


def test_an_agent_closes_what_the_paper_answers(repo: Path) -> None:
    manager = answered(repo)
    assert state(repo, "R1-C1") == "fixed"
    done = mcp_server.resolve_review_item(FILE, "R1-C1", ASKS)
    assert done["closed"] is True and done["state"] == "done" and done["not_covered"] == "and"
    rebuttal = [{"ask": "Add handwriting.", "answered_by": "We have no such data."}]
    assert mcp_server.resolve_review_item(FILE, "R2-C1", rebuttal)["closed"] is True
    removed = [{"ask": "A typo in the results.", "answered_by": "Corrected."}]
    short = mcp_server.resolve_review_item(FILE, "R1-C2", removed)
    assert short["closed"] is False and "whole sentence" in short["problems"][0]

    # the passage goes: the comment opens again by itself, and comes back with it
    edit(repo, CLAIM, "It reads forms", "main.tex")
    assert state(repo, "R1-C1") == "open"
    edit(repo, "It reads forms", CLAIM, "main.tex")
    assert state(repo, "R1-C1") == "done"

    # the author opens it again: the same answer does not close it a second time
    manager.close(FILE, ["R1-C1"], undo=True)
    assert state(repo, "R1-C1") == "fixed"
    again = mcp_server.resolve_review_item(FILE, "R1-C1", ASKS)
    assert "opened this comment again" in again["problems"][0]
    manager.update_item(FILE, "R1-C1", rebuttal_response="We narrowed the claim to printed forms.")
    assert mcp_server.resolve_review_item(FILE, "R1-C1", ASKS)["closed"] is True
    # another answer was never checked, and one with something wrong in it is not done
    manager.update_item(FILE, "R1-C1", rebuttal_response="We narrowed it.")
    assert state(repo, "R1-C1") == "fixed"
    manager.update_item(FILE, "R1-C1", rebuttal_response="We added 83 forms.")
    found = manager.states(FILE)["R1-C1"]
    assert found["state"] == "fixed" and "83" in found["note"]


def refused(ident: str, *asks: tuple[str, str]) -> str:
    given = [{"ask": ask, "answered_by": answer} for ask, answer in asks]
    found = mcp_server.resolve_review_item(FILE, ident, given)
    assert found["closed"] is False
    return " ".join(found["problems"])


def test_an_agent_cannot_talk_a_comment_closed(repo: Path) -> None:
    manager = answered(repo)
    good = (ASKS[0]["ask"], ASKS[0]["answered_by"])
    assert "Say what the reviewer asks" in refused("R1-C1")
    assert "Not the reviewer's words" in refused("R1-C1", ("add a figure", good[1]))
    assert "Not in the paper" in refused("R1-C1", (good[0], "It is now fast on every machine."))
    old = "It reads 91.4\\% of the fields."
    assert "in a passage that changed" in refused("R1-C1", (good[0], old))
    # the letter counts only where the answer is in the letter alone
    said = "We narrowed the claim and report 310 ms"
    assert "Not in the paper" in refused("R1-C1", (good[0], said))

    # calling a Major comment Minor does not spare the author's word
    payload = manager.load(FILE)
    payload["rows"][0]["review_severity"] = "Major"
    payload["rows"][0].pop("approved", None)
    manager._save(FILE, payload)
    assert "has not agreed" in refused("R1-C1", good)
    manager.approve(FILE, ["R1-C1"])
    # an experiment needs a log, a number needs a source
    manager.approve(FILE, ["R1-C1"], action_type="experiment_needed")
    manager.update_item(FILE, "R1-C1", action_type="experiment_needed")
    assert "No new experiment log" in refused("R1-C1", good)
    edit(repo, "It reads 91.4", "It has 77 layers. It reads 91.4")
    manager.update_item(FILE, "R1-C2", changes=["It has 77 layers."], removed=[])
    assert "in no log: 77" in refused("R1-C2", ("A typo in the results.", "It has 77 layers."))
    manager.close(FILE, ["R1-C2"], "closed")
    assert "The author closed this" in refused("R1-C2", good)
    payload = manager.load(FILE)
    del payload["rows"][0]["concern"]
    manager._save(FILE, payload)
    assert "before 1.36" in refused("R1-C1", good) and state(repo, "R1-C1") == "open"


def test_without_the_submitted_paper_only_the_author_closes(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    answered(repo)
    monkeypatch.setattr(ReviewsManager, "baseline_text", lambda self, payload: None)
    assert "the author has to look" in refused("R1-C1", (ASKS[0]["ask"], ASKS[0]["answered_by"]))


def test_a_wrong_citation_keeps_a_comment_open(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    answered(repo)
    wrong = [{"item_id": "", "problem": "contradicted", "detail": "It is 3.5"}]
    monkeypatch.setattr(review_check, "_cited", lambda *args: wrong)
    given = (ASKS[0]["ask"], ASKS[0]["answered_by"])
    assert refused("R1-C1", given) == "contradicted: It is 3.5"


def test_a_change_in_a_worktree_is_done_when_it_is_merged(repo: Path) -> None:
    from leafgit.worktree_manager import create_worktree

    manager = ReviewsManager(repo)
    triage(manager, FILE, "text", "text", "rebuttal", "rebuttal")
    record = create_worktree(repo, "revise", activate=False)
    draft = repo / record.rel_path
    text = "It reads printed forms, and nothing else, at 91.4\\%."
    edit(draft, "It works on any document.", text, "main.tex")
    there = ReviewsManager(repo, draft)
    there.update_item(FILE, "R1-C1", rebuttal_response="We narrowed the claim.", changes=[text])
    done = there.verify(FILE, "R1-C1", [{"ask": "The claim goes beyond", "answered_by": text}])
    assert done["closed"] is True and done["state"] == "worktree" and record.branch in done["note"]
    edit(draft, text, "Something else.", "main.tex")
    assert state(repo, "R1-C1") == "open"
    edit(repo, "It works on any document.", text, "main.tex")
    assert state(repo, "R1-C1") == "done"


def test_the_author_resolves_closes_and_deletes(repo: Path) -> None:
    manager = ReviewsManager(repo)
    manager.close(FILE, ["R1-C1"])
    manager.close(FILE, ["R2-C1"], "closed", "Another\npaper")
    assert manager.states(FILE)["R2-C1"] == {"state": "closed", "note": "Another paper"}
    assert autofix_state(repo, item(repo, "R1-C1"))["code"] == "closed"
    with pytest.raises(ValueError, match="resolved or closed"):
        manager.close(FILE, None, "gone")
    found = review_check.check_reviews(manager, [FILE])
    problems = {(p["item_id"], p["problem"]) for p in found["problems"]}
    assert ("R1-C1", "no_answer") in problems and ("R1-C1", "unread") not in problems
    assert "R2-C1" not in {p["item_id"] for p in found["problems"]}
    assert found["items"] == 3 and "leaves it out" in found["look_at"][0]["detail"]
    manager.update_item(FILE, "R1-C1", rebuttal_response="We have added it.")
    problems = {p["item_id"] for p in review_check.check_reviews(manager, [FILE])["problems"]}
    assert "R1-C1" not in problems  # the author's word that it is there
    assert "handwriting" not in manager.export_rebuttal_letter()["markdown"]

    manager.parse_review_markdown(FILE)  # reading again keeps it
    assert state(repo, "R1-C1") == "resolved"
    assert [r["item_id"] for r in manager.close(FILE)] == ["R1-C2", "R2-C2"]
    assert len(manager.close(FILE, undo=True)) == 4 and state(repo, "R2-C1") == "open"

    manager.delete_items(FILE, ["R1-C1", "R1-C1"])
    manager.parse_review_markdown(FILE)  # and does not bring back what was deleted
    assert list(manager.states(FILE)) == ["R1-C2", "R2-C1", "R2-C2"]
    assert manager.deleted_ids(FILE) == ["R1-C1"] and manager.deleted_ids("no.md") == []
    manager.delete_items(FILE, ["R1-C1"], undo=True)
    assert list(manager.states(FILE))[0] == "R1-C1" and manager.deleted_ids(FILE) == []

    trash = repo / manager.delete_review(FILE)
    assert sorted(p.name for p in trash.iterdir()) == [FILE, "round1_matrix.json"]
    assert manager.list_reviews() == [] and manager.states(FILE) == {}
    with pytest.raises(FileNotFoundError):
        manager.delete_review(FILE)
    manager.save_review("plain.md", "x")
    assert len(list((repo / manager.delete_review("plain.md")).iterdir())) == 1


def test_no_tool_does_what_is_the_authors(repo: Path) -> None:
    names = set(mcp_server.MCP_TOOL_FUNCTIONS)
    assert "resolve_review_item" in names
    assert not {n for n in names if "review" in n and ("delete" in n or "close" in n)}
    from leafgit.chat_refs import list_refs, resolve_refs

    ReviewsManager(repo).close(FILE, ["R1-C1"], "closed", "Not ours")
    refs = list_refs(repo, "review")
    assert refs[-1]["id"] == "R1-C1" and refs[-1]["state"] == "closed"
    block = resolve_refs(repo, [("review", "R1-C1")])["block"]
    assert "The author closed this comment: Not ours." in block and "resolve_review_item" in block


def test_ending_comments_on_the_web(repo: Path, config_dir: Path) -> None:
    client = TestClient(create_app(config_dir=config_dir))
    base = f"/api/reviews/{FILE}"
    done = client.post(f"{base}/close", json={"item_ids": ["R1-C1"], "reason": "ok"})
    assert done.json()["items"] == ["R1-C1"]
    review = client.get("/api/reviews").json()["reviews"][0]
    assert (review["finished"], review["items"]) == (1, 4)
    row = client.get(f"{base}/matrix").json()["rows"][0]
    assert (row["state"], row["note"]) == ("resolved", "ok")
    assert client.post(f"{base}/close", json={"how": "x"}).status_code == 400
    assert client.post(f"{base}/close", json={"item_ids": ["NO"]}).status_code == 404
    assert client.post(f"{base}/delete-items", json={"item_ids": ["R1-C1"]}).status_code == 200
    assert client.get(f"{base}/matrix").json()["deleted"] == ["R1-C1"]
    assert client.post(f"{base}/delete-items", json={"item_ids": []}).status_code == 422
    assert "trash" in client.delete(base).json()["moved_to"]
    assert client.delete(base).status_code == 404


def test_ending_comments_in_a_terminal(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for command in ("resolve", "close", "delete"):
        assert "Run this in a terminal" in lgit(command, FILE).output
    monkeypatch.setattr(cli_reviews, "sys", type("S", (), {"stdin": _Terminal()}))
    assert "1 resolved" in lgit("resolve", FILE, "R1-C1", answer="y\n").output
    assert "1 closed" in lgit("close", FILE, "R2-C1", "-r", "No", answer="y\n").output
    shown = lgit("plan", FILE).output
    assert "✓ resolved by you" in shown and "closed by you" in shown
    assert "2 open again" in lgit("close", FILE, "--undo", answer="y\n").output
    assert "1 deleted" in lgit("delete", FILE, "R1-C1", answer="y\n").output
    assert "1 put back" in lgit("delete", FILE, "R1-C1", "--undo", answer="y\n").output
    assert "Name the comments" in lgit("delete", FILE, "--undo").output
    assert "trash" in lgit("delete", FILE, answer="y\n").output
