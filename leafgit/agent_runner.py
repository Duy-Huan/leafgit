"""Run one turn of the user's own claude / agy / codex / gemini CLI or Ollama for the Web UI."""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from leafgit.agent_stream import (
    DEFAULT_IDLE_TIMEOUT,
    DEFAULT_MAX_WALL,
    AgentEvent,
    LiveInput,
    StreamParser,
    StreamResult,
    extract_tokens,
    load_ai_settings,
    run_streaming_process,
)
from leafgit.chat_terminal import COMMANDS
from leafgit.language import writing_rule
from leafgit.registry import get_default_config_dir

TIMEOUT = DEFAULT_IDLE_TIMEOUT  # idle timeout default (600s), no fixed 300s wall clock
_ALIASES = {
    "claude": "claude",
    "agy": "agy",
    "antigravity": "agy",
    "codex": "codex",
    "gemini": "gemini",
    "ollama": "ollama",
}
_NO_CONVERSATION = ("No conversation found", "no rollout found")  # claude, codex
_AGY_MISSING_CONV_RE = re.compile(
    r'(?:conversation|session)\s+"?[^"\n]*"?\s*not found|no session found', re.IGNORECASE
)
_AGY_BAKED_EFFORT_RE = re.compile(
    r"(?:-(?:none|low|medium|high|xhigh|max)$|orchestrator)", re.IGNORECASE
)
_AGY_ERROR_RE = re.compile(r"AGY_ERROR:\s*(\{.*\})")
_JETSKI_BOILERPLATE_RE = re.compile(
    r"\s*jetski:\s*no output produced[^\n]*(?:\n[^\n]*--dangerously-skip-permissions[^\n]*)?",
    re.IGNORECASE,
)
_JETSKI_TOOL_RE = re.compile(r'required the "([^"]+)" permission', re.IGNORECASE)
_HEADLESS_PERM_RE = re.compile(
    r"denied tool permission|blocked tool permission|headless mode cannot prompt"
    r"|permission.*auto-denied|requires approval",
    re.IGNORECASE,
)
_RATE_LIMIT_RE = re.compile(
    r"\b429\b|rate[ _-]?limit|too many requests|quota exceeded|resource_exhausted",
    re.IGNORECASE,
)
_VALID_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})
# Codex's own web search tool, live results (values: disabled, cached, indexed, live). It is
# not a shell command, so the sandbox of a level does not stop it.
_CODEX_WEB = ["-c", 'web_search="live"']
# Looking things up on the web only reads: every level that lets an agent work on the paper
# may search and fetch pages (WebSearch, WebFetch). Without them in the list, `claude -p`
# refuses both, since nobody is there to approve.
_CLAUDE_WEB_TOOLS = "WebSearch,WebFetch"
_CLAUDE_READ_ONLY = ["--tools", f"Read,Grep,Glob,{_CLAUDE_WEB_TOOLS}"]
_CLAUDE_READ_ONLY += ["--allowedTools", _CLAUDE_WEB_TOOLS, "--strict-mcp-config"]
# The commands the levels between Ask and Full access may run: LeafGit's own tools, the LaTeX
# builds and reading Git. Everything else needs Full access.
_SAFE_COMMANDS = (
    "lgit",
    "notebooklm",
    "pdflatex",
    "xelatex",
    "lualatex",
    "latexmk",
    "bibtex",
    "biber",
    "chktex",
    "git status",
    "git diff",
    "git log",
)
# Editing is not named here: a bare Edit or Write in this list allows every file of the computer.
_CLAUDE_SAFE_TOOLS = ",".join(
    ["Read", "Grep", "Glob", _CLAUDE_WEB_TOOLS, "mcp__leafgit__*"]
    + [f"Bash({command}:*)" for command in _SAFE_COMMANDS]
)
# agy takes rules for one run with --settings, which never changes the author's own settings.
# In its accept-edits mode it writes inside the folder it runs in and refuses the rest.
_AGY_SAFE_SETTINGS = json.dumps(
    {"permissions": {"allow": [f"command({c})" for c in _SAFE_COMMANDS] + ["mcp(leafgit/*)"]}}
)


def claude_level_flags(level: str, add_dirs: list[str]) -> list[str]:
    """Claude's flags for ``accept_edits`` and ``approve_safe``. Both edit only the folder the
    turn runs in and ``add_dirs``."""
    if level == "accept_edits":
        return ["--permission-mode", "acceptEdits", "--allowedTools", _CLAUDE_SAFE_TOOLS]
    # dontAsk refuses whatever is not listed, so the folders to edit are listed ("//" + path)
    edits = ["Edit(./**)"] + [f"Edit(/{Path(d).as_posix()}/**)" for d in add_dirs]
    allowed = ",".join([*edits, _CLAUDE_SAFE_TOOLS])
    return ["--permission-mode", "dontAsk", "--allowedTools", allowed]


class AgentError(Exception):
    """The CLI gave no reply; the message is shown to the user."""


def _env(worktree_id: str = "") -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k != "LEAFGIT_AUTH_TOKEN"}
    if worktree_id:
        env["LEAFGIT_WORKTREE_ID"] = worktree_id
    return env


# What each CLI may do in a turn. "text" only answers (the selection editor), "ask" also reads the
# paper and changes nothing (the `/ask` command), "agent" is the author's own agent with no limit:
# it edits files, runs commands and uses the MCP servers the CLI has, as in a terminal.
_LIMITS: dict[str, dict[str, list[str]]] = {
    "claude": {
        "text": ["--tools", "", "--strict-mcp-config", "--no-session-persistence"],
        "suggest": ["--tools", "", "--strict-mcp-config", "--no-session-persistence"],
        "ask": _CLAUDE_READ_ONLY,
        "agent": ["--dangerously-skip-permissions"],
    },
    "codex": {
        "text": ["--sandbox", "read-only"],
        # run outside any repository (ai_suggest.py)
        "suggest": ["--sandbox", "read-only", "--skip-git-repo-check"],
        "ask": ["--sandbox", "read-only"],
        "agent": ["--dangerously-bypass-approvals-and-sandbox"],
    },
    "agy": {
        "text": ["--sandbox"],
        "suggest": ["--sandbox"],
        "ask": ["--sandbox", "--mode", "plan"],
        "agent": ["--dangerously-skip-permissions", "--mode", "accept-edits"],
    },
    "gemini": {
        "text": ["--approval-mode", "plan"],
        "suggest": ["--approval-mode", "plan"],
        "ask": ["--approval-mode", "plan"],
        "agent": ["--approval-mode", "yolo"],
    },
}

_ASK_PROMPT = (
    "The author of this LaTeX paper asks a question. Answer it. You can read the files "
    "but not change them; if a change is needed, describe it.\n\n"
)


# The CLIs' interactive commands. A chat runs the CLI without a terminal (`claude -p`), where
# these do nothing and the model only answers "not installed"; they belong in the CLI Terminal.
TERMINAL_COMMANDS = frozenset(
    {name for names in COMMANDS.values() for name in names} | {"/cost", "/review", "/approvals"}
)


def is_compact(provider: str, message: str) -> bool:
    """`/compact [what to keep]`: the one command that Claude also takes without a terminal."""
    words = message.split(None, 1)
    return provider == "claude" and bool(words) and words[0].lower() == "/compact"


def split_command(message: str, provider: str = "") -> tuple[str, str]:
    """(mode, prompt) of a chat message: `/leafgit-ask` only reads, anything else may edit.

    `/leafgit-fix` is kept as a plain request. `/ask` and `/fix` are their old spellings.
    """
    head, _, rest = message.strip().partition(" ")
    command, _, first_lines = head.partition("\n")
    name = command.lower()
    if name in ("/leafgit-ask", "/ask"):
        text = f"{first_lines} {rest}".strip()
        if not text:
            raise AgentError("Write what you want after /leafgit-ask.")
        return "ask", _ASK_PROMPT + text
    if name in ("/leafgit-fix", "/fix"):
        text = f"{first_lines} {rest}".strip()
        if not text:
            raise AgentError("Write what you want after /leafgit-fix.")
        return "agent", text
    if is_compact(provider, message):
        return "ask", "/compact" + message.strip()[len("/compact") :]
    if name in TERMINAL_COMMANDS:
        raise AgentError(
            f"{name} only works in a live terminal session, not in this chat. "
            "Open the CLI Terminal, start the agent there and type it."
        )
    return "agent", message  # a plain request, a skill or a custom command of the CLI


def _effort_flags(provider: str, effort: str | None, model: str | None = None) -> list[str]:
    lvl = (effort or "").strip().lower()
    if lvl not in _VALID_EFFORTS or provider == "gemini":
        return []
    if provider == "codex":
        mapped = "xhigh" if lvl == "max" else lvl
        return ["-c", f'model_reasoning_effort="{mapped}"']
    if provider == "agy":
        # agy model IDs like `gemini-4-neon-high` or `claude-opus-5-5-high` bake effort in;
        # passing `--effort` alongside them causes `agy` to fail with a conflict error.
        if model and _AGY_BAKED_EFFORT_RE.search(model.strip()):
            return []
        mapped = "xhigh" if lvl == "max" else lvl
        return ["--effort", mapped]
    return ["--effort", lvl]


def _is_missing_conversation(text: str) -> bool:
    return any(m in text for m in _NO_CONVERSATION) or bool(_AGY_MISSING_CONV_RE.search(text))


MAX_ARG_BYTES = 120_000  # Linux refuses a single argument over 128 KiB


def _plain_tail(stdout: str) -> str:
    """The non-JSON lines of stdout, for an error message; never the raw event stream."""
    lines = [
        ln for ln in stdout.splitlines() if ln.strip() and not ln.lstrip().startswith(("{", "["))
    ]
    return "\n".join(lines)


def _format_cli_error(provider: str, detail: str) -> str:
    """Turn raw CLI stderr/JSON (``AGY_ERROR: {...}`` or jetski boilerplate) into clean text."""
    if provider == "agy":
        match = _AGY_ERROR_RE.search(detail)
        if match:
            try:
                payload = json.loads(match.group(1))
            except ValueError:
                payload = {}
            short = str(payload.get("short_error") or "").strip()
            if short:
                return short
    if _JETSKI_BOILERPLATE_RE.search(detail):
        stripped = _JETSKI_BOILERPLATE_RE.sub("", detail).strip()
        if stripped:
            return stripped
        tool_m = _JETSKI_TOOL_RE.search(detail)
        what = tool_m.group(1) if tool_m else "tool"
        return (
            f"{provider} blocked tool permission ({what}) in headless mode. "
            "Switch chat permission to Full Access and retry."
        )
    return detail


def _permission_flags(
    provider: str, permission: str | None, mode: str, add_dirs: list[str] | None = None
) -> list[str]:
    if mode != "agent" or not permission:
        return list(_LIMITS[provider].get(mode, []))
    level = permission.strip().lower()
    if provider == "claude":
        if level == "ask":
            return list(_CLAUDE_READ_ONLY)
        if level in ("accept_edits", "approve_safe"):
            return claude_level_flags(level, add_dirs or [])
        return ["--dangerously-skip-permissions"]
    if provider == "codex":
        if level == "ask":
            return ["--sandbox", "read-only", "-c", 'approval_policy="never"']
        if level in ("accept_edits", "approve_safe"):
            return ["--sandbox", "workspace-write", "-c", 'approval_policy="never"']
        return ["--dangerously-bypass-approvals-and-sandbox"]
    if provider == "agy":
        if level == "ask":
            return ["--sandbox", "--mode", "plan"]
        if level in ("accept_edits", "approve_safe"):
            return ["--mode", "accept-edits", "--settings", _AGY_SAFE_SETTINGS]
        return ["--dangerously-skip-permissions", "--mode", "auto"]
    if level == "ask":
        return ["--approval-mode", "plan"]
    if level == "accept_edits":
        return ["--approval-mode", "auto_edit"]
    return ["--approval-mode", "yolo"]


def _claude_mcp_json(mcp_url: str) -> str:
    return json.dumps({"mcpServers": {"leafgit": {"type": "http", "url": mcp_url}}})


def _commands(
    provider: str,
    prompt: str,
    session_uid: str,
    model: str | None,
    mode: str,
    known: str,
    *,
    effort: str | None = None,
    permission: str | None = None,
    system_prompt: str = "",
    add_dirs: list[Path] | None = None,
    workspace_dir: Path | None = None,
    mcp_url: str = "",
) -> list[list[str]]:
    """Build verified CLI argv candidates (resume first, then fresh session)."""
    pick = ["--model", model] if model and not model.startswith("-") else []
    dirs = [str(d.resolve()) for d in (add_dirs or [])]
    limits = _permission_flags(provider, permission, mode, dirs)
    eff = _effort_flags(provider, effort, model)
    is_chat = mode not in ("text", "suggest")
    use_mcp = bool(mcp_url and mode == "agent" and (permission or "").lower() != "ask")
    effective_prompt = (
        f"{system_prompt}\n\n{prompt}" if (system_prompt and provider != "claude") else prompt
    )

    if provider == "codex":
        if not is_chat:
            return [["codex", "exec", *limits, *pick, *eff, "--", effective_prompt]]
        extra: list[str] = []
        if workspace_dir is not None:
            extra += ["-C", str(workspace_dir.resolve())]
        for d in dirs:
            extra += ["--add-dir", d]
        mcp_cfg = ["-c", f'mcp_servers.leafgit.url="{mcp_url}"'] if use_mcp else []
        mcp_cfg += _CODEX_WEB  # the paper's chat may look things up on the web
        fresh = [
            "codex",
            "exec",
            "--skip-git-repo-check",
            *limits,
            *pick,
            *eff,
            *extra,
            *mcp_cfg,
            "--json",
            "--",
            effective_prompt,
        ]
        if not known:
            return [fresh]
        # Verified against `codex exec resume --help`: no --sandbox, -C, or --add-dir on resume.
        resume_limits = (
            ["-c", 'sandbox_mode="read-only"', "-c", 'approval_policy="never"']
            if (mode == "ask" or permission == "ask")
            else (
                ["--dangerously-bypass-approvals-and-sandbox"]
                if "--dangerously-bypass-approvals-and-sandbox" in limits
                else ["-c", 'sandbox_mode="workspace-write"', "-c", 'approval_policy="never"']
            )
        )
        return [
            [
                "codex",
                "exec",
                "resume",
                "--skip-git-repo-check",
                *resume_limits,
                *pick,
                *eff,
                *mcp_cfg,
                "--json",
                known,
                "--",
                effective_prompt,
            ],
            fresh,
        ]

    if provider == "agy":
        fmt = "stream-json" if is_chat else "json"
        dir_flags = [flag for d in dirs for flag in ("--add-dir", d)] if is_chat else []
        # agy takes the prompt only as the value of -p.
        base = [
            "agy",
            "-p",
            effective_prompt,
            "--output-format",
            fmt,
            *limits,
            *pick,
            *eff,
            *dir_flags,
        ]
        return [[*base, "--conversation", known], base] if known else [base]

    if provider == "gemini":
        fmt_flags = ["-o", "stream-json"] if is_chat else []
        dir_flags = [flag for d in dirs for flag in ("--include-directories", d)] if is_chat else []
        base = ["gemini", "-p", effective_prompt, *fmt_flags, *limits, *pick, *dir_flags]
        return [[*base, "--resume", known], base] if known else [base]

    # A chat turn reads its prompt from stdin (stream-json), which keeps the message out of the
    # argument size limit and lets a later message join the running turn (``LiveInput``).
    stream = (
        [
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--verbose",
            "--include-partial-messages",
            "--replay-user-messages",
        ]
        if is_chat
        else []
    )
    sys_flags = ["--append-system-prompt", system_prompt] if (is_chat and system_prompt) else []
    dir_flags = [flag for d in dirs for flag in ("--add-dir", d)] if is_chat else []
    mcp_flags = ["--mcp-config", _claude_mcp_json(mcp_url)] if use_mcp else []
    base = ["claude", "-p", *pick, *eff, *stream, *sys_flags, *dir_flags, *mcp_flags, *limits]
    if not is_chat:
        return [[*base, "--", prompt]]  # everything after "--" is read as prompt text
    try:
        sid = str(uuid.UUID(session_uid))  # LeafGit chat ids are UUIDs without dashes
    except ValueError:
        return [base]
    return [[*base, "--resume", sid], [*base, "--session-id", sid]]


def _run_stream(
    argv: list[str],
    cwd: Path,
    *,
    provider: str,
    mode: str,
    idle_timeout: float,
    max_wall: float,
    session_uid: str,
    conversations: dict[str, str] | None,
    on_start: Callable[[subprocess.Popen[str]], None] | None,
    on_event: Callable[[AgentEvent], object] | None,
    on_usage: Callable[[list[dict[str, Any]]], object] | None,
    on_tokens: Callable[[dict[str, int]], object] | None,
    cancel_event: threading.Event | None,
    clock: Callable[[], float],
    worktree_id: str = "",
    live: LiveInput | None = None,
    stdin_text: str = "",
) -> StreamResult:
    try:
        return run_streaming_process(
            argv,
            cwd,
            env=_env(worktree_id),
            provider=provider,
            mode=mode,
            idle_timeout=idle_timeout,
            max_wall=max_wall,
            session_uid=session_uid,
            conversations=conversations,
            on_start=on_start,
            on_event=on_event,
            on_usage=on_usage,
            on_tokens=on_tokens,
            cancel_event=cancel_event,
            clock=clock,
            popen=subprocess.Popen,
            live=live,
            stdin_text=stdin_text,
        )
    except FileNotFoundError as exc:
        raise AgentError(
            f"'{argv[0]}' is not on the server's PATH. Install it, then `lgit down; lgit up`."
        ) from exc
    except OSError as exc:
        raise AgentError(f"Could not start '{argv[0]}': {exc}") from exc


def run_agent(
    provider: str,
    prompt: str,
    cwd: Path,
    *,
    session_uid: str = "",
    model: str | None = None,
    mode: str = "",
    effort: str | None = None,
    permission: str | None = None,
    conversations: dict[str, str] | None = None,
    history: list[dict[str, str]] | None = None,
    timeout: int = TIMEOUT,
    max_wall: float = DEFAULT_MAX_WALL,
    system_prompt: str = "",
    add_dirs: list[Path] | None = None,
    mcp_url: str = "",
    worktree_id: str = "",
    ollama_url: str = "",
    ollama_num_ctx: int = 0,
    on_start: Callable[[subprocess.Popen[str]], None] | None = None,
    on_event: Callable[[AgentEvent], object] | None = None,
    on_usage: Callable[[list[dict[str, Any]]], object] | None = None,
    on_tokens: Callable[[dict[str, int]], object] | None = None,
    on_rate_limit: Callable[[str], object] | None = None,
    cancel_event: threading.Event | None = None,
    clock: Callable[[], float] = time.monotonic,
    live_input: LiveInput | None = None,
) -> str:
    """One streamed turn from a CLI or Ollama daemon. ``conversations`` tracks session ids.

    A Claude chat turn gets its message on stdin; ``live_input`` lets the caller add messages to
    that turn while it runs."""
    name = _ALIASES.get(provider.strip().lower())
    if name is None:
        raise AgentError(f"Unknown agent: {provider!r}.")
    if name == "ollama":
        from leafgit.ollama_client import run_ollama_turn

        if not ollama_url and not ollama_num_ctx:  # callers without settings of their own
            saved = load_ai_settings(get_default_config_dir())
            ollama_url, ollama_num_ctx = saved["ollama_url"], saved["ollama_num_ctx"]
        return run_ollama_turn(
            prompt,
            cwd,
            model=model,
            mode=mode or "agent",
            history=history,
            timeout=timeout,
            max_wall=max_wall,
            system_prompt=system_prompt,
            configured_url=ollama_url,
            num_ctx=ollama_num_ctx,
            on_tokens=on_tokens,
            on_event=on_event,
            cancel_event=cancel_event,
            clock=clock,
        )
    # Claude takes the instructions as their own argument (and, outside a chat turn, the message
    # too); the others get one argument holding both (see _commands), so it is the sum that must
    # fit. A Claude chat message goes through stdin and has no limit.
    stdin_chat = name == "claude" and mode not in ("text", "suggest")
    parts = (
        (("instructions", system_prompt),)
        if stdin_chat
        else (("message", prompt), ("instructions", system_prompt))
        if name == "claude"
        else (("message with its instructions", f"{system_prompt}\n\n{prompt}"),)
    )
    for label, text in parts:
        if len(text.encode("utf-8", "replace")) > MAX_ARG_BYTES:
            raise AgentError(
                f"The {label} is too long for {name}'s command line "
                f"(over {MAX_ARG_BYTES // 1000} KB). Shorten it or attach fewer skills."
            )
    known = (conversations or {}).get(session_uid, "")
    commands = _commands(
        name,
        prompt,
        session_uid,
        model,
        mode,
        known,
        effort=effort,
        permission=permission,
        system_prompt=system_prompt,
        add_dirs=add_dirs,
        workspace_dir=cwd if add_dirs else None,
        mcp_url=mcp_url,
    )
    result = StreamResult(returncode=-1, stdout="", stderr="")
    last_argv = commands[0]
    live = (live_input or LiveInput()) if stdin_chat else None
    for argv in commands:
        last_argv = argv
        result = _run_stream(
            argv,
            cwd,
            provider=name,
            mode=mode,
            idle_timeout=float(timeout),
            max_wall=max_wall,
            session_uid=session_uid,
            conversations=conversations,
            on_start=on_start,
            on_event=on_event,
            on_usage=on_usage,
            on_tokens=on_tokens,
            cancel_event=cancel_event,
            clock=clock,
            worktree_id=worktree_id,
            live=live,
            stdin_text=prompt,
        )
        if result.stopped or result.timed_out:
            break
        if result.returncode == 0:
            has_activity = bool(
                result.reply
                or result.thinking
                or result.stderr
                or any(ev.kind in ("tool_use", "tool_result", "error") for ev in result.events)
            )
            # Claude's next command reuses the same session id, which it would refuse.
            if has_activity or name == "claude":
                break
            continue
        if not _is_missing_conversation(result.stdout + result.stderr):
            break

    if result.stopped:
        return f"{result.reply}\n\n_(stopped)_".strip() if result.reply else "_(stopped)_"

    if result.timed_out:
        if result.reply:
            return f"{result.reply}\n\n_(stopped: {result.timeout_reason})_"
        raise AgentError(f"'{last_argv[0]}' did not answer ({result.timeout_reason}).")

    streamed = any(ln.lstrip().startswith("{") for ln in result.stdout.splitlines())
    if (
        result.returncode != 0
        and result.reply
        and streamed
        and not any(ev.kind == "error" for ev in result.events)
    ):
        return result.reply  # the CLI answered, then exited badly: keep the answer
    if result.returncode != 0:
        errors = "\n".join(ev.text for ev in result.events if ev.kind == "error" and ev.text)
        raw = result.stderr.strip() or errors or _plain_tail(result.stdout)
        detail = _format_cli_error(name, raw[-1500:]) or "no details were given"
        if _RATE_LIMIT_RE.search(detail):
            if on_rate_limit is not None:
                on_rate_limit(detail[:300])
            clean = re.sub(
                r"^RESOURCE_EXHAUSTED\s*\(code\s*429\)\s*:\s*",
                "",
                detail,
                flags=re.IGNORECASE,
            ).strip()
            target = f"{name} · {model}" if model else name
            raise AgentError(f"Quota limit reached for {target}: {clean or detail}")
        raise AgentError(f"{name} failed (exit {result.returncode}): {detail}")

    if not result.reply:
        err_tail = _format_cli_error(name, result.stderr[-1500:]).strip()
        if _HEADLESS_PERM_RE.search(err_tail):
            raise AgentError(err_tail)
        if _RATE_LIMIT_RE.search(err_tail):
            if on_rate_limit is not None:
                on_rate_limit(err_tail[:300])
            clean = re.sub(
                r"^RESOURCE_EXHAUSTED\s*\(code\s*429\)\s*:\s*",
                "",
                err_tail,
                flags=re.IGNORECASE,
            ).strip()
            target = f"{name} · {model}" if model else name
            raise AgentError(f"Quota limit reached for {target}: {clean or err_tail}")
        if any(ev.kind == "error" for ev in result.events) and err_tail:
            raise AgentError(f"{name} error: {err_tail}")
        is_chat = mode not in ("text", "suggest")
        if is_chat and result.thinking:
            if on_event is not None:
                on_event(AgentEvent(kind="text", text=result.thinking))
            return result.thinking
        tool_labels = [ev.text for ev in result.events if ev.kind == "tool_use" and ev.text]
        if is_chat and tool_labels:
            summary = "Completed actions: " + ", ".join(dict.fromkeys(tool_labels[-5:]))
            if on_event is not None:
                on_event(AgentEvent(kind="text", text=summary))
            return summary
        raise AgentError(f"{name} returned an empty reply. {err_tail}".strip())
    return result.reply


def _extract_tokens(usage: Any) -> dict[str, int] | None:
    return extract_tokens(usage)


def _feed_all(parser: StreamParser, text: str) -> None:
    for line in text.splitlines():
        parser.feed_line(line)


def _claude_reply(
    stdout: str,
    *,
    on_usage: Callable[[list[dict[str, Any]]], object] | None = None,
    on_tokens: Callable[[dict[str, int]], object] | None = None,
) -> str:
    """Extract reply text, ``rate_limit_event`` windows, and token usage from Claude stream-json."""
    parser = StreamParser("claude")
    _feed_all(parser, stdout)
    if parser._rate_windows and on_usage is not None:
        on_usage(list(parser._rate_windows))
    if parser._tokens and on_tokens is not None:
        on_tokens(parser._tokens)
    return parser.final_reply(stdout)


def _codex_reply(
    stdout: str,
    stderr: str,
    session_uid: str,
    conversations: dict[str, str] | None,
    *,
    on_tokens: Callable[[dict[str, int]], object] | None = None,
) -> tuple[str, str]:
    """(reply, errors) of ``codex exec --json``, noting its thread id and token usage."""
    parser = StreamParser(
        "codex", session_uid=session_uid, conversations=conversations, on_tokens=on_tokens
    )
    _feed_all(parser, stdout)
    err = "\n".join([*parser.errors, stderr]).strip() if parser.errors else stderr
    return parser.final_reply(stdout), err


def _agy_reply(
    stdout: str,
    session_uid: str,
    conversations: dict[str, str] | None,
    *,
    on_tokens: Callable[[dict[str, int]], object] | None = None,
) -> str:
    parser = StreamParser(
        "agy", session_uid=session_uid, conversations=conversations, on_tokens=on_tokens
    )
    _feed_all(parser, stdout)
    return parser.final_reply(stdout)


def _gemini_reply(
    stdout: str,
    session_uid: str,
    conversations: dict[str, str] | None,
    *,
    on_tokens: Callable[[dict[str, int]], object] | None = None,
) -> str:
    """Extract reply, session id, and token usage from ``gemini -o stream-json`` or plain text."""
    parser = StreamParser(
        "gemini", session_uid=session_uid, conversations=conversations, on_tokens=on_tokens
    )
    _feed_all(parser, stdout)
    return parser.final_reply(stdout) or stdout


_EDIT_PROMPT = """You are editing one passage of a LaTeX paper.

Rules:
- Rewrite only the SELECTED lines. The context lines are read-only.
- Keep every LaTeX command, citation, label and number unless the instruction asks otherwise.
- Never invent results, numbers or references.
- Answer in exactly this form and nothing else:
<replacement>
the new text for the selected lines
</replacement>
<note>
one or two sentences on what changed, in the language of the instruction
</note>
- If the author only asks a question, leave out <replacement> and answer inside <note>.

<context_before>
{before}
</context_before>
<selected file="{file}" lines="{start}-{end}">
{selected}
</selected>
<context_after>
{after}
</context_after>
{history}
Instruction from the author:
{instruction}
"""


def edit_prompt(task: dict[str, Any], language: str = "en") -> str:
    """The prompt for a locked selection, with the earlier turns of its mini chat."""
    turns = []
    for turn in task.get("history") or []:
        turns.append(f"Author: {turn.get('instruction', '')}")
        if turn.get("proposed_latex") is not None:
            turns.append(f"Your proposal:\n{turn['proposed_latex']}")
        turns.append(f"Your note: {turn.get('explanation', '')}")
    history = ""
    if turns:
        history = "\nEarlier turns (refine your last proposal):\n" + "\n".join(turns) + "\n"
    return f"{writing_rule(language)}\n\n" + _EDIT_PROMPT.format(
        before=task.get("readonly_context_before", ""),
        file=task["file_path"],
        start=task["start_line"],
        end=task["end_line"],
        selected=task["original_latex"],
        after=task.get("readonly_context_after", ""),
        history=history,
        instruction=task["instruction"],
    )


def parse_edit_reply(reply: str) -> tuple[str | None, str]:
    """(replacement or None, note). A reply without the tags is only a note, never an edit."""
    found = re.search(r"<replacement>[ \t]*\n?(.*)</replacement>", reply, re.DOTALL)
    note = re.search(r"<note>(.*?)</note>", reply[found.end() if found else 0 :], re.DOTALL)
    if found is None:
        return None, (note.group(1) if note else reply).strip()
    return found.group(1).rstrip("\n"), note.group(1).strip() if note else ""
