"""FastMCP server exposing LeafGit LaTeX, GitHub, and Overleaf tools to AI Agents."""

from __future__ import annotations

import contextvars
import functools
import importlib
import inspect
import os
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import anyio.to_thread
from mcp.server.fastmcp import FastMCP
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

from leafgit import __version__, file_locks
from leafgit.compiler import LATEXMK_RC_NAMES, LatexCompiler
from leafgit.event_bus import EventBus, SyncEvent
from leafgit.fsutil import lines_of, save_source, writing
from leafgit.git_ops import GitManager
from leafgit.language import writing_rule
from leafgit.overleaf_wrapper import OverleafClient, source_files
from leafgit.registry import ProjectConfig, ProjectRegistry, get_default_config_dir
from leafgit.server import app_dir

if TYPE_CHECKING:
    from leafgit.ref_query import RefQuery
    from leafgit.reviews_manager import ReviewsManager
    from leafgit.skills_manager import SkillsManager

# A Git hook or agent setting written by a tool call would run code later.
_OFF_LIMITS = {".git", ".claude", ".leafgit", ".config"}
_SENSITIVE_ARG_TOKENS = ("token", "secret", "password", "cookie", "api_key", "auth")
current_mcp_worktree: contextvars.ContextVar[str] = contextvars.ContextVar(
    "current_mcp_worktree", default=""
)


def _record_tool_action(
    tool_name: str,
    arguments: dict[str, Any],
    result: Any,
    summary: str,
    success: bool,
    start: float,
) -> None:
    """Write one tool call to the audit trail, attributed to the calling agent."""
    from leafgit.agent_sessions import AgentSessionStore, current_agent_source

    project = result.get("project") if isinstance(result, dict) else None
    if isinstance(project, dict):  # switch_project returns the whole project
        project = project.get("name")
    AgentSessionStore().record_tool_action(
        project=project or arguments.get("project"),
        agent_source=current_agent_source.get(),
        tool_name=tool_name,
        arguments=_redact_arguments(arguments),
        result_summary=summary,
        success=success,
        duration_ms=int((time.monotonic() - start) * 1000),
    )


_project_locks: defaultdict[str, threading.Lock] = defaultdict(threading.Lock)


# These wait for NotebookLM, up to a minute, and change nothing in the paper. NotebookLM answers
# several questions side by side, so they wait neither for each other nor for other tools.
_ASKS = ("ref_query", "ref_search", "ref_check", "notebooklm_query")


def _lock_key(fn: Callable[..., Any], arguments: dict[str, Any]) -> str:
    """Name of the project a call works on, or "" for calls about LeafGit itself."""
    if "project" not in inspect.signature(fn).parameters:
        return ""
    try:
        return _resolve_project(arguments.get("project")).name
    except Exception:
        return ""  # the tool itself reports the problem


def _lock(fn: Callable[..., Any], arguments: dict[str, Any]) -> AbstractContextManager[Any]:
    asks = fn.__name__ in _ASKS
    return nullcontext() if asks else _project_locks[_lock_key(fn, arguments)]


class _AuditedFastMCP(FastMCP):
    """FastMCP that audits the calls of MCP clients (stdio, SSE and Streamable HTTP)."""

    def tool(self, *args: Any, **kwargs: Any) -> Callable[[Any], Any]:
        """Run tools in threads: FastMCP would run them on the event loop, where one agent's
        compile stalls every other agent and the Web UI. Calls on one project stay in order."""
        register = super().tool(*args, **kwargs)

        def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
            def locked(arguments: dict[str, Any]) -> Any:
                with _lock(fn, arguments):
                    return fn(**arguments)

            @functools.wraps(fn)
            async def threaded(**arguments: Any) -> Any:
                return await anyio.to_thread.run_sync(locked, arguments)

            register(threaded)
            return fn

        return decorator

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        start = time.monotonic()
        try:
            result = await super().call_tool(name, arguments)
        except Exception as exc:
            _record_tool_action(name, arguments, None, str(exc), False, start)
            raise
        # (content blocks, structured result) for annotated tools, content blocks otherwise
        structured = result[1] if isinstance(result, tuple) else None
        summary = str(structured if structured is not None else result)[:300]
        _record_tool_action(name, arguments, structured, summary, True, start)
        return result


# Clients show this to the agent from the start, also those that load tools only by name.
_INSTRUCTIONS = (
    "LeafGit: the author's LaTeX papers. NotebookLM has read the cited papers. Work with it as "
    "with a colleague who knows them, in your own way and as often as it helps: "
    "`notebooklm_query` talks an idea through (where papers disagree, what they all take for "
    "granted, what speaks against a sentence), `ref_query` gets facts about certain papers, "
    "`ref_search` finds exact words, and `ref_list` tells what each paper is about. Ask rather "
    "than read whole PDFs. What you ask and how you write is up to you: readers of a literature "
    "review want an argument about the field, not a list of papers. Two things count in the "
    "result: nothing about a paper from memory, and `ref_check` finds nothing wrong in a text "
    "with citations before you call it done. Write as a researcher writes an article: take "
    "what a paper found, say it in new sentences that serve this paper's argument, and cite it. "
    "Never copy a paper's sentences or change them only a little."
)

mcp = _AuditedFastMCP("leafgit", instructions=_INSTRUCTIONS)
mcp._mcp_server.version = __version__


def _resolve_project(project: str | None = None) -> ProjectConfig:
    registry = ProjectRegistry()
    return registry.get_project(project)


def _workspace_root(proj: ProjectConfig) -> Path:
    """Resolve the active or session-scoped worktree folder for file/compile/git MCP tools."""
    wid = current_mcp_worktree.get() or os.environ.get("LEAFGIT_WORKTREE_ID", "")
    if not wid and not (proj.path / ".leafgit" / "registry" / "worktrees.json").exists():
        return proj.path
    from leafgit.worktree_manager import WorktreeError, resolve_workspace_path

    try:
        return resolve_workspace_path(proj.path, wid or None)[0]
    except WorktreeError:
        return proj.path


def _skills(proj: ProjectConfig) -> SkillsManager:
    """The skills as the worktree of the calling chat (or the active one) sees them."""
    from leafgit.skills_manager import SkillsManager

    wid = current_mcp_worktree.get() or os.environ.get("LEAFGIT_WORKTREE_ID", "")
    return SkillsManager.at(proj.path, wid or None)


def _safe_project_path(root: Path, rel_path: str) -> Path:
    if "\x00" in rel_path:
        raise ValueError(f"Path '{rel_path}' contains invalid null byte.")
    resolved_root = root.resolve()
    target = (resolved_root / rel_path).resolve()
    if not target.is_relative_to(resolved_root):
        raise ValueError(f"Path '{rel_path}' resolves outside project root.")
    parts = {part.lower() for part in target.relative_to(resolved_root).parts}
    if parts & _OFF_LIMITS:
        raise ValueError(f"Path '{rel_path}' is inside .git, .claude, .leafgit or .config.")
    # A paper may contain LeafGit's own state (a repository at $HOME): links and cookies live there.
    private = (get_default_config_dir(), app_dir())
    if any(target.is_relative_to(folder.resolve()) for folder in private):
        raise ValueError(f"Path '{rel_path}' is LeafGit's own settings, not part of the paper.")
    return target


def _refuse_locked(proj: ProjectConfig, rel_path: str) -> None:
    """Agents may not change a file the author locked (see file_locks.py)."""
    file_locks.refuse_if_locked(proj, rel_path)


def _refuse_locked_target(proj: ProjectConfig, root: Path, target: Path) -> None:
    """Same, for a resolved path inside a workspace (`./refs.bib`, symlinks and so on)."""
    _refuse_locked(proj, target.relative_to(root.resolve()).as_posix())


def _redact_arguments(arguments: dict[str, Any]) -> dict[str, Any]:
    redacted: dict[str, Any] = {}
    for key, val in arguments.items():
        low = str(key).lower()
        if any(tok in low for tok in _SENSITIVE_ARG_TOKENS):
            redacted[key] = "<redacted>"
        else:
            redacted[key] = val
    return redacted


def _find_session(store: Any, project_name: str, session_uid: str | None) -> Any:
    sessions = store.list_sessions(project=project_name, limit=50)
    if session_uid:
        return next((s for s in sessions if s.session_uid == session_uid), None)
    return sessions[0] if sessions else None


@mcp.tool()
def list_projects() -> dict[str, Any]:
    """List all registered local LaTeX paper repositories and the active project. Follow
    `writing_rule` (the paper's language) whenever you write into the paper."""
    registry = ProjectRegistry()
    active = registry.get_active()
    return {
        "active_project": active.name if active else None,
        "projects": [p.model_dump() for p in registry.list_projects()],
        "writing_rule": writing_rule(active.language) if active else None,
    }


@mcp.tool()
def switch_project(name: str) -> dict[str, Any]:
    """Switch the active LaTeX project by name."""
    registry = ProjectRegistry()
    proj = registry.set_active(name)
    return {"active_project": proj.name, "project": proj.model_dump()}


@mcp.tool()
def list_project_files(project: str | None = None) -> dict[str, Any]:
    """List the paper's source files with sizes. Build outputs, .git, .paper_materials and
    skills are left out (use orchestra_get_materials and list_paper_skills for those)."""
    proj = _resolve_project(project)
    ws_root = _workspace_root(proj)
    files = [{"path": rel, "size": (ws_root / rel).stat().st_size} for rel in source_files(ws_root)]
    return {"project": proj.name, "main_tex": proj.main_tex, "files": files}


@mcp.tool()
def export_zip(project: str | None = None) -> dict[str, Any]:
    """Zip the paper's sources and figures into ~/Downloads, to upload to Overleaf by hand.

    The way out when Overleaf sync does not work; needs no sign-in."""
    from leafgit.export import default_zip_path
    from leafgit.export import export_zip as pack

    proj = _resolve_project(project)
    target = default_zip_path(proj.name)
    files = pack(proj.path, target)
    return {"project": proj.name, "zip": str(target), "files": files}


@mcp.tool()
def read_latex_file(
    rel_path: str, project: str | None = None, ref: str | None = None
) -> dict[str, Any]:
    """Read a LaTeX or BibTeX file from the active or specified project (or `ref='main'`)."""
    proj = _resolve_project(project)
    if ref:
        from leafgit.worktree_manager import read_main_file

        return {
            "project": proj.name,
            "path": rel_path,
            "ref": ref,
            "content": read_main_file(proj.path, rel_path, ref=ref),
        }
    ws_root = _workspace_root(proj)
    target = _safe_project_path(ws_root, rel_path)
    if not target.is_file():
        raise FileNotFoundError(f"File not found: {rel_path}")
    return {
        "project": proj.name,
        "path": rel_path,
        "content": target.read_text(encoding="utf-8", errors="replace"),
    }


@mcp.tool()
def write_latex_file(rel_path: str, content: str, project: str | None = None) -> dict[str, Any]:
    """Create or overwrite a LaTeX file inside the active or specified project."""
    proj = _resolve_project(project)
    ws_root = _workspace_root(proj)
    target = _safe_project_path(ws_root, rel_path)
    if target == ws_root.resolve() or target.is_dir():
        raise ValueError(f"Path '{rel_path}' points to a directory, not a file.")
    if target.name.lower() in LATEXMK_RC_NAMES:
        raise ValueError("latexmkrc files cannot be written: latexmk executes them.")
    if target.name.lower() == "notebooklm_config.json":
        raise ValueError("The NotebookLM link is the author's choice: it cannot be written here.")
    parts = [part.lower() for part in target.relative_to(ws_root.resolve()).parts]
    if parts[0] == ".ref":
        raise ValueError("The PDFs in .ref/ are the author's; ref_commit_pdf adds one.")
    if parts[:2] == [".agents", "issues"]:
        raise ValueError("Revision tickets change only through the leafgit_issue_* tools.")
    if parts[:2] == [".paper_materials", "claim_checks"]:
        raise ValueError("Verdicts on citations come from ref_check. Only the author accepts one.")
    if parts[:2] == [".paper_materials", "reviews"] and target.name.endswith("_matrix.json"):
        raise ValueError(
            "Review tables change through update_review_item. Only the author agrees to them."
        )
    _refuse_locked_target(proj, ws_root, target)
    with writing(target.parent):
        save_source(target, content)
    EventBus().publish_sync(
        SyncEvent(
            event_type="file_saved",
            project=proj.name,
            message=f"AI updated {rel_path}",
            payload={"path": rel_path},
        )
    )
    return {"project": proj.name, "path": rel_path, "bytes": len(content.encode("utf-8"))}


@mcp.tool()
def compile_project(
    project: str | None = None, engine: str | None = None, clean: bool = False
) -> dict[str, Any]:
    """Compile the project locally using TeX Live and return compact error/warning diagnostics.

    `clean=True` deletes the files of earlier builds first, for stale .aux/.bbl errors.
    """
    proj = _resolve_project(project)
    ws_root = _workspace_root(proj)
    result = LatexCompiler().compile(
        project_dir=ws_root,
        main_tex=proj.main_tex,
        engine=engine or proj.engine,
        clean=clean,
        highlight=proj.highlight_links,
    )
    EventBus().publish_sync(
        SyncEvent(
            event_type="compile_finished",
            project=proj.name,
            message="Compile succeeded" if result.success else "Compile failed",
            payload={"success": result.success, "error_count": len(result.errors)},
        )
    )
    return result.model_dump()


@mcp.tool()
def git_status_and_diff(project: str | None = None) -> dict[str, Any]:
    """Inspect local Git branch status, diff, and recent commits."""
    proj = _resolve_project(project)
    gm = GitManager(_workspace_root(proj))
    return {
        "project": proj.name,
        "status": gm.status().model_dump(),
        "diff": gm.diff(),
        "recent_commits": gm.log(limit=5),
    }


@mcp.tool()
def git_commit_and_push(
    message: str, push_remote: bool = True, project: str | None = None
) -> dict[str, Any]:
    """Commit all local changes and optionally push to GitHub."""
    proj = _resolve_project(project)
    gm = GitManager(_workspace_root(proj))
    if not message.strip() and not gm.status().clean:
        raise ValueError("Write a commit message.")
    commit_sha = gm.commit(message, add_all=True)
    pushed = False
    if push_remote:
        gm.push()
        pushed = True
    EventBus().publish_sync(
        SyncEvent(
            event_type="git_commit",
            project=proj.name,
            message=f"Committed {commit_sha or 'clean'}",
            payload={"commit": commit_sha, "pushed": pushed},
        )
    )
    return {"project": proj.name, "commit": commit_sha, "pushed": pushed}


@mcp.tool()
def sync_pull_overleaf(project: str | None = None, auto_backup: bool = True) -> dict[str, Any]:
    """Auto-backup local Git changes and pull latest files from Overleaf."""
    proj = _resolve_project(project)
    from leafgit.sync_engine import SyncEngine

    engine = SyncEngine(proj.path, proj.overleaf_id, proj.name, OverleafClient(), EventBus())
    backup_sha, files = engine.mirror_pull(backup=auto_backup)
    EventBus().publish_sync(
        SyncEvent(
            event_type="overleaf_pull",
            project=proj.name,
            message=f"Pulled {len(files)} file(s) from Overleaf",
            payload={"files": files, "backup_commit": backup_sha},
        )
    )
    return {"project": proj.name, "backup_commit": backup_sha, "files": files}


@mcp.tool()
def sync_push_overleaf(project: str | None = None, force: bool = False) -> dict[str, Any]:
    """Push local files to Overleaf; delete only files removed here since the last sync.

    Files changed on Overleaf are not overwritten unless `force` is set (prefer sync_3way).
    """
    proj = _resolve_project(project)
    from leafgit.sync_engine import SyncEngine

    engine = SyncEngine(proj.path, proj.overleaf_id, proj.name, OverleafClient(), EventBus())
    files = engine.mirror_push(force=force)
    EventBus().publish_sync(
        SyncEvent(
            event_type="overleaf_push",
            project=proj.name,
            message=f"Pushed {len(files)} file(s) to Overleaf",
            payload={"files": files},
        )
    )
    return {"project": proj.name, "files": files, **engine.push_report()}


@mcp.tool()
def check_worktree_parity(project: str | None = None) -> dict[str, Any]:
    """Verify exact 1-to-1 file parity between local Git worktree and remote Overleaf."""
    proj = _resolve_project(project)
    parity = OverleafClient().check_parity(proj.overleaf_id, proj.path)
    return {"project": proj.name, **parity.model_dump()}


@mcp.tool()
def sync_3way(
    project: str | None = None, push_github: bool = True, dry_run: bool = False
) -> dict[str, Any]:
    """Run safe 3-way Git merge bidirectional sync with Overleaf (or dry-run preview)."""
    from leafgit.sync_engine import SyncEngine

    proj = _resolve_project(project)
    engine = SyncEngine(
        repo_path=proj.path,
        overleaf_id=proj.overleaf_id,
        project_name=proj.name,
        overleaf_client=OverleafClient(),
    )
    if dry_run:
        return {"project": proj.name, "dry_run": True, **engine.dry_run_plan().model_dump()}
    return engine.sync_bidirectional(push_github=push_github).model_dump()


@mcp.tool()
def daemon_sync_once(project: str | None = None, push_github: bool = True) -> dict[str, Any]:
    """Trigger one background auto-sync cycle (safe 3-way merge + incremental push)."""
    result: dict[str, Any] = sync_3way(project=project, push_github=push_github, dry_run=False)
    return result


@mcp.tool()
def grep_project(
    query: str,
    regex: bool = False,
    case_sensitive: bool = False,
    project: str | None = None,
) -> dict[str, Any]:
    """Search/grep across all LaTeX and BibTeX files in the active project."""
    import re

    from leafgit.overleaf_wrapper import IGNORED_DIRS, TEXT_SUFFIXES

    proj = _resolve_project(project)
    ws_root = _workspace_root(proj)
    flags = 0 if case_sensitive else re.IGNORECASE
    try:
        pattern = re.compile(query if regex else re.escape(query), flags)
    except re.error as exc:
        raise ValueError(f"Invalid regular expression: {exc}") from exc
    matches: list[dict[str, Any]] = []
    for path in sorted(ws_root.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        rel = path.relative_to(ws_root)
        if any(part in IGNORED_DIRS for part in rel.parts):
            continue
        for lineno, line in enumerate(
            lines_of(path.read_text(encoding="utf-8", errors="replace")), start=1
        ):
            m = pattern.search(line)
            if m:
                matches.append(
                    {
                        "path": rel.as_posix(),
                        "line": lineno,
                        "column": m.start() + 1,
                        "text": line.rstrip("\r\n"),
                    }
                )
    return {"project": proj.name, "total_matches": len(matches), "matches": matches}


@mcp.tool()
def list_references(bib_file: str = "refs.bib", project: str | None = None) -> dict[str, Any]:
    """List parsed BibTeX references with Google Scholar links from a .bib file."""
    from leafgit.bib_manager import BibManager

    proj = _resolve_project(project)
    bib_path = _safe_project_path(_workspace_root(proj), bib_file)
    entries = BibManager().list_entries(bib_path)
    return {
        "project": proj.name,
        "bib_file": bib_file,
        "locked": file_locks.is_locked(proj, bib_file),
        "count": len(entries),
        "entries": [e.model_dump() for e in entries],
    }


@mcp.tool()
def normalize_references(
    bib_file: str = "refs.bib",
    sync_scholar: bool = False,
    cite_key: str | None = None,
    project: str | None = None,
    sync_cite_keys: bool = True,
) -> dict[str, Any]:
    """Normalize BibTeX formatting and optionally sync entries from Google Scholar.

    With `sync_cite_keys` (default) a synced entry takes the official key and every `\\cite{}`
    in the paper's .tex files is renamed to match (`renamed_keys`, `tex_updates`).
    """
    from leafgit.bib_manager import BibManager

    proj = _resolve_project(project)
    root = _workspace_root(proj)
    bib_path = _safe_project_path(root, bib_file)
    _refuse_locked_target(proj, root, bib_path)
    report = BibManager().normalize_file(
        bib_path,
        sync_scholar=sync_scholar,
        cite_key=cite_key,
        sync_cite_keys=sync_cite_keys,
        repo_path=root,
    )
    return {"project": proj.name, "bib_file": bib_file, **report}


@mcp.tool()
def log_agent_session(
    agent_name: str,
    session_title: str,
    user_intent: str,
    agent_response_summary: str,
    project: str | None = None,
    commit_sha: str | None = None,
    remote_url: str | None = None,
) -> dict[str, Any]:
    """Record a completed AI Agent chat session summary into SQLite and .paper_materials/."""
    from leafgit.agent_sessions import AgentSessionStore

    proj = _resolve_project(project)
    resolved_sha = commit_sha
    if resolved_sha is None:
        gm = GitManager(proj.path)
        if gm.is_repo():
            logs = gm.log(limit=1)
            if logs:
                resolved_sha = logs[0]["sha"]

    store = AgentSessionStore()
    session = store.log_session(
        project=proj.name,
        agent_name=agent_name,
        session_title=session_title,
        user_intent=user_intent,
        agent_response_summary=agent_response_summary,
        commit_sha=resolved_sha,
        remote_url=remote_url,
        repo_path=proj.path,
    )
    EventBus().publish_sync(
        SyncEvent(
            event_type="agent_session_logged",
            project=proj.name,
            message=f"[{agent_name}] {session_title}",
            payload=session.model_dump(),
        )
    )
    return session.model_dump()


@mcp.tool()
def orchestra_status(project: str | None = None) -> dict[str, Any]:
    """Return PaperOrchestra 5-stage workflow status and imported .paper_materials/ list."""
    from leafgit.materials import MaterialsManager
    from leafgit.orchestra import PaperOrchestra

    proj = _resolve_project(project)
    orch = PaperOrchestra(proj.path)
    mats = MaterialsManager(proj.path).list_materials()
    return {
        "project": proj.name,
        "state": orch.status().model_dump(),
        "materials": [m.model_dump() for m in mats],
    }


@mcp.tool()
def orchestra_get_materials(kind: str | None = None, project: str | None = None) -> dict[str, Any]:
    """Read raw materials from .paper_materials/ (idea, experiment, template, guideline)."""
    from leafgit.materials import MaterialsManager

    proj = _resolve_project(project)
    mgr = MaterialsManager(proj.path)
    items = mgr.list_materials(kind=kind)
    contents = [
        {
            **m.model_dump(),
            "content": mgr.read_material(m.kind, m.name, max_chars=4000),
        }
        for m in items
    ]
    return {"project": proj.name, "materials": contents}


@mcp.tool()
def orchestra_save_outline(
    outline_json: dict[str, Any], project: str | None = None
) -> dict[str, Any]:
    """Step 1 (Outline Agent): save JSON outline and advance PaperOrchestra stage."""
    from leafgit.orchestra import PaperOrchestra

    proj = _resolve_project(project)
    st = PaperOrchestra(proj.path).save_outline(outline_json)
    return {"project": proj.name, "state": st.model_dump()}


@mcp.tool()
def orchestra_register_figure(
    path: str,
    caption: str,
    source_script: str | None = None,
    project: str | None = None,
) -> dict[str, Any]:
    """Step 2 (Plotting Agent): register a generated plot/diagram into PaperOrchestra."""
    from leafgit.orchestra import PaperOrchestra

    proj = _resolve_project(project)
    st = PaperOrchestra(proj.path).register_figure(path, caption, source_script)
    return {"project": proj.name, "state": st.model_dump()}


@mcp.tool()
def orchestra_get_stage_prompt(stage: str, project: str | None = None) -> dict[str, str]:
    """Official PaperOrchestra prompt for outline|plotting|literature|writing|refinement.

    Asking for a stage's prompt starts that stage (the pipeline moves forward, never back).
    `writing` and `refinement` are refused while a sentence cites a paper that does not support
    it: correct what `ref_check()` lists.
    """
    from leafgit.orchestra import PaperOrchestra

    proj = _resolve_project(project)
    return {
        "project": proj.name,
        "stage": stage,
        "prompt": PaperOrchestra(proj.path, _workspace_root(proj), proj.main_tex).get_stage_prompt(
            stage
        ),
    }


@mcp.tool()
def orchestra_record_review(
    verdict: Literal["improvement", "neutral", "degradation"],
    feedback: str,
    score: float | None = None,
    auto_rollback: bool = True,
    project: str | None = None,
) -> dict[str, Any]:
    """Step 5 (AgentReview): checkpoint improvement or auto-rollback Git on degradation."""
    from leafgit.orchestra import PaperOrchestra

    proj = _resolve_project(project)
    entry = PaperOrchestra(proj.path, _workspace_root(proj), proj.main_tex).record_review(
        verdict=verdict, feedback=feedback, score=score, auto_rollback=auto_rollback
    )
    return {"project": proj.name, **entry}


@mcp.tool()
def enrich_bib_metadata(
    bib_file: str = "refs.bib", cite_key: str | None = None, project: str | None = None
) -> dict[str, Any]:
    """Enrich .bib references via Official Semantic Scholar Graph API (abstract, TLDR, PDF URL)."""
    from leafgit.bib_manager import PaperReader

    proj = _resolve_project(project)
    root = _workspace_root(proj)
    bib_path = _safe_project_path(root, bib_file)
    _refuse_locked_target(proj, root, bib_path)
    report = PaperReader(proj.path).enrich_bib(bib_path, cite_key=cite_key)
    return {"project": proj.name, "bib_file": bib_file, **report}


@mcp.tool()
def read_cited_paper(
    cite_key: str,
    bib_file: str = "refs.bib",
    max_chars: int = 8000,
    project: str | None = None,
    full_text: bool = False,
) -> dict[str, Any]:
    """The abstract and TLDR of one cited paper. For what the paper says, use `ref_query`.

    `full_text=True` adds the first `max_chars` of its PDF, about ten times the tokens of an
    answer of `ref_query`. Without it the text comes only when no abstract is known.
    """
    from leafgit.bib_manager import PaperReader
    from leafgit.ref_query import RefQuery

    proj = _resolve_project(project)
    root = _workspace_root(proj)
    bib_path = _safe_project_path(root, bib_file)
    paper = PaperReader(proj.path, by_agent=True).read_paper(cite_key, bib_path, max_chars)
    if full_text:
        return paper
    if not paper.get("abstract"):
        query = RefQuery(proj.path, bib_path)
        card = query.cards([cite_key]).cards.get(cite_key) if cite_key in query.sources else None
        if card is None:
            return paper
        paper["card"] = card.model_dump()
    return {
        **{name: value for name, value in paper.items() if value and name != "pdf_text_excerpt"},
        "hint": f'ref_query(["{cite_key}"], "your question") answers from the paper itself.',
    }


@mcp.tool()
def verify_citations(bib_file: str = "refs.bib", project: str | None = None) -> dict[str, Any]:
    """Verify every \\cite{...} in all .tex files against .bib and official metadata."""
    from leafgit.bib_manager import verify_citations as _verify_citations

    proj = _resolve_project(project)
    root = _workspace_root(proj)
    bib_path = _safe_project_path(root, bib_file)
    return {"project": proj.name, **_verify_citations(root, bib_path, proj.path)}


@mcp.tool()
def ref_list(
    status: str = "", bib_file: str = "refs.bib", project: str | None = None
) -> dict[str, Any]:
    """List the references: key, title, year, what each paper is about, and whether NotebookLM has
    it.

    `status`: `synced` and `remote-only` papers can be asked about in NotebookLM; `pending-sync`
    has only a PDF here; `no-pdf` has neither. Use this instead of `list_references`, which
    returns the whole BibTeX.
    """
    from leafgit import ref_sync
    from leafgit.ref_query import RefQuery

    proj = _resolve_project(project)
    bib_path = _safe_project_path(_workspace_root(proj), bib_file)
    data = ref_sync.overview(proj.path, bib_path)
    rows = [row for row in data["refs"] if status in ("", row["status"])]
    about = RefQuery(proj.path, bib_path).about([row["citekey"] for row in rows])
    return {
        "project": proj.name,
        "bib_file": bib_file,
        "notebook": data["notebook"],
        "counts": data["counts"],
        "refs": [
            {
                "citekey": row["citekey"],
                "title": row["title"][:90],
                "year": row["year"],
                "status": row["status"],
                **({"about": about[row["citekey"]]} if row["citekey"] in about else {}),
            }
            for row in rows
        ],
    }


@mcp.tool()
def ref_query(
    cite_keys: list[str],
    question: str = "",
    mode: str = "auto",
    each: bool = False,
    bib_file: str = "refs.bib",
    project: str | None = None,
) -> dict[str, Any]:
    """Get facts about cited papers from NotebookLM, instead of reading them. What the papers mean
    together, or whether an idea of yours holds, is a talk for `notebooklm_query`.

    One question may name up to 12 papers ("Compare the datasets and the best accuracy");
    `[citekey]` marks the source of a statement, and `evidence` holds the papers' own words.
    `each=True` puts the question to every paper alone, side by side: NotebookLM then reads
    closer and gives more detail. Prefer it for facts, and ask again with it when a shared answer
    says "not stated": that alone is no proof. `pending` papers are still being asked: call again.
    Without a question the result is a short card of each paper. `mode="verify"` asks nobody and
    quotes the PDF word for word with its page: for a number or formula you are about to write.
    Papers NotebookLM does not have are quoted from their PDF. Quotes are flat text: 10−4 may be
    10^-4.
    """
    if mode not in ("auto", "verify"):
        raise ValueError('mode is "auto" or "verify".')
    name, query = _references(bib_file, project)
    if each and mode == "auto":
        answer = query.ask_each(cite_keys, question)
    else:
        answer = query.ask(cite_keys, question, "verify" if mode == "verify" else "auto")
    return {"project": name, **answer.compact()}


def _references(bib_file: str, project: str | None) -> tuple[str, RefQuery]:
    from leafgit.ref_query import RefQuery

    proj = _resolve_project(project)
    root = _workspace_root(proj)
    return proj.name, RefQuery(proj.path, _safe_project_path(root, bib_file))


@mcp.tool()
def ref_search(
    query: str,
    cite_keys: list[str] | None = None,
    limit: int = 5,
    bib_file: str = "refs.bib",
    project: str | None = None,
) -> dict[str, Any]:
    """Find where cited papers say something, word for word: a value, a table row, a definition.

    It takes seconds and asks no question. Without `cite_keys` it searches every paper NotebookLM
    has, which also tells you which paper a statement comes from. Use the words the paper would
    use ("BLEU WMT 2014 English-to-German"), not a question.
    """
    name, references = _references(bib_file, project)
    return {"project": name, **references.search(query, cite_keys or [], limit).compact()}


@mcp.tool()
def ref_check(
    text: str = "",
    file: str = "",
    bib_file: str = "refs.bib",
    project: str | None = None,
) -> dict[str, Any]:
    """Check that the cited papers really say what the text claims, and that the text says it in
    its own words. Run it before you say a text with citations is done.

    Pass LaTeX sentences with their \\cite in `text`, or a .tex `file`, or neither for the whole
    paper. NotebookLM judges every citing sentence, and LeafGit checks its quote and the numbers
    against the paper; so are the sentences with a number that follow on a citation of one paper.
    `problems` lists the sentences to correct, with the paper's own words: correct the sentence
    or the citation key (`closest` may be the right one). If you are sure that a sentence is
    right, tell the author: only they can accept it. `uncited` numbers are not in the paper cited
    before them: add the citation, unless they are the author's own. A `copied` sentence has the
    paper's wording, or nearly so (`quote`): write what the paper found in a sentence of
    your own and keep the \\cite, rather than exchange a few words. Sentences without a citation
    are compared with the papers that their paragraph cites. `pending` sentences are still being
    checked: call again. Checked sentences are remembered.
    """
    from leafgit.claim_check import ClaimCheck
    from leafgit.claims import claims_in

    if text.strip() and file:
        raise ValueError("Pass `text` or `file`, not both.")
    proj = _resolve_project(project)
    bib_path = _safe_project_path(_workspace_root(proj), bib_file)
    check = ClaimCheck(proj.path, bib_path, proj.main_tex)
    claims = claims_in(text) if text.strip() else check.claims([file] if file else [])
    return {"project": proj.name, **check.check(claims).compact()}


@mcp.tool()
def ref_draft_pdf(
    source: str, bib_file: str = "refs.bib", project: str | None = None
) -> dict[str, Any]:
    """Recognise the PDF of a reference; nothing is written before `ref_commit_pdf`.

    `source` is a DOI, an arXiv ID, or the path of a PDF inside the paper. For a DOI or arXiv ID
    only an open-access copy is fetched; for a paper without one, ask the author to download it.
    `kind` is `attach` or `suggest` (the PDF of `matched_citekey`), `new` or `duplicate`.
    """
    from leafgit import ref_sync
    from leafgit.refs import RefStore

    proj = _resolve_project(project)
    bib_path = _safe_project_path(_workspace_root(proj), bib_file)
    if source.strip().lower().endswith(".pdf") and "://" not in source:
        pdf = _safe_project_path(_workspace_root(proj), source)
        if not pdf.is_file():  # a worktree has no files that Git does not track
            pdf = _safe_project_path(proj.path, source)
        draft = RefStore(proj.path).draft(pdf, bib_path)
    else:
        draft = ref_sync.draft_online(proj.path, bib_path, source)
    return {"project": proj.name, **draft.model_dump()}


@mcp.tool()
def ref_commit_pdf(
    temp_id: str,
    citekey: str,
    bibtex: str = "",
    sync_notebooklm: bool = True,
    bib_file: str = "refs.bib",
    project: str | None = None,
) -> dict[str, Any]:
    """File a drafted PDF in `.ref/`, and upload it to the paper's linked NotebookLM notebook.

    Leave `bibtex` empty for an entry the .bib already has; for a `new` one pass the draft's
    `raw_bibtex`, corrected only from the PDF itself.
    """
    from leafgit import ref_sync
    from leafgit.refs import RefStore

    proj = _resolve_project(project)
    root = _workspace_root(proj)
    bib_path = _safe_project_path(root, bib_file)
    if bibtex.strip():
        _refuse_locked_target(proj, root, bib_path)
    item = RefStore(proj.path).commit(temp_id, bib_path, citekey, bibtex, added_by="agent")
    syncing = sync_notebooklm and ref_sync.start_sync(proj.path, bib_path) is not None
    return {
        "project": proj.name,
        "citekey": item.citekey,
        "pdf_path": item.pdf_path,
        "verified": item.verified,
        "notebooklm": "uploading" if syncing else "not uploaded",
    }


@mcp.tool()
def list_paper_skills(project: str | None = None, task: str = "") -> dict[str, Any]:
    """List the locked Core MCP skills (with category) and the paper's own skills/ files.

    With `task` (what the author asked for, in their words) you get instead the few that fit it
    and this paper, each with the reason. Read them with `get_paper_skill`.
    """
    from leafgit.skill_auto import auto_skills

    proj = _resolve_project(project)
    skills = _skills(proj)
    if not task.strip():
        return {"project": proj.name, "skills": skills.list_skills()}
    return {
        "project": proj.name,
        "task": task,
        "skills": auto_skills(skills, task, proj.main_tex),
    }


@mcp.tool()
def get_paper_skill(skill_name: str, project: str | None = None) -> dict[str, str]:
    """Read full mandatory instructions for a paper writing or TikZ skill."""
    proj = _resolve_project(project)
    return {
        "project": proj.name,
        "skill_name": skill_name,
        "content": _skills(proj).get_skill(skill_name),
    }


@mcp.tool()
def save_paper_skill(
    skill_name: str, content: str, project: str | None = None, folder: str = ""
) -> dict[str, Any]:
    """Create or update one of the paper's own skills in `skills/` of your workspace.

    With `folder` (such as `writing`) a new skill becomes `skills/<folder>/<name>/SKILL.md`.
    Start the text with frontmatter that has a one-line `description`: it is what others see.
    """
    proj = _resolve_project(project)
    skills = _skills(proj)
    _refuse_locked(proj, skills.skill_rel_path(skill_name, folder))
    saved = skills.save_skill(skill_name, content, folder=folder)
    return {"project": proj.name, **saved}


@mcp.tool()
def create_and_compile_tikz_figure(
    figure_name: str,
    tikz_code: str,
    layout: str = "two_column",
    caption: str = "",
    project: str | None = None,
) -> dict[str, Any]:
    """Create images/<figure_name>.tex (standalone TikZ), compile to PDF, return import snippet."""
    from leafgit.skills_manager import (
        create_and_compile_tikz_figure as _create_tikz,
    )

    proj = _resolve_project(project)
    _refuse_locked(proj, f"images/{figure_name.removesuffix('.tex').strip()}.tex")
    return {
        "project": proj.name,
        **_create_tikz(
            repo_path=_workspace_root(proj),
            figure_name=figure_name,
            tikz_code=tikz_code,
            layout=layout,
            caption=caption,
            engine=proj.engine if proj.engine != "latexmk" else "pdflatex",
        ),
    }


@mcp.tool()
def apply_reviewer_revision(
    paper_name: str,
    review_file: str,
    revision_matrix: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Save a table of comment, severity, place and response for a review in one go.

    For a review with several comments, `ingest_and_parse_review` and `update_review_item` keep
    more: what each comment is about, the author's agreement and the passages that answer it.
    """
    from leafgit.reviews_manager import ReviewsManager

    proj = _resolve_project(paper_name)
    for row in revision_matrix or []:
        # "refs.bib:L10-L20": the file part of the span the revision is going to change
        _refuse_locked(proj, str(row.get("target_location", "")).split(":L", 1)[0])
    res = ReviewsManager(proj.path).apply_revision(
        review_file=review_file, revision_matrix=revision_matrix
    )
    if res["status"] == "matrix_saved":
        EventBus().publish_sync(
            SyncEvent(
                event_type="review_matrix_saved",
                project=proj.name,
                message=f"Saved {res['row_count']}-point Revision Matrix for {review_file}",
                payload={"review_file": review_file, "row_count": res["row_count"]},
            )
        )
    return {"project": proj.name, **res}


@mcp.tool()
def get_session_handoff(
    session_uid: str | None = None,
    project: str | None = None,
) -> dict[str, Any]:
    """Hydrate sessions from .paper_materials/agent_sessions/ and return handoff context."""
    from leafgit.agent_sessions import AgentSessionStore, load_active_remotes

    proj = _resolve_project(project)
    store = AgentSessionStore()
    hydration = store.hydrate_from_repo(proj.path, proj.name)
    target = _find_session(store, proj.name, session_uid)
    handoff = store.build_handoff_context(target.id) if target is not None else None
    return {
        "project": proj.name,
        "hydrated": hydration,
        "active_remotes": load_active_remotes(proj.path),
        "session_uid": target.session_uid if target else None,
        "handoff_context": handoff or "No prior sessions recorded for this paper yet.",
    }


@mcp.tool()
def get_session_context(
    session_uid: str | None = None,
    project: str | None = None,
) -> dict[str, Any]:
    """Return Claude-style living context summary, pinned files, active turns & token meter."""
    from leafgit.agent_sessions import AgentSessionStore

    proj = _resolve_project(project)
    store = AgentSessionStore()
    store.hydrate_from_repo(proj.path, proj.name)
    target = _find_session(store, proj.name, session_uid)
    if target is None:
        return {"project": proj.name, "session": None, "context_summary": ""}
    ctx = store.get_session_context(target.id)
    return {"project": proj.name, **(ctx or {})}


@mcp.tool()
def compact_session_context(
    summary: str,
    session_uid: str | None = None,
    key_decisions: list[str] | None = None,
    open_tasks: list[str] | None = None,
    pinned_files: list[str] | None = None,
    project: str | None = None,
) -> dict[str, Any]:
    """Claude-style /compact: summarize & compact active session context for continuity."""
    from leafgit.agent_sessions import AgentSessionStore

    proj = _resolve_project(project)
    store = AgentSessionStore()
    target = _find_session(store, proj.name, session_uid)
    if target is None:
        raise ValueError(f"No session found to compact for project '{proj.name}'.")
    ctx = store.compact_session(
        session_id=target.id,
        summary=summary,
        key_decisions=key_decisions,
        open_tasks=open_tasks,
        pinned_files=pinned_files,
        repo_path=proj.path,
    )
    return {"project": proj.name, **(ctx or {})}


@mcp.tool()
def update_session_pins(
    pinned_files: list[str],
    session_uid: str | None = None,
    project: str | None = None,
) -> dict[str, Any]:
    """Pin key LaTeX/skill/material files into the active long-running AI session."""
    from leafgit.agent_sessions import AgentSessionStore

    proj = _resolve_project(project)
    store = AgentSessionStore()
    target = _find_session(store, proj.name, session_uid)
    if target is None:
        raise ValueError(f"No session found to pin files for project '{proj.name}'.")
    updated = store.update_pins(target.id, pinned_files, repo_path=proj.path)
    return {"project": proj.name, "session": updated.model_dump() if updated else None}


@mcp.prompt(name="leafgit-remote")
def leafgit_remote_prompt(
    remote_url: str = "",
    provider: str = "claude",
    session_title: str = "",
) -> str:
    """Bind this live Claude/Agy/Codex session to LeafGit Web UI alongside /remote-control."""
    url_hint = remote_url.strip() or "<paste /remote-control URL if active, or leave empty>"
    title_hint = session_title.strip() or "<concise title of the current LaTeX paper task>"
    return (
        "# /leafgit-remote — Real-Time LeafGit Remote Session Bridge\n\n"
        "You are synchronizing this live session with the LeafGit MCP server and Web UI (Tab 5).\n"
        "Execute these steps immediately:\n"
        f"1. Call `bind_remote_session(provider={provider!r}, session_title={title_hint!r}, "
        f"remote_url={url_hint!r})` to map this session into LeafGit.\n"
        "2. Confirm the bound `session_uid` and `remote_url` back to the user.\n"
        "3. After each completed editing turn, call `push_remote_turn(...)` (unless automatic "
        "Claude Code hooks are installed via `lgit remote init-hooks`) so LeafGit Web UI updates "
        "in real time.\n"
    )


@mcp.tool()
def bind_remote_session(
    provider: str = "claude",
    session_title: str = "Live Remote Session",
    remote_url: str | None = None,
    native_session_id: str | None = None,
    model_name: str | None = None,
    project: str | None = None,
) -> dict[str, Any]:
    """Bind a live Claude/Agy/Codex session (and optional /remote-control URL) to LeafGit."""
    from leafgit.agent_sessions import AgentSessionStore
    from leafgit.remote_bridge import process_remote_sync_event

    proj = _resolve_project(project)
    result = process_remote_sync_event(
        payload={
            "provider": provider,
            "session_title": session_title,
            "remote_url": remote_url or "",
            "native_session_id": native_session_id or "",
            "model_name": model_name,
        },
        session_store=AgentSessionStore(),
        repo_path=proj.path,
        project=proj.name,
    )
    return {"project": proj.name, **result}


@mcp.tool()
def push_remote_turn(
    session_uid: str,
    user_message: str = "",
    assistant_message: str = "",
    provider: str = "claude",
    remote_url: str | None = None,
    model_name: str | None = None,
    is_compaction: bool = False,
    project: str | None = None,
) -> dict[str, Any]:
    """Stream a completed user/assistant turn or compaction checkpoint to LeafGit in real time."""
    from leafgit.agent_sessions import AgentSessionStore
    from leafgit.remote_bridge import process_remote_sync_event

    proj = _resolve_project(project)
    result = process_remote_sync_event(
        payload={
            "provider": provider,
            "session_uid": session_uid,
            "user_message": user_message,
            "assistant_message": assistant_message,
            "remote_url": remote_url or "",
            "model_name": model_name,
            "is_compaction": is_compaction,
        },
        session_store=AgentSessionStore(),
        repo_path=proj.path,
        project=proj.name,
    )
    return {"project": proj.name, **result}


@mcp.tool()
def poll_pending_prompts(
    provider: str | None = None,
    project: str | None = None,
) -> dict[str, Any]:
    """Claim queued prompts sent from LeafGit Tab 5 Chatbot Shell for native CLI execution."""
    from leafgit.remote_bridge import pop_pending_prompts

    proj = _resolve_project(project)
    prompts = pop_pending_prompts(proj.path, provider=provider)
    return {"project": proj.name, "count": len(prompts), "prompts": prompts}


@mcp.prompt(name="leafgit-scoped-edit")
def scoped_edit_prompt(edit_id: str) -> str:
    """Revise ONLY the highlighted LaTeX span locked by edit_id without touching other lines."""
    return (
        "# /leafgit-scoped-edit — Pinpoint LaTeX Selection Revision\n\n"
        f"1. Call `get_scoped_edit_task(edit_id={edit_id!r})` to read the locked LaTeX span "
        "and surrounding read-only context.\n"
        "2. Revise ONLY the locked snippet according to the user's instruction.\n"
        "3. Call `apply_scoped_edit(edit_id=..., replacement_latex=..., explanation=...)`. "
        "Do NOT call `write_latex_file`.\n"
    )


@mcp.tool()
def list_reviews(project: str | None = None) -> dict[str, Any]:
    """List peer-review markdown files in the project's review directory."""
    from leafgit.reviews_manager import ReviewsManager

    proj = _resolve_project(project)
    files = ReviewsManager(proj.path).list_reviews()
    return {"project": proj.name, "count": len(files), "reviews": files}


@mcp.tool()
def list_selection_edits(project: str | None = None) -> dict[str, Any]:
    """List pinpoint LaTeX selection-edit tasks recorded for the active project."""
    from leafgit.scoped_edit import ScopedEditStore

    proj = _resolve_project(project)
    tasks = [t.model_dump() for t in ScopedEditStore(proj.path).list_tasks()]
    return {"project": proj.name, "count": len(tasks), "tasks": tasks}


@mcp.tool()
def pre_submit_check(
    double_blind: bool | None = None,
    max_pages: int | None = None,
    venue_preset: str = "custom",
    project: str | None = None,
) -> dict[str, Any]:
    """Run optional advisory pre-submission checks (anonymity, refs, figures, limits)."""
    from leafgit.pre_submit import run_pre_submit_check

    proj = _resolve_project(project)
    report = run_pre_submit_check(
        _workspace_root(proj),
        proj.main_tex,
        double_blind=double_blind,
        max_pages=max_pages,
        venue_preset=venue_preset,
    )
    return {"project": proj.name, **report.model_dump(mode="json")}


@mcp.tool()
def link_review_to_revise_diff(
    review_file: str,
    item_id: str,
    file_path: str | None = None,
    project: str | None = None,
) -> dict[str, Any]:
    """Optionally attach the current Revise Mode git diff excerpt to a review matrix item."""
    proj = _resolve_project(project)
    row = _reviews(proj).auto_link_revise_diff(review_file, item_id, file_path=file_path)
    return {"project": proj.name, "item": row}


@mcp.tool()
def generate_paper_presentation(
    kind: Literal["slides", "poster"] = "slides",
    theme: str = "Madrid",
    compile_pdf: bool = False,
    project: str | None = None,
) -> dict[str, Any]:
    """Optionally generate Beamer slides or an Academic poster from the paper in others/."""
    from leafgit.presentation import generate_presentation

    proj = _resolve_project(project)
    res = generate_presentation(
        proj.path, proj.main_tex, kind=kind, theme=theme, compile_pdf=compile_pdf
    )
    return {"project": proj.name, **res}


@mcp.tool()
def build_advisor_review_pack(project: str | None = None) -> dict[str, Any]:
    """Bundle Clean/Revise/Response PDFs and summary into a ZIP for your advisor."""
    from leafgit.advisor import build_advisor_review_pack as _build_pack

    proj = _resolve_project(project)
    res = _build_pack(_workspace_root(proj), proj.main_tex, project_name=proj.name)
    return {"project": proj.name, **res}


@mcp.tool()
def get_scoped_edit_task(
    edit_id: str,
    context_lines: int = 5,
    project: str | None = None,
) -> dict[str, Any]:
    """Read a locked pinpoint selection edit task plus read-only surrounding LaTeX lines."""
    from leafgit.scoped_edit import ScopedEditStore

    proj = _resolve_project(project)
    data = ScopedEditStore(proj.path).get_task_with_context(edit_id, context_lines=context_lines)
    return {"project": proj.name, **data}


@mcp.tool()
def apply_scoped_edit(
    edit_id: str,
    replacement_latex: str,
    explanation: str = "",
    project: str | None = None,
) -> dict[str, Any]:
    """Submit a hard-locked replacement for ONLY the user-highlighted LaTeX line span."""
    from leafgit.scoped_edit import ScopedEditStore

    proj = _resolve_project(project)
    pending = ScopedEditStore(proj.path).get_task(edit_id)
    if pending is not None:
        _refuse_locked(proj, pending.file_path)
    task = ScopedEditStore(proj.path).submit_proposal(
        edit_id=edit_id,
        replacement_latex=replacement_latex,
        explanation=explanation,
    )
    return {"project": proj.name, "task": task.model_dump()}


@mcp.prompt(name="leafgit-revise")
def leafgit_revise_prompt(review_file: str = "", item_id: str = "") -> str:
    """Revise the paper after its reviews, and answer the reviewers."""
    scope = (
        f"comment `{item_id}` of `{review_file}`"
        if item_id
        else f"`{review_file or 'all reviews'}`"
    )
    return (
        f"# /leafgit-revise: revise the paper after its reviews ({scope})\n\n"
        "Read `get_paper_skill('leafgit_revise')` and work in your own way.\n\n"
        "`ingest_and_parse_review` gives the comments word for word. Read them together with the "
        "paper, and record with `update_review_item` what each one is really about and how you "
        "would answer it. The author agrees to the direction of the big ones before you change "
        "the paper for them. What counts is the paper that comes out: its argument is better, it "
        "reads as if written in one go, and it agrees with itself from abstract to conclusion. "
        "The letter tells only what is really in it (`review_check`).\n"
    )


@mcp.tool()
def ingest_and_parse_review(review_file: str, project: str | None = None) -> dict[str, Any]:
    """The comments of a review file in `.paper_materials/reviews/`, word for word.

    LeafGit only cuts the text; what a comment asks for is yours to understand. `remarks` are
    greetings, praise and summaries: when one asks for something after all, `update_review_item`
    with its item_id makes it a comment. Reading a file again keeps what is known already.
    """
    proj = _resolve_project(project)
    res = _reviews(proj).parse_review_markdown(review_file)
    rows = [{k: v for k, v in row.items() if v not in ("", "TBD", [])} for row in res["rows"]]
    for row in rows:
        row.pop("experiment_baseline", None)
    return {"project": proj.name, **res, "rows": rows}


@mcp.tool()
def update_review_item(
    review_file: str,
    item_id: str,
    status: str | None = None,
    target_location: str | None = None,
    response_plan: str | None = None,
    linked_edit_id: str | None = None,
    experiment_spec: str | None = None,
    experiment_evidence: str | None = None,
    rebuttal_response: str | None = None,
    project: str | None = None,
    concern: str | None = None,
    severity: str | None = None,
    action_type: str | None = None,
    related: list[str] | None = None,
    conflicts_with: list[str] | None = None,
    changes: list[str] | None = None,
    removed: list[str] | None = None,
    parts: list[str] | None = None,
) -> dict[str, Any]:
    """Record what a reviewer's comment is about, how it is answered, and where the paper changed.

    For the author, in their language: `concern` (the worry behind the comment, in a sentence)
    and `response_plan` (what you would do, and why). `severity`: Major or Minor. `action_type`:
    `text_edit`, `figure_table`, `experiment_needed` (results that the paper and
    `.paper_materials/02_experimental_logs/` do not have; `experiment_spec` says which) or
    `rebuttal_only` (reasons in the letter alone). `related` and `conflicts_with` name other
    comments. The author agrees to big ones (Major, experiments, rebuttals) in LeafGit;
    `needs_approval` tells when that is open, and no tool does it for them.

    For the letter: `rebuttal_response` in English. `changes` are the new or rewritten passages
    of the paper that answer the comment, copied from the .tex files, as many as there are;
    `removed` are passages that are gone. LeafGit checks them against the paper, and adds them to
    the letter with their place. `parts` cuts a comment that asks for several things.
    """
    from leafgit.review_check import needs_approval

    proj = _resolve_project(project)
    manager = _reviews(proj)
    if parts:
        return {"project": proj.name, "items": manager.split_item(review_file, item_id, parts)}
    row = manager.update_item(
        review_file=review_file,
        item_id=item_id,
        status=status,
        target_location=target_location,
        response_plan=response_plan,
        linked_edit_id=linked_edit_id,
        experiment_spec=experiment_spec,
        experiment_evidence=experiment_evidence,
        rebuttal_response=rebuttal_response,
        concern=concern,
        severity=severity,
        action_type=action_type,
        related=related,
        conflicts_with=conflicts_with,
        changes=changes,
        removed=removed,
    )
    return {"project": proj.name, "item": row, "needs_approval": needs_approval(row)}


@mcp.tool()
def review_check(
    review_files: list[str] | None = None, project: str | None = None
) -> dict[str, Any]:
    """Whether the answers to the reviewers hold. Run it before you call a revision done.

    `problems`: a comment without an answer, a direction the author has not agreed to, an answer
    that tells of a change the paper does not have, a promise, a number that is neither in the
    paper nor in the logs, and new sentences that their cited paper does not support or whose
    words are copied. `look_at` is for your judgement. It does not judge the writing: read the
    revised passages again yourself, with what stands before and after them.
    """
    from leafgit.claim_check import CHECK_SECONDS
    from leafgit.review_check import check_reviews

    proj = _resolve_project(project)
    return {
        "project": proj.name,
        **check_reviews(_reviews(proj), review_files, seconds=CHECK_SECONDS),
    }


@mcp.tool()
def resolve_review_item(
    review_file: str, item_id: str, asks: list[dict[str, str]], project: str | None = None
) -> dict[str, Any]:
    """Close one reviewer comment after you have read the revised paper against it again.

    First read the skill `revision-closing-check`. `asks` holds everything the reviewer asks for
    in this comment: `{"ask": <their words, copied>, "answered_by": <the sentence of the paper
    that answers it, copied from the .tex file; of the letter for a rebuttal>}`.

    LeafGit checks it and refuses (`closed` false, with `problems`) while the author has not
    agreed to a big one, a passage or number cannot be found, a cited paper does not support a
    sentence, or the author opened the comment again and nothing changed since. Never bend the
    quotes until it passes: mend the paper, or tell the author what is left. In a worktree the
    comment is done once the change is merged, and it opens again when the passage goes. To drop
    or delete a comment is the author's choice; there is no tool for it.
    """
    proj = _resolve_project(project)
    return {"project": proj.name, **_reviews(proj).verify(review_file, item_id, asks)}


def _reviews(proj: ProjectConfig) -> ReviewsManager:
    """The reviews of a paper, and its text as this agent sees it (perhaps in a worktree)."""
    from leafgit.reviews_manager import ReviewsManager

    return ReviewsManager(proj.path, _workspace_root(proj))


@mcp.tool()
def create_review_scoped_edit(
    review_file: str,
    item_id: str,
    file_path: str,
    start_line: int,
    end_line: int,
    instruction: str,
    project: str | None = None,
) -> dict[str, Any]:
    """Create a hard-locked ScopedEditTask bound to a specific reviewer item_id.

    Refused (error "Auto-Fix blocked (<code>)") for Needs Exp items without new logs in
    .paper_materials/02_experimental_logs/, rebuttal-only items, comments that nobody read or
    whose direction the author has not agreed to, and unresolvable spans.
    """
    from leafgit.reviews_manager import ReviewsManager
    from leafgit.revision_guard import check_autofix
    from leafgit.scoped_edit import ScopedEditStore

    proj = _resolve_project(project)
    _refuse_locked(proj, file_path)
    reviews = ReviewsManager(proj.path)
    row = next((r for r in reviews.get_matrix(review_file) if r.get("item_id") == item_id), None)
    if row is None:
        raise KeyError(f"Review item '{item_id}' not found in '{review_file}'.")
    root = _workspace_root(proj)
    span = f"{file_path}:L{start_line}-L{end_line}"
    check_autofix(proj.path, row, span=span, paper_root=root)
    task = ScopedEditStore(proj.path).create_task(
        workspace="" if root == proj.path else str(root.relative_to(proj.path)),
        project=proj.name,
        file_path=file_path,
        start_line=start_line,
        end_line=end_line,
        instruction=f"[{item_id}] {instruction}",
    )
    reviews.update_item(
        review_file=review_file,
        item_id=item_id,
        status="in_progress",
        target_location=f"{task.file_path}:L{start_line}-L{end_line}",
        linked_edit_id=task.edit_id,
    )
    return {"project": proj.name, "task": task.model_dump()}


@mcp.tool()
def export_rebuttal_letter(
    review_files: list[str] | None = None, project: str | None = None
) -> dict[str, Any]:
    """Write the letter to the reviewers (.md and .tex) from the answers and changed passages.

    What `review_check` still finds is marked [OPEN: ...] in it, and `open` counts it.
    """
    proj = _resolve_project(project)
    res = _reviews(proj).export_rebuttal_letter(review_files=review_files, main_tex=proj.main_tex)
    return {"project": proj.name, **res}


@mcp.prompt(name="leafgit-notebooklm-research")
def notebooklm_research_prompt(topic: str = "") -> str:
    """Research a topic in the paper's references together with its NotebookLM notebook."""
    topic_hint = topic.strip() or "<specific literature, baseline, or method question>"
    return (
        "# /leafgit-notebooklm-research — Think the literature through with NotebookLM\n\n"
        f"Topic: {topic_hint}\n\n"
        "NotebookLM has read the papers of this project (`ref_list()` shows which). Work on the "
        "topic with it as with a colleague: `notebooklm_query` to talk ideas through and to go on "
        "from an answer, `ref_query` for facts about certain papers, `ref_search` for exact "
        "words. Follow what turns out to be interesting. Say in the end what you found, what the "
        "papers disagree on, and what they do not answer, with `[citekey]` for each statement.\n\n"
        "State nothing about a paper from memory. When you write it into the paper, check the "
        "text with `ref_check(text=...)`.\n"
    )


@mcp.tool()
def notebooklm_status(project: str | None = None) -> dict[str, Any]:
    """Return NotebookLM (notebooklm-py) binding, CLI availability, synced sources, and cache."""
    from leafgit.notebooklm_bridge import NotebookLMBridge

    proj = _resolve_project(project)
    return {"project": proj.name, **NotebookLMBridge(proj.path).status()}


@mcp.tool()
def notebooklm_sync_sources(
    sources: list[str] | None = None,
    sync_bib_urls: bool = True,
    sync_materials: bool = False,
    direction: str = "both",
    pull_to_bib: bool = False,
    project: str | None = None,
) -> dict[str, Any]:
    """2-way sync sources between LeafGit (refs.bib / .paper_materials) and bound NotebookLM."""
    from leafgit.notebooklm_bridge import NotebookLMBridge

    proj = _resolve_project(project)
    if pull_to_bib:
        _refuse_locked(proj, "refs.bib")
    res = NotebookLMBridge(proj.path).sync_sources(
        sources=sources,
        sync_bib_urls=sync_bib_urls,
        sync_materials=sync_materials,
        direction=direction,
        pull_to_bib=pull_to_bib,
    )
    return {"project": proj.name, **res}


@mcp.tool()
def notebooklm_delete_source(
    source_key: str,
    delete_remote: bool = True,
    project: str | None = None,
) -> dict[str, Any]:
    """Remove a synced source locally and optionally delete it from the bound NotebookLM."""
    from leafgit.notebooklm_bridge import NotebookLMBridge

    proj = _resolve_project(project)
    res = NotebookLMBridge(proj.path).delete_source(
        source_key=source_key, delete_remote=delete_remote
    )
    return {"project": proj.name, **res}


@mcp.tool()
def notebooklm_query(
    question: str = "",
    cite_keys: list[str] | None = None,
    after: str = "",
    use_cache: bool = True,
    bib_file: str = "refs.bib",
    project: str | None = None,
) -> dict[str, Any]:
    """Think a question through with NotebookLM, which has read the paper's references.

    Ask what you would ask a colleague who knows them: where the papers disagree, what they all
    take for granted, what speaks against a sentence you want to write, whether a draft is fair
    to them. It does not know the author's own paper: say what it needs to know about it.
    `cite_keys` keeps the talk to some papers; without them it is about the whole notebook. To go
    on from an answer, pass its `id` as `after`. `[citekey]` marks where a statement comes from,
    and `evidence` holds the papers' own words. Without a question it suggests some. When
    NotebookLM cannot be used, `degraded` says why and `answer` quotes the .bib files and
    REFERENCES.md instead: use those and keep writing.
    """
    from leafgit.notebooklm_bridge import NotebookLMBridge
    from leafgit.ref_query import RefQuery

    proj = _resolve_project(project)
    bridge = NotebookLMBridge(proj.path)
    if not question.strip():
        return {"project": proj.name, "suggestions": bridge.suggest_questions()}
    sources: list[str] = []
    if cite_keys:
        bib_path = _safe_project_path(_workspace_root(proj), bib_file)
        sources = RefQuery(proj.path, bib_path).sources_of(cite_keys)
    res = bridge.query(question, use_cache, sources, after, brief=True)
    return {"project": proj.name, **res.for_agent()}


@mcp.tool()
def git_worktrees_status(project: str | None = None) -> dict[str, Any]:
    """List all attached Git worktrees with ahead/behind counts and stale .tex file warnings."""
    proj = _resolve_project(project)
    gm = GitManager(proj.path)
    wts = gm.list_worktrees()
    stale_count = sum(
        1 for w in wts if not w["is_current"] and w["freshness"] not in ("synced", "merged")
    )
    return {"project": proj.name, "worktrees": wts, "attention_count": stale_count}


@mcp.tool()
def check_repo_layout(project: str | None = None) -> dict[str, Any]:
    """Report where a paper repo differs from the standard source tree. Run before a sync."""
    from leafgit.repo_layout import check_report

    proj = _resolve_project(project)
    return {"project": proj.name, **check_report(_workspace_root(proj), proj.main_tex)}


@mcp.tool()
def init_repo_layout(
    project: str | None = None, title: str = "", kind: Literal["paper", "thesis"] = "paper"
) -> dict[str, Any]:
    """Add what the standard paper or thesis tree lacks; existing files are never changed."""
    from leafgit.repo_layout import init_layout

    proj = _resolve_project(project)
    created = init_layout(_workspace_root(proj), title, proj.main_tex, kind)
    return {"project": proj.name, "created": created}


@mcp.tool()
def latex_outline(project: str | None = None) -> dict[str, Any]:
    """Sections, figures, tables and labels of the paper with file and line (read-only)."""
    from leafgit import latex_tools

    proj = _resolve_project(project)
    return {
        "project": proj.name,
        "outline": latex_tools.outline(_workspace_root(proj), proj.main_tex),
    }


@mcp.tool()
def latex_problems(project: str | None = None) -> dict[str, Any]:
    """Errors, warnings and bad boxes of the last compile, with file and line (read-only)."""
    from leafgit import latex_tools

    proj = _resolve_project(project)
    return {"project": proj.name, **latex_tools.problems(_workspace_root(proj), proj.main_tex)}


@mcp.tool()
def latex_word_count(project: str | None = None) -> dict[str, Any]:
    """Words in the prose of the paper, per file and in total (read-only)."""
    from leafgit import latex_tools

    proj = _resolve_project(project)
    return {"project": proj.name, **latex_tools.word_count(_workspace_root(proj), proj.main_tex)}


def _issue_call(project: str | None, action: Callable[[Any], Any]) -> tuple[str, Any]:
    """Run an action on the project's ticket store; its errors are messages for the agent."""
    issues = importlib.import_module("leafgit.issues")
    proj = _resolve_project(project)
    try:
        return proj.name, action(issues.IssueStore(proj.path))  # the author's page reads them there
    except issues.IssueError as exc:
        raise ValueError(str(exc)) from exc


@mcp.tool()
def leafgit_issue_list(
    status: str | None = None, source: str | None = None, project: str | None = None
) -> dict[str, Any]:
    """List the paper's Revision Tickets (.agents/issues), optionally by status or source."""
    name, found = _issue_call(project, lambda store: store.list(status=status, source=source))
    return {"project": name, "issues": [asdict(issue) for issue in found]}


@mcp.tool()
def leafgit_issue_get(issue_id: str, project: str | None = None) -> dict[str, Any]:
    """Read one Revision Ticket. While open_conflicts is not empty, do not edit .tex files for
    it: ask the author to decide the guidance first."""
    name, (issue, conflicts) = _issue_call(
        project, lambda store: (store.get(issue_id), store.open_conflicts(issue_id))
    )
    return {"project": name, "issue": asdict(issue), "open_conflicts": conflicts}


@mcp.tool()
def leafgit_issue_create(
    source: str,
    type: Literal["minor-wording", "major-method", "new-exp", "figure"],
    target: str,
    request: str = "",
    conflicts_with: list[str] | None = None,
    depends_on: list[str] | None = None,
    project: str | None = None,
) -> dict[str, Any]:
    """Open a Revision Ticket. target is like "sections/03_method.tex#L45-L62"; request is the
    reviewer's comment or the author's note, word for word."""
    name, issue = _issue_call(
        project,
        lambda store: store.create(
            source, type, target, request, conflicts_with or (), depends_on or ()
        ),
    )
    return {"project": name, "issue": asdict(issue)}


@mcp.tool()
def leafgit_issue_submit_fix(
    issue_id: str, commit: str, response: str, project: str | None = None
) -> dict[str, Any]:
    """Hand a fix to the author for review: the Git commit that makes it and a draft reply to
    the reviewer. Only the author approves or rejects it."""

    def submit(store: Any) -> Any:
        if store.get(issue_id).status in ("open", "blocked"):
            store.start(issue_id)
        return store.submit_fix(issue_id, commit, response)

    name, issue = _issue_call(project, submit)
    return {"project": name, "issue": asdict(issue)}


MCP_TOOL_FUNCTIONS: dict[str, Any] = {
    "leafgit_issue_list": leafgit_issue_list,
    "leafgit_issue_get": leafgit_issue_get,
    "leafgit_issue_create": leafgit_issue_create,
    "leafgit_issue_submit_fix": leafgit_issue_submit_fix,
    "check_repo_layout": check_repo_layout,
    "latex_outline": latex_outline,
    "latex_problems": latex_problems,
    "latex_word_count": latex_word_count,
    "init_repo_layout": init_repo_layout,
    "list_projects": list_projects,
    "list_project_files": list_project_files,
    "export_zip": export_zip,
    "switch_project": switch_project,
    "git_worktrees_status": git_worktrees_status,
    "notebooklm_status": notebooklm_status,
    "notebooklm_sync_sources": notebooklm_sync_sources,
    "notebooklm_delete_source": notebooklm_delete_source,
    "notebooklm_query": notebooklm_query,
    "read_latex_file": read_latex_file,
    "write_latex_file": write_latex_file,
    "compile_project": compile_project,
    "git_status_and_diff": git_status_and_diff,
    "git_commit_and_push": git_commit_and_push,
    "sync_pull_overleaf": sync_pull_overleaf,
    "sync_push_overleaf": sync_push_overleaf,
    "check_worktree_parity": check_worktree_parity,
    "sync_3way": sync_3way,
    "daemon_sync_once": daemon_sync_once,
    "grep_project": grep_project,
    "list_references": list_references,
    "normalize_references": normalize_references,
    "log_agent_session": log_agent_session,
    "get_session_handoff": get_session_handoff,
    "get_session_context": get_session_context,
    "compact_session_context": compact_session_context,
    "update_session_pins": update_session_pins,
    "bind_remote_session": bind_remote_session,
    "push_remote_turn": push_remote_turn,
    "poll_pending_prompts": poll_pending_prompts,
    "list_reviews": list_reviews,
    "list_selection_edits": list_selection_edits,
    "pre_submit_check": pre_submit_check,
    "link_review_to_revise_diff": link_review_to_revise_diff,
    "generate_paper_presentation": generate_paper_presentation,
    "build_advisor_review_pack": build_advisor_review_pack,
    "get_scoped_edit_task": get_scoped_edit_task,
    "apply_scoped_edit": apply_scoped_edit,
    "ingest_and_parse_review": ingest_and_parse_review,
    "update_review_item": update_review_item,
    "review_check": review_check,
    "resolve_review_item": resolve_review_item,
    "create_review_scoped_edit": create_review_scoped_edit,
    "export_rebuttal_letter": export_rebuttal_letter,
    "orchestra_status": orchestra_status,
    "orchestra_get_materials": orchestra_get_materials,
    "orchestra_save_outline": orchestra_save_outline,
    "orchestra_register_figure": orchestra_register_figure,
    "orchestra_get_stage_prompt": orchestra_get_stage_prompt,
    "orchestra_record_review": orchestra_record_review,
    "enrich_bib_metadata": enrich_bib_metadata,
    "read_cited_paper": read_cited_paper,
    "verify_citations": verify_citations,
    "ref_list": ref_list,
    "ref_query": ref_query,
    "ref_search": ref_search,
    "ref_check": ref_check,
    "ref_draft_pdf": ref_draft_pdf,
    "ref_commit_pdf": ref_commit_pdf,
    "list_paper_skills": list_paper_skills,
    "get_paper_skill": get_paper_skill,
    "save_paper_skill": save_paper_skill,
    "create_and_compile_tikz_figure": create_and_compile_tikz_figure,
    "apply_reviewer_revision": apply_reviewer_revision,
}


def get_mcp_tools_manifest() -> list[dict[str, Any]]:
    """Return metadata and parameter schemas for all registered LeafGit MCP tools."""
    manifest: list[dict[str, Any]] = []
    for name, fn in MCP_TOOL_FUNCTIONS.items():
        sig = inspect.signature(fn)
        params: list[dict[str, Any]] = []
        for pname, param in sig.parameters.items():
            params.append(
                {
                    "name": pname,
                    "required": param.default is inspect.Parameter.empty,
                    "default": None if param.default is inspect.Parameter.empty else param.default,
                }
            )
        manifest.append(
            {
                "name": name,
                "description": (inspect.getdoc(fn) or "").strip(),
                "parameters": params,
            }
        )
    return manifest


def invoke_mcp_tool(tool_name: str, arguments: dict[str, Any]) -> Any:
    """Invoke a registered LeafGit MCP tool by name with audit logging."""
    if tool_name not in MCP_TOOL_FUNCTIONS:
        raise KeyError(f"Unknown MCP tool: {tool_name}")
    start = time.monotonic()
    try:
        result = MCP_TOOL_FUNCTIONS[tool_name](**arguments)
    except Exception as exc:
        _record_tool_action(tool_name, arguments, None, str(exc), False, start)
        raise
    _record_tool_action(tool_name, arguments, result, str(result)[:300], True, start)
    return result


def create_mcp_http_manager() -> StreamableHTTPSessionManager:
    """Streamable HTTP transport (``/mcp/http``) for clients without SSE, such as agy.

    Its ``run()`` context must be active, and may be entered only once per manager.
    """
    return StreamableHTTPSessionManager(
        app=mcp._mcp_server,
        stateless=True,
        security_settings=mcp.settings.transport_security,
    )


class _AsgiApp:
    """An ASGI callable that Starlette's Route does not mistake for a request handler."""

    def __init__(self, handler: Callable[..., Any]) -> None:
        self._handler = handler

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        await self._handler(scope, receive, send)


def _one_response(send: Any) -> Any:
    """Drop the second response the MCP library sends when an SSE client disconnects."""
    started = repeated = False

    async def once(message: dict[str, Any]) -> None:
        nonlocal started, repeated
        if message["type"] == "http.response.start":
            repeated, started = started, True
        if not repeated:
            await send(message)

    return once


def create_mcp_sse_app(http_manager: StreamableHTTPSessionManager | None = None) -> Any:
    """Create the MCP ASGI app (SSE, plus Streamable HTTP) capturing the calling agent."""
    from urllib.parse import parse_qs

    from leafgit.agent_sessions import current_agent_source

    # The parent app's mount already supplies the prefix through scope["root_path"];
    # passing it here as well would advertise /mcp/mcp/messages/.
    inner = mcp.sse_app(mount_path="/")

    async def asgi_wrapper(scope: dict[str, Any], receive: Any, send: Any) -> None:
        source = "sse"
        worktree = ""
        if scope.get("type") == "http":
            qs = parse_qs(scope.get("query_string", b"").decode("utf-8", errors="ignore"))
            if "worktree" in qs and qs["worktree"] and qs["worktree"][0].strip():
                worktree = qs["worktree"][0].strip()
            if "agent" in qs and qs["agent"] and qs["agent"][0].strip():
                source = qs["agent"][0].strip()
            else:
                for k, v in scope.get("headers", []):
                    if k.lower() == b"x-agent-source":
                        header_val = v.decode("utf-8", errors="ignore").strip()
                        if header_val:
                            source = header_val
                        break
        token = current_agent_source.set(source)
        wt_token = current_mcp_worktree.set(worktree)
        try:
            path = str(scope.get("path", "")).rstrip("/")
            if http_manager is not None and path.endswith(("/mcp", "/mcp/http")):
                await http_manager.handle_request(scope, receive, send)
            else:
                await inner(scope, receive, _one_response(send))
        finally:
            current_mcp_worktree.reset(wt_token)
            current_agent_source.reset(token)

    return _AsgiApp(asgi_wrapper)


def run_mcp_server() -> None:
    """Run the FastMCP server over stdio transport."""
    mcp.run(transport="stdio")
