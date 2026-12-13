"""`.config/leafgit.yaml`: written by the author's actions, applied only when confirmed."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
import yaml

from leafgit import links, manifest
from leafgit.mcp_server import write_latex_file
from leafgit.notebooklm_bridge import NotebookLMBridge
from leafgit.overleaf_wrapper import OverleafClient, is_ignored_path
from leafgit.registry import ProjectRegistry

PROJECTS = [{"_id": "ol_a", "name": "Paper A"}, {"_id": "ol_b", "name": "Paper B"}]
NOTEBOOKS = [{"id": "nb_1", "title": "Reading list"}]


@pytest.fixture
def paper(monkeypatch: pytest.MonkeyPatch, config_dir: Path, sample_git_repo: Path) -> Path:
    monkeypatch.setattr(OverleafClient, "list_projects", lambda self: PROJECTS)
    monkeypatch.setattr(
        NotebookLMBridge,
        "_run_cli",
        lambda self, args, timeout=60: json.dumps({"notebooks": NOTEBOOKS}),
    )
    ProjectRegistry().add_project("paper", sample_git_repo, "local_only")
    return sample_git_repo


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    ).stdout


def _put(repo: Path, **data: object) -> None:
    (repo / ".config").mkdir(exist_ok=True)
    (repo / manifest.MANIFEST).write_text(yaml.safe_dump({"name": "paper", **data}))


def _proj():  # type: ignore[no-untyped-def]
    return ProjectRegistry().get_project("paper")


def test_linking_writes_and_commits_only_the_file(paper: Path) -> None:
    (paper / "notes.tex").write_text("not mine to commit")

    links.link(ProjectRegistry(), "paper", "overleaf", "ol_a")

    saved = manifest.read(paper)
    assert saved is not None
    assert (saved.name, saved.overleaf.id, saved.overleaf.title) == ("paper", "ol_a", "Paper A")
    assert _git(paper, "show", "--name-only", "--format=", "HEAD").split() == [manifest.MANIFEST]
    assert "notes.tex" in _git(paper, "status", "--porcelain")
    assert not manifest.record(_proj(), "overleaf")  # nothing new to say
    assert manifest.differences(_proj()) == []


def test_it_never_reaches_overleaf_or_an_agent(paper: Path) -> None:
    assert is_ignored_path(manifest.MANIFEST)
    with pytest.raises(ValueError, match=".config"):
        write_latex_file(manifest.MANIFEST, "overleaf: {id: ol_b}")


def test_a_second_computer_applies_it_after_confirmation(paper: Path) -> None:
    _put(
        paper,
        main_tex="paper.tex",
        language="vi",
        overleaf={"id": "ol_a", "title": "Paper A"},
        notebooklm={"id": "nb_1", "title": "Reading list"},
    )
    assert {d["field"] for d in manifest.differences(_proj())} == {
        "main_tex",
        "language",
        "overleaf",
        "notebooklm",
    }
    assert _proj().overleaf_id == "local_only"  # reading changes nothing

    assert manifest.apply(ProjectRegistry(), "paper") == [
        "main_tex",
        "language",
        "overleaf",
        "notebooklm",
    ]

    proj = _proj()
    assert (proj.main_tex, proj.language, proj.overleaf_id) == ("paper.tex", "vi", "ol_a")
    assert proj.overleaf_locked
    assert links.current(proj)["notebooklm"]["id"] == "nb_1"
    assert manifest.differences(proj) == []


def test_a_foreign_id_changes_nothing(paper: Path) -> None:
    _put(paper, language="vi", overleaf={"id": "someone_elses"})
    with pytest.raises(manifest.ManifestError, match="has no 'someone_elses'"):
        manifest.apply(ProjectRegistry(), "paper")
    assert (_proj().language, _proj().overleaf_id) == ("en", "local_only")


def test_a_changed_link_is_shown_and_can_be_refused(paper: Path) -> None:
    links.link(ProjectRegistry(), "paper", "overleaf", "ol_a")
    _put(paper, overleaf={"id": "ol_b", "title": "Paper B"})
    assert manifest.differences(_proj()) == [
        {"field": "overleaf", "label": "Overleaf project", "repo": "Paper B", "here": "Paper A"}
    ]
    # Another setting is saved without taking the unapplied link back.
    ProjectRegistry().update_project("paper", language="vi")
    assert manifest.record(_proj(), "language")
    assert manifest.read(paper).overleaf.id == "ol_b"  # type: ignore[union-attr]

    assert manifest.keep_mine(ProjectRegistry(), "paper")
    assert manifest.differences(_proj()) == []
    assert _proj().overleaf_id == "ol_a"


def test_a_locked_link_moves_only_through_apply(paper: Path) -> None:
    links.link(ProjectRegistry(), "paper", "overleaf", "ol_a")
    _put(paper, overleaf={"id": "ol_b"})
    assert manifest.apply(ProjectRegistry(), "paper") == ["overleaf"]
    assert (_proj().overleaf_id, _proj().overleaf_locked) == ("ol_b", True)


def test_without_a_file(paper: Path) -> None:
    assert manifest.read(paper) is None
    assert manifest.differences(_proj()) == []
    with pytest.raises(manifest.ManifestError, match="has no"):
        manifest.apply(ProjectRegistry(), "paper")


@pytest.mark.parametrize(
    "text",
    [
        "name: ../x",
        "name: p\nmain_tex: /etc/passwd.tex",
        "name: p\nmain_tex: ../a.tex",
        "name: p\nmain_tex: -x.tex",
        'name: p\nmain_tex: "a\\nb.tex"',
        "name: p\nengine: sh",
        "name: p\noverleaf: {id: --help}",
        "name: p\noverleaf: {id: a b}",
        "- a list",
        "name: [",
        "name: p\n#" + "x" * manifest.MAX_BYTES,
    ],
)
def test_untrusted_content_is_refused(text: str) -> None:
    with pytest.raises(manifest.ManifestError):
        manifest.parse(text)


def test_titles_are_one_printable_line() -> None:
    found = manifest.parse('name: p\noverleaf: {id: a, title: "x\\u001b[31m\\ny"}')
    assert found.overleaf.title == "x[31my"


def test_links_are_not_followed_and_breakage_stops_nothing(paper: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (paper / ".config").symlink_to(outside, target_is_directory=True)
    with pytest.raises(manifest.ManifestError, match="symbolic link"):
        manifest.read(paper)
    links.link(ProjectRegistry(), "paper", "overleaf", "ol_a")  # still links
    assert not list(outside.iterdir())

    (paper / ".config").unlink()
    (paper / ".config").mkdir()
    (paper / manifest.MANIFEST).write_bytes(b"\xff")
    with pytest.raises(manifest.ManifestError, match="Cannot read"):
        manifest.read(paper)


def test_an_ignored_file_is_written_but_not_committed(paper: Path) -> None:
    (paper / ".gitignore").write_text(".config/\n")
    head = _git(paper, "rev-parse", "HEAD")
    assert manifest.record(_proj(), "language")
    assert (paper / manifest.MANIFEST).is_file()
    assert _git(paper, "rev-parse", "HEAD") == head


def test_changing_the_language_updates_the_file(paper: Path) -> None:
    from fastapi.testclient import TestClient
    from typer.testing import CliRunner

    from leafgit import cli
    from leafgit.web.app import create_app

    assert CliRunner().invoke(cli.app, ["language", "vi", "-p", "paper"]).exit_code == 0
    assert manifest.read(paper).language == "vi"  # type: ignore[union-attr]
    TestClient(create_app()).put("/api/project/language", json={"language": "en"})
    assert manifest.read(paper).language == "en"  # type: ignore[union-attr]
