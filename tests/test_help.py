from pathlib import Path

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from leafgit.cli import app
from leafgit.help import AGENT_SKILLS, PAPER_SKILLS, help_groups
from leafgit.registry import ProjectRegistry, register_repo
from leafgit.skills_manager import DEFAULT_SKILLS
from leafgit.web.app import create_app

ROOT = Path(__file__).resolve().parent.parent


def test_every_skill_is_explained() -> None:
    assert set(PAPER_SKILLS) == set(DEFAULT_SKILLS)
    assert set(AGENT_SKILLS) == {p.parent.name for p in ROOT.glob("global-skills/*/SKILL.md")}


def test_a_papers_own_skills_are_listed(tmp_path: Path) -> None:
    assert len(help_groups()) == 3
    assert len(help_groups(tmp_path)) == 3
    (tmp_path / "skills").mkdir()
    (tmp_path / "skills" / "notation.md").write_text("# Our notation\n", encoding="utf-8")
    assert help_groups(tmp_path)[-1]["items"][0]["does"] == "Our notation"


def test_cli_and_api(config_dir: Path, sample_git_repo: Path, monkeypatch) -> None:
    monkeypatch.setenv("LEAFGIT_CONFIG_DIR", str(config_dir))
    runner = CliRunner()
    assert "latex-figure-craft" in runner.invoke(app, ["help"]).output
    one = runner.invoke(app, ["help", "tikz_diagram"]).output
    assert "tikz_diagram" in one and "latex-figure-craft" not in one
    missing = runner.invoke(app, ["help", "nope"])
    assert missing.exit_code == 1
    client = TestClient(create_app(config_dir=config_dir))
    assert len(client.get("/api/help").json()["groups"]) == 3  # no paper yet
    registry = ProjectRegistry(config_dir)
    register_repo(registry, sample_git_repo, "paper")
    registry.set_active("paper")
    (sample_git_repo / "skills").mkdir()
    (sample_git_repo / "skills" / "notation.md").write_text("# Our notation\n", encoding="utf-8")
    assert len(client.get("/api/help").json()["groups"]) == 4
    assert "notation" in runner.invoke(app, ["help"]).output


def test_the_chat_triggers_for_review_items_and_tickets_are_explained() -> None:
    commands = {i["name"]: i for i in help_groups()[0]["items"]}
    assert "review item" in commands["?"]["does"]
    assert "leafgit_issue_submit_fix" in commands["!"]["does"]
