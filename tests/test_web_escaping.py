"""Text from a paper repository (a collaborator's) must not run as HTML in the Web UI."""

from pathlib import Path

import leafgit.web

HTML = (Path(leafgit.web.__file__).parent / "static" / "index.html").read_text(encoding="utf-8")

# Values a repository controls, as they would appear if inserted without escHtml().
RAW = [
    "${data.status.branch}</strong>",
    "${data.status.modified.join",
    "${data.status.untracked.join",
    "${c.message}",
    "${b}</span>",
    "${t}</span>",
    "${r}</span>",
    "${entry.message}",
    "${item.path}",
    "${ev.message}",
    "${ev.project",
    "${m.name}",
    "${m.kind}",
    "${r.feedback}",
    "${r.verdict}",
    "${d.missing_in_bib.join",
    "${key}</b>",
]


def test_repository_text_is_escaped() -> None:
    assert [value for value in RAW if value in HTML] == []


def test_project_can_be_added_without_overleaf() -> None:
    assert "overleaf_id: overleaf_id || 'local_only'" in HTML
