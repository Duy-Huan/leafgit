"""Highlighted citations: an option of the compile, never a change to the sources."""

import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from leafgit import cli
from leafgit.compiler import LatexCompiler
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app


@pytest.fixture
def seen(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[list[str]]:
    commands: list[list[str]] = []
    real = subprocess.run

    def fake(cmd: list[str], **kwargs: object) -> "subprocess.CompletedProcess[str]":
        if cmd[0] != "latexmk":
            return real(cmd, **kwargs)  # type: ignore[call-overload,no-any-return]
        commands.append(cmd)
        out = Path(str(kwargs["cwd"])) / "build"
        (out / "main.pdf").write_bytes(b"%PDF-1.4\n")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake)
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    return commands


def used(commands: list[list[str]]) -> bool:
    return any(part.startswith("-usepretex=") and "hyperref" in part for part in commands[-1])


def test_the_option_is_remembered_per_paper(
    tmp_path: Path, config_dir: Path, seen: list[list[str]]
) -> None:
    paper = tmp_path / "paper"
    paper.mkdir()
    (paper / "main.tex").write_text("x", encoding="utf-8")
    ProjectRegistry(config_dir).add_project("paper", paper, "")

    LatexCompiler().compile(paper)
    assert "-g" in seen[-1] and not used(seen) and seen[-1][-1] == "main.tex"

    run = CliRunner().invoke
    assert run(cli.app, ["compile", "--highlight"]).exit_code == 0
    assert used(seen) and seen[-1][-1] == "main.tex"
    assert run(cli.app, ["compile"]).exit_code == 0
    assert used(seen)

    client = TestClient(create_app(config_dir=config_dir))
    assert client.get("/api/compile/options").json() == {"highlight": True}
    client.post("/api/compile", json={})
    assert used(seen)
    assert client.post("/api/compile/options", json={"highlight": False}).status_code == 200
    client.post("/api/compile", json={})
    assert not used(seen)
    assert (paper / "main.tex").read_text(encoding="utf-8") == "x"
