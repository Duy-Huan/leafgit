"""`/api/versions`: versions of the active paper. There is no MCP tool."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from leafgit import versions
from leafgit.event_bus import EventBus, SyncEvent
from leafgit.github_repo import GitHubError


class VersionRequest(BaseModel):
    name: str
    message: str = ""


def version_router(active_project: Callable[[], Any], bus: EventBus) -> APIRouter:
    router = APIRouter(prefix="/api/versions")

    def _call(action: Callable[[], Any]) -> Any:
        try:
            return action()
        except (versions.VersionError, GitHubError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    def _done(message: str) -> None:
        name = active_project().name
        bus.publish_sync(SyncEvent(event_type="version", project=name, message=message, payload={}))

    @router.get("")
    def listing() -> dict[str, Any]:
        return {"versions": _call(lambda: versions.listing(active_project().path))}

    @router.post("/fetch")
    def fetch() -> dict[str, Any]:
        _call(lambda: versions.fetch(active_project().path))
        return listing()

    @router.post("", status_code=201)
    def create(req: VersionRequest) -> Any:
        done = _call(lambda: versions.create(active_project(), req.name, req.message))
        _done(f"Created version {req.name}")
        return done

    @router.get("/{name}/changes")
    def changes(name: str) -> dict[str, Any]:
        return {"changes": _call(lambda: versions.changes(active_project().path, name))}

    @router.post("/{name}/restore")
    def restore(name: str) -> dict[str, Any]:
        found = _call(lambda: versions.restore(active_project().path, name))
        _done(f"Went back to version {name}")
        return {"changes": found}

    @router.post("/{name}/release")
    def release(name: str) -> dict[str, Any]:
        url = _call(lambda: versions.release(active_project(), name))
        _done(f"Released version {name}")
        return {"url": url}

    return router
