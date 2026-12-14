import json
import tomllib
from pathlib import Path

from leafgit import __version__

REPO = Path(__file__).resolve().parent.parent


def test_this_version_has_release_notes() -> None:
    """The GitHub release publishes this file; a version without it does not ship."""
    notes = REPO / "docs" / "releases" / f"v{__version__}.md"
    assert notes.is_file() and "\n- " in notes.read_text(encoding="utf-8")


def test_npm_package_version_matches_pyproject() -> None:
    """The npm package version stays synced with pyproject.toml and leafgit.__version__."""
    pyproject = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    npm_pkg = json.loads((REPO / "packaging" / "npm" / "package.json").read_text(encoding="utf-8"))
    assert pyproject["project"]["version"] == __version__
    assert npm_pkg["name"] == "@winxkin/leafgit"
    assert npm_pkg["version"] == __version__
