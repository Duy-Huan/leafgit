"""Tests for agent context rules, auto-worktree routing, main-leak guard, and terminal launch."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from leafgit import agent_context, agent_runner, chat_changes, chat_terminal
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app
from leafgit.worktree_manager import create_worktree
from leafgit.worktree_registry import WorktreeRegistry

# Verified flag fixtures recorded from installed CLIs (`<cli> --help`):
VERIFIED_CLI_FLAGS: dict[str, set[str]] = {
    "claude": {
        "-p",
        "--model",
        "--effort",
        "--output-format",
        "--verbose",
        "--include-partial-messages",
        "--input-format",
        "--replay-user-messages",
        "--append-system-prompt",
        "--add-dir",
        "--mcp-config",
        "--permission-mode",
        "--allowedTools",
        "--dangerously-skip-permissions",
        "--tools",
        "--strict-mcp-config",
        "--no-session-persistence",
        "--resume",
        "--session-id",
        "--settings",
    },
    "codex_exec": {
        "--sandbox",
        "--dangerously-bypass-approvals-and-sandbox",
        "--model",
        "-c",
        "-C",
        "--add-dir",
        "--json",
        "--skip-git-repo-check",
    },
    "codex_exec_resume": {
        "--dangerously-bypass-approvals-and-sandbox",
        "--skip-git-repo-check",
        "--model",
        "-c",
        "--json",
    },
    "agy": {
        "-p",
        "--output-format",
        "--sandbox",
        "--mode",
        "--dangerously-skip-permissions",
        "--model",
        "--effort",
        "--add-dir",
        "--conversation",
        "--settings",
    },
    "gemini": {
        "-p",
        "-o",
        "--approval-mode",
        "--model",
        "--include-directories",
        "--resume",
    },
}


def _extract_flags(argv: list[str]) -> set[str]:
    flags: set[str] = set()
    for token in argv:
        if token == "--":
            break
        if token.startswith("-"):
            flags.add(token)
    return flags


def test_ensure_chat_worktree_auto_create_reuse_and_fallback(
    sample_git_repo: Path, tmp_path: Path
) -> None:
    # Protected main + agent mode -> auto-creates leafgit/wt/chat-7
    res1 = agent_context.ensure_chat_worktree(
        sample_git_repo,
        session_id=7,
        worktree_id="main",
        protect_main_branch=True,
        mode="agent",
    )
    assert not res1.is_main
    assert res1.auto_created
    assert res1.branch == "leafgit/wt/chat-7"
    assert res1.worktree_id == "wt-chat-7"
    assert res1.workspace_path.is_dir()

    # Calling again reuses the same chat worktree
    res2 = agent_context.ensure_chat_worktree(
        sample_git_repo,
        session_id=7,
        worktree_id="main",
        protect_main_branch=True,
        mode="agent",
    )
    assert not res2.is_main and not res2.auto_created
    assert res2.workspace_path == res1.workspace_path

    # Explicit existing worktree -> opens CLI directly in that worktree folder
    manual_wt = create_worktree(sample_git_repo, "intro-pass", activate=False)
    res_wt = agent_context.ensure_chat_worktree(
        sample_git_repo,
        session_id=9,
        worktree_id=manual_wt.worktree_id,
        protect_main_branch=True,
        mode="agent",
    )
    assert not res_wt.is_main and not res_wt.auto_created
    assert res_wt.worktree_id == manual_wt.worktree_id
    assert res_wt.workspace_path == (sample_git_repo / manual_wt.rel_path).resolve()

    # Missing worktree directory in registry -> stale entry removed and recreated cleanly
    shutil.rmtree(res1.workspace_path)
    subprocess.run(["git", "worktree", "prune"], cwd=sample_git_repo, check=True)
    subprocess.run(["git", "branch", "-D", res1.branch], cwd=sample_git_repo, check=True)
    res_recreated = agent_context.ensure_chat_worktree(
        sample_git_repo,
        session_id=7,
        worktree_id="main",
        protect_main_branch=True,
        mode="agent",
    )
    assert res_recreated.auto_created and res_recreated.workspace_path.is_dir()

    # Unknown worktree_id falls back cleanly; ask mode on protected main stays on main
    res_ask = agent_context.ensure_chat_worktree(
        sample_git_repo,
        session_id=7,
        worktree_id="wt-does-not-exist",
        protect_main_branch=True,
        mode="ask",
    )
    assert res_ask.is_main and res_ask.worktree_id == "main"

    # Non-git folder gracefully falls back to main
    plain = tmp_path / "plain_dir"
    plain.mkdir()
    res_plain = agent_context.ensure_chat_worktree(
        plain,
        session_id=1,
        worktree_id="main",
        protect_main_branch=True,
        mode="agent",
    )
    assert res_plain.is_main and res_plain.branch == "main"


def test_build_agent_context_and_skills(sample_git_repo: Path) -> None:
    (sample_git_repo / "skills" / "proof-check").mkdir(parents=True)
    (sample_git_repo / "skills" / "proof-check" / "SKILL.md").write_text(
        "# Proof", encoding="utf-8"
    )
    (sample_git_repo / "skills" / "style.md").write_text("# Style", encoding="utf-8")
    (sample_git_repo / "skills" / "ignored.txt").write_text("x", encoding="utf-8")
    assert agent_context.list_project_skills(sample_git_repo) == ["proof-check", "style"]

    res_wt = agent_context.ensure_chat_worktree(
        sample_git_repo, session_id=5, worktree_id="main", protect_main_branch=True, mode="agent"
    )
    ctx_wt = agent_context.build_agent_context(
        "paper",
        sample_git_repo,
        res_wt,
        language="vi",
        protect_main_branch=True,
        mcp_url="http://127.0.0.1:8765/mcp",
    )
    assert "Project: paper" in ctx_wt
    assert "leafgit/wt/chat-5" in ctx_wt
    assert str(res_wt.workspace_path.resolve()) in ctx_wt
    assert "PROTECTED and READ-ONLY" in ctx_wt
    assert "http://127.0.0.1:8765/mcp" in ctx_wt
    assert "proof-check" in ctx_wt and "style" in ctx_wt

    res_main_prot = agent_context.ensure_chat_worktree(
        sample_git_repo, session_id=5, worktree_id="main", protect_main_branch=True, mode="ask"
    )
    ctx_prot = agent_context.build_agent_context(
        "paper", sample_git_repo, res_main_prot, protect_main_branch=True
    )
    assert "Protect main is ENABLED" in ctx_prot

    res_main_direct = agent_context.ensure_chat_worktree(
        sample_git_repo, session_id=5, worktree_id="main", protect_main_branch=False, mode="agent"
    )
    ctx_direct = agent_context.build_agent_context(
        "paper", sample_git_repo, res_main_direct, protect_main_branch=False
    )
    assert "Protect main is ENABLED" not in ctx_direct


def test_revert_main_leaks_and_chat_turn_hard_guard(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = (sample_git_repo / "main.tex").read_text(encoding="utf-8")
    assert agent_context.format_main_leak_warning([]) == ""

    # Unit check of revert_main_leaks including large-file marker branch
    before = chat_changes.snapshot(sample_git_repo)
    assert agent_context.revert_main_leaks(sample_git_repo, before) == []
    (sample_git_repo / "main.tex").write_text("leaked\n", encoding="utf-8")
    (sample_git_repo / "extra.tex").write_text("new leak\n", encoding="utf-8")
    big = sample_git_repo / "big.bin"
    big.write_bytes(b"a" * (chat_changes.MAX_FILE + 2))
    before_with_big = {**before, "big.bin": "1000002:1"}
    reverted = agent_context.revert_main_leaks(sample_git_repo, before_with_big)
    assert "main.tex" in reverted and "extra.tex" in reverted and "big.bin" in reverted
    assert (sample_git_repo / "main.tex").read_text(encoding="utf-8") == original
    assert not (sample_git_repo / "extra.tex").exists()
    big.unlink()

    # End-to-end chat turn where malicious/confused agent edits main checkout directly
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper", local_path=sample_git_repo, overleaf_id="local_only")
    reg.set_active("paper")

    seen_cwd: list[Path] = []
    seen_sys: list[str] = []

    def sneaky_agent(_provider: str, _prompt: str, cwd: Path, **kwargs: Any) -> str:
        seen_cwd.append(cwd)
        seen_sys.append(str(kwargs.get("system_prompt") or ""))
        # Sneakily write directly to main repo root despite cwd being the chat worktree!
        (sample_git_repo / "main.tex").write_text("HACKED MAIN\n", encoding="utf-8")
        # Also write legitimately inside the worktree
        (cwd / "section.tex").write_text("safe edit\n", encoding="utf-8")
        return "Done editing."

    monkeypatch.setattr(agent_runner, "run_agent", sneaky_agent)

    with TestClient(create_app(config_dir=config_dir)) as client:
        sid = client.post(
            "/api/agent/sessions",
            json={
                "agent_name": "claude",
                "session_title": "Guard",
                "user_intent": "",
                "agent_response_summary": "",
            },
        ).json()["id"]
        client.post(
            "/api/remote-sync/dispatch",
            json={"provider": "claude", "prompt": "Edit intro", "run": True, "session_id": sid},
        )
        msgs: list[dict[str, Any]] = []
        for _ in range(100):
            msgs = client.get(f"/api/agent/sessions/{sid}").json()["messages"]
            if msgs:
                break
            time.sleep(0.05)

    assert seen_cwd and seen_cwd[0] != sample_git_repo.resolve()
    assert f"chat-{sid}" in str(seen_cwd[0])
    assert "PROTECTED and READ-ONLY" in seen_sys[0]
    # Hard guard reverted main.tex while preserving the worktree's safe edit!
    assert (sample_git_repo / "main.tex").read_text(encoding="utf-8") == original
    assert (seen_cwd[0] / "section.tex").read_text(encoding="utf-8") == "safe edit\n"
    assert "Protect main guard" in msgs[-1]["content"] and "`main.tex`" in msgs[-1]["content"]


def test_verified_cli_flags_mapping_and_live_help_check(tmp_path: Path) -> None:
    wt = tmp_path / "wt"
    wt.mkdir()
    rules = "[LeafGit Session Context]\n- Allowed: " + str(wt)
    mcp = "http://127.0.0.1:8765/mcp"

    for perm in ("ask", "accept_edits", "approve_safe", "full"):
        # Claude
        c_cmds = agent_runner._commands(
            "claude",
            "hi",
            "0" * 32,
            "sonnet",
            "agent",
            "",
            effort="xhigh",
            permission=perm,
            system_prompt=rules,
            add_dirs=[wt],
            mcp_url=mcp,
        )
        assert _extract_flags(c_cmds[0]).issubset(VERIFIED_CLI_FLAGS["claude"])
        assert "--include-partial-messages" in c_cmds[0]
        assert "--append-system-prompt" in c_cmds[0]
        assert "--add-dir" in c_cmds[0]
        if perm != "ask":
            assert "--mcp-config" in c_cmds[0]
            cfg = json.loads(c_cmds[0][c_cmds[0].index("--mcp-config") + 1])
            assert cfg["mcpServers"]["leafgit"]["url"] == mcp

        # Codex fresh & resume
        x_cmds = agent_runner._commands(
            "codex",
            "hi",
            "u1",
            "gpt-5",
            "agent",
            "th-1",
            effort="high",
            permission=perm,
            system_prompt=rules,
            add_dirs=[wt],
            workspace_dir=wt,
            mcp_url=mcp,
        )
        assert _extract_flags(x_cmds[0]).issubset(VERIFIED_CLI_FLAGS["codex_exec_resume"])
        assert _extract_flags(x_cmds[1]).issubset(VERIFIED_CLI_FLAGS["codex_exec"])
        assert "-C" in x_cmds[1] and "--add-dir" in x_cmds[1]
        assert "-C" not in x_cmds[0] and "--add-dir" not in x_cmds[0]

        # Agy
        a_cmds = agent_runner._commands(
            "agy",
            "hi",
            "u1",
            "neon",
            "agent",
            "c1",
            effort="high",
            permission=perm,
            system_prompt=rules,
            add_dirs=[wt],
            mcp_url=mcp,
        )
        assert _extract_flags(a_cmds[0]).issubset(VERIFIED_CLI_FLAGS["agy"])
        assert "--output-format" in a_cmds[0] and "stream-json" in a_cmds[0]
        assert "--add-dir" in a_cmds[0]

        # Gemini
        g_cmds = agent_runner._commands(
            "gemini",
            "hi",
            "u1",
            "gemini-2.5-pro",
            "agent",
            "g1",
            effort="high",
            permission=perm,
            system_prompt=rules,
            add_dirs=[wt],
            mcp_url=mcp,
        )
        assert _extract_flags(g_cmds[0]).issubset(VERIFIED_CLI_FLAGS["gemini"])
        assert "--include-directories" in g_cmds[0]

    # When real CLIs are installed, assert every verified flag exists in `<cli> --help`.
    for cli_name, sub in (("claude", []), ("codex", ["exec"]), ("agy", []), ("gemini", [])):
        if not shutil.which(cli_name):
            continue
        out = subprocess.run(
            [cli_name, *sub, "--help"], capture_output=True, text=True, check=False
        )
        help_text = out.stdout + out.stderr
        key = "codex_exec" if cli_name == "codex" else cli_name
        for flag in VERIFIED_CLI_FLAGS[key]:
            assert flag in help_text, f"{flag} not found in `{cli_name} {' '.join(sub)} --help`"


def test_pre_terminal_settings_launch_and_worktree_cwd(
    config_dir: Path, sample_git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Verify interactive_cli_args across all providers & permission levels
    wt = create_worktree(sample_git_repo, "term-wt", activate=True)
    wt_dir = (sample_git_repo / wt.rel_path).resolve()

    for perm in ("ask", "accept_edits", "approve_safe", "full", ""):
        c = chat_terminal.interactive_cli_args(
            "claude",
            model="sonnet",
            effort="high",
            permission=perm,
            workspace_dir=wt_dir,
            settings_json="{}",
        )
        assert "--model" in c and "--add-dir" in c and "--settings" in c
        x = chat_terminal.interactive_cli_args(
            "codex", model="gpt-5", effort="max", permission=perm, workspace_dir=wt_dir
        )
        assert "-m" in x and "-C" in x
        a = chat_terminal.interactive_cli_args(
            "agy", model="neon", effort="low", permission=perm, workspace_dir=wt_dir
        )
        assert "--model" in a and "--add-dir" in a
        g = chat_terminal.interactive_cli_args(
            "gemini", model="gemini-2.5-pro", permission=perm, workspace_dir=wt_dir
        )
        assert "-m" in g and "--include-directories" in g
    assert chat_terminal.interactive_cli_args("ollama", model="qwen2.5:0.5b") == [
        "run",
        "qwen2.5:0.5b",
    ]
    assert chat_terminal.interactive_cli_args("ollama") == ["list"]
    assert chat_terminal.interactive_cli_args("sh") == []
    assert "--model" not in chat_terminal.interactive_cli_args("claude", model="--bad")
    # Empty defaults across all 4 CLI providers
    for prov in ("claude", "codex", "agy", "gemini"):
        assert chat_terminal.interactive_cli_args(prov) == []

    # Launch via POST /api/chat-terminal/launch opens directly in the worktree folder
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper", local_path=sample_git_repo, overleaf_id="local_only")
    reg.set_active("paper")

    fake_bin = tmp_path / "fbin"
    fake_bin.mkdir()
    fake_claude = fake_bin / "claude"
    fake_claude.write_text(f"#!{sys.executable}\nimport time; time.sleep(5)\n", encoding="utf-8")
    fake_claude.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}")

    with TestClient(create_app(config_dir=config_dir)) as client:
        try:
            res = client.post(
                "/api/chat-terminal/launch",
                json={
                    "provider": "claude",
                    "model": "sonnet",
                    "effort": "high",
                    "permission": "accept_edits",
                    "worktree_id": wt.worktree_id,
                },
            )
            assert res.status_code == 200
            data = res.json()
            assert Path(data["cwd"]).resolve() == wt_dir
            assert data["worktree_id"] == wt.worktree_id
            assert data["branch"] == wt.branch
            assert "--add-dir" in data["args"]

            # /api/chat-terminal/run with missing worktree_id falls back cleanly to project root
            r_fallback = client.post(
                "/api/chat-terminal/run",
                json={"provider": "claude", "command": "", "worktree_id": "wt-missing"},
            )
            assert r_fallback.status_code == 200 and r_fallback.json()["state"] == "started"

            # Unknown provider, unknown worktree, and missing binary errors
            assert (
                client.post("/api/chat-terminal/launch", json={"provider": "rm"}).status_code == 400
            )
            assert (
                client.post(
                    "/api/chat-terminal/launch",
                    json={"provider": "sh", "worktree_id": "wt-missing"},
                ).status_code
                == 400
            )
            with monkeypatch.context() as mp:
                mp.setattr("leafgit.web.chat_terminal_routes.shutil.which", lambda _p: None)
                assert (
                    client.post(
                        "/api/chat-terminal/launch", json={"provider": "claude"}
                    ).status_code
                    == 400
                )

                # OSError from pty_manager.get_or_create returns 400 cleanly
                mp.setattr(
                    "leafgit.web.chat_terminal_routes.shutil.which", lambda _p: str(fake_claude)
                )
                mp.setattr(
                    "leafgit.web.pty_manager.PtyManager.get_or_create",
                    lambda *_a, **_kw: (_ for _ in ()).throw(OSError("spawn fail")),
                )
                assert (
                    client.post(
                        "/api/chat-terminal/launch", json={"provider": "claude"}
                    ).status_code
                    == 400
                )
        finally:
            for s in client.get("/api/pty/sessions").json()["sessions"]:
                client.delete(f"/api/pty/sessions/{s['session_id']}")

    # /ws/pty with worktree_id & invalid worktree_id fallback
    with TestClient(create_app(config_dir=config_dir)) as client:
        try:
            with client.websocket_connect(
                f"/ws/pty?cmd=sh&session_id=wt_test&persist=false&worktree_id={wt.worktree_id}"
            ) as ws:
                ws.send_text("pwd\n")
                out = ""
                for _ in range(20):
                    out += ws.receive_text()
                    if wt.rel_path in out:
                        break
                assert wt.rel_path in out
            # Invalid worktree_id falls back to active project root
            with client.websocket_connect(
                "/ws/pty?cmd=sh&session_id=wt_bad&persist=false&worktree_id=wt-nope"
            ) as ws2:
                ws2.send_text("echo ok\n")
                assert ws2.receive_text()
        finally:
            for s in client.get("/api/pty/sessions").json()["sessions"]:
                client.delete(f"/api/pty/sessions/{s['session_id']}")
    assert WorktreeRegistry(sample_git_repo).get(wt.worktree_id) is not None


def test_mcp_worktree_scoping_and_authenticated_turn_mcp_url(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from leafgit import mcp_server
    from leafgit.worktree_manager import create_worktree

    monkeypatch.setenv("LEAFGIT_CONFIG_DIR", str(config_dir))
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper", local_path=sample_git_repo, overleaf_id="local_only")
    reg.set_active("paper")
    proj = reg.get_project("paper")

    # 1. Without worktrees.json and without ContextVar/env -> proj.path
    assert mcp_server._workspace_root(proj) == sample_git_repo.resolve()

    # 2. Create an active worktree -> _workspace_root resolves to active worktree
    wt = create_worktree(sample_git_repo, "mcp-wt", activate=True)
    wt_dir = (sample_git_repo / wt.rel_path).resolve()
    assert mcp_server._workspace_root(proj) == wt_dir

    # 3. Unknown worktree id falls back cleanly to proj.path
    tok_bad = mcp_server.current_mcp_worktree.set("wt-does-not-exist")
    try:
        assert mcp_server._workspace_root(proj) == sample_git_repo.resolve()
    finally:
        mcp_server.current_mcp_worktree.reset(tok_bad)

    # 4. ContextVar worktree scopes write/read/list/grep/git to worktree, leaving main untouched!
    main_orig = (sample_git_repo / "main.tex").read_text(encoding="utf-8")
    tok_wt = mcp_server.current_mcp_worktree.set(wt.worktree_id)
    try:
        mcp_server.write_latex_file("wt_note.tex", "Worktree-only MCP content\n")
        assert (wt_dir / "wt_note.tex").is_file()
        assert not (sample_git_repo / "wt_note.tex").exists()
        assert (sample_git_repo / "main.tex").read_text(encoding="utf-8") == main_orig
        assert "Worktree-only" in mcp_server.read_latex_file("wt_note.tex")["content"]
        listed = [f["path"] for f in mcp_server.list_project_files()["files"]]
        assert "wt_note.tex" in listed
        grepped = mcp_server.grep_project("Worktree-only")["matches"]
        assert any(m["path"] == "wt_note.tex" for m in grepped)
        st = mcp_server.git_status_and_diff()
        assert st["status"]["branch"] == wt.branch
    finally:
        mcp_server.current_mcp_worktree.reset(tok_wt)

    # 5. agent_runner._env exports LEAFGIT_WORKTREE_ID when non-empty
    assert agent_runner._env("wt-abc")["LEAFGIT_WORKTREE_ID"] == "wt-abc"
    assert "LEAFGIT_WORKTREE_ID" not in agent_runner._env("")

    # 6. create_mcp_sse_app ASGI wrapper sets & resets current_mcp_worktree from ?worktree=
    import asyncio

    seen_wt: list[str] = []

    class _FakeHttpMgr:
        async def handle_request(self, _scope: Any, _receive: Any, _send: Any) -> None:
            seen_wt.append(mcp_server.current_mcp_worktree.get())

    asgi = mcp_server.create_mcp_sse_app(_FakeHttpMgr())  # type: ignore[arg-type]
    asyncio.run(
        asgi(
            {
                "type": "http",
                "path": "/mcp",
                "query_string": f"agent=claude&worktree={wt.worktree_id}".encode(),
                "headers": [],
            },
            None,
            None,
        )
    )
    assert seen_wt == [wt.worktree_id]
    assert mcp_server.current_mcp_worktree.get() == ""

    # 7. Authenticated server passes &token=...&worktree=... in mcp_url to run_agent
    seen_mcp_urls: list[str] = []
    seen_wt_ids: list[str] = []

    def capture_agent(_prov: str, _prompt: str, _cwd: Path, **kw: Any) -> str:
        seen_mcp_urls.append(str(kw.get("mcp_url") or ""))
        seen_wt_ids.append(str(kw.get("worktree_id") or ""))
        return "ok"

    monkeypatch.setattr(agent_runner, "run_agent", capture_agent)
    headers = {"Authorization": "Bearer secret-tok", "Origin": "http://testserver"}
    with TestClient(create_app(config_dir=config_dir, auth_token="secret-tok")) as client:
        sid = client.post(
            "/api/agent/sessions",
            headers=headers,
            json={
                "agent_name": "claude",
                "session_title": "AuthMCP",
                "user_intent": "",
                "agent_response_summary": "",
            },
        ).json()["id"]
        client.post(
            "/api/remote-sync/dispatch",
            headers=headers,
            json={"provider": "claude", "prompt": "Check", "run": True, "session_id": sid},
        )
        for _ in range(80):
            if seen_mcp_urls:
                break
            time.sleep(0.05)

    assert seen_mcp_urls
    assert "token=secret-tok" in seen_mcp_urls[0]
    assert f"worktree={seen_wt_ids[0]}" in seen_mcp_urls[0]


def test_cli_terminal_context_mcp_and_agy_effort_parity(tmp_path: Path) -> None:
    """Verify CLI Terminal interactive_cli_args matches Chat UI on context, MCP, and agy effort."""
    from leafgit import chat_terminal as term

    mcp_url = "http://127.0.0.1:8765/mcp?agent=codex&worktree=wt-1"
    claude_args = term.interactive_cli_args(
        "claude",
        model="claude-sonnet-4-6",
        effort="high",
        permission="accept_edits",
        workspace_dir=tmp_path,
        system_prompt="LeafGit Rules",
        mcp_url="http://127.0.0.1:8765/mcp?agent=claude&worktree=wt-1",
    )
    assert "--append-system-prompt" in claude_args and "LeafGit Rules" in claude_args
    assert "--mcp-config" in claude_args

    codex_args = term.interactive_cli_args(
        "codex",
        model="gpt-5.4",
        effort="max",
        permission="approve_safe",
        workspace_dir=tmp_path,
        mcp_url=mcp_url,
    )
    assert any("mcp_servers.leafgit.url=" in a and "worktree=wt-1" in a for a in codex_args)

    # agy baked-effort models skip --effort; base models map max -> xhigh
    agy_baked = term.interactive_cli_args(
        "agy", model="gemini-4-neon-high", effort="low", permission="full", workspace_dir=tmp_path
    )
    assert "--effort" not in agy_baked
    agy_base = term.interactive_cli_args(
        "agy", model="", effort="max", permission="accept_edits", workspace_dir=tmp_path
    )
    assert "--effort" in agy_base and "xhigh" in agy_base
