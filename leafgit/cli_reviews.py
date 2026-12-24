"""`lgit review ...`: the reviewers' comments, how they are answered, and the letter."""

from __future__ import annotations

import contextlib
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import typer

from leafgit.console import Console
from leafgit.registry import ProjectConfig, ProjectNotFoundError, ProjectRegistry
from leafgit.reviews_manager import ReviewsManager

review_app = typer.Typer(
    help="Answer the reviewers: their comments, the direction you agree to, the letter.",
    no_args_is_help=True,
)
console = Console()
_PROJECT = typer.Option(None, "--project", "-p", help="Target project name.")
_FILE = typer.Argument(..., help="A review, as `lgit review list` names it.")
WAYS = {
    "revise": "text_edit",
    "figure": "figure_table",
    "experiment": "experiment_needed",
    "rebut": "rebuttal_only",
}


STATES = {
    "": "",
    "open": "",
    "done": "✓ done, checked",
    "fixed": "✓ answered, not checked yet",
    "worktree": "changed in a worktree, not merged yet",
    "resolved": "✓ resolved by you",
    "closed": "closed by you",
}


def _say(text: str, style: str = "") -> None:
    console.print(text, style=style, markup=False, highlight=False, soft_wrap=True)


@contextlib.contextmanager
def _reviews(project: str | None) -> Iterator[tuple[ProjectConfig, ReviewsManager]]:
    """The project and its reviews; every expected error becomes one line."""
    try:
        proj = ProjectRegistry().get_project(project)
        yield proj, ReviewsManager(proj.path)
    except (ValueError, KeyError, ProjectNotFoundError, OSError) as exc:
        _say(f"Error: {exc.args[0] if isinstance(exc, KeyError) else exc}", "red")
        raise typer.Exit(code=1) from exc


@review_app.command("import")
def review_import_cmd(
    src_path: Path = typer.Argument(..., help="Markdown file with reviewer comments."),
    name: str | None = typer.Option(None, "--name", "-n", help="Target filename in reviews/."),
    project: str | None = _PROJECT,
) -> None:
    """Import a review (journal, conference or an AI reviewer) into .paper_materials/reviews/."""
    with _reviews(project) as (_, reviews):
        content = src_path.expanduser().resolve().read_text(encoding="utf-8", errors="replace")
        saved = reviews.save_review(name or src_path.name, content)
    _say(f"Imported review -> {saved['rel_path']}", "green")


@review_app.command("list")
def review_list_cmd(project: str | None = _PROJECT) -> None:
    """List the stored reviews."""
    with _reviews(project) as (_, reviews):
        items = reviews.list_reviews()
    if not items:
        _say("No review rounds stored in .paper_materials/reviews/.")
        return
    for item in items:
        state = "read into comments" if item["has_matrix"] else "not read into comments yet"
        _say(f"{item['name']}  {state}")


def _show(row: dict[str, Any], state: str = "") -> None:
    from leafgit.review_check import needs_approval

    way = next((k for k, v in WAYS.items() if v == row.get("action_type")), "not read yet")
    agreed = "waits for you" if needs_approval(row) else "agreed" if row.get("approved") else ""
    words = [str(row.get("item_id", "")), str(row.get("severity", "")), way, agreed, STATES[state]]
    _say("  ".join(word for word in words if word), "yellow" if agreed == "waits for you" else "")
    _say(f"  Reviewer: {' '.join(str(row.get('reviewer_comment', '')).split())}", "dim")
    for label, key in (("Worry", "concern"), ("Plan", "response_plan"), ("You", "author_note")):
        if row.get(key):
            _say(f"  {label}: {row[key]}")
    for label, key in (("Same root", "related"), ("Against", "conflicts_with")):
        if row.get(key):
            _say(f"  {label}: {', '.join(row[key])}")


@review_app.command("plan")
def review_plan_cmd(review_file: str = _FILE, project: str | None = _PROJECT) -> None:
    """Show each comment, the worry behind it and how the agent would answer it."""
    from leafgit.review_check import needs_approval

    with _reviews(project) as (_, reviews):
        if not reviews.get_matrix(review_file):
            reviews.parse_review_markdown(review_file)
        rows, states = reviews.get_matrix(review_file), reviews.states(review_file)
    for row in rows:
        _show(row, states[str(row.get("item_id", ""))]["state"])
    unread = sum("concern" in row and not row.get("action_type") for row in rows)
    if unread:
        _say(f"{unread} comment(s) not read yet: ask your agent with /leafgit-revise.")
    if waiting := sum(map(needs_approval, rows)):
        _say(f"{waiting} wait for you: `lgit review approve {review_file}`.", "yellow")


@review_app.command("approve")
def review_approve_cmd(
    review_file: str = _FILE,
    items: list[str] = typer.Argument(None, help="Only these comments, e.g. R1-C2; else all."),
    way: str | None = typer.Option(None, "--as", help=f"Another way: {', '.join(WAYS)}."),
    note: str = typer.Option("", "--note", "-n", help="What the agent should mind."),
    undo: bool = typer.Option(False, "--undo", help="Take back that you agreed."),
    project: str | None = _PROJECT,
) -> None:
    """Agree with how comments are to be answered, or choose another way."""
    from leafgit.review_check import needs_approval

    _need_author("agrees to a direction")
    with _reviews(project) as (_, reviews):
        if way is not None and way not in WAYS:
            raise ValueError(f"No such way: {way}. Use {', '.join(WAYS)}.")
        if (way or note or undo) and not items:
            raise ValueError("Name the comments that --as, --note or --undo is for.")
        rows = reviews.get_matrix(review_file)
        chosen = [r for r in rows if (r.get("item_id") in items if items else needs_approval(r))]
        if not chosen:
            _say("Nothing waits for you here.")
            return
        for row in chosen:
            _show(row)
        question = "Take back your agreement?" if undo else f"Agree with these {len(chosen)}?"
        typer.confirm(question, abort=True)
        done = reviews.approve(review_file, items or None, note, WAYS[way] if way else None, undo)
    _say(f"{len(done)} {'open again' if undo else 'agreed'}.", "green")


def _need_author(what: str) -> None:
    if not sys.stdin.isatty():
        _say(f"Only the author {what}. Run this in a terminal.", "red")
        raise typer.Exit(code=1)


@review_app.command("resolve")
def review_resolve_cmd(
    review_file: str = _FILE,
    items: list[str] = typer.Argument(None, help="Only these comments, e.g. R1-C2; else all."),
    undo: bool = typer.Option(False, "--undo", help="Open them again."),
    project: str | None = _PROJECT,
) -> None:
    """Say that comments are done. They stay in the letter."""
    _end(review_file, items, "resolved", "", undo, project)


@review_app.command("close")
def review_close_cmd(
    review_file: str = _FILE,
    items: list[str] = typer.Argument(None, help="Only these comments, e.g. R1-C2; else all."),
    reason: str = typer.Option("", "--reason", "-r", help="Why, for yourself and the agent."),
    undo: bool = typer.Option(False, "--undo", help="Open them again."),
    project: str | None = _PROJECT,
) -> None:
    """Close comments that you do not answer. The letter leaves them out."""
    _end(review_file, items, "closed", reason, undo, project)


def _end(
    review_file: str, items: list[str], how: str, reason: str, undo: bool, project: str | None
) -> None:
    _need_author("ends a comment")
    with _reviews(project) as (_, reviews):
        what = ", ".join(items) if items else f"every comment of {review_file}"
        typer.confirm(f"{'Open again' if undo else f'Mark as {how}'}: {what}?", abort=True)
        done = reviews.close(review_file, items or None, how, reason, undo)
    _say(f"{len(done)} {'open again' if undo else how}.", "green")


@review_app.command("delete")
def review_delete_cmd(
    review_file: str = _FILE,
    items: list[str] = typer.Argument(None, help="Only these comments; else the whole review."),
    undo: bool = typer.Option(False, "--undo", help="Put deleted comments back."),
    project: str | None = _PROJECT,
) -> None:
    """Delete comments, or a whole review (it is moved to .paper_materials/reviews/trash/)."""
    _need_author("deletes a comment or a review")
    with _reviews(project) as (_, reviews):
        if undo and not items:
            raise ValueError("Name the comments to put back.")
        what = ", ".join(items) if items else review_file
        typer.confirm(f"{'Put back' if undo else 'Delete'} {what}?", abort=True)
        if items:
            done = reviews.delete_items(review_file, items, undo)
            _say(f"{len(done)} {'put back' if undo else 'deleted'}.", "green")
        else:
            _say(f"Moved to {reviews.delete_review(review_file)}", "green")


@review_app.command("check")
def review_check_cmd(
    files: list[str] = typer.Argument(None, help="Only these reviews; else all."),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output for agents."),
    project: str | None = _PROJECT,
) -> None:
    """Check that every comment is answered and that the answers are true (exit code 1: not yet)."""
    from leafgit.claim_check import CHECK_SECONDS
    from leafgit.review_check import check_reviews

    with _reviews(project) as (_, reviews):
        found = check_reviews(reviews, files or None, seconds=CHECK_SECONDS)
    if as_json:
        typer.echo(json.dumps(found, ensure_ascii=False))
    else:
        for one in found["problems"]:
            _say(f"{one['item_id'] or 'Citations'} {one['problem']}: {one['detail']}", "red")
        for one in found["look_at"]:
            _say(f"{one['item_id']}: {one['detail']}", "yellow")
        _say(f"{found['answered']} of {found['items']} comment(s) answered.")
    if found["problems"]:
        raise typer.Exit(code=1)


@review_app.command("letter")
def review_letter_cmd(
    files: list[str] = typer.Argument(None, help="Only these reviews; else all."),
    pdf: bool = typer.Option(False, "--pdf", help="Compile it, too."),
    project: str | None = _PROJECT,
) -> None:
    """Write the letter to the reviewers; what is still open is marked in it."""
    with _reviews(project) as (proj, reviews):
        made = reviews.export_rebuttal_letter(
            files or None, compile_pdf=pdf, main_tex=proj.main_tex
        )
    _say(f"Written: {made['markdown_path']}, {made['standalone_tex_path']}", "green")
    if made["pdf_path"]:
        _say(f"PDF: {made['pdf_path']}", "green")
    elif pdf:
        _say(f"The PDF could not be made: {'; '.join(made['compile_errors'][:3])}", "red")
    if made["open"]:
        _say(f"A draft: {made['open']} point(s) still open. See `lgit review check`.", "yellow")
