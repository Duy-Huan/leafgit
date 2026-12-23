"""Minor errors found by the `minor` matrix surface (qa/MINOR.md, M3/M4): plain words only."""

from __future__ import annotations

import shutil
import socket
import subprocess
from email.message import Message
from pathlib import Path
from urllib.error import HTTPError, URLError

import httpx
import pytest
from fastapi.testclient import TestClient

from leafgit import cli, plugins, updates
from leafgit.fsutil import os_error_text
from leafgit.git_ops import GitError, GitManager, explain
from leafgit.registry import ProjectRegistry, RegistryError
from leafgit.web.app import create_app


def test_explain_says_git_failures_plainly(tmp_path: Path) -> None:
    gone = tmp_path / "gone"
    assert "is missing" in explain("fatal: cannot change to 'x'", gone)
    assert "is missing" in explain("anything", gone)
    tmp_path.joinpath("here").mkdir()
    here = tmp_path / "here"
    assert "is not a Git repository" in explain("fatal: not a git repository (or any)", here)
    assert "no commit yet" in explain(
        "fatal: your current branch 'main' does not have any commits yet", here
    )
    assert explain("fatal: bad thing\nerror: other\nhint: x", here) == "bad thing\nother\nhint: x"


def test_git_manager_raises_the_plain_words(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(GitError) as caught:
        GitManager(plain).status()
    assert "is not a Git repository" in str(caught.value)
    assert "fatal" not in str(caught.value)
    empty = tmp_path / "empty"
    subprocess.run(["git", "init", "-q", "-b", "main", str(empty)], check=True)
    with pytest.raises(GitError, match="no commit yet"):
        GitManager(empty)._run(["log", "-1"])


def test_os_error_text() -> None:
    err = FileNotFoundError(2, "No such file or directory", "/x/y")
    assert os_error_text(err) == "No such file or directory: /x/y"
    assert os_error_text(FileNotFoundError("custom words")) == "custom words"


@pytest.mark.parametrize(
    ("error", "said"),
    [
        (URLError(ConnectionRefusedError(111, "Connection refused")), "Connection refused"),
        (URLError(socket.gaierror(-2, "Name or service not known")), "Name or service not known"),
        (URLError("no host given"), "no host given"),
        (HTTPError("https://x", 403, "rate limit", Message(), None), "HTTP Error 403: rate limit"),
        (TimeoutError("timed out"), "timed out"),
        (httpx.ConnectError("[Errno 111] Connection refused"), "Connection refused"),
    ],
)
def test_a_network_error_is_said_in_words(error: Exception, said: str) -> None:
    """MN09: Settings -> Updates showed "<urlopen error [Errno 111] Connection refused>"."""
    assert os_error_text(error) == said


def test_no_network_is_said_in_words_everywhere(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def offline(*_args: object, **_kwargs: object) -> None:
        raise URLError(ConnectionRefusedError(111, "Connection refused"))

    monkeypatch.setattr("urllib.request.urlopen", offline)
    with pytest.raises(updates.UpdateError, match="^Could not ask GitHub: Connection refused$"):
        updates.latest_release()
    with pytest.raises(updates.UpdateError, match="^Download failed: Connection refused$"):
        updates.download("9.9.9", "0" * 64, tmp_path)
    with pytest.raises(plugins.PluginError, match="^Download failed: Connection refused$"):
        plugins._get("https://example.org/x")


def test_a_broken_project_list_is_said_in_words(config_dir: Path) -> None:
    (config_dir / "projects.yaml").write_text("projects: [unclosed\n", encoding="utf-8")
    with pytest.raises(RegistryError, match="The project list .* cannot be read"):
        ProjectRegistry(config_dir=config_dir).list_projects()


@pytest.mark.parametrize(
    ("error", "said"),
    [
        (RegistryError("The project list x cannot be read"), "The project list x"),
        (FileNotFoundError(2, "No such file or directory", "/gone"), "directory: /gone"),
    ],
)
def test_the_cli_entry_says_it_without_a_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], error: Exception, said: str
) -> None:
    def boom() -> None:
        raise error

    monkeypatch.setattr(cli, "app", boom)
    monkeypatch.setattr(cli, "setup_env", lambda: None)
    with pytest.raises(SystemExit) as code:
        cli.main()
    assert code.value.code == 1
    out = capsys.readouterr().out
    assert said in out and "Traceback" not in out and "Errno" not in out


def test_routes_say_a_missing_folder_plainly(config_dir: Path, sample_git_repo: Path) -> None:
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper", local_path=sample_git_repo, overleaf_id="local_only")
    reg.set_active("paper")
    shutil.rmtree(sample_git_repo)
    with TestClient(create_app(config_dir=config_dir)) as client:
        status = client.get("/api/git/status")
        assert status.status_code == 400
        assert "is missing" in status.json()["detail"]
        for route in ("/api/worktrees", "/api/files"):
            detail = str(client.get(route).json().get("detail", ""))
            assert "Errno" not in detail and "fatal" not in detail, (route, detail)


def test_a_broken_project_list_is_no_server_error(config_dir: Path) -> None:
    with TestClient(create_app(config_dir=config_dir)) as client:
        (config_dir / "projects.yaml").write_text("projects: [unclosed\n", encoding="utf-8")
        res = client.get("/api/projects")
        assert res.status_code == 409 and "cannot be read" in res.json()["detail"]
        (config_dir / "projects.yaml").write_text("projects: {}\n", encoding="utf-8")
        assert client.get("/api/files").status_code == 404
