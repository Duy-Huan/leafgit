"""Tests for leafgit.repo_layout, CLI `lgit repo init`/`check`, and MCP layout tools."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import cast

import pytest
from typer.testing import CliRunner

from leafgit import cli
from leafgit.compiler import LatexCompiler
from leafgit.mcp_server import MCP_TOOL_FUNCTIONS
from leafgit.overleaf_wrapper import MAX_DOC_CHARS
from leafgit.registry import ProjectRegistry
from leafgit.repo_layout import (
    GITIGNORE_LINES,
    Finding,
    ProjectKind,
    RepoLayoutError,
    check_layout,
    check_report,
    init_layout,
)
from leafgit.skills_manager import DEFAULT_SKILLS

runner = CliRunner()

PAPER_SECTIONS = (
    "abstract",
    "introduction",
    "related_work",
    "methodology",
    "experiments",
    "conclusion",
)
THESIS_CHAPTERS = (
    "introduction",
    "related_work",
    "methodology",
    "results",
    "conclusion",
)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def _make_empty_git_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.email", "researcher@example.com")
    _git(path, "config", "user.name", "Researcher")
    return path


def _commit_all(repo: Path, message: str = "commit") -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", message)


# ---------------------------------------------------------------------------
# init_layout: paper & thesis skeletons, idempotence, .gitignore, escaping, symlinks
# ---------------------------------------------------------------------------


def test_init_layout_empty_paper_repo_and_idempotence(tmp_path: Path) -> None:
    repo = _make_empty_git_repo(tmp_path / "my_great-paper")

    created = init_layout(repo)

    expected_sections = [f"sections/{name}.tex" for name in PAPER_SECTIONS]
    expected_skills = [f"skills/{name}.md" for name in sorted(DEFAULT_SKILLS)]
    assert "main.tex" in created
    for rel in expected_sections:
        assert rel in created
        assert (repo / rel).is_file()
    assert "refs.bib" in created
    assert (repo / "refs.bib").is_file()
    assert "images/" in created
    assert (repo / "images").is_dir()
    assert "others/" in created
    assert (repo / "others").is_dir()
    assert "others/data/" in created
    assert (repo / "others" / "data").is_dir()
    assert ".paper_materials/" in created
    assert (repo / ".paper_materials").is_dir()
    assert ".paper_materials/reviews/" in created
    assert (repo / ".paper_materials" / "reviews").is_dir()
    assert ".gitignore" in created
    for rel in expected_skills:
        assert rel in created
        assert (repo / rel).is_file()

    main_text = (repo / "main.tex").read_text(encoding="utf-8")
    assert r"\documentclass{article}" in main_text
    assert r"\title{my great paper}" in main_text
    for name in PAPER_SECTIONS:
        assert f"\\input{{sections/{name}}}" in main_text
    assert r"\bibliography{refs}" in main_text

    assert (repo / "sections" / "abstract.tex").read_text(
        encoding="utf-8"
    ) == "\\begin{abstract}\n\\end{abstract}\n"
    assert (repo / "sections" / "related_work.tex").read_text(
        encoding="utf-8"
    ) == "\\section{Related Work}\n"

    # Freshly initialised paper repo reports zero findings.
    assert check_layout(repo) == []

    # Second run adds nothing and leaves every file byte-for-byte unchanged.
    tracked_files = [
        repo / "main.tex",
        repo / "refs.bib",
        repo / ".gitignore",
        *(repo / rel for rel in expected_sections),
        *(repo / rel for rel in expected_skills),
    ]
    before_bytes = {p: p.read_bytes() for p in tracked_files}

    second = init_layout(repo)
    assert second == []
    assert {p: p.read_bytes() for p in tracked_files} == before_bytes


def test_init_layout_thesis_repo(tmp_path: Path) -> None:
    repo = _make_empty_git_repo(tmp_path / "phd_thesis")

    created = init_layout(repo, title="My Thesis", kind="thesis")

    assert "main.tex" in created
    assert "frontmatter/abstract.tex" in created
    assert "refs.bib" in created
    assert "images/" in created
    assert "others/" in created
    assert ".gitignore" in created
    for name in THESIS_CHAPTERS:
        rel = f"chapters/{name}.tex"
        assert rel in created
        assert (repo / rel).is_file()

    main_text = (repo / "main.tex").read_text(encoding="utf-8")
    assert r"\documentclass[12pt,a4paper]{report}" in main_text
    assert r"\title{My Thesis}" in main_text
    assert r"\input{frontmatter/abstract}" in main_text
    assert r"\tableofcontents" in main_text
    for name in THESIS_CHAPTERS:
        assert f"\\include{{chapters/{name}}}" in main_text

    assert (repo / "chapters" / "related_work.tex").read_text(
        encoding="utf-8"
    ) == "\\chapter{Related Work}\n"
    assert (repo / "frontmatter" / "abstract.tex").read_text(
        encoding="utf-8"
    ) == "\\begin{abstract}\n\\end{abstract}\n"

    # Freshly initialised thesis repo is completely clean.
    assert check_layout(repo) == []
    assert init_layout(repo, title="My Thesis", kind="thesis") == []


def test_init_layout_existing_files_preserved_and_other_tex_skips_skeleton(
    tmp_path: Path,
) -> None:
    repo = _make_empty_git_repo(tmp_path / "existing_paper")
    paper_bytes = b"\\documentclass{article}\n\\begin{document}\nCustom paper.\n\\end{document}\n"
    bib_bytes = b"@article{k,title={T},author={A},year={2025}}\n"
    (repo / "paper.tex").write_bytes(paper_bytes)
    (repo / "refs.bib").write_bytes(bib_bytes)

    created = init_layout(repo, kind="paper")

    assert "main.tex" not in created
    assert not (repo / "main.tex").exists()
    assert not (repo / "sections").exists()
    assert "refs.bib" not in created
    assert "images/" in created
    assert "others/" in created
    assert ".gitignore" in created
    assert (repo / "paper.tex").read_bytes() == paper_bytes
    assert (repo / "refs.bib").read_bytes() == bib_bytes

    # Thesis mode also respects an existing .tex file and does not add skeleton files.
    thesis_repo = _make_empty_git_repo(tmp_path / "existing_thesis")
    (thesis_repo / "dissertation.tex").write_bytes(paper_bytes)
    created_thesis = init_layout(thesis_repo, kind="thesis")
    assert "main.tex" not in created_thesis
    assert not (thesis_repo / "chapters").exists()
    assert not (thesis_repo / "frontmatter").exists()
    assert (thesis_repo / "dissertation.tex").read_bytes() == paper_bytes


def test_init_layout_rejects_unknown_kind_even_with_existing_tex(
    sample_git_repo: Path,
) -> None:
    with pytest.raises(RepoLayoutError, match="Unknown project type"):
        init_layout(sample_git_repo, kind=cast(ProjectKind, "book"))


@pytest.mark.parametrize("trailing_newline", [True, False])
def test_init_layout_extends_gitignore_without_duplicates(
    tmp_path: Path, trailing_newline: bool
) -> None:
    repo = _make_empty_git_repo(tmp_path / f"gi_{trailing_newline}")
    initial = "# custom\n*.aux\n  .leafgit/  \nbuild/" + ("\n" if trailing_newline else "")
    (repo / ".gitignore").write_text(initial, encoding="utf-8")

    created = init_layout(repo)

    assert ".gitignore" in created
    content = (repo / ".gitignore").read_text(encoding="utf-8")
    assert content.endswith("\n")
    lines = content.splitlines()
    # Custom lines are preserved intact and not glued to appended rules.
    assert lines[:4] == ["# custom", "*.aux", "  .leafgit/  ", "build/"]
    # Every standard rule is present exactly once (modulo surrounding whitespace).
    stripped = [line.strip() for line in lines]
    for rule in GITIGNORE_LINES:
        assert stripped.count(rule) == 1


def test_init_layout_escapes_latex_specials_in_title(tmp_path: Path) -> None:
    repo = _make_empty_git_repo(tmp_path / "special_title")
    raw_title = r"A & B: 100% $cost #1 _sub {x} \back ^hat ~tilde"

    init_layout(repo, title=raw_title)

    main_text = (repo / "main.tex").read_text(encoding="utf-8")
    expected_title = r"A \& B: 100\% \$cost \#1 \_sub \{x\}  back  hat  tilde"
    assert f"\\title{{{expected_title}}}" in main_text


def test_init_layout_does_not_write_through_symlinks(tmp_path: Path) -> None:
    # 1. Dangling main.tex symlink pointing outside the repo must not create the target.
    repo = _make_empty_git_repo(tmp_path / "sym_main")
    outside_main = tmp_path / "outside_main.tex"
    (repo / "main.tex").symlink_to(outside_main)

    # Also test a dangling refs.bib symlink pointing inside the repo and symlinked images/others.
    inside_bib = repo / "missing_target.bib"
    (repo / "refs.bib").symlink_to(inside_bib)
    outside_images = tmp_path / "outside_images"
    (repo / "images").symlink_to(outside_images)

    created = init_layout(repo)

    assert not outside_main.exists()
    assert not inside_bib.exists()
    assert not outside_images.exists()
    assert "main.tex" not in created
    assert "refs.bib" not in created
    assert "images/" not in created
    assert "others/" in created

    # 2. Symlinked chapters/ pointing outside the repo must not be written into for thesis.
    thesis_repo = _make_empty_git_repo(tmp_path / "sym_chapters")
    outside_chapters = tmp_path / "outside_chapters"
    outside_chapters.mkdir()
    (thesis_repo / "chapters").symlink_to(outside_chapters, target_is_directory=True)

    created_thesis = init_layout(thesis_repo, kind="thesis")

    assert list(outside_chapters.iterdir()) == []
    assert not any(item.startswith("chapters/") for item in created_thesis)
    assert "main.tex" in created_thesis
    assert "frontmatter/abstract.tex" in created_thesis


def test_init_and_check_reject_non_git_folder(tmp_path: Path) -> None:
    plain_dir = tmp_path / "not_a_repo"
    plain_dir.mkdir()

    with pytest.raises(RepoLayoutError, match="not the top folder of a Git repository"):
        init_layout(plain_dir)
    with pytest.raises(RepoLayoutError, match="not the top folder of a Git repository"):
        check_layout(plain_dir)


def test_check_layout_broken_git_dir_raises(tmp_path: Path) -> None:
    broken = tmp_path / "broken_git"
    broken.mkdir()
    (broken / ".git").write_text("gitdir: /nonexistent/git/dir\n", encoding="utf-8")

    with pytest.raises(RepoLayoutError):
        check_layout(broken)


# ---------------------------------------------------------------------------
# check_layout & check_report: every finding, level, false positive, worktrees
# ---------------------------------------------------------------------------


def test_check_layout_missing_main_refs_and_gitignore(tmp_path: Path) -> None:
    repo = _make_empty_git_repo(tmp_path / "empty")

    findings = check_layout(repo)
    assert Finding("error", "main.tex", "the main document is missing") in findings
    assert Finding("warning", "refs.bib", "missing; keep the bibliography in refs.bib") in findings
    assert Finding("warning", ".gitignore", "should list .leafgit/, *.aux, *.log") in findings

    # Partial .gitignore reports only the missing entries.
    (repo / ".gitignore").write_text(".leafgit/\n", encoding="utf-8")
    (repo / "main.tex").write_text("% empty document\n", encoding="utf-8")
    findings2 = check_layout(repo)
    assert Finding("error", "main.tex", "the main document has no \\documentclass") in findings2
    assert Finding("warning", ".gitignore", "should list *.aux, *.log") in findings2


def test_check_layout_reports_all_file_and_reference_findings(tmp_path: Path) -> None:
    repo = _make_empty_git_repo(tmp_path / "issues")
    init_layout(repo)

    # Secrets: exact name, .env.* prefix, suffix, and inside .paper_materials/ and others/.
    (repo / ".env").write_text("TOKEN=1\n", encoding="utf-8")
    (repo / ".env.local").write_text("TOKEN=2\n", encoding="utf-8")
    (repo / "private.key").write_text("SECRET\n", encoding="utf-8")
    pm = repo / ".paper_materials"
    pm.mkdir(exist_ok=True)
    (pm / "credentials.json").write_text("{}\n", encoding="utf-8")
    (repo / "others" / "secret.pem").write_text("PEM\n", encoding="utf-8")

    # Loose data/script file at root and non-standard non-source top-level folder.
    (repo / "analyze.py").write_text("print(1)\n", encoding="utf-8")
    (repo / "scripts").mkdir()
    (repo / "scripts" / "plot.py").write_text("print(2)\n", encoding="utf-8")

    # Build output committed to Git (tracked).
    (repo / "main.aux").write_text("\\relax\n", encoding="utf-8")
    _git(repo, "add", "-f", "main.aux")

    # latexmkrc file.
    (repo / ".latexmkrc").write_text("$pdf_mode = 1;\n", encoding="utf-8")

    # Non-plain names (space and accented char).
    (repo / "images" / "bad name.png").write_bytes(b"png")
    (repo / "sections" / "résumé.tex").write_text("\\section{R}\n", encoding="utf-8")

    # Extra .tex and image at root.
    (repo / "stray.tex").write_text("\\section{Stray}\n", encoding="utf-8")
    (repo / "stray_fig.png").write_bytes(b"png")

    # Oversized text file (> Overleaf 2 MB limit).
    (repo / "sections" / "huge.tex").write_text("a" * (MAX_DOC_CHARS + 1), encoding="utf-8")

    # Deleted tracked file (unstaged deletion) must be skipped cleanly.
    (repo / "sections" / "deleted.tex").write_text("bye\n", encoding="utf-8")
    _commit_all(repo, "add files")
    (repo / "sections" / "deleted.tex").unlink()

    # Direct \section in main.tex + missing \input, \include, \bibliography, \addbibresource,
    # \includegraphics, and an import pointing into others/.
    (repo / "others" / "chart.png").write_bytes(b"png")
    (repo / "main.tex").write_text(
        "\\documentclass{article}\n"
        "\\begin{document}\n"
        "\\section{Inline}\n"
        "\\input{sections/missing_sec}\n"
        "\\include{chapters/missing_chap}\n"
        "\\bibliography{refs,missing_bib}\n"
        "\\addbibresource{missing_biber.bib}\n"
        "\\includegraphics[width=\\linewidth]{images/missing_fig}\n"
        "\\includegraphics{others/chart.png}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )

    findings = check_layout(repo)
    by_key = {(f.level, f.path, f.message) for f in findings}

    assert ("error", ".env", "looks like a secret; keep it out of the repository") in by_key
    assert ("error", ".env.local", "looks like a secret; keep it out of the repository") in by_key
    assert ("error", "private.key", "looks like a secret; keep it out of the repository") in by_key
    assert (
        "error",
        ".paper_materials/credentials.json",
        "looks like a secret; keep it out of the repository",
    ) in by_key
    assert (
        "error",
        "others/secret.pem",
        "looks like a secret; keep it out of the repository",
    ) in by_key
    assert ("warning", "analyze.py", "move data and scripts into others/") in by_key
    assert ("warning", "scripts/", "move it into others/ (figures: images/)") in by_key
    assert ("warning", "main.aux", "build output committed to Git") in by_key
    assert (
        "warning",
        ".latexmkrc",
        "latexmkrc runs code; LeafGit does not let it be edited",
    ) in by_key
    assert (
        "warning",
        "images/bad name.png",
        "use only unaccented letters, digits, '.', '_', '-' in names",
    ) in by_key
    assert (
        "warning",
        "sections/résumé.tex",
        "use only unaccented letters, digits, '.', '_', '-' in names",
    ) in by_key
    assert (
        "warning",
        "stray.tex",
        "move sections into sections/ (a thesis: chapters/) and figures into images/",
    ) in by_key
    assert ("warning", "stray_fig.png", "move figures into images/") in by_key
    assert (
        "error",
        "sections/huge.tex",
        "larger than Overleaf's 2 MB limit, so it is never pushed",
    ) in by_key
    assert (
        "warning",
        "main.tex",
        "keep each section in its own file in sections/ and import it",
    ) in by_key
    assert (
        "error",
        "main.tex",
        "includes 'sections/missing_sec', which does not exist",
    ) in by_key
    assert (
        "error",
        "main.tex",
        "includes 'chapters/missing_chap', which does not exist",
    ) in by_key
    assert ("error", "main.tex", "includes 'missing_bib', which does not exist") in by_key
    assert ("error", "main.tex", "includes 'missing_biber.bib', which does not exist") in by_key
    assert (
        "warning",
        "main.tex",
        "includes 'images/missing_fig', which does not exist",
    ) in by_key
    assert (
        "error",
        "main.tex",
        "'others/chart.png' is in others/, which Overleaf never gets",
    ) in by_key
    # refs.bib exists, so it must NOT be reported missing from \bibliography{refs,missing_bib}.
    assert not any("includes 'refs'" in f.message for f in findings)
    # Deleted tracked file did not produce a spurious finding.
    assert not any(f.path == "sections/deleted.tex" for f in findings)

    report = check_report(repo)
    assert report["ok"] is False
    assert len(report["findings"]) == len(findings)
    assert all(set(item.keys()) == {"level", "path", "message"} for item in report["findings"])


def test_check_layout_chapter_heading_and_missing_include_in_thesis(tmp_path: Path) -> None:
    repo = _make_empty_git_repo(tmp_path / "thesis_check")
    init_layout(repo, kind="thesis")

    # Remove a chapter file and put a \chapter* directly in main.tex.
    (repo / "chapters" / "results.tex").unlink()
    main = repo / "main.tex"
    main.write_text(
        main.read_text(encoding="utf-8").replace(
            "\\tableofcontents", "\\tableofcontents\n\\chapter*{Preface}"
        ),
        encoding="utf-8",
    )

    findings = check_layout(repo)
    assert (
        Finding(
            "warning",
            "main.tex",
            "keep each chapter in its own file in chapters/ and import it",
        )
        in findings
    )
    assert (
        Finding("error", "main.tex", "includes 'chapters/results', which does not exist")
        in findings
    )


def test_check_layout_synctex_gz_not_flagged_as_data_file(tmp_path: Path) -> None:
    repo = _make_empty_git_repo(tmp_path / "synctex_check")
    init_layout(repo)
    (repo / "main.synctex.gz").write_bytes(b"gz")
    _git(repo, "add", "-f", "main.synctex.gz")

    findings = check_layout(repo)
    assert findings == [Finding("warning", "main.synctex.gz", "build output committed to Git")]


def test_check_layout_no_false_positives(tmp_path: Path) -> None:
    repo = _make_empty_git_repo(tmp_path / "clean_advanced")
    init_layout(repo)

    # Extra bibliography and figures across multiple graphicspath folders.
    (repo / "extra.bib").write_text("", encoding="utf-8")
    (repo / "images" / "sub").mkdir()
    (repo / "images" / "fig_a.pdf").write_bytes(b"%PDF-1.4\n")
    (repo / "images" / "sub" / "fig_b.png").write_bytes(b"png")
    (repo / "images" / "plot.v1.svg").write_text("<svg/>", encoding="utf-8")

    # A non-standard folder containing LaTeX source files (.cls) is allowed.
    (repo / "style").mkdir()
    (repo / "style" / "custom.cls").write_text("% class\n", encoding="utf-8")

    # Standalone TikZ source in images/ including a helper and graphic relative to images/.
    (repo / "images" / "sub_defs.tex").write_text("% helper\n", encoding="utf-8")
    (repo / "images" / "local_bg.jpg").write_bytes(b"jpg")
    (repo / "images" / "diagram.tex").write_text(
        "\\documentclass[tikz]{standalone}\n"
        "\\begin{document}\n"
        "\\input{sub_defs}\n"
        "\\includegraphics{local_bg}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )

    # Root main.pdf matching main.stem must NOT trigger a root-figure warning even when tracked.
    (repo / "main.pdf").write_bytes(b"%PDF-1.4\n")
    _git(repo, "add", "-f", "main.pdf")

    # Files ignored by .gitignore must NOT trigger findings.
    gitignore = repo / ".gitignore"
    gitignore.write_text(gitignore.read_text(encoding="utf-8") + "ignored_dir/\n", encoding="utf-8")
    ignored_dir = repo / "ignored_dir"
    ignored_dir.mkdir()
    (ignored_dir / "bad name.tex").write_text("\\input{nope}\n", encoding="utf-8")
    (ignored_dir / ".env").write_text("IGNORED=1\n", encoding="utf-8")

    # Non-secret content under skills/, .paper_materials/, .leafgit/, and others/ (even tracked).
    for dirname in ("skills", ".paper_materials", ".leafgit", "others"):
        folder = repo / dirname
        folder.mkdir(exist_ok=True)
        (folder / "note with space.tex").write_text("\\input{does_not_exist}\n", encoding="utf-8")
    _git(repo, "add", "-f", ".leafgit/note with space.tex")

    # Main document exercising comments, macros, graphicspath, extensionless images,
    # multi-file \bibliography, and \addbibresource.
    (repo / "main.tex").write_text(
        "\\documentclass{article}\n"
        "\\usepackage{graphicx}\n"
        "\\graphicspath{{images/}{images/sub/}}\n"
        "\\begin{document}\n"
        "% \\section{Commented Section}\n"
        "% \\chapter{Commented Chapter}\n"
        "% \\input{sections/does_not_exist}\n"
        "% \\include{chapters/does_not_exist}\n"
        "% \\bibliography{does_not_exist}\n"
        "% \\includegraphics{does_not_exist}\n"
        "\\input{sections/introduction}\n"
        "\\input{\\secdir/dynamic}\n"
        "\\input{   }\n"
        "\\includegraphics[width=\\linewidth]{fig_a}\n"
        "\\includegraphics*{fig_b}\n"
        "\\includegraphics{images/plot.v1}\n"
        "\\includegraphics{#1}\n"
        "\\bibliography{refs,extra}\n"
        "\\addbibresource[location=local]{extra.bib}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )

    assert check_layout(repo) == []
    report = check_report(repo)
    assert report == {"ok": True, "findings": []}


def test_check_report_ok_true_with_warnings_only(tmp_path: Path) -> None:
    repo = _make_empty_git_repo(tmp_path / "warn_only")
    init_layout(repo)
    (repo / "stray.tex").write_text("\\section{Stray}\n", encoding="utf-8")

    report = check_report(repo)
    assert report["ok"] is True
    assert len(report["findings"]) == 1
    assert report["findings"][0]["level"] == "warning"
    assert report["findings"][0]["path"] == "stray.tex"


def test_init_and_check_in_git_worktree(tmp_path: Path) -> None:
    primary = _make_empty_git_repo(tmp_path / "primary")
    init_layout(primary)
    _commit_all(primary, "initial")

    wt = tmp_path / "wt_branch"
    _git(primary, "worktree", "add", "-b", "feature/layout", str(wt))

    # A git worktree has a .git file rather than a directory.
    assert (wt / ".git").is_file()
    assert check_layout(wt) == []
    # Empty directories aren't tracked by Git, so init_layout recreates them once.
    assert init_layout(wt) == ["images/", "others/", "others/data/", ".paper_materials/reviews/"]
    assert init_layout(wt) == []


# ---------------------------------------------------------------------------
# Real pdflatex compilation of freshly initialised paper and thesis repos
# ---------------------------------------------------------------------------


@pytest.mark.skipif(shutil.which("pdflatex") is None, reason="pdflatex is not installed")
@pytest.mark.parametrize("kind", ["paper", "thesis"])
def test_fresh_init_layout_compiles_with_pdflatex(tmp_path: Path, kind: ProjectKind) -> None:
    repo = _make_empty_git_repo(tmp_path / f"compile_{kind}")
    init_layout(repo, title=f"Sample {kind.title()}", kind=kind)

    result = LatexCompiler().compile(repo, main_tex="main.tex", engine="pdflatex")

    assert result.success is True, f"Compilation failed: {result.errors}\n{result.raw_log_excerpt}"
    assert result.pdf_path is not None
    assert Path(result.pdf_path).is_file()


# ---------------------------------------------------------------------------
# CLI: `lgit repo init`, `lgit repo check`, and `_layout_targets`
# ---------------------------------------------------------------------------


def test_cli_repo_init_and_check_paper_and_thesis(config_dir: Path, tmp_path: Path) -> None:
    # Paper init via path argument
    paper_repo = _make_empty_git_repo(tmp_path / "cli_paper")
    res_init = runner.invoke(
        cli.app, ["repo", "init", str(paper_repo), "--title", "CLI Paper & Tests"]
    )
    assert res_init.exit_code == 0, res_init.output
    assert "+ main.tex" in res_init.output
    assert "Standard layout ready" in res_init.output
    assert r"\title{CLI Paper \& Tests}" in (paper_repo / "main.tex").read_text(encoding="utf-8")

    res_check = runner.invoke(cli.app, ["repo", "check", "--strict", str(paper_repo)])
    assert res_check.exit_code == 0, res_check.output
    assert "matches the standard layout" in res_check.output

    # Thesis init via --type thesis
    thesis_repo = _make_empty_git_repo(tmp_path / "cli_thesis")
    res_thesis = runner.invoke(
        cli.app,
        ["repo", "init", str(thesis_repo), "--type", "thesis", "--title", "CLI Thesis"],
    )
    assert res_thesis.exit_code == 0, res_thesis.output
    assert "+ chapters/introduction.tex" in res_thesis.output
    assert "+ frontmatter/abstract.tex" in res_thesis.output

    res_thesis_check = runner.invoke(cli.app, ["repo", "check", "--strict", str(thesis_repo)])
    assert res_thesis_check.exit_code == 0, res_thesis_check.output
    assert "matches the standard layout" in res_thesis_check.output

    # Bad --type fails cleanly with exit code 1
    res_bad_type = runner.invoke(cli.app, ["repo", "init", str(paper_repo), "--type", "magazine"])
    assert res_bad_type.exit_code == 1
    assert "Unknown project type" in res_bad_type.output


def test_cli_repo_check_exit_codes_warnings_errors_strict(config_dir: Path, tmp_path: Path) -> None:
    repo = _make_empty_git_repo(tmp_path / "exit_codes")
    init_layout(repo)
    (repo / "extra.tex").write_text("\\section{Extra}\n", encoding="utf-8")

    # Warning only: exit 0 normally, exit 1 under --strict.
    res_warn = runner.invoke(cli.app, ["repo", "check", str(repo)])
    assert res_warn.exit_code == 0, res_warn.output
    assert "warning: extra.tex:" in res_warn.output

    res_strict = runner.invoke(cli.app, ["repo", "check", "--strict", str(repo)])
    assert res_strict.exit_code == 1
    assert "warning: extra.tex:" in res_strict.output

    # Error: exit 1 even without --strict.
    (repo / ".env").write_text("KEY=val\n", encoding="utf-8")
    res_err = runner.invoke(cli.app, ["repo", "check", str(repo)])
    assert res_err.exit_code == 1
    assert "error: .env:" in res_err.output


def test_cli_repo_check_all_checks_every_project_despite_broken_one(
    config_dir: Path, tmp_path: Path
) -> None:
    good_before = _make_empty_git_repo(tmp_path / "good_a")
    init_layout(good_before)

    broken = tmp_path / "broken_b"
    broken.mkdir()  # not a git repo

    good_after = _make_empty_git_repo(tmp_path / "good_c")
    init_layout(good_after)

    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="a_good", local_path=good_before, overleaf_id="ol_a")
    reg.add_project(name="b_broken", local_path=broken, overleaf_id="ol_b")
    reg.add_project(name="c_good", local_path=good_after, overleaf_id="ol_c")

    res = runner.invoke(cli.app, ["repo", "check", "--all"])
    assert res.exit_code == 1
    assert str(good_before.resolve()) in res.output
    assert str(broken.resolve()) in res.output
    assert str(good_after.resolve()) in res.output
    assert res.output.count("matches the standard layout") == 2
    assert "error:" in res.output


def test_cli_repo_project_flag_subfolder_and_non_repo(
    config_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_empty_git_repo(tmp_path / "custom_main_repo")
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper1", local_path=repo, overleaf_id="ol_1", main_tex="paper.tex")

    # Initialize via -p flag using the project's custom main_tex.
    res_init = runner.invoke(cli.app, ["repo", "init", "-p", "paper1", "--title", "Custom Main"])
    assert res_init.exit_code == 0, res_init.output
    assert (repo / "paper.tex").is_file()
    assert not (repo / "main.tex").exists()

    # Check via -p flag.
    res_check_p = runner.invoke(cli.app, ["repo", "check", "-p", "paper1", "--strict"])
    assert res_check_p.exit_code == 0, res_check_p.output
    assert "matches the standard layout" in res_check_p.output

    # Running from a sub-folder (no path arg) finds the enclosing repo and its custom main_tex.
    subdir = repo / "sections"
    monkeypatch.chdir(subdir)
    res_cwd = runner.invoke(cli.app, ["repo", "check", "--strict"])
    assert res_cwd.exit_code == 0, res_cwd.output
    assert str(repo.resolve()) in res_cwd.output
    assert "matches the standard layout" in res_cwd.output

    # Running against a non-repo fails for both init and check.
    non_repo = tmp_path / "plain_folder"
    non_repo.mkdir()
    res_non_init = runner.invoke(cli.app, ["repo", "init", str(non_repo)])
    assert res_non_init.exit_code == 1
    res_non_check = runner.invoke(cli.app, ["repo", "check", str(non_repo)])
    assert res_non_check.exit_code == 1
    assert "error:" in res_non_check.output


def test_layout_targets_resolution(
    config_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo_a = _make_empty_git_repo(tmp_path / "target_a")
    repo_b = _make_empty_git_repo(tmp_path / "target_b")
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="proj_a", local_path=repo_a, overleaf_id="ol_a", main_tex="draft.tex")
    reg.add_project(name="proj_b", local_path=repo_b, overleaf_id="ol_b", main_tex="main.tex")

    assert cli._layout_targets(None, None, True) == [
        (repo_a.resolve(), "draft.tex"),
        (repo_b.resolve(), "main.tex"),
    ]
    assert cli._layout_targets(None, "proj_a", False) == [(repo_a.resolve(), "draft.tex")]

    nested = repo_a / "sections" / "sub"
    nested.mkdir(parents=True)
    assert cli._layout_targets(nested, None, False) == [(repo_a.resolve(), "draft.tex")]

    unregistered = _make_empty_git_repo(tmp_path / "unregistered")
    monkeypatch.chdir(unregistered)
    assert cli._layout_targets(None, None, False) == [(unregistered.resolve(), "main.tex")]


# ---------------------------------------------------------------------------
# MCP tools through MCP_TOOL_FUNCTIONS
# ---------------------------------------------------------------------------


def test_mcp_init_and_check_repo_layout(config_dir: Path, tmp_path: Path) -> None:
    paper_repo = _make_empty_git_repo(tmp_path / "mcp_paper")
    thesis_repo = _make_empty_git_repo(tmp_path / "mcp_thesis")
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper", local_path=paper_repo, overleaf_id="ol_p", main_tex="paper.tex")
    reg.add_project(name="thesis", local_path=thesis_repo, overleaf_id="ol_t")

    init_tool = MCP_TOOL_FUNCTIONS["init_repo_layout"]
    check_tool = MCP_TOOL_FUNCTIONS["check_repo_layout"]

    # Active project ("paper") before init reports missing main doc.
    before = check_tool()
    assert before["project"] == "paper"
    assert before["ok"] is False
    assert any(f["level"] == "error" and f["path"] == "paper.tex" for f in before["findings"])

    # Init active paper project with custom title.
    init_res = init_tool(title="MCP Paper")
    assert init_res["project"] == "paper"
    assert "paper.tex" in init_res["created"]
    assert "sections/introduction.tex" in init_res["created"]
    assert r"\title{MCP Paper}" in (paper_repo / "paper.tex").read_text(encoding="utf-8")

    after = check_tool()
    assert after == {"project": "paper", "ok": True, "findings": []}

    # Explicit project with kind="thesis".
    thesis_init = init_tool(project="thesis", title="MCP Thesis", kind="thesis")
    assert thesis_init["project"] == "thesis"
    assert "main.tex" in thesis_init["created"]
    assert "chapters/introduction.tex" in thesis_init["created"]
    assert "frontmatter/abstract.tex" in thesis_init["created"]

    thesis_check = check_tool(project="thesis")
    assert thesis_check == {"project": "thesis", "ok": True, "findings": []}

    # Introduce an error and verify check_repo_layout reports ok=False.
    (thesis_repo / "chapters" / "conclusion.tex").unlink()
    broken_check = check_tool(project="thesis")
    assert broken_check["project"] == "thesis"
    assert broken_check["ok"] is False
    assert any(
        f["level"] == "error" and "chapters/conclusion" in f["message"]
        for f in broken_check["findings"]
    )


def test_init_layout_data_materials_skeleton_and_gitignore_log_negations(tmp_path: Path) -> None:
    repo = _make_empty_git_repo(tmp_path / "data_logs")
    created = init_layout(repo)

    assert "others/data/" in created
    assert ".paper_materials/" in created
    assert ".paper_materials/reviews/" in created
    assert (repo / ".paper_materials" / "01_idea_summary.md").is_file()
    assert (repo / ".paper_materials" / "02_experimental_logs").is_dir()
    assert (repo / ".paper_materials" / "03_latex_template").is_dir()
    assert (repo / ".paper_materials" / "reviews").is_dir()

    # Logs in others/ and .paper_materials/ are committed; LaTeX build logs outside are ignored.
    (repo / "main.log").write_text("latex log\n", encoding="utf-8")
    (repo / "sections" / "intro.log").write_text("section log\n", encoding="utf-8")
    (repo / "others" / "train.log").write_text("epoch 1\n", encoding="utf-8")
    (repo / "others" / "data" / "eval.log").write_text("acc 0.99\n", encoding="utf-8")
    (repo / ".paper_materials" / "02_experimental_logs" / "ablation.log").write_text(
        "run ok\n", encoding="utf-8"
    )

    _commit_all(repo, "commit logs in data folders")
    tracked = set(
        subprocess.run(
            ["git", "ls-files"], cwd=repo, check=True, capture_output=True, text=True
        ).stdout.splitlines()
    )
    assert "others/train.log" in tracked
    assert "others/data/eval.log" in tracked
    assert ".paper_materials/02_experimental_logs/ablation.log" in tracked
    assert "main.log" not in tracked
    assert "sections/intro.log" not in tracked
    assert check_layout(repo) == []

    # Symlinked .paper_materials is never modified or followed.
    sym_repo = _make_empty_git_repo(tmp_path / "sym_materials")
    outside_pm = tmp_path / "outside_pm"
    outside_pm.mkdir()
    (sym_repo / ".paper_materials").symlink_to(outside_pm, target_is_directory=True)
    sym_created = init_layout(sym_repo)
    assert ".paper_materials/" not in sym_created
    assert ".paper_materials/reviews/" not in sym_created
    assert list(outside_pm.iterdir()) == []


def test_check_layout_large_file_thresholds_and_lfs_exemption(
    config_dir: Path, tmp_path: Path
) -> None:
    repo = _make_empty_git_repo(tmp_path / "size_checks")
    init_layout(repo)
    mb = 1024 * 1024

    def _sparse(rel: str, size: int) -> None:
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("wb") as fp:
            fp.truncate(size)

    _sparse("others/data/exact_50.bin", 50 * mb)
    _sparse("others/data/over_50.bin", 51 * mb)
    _sparse("others/data/exact_100.dat", 100 * mb)
    _sparse("others/data/over_100.bin", 101 * mb)
    _sparse(".paper_materials/02_experimental_logs/huge.csv", 105 * mb)

    findings = check_layout(repo)
    size_findings = {f.path: f for f in findings if "GitHub limits files" in f.message}
    assert "others/data/exact_50.bin" not in size_findings
    assert size_findings["others/data/over_50.bin"].level == "warning"
    assert size_findings["others/data/exact_100.dat"].level == "warning"
    assert size_findings["others/data/over_100.bin"].level == "error"
    assert size_findings[".paper_materials/02_experimental_logs/huge.csv"].level == "error"

    # Running `lgit repo init-lfs` adds Git LFS rules covering .bin in others/ and .csv in
    # .paper_materials/, clearing those findings while leaving uncovered .dat warned.
    ProjectRegistry(config_dir=config_dir).add_project("size_proj", repo, "ol_size")
    res_lfs = runner.invoke(cli.app, ["repo", "init-lfs", "-p", "size_proj"])
    assert res_lfs.exit_code == 0, res_lfs.output

    after = check_layout(repo)
    after_sizes = {f.path: f for f in after if "GitHub limits files" in f.message}
    assert "others/data/over_50.bin" not in after_sizes
    assert "others/data/over_100.bin" not in after_sizes
    assert ".paper_materials/02_experimental_logs/huge.csv" not in after_sizes
    assert after_sizes["others/data/exact_100.dat"].level == "warning"


def test_check_layout_warns_git_ignored_data_files_except_hidden_and_pycache(
    tmp_path: Path,
) -> None:
    repo = _make_empty_git_repo(tmp_path / "ignored_data")
    init_layout(repo)
    gitignore = repo / ".gitignore"
    gitignore.write_text(
        gitignore.read_text(encoding="utf-8") + "*.tmp\n*.pyc\n",
        encoding="utf-8",
    )

    # Ignored files directly in others/, others/data/, and .paper_materials/ trigger warnings.
    (repo / "others" / "scratch.tmp").write_text("x", encoding="utf-8")
    (repo / "others" / "data" / "dump.tmp").write_text("x", encoding="utf-8")
    (repo / ".paper_materials" / "02_experimental_logs" / "raw.tmp").write_text(
        "x", encoding="utf-8"
    )

    # Hidden sub-folders and __pycache__ inside others/ or .paper_materials/ do NOT warn.
    for rel in (
        "others/.cache/cached.tmp",
        "others/scripts/__pycache__/mod.pyc",
        ".paper_materials/.scratch/note.tmp",
        ".paper_materials/__pycache__/helper.pyc",
    ):
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x", encoding="utf-8")

    findings = check_layout(repo)
    ignored_warnings = [
        f for f in findings if f.message == "ignored by Git, so it never reaches GitHub"
    ]
    assert {(f.level, f.path) for f in ignored_warnings} == {
        ("warning", "others/scratch.tmp"),
        ("warning", "others/data/dump.tmp"),
        ("warning", ".paper_materials/02_experimental_logs/raw.tmp"),
    }


def test_rebuttal_files_are_not_called_loose(sample_git_repo: Path) -> None:
    for name in ("response_to_reviewers.tex", "manuscript_diff.tex", "stray.tex"):
        (sample_git_repo / name).write_text("x", encoding="utf-8")
    warned = str(check_layout(sample_git_repo, "main.tex"))
    assert "stray.tex" in warned and "response_to" not in warned and "manuscript_diff" not in warned
