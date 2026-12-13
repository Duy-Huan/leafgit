"""Regression tests for data-loss, security and robustness bugs in the core and web layers."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from typer.testing import CliRunner

from leafgit import cli
from leafgit.agent_sessions import AgentSessionStore
from leafgit.auth_manager import AuthManager
from leafgit.compiler import LatexCompiler
from leafgit.event_bus import EventBus, SyncEvent
from leafgit.git_ops import GitError, GitManager
from leafgit.mcp_server import write_latex_file
from leafgit.orca_pool import OrcaPoolClient
from leafgit.overleaf_wrapper import OverleafClient, OverleafCommandError
from leafgit.registry import ProjectRegistry, RegistryError
from leafgit.remote_bridge import AGENT_BRIDGE_SCRIPT
from leafgit.reviews_manager import ReviewsManager
from leafgit.scoped_edit import ScopedEditStore
from leafgit.sync_engine import OVERLEAF_BRANCH, AutoSyncDaemon, SyncEngine
from leafgit.web.app import create_app
from leafgit.web.pty_manager import PtyManager


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def _client(repo: Path, config_dir: Path, token: str | None = None) -> TestClient:
    ProjectRegistry(config_dir=config_dir).add_project("p", repo, "ol")
    return TestClient(create_app(config_dir=config_dir, auth_token=token))


def _engine(repo: Path, config_dir: Path, overleaf: MagicMock) -> SyncEngine:
    return SyncEngine(repo, "ol", "p", overleaf, EventBus(config_dir=config_dir))


def test_status_handles_unicode_spaces_renames_and_dotfiles(sample_git_repo: Path) -> None:
    (sample_git_repo / "chương 1.tex").write_text("x", encoding="utf-8")
    _git(sample_git_repo, "mv", "refs.bib", "new refs.bib")
    st = GitManager(sample_git_repo).status()
    assert st.untracked == ["chương 1.tex"]
    assert st.staged == ["new refs.bib"]
    assert GitManager(sample_git_repo).file_freshness(".gitignore")["path"] == ".gitignore"


def test_first_commit_in_empty_repo(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-b", "main")
    _git(tmp_path, "config", "user.email", "a@example.com")
    _git(tmp_path, "config", "user.name", "a")
    (tmp_path / "main.tex").write_text("x", encoding="utf-8")
    assert GitManager(tmp_path).status().branch == "main"
    assert GitManager(tmp_path).commit("first")


def test_option_like_refs_are_rejected(sample_git_repo: Path) -> None:
    git = GitManager(sample_git_repo)
    for call in (git.merge_branch, git.create_branch, git.create_tag):
        with pytest.raises(GitError, match="Invalid git argument"):
            call("--force")


def test_web_blocks_option_injection_git_writes_and_cross_site_ws(
    sample_git_repo: Path, config_dir: Path, tmp_path: Path
) -> None:
    client = _client(sample_git_repo, config_dir)
    loot = tmp_path / "pwned"
    assert client.get(f"/api/git/commit/--output={str(loot).lstrip('/')}/diff").status_code == 404
    assert client.get("/api/git/commit/--all/diff").status_code == 404
    res = client.put("/api/files/content", json={"path": ".git/hooks/pre-commit", "content": "x"})
    assert res.status_code == 400
    for url in ("/ws/pty?cmd=sh", "/ws/events"):
        with (
            pytest.raises(WebSocketDisconnect),
            client.websocket_connect(url, headers={"origin": "https://evil.example"}),
        ):
            pass


def test_events_socket_requires_token(sample_git_repo: Path, config_dir: Path) -> None:
    client = _client(sample_git_repo, config_dir, token="s3cret")
    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/ws/events"):
        pass


def test_pty_missing_command_closes_cleanly(
    sample_git_repo: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(sample_git_repo, config_dir)
    monkeypatch.setenv("PATH", "/nonexistent")
    with pytest.raises(WebSocketDisconnect) as exc, client.websocket_connect("/ws/pty?cmd=agy"):
        pass
    assert exc.value.code == 1011


def test_literal_replace_keeps_backslashes_and_skips_non_utf8(
    sample_git_repo: Path, config_dir: Path
) -> None:
    latin = sample_git_repo / "latin.tex"
    latin.write_bytes(b"Hello caf\xe9\n")
    client = _client(sample_git_repo, config_dir)
    res = client.post("/api/search/replace", json={"query": "Hello", "replacement": r"\textbf{Hi}"})
    assert res.status_code == 200
    assert r"\textbf{Hi}" in (sample_git_repo / "main.tex").read_text(encoding="utf-8")
    assert latin.read_bytes() == b"Hello caf\xe9\n"
    bad = client.post(
        "/api/search/replace", json={"query": "(a)", "replacement": r"\9", "regex": True}
    )
    assert bad.status_code == 400


def test_sync_keeps_remote_pdfs(sample_git_repo: Path, config_dir: Path) -> None:
    ol = MagicMock(spec=OverleafClient)
    ol.pull.return_value = []
    ol.push.return_value = []
    ol.list_files.return_value = [{"id": "d1", "path": "images/fig.pdf"}]
    engine = _engine(sample_git_repo, config_dir, ol)
    assert engine.dry_run_plan().only_remote == []
    assert engine.sync_bidirectional(push_github=False).deleted_remote == []
    ol._run.assert_not_called()


def test_failed_pull_returns_to_user_branch(sample_git_repo: Path, config_dir: Path) -> None:
    def _broken_pull(*_args: object, **_kwargs: object) -> list[str]:
        (sample_git_repo / "main.tex").write_text("half written", encoding="utf-8")
        raise RuntimeError("network down")

    ol = MagicMock(spec=OverleafClient)
    ol.pull.side_effect = _broken_pull
    engine = _engine(sample_git_repo, config_dir, ol)
    with pytest.raises(RuntimeError):
        engine.sync_bidirectional(push_github=False)
    assert engine.git.current_branch() == "main"
    assert "Hello LeafGit" in (sample_git_repo / "main.tex").read_text(encoding="utf-8")
    assert not engine._branch_exists(OVERLEAF_BRANCH)

    # A later failure, once the tracking branch exists, keeps the leftovers in a stash.
    _git(sample_git_repo, "branch", OVERLEAF_BRANCH)
    with pytest.raises(RuntimeError):
        engine.sync_bidirectional(push_github=False)
    assert engine.git.current_branch() == "main"
    assert "failed Overleaf pull" in engine.git._run(["stash", "list"])


@pytest.mark.parametrize("checkout", [["--detach"], ["-b", OVERLEAF_BRANCH]])
def test_sync_refuses_unsafe_branch(
    sample_git_repo: Path, config_dir: Path, checkout: list[str]
) -> None:
    _git(sample_git_repo, "checkout", *checkout)
    client = _client(sample_git_repo, config_dir)
    res = client.post("/api/sync/3way", json={"push_github": False})
    assert res.status_code == 400


async def test_daemon_survives_a_failed_cycle(
    config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    daemon = AutoSyncDaemon(config_dir=config_dir)
    monkeypatch.setattr(daemon, "run_once", MagicMock(side_effect=RuntimeError("boom")))
    queue = daemon.bus.subscribe()
    daemon.start(interval_seconds=60)
    event = await asyncio.wait_for(queue.get(), 5)
    assert event.event_type == "sync_error"
    assert daemon.status()["running"] is True
    await daemon.stop()


async def test_publish_from_worker_thread_wakes_subscriber(config_dir: Path) -> None:
    bus = EventBus(config_dir=config_dir)
    queue = bus.subscribe()
    waiter = asyncio.create_task(queue.get())
    await asyncio.sleep(0)
    await asyncio.to_thread(bus.publish_sync, SyncEvent(event_type="t", message="m"))
    assert (await asyncio.wait_for(waiter, 2)).event_type == "t"


def test_compiler_tolerates_binary_output_and_nested_main(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "pdflatex"
    fake.write_text(
        "#!/bin/sh\nprintf '\\351\\n'\nfor a; do case $a in -output-directory=*) "
        'echo pdf > "${a#*=}/main.pdf";; esac; done\n',
        encoding="utf-8",
    )
    fake.chmod(0o755)
    (tmp_path / "paper").mkdir()
    (tmp_path / "paper" / "main.tex").write_text("x", encoding="utf-8")
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.setattr(shutil, "which", lambda name: None)  # the engine alone
    assert LatexCompiler().compile(tmp_path, main_tex="paper/main.tex").success


def test_corrupted_registry_is_reported_not_erased(config_dir: Path) -> None:
    registry_file = config_dir / "projects.yaml"
    registry_file.write_text("projects: [unclosed", encoding="utf-8")
    with pytest.raises(RegistryError, match="Corrupted"):
        ProjectRegistry(config_dir=config_dir)
    assert registry_file.read_text(encoding="utf-8") == "projects: [unclosed"


def test_rejected_edit_cannot_be_applied(sample_git_repo: Path) -> None:
    store = ScopedEditStore(sample_git_repo)
    task = store.create_task("p", "main.tex", 3, 3, "x")
    store.submit_proposal(task.edit_id, "changed")
    store.reject_task(task.edit_id)
    with pytest.raises(ValueError, match="already rejected"):
        store.accept_task(task.edit_id)


def test_broken_scoped_edit_store_is_tolerated(sample_git_repo: Path) -> None:
    store = ScopedEditStore(sample_git_repo)
    store.store_path.parent.mkdir(parents=True)
    for broken in ("{}", '[{"edit_id": 1}]'):
        store.store_path.write_text(broken, encoding="utf-8")
        assert store.list_tasks() == []


def test_synced_record_cannot_escape_records_dir(sample_git_repo: Path, config_dir: Path) -> None:
    records = sample_git_repo / ".paper_materials" / "agent_sessions" / "records"
    records.mkdir(parents=True)
    (records / "list.json").write_text("[]", encoding="utf-8")
    evil = {"session": {"session_uid": "../../x", "device_id": "../../../evil"}}
    (records / "evil.json").write_text(json.dumps(evil), encoding="utf-8")
    store = AgentSessionStore(config_dir=config_dir)
    assert store.hydrate_from_repo(sample_git_repo, "p")["imported"] == 1
    target = store.export_session_record(store.list_sessions()[0].id, sample_git_repo)
    assert target is not None and target.resolve().parent == records.resolve()


def test_subscribe_without_running_loop_still_receives(config_dir: Path) -> None:
    bus = EventBus(config_dir=config_dir)
    queue = bus.subscribe()
    bus.publish_sync(SyncEvent(event_type="t", message="m"))
    assert queue.get_nowait().event_type == "t"


def test_exited_pty_sessions_are_closed_once(tmp_path: Path) -> None:
    manager = PtyManager()
    first = manager.get_or_create("s", "sh", tmp_path)
    first.write("exit\n")
    first.proc.wait(timeout=5)
    first.write("ignored")
    second = manager.get_or_create("s", "sh", tmp_path)
    assert second is not first
    first.terminate()
    assert second.alive
    second.write("exit\n")
    second.proc.wait(timeout=5)
    assert manager.list_sessions() == []


def _bridge_calls(provider: str, session_uid: str, *results: tuple[int, str]) -> list[list[str]]:
    namespace: dict[str, object] = {"__name__": "bridge"}
    exec(AGENT_BRIDGE_SCRIPT.replace("__LEAFGIT_URL_JSON__", '"http://x"'), namespace)
    fake = MagicMock()
    fake.run.side_effect = [MagicMock(returncode=rc, stdout="", stderr=err) for rc, err in results]
    namespace["subprocess"] = fake
    namespace["_run_native_cli"](provider, "hi", session_uid, "m")  # type: ignore[operator]
    return [call.args[0] for call in fake.run.call_args_list]


def test_bridge_passes_options_the_cli_can_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LEAFGIT_BRIDGE_STATE", str(tmp_path / "state.json"))
    agy = ["agy", "-p", "hi", "--output-format", "json"]
    assert _bridge_calls("agy", "uid", (0, "")) == [agy]
    assert _bridge_calls("claude", "-x", (0, "")) == [["claude", "-p", "--model", "m", "--", "hi"]]


def test_bridge_creates_the_claude_session_on_first_turn() -> None:
    """A LeafGit chat id is unknown to claude until a session is created under it."""
    uid, sid = "0" * 31 + "1", "00000000-0000-0000-0000-000000000001"
    base = ["claude", "-p", "--model", "m"]
    resume = [*base, "--resume", sid, "--", "hi"]
    create = [*base, "--session-id", sid, "--", "hi"]
    missing = (1, f"No conversation found with session ID: {sid}")
    assert _bridge_calls("claude", uid, missing, (0, "")) == [resume, create]
    assert _bridge_calls("claude", uid, (0, "")) == [resume]
    assert _bridge_calls("claude", uid, (1, "rate limited")) == [resume]


@pytest.mark.parametrize("writable", [True, False])
def test_bridge_continues_the_agy_conversation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, writable: bool
) -> None:
    state = tmp_path / "state.json" if writable else tmp_path / "missing" / "state.json"
    monkeypatch.setenv("LEAFGIT_BRIDGE_STATE", str(state))
    namespace: dict[str, object] = {"__name__": "bridge"}
    exec(AGENT_BRIDGE_SCRIPT.replace("__LEAFGIT_URL_JSON__", '"http://x"'), namespace)
    fake = MagicMock()
    answer = json.dumps({"conversation_id": "c-1", "response": "OK\n"})
    fake.run.return_value = MagicMock(returncode=0, stdout=answer, stderr="")
    namespace["subprocess"] = fake
    run = namespace["_run_native_cli"]
    assert run("agy", "one", "chat", None) == "OK"  # type: ignore[operator]
    assert run("agy", "two", "chat", None) == "OK"  # type: ignore[operator]
    resumed = fake.run.call_args.args[0][-2:] == ["--conversation", "c-1"]
    assert resumed is writable


def test_orca_token_is_never_committed(sample_git_repo: Path) -> None:
    client = OrcaPoolClient(sample_git_repo)
    client.config_path.parent.mkdir(parents=True)
    (client.sessions_dir / ".gitignore").write_text("other", encoding="utf-8")
    client.configure(bridge_url="http://127.0.0.1:1", auth_token="s3cret", enabled=False)
    GitManager(sample_git_repo).commit("all")
    tracked = GitManager(sample_git_repo)._run(["ls-files"])
    assert "orca_pool.json" not in tracked


def test_invalid_hook_url_is_a_client_error(sample_git_repo: Path, config_dir: Path) -> None:
    client = _client(sample_git_repo, config_dir)
    res = client.post("/api/remote-sync/install", json={"leafgit_url": "ftp://x"})
    assert res.status_code == 400


def test_create_files_and_folders(sample_git_repo: Path, config_dir: Path) -> None:
    client = _client(sample_git_repo, config_dir)

    def create(path: str, kind: str = "file") -> int:
        return client.post("/api/files", json={"path": path, "kind": kind}).status_code

    assert create("sections", "folder") == 201
    assert "sections" in client.get("/api/files").json()["folders"]
    assert create("sections/intro.tex") == 201
    assert create("chapters/01/data.csv") == 201
    assert (sample_git_repo / "chapters/01/data.csv").read_text(encoding="utf-8") == ""
    original = (sample_git_repo / "main.tex").read_text(encoding="utf-8")
    assert create("main.tex") == 409
    assert (sample_git_repo / "main.tex").read_text(encoding="utf-8") == original
    for bad in ("", ".", "../out.tex", ".git/x", "node_modules/x", "main.tex/child.tex"):
        assert create(bad) == 400, bad


def test_rename_move_and_delete_entries(sample_git_repo: Path, config_dir: Path) -> None:
    client = _client(sample_git_repo, config_dir)
    (sample_git_repo / "a" / "b").mkdir(parents=True)
    (sample_git_repo / "a" / "b" / "x.tex").write_text("x", encoding="utf-8")

    def move(path: str, new_path: str) -> int:
        return client.patch("/api/files", json={"path": path, "new_path": new_path}).status_code

    def delete(path: str) -> int:
        return client.delete("/api/files", params={"path": path}).status_code

    assert move("a/b/x.tex", "a/y.tex") == 200
    assert move("a", "chapters") == 200
    assert (sample_git_repo / "chapters" / "y.tex").is_file()
    assert move("chapters/y.tex", "refs.bib") == 409
    assert move("chapters", "chapters/inner") == 400
    assert move("chapters/y.tex", "refs.bib/y.tex") == 400
    assert move("main.tex", "other.tex") == 400
    assert move("missing.tex", "z.tex") == 404
    (sample_git_repo / "link.tex").symlink_to(sample_git_repo / "refs.bib")
    for bad in ("main.tex", ".git", ".", "../x", "link.tex"):
        assert delete(bad) == 400, bad
    (sample_git_repo / "chapters" / ".paper_materials").mkdir()
    assert delete("chapters") == 400
    (sample_git_repo / "chapters" / ".paper_materials").rmdir()
    assert delete("chapters/y.tex") == 200
    assert delete("chapters") == 200
    assert not (sample_git_repo / "chapters").exists()
    assert (sample_git_repo / "refs.bib").is_file()


def test_upload_and_download(sample_git_repo: Path, config_dir: Path) -> None:
    client = _client(sample_git_repo, config_dir)
    payload = b"\x89PNG\x00\xff"

    def upload(folder: str, name: str) -> int:
        return client.post(
            "/api/files/upload", params={"folder": folder}, files={"file": (name, payload)}
        ).status_code

    assert upload("images", "fig.png") == 201
    assert upload("", "top.png") == 201
    assert upload("images", "fig.png") == 409
    replaced = client.post(
        "/api/files/upload",
        params={"folder": "images", "overwrite": "true"},
        files={"file": ("fig.png", b"new")},
    )
    assert replaced.status_code == 201
    assert (sample_git_repo / "images" / "fig.png").read_bytes() == b"new"
    folder_clash = client.post(
        "/api/files/upload",
        params={"overwrite": "true"},
        files={"file": ("images", b"x")},
    )
    assert folder_clash.status_code == 409  # a folder is never replaced by a file
    (sample_git_repo / "images" / "fig.png").write_bytes(payload)
    assert upload("main.tex", "fig.png") == 400
    assert upload("../out", "fig.png") == 400
    res = client.get("/api/files/download", params={"path": "images/fig.png"})
    assert res.content == payload
    assert "attachment" in res.headers["content-disposition"]
    assert client.get("/api/files/download", params={"path": "nope"}).status_code == 404


@pytest.mark.parametrize("exit_code", [0, 1])
def test_latexmk_reports_final_pass_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exit_code: int
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "latexmk"
    fake.write_text(
        "#!/bin/sh\necho 'LaTeX Warning: Citation x undefined'\necho '! Early failure'\n"
        f"echo 'LaTeX Warning: Final warning' > main.log\necho pdf > main.pdf\nexit {exit_code}\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    (tmp_path / "main.tex").write_text("x", encoding="utf-8")
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    result = LatexCompiler().compile(tmp_path, engine="latexmk")
    if exit_code == 0:
        assert [w.message for w in result.warnings] == ["Final warning"]
        assert result.errors == []
    else:
        assert [e.message for e in result.errors] == ["Early failure"]


def test_cross_site_requests_and_latexmkrc_are_refused(
    sample_git_repo: Path, config_dir: Path
) -> None:
    client = _client(sample_git_repo, config_dir)
    evil = {"origin": "http://evil.example"}
    upload = {"file": (".latexmkrc", b"system('id');")}
    assert client.post("/api/files/upload", files=upload, headers=evil).status_code == 403
    assert client.post("/api/projects/p/activate", headers=evil).status_code == 403
    assert client.post("/api/projects/p/activate", headers={"origin": "null"}).status_code == 403
    same = {"origin": "http://testserver"}
    assert client.post("/api/projects/p/activate", headers=same).status_code == 200
    for name in (".latexmkrc", "latexmkrc", "sub/.LatexmkRC"):
        assert client.post("/api/files", json={"path": name}).status_code == 400
        body = {"path": name, "content": "x"}
        assert client.put("/api/files/content", json=body).status_code == 400
        move = {"path": "refs.bib", "new_path": name}
        assert client.patch("/api/files", json=move).status_code == 400
    assert client.post("/api/files/upload", files=upload).status_code == 400


def test_unknown_host_names_are_refused(
    sample_git_repo: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(sample_git_repo, config_dir)

    def status(host: str) -> int:
        return client.get("/api/projects", headers={"host": host}).status_code

    for host in ("localhost:8765", "127.0.0.1:8765", "[::1]:8765", "192.168.1.5", "leafgit"):
        assert status(host) == 200, host
    assert status("host.containers.internal:8765") == 200
    assert status("evil.example:8765") == 403
    rebound = {"host": "evil.example:8765", "origin": "http://evil.example:8765"}
    with (
        pytest.raises(WebSocketDisconnect),
        client.websocket_connect("/ws/pty?cmd=sh", headers=rebound),
    ):
        pass
    monkeypatch.setenv("LEAFGIT_ALLOWED_HOSTS", "papers.example.org, evil.example")
    assert status("evil.example:8765") == 200


def test_git_and_overleaf_errors_are_not_500(
    tmp_path: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(tmp_path, config_dir)
    assert client.get("/api/git/status").status_code == 400
    (tmp_path / "main.tex").write_text("x", encoding="utf-8")
    monkeypatch.setenv("PATH", "/nonexistent")
    assert client.post("/api/overleaf/push").status_code == 502


def _fake_overleaf(remote_text: str) -> MagicMock:
    ol = MagicMock(spec=OverleafClient)

    def _pull(_id: str, dest: Path, mirror: bool = True) -> list[str]:
        (dest / "main.tex").write_text(remote_text, encoding="utf-8")
        return ["main.tex"]

    ol.pull.side_effect = _pull
    ol.push.return_value = []
    ol.list_files.return_value = [{"path": "/main.tex", "type": "doc"}]
    return ol


def test_first_sync_never_overwrites_local_work(sample_git_repo: Path, config_dir: Path) -> None:
    local = (sample_git_repo / "main.tex").read_text(encoding="utf-8")
    engine = _engine(sample_git_repo, config_dir, _fake_overleaf("old overleaf copy\n"))
    report = engine.sync_bidirectional(push_github=False)
    assert report.status == "conflict"
    assert report.conflicts == ["main.tex"]
    assert (sample_git_repo / "main.tex").read_text(encoding="utf-8") == local
    assert (sample_git_repo / "refs.bib").is_file()


def test_repeated_edits_of_one_line_do_not_conflict(
    sample_git_repo: Path, config_dir: Path
) -> None:
    main = sample_git_repo / "main.tex"
    remote = {"main.tex": main.read_bytes()}
    ol = _stateful_overleaf(sample_git_repo, remote, set())
    engine = _engine(sample_git_repo, config_dir, ol)
    for text in (main.read_text(encoding="utf-8"), "two\n", "three\n", "four\n"):
        main.write_text(text, encoding="utf-8")
        report = engine.sync_bidirectional(push_github=False)
        assert report.status == "synced", report.message
        assert "not synced" not in report.message
    assert main.read_text(encoding="utf-8") == "four\n"
    assert remote["main.tex"] == b"four\n"


def test_unplaceable_files_are_reported(sample_git_repo: Path, config_dir: Path) -> None:
    ol = _fake_overleaf((sample_git_repo / "main.tex").read_text(encoding="utf-8"))
    ol.skipped = ["sections/new.tex"]
    pull = ol.pull.side_effect

    def _pull(project: str, dest: Path, mirror: bool = True) -> list[str]:
        return [*(pull(project, dest, mirror) if pull else ol.pull.return_value), "gone.tex"]

    ol.pull.side_effect = _pull
    ol.list_files.return_value = [{"path": "/gone.tex"}, {"path": "/sections/new.tex"}]
    report = _engine(sample_git_repo, config_dir, ol).sync_bidirectional(push_github=False)
    assert "gone.tex, refs.bib, sections/new.tex" in report.message
    ol._run.assert_not_called()


def test_real_cli_format_stdin_and_safe_mirror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = OverleafClient()
    calls: list[tuple[list[str], str | None]] = []
    entities = {"entities": [{"path": "/main.tex"}, {"path": "/sections/a.tex"}]}

    def _run(args: list[str], stdin: str | None = None) -> str:
        calls.append((args, stdin))
        if args[0] == "zip":
            with zipfile.ZipFile(args[-1], "w") as zf:
                zf.writestr("main.tex", "remote")
        return json.dumps(entities) if args[0] == "files" else "{}"

    monkeypatch.setattr(client, "_run", _run)
    assert [f["path"] for f in client.list_files("p")] == ["/main.tex", "/sections/a.tex"]
    for rel in ("main.tex", "sections/a.tex", "sections/new.tex", ".gitignore", "README.md"):
        (tmp_path / rel).parent.mkdir(exist_ok=True)
        (tmp_path / rel).write_text("x" * 200_000, encoding="utf-8")
    client.push("p", tmp_path, files=["main.tex", "sections/a.tex", "sections/new.tex"])
    assert client.skipped == ["sections/new.tex"]
    assert (["edit", "p", "main.tex"], "x" * 200_000) in calls
    client.pull("p", tmp_path)
    assert (tmp_path / ".gitignore").is_file()
    assert (tmp_path / "README.md").is_file()
    assert not (tmp_path / "sections" / "new.tex").exists()
    entities.clear()
    with pytest.raises(OverleafCommandError, match="no 'files' list"):
        client.list_files("p")


def test_empty_archive_changes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = OverleafClient()

    def _run(args: list[str], stdin: str | None = None) -> str:
        zipfile.ZipFile(args[-1], "w").close()
        return ""

    monkeypatch.setattr(client, "_run", _run)
    (tmp_path / "main.tex").write_text("keep", encoding="utf-8")
    with pytest.raises(OverleafCommandError, match="empty"):
        client.pull("p", tmp_path)
    assert (tmp_path / "main.tex").is_file()


def test_citations_get_every_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A manual `thebibliography` and `\\ref` need more than one pass too, not only BibTeX."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "latexmk"
    fake.write_text('#!/bin/sh\necho "$@" > args\necho pdf > main.pdf\n', encoding="utf-8")
    fake.chmod(0o755)
    (tmp_path / "main.tex").write_text("\\input{back}\n", encoding="utf-8")
    (tmp_path / "back.tex").write_text("\\begin{thebibliography}{1}\n", encoding="utf-8")
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    assert LatexCompiler().compile(tmp_path, engine="xelatex").success
    assert (tmp_path / "args").read_text(encoding="utf-8").startswith("-norc -pdfxe -synctex=1")


def _stateful_overleaf(repo: Path, remote: dict[str, bytes], rejected: set[str]) -> MagicMock:
    """A server that keeps what is pushed, except files it silently refuses."""
    ol = MagicMock(spec=OverleafClient)

    def _pull(_id: str, dest: Path, mirror: bool = True) -> list[str]:
        if mirror:
            for path in dest.glob("*.*"):
                if path.name not in remote and not path.name.startswith("."):
                    path.unlink()
        for name, data in remote.items():
            (dest / name).write_bytes(data)
        return sorted(remote)

    def _push(
        _id: str, _src: Path, files: list[str], mirror: bool = False, **_: object
    ) -> list[str]:
        remote.update({f: (repo / f).read_bytes() for f in files if f not in rejected})
        return files

    ol.pull.side_effect = _pull
    ol.push.side_effect = _push
    ol.list_files.side_effect = lambda _id: [{"path": name} for name in remote]
    return ol


def test_silently_refused_upload_survives_the_next_sync(
    sample_git_repo: Path, config_dir: Path
) -> None:
    remote = {"main.tex": (sample_git_repo / "main.tex").read_bytes()}
    ol = _stateful_overleaf(sample_git_repo, remote, {"fig.png"})
    (sample_git_repo / "fig.png").write_bytes(b"png")
    engine = _engine(sample_git_repo, config_dir, ol)
    for _ in range(3):
        report = engine.sync_bidirectional(push_github=False)
        assert report.status == "synced", report.message
        assert "fig.png" in report.message
        assert (sample_git_repo / "fig.png").read_bytes() == b"png"
    assert "fig.png" not in engine.load_sync_state().file_hashes


def test_failed_verification_keeps_the_old_merge_base(
    sample_git_repo: Path, config_dir: Path
) -> None:
    remote = {"main.tex": (sample_git_repo / "main.tex").read_bytes()}
    ol = _stateful_overleaf(sample_git_repo, remote, set())
    pull = ol.pull.side_effect

    def _pull(project: str, dest: Path, mirror: bool = True) -> list[str]:
        if not mirror:
            raise OverleafCommandError("offline")
        return pull(project, dest, mirror)

    ol.pull.side_effect = _pull
    engine = _engine(sample_git_repo, config_dir, ol)
    assert engine.sync_bidirectional(push_github=False).status == "synced"
    assert engine.git._run(["rev-parse", OVERLEAF_BRANCH]) != engine.git._run(["rev-parse", "HEAD"])


def test_git_ignored_files_are_not_touched_by_the_mirror(
    sample_git_repo: Path, config_dir: Path
) -> None:
    (sample_git_repo / ".gitignore").write_text("private.txt\nstale.txt\n", encoding="utf-8")
    (sample_git_repo / "private.txt").write_text("mine", encoding="utf-8")
    (sample_git_repo / "stale.txt").write_text("newer here", encoding="utf-8")
    remote = {"main.tex": (sample_git_repo / "main.tex").read_bytes(), "stale.txt": b"old"}
    ol = _stateful_overleaf(sample_git_repo, remote, {"private.txt"})
    _engine(sample_git_repo, config_dir, ol).sync_bidirectional(push_github=False)
    assert (sample_git_repo / "private.txt").read_text(encoding="utf-8") == "mine"
    assert (sample_git_repo / "stale.txt").read_text(encoding="utf-8") == "newer here"


@pytest.mark.parametrize(
    ("answer", "ok"), [('{"success": true}', True), ('{"success": false}', False)]
)
def test_upload_answer_is_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: str, ok: bool
) -> None:
    client = OverleafClient()
    monkeypatch.setattr(
        client, "_run", lambda args, stdin=None: "[]" if args[0] == "files" else answer
    )
    (tmp_path / "fig.png").write_bytes(b"png")
    assert client.push("p", tmp_path, mirror=False) == (["fig.png"] if ok else [])
    assert client.skipped == ([] if ok else ["fig.png"])


def test_malformed_host_and_origin_are_refused(sample_git_repo: Path, config_dir: Path) -> None:
    client = _client(sample_git_repo, config_dir)
    assert client.get("/api/projects", headers={"host": "[abc"}).status_code == 403
    res = client.post("/api/projects/p/activate", headers={"origin": "http://[abc"})
    assert res.status_code == 403


def test_mcp_cannot_write_latexmkrc(sample_git_repo: Path, config_dir: Path) -> None:
    _client(sample_git_repo, config_dir)
    with pytest.raises(ValueError, match="latexmkrc"):
        write_latex_file("sub/.latexmkrc", "system('id');")
    assert not (sample_git_repo / "sub").exists()


def test_text_reviews_are_listed(sample_git_repo: Path) -> None:
    manager = ReviewsManager(sample_git_repo)
    manager.save_review("round1.txt", "Reviewer 1: clarify.")
    manager.save_review("notes.pdf", "x")
    assert [r["name"] for r in manager.list_reviews()] == ["round1.txt"]


def test_cli_reports_overleaf_errors_without_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "app", MagicMock(side_effect=OverleafCommandError("not logged in")))
    with pytest.raises(SystemExit) as exit_info:
        cli.main()
    assert exit_info.value.code == 1
    assert "Error: not logged in" in capsys.readouterr().out


def test_daemon_command_keeps_running_after_a_failed_cycle(
    config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_once = MagicMock(side_effect=[OverleafCommandError("offline"), KeyboardInterrupt])
    monkeypatch.setattr(AutoSyncDaemon, "run_once", run_once)
    monkeypatch.setattr("time.sleep", lambda _s: None)
    result = CliRunner().invoke(cli.app, ["daemon", "--interval", "1", "--no-github"])
    assert "offline" in result.output
    assert run_once.call_count == 2


@pytest.mark.parametrize("conflicting", [False, True])
def test_sync_brings_in_commits_pushed_from_another_machine(
    sample_git_repo: Path, config_dir: Path, tmp_path: Path, conflicting: bool
) -> None:
    origin, laptop = tmp_path / "origin.git", tmp_path / "laptop"
    _git(sample_git_repo, "clone", "--bare", str(sample_git_repo), str(origin))
    _git(sample_git_repo, "remote", "add", "origin", str(origin))
    _git(sample_git_repo, "clone", str(origin), str(laptop))
    _git(laptop, "config", "user.email", "l@example.com")
    _git(laptop, "config", "user.name", "laptop")
    name = "main.tex" if conflicting else "laptop.tex"
    (laptop / name).write_text("from laptop\n", encoding="utf-8")
    _git(laptop, "add", "-A")
    _git(laptop, "commit", "-m", "laptop")
    _git(laptop, "push", "origin", "main")
    main = sample_git_repo / "main.tex"
    if conflicting:
        main.write_text("from home\n", encoding="utf-8")
    remote = {"main.tex": main.read_bytes()}
    engine = _engine(
        sample_git_repo, config_dir, _stateful_overleaf(sample_git_repo, remote, set())
    )
    report = engine.sync_bidirectional(push_github=True)
    if conflicting:
        assert report.status == "conflict"
        assert report.conflicts == ["main.tex"]
        assert main.read_text(encoding="utf-8") == "from home\n"
    else:
        assert report.status == "synced", report.message
        assert (sample_git_repo / "laptop.tex").is_file()
        assert remote["laptop.tex"] == b"from laptop\n"
        _git(laptop, "pull", "origin", "main")


def test_github_token_can_be_kept_on_a_volume(
    tmp_path: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    creds = tmp_path / "volume" / "git-credentials"
    creds.parent.mkdir()
    creds.write_text("https://u:tok123@github.com\nhttps://u:other@gitlab.com\n", encoding="utf-8")
    creds.chmod(0o600)
    monkeypatch.setenv("LEAFGIT_GIT_CREDENTIALS", str(creds))
    manager = AuthManager(config_dir=config_dir, home_dir=tmp_path)
    (config_dir / "credentials.json").write_text(
        json.dumps({"github": {"token": "tok123", "username": "u"}}), encoding="utf-8"
    )
    assert manager.get_status()["github"]["source"] == "pat"
    manager.clear_github_auth()
    assert creds.stat().st_mode & 0o777 == 0o600
    assert "tok123" not in creds.read_text(encoding="utf-8")
    assert "other@gitlab.com" in creds.read_text(encoding="utf-8")
    assert manager.get_status()["github"]["connected"] is False


@pytest.mark.parametrize("on_remote", [False, True])
def test_gitignore_added_after_clean_sync_keeps_ignored_file(
    sample_git_repo: Path, config_dir: Path, on_remote: bool
) -> None:
    main = sample_git_repo / "main.tex"
    remote = {"main.tex": main.read_bytes()}
    ol = _stateful_overleaf(sample_git_repo, remote, {"notes.txt"})
    engine = _engine(sample_git_repo, config_dir, ol)

    # Initial clean sync before .gitignore ignores notes.txt
    assert engine.sync_bidirectional(push_github=False).status == "synced"

    if on_remote:
        remote["notes.txt"] = b"remote notes\n"
    (sample_git_repo / ".gitignore").write_text(".leafgit/\nnotes.txt\n", encoding="utf-8")
    (sample_git_repo / "notes.txt").write_text("my private notes\n", encoding="utf-8")

    for i in range(1, 4):
        main.write_text(f"revision {i}\n", encoding="utf-8")
        report = engine.sync_bidirectional(push_github=False)
        assert report.status == "synced", report.message
        assert (sample_git_repo / "notes.txt").read_text(encoding="utf-8") == "my private notes\n"
        assert remote["main.tex"] == f"revision {i}\n".encode()
        if on_remote:
            assert remote["notes.txt"] == b"remote notes\n"
        else:
            assert "notes.txt" not in remote


def test_refused_upload_allows_repeated_edits_and_remote_updates(
    sample_git_repo: Path, config_dir: Path
) -> None:
    main = sample_git_repo / "main.tex"
    main.write_text("line1 v0\nline2 stable\nline3 tail\n", encoding="utf-8")
    _git(sample_git_repo, "add", "-A")
    _git(sample_git_repo, "commit", "-m", "initial")
    remote = {"main.tex": main.read_bytes()}
    ol = _stateful_overleaf(sample_git_repo, remote, {"blocked.bin"})
    engine = _engine(sample_git_repo, config_dir, ol)

    assert engine.sync_bidirectional(push_github=False).status == "synced"
    (sample_git_repo / "blocked.bin").write_bytes(b"\x89PNG\r\n")

    # Edit the same line three times with a sync after each: always synced, refused file stays.
    for v in range(1, 4):
        main.write_text(f"line1 v{v}\nline2 stable\nline3 tail\n", encoding="utf-8")
        report = engine.sync_bidirectional(push_github=False)
        assert report.status == "synced", report.message
        assert "blocked.bin" in report.message
        assert (sample_git_repo / "blocked.bin").read_bytes() == b"\x89PNG\r\n"
        assert remote["main.tex"] == f"line1 v{v}\nline2 stable\nline3 tail\n".encode()
        assert "blocked.bin" not in remote

    # Remote collaborator edits another line and adds a new file: both arrive locally.
    remote["main.tex"] = b"line1 v3\nline2 stable\nline3 from_overleaf\n"
    remote["collab.tex"] = b"added on overleaf\n"
    report = engine.sync_bidirectional(push_github=False)
    assert report.status == "synced", report.message
    assert main.read_text(encoding="utf-8") == "line1 v3\nline2 stable\nline3 from_overleaf\n"
    assert (sample_git_repo / "collab.tex").read_text(encoding="utf-8") == "added on overleaf\n"
    assert (sample_git_repo / "blocked.bin").read_bytes() == b"\x89PNG\r\n"
    assert remote["main.tex"] == b"line1 v3\nline2 stable\nline3 from_overleaf\n"
    assert remote["collab.tex"] == b"added on overleaf\n"


def test_undeletable_remote_file_stays_deleted_locally(
    sample_git_repo: Path, config_dir: Path
) -> None:
    main = sample_git_repo / "main.tex"
    obsolete = sample_git_repo / "old.tex"
    obsolete.write_text("to delete\n", encoding="utf-8")
    _git(sample_git_repo, "add", "-A")
    _git(sample_git_repo, "commit", "-m", "add old.tex")

    remote = {"main.tex": main.read_bytes(), "old.tex": obsolete.read_bytes()}
    # list_files omits "id", so Overleaf cannot delete old.tex remotely.
    ol = _stateful_overleaf(sample_git_repo, remote, set())
    engine = _engine(sample_git_repo, config_dir, ol)

    assert engine.sync_bidirectional(push_github=False).status == "synced"
    obsolete.unlink()

    for v in range(1, 4):
        main.write_text(f"main v{v}\n", encoding="utf-8")
        report = engine.sync_bidirectional(push_github=False)
        assert report.status == "synced", report.message
        assert "old.tex" in report.message
        assert not obsolete.exists()
        assert remote["main.tex"] == f"main v{v}\n".encode()
        assert remote["old.tex"] == b"to delete\n"


def test_github_merge_failure_without_conflicts_raises_git_error(
    sample_git_repo: Path, config_dir: Path, tmp_path: Path
) -> None:
    # Remote has an unrelated commit history: git merge fails with no unmerged paths.
    other = tmp_path / "other"
    other.mkdir()
    _git(other, "init", "-b", "main")
    _git(other, "config", "user.email", "l@example.com")
    _git(other, "config", "user.name", "laptop")
    (other / "README.md").write_text("unrelated\n", encoding="utf-8")
    _git(other, "add", "-A")
    _git(other, "commit", "-m", "unrelated root")
    origin = tmp_path / "origin.git"
    _git(other, "clone", "--bare", str(other), str(origin))
    _git(sample_git_repo, "remote", "add", "origin", str(origin))

    remote = {"main.tex": (sample_git_repo / "main.tex").read_bytes()}
    engine = _engine(
        sample_git_repo, config_dir, _stateful_overleaf(sample_git_repo, remote, set())
    )
    with pytest.raises(GitError, match="unrelated histories"):
        engine.sync_bidirectional(push_github=True)


def test_overleaf_merge_failure_without_conflicts_raises_git_error(
    sample_git_repo: Path, config_dir: Path
) -> None:
    remote = {"main.tex": (sample_git_repo / "main.tex").read_bytes()}
    engine = _engine(
        sample_git_repo, config_dir, _stateful_overleaf(sample_git_repo, remote, set())
    )
    with pytest.raises(GitError, match="untracked"):
        engine._abort_conflicted_merge(["main.tex"], "untracked working tree files")


def test_bibtex_is_written_in_google_scholar_format() -> None:
    from leafgit.bib_manager import parse_bibtex, serialize_bibtex

    scholar = (
        "@article{hong2022spectralformer,\n"
        "  title={{SpectralFormer}: Rethinking},\n"
        "  author={Lef{\\`e}vre, S{\\'e}bastien},\n"
        "  journal={IEEE Transactions on Geoscience and Remote Sensing},\n"
        "  volume={60},\n"
        "  number={8},\n"
        "  pages={1--15},\n"
        "  year={2022},\n"
        "  publisher={IEEE},\n"
        "  archivePrefix={arXiv},\n"
        "  doi={10.1109/TGRS.2021.3130716}\n"
        "}\n"
    )
    out = serialize_bibtex(parse_bibtex(scholar))
    assert out.splitlines()[1:9] == scholar.splitlines()[1:9]
    assert "  archivePrefix={arXiv}" in out
    assert serialize_bibtex(parse_bibtex(out)) == out
    assert serialize_bibtex(parse_bibtex("@misc{empty,\n}\n")).startswith("@misc{empty,\n}")


def _tree_cli(calls: list[list[str]], folder_id: str = "new-sections"):
    """The patched overleaf-cli: root holds main.tex, old.png and a figures/ folder."""
    entries = [
        {"path": "main.tex", "type": "doc", "id": "d1"},
        {"path": "figures", "type": "folder", "id": "fig-dir"},
        {"path": "old.png", "type": "file", "id": "f1"},
        {"path": "old.tex", "type": "doc", "id": "d2"},
    ]

    def run(args: list[str], stdin: str | None = None) -> str:
        calls.append(args)
        if args[0] == "tree":
            return json.dumps({"rootFolderId": "root", "entries": entries})
        if args[0] == "create-folder":
            return json.dumps({"_id": folder_id} if folder_id else {})
        return json.dumps({"success": True})

    return run


def test_push_rebuilds_the_directory_tree_on_overleaf(tmp_path: Path) -> None:
    for rel in ("main.tex", "sections/a/one.tex", "sections/two.tex", "figures/plot.png"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("x", encoding="utf-8")
    calls: list[list[str]] = []
    client = OverleafClient()
    client._run = _tree_cli(calls)  # type: ignore[method-assign]
    pushed = client.push("pid", tmp_path)

    assert pushed == ["figures/plot.png", "main.tex", "sections/a/one.tex", "sections/two.tex"]
    assert client.skipped == []
    # each folder is created once, parents first
    assert [c for c in calls if c[0] == "create-folder"] == [
        ["create-folder", "pid", "sections", "--parent", "root"],
        ["create-folder", "pid", "a", "--parent", "new-sections"],
    ]
    assert ["create-doc", "pid", "one.tex", "--parent", "new-sections"] in calls
    assert ["edit", "pid", "sections/a/one.tex"] in calls
    upload = next(c for c in calls if c[0] == "upload")
    assert upload[-2:] == ["--parent", "fig-dir"]
    # documents and uploaded files are removed by their own commands
    assert ["delete-file", "pid", "f1"] in calls
    assert ["delete-doc", "pid", "d2"] in calls


def test_push_fails_when_overleaf_does_not_create_the_folder(tmp_path: Path) -> None:
    (tmp_path / "sections").mkdir()
    (tmp_path / "sections" / "two.tex").write_text("x", encoding="utf-8")
    client = OverleafClient()
    client._run = _tree_cli([], folder_id="")  # type: ignore[method-assign]
    with pytest.raises(OverleafCommandError, match="did not create folder"):
        client.push("pid", tmp_path, mirror=False)


def test_sync_only_deletes_remote_files_it_has_seen_and_git_does_not_ignore(
    sample_git_repo: Path, config_dir: Path
) -> None:
    (sample_git_repo / ".gitignore").write_text("*.bak\n", encoding="utf-8")
    ol = MagicMock(spec=OverleafClient)
    ol.pull.return_value = ["gone.tex", "kept.bak"]
    ol.push.return_value = []
    ol.list_files.return_value = [
        {"path": "gone.tex", "type": "doc", "id": "d1"},
        {"path": "kept.bak", "type": "file", "id": "f1"},  # ignored by Git
        {"path": "just_added.tex", "type": "doc", "id": "d2"},  # added after the download
    ]
    engine = _engine(sample_git_repo, config_dir, ol)
    _, deleted, _, _ = engine._push_to_overleaf(ol.pull.return_value)
    assert deleted == ["gone.tex"]
    ol._run.assert_called_once_with(["delete-doc", "ol", "d1"])


def test_connection_timeouts_are_retried_but_other_errors_are_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    errors = ['{"error":"Socket connection timeout"}'] * 2

    def run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if errors:
            return subprocess.CompletedProcess(cmd, 1, "", errors.pop())
        return subprocess.CompletedProcess(cmd, 0, "done", "")

    monkeypatch.setattr(subprocess, "run", run)
    assert OverleafClient()._run(["edit"]) == "done"

    errors.extend(['{"error":"Socket connection timeout"}'] * 3)
    with pytest.raises(OverleafCommandError, match="Socket connection timeout"):
        OverleafClient()._run(["edit"])

    errors.extend(["boom", "boom"])
    with pytest.raises(OverleafCommandError, match="boom"):
        OverleafClient()._run(["edit"])
    assert errors == ["boom"]


def test_unlinked_project_says_so(tmp_path: Path) -> None:
    with pytest.raises(OverleafCommandError, match="not linked to an Overleaf project"):
        OverleafClient().pull("local_only", tmp_path)


def test_editing_after_a_one_way_push_or_pull_is_not_a_conflict(
    sample_git_repo: Path, config_dir: Path
) -> None:
    main = sample_git_repo / "main.tex"
    remote = {"main.tex": main.read_bytes()}
    ol = _stateful_overleaf(sample_git_repo, remote, set())
    push_files = ol.push.side_effect
    ol.push.side_effect = lambda pid, src, files=None, mirror=False, **_: push_files(
        pid, src, files if files is not None else ["main.tex"], mirror
    )
    engine = _engine(sample_git_repo, config_dir, ol)
    assert engine.sync_bidirectional(push_github=False).status == "synced"

    main.write_text("pushed\n", encoding="utf-8")
    engine.mirror_push()
    main.write_text("pushed, then edited\n", encoding="utf-8")
    assert engine.sync_bidirectional(push_github=False).status == "synced"
    assert remote["main.tex"] == b"pushed, then edited\n"

    remote["main.tex"] = b"from overleaf\n"
    engine.mirror_pull()
    main.write_text("from overleaf, then edited\n", encoding="utf-8")
    assert engine.sync_bidirectional(push_github=False).status == "synced"
    assert remote["main.tex"] == b"from overleaf, then edited\n"


def test_a_file_overleaf_refused_is_not_recorded_by_a_one_way_push(
    sample_git_repo: Path, config_dir: Path
) -> None:
    (sample_git_repo / "fig.png").write_bytes(b"png")
    ol = MagicMock(spec=OverleafClient)
    ol.push.return_value = ["main.tex"]
    ol.skipped = ["fig.png"]
    sent = (sample_git_repo / "main.tex", sample_git_repo / "refs.bib")
    ol.pull.side_effect = lambda _id, dest, mirror=True: [
        (dest / path.name).write_bytes(path.read_bytes()) for path in sent
    ]
    engine = _engine(sample_git_repo, config_dir, ol)
    assert engine.mirror_push() == ["main.tex"]
    hashes = engine.load_sync_state().file_hashes
    assert "main.tex" in hashes and "fig.png" not in hashes
    assert "fig.png" not in engine.git._run(["ls-tree", "--name-only", OVERLEAF_BRANCH])


def test_rollback_keeps_history_and_uncommitted_work(
    sample_git_repo: Path, config_dir: Path
) -> None:
    from leafgit.orchestra import PaperOrchestra

    main = sample_git_repo / "main.tex"
    good = main.read_text(encoding="utf-8")
    orchestra = PaperOrchestra(sample_git_repo)
    orchestra.record_review("improvement", "good")
    main.write_text("worse\n", encoding="utf-8")
    _git(sample_git_repo, "commit", "-qam", "worse")
    (sample_git_repo / "new.tex").write_text("uncommitted\n", encoding="utf-8")
    note = sample_git_repo / ".paper_materials" / "note.md"
    note.parent.mkdir(exist_ok=True)
    note.write_text("keep me", encoding="utf-8")

    entry = orchestra.record_review("degradation", "worse")

    assert entry["rolled_back"] is True
    assert main.read_text(encoding="utf-8") == good
    assert not (sample_git_repo / "new.tex").exists()
    assert note.read_text(encoding="utf-8") == "keep me"
    git = GitManager(sample_git_repo)
    assert git._run(["show", f"{entry['backup_sha']}:new.tex"]) == "uncommitted"
    assert "worse" in git._run(["log", "--format=%s"])


def test_rebuttal_letter_keeps_internal_notes_out_and_typesets_prose(tmp_path: Path) -> None:
    reviews = tmp_path / ".paper_materials" / "reviews"
    reviews.mkdir(parents=True)
    (reviews / "r2.md").write_text(
        '1. The "no single leaderboard" claim hides a 5% gap in sec_4 for $x_i$.\n'
        "2. Please run an ablation experiment.\n",
        encoding="utf-8",
    )
    manager = ReviewsManager(tmp_path)
    manager.parse_review_markdown("r2.md")
    letter = manager.export_rebuttal_letter(["r2.md"])

    assert letter["markdown"].count("[Response not written yet]") == 2
    assert "hard-locked" not in letter["markdown"]
    assert "experimental_logs" not in letter["latex"]
    assert "``no single leaderboard''" in letter["latex"]
    assert "5\\% gap in sec\\_4 for $x_i$" in letter["latex"]


def test_dropped_reads_are_retried_and_never_downgrade_the_tree(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts: list[str] = []

    def run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        attempts.append(cmd[1])
        return subprocess.CompletedProcess(cmd, 1, "", '{"error":"fetch failed"}')

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(OverleafCommandError, match="fetch failed"):
        OverleafClient().list_files("pid")
    assert attempts == ["tree", "tree", "tree"]  # not replaced by the id-less `files`

    attempts.clear()
    with pytest.raises(OverleafCommandError):
        OverleafClient()._run(["create-doc", "pid", "a.tex"])
    assert attempts == ["create-doc"]


def test_a_stuck_file_does_not_add_commits_on_every_sync(
    sample_git_repo: Path, config_dir: Path, tmp_path: Path
) -> None:
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    _git(sample_git_repo, "remote", "add", "origin", str(bare))
    main = sample_git_repo / "main.tex"
    remote = {"main.tex": main.read_bytes()}
    ol = _stateful_overleaf(sample_git_repo, remote, {"fig.png"})
    (sample_git_repo / "fig.png").write_bytes(b"png")
    engine = _engine(sample_git_repo, config_dir, ol)
    git = engine.git
    branch = git.status().branch

    def sync() -> tuple[str, str]:
        assert engine.sync_bidirectional(push_github=True).status == "synced"
        ahead = git._run(["rev-list", "--count", f"origin/{branch}..HEAD"])
        return git._run(["rev-list", "--count", "HEAD"]), ahead

    count, ahead = sync()
    assert ahead == "0"
    assert [sync() for _ in range(3)] == [(count, "0")] * 3

    main.write_text("a real change\n", encoding="utf-8")
    assert sync()[1] == "0"
    assert remote["main.tex"] == b"a real change\n"


def test_crlf_files_sync_despite_overleaf_storing_lf(
    sample_git_repo: Path, config_dir: Path
) -> None:
    main = sample_git_repo / "main.tex"
    remote = {"main.tex": main.read_bytes()}
    ol = _stateful_overleaf(sample_git_repo, remote, set())
    push = ol.push.side_effect

    def _push(
        pid: str, src: Path, files: list[str], mirror: bool = False, **_: object
    ) -> list[str]:
        push(pid, src, files, mirror)
        remote.update({f: remote[f].replace(b"\r\n", b"\n") for f in files})
        return files

    ol.push.side_effect = _push
    engine = _engine(sample_git_repo, config_dir, ol)
    assert engine.sync_bidirectional(push_github=False).status == "synced"

    dos = sample_git_repo / "dos.tex"
    for word in (b"two", b"three", b"four"):
        dos.write_bytes(b"one\r\n" + word + b"\r\n")
        report = engine.sync_bidirectional(push_github=False)
        assert report.status == "synced" and "not synced" not in report.message
        assert remote["dos.tex"] == b"one\n" + word + b"\n"
        assert dos.read_bytes() == b"one\r\n" + word + b"\r\n"

    # an edit made on Overleaf arrives with this file's line endings
    remote["dos.tex"] = b"one\nweb\n"
    assert engine.sync_bidirectional(push_github=False).status == "synced"
    assert dos.read_bytes() == b"one\r\nweb\r\n"


def test_sidecar_reads_the_envelope_of_the_real_orca_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from leafgit.orca_pool import _worker_text, export_sidecar_script

    sidecar: dict[str, Any] = {"__name__": "sidecar"}
    exec(export_sidecar_script(tmp_path / "s.py").read_text(encoding="utf-8"), sidecar)
    monkeypatch.setenv("ORCA_CLI_COMMAND", "orca-ide")
    answers = [
        '{"ok":true,"result":{"taskId":"task_1","status":"ready"}}',
        '{"ok":false,"error":{"code":"no_run"}}',
    ]
    monkeypatch.setattr(
        subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, answers.pop(0), "")
    )
    assert sidecar["run_orca"](["x"]) == {
        "ok": True,
        "data": {"taskId": "task_1", "status": "ready"},
    }
    failed = sidecar["run_orca"](["x"])
    assert failed["ok"] is False and "no_run" in failed["error"]

    def message(role: str, kind: str, text: str) -> dict[str, Any]:
        return {"role": role, "blocks": [{"type": kind, "text": text}]}

    transcript = {
        "transcript": {
            "messages": [
                message("user", "text", "the long preamble"),
                message("assistant", "text", "PONG"),
                message("assistant", "tool-call", ""),
                message("reasoning", "text", "thinking"),
            ]
        }
    }
    assert _worker_text(transcript) == "PONG"
    assert _worker_text({"output": "plain"}) == "plain"


def _remote_server(remote: dict[str, bytes], swallowed: set[str]) -> OverleafClient:
    """A real client over a fake patched CLI; writes to `swallowed` exit 0 and do nothing."""
    client = OverleafClient()

    def run(args: list[str], stdin: str | None = None) -> str:
        command = args[0]
        if command == "tree":
            entries = [{"path": p, "type": "doc", "id": f"id:{p}"} for p in remote]
            return json.dumps({"rootFolderId": "root", "entries": entries})
        if command == "zip":
            with zipfile.ZipFile(args[-1], "w") as zf:
                for name, data in remote.items():
                    zf.writestr(name, data)
        if command == "edit" and args[2] not in swallowed:
            if "--expect-file" in args:  # what the patched CLI checks before writing
                known = Path(args[args.index("--expect-file") + 1]).read_bytes()
                there = remote.get(args[2], b"")
                if there not in (str(stdin).encode(), known):
                    raise OverleafCommandError(f"CHANGED_ON_OVERLEAF: {args[2]}")
            remote[args[2]] = str(stdin).encode()
        if command.startswith("delete-"):
            del remote[args[2].removeprefix("id:")]
        return "{}"

    client._run = run  # type: ignore[method-assign]
    return client


def test_one_way_push_only_deletes_what_was_synced(sample_git_repo: Path, config_dir: Path) -> None:
    (sample_git_repo / "old.tex").write_text("old\n", encoding="utf-8")
    remote = {"coauthor.tex": b"never pulled\n"}
    engine = _engine(sample_git_repo, config_dir, _remote_server(remote, set()))

    engine.mirror_push()  # never synced: nothing on Overleaf may be removed
    assert remote["coauthor.tex"] == b"never pulled\n"
    assert engine.kept_remote == ["coauthor.tex"]

    remote["later.tex"] = b"added on Overleaf\n"
    (sample_git_repo / "old.tex").unlink()
    engine.mirror_push()
    assert "old.tex" not in remote  # synced before, then removed here
    assert sorted(engine.kept_remote) == ["coauthor.tex", "later.tex"]


def test_one_way_push_after_a_conflict_keeps_the_unmerged_files(
    sample_git_repo: Path, config_dir: Path
) -> None:
    remote = {"main.tex": b"theirs\n", "coauthor.tex": b"never merged\n"}
    engine = _engine(sample_git_repo, config_dir, _remote_server(remote, set()))
    assert engine.sync_bidirectional(push_github=False).status == "conflict"
    engine.mirror_push()
    assert remote["coauthor.tex"] == b"never merged\n"


def test_swallowed_write_of_a_one_way_push_does_not_delete_the_local_file(
    sample_git_repo: Path, config_dir: Path
) -> None:
    remote: dict[str, bytes] = {}
    swallowed = {"new.tex"}
    engine = _engine(sample_git_repo, config_dir, _remote_server(remote, swallowed))
    (sample_git_repo / "new.tex").write_text("mine\n", encoding="utf-8")
    engine.mirror_push()
    assert engine.sync_bidirectional(push_github=False).status == "synced"
    assert (sample_git_repo / "new.tex").read_text(encoding="utf-8") == "mine\n"


def test_unverifiable_one_way_push_keeps_the_old_base(
    sample_git_repo: Path, config_dir: Path
) -> None:
    client = _remote_server({}, set())
    run = client._run
    sent: list[str] = []

    def offline_zip(args: list[str], stdin: str | None = None) -> str:
        if args[0] == "edit":
            sent.append(args[2])
        if args[0] == "zip" and sent:  # Overleaf goes away after the files were sent
            raise OverleafCommandError("offline")
        return run(args, stdin)

    client._run = offline_zip  # type: ignore[method-assign]
    engine = _engine(sample_git_repo, config_dir, client)
    engine.mirror_push()
    assert engine.git.run_raw(["rev-parse", "--verify", OVERLEAF_BRANCH]).returncode != 0
    assert engine.load_sync_state().file_hashes == {}


@pytest.mark.parametrize("backup", [True, False])
def test_one_way_pull_keeps_git_ignored_files(
    sample_git_repo: Path, config_dir: Path, backup: bool
) -> None:
    (sample_git_repo / ".gitignore").write_text("notes.txt\nprivate/\n.leafgit/\n", "utf-8")
    (sample_git_repo / "notes.txt").write_text("mine", encoding="utf-8")
    (sample_git_repo / "private").mkdir()
    (sample_git_repo / "private" / "key.txt").write_text("secret", encoding="utf-8")
    engine = _engine(sample_git_repo, config_dir, _remote_server({"main.tex": b"web\n"}, set()))
    engine.mirror_pull(backup=backup)
    assert (sample_git_repo / "notes.txt").read_text(encoding="utf-8") == "mine"
    assert (sample_git_repo / "private" / "key.txt").read_text(encoding="utf-8") == "secret"
    assert "notes.txt" not in engine.git._run(["ls-files"])


def test_cli_push_names_the_files_it_left_on_overleaf(
    sample_git_repo: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ProjectRegistry(config_dir=config_dir).add_project("p", sample_git_repo, "ol")
    client = _remote_server({"coauthor.tex": b"x\n"}, set())
    monkeypatch.setattr(cli, "OverleafClient", lambda: client)
    result = CliRunner().invoke(cli.app, ["push", "--no-github", "-p", "p"])
    assert result.exit_code == 0, result.output
    assert "Left on Overleaf" in result.output and "coauthor.tex" in result.output


def test_one_way_push_reports_what_did_not_arrive(sample_git_repo: Path, config_dir: Path) -> None:
    engine = _engine(sample_git_repo, config_dir, _remote_server({}, {"main.tex"}))
    engine.mirror_push()
    assert engine.not_synced == ["main.tex"]
    assert engine.verified is True


def test_documents_over_the_overleaf_limit_are_named_and_the_rest_synced(
    sample_git_repo: Path, config_dir: Path
) -> None:
    (sample_git_repo / "huge.tex").write_text("x" * (2 * 1024 * 1024 + 1), encoding="utf-8")
    remote = {"main.tex": (sample_git_repo / "main.tex").read_bytes()}
    engine = _engine(sample_git_repo, config_dir, _remote_server(remote, set()))
    report = engine.sync_bidirectional(push_github=False)
    assert report.status == "synced"
    assert "too large for Overleaf" in report.message and "huge.tex" in report.message
    assert "huge.tex" not in remote and "main.tex" in remote  # no empty document left
    engine.mirror_push()
    assert engine.too_large == ["huge.tex"] and (sample_git_repo / "huge.tex").is_file()


def test_failing_file_is_named_in_the_error(tmp_path: Path) -> None:
    (tmp_path / "main.tex").write_text("x", encoding="utf-8")
    client = _remote_server({}, set())
    run = client._run

    def failing(args: list[str], stdin: str | None = None) -> str:
        if args[0] == "edit":
            raise OverleafCommandError("Timeout waiting for ack")
        return run(args, stdin)

    client._run = failing  # type: ignore[method-assign]
    with pytest.raises(OverleafCommandError, match="main.tex: Timeout"):
        client.push("ol", tmp_path)


def test_pdf_figures_in_use_are_synced_but_build_outputs_are_not(
    sample_git_repo: Path, config_dir: Path
) -> None:
    for rel in ("images/arch.pdf", "plots/p.pdf", "images/unused.pdf", "main.pdf"):
        (sample_git_repo / rel).parent.mkdir(exist_ok=True)
        (sample_git_repo / rel).write_bytes(b"%PDF " + rel.encode())
    (sample_git_repo / "figs.tex").write_text(
        "\\graphicspath{{plots/}}\n"
        "\\includegraphics[width=1cm]{images/arch.pdf}\n"
        "\\includegraphics{p}\n"
        "% \\includegraphics{images/unused.pdf}\n"
        "\\includegraphics{../outside.pdf}\\includegraphics{missing}\n",
        encoding="utf-8",
    )
    (sample_git_repo / ".gitignore").write_text("*.pdf\n.leafgit/\n", encoding="utf-8")
    remote = {"main.tex": (sample_git_repo / "main.tex").read_bytes()}
    client = _remote_server(remote, set())
    run = client._run

    def upload(args: list[str], stdin: str | None = None) -> str:
        if args[0] == "create-folder":
            return json.dumps({"_id": args[2]})
        if args[0] == "upload":
            local = Path(args[2])
            remote[local.relative_to(sample_git_repo).as_posix()] = local.read_bytes()
            return json.dumps({"success": True})
        return run(args, stdin)

    client._run = upload  # type: ignore[method-assign]
    engine = _engine(sample_git_repo, config_dir, client)
    assert engine.sync_bidirectional(push_github=False).status == "synced"
    assert sorted(p for p in remote if p.endswith(".pdf")) == ["images/arch.pdf", "plots/p.pdf"]

    # a regenerated, git-ignored figure is not replaced by the older copy on Overleaf
    (sample_git_repo / "images/arch.pdf").write_bytes(b"%PDF regenerated")
    engine.mirror_push()
    assert remote["images/arch.pdf"] == b"%PDF regenerated"
    (sample_git_repo / "images/arch.pdf").write_bytes(b"%PDF again")
    assert engine.sync_bidirectional(push_github=False).status == "synced"
    assert (sample_git_repo / "images/arch.pdf").read_bytes() == b"%PDF again"
    assert remote["images/arch.pdf"] == b"%PDF again"
    engine.mirror_pull()
    assert (sample_git_repo / "images/unused.pdf").is_file()


def test_a_figure_overleaf_already_holds_is_not_reported_as_changed(
    sample_git_repo: Path, config_dir: Path
) -> None:
    (sample_git_repo / "fig.pdf").write_bytes(b"%PDF same")
    (sample_git_repo / "figs.tex").write_text(
        "\\includegraphics{fig}\\includegraphics{photo.png}\n", encoding="utf-8"
    )
    # the .tex on Overleaf does not include the figure it holds yet
    remote = {"fig.pdf": b"%PDF same"}
    engine = _engine(sample_git_repo, config_dir, _remote_server(remote, set()))
    assert "fig.pdf" not in engine.mirror_push()
    assert engine.changed_on_overleaf == [] and "fig.pdf" not in engine.not_synced


def test_one_way_push_does_not_overwrite_changes_made_on_overleaf(
    sample_git_repo: Path, config_dir: Path
) -> None:
    for name in ("edited.tex", "removed.tex", "dropped.tex"):
        (sample_git_repo / name).write_text("v1\n", encoding="utf-8")
    remote = {"main.tex": (sample_git_repo / "main.tex").read_bytes()}
    engine = _engine(sample_git_repo, config_dir, _remote_server(remote, set()))
    assert engine.sync_bidirectional(push_github=False).status == "synced"

    remote["edited.tex"] = b"coauthor\n"  # edited on Overleaf
    del remote["removed.tex"]  # deleted on Overleaf
    remote["dropped.tex"] = b"coauthor\n"  # edited there, deleted here
    (sample_git_repo / "dropped.tex").unlink()
    (sample_git_repo / "main.tex").write_text("mine\n", encoding="utf-8")

    assert engine.mirror_push() == ["main.tex"]
    assert engine.changed_on_overleaf == ["dropped.tex", "edited.tex", "removed.tex"]
    assert remote["edited.tex"] == b"coauthor\n" and remote["dropped.tex"] == b"coauthor\n"
    assert "removed.tex" not in remote
    # pushing my own file again is not mistaken for someone else's change
    (sample_git_repo / "main.tex").write_text("mine again\n", encoding="utf-8")
    assert engine.mirror_push() == ["main.tex"]
    assert "main.tex" not in engine.changed_on_overleaf

    assert engine.mirror_push(force=True) == ["edited.tex", "removed.tex"]
    assert engine.changed_on_overleaf == []
    assert remote["edited.tex"] == b"v1\n" and "dropped.tex" not in remote


def test_pull_without_backup_keeps_untracked_files(sample_git_repo: Path, config_dir: Path) -> None:
    (sample_git_repo / "draft.tex").write_text("never committed", encoding="utf-8")
    engine = _engine(sample_git_repo, config_dir, _remote_server({"main.tex": b"web\n"}, set()))
    engine.mirror_pull(backup=False)
    assert (sample_git_repo / "draft.tex").read_text(encoding="utf-8") == "never committed"
    assert (sample_git_repo / "main.tex").read_text(encoding="utf-8") == "web\n"


def test_push_front_ends_report_and_accept_force(
    sample_git_repo: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ProjectRegistry(config_dir=config_dir).add_project("p", sample_git_repo, "ol")
    (sample_git_repo / "huge.tex").write_text("x" * (2 * 1024 * 1024 + 1), encoding="utf-8")
    remote = {"main.tex": b"coauthor\n"}
    client = _remote_server(remote, {"refs.bib"})
    monkeypatch.setattr(cli, "OverleafClient", lambda: client)
    run = CliRunner().invoke
    out = run(cli.app, ["push", "--no-github", "-p", "p"]).output
    assert "Changed on Overleaf, not overwritten" in out and "main.tex" in out
    assert "Did not arrive: huge.tex, refs.bib" in out
    assert "Too large for Overleaf" in out
    assert run(cli.app, ["push", "--no-github", "--force", "-p", "p"]).exit_code == 0
    assert remote["main.tex"] != b"coauthor\n"

    run_ = client._run

    def offline(args: list[str], stdin: str | None = None) -> str:
        if args[0] == "edit":
            offline.sent = True  # type: ignore[attr-defined]
        if args[0] == "zip" and getattr(offline, "sent", False):
            raise OverleafCommandError("offline")
        return run_(args, stdin)

    client._run = offline  # type: ignore[method-assign]
    (sample_git_repo / "main.tex").write_text("newer\n", encoding="utf-8")
    out = run(cli.app, ["push", "--no-github", "-p", "p"]).output
    assert "Could not verify" in out


@pytest.mark.parametrize("direction", ["push", "both"])
def test_sync_direction_push_never_forces(
    sample_git_repo: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch, direction: str
) -> None:
    ProjectRegistry(config_dir=config_dir).add_project("p", sample_git_repo, "ol")
    calls: list[object] = []

    def fake_push(self: SyncEngine, force: bool = False) -> list[str]:
        calls.append(force)
        return []

    monkeypatch.setattr(SyncEngine, "mirror_push", fake_push)
    monkeypatch.setattr(SyncEngine, "mirror_pull", lambda self, backup=True: (None, []))
    args = ["sync", "-d", direction, "--no-github", "-p", "p"]
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    assert calls == [False] and calls[0] is False


@pytest.mark.parametrize("backup", [True, False])
def test_pull_keeps_documents_too_large_for_overleaf(
    sample_git_repo: Path, config_dir: Path, backup: bool
) -> None:
    huge = sample_git_repo / "huge.tex"
    huge.write_text("x" * (2 * 1024 * 1024 + 1), encoding="utf-8")
    remote = {"main.tex": (sample_git_repo / "main.tex").read_bytes()}
    engine = _engine(sample_git_repo, config_dir, _remote_server(remote, set()))
    engine.mirror_push()  # commits huge.tex; it can never reach Overleaf
    engine.mirror_pull(backup=backup)
    assert huge.is_file()
    assert "huge.tex" in engine.git._run(["ls-files"])
    assert engine.sync_bidirectional(push_github=False).status == "synced"
    assert huge.is_file()


@pytest.mark.parametrize("operation", ["push", "force_push", "pull", "pull_no_backup", "3way"])
def test_the_data_folder_is_never_sent_deleted_or_overwritten(
    sample_git_repo: Path, config_dir: Path, operation: str
) -> None:
    local = {"others/data/results.csv": b"mine\n", "others/raw/model.bin": b"\x00\x01"}
    local["sections/others/part.tex"] = b"a normal folder that happens to be called others\n"
    for rel, data in local.items():
        (sample_git_repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (sample_git_repo / rel).write_bytes(data)
    (sample_git_repo / "others" / "empty").mkdir()
    # Overleaf already has its own files there, from before others/ became local-only.
    there = {"others/data/results.csv": b"theirs\n", "others/only_there.csv": b"x\n"}
    remote = {"main.tex": (sample_git_repo / "main.tex").read_bytes(), **there}
    remote["sections/others/part.tex"] = local["sections/others/part.tex"]
    engine = _engine(sample_git_repo, config_dir, _remote_server(remote, set()))

    run = {
        "push": engine.mirror_push,
        "force_push": lambda: engine.mirror_push(force=True),
        "pull": engine.mirror_pull,
        "pull_no_backup": lambda: engine.mirror_pull(backup=False),
        "3way": lambda: engine.sync_bidirectional(push_github=False),
    }[operation]
    for _ in range(2):  # the second run has a recorded state and a merge base
        run()
        engine.sync_bidirectional(push_github=False)

    for rel, data in local.items():
        assert (sample_git_repo / rel).read_bytes() == data, rel
    assert (sample_git_repo / "others" / "empty").is_dir()
    assert not (sample_git_repo / "others" / "only_there.csv").exists()
    assert {k: v for k, v in remote.items() if k.startswith("others/")} == there
    assert "sections/others/part.tex" in remote  # only the top-level others/ is special


def _remote_server_with_uploads(repo: Path, remote: dict[str, bytes]) -> OverleafClient:
    """Real OverleafClient over a fake CLI supporting edit, upload, create-folder, zip, delete."""
    client = _remote_server(remote, set())
    base_run = client._run

    def run(args: list[str], stdin: str | None = None) -> str:
        if args[0] == "create-folder":
            return json.dumps({"_id": args[2]})
        if args[0] == "upload":
            local = Path(args[2])
            remote[local.relative_to(repo).as_posix()] = local.read_bytes()
            return json.dumps({"success": True})
        return base_run(args, stdin)

    client._run = run  # type: ignore[method-assign]
    return client


@pytest.mark.parametrize("operation", ["push", "force_push", "pull", "pull_no_backup", "3way"])
def test_git_ignored_files_never_sent_or_deleted_while_tracked_and_figures_sync(
    sample_git_repo: Path, config_dir: Path, operation: str
) -> None:
    (sample_git_repo / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n"
        "\\includegraphics{images/fig}\n\\end{document}\n",
        encoding="utf-8",
    )
    (sample_git_repo / ".gitignore").write_text(
        ".leafgit/\n.env\n.env.*\n*.pdf\ntracked.txt\n", encoding="utf-8"
    )
    (sample_git_repo / "tracked.txt").write_text("tracked v1\n", encoding="utf-8")
    (sample_git_repo / "images").mkdir()
    (sample_git_repo / "images" / "fig.pdf").write_bytes(b"%PDF-referenced")
    (sample_git_repo / "images" / "unused.pdf").write_bytes(b"%PDF-unused")
    _git(sample_git_repo, "add", "main.tex", ".gitignore")
    _git(sample_git_repo, "add", "-f", "tracked.txt")
    _git(sample_git_repo, "commit", "-m", "setup gitignore and tracked file")

    # Local-only gitignored .env and a gitignored .env.shared also present on Overleaf.
    (sample_git_repo / ".env").write_text("LOCAL_SECRET=1\n", encoding="utf-8")
    (sample_git_repo / ".env.shared").write_text("LOCAL_SHARED=1\n", encoding="utf-8")
    remote: dict[str, bytes] = {
        "main.tex": (sample_git_repo / "main.tex").read_bytes(),
        "refs.bib": (sample_git_repo / "refs.bib").read_bytes(),
        ".env.shared": b"REMOTE_SHARED=1\n",
        "tracked.txt": b"tracked v1\n",
    }
    engine = _engine(
        sample_git_repo, config_dir, _remote_server_with_uploads(sample_git_repo, remote)
    )

    run = {
        "push": engine.mirror_push,
        "force_push": lambda: engine.mirror_push(force=True),
        "pull": engine.mirror_pull,
        "pull_no_backup": lambda: engine.mirror_pull(backup=False),
        "3way": lambda: engine.sync_bidirectional(push_github=False),
    }[operation]

    for _ in range(2):
        run()
        assert engine.sync_bidirectional(push_github=False).status == "synced"

    # Git-ignored .env files are never sent, overwritten, deleted, or committed.
    assert (sample_git_repo / ".env").read_text(encoding="utf-8") == "LOCAL_SECRET=1\n"
    assert (sample_git_repo / ".env.shared").read_text(encoding="utf-8") == "LOCAL_SHARED=1\n"
    assert ".env" not in remote
    assert remote[".env.shared"] == b"REMOTE_SHARED=1\n"
    tracked_ls = set(engine.git._run(["ls-files"]).splitlines())
    assert ".env" not in tracked_ls and ".env.shared" not in tracked_ls

    # Referenced PDF figure IS synced despite *.pdf in .gitignore; unused PDF is untouched.
    assert remote["images/fig.pdf"] == b"%PDF-referenced"
    assert "images/unused.pdf" not in remote
    assert (sample_git_repo / "images" / "unused.pdf").read_bytes() == b"%PDF-unused"

    # Tracked file matching .gitignore IS still synced in both directions.
    if operation in ("push", "force_push", "3way"):
        (sample_git_repo / "tracked.txt").write_text("tracked v2\n", encoding="utf-8")
        run()
        assert remote["tracked.txt"] == b"tracked v2\n"
    else:
        remote["tracked.txt"] = b"tracked remote\n"
        run()
        assert (sample_git_repo / "tracked.txt").read_bytes() == b"tracked remote\n"


@pytest.mark.parametrize("operation", ["push", "force_push", "pull", "pull_no_backup", "3way"])
def test_top_level_agent_notes_are_never_sent_overwritten_or_deleted(
    sample_git_repo: Path, config_dir: Path, operation: str
) -> None:
    (sample_git_repo / "AGENT.md").write_text("local agent\n", encoding="utf-8")
    (sample_git_repo / "AGENTS.md").write_text("local agents\n", encoding="utf-8")
    (sample_git_repo / "sections").mkdir()
    (sample_git_repo / "sections" / "CLAUDE.md").write_text("nested note\n", encoding="utf-8")
    _git(sample_git_repo, "add", "-A")
    _git(sample_git_repo, "commit", "-m", "add agent notes")

    remote: dict[str, bytes] = {
        "main.tex": (sample_git_repo / "main.tex").read_bytes(),
        "refs.bib": (sample_git_repo / "refs.bib").read_bytes(),
        "AGENT.md": b"remote agent\n",
        "CLAUDE.md": b"remote claude\n",
        "sections/CLAUDE.md": b"nested note\n",
    }
    engine = _engine(
        sample_git_repo, config_dir, _remote_server_with_uploads(sample_git_repo, remote)
    )

    run = {
        "push": engine.mirror_push,
        "force_push": lambda: engine.mirror_push(force=True),
        "pull": engine.mirror_pull,
        "pull_no_backup": lambda: engine.mirror_pull(backup=False),
        "3way": lambda: engine.sync_bidirectional(push_github=False),
    }[operation]

    for _ in range(2):
        run()
        assert engine.sync_bidirectional(push_github=False).status == "synced"

    # Local top-level notes survive untouched; remote-only CLAUDE.md is never pulled locally.
    assert (sample_git_repo / "AGENT.md").read_text(encoding="utf-8") == "local agent\n"
    assert (sample_git_repo / "AGENTS.md").read_text(encoding="utf-8") == "local agents\n"
    assert not (sample_git_repo / "CLAUDE.md").exists()

    # Remote top-level notes survive untouched; local-only AGENTS.md is never sent remotely.
    assert remote["AGENT.md"] == b"remote agent\n"
    assert remote["CLAUDE.md"] == b"remote claude\n"
    assert "AGENTS.md" not in remote

    # Only top-level AGENT.md/AGENTS.md/CLAUDE.md are excluded; nested ones sync normally.
    assert remote["sections/CLAUDE.md"] == b"nested note\n"

    # Also verify a local top-level CLAUDE.md is never sent, overwritten, or deleted.
    (sample_git_repo / "CLAUDE.md").write_text("local claude\n", encoding="utf-8")
    run()
    assert (sample_git_repo / "CLAUDE.md").read_text(encoding="utf-8") == "local claude\n"
    assert remote["CLAUDE.md"] == b"remote claude\n"


def _with_uploads(repo: Path, remote: dict[str, bytes]) -> OverleafClient:
    """`_remote_server` that also accepts new folders and binary uploads."""
    client = _remote_server(remote, set())
    run = client._run

    def upload(args: list[str], stdin: str | None = None) -> str:
        if args[0] == "create-folder":
            return json.dumps({"_id": args[2]})
        if args[0] == "upload":
            local = Path(args[2])
            remote[local.relative_to(repo.resolve()).as_posix()] = local.read_bytes()
            return json.dumps({"success": True})
        return run(args, stdin)

    client._run = upload  # type: ignore[method-assign]
    return client


def _head(engine: SyncEngine) -> str:
    return engine.git._run(["rev-parse", "HEAD"])


def test_git_ignored_files_are_never_sent_to_overleaf(
    sample_git_repo: Path, config_dir: Path
) -> None:
    repo = sample_git_repo
    (repo / ".gitignore").write_text("secret.env\nprivate/\nforced.txt\n*.pdf\n", "utf-8")
    (repo / "secret.env").write_text("TOKEN=1", encoding="utf-8")
    (repo / "private").mkdir()
    (repo / "private" / "key.txt").write_text("key", encoding="utf-8")
    nested = repo / "private" / "nested"
    subprocess.run(["git", "init", "-q", str(nested)], check=True)
    (nested / "inner.txt").write_text("inner", encoding="utf-8")
    (repo / "forced.txt").write_text("tracked on purpose\n", encoding="utf-8")
    (repo / "fig.pdf").write_bytes(b"%PDF fig")
    (repo / "figs.tex").write_text("\\includegraphics{fig}\n", encoding="utf-8")
    remote = {"main.tex": (repo / "main.tex").read_bytes()}
    client = _with_uploads(repo, remote)
    engine = _engine(repo, config_dir, client)
    engine.git._run(["add", "-f", "forced.txt"])

    assert engine.sync_bidirectional(push_github=False).status == "synced"
    engine.mirror_push()
    assert not [p for p in remote if p == "secret.env" or p.startswith("private/")]
    assert {"forced.txt", "fig.pdf", "figs.tex"} <= set(remote)
    assert client.push("ol", repo, mirror=False).count("secret.env") == 0
    assert "secret.env" not in client.check_parity("ol", repo).only_local

    # a copy that leaked earlier is named, never deleted, and does not disturb the merge
    remote["secret.env"] = b"TOKEN=1"
    report = engine.sync_bidirectional(push_github=False)
    assert report.status == "synced" and report.ignored_on_overleaf == ["secret.env"]
    assert "secret.env" in report.message
    head = _head(engine)
    assert engine.sync_bidirectional(push_github=False).status == "synced"
    engine.mirror_push()
    assert engine.ignored_on_overleaf == ["secret.env"]
    assert remote["secret.env"] == b"TOKEN=1" and _head(engine) == head
    assert (repo / "secret.env").read_text(encoding="utf-8") == "TOKEN=1"
    assert "secret.env" not in engine.git._run(["ls-files"])
    assert engine.dry_run_plan().to_delete_remote == []


def test_sync_after_a_partly_blocked_push_has_no_false_conflict(
    sample_git_repo: Path, config_dir: Path
) -> None:
    repo = sample_git_repo
    (repo / "co.tex").write_text("v1\n", encoding="utf-8")
    remote = {"main.tex": (repo / "main.tex").read_bytes()}
    engine = _engine(repo, config_dir, _remote_server(remote, set()))
    assert engine.sync_bidirectional(push_github=False).status == "synced"

    remote["co.tex"] = b"coauthor\n"
    (repo / "main.tex").write_text("mine 1\n", encoding="utf-8")
    engine.mirror_push()
    assert engine.changed_on_overleaf == ["co.tex"]
    head = _head(engine)
    engine.mirror_push()  # nothing new: no extra commits
    assert _head(engine) == head and engine.changed_on_overleaf == ["co.tex"]

    (repo / "main.tex").write_text("mine 2\n", encoding="utf-8")
    report = engine.sync_bidirectional(push_github=False)
    assert report.status == "synced", report.message
    assert remote["main.tex"] == b"mine 2\n" and remote["co.tex"] == b"coauthor\n"
    assert (repo / "co.tex").read_text(encoding="utf-8") == "coauthor\n"


def test_an_ignored_figure_replaced_on_overleaf_is_never_overwritten(
    sample_git_repo: Path, config_dir: Path
) -> None:
    repo = sample_git_repo
    (repo / ".gitignore").write_text("*.pdf\n.leafgit/\n", encoding="utf-8")
    (repo / "figs").mkdir()
    plot = repo / "figs" / "plot.pdf"
    plot.write_bytes(b"%PDF mine")
    (repo / "figs.tex").write_text("\\includegraphics{figs/plot}\n", encoding="utf-8")
    remote = {"main.tex": (repo / "main.tex").read_bytes()}
    engine = _engine(repo, config_dir, _with_uploads(repo, remote))
    assert engine.sync_bidirectional(push_github=False).status == "synced"

    remote["figs/plot.pdf"] = b"%PDF theirs"
    for _ in range(3):
        report = engine.sync_bidirectional(push_github=False)
        assert report.changed_on_overleaf == ["figs/plot.pdf"], report.message
        assert "figs/plot.pdf" in report.message
    head = _head(engine)
    plot.write_bytes(b"%PDF mine 2")
    assert engine.sync_bidirectional(push_github=False).changed_on_overleaf == ["figs/plot.pdf"]
    engine.mirror_push()
    assert engine.changed_on_overleaf == ["figs/plot.pdf"]
    engine.mirror_pull()
    assert engine.sync_bidirectional(push_github=False).changed_on_overleaf == ["figs/plot.pdf"]
    assert remote["figs/plot.pdf"] == b"%PDF theirs" and plot.read_bytes() == b"%PDF mine 2"
    assert _head(engine) == head

    # take theirs: remove the local copy and sync
    plot.unlink()
    assert engine.sync_bidirectional(push_github=False).changed_on_overleaf == []
    assert plot.read_bytes() == b"%PDF theirs"
    # keep mine: push --force
    remote["figs/plot.pdf"] = b"%PDF theirs 2"
    plot.write_bytes(b"%PDF mine 3")
    engine.mirror_push(force=True)
    assert remote["figs/plot.pdf"] == b"%PDF mine 3"
    assert engine.sync_bidirectional(push_github=False).changed_on_overleaf == []


def _meanwhile(client: OverleafClient, command: str, nth: int, change: Callable[[], None]) -> None:
    """Run `change` just before the nth `command` from now on: someone is on Overleaf."""
    run = client._run
    seen = [0]

    def wrapped(args: list[str], stdin: str | None = None) -> str:
        if args[0] == command:
            seen[0] += 1
            if seen[0] == nth or nth == 0:
                change()
        return run(args, stdin)

    client._run = wrapped  # type: ignore[method-assign]


def _synced_paper(repo: Path, config_dir: Path) -> tuple[SyncEngine, dict[str, bytes]]:
    (repo / "main.tex").write_text("one\ntwo\nthree\nfour\nfive\n", encoding="utf-8")
    (repo / "plot.png").write_bytes(b"PNG v1")
    (repo / "old.tex").write_text("old\n", encoding="utf-8")
    remote = {"main.tex": (repo / "main.tex").read_bytes()}
    engine = _engine(repo, config_dir, _with_uploads(repo, remote))
    assert engine.sync_bidirectional(push_github=False).status == "synced"
    return engine, remote


def test_text_typed_on_overleaf_during_a_sync_is_merged_not_overwritten(
    sample_git_repo: Path, config_dir: Path
) -> None:
    engine, remote = _synced_paper(sample_git_repo, config_dir)
    main = sample_git_repo / "main.tex"
    main.write_text("ONE local\ntwo\nthree\nfour\nfive\n", encoding="utf-8")
    typed = b"one\ntwo\nthree\nfour\nFIVE typed\n"
    _meanwhile(engine.overleaf, "edit", 1, lambda: remote.update({"main.tex": typed}))

    report = engine.sync_bidirectional(push_github=False)

    merged = "ONE local\ntwo\nthree\nfour\nFIVE typed\n"
    assert report.status == "synced" and report.changed_on_overleaf == [], report.message
    assert remote["main.tex"] == merged.encode() and main.read_text("utf-8") == merged
    assert "main.tex" in report.pushed_files


def test_overlapping_text_typed_during_a_sync_is_a_conflict(
    sample_git_repo: Path, config_dir: Path
) -> None:
    engine, remote = _synced_paper(sample_git_repo, config_dir)
    main = sample_git_repo / "main.tex"
    main.write_text("ONE local\ntwo\nthree\nfour\nfive\n", encoding="utf-8")
    typed = b"ONE typed\ntwo\nthree\nfour\nfive\n"
    _meanwhile(engine.overleaf, "edit", 1, lambda: remote.update({"main.tex": typed}))

    report = engine.sync_bidirectional(push_github=False)

    assert report.status == "conflict" and report.conflicts == ["main.tex"]
    assert remote["main.tex"] == typed
    assert main.read_text("utf-8").startswith("ONE local\n")


def test_endless_typing_is_reported_and_never_overwritten(
    sample_git_repo: Path, config_dir: Path
) -> None:
    engine, remote = _synced_paper(sample_git_repo, config_dir)
    main = sample_git_repo / "main.tex"
    main.write_text("ONE local\ntwo\nthree\nfour\nfive\n", encoding="utf-8")
    keys = iter("abcdefgh")
    _meanwhile(
        engine.overleaf,
        "edit",
        0,
        lambda: remote.update({"main.tex": remote["main.tex"] + next(keys).encode()}),
    )

    report = engine.sync_bidirectional(push_github=False)

    assert report.status == "synced" and report.changed_on_overleaf == ["main.tex"]
    assert "edited on Overleaf during the sync" in report.message
    assert remote["main.tex"].startswith(b"one\n") and remote["main.tex"].endswith(b"abc")
    assert main.read_text("utf-8").startswith("ONE local\n")


@pytest.mark.parametrize("what", ["figure replaced", "removed file edited"])
def test_a_file_changed_during_a_sync_is_not_replaced_or_deleted(
    sample_git_repo: Path, config_dir: Path, what: str
) -> None:
    engine, remote = _synced_paper(sample_git_repo, config_dir)
    if what == "figure replaced":
        name, theirs = "plot.png", b"PNG theirs"
        (sample_git_repo / name).write_bytes(b"PNG mine")
    else:
        name, theirs = "old.tex", b"old but edited\n"
        (sample_git_repo / name).unlink()
    # The first download is the merge's; the second is the look right before writing.
    _meanwhile(engine.overleaf, "zip", 2, lambda: remote.update({name: theirs}))

    report = engine.sync_bidirectional(push_github=False)

    assert report.status == "conflict" and report.conflicts == [name], report.message
    assert remote[name] == theirs


def test_one_way_push_leaves_text_typed_meanwhile_unless_forced(
    sample_git_repo: Path, config_dir: Path
) -> None:
    engine, remote = _synced_paper(sample_git_repo, config_dir)
    main = sample_git_repo / "main.tex"
    main.write_text("ONE local\ntwo\nthree\nfour\nfive\n", encoding="utf-8")
    typed = b"one\ntwo\nthree\nfour\nFIVE typed\n"
    _meanwhile(engine.overleaf, "edit", 1, lambda: remote.update({"main.tex": typed}))

    assert engine.mirror_push() == []
    assert engine.changed_on_overleaf == ["main.tex"] and remote["main.tex"] == typed

    assert engine.sync_bidirectional(push_github=False).status == "synced"
    assert remote["main.tex"] == b"ONE local\ntwo\nthree\nfour\nFIVE typed\n"

    remote["main.tex"] = b"theirs\n"
    engine.mirror_push(force=True)
    assert remote["main.tex"] == main.read_bytes()


def test_a_document_deleted_on_overleaf_meanwhile_is_not_recreated(sample_git_repo: Path) -> None:
    remote: dict[str, bytes] = {}
    client = _remote_server(remote, set())
    seen = {"main.tex": b"was there\n"}

    assert client.push("ol", sample_git_repo, files=["main.tex"], expected=seen) == []
    assert client.stale == ["main.tex"] and remote == {}


@pytest.mark.parametrize("synced_before", [True, False])
@pytest.mark.parametrize("name", ["README.md", "LICENSE", ".latexmkrc"])
def test_a_blocked_local_only_file_still_conflicts_at_the_next_sync(
    sample_git_repo: Path, config_dir: Path, name: str, synced_before: bool
) -> None:
    path = sample_git_repo / name
    path.write_text("v1\n", encoding="utf-8")
    remote = {
        "main.tex": (sample_git_repo / "main.tex").read_bytes(),
        name: b"v1\n",
    }
    engine = _engine(sample_git_repo, config_dir, _with_uploads(sample_git_repo, remote))
    if synced_before:
        assert engine.sync_bidirectional(push_github=False).status == "synced"

    remote[name] = b"coauthor\n"
    path.write_text("mine\n", encoding="utf-8")
    engine.mirror_push()
    assert engine.changed_on_overleaf == [name]

    report = engine.sync_bidirectional(push_github=False)
    assert report.status == "conflict" and report.conflicts == [name], report.message
    assert path.read_text(encoding="utf-8") == "mine\n" and remote[name] == b"coauthor\n"
