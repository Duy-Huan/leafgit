"""`/ask` and `/fix` in the chat, and the read-only view of `.agents/`."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from leafgit import agent_runner, chat_changes
from leafgit.agent_runner import AgentError, split_command
from leafgit.cli import app as cli_app
from leafgit.memory_view import overview, parse_entries
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app

runner = CliRunner()


def test_split_command() -> None:
    mode, prompt = split_command("/ask why?")
    assert mode == "ask" and prompt.endswith("why?") and "not change" in prompt
    # Everything else is the author's own agent, with no limit; /fix only stays as an alias
    assert split_command("/fix tidy it") == ("agent", "tidy it")
    assert split_command("/FIX\ntidy it") == ("agent", "tidy it")
    assert split_command("plain question") == ("agent", "plain question")
    assert split_command("/fixture the table") == ("agent", "/fixture the table")
    assert split_command("/critical-peer-reviewer") == ("agent", "/critical-peer-reviewer")
    for terminal_only in (
        "/cost",
        "/remote-control extra words",
        "/LEAFGIT-REMOTE\nurl",
        "/compact",
    ):
        with pytest.raises(AgentError, match="only works in a live terminal"):
            split_command(terminal_only)
    # Claude compacts without a terminal, too; Codex only in its own
    assert split_command(" /COMPACT keep the plan ", "claude") == ("ask", "/compact keep the plan")
    with pytest.raises(AgentError, match="only works in a live terminal"):
        split_command("/compact", "codex")
    for empty in ("/fix", "/ask   "):
        with pytest.raises(AgentError, match="Write what you want"):
            split_command(empty)


def test_limits_of_each_mode(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from leafgit.agent_stream import StreamResult

    seen: list[list[str]] = []

    def fake_run(argv: list[str], _cwd: Path, **_kwargs: Any) -> StreamResult:
        seen.append(argv)
        return StreamResult(returncode=0, stdout="ok", stderr="", reply="ok")

    monkeypatch.setattr(agent_runner, "_run_stream", fake_run)
    for provider in ("claude", "codex", "agy"):
        for mode in ("ask", "agent"):
            agent_runner.run_agent(provider, "p", tmp_path, mode=mode, session_uid="0" * 32)
    joined = [" ".join(a) for a in seen]
    # /ask reads and changes nothing; it may still look things up on the web (WL01)
    ask_tools = "--tools Read,Grep,Glob,WebSearch,WebFetch --allowedTools WebSearch,WebFetch"
    assert f"{ask_tools} --strict-mcp-config --resume" in joined[0]
    assert "--sandbox read-only" in joined[2] and "--mode plan" in joined[4]
    # the agent itself is not limited: no tool list, no sandbox, no permission prompt
    assert "--dangerously-skip-permissions" in joined[1] and "--tools" not in joined[1]
    assert "--dangerously-bypass-approvals-and-sandbox" in joined[3]
    assert "--sandbox" not in joined[3].replace("--dangerously-bypass-approvals-and-sandbox", "")
    assert "--mode accept-edits" in joined[5] and "--sandbox" not in joined[5]


def test_changes_are_recorded_and_undone(sample_git_repo: Path) -> None:
    repo = sample_git_repo
    original = (repo / "main.tex").read_bytes()
    (repo / "gone.tex").write_text("bye\n", encoding="utf-8")
    (repo / "logo.png").write_bytes(b"\x89PNG\xff\x00")
    (repo / "big.dat").write_bytes(b"x" * (chat_changes.MAX_FILE + 1))
    (repo / "link.tex").symlink_to("main.tex")
    ticket = repo / ".agents" / "issues" / "REV-001.md"
    ticket.parent.mkdir(parents=True)
    ticket.write_text("status: open\n", encoding="utf-8")

    before = chat_changes.snapshot(repo)
    assert "link.tex" not in before
    assert chat_changes.record(repo, before) is None

    (repo / "main.tex").write_text("rewritten\n", encoding="utf-8")
    (repo / "gone.tex").unlink()
    (repo / "new").mkdir()
    (repo / "new" / "a.tex").write_text("\n".join(["l"] * 900), encoding="utf-8")
    (repo / "logo.png").write_bytes(b"\x89PNG\xfe\x01")
    (repo / "big.dat").write_bytes(b"y" * (chat_changes.MAX_FILE + 2))
    ticket.write_text("status: resolved\n", encoding="utf-8")
    (ticket.parent / "REV-002.md").write_text("made up\n", encoding="utf-8")

    change = chat_changes.record(repo, before)
    assert change is not None
    files = {f["path"]: f for f in change["files"]}
    assert set(files) == {"main.tex", "gone.tex", "new/a.tex", "logo.png", "big.dat"}
    assert "+rewritten" in files["main.tex"]["diff"]
    assert "more lines" in files["new/a.tex"]["diff"]
    assert "binary" in files["logo.png"]["diff"]
    assert not files["big.dat"]["undoable"] and "large" in files["big.dat"]["diff"]
    assert "before" not in files["main.tex"]
    # Tickets are put back at once.
    assert change["refused"] == [".agents/issues/REV-001.md", ".agents/issues/REV-002.md"]
    assert ticket.read_text(encoding="utf-8") == "status: open\n"
    assert not (ticket.parent / "REV-002.md").exists()

    change_id = change["change_id"]
    (repo / "main.tex").write_text("edited by hand\n", encoding="utf-8")
    with pytest.raises(ValueError, match="edited since"):
        chat_changes.undo(repo, change_id)
    assert not (repo / "gone.tex").exists()  # all or nothing
    (repo / "main.tex").write_text("rewritten\n", encoding="utf-8")
    assert chat_changes.undo(repo, change_id)["undone"]
    assert (repo / "main.tex").read_bytes() == original
    assert (repo / "gone.tex").read_text(encoding="utf-8") == "bye\n"
    assert not (repo / "new" / "a.tex").exists()
    with pytest.raises(ValueError, match="already undone"):
        chat_changes.undo(repo, change_id)
    for unknown in ("../../etc", "0" * 12):
        with pytest.raises(KeyError):
            chat_changes.undo(repo, unknown)


def test_undo_never_leaves_the_paper(sample_git_repo: Path, tmp_path: Path) -> None:
    before = chat_changes.snapshot(sample_git_repo)
    (sample_git_repo / "x.tex").write_text("x", encoding="utf-8")
    change = chat_changes.record(sample_git_repo, before)
    assert change is not None
    (sample_git_repo / "x.tex").unlink()
    (sample_git_repo / "x.tex").symlink_to(tmp_path / "outside")
    with pytest.raises(ValueError, match="not a file of this paper"):
        chat_changes.undo(sample_git_repo, change["change_id"])
    with pytest.raises(ValueError, match="needs a Git repository"):
        chat_changes.snapshot(tmp_path)


def _paper(config_dir: Path, repo: Path) -> None:
    registry = ProjectRegistry(config_dir=config_dir)
    registry.add_project(name="paper", local_path=repo, overleaf_id="local_only")
    registry.set_active("paper")


def test_fix_turn_shows_a_change_that_can_be_undone(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = sample_git_repo / "main.tex"
    original = source.read_text(encoding="utf-8")

    def fake_run(_provider: str, prompt: str, cwd: Path, **kwargs: Any) -> str:
        if kwargs["mode"] == "agent":
            (cwd / "main.tex").write_text("fixed\n", encoding="utf-8")
            if "fail" in prompt:
                raise AgentError("stopped half way")
        return f"mode={kwargs['mode']}"

    monkeypatch.setattr(agent_runner, "run_agent", fake_run)
    _paper(config_dir, sample_git_repo)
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

        def turn(prompt: str, count: int) -> Any:
            body = {"prompt": prompt, "run": True, "session_id": sid}
            client.post("/api/remote-sync/dispatch", json=body)
            for _ in range(500):
                messages = client.get(f"/api/agent/sessions/{sid}").json()["messages"]
                if len(messages) >= count:
                    return messages[-1]
                time.sleep(0.02)
            raise AssertionError("no reply")

        asked = turn("/ask what is here?", 1)
        assert asked["content"] == "mode=ask" and not asked["attachments"]
        assert source.read_text(encoding="utf-8") == original

        done = turn("tidy the paper", 2)
        change_id = done["attachments"][0]["change_id"]
        # With protect_main_branch enabled (default), edits land in the auto-created chat worktree.
        wt_source = sample_git_repo / ".leafgit" / "worktrees" / f"chat-{sid}" / "main.tex"
        assert source.read_text(encoding="utf-8") == original
        assert wt_source.read_text(encoding="utf-8") == "fixed\n"
        undone = client.post(f"/api/chat/changes/{change_id}/undo")
        assert undone.json()["undone"] and wt_source.read_text(encoding="utf-8") == original
        assert client.post(f"/api/chat/changes/{change_id}/undo").status_code == 409
        assert client.post("/api/chat/changes/nope/undo").status_code == 404

        failed = turn("then fail", 3)
        assert "stopped half way" in failed["content"] and failed["attachments"]
        assert "Write what you want" in turn("/fix", 4)["content"]
        assert "only works in a live terminal" in turn("/remote-control", 5)["content"]


def test_agent_turn_works_in_a_folder_without_git(
    config_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "plain"
    folder.mkdir()
    monkeypatch.setattr(agent_runner, "run_agent", lambda *_a, **_k: "done")
    _paper(config_dir, folder)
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
            "/api/remote-sync/dispatch", json={"prompt": "hello", "run": True, "session_id": sid}
        )
        for _ in range(500):
            messages = client.get(f"/api/agent/sessions/{sid}").json()["messages"]
            if messages:
                break
            time.sleep(0.02)
    assert messages[-1]["content"] == "done" and not messages[-1]["attachments"]


MEMORY = """# Decisions

One entry per decision: date, choice, reason.

## 2026-12-01 Use booktabs
Because the venue asks for it.
- no vertical rules

## Keep British spelling
"""


def test_memory_overview(sample_git_repo: Path, tmp_path: Path) -> None:
    assert overview(sample_git_repo)["present"] is False
    base = sample_git_repo / ".agents"
    (base / "memory").mkdir(parents=True)
    (base / "memory" / "DECISIONS.md").write_text(MEMORY, encoding="utf-8")
    (base / "memory" / "PITFALLS.md").write_text(
        "- [x] [bold]markup[/bold] 2026-12-02\n  more\n* second\n1. third\n", encoding="utf-8"
    )
    outside = tmp_path / "secret.md"
    outside.write_text("- secret\n", encoding="utf-8")
    (base / "memory" / "LEAK.md").symlink_to(outside)
    for name, text in (
        ("good", "---\nname: proj-good\ndescription: does things\n---\n"),
        ("plain", "no front matter\n"),
        ("broken", "---\n: : [\n---\n"),
        ("listed", "---\n- a\n---\n"),
    ):
        (base / "skills" / name).mkdir(parents=True)
        (base / "skills" / name / "SKILL.md").write_text(text, encoding="utf-8")
    (base / "skills" / "leak").mkdir()
    (base / "skills" / "leak" / "SKILL.md").symlink_to(outside)
    (base / "issues").mkdir()
    (base / "issues" / "REV-001.md").write_text("---\nstatus: open\n---\n", encoding="utf-8")
    (base / "issues" / "REV-002.md").write_text("nothing\n", encoding="utf-8")

    data = overview(sample_git_repo)
    assert [f["name"] for f in data["files"]] == ["DECISIONS", "PITFALLS"]
    titles = [e["title"] for e in data["files"][0]["entries"]]
    assert titles == ["2026-12-01 Use booktabs", "Keep British spelling"]
    assert "no vertical rules" in data["files"][0]["entries"][0]["body"]
    assert len(data["files"][1]["entries"]) == 3
    assert [e["date"] for e in data["timeline"]] == ["2026-12-02", "2026-12-01"]
    assert [s["name"] for s in data["skills"]] == ["broken", "proj-good", "listed", "plain"]
    assert data["tickets"] == {"open": 1, "unknown": 1}
    assert "secret" not in json.dumps(data)
    assert parse_entries("---\n") == []


def test_memory_cli_and_api(config_dir: Path, sample_git_repo: Path) -> None:
    _paper(config_dir, sample_git_repo)
    assert "no .agents/ memory" in runner.invoke(cli_app, ["memory"]).output
    memory = sample_git_repo / ".agents" / "memory"
    memory.mkdir(parents=True)
    assert "Tickets: none" in runner.invoke(cli_app, ["memory"]).output
    (memory / "DECISIONS.md").write_text(MEMORY, encoding="utf-8")
    (memory / "HANDOFF.md").write_text("# Handoff\n", encoding="utf-8")
    skill = sample_git_repo / ".agents" / "skills" / "proj-domain"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: proj-domain\n---\n", encoding="utf-8")

    shown = runner.invoke(cli_app, ["memory"])
    assert shown.exit_code == 0
    for part in ("DECISIONS", "█", "proj-domain", "Timeline", "2026-12-01"):
        assert part in shown.output
    one = runner.invoke(cli_app, ["memory", "decisions.md"])
    assert "Keep British spelling" in one.output and "venue asks" in one.output
    parsed = json.loads(runner.invoke(cli_app, ["memory", "--json"]).output)
    assert parsed["present"] and len(parsed["files"]) == 2
    missing = runner.invoke(cli_app, ["memory", "nothing"])
    assert missing.exit_code == 1 and "no memory file" in missing.output

    with TestClient(create_app(config_dir=config_dir)) as client:
        body = client.get("/api/memory").json()
        assert body["project"] == "paper" and body["files"][0]["name"] == "DECISIONS"


def test_bad_names_are_refused_instead_of_guessed(
    config_dir: Path, sample_git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Failures the test matrix found: wrong names must neither succeed nor crash."""
    from leafgit import bib_manager
    from leafgit.materials import MaterialsManager

    ProjectRegistry().add_project("paper", sample_git_repo, "local_only")
    client = TestClient(create_app(config_dir=config_dir))

    materials = MaterialsManager(sample_git_repo)
    source = tmp_path / "idea.md"
    source.write_text("idea\n", encoding="utf-8")
    materials.import_file(source, kind="idea")
    assert materials.delete_material("idea", "typo.md") is False
    assert len(materials.list_materials("idea")) == 1

    unknown = client.post("/api/reviews/export-rebuttal", json={"review_files": ["ghost.md"]})
    assert unknown.status_code == 404
    assert client.get("/api/reviews/ghost.md/matrix").status_code == 404
    assert client.get("/api/reviews/bad%5Cname/matrix").status_code in (400, 404)

    def offline(self: Any, query: str) -> None:
        raise bib_manager.ScholarError("offline")

    monkeypatch.setattr(bib_manager.ScholarBibClient, "search_and_fetch_bibtex", offline)
    assert client.post("/api/bib/search", json={"query": "q"}).status_code == 502
    (sample_git_repo / "refs.bib").write_text("@misc{a, title={A}}\n", encoding="utf-8")
    assert client.post("/api/bib/normalize", json={"sync_scholar": True}).status_code == 502

    def call(tool: str, **arguments: Any) -> int:
        body = {"tool": tool, "arguments": arguments}
        return client.post("/api/mcp/call", json=body).status_code

    assert call("orchestra_save_outline", outline_json="text") == 400
    assert call("read_latex_file", rel_path="main.tex", project="ghost") == 404


def test_sse_disconnect_sends_one_response() -> None:
    import asyncio

    from leafgit.mcp_server import _one_response

    sent: list[str] = []

    async def send(message: dict[str, Any]) -> None:
        sent.append(message["type"])

    async def drive() -> None:
        once = _one_response(send)
        for kind in ("start", "body", "start", "body"):
            await once({"type": f"http.response.{kind}"})

    asyncio.run(drive())
    assert sent == ["http.response.start", "http.response.body"]


def test_mcp_cannot_reach_leafgit_settings_inside_a_paper(
    sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A paper may contain the config folder; the links and cookies in it stay out of reach."""
    from leafgit import mcp_server

    config = sample_git_repo / "dotconfig" / "leafgit"
    monkeypatch.setenv("LEAFGIT_CONFIG_DIR", str(config))
    ProjectRegistry().add_project("paper", sample_git_repo, "local_only")
    before = (config / "projects.yaml").read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="own settings"):
        mcp_server.write_latex_file("dotconfig/leafgit/projects.yaml", "projects: {}\n")
    with pytest.raises(ValueError, match="own settings"):
        mcp_server.read_latex_file("dotconfig/leafgit/projects.yaml")
    assert (config / "projects.yaml").read_text(encoding="utf-8") == before
