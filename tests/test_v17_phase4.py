"""Phase 4 tests: dirty buffer tracking and separate IDE Popup Chat transcript."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from leafgit.handoff_compiler import append_turn
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app


def test_dirty_files_and_popup_transcript_endpoints(
    config_dir: Path, sample_git_repo: Path
) -> None:
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper", local_path=sample_git_repo, overleaf_id="local_only")
    reg.set_active("paper")
    with TestClient(create_app(config_dir=config_dir)) as client:
        assert client.get("/api/ide/dirty-files").json()["files"] == []
        res = client.post("/api/ide/dirty-files", json={"files": ["main.tex", "  ", "sec/a.tex"]})
        assert res.status_code == 200 and res.json()["files"] == ["main.tex", "sec/a.tex"]
        assert client.get("/api/ide/dirty-files").json()["files"] == ["main.tex", "sec/a.tex"]

        assert client.get("/api/popup/transcript").json()["turns"] == []
        append_turn(sample_git_repo, "main", role="user", content="Primary only", popup=False)
        append_turn(sample_git_repo, "main", role="user", content="Popup question", popup=True)
        turns = client.get("/api/popup/transcript", params={"worktree_id": "main"}).json()["turns"]
        assert len(turns) == 1 and turns[0]["content"] == "Popup question"
