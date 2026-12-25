"""Bug hunt, round 3: Git, worktrees, Overleaf sync, and running, linking and updating LeafGit.

`Overleaf` runs the real `OverleafClient` against a project held in memory that refuses what
Overleaf refuses: a file and a folder of one name, an edit of a text that changed meanwhile.
"""

from __future__ import annotations

import asyncio
import errno
import fcntl
import hashlib
import http.server
import json
import os
import random
import subprocess
import threading
import time
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from leafgit import cli, conflicts, fsutil, plugins, scm, server, updates, worktree_merge
from leafgit import project_lifecycle as pl
from leafgit.event_bus import EventBus, SyncEvent
from leafgit.git_ops import GitError, GitManager
from leafgit.overleaf_wrapper import TEXT_SUFFIXES, OverleafClient, OverleafCommandError
from leafgit.registry import ProjectRegistry
from leafgit.sync_engine import OVERLEAF_BRANCH, SyncEngine
from leafgit.web.app import create_app
from leafgit.worktree_manager import WorktreeError, create_worktree


def git(repo: Path, *args: str, ok: bool = True) -> str:
    proc = subprocess.run(
        ["git", "-c", "protocol.file.allow=always", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=ok,
    )
    return proc.stdout.strip()


class Overleaf(OverleafClient):
    def __init__(self, files: dict[str, bytes]) -> None:
        super().__init__()
        self.files, self.made = files, set[str]()

    def _dirs(self) -> set[str]:
        parents = {p.as_posix() for rel in self.files for p in Path(rel).parents}
        return (parents | self.made) - {"."}

    def _run(self, args: list[str], stdin: str | None = None) -> str:
        command = args[0]
        if command == "zip":
            with zipfile.ZipFile(args[3], "w") as archive:
                for rel, data in self.files.items():
                    archive.writestr(rel, data)
            return ""
        if command == "tree":
            entries = [{"id": f"D{d}", "path": d, "type": "folder"} for d in sorted(self._dirs())]
            for rel in sorted(self.files):
                kind = "doc" if Path(rel).suffix in TEXT_SUFFIXES else "file"
                entries.append({"id": f"F{rel}", "path": rel, "type": kind})
            return json.dumps({"rootFolderId": "D", "entries": entries})
        if command.startswith("delete-"):
            del self.files[args[2][1:]]
            return ""
        if command == "edit":
            if "--expect-file" in args and Path(args[4]).read_bytes() != self.files[args[2]]:
                raise OverleafCommandError("CHANGED_ON_OVERLEAF")
            self.files[args[2]] = (stdin or "").encode()
            return ""
        folder = args[args.index("--parent") + 1][1:] if "--parent" in args else ""
        rel = f"{folder}/{Path(args[2]).name}".lstrip("/")
        if rel in self._dirs() or (rel in self.files and command != "upload"):
            raise OverleafCommandError("file already exists")
        if command == "create-folder":
            self.made.add(rel)
            return json.dumps({"_id": f"D{rel}"})
        self.files[rel] = b"" if command == "create-doc" else Path(args[2]).read_bytes()
        return json.dumps({"success": True})


class Paper:
    def __init__(self, repo: Path, config: Path, remote: dict[str, bytes] | None = None) -> None:
        (repo / ".gitignore").write_text(".leafgit/\nsecret.tex\n", encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "start")
        self.repo, self.bus = repo, EventBus(config)
        self.overleaf = Overleaf(remote or {"main.tex": (repo / "main.tex").read_bytes()})
        self.files = self.overleaf.files
        self.engine = self.open("ol_1")

    def open(self, overleaf_id: str) -> SyncEngine:
        return SyncEngine(self.repo, overleaf_id, "p", self.overleaf, self.bus)

    def sync(self) -> Any:
        report = self.engine.sync_bidirectional(push_github=False)
        assert report.status == "synced", report.message
        return report


# --- links and submodules (BH80-BH83) -------------------------------------------------


def test_links_that_overleaf_cannot_hold_stay_in_the_paper(
    sample_git_repo: Path, config_dir: Path, tmp_path: Path
) -> None:
    (tmp_path / "shared").mkdir()
    (sample_git_repo / "figures").symlink_to("../shared")
    (sample_git_repo / "later.tex").symlink_to("not-here-yet.tex")
    paper = Paper(sample_git_repo, config_dir)
    for _ in range(3):
        paper.sync()
    paper.engine.mirror_pull()
    assert (sample_git_repo / "figures").is_symlink()
    assert (sample_git_repo / "later.tex").is_symlink()
    assert git(sample_git_repo, "status", "--porcelain") == ""


def test_what_someone_wrote_on_overleaf_in_a_linked_file_is_not_replaced(
    sample_git_repo: Path, config_dir: Path
) -> None:
    link = sample_git_repo / "bib.tex"
    link.symlink_to("main.tex")
    paper = Paper(sample_git_repo, config_dir)
    paper.sync()
    theirs = paper.files["bib.tex"] = b"written by a co-author\n"
    for _ in range(3):
        assert paper.sync().changed_on_overleaf == ["bib.tex"]
    assert paper.files["bib.tex"] == theirs
    link.unlink()  # as the report says: take theirs
    paper.sync()
    paper.sync()
    assert paper.files["bib.tex"] == theirs == link.read_bytes()


def test_a_linked_file_deleted_on_either_side_is_deleted_on_the_other(
    sample_git_repo: Path, config_dir: Path
) -> None:
    for name in ("one.tex", "two.tex"):
        (sample_git_repo / name).symlink_to("main.tex")
    paper = Paper(sample_git_repo, config_dir)
    paper.sync()
    del paper.files["one.tex"]
    (sample_git_repo / "two.tex").unlink()
    paper.sync()
    assert not (sample_git_repo / "one.tex").is_symlink()
    assert "two.tex" not in paper.files


def test_a_pull_writes_through_no_link(
    sample_git_repo: Path, config_dir: Path, tmp_path: Path
) -> None:
    """A shared refs.bib outside the paper was overwritten: no commit here could restore it."""
    shared = tmp_path / "shared.bib"
    shared.write_text("mine\n", encoding="utf-8")
    (sample_git_repo / "shared.bib").symlink_to(shared)
    (sample_git_repo / "z.tex").symlink_to("main.tex")
    remote = {"shared.bib": b"theirs\n", "main.tex": b"new\n", "z.tex": b"old\n"}
    paper = Paper(sample_git_repo, config_dir, remote)
    paper.engine.mirror_pull()
    assert shared.read_text("utf-8") == "mine\n"
    assert (sample_git_repo / "main.tex").read_text("utf-8") == "new\n"


@pytest.fixture
def with_submodule(sample_git_repo: Path, tmp_path: Path) -> Path:
    other = tmp_path / "other"
    other.mkdir()
    git(other, "init", "-qb", "main")
    (other / "x.tex").write_text("figure\n", encoding="utf-8")
    git(other, "add", "-A")
    git(other, "commit", "-qm", "x")
    git(sample_git_repo, "submodule", "add", str(other), "figs")
    return sample_git_repo


def test_a_submodule_syncs_and_stays_a_submodule(with_submodule: Path, config_dir: Path) -> None:
    paper = Paper(with_submodule, config_dir)
    for _ in range(3):
        paper.sync()
    assert git(with_submodule, "ls-files", "-s", "figs").startswith("160000")
    inside = with_submodule / "figs" / "x.tex"
    inside.write_text("not committed yet\n", encoding="utf-8")
    (with_submodule / "figs" / "new.tex").write_text("new\n", encoding="utf-8")
    paper.engine.mirror_pull()
    assert inside.read_text("utf-8") == "not committed yet\n"
    assert (with_submodule / "figs" / "new.tex").is_file()


def test_a_submodule_that_is_not_on_this_computer_stays_on_overleaf(
    with_submodule: Path, config_dir: Path
) -> None:
    paper = Paper(with_submodule, config_dir)
    paper.sync()
    git(with_submodule, "submodule", "deinit", "-f", "figs")
    paper.sync()
    assert paper.files["figs/x.tex"] == b"figure\n"
    del paper.files["figs/x.tex"]
    paper.engine.mirror_pull()
    assert git(with_submodule, "ls-files", "-s", "figs").startswith("160000")


def test_a_path_behind_a_link_hides_no_ignored_file(
    sample_git_repo: Path, config_dir: Path, tmp_path: Path
) -> None:
    """Git stops at such a path, and the ignored files after it counted as not ignored."""
    (tmp_path / "shared").mkdir()
    (sample_git_repo / "data").symlink_to("../shared")
    engine = Paper(sample_git_repo, config_dir).engine
    assert engine._git_ignored(["data/x.tex", "secret.tex", "a.tex"]) == {"secret.tex"}
    git(sample_git_repo, "rm", "-q", "--cached", "data")
    (sample_git_repo / ".gitignore").write_text("data\n", encoding="utf-8")
    assert engine._git_ignored(["data/x.tex", "a.tex"]) == {"data/x.tex"}


# --- a file where the other side has a folder (BH85) ----------------------------------


def test_a_file_and_a_folder_can_take_each_others_place(
    sample_git_repo: Path, config_dir: Path
) -> None:
    (sample_git_repo / "part.tex").write_text("one\n", encoding="utf-8")
    (sample_git_repo / "notes").mkdir()
    (sample_git_repo / "notes" / "a.tex").write_text("a\n", encoding="utf-8")
    paper = Paper(sample_git_repo, config_dir)
    paper.sync()
    (sample_git_repo / "part.tex").unlink()
    (sample_git_repo / "part.tex").mkdir()
    (sample_git_repo / "part.tex" / "y.tex").write_text("y\n", encoding="utf-8")
    (sample_git_repo / "notes" / "a.tex").unlink()
    (sample_git_repo / "notes").rmdir()
    (sample_git_repo / "notes").write_text("a file now\n", encoding="utf-8")
    paper.sync()
    # Overleaf keeps the empty folder: only the author can remove it there.
    assert "not synced (do it on Overleaf): notes" in paper.sync().message
    assert "part.tex" not in paper.files and paper.files["part.tex/y.tex"] == b"y\n"


def test_a_pull_replaces_a_file_with_a_folder_and_back(
    sample_git_repo: Path, config_dir: Path
) -> None:
    (sample_git_repo / "part.tex").write_text("one\n", encoding="utf-8")
    (sample_git_repo / "b.tex").mkdir()
    (sample_git_repo / "b.tex" / "x.tex").write_text("x\n", encoding="utf-8")
    remote = {"main.tex": b"new\n", "part.tex/y.tex": b"y\n", "b.tex": b"b\n"}
    Paper(sample_git_repo, config_dir, remote).engine.mirror_pull()
    for rel, data in remote.items():
        assert (sample_git_repo / rel).read_bytes() == data


def test_a_pull_with_a_private_file_in_the_way_changes_nothing(
    sample_git_repo: Path, config_dir: Path
) -> None:
    remote = {"main.tex": b"new\n", "secret.tex/y.tex": b"y\n"}
    paper = Paper(sample_git_repo, config_dir, remote)
    (sample_git_repo / "secret.tex").write_text("private\n", encoding="utf-8")
    before = (sample_git_repo / "main.tex").read_bytes()
    with pytest.raises(GitError, match="secret.tex is only here and in the way"):
        paper.engine.mirror_pull()
    assert (sample_git_repo / "main.tex").read_bytes() == before
    assert (sample_git_repo / "secret.tex").read_text("utf-8") == "private\n"


# --- a merge the author left half done (BH84) -----------------------------------------


@pytest.mark.parametrize("action", ["sync_bidirectional", "mirror_push", "mirror_pull"])
def test_conflict_marks_of_a_half_done_merge_go_nowhere(
    sample_git_repo: Path, config_dir: Path, action: str
) -> None:
    paper = Paper(sample_git_repo, config_dir)
    paper.sync()
    main = sample_git_repo / "main.tex"
    git(sample_git_repo, "checkout", "-qb", "other")
    for text, back in (("theirs\n", True), ("ours\n", False)):
        main.write_text(text, encoding="utf-8")
        git(sample_git_repo, "commit", "-qam", text)
        if back:
            git(sample_git_repo, "checkout", "-q", "main")
    git(sample_git_repo, "merge", "other", ok=False)
    marked, head, there = main.read_bytes(), git(sample_git_repo, "rev-parse", "HEAD"), {}
    there.update(paper.files)
    assert b"<<<<<<<" in marked
    with pytest.raises(GitError, match="half done"):
        getattr(paper.engine, action)()
    assert paper.files == there and main.read_bytes() == marked
    assert git(sample_git_repo, "rev-parse", "HEAD") == head
    assert git(sample_git_repo, "ls-files", "-u")  # still the author's to finish


# --- another Overleaf project while a sync still runs (BH86) --------------------------


def test_a_sync_that_ends_after_the_link_changed_deletes_nothing_in_the_new_project(
    sample_git_repo: Path, config_dir: Path
) -> None:
    (sample_git_repo / "a.tex").write_text("a\n", encoding="utf-8")
    paper = Paper(sample_git_repo, config_dir)
    paper.sync()  # the old project's sync: its state lands after `link` had cleared it
    # The new project has no a.tex: against the old base that reads as "deleted there".
    paper.overleaf.files = paper.files = {"main.tex": (sample_git_repo / "main.tex").read_bytes()}
    paper.engine = paper.open("ol_2")
    paper.sync()
    assert (sample_git_repo / "a.tex").read_text("utf-8") == "a\n"
    assert paper.files["a.tex"] == b"a\n"
    before = git(sample_git_repo, "rev-parse", OVERLEAF_BRANCH)
    with paper.open("local_only")._lock():  # GitHub only: no other project
        assert git(sample_git_repo, "rev-parse", OVERLEAF_BRANCH) == before


# --- what the downloads of a sync keep (asked for by the coordinator) -----------------


def test_an_executable_script_stays_executable_when_it_is_edited_on_overleaf(
    sample_git_repo: Path, config_dir: Path
) -> None:
    script = sample_git_repo / "plot.sh"
    script.write_text("echo one\n", encoding="utf-8")
    script.chmod(0o755)
    paper = Paper(sample_git_repo, config_dir)
    paper.sync()
    paper.files["plot.sh"] = b"echo two\n"
    paper.sync()
    assert script.read_text("utf-8") == "echo two\n" and os.access(script, os.X_OK)
    assert git(sample_git_repo, "ls-files", "-s", "plot.sh").startswith("100755")


def test_an_ignored_compile_output_here_is_not_replaced_by_overleafs(
    sample_git_repo: Path, config_dir: Path
) -> None:
    (sample_git_repo / "paper.pdf").write_bytes(b"%PDF mine")
    paper = Paper(sample_git_repo, config_dir)
    git(sample_git_repo, "rm", "-q", "--cached", "paper.pdf")
    (sample_git_repo / ".gitignore").write_text(".leafgit/\n*.pdf\n", encoding="utf-8")
    git(sample_git_repo, "commit", "-qam", "ignore")
    paper.files |= {"paper.pdf": b"%PDF theirs", "extra.pdf": b"%PDF only there"}
    paper.sync()
    assert (sample_git_repo / "paper.pdf").read_bytes() == b"%PDF mine"
    assert (sample_git_repo / "extra.pdf").read_bytes() == b"%PDF only there"
    assert git(sample_git_repo, "ls-files", "*.pdf") == ""


# --- worktrees: the lock and the compile (BH87, BH88) ---------------------------------


@pytest.fixture
def draft(sample_git_repo: Path) -> Iterator[tuple[Path, str]]:
    rec = create_worktree(sample_git_repo, "draft")
    folder = sample_git_repo / rec.rel_path
    (folder / "new.tex").write_text("one\ntwo\n", encoding="utf-8")
    (folder / "main.tex").write_text("changed in the worktree\n", encoding="utf-8")
    git(folder, "add", "-A")
    git(folder, "commit", "-qm", "work")
    yield sample_git_repo, rec.worktree_id


class Compiles:
    """A compile of the worktree: whether others may write meanwhile, and how it ends."""

    def __init__(self, success: bool) -> None:
        self.success, self.free = success, False
        self.meanwhile: Callable[[], object] = lambda: None

    def compile(self, folder: Path, **_: Any) -> Compiles:
        self.free = not fsutil._held.__dict__.get("folders")
        self.meanwhile()
        return self


REASON = "LaTeX compile gate failed in worktree."


def _merge_ways(repo: Path, wid: str) -> list[Callable[[], Any]]:
    return [
        lambda: worktree_merge.merge_to_main(repo, wid, compile_check=True),
        lambda: worktree_merge.merge_selected(repo, wid, {"new.tex": "all"}, compile_check=True),
        lambda: worktree_merge.merge_selected(  # everything, into a main nobody touched
            repo, wid, {"new.tex": "all", "main.tex": "all"}, compile_check=True
        ),
    ]


@pytest.mark.parametrize("way", [0, 1, 2])
def test_a_merge_whose_compile_fails_leaves_main_alone(
    draft: tuple[Path, str], monkeypatch: pytest.MonkeyPatch, way: int
) -> None:
    repo, wid = draft
    (repo / "mine.tex").write_text("not committed\n", encoding="utf-8")
    compiler = Compiles(success=False)
    monkeypatch.setattr(worktree_merge, "LatexCompiler", lambda: compiler)

    def state() -> list[str]:
        shown = [git(repo, "status", "--porcelain"), git(repo, "rev-parse", "HEAD")]
        return [*shown, (repo / "main.tex").read_text("utf-8")]

    before = state()
    with pytest.raises(WorktreeError) as refused:
        _merge_ways(repo, wid)[way]()
    assert str(refused.value) == REASON  # word for word what 2514554 said
    assert state() == before and not (repo / "new.tex").exists()
    assert worktree_merge.pending_merge(repo) is None
    assert compiler.free


@pytest.mark.parametrize("way", [0, 1, 2])
def test_others_may_save_while_a_merge_compiles(
    draft: tuple[Path, str], monkeypatch: pytest.MonkeyPatch, way: int
) -> None:
    repo, wid = draft
    compiler = Compiles(success=True)
    monkeypatch.setattr(worktree_merge, "LatexCompiler", lambda: compiler)
    assert _merge_ways(repo, wid)[way]()["merged"]
    assert compiler.free and (repo / "new.tex").is_file()


@pytest.mark.parametrize("way", [0, 1, 2])
def test_a_worktree_that_moved_during_the_compile_is_not_merged(
    draft: tuple[Path, str], monkeypatch: pytest.MonkeyPatch, way: int
) -> None:
    repo, wid = draft
    compiler = Compiles(success=True)
    folder = repo / ".leafgit" / "worktrees" / "draft"
    compiler.meanwhile = lambda: git(folder, "commit", "-q", "--allow-empty", "-m", "later")
    monkeypatch.setattr(worktree_merge, "LatexCompiler", lambda: compiler)
    with pytest.raises(WorktreeError, match="worktree changed"):
        _merge_ways(repo, wid)[way]()
    assert not (repo / "new.tex").exists()


def test_the_page_answers_while_a_worktree_waits_for_the_lock(
    draft: tuple[Path, str], config_dir: Path
) -> None:
    repo, wid = draft
    ProjectRegistry(config_dir).add_project("paper", repo, "local_only")
    app = create_app(config_dir=config_dir)

    async def run() -> tuple[float, int]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as api:
            start = time.monotonic()
            waits = asyncio.create_task(api.post(f"/api/worktrees/{wid}/activate"))
            await asyncio.sleep(0.05)
            assert (await api.get("/api/projects")).status_code == 200
            took = time.monotonic() - start
            return took, (await waits).status_code

    held, let_go = threading.Event(), threading.Event()

    def other() -> None:
        with fsutil.writing(repo):
            held.set()
            let_go.wait(3)

    thread = threading.Thread(target=other)
    thread.start()
    held.wait()
    threading.Timer(1.5, let_go.set).start()
    took, status = asyncio.run(run())
    thread.join()
    assert status == 200 and took < 1


# --- a drive that cannot lock a folder (BH89) -----------------------------------------


def _no_folder_locks(monkeypatch: pytest.MonkeyPatch, error: int, files_too: bool = False) -> None:
    real = fcntl.flock

    def flock(fd: int, how: int) -> None:
        if files_too or os.path.isdir(f"/proc/self/fd/{fd}"):
            raise OSError(error, os.strerror(error))
        real(fd, how)

    monkeypatch.setattr(fcntl, "flock", flock)


@pytest.mark.parametrize("error", [errno.EBADF, errno.ENOLCK, errno.EOPNOTSUPP])
def test_saving_works_where_folders_cannot_be_locked(
    sample_git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: int
) -> None:
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    _no_folder_locks(monkeypatch, error)
    inside, most = 0, 0

    def save() -> None:
        nonlocal inside, most
        with fsutil.writing(sample_git_repo):
            inside += 1
            most = max(most, inside)
            time.sleep(0.02)
            inside -= 1

    threads = [threading.Thread(target=save) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert most == 1  # still one at a time
    _no_folder_locks(monkeypatch, error, files_too=True)
    with pytest.raises(OSError), fsutil.writing(sample_git_repo):
        pass


# --- branches, papers, the server, updates (BH90-BH95) --------------------------------


def test_a_refused_switch_gives_the_stashed_work_back(draft: tuple[Path, str]) -> None:
    repo, _ = draft
    (repo / "main.tex").write_text("not committed\n", encoding="utf-8")
    (repo / "new file.tex").write_text("new\n", encoding="utf-8")
    branch = git(repo / ".leafgit" / "worktrees" / "draft", "branch", "--show-current")
    with pytest.raises(GitError, match="already"):  # the worktree has that branch
        scm.switch_branch(GitManager(repo), branch, stash=True)
    assert (repo / "main.tex").read_text("utf-8") == "not committed\n"
    assert (repo / "new file.tex").is_file() and git(repo, "stash", "list") == ""


def test_the_delete_dialog_counts_commits_of_a_branch_that_tracks_nothing(
    sample_git_repo: Path, config_dir: Path, tmp_path: Path
) -> None:
    git(tmp_path, "init", "-q", "--bare", "hub.git")
    git(sample_git_repo, "remote", "add", "origin", str(tmp_path / "hub.git"))
    git(sample_git_repo, "push", "origin", "main")  # as a sync pushes: no -u
    proj = ProjectRegistry(config_dir).add_project("paper", sample_git_repo, "")
    assert pl.delete_check(proj, 0)["unpushed_commits"] == 0
    git(sample_git_repo, "commit", "-q", "--allow-empty", "-m", "only here")
    assert pl.delete_check(proj, 0)["unpushed_commits"] == 1


def test_a_paper_that_could_not_be_removed_keeps_its_locks_and_settings(
    sample_git_repo: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = ProjectRegistry(config_dir)
    registry.add_project("paper", sample_git_repo, "ol_1")
    kept = {"locked_files": ["refs.bib"], "language": "vi", "overleaf_locked": True}
    before = registry.update_project("paper", overleaf_name="My paper", **kept)

    def refuse(_path: Path) -> None:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(pl.shutil, "rmtree", refuse)
    with pytest.raises(pl.LifecycleError, match="Could not remove"):
        pl.delete_project(registry, "paper", "permanent", config_dir)
    assert ProjectRegistry(config_dir).get_project("paper") == before


def test_two_starts_at_once_start_one_server(
    config_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The loser of the port was remembered, and `lgit down` could not stop the other."""
    monkeypatch.setenv("LEAFGIT_APP_DIR", str(tmp_path / "app"))
    started: list[int] = []

    class Proc:
        pid = 4242

        def __init__(self, *_: Any, **__: Any) -> None:
            started.append(1)
            time.sleep(0.2)

        def poll(self) -> None:
            return None

    monkeypatch.setattr(server.subprocess, "Popen", Proc)
    monkeypatch.setattr(server, "listens", lambda _port: False)
    monkeypatch.setattr(server, "answers", lambda _address: True)
    monkeypatch.setattr(server.platforms, "cmdline", lambda _pid: [b"leafgit.cli", b"8765"])
    threads = [threading.Thread(target=server.up) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(started) == 1


@pytest.mark.parametrize("stays", [False, True])
def test_a_server_that_ends_by_itself_during_down_is_no_error(
    config_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stays: bool
) -> None:
    monkeypatch.setenv("LEAFGIT_APP_DIR", str(tmp_path / "app"))
    monkeypatch.setattr(server, "running", lambda: {"pid": 2**22 + 1, "port": 8765})
    monkeypatch.setattr(server, "STOP_TIMEOUT", -1.0)
    monkeypatch.setattr(server, "_alive", lambda _pid: stays)
    assert server.down() is True


@pytest.mark.parametrize("trouble", [KeyboardInterrupt(), FileNotFoundError(2, "No such file")])
def test_the_server_is_back_after_an_update_that_was_broken_off(
    monkeypatch: pytest.MonkeyPatch, trouble: BaseException
) -> None:
    ran: list[str] = []

    def run(command: list[str], **_: Any) -> Any:
        if command[0] == "sudo":
            raise trouble
        ran.append(command[1])

    monkeypatch.setattr(updates, "latest_release", lambda: ("99.0.0", "", "0" * 64))
    monkeypatch.setattr(updates, "_need_terminal", lambda: None)
    monkeypatch.setattr(updates, "download", lambda _v, _d, folder: folder / "x.rpm")
    monkeypatch.setattr(updates.platforms, "package_kind", lambda: "rpm")
    monkeypatch.setattr(updates.server, "running", lambda: {"port": 8765})
    monkeypatch.setattr(updates.server, "down", lambda: True)
    monkeypatch.setattr(updates.subprocess, "run", run)
    expected = updates.UpdateError if isinstance(trouble, OSError) else KeyboardInterrupt
    with pytest.raises(expected):
        updates._update_leafgit(lambda _text: None)
    assert ran == ["up"]


@pytest.fixture
def broken_off() -> Iterator[str]:
    """A server whose answer stops in the middle of a chunk."""

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            self.wfile.write(b'ff\r\n{"tag_name"')
            self.close_connection = True

        def log_message(self, *_: Any) -> None:
            pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as httpd:
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{httpd.server_port}/x"
        httpd.shutdown()


def test_a_download_that_breaks_off_is_said_in_words(
    broken_off: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from leafgit import vscode_server

    monkeypatch.setattr(updates, "RELEASE_API", broken_off)
    monkeypatch.setattr(updates, "DOWNLOADS", broken_off)
    with pytest.raises(updates.UpdateError, match="Could not ask GitHub"):
        updates.latest_release()
    with pytest.raises(updates.UpdateError, match="Download failed"):
        updates.download("9.9.9", hashlib.sha256(b"").hexdigest(), tmp_path)
    with pytest.raises(plugins.PluginError, match="Download failed"):
        plugins._get(broken_off)
    with pytest.raises(vscode_server.VSCodeError, match="Could not download"):
        vscode_server._download(broken_off, tmp_path / "x", "0" * 64)


@pytest.mark.parametrize("proxy", ["-1", "http://a\nb"])
def test_a_proxy_that_is_no_address_is_refused_in_words(
    config_dir: Path, sample_git_repo: Path, proxy: str
) -> None:
    ProjectRegistry(config_dir).add_project("paper", sample_git_repo, "")
    for command in (["search", "x"], ["normalize"]):
        done = CliRunner().invoke(cli.app, ["bib", *command, "--proxy", proxy])
        assert done.exit_code == 1 and "Google Scholar error" in done.output


def test_the_last_events_are_the_same_in_a_long_log(config_dir: Path) -> None:
    bus = EventBus(config_dir)
    bus.event_log_path.write_text(
        "".join(
            f"{SyncEvent(event_type='e', message=str(n)).model_dump_json()}\n\nbroken\n"
            for n in range(500)
        ),
        encoding="utf-8",
    )
    assert [e.message for e in bus.recent_events(3)] == ["497", "498", "499"]
    assert len(bus.recent_events(1000)) == 500


# --- any order of changes with links and submodules -----------------------------------


@pytest.mark.parametrize("seed", range(int(os.environ.get("STRESS_ROUNDS", "6"))))
def test_any_order_of_changes_keeps_links_and_what_others_wrote(
    with_submodule: Path, config_dir: Path, tmp_path: Path, seed: int
) -> None:
    rng, repo = random.Random(seed), with_submodule
    (tmp_path / "shared").mkdir()
    (tmp_path / "shared" / "s.tex").write_text("shared\n", encoding="utf-8")
    (repo / "dir").symlink_to("../shared")
    (repo / "link.tex").symlink_to("main.tex")
    (repo / "part.tex").write_text("part\n", encoding="utf-8")
    paper, said = Paper(repo, config_dir), set[bytes]()
    paper.sync()
    for step in range(12):
        token = f"T{seed}x{step}".encode()
        rel = rng.choice(["main.tex", "link.tex", "figs/x.tex", "part.tex", "part.tex/y.tex"])
        if rng.random() < 0.5:  # a co-author
            blockers = [
                r for r in paper.files if r.startswith(f"{rel}/") or rel.startswith(f"{r}/")
            ]
            said -= {t for r in [*blockers, rel] for t in said if t in paper.files.get(r, b"")}
            for blocker in blockers:
                del paper.files[blocker]
            paper.files[rel] = token + b"\n"
            said.add(token)
        elif rng.random() < 0.5:
            (repo / "own.tex").write_bytes(token)
        if rng.random() < 0.7:
            paper.engine.sync_bidirectional(push_github=False)
        elif rng.random() < 0.3:
            paper.engine.mirror_push()
        everywhere = b"".join(
            [*paper.files.values(), *(p.read_bytes() for p in repo.glob("**/*.tex") if p.is_file())]
        )
        assert all(t in everywhere for t in said), (seed, step, rel)
        assert (repo / "dir").is_symlink() and (repo / "link.tex").is_symlink()
        assert (tmp_path / "shared" / "s.tex").read_text("utf-8") == "shared\n"
        assert git(repo, "ls-files", "-s", "figs").startswith("160000")
        assert git(repo, "branch", "--show-current") == "main"


# --- a file here, a folder there: the undone merge and the resolver (BH98, BH99) ------


def _in_each_others_place(paper: Paper, file_is_mine: bool) -> None:
    """Both sides edit the same place, and here a file became a folder or a folder a file."""
    repo = paper.repo
    if file_is_mine:
        (repo / "part").mkdir()
        (repo / "part" / "x.tex").write_text("old\n", encoding="utf-8")
    else:
        (repo / "part").write_text("old\n", encoding="utf-8")
    paper.sync()
    if file_is_mine:
        (repo / "part" / "x.tex").unlink()
        (repo / "part").rmdir()
        (repo / "part").write_text("mine\n", encoding="utf-8")
        paper.files["part/x.tex"] = b"theirs\n"
    else:
        (repo / "part").unlink()
        (repo / "part").mkdir()
        (repo / "part" / "x.tex").write_text("mine\n", encoding="utf-8")
        paper.files["part"] = b"theirs\n"
    report = paper.engine.sync_bidirectional(push_github=False)
    assert report.status == "conflict"


def _resolve(paper: Paper, take: conflicts.Take) -> None:
    """As the page does: list, choose and apply are separate requests; the author goes on."""
    listed = conflicts.scan(paper.engine)
    choices = {key: conflicts.Choice(take=take) for key in listed.unit_ids()}
    done = conflicts.apply(paper.engine, listed.token, choices, "overleaf", push_github=False)
    assert not done["error"] and done["report"]["status"] == "synced"


def test_a_conflict_between_a_file_and_a_folder_leaves_the_paper_as_it_was(
    sample_git_repo: Path, config_dir: Path
) -> None:
    paper = Paper(sample_git_repo, config_dir)
    _in_each_others_place(paper, file_is_mine=True)
    assert git(sample_git_repo, "status", "--porcelain") == ""
    assert git(sample_git_repo, "rev-parse", "-q", "--verify", "MERGE_HEAD", ok=False) == ""
    assert (sample_git_repo / "part").read_text(encoding="utf-8") == "mine\n"


@pytest.mark.parametrize("take", ["local", "remote"])
def test_the_author_resolves_a_file_against_a_folder(
    sample_git_repo: Path, config_dir: Path, take: conflicts.Take, monkeypatch: pytest.MonkeyPatch
) -> None:
    paper = Paper(sample_git_repo, config_dir)
    _in_each_others_place(paper, file_is_mine=True)
    # Not saved in a commit yet: what is listed gets a new commit name each second.
    (sample_git_repo / "main.tex").write_text("goes on\n", encoding="utf-8")
    dates = iter(range(1_800_000_000, 1_900_000_000))
    run = subprocess.run

    def later(*args: Any, **kwargs: Any) -> Any:
        env = {**(kwargs.get("env") or os.environ), "GIT_COMMITTER_DATE": f"{next(dates)} +0000"}
        return run(*args, **{**kwargs, "env": env})

    monkeypatch.setattr(subprocess, "run", later)
    _resolve(paper, take)
    paper.overleaf.made.clear()  # the author removes the empty folder there, as the report says
    paper.sync()
    names = {"part"} if take == "local" else {"part/x.tex"}
    assert {n for n in git(sample_git_repo, "ls-files").split() if "part" in n} == names
    assert {n for n in paper.files if "part" in n} == names
    assert paper.files["main.tex"] == b"goes on\n"


def test_both_a_folder_here_and_the_file_of_overleaf_can_stay(
    sample_git_repo: Path, config_dir: Path
) -> None:
    paper = Paper(sample_git_repo, config_dir)
    _in_each_others_place(paper, file_is_mine=False)
    _resolve(paper, "remote")
    paper.sync()
    assert paper.files["part/x.tex"] == b"mine\n" and paper.files["part~theirs"] == b"theirs\n"


def test_update_from_main_can_be_undone_when_a_folder_became_a_file(
    sample_git_repo: Path, config_dir: Path
) -> None:
    (sample_git_repo / "part").mkdir()
    (sample_git_repo / "part" / "x.tex").write_text("old\n", encoding="utf-8")
    git(sample_git_repo, "add", "-A")
    git(sample_git_repo, "commit", "-qm", "start")
    rec = create_worktree(sample_git_repo, "draft")
    folder = sample_git_repo / rec.rel_path
    (folder / "part" / "x.tex").unlink()
    (folder / "part").rmdir()
    (folder / "part").write_text("mine\n", encoding="utf-8")
    git(folder, "add", "-A")
    git(folder, "commit", "-qm", "a file now")
    (sample_git_repo / "part" / "x.tex").write_text("main goes on\n", encoding="utf-8")
    git(sample_git_repo, "commit", "-qam", "edit")
    assert worktree_merge.sync_from_main(sample_git_repo, rec.worktree_id)["status"] == "conflicts"
    assert worktree_merge.abort_worktree_merge(sample_git_repo, rec.worktree_id)["aborted"]
    assert git(folder, "status", "--porcelain") == ""
    assert (folder / "part").read_text(encoding="utf-8") == "mine\n"
    # Git is at work in the worktree: said in words, and the merge can be undone afterwards.
    worktree_merge.sync_from_main(sample_git_repo, rec.worktree_id)
    lock = Path(git(folder, "rev-parse", "--absolute-git-dir")) / "index.lock"
    lock.touch()
    with pytest.raises(WorktreeError, match=r"index\.lock"):
        worktree_merge.abort_worktree_merge(sample_git_repo, rec.worktree_id)
    lock.unlink()
    assert worktree_merge.abort_worktree_merge(sample_git_repo, rec.worktree_id)["aborted"]


def test_conflict_marks_in_a_worktree_do_not_reach_main(
    draft: tuple[Path, str], config_dir: Path
) -> None:
    """BH121: Commit after Update from main took the marks for the author's answer."""
    repo, wid = draft
    folder = repo / ".leafgit" / "worktrees" / "draft"
    (folder / "gone.tex").write_text("base\n", encoding="utf-8")
    (repo / "gone.tex").write_text("base, edited in main\n", encoding="utf-8")
    (repo / "main.tex").write_text("main goes on\n", encoding="utf-8")
    git(folder, "add", "-A")
    git(folder, "commit", "-qm", "both have it")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "main")
    assert worktree_merge.sync_from_main(repo, wid)["status"] == "conflicts"
    (folder / "gone.tex").unlink()  # this one is settled: not wanted
    with pytest.raises(WorktreeError, match=r"conflict markers: main\.tex\. Settle"):
        worktree_merge.commit_worktree(repo, wid, "x")
    with pytest.raises(WorktreeError, match="conflict markers"):
        worktree_merge.merge_to_main(repo, wid, auto_commit=True)
    assert (repo / "main.tex").read_text(encoding="utf-8") == "main goes on\n"
    (folder / "main.tex").write_text("settled\n=======\n", encoding="utf-8")  # an underline
    assert worktree_merge.commit_worktree(repo, wid, "settled")["committed"]
