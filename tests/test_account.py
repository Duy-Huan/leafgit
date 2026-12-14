"""GitHub as the account: a private repository shared by two computers, with a fake `gh`."""

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from leafgit import account, cli_account
from leafgit.cli import app
from leafgit.github_repo import GitHubError
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app


def git(path: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=path, check=True, capture_output=True, text=True)
    return done.stdout.strip()


class FakeGitHub:
    """One account whose repositories are bare folders."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.visibility: dict[str, str] = {}
        self.created: list[list[str]] = []

    def run(self, args: list[str]) -> str:
        if args[:2] == ["repo", "create"]:
            self.created.append(args)
            self.visibility[args[2]] = "PRIVATE"
            bare = self.root / args[2]
            subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
        elif args[:2] == ["repo", "clone"]:
            subprocess.run(["git", "clone", "-q", str(self.root / args[2]), args[3]], check=True)
        return ""

    def view(self, args: list[str]) -> dict[str, str]:
        if args[2] not in self.visibility:
            raise GitHubError("no such repository")
        return {"visibility": self.visibility[args[2]]}


class FakeAuth:
    user: str | None = "me"

    def __init__(self, config_dir: Path) -> None:
        pass

    def _detect_gh_cli_user(self) -> str | None:
        return FakeAuth.user

    def adopt_gh_login(self) -> str:
        return "me"


@pytest.fixture
def github(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeGitHub:
    fake = FakeGitHub(tmp_path / "github")
    monkeypatch.setattr(account, "run_gh", fake.run)
    monkeypatch.setattr(account, "run_gh_json", fake.view)
    monkeypatch.setattr(account, "AuthManager", FakeAuth)
    monkeypatch.setattr(FakeAuth, "user", "me")
    return fake


def computer(tmp_path: Path, name: str, paper: str = "", repo: str = "") -> Path:
    config = tmp_path / name
    config.mkdir()
    if paper:
        folder = tmp_path / f"{name}-{paper}"
        folder.mkdir()
        git(folder, "init", "-q")
        (folder / "main.tex").write_text("x")
        if repo:
            git(folder, "remote", "add", "origin", f"https://github.com/{repo}.git")
        ProjectRegistry(config).add_project(paper, folder, "")
    return config


def template(config: Path, name: str, text: str) -> Path:
    folder = config / "templates" / name
    (folder / "sections").mkdir(parents=True)
    (folder / "main.tex").write_text(text)
    (folder / "sections" / "a.tex").write_text("a")
    (folder / ".env").write_text("SECRET=1")
    return folder


def test_two_computers_share_papers_and_templates(tmp_path: Path, github: FakeGitHub) -> None:
    pc = computer(tmp_path, "pc", "thesis", "me/thesis")
    template(pc, "lab", "from the pc")
    (pc / "templates" / "empty").mkdir()
    assert account.status(pc) == {"repo": "", "linked": False}
    with pytest.raises(account.AccountError, match="setup"):
        account.sync(pc)

    assert account.setup(pc) == "me/leafgit-config"
    assert github.created == [["repo", "create", "me/leafgit-config", "--private"]]
    first = account.sync(pc)
    assert first["projects"] == [{"name": "thesis", "github": "me/thesis", "here": True}]
    assert first["templates"]["sent"] == ["lab"]
    assert not account.sync(pc)["templates"]["differ"]

    laptop = computer(tmp_path, "laptop", "local", "")
    account.setup(laptop)
    assert len(github.created) == 1
    got = account.sync(laptop)
    assert got["projects"] == [{"name": "thesis", "github": "me/thesis", "here": False}]
    assert got["templates"]["received"] == ["lab"]
    assert (laptop / "templates/lab/sections/a.tex").read_text() == "a"
    assert not (laptop / "templates/lab/.env").exists()
    shared = github.root / "me/leafgit-config"
    names = git(shared, "ls-tree", "-r", "--name-only", "main")
    assert ".env" not in names and "projects.yaml" in names

    (laptop / "templates/lab/main.tex").write_text("changed on the laptop")
    again = account.sync(laptop)
    assert again["templates"]["differ"] == ["lab"]
    assert (laptop / "templates/lab/main.tex").read_text() == "changed on the laptop"
    assert git(shared, "show", "main:templates/lab/main.tex") == "from the pc"

    account.forget(laptop)
    assert not account.linked(laptop) and not (laptop / "account").exists()


def test_only_a_private_repository(tmp_path: Path, github: FakeGitHub) -> None:
    pc = computer(tmp_path, "pc")
    github.visibility["me/leafgit-config"] = "PUBLIC"
    with pytest.raises(account.AccountError, match="not private"):
        account.setup(pc)
    assert not account.linked(pc)

    github.visibility.clear()
    account.setup(pc)
    github.visibility["me/leafgit-config"] = "PUBLIC"
    with pytest.raises(account.AccountError, match="not private"):
        account.sync(pc)
    FakeAuth.user = None
    with pytest.raises(account.AccountError, match="not signed in"):
        account.sync(pc)


def test_what_the_account_holds_is_not_trusted(
    tmp_path: Path, github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    pc = computer(tmp_path, "pc", "mine", "")
    account.setup(pc)
    seed = tmp_path / "seed"
    subprocess.run(
        ["git", "clone", "-q", str(github.root / "me/leafgit-config"), str(seed)], check=True
    )
    listing = {
        "../out": {"github": "me/a"},
        "bad": {"github": "--upload-pack=x/y"},
        "worse": {"github": "no-slash"},
        "fine": {"github": "me/fine"},
    }
    (seed / "projects.yaml").write_text(yaml.safe_dump({"projects": listing}))
    (seed / "templates" / "linked").mkdir(parents=True)
    (seed / "templates" / "linked" / "main.tex").symlink_to("/etc/hostname")
    (seed / "templates" / ".hidden").mkdir()
    (seed / "templates" / ".hidden" / "x").write_text("x")
    template(pc, "big", "x" * 20)
    monkeypatch.setattr(account, "MAX_FILE", 400)
    template(pc, "huge", "x" * 500)
    git(seed, "add", "-A")
    git(seed, "commit", "-qm", "seed")
    git(seed, "push", "-q", "origin", "HEAD:main")

    done = account.sync(pc)
    assert [p["name"] for p in done["projects"]] == ["fine"]
    assert done["templates"]["left_out"] == ["huge", "linked"]
    assert not (pc / "templates" / "linked").exists()
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("content", ["- a list\n", ": [", "projects: {a: 1}\n"])
def test_a_broken_list_stops_the_sync(tmp_path: Path, github: FakeGitHub, content: str) -> None:
    pc = computer(tmp_path, "pc")
    account.setup(pc)
    account.sync(pc)
    seed = tmp_path / "seed"
    subprocess.run(
        ["git", "clone", "-q", str(github.root / "me/leafgit-config"), str(seed)], check=True
    )
    (seed / "projects.yaml").write_text(content)
    git(seed, "commit", "-qam", "broken")
    git(seed, "push", "-q", "origin", "HEAD:main")
    with pytest.raises(account.AccountError, match="cannot be read"):
        account.sync(pc)


def test_links_in_the_repository_are_refused(tmp_path: Path, github: FakeGitHub) -> None:
    pc = computer(tmp_path, "pc")
    account.setup(pc)
    seed = tmp_path / "seed"
    subprocess.run(
        ["git", "clone", "-q", str(github.root / "me/leafgit-config"), str(seed)], check=True
    )
    (seed / "projects.yaml").symlink_to("/etc/hostname")
    git(seed, "add", "-A")
    git(seed, "commit", "-qm", "link")
    git(seed, "push", "-q", "origin", "HEAD:main")
    with pytest.raises(account.AccountError, match="not usable"):
        account.sync(pc)
    (seed / "projects.yaml").unlink()
    (seed / "templates").symlink_to("/etc")
    git(seed, "add", "-A")
    git(seed, "commit", "-qm", "link")
    git(seed, "push", "-q", "origin", "HEAD:main")
    with pytest.raises(account.AccountError, match="templates"):
        account.sync(pc)


def test_github_unreachable_or_refusing(tmp_path: Path, github: FakeGitHub) -> None:
    pc = computer(tmp_path, "pc")
    account.setup(pc)
    account.sync(pc)
    bare = github.root / "me/leafgit-config"
    hook = bare / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    template(pc, "lab", "x")
    with pytest.raises(account.AccountError, match="Cannot write"):
        account.sync(pc)
    bare.rename(bare.with_name("gone"))
    with pytest.raises(account.AccountError, match="Cannot read"):
        account.sync(pc)


def test_cli(tmp_path: Path, github: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> None:
    pc = computer(tmp_path, "pc", "thesis", "me/thesis")
    monkeypatch.setenv("LEAFGIT_CONFIG_DIR", str(pc))
    run = CliRunner().invoke
    assert "No account" in run(app, ["account", "status"]).output
    assert "terminal" in run(app, ["account", "setup"]).output
    assert run(app, ["account", "sync"]).exit_code == 1

    tty = SimpleNamespace(stdin=SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(cli_account, "sys", tty)
    answers = iter([False, True, True])
    monkeypatch.setattr(cli_account.typer, "confirm", lambda *a, **k: next(answers))
    assert run(app, ["account", "setup"]).exit_code == 1
    assert "Account ready" in run(app, ["account", "setup"]).output
    FakeAuth.user = None
    assert "not signed in" in run(app, ["account", "setup"]).output
    FakeAuth.user = "me"
    assert "me/leafgit-config" in run(app, ["account", "status"]).output
    template(pc, "lab", "x")
    assert "Templates shared: lab" in run(app, ["account", "sync"]).output

    other = computer(tmp_path, "laptop")
    (other / "account.json").write_text(json.dumps({"repo": "me/leafgit-config"}))
    monkeypatch.setenv("LEAFGIT_CONFIG_DIR", str(other))
    out = run(app, ["account", "sync"]).output
    assert "lgit new thesis --github me/thesis" in out and "Templates received: lab" in out
    assert "no longer" in run(app, ["account", "off"]).output


def test_web(tmp_path: Path, github: FakeGitHub) -> None:
    pc = computer(tmp_path, "pc")
    client = TestClient(create_app(config_dir=pc))
    assert client.get("/api/account").json() == {"repo": "", "linked": False}
    assert client.post("/api/account/sync").status_code == 400
    assert client.post("/api/account/setup", json={}).status_code == 400
    ready = client.post("/api/account/setup", json={"confirm": True}).json()
    assert ready == {"repo": "me/leafgit-config", "linked": True}
    assert client.post("/api/account/sync").json()["projects"] == []
    assert client.post("/api/account/off").json()["linked"] is False


def test_settings_accounts_merges_github_and_leafgit_account(tmp_path: Path) -> None:
    client = TestClient(create_app(config_dir=computer(tmp_path, "pc")))
    html = client.get("/").text
    start = html.index('id="settingsGithubAccountCard"')
    end = html.index("<!-- Overleaf Section -->", start)
    card = html[start:end]
    assert "GitHub &amp; LeafGit Account" in card
    assert 'id="authGithubBadge"' in card
    assert 'id="btnLoginGithub"' in card
    assert "disconnectGithubAuth()" in card
    assert 'id="accountBadge"' in card
    assert 'id="btnAccountSetup"' in card
    assert "LeafGit account (on your GitHub)" not in html
    assert "GitHub (Git Push / Pull Auto-Sync)" not in html


def test_deleted_local_project_is_detected_and_recloned_to_chosen_folder(
    tmp_path: Path, github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil

    from leafgit import scaffold

    monkeypatch.setattr(scaffold, "run_gh", github.run)
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "Researcher")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "researcher@example.com")

    # Seed a bare GitHub repo for the paper
    github.run(["repo", "create", "me/thesis", "--private"])
    seed = tmp_path / "seed-thesis"
    subprocess.run(["git", "clone", "-q", str(github.root / "me/thesis"), str(seed)], check=True)
    (seed / "main.tex").write_text("\\documentclass{article}\\begin{document}Hi\\end{document}\n")
    git(seed, "add", "main.tex")
    git(seed, "commit", "-m", "init")
    git(seed, "push", "-q", "origin", "main")

    pc = computer(tmp_path, "pc", "thesis", "me/thesis")
    account.setup(pc)
    assert account.sync(pc)["projects"] == [{"name": "thesis", "github": "me/thesis", "here": True}]

    # Delete the local folder on disk -> sync must detect missing_local & report here=False
    shutil.rmtree(tmp_path / "pc-thesis")
    synced = account.sync(pc)
    assert synced["projects"] == [
        {"name": "thesis", "github": "me/thesis", "here": False, "missing_local": True}
    ]

    # Validation checks
    with pytest.raises(account.AccountError, match="Invalid project name"):
        account.clone_project(pc, "../bad", "me/thesis")
    with pytest.raises(account.AccountError, match="Invalid GitHub"):
        account.clone_project(pc, "thesis", "-bad/repo")

    # Re-clone via API into a user-chosen location (auto-clearing the stale missing registry entry)
    custom_dir = tmp_path / "custom-papers"
    client = TestClient(create_app(config_dir=pc))
    missing_parent = client.post(
        "/api/account/clone",
        json={"name": "thesis", "github": "me/thesis", "parent": str(custom_dir)},
    )
    assert missing_parent.status_code == 400
    custom_dir.mkdir()
    res = client.post(
        "/api/account/clone",
        json={"name": "thesis", "github": "me/thesis", "parent": str(custom_dir)},
    )
    assert res.status_code == 201
    assert Path(res.json()["path"]) == custom_dir / "thesis"
    assert (custom_dir / "thesis" / "main.tex").exists()
    assert account.sync(pc)["projects"] == [{"name": "thesis", "github": "me/thesis", "here": True}]
    # Attempting to clone an already-present local project must refuse cleanly
    dup = client.post(
        "/api/account/clone",
        json={"name": "thesis", "github": "me/thesis", "parent": str(custom_dir)},
    )
    assert dup.status_code == 400
