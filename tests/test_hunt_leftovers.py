"""What the bug hunt of 1.38.0 left over between the areas (BH122 to BH124)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from leafgit.cli import app
from leafgit.latex_tools import source_files
from leafgit.overleaf_wrapper import referenced_pdfs
from leafgit.registry import ProjectRegistry
from leafgit.worktree_lifecycle import WorkspacePinRegistry, cleanup_worktree
from leafgit.worktree_manager import create_worktree, keep_work


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, text=True, capture_output=True, check=True)
    return done.stdout.strip()


def test_a_deleted_worktree_can_be_brought_back(sample_git_repo: Path) -> None:
    repo = sample_git_repo
    rec = create_worktree(repo, "draft")
    folder = repo / rec.rel_path
    (folder / "new.tex").write_text("committed\n")
    _git(folder, "add", "-A")
    _git(folder, "commit", "-qm", "work")
    (folder / "new.tex").write_text("committed\nnot committed\n")
    kept = cleanup_worktree(repo, rec.worktree_id, WorkspacePinRegistry(), force=True)["kept"]
    assert not folder.exists()
    assert rec.branch not in _git(repo, "branch", "--list", rec.branch)
    assert _git(repo, "show", f"{kept}:new.tex") == "committed\nnot committed"
    assert _git(repo, "show", f"{kept}~1:new.tex") == "committed"
    _git(repo, "gc", "-q", "--prune=now")
    _git(repo, "branch", "back", kept)


def test_only_commits_and_a_folder_that_is_gone(sample_git_repo: Path) -> None:
    repo = sample_git_repo
    rec = create_worktree(repo, "draft")
    folder = repo / rec.rel_path
    (folder / "new.tex").write_text("text\n")
    _git(folder, "add", "-A")
    _git(folder, "commit", "-qm", "work")
    assert keep_work(repo, rec.worktree_id) == _git(repo, "rev-parse", rec.branch)
    _git(repo, "worktree", "remove", "--force", str(folder))
    assert keep_work(repo, rec.worktree_id) == _git(repo, "rev-parse", rec.branch)
    assert keep_work(repo, "nothing") == ""


def test_nothing_is_kept_of_an_unused_worktree(sample_git_repo: Path) -> None:
    rec = create_worktree(sample_git_repo, "draft")
    assert keep_work(sample_git_repo, rec.worktree_id) == ""


@pytest.mark.parametrize("work", [True, False])
def test_the_terminal_says_how_to_get_it_back(
    config_dir: Path, sample_git_repo: Path, work: bool
) -> None:
    ProjectRegistry(config_dir).add_project("p", str(sample_git_repo), "local_only")
    rec = create_worktree(sample_git_repo, "draft")
    if work:
        (sample_git_repo / rec.rel_path / "new.tex").write_text("x\n")
    done = CliRunner().invoke(app, ["worktree", "remove", rec.worktree_id, "--force"])
    assert done.exit_code == 0, done.output
    assert ("git branch <name>" in done.output) is work


def test_figures_with_dots_in_their_name_go_to_overleaf(tmp_path: Path) -> None:
    for name in ("plot.v1.pdf", "run.2.pdf", "plain.pdf", "photo.pdf"):
        (tmp_path / name).write_bytes(b"%PDF-1.4")
    (tmp_path / "main.tex").write_text(
        "\\includegraphics{{plot.v1}.pdf}\n\\includegraphics[width=1cm]{run.2}\n"
        "\\includegraphics{plain}\n\\includegraphics{photo.png}\n"
    )
    assert referenced_pdfs(tmp_path) == {"plot.v1.pdf", "run.2.pdf", "plain.pdf"}


def test_every_way_to_pull_in_a_file_is_followed(tmp_path: Path) -> None:
    for name in ("s/a.tex", "s/b.tex", "s/c.tex", "d.tex", "e.tex"):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text("x\n")
    (tmp_path / "main.tex").write_text(
        "\\input s/a\n\\subimport{s/}{b}\n\\import{s}{c.tex}\n\\input{d} \\include{e}\n"
        "\\inputencoding{utf8} % \\input s/none\n"
    )
    found = source_files(tmp_path, "main.tex")
    assert found == ["main.tex", "s/a.tex", "s/b.tex", "s/c.tex", "d.tex", "e.tex"]


@pytest.mark.parametrize(
    ("half_done", "said"),
    [("A rebase is half done here.", "rebase is half done"), (None, "merge is half done")],
)
def test_the_conflict_resolver_refuses_a_half_done_command(
    half_done: str | None, said: str
) -> None:
    from unittest.mock import MagicMock

    from leafgit import conflicts
    from leafgit.git_ops import GitError

    engine = MagicMock()
    engine.git.current_branch.return_value = "main"
    if half_done:
        engine.git.refuse_half_merge.side_effect = GitError(half_done)
    engine.git.run_raw.return_value = MagicMock(returncode=0, stdout="abc\n")
    with pytest.raises(conflicts.ConflictError, match=said):
        conflicts._check_repo(engine)
