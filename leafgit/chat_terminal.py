"""A chat's native CLI session in a web terminal: how to open it and how to read its screen.

The chat runs the CLI headless, where interactive commands such as `/remote-control` or `/model`
do nothing, so they go to an interactive CLI in a terminal, resumed in the same native session.
Text is only typed into an input box that is visibly empty, never into a shell.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from pathlib import Path

TERMINAL_PREFIX = "native_"  # the terminal of one chat's native session
_AGY_BAKED_EFFORT_RE = re.compile(
    r"(?:-(?:none|low|medium|high|xhigh|max)$|orchestrator)", re.IGNORECASE
)

# The slash commands LeafGit may type into each CLI's terminal; each was seen in the menu or the
# messages of claude 2.1.337, codex-cli 0.172.0 and agy 1.5.26.
COMMANDS: dict[str, tuple[str, ...]] = {
    "claude": (
        "/leafgit-remote", "/remote-control", "/compact", "/model", "/usage", "/status",
        "/context", "/effort", "/permissions", "/memory", "/skills", "/mcp", "/plan", "/diff",
        "/clear", "/help",
    ),
    "agy": (
        "/remote-control", "/model", "/effort", "/context", "/usage", "/diff", "/mcp",
        "/skills", "/permissions", "/agents", "/clear", "/help",
    ),
    "codex": (
        "/rc", "/model", "/permissions", "/compact", "/diff", "/status", "/review", "/mcp",
        "/skills", "/plan", "/clear",
    ),
}  # fmt: skip

_SGR_OR_ESCAPE = re.compile(
    r"\x1b\[([0-9;:]*)m|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~]|\x1b."
)
_URL = re.compile(
    r"https://(?:claude\.ai/code[/?]|(?:antigravity|[a-z]+\.antigravity|[a-z]+)\.google(?:\.com)?/)"
    r"[^\s\"'<>│|]+"
)
_NOT_REMOTE = re.compile(r"/(docs|terms|support|llms\.txt|oauth|auth)\b|policies\.google")
_GONE = re.compile(r"no longer active|Remote Control disconnected", re.IGNORECASE)
_FAILED = re.compile(
    r"Remote Control (is only|requires|needs|failed|is not|isn.t|is disabled|connection failed)"
    r"|Remote Control.*not (available|enabled)|You must be logged in to use Remote Control"
    r"|/remote-control (needs|requires|is not|isn.t)"
    r"|Unknown (slash )?command:? /remote-control|unknown option .--remote-control"
    r"|No conversation found with session ID|no rollout found",
    re.IGNORECASE,
)
_ASKS = re.compile(
    r"Quick safety check|Do you trust the files|trust this folder|Select login method"
    r"|Choose the text style|Choose your color scheme|trust the contents of this",
    re.IGNORECASE,
)
_EMPTY_PROMPT = re.compile(r"^\s*[│|]?\s*[❯>›]\s*[│|]?\s*$")


def session_id_of(chat_uid: str) -> str:
    """Claude's session id for a chat (LeafGit chat ids are UUIDs without dashes), or ''."""
    try:
        return str(uuid.UUID(chat_uid))
    except ValueError:
        return ""


def conversation_exists(session_id: str) -> bool:
    """Whether Claude Code has a saved conversation under this id."""
    root = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    return bool(session_id) and any(root.glob(f"projects/*/{session_id}.jsonl"))


def terminal_id(provider: str, chat_uid: str) -> str:
    return f"{TERMINAL_PREFIX}{provider}_{chat_uid}"


def cli_args(
    provider: str,
    native_id: str,
    project: str,
    *,
    remote: bool,
    settings_json: str = "",
) -> list[str]:
    """Arguments of the interactive CLI, in the chat's native session.

    Without `native_id` (a chat the CLI has not answered yet) only claude can be told which
    session to create; the other two are then not resumed.
    """
    if provider == "codex":
        return ["resume", native_id]
    if provider == "agy":
        return ["--conversation", native_id, *(["--remote-control"] if remote else [])]
    resume = "--resume" if conversation_exists(native_id) else "--session-id"
    args = [resume, native_id] if native_id else []
    if remote:
        name = re.sub(r"[^A-Za-z0-9_.]+", "-", f"LeafGit-{project}")[:60]
        args += ["--remote-control", name]
    if settings_json:
        args += ["--settings", settings_json]
    return args


def interactive_cli_args(
    provider: str,
    *,
    model: str = "",
    effort: str = "",
    permission: str = "",
    workspace_dir: Path | None = None,
    settings_json: str = "",
    system_prompt: str = "",
    mcp_url: str = "",
) -> list[str]:
    """Verified interactive CLI arguments for the pre-terminal settings launcher."""
    mod = model.strip() if model and not model.strip().startswith("-") else ""
    eff = effort.strip().lower()
    perm = permission.strip().lower()
    wdir = str(workspace_dir.resolve()) if workspace_dir is not None else ""
    use_mcp = bool(mcp_url and perm != "ask")

    if provider == "claude":
        args: list[str] = []
        if mod:
            args += ["--model", mod]
        if eff in ("low", "medium", "high", "xhigh", "max"):
            args += ["--effort", eff]
        if perm == "ask":
            args += ["--permission-mode", "plan"]
        elif perm == "accept_edits":
            args += ["--permission-mode", "acceptEdits"]
        elif perm == "approve_safe":
            from leafgit.agent_runner import _CLAUDE_SAFE_TOOLS

            # dontAsk refuses whatever is not listed, web search and file edits included
            args += ["--permission-mode", "dontAsk", "--allowedTools", _CLAUDE_SAFE_TOOLS]
        elif perm == "full":
            args += ["--dangerously-skip-permissions"]
        if wdir:
            args += ["--add-dir", wdir]
        if system_prompt:
            args += ["--append-system-prompt", system_prompt]
        if use_mcp:
            args += [
                "--mcp-config",
                json.dumps({"mcpServers": {"leafgit": {"type": "http", "url": mcp_url}}}),
            ]
        if settings_json:
            args += ["--settings", settings_json]
        return args

    if provider == "codex":
        args = []
        if mod:
            args += ["-m", mod]
        if eff in ("low", "medium", "high", "xhigh", "max"):
            mapped = "xhigh" if eff == "max" else eff
            args += ["-c", f'model_reasoning_effort="{mapped}"']
        if perm == "ask":
            args += ["-s", "read-only"]
        elif perm in ("accept_edits", "approve_safe"):
            args += ["-s", "workspace-write"]
        elif perm == "full":
            args += ["--dangerously-bypass-approvals-and-sandbox"]
        if use_mcp:
            args += ["-c", f'mcp_servers.leafgit.url="{mcp_url}"']
        if perm:  # a level picked in LeafGit; without one the CLI runs as configured
            args += ["-c", 'web_search="live"']  # Codex's own web search, live results
        if wdir:
            args += ["-C", wdir]
        return args

    if provider == "agy":
        args = []
        if mod:
            args += ["--model", mod]
        if eff in ("low", "medium", "high", "xhigh", "max") and not (
            mod and _AGY_BAKED_EFFORT_RE.search(mod)
        ):
            mapped = "xhigh" if eff == "max" else eff
            args += ["--effort", mapped]
        if perm == "ask":
            args += ["--sandbox", "--mode", "plan"]
        elif perm in ("accept_edits", "approve_safe"):
            args += ["--mode", "accept-edits"]
        elif perm == "full":
            args += ["--dangerously-skip-permissions", "--mode", "auto"]
        if wdir:
            args += ["--add-dir", wdir]
        return args

    if provider == "gemini":
        args = []
        if mod:
            args += ["-m", mod]
        if perm == "ask":
            args += ["--approval-mode", "plan"]
        elif perm in ("accept_edits", "approve_safe"):
            args += ["--approval-mode", "auto_edit"]
        elif perm == "full":
            args += ["--approval-mode", "yolo"]
        if wdir:
            args += ["--include-directories", wdir]
        return args

    if provider == "ollama":
        return ["run", mod] if mod else ["list"]

    return []


def plain_text(screen: str, *, typed_only: bool = False) -> str:
    """The screen without escape sequences.

    With `typed_only`, also without dim and inverse text: that is how Claude draws its
    placeholder, suggestion and cursor, which are not something the user typed.
    """
    out: list[str] = []
    dim = inverse = False
    start = 0
    for found in _SGR_OR_ESCAPE.finditer(screen):
        if not (typed_only and (dim or inverse)):
            out.append(screen[start : found.start()])
        else:
            out.append("\n" * screen[start : found.start()].count("\n"))
        start = found.end()
        if found.group(1) is None:
            continue
        codes = iter(found.group(1).replace(":", ";").split(";"))
        for code in codes:
            if code in ("38", "48", "58"):  # a colour: its parameters are not attributes
                for _ in range({"5": 1, "2": 3}.get(next(codes, ""), 0)):
                    next(codes, "")
            elif code in ("", "0"):
                dim = inverse = False
            elif code in ("2", "22"):
                dim = code == "2"
            elif code in ("7", "27"):
                inverse = code == "7"
    out.append(screen[start:])
    return "".join(out)


def ready_for_command(screen: str) -> bool:
    """Whether Claude waits at an empty input box (not working, asking, or half written)."""
    if re.search(r"esc to (interrupt|cancel)", plain_text(screen)):
        return False
    lines = [x for x in plain_text(screen, typed_only=True).splitlines() if x.strip()]
    return any(_EMPTY_PROMPT.match(line) for line in lines[-8:])


def remote_url(text: str) -> str:
    """The URL of the Remote Control session that is on now, or ''.

    Only a URL announced as Remote Control counts, not one quoted in a conversation.
    """
    for found in reversed(list(_URL.finditer(text))):
        before = text[max(0, found.start() - 300) : found.start()]
        announced = re.search(r"remote.?control|continue here, on your phone", before, re.I)
        if announced and not _NOT_REMOTE.search(found.group(0)):
            if _GONE.search(text, found.end()):
                return ""
            return found.group(0).rstrip(".,;:)]·")
    return ""


def read_screen(screen: str, history: str = "", *, remote: bool = True) -> tuple[str, str]:
    """What the terminal is at, and what to say about it.

    ('connected', url), ('error' | 'needs_input', what the CLI says), ('idle', '') at an empty
    input box, or ('waiting', ''). Remote Control is only looked for with `remote`.
    """
    shown = plain_text(screen)
    if remote:
        if url := remote_url(plain_text(history) or shown):
            return "connected", url
        lines = [line.strip() for line in shown.splitlines() if line.strip()]
        for index, line in enumerate(lines):
            if _FAILED.search(line):
                return "error", " ".join(lines[index : index + 3])[:600]
    if _ASKS.search(shown):
        return "needs_input", "The CLI is asking a question in the terminal. Answer it there."
    return ("idle" if ready_for_command(screen) else "waiting"), ""
