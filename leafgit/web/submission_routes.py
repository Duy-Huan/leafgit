"""`/api/submissions`: paper submission lifecycle and Revise Mode controls.

There is no MCP tool for locking submissions or logging peer-review decisions;
those stay under the author's direct control in the Web UI and CLI.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from leafgit import pre_submit, submissions
from leafgit.compiler import pdf_path_for, revise_pdf_path_for
from leafgit.event_bus import EventBus, SyncEvent
from leafgit.git_ops import GitManager


class SubmitPaperRequest(BaseModel):
    venue: str = ""
    round: int | None = None
    version_label: str = ""
    note: str = ""
    auto_commit: bool = False
    publish_release: bool = False
    tag_name: str | None = None


class DecisionRequest(BaseModel):
    submission_id: str | None = None
    decision: str
    note: str = ""
    enter_revise_mode: bool | None = None


class ReviseModeRequest(BaseModel):
    enabled: bool | None = None
    baseline_id: str | None = None
    color_hex: str | None = None
    show_deletions: bool | None = None


class PreCheckRequest(BaseModel):
    double_blind: bool | None = None
    max_pages: int | None = None
    max_words: int | None = None
    venue_preset: str = "custom"


def submission_router(
    active_project: Callable[[], Any],
    bus: EventBus,
    workspace_root: Callable[[Any], Any] | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/submissions")

    def _call(action: Callable[[], Any]) -> Any:
        try:
            return action()
        except submissions.SubmissionError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    def _emit(project_name: str, message: str, payload: dict[str, Any]) -> None:
        bus.publish_sync(
            SyncEvent(
                event_type="submission",
                project=project_name,
                message=message,
                payload=payload,
            )
        )

    def _payload(proj: Any, state: submissions.SubmissionState) -> dict[str, Any]:
        ws = workspace_root(proj) if workspace_root is not None else proj.path
        git = GitManager(proj.path)
        has_origin = git.run_raw(["remote", "get-url", "origin"]).returncode == 0
        return {
            **state.model_dump(mode="json"),
            "preset_colors": [
                {"hex": hex_code, "label": label} for hex_code, label in submissions.PRESET_COLORS
            ],
            "has_origin": has_origin,
            "dirty_files": submissions._dirty_manuscript_files(git),
            "clean_pdf_exists": pdf_path_for(ws, proj.main_tex).exists(),
            "revise_pdf_exists": revise_pdf_path_for(ws, proj.main_tex).exists(),
            "venue_presets": [{"key": k, **v} for k, v in pre_submit.VENUE_PRESETS.items()],
        }

    @router.get("")
    def get_submissions() -> dict[str, Any]:
        proj = active_project()
        state = _call(lambda: submissions.load_state(proj.path))
        return _payload(proj, state)

    @router.post("/submit", status_code=201)
    def submit_paper(req: SubmitPaperRequest) -> dict[str, Any]:
        proj = active_project()
        res = _call(
            lambda: submissions.submit_paper(
                proj,
                venue=req.venue,
                round_num=req.round,
                version_label=req.version_label,
                note=req.note,
                auto_commit=req.auto_commit,
                publish_release=req.publish_release,
                tag_name=req.tag_name,
            )
        )
        _emit(proj.name, f"Locked submission {res['record']['tag']}", {"record": res["record"]})
        state = submissions.SubmissionState.model_validate(res["state"])
        return {**res, "state": _payload(proj, state)}

    @router.post("/decision")
    def log_decision(req: DecisionRequest) -> dict[str, Any]:
        proj = active_project()
        record, state = _call(
            lambda: submissions.log_decision(
                proj.path,
                decision=req.decision,
                submission_id=req.submission_id,
                note=req.note,
                enter_revise_mode=req.enter_revise_mode,
            )
        )
        _emit(
            proj.name,
            f"Decision {record.decision.status} for {record.tag}",
            {"record": record.model_dump(mode="json")},
        )
        return {"record": record.model_dump(mode="json"), "state": _payload(proj, state)}

    @router.patch("/revise-mode")
    def update_revise_mode(req: ReviseModeRequest) -> dict[str, Any]:
        proj = active_project()
        state = _call(
            lambda: submissions.configure_revise_mode(
                proj.path,
                enabled=req.enabled,
                baseline_id=req.baseline_id,
                color_hex=req.color_hex,
                show_deletions=req.show_deletions,
            )
        )
        _emit(
            proj.name,
            "Revise Mode enabled" if state.revise.enabled else "Revise Mode updated",
            {"revise": state.revise.model_dump(mode="json")},
        )
        return {"state": _payload(proj, state)}

    @router.post("/precheck")
    def precheck_submission(req: PreCheckRequest) -> dict[str, Any]:
        """Optional advisory pre-submission quality & double-blind check (never blocks lock)."""
        proj = active_project()
        ws = workspace_root(proj) if workspace_root is not None else proj.path
        report = pre_submit.run_pre_submit_check(
            ws,
            proj.main_tex,
            double_blind=req.double_blind,
            max_pages=req.max_pages,
            max_words=req.max_words,
            venue_preset=req.venue_preset,
        )
        return report.model_dump(mode="json")

    return router
