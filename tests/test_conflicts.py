"""Resolving sync conflicts: real Git repos, the real OverleafClient, a fake `overleaf` binary."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from leafgit import cli_conflicts
from leafgit import conflicts as cf
from leafgit.cli import app
from leafgit.event_bus import EventBus
from leafgit.git_ops import GitError
from leafgit.overleaf_wrapper import OverleafClient, OverleafError
from leafgit.registry import ProjectRegistry
from leafgit.sync_engine import SyncEngine
from leafgit.web.app import create_app

sys.path.insert(0, str(Path(__file__).parent / "qa"))
import sandbox  # noqa: E402

PID = "a" * 24
BASE = "".join(f"line {i}\n" for i in range(1, 13))


class Paper:
    """A registered paper that has been synced once with its fake Overleaf project."""

    def __init__(self, repo: Path, remote: Path, config_dir: Path, files: dict[str, bytes]):
        self.repo, self.remote, self.config_dir = repo, remote, config_dir
        for name, data in files.items():
            self.write(name, data)
            self.write_remote(name, data)
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        ProjectRegistry(config_dir=config_dir).add_project(
            name="paper", local_path=repo, overleaf_id=PID
        )
        report = self.engine().sync_bidirectional(push_github=False)
        assert report.status == "synced", report.message

    def engine(self) -> SyncEngine:
        bus = EventBus(config_dir=self.config_dir)
        return SyncEngine(self.repo, PID, "paper", OverleafClient(), bus)

    def git(self, *args: str, cwd: Path | None = None) -> str:
        done = subprocess.run(
            ["git", *args], cwd=cwd or self.repo, check=True, capture_output=True, text=True
        )
        return done.stdout

    def write(self, name: str, data: bytes | str) -> None:
        _write(self.repo / name, data)

    def write_remote(self, name: str, data: bytes | str) -> None:
        _write(self.remote / name, data)

    def read(self, name: str) -> bytes:
        return (self.repo / name).read_bytes()

    def read_remote(self, name: str) -> bytes:
        return (self.remote / name).read_bytes()

    def state(self) -> tuple[str, str, dict[str, bytes], dict[str, bytes]]:
        def tree(root: Path) -> dict[str, bytes]:
            return {
                p.relative_to(root).as_posix(): p.read_bytes()
                for p in sorted(root.rglob("*"))
                if p.is_file() and not {".git", ".leafgit"} & set(p.relative_to(root).parts)
            }

        head = self.git("rev-parse", "HEAD")
        return head, self.git("status", "--porcelain"), tree(self.repo), tree(self.remote)

    def conflict(self) -> cf.ConflictSet:
        """Sync, expect it to stop, and list what it stopped on."""
        before = self.state()
        report = self.engine().sync_bidirectional(push_github=False)
        assert report.status == "conflict" and report.source == "overleaf", report.message
        assert self.state()[2:] == before[2:]  # nothing touched on either side
        return cf.scan(self.engine())


def _write(path: Path, data: bytes | str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data.encode() if isinstance(data, str) else data)


@pytest.fixture
def fake_overleaf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root, bin_dir = tmp_path / "overleaf", tmp_path / "bin"
    (root / PID).mkdir(parents=True)
    bin_dir.mkdir()
    sandbox._script(bin_dir / "overleaf", sandbox.FAKE_OVERLEAF)
    monkeypatch.setenv("QA_OVERLEAF", str(root))
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return root


@pytest.fixture
def make(sample_git_repo: Path, config_dir: Path, fake_overleaf: Path) -> Any:
    def _make(files: dict[str, bytes] | None = None) -> Paper:
        (sample_git_repo / "refs.bib").unlink()
        (sample_git_repo / "main.tex").unlink()
        files = files or {"main.tex": BASE.encode()}
        return Paper(sample_git_repo, fake_overleaf / PID, config_dir, files)

    return _make


def _edit(text: str, number: int, new: str) -> str:
    return text.replace(f"line {number}\n", f"{new}\n")


def _same_line(paper: Paper) -> cf.ConflictSet:
    """Both sides rewrite line 6; each also changes a line the other does not."""
    paper.write("main.tex", _edit(_edit(BASE, 6, "local words"), 1, "only local"))
    paper.write_remote("main.tex", _edit(_edit(BASE, 6, "overleaf words"), 12, "only overleaf"))
    return paper.conflict()


def _all(found: cf.ConflictSet, take: str) -> dict[str, cf.Choice]:
    return {key: cf.Choice(take=take) for key in found.unit_ids()}


def _apply(paper: Paper, found: cf.ConflictSet, choices: dict[str, cf.Choice]) -> dict[str, Any]:
    return cf.apply(paper.engine(), found.token, choices, found.source, push_github=False)


@pytest.mark.parametrize(
    ("take", "expected"),
    [
        ("local", "local words"),
        ("remote", "overleaf words"),
        ("local-remote", "local words\noverleaf words"),
        ("remote-local", "overleaf words\nlocal words"),
        ("edit", "my own words"),
    ],
)
def test_same_line_on_both_sides_end_to_end(make: Any, take: str, expected: str) -> None:
    paper = make()
    found = _same_line(paper)
    assert [f.path for f in found.files] == ["main.tex"]
    (unit,) = found.files[0].units
    assert (unit.base, unit.local, unit.remote) == (
        b"line 6\n",
        b"local words\n",
        b"overleaf words\n",
    )
    view = cf.describe(found)["files"][0]["segments"][1]
    assert ("local", True) in view["local_words"] and ("words", True) in view["local_words"]

    choice = cf.Choice(take=take, text="my own words" if take == "edit" else None)
    (shown,) = cf.preview(found, {unit.id: choice})
    result = _apply(paper, found, {unit.id: choice})

    want = _edit(_edit(_edit(BASE, 6, expected), 1, "only local"), 12, "only overleaf")
    assert shown["content"] == want
    assert "".join(p["text"] for p in shown["parts"]) == want
    assert result["error"] == "" and result["report"]["status"] == "synced"
    assert paper.read("main.tex").decode() == paper.read_remote("main.tex").decode() == want
    # Nothing is lost: both versions stay reachable as parents of the merge.
    local_side, overleaf_side = paper.git("log", "-1", "--format=%P", result["commit"]).split()
    assert "local words" in paper.git("show", f"{local_side}:main.tex")
    assert "overleaf words" in paper.git("show", f"{overleaf_side}:main.tex")
    assert paper.engine().sync_bidirectional(push_github=False).status == "synced"
    assert cf.scan(paper.engine()).files == []
    assert paper.read("main.tex").decode() == want


def test_several_hunks_are_picked_one_by_one(make: Any) -> None:
    paper = make()
    local = _edit(_edit(BASE, 2, "L2"), 10, "L10")
    remote = _edit(_edit(BASE, 2, "R2"), 10, "R10")
    paper.write("main.tex", local)
    paper.write_remote("main.tex", remote)
    found = paper.conflict()
    first, second = found.files[0].units
    choices = {first.id: cf.Choice(take="local")}
    assert cf.preview(found, choices)[0]["unresolved"] == [second.id]
    with pytest.raises(cf.ConflictError, match="1 conflict"):
        _apply(paper, found, choices)
    assert paper.read("main.tex").decode() == local
    _apply(paper, found, {**choices, second.id: cf.Choice(take="remote")})
    assert paper.read_remote("main.tex").decode() == _edit(_edit(BASE, 2, "L2"), 10, "R10")


def test_choosing_what_was_sent_last_time_still_reaches_overleaf(make: Any) -> None:
    paper = make()
    found = _same_line(paper)
    (unit,) = found.files[0].units
    base_again = {unit.id: cf.Choice(take="edit", text="line 6")}
    _apply(paper, found, base_again)
    assert b"line 6\n" in paper.read_remote("main.tex")


@pytest.mark.parametrize(("take", "survives"), [("local", False), ("remote", True), ("edit", True)])
def test_deleted_here_edited_on_overleaf(make: Any, take: str, survives: bool) -> None:
    paper = make({"main.tex": BASE.encode(), "extra.tex": b"keep\n"})
    (paper.repo / "extra.tex").unlink()
    paper.write_remote("extra.tex", b"edited there\n")
    found = paper.conflict()
    (file,) = found.files
    assert file.kind == "deleted-local" and file.units[0].whole
    choice = cf.Choice(take=take, text="rewritten" if take == "edit" else None)
    (shown,) = cf.preview(found, {file.units[0].id: choice})
    assert shown["deleted"] is not survives
    _apply(paper, found, {file.units[0].id: choice})
    assert (paper.repo / "extra.tex").exists() is survives
    assert (paper.remote / "extra.tex").exists() is survives
    if survives:
        text = b"edited there\n" if take == "remote" else b"rewritten\n"
        assert paper.read("extra.tex") == paper.read_remote("extra.tex") == text


@pytest.mark.parametrize(("take", "survives"), [("local", True), ("remote", False)])
def test_edited_here_deleted_on_overleaf(make: Any, take: str, survives: bool) -> None:
    paper = make({"main.tex": BASE.encode(), "extra.tex": b"keep\n"})
    paper.write("extra.tex", b"edited here\n")
    (paper.remote / "extra.tex").unlink()
    found = paper.conflict()
    assert found.files[0].kind == "deleted-remote"
    _apply(paper, found, _all(found, take))
    assert (paper.repo / "extra.tex").exists() is survives
    assert (paper.remote / "extra.tex").exists() is survives


def test_added_on_both_sides(make: Any) -> None:
    paper = make()
    paper.write("new.tex", b"same\nmine")  # neither ends in a newline
    paper.write_remote("new.tex", b"same\ntheirs")
    found = paper.conflict()
    (file,) = found.files
    assert file.kind == "add-add" and not file.units[0].whole
    view = cf.describe(found)["files"][0]["segments"][-1]
    assert view["base"] == "" and ("mine\n", True) not in view["local_words"]
    assert "mine" in _lgit("conflicts", "show").output
    _apply(paper, found, _all(found, "local"))
    assert paper.read("new.tex") == paper.read_remote("new.tex") == b"same\nmine"


@pytest.mark.parametrize(
    ("take", "text", "want"),
    [
        ("remote", None, b"a\ntheirs"),
        ("local-remote", None, b"a\nmine\ntheirs"),
        ("remote-local", None, b"a\ntheirs\nmine"),
        ("edit", "ours", b"a\nours"),
        ("edit", "", b"a\n"),
    ],
)
def test_a_last_line_without_newline_stays_that_way(
    make: Any, take: str, text: str | None, want: bytes
) -> None:
    paper = make({"main.tex": b"a\nb"})
    paper.write("main.tex", b"a\nmine")
    paper.write_remote("main.tex", b"a\ntheirs")
    found = paper.conflict()
    (unit,) = found.files[0].units
    assert cf.build(found.files[0], {unit.id: cf.Choice(take=take, text=text)}) == want


def test_a_conflict_on_the_last_line_keeps_its_newline(make: Any) -> None:
    paper = make({"main.tex": b"a\nb\n"})
    paper.write("main.tex", b"a\nmine\n")
    paper.write_remote("main.tex", b"a\ntheirs\n")
    found = paper.conflict()
    assert cf.build(found.files[0], _all(found, "local")) == b"a\nmine\n"


def test_crlf_files_stay_crlf(make: Any) -> None:
    paper = make({"main.tex": BASE.replace("\n", "\r\n").encode()})
    paper.write("main.tex", _edit(BASE, 6, "mine").replace("\n", "\r\n"))
    paper.write_remote("main.tex", _edit(BASE, 6, "theirs"))
    found = paper.conflict()
    (unit,) = found.files[0].units
    assert found.files[0].crlf
    assert cf.unit_view(found.files[0], unit)["local"] == "mine\n"
    _apply(paper, found, {unit.id: cf.Choice(take="edit", text="both\r\nand more")})
    want = _edit(BASE, 6, "both\nand more").replace("\n", "\r\n").encode()
    assert paper.read("main.tex") == want


@pytest.mark.parametrize("take", ["local", "remote"])
def test_binary_files_take_one_side(make: Any, take: str) -> None:
    paper = make({"main.tex": BASE.encode(), "fig.png": b"\x89PNG\0base"})
    paper.write("fig.png", b"\x89PNG\0local")
    paper.write_remote("fig.png", b"\x89PNG\0overleaf")
    found = paper.conflict()
    (file,) = found.files
    (unit,) = file.units
    assert file.kind == "binary" and file.binary and not file.crlf
    shown = cf.describe(found)["files"][0]["segments"][0]
    assert shown["local"] is None and shown["local_size"] == len(b"\x89PNG\0local")
    for wrong in ("edit", "local-remote"):
        with pytest.raises(cf.ConflictError):
            _apply(paper, found, {unit.id: cf.Choice(take=wrong, text="x")})
    (preview,) = cf.preview(found, {unit.id: cf.Choice(take=take)})
    assert preview["content"] is None and preview["size"]
    _apply(paper, found, {unit.id: cf.Choice(take=take)})
    want = b"\x89PNG\0local" if take == "local" else b"\x89PNG\0overleaf"
    assert paper.read("fig.png") == paper.read_remote("fig.png") == want


def test_text_that_is_not_utf8_is_decided_whole(make: Any) -> None:
    paper = make({"main.tex": b"caf\xe9\n"})
    paper.write("main.tex", b"caf\xe9 here\n")
    paper.write_remote("main.tex", b"caf\xe9 there\n")
    paper.git("commit", "-qam", "latin1")
    found = cf.scan(paper.engine())  # nothing listed before a sync fetched Overleaf's copy
    assert found.files == []
    found = paper.conflict()
    assert found.files[0].binary


def test_an_edit_needs_its_text(make: Any) -> None:
    paper = make()
    found = _same_line(paper)
    with pytest.raises(cf.ConflictError, match="needs its text"):
        _apply(paper, found, _all(found, "edit"))


def test_nothing_happens_when_overleaf_moved(make: Any) -> None:
    paper = make()
    found = _same_line(paper)
    paper.write_remote("main.tex", _edit(BASE, 6, "newer overleaf words"))
    before = paper.state()
    with pytest.raises(cf.ConflictMoved, match="Overleaf changed"):
        _apply(paper, found, _all(found, "local"))
    assert paper.state()[2:] == before[2:]
    assert paper.git("branch", "--show-current").strip() == "main"
    # The next listing shows the newer text, and applying it works.
    again = cf.scan(paper.engine())
    assert again.files[0].units[0].remote == b"newer overleaf words\n"
    _apply(paper, again, _all(again, "remote"))
    assert b"newer overleaf words" in paper.read("main.tex")


def test_nothing_happens_when_the_paper_moved(make: Any) -> None:
    paper = make()
    found = _same_line(paper)
    paper.write("main.tex", _edit(BASE, 6, "typed after listing"))
    before = paper.state()
    with pytest.raises(cf.ConflictMoved, match="paper or Overleaf changed"):
        _apply(paper, found, _all(found, "local"))
    assert paper.state() == before
    # Uncommitted text is part of "local" and gets a backup commit when applied.
    again = cf.scan(paper.engine())
    assert again.files[0].units[0].local == b"typed after listing\n"
    _apply(paper, again, _all(again, "local"))
    assert "auto-backup (pre-resolve)" in paper.git("log", "--format=%s")


def test_a_sync_that_fails_after_the_merge_keeps_the_resolution(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    paper = make()
    found = _same_line(paper)

    def offline(self: SyncEngine, push_github: bool) -> None:
        raise OverleafError("network down")

    monkeypatch.setattr(SyncEngine, "_sync_rounds", offline)
    result = _apply(paper, found, _all(found, "local"))
    assert result["report"] is None and result["error"] == "network down"
    assert b"local words" in paper.read("main.tex")
    monkeypatch.undo()


def test_no_conflict_and_nothing_to_apply(make: Any) -> None:
    paper = make()
    found = cf.scan(paper.engine())
    assert found.files == [] and found.source == "overleaf"
    with pytest.raises(cf.ConflictError, match="no conflict"):
        _apply(paper, found, {})


def test_states_that_cannot_be_resolved(make: Any, sample_git_repo: Path) -> None:
    paper = make()
    _same_line(paper)
    paper.git("add", "-A")
    paper.git("commit", "-qm", "x", "--allow-empty")
    merge = subprocess.run(
        ["git", "merge", "leafgit/overleaf-remote"], cwd=paper.repo, capture_output=True
    )
    assert merge.returncode != 0
    with pytest.raises(cf.ConflictError, match="half done"):
        cf.scan(paper.engine())
    paper.git("merge", "--abort")
    paper.git("checkout", "-q", "--detach")
    with pytest.raises(cf.ConflictError, match="working branch"):
        cf.scan(paper.engine())
    empty = sample_git_repo.parent / "empty"
    empty.mkdir()
    paper.git("init", "-q", "-b", "main", cwd=empty)
    with pytest.raises(cf.ConflictError, match="no commit"):
        cf.scan(SyncEngine(empty, PID, "e", OverleafClient()))


def _branches(paper: Paper, ours: Any, theirs: Any) -> None:
    """Hand the resolver two histories directly, with no sync in between."""
    paper.git("checkout", "-q", "leafgit/overleaf-remote")
    theirs()
    paper.git("add", "-A")
    paper.git("commit", "-qm", "theirs")
    paper.git("checkout", "-q", "main")
    ours()
    paper.git("add", "-A")
    paper.git("commit", "-qm", "ours")


def test_renamed_on_both_sides(make: Any) -> None:
    paper = make()
    _branches(
        paper,
        lambda: (paper.repo / "main.tex").rename(paper.repo / "mine.tex"),
        lambda: (paper.repo / "main.tex").rename(paper.repo / "theirs.tex"),
    )
    found = cf.scan(paper.engine())
    kinds = {f.path: f.kind for f in found.files}
    assert kinds["main.tex"] == "renamed"
    assert cf.build(found.files[0], {}) is None
    assert cf.preview(found, _all(found, "local"))[0]["deleted"] is True


def test_a_conflicting_link_is_left_to_git(make: Any) -> None:
    paper = make()

    def link(target: str) -> None:
        (paper.repo / "ln").symlink_to(target)

    _branches(paper, lambda: link("one"), lambda: link("two"))
    with pytest.raises(cf.ConflictError, match="link or submodule"):
        cf.scan(paper.engine())


def test_git_failures_are_reported(make: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    paper = make()
    engine = paper.engine()
    with pytest.raises(GitError):
        cf._git(engine, ["cat-file", "blob", "nope"])
    with pytest.raises(GitError):
        cf._merge_tree(engine, "nope", "HEAD")
    real = subprocess.run

    def broken(args: list[str], **kwargs: Any) -> Any:
        if "merge-file" in args:
            return subprocess.CompletedProcess(args, 255, b"", b"")
        if "merge-tree" in args:
            return subprocess.CompletedProcess(args, 1, b"tree\0\0", b"")
        return real(args, **kwargs)

    monkeypatch.setattr(subprocess, "run", broken)
    with pytest.raises(GitError, match="merge-file"):
        cf._split_hunks("a", b"", b"a", b"b")
    with pytest.raises(cf.ConflictError, match="file by file"):
        cf._merge_tree(engine, "HEAD", "HEAD")


def test_a_clean_hunk_merge_that_git_still_flags_is_decided_whole(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    paper = make()
    monkeypatch.setattr(cf, "_split_hunks", lambda *args: [b"clean\n"])
    found = _same_line(paper)
    assert found.files[0].units[0].whole


def test_changed_conflicts_between_check_and_commit(make: Any) -> None:
    paper = make()
    found = _same_line(paper)
    with pytest.raises(cf.ConflictMoved, match="list them again"):
        cf._merge_commit(paper.engine(), found, {})


def test_marker_like_lines_in_the_paper_are_just_text(make: Any) -> None:
    paper = make()
    paper.write("main.tex", _edit(BASE, 6, "<<<<<<< x\n=======\n||||||| y\n>>>>>>> z"))
    paper.write_remote("main.tex", _edit(BASE, 6, "theirs"))
    found = paper.conflict()
    assert found.files[0].units[0].local == b"<<<<<<< x\n=======\n||||||| y\n>>>>>>> z\n"


def test_draft_keeps_choices_for_unchanged_hunks(make: Any) -> None:
    paper = make()
    found = _same_line(paper)
    engine = paper.engine()
    assert cf.load_draft(engine, found) == {}
    cf.save_draft(engine, {**_all(found, "local"), "gone": cf.Choice(take="local")})
    assert cf.load_draft(engine, found) == _all(found, "local")
    (paper.repo / ".leafgit" / "resolve_draft.json").write_text("[]", encoding="utf-8")
    assert cf.load_draft(engine, found) == {}
    cf.save_draft(engine, {})
    assert not (paper.repo / ".leafgit" / "resolve_draft.json").exists()


# GitHub -----------------------------------------------------------------------------


def _github(paper: Paper, tmp_path: Path) -> Path:
    bare, other = tmp_path / "origin.git", tmp_path / "other"
    paper.git("init", "-q", "--bare", "-b", "main", str(bare), cwd=tmp_path)
    paper.git("remote", "add", "origin", str(bare))
    paper.git("push", "-q", "-u", "origin", "main")
    paper.git("clone", "-q", str(bare), str(other), cwd=tmp_path)
    paper.git("config", "user.email", "co@example.com", cwd=other)
    paper.git("config", "user.name", "Co", cwd=other)
    return other


def _push_other(paper: Paper, other: Path, text: str) -> None:
    _write(other / "main.tex", text)
    paper.git("commit", "-qam", "co-author", cwd=other)
    paper.git("push", "-q", cwd=other)


def test_github_conflict_resolves_the_same_way(make: Any, tmp_path: Path) -> None:
    paper = make()
    other = _github(paper, tmp_path)
    _push_other(paper, other, _edit(BASE, 6, "co-author words"))
    paper.write("main.tex", _edit(BASE, 6, "local words"))
    report = paper.engine().sync_bidirectional(push_github=True)
    assert report.status == "conflict" and report.source == "github"
    found = cf.scan(paper.engine())
    assert found.source == "github" and found.other_sources == []

    _push_other(paper, other, _edit(BASE, 6, "later words"))
    with pytest.raises(cf.ConflictMoved, match="GitHub changed"):
        cf.apply(paper.engine(), found.token, _all(found, "local-remote"), "github")
    found = cf.scan(paper.engine(), "github")
    result = cf.apply(paper.engine(), found.token, _all(found, "local-remote"), "github")
    assert result["report"]["status"] == "synced", result
    want = _edit(BASE, 6, "local words\nlater words")
    assert paper.read("main.tex").decode() == paper.read_remote("main.tex").decode() == want
    paper.git("pull", "-q", cwd=other)
    assert (other / "main.tex").read_text() == want


def test_github_and_overleaf_conflicts_are_both_announced(make: Any, tmp_path: Path) -> None:
    paper = make()
    other = _github(paper, tmp_path)
    _same_line(paper)
    _push_other(paper, other, _edit(BASE, 6, "co-author words"))
    paper.git("fetch", "-q", "origin")
    found = cf.scan(paper.engine())
    assert (found.source, found.other_sources) == ("github", ["overleaf"])
    assert cf.scan(paper.engine(), "overleaf").other_sources == ["github"]
    paper.git("remote", "set-url", "origin", str(tmp_path / "gone"))
    with pytest.raises(cf.ConflictError, match="Cannot reach GitHub"):
        cf.apply(paper.engine(), found.token, _all(found, "local"), "github")


# CLI --------------------------------------------------------------------------------


def _lgit(*args: str, input: str | None = None) -> Any:
    result = CliRunner().invoke(app, list(args), input=input)
    if result.exception and not isinstance(result.exception, SystemExit):
        raise result.exception
    return result


@pytest.fixture
def tty(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the resolver see a terminal while CliRunner feeds the answers."""
    fake = type("Sys", (), {})()
    fake.stdin = type("Tty", (), {"isatty": lambda self: True})()
    monkeypatch.setattr(cli_conflicts, "sys", fake)


@pytest.fixture
def no_tty(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = type("Sys", (), {})()
    fake.stdin = type("Pipe", (), {"isatty": lambda self: False})()
    monkeypatch.setattr(cli_conflicts, "sys", fake)


def _editor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str) -> None:
    script = tmp_path / "editor.py"
    script.write_text(
        f"import sys\nfrom pathlib import Path\np = Path(sys.argv[1])\n{body}\n", encoding="utf-8"
    )
    monkeypatch.delenv("VISUAL", raising=False)
    monkeypatch.setenv("EDITOR", f"{sys.executable} {script}")


def _two_files(paper: Paper) -> None:
    paper.write("main.tex", _edit(_edit(BASE, 2, "L2"), 10, "L10"))
    paper.write_remote("main.tex", _edit(_edit(BASE, 2, "R2"), 10, "R10"))
    paper.write("fig.png", b"\0local")
    paper.write_remote("fig.png", b"\0overleaf")
    paper.conflict()


def _three() -> dict[str, bytes]:
    return {"main.tex": BASE.encode(), "fig.png": b"\0base"}


def test_cli_lists_and_shows(make: Any) -> None:
    paper = make(_three())
    assert "No conflict" in _lgit("conflicts").output
    assert "No conflict" in _lgit("conflicts", "show").output
    assert "No conflict" in _lgit("resolve").output
    _two_files(paper)
    listed = _lgit("conflicts").output
    assert "main.tex" in listed and "0/2" in listed and "binary" in listed
    shown = _lgit("conflicts", "show").output
    assert "L10" in shown and "R10" in shown and "line 9" in shown and "base" in shown
    assert "binary, 6 bytes" in shown
    one = _lgit("conflicts", "show", "./main.tex", "--hunk", "2").output
    assert "R10" in one and "R2\n" not in one
    assert _lgit("conflicts", "show", "nope.tex").exit_code == 1
    assert _lgit("conflicts", "show", "--hunk", "1").exit_code == 1
    assert _lgit("conflicts", "show", "main.tex", "--hunk", "9").exit_code == 1
    assert _lgit("conflicts", "--source", "svn").exit_code == 1
    assert _lgit("conflicts", "--project", "nope").exit_code == 1
    assert "No conflict with GitHub" in _lgit("conflicts", "--source", "github", "show").output


def test_cli_shows_long_deleted_and_emptied_versions(make: Any) -> None:
    long = "".join(f"x{i}\n" for i in range(60))
    paper = make({"main.tex": BASE.encode(), "extra.tex": b"keep\n"})
    paper.write("extra.tex", long)
    (paper.remote / "extra.tex").unlink()
    paper.write("main.tex", BASE.replace("line 6\n", ""))
    paper.write_remote("main.tex", _edit(BASE, 6, "theirs"))
    paper.conflict()
    shown = _lgit("conflicts", "show").output
    assert "20 more line(s)" in shown and "(deleted)" in shown and "were removed" in shown
    assert "deleted on Overleaf" in _lgit("conflicts").output


def test_cli_flags_stage_choices_and_apply_after_confirmation(make: Any, tty: None) -> None:
    paper = make(_three())
    _two_files(paper)
    first = _lgit("resolve", "--file", "main.tex", "--hunk", "1", "--local")
    assert "1 chosen, 2 left" in first.output
    assert "chosen: local" in _lgit("conflicts", "show", "main.tex", "--hunk", "1").output
    bulk = _lgit("resolve", "--both")
    assert "take one side for: fig.png" in bulk.output and "1 left" in bulk.output
    before = paper.state()
    declined = _lgit("resolve", "--file", "fig.png", "--overleaf", input="v\nn\n")
    assert "Nothing merged" in declined.output and "=== main.tex" in declined.output
    assert paper.state() == before
    done = _lgit("resolve", "--file", "main.tex", "--both-reversed", input="y\n")
    assert done.exit_code == 0, done.output
    assert "Merged with your choices" in done.output
    assert paper.read("fig.png") == b"\0overleaf"
    assert b"R2\nL2\n" in paper.read_remote("main.tex")
    assert not (paper.repo / ".leafgit" / "resolve_draft.json").exists()


def test_cli_needs_a_terminal_to_apply(make: Any, no_tty: None) -> None:
    paper = make()
    _same_line(paper)
    before = paper.state()
    assert _lgit("resolve").exit_code == 1
    refused = _lgit("resolve", "--overleaf", "--yes")
    assert refused.exit_code == 1 and "needs a terminal" in refused.output
    assert paper.state() == before
    assert "Overleaf" in _lgit("conflicts").output  # the choice stayed
    assert "dropped" in _lgit("resolve", "--reset").output
    assert "0/1" in _lgit("conflicts").output
    assert "1 left" not in _lgit("resolve", "--reset", "--local").output


def test_cli_refuses_flags_that_do_not_fit(make: Any, tmp_path: Path) -> None:
    paper = make(_three())
    _two_files(paper)
    text = tmp_path / "hunk.txt"
    text.write_text("by hand\n", encoding="utf-8")
    for args in (
        ("--local", "--overleaf"),
        ("--github",),
        ("--file", "main.tex"),
        ("--text-file", str(text)),
        ("--text-file", str(text), "--file", "fig.png"),
        ("--text-file", str(tmp_path / "none"), "--file", "main.tex", "--hunk", "1"),
        ("--hunk", "1", "--local"),
        ("--source", "github", "--overleaf"),
    ):
        result = _lgit("resolve", *args)
        want = 0 if args[0] == "--source" or args == ("--github",) else 1
        assert result.exit_code == want, (args, result.output)
    staged = _lgit("resolve", "--text-file", str(text), "--file", "main.tex", "--hunk", "1")
    assert "1 chosen, 2 left" in staged.output


def test_cli_says_which_source_the_conflict_is_with(make: Any, tmp_path: Path) -> None:
    paper = make()
    other = _github(paper, tmp_path)
    _same_line(paper)
    _push_other(paper, other, _edit(BASE, 6, "co-author words"))
    paper.git("fetch", "-q", "origin")
    assert "add --source overleaf" in _lgit("conflicts").output
    assert "add --source overleaf" in _lgit("conflicts", "show").output
    wrong = _lgit("resolve", "--overleaf")
    assert wrong.exit_code == 1 and "with GitHub" in wrong.output


def test_cli_interactive_per_hunk(
    make: Any, tty: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paper = make(_three())
    _two_files(paper)
    _editor(tmp_path, monkeypatch, "p.write_text('typed in the editor\\n')")
    # fig.png first: unknown key, e and b refused for binary, skip, then back and keep local.
    answers = ["?", "e", "b", "s", "p", "l", "e", "o", "y"]
    done = _lgit("resolve", input="\n".join(answers) + "\n")
    assert done.exit_code == 0, done.output
    assert "Type one of the letters" in done.output
    assert paper.read("fig.png") == b"\0local"
    assert paper.read("main.tex").decode() == _edit(
        _edit(BASE, 2, "typed in the editor"), 10, "R10"
    )


def test_cli_quit_resume_and_whole_file_keys(make: Any, tty: None) -> None:
    paper = make(_three())
    _two_files(paper)
    left = _lgit("resolve", input="o\nq\n")
    assert "saved for next time" in left.output
    assert "1/1" in _lgit("conflicts").output
    done = _lgit("resolve", input="O\ny\n")
    assert done.exit_code == 0, done.output
    assert paper.read("main.tex").decode() == _edit(_edit(BASE, 2, "R2"), 10, "R10")


def test_cli_skipped_hunks_stay_open(make: Any, tty: None) -> None:
    paper = make()
    _same_line(paper)
    assert "0 chosen, 1 left" in _lgit("resolve", input="s\n").output


def test_cli_editor_template_and_failures(
    make: Any, tty: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paper = make()
    paper.write("main.tex", b"a\nmine")
    paper.write_remote("main.tex", "theirs\n")
    paper.git("commit", "-qam", "x")
    paper.conflict()
    seen = tmp_path / "seen.txt"
    _editor(tmp_path, monkeypatch, f"Path({str(seen)!r}).write_text(p.read_text())")
    kept = _lgit("resolve", input="e\nq\n")
    assert "markers are still there" in kept.output
    assert "<<<<<<< local\na\nmine\n=======\n" in seen.read_text()
    _editor(tmp_path, monkeypatch, "sys.exit(1)")
    assert "editor failed" in _lgit("resolve", input="e\nq\n").output
    # Edit again what was chosen: the editor opens on that text.
    _editor(
        tmp_path, monkeypatch, f"Path({str(seen)!r}).write_text(p.read_text()); p.write_text('1')"
    )
    _lgit("resolve", input="b\nn\n")
    again = _lgit("resolve", "--reset", input="e\nn\n")
    assert again.exit_code == 0
    _lgit("resolve", "--local", input="n\n")
    choices = cf.load_draft(paper.engine(), cf.scan(paper.engine()))
    assert [c.take for c in choices.values()] == ["local"]


def test_cli_edit_starts_from_the_current_choice(
    make: Any, tty: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paper = make(_three())
    _two_files(paper)
    seen = tmp_path / "seen.txt"
    _editor(tmp_path, monkeypatch, f"Path({str(seen)!r}).write_text(p.read_text())")
    _lgit("resolve", "--file", "main.tex", "--hunk", "1", "--overleaf")
    # Choose fig.png, then step back from the open hunk 2 to hunk 1 and edit it.
    _lgit("resolve", input="l\np\ne\nq\n")
    assert seen.read_text() == "R2\n"
    _lgit("resolve", input="p\ne\nq\n")
    assert seen.read_text() == "R2\n"


def test_cli_reports_what_went_wrong_while_applying(
    make: Any, tty: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    paper = make()
    _same_line(paper)
    paper.write_remote("main.tex", _edit(BASE, 6, "newer"))
    moved = _lgit("resolve", "--local", "--yes")
    assert moved.exit_code == 1 and "Overleaf changed" in moved.output

    report = {"status": "conflict", "message": "Merge conflict again"}
    outcomes = iter(
        [
            {"commit": "abc", "files": [], "report": None, "error": "offline"},
            {"commit": "abc", "files": [], "report": report, "error": ""},
        ]
    )
    monkeypatch.setattr(cf, "apply", lambda *args, **kwargs: next(outcomes))
    failed = _lgit("resolve", "--local", "--yes")
    assert failed.exit_code == 1 and "run `lgit sync`" in failed.output
    again = _lgit("resolve", "--local", "--yes")
    assert again.exit_code == 1 and "Merge conflict again" in again.output


def test_cli_result_view_of_deletions_binaries_and_unchanged_files(make: Any, tty: None) -> None:
    paper = make({"main.tex": BASE.encode(), "extra.tex": b"keep\n", "fig.png": b"\0base"})
    paper.write("extra.tex", b"edited\n")
    (paper.remote / "extra.tex").unlink()
    paper.write("fig.png", b"\0local")
    paper.write_remote("fig.png", b"\0overleaf")
    paper.write("main.tex", _edit(BASE, 6, "mine"))
    paper.write_remote("main.tex", _edit(BASE, 6, "theirs"))
    paper.conflict()
    _lgit("resolve", "--local", input="n\n")
    shown = _lgit("resolve", "--file", "extra.tex", "--overleaf", input="v\nn\n").output
    assert "deleted" in shown and "binary file" in shown and "same as your local" in shown


# Web --------------------------------------------------------------------------------


def test_web_lists_previews_and_applies(make: Any) -> None:
    paper = make()
    client = TestClient(create_app(config_dir=paper.config_dir), base_url="http://127.0.0.1")
    empty = client.get("/api/conflicts").json()
    assert empty["files"] == [] and empty["label"] == "Overleaf"
    found = _same_line(paper)
    data = client.get("/api/conflicts", params={"source": "overleaf"}).json()
    assert data["token"] == found.token
    unit = data["files"][0]["segments"][1]["id"]
    body = {"source": "overleaf", "token": data["token"], "choices": {unit: {"take": "local"}}}
    shown = client.post("/api/conflicts/preview", json=body).json()
    assert "local words" in shown["files"][0]["content"]
    assert client.post("/api/conflicts/apply", json={**body, "choices": {}}).status_code == 400
    stale = {**body, "token": "old"}
    assert client.post("/api/conflicts/preview", json=stale).status_code == 409
    assert client.post("/api/conflicts/apply", json=stale).status_code == 409
    done = client.post("/api/conflicts/apply", json=body)
    assert done.status_code == 200, done.text
    assert b"local words" in paper.read_remote("main.tex")


def test_no_mcp_tool_resolves_conflicts() -> None:
    from leafgit.mcp_server import MCP_TOOL_FUNCTIONS

    named = [name for name in MCP_TOOL_FUNCTIONS if "resolve" in name or "conflict" in name]
    assert named == ["resolve_review_item"]  # a reviewer's comment, not a sync


def test_a_read_that_git_refuses_for_a_moment(make: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    paper = make({"main.tex": BASE.encode()})
    monkeypatch.setattr(cf.time, "sleep", lambda seconds: None)
    real, refusals = SyncEngine._git_with_index, ["fatal: not a valid object name: HEAD"]

    def busy(self: SyncEngine, index: Path, args: list[str]) -> str:
        if refusals:
            raise GitError(refusals.pop())
        return real(self, index, args)

    monkeypatch.setattr(SyncEngine, "_git_with_index", busy)
    assert cf.scan(paper.engine()).files == []
    monkeypatch.undo()
    with pytest.raises(GitError, match="ghost"):  # Git's own reason, not a CalledProcessError
        paper.engine()._git_with_index(paper.repo / "index", ["read-tree", "ghost"])
