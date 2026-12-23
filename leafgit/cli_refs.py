"""`lgit ref ...`: the PDFs of the references, kept in `.ref/` on this computer."""

from __future__ import annotations

import contextlib
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

import typer
from rich.console import Console
from rich.table import Table
from rich.text import Text

from leafgit import file_locks
from leafgit.registry import ProjectConfig, ProjectNotFoundError, ProjectRegistry

if TYPE_CHECKING:
    from leafgit.ref_sync import Step

ref_app = typer.Typer(
    help="PDFs of the references: add, fetch again, match with NotebookLM.", no_args_is_help=True
)
console = Console()
_PROJECT = typer.Option(None, "--project", "-p", help="Target project name.")
_BIB = typer.Option("refs.bib", "--bib", "-b", help="Relative path to the .bib file.")


def _say(text: str, style: str = "") -> None:
    console.print(text, style=style, markup=False, highlight=False, soft_wrap=True)


@contextlib.contextmanager
def _paper(project: str | None, bib_file: str) -> Iterator[tuple[ProjectConfig, Path]]:
    """The project and its .bib; every expected error becomes one line."""
    try:
        proj = ProjectRegistry().get_project(project)
        root = proj.path.resolve()
        bib_path = (root / bib_file).resolve()
        if not bib_path.is_relative_to(root) or not bib_path.is_file():
            raise ValueError(f"no such file: {bib_file}")
        yield proj, bib_path
    except (ValueError, ProjectNotFoundError, OSError) as exc:
        _say(f"Error: {exc}", "red")
        raise typer.Exit(code=1) from exc


def _steps(steps: Iterator[Step]) -> int:
    """Print what happened to each paper; the number of failures."""
    failed = 0
    for step in steps:
        failed += step.status == "failed"
        style = {"failed": "red", "manual": "yellow"}.get(step.status, "green")
        words = (f"{step.status:<9}", step.citekey, step.detail, step.link)
        _say("  ".join(word for word in words if word), style)
    return failed


def _file(proj: ProjectConfig, bib_path: Path, path: Path, yes: bool, waiting: bool) -> bool:
    """Draft one PDF, show the proposal and file it once accepted."""
    from leafgit.refs import RefError, RefStore

    store = RefStore(proj.path)
    try:
        draft = store.draft(path, bib_path, from_folder=waiting)
        for warning in draft.warnings:
            _say(f"{path.name}: {warning}", "yellow")
        if draft.is_duplicate:
            return False
        key = draft.suggested_citekey
        if draft.kind == "new":
            _say(f"{path.name}: a new reference\n{draft.raw_bibtex}")
        else:
            _say(f"{path.name}: the PDF of '{key}'")
        person = sys.stdin.isatty()
        if draft.kind != "attach" and not yes:
            if not person:
                _say("Not filed: run this in a terminal, or pass --yes to accept.", "yellow")
                return False
            if not typer.confirm(f"File it as '{key}'?", default=True):
                return False
        if draft.kind == "new" and not person:
            file_locks.refuse_if_locked(proj, bib_path.relative_to(proj.path.resolve()).as_posix())
        item = store.commit(
            draft.temp_id,
            bib_path,
            key,
            draft.raw_bibtex if draft.kind == "new" else "",
            added_by="author" if person else "agent",
        )
    except (RefError, file_locks.FileLockError) as exc:
        _say(f"{path.name}: {exc}", "red")
        return False
    _say(f"Filed as {item.pdf_path}", "green")
    return True


def _upload(proj: ProjectConfig, bib_path: Path) -> int:
    from leafgit import ref_sync
    from leafgit.notebooklm_bridge import NotebookLMBridge

    if not NotebookLMBridge(proj.path).status()["bound"]:
        return 0
    return _steps(ref_sync.sync(proj.path, bib_path))


@ref_app.command("add")
def add_cmd(
    files: list[Path] = typer.Argument(..., help="PDF files, for example from IEEE Xplore."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Accept every proposal."),
    no_sync: bool = typer.Option(False, "--no-sync", help="Do not upload to NotebookLM."),
    bib_file: str = _BIB,
    project: str | None = _PROJECT,
) -> None:
    """Add PDFs by hand: each is matched with the .bib, or proposed as a new entry."""
    with _paper(project, bib_file) as (proj, bib_path):
        filed = [_file(proj, bib_path, path, yes, waiting=False) for path in files]
        failed = _upload(proj, bib_path) if any(filed) and not no_sync else 0
    if failed or not all(filed):
        raise typer.Exit(code=1)


@ref_app.command("scan")
def scan_cmd(
    yes: bool = typer.Option(False, "--yes", "-y", help="Accept every proposal."),
    no_sync: bool = typer.Option(False, "--no-sync", help="Do not upload to NotebookLM."),
    bib_file: str = _BIB,
    project: str | None = _PROJECT,
) -> None:
    """File the PDFs you copied into `.ref/inbox/`."""
    from leafgit.refs import RefStore

    with _paper(project, bib_file) as (proj, bib_path):
        store = RefStore(proj.path)
        store.ensure()
        waiting = store.waiting()
        if not waiting:
            _say(f"No new PDF in {store.inbox}")
        filed = [_file(proj, bib_path, path, yes, waiting=True) for path in waiting]
        failed = _upload(proj, bib_path) if any(filed) and not no_sync else 0
    if failed or not all(filed):
        raise typer.Exit(code=1)


@ref_app.command("list")
def list_cmd(
    status: str | None = typer.Option(
        None, "--status", help="synced|pending-sync|remote-only|no-pdf"
    ),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output for agents."),
    bib_file: str = _BIB,
    project: str | None = _PROJECT,
) -> None:
    """Every reference with its PDF and its NotebookLM source."""
    from leafgit import ref_sync

    with _paper(project, bib_file) as (proj, bib_path):
        if status not in (None, *ref_sync.STATUSES):
            raise ValueError(f"--status is one of {', '.join(ref_sync.STATUSES)}")
        data = ref_sync.overview(proj.path, bib_path)
    rows = [row for row in data["refs"] if status in (None, row["status"])]
    if as_json:
        typer.echo(json.dumps({**data, "refs": rows}, ensure_ascii=False))
        return
    table = Table(box=None, pad_edge=False)
    for title in ("KEY", "STATUS", "YEAR", "TITLE"):
        table.add_column(title, overflow="fold")
    for row in rows:
        table.add_row(Text(row["citekey"]), row["status"], Text(row["year"]), Text(row["title"]))
    console.print(table if rows else "No references.")
    _say(", ".join(f"{count} {name}" for name, count in data["counts"].items()))


@ref_app.command("ask")
def ask_cmd(
    keys: list[str] = typer.Argument(..., help="Citation keys, up to 12."),
    question: str = typer.Option("", "--question", "-q", help="Empty: what each paper is about."),
    verify: bool = typer.Option(False, "--verify", help="Quote the PDFs here word for word."),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output for agents."),
    bib_file: str = _BIB,
    project: str | None = _PROJECT,
) -> None:
    """Ask NotebookLM about these papers; the PDFs here answer when it cannot."""
    from leafgit.ref_query import RefQuery

    with _paper(project, bib_file) as (proj, bib_path):
        found = RefQuery(proj.path, bib_path).ask(keys, question, "verify" if verify else "auto")
    if as_json:
        typer.echo(json.dumps(found.compact(), ensure_ascii=False))
        return
    if found.degraded:
        _say(f"NotebookLM did not answer: {found.degraded}", "yellow")
    if found.answer:
        _say(found.answer)
    for key, card in found.cards.items():
        _say(f"[{key}] {card.summary}")
    for passage in found.passages:
        where = f"p. {passage.page}" if passage.page else "abstract"
        _say(f"[{passage.citekey}, {where}] {passage.text}")
    for key, why in found.missing.items():
        _say(f"{key}: {why}", "yellow")


@ref_app.command("pull")
def pull_cmd(
    keys: list[str] = typer.Argument(None, help="Only these citation keys."),
    bib_file: str = _BIB,
    project: str | None = _PROJECT,
) -> None:
    """Fetch the open-access PDFs this computer lacks; the others are listed with their link."""
    from leafgit import ref_sync

    with _paper(project, bib_file) as (proj, bib_path):
        rows = {row["citekey"]: row for row in ref_sync.overview(proj.path, bib_path)["refs"]}
        if unknown := [key for key in keys or [] if key not in rows]:
            raise ValueError(f"not in {bib_file}: {', '.join(unknown)}")
        if all(rows[key]["has_pdf"] for key in keys or rows):
            _say("Every PDF is here already.")
        _steps(ref_sync.pull(proj.path, bib_path, keys=keys or None))


@ref_app.command("sync")
def sync_cmd(
    ids_only: bool = typer.Option(False, "--ids-only", help="Match the sources, upload nothing."),
    bib_file: str = _BIB,
    project: str | None = _PROJECT,
) -> None:
    """Match NotebookLM sources with the .bib and upload the PDFs the notebook lacks."""
    from leafgit import ref_sync
    from leafgit.notebooklm_bridge import NO_NOTEBOOK, NotebookLMBridge

    with _paper(project, bib_file) as (proj, bib_path):
        if not NotebookLMBridge(proj.path).status()["bound"]:
            raise ValueError(NO_NOTEBOOK)
        failed = _steps(ref_sync.sync(proj.path, bib_path, upload=not ids_only))
        counts = ref_sync.overview(proj.path, bib_path)["counts"]
    _say(", ".join(f"{count} {name}" for name, count in counts.items()))
    if failed:
        raise typer.Exit(code=1)


@ref_app.command("remove")
def remove_cmd(
    key: str = typer.Argument(..., help="Citation key of the PDF."),
    project: str | None = _PROJECT,
) -> None:
    """Delete a PDF from this computer. The .bib and NotebookLM keep the paper."""
    from leafgit.refs import RefStore

    if not sys.stdin.isatty():
        _say("Only the author deletes a PDF. Run this in a terminal.", "red")
        raise typer.Exit(code=1)
    try:
        store = RefStore(ProjectRegistry().get_project(project).path)
        typer.confirm(f"Delete the PDF of '{key}' from this computer?", abort=True)
        store.remove(key)
    except (ValueError, ProjectNotFoundError, OSError) as exc:
        _say(f"Error: {exc}", "red")
        raise typer.Exit(code=1) from exc
    _say(f"Deleted the PDF of '{key}'.")
