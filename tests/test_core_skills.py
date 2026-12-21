"""The Core MCP skill registry: categories, old names, repo skills and turn blocks."""

from __future__ import annotations

from pathlib import Path

import pytest

from leafgit.skills_manager import (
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
    "06-venues-and-templates",
    "07-system-tools",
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
    assert manager.delete_skill("house") is True
    with pytest.raises(FileNotFoundError):
        manager.get_skill("house")


def test_turn_block(tmp_path: Path) -> None:
    manager = SkillsManager(tmp_path)
    assert manager.turn_context([]) == {"block": "", "skills": [], "estimated_tokens": 0}
    result = manager.turn_context(["tikz_diagram", "ieee-tikz-design-system", "acm_sigconf"])
    assert result["skills"] == ["ieee-tikz-design-system", "acm_sigconf"]
    assert "### Skill: acm_sigconf" in result["block"]
    assert result["estimated_tokens"] == len(result["block"]) // 4
    with pytest.raises(FileNotFoundError):
        manager.turn_context(["nope"])
    with pytest.raises(ValueError, match="at most"):
        manager.turn_context(list(load_core_skills())[: MAX_TURN_SKILLS + 1])
