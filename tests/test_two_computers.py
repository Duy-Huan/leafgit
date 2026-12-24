"""One paper on two computers: GitHub carries the paper and the last synced Overleaf state."""

import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from leafgit import manifest
from leafgit.cli import app
from leafgit.event_bus import EventBus
from leafgit.git_ops import GitError
from leafgit.overleaf_wrapper import OverleafClient
from leafgit.registry import ProjectRegistry
from leafgit.sync_engine import SyncEngine
from leafgit.web.app import create_app


class Overleaf:
    """One project, shared by both computers; a mirroring pull like the real one."""

    def __init__(self, files: dict[str, str]) -> None:
        self.files = files
        self.client = MagicMock(spec=OverleafClient)
        self.client.pull.side_effect = self.pull
        self.client.push.side_effect = self.push
        self.client.list_files.side_effect = self.listing
        self.client._run.side_effect = self.delete
        self.client.stale = self.client.skipped = self.client.too_large = []

    def pull(self, project_id: str, dest: Path, mirror: bool = True) -> list[str]:
        for path in dest.glob("*.tex"):
            if path.name not in self.files:
                path.unlink()
        for rel, text in self.files.items():
            (dest / rel).write_text(text, encoding="utf-8")
        return sorted(self.files)

    def push(self, project_id: str, src: Path, files: list[str], **_: object) -> list[str]:
        for rel in files:
            self.files[rel] = (src / rel).read_text(encoding="utf-8")
        return files

    def listing(self, project_id: str) -> list[dict[str, str]]:
        return [{"id": rel, "path": rel, "type": "doc"} for rel in self.files]

    def delete(self, args: list[str]) -> str:
        for rel in [r for r in self.files if r in args]:
            del self.files[rel]
        return ""


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True
    )
    return done.stdout.strip()


@pytest.fixture(autouse=True)
def _identity(monkeypatch: pytest.MonkeyPatch) -> None:
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "Researcher")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "r@example.com")


def engine(repo: Path, overleaf: Overleaf, config: Path, project: str = "ol1") -> SyncEngine:
    return SyncEngine(repo, project, "p", overleaf.client, EventBus(config_dir=config))


@pytest.fixture
def first(tmp_path: Path, sample_git_repo: Path, config_dir: Path) -> tuple[Overleaf, Path, Path]:
    """Computer A synced the paper to GitHub and Overleaf."""
    bare = tmp_path / "github.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    (sample_git_repo / "old.tex").write_text("old section\n", encoding="utf-8")
    git(sample_git_repo, "add", "old.tex")
    git(sample_git_repo, "commit", "-qm", "old")
    git(sample_git_repo, "remote", "add", "origin", str(bare))
    git(sample_git_repo, "push", "-q", "-u", "origin", "main")
    overleaf = Overleaf(
        {p.name: p.read_text(encoding="utf-8") for p in sample_git_repo.glob("*.tex")}
    )
    assert engine(sample_git_repo, overleaf, config_dir).sync_bidirectional().status == "synced"
    return overleaf, sample_git_repo, bare


def test_second_computer_merges_from_the_shared_base(
    first: tuple[Overleaf, Path, Path], tmp_path: Path
) -> None:
    overleaf, repo_a, bare = first
    assert git(bare, "rev-parse", "refs/leafgit/overleaf/ol1")
    overleaf.files["main.tex"] += "% a co-author, on Overleaf\n"

    repo_b = tmp_path / "laptop"
    git(tmp_path, "clone", "-q", str(bare), str(repo_b))
    report = engine(repo_b, overleaf, tmp_path / "config_b").sync_bidirectional()

    assert report.status == "synced", report.message
    assert "% a co-author" in (repo_b / "main.tex").read_text(encoding="utf-8")


def test_a_deletion_is_not_undone_by_the_other_computer(
    first: tuple[Overleaf, Path, Path], tmp_path: Path, config_dir: Path
) -> None:
    overleaf, repo_a, bare = first
    repo_b = tmp_path / "laptop"
    git(tmp_path, "clone", "-q", str(bare), str(repo_b))
    on_b = engine(repo_b, overleaf, tmp_path / "config_b")
    (repo_b / "old.tex").unlink()
    git(repo_b, "commit", "-qam", "drop the old section")
    assert on_b.sync_bidirectional().status == "synced"
    assert "old.tex" not in overleaf.files

    assert engine(repo_a, overleaf, config_dir).sync_bidirectional().status == "synced"
    assert not (repo_a / "old.tex").exists() and "old.tex" not in overleaf.files


def test_a_base_that_does_not_lead_on_is_left_alone(
    first: tuple[Overleaf, Path, Path], config_dir: Path
) -> None:
    overleaf, repo, bare = first
    mine = git(repo, "commit-tree", "HEAD^{tree}", "-m", "unrelated")
    git(repo, "branch", "-f", "leafgit/overleaf-remote", mine)
    engine(repo, overleaf, config_dir)._adopt_shared_base()
    assert git(repo, "rev-parse", "leafgit/overleaf-remote") == mine


def test_an_id_that_cannot_be_a_ref_is_not_used(
    first: tuple[Overleaf, Path, Path], config_dir: Path
) -> None:
    overleaf, repo, bare = first
    odd = engine(repo, overleaf, config_dir, project="../x")
    odd._adopt_shared_base()
    odd._share_base()
    assert git(bare, "for-each-ref", "refs/leafgit").endswith("refs/leafgit/overleaf/ol1")


def test_pull_brings_the_other_computers_commits(
    first: tuple[Overleaf, Path, Path], tmp_path: Path, config_dir: Path
) -> None:
    overleaf, repo_a, bare = first
    repo_b = tmp_path / "laptop"
    git(tmp_path, "clone", "-q", str(bare), str(repo_b))
    on_b = engine(repo_b, overleaf, tmp_path / "config_b")
    assert on_b.pull_github().message == "Already up to date."

    (repo_a / "refs.bib").write_text("@misc{a, title={A}}\n", encoding="utf-8")
    git(repo_a, "commit", "-qam", "a reference")
    git(repo_a, "push", "-q")
    (repo_b / "notes.tex").write_text("not committed yet\n", encoding="utf-8")

    report = on_b.pull_github()
    assert report.status == "synced" and report.message == "Pulled 1 commit(s) from GitHub."
    assert "misc{a" in (repo_b / "refs.bib").read_text(encoding="utf-8")
    assert (repo_b / "notes.tex").is_file()


def test_pull_stops_at_a_conflict(first: tuple[Overleaf, Path, Path], tmp_path: Path) -> None:
    overleaf, repo_a, bare = first
    repo_b = tmp_path / "laptop"
    git(tmp_path, "clone", "-q", str(bare), str(repo_b))
    for repo, text in ((repo_a, "from the PC\n"), (repo_b, "from the laptop\n")):
        (repo / "old.tex").write_text(text, encoding="utf-8")
        git(repo, "commit", "-qam", text.strip())
    git(repo_a, "push", "-q")

    report = engine(repo_b, overleaf, tmp_path / "config_b").pull_github()
    assert report.status == "conflict" and report.conflicts == ["old.tex"]
    assert (repo_b / "old.tex").read_text(encoding="utf-8") == "from the laptop\n"


def test_pull_commits_what_is_not_committed_first(
    first: tuple[Overleaf, Path, Path], tmp_path: Path
) -> None:
    overleaf, repo_a, bare = first
    repo_b = tmp_path / "laptop"
    git(tmp_path, "clone", "-q", str(bare), str(repo_b))
    (repo_a / "old.tex").write_text("from the PC\n", encoding="utf-8")
    git(repo_a, "commit", "-qam", "PC")
    git(repo_a, "push", "-q")
    (repo_b / "old.tex").write_text("still being written\n", encoding="utf-8")

    report = engine(repo_b, overleaf, tmp_path / "config_b").pull_github()
    assert report.status == "conflict" and report.conflicts == ["old.tex"]
    assert git(repo_b, "show", "HEAD:old.tex") == "still being written"
    assert (repo_b / "old.tex").read_text(encoding="utf-8") == "still being written\n"


def test_pull_needs_github_and_a_work_branch(
    first: tuple[Overleaf, Path, Path], config_dir: Path
) -> None:
    overleaf, repo, bare = first
    git(repo, "checkout", "-q", "leafgit/overleaf-remote")
    with pytest.raises(GitError, match="working branch"):
        engine(repo, overleaf, config_dir).pull_github()
    git(repo, "checkout", "-q", "main")
    git(repo, "remote", "remove", "origin")
    with pytest.raises(GitError, match="Cannot pull"):
        engine(repo, overleaf, config_dir).pull_github()


def test_web_and_cli_pull(
    first: tuple[Overleaf, Path, Path], config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    overleaf, repo, bare = first
    ProjectRegistry(config_dir).add_project("p", repo, "ol1")
    monkeypatch.setattr("leafgit.web.app.OverleafClient", lambda: overleaf.client)
    monkeypatch.setattr("leafgit.cli.OverleafClient", lambda: overleaf.client)
    client = TestClient(create_app(config_dir))
    assert client.post("/api/git/fetch").json() == {"reached": True, "behind": 0}
    assert client.post("/api/git/pull").json()["message"] == "Already up to date."
    done = CliRunner().invoke(app, ["git", "pull", "-p", "p"])
    assert done.exit_code == 0 and "Already up to date." in done.output

    other = repo.parent / "other"
    git(repo.parent, "clone", "-q", str(bare), str(other))
    (other / "old.tex").write_text("theirs\n", encoding="utf-8")
    git(other, "commit", "-qam", "theirs")
    git(other, "push", "-q")
    (repo / "old.tex").write_text("mine\n", encoding="utf-8")
    done = CliRunner().invoke(app, ["git", "pull", "-p", "p"])
    assert done.exit_code == 1 and "old.tex" in done.output


def test_the_repository_says_which_settings_it_wants(
    first: tuple[Overleaf, Path, Path], config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    overleaf, repo, bare = first
    registry = ProjectRegistry(config_dir)
    registry.add_project("p", repo, "local_only")
    manifest.record(registry.get_project("p"))
    client = TestClient(create_app(config_dir))
    assert client.get("/api/project/config").json() == {"differences": [], "error": ""}
    run = CliRunner()
    assert "matches" in run.invoke(app, ["project", "config", "-p", "p"]).output

    registry.update_project("p", language="vi")  # this computer now disagrees with the file
    found = client.get("/api/project/config").json()["differences"]
    assert [d["field"] for d in found] == ["language"]
    shown = run.invoke(app, ["project", "config", "-p", "p"])
    assert "--apply or --keep" in shown.output
    both = run.invoke(app, ["project", "config", "-p", "p", "--apply", "--keep"])
    assert both.exit_code == 1
    refused = run.invoke(app, ["project", "config", "-p", "p", "--apply"])
    assert refused.exit_code == 1 and "terminal" in refused.output  # an agent cannot choose

    monkeypatch.setattr("leafgit.cli._require_person", lambda: None)
    no = run.invoke(app, ["project", "config", "-p", "p", "--apply"], input="n\n")
    assert no.exit_code == 1 and registry.get_project("p").language == "vi"
    yes = run.invoke(app, ["project", "config", "-p", "p", "--apply"], input="y\n")
    assert "Applied" in yes.output
    assert ProjectRegistry(config_dir).get_project("p").language == "en"

    ProjectRegistry(config_dir).update_project("p", language="vi")
    kept = run.invoke(app, ["project", "config", "-p", "p", "--keep"], input="y\n")
    assert "Kept" in kept.output and manifest.differences(registry.get_project("p")) == []

    ProjectRegistry(config_dir).update_project("p", language="en")
    assert client.post("/api/project/config", json={"action": "apply"}).json()["differences"] == []
    ProjectRegistry(config_dir).update_project("p", language="en")
    assert client.post("/api/project/config", json={"action": "keep"}).status_code == 200

    (repo / manifest.MANIFEST).write_text("name: [", encoding="utf-8")
    assert client.get("/api/project/config").json()["error"]
    (repo / manifest.MANIFEST).unlink()
    assert client.post("/api/project/config", json={"action": "apply"}).status_code == 400
