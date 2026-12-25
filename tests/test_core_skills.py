"""The Core MCP skill registry: categories, old names, repo skills and turn blocks."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from leafgit.mcp_server import MCP_TOOL_FUNCTIONS
from leafgit.skills_manager import (
    CORE_SKILLS_DIR,
    DEFAULT_SKILLS,
    MAX_TURN_SKILLS,
    SKILL_ALIASES,
    STAGE_SUGGESTIONS,
    SkillsManager,
    _split_frontmatter,
    core_skill,
    load_core_skills,
    suggest_skills,
)

CATEGORIES = {
    "00-grounding",
    "01-orchestration",
    "02-drafting",
    "03-visuals-tikz",
    "04-table-figures",
    "05-qa-and-review",
    "06-self-review",
    "07-venues-and-templates",
    "08-system-tools",
    "09-revision",
    "10-leafgit-thesis",
}


def test_every_core_skill_has_metadata() -> None:
    skills = load_core_skills()
    assert {s.category for s in skills.values()} == CATEGORIES
    for skill in skills.values():
        assert skill.description and skill.title
        assert skill.path == f"{skill.category}/{skill.id}/SKILL.md"


def test_old_names_and_referenced_names_resolve() -> None:
    for old, new in SKILL_ALIASES.items():
        assert core_skill(old) is load_core_skills()[new]
    for names in STAGE_SUGGESTIONS.values():
        assert all(core_skill(name) for name in names)
    assert "Never create or choose a notebook" in DEFAULT_SKILLS["notebooklm_research"]
    assert core_skill("leafgit_revise.md") is not None


@pytest.mark.parametrize(
    ("stage", "worktree", "first"),
    [
        ("materials", None, "orchestra_material_gate"),
        ("writing", "wt-outline", "orchestra_outline_graph"),
        (None, "plotting_and_lit", "orchestra_plot_lit_sync"),
        ("refinement", "wt-chat-1", "orchestra_review_rollback"),
        (None, "wt-drafting", "orchestra_section_dispatch"),
    ],
)
def test_suggestions(stage: str | None, worktree: str | None, first: str) -> None:
    assert suggest_skills(stage, worktree)[0] == first


def test_no_suggestion_without_a_known_stage() -> None:
    assert suggest_skills("ready", "main") == []
    assert suggest_skills() == []


def test_frontmatter_that_is_missing_or_broken() -> None:
    assert _split_frontmatter("# A") == ({}, "# A")
    assert _split_frontmatter("---\n[\n---\nbody") == ({}, "body")
    assert _split_frontmatter("---\n- a\n---\nbody") == ({}, "body")


def test_repo_skills_are_found_at_any_depth(tmp_path: Path) -> None:
    root = tmp_path / "skills"
    (root / "writing" / "house" / "references").mkdir(parents=True)
    (root / "figures").mkdir()
    (root / "writing" / "house" / "SKILL.md").write_text(
        "---\ndescription: House style\n---\n\n# House\n", encoding="utf-8"
    )
    (root / "writing" / "house" / "references" / "extra.md").write_text("x", encoding="utf-8")
    (root / "writing" / "house" / "notes.md").write_text("x", encoding="utf-8")
    (root / "figures" / "colours.md").write_text("# Colours\n", encoding="utf-8")
    (root / "colours.md").write_text("", encoding="utf-8")
    (root / "tikz_diagram.md").write_text("shadowed", encoding="utf-8")
    (root / "SKILL.md").write_text("# Loose\n", encoding="utf-8")
    (tmp_path / "outside.md").write_text("secret", encoding="utf-8")
    (root / "leak.md").symlink_to(tmp_path / "outside.md")

    manager = SkillsManager(tmp_path)
    own = manager.repo_skills()
    assert set(own) == {"SKILL", "colours", "figures/colours", "house"}
    assert own["house"].category == "writing" and own["house"].description == "House style"
    assert own["colours"].title == "colours"

    saved = manager.save_skill("house", "# New\n")
    assert saved["rel_path"] == "skills/writing/house/SKILL.md"
    assert manager.get_skill("house") == "# New\n"
    with pytest.raises(ValueError, match="further files: .*extra.md"):
        manager.delete_skill("house")  # its notes would turn into skills of their own
    assert manager.delete_skill("house", whole=True) is True
    assert not (root / "writing" / "house").exists()
    with pytest.raises(FileNotFoundError):
        manager.get_skill("house")


def test_turn_block(tmp_path: Path) -> None:
    manager = SkillsManager(tmp_path)
    assert manager.turn_context([]) == {
        "block": "",
        "skills": [],
        "modes": {},
        "estimated_tokens": 0,
    }
    result = manager.turn_context(
        [
            ("tikz_diagram", "pinned"),
            ("ieee-tikz-design-system", "once"),
            ("acm_sigconf", "once"),
            ("acm_sigconf", "once"),
        ]
    )
    assert result["skills"] == ["ieee-tikz-design-system", "acm_sigconf"]
    assert result["modes"] == {"ieee-tikz-design-system": "pinned", "acm_sigconf": "once"}
    assert "### Skill: acm_sigconf" in result["block"]
    assert result["estimated_tokens"] == len(result["block"]) // 4
    with pytest.raises(FileNotFoundError):
        manager.turn_context([("nope", "once")])
    with pytest.raises(ValueError, match="at most"):
        manager.turn_context([(n, "once") for n in list(load_core_skills())[: MAX_TURN_SKILLS + 1]])


def test_skills_reach_every_provider_and_are_logged(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time
    from typing import Any

    from fastapi.testclient import TestClient

    from leafgit import agent_runner
    from leafgit.registry import ProjectRegistry
    from leafgit.web.app import create_app

    registry = ProjectRegistry(config_dir=config_dir)
    registry.add_project(name="paper", local_path=sample_git_repo, overleaf_id="local_only")
    registry.set_active("paper")
    prompts: list[tuple[str, str, str]] = []

    def fake_agent(provider: str, prompt: str, _cwd: Path, **kw: Any) -> str:
        prompts.append((provider, prompt, kw.get("system_prompt", "")))
        return "done"

    monkeypatch.setattr(agent_runner, "run_agent", fake_agent)
    with TestClient(create_app(config_dir=config_dir)) as client:
        sid = client.post(
            "/api/agent/sessions",
            json={
                "agent_name": "claude",
                "session_title": "Skills",
                "user_intent": "",
                "agent_response_summary": "",
            },
        ).json()["id"]

        def send(provider: str, skills: list[dict[str, str]], run: bool = True) -> Any:
            return client.post(
                "/api/remote-sync/dispatch",
                json={
                    "provider": provider,
                    "prompt": "polish the abstract",
                    "run": run,
                    "session_id": sid,
                    "skills": skills,
                },
            )

        assert send("claude", [{"id": "no-such-skill"}]).status_code == 404
        too_many = [{"id": name} for name in list(load_core_skills())[: MAX_TURN_SKILLS + 1]]
        assert send("claude", too_many).status_code == 400
        assert send("claude", [{"id": "x", "mode": "forever"}]).status_code == 422
        assert not prompts

        three = [{"id": "ieee-academic-style"}, {"id": "tikz_diagram"}, {"id": "acm_sigconf"}]
        for provider in ("claude", "codex", "agy", "gemini"):
            reply = send(provider, three)
            assert reply.status_code == 200 and reply.json()["warnings"] == []
        local = send("ollama", three).json()
        assert "local model" in local["warnings"][0]
        assert send("ollama", three[:2]).json()["warnings"] == []
        for _ in range(200):
            if len(prompts) == 6:
                break
            time.sleep(0.02)
        assert len(prompts) == 6
        for _provider, prompt, instructions in prompts:
            # Spec 1.29 (2.4): the turn's instructions carry the skills, not the message.
            assert "### Skill: ieee-academic-style" in instructions
            assert "### Skill: ieee-tikz-design-system" in instructions
            assert "### Skill:" not in prompt
            assert prompt.rstrip().endswith("polish the abstract")
        shown = client.get(f"/api/agent/sessions/{sid}").json()["messages"]
        assert not any("### Skill:" in m["content"] for m in shown)

        queued = send("claude", three[:1], run=False).json()
        assert queued["skills"] == ["ieee-academic-style"]
        none = send("claude", [], run=False).json()
        assert none["skills"] == [] and none["warnings"] == []


SELF_REVIEW = (
    "self-review-orchestrator",
    "self-review-literature-novelty",
    "self-review-methodology-soundness",
    "self-review-clarity-and-framing",
    "self-review-verdict-and-action",
)
SOURCE = Path("/home/lecoo/ShareWorkspace/sandbox/leafgit-core-skills/06-self-review")


def test_self_review_skills_load_with_their_text_and_leafgit_rules() -> None:
    skills = load_core_skills()
    folder = Path(__file__).parents[1] / "leafgit" / "core_skills" / "06-self-review"
    for name in SELF_REVIEW:
        skill = skills[name]
        assert skill.category == "06-self-review"
        assert skill.description and skill.title
        original = (folder / name / "SKILL.md").read_text(encoding="utf-8")
        assert skill.content.startswith(original.rstrip())
        rules = folder / name / "LEAFGIT.md"
        if rules.exists():
            assert rules.read_text(encoding="utf-8").strip() in skill.content
        else:
            assert "LeafGit Rules" not in skill.content
    with_rules = {n for n in SELF_REVIEW if (folder / n / "LEAFGIT.md").exists()}
    assert with_rules == {
        "self-review-orchestrator",
        "self-review-literature-novelty",
        "self-review-methodology-soundness",
        "self-review-verdict-and-action",
    }


@pytest.mark.skipif(not SOURCE.is_dir(), reason="the author's source folder is not here")
def test_self_review_skills_are_the_authors_files_unchanged() -> None:
    for name in SELF_REVIEW:
        original = (SOURCE / f"{name}.md").read_text(encoding="utf-8")
        assert load_core_skills()[name].content.startswith(original.rstrip())


def test_self_review_orchestrator_names_resolve() -> None:
    text = load_core_skills()["self-review-orchestrator"].content
    for name in (*SELF_REVIEW[1:], "orchestra_review_rollback"):
        assert name in text
        assert core_skill(name) is not None
    assert STAGE_SUGGESTIONS["refinement"][0] == "orchestra_review_rollback"
    assert STAGE_SUGGESTIONS["refinement"][-1] == "self-review-orchestrator"


def test_the_grounding_skills_name_real_tools_and_no_files_to_keep() -> None:
    """They describe how to think with NotebookLM; LeafGit keeps the answers and the sources."""
    for skill in load_core_skills().values():
        named = set(re.findall(r"`((?:ref|notebooklm)_[a-z_]+)\(", skill.content))
        assert named <= set(MCP_TOOL_FUNCTIONS), skill.id
        if skill.category in ("00-grounding", "01-orchestration", "02-drafting"):
            assert not re.search(r"evidence-ledger|corpus-map|NOT_FOUND_IN", skill.content), (
                skill.id
            )
    assert not list(CORE_SKILLS_DIR.glob("00-grounding/*/LEAFGIT.md"))  # one text, one voice


THESIS = {
    "thesis-blueprint-and-rq",
    "thesis-chapter-orchestrator",
    "thesis-coherence-audit",
    "thesis-cross-ref-verifier",
    "thesis-global-state-sync",
    "thesis-intro-and-conclusion",
    "thesis-lit-review-matrix",
    "thesis-method-expansion",
    "thesis-paper-compilation",
    "thesis-typesetting-layout",
    "thesis-viva-defense-prep",
}


def test_the_thesis_skills_build_on_the_others_and_prescribe_no_quota() -> None:
    group = {s.id: s for s in load_core_skills().values() if s.category == "10-leafgit-thesis"}
    assert set(group) == THESIS
    way_in = group["thesis-chapter-orchestrator"].content
    table = way_in.split("## Which skill helps with what")[1].split("## ")[0]
    named = set(re.findall(r"`([\w-]+)`", table))
    assert named >= THESIS - {"thesis-chapter-orchestrator"}
    assert len({core_skill(n).category for n in named}) >= 8  # type: ignore[union-attr]
    for skill in group.values():
        for name in re.findall(
            r"`((?:thesis|ieee|orchestra|notebooklm|self-review)-[\w-]+)`", skill.content
        ):
            assert core_skill(name) is not None or name == "thesis-notes", (skill.id, name)
        for tool in re.findall(r"`([a-z]+_[a-z_]+)\(", skill.content):
            assert tool in MCP_TOOL_FUNCTIONS, (skill.id, tool)
        # Page budgets and "3-5 per category" make every thesis alike.
        assert not re.search(r"\d\s?[-\u2013]\s?\d+ (?:pages|per|concrete|specific)", skill.content)


def test_a_thesis_is_offered_its_own_way_in() -> None:
    assert suggest_skills("writing", thesis=True) == [
        "thesis-chapter-orchestrator",
        *suggest_skills("writing"),
    ]
    assert suggest_skills("ready", thesis=True) == ["thesis-chapter-orchestrator"]
