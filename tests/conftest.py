"""Shared pytest fixtures for LeafGit test suite."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest


@pytest.fixture(scope="session")
def _fake_gh_bin(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Provide a failing `gh` stub so no test ever touches the real host `gh` CLI."""
    bin_dir = tmp_path_factory.mktemp("fake_gh_bin")
    stub = bin_dir / "gh"
    stub.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    stub.chmod(0o755)
    return bin_dir


@pytest.fixture(autouse=True)
def _isolate_git_credentials_env(monkeypatch: pytest.MonkeyPatch, _fake_gh_bin: Path) -> None:
    """Prevent container LEAFGIT_GIT_CREDENTIALS and host `gh` from leaking into unit tests."""
    monkeypatch.delenv("LEAFGIT_GIT_CREDENTIALS", raising=False)
    monkeypatch.setenv("PATH", f"{_fake_gh_bin}{os.pathsep}{os.environ.get('PATH', '')}")


@pytest.fixture(autouse=True)
def _git_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    """A runner or container may have no Git identity; commits in tests must not need one."""
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "LeafGit Test")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "test@leafgit.invalid")


@pytest.fixture(autouse=True)
def _no_tmux(monkeypatch: pytest.MonkeyPatch) -> None:
    """Web terminals are plain PTYs unless a test sets up its own private tmux server."""
    monkeypatch.setattr("leafgit.web.pty_manager.find_tmux", lambda: None)


@pytest.fixture
def config_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return an isolated LeafGit config directory and set LEAFGIT_CONFIG_DIR."""
    cfg = tmp_path / "leafgit_config"
    cfg.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LEAFGIT_CONFIG_DIR", str(cfg))
    return cfg


@pytest.fixture
def sample_git_repo(tmp_path: Path) -> Path:
    """Create a real local git repository with an initial main.tex commit."""
    repo = tmp_path / "paper_repo"
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "researcher@example.com"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Researcher"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    (repo / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\nHello LeafGit!\n\\end{document}\n",
        encoding="utf-8",
    )
    (repo / "refs.bib").write_text(
        "@article{smith2025,\n"
        "  title={Local First LaTeX},\n"
        "  author={Smith, J.},\n"
        "  year={2025}\n"
        "}\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "Initial paper commit"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    return repo
