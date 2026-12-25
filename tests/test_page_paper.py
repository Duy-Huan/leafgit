"""BH40, BH52: a page works on the paper that it shows, though another tab opened another one."""

from __future__ import annotations

import shutil
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app

SHOWN = "Luận văn 1"


@pytest.fixture
def papers(config_dir: Path, sample_git_repo: Path, tmp_path: Path) -> tuple[Path, Path]:
    """The paper the page shows, and the one that is active since."""
    active = tmp_path / "active"
    shutil.copytree(sample_git_repo, active)
    registry = ProjectRegistry()
    registry.add_project(SHOWN, sample_git_repo, "local_only")
    registry.add_project("active", active, "local_only")
    registry.set_active("active")
    return sample_git_repo, active


def test_a_save_and_a_chat_go_to_the_paper_of_the_page(
    papers: tuple[Path, Path], config_dir: Path
) -> None:
    shown, active = papers
    client = TestClient(create_app(config_dir=config_dir))
    page = {"X-LeafGit-Paper": quote(SHOWN)}
    old = (active / "main.tex").read_text("utf-8")
    body = {"path": "main.tex", "content": "of the page", "base": old}
    assert client.put("/api/files/content", json=body, headers=page).status_code == 200
    assert (shown / "main.tex").read_text("utf-8") == "of the page"
    assert (active / "main.tex").read_text("utf-8") == old

    sessions = "/api/agent/sessions"
    chat = {"agent_name": "claude", "session_title": "t", "user_intent": ""}
    chat["agent_response_summary"] = ""
    assert client.post(sessions, json=chat, headers=page).status_code == 201
    assert len(client.get(sessions, headers=page).json()["sessions"]) == 1
    assert client.get(sessions).json()["sessions"] == []  # who names no paper gets the active one


def test_a_paper_that_was_removed_is_refused(papers: tuple[Path, Path], config_dir: Path) -> None:
    client = TestClient(create_app(config_dir=config_dir))
    gone = {"X-LeafGit-Paper": "gone"}
    old = (papers[1] / "main.tex").read_text("utf-8")
    body = {"path": "main.tex", "content": "x"}
    assert client.put("/api/files/content", json=body, headers=gone).status_code == 404
    assert client.get("/api/agent/sessions", headers=gone).status_code == 404
    assert (papers[1] / "main.tex").read_text("utf-8") == old
    with (
        pytest.raises(WebSocketDisconnect),
        client.websocket_connect("/ws/pty?cmd=sh&session_id=page_gone&paper=gone") as ws,
    ):
        ws.receive_text()


def test_a_terminal_opens_in_the_paper_of_the_page(
    papers: tuple[Path, Path], config_dir: Path
) -> None:
    client = TestClient(create_app(config_dir=config_dir))
    url = f"/ws/pty?cmd=sh&session_id=page_paper&persist=false&paper={quote(SHOWN)}"
    with client.websocket_connect(url) as ws:
        ws.send_text("pwd\n")
        said = ""
        while papers[0].name not in said:
            said += ws.receive_text().replace("\r\n", "")
