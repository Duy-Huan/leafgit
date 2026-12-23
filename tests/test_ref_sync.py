"""One paper, three names: its .bib entry, its PDF and its NotebookLM source."""

from __future__ import annotations

import json
import subprocess
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from leafgit import ref_sync, refs
from leafgit.bib_manager import BibEntry, BibManager, PaperReader, record_renames
from leafgit.notebooklm_bridge import NOTEBOOKLM_SIGN_IN, NotebookLMBridge, NotebookLMError
from leafgit.ref_pdf import PdfFacts, RefError
from leafgit.ref_sync import Job, Jobs, Step
from leafgit.refs import RefStore
from tests.qa.tiny_pdf import fake_poppler, paper

ONE = "Low Power Acceleration of Efficient Transformers"
TWO = "Graph Networks for Traffic Forecasting at Scale"
THREE = "Paywalled Results on Something Important"
BIB = f"""@article{{one,
  title={{{ONE}}},
  doi={{10.1109/ONE.1}},
  year={{2024}}
}}
@article{{two,
  title={{{TWO}}},
  eprint={{2301.00001}},
  year={{2023}}
}}
@article{{three,
  title={{{THREE}}},
  url={{https://publisher.example/three}},
  year={{2022}}
}}
"""


class Notebook:
    """A NotebookLM notebook, spoken to as the CLI does."""

    def __init__(self) -> None:
        self.sources: list[dict[str, Any]] = []
        self.calls: list[list[str]] = []
        self.fail: dict[str, str] = {}

    def run(self, args: list[str], timeout: int = 60) -> str:
        self.calls.append(args)
        verb = args[1]
        if verb in self.fail:
            raise NotebookLMError(self.fail[verb])
        if verb == "list":
            return json.dumps({"sources": self.sources})
        if verb == "add":
            title = args[args.index("--title") + 1] if "--title" in args else args[2]
            new = {"id": f"s{len(self.calls)}", "title": title}
            # Like the real one: it confirms the title, and lists the name of the file.
            self.sources.append({**new, "title": Path(args[2]).name})
            return json.dumps({"source": new})
        assert verb == "rename"
        next(s for s in self.sources if s["id"] == args[2])["title"] = args[3]
        return "{}"

    def verbs(self) -> list[str]:
        return [args[1] for args in self.calls if args[1] != "list"]


@pytest.fixture(autouse=True)
def poppler(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config_dir: Path) -> None:
    monkeypatch.setenv("PATH", str(fake_poppler(tmp_path / "poppler")), prepend=":")
    monkeypatch.setattr(refs, "identify", lambda _p: PdfFacts(bibtex="@misc{ref,\n  title={}\n}"))
    monkeypatch.setattr(ref_sync, "_PAUSE", 0)


@pytest.fixture
def notebook(monkeypatch: pytest.MonkeyPatch) -> Notebook:
    book = Notebook()
    monkeypatch.setattr(NotebookLMBridge, "_run_cli", book.run)
    return book


@pytest.fixture
def repo(sample_git_repo: Path) -> Path:
    (sample_git_repo / "refs.bib").write_text(BIB, encoding="utf-8")
    return sample_git_repo


@pytest.fixture
def linked(repo: Path, notebook: Notebook) -> Path:
    NotebookLMBridge(repo).bind_notebook("nb-1", title="Reading")
    return repo


def entries(repo: Path) -> dict[str, BibEntry]:
    return {e.cite_key: e for e in BibManager().list_entries(repo / "refs.bib")}


def file_pdf(repo: Path, tmp_path: Path, key: str, title: str) -> None:
    RefStore(repo).adopt(paper(tmp_path / f"{key}.pdf", title), entries(repo)[key])


def statuses(repo: Path) -> dict[str, str]:
    rows = ref_sync.overview(repo, repo / "refs.bib")["refs"]
    return {row["citekey"]: row["status"] for row in rows}


def sync(repo: Path, **options: Any) -> list[tuple[str, str]]:
    return [(s.citekey, s.status) for s in ref_sync.sync(repo, repo / "refs.bib", **options)]


def test_upload_links_entry_pdf_and_source(
    linked: Path, notebook: Notebook, tmp_path: Path
) -> None:
    file_pdf(linked, tmp_path, "one", ONE)
    assert statuses(linked) == {"one": "pending-sync", "two": "no-pdf", "three": "no-pdf"}
    assert sync(linked) == [("one", "uploaded")]
    assert notebook.sources[0]["title"] == f"[one] {ONE}"
    assert statuses(linked)["one"] == "synced"
    noted = RefStore(linked).items()["one"].notebooklm
    assert noted.synced and noted.notebook_id == "nb-1" and noted.source_id
    # NotebookLM named the source after the file. A second sync uploads nothing.
    assert sync(linked) == [] and notebook.verbs() == ["add", "rename"]


def test_another_computer_knows_the_sources_from_git(
    linked: Path, notebook: Notebook, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file_pdf(linked, tmp_path, "one", ONE)
    sync(linked)
    subprocess.run(["git", "add", "-A"], cwd=linked, check=True)
    subprocess.run(["git", "commit", "-qm", "refs"], cwd=linked, check=True)
    laptop = tmp_path / "laptop"
    subprocess.run(["git", "clone", "-q", str(linked), str(laptop)], check=True)
    monkeypatch.setenv("LEAFGIT_CONFIG_DIR", str(tmp_path / "laptop-config"))
    assert not (laptop / ".ref").exists()
    assert statuses(laptop) == {"one": "remote-only", "two": "no-pdf", "three": "no-pdf"}

    def _download(url: str, target: Path) -> None:
        paper(target, {"https://oa/one": ONE, "https://oa/two": "Some Other Paper Entirely"}[url])

    copies = {"one": [("https://oa/one", "openalex")], "two": [("https://oa/two", "arxiv")]}
    monkeypatch.setattr(ref_sync, "download", _download)
    monkeypatch.setattr(ref_sync, "open_copies", lambda e: iter(copies.get(e.cite_key, [])))
    steps = {s.citekey: s for s in ref_sync.pull(laptop, laptop / "refs.bib")}
    assert steps["one"].status == "fetched"
    assert steps["two"].status == "manual" and "another paper" in steps["two"].detail
    assert steps["three"].link == "https://publisher.example/three"
    assert statuses(laptop)["one"] == "synced"  # nothing to upload again
    assert not list(RefStore(laptop).tmp.iterdir())


def test_pull_can_be_limited_stopped_and_uses_the_old_cache(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config_dir: Path
) -> None:
    monkeypatch.setattr(ref_sync, "open_copies", lambda _e: iter([("https://x/y", "arxiv")]))

    def _refuse(_url: str, _target: Path) -> None:
        raise RefError("x answered HTTP 403.")

    monkeypatch.setattr(ref_sync, "download", _refuse)
    paper(config_dir / "paper_cache" / "one.pdf", ONE)
    bib = repo / "refs.bib"
    assert list(ref_sync.pull(repo, bib, stop=lambda: True)) == []
    (step,) = ref_sync.pull(repo, bib, keys=["one"])
    assert (step.status, step.detail) == ("fetched", "cache")
    (step,) = ref_sync.pull(repo, bib, keys=["one", "two"])
    assert (step.citekey, step.status, step.detail) == (
        "two",
        "manual",
        "No open copy could be used (arxiv: x answered HTTP 403.)",
    )


def test_sources_are_matched_by_every_name(linked: Path, notebook: Notebook) -> None:
    notebook.sources += [
        {"id": "a", "title": "Some web page", "url": "https://doi.org/10.1109/ONE.1"},
        {"id": "b", "title": "arXiv", "url": "https://arxiv.org/abs/2301.00001v2"},
        {"id": "c", "title": f"{THREE}.pdf"},
        {"id": "d", "title": "My own notes"},
    ]
    assert sync(linked, upload=False) == []
    keys = {
        s["remote_id"]: s.get("cite_key", "")
        for s in NotebookLMBridge(linked).status()["synced_sources"]
    }
    assert keys == {"a": "one", "b": "two", "c": "three", "d": ""}
    data = ref_sync.overview(linked, linked / "refs.bib")
    assert set(statuses(linked).values()) == {"remote-only"}
    assert data["unlinked_sources"] == [{"source_id": "d", "title": "My own notes"}]
    rows = {row["citekey"]: row for row in data["refs"]}
    assert rows["one"]["web_source_id"] == "a" and rows["three"]["web_source_id"] == ""
    assert rows["one"]["link"] == "https://doi.org/10.1109/ONE.1" and rows["two"]["link"] == ""


def test_matching_names_that_are_close_but_unclear() -> None:
    twins = [BibEntry(cite_key=k, title="A Survey of Something", url="") for k in ("a", "b")]
    assert ref_sync._key_of({"title": "A Survey of Something"}, twins, {}) == ""
    assert ref_sync._key_of({"title": "[old] X"}, twins, {"old": "b"}) == "b"
    assert ref_sync._key_of({"title": "b.pdf"}, twins, {}) == "b"
    page = BibEntry(cite_key="p", title="Page", url="https://x.org/p")
    assert ref_sync._key_of({"title": "x", "url": "https://x.org/p"}, [page], {}) == "p"


def test_only_titles_leafgit_gave_are_renamed(
    linked: Path, notebook: Notebook, tmp_path: Path
) -> None:
    """Seen on a real notebook: arXiv pages are titled "[1706.03762] Title", like an old key."""
    page = {"id": "w1", "title": f"[2401.12345] {ONE}", "url": "https://doi.org/10.1109/ONE.1"}
    mine = {"id": "m1", "title": "[draft] Something of my own"}
    notebook.sources += [page, mine]
    notebook.fail["rename"] = "busy"
    file_pdf(linked, tmp_path, "one", ONE)
    assert sync(linked) == [("one", "uploaded")]
    assert notebook.sources[2]["title"] == "one.pdf"
    del notebook.fail["rename"]
    assert sync(linked) == [("one", "renamed")] and sync(linked) == []
    titles = [s["title"] for s in notebook.sources]
    assert titles == [page["title"], mine["title"], f"[one] {ONE}"]
    notebook.sources[2]["title"] = "My favourite"  # the author's own name for it stays
    assert sync(linked) == []


def test_two_bib_files_do_not_take_the_paper_from_each_other(
    linked: Path, notebook: Notebook, tmp_path: Path
) -> None:
    file_pdf(linked, tmp_path, "one", ONE)
    sync(linked)
    talk = linked / "talk.bib"
    talk.write_text(BIB.replace("{one,", "{smith2024low,"), encoding="utf-8")
    assert list(ref_sync.sync(linked, talk)) == [] and sync(linked) == []
    assert notebook.sources[0]["title"] == f"[one] {ONE}"
    assert (linked / ".ref/pdfs/one.pdf").is_file()
    seen = ref_sync.overview(linked, talk)
    assert next(r for r in seen["refs"] if r["citekey"] == "smith2024low")["status"] == "synced"
    talk.write_text("@misc{other, title={Another Work}}", encoding="utf-8")
    assert ref_sync.overview(linked, talk)["unlinked_sources"] == []


def test_a_new_key_renames_pdf_and_source(linked: Path, notebook: Notebook, tmp_path: Path) -> None:
    file_pdf(linked, tmp_path, "one", ONE)
    sync(linked)
    bib = linked / "refs.bib"
    bib.write_text(BIB.replace("{one,", "{smith2024low,"), encoding="utf-8")
    record_renames(linked, {"one": "smith2024low"})
    assert statuses(linked)["smith2024low"] == "synced"  # before any sync
    notebook.fail["rename"] = "offline"
    assert sync(linked) == [("smith2024low", "renamed"), ("smith2024low", "failed")]
    del notebook.fail["rename"]
    assert sync(linked) == [("smith2024low", "renamed")]
    assert notebook.sources[0]["title"] == f"[smith2024low] {ONE}"
    assert (linked / ".ref/pdfs/smith2024low.pdf").is_file() and sync(linked) == []
    assert notebook.verbs().count("add") == 1


def test_a_worktrees_keys_do_not_rename_the_pdfs(
    linked: Path, notebook: Notebook, tmp_path: Path
) -> None:
    file_pdf(linked, tmp_path, "one", ONE)
    tree = tmp_path / "tree"
    (tree / ".git").mkdir(parents=True)
    (tree / "refs.bib").write_text(BIB.replace("{one,", "{draft,"), encoding="utf-8")
    assert [s.status for s in ref_sync.sync(linked, tree / "refs.bib")] == ["uploaded"]
    assert (linked / ".ref/pdfs/one.pdf").is_file()


def test_a_failed_upload_waits_for_the_author(
    linked: Path, notebook: Notebook, tmp_path: Path
) -> None:
    for key, title in (("one", ONE), ("two", TWO)):
        file_pdf(linked, tmp_path, key, title)
    notebook.fail["add"] = "The notebook is full."
    assert sync(linked, retry=False) == [("one", "failed"), ("two", "failed")]
    rows = ref_sync.overview(linked, linked / "refs.bib")["refs"]
    assert rows[0]["error"] == "The notebook is full." and rows[0]["status"] == "pending-sync"
    del notebook.fail["add"]
    assert sync(linked, retry=False) == []  # not tried again by itself
    assert sync(linked, stop=lambda: True) == []
    assert sync(linked) == [("one", "uploaded"), ("two", "uploaded")]


def test_signed_out_stops_at_the_first_upload(
    linked: Path, notebook: Notebook, tmp_path: Path
) -> None:
    for key, title in (("one", ONE), ("two", TWO)):
        file_pdf(linked, tmp_path, key, title)
    notebook.fail["add"] = NOTEBOOKLM_SIGN_IN
    assert sync(linked) == [("one", "failed")]
    notebook.fail["list"] = NOTEBOOKLM_SIGN_IN
    (step,) = ref_sync.sync(linked, linked / "refs.bib")
    assert (step.status, step.detail) == ("failed", NOTEBOOKLM_SIGN_IN)


def test_a_source_the_author_deleted_is_not_uploaded_behind_their_back(
    linked: Path, notebook: Notebook, tmp_path: Path
) -> None:
    file_pdf(linked, tmp_path, "one", ONE)
    sync(linked)
    notebook.sources.clear()
    assert sync(linked, retry=False) == [] and sync(linked, retry=False) == []
    assert statuses(linked)["one"] == "pending-sync"
    assert "removed from the notebook" in RefStore(linked).items()["one"].notebooklm.error
    assert sync(linked) == [("one", "uploaded")]


def test_no_web_link_is_pushed_for_an_uploaded_pdf(
    linked: Path, notebook: Notebook, tmp_path: Path
) -> None:
    file_pdf(linked, tmp_path, "one", ONE)
    sync(linked)
    NotebookLMBridge(linked).sync_sources(direction="push")
    pushed = [args[2] for args in notebook.calls if args[1] == "add"][1:]
    assert pushed and not any("ONE.1" in url for url in pushed)


def test_the_bridge_without_a_notebook_or_an_answer(
    repo: Path, notebook: Notebook, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bridge = NotebookLMBridge(repo)
    with pytest.raises(NotebookLMError, match="No NotebookLM"):
        bridge.refresh_sources()
    with pytest.raises(NotebookLMError, match="No NotebookLM"):
        bridge.add_reference(tmp_path / "x.pdf", "t", cite_key="k", doi="")
    assert ref_sync.start_sync(repo, repo / "refs.bib") is None
    bridge.bind_notebook("nb-1")
    monkeypatch.setattr(NotebookLMBridge, "_run_cli", lambda *_a, **_k: "{}")
    with pytest.raises(NotebookLMError, match="did not confirm"):
        bridge.add_reference(tmp_path / "x.pdf", "t", cite_key="k", doi="")


def test_a_failed_cli_command_says_its_message(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    envelope = json.dumps({"error": True, "code": "LIMIT", "message": "50 sources at most."})
    done = subprocess.CompletedProcess([], 1, stdout=envelope, stderr="")
    monkeypatch.setattr("leafgit.notebooklm_bridge.shutil.which", lambda _n: "/bin/notebooklm")
    monkeypatch.setattr("leafgit.notebooklm_bridge.subprocess.run", lambda *_a, **_k: done)
    with pytest.raises(NotebookLMError, match=r"^50 sources at most\.$"):
        NotebookLMBridge(repo)._run_cli(["source", "add"])


def test_the_workspace_of_a_bib_in_a_folder(repo: Path, tmp_path: Path) -> None:
    assert ref_sync._workspace(repo / "bib" / "refs.bib") == repo.resolve()
    assert ref_sync._workspace(Path("/nowhere/bib/refs.bib")) == Path("/nowhere/bib")


def test_overview_counts_and_other_pdfs(repo: Path, tmp_path: Path) -> None:
    file_pdf(repo, tmp_path, "one", ONE)
    (repo / "refs.bib").write_text(BIB.split("@article{two")[1].join(["@article{two", ""]))
    paper(RefStore(repo).inbox / "new.pdf", TWO)
    data = ref_sync.overview(repo, repo / "refs.bib")
    assert data["other_pdfs"] == ["one"] and data["waiting"] == 1 and data["bytes"] > 0
    assert data["notebook"] == {"linked": False, "title": ""} and data["unlinked_sources"] == []


def test_draft_online(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    found = f"@article{{x,\n  title={{{ONE}}},\n  doi={{10.1109/ONE.1}}\n}}"
    monkeypatch.setattr(ref_sync, "lookup", lambda name: found if "ONE" in name else "")
    copies = [("https://bad", "arxiv"), ("https://good", "openalex")]
    monkeypatch.setattr(ref_sync, "open_copies", lambda _e: iter(copies))

    def _download(url: str, target: Path) -> None:
        if url == "https://bad":
            raise RefError("gone")
        paper(target, ONE, doi="10.1109/ONE.1")

    monkeypatch.setattr(ref_sync, "download", _download)
    draft = ref_sync.draft_online(repo, repo / "refs.bib", "10.1109/ONE.1")
    assert (draft.kind, draft.matched_citekey) == ("attach", "one")
    copies.pop()
    with pytest.raises(RefError, match=r"Ask the author to download it from https://doi\.org/10"):
        ref_sync.draft_online(repo, repo / "refs.bib", "10.1109/ONE.1")
    with pytest.raises(RefError, match="No paper was found"):
        ref_sync.draft_online(repo, repo / "refs.bib", "nothing")


def test_the_paper_reader_files_what_it_downloads(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reader = PaperReader(repo, by_agent=True)
    known = {"one": {"title": ONE, "open_access_pdf": "http://oa/one"}, "two": {"title": TWO}}
    reader.save_knowledge(known)
    monkeypatch.setattr(ref_sync, "download", lambda url, target: paper(target, ONE, note=url))
    out = reader.read_paper("one", repo / "refs.bib", max_chars=20)
    assert out["pdf_cached"] and out["pdf_text_excerpt"] == ONE[:20]
    item = RefStore(repo).items()["one"]
    assert item.added_by == "agent" and b"https://oa/one" in (repo / item.pdf_path).read_bytes()
    assert reader.read_paper("one", repo / "refs.bib")["pdf_cached"]
    (repo / item.pdf_path).write_bytes(b"%PDF-1.4 damaged")  # the entry is still answered
    damaged = reader.read_paper("one", repo / "refs.bib")
    assert damaged["title"] == ONE and not damaged["pdf_cached"]
    assert not reader.read_paper("two", repo / "refs.bib")["pdf_cached"]
    reader.save_knowledge({"two": {"title": TWO, "arxiv_id": "2301.00001"}})
    wrong = reader.read_paper("two", repo / "refs.bib")
    assert "another paper" in wrong["error"] and wrong["pdf_text_excerpt"] == ""


def _wait(job: Job) -> None:
    for thread in threading.enumerate():
        if thread.name.startswith("refs-"):
            thread.join(10)
    assert not job.running


def test_jobs_run_once_more_when_asked_during_a_run(tmp_path: Path) -> None:
    jobs, gate, told, runs = Jobs(), threading.Event(), [], []

    def _work(_stop: Any) -> Iterator[Step]:
        runs.append(1)
        gate.wait(10)
        yield Step(status="uploaded")

    job = jobs.start(tmp_path, "sync", _work, total=1, tell=lambda j: told.append(j.running))
    assert jobs.start(tmp_path, "sync", _work) is job
    gate.set()
    _wait(job)
    again = jobs.get(tmp_path, "sync")
    assert again is not None and again is not job
    _wait(again)
    assert len(runs) == 2 and told == [True, False]


def test_a_job_can_be_stopped_and_reports_its_error(tmp_path: Path) -> None:
    jobs, started = Jobs(), threading.Event()

    def _loop(stop: Any) -> Iterator[Step]:
        while not stop():
            started.set()
            yield Step(status="manual")

    job = jobs.start(tmp_path, "pull", _loop)
    started.wait(10)
    jobs.stop(tmp_path, "pull")
    _wait(job)

    def _break(_stop: Any) -> Iterator[Step]:
        raise KeyError

    broken = jobs.start(tmp_path, "pull", _break)
    _wait(broken)
    assert broken.error == "KeyError" and jobs.get(tmp_path, "sync") is None


def test_start_sync_runs_in_the_background(
    linked: Path, notebook: Notebook, tmp_path: Path
) -> None:
    file_pdf(linked, tmp_path, "one", ONE)
    job = ref_sync.start_sync(linked, linked / "refs.bib")
    assert job is not None
    _wait(job)
    assert [s.status for s in job.steps] == ["uploaded"] and statuses(linked)["one"] == "synced"
