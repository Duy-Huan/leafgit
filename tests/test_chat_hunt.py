"""Bugs of the chat found by hunting in the real page (BH140 to BH159), server side."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from leafgit import agent_runner
from leafgit.chat_queue import ChatQueue
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app


class Agent:
    """A fake agent: every turn runs `work(cwd)`, then waits until it is let go or stopped."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.work: Callable[[Path], None] = lambda cwd: None
        self.go = threading.Event()

    def __call__(self, provider: str, prompt: str, cwd: Path, **kwargs: Any) -> str:
        self.work(cwd)
        self.calls.append({"prompt": prompt, "cwd": cwd, **kwargs})
        while not self.go.is_set() and not kwargs["cancel_event"].is_set():
            time.sleep(0.01)
        return "done"


@pytest.fixture
def agent(monkeypatch: pytest.MonkeyPatch) -> Iterator[Agent]:
    fake = Agent()
    monkeypatch.setattr(agent_runner, "run_agent", fake)
    yield fake
    fake.go.set()


@pytest.fixture
def client(config_dir: Path, sample_git_repo: Path, agent: Agent) -> Iterator[TestClient]:
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper", local_path=sample_git_repo, overleaf_id="local_only")
    reg.set_active("paper")
    with TestClient(create_app(config_dir=config_dir)) as test_client:
        yield test_client
        agent.go.set()  # a failed test must not leave a turn waiting


def _wait(cond: Callable[[], Any], seconds: float = 8.0) -> Any:
    end = time.time() + seconds
    while time.time() < end:
        if value := cond():
            return value
        time.sleep(0.02)
    raise AssertionError("timed out")


def _send(client: TestClient, prompt: str, provider: str = "claude", **extra: Any) -> int:
    chat = {"agent_name": provider, "session_title": "T", "user_intent": ""}
    made = client.post("/api/agent/sessions", json={**chat, "agent_response_summary": ""})
    sid = int(made.json()["id"])
    body = {"provider": provider, "prompt": prompt, "run": True, "session_id": sid, **extra}
    assert client.post("/api/remote-sync/dispatch", json=body).status_code == 200
    return sid


def _over(client: TestClient, sid: int) -> dict[str, Any]:
    """The answer of the turn, once it has ended."""
    _wait(lambda: not client.get(f"/api/agent/sessions/{sid}/queue").json()["running"])
    message: dict[str, Any] = client.get(f"/api/agent/sessions/{sid}").json()["messages"][-1]
    return message


def _attach(client: TestClient, name: str, data: bytes = b"x") -> dict[str, Any]:
    res = client.post("/api/agent/attachments", files={"file": (name, data)})
    assert res.status_code == 201
    out: dict[str, Any] = res.json()
    return out


def _unprotect(client: TestClient) -> None:
    client.post("/api/projects/paper/protect-main", json={"protect_main_branch": False})


def _edit_main(cwd: Path) -> None:
    (cwd / "main.tex").write_text("agent\n", "utf-8")


def _undo_run(client: TestClient, sha: str = "") -> Any:
    return client.post("/api/worktrees/undo-checkpoint", json={"checkpoint_sha": sha})


# --- BH140: a turn works in its worktree, the attached files are in the main folder ------------


def test_attached_files_are_named_by_a_path_the_turn_can_read(
    client: TestClient, agent: Agent, sample_git_repo: Path
) -> None:
    rel = _attach(client, "hình 1.png")["rel_path"]
    sid = _send(client, f"look @{rel}")
    call = _wait(lambda: agent.calls)[0]
    full = sample_git_repo.resolve() / rel
    assert call["cwd"] != sample_git_repo and full.is_file()
    assert call["prompt"] == f"look @{full}"
    assert call["add_dirs"] == [call["cwd"], full.parent]
    # a Steer into the running turn names them the same way
    item = client.post(
        f"/api/agent/sessions/{sid}/queue",
        json={"prompt": "and", "provider": "claude", "attachments": [{"rel_path": rel}]},
    ).json()["item"]
    steered = client.post(f"/api/agent/sessions/{sid}/queue/{item['id']}/steer").json()
    assert steered["mode"] == "live"
    assert call["live_input"]._steers == [f"and @{full}"]


def test_a_paper_folder_with_a_space_quotes_the_attached_file(
    config_dir: Path, sample_git_repo: Path, agent: Agent
) -> None:
    repo = sample_git_repo.rename(sample_git_repo.with_name("my paper"))
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper", local_path=repo, overleaf_id="local_only")
    reg.set_active("paper")
    with TestClient(create_app(config_dir=config_dir)) as test_client:
        rel = _attach(test_client, "a.png")["rel_path"]
        _send(test_client, f"look @{rel}")
        agent.go.set()
        assert _wait(lambda: agent.calls)[0]["prompt"] == f'look @"{repo.resolve() / rel}"'


def test_in_direct_mode_the_attached_file_keeps_its_short_path(
    client: TestClient, agent: Agent, sample_git_repo: Path
) -> None:
    _unprotect(client)
    rel = _attach(client, "a.png")["rel_path"]
    _send(client, f"look @{rel}", worktree_id="main")
    call = _wait(lambda: agent.calls)[0]
    assert call["prompt"] == f"look @{rel}" and call["add_dirs"] == [call["cwd"]]


def test_a_very_long_file_name_can_be_attached(client: TestClient) -> None:
    assert _attach(client, "ệ" * 80 + ".png")["filename"].endswith("ệ.png")
    assert _attach(client, "a" * 250)["filename"].endswith("a" * 200)


# --- BH141: an attached web page must not act as LeafGit's page --------------------------------


def test_an_attached_html_file_opens_without_scripts(client: TestClient) -> None:
    for name in ("page.html", "figure.svg", "x.xml"):
        shown = client.get(_attach(client, name, b"<script>1</script>")["url"])
        assert shown.headers["content-security-policy"] == "sandbox"
        assert shown.headers["x-content-type-options"] == "nosniff"
    assert "content-security-policy" not in client.get(_attach(client, "a.pdf")["url"]).headers


# --- BH142: what the author saves while the turn runs is not the turn's ------------------------


def test_undoing_a_turn_keeps_what_the_author_saved_meanwhile(
    client: TestClient, agent: Agent, sample_git_repo: Path
) -> None:
    agent.work = _edit_main
    original = (sample_git_repo / "main.tex").read_text("utf-8")
    sid = _send(client, "edit")
    cwd = _wait(lambda: agent.calls)[0]["cwd"]
    assert client.post(f"/api/worktrees/wt-{cwd.name}/activate").status_code == 200
    made = client.post("/api/files", json={"path": "mine.tex"})
    assert made.status_code == 201
    save = {"path": "mine.tex", "content": "the author's\n"}
    assert client.put("/api/files/content", json=save).status_code == 200
    assert (cwd / "mine.tex").is_file()
    agent.go.set()
    change = next(a for a in _over(client, sid)["attachments"] if a.get("change_id"))
    assert [f["path"] for f in change["files"]] == ["main.tex"]
    assert client.post(f"/api/chat/changes/{change['change_id']}/undo").status_code == 200
    assert (cwd / "main.tex").read_text("utf-8") == original
    assert (cwd / "mine.tex").read_text("utf-8") == "the author's\n"


# --- BH151: Steers pressed one after the other keep their order ----------------------------------


def test_a_steer_as_the_stopped_turn_ends_goes_behind_the_first(
    client: TestClient, agent: Agent, monkeypatch: pytest.MonkeyPatch
) -> None:
    sid = _send(client, "work", "codex")
    _wait(lambda: agent.calls)
    base = f"/api/agent/sessions/{sid}/queue"
    one, two = (
        client.post(base, json={"prompt": p, "provider": "codex"}).json()["item"]["id"]
        for p in ("one", "two")
    )
    real = ChatQueue.list

    def slow(self: ChatQueue, key: int) -> Any:
        time.sleep(0.3)  # the first Steer still holds the queue when its turn has ended
        return real(self, key)

    monkeypatch.setattr(ChatQueue, "list", slow)
    first = threading.Thread(target=client.post, args=(f"{base}/{one}/steer",))
    first.start()
    time.sleep(0.1)
    res = client.post(f"{base}/{two}/steer").json()
    first.join()
    assert res == {"status": "steered", "mode": "restart"}
    _wait(lambda: len(agent.calls) == 2)
    agent.go.set()
    _wait(lambda: len(agent.calls) == 3)
    assert [c["prompt"] for c in agent.calls] == ["work", "one", "two"]


# --- BH143: Undo Run undoes the run, not the author's work ---------------------------------------


def test_undo_run_without_a_run_leaves_the_files(client: TestClient, sample_git_repo: Path) -> None:
    (sample_git_repo / "main.tex").write_text("not committed\n", "utf-8")
    res = _undo_run(client)
    assert res.status_code == 200 and res.json()["restored"] is False
    assert (sample_git_repo / "main.tex").read_text("utf-8") == "not committed\n"
    assert _undo_run(client, "--bad").status_code == 400


def test_undo_run_puts_back_only_what_the_run_changed(
    client: TestClient, agent: Agent, sample_git_repo: Path
) -> None:
    _unprotect(client)
    repo = sample_git_repo
    (repo / "main.tex").write_text("before the run\n", "utf-8")
    agent.work = _edit_main
    sid = _send(client, "edit", worktree_id="main")
    _wait(lambda: agent.calls)
    assert _undo_run(client).json()["restored"] is False  # still running: nothing to undo yet
    agent.go.set()
    _over(client, sid)
    (repo / "references.bib").write_text("typed since\n", "utf-8")
    assert _undo_run(client).json()["files"][0]["path"] == "main.tex"
    assert (repo / "main.tex").read_text("utf-8") == "before the run\n"
    assert (repo / "references.bib").read_text("utf-8") == "typed since\n"
    twice = _undo_run(client)
    assert twice.status_code == 400 and "already undone" in twice.json()["detail"]


# --- BH154: Windows editors begin a file with a byte order mark ----------------------------------


def test_memory_reads_a_file_with_a_byte_order_mark(sample_git_repo: Path) -> None:
    from leafgit.memory_view import MEMORY_DIR, overview

    folder = sample_git_repo / MEMORY_DIR
    folder.mkdir(parents=True)
    (folder / "notes.md").write_bytes(b"\xef\xbb\xbf## 2026-01-02 Kept\r\ntext\r\n")
    assert [e["title"] for e in overview(sample_git_repo)["files"][0]["entries"]] == [
        "2026-01-02 Kept"
    ]


# --- BH157: nor may a web page that lies in the paper -------------------------------------------


def test_an_html_file_of_the_paper_opens_without_scripts(
    client: TestClient, sample_git_repo: Path
) -> None:
    for name in ("a.html", "b.xhtml", "c.xml", "d.svg", "e.HTM", "f.html.gz", "g.pdf", "h.png"):
        (sample_git_repo / name).write_text("<script>1</script>", "utf-8")
        shown = client.get("/api/files/raw", params={"path": name}).headers
        assert shown["x-content-type-options"] == "nosniff"
        assert shown.get("content-security-policy", "") == ("" if name == "g.pdf" else "sandbox")


# --- BH158: the popup shows the history of the workspace it was asked in ------------------------


def test_the_popup_keeps_its_history_though_the_turn_has_its_own_worktree(
    client: TestClient, agent: Agent
) -> None:
    agent.go.set()
    for asked in ("one", "two"):
        _over(client, _send(client, asked, popup=True, worktree_id="main"))
    turns = client.get("/api/popup/transcript", params={"worktree_id": "main"}).json()["turns"]
    assert [t["content"] for t in turns] == ["one", "done", "two", "done"]
    assert agent.calls[0]["cwd"] != agent.calls[1]["cwd"]
    assert [h["content"] for h in agent.calls[1]["history"]] == ["one", "done"]


# --- BH159: a loaded chat knows which of its changes can still be undone ------------------------


def _changes(client: TestClient, sid: int) -> list[tuple[bool, bool]]:
    found = client.get(f"/api/agent/sessions/{sid}").json()["messages"]
    cards = [a for m in found for a in m["attachments"] if a.get("change_id")]
    return [(c["undone"], c["files"][0]["undoable"]) for c in cards]


def test_a_chat_loaded_again_shows_what_was_undone(
    client: TestClient, agent: Agent, sample_git_repo: Path
) -> None:
    agent.work = _edit_main
    agent.go.set()
    sid = _send(client, "edit", worktree_id="main")
    _over(client, sid)
    messages = client.get(f"/api/agent/sessions/{sid}").json()["messages"]
    [change] = [a["change_id"] for m in messages for a in m["attachments"] if a.get("change_id")]
    assert _changes(client, sid) == [(False, True)]
    assert client.post(f"/api/chat/changes/{change}/undo").status_code == 200
    assert _changes(client, sid) == [(True, True)]
    [folder] = (sample_git_repo / ".leafgit" / "worktrees").glob("chat-*")
    gone = client.delete(f"/api/worktrees/wt-{folder.name}", params={"force": True})
    assert gone.status_code == 200, gone.text
    assert _changes(client, sid) == [(False, False)]  # nothing left to put back


def test_a_chat_of_a_removed_paper_is_left_as_it_was_stored(
    client: TestClient, agent: Agent, config_dir: Path
) -> None:
    agent.work = _edit_main
    agent.go.set()
    sid = _send(client, "edit", worktree_id="main")
    _over(client, sid)
    ProjectRegistry(config_dir).remove_project("paper")
    assert _changes(client, sid) == [(False, True)]


# --- BH226: `lgit up --port` serves elsewhere, and the config to copy has to say so -------------


def test_the_mcp_config_to_copy_has_the_port_of_the_page(client: TestClient) -> None:
    there = TestClient(client.app, base_url="http://127.0.0.1:9123")
    configs = there.get("/api/mcp/tools").json()["configs"]
    for key in ("sse_claude", "sse_agy", "sse_codex"):
        assert "http://127.0.0.1:9123/mcp?agent=" in configs[key]
