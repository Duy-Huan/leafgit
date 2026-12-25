"""`/api/fs/browse`, `/api/github/repos`, `/api/projects/import/*`, `/api/import-jobs/*`, delete."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Query
from pydantic import BaseModel

from leafgit.event_bus import EventBus, SyncEvent
from leafgit.project_lifecycle import (
    GitHubAuthError,
    GitHubCloneJob,
    JobRegistry,
    LifecycleError,
    ProjectNotFoundError,
    bootstrap_project,
    browse_folders,
    delete_check,
    delete_project,
    list_github_repos,
    prepare_clone_target,
)
from leafgit.registry import (
    ProjectConfig,
    ProjectRegistry,
    default_projects_dir,
    get_default_config_dir,
)


class ImportLocalRequest(BaseModel):
    path: str
    init_git_if_missing: bool = False
    project_name: str = ""


class ImportGitHubRequest(BaseModel):
    repo_url: str
    target_dir: str = ""
    branch: str = ""
    auth_token: str = ""
    project_name: str = ""


def count_active_runs(
    proj: ProjectConfig,
    pty_manager: Any,
    agent_locks: dict[str, Any],
    session_store: Any,
) -> int:
    """Count active PTY terminals or agent runs inside this project or its worktrees."""
    root = proj.path.resolve()
    count = 0
    for sess in pty_manager.list_sessions():
        cwd = sess.get("cwd") or ""
        if sess.get("alive") and cwd and Path(cwd).expanduser().resolve().is_relative_to(root):
            count += 1
    locked = [key for key, lock in agent_locks.items() if lock.locked()]
    if locked:
        project_sessions = {
            ident
            for item in session_store.list_sessions(project=proj.name, limit=200)
            for ident in (item.session_uid, str(item.id))
            if ident
        }
        for key in locked:
            if key.startswith("fix:"):
                if Path(key[4:]).expanduser().resolve().is_relative_to(root):
                    count += 1
            elif key in project_sessions:
                count += 1
    return count


def project_router(
    config_dir: Path | None,
    bus: EventBus,
    pty_manager: Any,
    agent_locks: dict[str, Any],
    session_store: Any,
    stop_vscode: Callable[[], None],
) -> APIRouter:
    """Project lifecycle endpoints: browse, import local/GitHub, delete-check, delete."""
    router = APIRouter()
    jobs = JobRegistry()

    def _config() -> Path:
        return config_dir or get_default_config_dir()

    def _registry() -> ProjectRegistry:
        return ProjectRegistry(_config())

    @router.get("/api/fs/browse")
    def fs_browse(path: str = "") -> dict[str, Any]:
        try:
            return browse_folders(_registry(), path)
        except LifecycleError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/projects/import/local", status_code=201)
    def import_local_api(req: ImportLocalRequest) -> dict[str, Any]:
        try:
            res = bootstrap_project(
                _registry(),
                req.path,
                name=req.project_name,
                init_git=req.init_git_if_missing,
            )
        except LifecycleError as exc:
            status = 409 if "Already a project" in str(exc) else 400
            raise HTTPException(status_code=status, detail=str(exc)) from exc
        bus.publish_sync(
            SyncEvent(
                event_type="project_switched",
                project=res["name"],
                message=f"Imported {res['name']}",
            )
        )
        return res

    @router.get("/api/github/repos")
    def github_repos_api(x_github_token: str = Header(default="")) -> dict[str, Any]:
        try:
            repos = list_github_repos(token=x_github_token.strip())
        except GitHubAuthError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        except LifecycleError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return {"repos": repos, "default_root": str(default_projects_dir())}

    @router.post("/api/projects/import/github", status_code=202)
    def import_github_api(req: ImportGitHubRequest) -> dict[str, Any]:
        reg = _registry()
        try:
            target = prepare_clone_target(reg, req.repo_url, req.target_dir, default_projects_dir())
        except LifecycleError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        def _on_event(payload: dict[str, Any]) -> None:
            proj_name = str(payload.get("project", {}).get("name") or "") or None
            status = str(payload.get("status", ""))
            bus.publish_sync(
                SyncEvent(
                    event_type="import_progress",
                    project=proj_name,
                    message=f"Import {status} ({payload.get('percent', 0)}%)",
                    payload=payload,
                )
            )
            if status == "done" and proj_name:
                bus.publish_sync(
                    SyncEvent(
                        event_type="project_switched",
                        project=proj_name,
                        message=f"Imported {proj_name}",
                    )
                )

        job = GitHubCloneJob(
            reg,
            req.repo_url.strip(),
            target,
            branch=req.branch.strip(),
            token=req.auth_token.strip(),
            name=req.project_name.strip(),
            on_event=_on_event,
        )
        try:
            jobs.add(job)
        except LifecycleError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"import_job_id": job.id, **job.snapshot()}

    @router.get("/api/import-jobs/{job_id}")
    def get_import_job_api(job_id: str) -> dict[str, Any]:
        try:
            job = jobs.get(job_id)
        except LifecycleError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"import_job_id": job.id, **job.snapshot()}

    @router.delete("/api/import-jobs/{job_id}")
    def cancel_import_job_api(job_id: str) -> dict[str, Any]:
        try:
            job = jobs.get(job_id)
        except LifecycleError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        job.cancel()
        return {"import_job_id": job.id, **job.snapshot()}

    @router.get("/api/projects/{name}/delete-check")
    def project_delete_check_api(name: str) -> dict[str, Any]:
        try:
            proj = _registry().get_project(name)
        except ProjectNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        active = count_active_runs(proj, pty_manager, agent_locks, session_store)
        return {"project": name, "path": str(proj.path), **delete_check(proj, active)}

    @router.delete("/api/projects/{name}")
    def project_delete_api(name: str, mode: str = Query("unregister")) -> dict[str, Any]:
        reg = _registry()
        try:
            proj = reg.get_project(name)
        except ProjectNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        active = (
            0
            if mode == "unregister"
            else count_active_runs(proj, pty_manager, agent_locks, session_store)
        )
        try:
            result = delete_project(
                reg,
                name,
                mode,
                _config(),
                active_runs=active,
                before_delete=lambda _p: stop_vscode(),
            )
        except LifecycleError as exc:
            status = 409 if "still running" in str(exc) else 400
            raise HTTPException(status_code=status, detail=str(exc)) from exc
        bus.publish_sync(
            SyncEvent(
                event_type="project_switched",
                project=None,
                message=f"Removed project {name} ({mode})",
            )
        )
        return result

    return router
