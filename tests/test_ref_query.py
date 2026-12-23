"""Asking about references: NotebookLM first, short passages of the PDFs otherwise."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from leafgit import mcp_server, ref_query
from leafgit.bib_manager import PaperReader
from leafgit.cli import app as cli_app
from leafgit.notebooklm_bridge import NotebookLMBridge, NotebookLMError
from leafgit.ref_query import RefAnswer, RefQuery
from leafgit.refs import RefStore
from tests.papers import Notebook, file_pdf, link_paper
from tests.qa.tiny_pdf import Line


@pytest.fixture
def repo(sample_git_repo: Path, config_dir: Path) -> Path:
    return sample_git_repo


@pytest.fixture(autouse=True)
def notebook(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Notebook:
    return link_paper(repo, tmp_path, monkeypatch)


def query(repo: Path) -> RefQuery:
    return RefQuery(repo, repo / "refs.bib")


def test_notebooklm_answers_for_the_papers_it_has(repo: Path, notebook: Notebook) -> None:
    found = query(repo).ask(["two", "one", "one"], "Which datasets?")
    assert found.answer == "A uses COCO [one, two]. B reaches 91.2% [two]. Nobody says why [9]."
    assert found.compact() == {"answer": found.answer, "backend": "notebooklm"}
    (call,) = notebook.calls
    assert call[:7] == ["ask", "-s", "s1", "-s", "s2", "--notebook", "nb-1"]
    assert call[-2] == "--" and call[-1].startswith("Which datasets?\n\nAnswer in at most")
    # The same question about the same papers costs nothing, whatever its spacing and order.
    again = query(repo).ask(["one", "two"], "which  datasets? ")
    assert (again.answer, again.backend) == (found.answer, "cache") and len(notebook.calls) == 1
    query(repo).ask(["one"], "Which datasets?")
    assert len(notebook.calls) == 2


def test_the_answers_stay_on_this_computer_and_bad_ones_are_dropped(
    repo: Path, notebook: Notebook, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ref_query, "MAX_ANSWERS", 2)
    path = repo / ".ref" / "answers.json"
    for question in ("a?", "b?", "c?"):
        query(repo).ask(["one"], question)
    assert [row["question"] for row in json.loads(path.read_text())] == ["b?", "c?"]
    assert ".ref/" in (repo / ".gitignore").read_text()
    path.write_text(json.dumps([{"question": 1}, *json.loads(path.read_text())]))
    assert query(repo).ask(["one"], "c?").backend == "cache"
    path.write_text("{}")
    assert query(repo).ask(["one"], "c?").backend == "notebooklm"


@pytest.mark.parametrize(
    ("answer", "why"),
    [
        ({"answer": "", "empty_answer_reason": "Nothing in the sources."}, "Nothing in the"),
        ("", "gave no answer"),
    ],
)
def test_an_empty_answer_is_none(repo: Path, notebook: Notebook, answer: Any, why: str) -> None:
    notebook.answer = answer
    found = query(repo).ask(["one"], "Why?")
    assert why in found.degraded and not found.answer
    assert not (repo / ".ref" / "answers.json").exists()


def test_the_pdf_answers_when_notebooklm_cannot(
    repo: Path, notebook: Notebook, tmp_path: Path
) -> None:
    notebook.fail = "signed out"
    filler: list[Line] = [(9, f"Line {n} is about something else entirely.") for n in range(20)]
    table: list[Line] = [
        (9, "method top-5 error"),
        (9, "ours 28.4"),
        (9, "The efficiency on COCO is 10-"),
        (9, "20 percent higher."),
    ]
    file_pdf(repo, tmp_path, "one", filler, [*filler[:10], *table], filler)
    found = query(repo).ask(["one", "two"], "What is the top-5 error and the efficiency on COCO?")
    assert found.degraded == "signed out" and found.backend == "pdf"
    first = found.passages[0]
    assert (first.citekey, first.page) == ("one", 2) and "ours 28.4\nThe" in first.text
    assert "10-\n20 percent" in first.text  # never "1020"
    assert all(len(p.text) <= 450 for p in found.passages) and len(found.passages) <= 3
    assert found.missing == {"two": "In NotebookLM, but its PDF is not on this computer."}


def test_verify_quotes_the_pdf_first(repo: Path, notebook: Notebook, tmp_path: Path) -> None:
    file_pdf(repo, tmp_path, "one", [(9, "It reaches 91.2 percent.")])
    found = query(repo).ask(["one", "four"], "91.2 percent", "verify")
    assert notebook.calls == []
    assert [(p.citekey, p.page, p.text, p.where) for p in found.passages] == [
        ("one", 1, "It reaches 91.2 percent.", "p. 1")
    ]
    assert "Neither in NotebookLM" in found.missing["four"]  # its abstract proves nothing
    none = query(repo).ask(["one"], "the of quantum", "verify")
    assert none.missing == {
        "one": "The paper has no passage with these words. Try the words it uses."
    }


def test_verify_without_a_pdf_quotes_what_notebooklm_reads(repo: Path, notebook: Notebook) -> None:
    notebook.found = [
        {"source_id": "s2", "text": " Traffic falls by 12 percent. "},
        {"source_id": "s2", "text": " "},
        "noise",
    ]
    found = query(repo).ask(["two"], "traffic 12 percent", "verify")
    assert [(p.citekey, p.text, p.where) for p in found.passages] == [
        ("two", "Traffic falls by 12 percent.", "NotebookLM")
    ]
    assert notebook.calls == [
        ["source", "search", "-s", "s2", "--notebook", "nb-1", "--limit", "3", "--json", "--"]
        + ["traffic 12 percent"]
    ]
    notebook.fail = "signed out"
    failed = query(repo).ask(["two"], "traffic", "verify")
    assert failed.degraded == "signed out" and failed.missing == {
        "two": "In NotebookLM, but its PDF is not on this computer."
    }


def test_papers_nobody_has(repo: Path, notebook: Notebook) -> None:
    found = query(repo).ask(["three", "four"], "What is measured?")
    assert notebook.calls == [] and found.backend == "pdf"
    assert [(p.citekey, p.page, p.text) for p in found.passages] == [
        ("four", 0, "We measure four things.")
    ]
    assert found.missing["three"].endswith("the PDF: https://doi.org/10.1109/THREE.3")
    assert query(repo).ask(["two"], "x1", "verify").missing
    (repo / "refs.bib").write_text("@misc{bare,\n  title={Bare}\n}\n")
    assert query(repo).ask(["bare"], "why").missing["bare"].endswith("the author for the PDF.")


def test_cards(
    repo: Path, notebook: Notebook, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file_pdf(repo, tmp_path, "three", [(9, "Cover")], [(9, "Smith"), (9, "ABSTRACT. We show.")])
    found = query(repo).ask(["one", "three", "four"], "")
    assert found.cards["one"].model_dump() == {
        "summary": "It is about COCO.",
        "keywords": ["COCO", "power"],
    }
    assert [(p.citekey, p.page, p.text) for p in found.passages] == [
        ("three", 2, "ABSTRACT. We show."),
        ("four", 0, "We measure four things."),
    ]
    assert notebook.calls == [["source", "guide", "--notebook", "nb-1", "--json", "--", "s1"]]
    # Another computer reads the card from Git.
    (card,) = (repo / ".paper_materials" / "ref_cards").iterdir()
    assert card.name == "s1.json" and "Low Power Transformers" in card.read_text()
    assert query(repo).cards(["one"]).cards and len(notebook.calls) == 1
    # A PDF without the word "abstract" gives its first lines, and a scan nothing.
    file_pdf(repo, tmp_path, "two", [(9, "Graph Networks"), (9, "We begin.")])
    notebook.guide = "not JSON"
    plain = query(repo).cards(["two", "one"])
    assert plain.degraded == "NotebookLM has no summary of this source yet."
    assert plain.passages[0].text == "Graph Networks\nWe begin." and "one" in plain.missing
    monkeypatch.setattr(ref_query, "_text", lambda _p: "")
    assert "two" in query(repo).cards(["two"]).missing


def test_cards_stop_before_the_agent_gives_up(
    repo: Path, notebook: Notebook, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ref_query, "CARD_SECONDS", -1)
    assert query(repo).cards(["one"]).missing == {"one": "Not asked yet: call again for this one."}
    notebook.guide = {"summary": "S", "keywords": "none"}
    monkeypatch.setattr(ref_query, "CARD_SECONDS", 40)
    assert query(repo).cards(["one"]).cards["one"].keywords == []


def test_a_source_id_cannot_leave_the_folder(repo: Path, notebook: Notebook) -> None:
    bridge = NotebookLMBridge(repo)
    cfg = bridge._load_config()
    cfg.synced_sources[0]["remote_id"] = "../../../evil"
    bridge._save_config(cfg)
    assert query(repo).cards(["one"]).cards
    assert [p.name for p in (repo / ".paper_materials" / "ref_cards").iterdir()] == [
        "_________evil.json"
    ]


def test_a_locked_pdf_has_no_text(repo: Path, notebook: Notebook, tmp_path: Path) -> None:
    file_pdf(repo, tmp_path, "one", [(9, "Words")])
    path = RefStore(repo).pdf(query(repo).entries["one"])
    assert path is not None
    path.write_bytes(b"%PDF-1.4 LOCKED")
    assert "one" in query(repo).ask(["one"], "words", "verify").missing


def test_ligatures_are_found(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ref_query, "_poppler", lambda *_a: "The classiﬁcation of ﬂows, 10² times.")
    found = ref_query.passages([ref_query._text(Path("x"))], "classification", 400)
    assert found == [(1, "The classification of flows, 10² times.")]


def test_no_line_is_skipped() -> None:
    lines = [str(n) * 300 for n in range(5)] + ["short"] * 40
    windows = ref_query._windows(lines, 450)
    assert {n for first, last, _ in windows for n in range(first, last + 1)} == set(range(45))
    assert ref_query._windows([], 450) == []


def test_what_cannot_be_asked(repo: Path, notebook: Notebook) -> None:
    with pytest.raises(ValueError, match="at least one"):
        query(repo).ask([" "], "x")
    with pytest.raises(ValueError, match=r"^Not in refs\.bib: ghost\.$"):
        query(repo).ask(["one", "ghost"], "x")
    many = "".join(f"@misc{{k{n},\n  title={{T{n}}}\n}}\n" for n in range(13))
    (repo / "refs.bib").write_text(many)
    with pytest.raises(ValueError, match="at most 12"):
        query(repo).ask([f"k{n}" for n in range(13)], "x")


def test_without_a_notebook_nothing_is_asked(repo: Path, notebook: Notebook) -> None:
    config = repo / ".paper_materials" / "notebooklm_config.json"
    config.write_text(json.dumps({**json.loads(config.read_text()), "notebook_id": ""}))
    assert query(repo).ask(["one"], "x1").missing and notebook.calls == []
    with pytest.raises(NotebookLMError):
        NotebookLMBridge(repo).ask_sources("x", ["s1"])


def test_an_answer_that_cannot_be_kept_is_still_given(repo: Path, notebook: Notebook) -> None:
    (repo / ".ref").symlink_to(repo / "elsewhere")
    (repo / ".paper_materials" / "ref_cards").write_text("in the way")
    assert query(repo).ask(["one"], "Which datasets?").backend == "notebooklm"
    assert query(repo).cards(["one"]).cards


def test_questions_hold_up_nobody(repo: Path) -> None:
    lock = mcp_server._project_locks["paper"]
    for tool in ("ref_query", "ref_search", "ref_check", "notebooklm_query"):
        with mcp_server._lock(mcp_server.MCP_TOOL_FUNCTIONS[tool], {}):
            assert not lock.locked()
    with mcp_server._lock(mcp_server.ref_list, {}):
        assert lock.locked()


def test_the_words_behind_an_answer(repo: Path, notebook: Notebook, tmp_path: Path) -> None:
    file_pdf(repo, tmp_path, "one", [(9, "We begin.")], [(9, "The error is 3.5 percent.")])
    notebook.answer = {
        "answer": "Both are fast [1, 2].\n\n* The error is **3.5** [1].\n\n📊 Want a table?",
        "references": [
            {"source_id": "s1", "citation_number": 1, "cited_text": "The error is 3.5 percent."},
            {"source_id": "s2", "citation_number": 2, "cited_text": "Filler. It is fast."},
        ],
    }
    found = query(repo).ask(["one", "two"], "How good?")
    assert found.answer == "Both are fast [one, two].\n\n* The error is 3.5 [one]."
    assert [(p.where, p.text) for p in found.evidence] == [  # what has a number comes first
        ("p. 2", "The error is 3.5 percent."),
        ("NotebookLM", "Filler. It is fast."),
    ]
    assert query(repo).ask(["one", "two"], "How good?").evidence == found.evidence  # kept


def test_each_paper_is_asked_alone(repo: Path, notebook: Notebook) -> None:
    def _answer(args: list[str]) -> Any:
        source = args[args.index("-s") + 1]
        return {
            "answer": f"It is {source} [1].",
            "references": [{"source_id": source, "citation_number": 1, "cited_text": "Words."}],
        }

    notebook.answer = _answer
    found = query(repo).ask_each(["one", "two", "four"], "What is it?")
    assert found.answers == {"one": "It is s1.", "two": "It is s2."}
    assert [p.citekey for p in found.evidence] == ["one", "two"]
    assert [p.citekey for p in found.passages] == ["four"] and not found.pending
    assert all(call.count("-s") == 1 for call in notebook.calls) and len(notebook.calls) == 2
    assert query(repo).ask_each(["two"], "What is it?").answers and len(notebook.calls) == 2
    # What is not there in time is named; NotebookLM goes on, and the next call has it.
    late = query(repo).ask_each(["one"], "And now?", seconds=0)
    assert late.pending == ["one"] or late.answers
    assert query(repo).ask_each(["one"], "And now?").answers["one"] == "It is s1."
    notebook.fail = "signed out"
    failed = query(repo).ask_each(["one"], "Why?")
    assert failed.degraded == "signed out" and not failed.pending and "one" in failed.missing
    with pytest.raises(ValueError, match="Ask a question"):
        query(repo).ask_each(["one"], " ")


def test_a_stop_ends_the_questions(repo: Path, notebook: Notebook) -> None:
    assert list(query(repo).asking(["one"], "What?", lambda: True)) == []
    assert notebook.calls == []


def test_search_names_the_papers(repo: Path, notebook: Notebook, tmp_path: Path) -> None:
    file_pdf(repo, tmp_path, "one", [(9, "Cover.")], [(9, "The top-5 error is 3.57 percent.")])
    notebook.found = [
        {"source_id": "s1", "text": "error is 3.57"},
        {"source_id": "elsewhere", "text": "top-5 error 3.57 percent"},
        {"source_id": "s1", "text": "the same passage again"},
        {"source_id": "s2", "text": "An error of traffic."},
        {"source_id": "s2", "text": "The top-5 error of traffic is 9 percent."},
    ]
    found = query(repo).search("top-5 error percent")
    places = [(p.citekey, p.where) for p in found.passages]
    assert places == [("one", "p. 2"), ("two", "NotebookLM")]
    assert [p.citekey for p in query(repo).search("top-5 error", limit=1).passages] == ["one"]
    notebook.calls.clear()
    named = query(repo).search("top-5 error", ["one"])
    assert named.passages[0].page == 2 and notebook.calls == []
    notebook.fail = "signed out"
    local = query(repo).search("top-5 error")
    assert local.degraded == "signed out" and [p.page for p in local.passages] == [2]
    with pytest.raises(ValueError, match="what to look for"):
        query(repo).search(" ")


def test_search_among_many_papers(repo: Path, notebook: Notebook) -> None:
    notebook.found = [{"source_id": "s2", "text": "Traffic is slow."}]
    keys = ["one", "two", "three", "four"]
    assert [p.citekey for p in query(repo).search("traffic", keys).passages] == ["two"]
    notebook.found = [{"source_id": "s2", "text": "Nothing in common."}]
    assert query(repo).search("traffic", keys).compact() == {}


def test_mcp_ref_query(repo: Path, notebook: Notebook) -> None:
    found = mcp_server.ref_query(["one"], "Which datasets?")
    assert set(found) == {"project", "answer", "backend"}
    each = mcp_server.ref_query(["one"], "Which datasets?", each=True)
    assert set(each["answers"]) == {"one"}
    notebook.found = [{"source_id": "s2", "text": "Traffic is slow."}]
    assert mcp_server.ref_search("traffic")["passages"][0]["citekey"] == "two"
    notebook.found = "not JSON"
    assert "missing" in mcp_server.ref_query(["one"], "x1", mode="verify")
    with pytest.raises(ValueError, match="mode is"):
        mcp_server.ref_query(["one"], "x", mode="full")


def test_mcp_read_cited_paper_leaves_the_pdf_to_notebooklm(
    repo: Path, notebook: Notebook, tmp_path: Path
) -> None:
    known = {key: {"title": key, "abstract": "Abs."} for key in ("one", "two", "three")}
    known["two"]["abstract"] = ""
    PaperReader(repo).save_knowledge(known)
    for key in ("one", "two", "three"):
        file_pdf(repo, tmp_path, key, [(9, f"The whole text of {key}.")])
    brief = mcp_server.read_cited_paper("one")
    assert brief["abstract"] == "Abs." and "ref_query" in brief["hint"]
    assert "pdf_text_excerpt" not in brief and notebook.calls == []
    full = mcp_server.read_cited_paper("one", full_text=True)
    assert "The whole text of one." in full["pdf_text_excerpt"]
    # No abstract is known: NotebookLM's summary stands in for it, and without that the text.
    notebook.fail = "signed out"
    assert "whole text" in mcp_server.read_cited_paper("two")["pdf_text_excerpt"]
    notebook.fail = ""
    carded = mcp_server.read_cited_paper("two")
    assert carded["card"]["summary"] == "It is about COCO." and "pdf_text_excerpt" not in carded
    # Not in NotebookLM: `ref_query` quotes the PDF, so its text is not sent either.
    assert "pdf_text_excerpt" not in mcp_server.read_cited_paper("three")


def test_a_lost_connection_is_tried_once_more(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    said = ["Unexpected error: All connection attempts failed", "", "nope"]

    def _once(_self: Any, _args: list[str], _timeout: int) -> str:
        if error := said.pop(0):
            raise NotebookLMError(error)
        return "{}"

    monkeypatch.setattr(NotebookLMBridge, "_run_once", _once)
    monkeypatch.setattr("leafgit.notebooklm_bridge._RETRY_PAUSE", 0)
    assert NotebookLMBridge(repo)._run_cli(["list"]) == "{}"
    with pytest.raises(NotebookLMError, match="nope"):
        NotebookLMBridge(repo)._run_cli(["list"])


def test_cli_ref_ask(repo: Path, notebook: Notebook, monkeypatch: pytest.MonkeyPatch) -> None:
    runner = CliRunner()
    said = runner.invoke(cli_app, ["ref", "ask", "one", "two", "-q", "Which datasets?"])
    assert said.exit_code == 0 and "A uses COCO [one, two]." in said.output
    said = runner.invoke(cli_app, ["ref", "ask", "one", "four"])
    assert "[one] It is about COCO." in said.output and "[four, abstract] We" in said.output
    said = runner.invoke(cli_app, ["ref", "ask", "one", "-q", "x1", "--verify", "--json"])
    assert list(json.loads(said.stdout)) == ["missing"]
    notebook.fail = "signed out"
    said = runner.invoke(cli_app, ["ref", "ask", "two", "-q", "New?"])
    assert "did not answer: signed out" in said.output and "two: In NotebookLM" in said.output
    notebook.fail = ""
    said = runner.invoke(cli_app, ["ref", "ask", "one", "-q", "Which datasets?", "--each"])
    assert "[one] A uses COCO." in said.output.replace(" [1, 2]", "")
    assert runner.invoke(cli_app, ["ref", "ask", "one", "--each", "--verify"]).exit_code == 2
    notebook.found = [{"source_id": "s2", "text": "Traffic is slow."}]
    said = runner.invoke(cli_app, ["ref", "search", "traffic"])
    assert "[two, NotebookLM] Traffic is slow." in said.output
    monkeypatch.setattr(
        RefQuery,
        "ask",
        lambda *_a: RefAnswer(evidence=[ref_query.Passage(citekey="one", page=3, text="T")]),
    )
    assert "[one, p. 3] T" in runner.invoke(cli_app, ["ref", "ask", "one", "-q", "x"]).output
    assert runner.invoke(cli_app, ["ref", "ask", "one", "--bib", "no.bib"]).exit_code == 1


def test_a_list_says_what_each_paper_is_about(repo: Path, notebook: Notebook) -> None:
    found = {row["citekey"]: row.get("about") for row in mcp_server.ref_list()["refs"]}
    assert found["one"] == "It is about COCO." and found["four"] == "We measure four things."
    assert found["three"] is None  # nobody knows yet
    asked = len(notebook.asked("guide"))
    assert asked == 2 and mcp_server.ref_list()["refs"] and len(notebook.asked("guide")) == asked

    query = RefQuery(repo, repo / "refs.bib")
    long = dict.fromkeys(query.entries, query.entries["four"])
    long |= {f"k{i}": query.entries["four"] for i in range(60)}
    query.entries = long
    assert query.about(list(long)) == {} == query.about([])  # it would be too much to read


def test_a_list_without_notebooklm(notebook: Notebook) -> None:
    notebook.fail = "signed out"
    found = {row["citekey"]: row.get("about") for row in mcp_server.ref_list()["refs"]}
    assert found["one"] is None and found["four"] == "We measure four things."
