"""`lgit version`: versions of a paper as tags shared with GitHub."""

from __future__ import annotations

import sys

import typer

from leafgit import versions
from leafgit.console import Console
from leafgit.event_bus import EventBus, SyncEvent
from leafgit.git_ops import GitError
from leafgit.github_repo import GitHubError
from leafgit.registry import ProjectConfig, ProjectRegistry, RegistryError

versions_app = typer.Typer(help="Versions of the paper (tags shared with GitHub).")
console = Console()
_PROJECT = typer.Option(None, "--project", "-p", help="Target project name.")
_ERRORS = (versions.VersionError, GitError, GitHubError, RegistryError, ValueError, OSError)


def _say(text: str) -> None:
    console.print(text, markup=False, soft_wrap=True)


def _fail(exc: Exception) -> typer.Exit:
    _say(f"Error: {exc}")
    return typer.Exit(code=1)


def _paper(name: str | None) -> ProjectConfig:
    try:
        return ProjectRegistry().get_project(name)
    except RegistryError as exc:
        raise _fail(exc) from exc


def _confirm(question: str) -> None:
    """Rewriting files and publishing are the author's decision, never an agent's."""
    if not sys.stdin.isatty():
        _say("Only the author may do this: run it in a terminal.")
        raise typer.Exit(code=1)
    if not typer.confirm(question, default=False):
        raise typer.Exit(code=1)


def _done(paper: ProjectConfig, message: str) -> None:
    event = SyncEvent(event_type="version", project=paper.name, message=message, payload={})
    EventBus().publish_sync(event)
    _say(message)


@versions_app.command("list")
def list_cmd(project: str | None = _PROJECT) -> None:
    """The versions, newest first, and whether GitHub has them."""
    paper = _paper(project)
    try:
        found = versions.listing(paper.path)
    except _ERRORS as exc:
        raise _fail(exc) from exc
    if not found:
        _say("No versions yet: lgit version create v1.0")
    for item in found:
        _say(f"{item['name']}  {item['date'][:10]}  [{item['state']}]  {item['message']}")


@versions_app.command("fetch")
def fetch_cmd(project: str | None = _PROJECT) -> None:
    """Take the versions GitHub has; a local one is never replaced."""
    paper = _paper(project)
    try:
        versions.fetch(paper.path)
    except _ERRORS as exc:
        raise _fail(exc) from exc
    _say("Fetched the versions from GitHub.")


@versions_app.command("create")
def create_cmd(
    name: str = typer.Argument(..., help="E.g. v1.0 or submitted-ieee."),
    message: str = typer.Option("", "--message", "-m", help="What this version is."),
    release: bool = typer.Option(False, "--release", help="Also make a GitHub Release."),
    project: str | None = _PROJECT,
) -> None:
    """Commit, tag and share with GitHub."""
    paper = _paper(project)
    if release:
        _confirm(f"Publish version '{name}' as a GitHub Release?")
    try:
        done = versions.create(paper, name, message)
        _done(paper, f"Created version {name}" + (" and pushed it." if done["pushed"] else "."))
        if done["error"]:
            _say(f"It stayed here, the push failed: {done['error']}")
        if done["tracked_pdfs"]:
            _say(
                f"The compiled PDF is tracked by Git and goes to GitHub: "
                f"{', '.join(done['tracked_pdfs'])} (git rm --cached to stop)."
            )
        if release:
            _say(versions.release(paper, name))
    except _ERRORS as exc:
        raise _fail(exc) from exc


@versions_app.command("release")
def release_cmd(name: str, project: str | None = _PROJECT) -> None:
    """A GitHub Release with <project>-leafgit.zip and <project>-overleaf.zip."""
    paper = _paper(project)
    _confirm(f"Publish version '{name}' as a GitHub Release?")
    try:
        _say(versions.release(paper, name))
    except _ERRORS as exc:
        raise _fail(exc) from exc


@versions_app.command("restore")
def restore_cmd(name: str, project: str | None = _PROJECT) -> None:
    """Go back to a version's files, as a new commit."""
    paper = _paper(project)
    try:
        found = versions.changes(paper.path, name)
        for item in found:
            _say(f"  {item['change']}: {item['path']}")
        if found:
            _confirm(f"Make the files as in '{name}'?")
        versions.restore(paper.path, name)
    except _ERRORS as exc:
        raise _fail(exc) from exc
    _done(paper, f"The files are as in {name}, in a new commit. Sync or push when ready.")
