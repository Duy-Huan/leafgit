"""RA05: the PaperOrchestra stepper reaches every stage it shows (Outline and Writing never lit)."""

from __future__ import annotations

from pathlib import Path

import pytest

from leafgit.orchestra import PaperOrchestra
from leafgit.skills_manager import suggest_skills

PLOT = ("orchestra_plot_lit_sync", "notebooklm_research", "tikz_diagram")


@pytest.mark.parametrize(
    ("asked", "stage", "skills"),
    [
        ("outline", "outline", ("orchestra_outline_graph",)),
        ("plotting", "plotting_and_lit", PLOT),
        ("literature", "plotting_and_lit", PLOT),
        ("writing", "writing", ("orchestra_section_dispatch", "ieee-academic-style")),
        (
            "refinement",
            "refinement",
            ("orchestra_review_rollback", "leafgit_revise", "self-review-orchestrator"),
        ),
    ],
)
def test_asking_for_a_stage_prompt_starts_that_stage(
    sample_git_repo: Path, asked: str, stage: str, skills: tuple[str, ...]
) -> None:
    orch = PaperOrchestra(sample_git_repo)
    assert orch.status().current_stage == "materials"
    assert orch.get_stage_prompt(asked)
    assert orch.status().current_stage == stage
    # ... and the chat's suggestions follow it, with no worktree name to help
    assert suggest_skills(orch.status().current_stage) == list(skills)


def test_the_pipeline_only_moves_forward(sample_git_repo: Path) -> None:
    orch = PaperOrchestra(sample_git_repo)
    orch.get_stage_prompt("writing")
    # Going over an earlier step again does not undo the progress ...
    orch.get_stage_prompt("outline")
    assert orch.status().current_stage == "writing"
    assert orch.save_outline({"title": "t"}).current_stage == "writing"
    assert orch.register_figure("images/a.pdf", "A").current_stage == "writing"
    # ... only a reset does.
    assert orch.reset().current_stage == "materials"
    assert orch.save_outline({"title": "t"}).current_stage == "plotting_and_lit"


def test_a_prompt_that_is_refused_changes_nothing(sample_git_repo: Path) -> None:
    orch = PaperOrchestra(sample_git_repo)
    with pytest.raises(ValueError, match="Unsupported"):
        orch.get_stage_prompt("nonsense")
    assert orch.status().current_stage == "materials"
