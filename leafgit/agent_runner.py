"""Run one turn of the user's own claude / agy / codex CLI for the Web UI and return its reply."""

from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import subprocess
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from leafgit.agent_usage import parse_claude_rate_limit_event
from leafgit.chat_terminal import COMMANDS
from leafgit.language import writing_rule

TIMEOUT = 300
_ALIASES = {
    "claude": "claude",
    "agy": "agy",
    "antigravity": "agy",
    "codex": "codex",
    "gemini": "gemini",
    "ollama": "ollama",
}
_NO_CONVERSATION = ("No conversation found", "no rollout found")  # claude, codex
_RATE_LIMIT_RE = re.compile(
    r"\b429\b|rate[ _-]?limit|too many requests|quota exceeded|resource_exhausted",
    re.IGNORECASE,
)
_VALID_EFFORTS = frozenset({"low", "medium", "high", "max"})
_CLAUDE_SAFE_TOOLS = (
    "Edit,Write,Read,Grep,Glob,"
    "Bash(pdflatex:*),Bash(xelatex:*),Bash(lualatex:*),Bash(latexmk:*),"
    "Bash(bibtex:*),Bash(biber:*),Bash(chktex:*),"
    "Bash(git status:*),Bash(git diff:*),Bash(git log:*)"
)


class AgentError(Exception):
    """The CLI gave no reply; the message is shown to the user."""


def _env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k != "LEAFGIT_AUTH_TOKEN"}


def _run(
    argv: list[str],
    cwd: Path,
    timeout: int,
    on_start: Callable[[subprocess.Popen[str]], None] | None = None,
) -> tuple[int, str, str]:
    try:
        # Its own session and no stdin: the CLI cannot sit waiting for an answer.
        proc = subprocess.Popen(
            argv,
            cwd=str(cwd),
            env=_env(),
            text=True,
            errors="replace",
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
    except FileNotFoundError as exc:
        raise AgentError(
            f"'{argv[0]}' is not on the server's PATH. Install it, then `lgit down; lgit up`."
        ) from exc
    except OSError as exc:
        raise AgentError(f"Could not start '{argv[0]}': {exc}") from exc
    if on_start is not None:
        on_start(proc)  # lets the caller stop a turn nobody waits for
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)  # its helpers hold the pipes too
        proc.communicate()
        raise AgentError(f"'{argv[0]}' did not answer within {timeout} seconds.") from exc
    return proc.returncode, out.strip(), err.strip()


# What each CLI may do in a turn. "text" only answers (the selection editor), "ask" also reads the
# paper and changes nothing (the `/ask` command), "agent" is the author's own agent with no limit:
# it edits files, runs commands and uses the MCP servers the CLI has, as in a terminal.
_LIMITS: dict[str, dict[str, list[str]]] = {
    "claude": {
        "text": ["--tools", "", "--strict-mcp-config", "--no-session-persistence"],
        "suggest": ["--tools", "", "--strict-mcp-config", "--no-session-persistence"],
        "ask": ["--tools", "Read,Grep,Glob", "--strict-mcp-config"],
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
        "agent": ["--mode", "accept-edits"],
    },
    "gemini": {
        "text": ["--approval-mode", "plan"],
        "suggest": ["--approval-mode", "plan"],
        "ask": ["--approval-mode", "plan"],
        "agent": ["--approval-mode", "auto_edit"],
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


def split_command(message: str) -> tuple[str, str]:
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
    if name in TERMINAL_COMMANDS:
        raise AgentError(
            f"{name} only works in a live terminal session, not in this chat. "
            "Open the CLI Terminal, start the agent there and type it."
        )
    return "agent", message  # a plain request, a skill or a custom command of the CLI


def _effort_flags(provider: str, effort: str | None) -> list[str]:
    lvl = (effort or "").strip().lower()
    if lvl not in _VALID_EFFORTS or provider == "gemini":
        return []
    if provider == "codex":
        mapped = "xhigh" if lvl == "max" else lvl
        return ["-c", f'model_reasoning_effort="{mapped}"']
    return ["--effort", lvl]


def _permission_flags(provider: str, permission: str | None, mode: str) -> list[str]:
    if mode != "agent" or not permission:
        return list(_LIMITS[provider].get(mode, []))
    level = permission.strip().lower()
    if provider == "claude":
        if level == "ask":
            return ["--tools", "Read,Grep,Glob", "--strict-mcp-config"]
        if level == "accept_edits":
            return ["--permission-mode", "acceptEdits"]
        if level == "approve_safe":
            return ["--permission-mode", "default", "--allowedTools", _CLAUDE_SAFE_TOOLS]
        return ["--dangerously-skip-permissions"]
    if provider == "codex":
        if level == "ask":
            return ["--sandbox", "read-only"]
        if level in ("accept_edits", "approve_safe"):
            return ["--sandbox", "workspace-write"]
        return ["--dangerously-bypass-approvals-and-sandbox"]
    if provider == "agy":
        if level == "ask":
            return ["--sandbox", "--mode", "plan"]
        if level in ("accept_edits", "approve_safe"):
            return ["--mode", "accept-edits"]
        return ["--dangerously-skip-permissions", "--mode", "auto"]
    if level == "ask":
        return ["--approval-mode", "plan"]
    if level in ("accept_edits", "approve_safe"):
        return ["--approval-mode", "auto_edit"]
    return ["--approval-mode", "yolo"]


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
) -> list[list[str]]:
    """The command to try, and for a chat the one that starts its conversation."""
    pick = ["--model", model] if model and not model.startswith("-") else []
    limits = _permission_flags(provider, permission, mode)
    eff = _effort_flags(provider, effort)
    if provider == "codex":
        if mode in ("text", "suggest"):
            return [["codex", "exec", *limits, *pick, *eff, "--", prompt]]
        fresh = ["codex", "exec", *limits, *pick, *eff, "--json", "--", prompt]
        if not known:
            return [fresh]
        if mode == "ask" or permission == "ask":  # `exec resume` has no --sandbox
            limits = ["-c", 'sandbox_mode="read-only"']
        return [
            ["codex", "exec", "resume", *limits, *pick, *eff, "--json", known, "--", prompt],
            fresh,
        ]
    if provider == "agy":
        # agy takes the prompt only as the value of -p.
        base = ["agy", "-p", prompt, "--output-format", "json", *limits, *pick, *eff]
        return [[*base, "--conversation", known] if known else base]
    if provider == "gemini":
        fmt = [] if mode in ("text", "suggest") else ["-o", "stream-json"]
        base = ["gemini", "-p", prompt, *fmt, *limits, *pick]
        return [[*base, "--resume", known] if known else base]
    stream = [] if mode in ("text", "suggest") else ["--output-format", "stream-json", "--verbose"]
    base = ["claude", "-p", *pick, *eff, *stream, *limits]
    tail = ["--", prompt]  # everything after "--" is read as prompt text
    if mode in ("text", "suggest"):
        return [[*base, *tail]]
    try:
        sid = str(uuid.UUID(session_uid))  # LeafGit chat ids are UUIDs without dashes
    except ValueError:
        return [[*base, *tail]]
    return [[*base, "--resume", sid, *tail], [*base, "--session-id", sid, *tail]]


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
    on_start: Callable[[subprocess.Popen[str]], None] | None = None,
    on_usage: Callable[[list[dict[str, Any]]], object] | None = None,
    on_tokens: Callable[[dict[str, int]], object] | None = None,
    on_rate_limit: Callable[[str], object] | None = None,
) -> str:
    """One reply from the CLI or local Ollama daemon. `conversations` keeps CLI session ids."""
    name = _ALIASES.get(provider.strip().lower())
    if name is None:
        raise AgentError(f"Unknown agent: {provider!r}.")
    if name == "ollama":
        from leafgit.ollama_client import run_ollama_turn

        return run_ollama_turn(
            prompt,
            cwd,
            model=model,
            mode=mode or "agent",
            history=history,
            timeout=timeout,
            on_tokens=on_tokens,
        )
    known = (conversations or {}).get(session_uid, "")
    commands = _commands(
        name, prompt, session_uid, model, mode, known, effort=effort, permission=permission
    )
    for argv in commands:
        code, out, err = _run(argv, cwd, timeout, on_start)
        if code == 0 or not any(missing in out + err for missing in _NO_CONVERSATION):
            break
    if name == "codex" and mode not in ("text", "suggest"):
        out, err = _codex_reply(out, err, session_uid, conversations, on_tokens=on_tokens)
    if name == "claude" and mode not in ("text", "suggest"):
        out = _claude_reply(out, on_usage=on_usage, on_tokens=on_tokens)
    if code != 0:
        detail = (err or out)[-1500:]
        if on_rate_limit is not None and _RATE_LIMIT_RE.search(detail):
            on_rate_limit(detail[:300])
        raise AgentError(f"{name} failed (exit {code}): {detail}")
    if name == "agy":
        out = _agy_reply(out, session_uid, conversations, on_tokens=on_tokens)
    if name == "gemini" and mode not in ("text", "suggest"):
        out = _gemini_reply(out, session_uid, conversations, on_tokens=on_tokens)
    if not out:
        raise AgentError(f"{name} returned an empty reply. {err[-1500:]}".strip())
    return out


def _extract_tokens(usage: Any) -> dict[str, int] | None:
    if not isinstance(usage, dict):
        return None
    inp = int(usage.get("input_tokens") or 0)
    cache = int(
        usage.get("cache_read_input_tokens")
        or usage.get("cached_input_tokens")
        or usage.get("cache_read_tokens")
        or 0
    )
    out = int(usage.get("output_tokens") or 0)
    total = inp + cache
    if total <= 0 and out <= 0:
        return None
    return {
        "input_tokens": inp,
        "cache_read_tokens": cache,
        "output_tokens": out,
        "context_tokens": total,
    }


def _claude_reply(
    stdout: str,
    *,
    on_usage: Callable[[list[dict[str, Any]]], object] | None = None,
    on_tokens: Callable[[dict[str, int]], object] | None = None,
) -> str:
    """Extract reply text, `rate_limit_event` windows, and token usage from Claude stream-json."""
    events: list[dict[str, Any]] = []
    for line in stdout.splitlines():
        with contextlib.suppress(ValueError):
            if isinstance(event := json.loads(line), dict) and "type" in event:
                events.append(event)
    if not events:
        return stdout
    rate_windows: list[dict[str, Any]] = []
    result_text: str | None = None
    assistant_chunks: list[str] = []
    tokens: dict[str, int] | None = None
    for event in events:
        etype = event.get("type")
        if etype == "rate_limit_event":
            rate_windows.extend(parse_claude_rate_limit_event(event))
        elif etype == "result":
            if isinstance(event.get("result"), str):
                result_text = event["result"].strip()
            if found := _extract_tokens(event.get("usage")):
                tokens = found
        elif etype == "assistant":
            message = event.get("message")
            if isinstance(message, dict):
                if found := _extract_tokens(message.get("usage")):
                    tokens = found
                content = message.get("content")
                if isinstance(content, list):
                    for block in content:
                        if isinstance(block, dict) and block.get("type") == "text":
                            text = str(block.get("text") or "").strip()
                            if text:
                                assistant_chunks.append(text)
    if rate_windows and on_usage is not None:
        on_usage(rate_windows)
    if tokens and on_tokens is not None:
        on_tokens(tokens)
    if result_text is not None:
        return result_text
    return "\n".join(assistant_chunks).strip()


def _codex_reply(
    stdout: str,
    stderr: str,
    session_uid: str,
    conversations: dict[str, str] | None,
    *,
    on_tokens: Callable[[dict[str, int]], object] | None = None,
) -> tuple[str, str]:
    """(reply, errors) of `codex exec --json`, noting its thread id and token usage."""
    events = []
    for line in stdout.splitlines():
        with contextlib.suppress(ValueError):
            if isinstance(event := json.loads(line), dict) and "type" in event:
                events.append(event)
    if not events:
        return stdout, stderr
    replies, errors = [], []
    tokens: dict[str, int] | None = None
    for event in events:
        item = event.get("item") or {}
        if event["type"] == "thread.started":
            thread = str(event.get("thread_id") or "")
            if conversations is not None and session_uid and thread[:1] not in ("", "-"):
                conversations[session_uid] = thread
        elif event["type"] == "item.completed" and item.get("type") == "agent_message":
            replies.append(str(item.get("text", "")).strip())
        elif event["type"] == "turn.completed":
            if found := _extract_tokens(event.get("usage")):
                tokens = found
        elif event["type"] in ("error", "turn.failed"):
            failure = event.get("error") or event
            errors.append(str(failure.get("message", "")))
    if tokens and on_tokens is not None:
        on_tokens(tokens)
    return (replies[-1] if replies else ""), "\n".join([*errors, stderr]).strip()


def _agy_reply(
    stdout: str,
    session_uid: str,
    conversations: dict[str, str] | None,
    *,
    on_tokens: Callable[[dict[str, int]], object] | None = None,
) -> str:
    try:
        data = json.loads(stdout)
        reply = str(data["response"]).strip()
    except (ValueError, KeyError, TypeError):
        return stdout
    conversation = str(data.get("conversation_id") or "")
    if conversations is not None and session_uid and conversation[:1] not in ("", "-"):
        conversations[session_uid] = conversation
    if (tokens := _extract_tokens(data.get("usage"))) and on_tokens is not None:
        on_tokens(tokens)
    return reply


def _gemini_reply(
    stdout: str,
    session_uid: str,
    conversations: dict[str, str] | None,
    *,
    on_tokens: Callable[[dict[str, int]], object] | None = None,
) -> str:
    """Extract reply, session id, and token usage from `gemini -o stream-json` or plain text."""
    events: list[dict[str, Any]] = []
    for line in stdout.splitlines():
        with contextlib.suppress(ValueError):
            if isinstance(obj := json.loads(line), dict):
                events.append(obj)
    if not events:
        return stdout
    chunks: list[str] = []
    tokens: dict[str, int] | None = None
    for event in events:
        sid = str(event.get("session_id") or "")
        if conversations is not None and session_uid and sid[:1] not in ("", "-"):
            conversations[session_uid] = sid
        if isinstance(event.get("response"), str) and event["response"].strip():
            chunks.append(event["response"].strip())
        elif event.get("type") == "message" and event.get("role") == "assistant":
            text = str(event.get("content") or "").strip()
            if text:
                chunks.append(text)
        if found := _extract_tokens(event.get("stats") or event.get("usage")):
            tokens = found
    if tokens and on_tokens is not None:
        on_tokens(tokens)
    return "\n".join(chunks).strip() if chunks else stdout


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
