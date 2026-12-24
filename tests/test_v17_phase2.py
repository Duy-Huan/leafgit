"""Phase 2 tests: permissions, 0-token handoff compiler, model scanner, and CLI adapters."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from leafgit import agent_runner, permissions
from leafgit.agent_runner import AgentError, run_agent
from leafgit.handoff_compiler import append_turn, compile_handoff, read_transcript, transcript_path
from leafgit.model_scanner import ModelScanner, context_window_for

Fake = Callable[[str, str], Path]


@pytest.fixture
def fake_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Fake:
    import shutil

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    if git := shutil.which("git"):
        (bin_dir / "git").symlink_to(git)
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setenv("LEAFGIT_AUTH_TOKEN", "")

    def install(name: str, body: str) -> Path:
        log = tmp_path / f"{name}.log"
        script = bin_dir / name
        script.write_text(
            f"#!{sys.executable}\nimport json, os, sys\n"
            f"with open({str(log)!r}, 'a') as fp:\n"
            "    fp.write(json.dumps(sys.argv[1:]) + '\\n')\n"
            f"{body}\n",
            encoding="utf-8",
        )
        script.chmod(0o755)
        return log

    return install


# ---- permissions.py --------------------------------------------------------


def test_permissions_levels_and_main_protection() -> None:
    assert permissions.normalize_permission("accept_edits") == "accept_edits"
    assert permissions.normalize_permission("approve_safe") == "approve_safe"
    assert permissions.normalize_permission("full") == "full"
    assert permissions.normalize_permission("unknown") == "ask"
    assert permissions.normalize_permission(None) == "ask"

    # Protected main blocks direct writes except controlled inline patch
    assert not permissions.allow_write(is_main=True, protect_main_branch=True)
    assert permissions.allow_write(
        is_main=True, protect_main_branch=True, is_controlled_inline_patch=True
    )
    assert permissions.allow_write(is_main=True, protect_main_branch=False)
    assert permissions.allow_write(is_main=False, protect_main_branch=True)

    with pytest.raises(permissions.PermissionError, match="protect_main_branch"):
        permissions.check_write(is_main=True, protect_main_branch=True)
    permissions.check_write(is_main=False, protect_main_branch=True)

    assert permissions.effective_permission("full", is_main=True, protect_main_branch=True) == "ask"
    assert (
        permissions.effective_permission("full", is_main=True, protect_main_branch=False) == "full"
    )
    assert (
        permissions.effective_permission("accept_edits", is_main=False, protect_main_branch=True)
        == "accept_edits"
    )


def test_safe_command_whitelist() -> None:
    assert permissions.is_safe_command("pdflatex main.tex")
    assert permissions.is_safe_command("git status")
    assert permissions.is_safe_command("git diff --stat")
    assert not permissions.is_safe_command("")
    assert not permissions.is_safe_command("rm -rf /")
    assert not permissions.is_safe_command("pdflatex main.tex && rm -rf .")
    assert not permissions.is_safe_command("git status; id")


def test_direct_mode_checkpoint_and_undo(sample_git_repo: Path, tmp_path: Path) -> None:
    repo = sample_git_repo
    orig = (repo / "main.tex").read_text(encoding="utf-8")
    assert permissions.create_checkpoint(repo) == ""  # clean tree -> empty sha

    (repo / "main.tex").write_text(orig + "% before run\n", encoding="utf-8")
    sha = permissions.create_checkpoint(repo)
    assert len(sha) >= 7

    # Simulate an unwanted AI edit, then 1-click undo checkpoint
    (repo / "main.tex").write_text("CORRUPTED\n", encoding="utf-8")
    res = permissions.undo_checkpoint(repo, sha)
    assert res == {"restored": True, "checkpoint_applied": True}
    assert "% before run" in (repo / "main.tex").read_text(encoding="utf-8")

    # Undo without checkpoint resets to HEAD
    res2 = permissions.undo_checkpoint(repo)
    assert res2 == {"restored": True, "checkpoint_applied": False}
    assert (repo / "main.tex").read_text(encoding="utf-8") == orig

    with pytest.raises(permissions.PermissionError, match="Invalid checkpoint SHA"):
        permissions.undo_checkpoint(repo, "--bad")

    with pytest.raises(permissions.PermissionError):
        permissions.undo_checkpoint(repo, "0" * 40)

    # Non-git directory failures
    not_git = tmp_path / "plain"
    not_git.mkdir()
    assert permissions.create_checkpoint(not_git) == ""
    with pytest.raises(permissions.PermissionError):
        permissions.undo_checkpoint(not_git)


# ---- handoff_compiler.py ---------------------------------------------------


def test_handoff_compiler_zero_token_context(sample_git_repo: Path) -> None:
    repo = sample_git_repo
    assert read_transcript(repo, "wt-1") == []
    p1 = append_turn(repo, "wt-1", role="user", content="Polish intro", provider="claude")
    append_turn(repo, "wt-1", role="assistant", content="x" * 1500, provider="claude", model="m1")
    with p1.open("a", encoding="utf-8") as fh:
        fh.write("\n{broken\n")
        fh.write(json.dumps({"not": "a turn"}) + "\n")
    assert len(read_transcript(repo, "wt-1", limit=0)) == 2
    assert len(read_transcript(repo, "wt-1", limit=1)) == 1

    # Popup transcript is completely separate
    p_pop = append_turn(repo, "wt-1", role="user", content="Popup question", popup=True)
    assert p_pop == transcript_path(repo, "wt-1", popup=True)
    assert len(read_transcript(repo, "wt-1", popup=True)) == 1

    # Modify a file so git status + diff + truncation are included
    (repo / "main.tex").write_text("line\n" * 400, encoding="utf-8")
    block = compile_handoff(repo, repo, "wt-1", max_diff_chars=200)
    assert "<session_handoff" in block
    assert "[user (claude)]: Polish intro" in block
    assert "..." in block
    assert "<git_status>" in block and "<git_diff_stat>" in block and "[truncated]" in block

    # Clean empty worktree handoff (exclude .leafgit/ so git status is truly clean)
    from leafgit.worktree_manager import ensure_git_exclude

    ensure_git_exclude(repo)
    subprocess.run(["git", "checkout", "--", "main.tex"], cwd=repo, check=True)
    empty = compile_handoff(repo, repo, "wt-empty")
    assert (
        "<recent_turns>" not in empty and "<git_status>" not in empty and "<git_diff>" not in empty
    )


# ---- model_scanner.py ------------------------------------------------------


def test_model_scanner_status_cache_and_cooldown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert context_window_for("claude", "claude-opus-4-6") == 200_000
    assert context_window_for("claude", "claude-sonnet-1m") == 1_000_000
    assert context_window_for("gemini") == 1_000_000

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("claude", "codex", "gemini"):
        f = bin_dir / name
        f.write_text("#!/bin/sh\n")
        f.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))
    (home / ".claude").mkdir()
    monkeypatch.setenv("GEMINI_API_KEY", "present")

    scanner = ModelScanner(ttl=60.0)
    first = scanner.scan()
    assert not first["cached"]
    provs = first["providers"]
    assert provs["claude"]["status"] == "available" and provs["claude"]["supports_effort"]
    assert provs["codex"]["status"] == "not_logged_in"
    assert provs["agy"]["status"] == "missing_cli"
    assert provs["gemini"]["status"] == "available" and not provs["gemini"]["supports_effort"]
    assert len(provs["gemini"]["models"]) >= 2

    # Cached second call
    second = scanner.scan()
    assert second["cached"]

    # Record 429 cooldown -> invalidates cache and marks rate_limited
    scanner.record_rate_limit("claude", cooldown_seconds=60.0)
    third = scanner.scan()
    assert not third["cached"] and third["providers"]["claude"]["status"] == "rate_limited"
    assert third["providers"]["claude"]["cooldown_until"] is not None

    # Expired cooldown clears automatically
    scanner._cooldowns["claude"] = (time.time() - 1, "old")
    assert scanner.cooldown_info("claude") == (None, "")
    scanner.clear_rate_limit("claude")
    assert scanner.scan(refresh=True)["providers"]["claude"]["status"] == "available"

    # Agy auth path branch
    agy_bin = bin_dir / "agy"
    agy_bin.write_text("#!/bin/sh\n")
    agy_bin.chmod(0o755)
    (home / ".gemini").mkdir()
    assert scanner.scan_provider("agy")["status"] == "available"


def test_model_scanner_live_cli_discovery_all_providers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from leafgit import model_scanner

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    claude_cfg = home / ".claude"
    cat_dir = claude_cfg / "cache" / "model-catalog"
    cat_dir.mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude_cfg))
    (cat_dir / "acct-cc.badges.json").write_text("{}")
    # Empty / malformed catalog branches first
    assert model_scanner._discover_claude_models() == []
    bad = cat_dir / "acct-cc.json"
    bad.write_text("{not-json")
    assert model_scanner._discover_claude_models() == []
    bad.write_text(json.dumps({"catalog": {"config": {"models": "not-a-list"}}}))
    assert model_scanner._discover_claude_models() == []
    bad.write_text(
        json.dumps(
            {
                "catalog": {
                    "config": {
                        "models": [
                            {"id": "claude-older", "name": "Older", "section": "overflow"},
                            {
                                "id": "claude-opus-5-5",
                                "name": "Opus 5.5",
                                "description": "Deep work",
                                "section": "main",
                                "runtime": {
                                    "effort_levels": ["low", "medium", "high", "xhigh", "max"]
                                },
                            },
                        ]
                    }
                }
            }
        )
    )
    claude_models = model_scanner._discover_claude_models()
    assert [m["id"] for m in claude_models] == ["claude-opus-5-5", "claude-older"]
    assert claude_models[0]["effort_levels"] == ["low", "medium", "high", "xhigh", "max"]

    # _run_cli error branch
    def boom(*_a: object, **_kw: object) -> object:
        raise OSError("missing")

    monkeypatch.setattr(model_scanner.subprocess, "run", boom)
    assert model_scanner._run_cli(["nope"]) == ""

    # Live agy, gemini, codex CLI parsing
    def fake_run(cmd: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        if cmd[1] == "models":
            return subprocess.CompletedProcess(
                cmd,
                0,
                "Fetching available models...\n\tEmpty\ngemini-4-neon-high\tGemini 4 Neon (High)\n",
                "",
            )
        if cmd[1] == "--list-models":
            return subprocess.CompletedProcess(
                cmd,
                0,
                "Available Gemini Models:\n\n"
                "auto (Auto)\n  Description: Auto pick\n\n"
                "gemini-3.5-flash (gemini-3.5-flash)\n",
                "",
            )
        if cmd[1] == "debug":
            return subprocess.CompletedProcess(
                cmd,
                0,
                json.dumps(
                    {
                        "models": [
                            {"slug": "", "visibility": "list", "priority": 0},
                            {
                                "slug": "gpt-6.2-sol",
                                "display_name": "GPT-6.2-Sol",
                                "description": "Fast coding",
                                "visibility": "list",
                                "priority": 1,
                                "supported_reasoning_levels": [
                                    {"effort": "low"},
                                    {"effort": "high"},
                                    {"effort": "ultra"},
                                ],
                            },
                            {"slug": "hidden-model", "visibility": "hide", "priority": 0},
                        ]
                    }
                ),
                "",
            )
        return subprocess.CompletedProcess(cmd, 1, "", "err")

    monkeypatch.setattr(model_scanner.subprocess, "run", fake_run)
    agy = model_scanner._discover_agy_models("/bin/agy")
    assert [m["id"] for m in agy] == ["gemini-4-neon-high"]
    gem = model_scanner._discover_gemini_models("/bin/gemini")
    assert [m["id"] for m in gem] == ["auto", "gemini-3.5-flash"]
    assert gem[0]["best_for"] == "Auto pick"
    codex = model_scanner._discover_codex_models("/bin/codex")
    assert [m["id"] for m in codex] == ["gpt-6.2-sol"]
    assert codex[0]["effort_levels"] == ["low", "high", "ultra"]

    # Non-zero exit and malformed codex JSON branches
    monkeypatch.setattr(
        model_scanner.subprocess,
        "run",
        lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 0, "{bad", ""),
    )
    assert model_scanner._discover_codex_models("/bin/codex") == []
    monkeypatch.setattr(
        model_scanner.subprocess,
        "run",
        lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 0, json.dumps({"models": "bad"}), ""),
    )
    assert model_scanner._discover_codex_models("/bin/codex") == []
    monkeypatch.setattr(
        model_scanner.subprocess,
        "run",
        lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 1, "", "fail"),
    )
    assert model_scanner._run_cli(["x"]) == ""

    # End-to-end scan_provider with live codex & claude
    monkeypatch.setattr(model_scanner.subprocess, "run", fake_run)
    monkeypatch.setattr(
        model_scanner.shutil, "which", lambda p: f"/bin/{p}" if p != "ollama" else None
    )
    monkeypatch.setenv("OPENAI_API_KEY", "present")
    monkeypatch.setenv("GEMINI_API_KEY", "present")
    (home / ".gemini").mkdir(exist_ok=True)
    scanner = ModelScanner(ttl=0)
    res = scanner.scan(refresh=True)["providers"]
    assert res["agy"]["model_source"] == "agy_cli"
    assert res["codex"]["model_source"] == "codex_cli"
    assert res["codex"]["effort_levels"] == ["low", "high", "ultra"]
    assert res["claude"]["model_source"] == "claude_catalog"
    assert res["gemini"]["model_source"] == "gemini_cli"


# ---- agent_runner.py Phase 2 extensions ------------------------------------


def test_agent_runner_effort_permissions_tokens_gemini_and_429(
    fake_cli: Fake, tmp_path: Path
) -> None:
    # Effort & permission flag mapping across all 4 providers
    for lvl in ("ask", "accept_edits", "approve_safe", "full"):
        for prov in ("claude", "codex", "agy", "gemini"):
            cmds = agent_runner._commands(
                prov, "hi", "0" * 32, "m1", "agent", "known1", effort="max", permission=lvl
            )
            flat = " ".join(cmds[0])
            if prov == "claude":
                assert "--effort max" in flat
            elif prov == "codex":
                assert 'model_reasoning_effort="xhigh"' in flat
            elif prov == "agy":
                assert "--effort xhigh" in flat
            else:
                assert "--effort" not in flat

    # Gemini adapter: stream-json + tokens + session_id + plain fallback
    gem_events = [
        {"type": "init", "session_id": "g-1"},
        {"type": "message", "role": "assistant", "content": "Hello from Gemini"},
        {
            "type": "result",
            "stats": {"input_tokens": 1200, "cached_input_tokens": 300, "output_tokens": 50},
        },
    ]
    gem_log = fake_cli(
        "gemini", "\n".join(f"print({json.dumps(json.dumps(e))})" for e in gem_events)
    )
    convs: dict[str, str] = {}
    seen_tokens: list[dict[str, int]] = []
    out = run_agent(
        "gemini",
        "hi",
        tmp_path,
        session_uid="s1",
        mode="agent",
        conversations=convs,
        on_tokens=seen_tokens.append,
    )
    assert out == "Hello from Gemini" and convs["s1"] == "g-1"
    assert seen_tokens[-1]["context_tokens"] == 1500
    assert "-o" in json.loads(gem_log.read_text().splitlines()[0])

    # Gemini response field + plain text fallback + text mode
    assert agent_runner._gemini_reply('{"response": "Direct"}', "s1", None) == "Direct"
    assert agent_runner._gemini_reply('{"type": "init"}', "s1", None) == '{"type": "init"}'
    assert agent_runner._gemini_reply("plain text", "s1", None) == "plain text"
    fake_cli("gemini", "print('plain')")
    assert run_agent("gemini", "p", tmp_path, mode="text") == "plain"

    # Token extraction for claude, codex, agy
    assert agent_runner._extract_tokens("bad") is None
    assert agent_runner._extract_tokens({"input_tokens": 0, "output_tokens": 0}) is None
    claude_stream = "\n".join(
        [
            json.dumps(
                {
                    "type": "assistant",
                    "message": {
                        "usage": {"input_tokens": 500, "cache_read_input_tokens": 100},
                        "content": [{"type": "text", "text": "a"}],
                    },
                }
            ),
            json.dumps(
                {
                    "type": "result",
                    "result": "done",
                    "usage": {"input_tokens": 600, "output_tokens": 20},
                }
            ),
        ]
    )
    c_tok: list[dict[str, int]] = []
    assert agent_runner._claude_reply(claude_stream, on_tokens=c_tok.append) == "done"
    assert c_tok[0]["input_tokens"] == 500  # the last call, not the sum of the turn

    codex_stream = "\n".join(
        [
            json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}}),
            json.dumps(
                {
                    "type": "turn.completed",
                    "usage": {"input_tokens": 400, "cached_input_tokens": 50},
                }
            ),
        ]
    )
    x_tok: list[dict[str, int]] = []
    assert agent_runner._codex_reply(codex_stream, "", "s", None, on_tokens=x_tok.append)[0] == "ok"
    assert x_tok == []  # only the sum of the thread: test_context_meter.py has the real count

    agy_json = json.dumps(
        {"response": "yo", "usage": {"input_tokens": 100, "cache_read_tokens": 25}}
    )
    a_tok: list[dict[str, int]] = []
    assert agent_runner._agy_reply(agy_json, "s", None, on_tokens=a_tok.append) == "yo"
    assert a_tok[0]["context_tokens"] == 125

    # 429 rate-limit detection callback
    fake_cli("claude", "sys.exit('HTTP 429 Too Many Requests')")
    rl: list[str] = []
    with pytest.raises(AgentError, match="429"):
        run_agent("claude", "hi", tmp_path, mode="text", on_rate_limit=rl.append)
    assert len(rl) == 1 and "429" in rl[0]


def test_phase2_web_endpoints_and_handoff_turn(
    config_dir: Path, sample_git_repo: Path, fake_cli: Fake, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    from leafgit.registry import ProjectRegistry
    from leafgit.web.app import create_app

    stream = "\n".join(
        [
            json.dumps(
                {
                    "type": "result",
                    "result": "ok reply",
                    "usage": {"input_tokens": 1000},
                    "modelUsage": {"claude-x": {"contextWindow": 200_000}},
                }
            ),
        ]
    )
    fake_cli("claude", f"print({stream!r})")

    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper", local_path=sample_git_repo, overleaf_id="local_only")
    reg.set_active("paper")
    with TestClient(create_app(config_dir=config_dir)) as client:
        assert "providers" in client.get("/api/agent/scanner").json()
        assert client.get("/api/agent/context/999").json()["percent"] is None

        # Toggle protect_main_branch off -> Direct Mode Auto-Checkpoint
        res = client.post("/api/projects/paper/protect-main", json={"protect_main_branch": False})
        assert res.status_code == 200 and res.json()["protect_main_branch"] is False
        assert (
            client.post(
                "/api/projects/ghost/protect-main", json={"protect_main_branch": True}
            ).status_code
            == 404
        )

        (sample_git_repo / "main.tex").write_text("dirty before run\n", encoding="utf-8")
        sid = client.post(
            "/api/agent/sessions",
            json={
                "agent_name": "claude",
                "session_title": "p2",
                "user_intent": "",
                "agent_response_summary": "",
            },
        ).json()["id"]
        body = {
            "prompt": "hi",
            "run": True,
            "session_id": sid,
            "effort": "high",
            "permission": "full",
            "pending_handoff": True,
            "worktree_id": "wt-nonexistent",
        }
        assert client.post("/api/remote-sync/dispatch", json=body).json()["running"]
        for _ in range(200):
            ctx = client.get(f"/api/agent/context/{sid}").json()
            if ctx.get("context_tokens") == 1000:
                break
            time.sleep(0.02)
        assert ctx["context_tokens"] == 1000 and ctx["percent"] == 0.5
        assert (
            client.post("/api/worktrees/undo-checkpoint", json={"checkpoint_sha": ""}).status_code
            == 200
        )
        assert (
            client.post(
                "/api/worktrees/undo-checkpoint", json={"checkpoint_sha": "--bad"}
            ).status_code
            == 400
        )

        # Direct Mode turn with plain-text reply (no tokens) still stores checkpoint_sha
        fake_cli("claude", "print('plain reply')")
        (sample_git_repo / "main.tex").write_text("dirty again\n", encoding="utf-8")
        sid2 = client.post(
            "/api/agent/sessions",
            json={
                "agent_name": "claude",
                "session_title": "p2-plain",
                "user_intent": "",
                "agent_response_summary": "",
            },
        ).json()["id"]
        assert client.post(
            "/api/remote-sync/dispatch",
            json={"prompt": "hi", "run": True, "session_id": sid2, "permission": "full"},
        ).json()["running"]
        for _ in range(200):
            ctx2 = client.get(f"/api/agent/context/{sid2}").json()
            if ctx2.get("checkpoint_sha"):
                break
            time.sleep(0.02)
        assert ctx2["checkpoint_sha"] and ctx2["percent"] is None


def test_agent_runner_and_handoff_edge_branches(fake_cli: Fake, sample_git_repo: Path) -> None:
    # Handoff with untracked-only file (status non-empty, diff empty)
    (sample_git_repo / "only_untracked.txt").write_text("u\n", encoding="utf-8")
    block = compile_handoff(sample_git_repo, sample_git_repo, "wt-u")
    assert "<git_status>" in block and "<git_diff>" not in block
    (sample_git_repo / "only_untracked.txt").unlink()

    # Gemini edge branches
    gem_edge = (
        '[]\n{"type": "message", "role": "assistant", "content": "  ", '
        '"usage": {"input_tokens": 5}}'
    )
    assert agent_runner._gemini_reply(gem_edge, "s1", None) != ""

    # Claude edge branches
    c_edge = "\n".join(
        [
            "[]",
            json.dumps({"type": "result", "result": None}),
            json.dumps({"type": "assistant", "message": "not-a-dict"}),
        ]
    )
    assert agent_runner._claude_reply(c_edge) == ""

    # Codex edge branches
    x_edge = "\n".join(
        [
            "[]",
            json.dumps({"type": "thread.started", "thread_id": "t-1"}),
            json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}}),
            json.dumps({"type": "turn.completed", "usage": {}}),
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 400}}),
            json.dumps({"type": "unknown.event"}),
            json.dumps({"type": "error", "message": "boom"}),
        ]
    )
    x_conv: dict[str, str] = {}
    out_x, err_x = agent_runner._codex_reply(x_edge, "", "s", x_conv)
    assert out_x == "ok" and "boom" in err_x and x_conv["s"] == "t-1"
    assert agent_runner._codex_reply(x_edge, "", "s", None)[0] == "ok"

    # Non-429 failure with on_rate_limit provided
    fake_cli("claude", "sys.exit('other error')")
    rl: list[str] = []
    with pytest.raises(AgentError, match="other error"):
        run_agent("claude", "hi", sample_git_repo, mode="text", on_rate_limit=rl.append)
    assert rl == []


def test_model_scanner_retains_live_models_on_transient_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from leafgit import model_scanner

    scanner = model_scanner.ModelScanner(ttl=300.0)
    calls = {"n": 0}

    def fake_scan_provider(provider: str) -> dict[str, object]:
        if provider == "agy":
            calls["n"] += 1
            if calls["n"] == 1:
                return {
                    "provider": "agy",
                    "installed": True,
                    "auth_ok": True,
                    "status": "available",
                    "cooldown_until": None,
                    "cooldown_reason": "",
                    "supports_effort": True,
                    "effort_levels": ["low", "medium", "high"],
                    "models": [{"id": "live-1", "label": "Live 1"}],
                    "model_source": "agy_cli",
                }
            return {
                "provider": "agy",
                "installed": True,
                "auth_ok": True,
                "status": "available",
                "cooldown_until": None,
                "cooldown_reason": "",
                "supports_effort": False,
                "effort_levels": [],
                "models": [{"id": "fb-1", "label": "Fallback 1"}],
                "model_source": "fallback",
            }
        return {
            "provider": provider,
            "installed": False,
            "auth_ok": False,
            "status": "missing_cli",
            "cooldown_until": None,
            "cooldown_reason": "",
            "supports_effort": False,
            "effort_levels": [],
            "models": [],
            "model_source": "fallback",
        }

    monkeypatch.setattr(scanner, "scan_provider", fake_scan_provider)
    first = scanner.scan(refresh=True)
    assert first["providers"]["agy"]["model_source"] == "agy_cli"
    second = scanner.scan(refresh=True)
    assert second["providers"]["agy"]["model_source"] == "agy_cli"
    assert second["providers"]["agy"]["models"] == [{"id": "live-1", "label": "Live 1"}]
    assert second["providers"]["agy"]["effort_levels"] == ["low", "medium", "high"]
