"""The web checks a review against the files on screen, and waits for a paper without stopping."""

from __future__ import annotations

import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from leafgit import agent_runner
from leafgit.fsutil import writing
from leafgit.orchestra import PaperOrchestra
from leafgit.registry import ProjectRegistry
from leafgit.reviews_manager import ReviewsManager
from leafgit.scoped_edit import ScopedEditStore
from leafgit.web import chat_terminal_routes
from leafgit.web.app import create_app
from tests.reviews import triage

REVIEW = "# Reviewer 1\n\nMajor comments:\n1. The baseline is missing.\n"


@pytest.fixture
def client(config_dir: Path, sample_git_repo: Path) -> Iterator[TestClient]:
    ProjectRegistry().add_project("paper", sample_git_repo, "local_only")
    with TestClient(create_app(config_dir=config_dir)) as running:
        yield running


@pytest.fixture
def worktree(client: TestClient, sample_git_repo: Path) -> Path:
    """A worktree on screen, with a line in main.tex that the main folder does not have."""
    made = client.post("/api/worktrees", json={"name": "side"}).json()["worktree"]
    root = sample_git_repo / str(made["rel_path"])
    with (root / "main.tex").open("a", encoding="utf-8") as file:
        file.write("% more\n" * 40 + "\\revise{A new baseline.}\n")
    return root


def _chat(client: TestClient) -> int:
    body = {"agent_name": "claude", "session_title": "t", "user_intent": ""}
    body["agent_response_summary"] = ""
    return int(client.post("/api/agent/sessions", json=body).json()["id"])


def _row(client: TestClient) -> dict[str, Any]:
    client.post("/api/reviews", json={"name": "r.md", "content": REVIEW})
    client.post("/api/reviews/r.md/parse")
    row: dict[str, Any] = client.get("/api/reviews/r.md/matrix").json()["rows"][0]
    return row


def test_a_span_of_the_worktree_is_found(
    client: TestClient, worktree: Path, sample_git_repo: Path
) -> None:
    item = _row(client)["item_id"]
    triage(ReviewsManager(sample_git_repo), "r.md", "text")
    last = len((worktree / "main.tex").read_text("utf-8").splitlines())
    url = f"/api/reviews/r.md/items/{item}"
    answer = client.patch(url, json={"target_location": f"main.tex:L{last}"})
    assert answer.status_code == 200
    assert answer.json()["item"]["autofix"]["allowed"]
    assert client.get("/api/reviews/r.md/matrix").json()["rows"][0]["autofix"]["allowed"]
    sent = client.post("/api/reviews/r.md/auto-fix", json={"item_id": item})
    assert sent.status_code == 200


def test_a_change_of_the_worktree_is_linked(client: TestClient, worktree: Path) -> None:
    body = {"review_file": "r.md", "item_id": _row(client)["item_id"]}
    item = client.post("/api/reviews/link-diff", json=body).json()["item"]
    assert "main.tex" in str(item)


def test_a_verdict_is_about_the_worktree(
    client: TestClient, worktree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Path] = []

    def record(self: PaperOrchestra, **_kw: Any) -> dict[str, Any]:
        seen.append(self.root)
        return {}

    monkeypatch.setattr(PaperOrchestra, "record_review", record)
    assert client.post("/api/orchestra/review", json={"verdict": "improvement"}).status_code == 200
    assert seen == [worktree.resolve()]


@pytest.mark.parametrize(
    "what", ["upload", "review", "accept", "note", "delete note", "merge", "queue", "unqueue"]
)
def test_a_paper_that_is_busy_does_not_stop_the_server(
    client: TestClient, config_dir: Path, sample_git_repo: Path, what: str
) -> None:
    subprocess.run(["git", "branch", "line"], cwd=sample_git_repo, check=True)
    (sample_git_repo / "main.tex").write_text("newer\n", "utf-8")
    subprocess.run(["git", "commit", "-qam", "newer"], cwd=sample_git_repo, check=True)
    task = ScopedEditStore(sample_git_repo).create_task(
        project="paper", file_path="main.tex", start_line=1, end_line=1, instruction="x"
    )
    chat = _chat(client)
    file = ("new.md", b"text")
    calls: dict[str, tuple[str, str, dict[str, Any]]] = {
        "upload": ("POST", "/api/files/upload", {"files": {"file": file}}),
        "review": ("POST", "/api/reviews/upload", {"files": [("files", file)]}),
        "accept": ("POST", f"/api/ide/scoped-edit/{task.edit_id}/accept", {"json": {}}),
        "note": ("POST", "/api/notebooklm/notes", {"json": {"title": "t", "content": "c"}}),
        "delete note": ("DELETE", "/api/notebooklm/notes/none", {}),
        "merge": ("POST", "/api/git/merge-branch", {"json": {"branch": "line"}}),
        "queue": ("PATCH", f"/api/agent/sessions/{chat}/queue/none", {"json": {"prompt": "x"}}),
        "unqueue": ("DELETE", f"/api/agent/sessions/{chat}/queue/none", {}),
    }
    method, url, body = calls[what]
    done: list[int] = []
    asked = threading.Thread(
        target=lambda: done.append(client.request(method, url, **body).status_code)
    )
    other: list[int] = []
    look = threading.Thread(target=lambda: other.append(client.get("/api/version").status_code))
    with writing(sample_git_repo), writing(config_dir):
        asked.start()
        time.sleep(0.4)
        look.start()
        look.join(3)
        answered = bool(other)
    asked.join(30)
    look.join(30)
    assert answered, "the server stood still"
    assert done and done[0] < 500


def test_a_message_waits_when_another_tab_was_faster(
    config_dir: Path, sample_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ProjectRegistry().add_project("paper", sample_git_repo, "local_only")
    go_on = threading.Event()
    asked: list[str] = []
    looks: list[bool] = []

    def agent(_provider: str, prompt: str, _cwd: Path, **_more: Any) -> str:
        asked.append(prompt)
        go_on.wait(30)
        return "done"

    def other_tab(*_a: Any, **_k: Any) -> str:
        """While the queued message is on its way, another tab sends one of its own."""
        if not looks:
            looks.append(client.get(f"{url}/queue").json()["running"])
            body = {"provider": "codex", "prompt": "faster", "run": True, "session_id": chat}
            assert client.post("/api/remote-sync/dispatch", json=body).status_code == 200
        return ""

    monkeypatch.setattr(agent_runner, "run_agent", agent)
    monkeypatch.setattr(chat_terminal_routes, "holds_session", other_tab)  # before the app reads it
    with TestClient(create_app(config_dir=config_dir)) as client:
        chat = _chat(client)
        url = f"/api/agent/sessions/{chat}"
        answer = client.post(f"{url}/queue", json={"prompt": "slower", "provider": "codex"}).json()
        assert looks == [True]  # nobody may take the chat for idle meanwhile
        assert answer["started"] is False
        assert [item["prompt"] for item in answer["queue"]] == ["slower"]
        go_on.set()
        end = time.monotonic() + 30
        while client.get(f"{url}/queue").json() != {"queue": [], "running": False}:
            assert time.monotonic() < end
            time.sleep(0.05)
    assert ["faster" in asked[0], "slower" in asked[1], len(asked)] == [True, True, 2]
