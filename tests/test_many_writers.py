"""Several processes change the same files at once, as the Web IDE, an agent (MCP) and the CLI do.

Each process adds things of its own. Whatever the timing, everything that was added must be there
at the end: a store that reads, changes and writes without a lock loses what came in between.
Longer: STRESS_ROUNDS=100.
"""

from __future__ import annotations

import json
import os
import resource
import signal
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from leafgit.bib_manager import (
    BibManager,
    PaperMetadata,
    PaperReader,
    ScholarResult,
    load_renames,
    record_renames,
)
from leafgit.chat_queue import ChatQueue
from leafgit.file_locks import lock
from leafgit.fsutil import _writers_folder, writing
from leafgit.issues import IssueStore
from leafgit.notebooklm_bridge import NotebookLMBridge
from leafgit.orchestra import PaperOrchestra
from leafgit.registry import ProjectRegistry
from leafgit.reviews_manager import ReviewsManager
from leafgit.scoped_edit import ScopedEditStore
from leafgit.spelling import add_word, personal_words
from leafgit.web.app import create_app
from leafgit.worktree_registry import WorktreeRecord, WorktreeRegistry

WRITERS = 4
ROUNDS = int(os.environ.get("STRESS_ROUNDS", "8"))
LETTERS = "abcdefghijklmnopqrstuvwxyz"


def word(who: int, n: int) -> str:
    return "w" + "".join(LETTERS[int(d)] for d in f"{who}{n:03d}")


def write(repo: Path, config: Path, who: int) -> None:
    """What one process does; the steps come in the same order everywhere, so that they meet."""
    me = f"{who}"
    ProjectRegistry(config).add_project(f"own{me}", repo, "")
    bib, reviews = repo / "refs.bib", ReviewsManager(repo)
    for n in range(ROUNDS):
        tag = f"{who}x{n}"
        lock(ProjectRegistry(config), "paper", f"f{tag}.tex")
        BibManager().add_entry(bib, f"@article{{k{tag}, title={{Paper {word(who, n)}}}}}")
        record_renames(repo, {f"old{tag}": f"new{tag}"})
        reviews.update_item("R1.md", f"R1-C{who + 1}", response_plan=f"plan {n}")
        ScopedEditStore(repo).create_task("paper", "main.tex", 1, 1, f"do {tag}")
        # Accepting edits of different lines of one file: each must stay.
        edits = ScopedEditStore(repo)
        line = who * ROUNDS + n + 1
        edit = edits.create_task("paper", "body.tex", line, line, "x")
        edits.submit_proposal(edit.edit_id, f"done {tag}")
        edits.accept_task(edit.edit_id)
        add_word(repo, word(who, n))
        NotebookLMBridge(repo).save_note(tag, "text")
        PaperOrchestra(repo).register_figure(f"{tag}.pdf", "caption")
        IssueStore(repo).create(f"Reviewer {tag}", "minor-wording", "main.tex")
        ChatQueue(config).add(who, {"prompt": tag})
        WorktreeRegistry(repo).register(
            WorktreeRecord(
                worktree_id=f"wt{tag}", name=tag, branch=tag, rel_path=tag, created_at=""
            )
        )


def test_nothing_that_several_processes_add_is_lost(
    config_dir: Path, sample_git_repo: Path
) -> None:
    repo = sample_git_repo
    ProjectRegistry(config_dir).add_project("paper", repo, "")
    count = WRITERS * ROUNDS
    (repo / "body.tex").write_text("".join(f"line {i}\n" for i in range(count)), encoding="utf-8")
    reviews = ReviewsManager(repo)
    reviews.save_review("R1.md", "\n".join(f"{i}. Comment number {i} here." for i in range(1, 6)))
    reviews.parse_review_markdown("R1.md")
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(map(str, [Path(__file__).parent, *sys.path])),
    }
    code = "import sys, pathlib, test_many_writers as t; print('up', flush=True); input(); "
    code += "t.write(pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), int(sys.argv[3]))"
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", code, str(repo), str(config_dir), str(who)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        for who in range(WRITERS)
    ]
    for proc in procs:
        assert proc.stdout is not None and proc.stdout.readline() == "up\n", proc.communicate()
    for proc in procs:
        assert proc.stdin is not None
        proc.stdin.write("\n")
        proc.stdin.flush()
    errors = [proc.communicate(timeout=300)[1] for proc in procs]
    assert not [e for e in errors if "Traceback" in e], "\n".join(errors)

    tags = {f"{who}x{n}" for who in range(WRITERS) for n in range(ROUNDS)}
    registry = ProjectRegistry(config_dir)
    config = registry.get_project("paper")
    edits = json.loads((repo / ".paper_materials/agent_sessions/scoped_edits.json").read_text())
    kept = {
        "projects": len(registry.list_projects()) == WRITERS + 1,
        "locked files": set(config.locked_files) == {f"f{t}.tex" for t in tags},
        "references": {e.cite_key for e in BibManager().list_entries(repo / "refs.bib")}
        == {f"k{t}" for t in tags} | {"smith2025"},
        "key changes": set(load_renames(repo)) == {f"old{t}" for t in tags},
        "review answers": [r.get("response_plan") for r in reviews.get_matrix("R1.md")][:WRITERS]
        == [f"plan {ROUNDS - 1}"] * WRITERS,
        "scoped edits": len(edits) == min(50, 2 * count),
        "accepted edits": (repo / "body.tex").read_text("utf-8").split()
        == [w for who in range(WRITERS) for n in range(ROUNDS) for w in ("done", f"{who}x{n}")],
        "words": personal_words(repo)
        >= {word(w, n) for w in range(WRITERS) for n in range(ROUNDS)},
        "notes": len(NotebookLMBridge(repo)._load_notes()) == min(50, count),
        "figures": {f["path"] for f in PaperOrchestra(repo).status().figures}
        == {f"{t}.pdf" for t in tags},
        "tickets": len(IssueStore(repo).list()) == count,
        "messages": [len(ChatQueue(config_dir).list(w)) for w in range(WRITERS)]
        == [ROUNDS] * WRITERS,
        "worktrees": len(WorktreeRegistry(repo).list_records()) == count,
    }
    assert all(kept.values()), [name for name, fine in kept.items() if not fine]


def test_a_writer_that_is_killed_or_hangs_blocks_nobody_for_long(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ProjectRegistry(config_dir).add_project("paper", sample_git_repo, "")
    code = "import sys, time, pathlib; from leafgit.fsutil import writing\n"
    code += "with writing(pathlib.Path(sys.argv[1])): print('in', flush=True); time.sleep(60)"
    proc = subprocess.Popen(
        [sys.executable, "-c", code, str(sample_git_repo)], stdout=subprocess.PIPE, text=True
    )
    assert proc.stdout is not None and proc.stdout.readline() == "in\n"
    api = TestClient(create_app(config_dir=config_dir))
    body = {"path": "main.tex", "content": "mine"}
    monkeypatch.setattr("leafgit.fsutil.LOCK_SECONDS", 0.05)
    answer = api.put("/api/files/content", json=body)
    assert answer.status_code == 400 and "still writing" in answer.json()["detail"]
    assert "Hello" in (sample_git_repo / "main.tex").read_text("utf-8")
    proc.kill()
    proc.wait()
    assert api.put("/api/files/content", json=body).status_code == 200


def test_a_worktree_shares_the_lock_of_its_paper(sample_git_repo: Path, tmp_path: Path) -> None:
    wt = tmp_path / "elsewhere"
    subprocess.run(["git", "worktree", "add", "-q", str(wt)], cwd=sample_git_repo, check=True)
    assert _writers_folder(wt / "sections" / "new.tex") == sample_git_repo.resolve()
    assert _writers_folder(sample_git_repo / "main.tex") == sample_git_repo.resolve()
    (wt / ".git").write_text("gitdir: ../.git/modules/figures\n", encoding="utf-8")
    assert _writers_folder(wt) == wt.resolve()  # a submodule is a repository of its own
    (wt / ".git").write_text("gitdir: /gone/.git/worktrees/x\n", encoding="utf-8")
    assert _writers_folder(wt) == wt.resolve()
    plain = tmp_path / "config"
    plain.mkdir()
    assert _writers_folder(plain / "projects.yaml") == plain.resolve()
    (sample_git_repo / "sections").mkdir()
    inside = _writers_folder(sample_git_repo / "sections" / "a.tex")
    assert inside == sample_git_repo.resolve() == _writers_folder(sample_git_repo / "main.tex")
    with writing(sample_git_repo), writing(sample_git_repo / "refs.bib"):
        pass


def test_of_two_saves_from_the_same_text_only_one_wins(
    config_dir: Path, sample_git_repo: Path
) -> None:
    ProjectRegistry(config_dir).add_project("paper", sample_git_repo, "")
    api, url = TestClient(create_app(config_dir=config_dir)), "/api/files/content"
    for n in range(ROUNDS):
        base = (sample_git_repo / "main.tex").read_text("utf-8")

        def save(who: int, n: int = n, base: str = base) -> int:
            body = {"path": "main.tex", "content": f"{who} {n}\n", "base": base}
            return api.put(url, json=body).status_code

        with ThreadPoolExecutor(WRITERS) as pool:
            assert sorted(pool.map(save, range(WRITERS))) == [200] + [409] * (WRITERS - 1)


class SlowScholar:
    """A lookup that takes its time: `meanwhile` is what others do until it answers."""

    def __init__(self, meanwhile: Callable[[], object]) -> None:
        self.meanwhile = meanwhile
        self.last_error = ""

    def search_and_fetch_bibtex(self, query: str) -> ScholarResult:
        self.meanwhile()
        found = "@article{official2025local, title={Local First LaTeX}, author={Smith, J.}}"
        return ScholarResult(title="Local First LaTeX", bibtex=found, scholar_url="")

    def search_paper(self, query: str) -> PaperMetadata:
        self.meanwhile()
        return PaperMetadata(title="Local First LaTeX", source="s2")


@pytest.mark.parametrize("taken", [False, True])
def test_a_slow_lookup_keeps_the_references_that_came_meanwhile(
    sample_git_repo: Path, taken: bool
) -> None:
    bib, key = sample_git_repo / "refs.bib", "official2025local" if taken else "new"
    (sample_git_repo / "main.tex").write_text("\\cite{smith2025}\n", encoding="utf-8")

    def meanwhile() -> None:
        BibManager().add_entry(bib, f"@book{{{key}, title={{Something Else}}}}")

    done = BibManager(SlowScholar(meanwhile)).normalize_file(  # type: ignore[arg-type]
        bib, sync_cite_keys=True, repo_path=sample_git_repo
    )
    keys = [e.cite_key for e in BibManager().list_entries(bib)]
    assert keys == (["smith2025", key] if taken else ["official2025local", "new"])
    assert done["updated"] == ([] if taken else ["official2025local"])
    text = (sample_git_repo / "main.tex").read_text("utf-8")
    assert text == f"\\cite{{{keys[0]}}}\n"


def test_a_reference_deleted_or_edited_during_the_lookup_stays_so(sample_git_repo: Path) -> None:
    bib = sample_git_repo / "refs.bib"
    edited = "@article{smith2025, title={Local First LaTeX}, note={mine}}\n"
    slow = SlowScholar(lambda: bib.write_text(edited, encoding="utf-8"))
    done = BibManager(slow).normalize_file(bib)  # type: ignore[arg-type]
    assert "mine" in bib.read_text("utf-8") and done["updated"] == []


def test_what_is_known_about_other_papers_stays_after_a_slow_lookup(
    sample_git_repo: Path, tmp_path: Path
) -> None:
    other = PaperReader(sample_git_repo, tmp_path)
    slow = SlowScholar(lambda: other.save_knowledge({"other": {"title": "Other"}}))
    reader = PaperReader(sample_git_repo, tmp_path, slow)  # type: ignore[arg-type]
    reader.enrich_bib(sample_git_repo / "refs.bib")
    assert set(reader.load_knowledge()) == {"other", "smith2025"}


@pytest.mark.parametrize("other", [False, True])
def test_a_notebook_locked_or_changed_during_a_sync_stays_so(
    sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch, other: bool
) -> None:
    bridge = NotebookLMBridge(sample_git_repo)
    bridge.bind_notebook("first")

    def slow(_args: object, timeout: int = 60) -> str:
        if other:
            NotebookLMBridge(sample_git_repo).bind_notebook("second")
        else:
            NotebookLMBridge(sample_git_repo).set_lock(True)
        return '{"sources": [{"id": "s1", "title": "A page", "url": "https://a.example"}]}'

    monkeypatch.setattr(bridge, "_run_cli", slow)
    bridge.sync_sources(direction="pull")
    now = bridge._load_config()
    assert (now.notebook_id, now.locked) == (("second", False) if other else ("first", True))
    assert [s["title"] for s in now.synced_sources] == ([] if other else ["A page"])


def test_of_two_saves_of_a_skill_only_one_wins(config_dir: Path, sample_git_repo: Path) -> None:
    ProjectRegistry(config_dir).add_project("paper", sample_git_repo, "")
    skill = sample_git_repo / "skills" / "tone.md"
    skill.parent.mkdir()
    skill.write_text("start\n", encoding="utf-8")
    api, url = TestClient(create_app(config_dir=config_dir)), "/api/skill-files"
    for n in range(ROUNDS):
        base = api.get(url, params={"path": "skills/tone.md"}).json()["hash"]

        def save(who: int, n: int = n, base: str = base) -> int:
            body = {"path": "skills/tone.md", "content": f"{who} {n}\n", "expected": base}
            return api.put(url, json=body).status_code

        with ThreadPoolExecutor(WRITERS) as pool:
            assert sorted(pool.map(save, range(WRITERS))) == [200] + [409] * (WRITERS - 1)


def test_an_upload_on_a_full_disk_keeps_the_file_it_would_replace(
    config_dir: Path, sample_git_repo: Path
) -> None:
    ProjectRegistry(config_dir).add_project("paper", sample_git_repo, "")
    api, held = TestClient(create_app(config_dir=config_dir)), sample_git_repo / "main.tex"
    before = held.read_bytes()
    room = 10_000
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_FSIZE, (room, hard))
    try:
        answer = api.post(
            "/api/files/upload",
            params={"overwrite": True},
            files={"file": ("main.tex", b"x" * room * 3)},
        )
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))
    assert answer.status_code == 400
    assert held.read_bytes() == before


def test_a_database_that_is_being_switched_is_waited_for() -> None:
    from unittest.mock import MagicMock

    from leafgit.agent_sessions import _use_wal

    locked = sqlite3.OperationalError("database is locked")
    conn = MagicMock()
    conn.execute.side_effect = [locked, locked, None]
    _use_wal(conn)
    assert conn.execute.call_count == 3
    conn.execute.side_effect = locked
    with pytest.raises(sqlite3.OperationalError):
        _use_wal(conn, wait=0)
