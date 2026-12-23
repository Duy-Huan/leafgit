"""`lgit issue ...`: the revision tickets of a paper."""

from __future__ import annotations

import contextlib
import sys
from collections.abc import Iterator

import typer
from rich.table import Table
from rich.text import Text

from leafgit.console import Console
from leafgit.issues import STATUSES, TYPES, IssueError, IssueStore
from leafgit.registry import ProjectNotFoundError, ProjectRegistry

issue_app = typer.Typer(help="Revision tickets for reviewer comments.", no_args_is_help=True)
console = Console()
_PROJECT = typer.Option(None, "--project", "-p", help="Target project name.")


@contextlib.contextmanager
def _store(project: str | None) -> Iterator[IssueStore]:
    try:
        proj = ProjectRegistry().get_project(project)
        yield IssueStore(proj.path, proj.main_tex)
    except (IssueError, ProjectNotFoundError, OSError) as exc:
        console.print(f"Error: {exc}", style="red", markup=False, soft_wrap=True)
        raise typer.Exit(code=1) from exc


def _require_person() -> None:
    """Closing a ticket is the author's call: an agent's shell has no terminal to answer on."""
    if not sys.stdin.isatty():
        console.print(
            "[red]Only the author approves or rejects a fix.[/red] Run this in a terminal."
        )
        raise typer.Exit(code=1)


def _say(text: str) -> None:
    console.print(text, markup=False, highlight=False, soft_wrap=True)


@issue_app.command("list")
def list_cmd(
    status: str | None = typer.Option(None, "--status", help="|".join(STATUSES)),
    source: str | None = typer.Option(None, "--source", help="Part of the source."),
    project: str | None = _PROJECT,
) -> None:
    """List the tickets; open conflicts are shown in red."""
    with _store(project) as store:
        found = store.list(status, source)
        table = Table(box=None, pad_edge=False)
        for title in ("ID", "STATUS", "TYPE", "SOURCE", "TARGET", "CONFLICTS"):
            table.add_column(title, overflow="fold")
        for issue in found:
            table.add_row(
                issue.id,
                issue.status,
                issue.type,
                Text(issue.source),
                Text(issue.target),
                Text(", ".join(store.open_conflicts(issue.id)), style="red"),
            )
    console.print(table if found else "No tickets.")


@issue_app.command("new")
def new_cmd(
    source: str = typer.Option(..., "--source", help="e.g. 'Reviewer #2 - Comment 4'"),
    type: str = typer.Option(..., "--type", help="|".join(TYPES)),
    target: str = typer.Option(..., "--target", help="e.g. sections/03_method.tex#L45-L62"),
    request: str = typer.Option("", "--request", help="The comment, word for word."),
    conflicts_with: list[str] = typer.Option([], "--conflicts-with", help="Ticket id."),
    depends_on: list[str] = typer.Option([], "--depends-on", help="Ticket id."),
    project: str | None = _PROJECT,
) -> None:
    """Open a ticket."""
    with _store(project) as store:
        issue = store.create(source, type, target, request, conflicts_with, depends_on)
        _say(f"Created {issue.id} ({issue.status}): {store.path(issue.id)}")


@issue_app.command("show")
def show_cmd(
    issue_id: str = typer.Argument(..., metavar="ID"),
    diff: bool = typer.Option(False, "--diff", help="Also the word diff of its commit."),
    project: str | None = _PROJECT,
) -> None:
    """Print a ticket (edit its file to write the guidance)."""
    with _store(project) as store:
        issue = store.get(issue_id)
        _say(f"{store.path(issue.id)}")
        for key, value in issue.as_dict().items():
            if isinstance(value, list):
                value = ", ".join(value)
            if value:
                _say(f"\n{key}:\n{value}" if "\n" in str(value) else f"{key}: {value}")
        if conflicts := store.open_conflicts(issue.id):
            console.print(
                f"Conflicts with {', '.join(conflicts)}: write the guidance first.", style="red"
            )
        if diff:
            # Source files may hold terminal escape sequences.
            _say("\n" + "".join(c for c in store.diff(issue.id) if c.isprintable() or c in "\n\t"))


@issue_app.command("approve")
def approve_cmd(
    issue_id: str = typer.Argument(..., metavar="ID"), project: str | None = _PROJECT
) -> None:
    """Accept a fix: the ticket is resolved (asks in a terminal)."""
    _require_person()
    with _store(project) as store:
        store.approve(issue_id)
    _say(f"{issue_id} is resolved.")


@issue_app.command("reject")
def reject_cmd(
    issue_id: str = typer.Argument(..., metavar="ID"),
    note: str = typer.Option(..., "--note", help="What still has to change."),
    project: str | None = _PROJECT,
) -> None:
    """Send a fix back: the ticket opens again (asks in a terminal)."""
    _require_person()
    with _store(project) as store:
        issue = store.reject(issue_id, note)
    _say(f"{issue_id} is {issue.status} again.")


@issue_app.command("export-rebuttal")
def export_rebuttal_cmd(
    with_latexdiff: str | None = typer.Option(
        None, "--with-latexdiff", metavar="COMMIT", help="Also mark the changes since COMMIT."
    ),
    project: str | None = _PROJECT,
) -> None:
    """Write response_to_reviewers.tex from the resolved tickets."""
    with _store(project) as store:
        _say(f"Wrote {store.export_rebuttal(with_latexdiff)}")
        if with_latexdiff:
            _say(f"Wrote {store.repo / 'manuscript_diff.tex'}")
