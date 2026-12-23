"""`lgit vscode`: install, check and remove the VS Code that the Web IDE embeds."""

from __future__ import annotations

import sys

import typer

from leafgit import vscode_server
from leafgit.console import Console

vscode_app = typer.Typer(help="VS Code inside the Web IDE (code-server).", no_args_is_help=True)
console = Console()


def _confirm(question: str) -> None:
    """Only a person decides to download or delete: an agent's shell has no terminal."""
    if not sys.stdin.isatty():
        console.print("[red]Run this yourself in a terminal: it asks you to confirm.[/red]")
        raise typer.Exit(code=1)
    typer.confirm(question, abort=True)


def _fail(exc: Exception) -> typer.Exit:
    console.print(f"Error: {exc}", style="red", markup=False)
    return typer.Exit(code=1)


@vscode_app.command("install")
def install() -> None:
    """Download code-server and LaTeX Workshop (pinned and checksummed)."""
    state = vscode_server.status()
    if state["installed"] and not state["outdated"]:
        console.print("VS Code is already installed.")
        return
    console.print(
        f"This downloads code-server {vscode_server.CODE_SERVER_VERSION} (about 260 MB, from "
        f"github.com/coder/code-server, MIT) and {vscode_server.EXTENSION_ID} "
        f"{vscode_server.EXTENSION_VERSION} (from open-vsx.org) into {state['path']}."
    )
    _confirm("Download and install?")
    console.print("Downloading and checking...")
    try:
        vscode_server.install()
    except (vscode_server.VSCodeError, OSError) as exc:
        raise _fail(exc) from exc
    console.print("[green]Installed.[/green] Open the VS Code tab of the Web IDE.")


@vscode_app.command("status")
def status() -> None:
    """Whether VS Code is installed and running."""
    state = vscode_server.status()
    if not state["installed"]:
        console.print(f"Not installed. Run: {state['command']}")
        return
    versions = state["versions"]
    console.print(
        f"Installed: code-server {versions['code_server']}, "
        f"LaTeX Workshop {versions['latex_workshop']}"
    )
    console.print(f"Folder: {state['path']}", markup=False)
    console.print("Running" if state["running"] else "Not running")
    if state["outdated"]:
        console.print(f"A newer version is pinned. Run: {state['command']}")


@vscode_app.command("remove")
def remove() -> None:
    """Delete code-server, its extensions and its settings."""
    _confirm(f"Delete VS Code, its extensions and settings ({vscode_server.base_dir()})?")
    try:
        removed = vscode_server.remove()
    except OSError as exc:
        raise _fail(exc) from exc
    console.print("Removed." if removed else "Nothing to remove.")
