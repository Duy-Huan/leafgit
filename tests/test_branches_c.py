"""Branches of the sync engine, the PDF-to-source mapper, the Web IDE routes and the terminals."""

from __future__ import annotations

import base64
import json
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from leafgit import synctex_mapper
from leafgit.event_bus import EventBus
from leafgit.overleaf_wrapper import MAX_DOC_CHARS, OverleafClient
from leafgit.registry import ProjectRegistry
from leafgit.sync_engine import OVERLEAF_BRANCH, SyncEngine
from leafgit.web import pty_manager
from leafgit.web.app import create_app
from leafgit.web.pty_manager import PtyManager


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _engine(repo: Path, config_dir: Path, overleaf: MagicMock) -> SyncEngine:
    return SyncEngine(repo, "ol", "p", overleaf, EventBus(config_dir=config_dir))


def _client(repo: Path, config_dir: Path) -> TestClient:
    ProjectRegistry(config_dir=config_dir).add_project("p", repo, "ol")
    return TestClient(create_app(config_dir=config_dir))


# --- sync_engine ---------------------------------------------------------------------------


def test_crlf_file_that_the_pull_deleted_is_not_written_back(
    sample_git_repo: Path, config_dir: Path
) -> None:
    repo = sample_git_repo
    (repo / "gone.tex").write_bytes(b"a\r\nb\r\n")
    (repo / "kept.tex").write_bytes(b"a\r\nb\r\n")
    ol = MagicMock(spec=OverleafClient)

    def pull(_project: str, dest: Path, mirror: bool = True) -> list[str]:
        (dest / "kept.tex").write_bytes(b"a\nb\nc\n")
        return ["kept.tex"]

    ol.pull.side_effect = pull
    engine = _engine(repo, config_dir, ol)
    engine.mirror_pull()
    assert not (repo / "gone.tex").exists()
    assert (repo / "kept.tex").read_bytes() == b"a\r\nb\r\nc\r\n"
    assert engine._pull_snapshot() == ["kept.tex"]
    held = engine.git._run(["ls-tree", "-r", "--name-only", OVERLEAF_BRANCH]).splitlines()
    assert "kept.tex" in held and "gone.tex" not in held
    assert engine.git.status().clean


def test_a_download_keeps_the_mode_and_what_came_meanwhile(
    sample_git_repo: Path, config_dir: Path
) -> None:
    repo = sample_git_repo
    (repo / ".gitignore").write_text("*.png\n", encoding="utf-8")
    (repo / "run.sh").write_bytes(b"a\n")
    (repo / "run.sh").chmod(0o755)
    ol = MagicMock(spec=OverleafClient)

    def pull(_project: str, dest: Path, mirror: bool = True) -> list[str]:
        (dest / "run.sh").write_bytes(b"b\n")
        (dest / "fig.png").write_bytes(b"theirs")
        (repo / "fig.png").write_bytes(b"made here during the download")
        return ["run.sh", "fig.png"]

    ol.pull.side_effect = pull
    engine = _engine(repo, config_dir, ol)
    engine.git.commit("script")
    engine._pull_snapshot()
    held = engine.git._run(["ls-tree", OVERLEAF_BRANCH, "run.sh"])
    assert held.startswith("100755")
    assert (repo / "fig.png").read_bytes() == b"made here during the download"


def test_snapshot_blob_of_a_folder_is_not_a_file(sample_git_repo: Path, config_dir: Path) -> None:
    (sample_git_repo / "sub").mkdir()
    (sample_git_repo / "sub" / "a.tex").write_text("a\n", encoding="utf-8")
    _git(sample_git_repo, "add", "-A")
    _git(sample_git_repo, "commit", "-qm", "sub")
    engine = _engine(sample_git_repo, config_dir, MagicMock(spec=OverleafClient))
    assert engine._snapshot_blob("HEAD", "sub") is None
    assert engine._snapshot_blob("HEAD", "sub/a.tex") is not None


def test_recording_a_pull_while_on_the_overleaf_branch_keeps_the_branch(
    sample_git_repo: Path, config_dir: Path
) -> None:
    _git(sample_git_repo, "checkout", "-q", "-b", OVERLEAF_BRANCH)
    engine = _engine(sample_git_repo, config_dir, MagicMock(spec=OverleafClient))
    engine._record_synced([], set())
    assert _git(sample_git_repo, "rev-parse", "--abbrev-ref", "HEAD") == OVERLEAF_BRANCH


def test_a_document_that_is_large_in_bytes_but_not_in_characters_is_sent(
    sample_git_repo: Path, config_dir: Path
) -> None:
    (sample_git_repo / "accents.tex").write_text("é" * (MAX_DOC_CHARS // 2 + 10), encoding="utf-8")
    (sample_git_repo / "huge.tex").write_text("x" * (MAX_DOC_CHARS + 10), encoding="utf-8")
    engine = _engine(sample_git_repo, config_dir, MagicMock(spec=OverleafClient))
    assert sorted(engine._oversized_documents()) == ["huge.tex"]


def test_one_way_push_while_on_the_overleaf_branch_keeps_the_branch(
    sample_git_repo: Path, config_dir: Path
) -> None:
    _git(sample_git_repo, "checkout", "-q", "-b", OVERLEAF_BRANCH)
    ol = MagicMock(spec=OverleafClient)

    def pull(_id: str, dest: Path, mirror: bool = True) -> list[str]:
        for path in sample_git_repo.iterdir():
            if path.is_file():
                (dest / path.name).write_bytes(path.read_bytes())
        return []

    ol.pull.side_effect = pull
    engine = _engine(sample_git_repo, config_dir, ol)
    assert engine.mirror_push() == []
    assert _git(sample_git_repo, "rev-parse", "--abbrev-ref", "HEAD") == OVERLEAF_BRANCH


# --- synctex_mapper -------------------------------------------------------------------------


def test_a_repeated_line_keeps_the_first_match(tmp_path: Path) -> None:
    tex = tmp_path / "a.tex"
    tex.write_text("Attention is useful.\nother\nAttention is useful.\n", encoding="utf-8")
    found = synctex_mapper._align_snippet_in_file(tex, "Attention is useful.")
    assert found is not None and found[0] == 1


def test_synctex_hit_without_a_matching_snippet_falls_back_to_the_anchor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tex = tmp_path / "main.tex"
    tex.write_text("first line\nsecond line\n", encoding="utf-8")
    monkeypatch.setattr(synctex_mapper, "_run_synctex_edit", lambda *_a: (tex.resolve(), 2))
    got = synctex_mapper.resolve_pdf_selection(tmp_path, "main.tex", 1, 1.0, 1.0, "zzzzzzzzzzzz")
    assert (got.method, got.start_line, got.exact_latex) == ("anchor", 2, "second line")


def test_fuzzy_search_keeps_the_best_file_and_then_gives_up(tmp_path: Path) -> None:
    (tmp_path / "a.tex").write_text("Attention is useful.\n", encoding="utf-8")
    (tmp_path / "b.tex").write_text("Attention is useful.\n", encoding="utf-8")
    got = synctex_mapper.resolve_pdf_selection(tmp_path, "main.tex", 1, 1.0, 1.0, "Attention is")
    assert (got.method, got.file_path) == ("fuzzy", "a.tex")
    none = synctex_mapper.resolve_pdf_selection(
        tmp_path, "main.tex", 1, 1.0, 1.0, "qqqq wwww eeee rrrr"
    )
    assert none.method != "fuzzy"


# --- web/app.py -----------------------------------------------------------------------------


def test_replace_skips_files_that_are_not_text_and_reports_no_change(
    sample_git_repo: Path, config_dir: Path
) -> None:
    (sample_git_repo / "data.bin").write_bytes(b"Attention")
    client = _client(sample_git_repo, config_dir)
    res = client.post("/api/search/replace", json={"query": "zzz-nothing", "replacement": "x"})
    assert res.status_code == 200
    assert res.json()["files_modified"] == []


def test_file_list_skips_entries_that_are_neither_files_nor_folders(
    sample_git_repo: Path, config_dir: Path
) -> None:
    (sample_git_repo / "dangling.tex").symlink_to(sample_git_repo / "missing-target")
    client = _client(sample_git_repo, config_dir)
    paths = [f["path"] for f in client.get("/api/files").json()["files"]]
    assert "dangling.tex" not in paths and "main.tex" in paths


def test_review_upload_keeps_a_name_that_already_ends_in_md(
    sample_git_repo: Path, config_dir: Path
) -> None:
    client = _client(sample_git_repo, config_dir)
    res = client.post(
        "/api/reviews/upload",
        files=[("files", ("r1.md", b"1. Clarify the title wording please.\n", "text/markdown"))],
    )
    assert res.status_code == 200
    assert res.json()["uploaded"][0]["name"] == "r1.md"


def test_mcp_call_without_a_config_dir_uses_the_environment(
    sample_git_repo: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ProjectRegistry(config_dir=config_dir).add_project("p", sample_git_repo, "ol")
    client = TestClient(create_app())
    ok = client.post("/api/mcp/call", json={"tool": "list_projects", "arguments": {}})
    assert ok.status_code == 200
    ghost = client.post("/api/mcp/call", json={"tool": "no_such_tool", "arguments": {}})
    assert ghost.status_code == 404


def test_a_message_for_a_terminal_that_is_gone_is_stored_but_not_forwarded(
    sample_git_repo: Path, config_dir: Path
) -> None:
    client = _client(sample_git_repo, config_dir)
    sid = client.post(
        "/api/agent/sessions",
        json={
            "agent_name": "claude",
            "session_title": "t",
            "user_intent": "i",
            "agent_response_summary": "s",
        },
    ).json()["id"]
    res = client.post(
        f"/api/agent/sessions/{sid}/messages",
        json={"content": "hello", "pty_session_id": "no-such-terminal"},
    )
    assert res.status_code == 201 and res.json()["forwarded_to_pty"] is False


def test_scoped_edit_for_a_terminal_that_is_gone_goes_to_the_queue(
    sample_git_repo: Path, config_dir: Path
) -> None:
    client = _client(sample_git_repo, config_dir)
    res = client.post(
        "/api/ide/scoped-edit/request",
        json={
            "file_path": "main.tex",
            "start_line": 1,
            "end_line": 1,
            "instruction": "shorter",
            "pty_session_id": "no-such-terminal",
        },
    )
    assert res.status_code == 200 and res.json()["forwarded_to_pty"] is False


def test_an_idle_terminal_keeps_waiting_and_other_json_is_typed(
    sample_git_repo: Path, config_dir: Path
) -> None:
    client = _client(sample_git_repo, config_dir)
    with client.websocket_connect("/ws/pty?cmd=sh&session_id=idle_sh&persist=false") as ws:
        time.sleep(0.4)  # nothing to read for a while: the pump just polls again
        ws.send_text('{"type": "noise"}')  # JSON that is not a resize: typed as it is
        ws.send_text("5")  # JSON that is not an object either
        ws.send_text("echo idle-ok\n")
        seen = ""
        deadline = time.time() + 15
        while "idle-ok" not in seen and time.time() < deadline:
            seen += ws.receive_text()
        assert "idle-ok" in seen


# --- web/pty_manager.py ---------------------------------------------------------------------


def _note(command: str, session_id: str) -> str:
    meta = {"session_id": session_id, "command": command, "cwd": "/", "created_at": 0}
    return base64.b64encode(json.dumps(meta).encode()).decode()


def test_tmux_sessions_of_other_commands_are_not_ours(monkeypatch: pytest.MonkeyPatch) -> None:
    listing = f"{_note('rm', 'evil')}\n{_note('sh', 'mine')}\n"
    monkeypatch.setattr(pty_manager, "_tmux", lambda *_a: listing)
    assert list(pty_manager._tmux_sessions("tmux")) == ["mine"]


def test_restore_does_not_join_a_terminal_it_already_follows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = PtyManager()
    mine = SimpleNamespace(alive=True)
    manager._sessions["a"] = mine  # type: ignore[assignment]
    monkeypatch.setattr(pty_manager, "find_tmux", lambda: "tmux")
    monkeypatch.setattr(pty_manager, "_tmux_sessions", lambda _t: {"a": {"session_id": "a"}})
    manager._restore()
    assert manager._sessions["a"] is mine


def test_detach_all_leaves_a_terminal_that_is_not_in_tmux(monkeypatch: pytest.MonkeyPatch) -> None:
    manager = PtyManager()
    plain = SimpleNamespace(in_tmux=False)
    manager._sessions["plain"] = plain  # type: ignore[assignment]
    manager.detach_all()
    assert manager._sessions["plain"] is plain
