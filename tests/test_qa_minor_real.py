"""The read-only pass on the author's machine (qa/MINOR.md, M5b) stays read-only."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

QA = Path(__file__).resolve().parent / "qa"


def _load(name: str):  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location(name, QA / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


real = _load("minor_real")
raw = _load("raw_text")

# Changing either list is a reviewed change: each entry must only read.
PINNED_COMMANDS = {
    ("--version",),
    ("status",),
    ("info",),
    ("project", "list"),
    ("skills", "list"),
    ("bib", "list"),
    ("materials", "list"),
    ("issue", "list"),
    ("worktrees",),
    ("repo", "check"),
    ("help",),
}
WRITING_WORDS = {
    "add", "remove", "delete", "new", "init", "sync", "push", "pull", "link", "unlock",
    "update", "apply", "approve", "reject", "submit", "use", "clean", "compile", "up", "down",
    "login", "auth", "register", "unregister", "import", "create", "set", "resolve", "install",
}  # fmt: skip


def test_the_lists_are_pinned_and_only_read() -> None:
    assert set(real.READ_ONLY_COMMANDS) == PINNED_COMMANDS
    for command in real.READ_ONLY_COMMANDS:
        assert not set(command) & WRITING_WORDS, command
    for route in real.READ_ONLY_ROUTES:
        assert route.startswith("/api/"), route


def test_nothing_outside_the_lists_runs() -> None:
    with pytest.raises(ValueError, match="not a read-only command"):
        real.run_command("/bin/true", ("project", "remove", "x"))
    with pytest.raises(ValueError, match="not a read-only route"):
        real.get_route("http://127.0.0.1:9", "/api/projects/x")


def test_a_command_is_scanned_for_raw_text(tmp_path: Path) -> None:
    fake = tmp_path / "lgit"
    fake.write_text(
        "#!/bin/sh\necho \"Error: fatal: cannot change to '/x': No such file\"\nexit 1\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    got = real.run_command(str(fake), ("status",))
    assert got["code"] == 1 and any("fatal" in p for p in got["problems"])
    fake.write_text("#!/bin/sh\necho 'Active project: paper'\n", encoding="utf-8")
    assert real.run_command(str(fake), ("status",))["problems"] == []
    fake.write_text("#!/bin/sh\nexit 3\n", encoding="utf-8")
    assert real.run_command(str(fake), ("status",))["problems"] == [
        "exit 3",
        "failed without a word",
    ]
    assert real.run_command(str(tmp_path / "none"), ("status",))["code"] == -1


def test_an_unreachable_server_is_reported() -> None:
    got = real.get_route("http://127.0.0.1:9", "/api/projects")
    assert got["code"] == -1 and got["problems"] == ["HTTP -1"]


@pytest.mark.parametrize(
    ("text", "hit"),
    [
        ("Traceback (most recent call last):", True),
        ("fatal: not a git repository", True),
        ("Saved [object Object]", True),
        ("Value: undefined", True),
        ("Progress NaN%", True),
        ('{"detail": "boom"}', True),
        ("Tom &amp; Jerry", True),
        ("The folder is missing.", False),
        ("window.undefinedThing and data-undefined", False),
        ("NaNo is a word part", False),
        ("[Errno 2] No such file or directory: '/x'", True),
        ("No such file or directory: /x", False),
    ],
)
def test_raw_patterns(text: str, hit: bool) -> None:
    assert bool(raw.raw_findings(text)) is hit


def test_an_answer_is_read_as_the_page_shows_it() -> None:
    assert raw.answer_text('{"detail": "fatal: gone"}') == "fatal: gone"
    assert raw.raw_findings(raw.answer_text('{"detail": "The folder is missing."}')) == []
    assert "files" in raw.answer_text('{"files": []}')
    assert raw.answer_text("plain text") == "plain text"
