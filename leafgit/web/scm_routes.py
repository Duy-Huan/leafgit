"""`/api/scm`, `/api/github`, `/api/vscode`: what the VS Code extension reads from the server.

No MCP tool mirrors these. Nothing here discards work, forces a push or manages servers.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel

from leafgit.git_ops import GitError, GitManager

WORKTREE = "WORKTREE"


class BranchRequest(BaseModel):
    name: str
    stash: bool = False


class IssueRequest(BaseModel):
    title: str
    body: str = ""


class PullRequest(BaseModel):
    title: str
    body: str = ""
    head: str
    base: str


def scm_router(active_project: Callable[[], Any]) -> APIRouter:
    router = APIRouter()

    def _guard(action: Callable[[], Any]) -> Any:
        """Run an action; Git and gh errors are messages for the user."""
        try:
            return action()
        except GitError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    def _gm() -> GitManager:
        return GitManager(active_project().path)

    def _scm() -> Any:
        return importlib.import_module("leafgit.scm")

    @router.get("/api/scm/files")
    def scm_files(ref: str = "HEAD") -> Any:
        return _guard(lambda: {"ref": ref, "files": _scm().list_files(_gm(), ref)})

    @router.get("/api/scm/file")
    def scm_file(path: str = Query(...), ref: str = "HEAD") -> Any:
        return _guard(lambda: {"ref": ref, "path": path, "content": _read(ref, path)})

    def _read(ref: str, path: str) -> str:
        scm = _scm()
        if ref != WORKTREE:
            text: str = scm.read_file(_gm(), ref, path)
            return text
        proj = active_project()
        rel = scm.clean_path(path)
        target = (proj.path / rel).resolve()
        if not target.is_relative_to(proj.path.resolve()) or not target.is_file():
            raise scm.ScmError(f"{rel} does not exist")
        if target.stat().st_size > scm.MAX_FILE_BYTES:
            raise scm.ScmError(f"{rel} is too large")
        data: bytes = target.read_bytes()
        if b"\0" in data:
            raise scm.ScmError(f"{rel} is a binary file")
        return data.decode("utf-8", errors="replace")

    @router.get("/api/scm/changes")
    def scm_changes() -> Any:
        return _guard(lambda: {"changes": _scm().changes(_gm())})

    @router.get("/api/scm/branches")
    def scm_branches() -> Any:
        return _guard(lambda: _scm().branches(_gm()))

    @router.post("/api/scm/branches/switch")
    def scm_switch(req: BranchRequest) -> Any:
        def _do_switch() -> dict[str, str]:
            from leafgit.compiler import clean_build_files
            from leafgit.worktree_registry import WorktreeRegistry

            proj = active_project()
            reg = WorktreeRegistry(proj.path)
            if reg.registry_file.exists():
                for rec in reg.list_records():
                    if rec.branch == req.name:
                        reg.set_active(rec.worktree_id)
                        return {"current": req.name}
                if reg.active() is not None:
                    reg.set_active("main")
            current = _scm().switch_branch(_gm(), req.name, stash=req.stash)
            # Clear stale .aux/.bbl/.toc from the previous branch so compile never fails on switch;
            # the PDF stays on screen until the next compile (it was deleted too before 1.30.0).
            clean_build_files(proj.path, keep_outputs=True)
            return {"current": current}

        return _guard(_do_switch)

    @router.post("/api/scm/branches", status_code=201)
    def scm_new_branch(req: BranchRequest) -> Any:
        def _do_create() -> dict[str, str]:
            from leafgit.worktree_registry import WorktreeRegistry

            current = _scm().new_branch(_gm(), req.name)
            reg = WorktreeRegistry(active_project().path)
            if reg.registry_file.exists() and reg.active() is not None:
                reg.set_active("main")  # as a switch does: the branch is in the main folder
            return {"current": current}

        return _guard(_do_create)

    @router.get("/api/scm/history")
    def scm_history(
        ref: str = "HEAD", path: str | None = None, skip: int = 0, limit: int = 30
    ) -> Any:
        return _guard(lambda: {"commits": _scm().history(_gm(), ref, path, skip, limit)})

    @router.get("/api/scm/commit")
    def scm_commit(ref: str = Query(...)) -> Any:
        return _guard(lambda: _scm().commit_files(_gm(), ref))

    def _hub() -> Any:
        module = importlib.import_module("leafgit.github_repo")
        return module.GitHubRepo(active_project().path)

    @router.get("/api/github/repo")
    def github_repo() -> Any:
        return _guard(lambda: {"slug": _hub().slug, **_hub().info()})

    @router.get("/api/github/issues")
    def github_issues(state: str = "open") -> Any:
        return _guard(lambda: {"issues": _hub().issues(state)})

    @router.get("/api/github/issues/{number}")
    def github_issue(number: int) -> Any:
        return _guard(lambda: _hub().issue(number))

    @router.post("/api/github/issues", status_code=201)
    def github_new_issue(req: IssueRequest) -> Any:
        return _guard(lambda: {"url": _hub().create_issue(req.title, req.body)})

    @router.get("/api/github/pulls")
    def github_pulls(state: str = "open") -> Any:
        return _guard(lambda: {"pulls": _hub().pulls(state)})

    @router.get("/api/github/pulls/{number}")
    def github_pull(number: int) -> Any:
        return _guard(lambda: _hub().pull(number))

    @router.post("/api/github/pulls", status_code=201)
    def github_new_pull(req: PullRequest) -> Any:
        body = (req.title, req.body, req.head, req.base)
        return _guard(lambda: {"url": _hub().create_pull(*body)})

    @router.get("/api/vscode/info")
    def vscode_info() -> Any:
        vsix = importlib.import_module("leafgit.vsix")
        try:
            meta = vsix.manifest(vsix.source_dir())
        except vsix.VsixError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {**meta, "extension_id": f"{meta['publisher']}.{meta['name']}"}

    @router.get("/api/vscode/extension.vsix")
    def vscode_vsix() -> Response:
        vsix = importlib.import_module("leafgit.vsix")
        try:
            name, data = vsix.build()
        except vsix.VsixError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return Response(
            data,
            media_type="application/octet-stream",
            headers={"content-disposition": f'attachment; filename="{name}"'},
        )

    return router
