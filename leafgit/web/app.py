"""FastAPI backend for LeafGit Web IDE, PDF preview, Git/Overleaf sync, and WebSocket events."""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import hmac
import inspect
import ipaddress
import logging
import mimetypes
import os
import re
import shutil
import tempfile
import threading
from collections import Counter
from collections.abc import AsyncIterator, Callable, Coroutine, Iterator, Mapping
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, unquote, urlsplit

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile, WebSocket
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask
from starlette.requests import HTTPConnection
from starlette.responses import Response
from starlette.routing import Route

from leafgit import file_locks
from leafgit.chat_queue import ChatQueue, QueueError
from leafgit.compiler import LATEXMK_RC_NAMES, LatexCompiler
from leafgit.event_bus import EventBus, SyncEvent
from leafgit.fsutil import (
    atomic_write_bytes,
    atomic_write_text,
    lines_of,
    one_writer,
    os_error_text,
    save_source,
    writing,
)
from leafgit.git_ops import GitError, GitManager
from leafgit.overleaf_wrapper import IGNORED_DIRS, OverleafAuthError, OverleafClient, OverleafError
from leafgit.registry import (
    Language,
    LatexEngine,
    ProjectAlreadyExistsError,
    ProjectConfig,
    ProjectNotFoundError,
    ProjectRegistry,
    RegistryError,
)
from leafgit.worktree_registry import WorktreeRegistryError

STATIC_DIR = Path(__file__).parent / "static"
logger = logging.getLogger(__name__)


class AddProjectRequest(BaseModel):
    name: str
    local_path: str
    overleaf_id: str = "local_only"
    main_tex: str = "main.tex"
    engine: LatexEngine = "pdflatex"


class SaveFileRequest(BaseModel):
    path: str
    content: str
    # The text as it was opened: when the file on disk is another one by now, nothing is written.
    base: str | None = None


class ShareRequest(BaseModel):
    on: bool


class CreateEntryRequest(BaseModel):
    path: str
    kind: Literal["file", "folder"] = "file"


class MoveEntryRequest(BaseModel):
    path: str
    new_path: str


class CompileRequest(BaseModel):
    engine: str | None = None
    clean: bool = False  # delete the files of earlier builds first ("Recompile from scratch")
    mode: Literal["auto", "revise", "clean"] = "auto"


class CompileOptions(BaseModel):
    highlight: bool


class TikzBlocksRequest(BaseModel):
    text: str


class TikzRenderRequest(BaseModel):
    code: str
    text: str = ""  # the document the block sits in: its TikZ library lines are reused
    dpi: int = 150


class ProjectConfigRequest(BaseModel):
    action: Literal["apply", "keep"]


class GitCommitRequest(BaseModel):
    message: str
    push: bool = False
    paths: list[str] | None = None  # only these files; None commits every change


class OverleafPullRequest(BaseModel):
    auto_backup: bool = True


class OverleafLoginRequest(BaseModel):
    cookie: str


class McpCallRequest(BaseModel):
    tool: str
    arguments: dict[str, Any] = {}


class Sync3WayRequest(BaseModel):
    dry_run: bool = False
    push_github: bool = True


class DaemonStartRequest(BaseModel):
    interval_seconds: int = Field(default=300, ge=1)
    push_github: bool = True


class GrepRequest(BaseModel):
    query: str
    regex: bool = False
    case_sensitive: bool = False
    file_path: str | None = None


class ReplaceRequest(BaseModel):
    query: str
    replacement: str
    regex: bool = False
    case_sensitive: bool = False
    file_path: str | None = None


class BibSearchRequest(BaseModel):
    query: str
    proxy: str | None = None


class BibAddRequest(BaseModel):
    bib_file: str = "refs.bib"
    raw_bibtex: str
    replace_cite_key: str | None = None
    base: str | None = None  # the entry as the author saw it: 409 when the file has another one
    sync_tex: bool = True


class BibLockRequest(BaseModel):
    bib_file: str = "refs.bib"
    locked: bool = True


class BibNormalizeRequest(BaseModel):
    bib_file: str = "refs.bib"
    sync_scholar: bool = True
    cite_key: str | None = None
    sync_cite_keys: bool = True
    proxy: str | None = None


class BibSyncCitesRequest(BaseModel):
    bib_file: str = "refs.bib"
    mapping: dict[str, str] | None = None  # None: the renames LeafGit recorded


class BibPasteRequest(BaseModel):
    bib_file: str = "refs.bib"
    raw_bibtex: str
    sync_cite_keys: bool = True


class AgentSessionCreateRequest(BaseModel):
    agent_name: str
    model_name: str | None = None
    session_title: str
    user_intent: str
    agent_response_summary: str
    commit_sha: str | None = None
    remote_url: str | None = None


class AgentMessageCreateRequest(BaseModel):
    role: str = "user"
    content: str
    attachments: list[dict[str, Any]] = []
    pty_session_id: str | None = None


class RemoteSessionUpdateRequest(BaseModel):
    remote_url: str


class SessionModelUpdateRequest(BaseModel):
    agent_name: str = Field(..., min_length=1, max_length=60)
    model_name: str | None = Field(default=None, max_length=200)


class SessionTitleUpdateRequest(BaseModel):
    session_title: str = Field(..., max_length=200)


class RemoteSyncEventRequest(BaseModel):
    provider: str = "claude"
    native_session_id: str | None = None
    session_uid: str | None = None
    session_title: str | None = None
    hook_event: str | None = None
    user_message: str = ""
    assistant_message: str = ""
    remote_url: str | None = None
    model_name: str | None = None
    is_compaction: bool = False
    repo: str = ""


class RemoteSyncInstallRequest(BaseModel):
    leafgit_url: str = "http://localhost:8765"


class SkillRef(BaseModel):
    id: str = Field(min_length=1, max_length=120)
    mode: Literal["once", "pinned"] = "once"


class ChatRef(BaseModel):
    kind: Literal["review", "ticket"]
    id: str = Field(min_length=1, max_length=160)


class RemoteDispatchRequest(BaseModel):
    provider: str = "claude"
    session_uid: str = ""
    model_name: str | None = None
    prompt: str
    run: bool = False  # run the CLI here and put its reply in the chat `session_id`
    session_id: int | None = None
    effort: str | None = None
    permission: str | None = None
    worktree_id: str | None = None
    popup: bool = False
    pending_handoff: bool = False
    skills: list[SkillRef] = Field(default_factory=list, max_length=24)
    refs: list[ChatRef] = Field(default_factory=list, max_length=24)
    skill_auto: bool = False  # a chat message: LeafGit may add skills when Skill auto is on


class ChatQueueRequest(BaseModel):
    """A message written while the agent is busy: what the dispatch request would carry."""

    prompt: str = ""
    provider: str = "claude"
    model_name: str | None = None
    effort: str | None = None
    permission: str | None = None
    worktree_id: str | None = None
    pending_handoff: bool = False
    skills: list[SkillRef] = Field(default_factory=list, max_length=24)
    refs: list[ChatRef] = Field(default_factory=list, max_length=24)  # ? review / ! ticket
    attachments: list[dict[str, Any]] = Field(default_factory=list, max_length=20)
    skill_auto: bool = False


class ChatQueuePatch(BaseModel):
    prompt: str | None = None
    position: int | None = Field(None, ge=0)


class ProtectMainRequest(BaseModel):
    protect_main_branch: bool


class UndoCheckpointRequest(BaseModel):
    checkpoint_sha: str = ""


class DirtyFilesRequest(BaseModel):
    files: list[str] = Field(default_factory=list)


class AiSettingsUpdateRequest(BaseModel):
    idle_timeout_seconds: int | None = None
    max_wall_seconds: int | None = None
    ollama_url: str | None = None
    ollama_num_ctx: int | None = None
    skill_auto: bool | None = None


class ResolveSelectionRequest(BaseModel):
    page: int = 1
    x_pt: float = 72.0
    y_pt: float = 72.0
    selected_text: str = ""
    word: str = ""


class LanguageRequest(BaseModel):
    language: Language
    add_packages: bool = False


class LatexLintRequest(BaseModel):
    file: str
    text: str = Field(max_length=2_000_000)


class SpellingWordRequest(BaseModel):
    word: str = Field(max_length=64)


class AiSuggestRequest(BaseModel):
    provider: str = Field("claude", max_length=20)
    model: str = Field("", max_length=100)
    before: str = Field(max_length=2000)  # ai_suggest.MAX_BEFORE: only a window is sent
    after: str = Field("", max_length=500)


class ScopedEditCreateRequest(BaseModel):
    file_path: str
    start_line: int
    end_line: int
    instruction: str
    provider: str = "claude"
    model: str = Field("", max_length=200)
    session_id: int | None = None
    auto_apply: bool = False
    pty_session_id: str | None = None
    run_agent: bool = False  # run the CLI here and propose the edit
    previous_edit_id: str = ""


class ScopedEditProposalRequest(BaseModel):
    replacement_latex: str
    explanation: str = ""


class ScopedEditAcceptRequest(BaseModel):
    recompile: bool = True


class SynctexForwardRequest(BaseModel):
    file: str
    line: int
    column: int = 0


class RevertHunkRequest(BaseModel):
    path: str
    hunk_id: str


LoginProvider = Literal["github", "overleaf", "notebooklm"]


class BrowserLoginRequest(BaseModel):
    provider: LoginProvider


class LinkRequest(BaseModel):
    remote_id: str


class OpenProjectRequest(BaseModel):
    path: str | None = None
    name: str | None = None
    overleaf_id: str | None = None


class NodeConfigRequest(BaseModel):
    device_name: str | None = None
    node_role: Literal["primary", "secondary"] | None = None


class ReviewAutoFixRequest(BaseModel):
    item_id: str | None = None
    provider: str = "claude"


class ReviewSpanRequest(BaseModel):
    target_location: str


class ReviewApproveRequest(BaseModel):
    item_ids: list[str] | None = None  # none: all that wait
    action_type: str | None = None
    note: str = Field(default="", max_length=1000)
    undo: bool = False
    seen: dict[str, str] | None = None  # the directions that the page showed


class ReviewCloseRequest(BaseModel):
    item_ids: list[str] | None = None  # none: all that are open
    how: str = "resolved"  # or closed
    reason: str = Field(default="", max_length=1000)
    undo: bool = False


class ReviewDeleteRequest(BaseModel):
    item_ids: list[str] = Field(min_length=1)
    undo: bool = False


class ExportRebuttalRequest(BaseModel):
    review_files: list[str] | None = None
    compile_pdf: bool = False
    revise_color_hex: str | None = None


class LinkReviewDiffRequest(BaseModel):
    review_file: str
    item_id: str
    file_path: str | None = None


class SynctexInverseRequest(BaseModel):
    page: int = Field(ge=1)
    x_pt: float
    y_pt: float
    mode: Literal["auto", "clean", "revise"] = "auto"
    selected_text: str = ""
    word: str = ""


class NotebookLMBindRequest(BaseModel):
    notebook_id: str
    title: str = ""
    url: str = ""


class NotebookLMSyncRequest(BaseModel):
    sources: list[str] | None = None
    sync_bib_urls: bool = True
    sync_materials: bool = False
    direction: str = "both"
    pull_to_bib: bool = False


class NotebookLMQueryRequest(BaseModel):
    question: str
    use_cache: bool = True


class NotebookLMNoteRequest(BaseModel):
    title: str = "Studio Note"
    content: str
    kind: str = "note"


class GitMergeBranchRequest(BaseModel):
    branch: str
    # path -> how to settle a conflict with main's uncommitted edit (see worktree_merge)
    local_resolutions: dict[str, Any] = Field(default_factory=dict)


def _safe_path(root: Path, rel_path: str) -> Path:
    resolved_root = root.resolve()
    target = (resolved_root / rel_path).resolve()
    if not target.is_relative_to(resolved_root):
        raise HTTPException(status_code=400, detail="Path escapes project directory.")
    return target


def _writable_path(root: Path, rel_path: str) -> Path:
    """Like _safe_path, but refuse writes into .git (hooks and config can execute code)."""
    target = _safe_path(root, rel_path)
    if ".git" in target.relative_to(root.resolve()).as_posix().lower().split("/"):
        raise HTTPException(status_code=400, detail="Writing inside .git is not allowed.")
    if target.name.lower() in LATEXMK_RC_NAMES:
        raise HTTPException(status_code=400, detail="latexmkrc files cannot be changed here.")
    return target


# The paper that the asking page shows (header X-LeafGit-Paper). Another tab or a terminal may have
# opened another one since: what the page saves, deletes or sends must not land there.
_page_paper: ContextVar[str] = ContextVar("page_paper", default="")

_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
ATTACHMENTS_DIR = ".paper_materials/chat_attachments"  # files attached to a chat message
_LOCAL_SUFFIXES = (".localhost", ".local", ".internal", ".ts.net")


def _same_origin(headers: Mapping[str, str]) -> bool:
    """True unless a browser says the request comes from another site (CLI/MCP send no Origin)."""
    origin = headers.get("origin")
    try:
        return origin is None or urlsplit(origin).netloc == headers.get("host")
    except ValueError:
        return False


def _trusted_host(headers: Mapping[str, str]) -> bool:
    """Reject public DNS names, which a hostile page can re-point at this server (rebinding)."""
    try:
        host = urlsplit(f"//{headers.get('host', '')}").hostname
    except ValueError:
        return False
    if not host or "." not in host or host.endswith(_LOCAL_SUFFIXES):
        return True
    allowed = os.environ.get("LEAFGIT_ALLOWED_HOSTS", "")
    if host in {h.strip().lower() for h in allowed.split(",")}:
        return True
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def _token_matches(given: str | None, expected: str) -> bool:
    return hmac.compare_digest((given or "").encode(), expected.encode())


def _cookie_name(connection: HTTPConnection) -> str:
    # Browsers share the cookies of 127.0.0.1 between ports, so each port has its own name.
    return f"leafgit_token_{connection.url.port or 80}"


class _HideToken(logging.Filter):
    """uvicorn logs query strings: keep `?token=` out of the server log."""

    _QUERY = re.compile(r"([?&]token=)[^&\s\"]*")

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                self._QUERY.sub(r"\1<hidden>", arg) if isinstance(arg, str) else arg
                for arg in record.args
            )
        return True


_HIDE_TOKEN = _HideToken()


def _tree_path(root: Path, rel_path: str) -> Path:
    """Resolve a file-tree entry the user may change: inside the project and not hidden."""
    base = root.resolve()
    clean = rel_path.strip()
    target = _writable_path(base, clean)
    if target == base:
        raise HTTPException(status_code=400, detail="Enter a file or folder name.")
    if any(part in IGNORED_DIRS for part in target.relative_to(base).parts):
        raise HTTPException(status_code=400, detail=f"'{clean}' is inside a hidden folder.")
    if (base / clean).is_symlink():
        raise HTTPException(status_code=400, detail="Symbolic links cannot be changed here.")
    return target


def _existing_entry(root: Path, rel_path: str, main_tex: str) -> Path:
    """Return an entry that is safe to move or delete."""
    target = _tree_path(root, rel_path)
    if not target.exists():
        raise HTTPException(status_code=404, detail=f"Not found: {rel_path}")
    if (root.resolve() / main_tex).resolve().is_relative_to(target):
        raise HTTPException(status_code=400, detail=f"The main document {main_tex} is required.")
    if target.is_dir() and any(p.name in IGNORED_DIRS for p in target.rglob("*")):
        raise HTTPException(status_code=400, detail="This folder contains hidden project data.")
    return target


def _compile_search_pattern(query: str, regex: bool, case_sensitive: bool) -> Any:
    flags = 0 if case_sensitive else re.IGNORECASE
    pattern_str = query if regex else re.escape(query)
    try:
        return re.compile(pattern_str, flags)
    except re.error as exc:
        raise HTTPException(status_code=400, detail=f"Invalid regex: {exc}") from exc


def _replace_in_lines(pattern: Any, replacement: Any, text: str) -> tuple[str, int]:
    """Replace what Find lists: Find looks at one line at a time, so `^` and `$` mean a line and
    `\\s+$` leaves the line ends. Only a search that names a line break itself goes across lines."""
    if "\n" in pattern.pattern or "\\n" in pattern.pattern:
        return pattern.subn(replacement, text)  # type: ignore[no-any-return]
    parts = re.split(r"(\r\n|\r|\n)", text)
    total = 0
    for i in range(0, len(parts), 2):
        parts[i], count = pattern.subn(replacement, parts[i])
        total += count
    return "".join(parts), total


def _iter_text_files(root: Path, file_path: str | None = None) -> list[Path]:
    from leafgit.overleaf_wrapper import TEXT_SUFFIXES

    if file_path is not None:
        target = _safe_path(root, file_path)
        return [target] if target.is_file() else []
    files: list[Path] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if any(part in IGNORED_DIRS for part in rel.parts):
            continue
        if path.suffix.lower() in TEXT_SUFFIXES:
            files.append(path)
    return files


def create_app(
    config_dir: Path | None = None, auth_token: str | None = None, *, warm_scanner: bool = False
) -> FastAPI:
    """Application factory for the LeafGit FastAPI Web IDE server.

    ``warm_scanner`` starts the first model scan with the server (the real server does), so the
    model lists are complete by the time a page asks.
    """
    from fastapi.responses import JSONResponse

    from leafgit.agent_sessions import AgentSessionStore
    from leafgit.chat_terminal import conversation_exists, session_id_of
    from leafgit.mcp_server import create_mcp_http_manager, create_mcp_sse_app
    from leafgit.project_lifecycle import purge_trash
    from leafgit.sync_engine import AutoSyncDaemon, SyncEngine
    from leafgit.web.account_routes import account_router
    from leafgit.web.chat_terminal_routes import (
        chat_terminal_router,
        holds_session,
        release_idle,
    )
    from leafgit.web.conflict_routes import conflicts_router
    from leafgit.web.hosts import hosts_router
    from leafgit.web.issue_routes import issues_router
    from leafgit.web.new_routes import new_router
    from leafgit.web.presentation_routes import presentation_router
    from leafgit.web.project_routes import project_router
    from leafgit.web.pty_manager import PtyManager
    from leafgit.web.ref_routes import refs_router
    from leafgit.web.scm_routes import scm_router
    from leafgit.web.skill_routes import skills_router
    from leafgit.web.submission_routes import submission_router
    from leafgit.web.version_routes import version_router
    from leafgit.web.vscode_routes import vscode_router
    from leafgit.web.worktree_routes import worktree_router
    from leafgit.worktree_lifecycle import WorkspacePinRegistry

    mcp_http = create_mcp_http_manager()

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        from leafgit.registry import get_default_config_dir as _default_cfg

        purge_trash(config_dir or _default_cfg())
        if warm_scanner:
            model_scanner.start_background_scan()
        async with mcp_http.run():
            yield
        pty_manager.detach_all()  # tmux sessions go on for the next server
        stop_vscode()  # not tmux: code-server stops with the server that started it

    agent_tasks: set[asyncio.Task[None]] = set()
    agent_locks: dict[str, asyncio.Lock] = {}

    def _start_agent_turn(turn: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(turn)
        agent_tasks.add(task)  # the loop keeps only a weak reference
        task.add_done_callback(agent_tasks.discard)

    def _unexpected_error(provider: str, exc: BaseException) -> str:
        """What the author reads when LeafGit itself, not the agent, failed."""
        detail = " ".join(str(exc).split())[:300]
        what = f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__
        return f"{provider} turn could not finish ({what}). Send the message again."

    turn_counts: dict[int, int] = {}  # chat id -> turns started and not yet finished
    # Steers at the front of the queue that wait for the turn they stopped to end
    queue_locks: dict[int, asyncio.Lock] = {}
    # Chats whose next queued message is on its way: idle for nobody who asks meanwhile
    starting: Counter[int] = Counter()
    restarting: dict[int, int] = {}
    mcp_state = {"url": ""}  # where the agents of a turn reach LeafGit's MCP server

    def _turn_active(sid: int) -> bool:
        return turn_counts.get(sid, 0) > 0 or run_registry.is_running(sid)

    async def _guarded_chat_turn(
        proj: ProjectConfig,
        req: RemoteDispatchRequest,
        sid: int,
        turn: Coroutine[Any, Any, bool],
    ) -> None:
        """Every started turn ends with a message in the chat: the page polls until it sees one.

        Afterwards the chat's next queued message (or the Steer that stopped this turn) starts."""
        ended_well = False
        try:
            ended_well = await turn
        except Exception as exc:
            logger.exception("Chat turn for session %s failed", sid)
            with contextlib.suppress(Exception):
                session_store.add_message(
                    sid,
                    "assistant",
                    f"⚠️ {_unexpected_error(req.provider, exc)}",
                    repo_path=proj.path,
                    provider=req.provider,
                    model_name=req.model_name or "",
                )
            with contextlib.suppress(Exception):
                await bus.publish(
                    SyncEvent(
                        event_type="remote_sync_turn",
                        project=proj.name,
                        message=f"[{req.provider}] failed",
                        payload={"session_id": sid, "session_uid": req.session_uid, "failed": True},
                    )
                )
        finally:
            turn_counts[sid] = turn_counts.get(sid, 1) - 1
        try:
            await _run_next_queued(proj, sid, ended_well)
        except Exception:
            logger.exception("Starting the next queued message of session %s failed", sid)

    fastapi_app = FastAPI(
        title="LeafGit Web IDE & Sync Dashboard", version="1.38.2", lifespan=lifespan
    )
    bus = EventBus(config_dir=config_dir)
    session_store = AgentSessionStore(config_dir=config_dir)
    pty_manager = PtyManager()
    daemon = AutoSyncDaemon(
        config_dir=config_dir,
        event_bus=bus,
        overleaf_client_factory=lambda: OverleafClient(),
    )
    resolved_token = auth_token if auth_token is not None else os.environ.get("LEAFGIT_AUTH_TOKEN")
    for name in ("uvicorn.access", "uvicorn.error"):  # HTTP and WebSocket lines
        logging.getLogger(name).addFilter(_HIDE_TOKEN)

    def _cookie_valid(connection: HTTPConnection) -> bool:
        cookie = connection.cookies.get(_cookie_name(connection))
        return bool(resolved_token) and _token_matches(cookie, str(resolved_token))

    def _websocket_allowed(websocket: WebSocket, token: str | None) -> bool:
        if not _same_origin(websocket.headers):
            return False
        if not resolved_token:
            return _trusted_host(websocket.headers)
        return _token_matches(token, resolved_token) or _cookie_valid(websocket)

    def _main_snapshot(repo: Path) -> dict[str, bytes | str] | None:
        from leafgit import chat_changes

        try:
            return chat_changes.snapshot(repo)
        except (ValueError, OSError):
            return None

    @fastapi_app.middleware("http")  # added first, so it runs inside the auth checks below
    async def author_changes_middleware(request: Request, call_next: Any) -> Any:
        """Keep what the author changes in a protected main while an agent turn runs there.

        The protect-main guard puts back what changed in the main folder during a turn; the
        author's own saves, merges, syncs and ticket edits made meanwhile through the Web IDE
        are taken into the turn's starting point instead (`agent_context.author_changed`).
        Requests that run agents (`/api/agent/`) or MCP tools are not the author's.
        """
        from leafgit import agent_context

        path = request.url.path
        # A turn's own workspace too, but only around a quick write: the agent works there.
        quick = path.startswith("/api/files") or path == "/api/search/replace"
        mains = agent_context.watched_mains(turns=quick)
        if (
            not mains
            or request.method in _SAFE_METHODS
            or not path.startswith("/api/")
            or path.startswith(("/api/agent/", "/api/mcp/"))
        ):
            return await call_next(request)
        befores = [(repo, await asyncio.to_thread(_main_snapshot, repo)) for repo in mains]
        response = await call_next(request)
        for repo, before in befores:
            after = await asyncio.to_thread(_main_snapshot, repo)
            if before is not None and after is not None:
                agent_context.author_changed(repo, before, after)
        return response

    @fastapi_app.middleware("http")
    async def auth_middleware(request: Request, call_next: Any) -> Any:
        # With a token set, a rebinding page cannot authenticate, so any host name is fine.
        if not resolved_token and not _trusted_host(request.headers):
            detail = "Unknown host name. Add it to LEAFGIT_ALLOWED_HOSTS."
            return JSONResponse(status_code=403, content={"detail": detail})
        if request.method not in _SAFE_METHODS and not _same_origin(request.headers):
            return JSONResponse(status_code=403, content={"detail": "Cross-origin request."})
        path = request.url.path
        protected = path in ("/mcp", "/vscode") or path.startswith(("/api/", "/mcp/", "/vscode/"))
        if resolved_token and protected:
            bearer = request.headers.get("authorization", "")
            header_tok = request.headers.get("x-leafgit-token", "")
            query_tok = request.query_params.get("token", "")
            # The browser adds the cookie by itself, so only this page may use it: another
            # port of 127.0.0.1 counts as the same site for SameSite.
            own_page = _same_origin(request.headers) and request.headers.get("sec-fetch-site") in (
                None,
                "same-origin",
                "none",
            )
            valid = (
                _token_matches(bearer, f"Bearer {resolved_token}")
                or _token_matches(header_tok, resolved_token)
                or _token_matches(query_tok, resolved_token)
                or (own_page and _cookie_valid(request))
            )
            if not valid:
                return JSONResponse(status_code=401, content={"detail": "Unauthorized"})
        # An image, a frame or a download cannot send a header; its address says it.
        paper = unquote(request.headers.get("x-leafgit-paper", ""))
        _page_paper.set(paper or request.query_params.get("paper", ""))
        return await call_next(request)

    from leafgit.mesh_share import Gate

    fastapi_app.add_middleware(  # added last, so it is the first to see a request
        Gate, config_dir=config_dir, server_token=resolved_token or "", cookie_name=_cookie_name
    )

    @fastapi_app.exception_handler(GitError)
    async def _git_error(_request: Request, exc: GitError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @fastapi_app.exception_handler(RegistryError)
    async def _registry_error(_request: Request, exc: RegistryError) -> JSONResponse:
        # A broken projects.yaml is the author's to fix: say so, never a 500 (MN05).
        status = 404 if isinstance(exc, ProjectNotFoundError) else 409
        return JSONResponse(status_code=status, content={"detail": str(exc)})

    @fastapi_app.exception_handler(WorktreeRegistryError)
    async def _worktree_list_error(_request: Request, exc: WorktreeRegistryError) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @fastapi_app.exception_handler(OverleafError)
    async def _overleaf_error(_request: Request, exc: OverleafError) -> JSONResponse:
        status = 401 if isinstance(exc, OverleafAuthError) else 502
        return JSONResponse(status_code=status, content={"detail": str(exc)})

    # MCP over SSE at /mcp/sse and Streamable HTTP at /mcp and /mcp/http
    mcp_app = create_mcp_sse_app(mcp_http)
    # A mount does not match its bare prefix
    fastapi_app.router.routes.append(Route("/mcp", mcp_app))
    fastapi_app.mount("/mcp", mcp_app)

    def _registry() -> ProjectRegistry:
        return ProjectRegistry(config_dir=config_dir)

    def _active_project() -> Any:
        """The paper of the page that asks; for everyone else the active one."""
        try:
            return _registry().get_project(_page_paper.get() or None)
        except ProjectNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    def _project_of(repo: str) -> Any:
        """The paper whose script calls (it need not be the active one)."""
        if repo:
            folder = Path(repo).resolve()
            for proj in _registry().list_projects():
                if Path(proj.path).resolve() in (folder, *folder.parents):  # also from a worktree
                    return proj
        return _active_project()

    def _shown_project() -> Any:
        """Like `_active_project`, or None without any paper."""
        return _active_project() if _page_paper.get() else _registry().get_active()

    def _change_roots(proj: Any) -> list[Path]:
        """The folders that may hold a change of a chat turn."""
        from leafgit.worktree_registry import WorktreeRegistry

        records = WorktreeRegistry(proj.path).list_records()
        return [proj.path, *(proj.path / rec.rel_path for rec in records)]

    def _tell_undone(proj: Any, messages: list[dict[str, Any]]) -> None:
        """A message keeps its change as the turn left it: say what was undone since, and offer
        no Undo for a change that went with its worktree."""
        from leafgit import chat_changes

        cards = [a for m in messages for a in m["attachments"] if a.get("change_id")]
        roots = _change_roots(proj) if cards else []
        for card in cards:
            undone = chat_changes.is_undone(roots, card["change_id"])
            card["undone"] = bool(undone)
            if undone is None:
                card["files"] = [{**f, "undoable": False} for f in card["files"]]

    def _locked_409(proj: Any, rel: str) -> None:
        """The author locked this file against AI agents: refuse (409) to change it."""
        try:
            file_locks.refuse_if_locked(_registry().get_project(proj.name), rel)
        except file_locks.FileLockError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    def _active_worktree(proj: Any) -> tuple[Path, bool, Any]:
        """(folder, is_main, worktree record) of the IDE workspace; main if the worktree is gone."""
        root = Path(proj.path)
        if not (root / ".leafgit" / "registry" / "worktrees.json").exists():
            return root, True, None
        from leafgit.worktree_manager import WorktreeError, resolve_workspace_path

        try:
            return resolve_workspace_path(root)
        except WorktreeError:
            return root, True, None

    def _workspace_root(proj: Any) -> Path:
        """Return the active worktree directory (or primary repo root when on main)."""
        return _active_worktree(proj)[0]

    def _workspace_info(proj: Any) -> tuple[Path, str, str, bool]:
        """(workspace_path, worktree_id, branch, is_main); branch is "" outside a Git repo."""
        wt_path, is_main, rec = _active_worktree(proj)
        if rec is not None:
            return wt_path, rec.worktree_id, rec.branch, is_main
        try:
            branch = GitManager(wt_path).current_branch()
        except GitError:
            branch = ""
        return wt_path, "main", branch, is_main

    @fastapi_app.get("/", response_class=HTMLResponse)
    def index(request: Request, token: str | None = Query(None)) -> Response:
        if resolved_token and token is not None:  # `lgit serve open`: token in, cookie out
            if not _token_matches(token, resolved_token):
                return JSONResponse(status_code=401, content={"detail": "Unauthorized"})
            response = RedirectResponse("/", status_code=303)
            response.set_cookie(
                _cookie_name(request), resolved_token, httponly=True, samesite="strict"
            )
            response.headers["cache-control"] = "no-store"
            return response
        html_path = STATIC_DIR / "index.html"
        return HTMLResponse(content=html_path.read_text(encoding="utf-8"))

    @fastapi_app.get("/vendor/{asset_path:path}")
    def serve_vendor_asset(asset_path: str) -> Response:
        """Serve bundled offline-first JS/CSS assets from leafgit/web/static/vendor/."""
        vendor_root = (STATIC_DIR / "vendor").resolve()
        target = (vendor_root / asset_path).resolve()
        if not target.is_relative_to(vendor_root) or not target.is_file():
            raise HTTPException(status_code=404, detail="Vendor asset not found.")
        ext = target.suffix.lower()
        media = (
            "application/javascript"
            if ext in {".js", ".mjs"}
            else ("text/css" if ext == ".css" else "application/octet-stream")
        )
        return Response(
            content=target.read_bytes(),
            media_type=media,
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @fastapi_app.exception_handler(FileNotFoundError)
    def missing_file(_request: Request, exc: FileNotFoundError) -> JSONResponse:
        return JSONResponse({"detail": os_error_text(exc)}, status_code=404)

    @fastapi_app.exception_handler(OSError)
    def disk_error(_request: Request, exc: OSError) -> JSONResponse:
        # A full disk or a folder without write permission is the author's to know of.
        logger.warning("The request failed on the disk", exc_info=exc)
        return JSONResponse({"detail": os_error_text(exc)}, status_code=400)

    @fastapi_app.exception_handler(OverflowError)  # a number that SQLite cannot hold
    @fastapi_app.exception_handler(ValueError)
    def bad_value(_request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=400)

    fastapi_app.include_router(account_router(config_dir))
    fastapi_app.include_router(hosts_router(config_dir))
    fastapi_app.include_router(new_router(config_dir))
    fastapi_app.include_router(issues_router(_active_project))
    fastapi_app.include_router(refs_router(_active_project, _workspace_root, bus))
    fastapi_app.include_router(submission_router(_active_project, bus, _workspace_root))
    fastapi_app.include_router(presentation_router(_active_project, bus))
    fastapi_app.include_router(version_router(_active_project, bus))
    fastapi_app.include_router(scm_router(_active_project))
    fastapi_app.include_router(
        skills_router(
            _active_project, bus, lambda: load_ai_settings(effective_cfg_dir)["skill_auto"]
        )
    )
    # VS Code (code-server) under /vscode/: a full shell, so the same checks as /ws.
    vscode_proxy, stop_vscode = vscode_router(_active_project, _websocket_allowed)
    fastapi_app.include_router(vscode_proxy)

    def _chat_busy(session_uid: str) -> bool:
        lock = agent_locks.get(session_uid)
        return lock is not None and lock.locked()

    fastapi_app.include_router(
        chat_terminal_router(_active_project, pty_manager, session_store, _chat_busy, config_dir)
    )
    workspace_pins = WorkspacePinRegistry()
    fastapi_app.include_router(worktree_router(_active_project, bus, workspace_pins))
    fastapi_app.include_router(conflicts_router(_active_project, bus, lambda: OverleafClient()))
    fastapi_app.include_router(
        project_router(config_dir, bus, pty_manager, agent_locks, session_store, stop_vscode)
    )

    @fastapi_app.get("/api/projects")
    def list_projects() -> dict[str, Any]:
        reg = _registry()
        active = reg.get_active()
        return {
            "active_project": active.name if active else None,
            "projects": [p.model_dump() for p in reg.list_projects()],
        }

    @fastapi_app.post("/api/projects", status_code=201)
    def add_project(req: AddProjectRequest) -> dict[str, Any]:
        reg = _registry()
        if not Path(req.local_path).expanduser().is_dir():
            raise HTTPException(status_code=400, detail=f"No such folder: {req.local_path}")
        try:
            proj = reg.add_project(
                name=req.name,
                local_path=req.local_path,
                overleaf_id=req.overleaf_id,
                main_tex=req.main_tex,
                engine=req.engine,
            )
        except ProjectAlreadyExistsError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return proj.model_dump()

    @fastapi_app.post("/api/projects/{name}/activate")
    def activate_project(name: str) -> dict[str, Any]:
        reg = _registry()
        try:
            proj = reg.set_active(name)
        except ProjectNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        bus.publish_sync(
            SyncEvent(
                event_type="project_switched", project=proj.name, message=f"Switched to {name}"
            )
        )
        return proj.model_dump()

    @fastapi_app.get("/api/files")
    def list_files() -> dict[str, Any]:
        proj = _active_project()
        root = _workspace_root(proj)
        items: list[dict[str, Any]] = []
        folders: list[str] = []
        for path in sorted(root.rglob("*")):
            rel = path.relative_to(root)
            if any(part in IGNORED_DIRS for part in rel.parts):
                continue
            if path.is_dir():
                folders.append(rel.as_posix())
            elif path.is_file():
                items.append({"path": rel.as_posix(), "size": path.stat().st_size})
        return {
            "project": proj.name,
            "main_tex": proj.main_tex,
            "files": items,
            "folders": folders,
            "locked_files": sorted(proj.locked_files),
        }

    @fastapi_app.post("/api/files", status_code=201)
    def create_entry(req: CreateEntryRequest) -> dict[str, str]:
        proj = _active_project()
        root = _workspace_root(proj)
        target = _tree_path(root, req.path)
        rel = target.relative_to(root.resolve())
        if target.exists():
            raise HTTPException(status_code=409, detail=f"Already exists: {rel.as_posix()}")
        try:
            if req.kind == "folder":
                target.mkdir(parents=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("x", encoding="utf-8") as fp:
                    fp.write("% New LaTeX file\n" if target.suffix == ".tex" else "")
        except OSError as exc:
            raise HTTPException(status_code=400, detail=f"Cannot create: {exc.strerror}") from exc
        bus.publish_sync(
            SyncEvent(
                event_type="file_saved",
                project=proj.name,
                message=f"Created {req.kind} {rel.as_posix()}",
                payload={"path": rel.as_posix()},
            )
        )
        return {"created": rel.as_posix(), "kind": req.kind}

    def _tree_changed(project: str, message: str, path: str) -> None:
        bus.publish_sync(
            SyncEvent(
                event_type="file_saved",
                project=project,
                message=message,
                payload={"path": path},
            )
        )

    @fastapi_app.patch("/api/files")
    def move_entry(req: MoveEntryRequest) -> dict[str, str]:
        proj = _active_project()
        root = _workspace_root(proj).resolve()
        source = _existing_entry(root, req.path, proj.main_tex)
        target = _tree_path(root, req.new_path)
        if target.exists():
            raise HTTPException(status_code=409, detail=f"Already exists: {req.new_path}")
        if target.is_relative_to(source):
            raise HTTPException(status_code=400, detail="Cannot move a folder into itself.")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            source.rename(target)
        except OSError as exc:
            raise HTTPException(status_code=400, detail=f"Cannot move: {exc.strerror}") from exc
        old, new = source.relative_to(root).as_posix(), target.relative_to(root).as_posix()
        _tree_changed(proj.name, f"Moved {old} -> {new}", new)
        return {"path": old, "new_path": new}

    @fastapi_app.delete("/api/files")
    def delete_entry(path: str = Query(...)) -> dict[str, str]:
        proj = _active_project()
        root = _workspace_root(proj)
        target = _existing_entry(root, path, proj.main_tex)
        rel = target.relative_to(root.resolve()).as_posix()
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()
        _tree_changed(proj.name, f"Deleted {rel}", rel)
        return {"deleted": rel}

    @fastapi_app.post("/api/files/upload", status_code=201)
    def upload_entry(
        folder: str = Query(""),
        overwrite: bool = Query(False),
        file: UploadFile = File(...),
    ) -> dict[str, str]:
        proj = _active_project()
        root = _workspace_root(proj)
        name = Path(file.filename or "").name
        target = _tree_path(root, f"{folder}/{name}" if folder else name)
        rel = target.relative_to(root.resolve()).as_posix()
        data = file.file.read()
        try:
            with writing(root):
                if target.exists() and not (overwrite and target.is_file()):
                    raise HTTPException(status_code=409, detail=f"Already exists: {rel}")
                atomic_write_bytes(target, data)
        except OSError as exc:
            raise HTTPException(status_code=400, detail=f"Cannot upload: {exc.strerror}") from exc
        _tree_changed(proj.name, f"Uploaded {rel}", rel)
        return {"uploaded": rel}

    @fastapi_app.get("/api/files/download")
    def download_entry(path: str = Query(...)) -> FileResponse:
        proj = _active_project()
        target = _safe_path(_workspace_root(proj), path)
        if not target.is_file():
            raise HTTPException(status_code=404, detail=f"File not found: {path}")
        return FileResponse(path=target, filename=target.name)

    @fastapi_app.get("/api/files/raw")
    def raw_entry(path: str = Query(...)) -> FileResponse:
        proj = _active_project()
        target = _safe_path(_workspace_root(proj), path)
        if not target.is_file():
            raise HTTPException(status_code=404, detail=f"File not found: {path}")
        inline_mimes = {
            ".svg": "image/svg+xml",
            ".webp": "image/webp",
            ".avif": "image/avif",
            ".pdf": "application/pdf",
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".gif": "image/gif",
            ".bmp": "image/bmp",
            ".ico": "image/x-icon",
        }
        mime = (
            inline_mimes.get(target.suffix.lower())
            or mimetypes.guess_type(target.name)[0]
            or "application/octet-stream"
        )
        headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
        if mime != "application/pdf":  # (its viewer does not open in a sandbox)
            # An HTML or SVG file of the paper must not run scripts as this page.
            headers["Content-Security-Policy"] = "sandbox"
        return FileResponse(
            path=target,
            filename=target.name,
            media_type=mime,
            content_disposition_type="inline",
            headers=headers,
        )

    @fastapi_app.get("/api/files/content")
    def read_file(path: str = Query(...)) -> dict[str, str]:
        proj = _active_project()
        target = _safe_path(_workspace_root(proj), path)
        if not target.is_file():
            raise HTTPException(status_code=404, detail=f"File not found: {path}")
        return {"path": path, "content": target.read_text(encoding="utf-8", errors="replace")}

    @fastapi_app.put("/api/files/content")
    @one_writer(lambda req: _active_project().path)
    def save_file(req: SaveFileRequest) -> dict[str, Any]:
        proj = _active_project()
        target = _writable_path(_workspace_root(proj), req.path)
        if target.is_dir():
            raise HTTPException(status_code=400, detail=f"{req.path or 'This'} is a folder.")
        if req.base is not None and target.is_file():
            now = target.read_text(encoding="utf-8", errors="replace")
            if now not in (req.base.replace("\r\n", "\n"), req.content.replace("\r\n", "\n")):
                raise HTTPException(
                    status_code=409, detail=f"{req.path} changed on disk since you opened it."
                )
        save_source(target, req.content)
        bus.publish_sync(
            SyncEvent(
                event_type="file_saved",
                project=proj.name,
                message=f"Saved {req.path}",
                payload={"path": req.path},
            )
        )
        return {"saved": req.path, "bytes": len(req.content.encode("utf-8"))}

    @fastapi_app.post("/api/search/grep")
    def search_grep(req: GrepRequest) -> dict[str, Any]:
        proj = _active_project()
        root = _workspace_root(proj)
        pattern = _compile_search_pattern(req.query, req.regex, req.case_sensitive)
        matches: list[dict[str, Any]] = []
        for path in _iter_text_files(root, req.file_path):
            rel = path.relative_to(root).as_posix()
            for lineno, line in enumerate(
                lines_of(path.read_text(encoding="utf-8", errors="replace")), start=1
            ):
                m = pattern.search(line)
                if m:
                    matches.append(
                        {
                            "path": rel,
                            "line": lineno,
                            "column": m.start() + 1,
                            "text": line.strip(),
                        }
                    )
        return {"query": req.query, "total_matches": len(matches), "matches": matches}

    @fastapi_app.post("/api/search/replace")
    @one_writer(lambda req: _active_project().path)
    def search_replace(req: ReplaceRequest) -> dict[str, Any]:
        proj = _active_project()
        root = _workspace_root(proj)
        pattern = _compile_search_pattern(req.query, req.regex, req.case_sensitive)
        if pattern.search("") is not None:
            raise HTTPException(
                status_code=400, detail="The search must not match an empty string."
            )
        files_modified: list[str] = []
        total_replacements = 0
        if req.file_path is not None:
            _writable_path(root, req.file_path)
        # Outside regex mode the replacement is literal: "\textbf" must not become TAB + "extbf".
        replacement: Any = req.replacement if req.regex else lambda _match: req.replacement
        # Compute every file first so a bad group reference cannot leave a half-done replace.
        pending: list[tuple[Path, str, int]] = []
        for path in _iter_text_files(root, req.file_path):
            try:
                original = path.read_bytes().decode("utf-8")
            except UnicodeDecodeError:
                continue  # rewriting a non-UTF-8 file would destroy its characters
            try:
                updated, count = _replace_in_lines(pattern, replacement, original)
            except (re.error, IndexError) as exc:
                raise HTTPException(status_code=400, detail=f"Invalid replacement: {exc}") from exc
            if count > 0:
                pending.append((path, updated, count))
        for path, updated, count in pending:
            atomic_write_text(path.resolve(), updated)  # a link stays a link
            files_modified.append(path.relative_to(root).as_posix())
            total_replacements += count
        if files_modified:
            bus.publish_sync(
                SyncEvent(
                    event_type="file_saved",
                    project=proj.name,
                    message=(
                        f"Replaced {total_replacements} occurrence(s) "
                        f"in {len(files_modified)} file(s)"
                    ),
                    payload={"files": files_modified, "count": total_replacements},
                )
            )
        return {
            "files_modified": files_modified,
            "total_replacements": total_replacements,
        }

    @fastapi_app.get("/api/compile/options")
    def compile_options() -> dict[str, Any]:
        return {"highlight": _active_project().highlight_links}

    @fastapi_app.post("/api/compile/options")
    def set_compile_options(req: CompileOptions) -> dict[str, Any]:
        _registry().update_project(_active_project().name, highlight_links=req.highlight)
        return {"highlight": req.highlight}

    @fastapi_app.post("/api/compile")
    def compile_project(req: CompileRequest) -> dict[str, Any]:
        proj = _active_project()
        from leafgit import submissions

        revise_diff = None
        if req.mode != "clean":
            try:
                revise_diff = submissions.revise_diff_options(
                    proj.path, force=(req.mode == "revise")
                )
            except submissions.SubmissionError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        res = LatexCompiler().compile(
            project_dir=_workspace_root(proj),
            main_tex=proj.main_tex,
            engine=req.engine or proj.engine,
            clean=req.clean,
            highlight=proj.highlight_links,
            revise_diff=revise_diff,
        )
        bus.publish_sync(
            SyncEvent(
                event_type="compile_finished",
                project=proj.name,
                message="Compiled successfully" if res.success else "Compilation failed",
                payload={
                    "success": res.success,
                    "duration_ms": res.duration_ms,
                    "mode": res.mode,
                },
            )
        )
        return res.model_dump()

    @fastapi_app.post("/api/clean")
    def clean_build() -> dict[str, Any]:
        from leafgit.compiler import clean_build_files

        proj = _active_project()
        done = clean_build_files(_workspace_root(proj))
        bus.publish_sync(
            SyncEvent(
                event_type="build_cleaned",
                project=proj.name,
                message=f"Deleted {done['count']} build files",
                payload={"count": done["count"]},
            )
        )
        return {"project": proj.name, **done}

    @fastapi_app.post("/api/tikz/blocks")
    def tikz_blocks(req: TikzBlocksRequest) -> dict[str, Any]:
        from leafgit import tikz

        return {"blocks": tikz.find_blocks(req.text)}

    @fastapi_app.post("/api/tikz/render")
    def tikz_render(req: TikzRenderRequest) -> dict[str, Any]:
        from leafgit import tikz

        return tikz.render(req.code, tikz.preamble_lines(req.text), req.dpi)

    @fastapi_app.get("/api/latex/outline")
    def latex_outline() -> dict[str, Any]:
        from leafgit import latex_tools

        proj = _active_project()
        return {"outline": latex_tools.outline(_workspace_root(proj), proj.main_tex)}

    @fastapi_app.get("/api/latex/problems")
    def latex_problems() -> dict[str, Any]:
        from leafgit import latex_tools

        proj = _active_project()
        return latex_tools.problems(_workspace_root(proj), proj.main_tex)

    @fastapi_app.post("/api/latex/lint")
    def latex_lint_api(req: LatexLintRequest) -> dict[str, Any]:
        from leafgit.latex_lint import lint

        proj = _active_project()
        return {"problems": lint(_workspace_root(proj), proj.main_tex, req.file, req.text)}

    @fastapi_app.post("/api/spelling")
    def spelling_check(req: LatexLintRequest) -> dict[str, Any]:
        from leafgit import spelling

        proj = _active_project()
        try:
            found = spelling.check(proj.path, req.text, proj.language)
        except spelling.SpellingError as exc:
            return {"problems": [], "error": str(exc)}
        return {"problems": found, "error": ""}

    @fastapi_app.post("/api/spelling/words")
    def spelling_add(req: SpellingWordRequest) -> dict[str, Any]:
        from leafgit import spelling

        try:
            spelling.add_word(_active_project().path, req.word)
        except spelling.SpellingError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"added": req.word}

    # ---- Ghost-text suggestions while typing (off until the viewer turns it on) ----
    from leafgit.ai_suggest import Suggester

    suggester = Suggester()

    @fastapi_app.post("/api/ai/suggest")
    def ai_suggest(req: AiSuggestRequest) -> dict[str, str]:
        try:
            language = _registry().get_project(_page_paper.get() or None).language
        except RegistryError:
            language = "en"
        return suggester.suggest(req.provider, req.model, req.before, req.after, language)

    @fastapi_app.post("/api/ai/suggest/cancel")
    def ai_suggest_cancel() -> dict[str, bool]:
        suggester.cancel()
        return {"cancelled": True}

    @fastapi_app.get("/api/latex/wordcount")
    def latex_wordcount() -> dict[str, Any]:
        from leafgit import latex_tools

        proj = _active_project()
        return latex_tools.word_count(_workspace_root(proj), proj.main_tex)

    @fastapi_app.get("/api/latex/completions")
    def latex_completions() -> dict[str, Any]:
        from leafgit import latex_tools

        proj = _active_project()
        return latex_tools.completions(_workspace_root(proj), proj.main_tex)

    @fastapi_app.post("/api/latex/synctex-forward")
    def latex_synctex_forward(req: SynctexForwardRequest) -> dict[str, Any]:
        from leafgit import latex_tools

        proj = _active_project()
        return latex_tools.synctex_forward(
            _workspace_root(proj), proj.main_tex, req.file, req.line, req.column
        )

    @fastapi_app.post("/api/latex/synctex-inverse")
    def latex_synctex_inverse(req: SynctexInverseRequest) -> dict[str, Any]:
        from leafgit.synctex_mapper import synctex_inverse

        proj = _active_project()
        ws = _workspace_root(proj)
        return synctex_inverse(
            ws,
            proj.main_tex,
            req.page,
            req.x_pt,
            req.y_pt,
            mode=req.mode,
            selected_text=req.selected_text,
            word=req.word,
        )

    @fastapi_app.post("/api/latex/ocr")
    async def latex_ocr_api(
        file: UploadFile = File(...),  # noqa: B008
        kind: Literal["auto", "equation", "table"] = Form("auto"),  # noqa: B008
        provider: str = Form("claude"),  # noqa: B008
    ) -> dict[str, Any]:
        from leafgit.latex_ocr import ocr_image_to_latex

        proj = _active_project()
        data = await file.read()
        try:
            return ocr_image_to_latex(
                _workspace_root(proj),
                data,
                file.filename or "snippet.png",
                kind=kind,
                provider=provider,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @fastapi_app.get("/api/export-zip")
    def export_zip_api() -> FileResponse:
        from leafgit.export import export_zip

        proj = _active_project()
        folder = Path(tempfile.mkdtemp(prefix="leafgit-export-"))
        target = folder / f"{proj.name}.zip"
        try:
            export_zip(proj.path, target)
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        return FileResponse(
            target,
            media_type="application/zip",
            filename=target.name,
            background=BackgroundTask(shutil.rmtree, folder, ignore_errors=True),
        )

    @fastapi_app.get("/api/pdf")
    def get_pdf(
        mode: Literal["auto", "revise", "clean"] = Query("auto"),
        missing_ok: bool = Query(False),
    ) -> Response:
        proj = _active_project()
        from leafgit import submissions
        from leafgit.compiler import pdf_path_for, revise_pdf_path_for

        ws = _workspace_root(proj)
        clean_pdf = pdf_path_for(ws, proj.main_tex)
        revise_pdf = revise_pdf_path_for(ws, proj.main_tex)
        state = submissions.load_state(proj.path)
        active = next(
            (
                r
                for r in state.history
                if r.id == (state.revise.baseline_id or state.active_submission_id)
            ),
            None,
        )
        round_suffix = f"_r{active.round}" if active else ""
        if mode == "revise":
            pdf_path = revise_pdf
            download_name = f"{proj.name}_revised{round_suffix}.pdf"
        elif mode == "clean":
            pdf_path = clean_pdf
            download_name = f"{proj.name}_clean{round_suffix}.pdf" if active else clean_pdf.name
        else:
            use_revise = state.revise.enabled and revise_pdf.exists()
            pdf_path = revise_pdf if use_revise else clean_pdf
            download_name = (
                f"{proj.name}_revised{round_suffix}.pdf" if use_revise else clean_pdf.name
            )
        if not pdf_path.exists():
            if missing_ok:  # the preview asking whether there is one yet: not an error
                return Response(status_code=204, headers={"Cache-Control": "no-store"})
            detail = (
                "Compiled Revise PDF not found. Compile in Revise Mode first."
                if mode == "revise"
                else "Compiled PDF not found. Compile first."
            )
            raise HTTPException(status_code=404, detail=detail)
        # Read in one go: a compile may be rewriting the file, and a length announced before
        # reading would no longer fit what is sent.
        disposition = f"attachment; filename*=utf-8''{quote(download_name)}"
        return Response(
            pdf_path.read_bytes(),
            media_type="application/pdf",
            headers={"Content-Disposition": disposition},
        )

    @fastapi_app.get("/api/git/status")
    def git_status() -> dict[str, Any]:
        from leafgit.worktree_manager import WorktreeError
        from leafgit.worktree_merge import pending_merge

        proj = _active_project()
        ws, wid, _branch, is_main = _workspace_info(proj)
        gm = GitManager(ws)
        data = {
            "project": proj.name,
            "worktree_id": wid,
            "is_main": is_main,
            "status": gm.status().model_dump(),
            "remote": gm.remote_state(),
            "diff": gm.diff(),
            "log": gm.log(limit=15),
            # merged files nobody has committed yet: the commit box ticks them
            "pending_merge": None,
        }
        # A worktree deleted while the page polls it: the status still answers (NC05).
        with contextlib.suppress(WorktreeError):
            data["pending_merge"] = pending_merge(ws)
        return data

    @fastapi_app.get("/api/git/tree")
    def git_tree(limit: int = Query(150, ge=1, le=2000)) -> dict[str, Any]:
        proj = _active_project()
        ws = _workspace_root(proj)
        gm = GitManager(ws)
        bt = gm.branches_and_tags()
        return {
            "project": proj.name,
            **bt,
            "graph": gm.graph(limit=limit),
            "worktree_tree": gm.worktree_tree(),
        }

    @fastapi_app.post("/api/git/commit")
    def git_commit(req: GitCommitRequest) -> dict[str, Any]:
        proj = _active_project()
        ws, wid, _branch, is_main = _workspace_info(proj)
        gm = GitManager(ws)
        if not req.message.strip():
            raise HTTPException(status_code=400, detail="Write a commit message.")
        if req.paths is not None and not req.paths:
            raise HTTPException(status_code=400, detail="Choose at least one file.")
        sha = gm.commit(req.message, add_all=True, paths=req.paths)
        pushed, push_error = False, ""
        if req.push:
            if not is_main:
                push_error = "Worktree branches stay local; merge into main before pushing."
            else:
                try:
                    gm.publish()
                    pushed = True
                except GitError as exc:  # the commit stands; say why it stayed here
                    push_error = str(exc)
        bus.publish_sync(
            SyncEvent(
                event_type="git_commit",
                project=proj.name,
                message=f"Committed {sha or 'clean'}",
                payload={"commit": sha, "pushed": pushed, "worktree_id": wid},
            )
        )
        return {"commit": sha, "pushed": pushed, "push_error": push_error, "worktree_id": wid}

    @fastapi_app.post("/api/git/push")
    def git_push() -> dict[str, Any]:
        proj = _active_project()
        result = GitManager(proj.path).publish()
        bus.publish_sync(
            SyncEvent(
                event_type="git_push",
                project=proj.name,
                message=f"Pushed {result['branch']} to origin",
                payload=result,
            )
        )
        return result

    @fastapi_app.get("/api/project/config")
    def project_config_diff() -> dict[str, Any]:
        """Where `.config/leafgit.yaml`, as pulled from GitHub, differs from this computer."""
        from leafgit import manifest

        try:
            return {"differences": manifest.differences(_active_project()), "error": ""}
        except manifest.ManifestError as exc:
            return {"differences": [], "error": str(exc)}

    @fastapi_app.post("/api/project/config")
    def project_config_choose(req: ProjectConfigRequest) -> dict[str, Any]:
        """The author's choice; there is no MCP tool for it."""
        from leafgit import manifest

        proj = _active_project()
        try:
            if req.action == "apply":
                manifest.apply(_registry(), proj.name, OverleafClient())
            else:
                manifest.keep_mine(_registry(), proj.name)
        except (manifest.ManifestError, RegistryError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"differences": manifest.differences(_active_project())}

    @fastapi_app.post("/api/git/fetch")
    def git_fetch() -> dict[str, Any]:
        """Ask GitHub what is new, without merging anything."""
        gm = GitManager(_active_project().path)
        reached = gm.run_raw(["fetch", "origin"]).returncode == 0
        return {"reached": reached, "behind": gm.remote_state()["behind"]}

    @fastapi_app.post("/api/git/pull")
    def git_pull() -> dict[str, Any]:
        proj = _active_project()
        engine = SyncEngine(proj.path, proj.overleaf_id, proj.name, OverleafClient(), bus)
        return engine.pull_github().model_dump()

    @fastapi_app.post("/api/overleaf/pull")
    def overleaf_pull(req: OverleafPullRequest) -> dict[str, Any]:
        proj = _active_project()
        engine = SyncEngine(proj.path, proj.overleaf_id, proj.name, OverleafClient(), bus)
        try:
            backup_sha, files = engine.mirror_pull(backup=req.auto_backup)
        except OverleafAuthError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        bus.publish_sync(
            SyncEvent(
                event_type="overleaf_pull",
                project=proj.name,
                message=f"Pulled {len(files)} file(s) from Overleaf",
                payload={"files": files, "backup_commit": backup_sha},
            )
        )
        return {"backup_commit": backup_sha, "files": files}

    @fastapi_app.post("/api/overleaf/push")
    def overleaf_push(force: bool = False) -> dict[str, Any]:
        proj = _active_project()
        engine = SyncEngine(proj.path, proj.overleaf_id, proj.name, OverleafClient(), bus)
        files = engine.mirror_push(force=force)
        bus.publish_sync(
            SyncEvent(
                event_type="overleaf_push",
                project=proj.name,
                message=f"Pushed {len(files)} file(s) to Overleaf",
                payload={"files": files},
            )
        )
        return {"files": files, **engine.push_report()}

    @fastapi_app.post("/api/overleaf/login")
    def overleaf_login(req: OverleafLoginRequest) -> dict[str, Any]:
        return OverleafClient().login_cookie(req.cookie)

    @fastapi_app.get("/api/overleaf/parity")
    def overleaf_parity() -> dict[str, Any]:
        proj = _active_project()
        try:
            parity = OverleafClient().check_parity(proj.overleaf_id, proj.path)
        except OverleafAuthError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        return {"project": proj.name, **parity.model_dump()}

    @fastapi_app.post("/api/sync/3way")
    def sync_3way_api(req: Sync3WayRequest) -> dict[str, Any]:
        proj = _active_project()
        engine = SyncEngine(
            repo_path=proj.path,
            overleaf_id=proj.overleaf_id,
            project_name=proj.name,
            overleaf_client=OverleafClient(),
            event_bus=bus,
        )
        try:
            if req.dry_run:
                return {"project": proj.name, "dry_run": True, **engine.dry_run_plan().model_dump()}
            return engine.sync_bidirectional(push_github=req.push_github).model_dump()
        except OverleafAuthError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        except GitError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @fastapi_app.get("/api/daemon/status")
    def daemon_status() -> dict[str, Any]:
        return daemon.status()

    @fastapi_app.post("/api/daemon/start")
    async def daemon_start(req: DaemonStartRequest) -> dict[str, Any]:
        daemon.start(interval_seconds=req.interval_seconds, push_github=req.push_github)
        return daemon.status()

    @fastapi_app.post("/api/daemon/stop")
    async def daemon_stop() -> dict[str, Any]:
        await daemon.stop()
        return daemon.status()

    @fastapi_app.get("/api/bib")
    def bib_list_api(bib_file: str = Query("refs.bib")) -> dict[str, Any]:
        from leafgit.bib_manager import BibManager, PaperReader

        proj = _active_project()
        ws, wid, branch, _is_main = _workspace_info(proj)
        bib_files = [
            p.relative_to(ws).as_posix()
            for p in sorted(ws.rglob("*.bib"))
            if not any(part in IGNORED_DIRS for part in p.relative_to(ws).parts)
        ]
        target = _safe_path(ws, bib_file)
        entries = BibManager().list_entries(target)
        knowledge = PaperReader(ws).load_knowledge()
        enriched_entries = []
        for e in entries:
            d = e.model_dump()
            meta = knowledge.get(e.cite_key, {})
            d["verified"] = e.cite_key in knowledge
            d["citation_count"] = meta.get("citation_count", 0)
            d["tldr"] = meta.get("tldr", "")
            d["abstract"] = meta.get("abstract", "")
            enriched_entries.append(d)
        return {
            "project": proj.name,
            "worktree_id": wid,
            "branch": branch,
            "bib_file": bib_file,
            "bib_files": bib_files or [bib_file],
            "locked": file_locks.is_locked(proj, bib_file),
            "locked_files": file_locks.locked_paths(proj),
            "entries": enriched_entries,
        }

    @fastapi_app.get("/api/agent/refs")
    def agent_refs_api(
        kind: Literal["review", "ticket"], q: str = Query("", max_length=200)
    ) -> Any:
        """Review items (`?`) or tickets (`!`) of the active workspace, for the chat composer."""
        from leafgit.chat_refs import list_refs, unread_reviews

        proj = _active_project()
        ws, wid, branch, _is_main = _workspace_info(proj)
        return {
            "project": proj.name,
            "worktree_id": wid,
            "branch": branch,
            "kind": kind,
            "refs": list_refs(ws, kind, q, main=proj.path),
            "unread": unread_reviews(ws, proj.path) if kind == "review" else 0,
        }

    @fastapi_app.post("/api/bib/lock")
    def bib_lock_api(req: BibLockRequest) -> dict[str, Any]:
        """The author locks a .bib against AI agents, or unlocks it. A person only: no MCP tool."""
        proj = _active_project()
        ws = _workspace_root(proj)
        try:
            rel = _safe_path(ws, req.bib_file).relative_to(ws.resolve()).as_posix()
            if req.locked and not (ws / rel).is_file():
                raise HTTPException(status_code=404, detail=f"{rel} does not exist.")
            if req.locked:
                changed = file_locks.lock(_registry(), proj.name, rel)
            else:
                changed = file_locks.unlock(_registry(), proj.name, rel)
        except file_locks.FileLockError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        bus.publish_sync(
            SyncEvent(
                event_type="file_lock_changed",
                project=proj.name,
                message=f"{rel} {'locked' if req.locked else 'unlocked'} for AI agents",
                payload={"path": rel, "locked": req.locked},
            )
        )
        return {
            "project": proj.name,
            "bib_file": rel,
            "locked": req.locked,
            "locked_files": file_locks.locked_paths(changed),
        }

    @fastapi_app.post("/api/bib/enrich")
    def bib_enrich_api(
        bib_file: str = Query("refs.bib"), cite_key: str | None = Query(None)
    ) -> dict[str, Any]:
        from leafgit.bib_manager import PaperReader

        proj = _active_project()
        ws = _workspace_root(proj)
        target = _safe_path(ws, bib_file)
        return PaperReader(ws).enrich_bib(target, cite_key=cite_key)

    @fastapi_app.get("/api/bib/{cite_key:path}/read")  # keys such as DBLP:conf/nips/X
    def bib_read_paper_api(
        cite_key: str, bib_file: str = Query("refs.bib"), max_chars: int = Query(8000)
    ) -> dict[str, Any]:
        from leafgit.bib_manager import PaperReader

        proj = _active_project()
        ws = _workspace_root(proj)
        target = _safe_path(ws, bib_file)
        return PaperReader(ws).read_paper(cite_key, target, max_chars=max_chars)

    @fastapi_app.get("/api/bib/verify")
    def bib_verify_api(bib_file: str = Query("refs.bib")) -> dict[str, Any]:
        from leafgit.bib_manager import verify_citations

        proj = _active_project()
        ws = _workspace_root(proj)
        target = _safe_path(ws, bib_file)
        return verify_citations(ws, target)

    @fastapi_app.get("/api/materials")
    def list_materials_api(kind: str | None = Query(None)) -> dict[str, Any]:
        from leafgit.materials import MaterialsManager

        proj = _active_project()
        try:
            items = MaterialsManager(proj.path).list_materials(kind=kind)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"project": proj.name, "materials": [m.model_dump() for m in items]}

    @fastapi_app.get("/api/materials/content")
    def read_material_api(kind: str = Query(...), name: str = Query(...)) -> dict[str, Any]:
        from leafgit.materials import MaterialsManager

        proj = _active_project()
        try:
            shown = MaterialsManager(proj.path).for_editing(kind, name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"kind": kind, "name": name, **shown}

    @fastapi_app.post("/api/materials/text")
    def save_material_text_api(payload: dict[str, str]) -> dict[str, Any]:
        from leafgit.materials import MaterialsManager

        proj = _active_project()
        kind = payload.get("kind", "idea")
        name = payload.get("name", "01_idea_summary.md")
        materials = MaterialsManager(proj.path)
        try:
            if "base" in payload and materials.changed_since(kind, name, payload["base"]):
                raise HTTPException(status_code=409, detail=f"{kind}/{name} changed on disk.")
            item = materials.import_text(kind, name, payload.get("content", ""))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {**item.model_dump(), "hash": materials.for_editing(kind, name)["hash"]}

    @fastapi_app.post("/api/materials/upload")
    async def upload_material_api(
        kind: str = Query("experiment"),
        ask: bool = Query(False),
        file: UploadFile = File(...),
    ) -> dict[str, Any]:
        from leafgit.materials import MaterialsManager

        proj = _active_project()
        data = await file.read()
        filename = file.filename or "upload.txt"
        try:
            if ask and (old := MaterialsManager(proj.path).replaces(kind, filename, data)):
                raise HTTPException(status_code=409, detail=old)
            item = MaterialsManager(proj.path).import_bytes(kind, filename, data)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await bus.publish(
            SyncEvent(
                event_type="materials_updated",
                project=proj.name,
                message=f"Uploaded {kind} material {item.name}",
                payload={"kind": kind, "name": item.name},
            )
        )
        return item.model_dump()

    @fastapi_app.delete("/api/materials/{kind}/{name}")
    def delete_material_api(kind: str, name: str) -> dict[str, str]:
        from leafgit.materials import MaterialsManager

        proj = _active_project()
        try:
            deleted = MaterialsManager(proj.path).delete_material(kind, name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Material {kind}/{name} not found.")
        return {"deleted": f"{kind}/{name}"}

    @fastapi_app.get("/api/orchestra/status")
    def orchestra_status_api() -> dict[str, Any]:
        from leafgit.orchestra import PaperOrchestra

        proj = _active_project()
        return {"project": proj.name, "state": PaperOrchestra(proj.path).status().model_dump()}

    @fastapi_app.post("/api/orchestra/outline")
    def orchestra_outline_api(outline: dict[str, Any]) -> dict[str, Any]:
        from leafgit.orchestra import PaperOrchestra

        proj = _active_project()
        return {
            "project": proj.name,
            "state": PaperOrchestra(proj.path).save_outline(outline).model_dump(),
        }

    @fastapi_app.post("/api/orchestra/review")
    def orchestra_review_api(payload: dict[str, Any]) -> dict[str, Any]:
        from leafgit.orchestra import PaperOrchestra

        proj = _active_project()
        try:
            entry = PaperOrchestra(proj.path, _workspace_root(proj), proj.main_tex).record_review(
                verdict=str(payload.get("verdict", "")),
                feedback=str(payload.get("feedback", "")),
                score=payload.get("score"),
                auto_rollback=bool(payload.get("auto_rollback", True)),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"project": proj.name, **entry}

    @fastapi_app.post("/api/orchestra/reset")
    def orchestra_reset_api() -> dict[str, Any]:
        from leafgit.orchestra import PaperOrchestra

        proj = _active_project()
        return {"project": proj.name, "state": PaperOrchestra(proj.path).reset().model_dump()}

    @fastapi_app.get("/api/guide")
    def guide_api() -> dict[str, Any]:
        from leafgit import guide

        return {"sections": guide.sections()}

    @fastapi_app.get("/api/help")
    def help_api() -> dict[str, Any]:
        from leafgit.help import help_groups

        try:
            repo = _registry().get_project(_page_paper.get() or None).path
        except (RegistryError, ValueError):
            repo = None
        return {"groups": help_groups(repo)}

    def _language_state(proj: ProjectConfig) -> dict[str, Any]:
        from leafgit.language import has_vietnamese_setup

        return {
            "project": proj.name,
            "language": proj.language,
            "main_tex": proj.main_tex,
            "packages": has_vietnamese_setup(proj.path, proj.main_tex),
        }

    def _chosen_project(name: str | None) -> Any:
        """The paper Project settings is about: any registered one, else the active one."""
        if not name:
            return _active_project()
        try:
            return _registry().get_project(name)
        except RegistryError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @fastapi_app.get("/api/project/language")
    def language_api(project: str | None = None) -> dict[str, Any]:
        return _language_state(_chosen_project(project))

    @fastapi_app.put("/api/project/language")
    def set_language_api(req: LanguageRequest, project: str | None = None) -> dict[str, Any]:
        from leafgit import manifest
        from leafgit.language import add_vietnamese_packages

        name = _chosen_project(project).name
        proj = _registry().update_project(name, language=req.language)
        problem = ""
        if req.add_packages and proj.language == "vi":
            problem = add_vietnamese_packages(proj.path, proj.main_tex, proj.engine)
        manifest.record(proj, "language")
        return {**_language_state(proj), "problem": problem}

    @fastapi_app.get("/api/agent/skills")
    def agent_skills_api(agent: str = Query("claude")) -> dict[str, Any]:
        """The agent's own skills, for the chat's `/` menu (LeafGit's skills are under `@`)."""
        from leafgit.agent_skills import list_agent_skills

        try:
            repo = _registry().get_project(_page_paper.get() or None).path
        except ProjectNotFoundError:
            repo = None
        try:
            return {"agent": agent, "skills": list_agent_skills(agent, repo)}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @fastapi_app.get("/api/reviews")
    def list_reviews_api() -> dict[str, Any]:
        from leafgit.reviews_manager import FINISHED, ReviewsManager

        proj = _active_project()
        manager = ReviewsManager(proj.path)
        reviews = manager.list_reviews()
        for one in reviews:
            states = manager.states(one["name"]).values()
            one["items"] = len(states)
            one["finished"] = sum(s["state"] in FINISHED for s in states)
        return {"project": proj.name, "reviews": reviews}

    @fastapi_app.post("/api/reviews")
    def save_review_api(payload: dict[str, str]) -> dict[str, Any]:
        from leafgit.reviews_manager import ReviewsManager

        proj = _active_project()
        try:
            return ReviewsManager(proj.path).save_review(
                payload.get("name", "round_1.md"), payload.get("content", "")
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @fastapi_app.post("/api/reviews/upload")
    def upload_review_files_api(files: list[UploadFile] = File(...)) -> dict[str, Any]:
        from leafgit.reviews_manager import ReviewsManager

        proj = _active_project()
        mgr = ReviewsManager(proj.path)
        saved: list[dict[str, Any]] = []
        for uf in files:
            fname = Path(uf.filename or "reviewer.md").name
            if not fname.endswith(".md"):
                fname = f"{fname}.md"
            raw = uf.file.read().decode("utf-8", errors="replace")
            info = mgr.save_review(fname, raw)
            parsed = mgr.parse_review_markdown(info["name"])
            saved.append({**info, "item_count": parsed["item_count"]})
        return {"project": proj.name, "uploaded": saved}

    @fastapi_app.post("/api/reviews/{review_file}/parse")
    def parse_review_api(review_file: str) -> dict[str, Any]:
        from leafgit.reviews_manager import ReviewsManager

        proj = _active_project()
        try:
            return {
                "project": proj.name,
                **ReviewsManager(proj.path).parse_review_markdown(review_file),
            }
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @fastapi_app.post("/api/reviews/{review_file}/auto-fix")
    async def review_auto_fix_api(review_file: str, req: ReviewAutoFixRequest) -> dict[str, Any]:
        from leafgit.remote_bridge import enqueue_outbound_prompt
        from leafgit.reviews_manager import ReviewsManager
        from leafgit.revision_guard import AutoFixBlocked, check_autofix

        proj = _active_project()
        mgr = ReviewsManager(proj.path)
        rows = mgr.get_matrix(review_file)
        if not rows:
            parsed = mgr.parse_review_markdown(review_file)
            rows = parsed["rows"]
        targets = [r for r in rows if (not req.item_id or r.get("item_id") == req.item_id)]
        if not targets:
            raise HTTPException(
                status_code=404, detail=f"No matching review items in '{review_file}'."
            )
        allowed, blocked = [], []
        for row in targets:
            try:
                check_autofix(proj.path, row, paper_root=_workspace_root(proj))
                allowed.append(row)
            except AutoFixBlocked as exc:
                blocked.append(exc.to_dict())
        if not allowed:
            detail: dict[str, Any] = {**blocked[0], "blocked": blocked}
            raise HTTPException(status_code=409, detail=detail)

        spans = "; ".join(
            f"{r.get('item_id', '?')} -> {r.get('target_location', '')}" for r in allowed
        )
        prompt = (
            f"[/leafgit-revise | Review: {review_file} | Skill: core://leafgit_revise.md]\n"
            f"Comment(s) and where to begin: {spans}\n"
            "Revise the paper for them as the skill describes, wherever the change has to be "
            "felt, and record the changed passages and your answer with update_review_item. "
            "Results that the paper and its logs do not have are never made up."
        )
        entry = enqueue_outbound_prompt(repo_path=proj.path, provider=req.provider, prompt=prompt)
        await bus.publish(
            SyncEvent(
                event_type="remote_prompt_dispatched",
                project=proj.name,
                message=f"[{req.provider}] /leafgit-revise dispatched for {review_file}",
                payload=entry,
            )
        )
        return {
            "project": proj.name,
            "review_file": review_file,
            "dispatched": entry,
            "count": len(allowed),
            "blocked": blocked,
        }

    @fastapi_app.patch("/api/reviews/{review_file}/items/{item_id}")
    def review_item_span_api(
        review_file: str, item_id: str, req: ReviewSpanRequest
    ) -> dict[str, Any]:
        """Set an item's Target Span; refused unless it points at text that exists."""
        from leafgit.reviews_manager import ReviewsManager
        from leafgit.revision_guard import SPAN_HINT, autofix_state, span_resolves

        proj = _active_project()
        span = req.target_location.strip()
        root = _workspace_root(proj)
        if not span_resolves(root, span):
            raise HTTPException(status_code=400, detail=SPAN_HINT)
        try:
            row = ReviewsManager(proj.path).update_item(review_file, item_id, target_location=span)
        except (ValueError, FileNotFoundError, KeyError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {
            "project": proj.name,
            "item": {**row, "autofix": autofix_state(proj.path, row, root)},
        }

    @fastapi_app.post("/api/reviews/{review_file}/approve")
    def approve_review_api(review_file: str, req: ReviewApproveRequest) -> dict[str, Any]:
        """The author agrees with how comments are answered. MCP has no tool for it."""
        from leafgit.reviews_manager import ReviewsManager

        proj = _active_project()
        try:
            done = ReviewsManager(proj.path).approve(
                review_file, req.item_ids, req.note, req.action_type, req.undo, req.seen
            )
        except (FileNotFoundError, KeyError) as exc:
            raise HTTPException(status_code=404, detail=str(exc.args[0])) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"review_file": review_file, "items": [row["item_id"] for row in done]}

    def _author_changes(change: Callable[[Any], Any]) -> Any:
        """Do what only the author may do to a review. MCP has no tool for any of it."""
        from leafgit.reviews_manager import ReviewsManager

        try:
            return change(ReviewsManager(_active_project().path))
        except (FileNotFoundError, KeyError) as exc:
            raise HTTPException(status_code=404, detail=str(exc.args[0])) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @fastapi_app.post("/api/reviews/{review_file}/close")
    def close_review_api(review_file: str, req: ReviewCloseRequest) -> dict[str, Any]:
        """Resolve or close comments (all that are open without `item_ids`), or open them again."""
        done = _author_changes(
            lambda m: m.close(review_file, req.item_ids, req.how, req.reason, req.undo)
        )
        return {"review_file": review_file, "items": [row.get("item_id", "") for row in done]}

    @fastapi_app.post("/api/reviews/{review_file}/delete-items")
    def delete_review_items_api(review_file: str, req: ReviewDeleteRequest) -> dict[str, Any]:
        """Take comments out of the table, or put them back with `undo`."""
        done = _author_changes(lambda m: m.delete_items(review_file, req.item_ids, req.undo))
        return {"review_file": review_file, "items": [row["item_id"] for row in done]}

    @fastapi_app.delete("/api/reviews/{review_file}")
    def delete_review_api(review_file: str) -> dict[str, Any]:
        """Move a review and its table into .paper_materials/reviews/trash/."""
        return {"moved_to": _author_changes(lambda m: m.delete_review(review_file))}

    @fastapi_app.get("/api/reviews/{review_file}/check")
    def check_review_api(review_file: str) -> dict[str, Any]:
        from leafgit.review_check import check_reviews
        from leafgit.reviews_manager import ReviewsManager

        proj = _active_project()
        try:
            return check_reviews(ReviewsManager(proj.path), [review_file])
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @fastapi_app.post("/api/reviews/link-diff")
    def link_review_diff_api(req: LinkReviewDiffRequest) -> dict[str, Any]:
        from leafgit.reviews_manager import ReviewsManager

        proj = _active_project()
        try:
            row = ReviewsManager(proj.path, _workspace_root(proj)).auto_link_revise_diff(
                req.review_file, req.item_id, file_path=req.file_path
            )
        except (ValueError, FileNotFoundError, KeyError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"project": proj.name, "item": row}

    @fastapi_app.post("/api/reviews/export-rebuttal")
    def export_rebuttal_api(req: ExportRebuttalRequest) -> dict[str, Any]:
        from leafgit.reviews_manager import ReviewsManager

        proj = _active_project()
        try:
            res = ReviewsManager(proj.path).export_rebuttal_letter(
                review_files=req.review_files,
                compile_pdf=req.compile_pdf,
                revise_color_hex=req.revise_color_hex,
                main_tex=proj.main_tex,
            )
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"project": proj.name, **res}

    @fastapi_app.post("/api/reviews/import-pdf-comments")
    async def import_advisor_pdf_api(file: UploadFile = File(...)) -> dict[str, Any]:  # noqa: B008
        from leafgit.advisor import import_advisor_pdf_comments

        proj = _active_project()
        data = await file.read()
        try:
            res = import_advisor_pdf_comments(proj.path, data, file.filename or "advisor.pdf")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"project": proj.name, **res}

    @fastapi_app.post("/api/reviews/advisor-pack")
    def build_advisor_pack_api() -> dict[str, Any]:
        from leafgit.advisor import build_advisor_review_pack

        proj = _active_project()
        res = build_advisor_review_pack(
            _workspace_root(proj), proj.main_tex, project_name=proj.name
        )
        return {"project": proj.name, **res}

    @fastapi_app.get("/api/reviews/advisor-pack-zip")
    def download_advisor_pack_api() -> Response:
        from leafgit.advisor import advisor_pack_zip_path

        proj = _active_project()
        zip_path = advisor_pack_zip_path(_workspace_root(proj), proj.name)
        if not zip_path.is_file():
            raise HTTPException(
                status_code=404,
                detail="Advisor Review Pack not built yet. Build it first.",
            )
        return Response(
            content=zip_path.read_bytes(),
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{zip_path.name}"',
                "Cache-Control": "no-store",
            },
        )

    @fastapi_app.get("/api/reviews/rebuttal-pdf")
    def get_rebuttal_pdf_api() -> Response:
        from leafgit.reviews_manager import ReviewsManager

        proj = _active_project()
        pdf_path = ReviewsManager(proj.path).rebuttal_pdf_path()
        if not pdf_path.is_file():
            raise HTTPException(
                status_code=404,
                detail=(
                    "Compiled Response_to_Reviewers.pdf not found. Export with PDF compile first."
                ),
            )
        return Response(
            content=pdf_path.read_bytes(),
            media_type="application/pdf",
            headers={
                "Content-Disposition": f'inline; filename="{proj.name}_Response_to_Reviewers.pdf"',
                "Cache-Control": "no-store",
            },
        )

    @fastapi_app.get("/api/reviews/{review_file}/matrix")
    def get_review_matrix_api(review_file: str) -> dict[str, Any]:
        from leafgit.review_check import direction_of, needs_approval
        from leafgit.reviews_manager import ReviewsManager
        from leafgit.revision_guard import autofix_state

        proj = _active_project()
        try:
            manager = ReviewsManager(proj.path)
            rows = manager.get_matrix(review_file)
            if not rows and not manager.review_exists(review_file):
                raise HTTPException(status_code=404, detail=f"No such review: {review_file}")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        states = manager.states(review_file)
        root = _workspace_root(proj)
        shown: list[dict[str, Any]] = [
            {
                **r,
                "autofix": autofix_state(proj.path, r, root),
                "needs_approval": needs_approval(r),
                "direction": direction_of(r),
                **states[str(r.get("item_id", ""))],
            }
            for r in rows
        ]
        gone = manager.deleted_ids(review_file)
        return {"review_file": review_file, "rows": shown, "deleted": gone}

    @fastapi_app.post("/api/bib/search")
    def bib_search_api(req: BibSearchRequest) -> dict[str, Any]:
        from leafgit.bib_manager import ScholarBibClient, ScholarError, ScholarRateLimitError

        client = ScholarBibClient(proxy=req.proxy)
        try:
            res = client.search_and_fetch_bibtex(req.query)
        except ScholarRateLimitError as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc
        except ScholarError as exc:  # no network, or Scholar answered with an error
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        if res is None:
            raise HTTPException(
                status_code=404,
                detail="No matching paper found (Crossref, OpenAlex, arXiv, Google Scholar).",
            )
        return {**res.model_dump(), "scholar_blocked": client.scholar_blocked}

    @fastapi_app.post("/api/bib/add")
    def bib_add_api(req: BibAddRequest) -> dict[str, Any]:
        from leafgit.bib_manager import BibManager, ChangedEntryError

        proj = _active_project()
        ws, wid, branch, _is_main = _workspace_info(proj)
        target = _safe_path(ws, req.bib_file)
        try:
            entry, renamed_keys, tex_updates = BibManager().add_or_rename_entry(
                target,
                req.raw_bibtex,
                replace_cite_key=req.replace_cite_key,
                repo_path=ws if req.sync_tex else None,
                log_root=ws,
                base=req.base,
            )
        except ChangedEntryError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        bus.publish_sync(
            SyncEvent(
                event_type="bib_updated",
                project=proj.name,
                message=f"Added reference '{entry.cite_key}' to {req.bib_file}",
                payload={
                    "cite_key": entry.cite_key,
                    "bib_file": req.bib_file,
                    "worktree_id": wid,
                    "branch": branch,
                    "renamed_keys": renamed_keys,
                    "tex_updates": tex_updates,
                },
            )
        )
        kept = bool(req.replace_cite_key) and entry.cite_key != req.replace_cite_key
        return {
            **entry.model_dump(),
            "worktree_id": wid,
            "branch": branch,
            "renamed_keys": renamed_keys,
            "tex_updates": tex_updates,
            # another paper than the selected entry: added beside it, nothing renamed
            "kept_separate": req.replace_cite_key if kept and not renamed_keys else None,
        }

    @fastapi_app.post("/api/bib/normalize")
    def bib_normalize_api(req: BibNormalizeRequest) -> dict[str, Any]:
        from leafgit.bib_manager import (
            BibManager,
            ScholarBibClient,
            ScholarError,
            ScholarRateLimitError,
        )

        proj = _active_project()
        ws, wid, branch, _is_main = _workspace_info(proj)
        target = _safe_path(ws, req.bib_file)
        mgr = BibManager(scholar_client=ScholarBibClient(proxy=req.proxy))
        try:
            report = mgr.normalize_file(
                target,
                sync_scholar=req.sync_scholar,
                cite_key=req.cite_key,
                sync_cite_keys=req.sync_cite_keys,
                repo_path=ws,
            )
        except ScholarRateLimitError as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc
        except ScholarError as exc:  # no network, or Scholar answered with an error
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        enriched_report = {
            **report,
            "bib_file": req.bib_file,
            "worktree_id": wid,
            "branch": branch,
        }
        bus.publish_sync(
            SyncEvent(
                event_type="bib_updated",
                project=proj.name,
                message=f"Normalized {report['total']} reference(s) in {req.bib_file}",
                payload=enriched_report,
            )
        )
        return enriched_report

    @fastapi_app.post("/api/bib/paste")
    def bib_paste_api(req: BibPasteRequest) -> dict[str, Any]:
        """BibTeX copied from Google Scholar's Cite -> BibTeX replaces the matching entries."""
        from leafgit.bib_manager import BibManager

        proj = _active_project()
        ws, wid, branch, _is_main = _workspace_info(proj)
        target = _safe_path(ws, req.bib_file)
        try:
            report = BibManager().apply_pasted(
                target, req.raw_bibtex, sync_cite_keys=req.sync_cite_keys, repo_path=ws
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        payload = {**report, "bib_file": req.bib_file, "worktree_id": wid, "branch": branch}
        bus.publish_sync(
            SyncEvent(
                event_type="bib_updated",
                project=proj.name,
                message=(
                    f"Pasted BibTeX: {len(report['replaced'])} replaced, "
                    f"{len(report['added'])} added in {req.bib_file}"
                ),
                payload=payload,
            )
        )
        return payload

    @fastapi_app.get("/api/bib/sync-cites")
    def bib_sync_cites_plan(bib_file: str = Query("refs.bib")) -> dict[str, Any]:
        """Which `\\cite{}` keys of the paper no longer match the .bib, and how to fix them."""
        from leafgit.bib_manager import cite_sync_plan

        proj = _active_project()
        ws, wid, branch, _is_main = _workspace_info(proj)
        target = _safe_path(ws, bib_file)
        return {
            **cite_sync_plan(ws, target),
            "bib_file": bib_file,
            "worktree_id": wid,
            "branch": branch,
        }

    @fastapi_app.post("/api/bib/sync-cites")
    def bib_sync_cites_apply(req: BibSyncCitesRequest) -> dict[str, Any]:
        """Rename `\\cite{old}` to `\\cite{new}` in every .tex file of the active workspace."""
        from leafgit.bib_manager import sync_cites

        proj = _active_project()
        ws, wid, branch, _is_main = _workspace_info(proj)
        target = _safe_path(ws, req.bib_file)
        try:
            report = sync_cites(ws, target, req.mapping)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        payload = {**report, "bib_file": req.bib_file, "worktree_id": wid, "branch": branch}
        hits = sum(report["tex_updates"].values())
        bus.publish_sync(
            SyncEvent(
                event_type="bib_updated",
                project=proj.name,
                message=f"Updated {hits} \\cite{{}} key(s) to match {req.bib_file}",
                payload=payload,
            )
        )
        return payload

    @fastapi_app.delete("/api/bib/{cite_key:path}")
    def bib_delete_api(cite_key: str, bib_file: str = Query("refs.bib")) -> dict[str, str]:
        from leafgit.bib_manager import BibManager

        proj = _active_project()
        ws = _workspace_root(proj)
        target = _safe_path(ws, bib_file)
        if not BibManager().delete_entry(target, cite_key):
            raise HTTPException(status_code=404, detail=f"Reference '{cite_key}' not found.")
        bus.publish_sync(
            SyncEvent(
                event_type="bib_updated",
                project=proj.name,
                message=f"Deleted reference '{cite_key}' from {bib_file}",
                payload={"cite_key": cite_key, "bib_file": bib_file},
            )
        )
        return {"deleted": cite_key}

    @fastapi_app.get("/api/mcp/tools")
    def mcp_tools(request: Request) -> dict[str, Any]:
        import json

        from leafgit.mcp_server import get_mcp_tools_manifest

        base = f"http://127.0.0.1:{request.url.port or 8765}/mcp"
        local_cfg = {
            "mcpServers": {
                "leafgit": {
                    "command": "lgit",
                    "args": ["mcp"],
                }
            }
        }
        sse_claude_cfg = {
            "mcpServers": {
                "leafgit": {
                    "type": "http",
                    "url": f"{base}?agent=claude",
                }
            }
        }
        sse_agy_cfg = {
            "mcpServers": {
                "leafgit": {
                    "type": "http",
                    "url": f"{base}?agent=agy",
                }
            }
        }
        sse_codex_cfg = {
            "mcpServers": {
                "leafgit": {
                    "type": "http",
                    "url": f"{base}?agent=codex",
                }
            }
        }
        return {
            "server_name": "leafgit",
            "transport": "stdio + sse (/mcp/sse) + http (/mcp/http)",
            "tools": get_mcp_tools_manifest(),
            "configs": {
                "local": json.dumps(local_cfg, indent=2),
                "sse_claude": json.dumps(sse_claude_cfg, indent=2),
                "sse_agy": json.dumps(sse_agy_cfg, indent=2),
                "sse_codex": json.dumps(sse_codex_cfg, indent=2),
            },
        }

    @fastapi_app.post("/api/mcp/call")
    def mcp_call(req: McpCallRequest) -> dict[str, Any]:
        from leafgit.agent_sessions import current_agent_source
        from leafgit.mcp_server import MCP_TOOL_FUNCTIONS, invoke_mcp_tool

        # Without a paper in the arguments, the tool works on the one that the page shows.
        paper, tool = _page_paper.get(), MCP_TOOL_FUNCTIONS.get(req.tool)
        if paper and tool and "project" in inspect.signature(tool).parameters:
            req.arguments["project"] = req.arguments.get("project") or paper
        prev_cfg = os.environ.get("LEAFGIT_CONFIG_DIR")
        if config_dir is not None:
            os.environ["LEAFGIT_CONFIG_DIR"] = str(config_dir)
        tok = current_agent_source.set("web_ui")
        try:
            result = invoke_mcp_tool(req.tool, req.arguments)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RegistryError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:  # a tool's failure is its answer, not a server error
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            current_agent_source.reset(tok)
            if config_dir is not None:
                if prev_cfg is None:
                    os.environ.pop("LEAFGIT_CONFIG_DIR", None)
                else:
                    os.environ["LEAFGIT_CONFIG_DIR"] = prev_cfg

        bus.publish_sync(
            SyncEvent(
                event_type="mcp_tool_called",
                project=None,
                message=f"MCP tool '{req.tool}' executed from Web UI",
                payload={"tool": req.tool},
            )
        )
        if req.tool == "apply_scoped_edit" and isinstance(result, dict) and "task" in result:
            bus.publish_sync(
                SyncEvent(
                    event_type="scoped_edit_ready",
                    project=result.get("project"),
                    message=f"Scoped edit {result['task']['edit_id']} ready for review",
                    payload=result["task"],
                )
            )
        return {"tool": req.tool, "result": result}

    from leafgit.model_pool import LiveModelPool

    live_model_pool = LiveModelPool()

    from leafgit.agent_stream import (
        AgentEvent,
        LiveInput,
        RunRegistry,
        load_ai_settings,
        save_ai_settings,
    )
    from leafgit.agent_usage import PROVIDERS as USAGE_PROVIDERS
    from leafgit.agent_usage import AgentUsageTracker
    from leafgit.context_meter import UNKNOWN, ContextMeter
    from leafgit.model_scanner import SCAN_PROVIDERS as model_scanner_providers
    from leafgit.model_scanner import ModelScanner
    from leafgit.registry import get_default_config_dir

    effective_cfg_dir = config_dir or get_default_config_dir()
    usage_tracker = AgentUsageTracker(effective_cfg_dir)
    model_scanner = ModelScanner(
        ollama_url_getter=lambda: str(load_ai_settings(effective_cfg_dir).get("ollama_url") or ""),
        usage_getter=usage_tracker.peek_for_scanner,
    )
    run_registry = RunRegistry()
    chat_queue = ChatQueue(effective_cfg_dir)
    context_meter = ContextMeter(effective_cfg_dir)
    direct_checkpoints: dict[int, str] = {}  # chat -> commit to go back to (Direct Mode)
    direct_runs: dict[str, str] = {}  # paper -> what its last Direct Mode turn changed
    dirty_buffers: dict[str, list[str]] = {}

    @fastapi_app.get("/api/ide/dirty-files")
    def get_dirty_files() -> dict[str, Any]:
        proj = _active_project()
        return {"project": proj.name, "files": dirty_buffers.get(proj.name, [])}

    @fastapi_app.post("/api/ide/dirty-files")
    def set_dirty_files(req: DirtyFilesRequest) -> dict[str, Any]:
        proj = _active_project()
        clean = [f.strip() for f in req.files if f.strip()]
        dirty_buffers[proj.name] = clean
        return {"project": proj.name, "files": clean}

    @fastapi_app.get("/api/popup/transcript")
    def get_popup_transcript(worktree_id: str | None = Query(None)) -> dict[str, Any]:
        from leafgit.handoff_compiler import read_transcript

        proj = _active_project()
        wid = (worktree_id or "").strip() or "main"
        return {
            "project": proj.name,
            "worktree_id": wid,
            "turns": read_transcript(proj.path, wid, popup=True, limit=50),
        }

    @fastapi_app.get("/api/agent/scanner")
    def agent_scanner(refresh: bool = Query(False), wait: bool = Query(True)) -> dict[str, Any]:
        """Scan claude/codex/agy/gemini/ollama CLI availability, auth state, and 429 cooldowns.

        The page asks with ``wait=false``: it gets the last answer (``stale`` when old) or
        ``loading`` and asks again, so the first scan after the server starts (10-15 s) never
        holds a request.
        """
        return model_scanner.scan(refresh=refresh, wait=wait)

    @fastapi_app.get("/api/settings/ai")
    def get_ai_settings() -> dict[str, Any]:
        """Return persisted AI runtime timeouts and Ollama URL override."""
        return load_ai_settings(effective_cfg_dir)

    @fastapi_app.put("/api/settings/ai")
    def update_ai_settings(req: AiSettingsUpdateRequest) -> dict[str, Any]:
        """Update persisted AI runtime timeouts and Ollama URL override."""
        try:
            updated = save_ai_settings(
                effective_cfg_dir,
                idle_timeout_seconds=req.idle_timeout_seconds,
                max_wall_seconds=req.max_wall_seconds,
                ollama_url=req.ollama_url,
                ollama_num_ctx=req.ollama_num_ctx,
                skill_auto=req.skill_auto,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        model_scanner._cached_at = 0.0
        return updated

    @fastapi_app.get("/api/agent/ollama/diagnose")
    def diagnose_ollama_endpoint(url: str | None = Query(None)) -> dict[str, Any]:
        """Probe configured and candidate Ollama hosts + CLI fallback with concrete reasons."""
        from leafgit.ollama_client import diagnose_ollama

        target_url = (
            url.strip()
            if url is not None
            else str(load_ai_settings(effective_cfg_dir).get("ollama_url") or "")
        )
        return diagnose_ollama(configured_url=target_url)

    @fastapi_app.get("/api/agent/ollama/context")
    def ollama_context_endpoint(
        model: str = Query("", max_length=200),
        num_ctx: int = Query(0, ge=0),
        url: str | None = Query(None),
    ) -> dict[str, Any]:
        """Memory estimate for an Ollama context length, with RAM and VRAM warnings."""
        from leafgit.ollama_client import context_report

        saved = load_ai_settings(effective_cfg_dir)
        target_url = url.strip() if url is not None else str(saved["ollama_url"])
        return context_report(configured_url=target_url, model=model.strip(), num_ctx=num_ctx)

    @fastapi_app.post("/api/agent/sessions/{session_id}/stop")
    def stop_agent_session_turn(session_id: int) -> dict[str, Any]:
        """Stop an in-flight chat turn (SIGTERM -> grace -> SIGKILL process group)."""
        stopped = run_registry.stop(session_id)
        return {"session_id": session_id, "stopped": stopped}

    @fastapi_app.get("/api/agent/context/{session_id}")
    def agent_context_usage(session_id: int) -> dict[str, Any]:
        """Context window % and Direct Mode checkpoint for a session (never fakes 0%)."""
        detail = session_store.get_session_detail(session_id)
        reading = UNKNOWN
        if detail is not None:
            thread = session_store.native_session(session_id, "codex")
            reading = context_meter.read(detail["session"]["session_uid"], thread)
        return {**reading, "checkpoint_sha": direct_checkpoints.get(session_id, "")}

    @fastapi_app.post("/api/projects/{name}/protect-main")
    def set_protect_main(name: str, req: ProtectMainRequest) -> dict[str, Any]:
        reg = _registry()
        try:
            proj = reg.update_project(name, protect_main_branch=req.protect_main_branch)
        except ProjectNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"project": proj.name, "protect_main_branch": proj.protect_main_branch}

    @fastapi_app.post("/api/worktrees/undo-checkpoint")
    def undo_direct_checkpoint(req: UndoCheckpointRequest) -> dict[str, Any]:
        """Undo what the last Direct Mode turn changed, and nothing the author did since."""
        from leafgit import chat_changes

        proj = _active_project()
        if not re.fullmatch(r"(?:[0-9a-f]{7,40})?", req.checkpoint_sha.strip()):
            raise HTTPException(status_code=400, detail="Invalid checkpoint SHA.")
        change_id = direct_runs.get(proj.name)
        if change_id is None:
            return {"project": proj.name, "restored": False, "files": []}
        try:
            change = chat_changes.undo(proj.path, change_id)
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc.args[0])) from exc
        return {"project": proj.name, "restored": True, "files": change["files"]}

    @fastapi_app.get("/api/agent/usage")
    async def agent_usage(refresh: bool = Query(False)) -> dict[str, Any]:
        """Limit windows per agent; unknown (never 0%) when an agent reports nothing."""
        return await asyncio.to_thread(
            usage_tracker.snapshot, providers=USAGE_PROVIDERS, refresh=refresh
        )

    @fastapi_app.get("/api/agent/models")
    def list_agent_models(refresh: bool = Query(False)) -> dict[str, Any]:
        return live_model_pool.get_models(refresh=refresh)

    @fastapi_app.get("/api/agent/sessions")
    def list_agent_sessions(
        agent_name: str | None = Query(None),
        date: str | None = Query(None),
        has_commit: bool | None = Query(None),
        limit: int = Query(50, ge=1, le=200),
    ) -> dict[str, Any]:
        active = _shown_project()
        sessions = session_store.list_sessions(
            project=active.name if active else None,
            agent_name=agent_name,
            date=date,
            has_commit=has_commit,
            limit=limit,
        )
        return {"sessions": [s.model_dump() for s in sessions]}

    @fastapi_app.post("/api/agent/sessions", status_code=201)
    def create_agent_session(req: AgentSessionCreateRequest) -> dict[str, Any]:
        proj = _active_project()
        session = session_store.log_session(
            project=proj.name,
            agent_name=req.agent_name,
            model_name=req.model_name,
            session_title=req.session_title,
            user_intent=req.user_intent,
            agent_response_summary=req.agent_response_summary,
            commit_sha=req.commit_sha,
            remote_url=req.remote_url,
            repo_path=proj.path,
        )
        bus.publish_sync(
            SyncEvent(
                event_type="agent_session_logged",
                project=proj.name,
                message=f"[{req.agent_name}] {req.session_title}",
                payload=session.model_dump(),
            )
        )
        return session.model_dump()

    @fastapi_app.post("/api/agent/sessions/hydrate")
    def hydrate_agent_sessions() -> dict[str, Any]:
        proj = _active_project()
        stats = session_store.hydrate_from_repo(proj.path, proj.name)
        return {"project": proj.name, **stats}

    @fastapi_app.get("/api/agent/remotes")
    def list_agent_remotes() -> dict[str, Any]:
        from leafgit.agent_sessions import get_device_id, load_active_remotes

        node_cfg = _registry().get_node_config()
        active = _shown_project()
        remotes = load_active_remotes(active.path) if active else {}
        return {
            "device_id": node_cfg.get("device_name") or get_device_id(),
            "node_role": node_cfg.get("node_role") or "primary",
            "remotes": remotes,
        }

    @fastapi_app.post("/api/agent/remotes/publish", status_code=201)
    def publish_agent_remote(payload: dict[str, Any]) -> dict[str, Any]:
        from leafgit.agent_sessions import get_device_id, save_active_remote

        proj = _active_project()
        provider = str(payload.get("provider", "claude")).strip() or "claude"
        url = str(payload.get("url", "")).strip()
        if not url:
            raise HTTPException(status_code=400, detail="Remote URL is required.")
        reg = _registry()
        dev = reg.get_node_config().get("device_name") or get_device_id()
        entry = save_active_remote(
            repo_path=proj.path,
            provider=provider,
            url=url,
            device_id=dev,
            model_name=payload.get("model_name"),
        )
        return entry

    @fastapi_app.get("/api/agent/sessions/{session_id}")
    def get_agent_session(session_id: int) -> dict[str, Any]:
        detail = session_store.get_session_detail(session_id)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"Session {session_id} not found.")
        with contextlib.suppress(RegistryError, WorktreeRegistryError):  # a paper removed
            _tell_undone(_registry().get_project(detail["session"]["project"]), detail["messages"])
        return detail

    @fastapi_app.get("/api/agent/sessions/{session_id}/handoff")
    def get_agent_session_handoff(session_id: int) -> dict[str, Any]:
        ctx = session_store.build_handoff_context(session_id)
        if ctx is None:
            raise HTTPException(status_code=404, detail=f"Session {session_id} not found.")
        return {"session_id": session_id, "handoff_context": ctx}

    @fastapi_app.get("/api/agent/sessions/{session_id}/context")
    def get_agent_session_context_api(session_id: int) -> dict[str, Any]:
        ctx = session_store.get_session_context(session_id)
        if ctx is None:
            raise HTTPException(status_code=404, detail=f"Session {session_id} not found.")
        return ctx

    @fastapi_app.post("/api/agent/sessions/{session_id}/compact")
    def compact_agent_session_api(session_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        active = _shown_project()
        ctx = session_store.compact_session(
            session_id=session_id,
            summary=payload.get("summary"),
            key_decisions=payload.get("key_decisions"),
            open_tasks=payload.get("open_tasks"),
            pinned_files=payload.get("pinned_files"),
            repo_path=active.path if active else None,
        )
        if ctx is None:
            raise HTTPException(status_code=404, detail=f"Session {session_id} not found.")
        return ctx

    @fastapi_app.put("/api/agent/sessions/{session_id}/pins")
    def update_agent_session_pins_api(session_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        active = _shown_project()
        updated = session_store.update_pins(
            session_id=session_id,
            pinned_files=list(payload.get("pinned_files") or []),
            repo_path=active.path if active else None,
        )
        if updated is None:
            raise HTTPException(status_code=404, detail=f"Session {session_id} not found.")
        return updated.model_dump()

    @fastapi_app.post("/api/agent/sessions/{session_id}/messages", status_code=201)
    def post_agent_message(session_id: int, req: AgentMessageCreateRequest) -> dict[str, Any]:
        if session_store.get_session_detail(session_id) is None:
            raise HTTPException(status_code=404, detail=f"Session {session_id} not found.")
        active = _shown_project()
        msg = session_store.add_message(
            session_id=session_id,
            role=req.role,
            content=req.content,
            attachments=req.attachments,
            repo_path=active.path if active else None,
        )
        forwarded = False
        if req.pty_session_id:
            if req.content.lstrip().startswith("/"):
                raise HTTPException(
                    status_code=400,
                    detail="Slash commands cannot be forwarded to a PTY via /messages; "
                    "run them directly in the CLI Terminal.",
                )
            sess = pty_manager.get(req.pty_session_id)
            if sess is not None and sess.alive:
                att_refs = " ".join(
                    f"@{a['rel_path']}" for a in req.attachments if a.get("rel_path")
                )
                line = f"{req.content} {att_refs}".strip()
                sess.write(line + "\r")  # Enter; agent TUIs read "\n" as a new line
                forwarded = True
        return {**msg.model_dump(), "forwarded_to_pty": forwarded}

    @fastapi_app.patch("/api/agent/sessions/{session_id}/remote")
    def update_agent_remote_url(session_id: int, req: RemoteSessionUpdateRequest) -> dict[str, Any]:
        active = _shown_project()
        updated = session_store.update_remote_url(
            session_id, req.remote_url.strip(), repo_path=active.path if active else None
        )
        if updated is None:
            raise HTTPException(status_code=404, detail=f"Session {session_id} not found.")
        return updated.model_dump()

    @fastapi_app.patch("/api/agent/sessions/{session_id}/model")
    def update_agent_session_model(
        session_id: int, req: SessionModelUpdateRequest
    ) -> dict[str, Any]:
        if session_store.get_session_detail(session_id) is None:
            raise HTTPException(status_code=404, detail=f"Session {session_id} not found.")
        provider = req.agent_name.strip().lower()
        provider = "agy" if provider == "antigravity" else provider
        if provider not in model_scanner_providers:
            raise HTTPException(
                status_code=400,
                detail=f"Unknown provider {req.agent_name!r}. Use one of: "
                + ", ".join(model_scanner_providers),
            )
        active = _shown_project()
        session_store.update_session_model(
            session_id,
            provider,
            (req.model_name or "").strip() or None,
            repo_path=active.path if active else None,
        )
        detail = session_store.get_session_detail(session_id)
        assert detail is not None
        return dict(detail["session"])

    @fastapi_app.patch("/api/agent/sessions/{session_id}/title")
    def update_agent_session_title(
        session_id: int, req: SessionTitleUpdateRequest
    ) -> dict[str, Any]:
        active = _shown_project()
        try:
            updated = session_store.update_session_title(
                session_id,
                req.session_title,
                repo_path=active.path if active else None,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if updated is None:
            raise HTTPException(status_code=404, detail=f"Session {session_id} not found.")
        return updated.model_dump()

    @fastapi_app.post("/api/agent/attachments", status_code=201)
    async def upload_agent_attachment(file: UploadFile = File(...)) -> dict[str, Any]:  # noqa: B008
        import uuid

        proj = _active_project()
        att_dir = proj.path.resolve() / ATTACHMENTS_DIR
        att_dir.mkdir(parents=True, exist_ok=True)
        raw_name = Path(file.filename or "paste.png").name
        safe_name = "".join(c if c.isalnum() or c in "._-" else "_" for c in raw_name)
        while len(safe_name.encode()) > 200:  # a file name holds 255 bytes, with the prefix
            stem, dot, ext = safe_name.rpartition(".")
            safe_name = f"{stem[:-1]}{dot}{ext}" if stem else safe_name[:-1]
        unique_name = f"{uuid.uuid4().hex[:8]}_{safe_name}"
        target = att_dir / unique_name
        data = await file.read()
        target.write_bytes(data)
        ctype = file.content_type or "application/octet-stream"
        is_image = ctype.startswith("image/") or target.suffix.lower() in {
            ".png",
            ".jpg",
            ".jpeg",
            ".webp",
            ".gif",
        }
        return {
            "filename": unique_name,
            "original_name": raw_name,
            "rel_path": f"{ATTACHMENTS_DIR}/{unique_name}",
            "url": f"/api/agent/attachments/{unique_name}",
            "content_type": ctype,
            "size": len(data),
            "is_image": is_image,
        }

    @fastapi_app.get("/api/agent/attachments/{filename}")
    def get_agent_attachment(filename: str) -> FileResponse:
        proj = _active_project()
        att_dir = proj.path.resolve() / ATTACHMENTS_DIR
        target = _safe_path(att_dir, filename)
        if not target.is_file():
            raise HTTPException(status_code=404, detail=f"Attachment not found: {filename}")
        headers = {"X-Content-Type-Options": "nosniff"}
        if target.suffix.lower() != ".pdf":  # (its viewer does not open in a sandbox)
            # An attached HTML or SVG file must not run scripts as this page.
            headers["Content-Security-Policy"] = "sandbox"
        return FileResponse(path=target, headers=headers)

    @fastapi_app.get("/api/agent/actions")
    def list_agent_actions(
        agent_source: str | None = Query(None),
        limit: int = Query(50, ge=1, le=200),
    ) -> dict[str, Any]:
        active = _shown_project()
        actions = session_store.list_actions(
            project=active.name if active else None,
            agent_source=agent_source,
            limit=limit,
        )
        return {"actions": [a.model_dump() for a in actions]}

    @fastapi_app.get("/api/git/commit/{sha}/diff")
    def git_commit_diff(sha: str) -> dict[str, Any]:
        proj = _active_project()
        gm = GitManager(proj.path)
        if not re.fullmatch(r"[0-9a-fA-F]{4,64}", sha):
            raise HTTPException(status_code=404, detail=f"Unknown commit: {sha}")
        try:
            diff_text = gm._run(["show", "--stat", "--patch", sha])
        except GitError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        from leafgit.diff_parse import split_unified_diff

        return {"sha": sha, "diff": diff_text, "files": split_unified_diff(diff_text)}

    @fastapi_app.get("/api/pty/sessions")
    def list_pty_sessions() -> dict[str, Any]:
        return {"sessions": pty_manager.list_sessions()}

    @fastapi_app.delete("/api/pty/sessions/{session_id}")
    def kill_pty_session(session_id: str) -> dict[str, str]:
        if not pty_manager.kill(session_id):
            raise HTTPException(status_code=404, detail=f"PTY session '{session_id}' not found.")
        return {"killed": session_id}

    @fastapi_app.websocket("/ws/pty")
    async def ws_pty(
        websocket: WebSocket,
        cmd: str = Query("bash"),
        session_id: str = Query("default"),
        persist: bool = Query(True),
        worktree_id: str | None = Query(None),
        paper: str = Query(""),
        token: str | None = Query(None),
    ) -> None:
        import contextlib
        import json

        from leafgit.worktree_manager import WorktreeError, resolve_workspace_path

        if not _websocket_allowed(websocket, token):
            await websocket.close(code=1008)
            return

        _page_paper.set(paper)
        try:
            active = _shown_project()
        except HTTPException:  # the paper was removed from LeafGit meanwhile
            await websocket.close(code=1008)
            return
        if active is not None:
            try:
                cwd, _, _ = resolve_workspace_path(active.path, worktree_id)
            except WorktreeError:
                cwd = active.path
        else:
            cwd = Path.cwd()
        try:
            session = pty_manager.attach(session_id=session_id, command=cmd, cwd=cwd)
        except ValueError:
            await websocket.close(code=1008)
            return
        except OSError:  # command not installed (agent CLIs are absent from the container)
            await websocket.close(code=1011)
            return

        await websocket.accept()

        async def _pump_output() -> None:
            # A multi-byte character can straddle two reads; drain until PTY EOF (b"").
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            while True:
                chunk = await asyncio.to_thread(session.read_chunk, 4096)
                if chunk == b"":
                    with contextlib.suppress(Exception):
                        await websocket.send_text(decoder.decode(b"", final=True))
                        await websocket.close()
                    break
                if chunk:
                    await websocket.send_text(decoder.decode(chunk))

        reader_task = asyncio.create_task(_pump_output())
        try:
            while True:
                msg = await websocket.receive_text()
                try:
                    ctrl = json.loads(msg)
                    if isinstance(ctrl, dict) and ctrl.get("type") == "resize":
                        with contextlib.suppress(ValueError, TypeError):
                            session.resize(int(ctrl.get("cols", 120)), int(ctrl.get("rows", 32)))
                        continue
                except json.JSONDecodeError:
                    pass
                session.write(msg)
        except Exception:
            pass
        finally:
            reader_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reader_task
            # Not when another browser has taken this terminal over in the meantime.
            if not persist and pty_manager._sessions.get(session_id) in (session, None):
                pty_manager.kill(session_id)

    @fastapi_app.post("/api/remote-sync/event")
    async def remote_sync_event(req: RemoteSyncEventRequest) -> dict[str, Any]:
        from leafgit.remote_bridge import process_remote_sync_event

        proj = _project_of(req.repo)
        # A chat turn runs `claude -p`, whose hooks report it too; the chat has it already.
        chat_uid = (req.native_session_id or "").replace("-", "")
        if req.hook_event and _chat_busy(chat_uid):
            return {"project": proj.name, "skipped": "chat turn"}
        result = process_remote_sync_event(
            payload=req.model_dump(),
            session_store=session_store,
            repo_path=proj.path,
            project=proj.name,
        )
        await bus.publish(
            SyncEvent(
                event_type="remote_sync_turn",
                project=proj.name,
                message=(
                    f"[{result['provider']}] Live remote session synced ({result['session_uid']})"
                ),
                payload=result,
            )
        )
        return {"project": proj.name, **result}

    @fastapi_app.post("/api/remote-sync/install")
    def remote_sync_install(req: RemoteSyncInstallRequest) -> dict[str, Any]:
        from leafgit.remote_bridge import install_remote_command_and_hooks

        proj = _active_project()
        try:
            result = install_remote_command_and_hooks(proj.path, leafgit_url=req.leafgit_url)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"project": proj.name, **result}

    async def _chat_turn(
        proj: ProjectConfig,
        req: RemoteDispatchRequest,
        sid: int,
        *,
        mcp_url: str = "",
        skill_block: str = "",
    ) -> bool:
        """Run one turn; ``True`` when it ended normally (not failed, not stopped)."""
        import time

        from leafgit import agent_context, chat_changes, handoff_compiler, permissions
        from leafgit.agent_runner import AgentError, is_compact, run_agent, split_command

        changes: list[dict[str, Any]] = []
        leaked_main: list[str] = []
        put_back = f".leafgit/put-back/{sid}-{int(time.time())}"
        main_watch: agent_context.MainWatch | None = None
        turn_watch: agent_context.MainWatch | None = None
        thinking_parts: list[str] = []
        process_steps: list[dict[str, Any]] = []
        turn_failed = False
        compacting = is_compact(req.provider, req.prompt)
        mode_preview = (
            "ask"
            if compacting or req.prompt.strip().lower().startswith(("/leafgit-ask", "/ask"))
            else "agent"
        )
        resolution = agent_context.ensure_chat_worktree(
            proj.path,
            session_id=sid,
            worktree_id=req.worktree_id,
            protect_main_branch=proj.protect_main_branch,
            mode=mode_preview,
        )
        workspace_path = resolution.workspace_path
        is_main = resolution.is_main
        wid = resolution.worktree_id
        # The popup shows the history of the workspace it was asked in, wherever the turn works.
        log_wid = (req.worktree_id or "main") if req.popup else wid
        run_id = f"run-{sid}-{int(time.time() * 1000)}"
        turn_dirs = [workspace_path]
        if not is_main:  # the files attached to a chat stay in the main folder
            attached = proj.path.resolve() / ATTACHMENTS_DIR
            attached.mkdir(parents=True, exist_ok=True)
            turn_dirs.append(attached)
        workspace_pins.pin(run_id, wid)
        if resolution.auto_created:
            await bus.publish(
                SyncEvent(
                    event_type="worktree_updated",
                    project=proj.name,
                    message=f"Auto-created chat worktree {resolution.branch}",
                    payload={
                        "session_id": sid,
                        "worktree_id": wid,
                        "branch": resolution.branch,
                        "worktree_name": resolution.worktree_name,
                    },
                )
            )
        # One turn at a time per chat (the CLI continues one conversation), and one editing turn
        # per workspace (Read-Parallel / Write-Queue), so each knows which changes are its own.
        active_run = run_registry.register(
            sid, run_id, live=LiveInput() if req.provider.strip().lower() == "claude" else None
        )
        try:
            async with agent_locks.setdefault(req.session_uid or str(sid), asyncio.Lock()):
                try:
                    provider = "agy" if req.provider == "antigravity" else req.provider
                    prev_prov, _prev_model = session_store.last_assistant_model(sid)
                    # Handoff only runs when switching across different AI providers
                    # (e.g. agy -> claude), never when switching models within the same provider.
                    switched = bool(prev_prov and prev_prov != provider)
                    mode, prompt = split_command(req.prompt, provider)
                    if not is_main:
                        prompt = _absolute_attachments(proj, prompt)
                    if compacting:
                        if switched or not conversation_exists(session_id_of(req.session_uid)):
                            raise AgentError(
                                "Nothing to compact yet: Claude has not answered in this chat"
                                f"{' since ' + str(prev_prov) + ' did' if switched else ''}."
                            )
                    elif req.pending_handoff or switched:
                        hb = handoff_compiler.compile_handoff(
                            proj.path, workspace_path, log_wid, popup=req.popup
                        )
                        prompt = f"{hb}\n\n{prompt}"
                    # Read at the start: unlocking during the turn does not help the agent.
                    turn_locks = file_locks.locked_paths(_registry().get_project(proj.name))
                    ctx_rules = agent_context.build_agent_context(
                        proj.name,
                        proj.path,
                        resolution,
                        language=proj.language,
                        protect_main_branch=proj.protect_main_branch,
                        mcp_url=mcp_url,
                        locked=turn_locks,
                    )
                    if skill_block:
                        # Spec 1.29: skills go into this turn's instruction block, so a resumed
                        # chat does not keep a copy of a pinned skill for every message sent.
                        ctx_rules = f"{ctx_rules}\n\n{skill_block}"
                    if req.refs:
                        # Read now, after waiting for this chat's turn: a queued message sees
                        # the review items and tickets as they are when it starts.
                        ref_block = _ref_context(proj, req, workspace_path)["block"]
                        if ref_block:
                            ctx_rules = f"{ctx_rules}\n\n{ref_block}"
                    eff_perm = (
                        permissions.effective_permission(
                            req.permission,
                            is_main=is_main,
                            protect_main_branch=proj.protect_main_branch,
                        )
                        if req.permission
                        else None
                    )
                    if (
                        not is_main
                        and mode == "agent"
                        and eff_perm == "ask"
                        and (resolution.auto_created or req.worktree_id in ("", "main"))
                    ):
                        eff_perm = "accept_edits"
                    ai_cfg = load_ai_settings(effective_cfg_dir)
                    fixing = agent_locks.setdefault(f"fix:{workspace_path}", asyncio.Lock())
                    async with fixing if mode == "agent" else contextlib.nullcontext():
                        before = None  # what to show as changes; a folder without Git has none
                        checkpoint_sha = ""
                        if mode == "agent":
                            with contextlib.suppress(ValueError):
                                before = chat_changes.snapshot(workspace_path)
                                turn_watch = agent_context.watch_turn(workspace_path, before)
                            if is_main and not proj.protect_main_branch:
                                direct_runs.pop(proj.name, None)
                                checkpoint_sha = permissions.create_checkpoint(workspace_path)
                        if proj.protect_main_branch:
                            with contextlib.suppress(ValueError):
                                main_watch = agent_context.watch_main(proj.path)
                        # The native session this chat continues, kept per chat and CLI.
                        known = session_store.native_session(sid, provider)
                        conversations = {req.session_uid: known} if known else {}
                        history = [
                            {"role": str(t["role"]), "content": str(t["content"])}
                            for t in handoff_compiler.read_transcript(
                                proj.path, log_wid, popup=req.popup, limit=12
                            )
                        ]

                        if checkpoint_sha:
                            direct_checkpoints[sid] = checkpoint_sha
                        else:
                            direct_checkpoints.pop(sid, None)

                        def _record_tokens(tok: dict[str, int]) -> None:
                            if provider == "ollama" and ai_cfg["ollama_num_ctx"]:
                                tok = {**tok, "max_tokens": int(ai_cfg["ollama_num_ctx"])}
                            reading = context_meter.record(
                                req.session_uid, provider, req.model_name or "", tok
                            )
                            bus.publish_sync(  # every model call: the ring moves during the turn
                                SyncEvent(
                                    event_type="agent_context",
                                    project=proj.name,
                                    message="",
                                    payload={"session_id": sid, **reading},
                                )
                            )

                        def _on_stream_event(ev: AgentEvent) -> None:
                            if ev.kind == "thinking" and ev.text:
                                thinking_parts.append(ev.text)
                            elif ev.kind in ("tool_use", "tool_result") and ev.text:
                                if ev.meta.get("paths"):
                                    ev.text, rel_paths = chat_changes.relative_step(
                                        ev.text, list(ev.meta["paths"]), workspace_path
                                    )
                                    ev.meta = {**ev.meta, "paths": rel_paths}
                                step = chat_changes.track_step(
                                    process_steps, ev.kind, ev.text, ev.meta
                                )
                                if ev.kind == "tool_result" and ev.meta.get("paths"):
                                    diffs = chat_changes.live_diffs(
                                        workspace_path, before, list(ev.meta["paths"])
                                    )
                                    if diffs:
                                        step["diffs"] = diffs
                                        ev.meta = {**ev.meta, "diffs": diffs}
                            if ev.kind in ("thinking", "text", "tool_use", "tool_result", "error"):
                                bus.publish_sync(
                                    SyncEvent(
                                        event_type="agent_stream",
                                        project=proj.name,
                                        message="",
                                        payload={
                                            "session_id": sid,
                                            "run_id": run_id,
                                            "provider": provider,
                                            "worktree_id": wid,
                                            "branch": resolution.branch,
                                            "kind": ev.kind,
                                            "text": ev.text,
                                            "ts": ev.ts,
                                            "meta": ev.meta,
                                        },
                                    )
                                )

                        turn_mcp_url = (
                            f"{mcp_url}?agent={quote(provider, safe='')}"
                            f"&worktree={quote(wid, safe='')}"
                        )
                        if resolved_token:
                            turn_mcp_url += f"&token={quote(resolved_token, safe='')}"

                        try:
                            reply = await asyncio.to_thread(
                                run_agent,
                                req.provider,
                                prompt,
                                workspace_path,
                                session_uid=req.session_uid,
                                model=req.model_name,
                                mode=mode,
                                effort=req.effort,
                                permission=eff_perm,
                                conversations=conversations,
                                history=history,
                                timeout=int(ai_cfg["idle_timeout_seconds"]),
                                max_wall=float(ai_cfg["max_wall_seconds"]),
                                system_prompt=ctx_rules,
                                add_dirs=turn_dirs,
                                mcp_url=turn_mcp_url,
                                worktree_id=wid,
                                ollama_url=str(ai_cfg["ollama_url"]),
                                ollama_num_ctx=int(ai_cfg["ollama_num_ctx"]),
                                on_start=lambda proc: run_registry.attach_proc(sid, proc),
                                on_event=_on_stream_event,
                                on_usage=usage_tracker.record_claude,
                                on_tokens=_record_tokens,
                                on_rate_limit=lambda msg: model_scanner.record_rate_limit(
                                    provider, model=req.model_name or "", reason=msg
                                ),
                                cancel_event=active_run.cancel_event,
                                live_input=active_run.live,
                            )
                            model_scanner.clear_rate_limit(provider, model=req.model_name or "")
                        finally:  # a turn that failed half way has still changed files
                            if (native := conversations.get(req.session_uid, "")) != known:
                                session_store.set_native_session(sid, provider, native)
                            if before is not None and (
                                done := chat_changes.record(workspace_path, before, turn_locks)
                            ):
                                changes.append(done)
                                if is_main and not proj.protect_main_branch:
                                    direct_runs[proj.name] = str(done["change_id"])
                            if main_watch is not None:
                                agent_context.unwatch_main(main_watch)
                                leaked_main = agent_context.revert_main_leaks(
                                    proj.path,
                                    main_watch.before,
                                    main_watch.head,
                                    proj.path / put_back,
                                )
                    if leaked_main:
                        reply += agent_context.format_main_leak_warning(leaked_main, put_back)
                except (AgentError, ValueError, OSError) as exc:
                    turn_failed = True
                    reply = f"⚠️ {exc}"
                except Exception as exc:  # a bug must still end the turn with a message
                    logger.exception("Chat turn %s failed", run_id)
                    turn_failed = True
                    reply = f"⚠️ {_unexpected_error(req.provider, exc)}"
        finally:
            agent_context.unwatch_main(main_watch)
            agent_context.unwatch_main(turn_watch)
            run_registry.unregister(sid, run_id)
            workspace_pins.unpin(run_id)
        if not turn_failed and not str(reply or "").strip():
            turn_failed = True
            reply = f"⚠️ {req.provider} returned an empty reply. Send the message again."
        if not turn_failed and not compacting:
            with contextlib.suppress(OSError):
                handoff_compiler.append_turn(
                    proj.path,
                    log_wid,
                    role="user",
                    content=req.prompt,
                    provider=req.provider,
                    popup=req.popup,
                )
                for steered in active_run.steered:
                    handoff_compiler.append_turn(
                        proj.path,
                        log_wid,
                        role="user",
                        content=steered,
                        provider=req.provider,
                        popup=req.popup,
                    )
                handoff_compiler.append_turn(
                    proj.path,
                    log_wid,
                    role="assistant",
                    content=reply,
                    provider=req.provider,
                    model=req.model_name or "",
                    popup=req.popup,
                )
        stored_attachments: list[dict[str, Any]] = list(changes)
        if process_steps:
            stored_attachments.append(
                {
                    "kind": "process_steps",
                    "steps": [
                        {
                            k: s[k]
                            for k in ("label", "status", "paths", "error", "diffs")
                            if s.get(k)
                        }
                        | {"label": s["label"], "status": s["status"]}
                        for s in process_steps[:40]
                    ],
                }
            )
        full_thinking = "".join(thinking_parts).strip()
        if full_thinking:
            stored_attachments.append({"kind": "thinking", "text": full_thinking[:12_000]})
        session_store.add_message(
            sid,
            "assistant",
            reply,
            attachments=stored_attachments,
            repo_path=proj.path,
            provider=req.provider,
            model_name=req.model_name or "",
        )
        await bus.publish(
            SyncEvent(
                event_type="remote_sync_turn",
                project=proj.name,
                message=f"[{req.provider}] replied",
                payload={
                    "session_id": sid,
                    "session_uid": req.session_uid,
                    "run_id": run_id,
                    "worktree_id": wid,
                    "branch": resolution.branch,
                    "worktree_name": resolution.worktree_name,
                    "provider": req.provider,
                    "model_name": req.model_name or "",
                    "stopped": active_run.stopped,
                    "popup": req.popup,
                    "error": reply if turn_failed else "",
                    "leaked_main_reverted": leaked_main,
                    "changed": [f["path"] for c in changes for f in c["files"]],
                },
            )
        )
        return not turn_failed and not active_run.stopped

    def _skill_context(proj: ProjectConfig, req: RemoteDispatchRequest) -> dict[str, Any]:
        """Resolve the skills attached to a message before anything starts; refuse unknown ones."""
        from leafgit.skill_auto import auto_skills
        from leafgit.skills_manager import SkillsManager

        manager = SkillsManager.at(proj.path, req.worktree_id)
        wanted: list[tuple[str, str]] = [(s.id, s.mode) for s in req.skills]
        try:
            if req.skill_auto and load_ai_settings(effective_cfg_dir)["skill_auto"]:
                picked = auto_skills(
                    manager,
                    req.prompt,
                    proj.main_tex,
                    worktree=req.worktree_id or "",
                    attached=[manager.find_skill(name).id for name, _ in wanted],
                    review_attached=any(r.kind == "review" for r in req.refs),
                    provider=req.provider,
                )
                wanted += [(p["id"], "auto") for p in picked]
            ctx = manager.turn_context(wanted)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=f"Unknown skill: {exc}") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        local = req.provider.strip().lower() == "ollama"
        ctx["warnings"] = (
            [
                f"{len(ctx['skills'])} skills attached to a local model: expect a slower first "
                "token and less room for the paper. Keep it to 2."
            ]
            if local and len(ctx["skills"]) > 2
            else []
        )
        return ctx

    async def _announce_skills(proj: ProjectConfig, ctx: dict[str, Any]) -> None:
        if not ctx["skills"]:
            return
        payload = {
            "event": "skill_injected",
            "skills": ctx["skills"],
            "modes": ctx["modes"],
            "estimated_tokens": ctx["estimated_tokens"],
        }
        await bus.publish(
            SyncEvent(
                event_type="skill_injected",
                project=proj.name,
                message=f"Injected {len(ctx['skills'])} skill(s): {', '.join(ctx['skills'])}",
                payload=payload,
            )
        )

    def _ref_context(
        proj: ProjectConfig, req: RemoteDispatchRequest, workspace: Path | None = None
    ) -> dict[str, Any]:
        """Read the review items and tickets attached to a message, from the files as they are now.

        Unknown ids are not sent: they come back as warnings for the author.
        """
        from leafgit.chat_refs import resolve_refs
        from leafgit.worktree_manager import WorktreeError, resolve_workspace_path

        if workspace is None:
            try:
                workspace = resolve_workspace_path(proj.path, req.worktree_id)[0]
            except WorktreeError:
                workspace = Path(proj.path)
        ctx = resolve_refs(workspace, [(r.kind, r.id) for r in req.refs], Path(proj.path))
        ctx["warnings"] = [f"Not found, not sent: {ident}" for ident in ctx["missing"]]
        if ctx["block"] and ctx["missing"]:
            ctx["block"] = ctx["block"].replace(
                "\n\n[End of attached references]",
                f"\n\nNot found when this turn started: {', '.join(ctx['missing'])}."
                "\n\n[End of attached references]",
            )
        return ctx

    async def _announce_refs(proj: ProjectConfig, ctx: dict[str, Any]) -> None:
        if not ctx["attached"]:
            return
        names = [r["id"] for r in ctx["attached"]]
        await bus.publish(
            SyncEvent(
                event_type="refs_attached",
                project=proj.name,
                message=f"Attached {len(names)} reference(s): {', '.join(names)}",
                payload={
                    "event": "refs_attached",
                    "refs": ctx["attached"],
                    "estimated_tokens": ctx["estimated_tokens"],
                },
            )
        )

    def _remember_mcp_url(request: Request) -> str:
        port = (request.scope.get("server") or ("127.0.0.1", 8765))[1]
        mcp_state["url"] = f"http://127.0.0.1:{port}/mcp"
        return mcp_state["url"]

    def _session_held(provider: str, chat_uid: str) -> str:
        """Why the chat must wait for its terminal, or ''; one that only sits there is closed."""
        why = holds_session(pty_manager, provider, chat_uid)
        return "" if why and release_idle(pty_manager, provider, chat_uid) else why

    def _launch_turn(
        proj: ProjectConfig, req: RemoteDispatchRequest, sid: int, mcp_url: str, skill_block: str
    ) -> None:
        turn_counts[sid] = turn_counts.get(sid, 0) + 1
        _start_agent_turn(
            _guarded_chat_turn(
                proj,
                req,
                sid,
                _chat_turn(proj, req, sid, mcp_url=mcp_url, skill_block=skill_block),
            )
        )

    def _queued_refs(proj: ProjectConfig, item: dict[str, Any]) -> dict[str, Any]:
        """The review items and tickets a queued message carries, read now."""
        return _ref_context(
            proj,
            RemoteDispatchRequest(
                prompt="",
                worktree_id=item["worktree_id"],
                refs=[ChatRef(**r) for r in item["refs"]],
            ),
        )

    def _queued_label(item: dict[str, Any]) -> str:
        """The chips of a queued message, as the chat shows them in front of its text."""
        icons = {"review": "💬", "ticket": "🎫"}
        label = "  ".join(f"{icons[r['kind']]} {r['id']}" for r in item["refs"])
        return f"{label}\n" if label else ""

    def _absolute_attachments(proj: ProjectConfig, text: str) -> str:
        """The attached files named by their full path: a turn in a worktree has no copy."""

        def full(match: re.Match[str]) -> str:
            path = str(proj.path.resolve() / match[1])
            return f'@"{path}"' if " " in path else f"@{path}"

        return re.sub(rf"@({re.escape(ATTACHMENTS_DIR)}/[\w.-]+)", full, text)

    def _queued_text(item: dict[str, Any]) -> str:
        """What the agent is told for a queued message: its text and the attached files."""
        refs = [f"@{a['rel_path']}" for a in item["attachments"] if a.get("rel_path")]
        return " ".join([item["prompt"] or "See the attached files.", *refs])

    async def _publish_queue(proj: ProjectConfig, sid: int, **extra: Any) -> None:
        queue = await asyncio.to_thread(chat_queue.list, sid)
        await bus.publish(
            SyncEvent(
                event_type="chat_queue",
                project=proj.name,
                message="Chat queue changed",
                payload={"session_id": sid, "queue": queue, **extra},
            )
        )

    async def _start_queued(proj: ProjectConfig, sid: int, item: dict[str, Any]) -> bool:
        """Start a queued message as the chat's next turn. It leaves the queue only then: what
        fails on the way, or a server that is killed, takes no message with it.
        The caller holds `_queue_turn(sid)`."""
        detail = session_store.get_session_detail(sid)
        if detail is None:
            await asyncio.to_thread(chat_queue.remove, sid, item["id"])  # the chat was deleted
            return False
        provider = str(item["provider"] or "claude")
        req = RemoteDispatchRequest(
            provider=provider,
            session_uid=detail["session"]["session_uid"],
            model_name=item["model_name"],
            prompt=_queued_text(item),
            run=True,
            session_id=sid,
            effort=item["effort"],
            permission=item["permission"],
            worktree_id=item["worktree_id"],
            pending_handoff=bool(item["pending_handoff"]),
            skills=[SkillRef(**sk) for sk in item["skills"]],
            refs=[ChatRef(**r) for r in item["refs"]],
            skill_auto=bool(item.get("skill_auto")),  # chosen now: the paper may have moved on
        )
        native = "agy" if provider == "antigravity" else provider
        held = await asyncio.to_thread(_session_held, native, req.session_uid)
        try:
            skill_ctx = _skill_context(proj, req)
        except HTTPException as exc:
            held = held or f"A skill of this message is not available: {exc.detail}"
        waiting = await asyncio.to_thread(chat_queue.get, sid, item["id"])
        if _turn_active(sid) or waiting is None:
            await _publish_queue(proj, sid)
            return False  # another tab was faster
        if held:
            await _publish_queue(proj, sid, error=held)
            return False
        await asyncio.to_thread(
            session_store.update_session_model, sid, native, req.model_name, repo_path=proj.path
        )
        msg = await asyncio.to_thread(
            session_store.add_message,
            sid,
            "user",
            _queued_label(item) + (item["prompt"] or "(Attached files)"),
            attachments=item["attachments"],
            repo_path=proj.path,
        )
        _launch_turn(
            proj, req, sid, mcp_state["url"] or "http://127.0.0.1:8765/mcp", skill_ctx["block"]
        )
        # Not in a thread: nothing may see, or stop, a turn whose message still waits to run.
        chat_queue.remove(sid, item["id"])
        await _publish_queue(proj, sid, started=item["id"], message_id=msg.id, provider=native)
        await _announce_skills(proj, skill_ctx)
        await _announce_refs(proj, _queued_refs(proj, item))
        return True

    @contextlib.contextmanager
    def _starting(sid: int) -> Iterator[None]:
        starting[sid] += 1
        try:
            yield
        finally:
            starting[sid] -= 1

    def _queue_turn(sid: int) -> asyncio.Lock:
        """One change of a chat's queue at a time, in the order asked: the file is written in a
        thread, for another process may hold it, and the server must go on meanwhile."""
        return queue_locks.setdefault(sid, asyncio.Lock())

    async def _run_next_queued(proj: ProjectConfig, sid: int, ended_well: bool) -> None:
        """After a turn: a Steer that stopped it goes first, else the next queued message."""
        with _starting(sid):
            async with _queue_turn(sid):
                if _turn_active(sid):  # another turn began meanwhile: this is its end's to do
                    return
                if not (restarting.pop(sid, 0) or ended_well):
                    return
                item = await asyncio.to_thread(chat_queue.first, sid)
                if item is not None:
                    await _start_queued(proj, sid, item)

    def _queue_session(session_id: int) -> ProjectConfig:
        if session_store.get_session_detail(session_id) is None:
            raise HTTPException(status_code=404, detail=f"Session {session_id} not found.")
        proj: ProjectConfig = _active_project()
        return proj

    @fastapi_app.get("/api/agent/sessions/{session_id}/queue")
    def list_chat_queue(session_id: int) -> dict[str, Any]:
        _queue_session(session_id)
        return {
            "queue": chat_queue.list(session_id),
            "running": _turn_active(session_id) or starting[session_id] > 0,
        }

    @fastapi_app.post("/api/agent/sessions/{session_id}/queue", status_code=201)
    async def add_chat_queue(
        session_id: int, req: ChatQueueRequest, request: Request
    ) -> dict[str, Any]:
        proj = _queue_session(session_id)
        _skill_context(
            proj,
            RemoteDispatchRequest(
                provider=req.provider,
                prompt=req.prompt,
                skills=req.skills,
                worktree_id=req.worktree_id,
            ),
        )  # an unknown skill is refused now, not when its turn starts
        _remember_mcp_url(request)
        async with _queue_turn(session_id):
            try:
                item = await asyncio.to_thread(chat_queue.add, session_id, req.model_dump())
            except QueueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            started = False
            if not _turn_active(session_id):  # the turn ended meanwhile: nothing else would run it
                first = await asyncio.to_thread(chat_queue.first, session_id) or item
                with _starting(session_id):
                    started = await _start_queued(proj, session_id, first)
            else:
                await _publish_queue(proj, session_id)
            return {
                "item": item,
                "queue": await asyncio.to_thread(chat_queue.list, session_id),
                "started": started,
            }

    @fastapi_app.patch("/api/agent/sessions/{session_id}/queue/{item_id}")
    async def edit_chat_queue(session_id: int, item_id: str, req: ChatQueuePatch) -> dict[str, Any]:
        proj = _queue_session(session_id)
        async with _queue_turn(session_id):
            try:
                item = await asyncio.to_thread(
                    chat_queue.update, session_id, item_id, prompt=req.prompt, position=req.position
                )
            except QueueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            if item is None:
                raise HTTPException(status_code=404, detail="That message is not in the queue.")
            await _publish_queue(proj, session_id)
            return {"item": item, "queue": await asyncio.to_thread(chat_queue.list, session_id)}

    @fastapi_app.delete("/api/agent/sessions/{session_id}/queue/{item_id}")
    async def remove_chat_queue(session_id: int, item_id: str) -> dict[str, Any]:
        proj = _queue_session(session_id)
        async with _queue_turn(session_id):
            if await asyncio.to_thread(chat_queue.remove, session_id, item_id) is None:
                raise HTTPException(status_code=404, detail="That message is not in the queue.")
            await _publish_queue(proj, session_id)
            return {"queue": await asyncio.to_thread(chat_queue.list, session_id)}

    @fastapi_app.post("/api/agent/sessions/{session_id}/queue/{item_id}/steer")
    async def steer_chat_queue(session_id: int, item_id: str, request: Request) -> dict[str, Any]:
        """Give a queued message to the running turn now.

        Claude takes it as a line on stdin (``mode`` ``live``). The other agents cannot: the turn
        is stopped, its partial reply kept, and the message is the next turn (``restart``). When
        the turn can no longer take it the message stays queued (``status`` ``queued``)."""
        from leafgit.agent_runner import is_compact

        proj = _queue_session(session_id)
        async with _queue_turn(session_id):
            item = await asyncio.to_thread(chat_queue.get, session_id, item_id)
            if item is None:
                raise HTTPException(status_code=404, detail="That message is not in the queue.")
            _remember_mcp_url(request)
            mode = (
                "live"
                if str(item["provider"] or "claude").strip().lower() == "claude"
                else "restart"
            )
            if not _turn_active(session_id) and restarting.get(session_id):
                # The turn an earlier Steer stopped has just ended: that Steer goes first.
                await asyncio.to_thread(
                    chat_queue.update, session_id, item_id, position=restarting[session_id]
                )
                restarting[session_id] += 1
                await _publish_queue(proj, session_id, steered=item_id)
                return {"status": "steered", "mode": "restart"}
            if not _turn_active(session_id):  # nothing to steer: it is simply the next turn
                with _starting(session_id):
                    started = await _start_queued(proj, session_id, item)
                return {"status": "started" if started else "queued", "mode": mode}
            if is_compact(str(item["provider"] or "claude"), item["prompt"]):
                return {"status": "queued", "mode": mode}  # a command of its own, after this turn
            text = _absolute_attachments(proj, _queued_text(item))
            outcome = run_registry.steer(
                session_id,
                "\n\n".join(b for b in (_queued_refs(proj, item)["block"], text) if b),
            )
            if outcome == "restart":
                # Behind the Steers before it: each becomes a turn, in their order.
                await asyncio.to_thread(
                    chat_queue.update, session_id, item_id, position=restarting.get(session_id, 0)
                )
                restarting[session_id] = restarting.get(session_id, 0) + 1
                run_registry.stop(session_id)
                await _publish_queue(proj, session_id, steered=item_id)
                return {"status": "steered", "mode": "restart"}
            if outcome == "live":
                chat_queue.remove(session_id, item_id)  # at once, as in `_start_queued`
                msg = await asyncio.to_thread(
                    session_store.add_message,
                    session_id,
                    "user",
                    _queued_label(item) + (item["prompt"] or "(Attached files)"),
                    attachments=item["attachments"],
                    repo_path=proj.path,
                )
                await _publish_queue(proj, session_id, steered=item_id, message_id=msg.id)
                return {"status": "steered", "mode": "live"}
            return {
                "status": "queued",
                "mode": mode,
            }  # stdin is closed or the turn is just starting

    @fastapi_app.post("/api/remote-sync/dispatch")
    async def remote_sync_dispatch(req: RemoteDispatchRequest, request: Request) -> dict[str, Any]:
        from leafgit.remote_bridge import enqueue_outbound_prompt

        proj = _active_project()
        skill_ctx = _skill_context(proj, req)
        ref_ctx = _ref_context(proj, req)
        skill_ctx["warnings"] = [*skill_ctx["warnings"], *ref_ctx["warnings"]]
        if req.run:
            detail = None
            if req.session_id is not None:
                detail = session_store.get_session_detail(req.session_id)
            if req.session_id is None or detail is None:
                raise HTTPException(status_code=404, detail="Chat session not found.")
            # One chat, one native session: its own id, whatever the page sent.
            req.session_uid = detail["session"]["session_uid"]
            provider = "agy" if req.provider == "antigravity" else req.provider
            if held := await asyncio.to_thread(_session_held, provider, req.session_uid):
                raise HTTPException(status_code=409, detail=held)
            # Persist active provider/model synchronously before starting turn so UI refreshes
            # never revert #activeChatModelId back to Turn 1's stale model.
            session_store.update_session_model(
                req.session_id, provider, req.model_name, repo_path=proj.path
            )
            _launch_turn(proj, req, req.session_id, _remember_mcp_url(request), skill_ctx["block"])
            await _announce_skills(proj, skill_ctx)
            await _announce_refs(proj, ref_ctx)
            return {
                "project": proj.name,
                "running": True,
                "refs": ref_ctx["attached"],
                "skills": skill_ctx["skills"],
                "warnings": skill_ctx["warnings"],
            }
        entry = enqueue_outbound_prompt(
            repo_path=proj.path,
            provider=req.provider,
            prompt="\n\n".join(b for b in (skill_ctx["block"], ref_ctx["block"], req.prompt) if b),
            session_uid=req.session_uid,
            model_name=req.model_name,
        )
        await bus.publish(
            SyncEvent(
                event_type="remote_prompt_dispatched",
                project=proj.name,
                message=f"[{entry['provider']}] Prompt dispatched to native engine",
                payload=entry,
            )
        )
        await _announce_skills(proj, skill_ctx)
        await _announce_refs(proj, ref_ctx)
        return {
            "project": proj.name,
            "queued": entry,
            "refs": ref_ctx["attached"],
            "skills": skill_ctx["skills"],
            "warnings": skill_ctx["warnings"],
        }

    @fastapi_app.get("/api/remote-sync/pending")
    def remote_sync_pending(provider: str | None = Query(None), repo: str = "") -> dict[str, Any]:
        from leafgit.remote_bridge import pop_pending_prompts

        proj = _project_of(repo)
        prompts = pop_pending_prompts(proj.path, provider=provider)
        return {"project": proj.name, "count": len(prompts), "prompts": prompts}

    @fastapi_app.post("/api/ide/resolve-selection")
    def ide_resolve_selection(req: ResolveSelectionRequest) -> dict[str, Any]:
        from leafgit.synctex_mapper import resolve_pdf_selection

        proj = _active_project()
        resolved = resolve_pdf_selection(
            project_dir=_workspace_root(proj),
            main_tex=proj.main_tex,
            page=req.page,
            x_pt=req.x_pt,
            y_pt=req.y_pt,
            selected_text=req.selected_text,
            word=req.word,
        )
        return {"project": proj.name, **resolved.model_dump()}

    async def _edit_turn(proj: ProjectConfig, edit_id: str, session_id: int) -> None:
        from leafgit.agent_runner import AgentError, edit_prompt, parse_edit_reply, run_agent
        from leafgit.scoped_edit import ScopedEditStore

        store = ScopedEditStore(proj.path)
        event = "scoped_edit_ready"
        try:
            context = store.get_task_with_context(edit_id, context_lines=20)
            ai_cfg = load_ai_settings(effective_cfg_dir)
            reply = await asyncio.to_thread(
                run_agent,
                context["provider"],
                edit_prompt(context, proj.language),
                proj.path / context["workspace"],
                model=context["model"] or None,
                mode="text",
                ollama_url=str(ai_cfg["ollama_url"]),
                ollama_num_ctx=int(ai_cfg["ollama_num_ctx"]),
            )
            replacement, note = parse_edit_reply(reply)
            current = store.get_task(edit_id)
            if current is None or current.status != "pending":
                return  # rejected or replaced while the agent was working
            file_locks.refuse_if_locked(_registry().get_project(proj.name), current.file_path)
            if replacement is None or replacement == current.original_latex:
                task = store.record_reply(edit_id, explanation=note or "No change needed.")
                event = "scoped_edit_answered"
            else:
                task = store.submit_proposal(edit_id, replacement, note)
            said = note or "Proposed a change."
        except Exception as exc:  # an edit never stays "pending" for good
            known = isinstance(exc, AgentError | OSError | KeyError | ValueError)
            if not known:
                logger.exception("Scoped edit %s failed", edit_id)
            problem = str(exc)
            try:
                task = store.record_reply(edit_id, error=problem)
            except KeyError:
                return
            event, said = "scoped_edit_failed", f"⚠️ {problem}"
        session_store.add_message(session_id, "assistant", said, repo_path=proj.path)
        await bus.publish(
            SyncEvent(
                event_type=event,
                project=proj.name,
                message=f"Scoped edit {edit_id}: {event.removeprefix('scoped_edit_')}",
                payload=task.model_dump(),
            )
        )

    @fastapi_app.post("/api/chat/changes/{change_id}/undo")
    def undo_chat_change(change_id: str) -> dict[str, Any]:
        from leafgit import chat_changes

        roots = _change_roots(_active_project())
        last_missing: KeyError | None = None
        for root in roots:
            try:
                return chat_changes.undo(root, change_id)
            except KeyError as exc:
                last_missing = exc
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
        raise HTTPException(
            status_code=404, detail=str(last_missing.args[0]) if last_missing else change_id
        )

    @fastapi_app.get("/api/memory")
    def agent_memory() -> dict[str, Any]:
        from leafgit.memory_view import overview

        proj = _active_project()
        return {"project": proj.name, **overview(proj.path)}

    @fastapi_app.post("/api/ide/scoped-edit/request")
    async def ide_scoped_edit_request(req: ScopedEditCreateRequest) -> dict[str, Any]:
        from leafgit.remote_bridge import enqueue_outbound_prompt
        from leafgit.scoped_edit import ScopedEditStore

        proj = _active_project()
        store = ScopedEditStore(proj.path)

        # Mirror into active Tab 5 session (or create one) so IDE inline edit stays synced
        target_sid = req.session_id
        session_uid = ""
        if target_sid is not None:
            detail = session_store.get_session_detail(target_sid)
            if detail:
                session_uid = detail["session"].get("session_uid", "")
            else:
                target_sid = None
        if target_sid is None:
            existing = session_store.list_sessions(project=proj.name, limit=1)
            if existing:
                target_sid = existing[0].id
                session_uid = existing[0].session_uid
            else:
                created = session_store.log_session(
                    project=proj.name,
                    agent_name=req.provider,
                    session_title=f"Inline Edit · {req.file_path}",
                    user_intent="",
                    agent_response_summary="",
                    status="live",
                    repo_path=proj.path,
                )
                target_sid = created.id
                session_uid = created.session_uid

        _locked_409(proj, req.file_path)
        workspace = _workspace_root(proj)
        try:
            task = store.create_task(
                workspace="" if workspace == proj.path else str(workspace.relative_to(proj.path)),
                model=req.model,
                project=proj.name,
                file_path=req.file_path,
                start_line=req.start_line,
                end_line=req.end_line,
                instruction=req.instruction,
                provider=req.provider,
                session_uid=session_uid,
                auto_apply=req.auto_apply,
                previous_edit_id=req.previous_edit_id,
            )
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        scoped_prompt = (
            f"[Scoped Edit {task.edit_id} | Skill: skills/scoped_inline_edit.md]\n"
            f"Locked span: {task.file_path}:L{task.start_line}-L{task.end_line}\n"
            f"Instruction: {task.instruction}\n"
            f"Call get_scoped_edit_task('{task.edit_id}') and submit ONLY via "
            f"apply_scoped_edit('{task.edit_id}', replacement_latex)."
        )
        if req.run_agent:  # the chat keeps what the author asked, not the instructions to an agent
            shown = f"✨ {task.file_path} L{task.start_line}-L{task.end_line}: {task.instruction}"
        else:
            shown = scoped_prompt
        session_store.add_message(target_sid, "user", shown, repo_path=proj.path)

        forwarded_pty = False
        if req.run_agent:
            _start_agent_turn(_edit_turn(proj, task.edit_id, target_sid))
        elif req.pty_session_id:
            pty_sess = pty_manager.get(req.pty_session_id)
            if pty_sess and pty_sess.alive:
                pty_sess.write(scoped_prompt.replace("\n", " ") + "\r")
                forwarded_pty = True
        if not forwarded_pty and not req.run_agent:
            enqueue_outbound_prompt(
                repo_path=proj.path,
                provider=req.provider,
                prompt=scoped_prompt,
                session_uid=session_uid,
            )

        await bus.publish(
            SyncEvent(
                event_type="scoped_edit_requested",
                project=proj.name,
                message=(
                    f"[{req.provider}] Scoped edit {task.edit_id} "
                    f"({task.file_path}:L{task.start_line}-L{task.end_line})"
                ),
                payload={**task.model_dump(), "session_id": target_sid},
            )
        )
        return {
            "project": proj.name,
            "session_id": target_sid,
            "forwarded_to_pty": forwarded_pty,
            "task": task.model_dump(),
        }

    @fastapi_app.get("/api/ide/scoped-edit/{edit_id}")
    def ide_scoped_edit_get(edit_id: str) -> dict[str, Any]:
        from leafgit.scoped_edit import ScopedEditStore

        proj = _active_project()
        task = ScopedEditStore(proj.path).get_task(edit_id)
        if task is None:
            raise HTTPException(status_code=404, detail=f"Scoped edit '{edit_id}' not found.")
        return {"project": proj.name, "task": task.model_dump()}

    @fastapi_app.post("/api/ide/scoped-edit/{edit_id}/propose")
    async def ide_scoped_edit_propose(
        edit_id: str, req: ScopedEditProposalRequest
    ) -> dict[str, Any]:
        from leafgit.scoped_edit import ScopedEditStore

        proj = _active_project()
        found = ScopedEditStore(proj.path).get_task(edit_id)
        if found is not None:
            _locked_409(proj, found.file_path)
        try:
            task = ScopedEditStore(proj.path).submit_proposal(
                edit_id=edit_id,
                replacement_latex=req.replacement_latex,
                explanation=req.explanation,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        await bus.publish(
            SyncEvent(
                event_type="scoped_edit_ready",
                project=proj.name,
                message=f"Scoped edit {task.edit_id} ready ({task.file_path})",
                payload=task.model_dump(),
            )
        )
        return {"project": proj.name, "task": task.model_dump()}

    @fastapi_app.post("/api/ide/scoped-edit/{edit_id}/accept")
    def ide_scoped_edit_accept(edit_id: str, req: ScopedEditAcceptRequest) -> dict[str, Any]:
        from leafgit.scoped_edit import ScopedEditStore

        proj = _active_project()
        found = ScopedEditStore(proj.path).get_task(edit_id)
        if found is not None:
            _locked_409(proj, found.file_path)
        try:
            task = ScopedEditStore(proj.path).accept_task(edit_id)
        except (KeyError, FileNotFoundError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        compile_res: dict[str, Any] | None = None
        if req.recompile:
            comp = LatexCompiler().compile(
                proj.path / task.workspace,
                main_tex=proj.main_tex,
                engine=proj.engine,
                highlight=proj.highlight_links,
            )
            compile_res = comp.model_dump()
        bus.publish_sync(
            SyncEvent(
                event_type="scoped_edit_accepted",
                project=proj.name,
                message=f"Applied scoped edit {task.edit_id} to {task.file_path}",
                payload=task.model_dump(),
            )
        )
        return {"project": proj.name, "task": task.model_dump(), "compile": compile_res}

    @fastapi_app.post("/api/ide/scoped-edit/{edit_id}/reject")
    async def ide_scoped_edit_reject(edit_id: str) -> dict[str, Any]:
        from leafgit.scoped_edit import ScopedEditStore

        proj = _active_project()
        try:
            task = ScopedEditStore(proj.path).reject_task(edit_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        await bus.publish(
            SyncEvent(
                event_type="scoped_edit_rejected",
                project=proj.name,
                message=f"Rejected scoped edit {task.edit_id}",
                payload=task.model_dump(),
            )
        )
        return {"project": proj.name, "task": task.model_dump()}

    @fastapi_app.get("/api/ide/diff")
    def ide_live_diff(path: str = Query(...)) -> dict[str, Any]:
        from leafgit.diff_hunks import compute_minor_hunks

        proj = _active_project()
        try:
            res = compute_minor_hunks(_workspace_root(proj), path)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"project": proj.name, **res}

    @fastapi_app.post("/api/ide/diff/revert-hunk")
    def ide_revert_hunk(req: RevertHunkRequest) -> dict[str, Any]:
        from leafgit.diff_hunks import revert_single_hunk

        proj = _active_project()
        try:
            res = revert_single_hunk(_workspace_root(proj), req.path, req.hunk_id)
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"project": proj.name, **res}

    @fastapi_app.get("/api/auth/status")
    def auth_status_api() -> dict[str, Any]:
        from leafgit.auth_manager import AuthManager

        return AuthManager(config_dir=config_dir).get_status()

    @fastapi_app.delete("/api/auth/github")
    def auth_github_clear_api() -> dict[str, Any]:
        from leafgit.auth_manager import AuthManager

        return {"github": AuthManager(config_dir=config_dir).clear_github_auth()}

    @fastapi_app.post("/api/auth/overleaf")
    def auth_overleaf_save_api(req: OverleafLoginRequest) -> dict[str, Any]:
        from leafgit.auth_manager import AuthManager

        try:
            res = AuthManager(config_dir=config_dir).save_overleaf_auth(cookie=req.cookie)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"overleaf": res}

    @fastapi_app.get("/api/host/status")
    def host_status_api() -> dict[str, bool]:
        from leafgit.desktop import Desktop

        return {"bridge": Desktop(config_dir).available}

    @fastapi_app.post("/api/auth/browser-login", status_code=202)
    def browser_login_api(req: BrowserLoginRequest) -> dict[str, Any]:
        from leafgit.desktop import Desktop, DesktopError

        try:
            Desktop(config_dir).start_login(req.provider)
        except DesktopError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return {"provider": req.provider, "state": "pending"}

    @fastapi_app.get("/api/auth/browser-login/{provider}")
    def browser_login_status_api(provider: LoginProvider) -> dict[str, Any]:
        from leafgit.desktop import Desktop

        return {"provider": provider, **Desktop(config_dir).status(f"login-{provider}")}

    @fastapi_app.get("/api/host/folders")
    def folders_api(path: str = "", files: Literal["", "pdf"] = "") -> dict[str, Any]:
        from leafgit.desktop import DesktopError, list_folders

        try:
            return list_folders(path, f".{files}" if files else "")
        except DesktopError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @fastapi_app.post("/api/host/open-project", status_code=202)
    def open_project_api(req: OpenProjectRequest) -> dict[str, str]:
        from leafgit.desktop import Desktop, DesktopError

        try:
            Desktop(config_dir).open_project(req.path, req.name, req.overleaf_id)
        except DesktopError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return {"state": "pending"}

    @fastapi_app.get("/api/host/open-project")
    def open_project_status_api() -> dict[str, Any]:
        from leafgit.desktop import Desktop

        return Desktop(config_dir).status("open-project")

    @fastapi_app.get("/api/system/update")
    def update_status_api() -> dict[str, Any]:
        from leafgit import __version__, platforms, updates
        from leafgit.desktop import Desktop
        from leafgit.server import is_installed

        desktop = Desktop(config_dir)
        managed = is_installed()  # false: a development checkout, updated with git
        outdated = desktop.status("version").get("installed") != __version__
        if managed and (outdated or desktop.age("version") > updates.CHECK_EVERY):
            threading.Thread(target=updates.check, args=(config_dir,), daemon=True).start()
        where = {
            "rpm": "In a terminal of the toolbox (dnf asks for its password):",
            "deb": "In a terminal (apt asks for your password):",
            "macos": "In Terminal (macOS asks for your password):",
        }[platforms.package_kind()]
        if platforms.package_kind() == "deb" and platforms.is_wsl():
            where = "In a Windows terminal or WSL window (apt asks for your WSL password):"
        return {
            "version": __version__,
            "managed": managed,
            "release": desktop.status("version"),
            "where": where,
        }

    @fastapi_app.post("/api/system/update/check")
    def update_check_api() -> dict[str, bool]:
        from leafgit import updates

        return {"available": updates.check(config_dir)}

    @fastapi_app.get("/api/system/info")
    def system_info_api() -> dict[str, Any]:
        from leafgit import sysinfo

        return sysinfo.collect(config_dir)

    @fastapi_app.get("/api/system/node")
    def node_config_api() -> dict[str, str | None]:
        return _registry().get_node_config()

    @fastapi_app.post("/api/system/node")
    def set_node_config_api(req: NodeConfigRequest) -> dict[str, str | None]:
        return _registry().set_node_config(req.device_name, req.node_role)

    @fastapi_app.post("/api/auth/test")
    def auth_test_api() -> dict[str, Any]:
        from leafgit.auth_manager import AuthManager

        return AuthManager(config_dir=config_dir).verify_connections()

    def _links(
        service: str, project: str | None, change: Callable[[ProjectRegistry, str], object]
    ) -> dict[str, Any]:
        """Apply `change` to a project's link, then report it with the choices."""
        from leafgit.links import LinkError, choices, current
        from leafgit.notebooklm_bridge import NotebookLMError

        proj = _chosen_project(project)
        reg = _registry()
        client = OverleafClient()
        try:
            change(reg, proj.name)
            found = choices(reg, service, client)
        except LinkError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (OverleafError, NotebookLMError) as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {
            "project": proj.name,
            "current": current(reg.get_project(proj.name))[service],
            "choices": found,
        }

    @fastapi_app.get("/api/links/{service}")
    def links_api(
        service: Literal["overleaf", "notebooklm"], project: str | None = None
    ) -> dict[str, Any]:
        return _links(service, project, lambda _reg, _name: None)

    @fastapi_app.post("/api/links/{service}")
    def link_api(
        service: Literal["overleaf", "notebooklm"], req: LinkRequest, project: str | None = None
    ) -> dict[str, Any]:
        from leafgit.links import link

        return _links(service, project, lambda r, name: link(r, name, service, req.remote_id))

    @fastapi_app.delete("/api/links/{service}/lock")
    def unlock_api(
        service: Literal["overleaf", "notebooklm"], project: str | None = None
    ) -> dict[str, Any]:
        from leafgit.links import unlock

        return _links(service, project, lambda reg, name: unlock(reg, name, service))

    @fastapi_app.get("/api/notebooklm/status")
    def notebooklm_status_api() -> dict[str, Any]:
        from leafgit.notebooklm_bridge import NotebookLMBridge

        proj = _active_project()
        return {"project": proj.name, **NotebookLMBridge(proj.path).status()}

    @fastapi_app.post("/api/notebooklm/bind")
    def notebooklm_bind_api(req: NotebookLMBindRequest) -> dict[str, Any]:
        from leafgit.links import LinkError, link
        from leafgit.notebooklm_bridge import NotebookLMBridge, NotebookLMError

        proj = _active_project()
        try:
            # The same rules as the picker: only the account's notebooks, then locked.
            link(_registry(), proj.name, "notebooklm", req.notebook_id)
        except LinkError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except NotebookLMError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {"project": proj.name, **NotebookLMBridge(proj.path).status()}

    @fastapi_app.post("/api/notebooklm/sync-sources")
    def notebooklm_sync_api(req: NotebookLMSyncRequest) -> dict[str, Any]:
        from leafgit.notebooklm_bridge import NotebookLMBridge

        proj = _active_project()
        try:
            res = NotebookLMBridge(proj.path).sync_sources(
                sources=req.sources,
                sync_bib_urls=req.sync_bib_urls,
                sync_materials=req.sync_materials,
                direction=req.direction,
                pull_to_bib=req.pull_to_bib,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        bus.publish_sync(
            SyncEvent(
                event_type="notebooklm_synced",
                project=proj.name,
                message=(
                    f"[notebooklm 2-way] {len(res['pulled'])} pulled, "
                    f"{len(res['added'])} pushed, {len(res['removed_remote'])} pruned"
                ),
                payload=res,
            )
        )
        return {"project": proj.name, **res}

    @fastapi_app.delete("/api/notebooklm/sources")
    def notebooklm_delete_source_api(
        source_key: str = Query(..., min_length=1),
        delete_remote: bool = Query(True),
    ) -> dict[str, Any]:
        from leafgit.notebooklm_bridge import NotebookLMBridge

        proj = _active_project()
        try:
            res = NotebookLMBridge(proj.path).delete_source(
                source_key=source_key, delete_remote=delete_remote
            )
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        bus.publish_sync(
            SyncEvent(
                event_type="notebooklm_synced",
                project=proj.name,
                message=f"[notebooklm] Deleted source: {source_key}",
                payload=res,
            )
        )
        return {"project": proj.name, **res}

    @fastapi_app.post("/api/notebooklm/query")
    def notebooklm_query_api(req: NotebookLMQueryRequest) -> dict[str, Any]:
        from leafgit.notebooklm_bridge import NotebookLMBridge, NotebookLMError

        proj = _active_project()
        try:
            res = NotebookLMBridge(proj.path).query(question=req.question, use_cache=req.use_cache)
        except (ValueError, NotebookLMError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        bus.publish_sync(
            SyncEvent(
                event_type="notebooklm_queried",
                project=proj.name,
                message=f"[notebooklm-py] Queried: {req.question[:60]}",
                payload=res.model_dump(),
            )
        )
        return {"project": proj.name, **res.model_dump()}

    @fastapi_app.post("/api/notebooklm/notes")
    def notebooklm_save_note_api(req: NotebookLMNoteRequest) -> dict[str, Any]:
        from leafgit.notebooklm_bridge import NotebookLMBridge

        proj = _active_project()
        try:
            note = NotebookLMBridge(proj.path).save_note(
                title=req.title, content=req.content, kind=req.kind
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        bus.publish_sync(
            SyncEvent(
                event_type="notebooklm_synced",
                project=proj.name,
                message=f"[notebooklm] Saved Studio Note: {note['title']}",
                payload=note,
            )
        )
        return {"project": proj.name, "note": note}

    @fastapi_app.delete("/api/notebooklm/notes/{note_id}")
    def notebooklm_delete_note_api(note_id: str) -> dict[str, Any]:
        from leafgit.notebooklm_bridge import NotebookLMBridge

        proj = _active_project()
        deleted = NotebookLMBridge(proj.path).delete_note(note_id)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Note '{note_id}' not found.")
        bus.publish_sync(
            SyncEvent(
                event_type="notebooklm_synced",
                project=proj.name,
                message=f"[notebooklm] Deleted Studio Note: {note_id}",
                payload={"note_id": note_id},
            )
        )
        return {"project": proj.name, "deleted": note_id}

    @fastapi_app.get("/api/git/worktrees")
    def git_worktrees_api() -> dict[str, Any]:
        proj = _active_project()
        gm = GitManager(_workspace_root(proj))
        wts = gm.list_worktrees()
        attention = sum(
            1 for w in wts if not w["is_current"] and w["freshness"] not in ("synced", "merged")
        )
        return {"project": proj.name, "worktrees": wts, "attention_count": attention}

    @fastapi_app.get("/api/git/file-freshness")
    def git_file_freshness_api(path: str = Query(..., min_length=1)) -> dict[str, Any]:
        proj = _active_project()
        return {"project": proj.name, **GitManager(_workspace_root(proj)).file_freshness(path)}

    @fastapi_app.get("/api/git/worktree-diff")
    def git_worktree_diff_api(
        branch: str = Query(..., min_length=1),
        path: str | None = Query(None),
    ) -> dict[str, Any]:
        from leafgit.worktree_merge import worktree_diff as live_wt_diff
        from leafgit.worktree_registry import WorktreeRegistry

        proj = _active_project()
        # If targeting a registered LeafGit worktree branch, include uncommitted + untracked edits!
        for rec in WorktreeRegistry(proj.path).list_records():
            if rec.branch == branch:
                live = live_wt_diff(proj.path, rec.worktree_id)
                if path:
                    diff_text = "\n".join(
                        f["patch"] for f in live["files"] if f["path"] == path and f["patch"]
                    )
                else:
                    diff_text = live["diff"]
                return {
                    "project": proj.name,
                    "branch": branch,
                    "path": path,
                    "diff": diff_text,
                    "files": [f for f in live["files"] if not path or f["path"] == path],
                }
        try:
            diff_text = GitManager(_workspace_root(proj)).worktree_diff(
                target_branch=branch, file_path=path
            )
        except GitError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        from leafgit.diff_parse import split_unified_diff

        return {
            "project": proj.name,
            "branch": branch,
            "path": path,
            "diff": diff_text,
            "files": split_unified_diff(diff_text),
        }

    @fastapi_app.post("/api/git/merge-branch")
    def git_merge_branch_api(req: GitMergeBranchRequest) -> dict[str, Any]:
        from leafgit.worktree_manager import WorktreeError
        from leafgit.worktree_merge import commit_worktree
        from leafgit.worktree_registry import WorktreeRegistry

        proj = _active_project()
        # Auto-snapshot uncommitted edits inside a registered LeafGit worktree before merging.
        for rec in WorktreeRegistry(proj.path).list_records():
            if rec.branch == req.branch:
                note = f"Worktree {rec.name}: commit changes before merge"
                try:
                    commit_worktree(proj.path, rec.worktree_id, note)
                except WorktreeError as exc:  # e.g. a conflict nobody settled yet
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
                break
        try:
            res = GitManager(proj.path).merge_branch(req.branch, req.local_resolutions)
        except GitError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not res["merged"]:
            return {"project": proj.name, **res}
        bus.publish_sync(
            SyncEvent(
                event_type="worktree_merged",
                project=proj.name,
                message=f"[worktree] Merged branch '{req.branch}' into the files; not committed",
                payload=res,
            )
        )
        return {"project": proj.name, **res}

    def _share_status(request: Request) -> dict[str, Any]:
        from leafgit.mesh_share import build_share_status

        return build_share_status(
            request.url.port or 8765, config_dir=config_dir, server_token=resolved_token or ""
        )

    @fastapi_app.get("/api/remote/share")
    def get_remote_share_api(request: Request) -> dict[str, Any]:
        return _share_status(request)

    @fastapi_app.post("/api/remote/share")
    def set_remote_share_api(req: ShareRequest, request: Request) -> dict[str, Any]:
        """Share with other networks than Tailscale and ZeroTier (a new token), or stop."""
        from leafgit.mesh_share import set_sharing

        if request.scope.get("leafgit_from") == "other":
            detail = "Change this on the computer that runs LeafGit."
            raise HTTPException(status_code=403, detail=detail)
        set_sharing(req.on, config_dir)
        return _share_status(request)

    @fastapi_app.get("/api/events")
    def get_events(limit: int = Query(50, ge=1, le=200)) -> dict[str, Any]:
        return {"events": [e.model_dump() for e in bus.recent_events(limit=limit)]}

    @fastapi_app.websocket("/ws/events")
    async def ws_events(websocket: WebSocket, token: str | None = Query(None)) -> None:
        import contextlib

        if not _websocket_allowed(websocket, token):
            await websocket.close(code=1008)
            return
        await websocket.accept()
        queue = bus.subscribe()

        async def _forward() -> None:
            while True:
                event = await queue.get()
                await websocket.send_json(event.model_dump())

        sender = asyncio.create_task(_forward())
        try:
            # Clients send nothing; receiving is how a disconnect gets noticed. Without it
            # the handler waits on the queue forever and blocks server shutdown.
            while (await websocket.receive())["type"] != "websocket.disconnect":
                pass
        finally:
            sender.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await sender
            bus.unsubscribe(queue)

    return fastapi_app


app = create_app(warm_scanner=True)
