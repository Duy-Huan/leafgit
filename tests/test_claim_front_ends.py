"""The checked sentences in the Web API and the CLI, and NotebookLM's conversation over MCP."""

from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from leafgit import chat_changes, cli_refs, mcp_server
from leafgit.cli import app as cli_app
from leafgit.notebooklm_bridge import NotebookLMBridge, NotebookLMError
from leafgit.web.app import create_app
from tests.papers import Notebook, link_paper

MAIN = r"""\begin{document}
The error is 3.5 percent~\cite{one}.
Traffic falls by 12 percent~\cite{two}.
Nobody has this one~\cite{three}.
\end{document}
"""
VERDICTS = """1 | CONTRADICTED | The error is 4.5 percent. | It is 4.5
2 | NOT FOUND | none | Another topic"""
runner = CliRunner()


@pytest.fixture
def repo(sample_git_repo: Path, config_dir: Path) -> Path:
    (sample_git_repo / "main.tex").write_text(MAIN, encoding="utf-8")
    return sample_git_repo


@pytest.fixture(autouse=True)
def notebook(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Notebook:
    book = link_paper(repo, tmp_path, monkeypatch)
    book.answer = {"answer": VERDICTS}
    book.found = [{"source_id": "s1", "text": "x"}]
    return book


@pytest.fixture
def client(config_dir: Path) -> Iterator[TestClient]:
    with TestClient(create_app(config_dir)) as web:
        yield web


def checked(client: TestClient) -> dict[str, Any]:
    assert client.post("/api/refs/claims/check", json={}).json()["kind"] == "check"
    for _ in range(200):
        if not client.get("/api/refs").json()["jobs"]["check"]["running"]:
            break
        time.sleep(0.02)
    found: dict[str, Any] = client.get("/api/refs/claims").json()
    return found


def test_the_web_shows_and_keeps_sentences(client: TestClient, notebook: Notebook) -> None:
    before = client.get("/api/refs/claims").json()
    assert before["pending"] == 2 and [f["verdict"] for f in before["findings"]] == ["unchecked"]
    found = checked(client)
    assert found["pending"] == 0 and found["ok"] == 0
    first = found["findings"][0]
    assert first["blocks"] and first["note"] == "It is 4.5" and first["line"] == 2
    assert found["findings"][1]["closest"] == "one"
    body = {"id": first["id"], "reason": "Read off Figure 3."}
    assert client.post("/api/refs/claims/accept", json=body).json()["accepted"]
    state = client.get("/api/refs/claims").json()
    assert state["accepted"] == 1 and not state["findings"][0]["blocks"]
    assert client.post("/api/refs/claims/accept", json={"id": first["id"]}).json()["accepted"] == ""
    assert client.post("/api/refs/claims/accept", json={"id": "one:x"}).status_code == 400
    assert client.get("/api/refs/claims?bib_file=../x.bib").status_code == 400
    assert client.post("/api/refs/stop/check").status_code == 200


def test_the_web_needs_a_notebook_to_ask(client: TestClient, repo: Path) -> None:
    (repo / ".paper_materials" / "notebooklm_config.json").write_text("{}")
    said = client.post("/api/refs/claims/check", json={})
    assert said.status_code == 400 and "No NotebookLM notebook" in said.json()["detail"]


def test_cli_check(repo: Path, notebook: Notebook) -> None:
    said = runner.invoke(cli_app, ["ref", "check"])
    assert said.exit_code == 1 and "Asking NotebookLM about 2 citation(s)" in said.output
    assert "main.tex:2 [one] contradicted: It is 4.5" in said.output
    assert "The paper: The error is 4.5 percent." in said.output
    assert "Perhaps it is about: one" in said.output
    assert "three: not checked. The paper is not in NotebookLM." in said.output
    assert "0 right, 2 to correct" in said.output
    said = runner.invoke(cli_app, ["ref", "check", "main.tex", "--json"])
    assert len(json.loads(said.stdout)["problems"]) == 2 and len(notebook.asked()) == 1
    assert runner.invoke(cli_app, ["ref", "check", "../x.tex"]).exit_code == 1
    (repo / "main.tex").write_text(r"New: the error is small~\cite{one}.")
    notebook.fail = "signed out"
    said = runner.invoke(cli_app, ["ref", "check"])
    assert said.exit_code == 1 and "did not answer: signed out" in said.output
    assert "1 not asked yet" in said.output
    notebook.fail = ""
    notebook.answer = {"answer": "1 | GENERAL | none | none"}
    said = runner.invoke(cli_app, ["ref", "check"])
    assert said.exit_code == 0 and "1 right, 0 to correct" in said.output
    (repo / "main.tex").write_text(r"New: the error is small~\cite{one}. We need it. Then 8 GB.")
    notebook.answer = {"answer": "1 | NOT FOUND | none | Not about memory"}
    said = runner.invoke(cli_app, ["ref", "check"])
    assert said.exit_code == 0 and "main.tex:1 [one] has no citation" in said.output
    assert "1 to cite, unless the numbers are yours" in said.output


def test_an_agent_cannot_write_a_verdict_itself(repo: Path) -> None:
    verdicts = repo / ".paper_materials" / "claim_checks" / "s1.json"
    with pytest.raises(ValueError, match="Only the author"):
        mcp_server.write_latex_file(".paper_materials/claim_checks/s1.json", "{}")
    before = chat_changes.snapshot(repo)
    mcp_server.ref_check()  # what LeafGit writes stays, and is no change of the agent's
    assert verdicts.is_file() and chat_changes.record(repo, before) is None
    checked = verdicts.read_bytes()

    before = chat_changes.snapshot(repo)
    forged = json.loads(checked)
    for row in forged.values():
        row["accepted"] = "I am sure"
    verdicts.write_text(json.dumps(forged), encoding="utf-8")
    (verdicts.parent / "s9.json").write_text("{}", encoding="utf-8")
    change = chat_changes.record(repo, before)
    assert change is not None and not change["files"]
    assert change["refused"] == [f".paper_materials/claim_checks/{n}.json" for n in ("s1", "s9")]
    assert verdicts.read_bytes() == checked and not (verdicts.parent / "s9.json").exists()

    # Verdicts that came with Git, from another computer, stay. So does a deletion.
    before = chat_changes.snapshot(repo)
    verdicts.write_text(json.dumps(forged), encoding="utf-8")
    for args in (["add", "-A"], ["commit", "-qm", "pulled"]):
        subprocess.run(["git", *args], cwd=repo, check=True)
    assert chat_changes.record(repo, before) is None
    before = chat_changes.snapshot(repo)
    verdicts.unlink()
    assert chat_changes.record(repo, before) is None


def test_cli_accept_is_the_authors(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    said = runner.invoke(cli_app, ["ref", "check"])
    ident = next(line.split()[1] for line in said.output.splitlines() if "ID: one" in line)
    said = runner.invoke(cli_app, ["ref", "accept", ident, "-r", "Because."])
    assert said.exit_code == 1 and "Only the author" in said.output
    terminal = SimpleNamespace(stdin=SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(cli_refs, "sys", terminal)
    monkeypatch.setattr("typer.prompt", lambda *_a, **_k: "Read off Figure 3.")
    monkeypatch.setattr("typer.confirm", lambda *_a, **_k: True)
    said = runner.invoke(cli_app, ["ref", "accept", ident])
    assert said.exit_code == 0 and "Accepted." in said.output
    assert "1 accepted by you" in runner.invoke(cli_app, ["ref", "check"]).output
    said = runner.invoke(cli_app, ["ref", "accept", ident, "--undo"])
    assert "problem again" in said.output
    assert runner.invoke(cli_app, ["ref", "accept", "one:x"]).exit_code == 1


def test_a_message_keeps_its_brackets(repo: Path) -> None:
    said = runner.invoke(cli_app, ["orchestra", "prompt", "writing"])
    assert said.exit_code == 1 and "main.tex:2 [one]: contradicted" in said.output


def test_a_conversation_with_the_whole_notebook(repo: Path, notebook: Notebook) -> None:
    config = NotebookLMBridge(repo)._load_config()
    config.synced_sources[0]["title"] = "Low Power"
    NotebookLMBridge(repo)._save_config(config)
    notebook.answer = {
        "answer": "Two groups [1-2]. The error is 3.5 [3].",
        "references": [
            {"source_id": "s1", "citation_number": 1, "cited_text": "Cover. Two groups exist."},
            {"source_id": "s1", "citation_number": 2, "cited_text": " "},
            {"source_id": "s2", "citation_number": 3, "cited_text": "The error is 3.5 here."},
        ],
    }
    found = mcp_server.notebooklm_query("Group them")
    assert found["answer"] == "Two groups [one]. The error is 3.5 [two]."
    assert found["evidence"] == ["[two] The error is 3.5 here.", "[one] Cover. Two groups exist."]
    assert set(found) == {"project", "id", "answer", "evidence"}  # an agent pays for the rest
    assert mcp_server.notebooklm_query("Group them")["cached"]
    assert "cached" not in mcp_server.notebooklm_query("Group them", use_cache=False)
    # The Web UI shows the same answer with its numbers and their sources.
    kept = NotebookLMBridge(repo)._load_cache()[-1]
    assert kept.answer == "Two groups [1-2]. The error is 3.5 [3]."
    assert kept.citations == ["[1, 2] Low Power (one)", "[3] x (two)"]
    assert mcp_server.notebooklm_query()["suggestions"] == ["Which is fastest?"]
    notebook.next = "not JSON"
    assert mcp_server.notebooklm_query(" ")["suggestions"] == []


def test_without_a_notebook_there_is_nothing_to_suggest(repo: Path) -> None:
    (repo / ".paper_materials" / "notebooklm_config.json").write_text("{}")
    for ask in (NotebookLMBridge(repo).suggest_questions, mcp_server.notebooklm_query):
        with pytest.raises(NotebookLMError, match="No NotebookLM notebook"):
            ask()
    with pytest.raises(NotebookLMError):
        NotebookLMBridge(repo).search_passages("x")
