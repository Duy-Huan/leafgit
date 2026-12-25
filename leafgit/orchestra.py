"""Google Research PaperOrchestra 5-stage MCP workflow state machine with Git rollback."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from leafgit.claim_check import GATE_SECONDS, literature_gate
from leafgit.fsutil import one_writer, save_json, writing
from leafgit.git_ops import GitManager
from leafgit.materials import MATERIALS_DIR_NAME, MaterialsManager
from leafgit.overleaf_wrapper import DATA_DIR

_GIT_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")

OrchestraStage = Literal[
    "materials",
    "outline",
    "plotting_and_lit",
    "writing",
    "refinement",
    "ready",
]
ORCHESTRA_STAGES = (
    "materials",
    "outline",
    "plotting_and_lit",
    "writing",
    "refinement",
    "ready",
)
PROMPT_STAGES = ("outline", "plotting", "literature", "writing", "refinement")
# The stage an agent is in once it asks for the prompt of one of the PROMPT_STAGES.
_STAGE_OF_PROMPT: dict[str, OrchestraStage] = {
    "outline": "outline",
    "plotting": "plotting_and_lit",
    "literature": "plotting_and_lit",
    "writing": "writing",
    "refinement": "refinement",
}


class OrchestraState(BaseModel):
    """Persisted PaperOrchestra workflow state inside .paper_materials/orchestra_state.json."""

    current_stage: OrchestraStage = "materials"
    outline_json: dict[str, Any] = Field(default_factory=dict)
    figures: list[dict[str, Any]] = Field(default_factory=list)
    review_history: list[dict[str, Any]] = Field(default_factory=list)
    last_good_checkpoint: str | None = None
    updated_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


class PaperOrchestra:
    """5-stage scientific paper writing orchestrator modeled on google-research/paper-orchestra."""

    def __init__(
        self,
        repo_path: Path,
        root: Path | None = None,
        main_tex: str = "main.tex",
        patience: float = GATE_SECONDS,
    ) -> None:
        self.repo_path = repo_path.resolve()
        self.root = (root or repo_path).resolve()  # the worktree an agent writes in
        self.main_tex = main_tex
        self.patience = patience  # seconds to wait for the check of the citations
        self.materials = MaterialsManager(self.repo_path)
        self.state_path = self.repo_path / MATERIALS_DIR_NAME / "orchestra_state.json"
        self.git = GitManager(self.root)

    def _load(self) -> OrchestraState:
        if not self.state_path.exists():
            return OrchestraState()
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
            return OrchestraState.model_validate(raw)
        except (json.JSONDecodeError, ValueError, OSError):
            return OrchestraState()

    def _save(self, state: OrchestraState) -> OrchestraState:
        self.materials.ensure_structure()
        state.updated_at = datetime.now(UTC).isoformat()
        save_json(self.state_path, state.model_dump_json(indent=2))
        return state

    @staticmethod
    def _advance(state: OrchestraState, stage: OrchestraStage) -> bool:
        """Move the pipeline forward to `stage`; never back (a re-run does not undo progress)."""
        if ORCHESTRA_STAGES.index(stage) <= ORCHESTRA_STAGES.index(state.current_stage):
            return False
        state.current_stage = stage
        return True

    def status(self) -> OrchestraState:
        """Return current PaperOrchestra workflow state."""
        return self._load()

    @one_writer(lambda self, *_a, **_k: self.repo_path)
    def reset(self) -> OrchestraState:
        """Reset PaperOrchestra workflow state back to materials stage."""
        return self._save(OrchestraState())

    @one_writer(lambda self, *_a, **_k: self.repo_path)
    def save_outline(self, outline_json: dict[str, Any]) -> OrchestraState:
        """Step 1 (Outline Agent): persist structured JSON outline and advance stage."""
        if not isinstance(outline_json, dict):
            raise ValueError("The outline must be a JSON object.")
        state = self._load()
        state.outline_json = outline_json
        self._advance(state, "plotting_and_lit")
        return self._save(state)

    @one_writer(lambda self, *_a, **_k: self.repo_path)
    def register_figure(
        self, path: str, caption: str, source_script: str | None = None
    ) -> OrchestraState:
        """Step 2 (Plotting Agent): register a generated figure/diagram."""
        if not (self.repo_path / path).resolve().is_relative_to(self.repo_path):
            raise ValueError(f"The figure must be inside the paper: {path}")
        state = self._load()
        state.figures.append(
            {
                "path": path,
                "caption": caption,
                "source_script": source_script,
                "added_at": datetime.now(UTC).isoformat(),
            }
        )
        self._advance(state, "plotting_and_lit")
        return self._save(state)

    def get_stage_prompt(self, stage: str) -> str:
        """Return the official PaperOrchestra instruction prompt for a given stage.

        Asking for a stage's prompt is how an agent starts that stage, so the pipeline moves
        there (forward only): the stepper, the skill suggestions and `orchestra_status` follow it.
        """
        if stage not in PROMPT_STAGES:
            raise ValueError(f"Unsupported PaperOrchestra stage: {stage}")
        unchecked = self._literature_done() if stage in ("writing", "refinement") else ""
        state = self._load()
        started = self._advance(state, _STAGE_OF_PROMPT[stage])
        materials = self.materials.list_materials()
        mat_summary = ", ".join(f"{m.kind}:{m.name}" for m in materials) or "none"

        prompts = {
            "outline": (
                f"[PaperOrchestra Step 1 — Outline Agent]\n"
                f"Available materials: {mat_summary}.\n"
                "Read all materials via `orchestra_get_materials()`, then generate a structured "
                "JSON outline containing `title`, `visualization_plan`, `research_graph`, and "
                "`writing_plan`. Persist it with `orchestra_save_outline(outline_json)`."
            ),
            "plotting": (
                f"[PaperOrchestra Step 2 — Plotting Agent]\n"
                f"Outline keys: {list(state.outline_json.keys())}.\n"
                "Generate publication-quality figures/diagrams from `.paper_materials/"
                "02_experimental_logs/` into `images/` and register each via "
                "`orchestra_register_figure(path, caption, source_script)`."
            ),
            "literature": (
                "[PaperOrchestra Step 3 — Literature Review Agent]\n"
                "Write the Introduction and Related Work: what the field knows, where it "
                "disagrees or stops, and why this paper is needed there. NotebookLM has read the "
                "papers. Think it through with it as with a colleague (`notebooklm_query`), get "
                "facts with `ref_query` and exact words with `ref_search`; what you ask and how "
                "you build the argument is up to you. `enrich_bib_metadata()` completes the "
                "BibTeX. The Writing step starts when `ref_check()` finds nothing wrong and "
                "`verify_citations()` is clean."
            ),
            "writing": (
                f"[PaperOrchestra Step 4 — Section Writing Agent]\n"
                f"Registered figures: {len(state.figures)}.\n"
                "Write full LaTeX manuscript sections adhering strictly to the JSON Outline, "
                "`.paper_materials/03_latex_template/`, and "
                "`.paper_materials/04_conference_guideline.md`. "
                "Verify zero compile errors via `compile_project()`."
            ),
            "refinement": (
                f"[PaperOrchestra Step 5 — Iterative Refinement (AgentReview)]\n"
                f"Completed review rounds: {len(state.review_history)}.\n"
                "Critically evaluate clarity, technical rigor, page limit, and citation accuracy. "
                "Call `orchestra_record_review(verdict='improvement|neutral|degradation', "
                "feedback=..., score=...)`. A `degradation` verdict automatically rolls back "
                "to the last good Git checkpoint."
            ),
        }
        if started:
            with writing(self.repo_path):  # a figure may have come in between
                state = self._load()
                self._advance(state, _STAGE_OF_PROMPT[stage])
                self._save(state)
        return prompts[stage] + unchecked

    def _literature_done(self) -> str:
        return literature_gate(self.repo_path, self.root, self.main_tex, self.patience)

    def _is_of_this_draft(self, sha: str) -> bool:
        """Whether a checkpoint is in the history of this folder. The main folder and every
        worktree share the state, and the text of one must not replace that of another."""
        return self.git.run_raw(["merge-base", "--is-ancestor", sha, "HEAD"]).returncode == 0

    def _restore_checkpoint(self, sha: str) -> str:
        """Bring the paper back to a checkpoint as a new commit; return the discarded state.

        History is kept: nothing is lost, and the next Overleaf sync sees a normal change
        instead of merging the rejected text back from a base that is ahead of HEAD.
        """
        self.git.auto_backup("pre-rollback")
        discarded = self.git._run(["rev-parse", "--short", "HEAD"])
        # Inputs, data, submissions and tickets are not part of the draft being judged.
        others = (".paper_materials", ".leafgit", ".agents", DATA_DIR)
        keep = [f":(exclude){name}" for name in others]
        self.git._run(["restore", f"--source={sha}", "--staged", "--worktree", "--", ".", *keep])
        self.git.commit(f"chore(orchestra): roll back to {sha}", add_all=False)
        return discarded

    def record_review(
        self,
        verdict: str,
        feedback: str,
        score: float | None = None,
        auto_rollback: bool = True,
    ) -> dict[str, Any]:
        """Step 5 (AgentReview): checkpoint improvements or rollback Git on degradation."""
        if verdict not in {"improvement", "neutral", "degradation"}:
            raise ValueError(
                f"Invalid verdict: {verdict}. Expected one of: improvement, neutral, degradation."
            )

        stage = self._load().current_stage
        if verdict == "improvement" and stage not in ("refinement", "ready"):
            self._literature_done()  # an improvement moves the paper to Refinement
        with writing(self.repo_path):
            return self._judge(verdict, feedback, score, auto_rollback)

    def _judge(
        self, verdict: str, feedback: str, score: float | None, auto_rollback: bool
    ) -> dict[str, Any]:
        state = self._load()
        rolled_back, note = False, ""
        backup_sha: str | None = None
        checkpoint_sha: str | None = None

        if verdict == "improvement":
            if self.git.is_repo():
                checkpoint_sha = self.git.commit(
                    f"chore(orchestra): review round {len(state.review_history) + 1} improvement",
                    add_all=True,
                )
                if checkpoint_sha is None:
                    logs = self.git.log(limit=1)
                    checkpoint_sha = logs[0]["sha"] if logs else None
            if checkpoint_sha is not None:
                state.last_good_checkpoint = checkpoint_sha
            state.current_stage = "refinement"
        elif (
            verdict == "degradation"
            and auto_rollback
            and state.last_good_checkpoint
            and self.git.is_repo()
        ):
            if not _GIT_SHA_RE.match(state.last_good_checkpoint):
                raise ValueError(f"Invalid checkpoint SHA: {state.last_good_checkpoint!r}")
            if self._is_of_this_draft(state.last_good_checkpoint):
                backup_sha = self._restore_checkpoint(state.last_good_checkpoint)
                rolled_back = True
            else:
                note = "The last good checkpoint is of another worktree: nothing was rolled back."

        entry: dict[str, Any] = {
            "round": len(state.review_history) + 1,
            "verdict": verdict,
            "score": score,
            "feedback": feedback,
            "checkpoint_sha": checkpoint_sha or state.last_good_checkpoint,
            "rolled_back": rolled_back,
            "backup_sha": backup_sha,
            "timestamp": datetime.now(UTC).isoformat(),
        }
        if note:
            entry["note"] = note
        state.review_history.append(entry)
        self._save(state)
        return entry
