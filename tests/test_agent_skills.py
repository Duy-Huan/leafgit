"""The agent's own skills for the chat's `/` menu (MN01): where they are read, and what not."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from leafgit import agent_skills
from leafgit.agent_skills import MAX_DESCRIPTION, MAX_SKILLS, list_agent_skills
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app


def _skill(root: Path, folder: str, text: str) -> Path:
    path = root / folder / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _front(name: str, description: str = "does a thing") -> str:
    return f"---\nname: {name}\ndescription: {description}\n---\n# body\nsecret body text\n"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    return home


def test_each_agent_reads_its_own_folders(home: Path, tmp_path: Path) -> None:
    _skill(home / ".claude" / "skills", "prose", _front("academic-prose-guard"))
    _skill(home / ".codex" / "skills", "cx", _front("codex-only"))
    _skill(home / ".gemini" / "config" / "skills", "gm", _front("agy-only"))
    _skill(home / ".agents" / "skills", "shared", _front("shared-skill"))
    repo = tmp_path / "repo"
    _skill(repo / ".claude" / "skills", "local", _front("repo-claude-skill"))

    claude = list_agent_skills("claude", repo)
    assert [(s["name"], s["scope"]) for s in claude] == [
        ("academic-prose-guard", "user"),
        ("repo-claude-skill", "project"),
    ]
    assert claude[0] == {
        "name": "academic-prose-guard",
        "description": "does a thing",
        "scope": "user",
    }
    assert [s["name"] for s in list_agent_skills("codex")] == ["codex-only", "shared-skill"]
    assert [s["name"] for s in list_agent_skills("agy")] == ["agy-only", "shared-skill"]
    assert list_agent_skills("ollama", repo) == []
    assert [s["name"] for s in list_agent_skills("claude")] == ["academic-prose-guard"]


def test_claude_config_dir_comes_first_and_a_name_is_kept_once(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "cfg"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    _skill(config / "skills", "a", _front("same", "from the config dir"))
    _skill(home / ".claude" / "skills", "a", _front("same", "from home"))
    assert list_agent_skills("claude") == [
        {"name": "same", "description": "from the config dir", "scope": "user"}
    ]


def test_hostile_or_broken_files_are_skipped(home: Path) -> None:
    root = home / ".claude" / "skills"
    _skill(root, "no-front", "# just a body\n")  # the folder name is used
    _skill(root, "bad-yaml", "---\nname: [unclosed\n---\n")  # broken YAML: folder name too
    _skill(root, "odd", _front("../../etc/passwd"))  # not a name
    _skill(root, "big", _front("big") + "x" * (agent_skills.MAX_FILE_BYTES + 1))
    _skill(root, "long", _front("long", "word " * 200))
    _skill(root, "listy", "---\nname: listy\ndescription: [a, b]\n---\n")
    bad = root / "latin1" / "SKILL.md"
    bad.parent.mkdir()
    bad.write_bytes(b"---\nname: caf\xe9\n---\n")
    (root / "empty").mkdir()
    (root / "loose.md").write_text(_front("loose"), encoding="utf-8")

    names = {s["name"]: s for s in list_agent_skills("claude")}
    assert set(names) == {"no-front", "bad-yaml", "long", "listy"}
    assert len(names["long"]["description"]) == MAX_DESCRIPTION
    assert names["listy"]["description"] == ""
    assert all("secret" not in s["description"] for s in names.values())


def test_the_count_is_capped(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = home / ".claude" / "skills"
    for i in range(MAX_SKILLS + 5):
        _skill(root, f"s{i:03d}", _front(f"s{i:03d}"))
    other = home / ".claude-alt"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(other))
    for i in range(3):
        _skill(other / "skills", f"o{i}", _front(f"o{i}"))
    assert len(list_agent_skills("claude")) == MAX_SKILLS


def test_an_unreadable_folder_is_skipped(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _skill(home / ".agents" / "skills", "x", _front("shared"))
    real = Path.iterdir

    def refuse(self: Path):  # type: ignore[no-untyped-def]
        if self.name == "skills" and self.parent.name == ".codex":
            raise PermissionError("no")
        return real(self)

    (home / ".codex" / "skills").mkdir(parents=True)
    monkeypatch.setattr(Path, "iterdir", refuse)
    assert [s["name"] for s in list_agent_skills("codex")] == ["shared"]


def test_an_unknown_agent_is_refused(home: Path) -> None:
    with pytest.raises(ValueError, match="Unknown agent"):
        list_agent_skills("gpt")


def test_the_route(home: Path, config_dir: Path, sample_git_repo: Path) -> None:
    _skill(home / ".claude" / "skills", "p", _front("academic-prose-guard"))
    _skill(sample_git_repo / ".claude" / "skills", "r", _front("repo-skill"))
    with TestClient(create_app(config_dir=config_dir)) as client:
        res = client.get("/api/agent/skills", params={"agent": "claude"})
        assert res.status_code == 200
        assert [s["name"] for s in res.json()["skills"]] == ["academic-prose-guard"]
        reg = ProjectRegistry(config_dir=config_dir)
        reg.add_project(name="paper", local_path=sample_git_repo, overleaf_id="local_only")
        reg.set_active("paper")
        names = [s["name"] for s in client.get("/api/agent/skills").json()["skills"]]
        assert names == ["academic-prose-guard", "repo-skill"]
        bad = client.get("/api/agent/skills", params={"agent": "gpt"})
        assert bad.status_code == 400 and "Unknown agent" in bad.json()["detail"]
