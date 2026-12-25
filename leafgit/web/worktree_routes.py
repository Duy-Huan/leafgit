"""`/api/worktrees/*`: native local Git worktree management for the active paper."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from leafgit.agent_runner import AgentError
from leafgit.event_bus import EventBus, SyncEvent
from leafgit.worktree_lifecycle import WorkspacePinRegistry, cleanup_worktree
from leafgit.worktree_manager import (
    WorktreeError,
    create_worktree,
    worktree_status_summary,
)
from leafgit.worktree_merge import (
    abort_worktree_merge,
    ai_resolve_conflicts,
    apply_conflict_resolutions,
    commit_worktree,
    list_conflicts,
    merge_preview,
    merge_selected,
    merge_state,
    merge_to_main,
    resolve_conflict_regions,
    sync_from_main,
    validate_merge,
    worktree_diff,
)
from leafgit.worktree_registry import WorktreeRegistry, WorktreeRegistryError


class CreateWorktreeRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    base_ref: str = Field("HEAD", max_length=120)
    activate: bool = True


class ResolveConflictsRequest(BaseModel):
    provider: str = "claude"
    model: str | None = None


class ApplyResolutionsRequest(BaseModel):
    resolutions: dict[str, str]
    commit: bool = True


class MergeWorktreeRequest(BaseModel):
    compile_check: bool = False
    auto_commit: bool = False
    # path -> how to settle a conflict with main's uncommitted edit (see worktree_merge)
    local_resolutions: dict[str, Any] = Field(default_factory=dict)


class MergeSelectedRequest(BaseModel):
    # path -> "all" or the hunk ids taken from GET .../merge-preview
    selection: dict[str, Any]
    # path -> how to settle its conflicts with main (see worktree_merge.merge_selected)
    resolutions: dict[str, Any] = Field(default_factory=dict)
    expect_head: str | None = Field(None, max_length=64)
    expect_main: str | None = Field(None, max_length=64)
    compile_check: bool = False
    local_resolutions: dict[str, Any] = Field(default_factory=dict)


class ResolveRegionsRequest(BaseModel):
    # path -> one choice per conflict region, or {"take": "ours" | "theirs"}
    choices: dict[str, Any]
    commit: bool = True


class CommitWorktreeRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=300)


def worktree_router(
    active_project: Callable[[], Any],
    bus: EventBus,
    pins: WorkspacePinRegistry,
) -> APIRouter:
    router = APIRouter()

    @router.get("/api/worktrees")
    def list_worktrees() -> dict[str, Any]:
        proj = active_project()
        try:
            summary = worktree_status_summary(proj.path)
        except WorktreeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        for item in summary["worktrees"]:
            item["merge_state"] = merge_state(proj.path, item["rel_path"], item["branch"])
            item["active_runs"] = pins.active_runs(item["worktree_id"])
        return {"project": proj.name, **summary}

    @router.post("/api/worktrees", status_code=201)
    async def create_worktree_api(req: CreateWorktreeRequest) -> dict[str, Any]:
        proj = active_project()
        try:
            record = await asyncio.to_thread(
                create_worktree, proj.path, req.name, base_ref=req.base_ref, activate=req.activate
            )
        except (WorktreeError, WorktreeRegistryError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await bus.publish(
            SyncEvent(
                event_type="worktree_updated",
                project=proj.name,
                message=f"Created worktree {record.name} ({record.branch})",
                payload=record.model_dump(mode="json"),
            )
        )
        return {"project": proj.name, "worktree": record.model_dump(mode="json")}

    @router.post("/api/worktrees/{worktree_id}/activate")
    async def activate_worktree_api(worktree_id: str) -> dict[str, Any]:
        proj = active_project()
        try:
            asked = WorktreeRegistry(proj.path).get(worktree_id)
            if asked and not (proj.path / asked.rel_path).is_dir():
                raise WorktreeRegistryError(f"The folder {asked.rel_path} is gone from the disk.")
            record = await asyncio.to_thread(WorktreeRegistry(proj.path).set_active, worktree_id)
        except WorktreeRegistryError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        label = record.name if record else "main"
        await bus.publish(
            SyncEvent(
                event_type="worktree_updated",
                project=proj.name,
                message=f"Switched active workspace to {label}",
                payload={"active_worktree_id": record.worktree_id if record else None},
            )
        )
        return {
            "project": proj.name,
            "active_worktree_id": record.worktree_id if record else None,
            "worktree": record.model_dump(mode="json") if record else None,
        }

    @router.delete("/api/worktrees/{worktree_id}")
    async def delete_worktree_api(worktree_id: str, force: bool = Query(False)) -> dict[str, Any]:
        proj = active_project()
        try:
            result = await asyncio.to_thread(
                cleanup_worktree, proj.path, worktree_id, pins, force=force
            )
        except (WorktreeError, WorktreeRegistryError) as exc:
            status = 409 if "active" in str(exc) else 400
            raise HTTPException(status_code=status, detail=str(exc)) from exc
        await bus.publish(
            SyncEvent(
                event_type="worktree_updated",
                project=proj.name,
                message=f"Removed worktree {worktree_id}",
                payload=result,
            )
        )
        return {"project": proj.name, **result}

    @router.get("/api/worktrees/{worktree_id}/diff")
    def diff_worktree_api(worktree_id: str) -> dict[str, Any]:
        proj = active_project()
        try:
            return {"project": proj.name, **worktree_diff(proj.path, worktree_id)}
        except WorktreeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/worktrees/{worktree_id}/sync-from-main")
    def sync_worktree_api(worktree_id: str) -> dict[str, Any]:
        proj = active_project()
        try:
            return {"project": proj.name, **sync_from_main(proj.path, worktree_id)}
        except WorktreeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/worktrees/{worktree_id}/resolve-conflicts")
    def resolve_worktree_conflicts_api(
        worktree_id: str, req: ResolveConflictsRequest
    ) -> dict[str, Any]:
        proj = active_project()
        try:
            res = ai_resolve_conflicts(
                proj.path, worktree_id, provider=req.provider, model=req.model
            )
        except WorktreeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except AgentError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {"project": proj.name, **res}

    @router.post("/api/worktrees/{worktree_id}/apply-resolutions")
    def apply_worktree_resolutions_api(
        worktree_id: str, req: ApplyResolutionsRequest
    ) -> dict[str, Any]:
        proj = active_project()
        try:
            res = apply_conflict_resolutions(
                proj.path, worktree_id, req.resolutions, commit=req.commit
            )
        except WorktreeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"project": proj.name, **res}

    @router.post("/api/worktrees/{worktree_id}/commit")
    async def commit_worktree_api(worktree_id: str, req: CommitWorktreeRequest) -> dict[str, Any]:
        proj = active_project()
        try:
            res = await asyncio.to_thread(commit_worktree, proj.path, worktree_id, req.message)
        except WorktreeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await bus.publish(
            SyncEvent(
                event_type="git_commit",
                project=proj.name,
                message=f"Committed {res['commit'] or 'clean'} in {worktree_id}",
                payload=res,
            )
        )
        return {"project": proj.name, **res}

    @router.post("/api/worktrees/{worktree_id}/abort-merge")
    def abort_worktree_merge_api(worktree_id: str) -> dict[str, Any]:
        proj = active_project()
        try:
            res = abort_worktree_merge(proj.path, worktree_id)
        except WorktreeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"project": proj.name, **res}

    @router.post("/api/worktrees/{worktree_id}/validate")
    def validate_worktree_api(worktree_id: str, req: MergeWorktreeRequest) -> dict[str, Any]:
        proj = active_project()
        try:
            res = validate_merge(
                proj.path,
                worktree_id,
                compile_check=req.compile_check,
                auto_commit=req.auto_commit,
                main_tex=proj.main_tex,
                engine=proj.engine,
            )
        except WorktreeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"project": proj.name, **res}

    @router.post("/api/worktrees/{worktree_id}/merge")
    async def merge_worktree_api(worktree_id: str, req: MergeWorktreeRequest) -> dict[str, Any]:
        proj = active_project()
        try:
            res = await asyncio.to_thread(
                merge_to_main,
                proj.path,
                worktree_id,
                compile_check=req.compile_check,
                auto_commit=req.auto_commit,
                main_tex=proj.main_tex,
                engine=proj.engine,
                local_resolutions=req.local_resolutions,
            )
        except WorktreeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not res["merged"]:
            return {"project": proj.name, **res}
        await bus.publish(
            SyncEvent(
                event_type="worktree_merged",
                project=proj.name,
                message=f"Merged {worktree_id} into {res['into']}'s files; not committed",
                payload=res,
            )
        )
        return {"project": proj.name, **res}

    @router.get("/api/worktrees/{worktree_id}/conflicts")
    def list_conflicts_api(worktree_id: str) -> dict[str, Any]:
        proj = active_project()
        try:
            res = list_conflicts(proj.path, worktree_id)
        except WorktreeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"project": proj.name, **res}

    @router.post("/api/worktrees/{worktree_id}/resolve-regions")
    def resolve_regions_api(worktree_id: str, req: ResolveRegionsRequest) -> dict[str, Any]:
        proj = active_project()
        try:
            res = resolve_conflict_regions(proj.path, worktree_id, req.choices, commit=req.commit)
        except WorktreeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"project": proj.name, **res}

    @router.get("/api/worktrees/{worktree_id}/merge-preview")
    def merge_preview_api(worktree_id: str) -> dict[str, Any]:
        proj = active_project()
        try:
            res = merge_preview(proj.path, worktree_id)
        except WorktreeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"project": proj.name, **res}

    @router.post("/api/worktrees/{worktree_id}/merge-selected")
    async def merge_selected_api(worktree_id: str, req: MergeSelectedRequest) -> dict[str, Any]:
        proj = active_project()
        try:
            res = await asyncio.to_thread(
                merge_selected,
                proj.path,
                worktree_id,
                req.selection,
                resolutions=req.resolutions,
                expect_head=req.expect_head,
                expect_main=req.expect_main,
                compile_check=req.compile_check,
                main_tex=proj.main_tex,
                engine=proj.engine,
                local_resolutions=req.local_resolutions,
            )
        except WorktreeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not res["merged"]:
            return {"project": proj.name, **res}
        what = "selected changes of " if res["partial"] else ""
        await bus.publish(
            SyncEvent(
                event_type="worktree_merged",
                project=proj.name,
                message=f"Merged {what}{worktree_id} into {res['into']}'s files; not committed",
                payload=res,
            )
        )
        return {"project": proj.name, **res}

    return router
