"""`/api/scm`, `/api/github`, `/api/vscode` and the modules behind them (gh is faked)."""

from __future__ import annotations

import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from leafgit import github_repo, scm, vsix
from leafgit.git_ops import GitManager
from leafgit.web.app import create_app


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def client(config_dir: Path, sample_git_repo: Path) -> TestClient:
    client = TestClient(create_app(config_dir=config_dir))
    body = {
        "name": "p",
        "local_path": str(sample_git_repo),
        "overleaf_id": "ol",
        "main_tex": "main.tex",
    }
    assert client.post("/api/projects", json=body).status_code == 201
    return client


def test_files_and_file_at_ref(client: TestClient, sample_git_repo: Path) -> None:
    (sample_git_repo / "main.tex").write_text("changed\n", encoding="utf-8")
    assert client.get("/api/scm/files").json()["files"] == ["main.tex", "refs.bib"]
    old = client.get("/api/scm/file", params={"path": "main.tex"}).json()["content"]
    assert "Hello LeafGit" in old
    now = client.get("/api/scm/file", params={"path": "main.tex", "ref": "WORKTREE"})
    assert now.json()["content"] == "changed\n"


@pytest.mark.parametrize(
    "path", ["../x", "/etc/passwd", ".git/config", "a\\b", "sub/../../x", "a\x00b"]
)
def test_paths_outside_the_repo_are_refused(client: TestClient, path: str) -> None:
    for ref in ("HEAD", "WORKTREE"):
        assert client.get("/api/scm/file", params={"path": path, "ref": ref}).status_code == 400


def test_bad_refs_missing_and_binary_files(client: TestClient, sample_git_repo: Path) -> None:
    for ref in ("--output=x", "nope", ""):
        assert client.get("/api/scm/files", params={"ref": ref}).status_code == 400
    assert client.get("/api/scm/file", params={"path": "ghost.tex"}).status_code == 400
    ghost = client.get("/api/scm/file", params={"path": "ghost.tex", "ref": "WORKTREE"})
    assert ghost.status_code == 400
    (sample_git_repo / "bin.dat").write_bytes(b"a\0b")
    git(sample_git_repo, "add", "bin.dat")
    git(sample_git_repo, "commit", "-m", "bin")
    for ref in ("HEAD", "WORKTREE"):
        res = client.get("/api/scm/file", params={"path": "bin.dat", "ref": ref})
        assert res.status_code == 400 and "binary" in res.json()["detail"]


def test_large_files_are_refused(
    client: TestClient, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scm, "MAX_FILE_BYTES", 5)
    for ref in ("HEAD", "WORKTREE"):
        res = client.get("/api/scm/file", params={"path": "main.tex", "ref": ref})
        assert res.status_code == 400


def test_changes_list_every_kind(client: TestClient, sample_git_repo: Path) -> None:
    (sample_git_repo / "main.tex").write_text("x\n", encoding="utf-8")
    (sample_git_repo / "new.tex").write_text("n\n", encoding="utf-8")
    git(sample_git_repo, "add", "new.tex")
    git(sample_git_repo, "mv", "refs.bib", "refs2.bib")
    (sample_git_repo / "loose.txt").write_text("l\n", encoding="utf-8")
    got = {
        c["path"]: (c["status"], c["staged"])
        for c in client.get("/api/scm/changes").json()["changes"]
    }
    assert got["main.tex"] == ("modified", False)
    assert got["new.tex"] == ("added", True)
    assert got["refs2.bib"] == ("renamed", True)
    assert got["loose.txt"] == ("untracked", False)


def test_branches_switch_and_create(client: TestClient, sample_git_repo: Path) -> None:
    git(sample_git_repo, "branch", "side")
    git(sample_git_repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(sample_git_repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    info = client.get("/api/scm/branches").json()
    assert info["current"] == "main" and info["local"] == ["main", "side"]
    assert info["remote"] == ["origin/main"]
    assert client.post("/api/scm/branches/switch", json={"name": "side"}).json() == {
        "current": "side"
    }
    assert client.post("/api/scm/branches", json={"name": "idea"}).status_code == 201
    assert client.get("/api/scm/branches").json()["current"] == "idea"
    for name in ("ghost", "-x", ""):
        assert client.post("/api/scm/branches/switch", json={"name": name}).status_code == 400
    for name in ("-x", "", "a b", "idea"):
        assert client.post("/api/scm/branches", json={"name": name}).status_code == 400
    # Dirty working tree + stash=True stashes uncommitted edits before switching cleanly
    (sample_git_repo / "dirty.txt").write_text("wip\n", encoding="utf-8")
    assert client.get("/api/scm/branches").json()["dirty"] is True
    assert client.post("/api/scm/branches/switch", json={"name": "main", "stash": True}).json() == {
        "current": "main"
    }
    assert client.get("/api/scm/branches").json()["dirty"] is False
    # stash=True on a clean tree is a clean no-op
    assert client.post("/api/scm/branches/switch", json={"name": "side", "stash": True}).json() == {
        "current": "side"
    }


def test_history_and_commit_files(client: TestClient, sample_git_repo: Path) -> None:
    (sample_git_repo / "main.tex").write_text("two\n", encoding="utf-8")
    git(sample_git_repo, "mv", "refs.bib", "refs2.bib")
    (sample_git_repo / "extra.tex").write_text("e\n", encoding="utf-8")
    git(sample_git_repo, "add", "-A")
    git(sample_git_repo, "commit", "-m", "second")
    commits = client.get("/api/scm/history").json()["commits"]
    assert [c["message"] for c in commits] == ["second", "Initial paper commit"]
    only = client.get("/api/scm/history", params={"path": "refs.bib", "limit": 1, "skip": 0})
    assert len(only.json()["commits"]) == 1
    assert client.get("/api/scm/history", params={"skip": -3, "limit": 0}).status_code == 200
    assert client.get("/api/scm/history", params={"path": "../x"}).status_code == 400
    top = client.get("/api/scm/commit", params={"ref": "HEAD"}).json()
    kinds = {f["path"]: f["status"] for f in top["files"]}
    assert kinds == {"main.tex": "modified", "refs2.bib": "renamed", "extra.tex": "added"}
    assert next(f for f in top["files"] if f["status"] == "renamed")["old"] == "refs.bib"
    assert top["parent"]
    root = client.get("/api/scm/commit", params={"ref": commits[-1]["sha"]}).json()
    assert root["parent"] == "" and {f["status"] for f in root["files"]} == {"added"}
    assert client.get("/api/scm/commit", params={"ref": "ghost"}).status_code == 400


def test_commit_files_of_deletion_and_odd_codes(sample_git_repo: Path) -> None:
    git(sample_git_repo, "rm", "refs.bib")
    git(sample_git_repo, "commit", "-m", "rm")
    files = scm.commit_files(GitManager(sample_git_repo), "HEAD")["files"]
    assert files == [{"status": "deleted", "path": "refs.bib"}]
    assert scm.changes.__doc__


FAKE_GH = r"""#!{py}
import json, sys
a = sys.argv[1:]
if "--fail" in open({log!r}).read():
    sys.exit("not logged in\nmore")
open({log!r}, "a").write(json.dumps(a) + "\n")
if a[:2] == ["repo", "view"]:
    print(json.dumps({{"name": "paper", "url": "https://github.com/me/paper"}}))
elif a[:2] in (["issue", "list"], ["pr", "list"]):
    print("[]" if "--state" in a else "x")
elif a[:2] in (["issue", "view"], ["pr", "view"]):
    print("not json" if a[2] == "666" else json.dumps({{"number": int(a[2])}}))
elif a[:2] in (["issue", "create"], ["pr", "create"]):
    print("https://github.com/me/paper/issues/7")
"""


@pytest.fixture
def fake_gh(tmp_path: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    log = tmp_path / "gh.log"
    log.write_text("", encoding="utf-8")
    bin_dir = tmp_path / "ghbin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(FAKE_GH.format(py=sys.executable, log=str(log)), encoding="utf-8")
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{__import__('os').environ['PATH']}")
    git(sample_git_repo, "remote", "add", "origin", "git@github.com:me/paper.git")
    return log


def test_github_routes_use_the_users_gh(client: TestClient, fake_gh: Path) -> None:
    repo = client.get("/api/github/repo").json()
    assert repo["slug"] == "me/paper" and repo["name"] == "paper"
    assert client.get("/api/github/issues").json() == {"issues": []}
    assert client.get("/api/github/pulls", params={"state": "merged"}).json() == {"pulls": []}
    assert client.get("/api/github/issues/3").json() == {"number": 3}
    assert client.get("/api/github/pulls/4").json() == {"number": 4}
    made = client.post("/api/github/issues", json={"title": "Bug", "body": "b"})
    assert made.status_code == 201 and made.json()["url"].endswith("/issues/7")
    pr = {"title": "T", "head": "side", "base": "main"}
    assert client.post("/api/github/pulls", json=pr).status_code == 201
    calls = [json.loads(line) for line in fake_gh.read_text().splitlines()]
    assert all("-R" in c and "me/paper" in c for c in calls if c[0] != "repo")
    assert calls[-1][:2] == ["pr", "create"] and "-H" in calls[-1]


def test_github_refusals(client: TestClient, fake_gh: Path) -> None:
    assert client.get("/api/github/issues", params={"state": "weird"}).status_code == 400
    assert client.get("/api/github/pulls", params={"state": "all"}).status_code == 400
    assert client.post("/api/github/issues", json={"title": " "}).status_code == 400
    assert (
        client.post("/api/github/pulls", json={"title": " ", "head": "a", "base": "b"}).status_code
        == 400
    )
    bad = {"title": "T", "head": "--web", "base": "main"}
    assert client.post("/api/github/pulls", json=bad).status_code == 400
    assert client.get("/api/github/issues/666").status_code == 400  # gh printed no JSON
    fake_gh.write_text("--fail", encoding="utf-8")
    res = client.get("/api/github/repo")
    assert res.status_code == 400 and res.json()["detail"] == "not logged in"


def test_github_needs_a_github_origin(client: TestClient, sample_git_repo: Path) -> None:
    assert client.get("/api/github/repo").status_code == 400  # no origin
    git(sample_git_repo, "remote", "add", "origin", "https://example.com/a/b.git")
    assert client.get("/api/github/repo").status_code == 400
    assert github_repo.repo_slug.__doc__


def test_gh_missing_is_a_message(
    client: TestClient, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    git(sample_git_repo, "remote", "add", "origin", "https://github.com/me/paper")

    real = subprocess.run

    def boom(cmd: list[str], **kwargs: object) -> object:
        if cmd[0] == "gh":
            raise FileNotFoundError("gh")
        return real(cmd, **kwargs)  # type: ignore[call-overload]

    monkeypatch.setattr(github_repo.subprocess, "run", boom)
    res = client.get("/api/github/repo")
    assert res.status_code == 400 and "gh could not run" in res.json()["detail"]


def test_vsix_is_built_from_the_extension_folder(client: TestClient, tmp_path: Path) -> None:
    info = client.get("/api/vscode/info").json()
    assert info["extension_id"] == f"{info['publisher']}.{info['name']}"
    res = client.get("/api/vscode/extension.vsix")
    assert res.status_code == 200 and ".vsix" in res.headers["content-disposition"]
    out = tmp_path / "x.vsix"
    out.write_bytes(res.content)
    with zipfile.ZipFile(out) as z:
        names = set(z.namelist())
        assert {"[Content_Types].xml", "extension.vsixmanifest", "extension/package.json"} <= names
        assert not any("/test/" in n or "node_modules" in n for n in names)
        assert "extension/extension.js" in names


def test_vsix_without_sources(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LEAFGIT_VSCODE_DIR", str(tmp_path / "none"))
    assert client.get("/api/vscode/info").status_code == 404
    assert client.get("/api/vscode/extension.vsix").status_code == 404
    with pytest.raises(vsix.VsixError):
        vsix.build()


def test_branch_switch_interops_with_worktrees_and_cleans_build(
    client: TestClient, sample_git_repo: Path
) -> None:
    from leafgit.worktree_manager import create_worktree
    from leafgit.worktree_registry import WorktreeRegistry

    git(sample_git_repo, "branch", "feature-tex")
    rec = create_worktree(sample_git_repo, "wt-side", activate=True)
    # Create stale build/.aux on primary repo before switching branches
    build = sample_git_repo / "build"
    build.mkdir(exist_ok=True)
    (build / "main.aux").write_text("\\brokenaux\n", encoding="utf-8")

    # Switching to a regular branch deactivates the worktree & cleans stale build/
    res = client.post("/api/scm/branches/switch", json={"name": "feature-tex"})
    assert res.status_code == 200 and res.json() == {"current": "feature-tex"}
    assert WorktreeRegistry(sample_git_repo).active() is None
    assert not (build / "main.aux").exists()

    # Switching again when worktree is already inactive (active() is None) works cleanly
    assert client.post("/api/scm/branches/switch", json={"name": "main"}).json() == {
        "current": "main"
    }

    # Switching to a worktree's branch activates that worktree instead of failing git checkout
    res_wt = client.post("/api/scm/branches/switch", json={"name": rec.branch})
    assert res_wt.status_code == 200 and res_wt.json() == {"current": rec.branch}
    active = WorktreeRegistry(sample_git_repo).active()
    assert active is not None and active.worktree_id == rec.worktree_id
