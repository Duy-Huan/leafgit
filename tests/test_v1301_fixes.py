"""1.30.1: compiles of one folder run one at a time; other folders are not held up."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest

from leafgit import compiler
from leafgit.compiler import CompileResult, LatexCompiler


def test_compiles_of_one_folder_never_overlap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    running: dict[str, int] = {}
    peak: dict[str, int] = {}
    guard = threading.Lock()

    def slow(self: LatexCompiler, project_dir: Path, *args: Any) -> CompileResult:
        key = project_dir.name
        with guard:
            running[key] = running.get(key, 0) + 1
            peak[key] = max(peak.get(key, 0), running[key])
        time.sleep(0.05)
        with guard:
            running[key] -= 1
        return CompileResult(success=True, engine="pdflatex", duration_ms=50)

    monkeypatch.setattr(LatexCompiler, "_compile", slow)
    one, two = tmp_path / "one", tmp_path / "two"
    one.mkdir()
    two.mkdir()
    threads = [
        threading.Thread(target=LatexCompiler().compile, args=(folder,))
        for folder in (one, one, one, two, two)
    ]
    started = time.monotonic()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert peak == {"one": 1, "two": 1}
    # three runs of "one" one after the other, "two" alongside them
    assert time.monotonic() - started < 0.3
    assert compiler._build_lock(one) is compiler._build_lock(one / ".." / "one")
    assert compiler._build_lock(one) is not compiler._build_lock(two)


def test_compile_passes_its_arguments_through(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[Any, ...]] = []

    def record(self: LatexCompiler, *args: Any) -> CompileResult:
        seen.append(args)
        return CompileResult(success=True, engine="lualatex", duration_ms=0)

    monkeypatch.setattr(LatexCompiler, "_compile", record)
    LatexCompiler().compile(tmp_path, "paper.tex", "lualatex", 30, True, True, None)
    assert seen == [(tmp_path, "paper.tex", "lualatex", 30, True, True, None)]


def test_read_only_git_calls_do_not_take_the_index_lock(monkeypatch, tmp_path):
    """WM05: status/diff polled by the page must not hold index.lock."""
    import subprocess

    from leafgit import handoff_compiler, worktree_manager, worktree_merge

    seen: list[list[str]] = []
    real = subprocess.run

    def spy(cmd, *a, **kw):
        if isinstance(cmd, list) and cmd and cmd[0] == "git":
            seen.append(cmd)
        return real(cmd, *a, **kw)

    monkeypatch.setattr(subprocess, "run", spy)
    real(["git", "init", "-q", str(tmp_path)], check=True)
    worktree_manager._git(tmp_path, "status", "--porcelain")
    worktree_merge._git(tmp_path, "status", "--porcelain")
    worktree_merge._git_bytes(tmp_path, "status", "--porcelain")
    handoff_compiler._git_output(tmp_path, "status", "--porcelain")
    assert len(seen) == 4
    assert all(cmd[1] == "--no-optional-locks" for cmd in seen)
