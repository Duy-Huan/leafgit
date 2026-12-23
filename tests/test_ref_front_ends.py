"""References with PDFs through the Web API, the CLI and MCP."""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from leafgit import file_locks, mcp_server, ref_sync, refs
from leafgit.cli import app as cli_app
from leafgit.notebooklm_bridge import NotebookLMBridge, NotebookLMError
from leafgit.ref_pdf import PdfFacts, RefError
from leafgit.ref_sync import Step
from leafgit.refs import RefStore
from leafgit.registry import ProjectRegistry
from leafgit.web import ref_routes
from leafgit.web.app import create_app
from tests.qa.tiny_pdf import fake_poppler, paper

ONE = "Low Power Acceleration of Efficient Transformers"
NEW = "A Paper That Is Not in the Bibliography Yet"
BIB = f"@article{{one,\n  title={{{ONE}}},\n  doi={{10.1109/ONE.1}},\n  year={{2024}}\n}}\n"
NEW_BIB = f"@article{{lee2025,\n  title={{{NEW}}},\n  year={{2025}}\n}}"
runner = CliRunner()


@pytest.fixture(autouse=True)
def repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config_dir: Path, sample_git_repo: Path
) -> Path:
    monkeypatch.setenv("PATH", str(fake_poppler(tmp_path / "poppler")), prepend=":")
    monkeypatch.setattr(
        refs, "identify", lambda _p: PdfFacts(title=NEW, bibtex=NEW_BIB, source="crossref")
    )
    monkeypatch.setattr(ref_sync, "_PAUSE", 0)
    monkeypatch.setattr(ref_sync, "JOBS", ref_sync.Jobs())
    (sample_git_repo / "refs.bib").write_text(BIB, encoding="utf-8")
    ProjectRegistry().add_project(
        name="paper", local_path=sample_git_repo, overleaf_id="local_only"
    )
    ProjectRegistry().set_active("paper")
    return sample_git_repo


@pytest.fixture
def client(config_dir: Path) -> Iterator[TestClient]:
    with TestClient(create_app(config_dir)) as web:
        yield web


@pytest.fixture
def uploads(repo: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """A linked notebook that takes every PDF."""
    NotebookLMBridge(repo).bind_notebook("nb-1", title="Reading")
    done: list[str] = []

    def _sync(_repo: Path, _bib: Path, **options: Any) -> Iterator[Step]:
        done.append(f"upload={options.get('upload', True)} retry={options.get('retry', True)}")
        yield Step(citekey="one", status="uploaded")

    monkeypatch.setattr(ref_sync, "sync", _sync)
    return done


def eventually(check: Callable[[], bool]) -> None:
    for _ in range(200):
        if check():
            return
        time.sleep(0.02)
    raise AssertionError("it never happened")


def upload(client: TestClient, pdf: Path) -> Any:
    with pdf.open("rb") as fp:
        return client.post("/api/refs/draft", files={"file": (pdf.name, fp, "application/pdf")})


# -- Web -----------------------------------------------------------------------------------------


def test_web_draft_commit_read_and_delete(
    client: TestClient, uploads: list[str], tmp_path: Path, repo: Path
) -> None:
    draft = upload(client, paper(tmp_path / "ieee.pdf", ONE, doi="10.1109/ONE.1")).json()
    assert (draft["kind"], draft["original_filename"]) == ("attach", "ieee.pdf")
    done = client.post("/api/refs/commit", json={"temp_id": draft["temp_id"], "citekey": "one"})
    assert done.status_code == 201 and done.json()["syncing"]
    eventually(lambda: uploads == ["upload=True retry=False"])
    data = client.get("/api/refs").json()
    assert data["refs"][0]["status"] == "pending-sync" and data["waiting_files"] == []
    eventually(lambda: not client.get("/api/refs").json()["jobs"]["sync"]["running"])
    pdf = client.get("/api/refs/pdf", params={"citekey": "one"})
    assert pdf.content.startswith(b"%PDF-") and pdf.headers["x-content-type-options"] == "nosniff"
    assert client.delete("/api/refs/pdf", params={"citekey": "one"}).json() == {"deleted": "one"}
    assert client.get("/api/refs/pdf", params={"citekey": "one"}).status_code == 404


def test_web_new_entry_and_parse(client: TestClient, tmp_path: Path, repo: Path) -> None:
    draft = upload(client, paper(tmp_path / "a.pdf", NEW)).json()
    body = {"temp_id": draft["temp_id"], "citekey": "lee", "bibtex": draft["raw_bibtex"]}
    done = client.post("/api/refs/commit", json=body).json()
    assert done["citekey"] == "lee" and not done["syncing"]  # no notebook is linked
    assert "@article{lee," in (repo / "refs.bib").read_text()
    parsed = client.post("/api/refs/parse", json={"bibtex": NEW_BIB.replace("lee2025", "lee")})
    assert parsed.json()["key_taken"] and "journal" in parsed.json()["missing_fields"]
    assert parsed.json()["suggested_citekey"] == ""  # no author yet
    named = "@misc{x, title={Some Work}, author={Lee, Min}, year={2025}}"
    parsed = client.post("/api/refs/parse", json={"bibtex": named})
    assert parsed.json()["suggested_citekey"] == "lee2025some"
    assert client.post("/api/refs/parse", json={"bibtex": "nonsense"}).status_code == 400
    assert client.post("/api/refs/commit", json=body).status_code == 400  # already filed


def test_web_refuses_bad_files_and_paths(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, repo: Path
) -> None:
    page = tmp_path / "page.pdf"
    page.write_text("<html>")
    assert "not a PDF" in upload(client, page).json()["detail"]
    assert not list(RefStore(repo).tmp.iterdir())
    monkeypatch.setattr(ref_routes, "MAX_PDF_BYTES", 3)
    assert "larger than" in upload(client, page).json()["detail"]
    for bib_file in ("../x.bib", "main.tex"):
        assert client.get("/api/refs", params={"bib_file": bib_file}).status_code == 400


def test_web_inbox_and_discard(client: TestClient, repo: Path) -> None:
    store = RefStore(repo)
    paper(store.inbox / "x.pdf", NEW)
    assert client.get("/api/refs").json()["waiting_files"] == ["x.pdf"]
    assert client.post("/api/refs/draft-waiting", json={"name": "../x"}).status_code == 404
    draft = client.post("/api/refs/draft-waiting", json={"name": "x.pdf"}).json()
    assert draft["kind"] == "new"
    client.delete(f"/api/refs/draft/{draft['temp_id']}")
    assert (store.inbox / "x.pdf").is_file() and not list(store.tmp.iterdir())


def test_web_pull_sync_and_stop(
    client: TestClient, uploads: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ref_sync, "open_copies", lambda _e: iter([]))
    job = client.post("/api/refs/pull", json={}).json()
    assert (job["kind"], job["total"]) == ("pull", 1)
    eventually(lambda: not client.get("/api/refs").json()["jobs"]["pull"]["running"])
    (step,) = client.get("/api/refs").json()["jobs"]["pull"]["steps"]
    assert (step["status"], step["link"]) == ("manual", "https://doi.org/10.1109/ONE.1")
    assert client.post("/api/refs/pull", json={"citekeys": []}).json()["total"] == 0
    assert client.post("/api/refs/stop/pull").json() == {"stopping": "pull"}
    assert client.post("/api/refs/sync", json={"upload": False}).status_code == 200
    eventually(lambda: uploads == ["upload=False retry=False"])


def test_web_link_a_source_by_hand(client: TestClient, repo: Path) -> None:
    assert client.post("/api/refs/sync", json={}).status_code == 400
    bridge = NotebookLMBridge(repo)
    bridge.bind_notebook("nb-1")
    bridge.change_sources(
        lambda found: found.extend([{"source": "n", "remote_id": i} for i in ("s0", "s1")]) is None
    )
    link = {"source_id": "s1", "citekey": "one"}
    assert client.post("/api/refs/link", json=link).status_code == 200
    assert client.get("/api/refs").json()["refs"][0]["status"] == "remote-only"
    assert client.post("/api/refs/link", json={**link, "source_id": "x"}).status_code == 400
    assert client.post("/api/refs/link", json={**link, "citekey": "x"}).status_code == 404


# -- CLI -----------------------------------------------------------------------------------------


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """The author at a terminal; CliRunner's own input has no TTY."""

    class _Stdin:
        def __getattr__(self, name: str) -> Any:
            return getattr(sys.__stdin__, name)

        def isatty(self) -> bool:
            return True

    monkeypatch.setattr("leafgit.cli_refs.sys", type("S", (), {"stdin": _Stdin()}))


def ref(*args: str, code: int = 0, answer: str = "") -> str:
    result = runner.invoke(cli_app, ["ref", *args], input=answer)
    assert result.exit_code == code, result.output
    return result.output


def test_cli_add_by_the_author(
    terminal: None, uploads: list[str], tmp_path: Path, repo: Path
) -> None:
    one = paper(tmp_path / "one.pdf", ONE, doi="10.1109/ONE.1")
    out = ref("add", str(one))
    assert "the PDF of 'one'" in out and "Filed as .ref/pdfs/one.pdf" in out and "uploaded" in out
    assert "already the PDF" in ref("add", str(one), code=1)
    new = paper(tmp_path / "new.pdf", NEW)
    assert "Filed" not in ref("add", str(new), answer="n\n", code=1)
    assert "Filed as" in ref("add", str(new), "--no-sync", answer="y\n")
    assert RefStore(repo).items()["lee2025"].added_by == "author"
    page = tmp_path / "page.pdf"
    page.write_text("<html>")
    assert "not a PDF" in ref("add", str(page), code=1)
    assert "no such file" in ref("add", str(one), "--bib", "none.bib", code=1)


def test_cli_add_by_an_agent(tmp_path: Path, repo: Path) -> None:
    new = paper(tmp_path / "new.pdf", NEW)
    assert "pass --yes" in ref("add", str(new), code=1)
    file_locks.lock(ProjectRegistry(), "paper", "refs.bib")
    assert "locked by the author" in ref("add", str(new), "--yes", code=1)
    file_locks.unlock(ProjectRegistry(), "paper", "refs.bib")
    ref("add", str(new), "--yes")
    assert RefStore(repo).items()["lee2025"].added_by == "agent"


def test_cli_scan_list_and_remove(
    repo: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    assert "No new PDF in" in ref("scan")
    paper(RefStore(repo).inbox / "x.pdf", ONE, doi="10.1109/ONE.1")
    assert "Filed as" in ref("scan")
    paper(RefStore(repo).inbox / "y.pdf", NEW)
    ref("scan", code=1)
    out = ref("list")
    assert "one" in out and "pending-sync" in out
    assert "No references." in ref("list", "--status", "synced")
    data = json.loads(ref("list", "--json", "--status", "pending-sync"))
    assert [row["citekey"] for row in data["refs"]] == ["one"]
    assert "Only the author" in ref("remove", "one", code=1)
    request.getfixturevalue("terminal")
    assert "here already" in ref("pull", "one")
    assert "--status is one of" in ref("list", "--status", "ghost", code=1)
    assert "Deleted" in ref("remove", "one", answer="y\n")
    assert "no PDF here" in ref("remove", "one", answer="y\n", code=1)


def test_cli_pull_and_sync(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ref_sync, "open_copies", lambda _e: iter([]))
    assert "https://doi.org/10.1109/ONE.1" in ref("pull")
    assert "not in refs.bib: other" in ref("pull", "other", code=1)
    assert "No NotebookLM notebook" in ref("sync", code=1)
    NotebookLMBridge(repo).bind_notebook("nb-1")
    monkeypatch.setattr(NotebookLMBridge, "refresh_sources", lambda _s: [])
    assert "1 no-pdf" in ref("sync", "--ids-only")

    def _down(_self: NotebookLMBridge) -> None:
        raise NotebookLMError("offline")

    monkeypatch.setattr(NotebookLMBridge, "refresh_sources", _down)
    assert "offline" in ref("sync", code=1)


# -- MCP -----------------------------------------------------------------------------------------


def test_mcp_tools(repo: Path, uploads: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("ref_list", "ref_draft_pdf", "ref_commit_pdf"):
        assert name in mcp_server.MCP_TOOL_FUNCTIONS
    listed = mcp_server.ref_list()
    assert listed["refs"] == [{"citekey": "one", "title": ONE, "year": "2024", "status": "no-pdf"}]
    assert mcp_server.ref_list(status="synced")["refs"] == []
    paper(repo / "others" / "one.pdf", ONE, doi="10.1109/ONE.1")
    draft = mcp_server.ref_draft_pdf("others/one.pdf")
    done = mcp_server.ref_commit_pdf(draft["temp_id"], "one")
    assert done["notebooklm"] == "uploading" and done["verified"]
    assert RefStore(repo).items()["one"].added_by == "agent"
    with pytest.raises(ValueError, match="outside project root"):
        mcp_server.ref_draft_pdf("/etc/secret.pdf")

    def _online(_repo: Path, _bib: Path, source: str) -> Any:
        raise RefError(f"no copy of {source}")

    monkeypatch.setattr(ref_sync, "draft_online", _online)
    with pytest.raises(RefError, match=r"no copy of https://arxiv\.org/pdf/1\.pdf"):
        mcp_server.ref_draft_pdf("https://arxiv.org/pdf/1.pdf")


def test_mcp_respects_a_locked_bib(repo: Path) -> None:
    file_locks.lock(ProjectRegistry(), "paper", "refs.bib")
    paper(repo / "others" / "new.pdf", NEW)
    paper(repo / "others" / "one.pdf", ONE, doi="10.1109/ONE.1")
    draft = mcp_server.ref_draft_pdf("others/new.pdf")
    with pytest.raises(ValueError, match="locked by the author"):
        mcp_server.ref_commit_pdf(draft["temp_id"], "lee2025", draft["raw_bibtex"])
    known = mcp_server.ref_draft_pdf("others/one.pdf")  # its entry exists: the .bib stays as it is
    done = mcp_server.ref_commit_pdf(known["temp_id"], "one", sync_notebooklm=False)
    assert done["notebooklm"] == "not uploaded"


def test_no_mcp_tool_deletes_a_pdf_links_a_source_or_accepts_a_sentence() -> None:
    names = {name for name in mcp_server.MCP_TOOL_FUNCTIONS if name.startswith("ref_")}
    asks = {"ref_list", "ref_query", "ref_search", "ref_check"}
    assert names == asks | {"ref_draft_pdf", "ref_commit_pdf"}
    assert not [name for name in mcp_server.MCP_TOOL_FUNCTIONS if "accept" in name]
