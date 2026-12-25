"""`lgit worktree`: manage local Git worktrees for the active paper."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import typer
from rich.table import Table

from leafgit.console import Console
from leafgit.worktree_lifecycle import WorkspacePinRegistry, cleanup_worktree
from leafgit.worktree_manager import (
    WorktreeError,
    create_worktree,
    worktree_status_summary,
)
from leafgit.worktree_registry import WorktreeRegistry, WorktreeRegistryError


def build_worktree_app(
    active_project: Callable[[], Any],
    console: Console,
) -> typer.Typer:
    wt_app = typer.Typer(help="Manage local Git worktrees (.leafgit/worktrees/) for AI sandboxing.")

    @wt_app.command("list")
    def list_cmd() -> None:
        """List local worktrees for the active paper."""
        proj = active_project()
        try:
            summary = worktree_status_summary(proj.path)
        except WorktreeError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(code=1) from exc
        table = Table(title=f"Worktrees ({proj.name} · base: {summary['main_branch']})")
        table.add_column("ID")
        table.add_column("Name")
        table.add_column("Branch")
        table.add_column("Diff")
        table.add_column("Active")
        for item in summary["worktrees"]:
            marker = "●" if item["active"] else ""
            diff = f"+{item['added']} -{item['deleted']}"
            table.add_row(item["worktree_id"], item["name"], item["branch"], diff, marker)
        console.print(table)

    @wt_app.command("create")
    def create_cmd(
        name: str = typer.Argument(..., help="Short name for the new worktree."),
        base_ref: str = typer.Option("HEAD", "--base", help="Base Git ref to branch from."),
    ) -> None:
        """Create and activate a new local worktree."""
        proj = active_project()
        try:
            rec = create_worktree(proj.path, name, base_ref=base_ref, activate=True)
        except (WorktreeError, WorktreeRegistryError) as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(code=1) from exc
        console.print(f"[green]Created worktree {rec.worktree_id} ({rec.branch})[/green]")

    @wt_app.command("switch")
    def switch_cmd(
        worktree_id: str = typer.Argument(..., help="Worktree ID, or 'main' for the base repo."),
    ) -> None:
        """Switch the active workspace between 'main' and a local worktree."""
        proj = active_project()
        try:
            rec = WorktreeRegistry(proj.path).set_active(worktree_id)
        except WorktreeRegistryError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(code=1) from exc
        label = rec.worktree_id if rec else "main"
        console.print(f"[green]Active workspace: {label}[/green]")

    @wt_app.command("remove")
    def remove_cmd(
        worktree_id: str = typer.Argument(..., help="Worktree ID to remove."),
        force: bool = typer.Option(False, "--force", help="Force removal even if dirty."),
    ) -> None:
        """Delete a local worktree, its branch, and its linked transcripts."""
        proj = active_project()
        try:
            done = cleanup_worktree(proj.path, worktree_id, WorkspacePinRegistry(), force=force)
        except (WorktreeError, WorktreeRegistryError) as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(code=1) from exc
        console.print(f"[green]Removed worktree {worktree_id}[/green]")
        if kept := done["kept"]:
            console.print(f"What main does not have is kept: git branch <name> {kept[:12]}")

    return wt_app
