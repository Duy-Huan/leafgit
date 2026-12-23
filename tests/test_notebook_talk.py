"""Going on from an answer of NotebookLM, for an agent and in a terminal."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from leafgit import mcp_server
from leafgit.cli import app as cli_app
from leafgit.notebooklm_bridge import NotebookLMBridge
from tests.papers import Notebook, link_paper

runner = CliRunner()


@pytest.fixture
def repo(sample_git_repo: Path, config_dir: Path) -> Path:
    return sample_git_repo


@pytest.fixture(autouse=True)
def notebook(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Notebook:
    book = link_paper(repo, tmp_path, monkeypatch)

    def answer(args: list[str]) -> dict[str, Any]:
        """It says which question it heard last."""
        heard = args[-1].split("\n\nAnswer in at most")[0].rsplit("Now: ", 1)[-1]
        cited = {"source_id": "s1", "citation_number": 1, "cited_text": "Heard."}
        return {
            "answer": f"**On** {heard} [1]\n\n📊 Would you like a table?",
            "references": [cited],
        }

    book.answer = answer
    return book


def test_a_question_goes_on_from_an_answer(notebook: Notebook) -> None:
    first = mcp_server.notebooklm_query("Where do they disagree?", cite_keys=["two", "one"])
    assert first["answer"] == "On Where do they disagree? [one]"  # no offer, no bold
    # Another agent, and the author, ask something else meanwhile.
    other = mcp_server.notebooklm_query("What is a graph?")
    then = mcp_server.notebooklm_query("Which holds with little data?", after=first["id"])
    last = notebook.asked()[-1]
    assert [last[i + 1] for i, arg in enumerate(last) if arg == "-s"] == ["s1", "s2"]  # the same
    assert (
        "I asked: Where do they disagree?\nYou said: On Where do they disagree? [one]" in last[-1]
    )
    assert "Now: Which holds with little data?" in last[-1] and "graph" not in last[-1]
    assert len({first["id"], other["id"], then["id"]}) == 3

    # Only the last turns are sent along.
    for number in range(3):
        then = mcp_server.notebooklm_query(f"And {number}?", after=then["id"])
    assert "disagree" not in notebook.asked()[-1][-1] and "And 0?" in notebook.asked()[-1][-1]


def test_the_same_question_elsewhere_is_another_question(notebook: Notebook) -> None:
    first = mcp_server.notebooklm_query("Why?")
    for asked in ({"after": first["id"]}, {"cite_keys": ["one"]}, {"cite_keys": ["one", "two"]}):
        assert "cached" not in mcp_server.notebooklm_query("Why?", **asked)
        assert mcp_server.notebooklm_query("Why?", **asked)["cached"]
    assert len(notebook.asked()) == 4


def test_what_cannot_be_asked(notebook: Notebook) -> None:
    with pytest.raises(ValueError, match="no answer 'gone' to go on from"):
        mcp_server.notebooklm_query("And?", after="gone")
    with pytest.raises(ValueError, match="does not have three. Leave them out"):
        mcp_server.notebooklm_query("And?", cite_keys=["one", "three"])
    with pytest.raises(ValueError, match="Not in refs.bib: nine"):
        mcp_server.notebooklm_query("And?", cite_keys=["nine"])
    assert not notebook.asked()
    notebook.fail = "signed out"
    said = mcp_server.notebooklm_query("Low power?")
    assert said["degraded"] == "signed out" and said["backend"] == "local-files"


def test_an_answer_from_before_can_be_gone_on_from(repo: Path) -> None:
    mcp_server.notebooklm_query("Why?")
    bridge = NotebookLMBridge(repo)
    rows = json.loads(bridge.cache_path.read_text(encoding="utf-8"))
    for name in ("id", "after", "sources", "names"):  # as 1.34 kept it
        del rows[0][name]
    bridge.cache_path.write_text(json.dumps(rows), encoding="utf-8")
    old = mcp_server.notebooklm_query("Why?")
    assert old["cached"] and old["citations"] == ["[1] one (one)"]
    assert mcp_server.notebooklm_query("And?", after=old["id"])["answer"] == "On And? [one]"


def test_going_on_in_a_terminal(notebook: Notebook) -> None:
    said = runner.invoke(cli_app, ["nlm", "ask", "Why?", "-k", "one"]).output
    assert "On Why? [one]" in said
    ident = said.rsplit("--after ", 1)[1].strip()
    assert (
        "On And? [one]" in runner.invoke(cli_app, ["nlm", "ask", "And?", "--after", ident]).output
    )
    said = runner.invoke(cli_app, ["nlm", "ask", "And?", "--after", "gone"])
    assert said.exit_code == 1 and "no answer 'gone'" in said.output


def test_a_question_that_is_too_long(notebook: Notebook) -> None:
    long = "Is this paragraph fair to them? " + "It says a lot about every paper. " * 200
    with pytest.raises(ValueError, match="does not take a question this long. Keep it under 4,000"):
        mcp_server.notebooklm_query(long)
    # Of a long conversation goes along what fits, the newest part first.
    then = mcp_server.notebooklm_query("Start. " + "a" * 3500)
    for question in ("Middle. " + "b" * 1500, "End. " + "c" * 1500, "d" * 4000):
        then = mcp_server.notebooklm_query(question, after=then["id"])
        assert then["answer"] and "degraded" not in then
    before = notebook.asked()[-2][-1]
    assert "I asked: Middle." in before and "Start." not in before
    notebook.fail = "Error: Chat request was rejected by the server (status 3)."
    assert "rejected" in mcp_server.notebooklm_query("Short?")["degraded"]  # not for its length
