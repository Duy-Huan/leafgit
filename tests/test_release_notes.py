import json
import re
import tomllib
from pathlib import Path

from leafgit import __version__

REPO = Path(__file__).resolve().parent.parent


def test_this_version_has_release_notes() -> None:
    """The GitHub release publishes this file; a version without it does not ship."""
    notes = REPO / "docs" / "releases" / f"v{__version__}.md"
    assert notes.is_file() and "\n- " in notes.read_text(encoding="utf-8")


def test_the_handoff_belongs_to_this_version_and_tells_nothing_private() -> None:
    """HANDOFF.md lets the author go on from another machine: each release brings it up to date."""
    text = (REPO / "HANDOFF.md").read_text(encoding="utf-8")
    assert f"**Version in this tree:** {__version__}\n" in text
    assert re.search(r"^\*\*Updated:\*\* 20\d\d-\d\d-\d\d$", text, re.MULTILINE)
    for part in ("Where things stand", "Next", "Set up a new machine", "How work goes out"):
        assert f"\n## {part}\n" in text
    for named in re.findall(r"`((?:docs|qa|tests)/[\w./-]+)`", text):
        assert (REPO / named).exists(), named
    # The repository is public: no home folder, address or account ID.
    assert not re.search(r"/home/|/Users/|[\w.]+@[\w-]+\.\w|[0-9a-f]{8}-[0-9a-f]{4}-", text)


def test_npm_package_version_matches_pyproject() -> None:
    """The npm package version stays synced with pyproject.toml and leafgit.__version__."""
    pyproject = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    npm_pkg = json.loads((REPO / "packaging" / "npm" / "package.json").read_text(encoding="utf-8"))
    assert pyproject["project"]["version"] == __version__
    assert npm_pkg["name"] == "@winxkin/leafgit"
    assert npm_pkg["version"] == __version__
