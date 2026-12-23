"""`lgit account`: GitHub as the LeafGit account."""

from __future__ import annotations

import sys

import typer

from leafgit import account
from leafgit.console import Console
from leafgit.git_ops import GitError
from leafgit.github_repo import GitHubError
from leafgit.registry import RegistryError, get_default_config_dir

account_app = typer.Typer(help="GitHub as your LeafGit account (a private repository).")
console = Console()
_ERRORS = (GitError, GitHubError, RegistryError, ValueError, OSError)
_WHAT = (
    "It keeps your list of papers (name and GitHub repository) and your own templates. "
    "No cookie, token or path."
)


def _say(text: str) -> None:
    console.print(text, markup=False, soft_wrap=True)


def _fail(exc: Exception) -> typer.Exit:
    _say(f"Error: {exc}")
    return typer.Exit(code=1)


@account_app.command("status")
def status_cmd() -> None:
    """Which account repository this computer uses."""
    repo = account.linked(get_default_config_dir())
    _say(f"Account: {repo}" if repo else "No account yet: lgit account setup")


@account_app.command("setup")
def setup_cmd() -> None:
    """Create (or use) your private `leafgit-config` repository."""
    if not sys.stdin.isatty():
        _say("Only the author may do this: run it in a terminal.")
        raise typer.Exit(code=1)
    _say(_WHAT)
    question = f"Use the private repository <you>/{account.REPOSITORY}, creating it if needed?"
    if not typer.confirm(question, default=False):
        raise typer.Exit(code=1)
    try:
        repo = account.setup(get_default_config_dir())
    except _ERRORS as exc:
        raise _fail(exc) from exc
    _say(f"Account ready: {repo}. Now: lgit account sync")


@account_app.command("sync")
def sync_cmd() -> None:
    """Share this computer's papers and templates, and take the others'."""
    try:
        done = account.sync(get_default_config_dir())
    except _ERRORS as exc:
        raise _fail(exc) from exc
    _say(f"Synced with {done['repo']}.")
    away = [p for p in done["projects"] if not p["here"]]
    if away:
        _say("Papers not on this computer:")
        for item in away:
            name, slug = item["name"], item["github"]
            _say(f"  {name}: lgit new {name} --github {slug}")
    labels = {
        "received": "Templates received",
        "sent": "Templates shared",
        "differ": "Templates that differ (each computer keeps its own)",
        "left_out": "Templates left out (links or too large)",
    }
    for key, label in labels.items():
        if done["templates"][key]:
            _say(f"{label}: {', '.join(done['templates'][key])}")


@account_app.command("off")
def off_cmd() -> None:
    """Stop using the account on this computer; GitHub keeps the repository."""
    account.forget(get_default_config_dir())
    _say("This computer no longer uses the account.")
