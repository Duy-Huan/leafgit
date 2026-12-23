"""What the command line prints keeps its square brackets (MN10)."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from rich.table import Table
from typer.testing import CliRunner

from leafgit.cli import app
from leafgit.console import Console
from leafgit.skills_manager import load_core_skills

runner = CliRunner()


def shown(value: object, **options: object) -> str:
    out = io.StringIO()
    Console(file=out, width=200).print(value, **options)  # type: ignore[arg-type]
    return out.getvalue().rstrip("\n")


def test_only_leafgits_styles_are_styles() -> None:
    assert shown("[bold green]Saved[/bold green] [dim]now[/dim]") == "Saved now"
    for text in (
        "main.tex:4 [smith2020]",
        r"\begin{figure}[t] \includegraphics[width=\linewidth]{a} \[a+b\] \\[2pt]",
        r"[/ref] [b] [/] [link=x] :key: C:\new[one]",
    ):
        assert shown(text) == text
        assert shown(f"[red]{text}[/red]!") == f"{text}!"
        assert shown(text, markup=False) == text
    table = Table("Title")
    table.add_row("[Invited] A talk")
    assert "[Invited] A talk" in shown(table)
    out = io.StringIO()
    colour = Console(file=out, force_terminal=True, color_system="standard")
    colour.print(r"[red]a[t]\[/red]b", highlight=False)
    assert out.getvalue() == "\x1b[31ma[t]\\\x1b[0mb\n"


@pytest.mark.parametrize("path", sorted(Path("leafgit").glob("cli*.py")), ids=lambda p: p.stem)
def test_every_command_prints_through_it(path: Path) -> None:
    assert "from rich.console import" not in path.read_text(encoding="utf-8")


def test_a_skill_is_printed_as_it_is(config_dir: Path, sample_git_repo: Path) -> None:
    assert runner.invoke(app, ["project", "add", "p", str(sample_git_repo)]).exit_code == 0
    for name, skill in load_core_skills().items():
        printed = runner.invoke(app, ["skills", "show", name, "-p", "p"]).output
        assert skill.content.strip() in printed, name
