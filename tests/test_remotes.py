"""New Project's remotes (leafgit/remotes.py) with fake gh, overleaf and notebooklm.

The fakes are the QA matrix's (tests/qa/sandbox.py): GitHub repositories are bare folders.
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from leafgit import cli, cli_new, conflicts, remotes
from leafgit.github_repo import GitHubError
from leafgit.mcp_server import MCP_TOOL_FUNCTIONS
from leafgit.overleaf_wrapper import OverleafClient, OverleafCommandError
from leafgit.registry import ProjectRegistry
from leafgit.scaffold import ScaffoldError, create_project, list_templates
from leafgit.sync_engine import SyncEngine
from leafgit.web.app import create_app

sys.path.insert(0, str(Path(__file__).parent / "qa"))
import sandbox  # noqa: E402

runner = CliRunner()


@pytest.fixture
def box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    env = sandbox.make(tmp_path / "box")
    for key in ("GIT_CONFIG_GLOBAL", "XDG_CONFIG_HOME", "GH_TOKEN", "NOTEBOOKLM_HOME"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    papers = tmp_path / "papers"
    papers.mkdir()
    config = Path(env["LEAFGIT_CONFIG_DIR"])
    config.mkdir(parents=True)
    return SimpleNamespace(
        papers=papers,
        config=config,
        home=Path(env["HOME"]),
        fake=tmp_path / "box" / "fakebin",
        overleaf=Path(env["QA_OVERLEAF"]),
        github=Path(env["QA_GITHUB"]),
        notebooks=Path(env["QA_NOTEBOOKS"]),
    )


def new(box: SimpleNamespace, name: str = "paper", **kwargs: Any) -> Path:
    create_project(name, box.papers, box.config, **kwargs)
    return box.papers / name


def step(
    box: SimpleNamespace, service: remotes.Remote, mode: remotes.Mode, value: str = "", **kw: Any
) -> dict[str, Any]:
    name = kw.pop("name", "paper")
    return remotes.set_up(ProjectRegistry(box.config), name, service, mode, value, **kw)


def git(repo: Path, *args: str) -> str:
    return sandbox.git(repo, *args)


def their_repo(box: SimpleNamespace, tmp_path: Path, files: dict[str, str]) -> Path:
    """An existing repository on the fake GitHub, with one commit on main."""
    bare = box.github / "matrix" / "old.git"
    bare.mkdir(parents=True)
    git(bare, "init", "-q", "--bare", "-b", "main")
    if files:
        work = sandbox.make_paper(tmp_path / "theirs", files)
        git(work, "push", "-q", str(bare), "main")
    return bare


def notebooklm_sign_in(box: SimpleNamespace) -> None:
    (box.notebooks / "signed-in").touch()


def projects(box: SimpleNamespace) -> list[str]:
    return [p["name"] for p in OverleafClient().list_projects()]


def project(box: SimpleNamespace, name: str = "paper") -> Any:
    return ProjectRegistry(box.config).get_project(name)


def resolve(box: SimpleNamespace, take: conflicts.Take, **kwargs: Any) -> dict[str, Any]:
    proj = project(box)
    engine = SyncEngine(proj.path, proj.overleaf_id, proj.name)
    found = conflicts.scan(engine)
    chosen = {key: conflicts.Choice(take=take) for key in found.unit_ids()}
    return conflicts.apply(engine, found.token, chosen, found.source, **kwargs)


def new_overleaf(box: SimpleNamespace) -> Path:
    return box.overleaf / project(box).overleaf_id


def test_create_all_three(box: SimpleNamespace) -> None:
    notebooklm_sign_in(box)
    repo = new(box)
    assert step(box, "github", "create")["status"] == "done"
    assert step(box, "overleaf", "create", "My Title")["status"] == "done"
    assert step(box, "notebooklm", "create")["status"] == "done"

    bare = box.github / "matrix" / "paper.git"
    assert (bare / "visibility").read_text() == "--public"
    assert git(bare, "rev-parse", "main") == git(repo, "rev-parse", "main")
    assert git(bare, "symbolic-ref", "--short", "HEAD") == "main"
    proj = project(box)
    assert proj.overleaf_locked and proj.overleaf_name == "My Title"
    # The blank project's own main.tex gave way to the paper's.
    assert (new_overleaf(box) / "main.tex").read_text() == (repo / "main.tex").read_text()
    config = json.loads((repo / ".paper_materials/notebooklm_config.json").read_text())
    assert config["locked"] and config["notebook_id"] == "nb-1"
    assert [s["service"] for s in remotes.status(ProjectRegistry(box.config), "paper")] == list(
        remotes.REMOTES
    )
    assert git(repo, "branch", "--show-current") == "main"
    assert "remotes.json" not in git(repo, "ls-files")

    # Running the steps again creates nothing more.
    for service in remotes.REMOTES:
        assert (
            step(box, service, "create", "My Title" if service == "overleaf" else "")["status"]
            == "done"
        )
    assert projects(box) == ["matrix", "other", "My Title"]
    assert sorted(p.name for p in box.github.glob("*/*.git")) == ["paper.git"]
    assert len(json.loads((box.notebooks / "notebooks.json").read_text())) == 2


def test_public_repository_and_boilerplate_with_another_main_file(box: SimpleNamespace) -> None:
    template = box.config / "templates" / "own"
    template.mkdir(parents=True)
    (template / "paper.tex").write_text("\\documentclass{article}\n")
    new(box, template="own")
    assert step(box, "github", "create", "elsewhere/name", visibility="private")["status"] == "done"
    assert (box.github / "elsewhere/name.git/visibility").read_text() == "--private"
    assert step(box, "overleaf", "create")["status"] == "done"
    assert not (new_overleaf(box) / "main.tex").exists()  # the placeholder LeafGit just made
    assert (new_overleaf(box) / "paper.tex").is_file()


def test_existing_overleaf_that_differs_goes_to_the_resolver(box: SimpleNamespace) -> None:
    repo = new(box)
    mine = (repo / "main.tex").read_text()
    done = step(box, "overleaf", "existing", sandbox.OL_ID)
    assert done["status"] == "conflict" and "main.tex" in done["message"]
    assert project(box).overleaf_locked
    assert (repo / "main.tex").read_text() == mine  # nothing was overwritten
    assert (box.overleaf / sandbox.OL_ID / "main.tex").read_text() == sandbox.MAIN_TEX
    assert resolve(box, "local")["error"] == ""
    assert step(box, "overleaf", "existing", sandbox.OL_ID)["status"] == "done"
    assert (box.overleaf / sandbox.OL_ID / "main.tex").read_text() == mine


@pytest.mark.parametrize("language", ["en", "vi"])
def test_files_of_an_overleaf_project_sync_without_conflict(
    box: SimpleNamespace, language: str
) -> None:
    repo = new(box, overleaf_id=sandbox.OL_ID, language=language)
    assert step(box, "overleaf", "existing", sandbox.OL_ID)["status"] == "done"
    assert (box.overleaf / sandbox.OL_ID / "main.tex").read_text() == (
        repo / "main.tex"
    ).read_text()


def test_overleaf_edited_after_the_copy_is_merged_not_replaced(box: SimpleNamespace) -> None:
    new(box, overleaf_id=sandbox.OL_ID)
    (box.overleaf / sandbox.OL_ID / "refs.bib").write_text("% edited on Overleaf\n")
    assert step(box, "overleaf", "existing", sandbox.OL_ID)["status"] == "conflict"
    assert (box.overleaf / sandbox.OL_ID / "refs.bib").read_text() == "% edited on Overleaf\n"


def test_a_copy_of_one_project_says_nothing_about_another(box: SimpleNamespace) -> None:
    repo = new(box, overleaf_id=sandbox.OL_ID)
    assert step(box, "overleaf", "existing", sandbox.OTHER_ID)["status"] == "done"
    assert "baseline" not in remotes.load_state(repo)["overleaf"]


def test_first_sync_needs_a_branch(box: SimpleNamespace) -> None:
    repo = new(box)
    git(repo, "checkout", "-q", "--detach")
    with pytest.raises(Exception, match="Check out your working branch"):
        SyncEngine(repo, sandbox.OL_ID, "paper").first_sync({}, push_github=False)
    assert step(box, "github", "create")["message"].startswith("Check out your working branch")


def test_existing_repository_with_other_content(box: SimpleNamespace, tmp_path: Path) -> None:
    bare = their_repo(box, tmp_path, {"main.tex": sandbox.MAIN_TEX})
    theirs = git(bare, "rev-parse", "main")
    repo = new(box)
    mine = (repo / "main.tex").read_text()
    done = step(box, "github", "existing", "matrix/old")
    assert done["status"] == "conflict" and "main.tex" in done["message"]
    assert (repo / "main.tex").read_text() == mine
    assert git(repo, "status", "--porcelain") == ""
    assert git(bare, "rev-parse", "main") == theirs
    assert step(box, "overleaf", "create")["status"] == "waiting"
    assert not project(box).overleaf_locked

    done = resolve(box, "local", push_github=False)  # a paper without Overleaf
    assert done["report"]["message"] == "Merged here." and not done["error"]
    assert step(box, "github", "existing", "matrix/old")["status"] == "done"
    assert git(bare, "rev-parse", "main") == git(repo, "rev-parse", "main")
    assert git(bare, "rev-parse", "main") != theirs
    assert step(box, "overleaf", "create")["status"] == "done"
    assert projects(box) == ["matrix", "other", "paper"]


def test_resolving_a_github_only_paper_can_push(box: SimpleNamespace, tmp_path: Path) -> None:
    bare = their_repo(box, tmp_path, {"main.tex": sandbox.MAIN_TEX})
    repo = new(box)
    step(box, "github", "existing", "matrix/old")
    assert resolve(box, "remote")["report"]["message"] == "Merged and pushed to GitHub."
    assert git(bare, "rev-parse", "main") == git(repo, "rev-parse", "main")


def test_files_of_an_existing_repository(box: SimpleNamespace, tmp_path: Path) -> None:
    bare = their_repo(box, tmp_path, {"thesis.tex": sandbox.MAIN_TEX, "README.md": "theirs\n"})
    theirs = git(bare, "rev-parse", "main")
    repo = new(box, github_repo="matrix/old")
    assert git(repo, "branch", "--show-current") == "main"
    assert git(repo, "rev-parse", "main") != theirs
    assert (repo / "README.md").read_text() == "theirs\n"
    assert project(box).main_tex == "thesis.tex"
    assert step(box, "github", "existing", "matrix/old")["status"] == "done"
    assert git(bare, "rev-parse", "main") == git(repo, "rev-parse", "main")

    second = new(box, "second", github_repo="matrix/old")
    assert git(second, "rev-parse", "HEAD") == git(bare, "rev-parse", "main")


def test_repository_sources_that_are_refused(box: SimpleNamespace, tmp_path: Path) -> None:
    their_repo(box, tmp_path, {})
    for slug, why in (("matrix/old", "no files yet"), ("--flag", "owner/name")):
        with pytest.raises(ScaffoldError, match=why):
            new(box, github_repo=slug)
    with pytest.raises(ScaffoldError, match="only one"):
        new(box, github_repo="matrix/old", template="article")
    assert not (box.papers / "paper").exists()


def test_existing_empty_repository(box: SimpleNamespace, tmp_path: Path) -> None:
    bare = their_repo(box, tmp_path, {})
    repo = new(box)
    assert step(box, "github", "existing", "matrix/old")["status"] == "done"
    assert git(bare, "rev-parse", "main") == git(repo, "rev-parse", "main")


def test_merge_that_would_replace_an_ignored_file(box: SimpleNamespace, tmp_path: Path) -> None:
    their_repo(box, tmp_path, {"main.tex": sandbox.MAIN_TEX, "secret.txt": "theirs\n"})
    repo = new(box)
    (repo / ".git/info/exclude").write_text("secret.txt\n")
    (repo / "secret.txt").write_text("mine\n")
    done = step(box, "github", "existing", "matrix/old")
    assert done["status"] == "failed" and "secret.txt" in done["message"]
    assert (repo / "secret.txt").read_text() == "mine\n"
    assert step(box, "overleaf", "create")["status"] == "done"  # without merging origin
    assert (repo / "secret.txt").read_text() == "mine\n"


def test_github_refusals(box: SimpleNamespace, tmp_path: Path) -> None:
    repo = new(box)
    assert "may only have letters" in step(box, "github", "create", "no space")["message"]
    assert "owner/name" in step(box, "github", "existing", "just-a-name")["message"]
    assert "Could not resolve" in step(box, "github", "existing", "matrix/ghost")["message"]
    git(repo, "remote", "add", "origin", "https://github.com/someone/else.git")
    assert "already has an 'origin'" in step(box, "github", "create")["message"]
    their_repo(box, tmp_path, {})
    assert "already points to" in step(box, "github", "existing", "matrix/old")["message"]
    git(repo, "remote", "set-url", "origin", "https://github.com/matrix/old.git")
    (box.github / "matrix/old.git").rename(box.github / "gone")
    git(box.github / "gone", "update-ref", "-d", "refs/heads/none")
    assert step(box, "github", "existing", "matrix/old")["status"] == "failed"


def test_gh_signed_out(box: SimpleNamespace) -> None:
    new(box)
    sandbox._script(box.fake / "gh", "import sys\nsys.exit('not logged in')\n")
    done = step(box, "github", "create")
    assert done["status"] == "failed" and "not signed in" in done["message"]
    found = remotes.options(ProjectRegistry(box.config))
    assert not found["github"]["ok"] and "not signed in" in found["github"]["reason"]
    assert found["overleaf"]["ok"]


def test_options(box: SimpleNamespace, tmp_path: Path) -> None:
    their_repo(box, tmp_path, {})
    found = remotes.options(ProjectRegistry(box.config))
    assert found["github"]["items"] == [{"id": "matrix/old", "title": "matrix/old"}]
    assert [i["title"] for i in found["overleaf"]["items"]] == ["matrix", "other"]
    assert not found["notebooklm"]["ok"] and found["notebooklm"]["reason"]


def test_a_name_that_is_taken(box: SimpleNamespace, tmp_path: Path) -> None:
    their_repo(box, tmp_path, {"main.tex": "x\n"})
    new(box)
    for _ in range(2):  # the retry does not adopt a repository that has content
        assert "already exists" in step(box, "github", "create", "old")["message"]
    assert step(box, "github", "create", "fresh")["status"] == "done"


@pytest.mark.parametrize("really_made", [True, False])
def test_a_lost_answer_from_github(
    box: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, really_made: bool
) -> None:
    new(box)
    run = remotes.run_gh

    def lost(args: list[str]) -> str:
        if really_made:
            run(args)
        raise GitHubError("connection reset")

    monkeypatch.setattr(remotes, "run_gh", lost)
    assert step(box, "github", "create")["status"] == "failed"
    monkeypatch.setattr(remotes, "run_gh", run)
    assert step(box, "github", "create")["status"] == "done"
    assert sorted(p.name for p in box.github.glob("*/*.git")) == ["paper.git"]


def test_gh_that_does_not_say_where(box: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    new(box)
    monkeypatch.setattr(remotes, "run_gh", lambda _args: "done\n")
    assert "did not say where" in step(box, "github", "create")["message"]


def test_default_branch_that_cannot_be_found(
    box: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    their_repo(box, tmp_path, {"main.tex": "x\n"})
    repo = new(box)
    git(repo, "checkout", "-b", "feature")
    monkeypatch.setattr(remotes, "run_gh_json", lambda _args: {})
    assert "default branch" in step(box, "github", "existing", "matrix/old")["message"]


def test_feature_branch_pushes_main_first(box: SimpleNamespace) -> None:
    repo = new(box)
    git(repo, "checkout", "-b", "feature")
    assert step(box, "github", "create")["status"] == "done"
    bare = box.github / "matrix/paper.git"
    assert git(bare, "rev-parse", "main") == git(repo, "rev-parse", "main")
    assert git(bare, "rev-parse", "feature") == git(repo, "rev-parse", "feature")


def test_feature_branch_links_existing_remote(box: SimpleNamespace, tmp_path: Path) -> None:
    their_repo(box, tmp_path, {"NOTES.md": "theirs\n"})
    repo = new(box)
    git(repo, "checkout", "-b", "feature")
    assert step(box, "github", "existing", "matrix/old")["status"] == "conflict"
    assert not resolve(box, "local", push_github=False)["error"]
    assert step(box, "github", "existing", "matrix/old")["status"] == "done"
    bare = box.github / "matrix/old.git"
    assert git(bare, "rev-parse", "feature") == git(repo, "rev-parse", "feature")


def test_git_that_fails_or_hangs(
    box: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bare = their_repo(box, tmp_path, {})
    repo = new(box)
    (bare / "hooks").mkdir(exist_ok=True)
    sandbox._script(bare / "hooks/pre-receive", "import sys\nsys.exit('refused by a hook')\n")
    assert "refused by a hook" in step(box, "github", "existing", "matrix/old")["message"]

    def hang(cmd: list[str], **_kw: Any) -> None:
        raise subprocess.TimeoutExpired(cmd, 1)

    with monkeypatch.context() as patch:
        patch.setattr(remotes.subprocess, "run", hang)
        with pytest.raises(Exception, match="took too long"):
            remotes._net_git(remotes.GitManager(repo), "fetch", "origin")


def test_merge_that_git_refuses(
    box: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    their_repo(box, tmp_path, {"main.tex": "x\n"})
    new(box)
    run_raw = remotes.GitManager.run_raw

    def refuse(self: Any, args: list[str], cwd: Path | None = None) -> Any:
        if args[0] == "merge" and "--allow-unrelated-histories" in args:
            return subprocess.CompletedProcess(args, 128, "", "no merge today")
        return run_raw(self, args, cwd)

    monkeypatch.setattr(remotes.GitManager, "run_raw", refuse)
    assert step(box, "github", "existing", "matrix/old")["message"] == "no merge today"


def test_overleaf_create_fails_then_works(box: SimpleNamespace) -> None:
    new(box)
    (box.overleaf / "no-create").touch()
    assert "500" in step(box, "overleaf", "create")["message"]
    assert not project(box).overleaf_locked
    (box.overleaf / "no-create").unlink()
    assert step(box, "overleaf", "create")["status"] == "done"
    assert projects(box) == ["matrix", "other", "paper"]


def test_a_lost_answer_from_overleaf(box: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    new(box)
    create = OverleafClient.create_project

    def lost(self: OverleafClient, name: str) -> str:
        create(self, name)
        raise OverleafCommandError("connection reset")

    monkeypatch.setattr(OverleafClient, "create_project", lost)
    assert step(box, "overleaf", "create")["status"] == "failed"
    monkeypatch.setattr(OverleafClient, "create_project", create)
    # Found and reused; its content is unknown, so differences are for the author.
    assert step(box, "overleaf", "create")["status"] == "conflict"
    assert projects(box) == ["matrix", "other", "paper"]


def test_overleaf_refusals(box: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    new(box)
    assert "has no" in step(box, "overleaf", "existing", "c" * 24)["message"]
    assert "Invalid Overleaf project name" in step(box, "overleaf", "create", "-x")["message"]
    monkeypatch.setattr(OverleafClient, "_run", lambda *_a, **_k: "{}")
    with pytest.raises(OverleafCommandError, match="did not say"):
        OverleafClient().create_project("x")
    monkeypatch.undo()


def test_overleaf_already_linked(box: SimpleNamespace) -> None:
    new(box, overleaf_id=sandbox.OL_ID)
    assert step(box, "overleaf", "existing", sandbox.OL_ID)["status"] == "done"
    assert "already linked" in step(box, "overleaf", "existing", sandbox.OTHER_ID)["message"]
    assert "already linked" in step(box, "overleaf", "create")["message"]


def test_notebooklm(box: SimpleNamespace) -> None:
    notebooklm_sign_in(box)
    repo = new(box)
    with (repo / "refs.bib").open("a") as bib:
        bib.write("@misc{a, title={A}, url={https://example.org/a}}\n")
    (box.notebooks / "no-sources").touch()
    done = step(box, "notebooklm", "existing", "nb-old")
    assert done["status"] == "failed" and "Linked and locked" in done["message"]
    (box.notebooks / "no-sources").unlink()
    assert step(box, "notebooklm", "existing", "nb-old")["status"] == "done"
    assert "already locked" in step(box, "notebooklm", "create")["message"]
    assert "locked to notebooklm" in step(box, "notebooklm", "existing", "other")["message"]
    (box.notebooks / "signed-in").unlink()
    assert "not signed in" in step(box, "notebooklm", "existing", "nb-old")["message"]


def test_notebook_titles_and_answers(box: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge = remotes.NotebookLMBridge(box.papers)
    with pytest.raises(ValueError, match="Invalid notebook title"):
        bridge.create_notebook("-x")
    monkeypatch.setattr(remotes.NotebookLMBridge, "_run_cli", lambda *_a, **_k: "{}")
    with pytest.raises(Exception, match="Unexpected answer"):
        bridge.create_notebook("x")


def test_requests_that_make_no_sense(box: SimpleNamespace) -> None:
    repo = new(box)
    with pytest.raises(remotes.RemoteError, match="Unknown choice"):
        step(box, "github", "none")  # type: ignore[arg-type]
    with pytest.raises(remotes.RemoteError, match="Choose which"):
        step(box, "overleaf", "existing")
    (repo / ".leafgit").mkdir(exist_ok=True)
    (repo / ".leafgit/remotes.json").write_text("[]")
    assert remotes.load_state(repo) == {}
    repo.rename(box.papers / "moved")
    with pytest.raises(remotes.RemoteError, match="not available"):
        step(box, "github", "create")


def test_mcp_has_no_way_to_create_or_link() -> None:
    assert not [t for t in MCP_TOOL_FUNCTIONS if "remote_set" in t or "create_project" in t]
    source = (Path(remotes.__file__).parent / "mcp_server.py").read_text()
    assert "leafgit.remotes" not in source and "from leafgit import remotes" not in source


# --- Web ------------------------------------------------------------------------------


def test_web_api(box: SimpleNamespace, tmp_path: Path) -> None:
    api = TestClient(create_app(box.config))
    assert api.get("/api/remotes/options").json()["overleaf"]["ok"]
    body = {"name": "paper", "parent": str(box.papers), "template": "article"}
    assert api.post("/api/projects/new", json=body).status_code == 201
    url = "/api/projects/paper/remotes"
    refused = api.post(f"{url}/overleaf", json={"mode": "create"})
    assert refused.status_code == 400 and "Tick" in refused.json()["detail"]
    assert projects(box) == ["matrix", "other"]
    done = api.post(f"{url}/overleaf", json={"mode": "create", "confirm": True}).json()
    assert done["status"] == "done" and done["service"] == "overleaf"
    assert api.get(url).json()["steps"][0]["status"] == "done"
    assert api.post(f"{url}/github", json={"mode": "existing"}).status_code == 400
    ghost = {"mode": "existing", "value": "matrix/x"}
    assert api.post("/api/projects/ghost/remotes/github", json=ghost).status_code == 404
    assert api.get("/api/projects/ghost/remotes").status_code == 404
    their_repo(box, tmp_path, {"main.tex": sandbox.MAIN_TEX})
    body = {"name": "cloned", "parent": str(box.papers), "github_repo": "matrix/old"}
    assert api.post("/api/projects/new", json=body).status_code == 201


def test_web_zip_then_remotes(box: SimpleNamespace) -> None:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as zf:
        zf.writestr("main.tex", "\\documentclass{article}\n")
    api = TestClient(create_app(box.config))
    form = {"name": "paper", "parent": str(box.papers), "language": "vi"}
    upload = {"file": ("t.zip", data.getvalue(), "application/zip")}
    assert api.post("/api/projects/new-zip", data=form, files=upload).status_code == 201
    for service in ("github", "overleaf"):
        body = {"mode": "create", "confirm": True}
        assert api.post(f"/api/projects/paper/remotes/{service}", json=body).json()["status"] == (
            "done"
        )


# --- terminal -------------------------------------------------------------------------


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_new, "sys", SimpleNamespace(stdin=SimpleNamespace(isatty=lambda: True)))


def run(*args: str, answers: str = "") -> Any:
    return runner.invoke(cli.app, list(args), input=answers)


def flags(box: SimpleNamespace) -> tuple[str, str, str]:
    return ("--parent", str(box.papers), "--no-memory")


def test_cli_needs_a_terminal(box: SimpleNamespace) -> None:
    out = run("new", "paper", "--overleaf", "create", *flags(box))
    assert out.exit_code == 1 and "needs a terminal" in out.output
    assert not (box.papers / "paper").exists() and projects(box) == ["matrix", "other"]
    out = run("new")
    assert out.exit_code == 1 and "needs a terminal" in out.output


@pytest.mark.usefixtures("terminal")
def test_cli_flags(box: SimpleNamespace, tmp_path: Path) -> None:
    out = run("new", "paper", "--github", "create", *flags(box), answers="n\n")
    assert out.exit_code == 1 and "public GitHub repository 'paper'" in out.output
    assert "⚠ PUBLIC repository" in out.output and "Double-blind" in out.output
    assert "Nothing was done" in out.output and not (box.papers / "paper").exists()

    (box.overleaf / "no-create").touch()
    args = ("--github", "create:renamed", "--overleaf", "create", "--notebooklm", "none")
    out = run("new", "paper", *args, *flags(box), answers="y\n")
    assert out.exit_code == 1, out.output
    assert "GitHub: done" in out.output and "Overleaf: failed" in out.output
    assert "lgit remotes -p paper --retry" in out.output
    assert (box.github / "matrix/renamed.git").is_dir()

    shown = run("remotes", "-p", "paper")
    assert "Overleaf: failed" in shown.output
    (box.overleaf / "no-create").unlink()
    out = run("remotes", "--retry", answers="y\n")
    assert out.exit_code == 0 and "Overleaf: done" in out.output
    assert "Nothing is left to retry." in run("remotes", "--retry").output
    assert "No remote was set up" in _other(box).output
    assert run("remotes", "-p", "ghost").exit_code == 1
    out = run("remotes", "-p", "paper", "--overleaf", "existing-but-bad", answers="y\n")
    assert out.exit_code == 1 and "already linked" in out.output


def _other(box: SimpleNamespace) -> Any:
    new(box, "bare")
    return run("remotes", "-p", "bare")


@pytest.mark.usefixtures("terminal")
def test_cli_content_of_an_existing_remote(box: SimpleNamespace, tmp_path: Path) -> None:
    their_repo(box, tmp_path, {"main.tex": sandbox.MAIN_TEX})
    out = run("new", "paper", "--github", "matrix/old", *flags(box), answers="y\n")
    assert out.exit_code == 0 and "Use your GitHub repository matrix/old" in out.output
    out = run("new", "two", "--overleaf", sandbox.OL_ID, *flags(box), answers="y\n")
    assert out.exit_code == 0 and "Overleaf: done" in out.output
    assert (box.papers / "two/refs.bib").is_file()


@pytest.mark.usefixtures("terminal")
def test_cli_step_that_cannot_run(box: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_a: Any) -> None:
        raise remotes.RemoteError("not like this")

    new(box)
    monkeypatch.setattr(remotes, "set_up", refuse)
    out = run("remotes", "--github", "create", answers="y\n")
    assert out.exit_code == 1 and "not like this" in out.output


@pytest.mark.usefixtures("terminal")
def test_cli_guided(box: SimpleNamespace, tmp_path: Path) -> None:
    notebooklm_sign_in(box)
    their_repo(box, tmp_path, {"main.tex": sandbox.MAIN_TEX})
    # name, folder, GitHub existing (the only repository), Overleaf create, notebook none,
    # bad number, the files of the existing remote, language, memory, go ahead
    answers = ["paper", str(box.papers), "3", "1", "2", "1", "99", "", "", "n", "y"]
    out = run("new", answers="\n".join(answers) + "\n")
    assert out.exit_code == 0, out.output
    assert "Give a number from 1 to" in out.output and "the files of the existing" in out.output
    assert "GitHub: done" in out.output and "Overleaf: done" in out.output


@pytest.mark.usefixtures("terminal")
def test_cli_guided_without_accounts(box: SimpleNamespace, tmp_path: Path) -> None:
    sandbox._script(box.fake / "gh", "import sys\nsys.exit('not logged in')\n")
    (box.overleaf / "signed-out").touch()
    zipped = tmp_path / "t.zip"
    with zipfile.ZipFile(zipped, "w") as zf:
        zf.writestr("main.tex", "\\documentclass{article}\n")
    # folder, then the ZIP choice, which follows the built-in templates
    answers = [str(box.papers), str(len(list_templates(box.config)) + 1), str(zipped), "en", "y"]
    out = run("new", "paper", "-i", answers="\n".join(answers) + "\n")
    assert out.exit_code == 0, out.output
    assert "GitHub: not available" in out.output and "Overleaf: not available" in out.output
    assert (box.papers / "paper/main.tex").is_file()


def test_repository_that_only_adds_files_merges_cleanly(
    box: SimpleNamespace, tmp_path: Path
) -> None:
    bare = their_repo(box, tmp_path, {"notes.txt": "theirs\n"})
    # The matrix paper helper adds a .gitignore: keep the two from differing.
    git(tmp_path / "theirs", "rm", "-q", ".gitignore")
    git(tmp_path / "theirs", "commit", "-qm", "no ignore file")
    git(tmp_path / "theirs", "push", "-q", str(bare), "main")
    repo = new(box)
    git(repo, "checkout", "-q", "main")  # the work branch can be main itself
    assert step(box, "github", "existing", "matrix/old")["status"] == "done"
    assert (repo / "notes.txt").read_text() == "theirs\n"
    assert git(bare, "rev-parse", "main") == git(repo, "rev-parse", "main")


def test_visibility(box: SimpleNamespace, tmp_path: Path) -> None:
    new(box)
    for name in ("", "matrix/mine"):  # the signed-in user's own account
        done = step(box, "github", "create", name, visibility="internal")
        assert done["status"] == "failed" and "organization/name" in done["message"]
    assert not list(box.github.glob("*/*.git"))
    done = step(box, "github", "create", "lab/paper", visibility="internal")
    assert done["status"] == "done" and done["visibility"] == "internal"
    assert (box.github / "lab/paper.git/visibility").read_text() == "--internal"
    with pytest.raises(remotes.RemoteError, match="private, public, internal"):
        step(box, "github", "create", visibility="secret")  # type: ignore[arg-type]


def test_existing_repository_keeps_its_visibility(box: SimpleNamespace, tmp_path: Path) -> None:
    bare = their_repo(box, tmp_path, {})
    new(box)
    done = step(box, "github", "existing", "matrix/old", visibility="public")
    assert done["status"] == "done" and "visibility" not in done
    assert not (bare / "visibility").exists()


@pytest.mark.usefixtures("terminal")
def test_cli_visibility(box: SimpleNamespace) -> None:
    args = ("new", "paper", "--github", "create", *flags(box))
    out = run(*args, "--visibility", "internal")
    assert out.exit_code == 1 and "organization/name" in out.output
    assert not (box.papers / "paper").exists()
    out = run(*args, "--private", "--visibility", "public")
    assert out.exit_code == 1 and "different things" in out.output
    out = run(*args, "--visibility", "secret")
    assert out.exit_code == 1 and "public, private or internal" in out.output
    out = run(*args, "--private", "--visibility", "private", answers="y\n")
    assert out.exit_code == 0 and "PUBLIC" not in out.output and "Double-blind" not in out.output
    assert (box.github / "matrix/paper.git/visibility").read_text() == "--private"


@pytest.mark.usefixtures("terminal")
def test_cli_guided_internal(box: SimpleNamespace) -> None:
    # folder, GitHub create, Overleaf none, internal, owner, article, language, memory, ok
    answers = [str(box.papers), "2", "1", "3", "lab", "1", "en", "n", "y"]
    out = run("new", "paper", "-i", answers="\n".join(answers) + "\n")
    assert out.exit_code == 0, out.output
    assert (box.github / "lab/paper.git/visibility").read_text() == "--internal"


# --- visibility: whatever GitHub says -------------------------------------------------


def on_github(box: SimpleNamespace, kind: str) -> None:
    """The author changes it on github.com, not through LeafGit."""
    (box.github / "matrix/paper.git/visibility").write_text(f"--{kind}")


def test_visibility_follows_github(box: SimpleNamespace) -> None:
    repo = new(box)
    assert remotes.repo_visibility(repo)["slug"] == ""
    step(box, "github", "create", visibility="private")
    for kind in ("public", "private", "internal"):
        on_github(box, kind)
        assert remotes.repo_visibility(repo, refresh=True)["visibility"] == kind
    on_github(box, "public")
    assert remotes.repo_visibility(repo)["visibility"] == "internal"  # briefly cached
    assert remotes.repo_visibility(repo, refresh=True)["visibility"] == "public"

    on_github(box, "secret")
    assert remotes.repo_visibility(repo, refresh=True)["visibility"] == "unknown"
    sandbox._script(box.fake / "gh", "import sys\nsys.exit('offline')\n")
    assert remotes.repo_visibility(repo, refresh=True)["visibility"] == "unknown"
    with pytest.raises(remotes.RemoteError, match="is unknown"):
        remotes.make_private(ProjectRegistry(box.config), "paper")


def test_make_private_web(box: SimpleNamespace) -> None:
    repo = new(box)
    api = TestClient(create_app(box.config))
    url = "/api/projects/paper/visibility"
    assert api.get(url).json()["slug"] == ""
    out = api.post(f"{url}/private", json={"confirm": True})
    assert out.status_code == 400 and "not a GitHub repository" in out.json()["detail"]
    step(box, "github", "create")
    assert api.get(url).json() == {
        "slug": "matrix/paper",
        "url": "https://github.com/matrix/paper",
        "visibility": "public",
    }
    assert api.post(f"{url}/private", json={}).status_code == 400
    assert api.post(f"{url}/private", json={"confirm": True}).json()["visibility"] == "private"
    assert (box.github / "matrix/paper.git/visibility").read_text() == "--private"
    again = api.post(f"{url}/private", json={"confirm": True})
    assert again.status_code == 400 and "is private" in again.json()["detail"]
    on_github(box, "public")
    assert api.get(url, params={"refresh": 1}).json()["visibility"] == "public"
    assert api.get("/api/projects/ghost/visibility").status_code == 404
    ghost = api.post("/api/projects/ghost/visibility/private", json={"confirm": True})
    assert ghost.status_code == 404
    assert git(repo, "status", "--porcelain") is not None
    assert not [t for t in MCP_TOOL_FUNCTIONS if "visib" in t or "private" in t]


@pytest.mark.usefixtures("terminal")
def test_make_private_cli(box: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    new(box)
    out = run("remotes", "visibility")
    assert out.exit_code == 1 and "not a GitHub repository" in out.output
    assert run("remotes", "visibility", "-p", "ghost").exit_code == 1
    step(box, "github", "create")
    for command in (("remotes", "visibility"), ("remotes", "-p", "paper", "visibility")):
        assert "matrix/paper: PUBLIC ⚠" in run(*command).output
    assert "matrix/paper: PUBLIC ⚠" in run("remotes", "-p", "paper").output
    out = run("remotes", "visibility", "public")
    assert out.exit_code == 1 and "only makes a repository private" in out.output
    out = run("remotes", "visibility", "private", answers="n\n")
    assert out.exit_code == 1 and "Forks, clones and cached copies" in out.output
    out = run("remotes", "visibility", "private", answers="y\n")
    assert out.exit_code == 0 and "matrix/paper: private" in out.output
    out = run("remotes", "visibility", "private", answers="y\n")
    assert out.exit_code == 1 and "is private" in out.output
    on_github(box, "public")
    assert "PUBLIC ⚠" in run("remotes", "visibility").output
    monkeypatch.setattr(
        cli_new, "sys", SimpleNamespace(stdin=SimpleNamespace(isatty=lambda: False))
    )
    out = run("remotes", "visibility", "private")
    assert out.exit_code == 1 and "needs a terminal" in out.output


@pytest.mark.usefixtures("terminal")
def test_cli_guided_private(box: SimpleNamespace) -> None:
    # folder, GitHub create, Overleaf none, private, article, language, memory, ok
    answers = [str(box.papers), "2", "1", "2", "1", "en", "n", "y"]
    out = run("new", "paper", "-i", answers="\n".join(answers) + "\n")
    assert out.exit_code == 0, out.output
    assert (box.github / "matrix/paper.git/visibility").read_text() == "--private"
