"""WL01: agents may look things up on the web at every level that works on the paper.

`claude -p` refuses a tool that is not allowed (nobody is there to approve), so WebSearch and
WebFetch must be in the allowlist of Accept edits, Approve for me and Ask. Codex gets its own
live web search. The selection editor and ghost text stay without tools.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from leafgit import agent_runner, chat_terminal


def _flag(argv: list[str], name: str) -> str:
    return argv[argv.index(name) + 1]


@pytest.mark.parametrize("level", ["accept_edits", "approve_safe"])
def test_claude_editing_levels_allow_web_search(level: str) -> None:
    flags = agent_runner._permission_flags("claude", level, "agent")
    allowed = _flag(flags, "--allowedTools").split(",")
    assert {"WebSearch", "WebFetch"} <= set(allowed)
    # editing comes from the mode or from rules for folders, never for the whole computer
    assert not {"Edit", "Write"} & set(allowed)


def test_claude_read_only_levels_search_but_do_not_write() -> None:
    for flags in (
        agent_runner._permission_flags("claude", "ask", "agent"),
        agent_runner._permission_flags("claude", None, "ask"),  # the /leafgit-ask command
    ):
        tools = _flag(flags, "--tools").split(",")
        assert {"WebSearch", "WebFetch"} <= set(tools) and "Write" not in tools
        assert _flag(flags, "--allowedTools") == "WebSearch,WebFetch"
    # the read-only list is copied, never shared with a caller that changes it
    agent_runner._permission_flags("claude", "ask", "agent").append("--x")
    assert "--x" not in agent_runner._permission_flags("claude", "ask", "agent")


def test_claude_text_and_ghost_text_keep_no_tools() -> None:
    for mode in ("text", "suggest"):
        assert _flag(agent_runner._permission_flags("claude", None, mode), "--tools") == ""


def test_codex_chat_turns_have_live_web_search(tmp_path: Path) -> None:
    web = 'web_search="live"'
    fresh = agent_runner._commands("codex", "hi", "", None, "agent", "", permission="accept_edits")
    assert web in fresh[0]
    resumed = agent_runner._commands(
        "codex", "hi", "", None, "ask", "thread-1", workspace_dir=tmp_path
    )
    assert all(web in argv for argv in resumed)
    assert web not in agent_runner._commands("codex", "hi", "", None, "text", "")[0]


def test_terminals_allow_web_search() -> None:
    claude = chat_terminal.interactive_cli_args("claude", permission="approve_safe")
    assert _flag(claude, "--permission-mode") == "dontAsk"
    assert "WebSearch" in _flag(claude, "--allowedTools").split(",")
    codex = chat_terminal.interactive_cli_args("codex", permission="accept_edits")
    assert 'web_search="live"' in codex
