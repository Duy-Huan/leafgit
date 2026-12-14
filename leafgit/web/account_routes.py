"""`/api/account`: GitHub as the LeafGit account. There is no MCP tool."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from leafgit import account
from leafgit.git_ops import GitError
from leafgit.github_repo import GitHubError
from leafgit.registry import get_default_config_dir
from leafgit.scaffold import ScaffoldError


class AccountSetupRequest(BaseModel):
    confirm: bool = False


class AccountCloneRequest(BaseModel):
    name: str
    github: str
    parent: str = ""


def account_router(configured: Path | None) -> APIRouter:
    config_dir = configured or get_default_config_dir()
    router = APIRouter(prefix="/api/account")

    def _call(action: Callable[[], Any]) -> Any:
        try:
            return action()
        except (GitError, GitHubError, ScaffoldError, ValueError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("")
    def status() -> dict[str, Any]:
        return account.status(config_dir)

    @router.post("/setup")
    def setup(req: AccountSetupRequest) -> dict[str, Any]:
        if not req.confirm:
            raise HTTPException(status_code=400, detail="Confirm that LeafGit may create it.")
        _call(lambda: account.setup(config_dir))
        return status()

    @router.post("/sync")
    def sync() -> Any:
        return _call(lambda: account.sync(config_dir))

    @router.post("/clone", status_code=201)
    def clone(req: AccountCloneRequest) -> Any:
        parent = Path(req.parent.strip()) if req.parent.strip() else None
        return _call(lambda: account.clone_project(config_dir, req.name, req.github, parent))

    @router.post("/off")
    def off() -> dict[str, Any]:
        _call(lambda: account.forget(config_dir))
        return status()

    return router
