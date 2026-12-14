"""`lgit new`: templates, scaffolding, CLI and the Web API."""

from __future__ import annotations

import io
import shutil
import subprocess
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from leafgit import cli, scaffold
from leafgit.compiler import LatexCompiler
from leafgit.event_bus import EventBus
from leafgit.mcp_server import MCP_TOOL_FUNCTIONS
from leafgit.overleaf_wrapper import OverleafClient, OverleafCommandError, is_ignored_path
from leafgit.registry import ProjectRegistry
from leafgit.repo_layout import check_layout
from leafgit.scaffold import ScaffoldError, create_project, list_templates
from leafgit.sync_engine import SyncEngine
from leafgit.web.app import create_app

runner = CliRunner()
BUILT_IN = (
    "article",
    "ieee",
    "leafgit-conference-beamer-slide",
    "leafgit-ieee-conf-50-50",
    "leafgit-ieee-journal-100",
    "leafgit-ieee-journal-50-50",
    "leafgit-thesis",
    "thesis",
)
TRANSLATED = BUILT_IN


@pytest.fixture(autouse=True)
def _git_identity(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "Researcher")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "researcher@example.com")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "no-gitconfig"))


@pytest.fixture
def papers(tmp_path: Path) -> Path:
    folder = tmp_path / "papers"
    folder.mkdir()
    return folder


def _git(repo: Path, *args: str) -> str:
    out = subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    return out.stdout.decode()


def _fake_overleaf(
    monkeypatch: pytest.MonkeyPatch, files: dict[str, str] | None, listed: str = "abc123"
) -> None:
    """An account with one project; files=None makes the download fail."""

    def run(_self: OverleafClient, args: list[str], stdin: str | None = None) -> str:
        if args == ["projects"]:
            return f'{{"projects": [{{"_id": "{listed}", "name": "Mine"}}]}}'
        assert args[0] == "zip", f"only reads are allowed, got {args}"
        if files is None:
            raise OverleafCommandError("fetch failed")
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as zf:
            for name, content in files.items():
                zf.writestr(name, content)
        Path(args[-1]).write_bytes(data.getvalue())
        return ""

    monkeypatch.setattr(OverleafClient, "_run", run)


@pytest.fixture(autouse=True)
def own_home(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """No test here may write into the real ~/leafgit."""
    monkeypatch.setenv("HOME", str(tmp_path_factory.mktemp("home")))


@pytest.mark.parametrize("template", BUILT_IN)
def test_built_in_template(template: str, papers: Path, config_dir: Path) -> None:
    done = create_project("my_paper-1", papers, config_dir, template=template)
    repo = papers / "my_paper-1"
    assert done == {"name": "my_paper-1", "path": str(repo), "branch": "main"}
    assert _git(repo, "branch", "--show-current").strip() == "main"
    assert _git(repo, "branch", "--format=%(refname:short)").splitlines() == ["main"]
    assert _git(repo, "status", "--porcelain") == ""
    assert "my paper 1" in (repo / "main.tex").read_text()
    for folder in ("sections", "images/exp", "others/raw_outputs", ".paper_materials"):
        assert (repo / folder).is_dir()
    tracked = _git(repo, "ls-files").splitlines()
    for rel in (
        "AGENTS.md",
        ".agents/issues/.gitkeep",
        ".agents/skills/proj-domain/SKILL.md",
        ".agents/skills/proj-memory-evolve/SKILL.md",
        *(f".agents/memory/{n}.md" for n in ("HANDOFF", "DECISIONS", "PITFALLS", "PROPOSALS")),
    ):
        assert rel in tracked and is_ignored_path(rel), rel
    assert "my_paper-1" in (repo / "AGENTS.md").read_text()
    assert check_layout(repo) == []
    registry = ProjectRegistry(config_dir)
    active = registry.get_active()
    assert active is not None and active.name == "my_paper-1"
    assert active.overleaf_id == "local_only" and not active.overleaf_locked
    if shutil.which("pdflatex") and shutil.which("latexmk"):
        engine = ProjectRegistry(config_dir).get_project(repo.name).engine
        result = LatexCompiler().compile(repo, engine=engine)
        assert result.success, result.errors


@pytest.mark.parametrize("template", TRANSLATED)
def test_built_in_template_in_vietnamese(template: str, papers: Path, config_dir: Path) -> None:
    create_project("bai", papers, config_dir, template=template, language="vi")
    repo = papers / "bai"
    translated = scaffold.DATA / "vi" / template
    for path in translated.rglob("*"):
        if path.is_file() and path.suffix == ".tex":
            assert b"@" not in (repo / path.relative_to(translated)).read_bytes()
    assert (repo / "refs.bib").is_file()  # shared by both languages
    assert _git(repo, "status", "--porcelain") == ""
    assert check_layout(repo) == []
    if shutil.which("pdflatex") and shutil.which("latexmk"):
        engine = ProjectRegistry(config_dir).get_project(repo.name).engine
        result = LatexCompiler().compile(repo, engine=engine)
        assert result.success, result.errors


def test_a_users_template_is_not_translated(papers: Path, config_dir: Path) -> None:
    mine = config_dir / "templates" / "leafgit-thesis"
    mine.mkdir(parents=True)
    (mine / "main.tex").write_text("\\documentclass{article}\n% mine\n")
    create_project("p", papers, config_dir, template="leafgit-thesis", language="vi")
    assert "% mine" in (papers / "p" / "main.tex").read_text()
    assert not (papers / "p" / "hcmutethesis.sty").exists()


def test_template_files_would_be_packaged() -> None:
    """hatchling leaves out what Git ignores; the RPM copies the whole package."""
    root = Path(scaffold.__file__).parent.parent
    files = [str(p) for p in scaffold.DATA.rglob("*") if p.is_file()]
    proc = subprocess.run(
        ["git", "-C", str(root), "check-ignore", "--no-index", *files],
        capture_output=True,
        check=False,
    )
    assert proc.stdout == b""


def test_user_template_overrides(papers: Path, config_dir: Path) -> None:
    mine = config_dir / "templates" / "article"
    (mine / ".git").mkdir(parents=True)
    (mine / ".git" / "marker").write_text("x")
    (mine / "paper.tex").write_text("\\documentclass{article}\n% @TITLE@\n")
    (mine / "a.tex").write_text("part\n")
    (mine / "AGENTS.md").write_text("my notes\n")
    (config_dir / "templates" / "lab").mkdir()
    assert list_templates(config_dir) == [
        {"name": "article", "source": "user"},
        {"name": "ieee", "source": "built-in"},
        {"name": "lab", "source": "user"},
        {
            "name": "leafgit-conference-beamer-slide",
            "source": "built-in",
            "tags": ["leafgit-templates"],
        },
        {"name": "leafgit-ieee-conf-50-50", "source": "built-in", "tags": ["leafgit-templates"]},
        {"name": "leafgit-ieee-journal-100", "source": "built-in", "tags": ["leafgit-templates"]},
        {"name": "leafgit-ieee-journal-50-50", "source": "built-in", "tags": ["leafgit-templates"]},
        {"name": "leafgit-thesis", "source": "built-in", "tags": ["leafgit-templates"]},
        {"name": "thesis", "source": "built-in"},
    ]
    create_project("p", papers, config_dir)  # the default template, here the user's
    repo = papers / "p"
    assert not (repo / "main.tex").exists()
    assert not (repo / ".git" / "marker").exists()
    assert (repo / "AGENTS.md").read_text() == "my notes\n"
    assert ProjectRegistry(config_dir).get_project("p").main_tex == "paper.tex"
    create_project("empty", papers, config_dir, template="lab")
    assert (papers / "empty" / "main.tex").is_file()  # the standard skeleton


def test_without_memory_and_into_empty_folder(papers: Path, config_dir: Path) -> None:
    (papers / "p").mkdir()
    create_project("p", papers, config_dir, memory=False)
    assert not (papers / "p" / "AGENTS.md").exists()
    assert not (papers / "p" / ".agents").exists()


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"name": "../x"}, "name may only"),
        ({"name": "taken"}, "already exists"),
        ({"name": "full"}, "not an empty folder"),
        ({"name": "file"}, "not an empty folder"),
        ({"name": "link"}, "not an empty folder"),
        ({"template": "../../etc"}, "No template"),
        ({"template": "article", "overleaf_id": "abc"}, "only one of"),
        ({"parent": Path("relative")}, "No such folder"),
        ({"parent": Path("/nonexistent")}, "No such folder"),
    ],
)
def test_refusals_write_nothing(
    kwargs: dict[str, Any], message: str, papers: Path, config_dir: Path, tmp_path: Path
) -> None:
    ProjectRegistry(config_dir).add_project("taken", tmp_path, "local_only")
    (papers / "full").mkdir()
    (papers / "full" / "keep").write_text("mine")
    (papers / "file").write_text("mine")
    (papers / "empty").mkdir()
    (papers / "link").symlink_to(papers / "empty")
    before = sorted(str(p) for p in papers.rglob("*"))
    with pytest.raises(ScaffoldError, match=message):
        create_project(**{"name": "p", "parent": papers, "config_dir": config_dir, **kwargs})
    assert sorted(str(p) for p in papers.rglob("*")) == before


def test_from_overleaf(papers: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_overleaf(monkeypatch, {"thesis.tex": "\\documentclass{article}\n", "x.bib": ""})
    create_project("p", papers, config_dir, overleaf_id="abc123")
    repo = papers / "p"
    assert not (repo / "main.tex").exists()
    assert "thesis.tex" in _git(repo, "ls-files")
    project = ProjectRegistry(config_dir).get_project("p")
    # Linking stays the author's own step.
    assert project.main_tex == "thesis.tex" and project.overleaf_id == "local_only"


def test_main_tex_defaults_without_a_document(
    papers: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_overleaf(monkeypatch, {"notes.tex": "fragment"})
    create_project("p", papers, config_dir, overleaf_id="abc123")
    assert ProjectRegistry(config_dir).get_project("p").main_tex == "main.tex"


@pytest.mark.parametrize(
    ("files", "listed", "message"),
    [
        (None, "abc123", "fetch failed"),
        ({}, "abc123", "no files"),
        ({"main.tex": ""}, "other", "never creates one"),
    ],
)
@pytest.mark.parametrize("existed", [False, True])
def test_overleaf_failure_rolls_back(
    files: dict[str, str] | None,
    listed: str,
    message: str,
    existed: bool,
    papers: Path,
    config_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_overleaf(monkeypatch, files, listed)
    if existed:
        (papers / "p").mkdir()
    with pytest.raises(ScaffoldError, match=message):
        create_project("p", papers, config_dir, overleaf_id="abc123")
    assert list(papers.rglob("*")) == ([papers / "p"] if existed else [])
    assert ProjectRegistry(config_dir).list_projects() == []


@pytest.mark.parametrize("existed", [False, True])
def test_late_failure_rolls_back(
    existed: bool, papers: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_self: ProjectRegistry, _name: str) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(ProjectRegistry, "set_active", broken)
    if existed:
        (papers / "p").mkdir()
    with pytest.raises(ScaffoldError, match="disk full"):
        create_project("p", papers, config_dir)
    assert list(papers.rglob("*")) == ([papers / "p"] if existed else [])
    assert ProjectRegistry(config_dir).list_projects() == []


def test_interrupt_rolls_back(
    papers: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupt(*_args: object, **_kwargs: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(scaffold, "init_layout", interrupt)
    with pytest.raises(KeyboardInterrupt):
        create_project("p", papers, config_dir)
    assert list(papers.iterdir()) == []


def test_cli(papers: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    listing = runner.invoke(cli.app, ["new", "p"])
    assert listing.exit_code == 1 and "article (built-in)" in listing.output
    monkeypatch.chdir(papers)
    done = runner.invoke(cli.app, ["new", "p", "--template", "article", "--no-memory"])
    assert done.exit_code == 0, done.output
    assert "branch main" in done.output and "lgit link" not in done.output
    assert not (papers / "p" / "AGENTS.md").exists()
    again = runner.invoke(cli.app, ["new", "p", "-t", "article"])
    assert again.exit_code == 1 and "already exists" in again.output
    _fake_overleaf(monkeypatch, {"main.tex": "\\documentclass{article}\n"})
    copied = runner.invoke(
        cli.app, ["new", "q", "--from-overleaf", "abc123", "--parent", str(papers)]
    )
    assert copied.exit_code == 0, copied.output
    assert "lgit link overleaf abc123 -p q" in copied.output
    assert (papers / "q" / "AGENTS.md").is_file()


def test_web_api(papers: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = TestClient(create_app(config_dir=config_dir), base_url="http://127.0.0.1")
    listed = client.get("/api/templates").json()
    assert [t["name"] for t in listed["templates"]] == list(BUILT_IN)
    assert listed["parent"] == str(Path.home() / "leafgit")
    body = {"name": "p", "parent": str(papers), "template": "ieee"}
    made = client.post("/api/projects/new", json=body)
    assert made.status_code == 201 and made.json()["branch"] == "main"
    again = client.post("/api/projects/new", json=body)
    assert again.status_code == 400 and "already exists" in again.json()["detail"]
    other = {"origin": "http://evil.example"}
    assert client.post("/api/projects/new", json=body, headers=other).status_code == 403
    default = TestClient(create_app(), base_url="http://127.0.0.1")
    assert default.get("/api/templates").status_code == 200


def test_no_mcp_tool_creates_or_links() -> None:
    assert not [n for n in MCP_TOOL_FUNCTIONS if "new_project" in n or "scaffold" in n]


def test_web_ui_escapes_template_names() -> None:
    html = (Path(scaffold.__file__).parent / "web/static/index.html").read_text(encoding="utf-8")
    assert "${escHtml(t.name)}" in html and "+ New Project" in html


def test_first_sync_after_linking_is_clean(
    papers: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    there = {"main.tex": "\\documentclass{article}\n\\begin{document}\nx\n\\end{document}\n"}
    _fake_overleaf(monkeypatch, there)
    create_project("p", papers, config_dir, overleaf_id="abc123")
    overleaf = MagicMock(spec=OverleafClient)
    overleaf.stale = overleaf.skipped = overleaf.too_large = []

    def pull(_id: str, dest: Path, mirror: bool = True) -> list[str]:
        (dest / "main.tex").write_text(there["main.tex"], encoding="utf-8")
        return ["main.tex"]

    def push(_id: str, src: Path, files: list[str], **_: object) -> list[str]:
        there.update({rel: (src / rel).read_text(encoding="utf-8") for rel in files})
        return files

    overleaf.pull.side_effect = pull
    overleaf.push.side_effect = push
    overleaf.list_files.side_effect = lambda _id: [{"id": rel, "path": rel} for rel in there]
    engine = SyncEngine(papers / "p", "abc123", "p", overleaf, EventBus(config_dir=config_dir))
    report = engine.sync_bidirectional(push_github=False)
    assert report.conflicts == []
    assert not any(rel.startswith((".agents", "others")) or rel == "AGENTS.md" for rel in there)


def test_new_papers_go_to_the_leafgit_folder_by_default(
    tmp_path: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    done = runner.invoke(cli.app, ["new", "defaulted", "--template", "article"])
    assert done.exit_code == 0, done.output
    assert (tmp_path / "leafgit" / "defaulted" / "main.tex").is_file()
