"""Which Overleaf project and NotebookLM notebook a paper uses.

The author picks them from their own account and the choice is locked. LeafGit never creates
either one, and refuses an id the account does not list.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal, get_args

from leafgit.git_ops import GitManager
from leafgit.notebooklm_bridge import NotebookLMBridge
from leafgit.overleaf_wrapper import OverleafClient
from leafgit.registry import ProjectConfig, ProjectRegistry
from leafgit.sync_engine import OVERLEAF_BRANCH

Service = Literal["overleaf", "notebooklm"]
SERVICES: tuple[Service, ...] = get_args(Service)
UNLINKED = ("", "none", "local_only")


class LinkError(ValueError):
    """The link was refused: locked, unknown id or unknown service."""


def _service(name: str) -> Service:
    for service in SERVICES:
        if name == service:
            return service
    raise LinkError(f"Unknown service '{name}': use {' or '.join(SERVICES)}.")


def current(proj: ProjectConfig) -> dict[str, dict[str, Any]]:
    """What the project is linked to now, per service."""
    linked = proj.overleaf_id not in UNLINKED
    notebook: dict[str, Any] = {"id": "", "title": "", "locked": False}
    if proj.path.is_dir():
        st = NotebookLMBridge(proj.path).status()
        notebook = {
            "id": st["notebook_id"],
            "title": st["notebook_title"],
            "locked": st["locked"],
        }
    return {
        "overleaf": {
            "id": proj.overleaf_id if linked else "",
            "title": proj.overleaf_name if linked else "",
            "locked": linked and proj.overleaf_locked,
        },
        "notebooklm": notebook,
    }


def choices(
    registry: ProjectRegistry, service: str, client: OverleafClient | None = None
) -> list[dict[str, Any]]:
    """The projects or notebooks of the signed-in account, with the papers that use each."""
    kind = _service(service)
    users: dict[str, list[str]] = {}
    for proj in registry.list_projects():
        users.setdefault(current(proj)[kind]["id"], []).append(proj.name)
    if kind == "overleaf":
        found = [
            {"id": str(p.get("_id") or p.get("id") or ""), "title": str(p.get("name", ""))}
            for p in (client or OverleafClient()).list_projects()
        ]
    else:
        found = NotebookLMBridge(Path.home()).list_notebooks()
    return [{**item, "linked_to": users.get(item["id"], [])} for item in found if item["id"]]


def link(
    registry: ProjectRegistry,
    project: str | None,
    service: str,
    remote_id: str,
    client: OverleafClient | None = None,
) -> dict[str, Any]:
    """Link a paper to one existing project or notebook, and lock the choice."""
    kind = _service(service)
    proj = registry.get_project(project)
    if not proj.path.is_dir():
        raise LinkError(f"{proj.local_path} is not available.")
    now = current(proj)[kind]
    wanted = remote_id.strip()
    if not wanted:
        raise LinkError("Give the ID to link.")
    if now["locked"] and now["id"] != wanted:
        raise LinkError(
            f"'{proj.name}' is locked to {kind} '{now['title'] or now['id']}'. "
            f"Unlock it first: lgit unlock {kind} -p {proj.name}"
        )
    chosen = next((c for c in choices(registry, kind, client) if c["id"] == wanted), None)
    if chosen is None:
        raise LinkError(f"Your {kind} account has no '{wanted}'. LeafGit never creates one.")
    if kind == "overleaf":
        if now["id"] and now["id"] != wanted:
            _forget_sync_history(proj)
        registry.update_project(
            proj.name, overleaf_id=wanted, overleaf_name=chosen["title"], overleaf_locked=True
        )
    else:
        bridge = NotebookLMBridge(proj.path)
        bridge.set_lock(False)
        bridge.bind_notebook(wanted, title=chosen["title"])
        bridge.set_lock(True)
    from leafgit.manifest import record  # it reads the links through this module

    record(registry.get_project(proj.name), kind)
    return {"project": proj.name, "service": kind, "id": wanted, "title": chosen["title"]}


def unlock(registry: ProjectRegistry, project: str | None, service: str) -> str:
    """Allow the link to be changed again; return the project's name."""
    kind = _service(service)
    proj = registry.get_project(project)
    if kind == "overleaf":
        registry.update_project(proj.name, overleaf_locked=False)
    else:
        NotebookLMBridge(proj.path).set_lock(False)
    return proj.name


def _forget_sync_history(proj: ProjectConfig) -> None:
    """The merge base describes the old Overleaf project: kept, it could delete files."""
    (proj.path / ".leafgit" / "sync_state.json").unlink(missing_ok=True)
    git = GitManager(proj.path)
    git.run_raw(["branch", "-D", OVERLEAF_BRANCH])  # absent before the first sync
