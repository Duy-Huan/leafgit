"""Versions of a paper as tags, shared with GitHub (a bare repository stands in)."""

import subprocess
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from leafgit import versions
from leafgit.cli import app
from leafgit.registry import ProjectConfig, ProjectRegistry
from leafgit.web.app import create_app


class Terminal:
    def isatty(self) -> bool:
        return True


def broken(_: Path) -> None:
    raise OSError("no disk")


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


@pytest.fixture
def paper(sample_git_repo: Path, config_dir: Path) -> ProjectConfig:
    registry = ProjectRegistry(config_dir)
    registry.add_project("paper", sample_git_repo, "local_only")
    return registry.get_project("paper")


@pytest.fixture
def github(paper: ProjectConfig, tmp_path: Path) -> Path:
    bare = tmp_path / "github.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    git(paper.path, "remote", "add", "origin", str(bare))
    git(paper.path, "push", "-q", "-u", "origin", "main")
    return bare


def write(repo: Path, rel: str, text: str) -> None:
    (repo / rel).parent.mkdir(parents=True, exist_ok=True)
    (repo / rel).write_text(text, encoding="utf-8")


def test_a_version_without_github(paper: ProjectConfig) -> None:
    done = versions.create(paper, "v1.0")
    assert done == {"name": "v1.0", "pushed": False, "error": "", "tracked_pdfs": []}
    [found] = versions.listing(paper.path)
    assert (found["name"], found["message"], found["state"]) == ("v1.0", "v1.0", "local")
    with pytest.raises(versions.VersionError, match="never moved"):
        versions.create(paper, "v1.0")
    for bad in ("../x", "-x", "a b", "x.lock", "a..b", "x."):
        with pytest.raises(versions.VersionError, match="letters"):
            versions.create(paper, bad)
    git(paper.path, "checkout", "-q", "--detach")
    with pytest.raises(versions.VersionError, match="working branch"):
        versions.create(paper, "v2")


def test_shared_differing_and_only_on_github(paper: ProjectConfig, github: Path) -> None:
    write(paper.path, "new.tex", "open work\n")
    done = versions.create(paper, "submitted", "Sent to the journal")
    assert done["pushed"] and git(github, "show", "submitted:new.tex") == "open work"
    git(github, "tag", "from-the-other-computer", "main")
    states = {v["name"]: v["state"] for v in versions.listing(paper.path)}
    assert states == {"submitted": "shared", "from-the-other-computer": "github"}
    versions.fetch(paper.path)
    assert git(paper.path, "tag", "-l", "from-the-other-computer")

    git(github, "tag", "-f", "submitted", "main~0")  # moved by hand on GitHub
    git(github, "tag", "-f", "-a", "submitted", "-m", "moved", "main")
    versions.fetch(paper.path)  # the local one stays
    states = {v["name"]: v["state"] for v in versions.listing(paper.path)}
    assert states["submitted"] == "differs"

    git(paper.path, "remote", "set-url", "origin", str(github) + "-gone")
    assert {v["state"] for v in versions.listing(paper.path)} == {"unknown"}
    with pytest.raises(versions.VersionError, match="Cannot read GitHub"):
        versions.fetch(paper.path)
    refused = versions.create(paper, "v3")
    assert not refused["pushed"] and refused["error"]


def test_going_back_is_a_new_commit(paper: ProjectConfig) -> None:
    write(paper.path, "old.tex", "kept in v1\n")
    write(paper.path, ".config/leafgit.yaml", "name: paper\n")
    versions.create(paper, "v1")
    with pytest.raises(versions.VersionError, match="already as in"):
        versions.restore(paper.path, "v1")
    (paper.path / "old.tex").unlink()
    write(paper.path, "later.tex", "added after\n")
    write(paper.path, ".config/leafgit.yaml", "name: renamed\n")
    write(paper.path, "main.tex", "changed\n")

    assert {(c["change"], c["path"]) for c in versions.changes(paper.path, "v1")} >= {
        ("added back", "old.tex")
    }
    head = git(paper.path, "rev-parse", "HEAD")
    done = {c["path"]: c["change"] for c in versions.restore(paper.path, "v1")}
    assert done == {"old.tex": "added back", "later.tex": "deleted", "main.tex": "changed"}
    assert (paper.path / "old.tex").is_file() and not (paper.path / "later.tex").exists()
    assert (paper.path / ".config/leafgit.yaml").read_text() == "name: renamed\n"
    assert git(paper.path, "log", "-1", "--format=%s") == "restore: version v1"
    assert git(paper.path, "merge-base", "--is-ancestor", head, "HEAD") == ""
    with pytest.raises(versions.VersionError, match="no version"):
        versions.changes(paper.path, "v9")


def test_release_carries_two_zips_and_no_pdf(
    paper: ProjectConfig, github: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(paper.path, "main.pdf", "compiled")
    write(paper.path, "others/data.csv", "1\n")
    git(paper.path, "add", "-f", "main.pdf", "others/data.csv")
    git(paper.path, "commit", "-qm", "files")
    versions.create(paper, "v1", "first")
    assert versions.tracked_pdfs(paper.path, paper.main_tex) == ["main.pdf"]

    packed: dict[str, list[str]] = {}
    asked: list[list[str]] = []

    def gh(args: list[str]) -> str:
        asked.append(args)
        for item in args:
            if item.endswith(".zip"):
                with zipfile.ZipFile(item) as zf:
                    packed[Path(item).name] = sorted(zf.namelist())
        return "https://github.com/me/paper/releases/tag/v1\n"

    monkeypatch.setattr(versions, "run_gh", gh)
    monkeypatch.setattr(versions, "repo_slug", lambda _: "me/paper")
    assert versions.release(paper, "v1").endswith("/v1")
    whole, upload = packed["paper-leafgit.zip"], packed["paper-overleaf.zip"]
    assert "paper/main.tex" in whole and "paper/others/data.csv" in whole
    assert "paper/main.pdf" not in whole
    assert "main.tex" in upload and "others/data.csv" not in upload and "main.pdf" not in upload
    assert asked[0][:3] == ["release", "create", "v1"] and "--verify-tag" in asked[0]
    assert asked[0][-1] == "first"

    git(paper.path, "tag", "unshared")
    with pytest.raises(versions.VersionError, match="Share"):
        versions.release(paper, "unshared")


def test_a_hanging_github_is_given_up(
    paper: ProjectConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    def slow(*args: object, **kwargs: object) -> None:
        raise subprocess.TimeoutExpired("git", 1)

    git(paper.path, "remote", "add", "origin", str(paper.path))
    monkeypatch.setattr(versions.subprocess, "run", slow)
    with pytest.raises(versions.VersionError, match="too long"):
        versions._remote_git(versions.GitManager(paper.path), "ls-remote")


def run(*args: str, **kwargs: object):  # type: ignore[no-untyped-def]
    return CliRunner().invoke(app, ["version", *args], **kwargs)


def test_cli(paper: ProjectConfig, github: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert "No versions yet" in run("list").output
    assert "and pushed it" in run("create", "v0").output
    write(paper.path, "main.pdf", "compiled")
    git(paper.path, "add", "-f", "main.pdf")
    out = run("create", "v1", "-m", "first")
    assert "and pushed it" in out.output and "main.pdf" in out.output
    assert "[shared]" in run("list").output
    assert "Fetched" in run("fetch").output
    assert run("create", "v1").exit_code == 1
    assert run("restore", "v1").output.count("new commit") == 0  # nothing to change
    write(paper.path, "main.tex", "changed\n")
    refused = run("restore", "v1")
    assert refused.exit_code == 1 and "terminal" in refused.output
    assert run("release", "v1").exit_code == 1

    monkeypatch.setattr("leafgit.cli_versions.sys", SimpleNamespace(stdin=Terminal()))
    assert run("restore", "v1", input="n\n").exit_code == 1
    done = run("restore", "v1", input="y\n")
    assert done.exit_code == 0 and "changed: main.tex" in done.output
    monkeypatch.setattr(versions, "run_gh", lambda args: "https://x/releases/tag/v1")
    monkeypatch.setattr(versions, "repo_slug", lambda _: "me/paper")
    assert "releases/tag" in run("release", "v1", input="y\n").output
    both = run("create", "v2", "--release", input="y\n")
    assert both.exit_code == 0 and "releases/tag" in both.output

    git(paper.path, "remote", "set-url", "origin", str(github) + "-gone")
    assert "push failed" in run("create", "v3").output
    assert run("fetch").exit_code == 1
    assert run("release", "v1", input="y\n").exit_code == 1
    assert run("list", "-p", "ghost").exit_code == 1
    monkeypatch.setattr(versions, "listing", broken)
    assert run("list").exit_code == 1


def test_web(
    paper: ProjectConfig, github: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = TestClient(create_app(config_dir))
    made = client.post("/api/versions", json={"name": "v1", "message": "first"})
    assert made.status_code == 201 and made.json()["pushed"]
    assert client.post("/api/versions", json={"name": "v1"}).status_code == 400
    assert client.get("/api/versions").json()["versions"][0]["state"] == "shared"
    assert client.post("/api/versions/fetch").json()["versions"]
    write(paper.path, "main.tex", "changed\n")
    changed = client.get("/api/versions/v1/changes").json()["changes"]
    assert changed == [{"change": "changed", "path": "main.tex"}]
    assert client.post("/api/versions/v1/restore").json()["changes"] == changed
    monkeypatch.setattr(versions, "run_gh", lambda args: "https://x/releases/tag/v1")
    monkeypatch.setattr(versions, "repo_slug", lambda _: "me/paper")
    assert client.post("/api/versions/v1/release").json()["url"].endswith("v1")
