"""`lgit template`: your own paper templates."""

from __future__ import annotations

import sys
from pathlib import Path

import typer

from leafgit import template_store
from leafgit.console import Console
from leafgit.overleaf_wrapper import OverleafError
from leafgit.registry import get_default_config_dir
from leafgit.scaffold import ScaffoldError, list_templates
from leafgit.zip_import import ZipImportError

templates_app = typer.Typer(help="Paper templates for `lgit new`.")
console = Console()
GALLERY = "https://www.overleaf.com/latex/templates"
_ERRORS = (ScaffoldError, ZipImportError, OverleafError, OSError)


def _say(text: str) -> None:
    console.print(text, markup=False, soft_wrap=True)


def _fail(exc: Exception | str) -> typer.Exit:
    _say(f"Error: {exc}")
    return typer.Exit(code=1)


@templates_app.command("list")
def list_cmd() -> None:
    """The built-in templates and yours."""
    for item in list_templates(get_default_config_dir()):
        _say(f"{item['name']} ({', '.join([item['source'], *item.get('tags', [])])})")
    _say(f"More in the Overleaf Gallery: {GALLERY}")


@templates_app.command("add")
def add_cmd(
    name: str = typer.Argument(..., help="Name of your template."),
    from_zip: Path | None = typer.Option(None, "--from-zip", help="A template ZIP file."),
    from_overleaf: str | None = typer.Option(
        None, "--from-overleaf", help="An Overleaf project of yours (its ID)."
    ),
) -> None:
    """Keep a ZIP or an Overleaf project as your own template."""
    try:
        done = template_store.add_template(
            get_default_config_dir(),
            name,
            from_zip.expanduser() if from_zip else None,
            from_overleaf,
        )
    except _ERRORS as exc:
        raise _fail(exc) from exc
    _say(f"Added the template '{name}'.")
    if done["skipped"]:
        _say(f"Left out: {', '.join(done['skipped'])}")


@templates_app.command("remove")
def remove_cmd(name: str = typer.Argument(..., help="One of your own templates.")) -> None:
    """Delete one of your own templates (asks first)."""
    if not sys.stdin.isatty():
        raise _fail("Only the author may do this: run it in a terminal.")
    if not typer.confirm(f"Delete your template '{name}'?", default=False):
        raise typer.Exit(code=1)
    try:
        template_store.remove_template(get_default_config_dir(), name)
    except _ERRORS as exc:
        raise _fail(exc) from exc
    _say(f"Removed the template '{name}'.")
