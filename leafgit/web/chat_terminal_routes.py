"""`/api/chat-terminal/*`: a chat's interactive commands, run in its own CLI terminal.

The terminal resumes the chat's native session, so there is one conversation per chat, and while
it is open the chat does not write to that session (see `holds_session`).
"""

from __future__ import annotations

import shutil
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from leafgit import agent_context, file_locks
from leafgit import chat_terminal as term
from leafgit.agent_sessions import AgentSessionStore
from leafgit.agent_usage import claude_statusline_settings
from leafgit.remote_bridge import install_remote_command_and_hooks, remote_command_installed
from leafgit.web.pty_manager import ALLOWED_PTY_COMMANDS, PtyManager, PtySession
from leafgit.worktree_manager import WorktreeError, resolve_workspace_path

TYPE_PAUSE = 0.4  # a CLI reads text and Enter arriving together as a paste

NAMES = {
    "claude": "Claude Code",
    "agy": "Antigravity (agy)",
    "codex": "Codex",
    "gemini": "Google Gemini",
    "ollama": "Ollama (Local)",
}


class TerminalRunRequest(BaseModel):
    provider: str = "claude"
    command: str = ""  # a slash command with its arguments, or nothing: only open the terminal
    chat_id: int | None = None
    install: bool = False
    worktree_id: str | None = None


class TerminalLaunchRequest(BaseModel):
    provider: str = "claude"
    model: str = ""
    effort: str = ""
    permission: str = ""
    worktree_id: str | None = None
    session_id: str = ""


def _locked_rules(proj: Any, extra_roots: list[Path] | None = None) -> list[str]:
    """Claude `permissions.deny` rules for the files the author locked, in every workspace."""
    return file_locks.claude_deny_rules(proj, extra_roots)


def running_terminal(pty_manager: PtyManager, provider: str, chat_uid: str) -> PtySession | None:
    """The live CLI of this chat. Nothing else, a shell above all, is ever typed into."""
    session = pty_manager.get(term.terminal_id(provider, chat_uid))
    if session is None or session.command != provider or not session.alive or session.ended():
        return None
    return session


def holds_session(pty_manager: PtyManager, provider: str, chat_uid: str) -> str:
    """Why the chat must not write to the provider's session now, or ''."""
    if not chat_uid or running_terminal(pty_manager, provider, chat_uid) is None:
        return ""
    return (
        f"This chat's {NAMES.get(provider, provider)} session is open in the CLI Terminal. "
        "Type there, or close that terminal to continue in the chat."
    )


def release_idle(pty_manager: PtyManager, provider: str, chat_uid: str) -> bool:
    """Close this chat's terminal when nothing is lost by it, so the chat can go on: it waits at an
    empty input box, and no Remote Control hangs on it. Otherwise the author decides."""
    running = running_terminal(pty_manager, provider, chat_uid)
    screen = running.screen() if running else None
    if running is None or screen is None or not term.ready_for_command(screen):
        return False
    if term.read_screen(screen, running.screen(history=True) or "")[0] != "idle":
        return False
    pty_manager.kill(term.terminal_id(provider, chat_uid))
    return True


def _unavailable(provider: str, name: str) -> str:
    agent = NAMES[provider]
    if name == "/leafgit-remote":
        return (
            f"/leafgit-remote is set up by LeafGit for Claude Code only. In a {agent} session, "
            "ask the agent to call the LeafGit MCP tool bind_remote_session."
        )
    if name == "/remote-control":
        return (
            "Codex has no /remote-control and no web link for a session. In its CLI Terminal "
            "the command /rc manages remote control of its background server."
        )
    return f"{agent} has no {name} command."


def chat_terminal_router(
    active_project: Callable[[], Any],
    pty_manager: PtyManager,
    session_store: AgentSessionStore,
    chat_busy: Callable[[str], bool],
    config_dir: Path | None = None,
) -> APIRouter:
    router = APIRouter()

    def _chat(chat_id: int, project: str) -> dict[str, Any]:
        detail = session_store.get_session_detail(chat_id)
        if detail is None or detail["session"]["project"] != project:
            raise HTTPException(status_code=404, detail="This chat is not in the open project.")
        session: dict[str, Any] = detail["session"]
        return session

    def _connect(chat_id: int, url: str, proj: Any) -> None:
        if (_chat(chat_id, proj.name).get("remote_url") or "") != url:
            session_store.update_remote_url(chat_id, url, repo_path=proj.path)

    @router.post("/api/chat-terminal/run")
    def run(req: TerminalRunRequest, request: Request) -> dict[str, Any]:
        provider = "agy" if req.provider == "antigravity" else req.provider
        if provider not in term.COMMANDS:
            raise HTTPException(status_code=400, detail=f"Unknown agent: {req.provider!r}.")
        command = req.command.strip()
        if len(command) > 500 or not command.isprintable():
            raise HTTPException(status_code=400, detail="A command is one short line.")
        name = command.split(" ", 1)[0].lower()
        if name and name not in term.COMMANDS[provider]:
            return {"state": "unavailable", "message": _unavailable(provider, name)}
        proj = active_project()
        chat = None if req.chat_id is None else _chat(req.chat_id, proj.name)
        if shutil.which(provider) is None:
            detail = f"{NAMES[provider]} ({provider}) is not installed where LeafGit runs."
            raise HTTPException(status_code=400, detail=detail)
        if chat and chat_busy(chat["session_uid"]):
            raise HTTPException(
                status_code=409,
                detail="The chat is still working on this conversation. Try again after the reply.",
            )
        native = ""
        if chat:
            native = (
                term.session_id_of(chat["session_uid"])
                if provider == "claude"
                else session_store.native_session(chat["id"], provider)
            )
        if provider != "claude" and not native:
            return {
                "state": "needs_message",
                "message": f"Send one message in this chat to {NAMES[provider]} first. That "
                "creates the session the terminal then resumes.",
            }

        note = ""
        remote = name in ("/remote-control", "/leafgit-remote")
        if name == "/leafgit-remote" and not remote_command_installed(proj.path):
            if not req.install:
                return {
                    "state": "needs_install",
                    "message": "/leafgit-remote needs its command file and Claude Code hooks in "
                    "this paper (.claude/ and .paper_materials/). Install them?",
                }
            port = (request.scope.get("server") or ("", 8765))[1]
            install_remote_command_and_hooks(proj.path, leafgit_url=f"http://127.0.0.1:{port}")
            note = " The /leafgit-remote command and hooks are installed."
        if name in ("/clear",):
            note += " /clear starts a new native session; this chat keeps resuming the old one."

        if chat is None:
            chat = session_store.log_session(
                project=proj.name,
                agent_name=provider,
                session_title="Claude Remote Control" if remote else "CLI Terminal",
                user_intent="",
                agent_response_summary="",
                repo_path=proj.path,
            ).model_dump()
            native = term.session_id_of(chat["session_uid"])
        terminal = term.terminal_id(provider, chat["session_uid"])
        reply: dict[str, Any] = {"terminal": terminal, "chat_id": chat["id"], "remote": remote}
        # /leafgit-remote is the same Remote Control: the chat is bound here, without a model call.
        typed = "/remote-control" if remote else command
        running = running_terminal(pty_manager, provider, chat["session_uid"])

        if running is None:
            pty_manager.kill(terminal)  # one that ended and still shows why
            settings = (
                claude_statusline_settings(config_dir, _locked_rules(proj))
                if provider == "claude" and config_dir is not None
                else ""
            )
            args = term.cli_args(provider, native, proj.name, remote=remote, settings_json=settings)
            try:
                term_cwd, _, wt_rec = resolve_workspace_path(proj.path, req.worktree_id)
            except WorktreeError:
                term_cwd, wt_rec = proj.path, None
            wid = wt_rec.worktree_id if wt_rec else "main"
            try:
                pty_manager.get_or_create(
                    terminal,
                    provider,
                    term_cwd,
                    args=args,
                    extra_env={"LEAFGIT_WORKTREE_ID": wid},
                )
            except OSError as exc:
                detail = f"Could not start {provider}: {exc}"
                raise HTTPException(status_code=400, detail=detail) from exc
            how = " with Remote Control" if remote else ""
            return {
                **reply,
                "state": "started",
                # Remote Control starts by a flag; anything else is typed once the CLI is ready.
                "pending": "" if remote else typed,
                "message": f"Opening {NAMES[provider]}{how} in the CLI Terminal." + note,
            }

        screen = running.screen()
        if remote:
            state, url = term.read_screen(screen or "", running.screen(history=True) or "")
            if state == "connected":
                _connect(chat["id"], url, proj)
                said = "Remote Control is on." + note
                return {**reply, "state": state, "url": url, "message": said}
        if not typed:
            return {**reply, "state": "open", "message": "The CLI Terminal is open." + note}
        if screen is None or not term.ready_for_command(screen):
            why = (
                "LeafGit cannot read this terminal's screen without tmux."
                if screen is None
                else "The CLI is busy or has text in its input box."
            )
            message = f"{why} When it is free, type {typed} there, or try again."
            return {**reply, "state": "busy", "message": message + note}
        running.write(typed)
        time.sleep(TYPE_PAUSE)
        running.write("\r")
        return {**reply, "state": "sent", "message": f"Sent {typed} to the CLI Terminal." + note}

    @router.get("/api/chat-terminal/status")
    def status(chat_id: int, provider: str, remote: bool = False) -> dict[str, Any]:
        proj = active_project()
        chat = _chat(chat_id, proj.name)
        session = pty_manager.get(term.terminal_id(provider, chat["session_uid"]))
        if session is None or session.command != provider:
            return {"state": "ended", "message": "The CLI Terminal is closed."}
        ended = not session.alive or session.ended()
        screen = session.screen()
        seen = screen is not None
        if screen is None:  # no tmux: only the output so far
            screen = session.recent_output()
        history = session.screen(history=True) or ""
        if ended:  # tmux scrolls a dead pane's last words up into its history
            screen = history or screen
        state, found = term.read_screen(screen, history, remote=remote)
        if ended:
            lines = term.plain_text(screen).splitlines()
            tail = [x.strip() for x in lines if x.strip() and not x.startswith("Pane is dead")]
            said = found if state == "error" else " ".join(tail[-4:])[-600:]
            return {"state": "ended", "message": f"{provider} exited. {said}".strip()}
        if state == "connected":
            _connect(chat_id, found, proj)
            return {"state": state, "url": found, "message": "Remote Control is on."}
        if state == "idle" and not seen:
            state = "waiting"
        return {"state": state, "message": found}

    @router.post("/api/chat-terminal/launch")
    def launch(req: TerminalLaunchRequest, request: Request) -> dict[str, Any]:
        """Start an interactive CLI terminal with pre-terminal settings in the chosen worktree."""
        provider = "agy" if req.provider == "antigravity" else req.provider.strip().lower()
        if provider not in ALLOWED_PTY_COMMANDS:
            raise HTTPException(
                status_code=400, detail=f"Unknown terminal command: {req.provider!r}."
            )
        proj = active_project()
        try:
            workspace_path, is_main, wt_rec = resolve_workspace_path(proj.path, req.worktree_id)
        except WorktreeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if shutil.which(provider) is None:
            label = NAMES.get(provider, provider)
            raise HTTPException(
                status_code=400,
                detail=f"{label} ({provider}) is not installed where LeafGit runs.",
            )
        wid = wt_rec.worktree_id if wt_rec else "main"
        branch = wt_rec.branch if wt_rec else "main"
        terminal = (req.session_id or "").strip() or f"web_{provider}_{proj.name}_{wid}"
        port = (request.scope.get("server") or ("127.0.0.1", 8765))[1]
        base_mcp_url = f"http://127.0.0.1:{port}/mcp"
        turn_mcp_url = (
            f"{base_mcp_url}?agent={quote(provider, safe='')}&worktree={quote(wid, safe='')}"
        )
        resolution = agent_context.WorkspaceResolution(
            workspace_path=workspace_path,
            is_main=is_main,
            worktree_id=wid,
            branch=branch,
            worktree_name=wt_rec.name if wt_rec else "main",
            record=wt_rec,
        )
        ctx_rules = agent_context.build_agent_context(
            proj.name,
            proj.path,
            resolution,
            language=proj.language,
            protect_main_branch=proj.protect_main_branch,
            mcp_url=base_mcp_url,
            locked=file_locks.locked_paths(proj),
        )
        settings = (
            claude_statusline_settings(config_dir, _locked_rules(proj, [workspace_path]))
            if provider == "claude" and config_dir is not None
            else ""
        )
        args = term.interactive_cli_args(
            provider,
            model=req.model,
            effort=req.effort,
            permission=req.permission,
            workspace_dir=workspace_path,
            settings_json=settings,
            system_prompt=ctx_rules,
            mcp_url=turn_mcp_url,
        )
        pty_manager.kill(terminal)
        try:
            pty_manager.get_or_create(
                terminal,
                provider,
                workspace_path,
                args=args,
                extra_env={"LEAFGIT_WORKTREE_ID": wid},
            )
        except OSError as exc:
            raise HTTPException(
                status_code=400, detail=f"Could not start {provider}: {exc}"
            ) from exc
        return {
            "terminal": terminal,
            "provider": provider,
            "cwd": str(workspace_path),
            "worktree_id": wid,
            "branch": branch,
            "is_main": is_main,
            "args": args,
        }

    return router
