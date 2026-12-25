"""`/api/skills` (what agents can use) and `/api/skill-files` (the tree of `skills/`).

Creating, moving and deleting is for the author in the Web UI; MCP has no tool for it.
`worktree` is the one the chat works in: its unmerged skills are part of the list.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from leafgit import skill_files
from leafgit.event_bus import EventBus, SyncEvent
from leafgit.fsutil import os_error_text
from leafgit.skill_auto import auto_skills
from leafgit.skills_manager import SkillChanged, SkillsManager, suggest_skills


class SaveSkillRequest(BaseModel):
    content: str = ""
    expected: str | None = None


class SaveFileRequest(BaseModel):
    path: str
    content: str
    expected: str = ""
    description: str | None = None
    worktree: str = ""


class AutoSkillRequest(BaseModel):
    """A message as it stands in the chat box."""

    prompt: str = Field("", max_length=200_000)
    worktree: str = ""
    provider: str = ""
    skills: list[str] = Field(default_factory=list, max_length=24)
    review: bool = False


class NewSkillRequest(BaseModel):
    name: str
    folder: str = ""
    description: str = ""
    source: str = ""
    worktree: str = ""


class NewFolderRequest(BaseModel):
    path: str
    worktree: str = ""


class MoveRequest(BaseModel):
    path: str
    new_path: str
    worktree: str = ""


class DeleteRequest(BaseModel):
    path: str
    files: list[str]
    worktree: str = ""


@contextmanager
def _errors() -> Iterator[None]:
    try:
        yield
    except (SkillChanged, FileExistsError) as exc:
        raise HTTPException(status_code=409, detail=os_error_text(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=os_error_text(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=os_error_text(exc)) from exc
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=400, detail=os_error_text(exc)) from exc


def skills_router(
    active_project: Callable[[], Any], bus: EventBus, skill_auto_on: Callable[[], bool]
) -> APIRouter:
    router = APIRouter()

    def _manager(worktree: str = "") -> SkillsManager:
        return SkillsManager.at(active_project().path, worktree or None)

    def _changed(message: str, path: str) -> None:
        bus.publish_sync(
            SyncEvent(
                event_type="file_saved",
                project=active_project().name,
                message=message,
                payload={"path": path},
            )
        )

    @router.get("/api/skills")
    def list_skills(worktree: str = Query("")) -> dict[str, Any]:
        with _errors():
            return {"project": active_project().name, **skill_files.tree(_manager(worktree))}

    @router.get("/api/skills/suggest")
    def suggest(worktree: str = Query("")) -> dict[str, Any]:
        from leafgit.orchestra import PaperOrchestra

        paper = active_project().path
        stage = PaperOrchestra(paper).status().current_stage
        skills = suggest_skills(stage, worktree, thesis=(paper / "chapters").is_dir())
        return {"stage": stage, "worktree": worktree, "skills": skills}

    @router.post("/api/skills/auto")
    def auto(req: AutoSkillRequest) -> dict[str, Any]:
        """What Skill auto would add to this message, and why (sends nothing)."""
        if not skill_auto_on():
            return {"on": False, "skills": []}
        picked = auto_skills(
            _manager(req.worktree),
            req.prompt,
            active_project().main_tex,
            worktree=req.worktree,
            attached=req.skills,
            review_attached=req.review,
            provider=req.provider,
        )
        return {"on": True, "skills": picked}

    # A skill's name is its path when two skills are called the same, so it may hold a `/`.
    @router.get("/api/skills/{skill_name:path}")
    def get_skill(skill_name: str, worktree: str = Query("")) -> dict[str, str]:
        with _errors():
            return {"name": skill_name, "content": _manager(worktree).get_skill(skill_name)}

    @router.put("/api/skills/{skill_name:path}")
    def save_skill(skill_name: str, req: SaveSkillRequest) -> dict[str, Any]:
        with _errors():
            return _manager().save_skill(skill_name, req.content, expected=req.expected)

    @router.delete("/api/skills/{skill_name:path}")
    def delete_skill(skill_name: str) -> dict[str, Any]:
        with _errors():
            if not _manager().delete_skill(skill_name):
                raise FileNotFoundError(f"Repo skill '{skill_name}' not found.")
        return {"deleted": skill_name}

    @router.get("/api/skill-files")
    def read_file(path: str = Query(...), worktree: str = Query("")) -> dict[str, Any]:
        with _errors():
            return skill_files.read(_manager(worktree), path)

    @router.put("/api/skill-files")
    def save_file(req: SaveFileRequest) -> dict[str, Any]:
        with _errors():
            saved = skill_files.write(
                _manager(req.worktree),
                req.path,
                req.content,
                expected=req.expected,
                description=req.description,
            )
        _changed(f"Saved {saved['path']}", saved["path"])
        return saved

    @router.post("/api/skill-files/skill", status_code=201)
    def new_skill(req: NewSkillRequest) -> dict[str, Any]:
        with _errors():
            made = skill_files.create_skill(
                _manager(req.worktree),
                req.name,
                folder=req.folder,
                description=req.description,
                source=req.source,
            )
        _changed(f"Created {made['path']}", made["path"])
        return made

    @router.post("/api/skill-files/folder", status_code=201)
    def new_folder(req: NewFolderRequest) -> dict[str, str]:
        with _errors():
            path = skill_files.create_folder(_manager(req.worktree), req.path)
        _changed(f"Created {path}", path)
        return {"path": path}

    @router.post("/api/skill-files/move")
    def move(req: MoveRequest) -> dict[str, str]:
        with _errors():
            path = skill_files.move(_manager(req.worktree), req.path, req.new_path)
        _changed(f"Moved {req.path} -> {path}", path)
        return {"path": path}

    @router.get("/api/skill-files/deletion")
    def deletion(path: str = Query(...), worktree: str = Query("")) -> dict[str, Any]:
        """What deleting `path` would take; `POST /delete` must name the same files."""
        with _errors():
            return {"path": path, "files": skill_files.what_goes(_manager(worktree), path)}

    @router.post("/api/skill-files/delete")
    def delete(req: DeleteRequest) -> dict[str, str]:
        with _errors():
            skill_files.delete(_manager(req.worktree), req.path, req.files)
        _changed(f"Deleted {req.path}", req.path)
        return {"deleted": req.path}

    return router
