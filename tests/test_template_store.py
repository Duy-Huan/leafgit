"""Your own templates: from a ZIP or an Overleaf project, without creating a paper."""

import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from leafgit import cli, cli_templates, template_store
from leafgit.overleaf_wrapper import OverleafClient, OverleafCommandError
from leafgit.scaffold import ScaffoldError, list_templates
from leafgit.web.app import create_app

DOCUMENT = "\\documentclass{article}\n"


def archive(path: Path, files: dict[str, str]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return path


def overleaf(files: dict[str, str]) -> MagicMock:
    client = MagicMock(spec=OverleafClient)

    def pull(_id: str, dest: Path, mirror: bool = True) -> list[str]:
        assert mirror is False
        for name, text in files.items():
            (dest / name).parent.mkdir(parents=True, exist_ok=True)
            (dest / name).write_text(text)
        return sorted(files)

    client.pull.side_effect = pull
    return client


def yours(config: Path) -> list[str]:
    return [t["name"] for t in list_templates(config) if t["source"] == "user"]


def test_add_and_remove(tmp_path: Path, config_dir: Path) -> None:
    zipped = archive(tmp_path / "t.zip", {"main.tex": DOCUMENT, "AGENT.md": "x"})
    done = template_store.add_template(config_dir, "mine", zip_file=zipped)
    assert done["skipped"] == ["AGENT.md"] and yours(config_dir) == ["mine"]
    client = overleaf({"main.tex": DOCUMENT, "sections/a.tex": "a", "latexmkrc": "system()"})
    done = template_store.add_template(config_dir, "ol", overleaf_id="abc", client=client)
    assert "latexmkrc" in done["skipped"]
    assert (config_dir / "templates/ol/sections/a.tex").read_text() == "a"
    template_store.remove_template(config_dir, "ol")
    assert yours(config_dir) == ["mine"]

    for kwargs, message in (
        ({"name": "x"}, "either"),
        ({"name": "x", "zip_file": zipped, "overleaf_id": "abc"}, "either"),
        ({"name": "article", "zip_file": zipped}, "built-in"),
        ({"name": "mine", "zip_file": zipped}, "already"),
        ({"name": "../x", "zip_file": zipped}, "may only have"),
        ({"name": "n", "zip_file": archive(tmp_path / "n.zip", {"a.txt": "a"})}, "documentclass"),
    ):
        with pytest.raises(ScaffoldError, match=message):
            template_store.add_template(config_dir, **kwargs)  # type: ignore[arg-type]
    for name in ("article", "ghost", "../mine"):
        with pytest.raises(ScaffoldError, match="no template"):
            template_store.remove_template(config_dir, name)
    assert yours(config_dir) == ["mine"]


def test_cli(tmp_path: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    zipped = archive(tmp_path / "t.zip", {"main.tex": DOCUMENT, "AGENT.md": "x"})
    run = CliRunner().invoke
    out = run(cli.app, ["template", "add", "mine", "--from-zip", str(zipped)]).output
    assert "Added" in out and "Left out: AGENT.md" in out
    plain = archive(tmp_path / "p.zip", {"main.tex": DOCUMENT})
    assert (
        "Left out" not in run(cli.app, ["template", "add", "two", "--from-zip", str(plain)]).output
    )
    assert run(cli.app, ["template", "add", "mine", "--from-zip", str(zipped)]).exit_code == 1
    listed = run(cli.app, ["template", "list"]).output
    assert "mine (user)" in listed and "overleaf.com/latex/templates" in listed
    assert "terminal" in run(cli.app, ["template", "remove", "mine"]).output
    tty = SimpleNamespace(stdin=SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(cli_templates, "sys", tty)
    answers = iter([False, True, True])
    monkeypatch.setattr(cli_templates.typer, "confirm", lambda *a, **k: next(answers))
    assert run(cli.app, ["template", "remove", "mine"]).exit_code == 1
    assert "Removed" in run(cli.app, ["template", "remove", "mine"]).output
    assert run(cli.app, ["template", "remove", "mine"]).exit_code == 1


def test_web(tmp_path: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = TestClient(create_app(config_dir=config_dir))
    zipped = archive(tmp_path / "t.zip", {"main.tex": DOCUMENT}).read_bytes()
    made = client.post("/api/templates", data={"name": "mine"}, files={"file": ("t.zip", zipped)})
    assert made.status_code == 201 and made.json()["name"] == "mine"
    assert client.post("/api/templates", data={"name": "x"}).status_code == 400

    def refuse(*args: object, **kwargs: object) -> None:
        raise OverleafCommandError("signed out")

    monkeypatch.setattr(OverleafClient, "pull", refuse)
    answer = client.post("/api/templates", data={"name": "o", "overleaf_id": "abc"})
    assert answer.status_code == 400 and "signed out" in answer.json()["detail"]
    assert client.delete("/api/templates/mine").json() == {"removed": "mine"}
    assert client.delete("/api/templates/article").status_code == 400
