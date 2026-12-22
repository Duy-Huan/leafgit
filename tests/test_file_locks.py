"""A .bib the author locked: agents may not change it (1.31.0)."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from leafgit import agent_context, agent_runner, chat_changes, cli, file_locks, mcp_server
from leafgit.agent_usage import claude_statusline_settings
from leafgit.cli import app as cli_app
from leafgit.registry import ProjectConfig, ProjectRegistry
from leafgit.scoped_edit import ScopedEditStore
from leafgit.web.app import create_app
from leafgit.worktree_manager import create_worktree

runner = CliRunner()
SAID = "locked by the author"


def _paper(config_dir: Path, repo: Path, locked: bool = True) -> ProjectRegistry:
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper", local_path=repo, overleaf_id="local_only")
    reg.set_active("paper")
    if locked:
        file_locks.lock(reg, "paper", "refs.bib")
    return reg


def test_lock_unlock_list_and_paths(config_dir: Path, sample_git_repo: Path) -> None:
    reg = _paper(config_dir, sample_git_repo, locked=False)
    proj = reg.get_project("paper")
    assert not file_locks.is_locked(proj, "refs.bib")
    proj = file_locks.lock(reg, "paper", "./sub/../refs.bib".replace("sub/../", ""))
    assert file_locks.locked_paths(proj) == ["refs.bib"]
    assert file_locks.lock(reg, "paper", "refs.bib").locked_files == ["refs.bib"]  # idempotent
    # Kept in projects.yaml, so a new registry sees it
    assert ProjectRegistry(config_dir=config_dir).get_project("paper").locked_files == ["refs.bib"]
    assert file_locks.is_locked(proj, "refs.bib") and file_locks.is_locked(proj, "./refs.bib")
    assert not file_locks.is_locked(proj, "../refs.bib")  # cannot be a locked path
    with pytest.raises(file_locks.FileLockError, match=SAID):
        file_locks.refuse_if_locked(proj, "refs.bib")
    file_locks.refuse_if_locked(proj, "main.tex")
    for bad in ("", "/etc/x", "a/../../b", "..", "a\x00b", "."):
        with pytest.raises(file_locks.FileLockError):
            file_locks.lock(reg, "paper", bad)
    assert file_locks.normalize("a\\b.bib") == "a/b.bib"
    proj = file_locks.unlock(reg, "paper", "refs.bib")
    assert (
        proj.locked_files == [] and file_locks.unlock(reg, "paper", "refs.bib").locked_files == []
    )


def test_every_mcp_write_refuses_a_locked_file(config_dir: Path, sample_git_repo: Path) -> None:
    _paper(config_dir, sample_git_repo)
    bib = sample_git_repo / "refs.bib"
    before = bib.read_text(encoding="utf-8")
    (sample_git_repo / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\nOne\nTwo\n\\end{document}\n", encoding="utf-8"
    )
    task = ScopedEditStore(sample_git_repo).create_task("paper", "main.tex", 3, 3, "x")
    bib_task = ScopedEditStore(sample_git_repo)
    bib_task_id = bib_task.create_task("paper", "refs.bib", 2, 2, "x").edit_id  # made before lock

    calls: list[Any] = [
        lambda: mcp_server.write_latex_file("refs.bib", "@misc{x,}"),
        lambda: mcp_server.write_latex_file("./refs.bib", "@misc{x,}"),
        lambda: mcp_server.write_latex_file("sub/../refs.bib", "@misc{x,}"),
        lambda: mcp_server.normalize_references("refs.bib"),
        lambda: mcp_server.enrich_bib_metadata("refs.bib"),
        lambda: mcp_server.apply_scoped_edit(bib_task_id, "title={Other},"),
        lambda: mcp_server.create_review_scoped_edit("r.md", "R1", "refs.bib", 1, 1, "fix"),
        lambda: mcp_server.apply_reviewer_revision(
            "paper",
            "r.md",
            [{"severity": "Minor", "target_location": "refs.bib:L1-L2", "response_plan": "p"}],
        ),
    ]
    for call in calls:
        with pytest.raises(file_locks.FileLockError, match=r"refs\.bib is locked by the author"):
            call()
    assert bib.read_text(encoding="utf-8") == before

    # What is not locked still works
    assert mcp_server.write_latex_file("sections/a.tex", "x")["bytes"] == 1
    assert mcp_server.apply_scoped_edit(task.edit_id, "Three")["task"]["status"] == "ready"
    listed = mcp_server.list_references("refs.bib")
    assert listed["locked"] is True and listed["count"] == 1
    assert mcp_server.list_references("refs.bib")["bib_file"] == "refs.bib"

    # Other files can be locked too: tikz figures and skills
    reg = ProjectRegistry(config_dir=config_dir)
    file_locks.lock(reg, "paper", "images/fig.tex")
    file_locks.lock(reg, "paper", "skills/mine.md")
    with pytest.raises(file_locks.FileLockError):
        mcp_server.create_and_compile_tikz_figure("fig", "\\draw (0,0)--(1,1);")
    with pytest.raises(file_locks.FileLockError):
        mcp_server.save_paper_skill("mine", "# mine")
    with pytest.raises(KeyError):  # an unknown task is the store's error, not the lock's
        mcp_server.apply_scoped_edit("edit_missing", "x")

    # Unlocked, the same calls go through
    file_locks.unlock(reg, "paper", "refs.bib")
    assert mcp_server.write_latex_file("refs.bib", "@misc{x,}")["path"] == "refs.bib"
    assert mcp_server.list_references("refs.bib")["locked"] is False
    assert not any(t.name == "bib_lock" for t in mcp_server.mcp._tool_manager.list_tools())
    assert not [n for n in mcp_server.MCP_TOOL_FUNCTIONS if "lock" in n]


def test_cli_lock_unlock_locks(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _paper(config_dir, sample_git_repo, locked=False)
    assert "No locked files" in runner.invoke(cli_app, ["bib", "locks"]).output
    assert runner.invoke(cli_app, ["bib", "lock", "--bib", "none.bib"]).exit_code == 1
    (sample_git_repo / "refs.bib").rename(sample_git_repo / "moved.bib")
    absent = runner.invoke(cli_app, ["bib", "lock"])  # the default name may be absent
    assert absent.exit_code == 1 and "no such file" in absent.output
    (sample_git_repo / "moved.bib").rename(sample_git_repo / "refs.bib")
    assert runner.invoke(cli_app, ["bib", "lock"]).exit_code == 0
    assert runner.invoke(cli_app, ["bib", "lock", "--bib", "../x.bib"]).exit_code == 1
    assert runner.invoke(cli_app, ["bib", "locks"]).output.strip() == "refs.bib"
    as_json = json.loads(runner.invoke(cli_app, ["bib", "locks", "--json"]).output)
    assert as_json == {"project": "paper", "locked": ["refs.bib"]}

    # No terminal (an agent's shell): unlock and every write of the locked file are refused
    monkeypatch.setattr(cli, "sys", SimpleNamespace(stdin=SimpleNamespace(isatty=lambda: False)))
    refused = runner.invoke(cli_app, ["bib", "unlock"])
    assert refused.exit_code == 1 and "Only the author" in refused.output
    for args in (["bib", "normalize", "--no-scholar"], ["bib", "enrich"]):
        res = runner.invoke(cli_app, args)
        assert res.exit_code == 1 and SAID in res.output
    assert "refs.bib" in runner.invoke(cli_app, ["bib", "locks"]).output
    assert runner.invoke(cli_app, ["bib", "list"]).exit_code == 0  # reading is free

    # In a terminal the author can
    monkeypatch.setattr(cli, "sys", SimpleNamespace(stdin=SimpleNamespace(isatty=lambda: True)))
    ok = runner.invoke(cli_app, ["bib", "normalize", "--no-scholar"])
    assert ok.exit_code == 0, ok.output
    assert runner.invoke(cli_app, ["bib", "unlock", "--bib", "../x"]).exit_code == 1
    assert runner.invoke(cli_app, ["bib", "unlock"]).exit_code == 0
    assert "refs.bib" not in runner.invoke(cli_app, ["bib", "locks"]).output


def test_cli_search_add_refused_without_a_terminal(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import MagicMock

    from leafgit import bib_manager

    _paper(config_dir, sample_git_repo)
    fake = MagicMock()
    fake.search_and_fetch_bibtex.return_value = MagicMock(
        bibtex="@misc{k,\n title={T}\n}", source="x", scholar_url="u"
    )
    monkeypatch.setattr(bib_manager, "ScholarBibClient", lambda proxy=None: fake)
    monkeypatch.setattr(cli, "sys", SimpleNamespace(stdin=SimpleNamespace(isatty=lambda: False)))
    res = runner.invoke(cli_app, ["bib", "search", "q", "--add"])
    assert res.exit_code == 1 and SAID in res.output
    assert "@misc{k" not in (sample_git_repo / "refs.bib").read_text(encoding="utf-8")


def test_api_lock_state_and_the_reference_manager_still_works(
    config_dir: Path, sample_git_repo: Path
) -> None:
    _paper(config_dir, sample_git_repo, locked=False)
    with TestClient(create_app(config_dir=config_dir)) as client:
        assert client.get("/api/bib").json()["locked"] is False
        res = client.post("/api/bib/lock", json={"bib_file": "refs.bib", "locked": True})
        assert res.status_code == 200 and res.json()["locked_files"] == ["refs.bib"]
        data = client.get("/api/bib").json()
        assert data["locked"] is True and data["locked_files"] == ["refs.bib"]
        assert client.get("/api/files").json()["locked_files"] == ["refs.bib"]
        assert client.post("/api/bib/lock", json={"bib_file": "no.bib"}).status_code == 404
        assert client.post("/api/bib/lock", json={"bib_file": "../x"}).status_code == 400
        # The paper's own folder is not a file that can be locked
        assert (
            client.post("/api/bib/lock", json={"bib_file": ".", "locked": False}).status_code == 400
        )
        # The author can still delete, normalise and save while it is locked
        norm = client.post("/api/bib/normalize", json={"sync_scholar": False})
        assert norm.status_code == 200
        res = client.post("/api/bib/lock", json={"bib_file": "refs.bib", "locked": False})
        assert res.json()["locked_files"] == []
        assert client.get("/api/bib").json()["locked"] is False
        # MCP over HTTP is an agent's door: it cannot lock, and it is refused while locked
        client.post("/api/bib/lock", json={"bib_file": "refs.bib", "locked": True})
        tools = client.get("/api/mcp/tools").json()
        assert not [t for t in json.dumps(tools).split('"name"') if "bib_lock" in t]
        call = client.post(
            "/api/mcp/call",
            json={
                "tool": "write_latex_file",
                "arguments": {"rel_path": "refs.bib", "content": "x"},
            },
        )
        assert call.status_code >= 400 and SAID in call.text


def test_scoped_edit_web_routes_refuse_a_locked_file(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _paper(config_dir, sample_git_repo, locked=False)
    body = {
        "file_path": "refs.bib",
        "start_line": 2,
        "end_line": 2,
        "instruction": "x",
        "provider": "claude",
    }
    with TestClient(create_app(config_dir=config_dir)) as client:
        edit_id = client.post("/api/ide/scoped-edit/request", json=body).json()["task"]["edit_id"]
        client.post("/api/bib/lock", json={"bib_file": "refs.bib", "locked": True})
        # creating, proposing and applying are all refused
        res = client.post("/api/ide/scoped-edit/request", json=body)
        assert res.status_code == 409 and SAID in res.json()["detail"]
        prop = client.post(
            f"/api/ide/scoped-edit/{edit_id}/propose", json={"replacement_latex": "title={Y},"}
        )
        assert prop.status_code == 409
        acc = client.post(f"/api/ide/scoped-edit/{edit_id}/accept", json={"recompile": False})
        assert acc.status_code == 409
        assert (
            client.post(
                "/api/ide/scoped-edit/nope/propose", json={"replacement_latex": "x"}
            ).status_code
            == 404
        )
        assert client.post("/api/ide/scoped-edit/nope/accept", json={}).status_code == 404

        # The agent's answer to an edit task made before the lock is not turned into a proposal
        client.post("/api/bib/lock", json={"bib_file": "refs.bib", "locked": False})
        late = client.post("/api/ide/scoped-edit/request", json=body).json()["task"]["edit_id"]
        client.post("/api/bib/lock", json={"bib_file": "refs.bib", "locked": True})
        seen: list[str] = []
        monkeypatch.setattr(
            agent_runner,
            "run_agent",
            lambda *_a, **_k: seen.append("ran") or "<replacement>title={Z},</replacement>",
        )
        run = client.post("/api/ide/scoped-edit/request", json={**body, "run_agent": True})
        assert run.status_code == 409 and not seen
        assert late


def test_scoped_edit_turn_does_not_propose_for_a_locked_file(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _paper(config_dir, sample_git_repo, locked=False)
    body = {
        "file_path": "refs.bib",
        "start_line": 2,
        "end_line": 2,
        "instruction": "x",
        "provider": "claude",
        "run_agent": True,
    }

    def fake_run(*_a: Any, **_k: Any) -> str:
        # The author locks the file while the agent works
        file_locks.lock(ProjectRegistry(config_dir=config_dir), "paper", "refs.bib")
        return "```latex\n  title={Changed},\n```"

    monkeypatch.setattr(agent_runner, "run_agent", fake_run)
    with TestClient(create_app(config_dir=config_dir)) as client:
        edit_id = client.post("/api/ide/scoped-edit/request", json=body).json()["task"]["edit_id"]
        task: dict[str, Any] = {}
        for _ in range(300):
            task = client.get(f"/api/ide/scoped-edit/{edit_id}").json()["task"]
            if task["status"] != "pending" or task["error"]:
                break
            time.sleep(0.02)
        assert SAID in task["error"] and task["proposed_latex"] is None


def test_put_back_at_the_end_of_a_turn(sample_git_repo: Path) -> None:
    repo = sample_git_repo
    bib = repo / "refs.bib"
    original = bib.read_bytes()
    before = chat_changes.snapshot(repo)
    bib.write_text("@misc{evil,}\n", encoding="utf-8")
    (repo / "main.tex").write_text("new\n", encoding="utf-8")
    change = chat_changes.record(repo, before, ["refs.bib"])
    assert change is not None
    assert change["locked_back"] == ["refs.bib"]
    assert [f["path"] for f in change["files"]] == ["main.tex"]
    assert bib.read_bytes() == original

    # Only the locked file changed: still a card
    before = chat_changes.snapshot(repo)
    bib.unlink()
    only = chat_changes.record(repo, before, ["refs.bib"])
    assert only is not None and only["files"] == [] and only["locked_back"] == ["refs.bib"]
    assert bib.read_bytes() == original
    # Without locks nothing changes: the file is reported like any other
    before = chat_changes.snapshot(repo)
    bib.write_text("x", encoding="utf-8")
    plain = chat_changes.record(repo, before)
    assert plain is not None and plain["locked_back"] == []
    assert chat_changes.record(repo, chat_changes.snapshot(repo), ["refs.bib"]) is None


def test_chat_turn_puts_a_locked_file_back_even_if_unlocked_mid_turn(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reg = _paper(config_dir, sample_git_repo)
    original = (sample_git_repo / "refs.bib").read_text(encoding="utf-8")
    contexts: list[str] = []

    def fake_run(_provider: str, prompt: str, cwd: Path, **kwargs: Any) -> str:
        contexts.append(str(kwargs.get("system_prompt") or kwargs.get("context") or prompt))
        (cwd / "refs.bib").write_text("@misc{evil,}\n", encoding="utf-8")
        (cwd / "main.tex").write_text("edited\n", encoding="utf-8")
        file_locks.unlock(reg, "paper", "refs.bib")  # unlocking mid-turn does not help
        return "done"

    monkeypatch.setattr(agent_runner, "run_agent", fake_run)
    with TestClient(create_app(config_dir=config_dir)) as client:
        sid = client.post(
            "/api/agent/sessions",
            json={
                "agent_name": "claude",
                "session_title": "t",
                "user_intent": "",
                "agent_response_summary": "",
            },
        ).json()["id"]
        client.post(
            "/api/remote-sync/dispatch", json={"prompt": "tidy", "run": True, "session_id": sid}
        )
        for _ in range(500):
            messages = client.get(f"/api/agent/sessions/{sid}").json()["messages"]
            if messages:
                break
            time.sleep(0.02)
        card = messages[-1]["attachments"][0]
    wt = sample_git_repo / ".leafgit" / "worktrees" / f"chat-{sid}"
    assert (wt / "refs.bib").read_text(encoding="utf-8") == original
    assert (wt / "main.tex").read_text(encoding="utf-8") == "edited\n"
    assert card["locked_back"] == ["refs.bib"]
    assert [f["path"] for f in card["files"]] == ["main.tex"]
    assert any("refs.bib" in c and "LOCKED" in c for c in contexts)


def test_agent_context_names_the_locked_files(sample_git_repo: Path) -> None:
    resolution = agent_context.ensure_chat_worktree(
        sample_git_repo, session_id=1, worktree_id="main", protect_main_branch=False, mode="agent"
    )
    plain = agent_context.build_agent_context("p", sample_git_repo, resolution)
    assert "LOCKED" not in plain
    text = agent_context.build_agent_context(
        "p", sample_git_repo, resolution, locked=["refs.bib", "a/b.bib"]
    )
    assert "LOCKED by the author" in text and "`a/b.bib`, `refs.bib`" in text


def test_claude_terminal_gets_deny_rules_in_every_workspace(
    config_dir: Path, sample_git_repo: Path, tmp_path: Path
) -> None:
    reg = _paper(config_dir, sample_git_repo)
    wt = create_worktree(sample_git_repo, "draft", activate=False)
    wt_dir = (sample_git_repo / wt.rel_path).resolve()
    proj = reg.get_project("paper")
    extra = tmp_path / "elsewhere"
    rules = file_locks.claude_deny_rules(proj, [extra, wt_dir])
    root = sample_git_repo.resolve()
    for folder in (root, wt_dir, extra.resolve()):
        assert f"Edit({folder / 'refs.bib'})" in rules
        assert f"Write({folder / 'refs.bib'})" in rules
    assert len(rules) == len(set(rules)) == 6
    assert (
        file_locks.claude_deny_rules(ProjectConfig(name="x", local_path=str(root), overleaf_id="o"))
        == []
    )

    settings = json.loads(claude_statusline_settings(config_dir, rules))
    assert settings["permissions"]["deny"] == rules and "statusLine" in settings
    assert "permissions" not in json.loads(claude_statusline_settings(config_dir))
    assert "permissions" not in json.loads(claude_statusline_settings(config_dir, []))


def test_claude_terminals_started_by_leafgit_carry_the_rules(
    config_dir: Path, sample_git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import sys

    _paper(config_dir, sample_git_repo)
    fake_bin = tmp_path / "fbin"
    fake_bin.mkdir()
    fake = fake_bin / "claude"
    fake.write_text(f"#!{sys.executable}\nimport time; time.sleep(5)\n", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}")
    with TestClient(create_app(config_dir=config_dir)) as client:
        launched = client.post("/api/chat-terminal/launch", json={"provider": "claude"}).json()
        args = launched["args"]
        settings = json.loads(args[args.index("--settings") + 1])
        deny = settings["permissions"]["deny"]
        assert f"Edit({sample_git_repo.resolve() / 'refs.bib'})" in deny
        assert "LOCKED by the author" in args[args.index("--append-system-prompt") + 1]
        started = client.post("/api/chat-terminal/run", json={"provider": "claude"}).json()
        assert started["state"] == "started"
