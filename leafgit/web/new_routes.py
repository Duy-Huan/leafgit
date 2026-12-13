"""`/api/templates` and `/api/projects/new`: the Web UI side of `lgit new`."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

from leafgit import remotes, template_store
from leafgit.github_repo import GitHubError
from leafgit.overleaf_wrapper import OverleafError
from leafgit.registry import (
    Language,
    ProjectRegistry,
    RegistryError,
    default_projects_dir,
    get_default_config_dir,
)
from leafgit.scaffold import ScaffoldError, create_project, list_templates
from leafgit.zip_import import ZipImportError


class NewProjectRequest(BaseModel):
    name: str
    parent: str
    template: str | None = None
    overleaf_id: str | None = None
    memory: bool = True
    language: Language = "en"
    github_repo: str | None = None


class PrivateRequest(BaseModel):
    confirm: bool = False


class RemoteRequest(BaseModel):
    mode: remotes.Mode
    value: str = ""
    visibility: remotes.Visibility = "public"  # of a new GitHub repository
    confirm: bool = False  # the author ticked that this may be created on their account


def new_router(config_dir: Path | None) -> APIRouter:
    router = APIRouter()

    def _config() -> Path:
        return config_dir or get_default_config_dir()

    @router.get("/api/templates")
    def templates_api() -> dict[str, Any]:
        # `parent` is the default folder on the computer that creates the project.
        return {"templates": list_templates(_config()), "parent": str(default_projects_dir())}

    @router.post("/api/templates", status_code=201)
    def add_template_api(
        name: str = Form(...),
        file: UploadFile | None = File(None),  # noqa: B008
        overleaf_id: str = Form(""),
    ) -> dict[str, Any]:
        try:
            return template_store.add_template(
                _config(), name.strip(), file.file if file else None, overleaf_id.strip() or None
            )
        except (ScaffoldError, ZipImportError, OverleafError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.delete("/api/templates/{name}")
    def remove_template_api(name: str) -> dict[str, Any]:
        try:
            template_store.remove_template(_config(), name)
        except ScaffoldError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"removed": name}

    @router.post("/api/projects/new", status_code=201)
    def new_project_api(req: NewProjectRequest) -> dict[str, Any]:
        try:
            return create_project(
                req.name.strip(),
                Path(req.parent.strip()),
                _config(),
                req.template or None,
                (req.overleaf_id or "").strip() or None,
                req.memory,
                language=req.language,
                github_repo=(req.github_repo or "").strip() or None,
            )
        except ScaffoldError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # The three optional remotes, one request each so every step reports and retries alone.
    def _registry() -> ProjectRegistry:
        return ProjectRegistry(_config())

    @router.get("/api/remotes/options")
    def remote_options_api() -> dict[str, Any]:
        return remotes.options(_registry())

    @router.get("/api/projects/{name}/remotes")
    def remote_status_api(name: str) -> dict[str, Any]:
        try:
            return {"steps": remotes.status(_registry(), name)}
        except RegistryError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.get("/api/projects/{name}/visibility")
    def visibility_api(name: str, refresh: bool = False) -> dict[str, str]:
        try:
            proj = _registry().get_project(name)
        except RegistryError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return remotes.repo_visibility(proj.path, refresh)

    @router.post("/api/projects/{name}/visibility/private")
    def make_private_api(name: str, req: PrivateRequest) -> dict[str, str]:
        if not req.confirm:
            raise HTTPException(status_code=400, detail="Confirm making it private.")
        try:
            return remotes.make_private(_registry(), name)
        except RegistryError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (remotes.RemoteError, GitHubError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/projects/{name}/remotes/{service}")
    def remote_setup_api(name: str, service: remotes.Remote, req: RemoteRequest) -> dict[str, Any]:
        if req.mode == "create" and not req.confirm:
            raise HTTPException(
                status_code=400,
                detail=f"Tick that LeafGit may create it on your {remotes.LABELS[service]}.",
            )
        try:
            return remotes.set_up(_registry(), name, service, req.mode, req.value, req.visibility)
        except RegistryError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except remotes.RemoteError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # A template ZIP is uploaded, so this one is a form instead of JSON.
    @router.post("/api/projects/new-zip", status_code=201)
    def new_from_zip_api(
        name: str = Form(...),
        parent: str = Form(...),
        file: UploadFile = File(...),  # noqa: B008
        memory: bool = Form(True),
        save_template: str = Form(""),
        language: Language = Form("en"),  # noqa: B008
    ) -> dict[str, Any]:
        try:
            return create_project(
                name.strip(),
                Path(parent.strip()),
                _config(),
                memory=memory,
                language=language,
                zip_file=file.file,
                save_template=save_template.strip() or None,
            )
        except ScaffoldError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return router
