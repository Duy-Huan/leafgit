"""`/api/worktrees/*`: native local Git worktree management for the active paper."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from leafgit.event_bus import EventBus, SyncEvent
from leafgit.worktree_lifecycle import WorkspacePinRegistry, cleanup_worktree
from leafgit.worktree_manager import (
    WorktreeError,
    create_worktree,
    worktree_status_summary,
)
from leafgit.worktree_registry import WorktreeRegistry, WorktreeRegistryError


class CreateWorktreeRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    base_ref: str = Field("HEAD", max_length=120)
    activate: bool = True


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
            item["active_runs"] = pins.active_runs(item["worktree_id"])
        return {"project": proj.name, **summary}

    @router.post("/api/worktrees", status_code=201)
    async def create_worktree_api(req: CreateWorktreeRequest) -> dict[str, Any]:
        proj = active_project()
        try:
            record = create_worktree(
                proj.path, req.name, base_ref=req.base_ref, activate=req.activate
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
            record = WorktreeRegistry(proj.path).set_active(worktree_id)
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
            result = cleanup_worktree(proj.path, worktree_id, pins, force=force)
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

    return router
