"""Command-line interface (`lgit`) for LeafGit."""

from __future__ import annotations

import contextlib
import getpass
import json
import logging
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import typer
import uvicorn
from rich.table import Table
from rich.text import Text
from typer.core import TyperGroup

from leafgit.cli_account import account_app
from leafgit.cli_conflicts import conflicts_app, resolve_cmd
from leafgit.cli_issues import issue_app
from leafgit.cli_new import new_cmd, remotes_app
from leafgit.cli_refs import ref_app
from leafgit.cli_reviews import review_app
from leafgit.cli_submissions import present_app, submit_app
from leafgit.cli_templates import templates_app
from leafgit.cli_versions import versions_app
from leafgit.cli_vscode import vscode_app
from leafgit.compiler import LatexCompiler
from leafgit.console import Console
from leafgit.event_bus import EventBus, SyncEvent
from leafgit.fsutil import atomic_write_text
from leafgit.git_ops import GitError, GitManager
from leafgit.mcp_server import run_mcp_server
from leafgit.overleaf_wrapper import OverleafClient, OverleafError
from leafgit.registry import (
    PROJECT_ENV,
    LatexEngine,
    ProjectAlreadyExistsError,
    ProjectConfig,
    ProjectNotFoundError,
    ProjectRegistry,
    RegistryError,
    get_default_config_dir,
    register_repo,
)
from leafgit.server import setup_env
from leafgit.worktree_registry import WorktreeRegistryError

app = typer.Typer(
    name="lgit",
    help="LeafGit: Local-first LaTeX authoring, GitHub version control, and Overleaf Free sync.",
    no_args_is_help=True,
)


def _print_version(wanted: bool) -> None:
    if wanted:
        from leafgit import __version__

        typer.echo(f"LeafGit {__version__}")
        raise typer.Exit()


@app.callback()
def _root_options(
    version: bool = typer.Option(
        False,
        "--version",
        "-V",
        callback=_print_version,
        is_eager=True,
        help="Show the version and exit.",
    ),
) -> None:
    pass


app.command("new")(new_cmd)
app.add_typer(remotes_app, name="remotes")
plugin_app = typer.Typer(help="The overleaf and notebooklm tools: versions and updates.")
app.add_typer(plugin_app, name="plugin")
git_app = typer.Typer(help="Commit the paper and push it to GitHub.", no_args_is_help=True)
app.add_typer(git_app, name="git")
app.add_typer(versions_app, name="version")
app.add_typer(account_app, name="account")
app.add_typer(templates_app, name="template")
project_app = typer.Typer(help="Manage registered local LaTeX paper repositories.")
app.add_typer(project_app, name="project")

bib_app = typer.Typer(help="Manage and normalize BibTeX references via Google Scholar.")
app.add_typer(bib_app, name="bib")

materials_app = typer.Typer(help="Import and manage .paper_materials/ raw research materials.")
app.add_typer(materials_app, name="materials")

orchestra_app = typer.Typer(help="Manage the 5-stage PaperOrchestra writing workflow.")
app.add_typer(orchestra_app, name="orchestra")

skills_app = typer.Typer(help="Manage per-repo mandatory paper writing & TikZ skills (skills/).")
app.add_typer(skills_app, name="skills")

app.add_typer(review_app, name="review")

remote_app = typer.Typer(
    help="Manage live /remote-control web sessions across Home PC & Remote Laptop."
)
app.add_typer(remote_app, name="remote")

repo_app = typer.Typer(help="Paper repository utilities (Git LFS for attachments & logs).")
app.add_typer(repo_app, name="repo")

latex_app = typer.Typer(help="Outline, problems and word count of a paper.", no_args_is_help=True)
app.add_typer(latex_app, name="latex")

auth_app = typer.Typer(help="Manage unified GitHub & Overleaf credentials for zero-friction sync.")
app.add_typer(auth_app, name="auth")

nlm_app = typer.Typer(help="NotebookLM (notebooklm-py) grounded research bridge.")
app.add_typer(nlm_app, name="nlm")
overleaf_app = typer.Typer(help="The signed-in Overleaf account.", no_args_is_help=True)
app.add_typer(overleaf_app, name="overleaf")


serve_app = typer.Typer(help="On the PC: let a laptop work here over SSH.", no_args_is_help=True)
app.add_typer(serve_app, name="serve")
app.add_typer(issue_app, name="issue")
app.add_typer(ref_app, name="ref")
app.add_typer(submit_app, name="submit")
app.add_typer(present_app, name="present")
app.add_typer(vscode_app, name="vscode")
app.add_typer(conflicts_app, name="conflicts")
app.command("resolve")(resolve_cmd)


class _ConnectGroup(TyperGroup):
    """`lgit connect <name>` beside `lgit connect scan|add|...`."""

    def resolve_command(self, ctx: Any, args: list[str]) -> Any:
        if args and args[0] not in self.commands:
            args = ["open", *args]
        return super().resolve_command(ctx, args)


connect_app = typer.Typer(
    cls=_ConnectGroup,
    help="Work on a LeafGit server over SSH: `lgit connect <name>`.",
    no_args_is_help=True,
)
app.add_typer(connect_app, name="connect")

console = Console()

from leafgit.cli_worktrees import build_worktree_app  # noqa: E402

app.add_typer(build_worktree_app(lambda: _get_project(), console), name="worktree")

_URL_CREDS_RE = re.compile(r"(https?://)([^/\s@]+)@")


@contextlib.contextmanager
def _cli_errors(*exc_types: type[BaseException]) -> Iterator[None]:
    try:
        yield
    except exc_types as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc


def _get_project(project: str | None = None) -> ProjectConfig:
    with _cli_errors(ProjectNotFoundError):
        return ProjectRegistry().get_project(project)


def _safe_repo_path(root: Path, rel_path: str) -> Path:
    if "\x00" in rel_path:
        console.print(f"[red]Error:[/red] Invalid path '{rel_path}'.")
        raise typer.Exit(code=1)
    resolved_root = root.resolve()
    target = (resolved_root / rel_path).resolve()
    if not target.is_relative_to(resolved_root):
        console.print(f"[red]Error:[/red] Path '{rel_path}' resolves outside project root.")
        raise typer.Exit(code=1)
    return target


def _named_bib(root: Path, bib_file: str) -> Path:
    """A .bib the author named must exist; only the default refs.bib may be absent."""
    path = _safe_repo_path(root, bib_file)
    if bib_file != "refs.bib" and not path.is_file():
        console.print(Text(f"Error: no such file: {bib_file}", style="red"))
        raise typer.Exit(code=1)
    return path


def _redact_url_creds(text: str) -> str:
    return _URL_CREDS_RE.sub(r"\1<redacted>@", text)


@project_app.command("add")
def project_add(
    name: str = typer.Argument(..., help="Short project alias (e.g. icml2026)."),
    local_path: Path = typer.Argument(..., help="Path to local GitHub LaTeX repository."),
    overleaf_id: str = typer.Option("local_only", "--overleaf-id", help="Overleaf project ID."),
    main_tex: str = typer.Option("main.tex", "--main-tex", help="Main .tex entry file."),
    engine: str = typer.Option("pdflatex", "--engine", help="pdflatex|xelatex|lualatex|latexmk"),
) -> None:
    """Register a local GitHub LaTeX repo linked to an Overleaf project."""
    reg = ProjectRegistry()
    if not local_path.expanduser().is_dir():
        console.print(f"No such folder: {local_path}", style="red", markup=False)
        raise typer.Exit(code=1)
    with _cli_errors(ProjectAlreadyExistsError, ValueError):
        proj = reg.add_project(
            name=name,
            local_path=local_path,
            overleaf_id=overleaf_id,
            main_tex=main_tex,
            engine=cast(LatexEngine, engine),
        )
    console.print(f"[green]Added project '{proj.name}'[/green] -> {proj.local_path}")


@project_app.command("list")
def project_list() -> None:
    """List all registered LaTeX projects."""
    reg = ProjectRegistry()
    projects = reg.list_projects()
    active = reg.get_active()
    if not projects:
        console.print("No projects registered. Use `lgit project add` to register one.")
        return
    table = Table(title="LeafGit Projects")
    table.add_column("Active")
    table.add_column("Name")
    table.add_column("Overleaf ID")
    table.add_column("Engine")
    table.add_column("Local Path")
    for proj in projects:
        marker = "*" if active and active.name == proj.name else ""
        table.add_row(marker, proj.name, proj.overleaf_id, proj.engine, proj.local_path)
    console.print(table)


@project_app.command("config")
def project_config(
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
    apply: bool = typer.Option(False, "--apply", help="Use what the repository says here."),
    keep: bool = typer.Option(False, "--keep", help="Write this computer's settings instead."),
) -> None:
    """Compare `.config/leafgit.yaml` (from GitHub) with this computer."""
    from leafgit import manifest

    proj = _get_project(project)
    if apply and keep:
        console.print("Error: give --apply or --keep, not both.")
        raise typer.Exit(code=1)
    with _cli_errors(manifest.ManifestError, OverleafError, RegistryError, ValueError):
        found = manifest.differences(proj)
        if not found:
            console.print("This computer matches the repository's settings.")
            return
        for item in found:
            line = f"{item['label']}: the repository says {item['repo']!r}, here {item['here']!r}"
            console.print(line, markup=False, soft_wrap=True)
        if not apply and not keep:
            console.print("Choose with --apply or --keep.")
            return
        _require_person()
        what = "Use the repository's settings here?" if apply else "Overwrite them with yours?"
        if not typer.confirm(what, default=False):
            raise typer.Exit(code=1)
        if apply:
            manifest.apply(ProjectRegistry(), proj.name)
            console.print("Applied.")
        else:
            manifest.keep_mine(ProjectRegistry(), proj.name)
            console.print("Kept this computer's settings and committed them.")


@project_app.command("use")
def project_use(name: str = typer.Argument(..., help="Project name to activate.")) -> None:
    """Switch the active project."""
    reg = ProjectRegistry()
    with _cli_errors(ProjectNotFoundError):
        proj = reg.set_active(name)
    console.print(f"[green]Active project set to '{proj.name}'[/green]")


@project_app.command("remove")
def project_remove(name: str = typer.Argument(..., help="Project name to remove.")) -> None:
    """Unregister a project from LeafGit (does not delete local files)."""
    reg = ProjectRegistry()
    with _cli_errors(ProjectNotFoundError):
        reg.remove_project(name)
    console.print(f"[yellow]Removed project '{name}'[/yellow]")


@project_app.command("import")
def project_import(
    source: str = typer.Argument(..., help="Local folder path or GitHub repository URL."),
    name: str = typer.Option("", "--name", "-n", help="Optional project alias."),
    init_git: bool = typer.Option(
        False, "--init-git", help="Initialize a Git repository if missing."
    ),
    target_dir: str = typer.Option(
        "", "--target-dir", "-d", help="Destination folder when cloning a GitHub URL."
    ),
    branch: str = typer.Option("", "--branch", "-b", help="Branch to clone from a GitHub URL."),
) -> None:
    """Import an existing local folder or clone a GitHub repository into LeafGit."""
    from leafgit.project_lifecycle import (
        GitHubCloneJob,
        LifecycleError,
        bootstrap_project,
        prepare_clone_target,
        valid_clone_url,
    )
    from leafgit.registry import default_projects_dir

    reg = ProjectRegistry()
    with _cli_errors(LifecycleError):
        if valid_clone_url(source):
            target = prepare_clone_target(reg, source, target_dir, default_projects_dir())
            token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
            job = GitHubCloneJob(
                reg,
                source.strip(),
                target,
                branch=branch.strip(),
                token=token,
                name=name.strip(),
            )
            job.start()
            job.join()
            if job.status != "done":
                raise LifecycleError(job.error or f"Clone {job.status}.")
            res = job.project
        else:
            res = bootstrap_project(reg, source, name=name, init_git=init_git)
    verb = "Re-attached" if res.get("reattached") else "Imported"
    console.print(f"[green]{verb} project '{res['name']}'[/green] -> {res['path']}")


@project_app.command("delete")
def project_delete(
    name: str = typer.Argument(..., help="Project name to remove or delete locally."),
    mode: str = typer.Option("trash", "--mode", "-m", help="unregister|trash|permanent"),
    confirm: str = typer.Option(
        "", "--confirm", help="Type the exact project name to confirm local deletion."
    ),
) -> None:
    """Remove a project or delete its local folder (GitHub and Overleaf are untouched)."""
    from leafgit.project_lifecycle import MODES, LifecycleError, delete_project
    from leafgit.registry import get_default_config_dir

    if mode not in MODES:
        console.print(
            f"Unknown mode '{mode}'; use unregister, trash or permanent.", style="red", markup=False
        )
        raise typer.Exit(code=1)
    if mode != "unregister" and confirm != name:
        console.print(f"Confirm local deletion with --confirm {name}.", style="red", markup=False)
        raise typer.Exit(code=1)
    reg = ProjectRegistry()
    with _cli_errors(LifecycleError, ProjectNotFoundError):
        result = delete_project(reg, name, mode, get_default_config_dir())
    if mode == "trash" and "trash_path" in result:
        console.print(f"[yellow]Moved project '{name}' to trash:[/yellow] {result['trash_path']}")
    else:
        console.print(f"[yellow]Deleted project '{name}' ({mode})[/yellow]")


def _bib_write_allowed(proj: ProjectConfig, bib_file: str) -> None:
    """A locked .bib is written from a terminal only: an agent's shell has none."""
    from leafgit import file_locks

    if file_locks.is_locked(proj, bib_file) and not sys.stdin.isatty():
        console.print(
            Text(
                f"Error: {bib_file} is locked by the author; propose the change in your "
                "reply instead.",
                style="red",
            )
        )
        raise typer.Exit(code=1)


@bib_app.command("list")
def bib_list(
    bib_file: str = typer.Option("refs.bib", "--bib", "-b", help="Relative path to .bib file."),
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """List parsed BibTeX references with Google Scholar links."""
    from leafgit.bib_manager import BibManager

    proj = _get_project(project)
    bib_path = _named_bib(proj.path, bib_file)
    entries = BibManager().list_entries(bib_path)
    if not entries:
        console.print(f"No references found in '{bib_file}'.")
        return
    table = Table(title=f"References ({bib_file})")
    table.add_column("Cite Key")
    table.add_column("Year")
    table.add_column("Title")
    table.add_column("Venue")
    table.add_column("Google Scholar")
    for e in entries:
        table.add_row(e.cite_key, e.year, e.title, e.venue, e.scholar_url)
    console.print(table)


@bib_app.command("lock")
def bib_lock(
    bib_file: str = typer.Option("refs.bib", "--bib", "-b", help="The .bib file to lock."),
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Lock a .bib file: AI agents may no longer change it (you still can)."""
    from leafgit import file_locks

    proj = _get_project(project)
    path = _named_bib(proj.path, bib_file)
    if not path.is_file():
        console.print(Text(f"Error: no such file: {bib_file}", style="red"))
        raise typer.Exit(code=1)
    with _cli_errors(ValueError):
        file_locks.lock(ProjectRegistry(), proj.name, bib_file)
    console.print(f"Locked {bib_file}: AI agents may not change it. Unlock: lgit bib unlock")


@bib_app.command("unlock")
def bib_unlock(
    bib_file: str = typer.Option("refs.bib", "--bib", "-b", help="The .bib file to unlock."),
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Let AI agents change a .bib file again (needs a terminal)."""
    from leafgit import file_locks

    _require_person()
    proj = _get_project(project)
    with _cli_errors(ValueError):
        file_locks.unlock(ProjectRegistry(), proj.name, bib_file)
    console.print(f"Unlocked {bib_file}.")


@bib_app.command("locks")
def bib_locks(
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output for agents."),
) -> None:
    """List the files locked against AI agents."""
    from leafgit import file_locks

    proj = _get_project(project)
    names = file_locks.locked_paths(proj)
    if as_json:
        typer.echo(json.dumps({"project": proj.name, "locked": names}, ensure_ascii=False))
        return
    if not names:
        console.print("No locked files.")
        return
    for name in names:
        console.print(name, markup=False)


@bib_app.command("search")
def bib_search(
    query: str = typer.Argument(..., help="Paper title, author, or DOI to look up."),
    add: bool = typer.Option(False, "--add", help="Append fetched BibTeX to the .bib file."),
    bib_file: str = typer.Option("refs.bib", "--bib", "-b", help="Target .bib file."),
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
    proxy: str | None = typer.Option(None, "--proxy", help="Optional HTTP/SOCKS proxy URL."),
) -> None:
    """Fetch official BibTeX from Google Scholar (Cite -> BibTeX)."""
    import httpx

    from leafgit.bib_manager import BibManager, ScholarBibClient, ScholarError

    client = ScholarBibClient(proxy=proxy)
    try:
        res = client.search_and_fetch_bibtex(query)
    except (ScholarError, ValueError, httpx.InvalidURL) as exc:  # the last two: --proxy
        console.print(f"[red]Google Scholar error:[/red] {exc}")
        raise typer.Exit(code=1) from exc
    if res is None:
        console.print(
            "[yellow]No matching paper found (Crossref, OpenAlex, arXiv, Scholar).[/yellow]"
        )
        raise typer.Exit(code=1)
    _say(res.bibtex)
    console.print(
        f"[cyan]Source:[/cyan] {res.source} | [cyan]Scholar URL:[/cyan] {res.scholar_url}"
    )
    if add:
        proj = _get_project(project)
        _bib_write_allowed(proj, bib_file)
        bib_path = _safe_repo_path(proj.path, bib_file)
        with _cli_errors(ValueError):
            entry = BibManager(scholar_client=client).add_entry(bib_path, res.bibtex)
        console.print(f"[green]Added '{entry.cite_key}' to {bib_file}[/green]")


@bib_app.command("normalize")
def bib_normalize(
    bib_file: str = typer.Option("refs.bib", "--bib", "-b", help="Target .bib file."),
    no_scholar: bool = typer.Option(False, "--no-scholar", help="Format locally without Scholar."),
    cite_key: str | None = typer.Option(None, "--key", "-k", help="Only normalize this cite key."),
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
    proxy: str | None = typer.Option(None, "--proxy", help="Optional HTTP/SOCKS proxy URL."),
    keep_keys: bool = typer.Option(
        False, "--keep-keys", help="Keep the current keys (do not rename \\cite{} in .tex)."
    ),
) -> None:
    """Normalize and synchronize .bib references against Google Scholar."""
    import httpx

    from leafgit.bib_manager import BibManager, ScholarBibClient, ScholarError

    proj = _get_project(project)
    _bib_write_allowed(proj, bib_file)
    bib_path = _named_bib(proj.path, bib_file)
    mgr = BibManager(scholar_client=ScholarBibClient(proxy=proxy))
    try:
        report = mgr.normalize_file(
            bib_path,
            sync_scholar=not no_scholar,
            cite_key=cite_key,
            sync_cite_keys=not keep_keys,
            repo_path=proj.path,
        )
    except (ScholarError, ValueError, httpx.InvalidURL) as exc:
        console.print(f"[red]Google Scholar error:[/red] {exc}")
        raise typer.Exit(code=1) from exc
    src_list = sorted(set((report.get("sources") or {}).values()))
    via = f" via {', '.join(src_list)}" if src_list else ""
    console.print(
        f"[green]Normalized {report['total']} reference(s)[/green] "
        f"(synced: {len(report['updated'])}{via})"
    )
    _print_cite_renames(report)
    if report.get("scholar_blocked"):
        console.print(
            "[yellow]Google Scholar blocked the automatic request (robot check), so Crossref / "
            "OpenAlex / arXiv were used. For Scholar's own BibTeX: Cite -> BibTeX on "
            "scholar.google.com, copy, then `lgit bib paste`.[/yellow]"
        )


def _stdin_is_tty() -> bool:
    return sys.stdin.isatty()


def _print_cite_renames(report: dict[str, Any]) -> None:
    for old, new in (report.get("renamed_keys") or {}).items():
        console.print(f"  {old} -> {new}")
    tex = report.get("tex_updates") or {}
    if tex:
        hits = sum(int(n) for n in tex.values())
        console.print(f"[green]Updated {hits} \\cite{{}} key(s) in {', '.join(tex)}[/green]")


@bib_app.command("sync-cites")
def bib_sync_cites(
    bib_file: str = typer.Option("refs.bib", "--bib", "-b", help="Target .bib file."),
    mapping: list[str] = typer.Option(
        [], "--map", "-m", help="OLD=NEW: rename this key too (repeat for more)."
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Only show what would change."),
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Make every \\cite{} in the paper use the keys of the .bib file.

    Applies the key changes LeafGit made (Save, Paste, Sync) and the `--map` pairs you give;
    lists close keys as suggestions and keys found nowhere.
    """
    from leafgit.bib_manager import cite_sync_plan, sync_cites

    proj = _get_project(project)
    bib_path = _named_bib(proj.path, bib_file)
    plan = cite_sync_plan(proj.path, bib_path)
    chosen = dict(plan["renames"])
    for pair in mapping:
        old, sep, new = pair.partition("=")
        if not sep or not old.strip() or not new.strip():
            console.print(f"[red]--map needs OLD=NEW, got {pair!r}[/red]")
            raise typer.Exit(code=1)
        chosen[old.strip()] = new.strip()
    uses = plan["uses"]
    for old, new in chosen.items():
        console.print(f"  {old} -> {new}  ({uses.get(old, 0)} use(s))")
    for old, close in plan["suggestions"].items():
        if old not in chosen:
            console.print(f"[yellow]  {old}: close to {', '.join(close)} (use --map)[/yellow]")
    for old in plan["missing"]:
        console.print(f"[yellow]  {old}: not in {bib_file}[/yellow]")
    if plan["in_sync"]:
        console.print(f"[green]Every \\cite{{}} key is in {bib_file}.[/green]")
        return
    if dry_run or not chosen:
        return
    with _cli_errors(ValueError):
        report = sync_cites(proj.path, bib_path, chosen)
    _print_cite_renames({"tex_updates": report["tex_updates"]})


@bib_app.command("paste")
def bib_paste(
    bib_file: str = typer.Option("refs.bib", "--bib", "-b", help="Target .bib file."),
    from_file: str | None = typer.Option(
        None, "--file", "-f", help="Read the BibTeX from this file instead of standard input."
    ),
    keep_keys: bool = typer.Option(
        False, "--keep-keys", help="Keep the current keys (do not rename \\cite{} in .tex)."
    ),
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Replace entries with BibTeX copied from Google Scholar (Cite -> BibTeX).

    Paste one or many entries on standard input (end with Ctrl+D). Each replaces the entry with
    the same DOI or title (else it is added), and `\\cite{}` in the .tex files follow its key.
    """
    from leafgit.bib_manager import BibManager

    proj = _get_project(project)
    bib_path = _named_bib(proj.path, bib_file)
    if from_file:
        with _cli_errors(OSError):
            raw = Path(from_file).expanduser().read_text(encoding="utf-8")
    else:
        if _stdin_is_tty():
            console.print("Paste the BibTeX from Google Scholar, then press Ctrl+D:")
        raw = sys.stdin.read()
    with _cli_errors(ValueError):
        report = BibManager().apply_pasted(
            bib_path, raw, sync_cite_keys=not keep_keys, repo_path=proj.path
        )
    console.print(
        f"[green]{len(report['replaced'])} replaced, {len(report['added'])} added[/green] "
        f"in {bib_file}"
    )
    _print_cite_renames(report)


@bib_app.command("enrich")
def bib_enrich(
    bib_file: str = typer.Option("refs.bib", "--bib", "-b", help="Target .bib file."),
    cite_key: str | None = typer.Option(None, "--key", "-k", help="Only enrich this cite key."),
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Enrich .bib entries via Official Academic APIs (Semantic Scholar / OpenAlex / arXiv)."""
    from leafgit.bib_manager import PaperReader

    proj = _get_project(project)
    _bib_write_allowed(proj, bib_file)
    bib_path = _named_bib(proj.path, bib_file)
    report = PaperReader(proj.path).enrich_bib(bib_path, cite_key=cite_key)
    console.print(
        f"[green]Enriched {len(report['enriched'])}/{report['total']} entry(ies).[/green]"
    )
    for key, reason in report["failed"].items():
        console.print(f"{key}: {reason}", style="yellow", markup=False)


@bib_app.command("read")
def bib_read(
    cite_key: str = typer.Argument(..., help="BibTeX cite key to read."),
    bib_file: str = typer.Option("refs.bib", "--bib", "-b", help="Target .bib file."),
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Read verified abstract, TLDR, and open-access PDF text of a cited paper."""
    from leafgit.bib_manager import PaperReader

    proj = _get_project(project)
    bib_path = _safe_repo_path(proj.path, bib_file)
    info = PaperReader(proj.path).read_paper(cite_key, bib_path)
    if info.get("error"):
        console.print(info["error"], style="red", markup=False)
        raise typer.Exit(code=1)
    console.print(f"[bold green]{info['title'] or cite_key}[/bold green] ({info['year']})")
    console.print(f"Citations: {info['citation_count']} | PDF cached: {info['pdf_cached']}")
    if info["tldr"]:
        console.print(f"[cyan]TLDR:[/cyan] {info['tldr']}")
    if info["abstract"]:
        console.print(f"[bold]Abstract:[/bold] {info['abstract']}")


@bib_app.command("verify")
def bib_verify(
    bib_file: str = typer.Option("refs.bib", "--bib", "-b", help="Target .bib file."),
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Verify all \\cite{...} keys across .tex files against .bib."""
    from leafgit.bib_manager import verify_citations

    proj = _get_project(project)
    bib_path = _safe_repo_path(proj.path, bib_file)
    report = verify_citations(proj.path, bib_path)
    console.print(
        f"Valid: {len(report['valid_keys'])} | Missing: {len(report['missing_in_bib'])} | "
        f"Verified Metadata: {len(report['verified_metadata'])}"
    )
    if not report["all_valid"]:
        if report["bib_missing"]:
            console.print(Text(f"There is no {bib_file}.", style="red"))
        for key, places in report["missing_at"].items():
            where = ", ".join(f"{place['file']}:{place['line']}" for place in places)
            console.print(Text(f"Missing: {key}  ({where})", style="red"), soft_wrap=True)
        raise typer.Exit(code=1)


@materials_app.command("import")
def materials_import(
    src_path: Path = typer.Argument(..., help="Local file to import into .paper_materials/."),
    kind: str = typer.Option(
        "experiment", "--kind", "-k", help="idea|experiment|template|guideline"
    ),
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Import an experiment log, idea, template, or guideline into .paper_materials/."""
    from leafgit.materials import MaterialsManager

    proj = _get_project(project)
    with _cli_errors(ValueError, FileNotFoundError):
        item = MaterialsManager(proj.path).import_file(src_path, kind=kind)
    console.print(f"[green]Imported {item.kind}[/green] -> {item.rel_path}")


@materials_app.command("list")
def materials_list(
    kind: str | None = typer.Option(None, "--kind", "-k", help="Filter by kind."),
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """List raw research materials in .paper_materials/."""
    from leafgit.materials import MaterialsManager

    proj = _get_project(project)
    with _cli_errors(ValueError):
        items = MaterialsManager(proj.path).list_materials(kind=kind)
    table = Table(title=f"Paper Materials ({proj.name})")
    table.add_column("Kind")
    table.add_column("Name")
    table.add_column("Path")
    table.add_column("Bytes")
    for m in items:
        table.add_row(m.kind, m.name, m.rel_path, str(m.size))
    console.print(table)


@materials_app.command("remove")
def materials_remove(
    kind: str = typer.Argument(..., help="idea|experiment|template|guideline"),
    name: str = typer.Argument(..., help="Filename to delete."),
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Remove a material file from .paper_materials/."""
    from leafgit.materials import MaterialsManager

    proj = _get_project(project)
    with _cli_errors(ValueError):
        deleted = MaterialsManager(proj.path).delete_material(kind, name)
    if not deleted:
        console.print(f"[red]Material '{kind}/{name}' not found.[/red]")
        raise typer.Exit(code=1)
    console.print(f"[yellow]Removed material '{kind}/{name}'[/yellow]")


@orchestra_app.command("status")
def orchestra_status_cmd(
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Show PaperOrchestra 5-stage progress for the active project."""
    from leafgit.orchestra import PaperOrchestra

    proj = _get_project(project)
    st = PaperOrchestra(proj.path).status()
    console.print(f"[bold green]PaperOrchestra[/bold green] ({proj.name})")
    console.print(
        f"Stage: [cyan]{st.current_stage}[/cyan] | Figures: {len(st.figures)} | "
        f"Reviews: {len(st.review_history)}"
    )


@orchestra_app.command("prompt")
def orchestra_prompt_cmd(
    stage: str = typer.Argument(..., help="outline|plotting|literature|writing|refinement"),
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Print the official PaperOrchestra prompt for a workflow stage."""
    from leafgit.orchestra import PaperOrchestra

    proj = _get_project(project)
    with _cli_errors(ValueError):
        # What a check in the background had not finished would end with this command.
        orchestra = PaperOrchestra(proj.path, main_tex=proj.main_tex, patience=float("inf"))
        _say(orchestra.get_stage_prompt(stage))


@orchestra_app.command("reset")
def orchestra_reset_cmd(
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Reset PaperOrchestra workflow state back to materials stage."""
    from leafgit.orchestra import PaperOrchestra

    proj = _get_project(project)
    PaperOrchestra(proj.path).reset()
    console.print(f"[yellow]Reset PaperOrchestra state for '{proj.name}'.[/yellow]")


@skills_app.command("init")
def skills_init_cmd(
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Initialize default paper writing & TikZ skills inside <repo>/skills/."""
    from leafgit.skills_manager import SkillsManager

    proj = _get_project(project)
    created = SkillsManager(proj.path).init_default_skills()
    console.print(f"[green]Initialized {len(created)} skill(s) in skills/[/green]")


@skills_app.command("list")
def skills_list_cmd(
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """List mandatory paper writing & TikZ skills in <repo>/skills/."""
    from leafgit.skills_manager import SkillsManager

    proj = _get_project(project)
    table = Table(title=f"Paper Skills ({proj.name})")
    table.add_column("Name")
    table.add_column("Title")
    table.add_column("Path")
    for s in SkillsManager.at(proj.path).list_skills():
        table.add_row(str(s["name"]), str(s["title"]), str(s["rel_path"]))
    console.print(table)


@skills_app.command("show")
def skills_show_cmd(
    skill_name: str = typer.Argument(..., help="Skill name (e.g. tikz_diagram, ieee_conference)."),
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Display full markdown instructions of a paper skill."""
    from leafgit.skills_manager import SkillsManager

    proj = _get_project(project)
    with _cli_errors(FileNotFoundError, ValueError):
        _say(SkillsManager.at(proj.path).get_skill(skill_name))


@skills_app.command("auto")
def skills_auto_cmd(
    state: str = typer.Argument("", help="on or off; nothing shows how it stands."),
) -> None:
    """Skill auto: LeafGit picks the skills of each chat message from the request and the paper."""
    from leafgit.agent_stream import load_ai_settings, save_ai_settings

    config_dir = ProjectRegistry().config_dir
    if state.lower() not in ("", "on", "off"):
        console.print("[red]Error: say on or off.[/red]")
        raise typer.Exit(1)
    if state:
        save_ai_settings(config_dir, skill_auto=state.lower() == "on")
    on = load_ai_settings(config_dir)["skill_auto"]
    console.print(f"Skill auto is {'[green]on[/green]' if on else '[yellow]off[/yellow]'}.")
    console.print('See what it picks: lgit skills pick "what you want done"')


@skills_app.command("pick")
def skills_pick_cmd(
    request: str = typer.Argument(..., help="What you would ask the agent."),
    text: bool = typer.Option(
        False, "--text", help="Print the skills' instructions, to give to an agent."
    ),
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Show which skills fit a request in this paper, and why (works with Skill auto off too)."""
    from leafgit.skill_auto import auto_skills
    from leafgit.skills_manager import SkillsManager

    proj = _get_project(project)
    manager = SkillsManager.at(proj.path)
    picked = auto_skills(manager, request, proj.main_tex)
    if text:
        _say(manager.turn_context([(p["id"], "auto") for p in picked])["block"])
        return
    if not picked:
        console.print("[yellow]No skill needed for this.[/yellow]")
    for p in picked:
        console.print(f"[cyan]{p['id']}[/cyan]  {p['reason']}")


@skills_app.command("add")
def skills_add_cmd(
    skill_name: str = typer.Argument(
        ..., help="Custom repo skill name (saved in skills/<name>.md)."
    ),
    file: Path | None = typer.Option(None, "--file", "-f", help="Path to Markdown skill file."),
    content: str | None = typer.Option(None, "--content", "-c", help="Inline Markdown content."),
    folder: str = typer.Option(
        "", "--folder", help="Folder in skills/: saves skills/<folder>/<name>/SKILL.md."
    ),
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Create or update a per-repo custom skill (locked Core MCP skills cannot be overwritten)."""
    from leafgit.skills_manager import SkillsManager

    proj = _get_project(project)
    with _cli_errors(OSError, UnicodeDecodeError, PermissionError, ValueError):
        body = (
            file.read_text(encoding="utf-8", errors="replace")
            if file
            else (content or f"# {skill_name}\n")
        )
        res = SkillsManager.at(proj.path).save_skill(skill_name, body, folder=folder)
    console.print(f"[green]Saved repo skill '{res['name']}'[/green] -> {res['rel_path']}")


@skills_app.command("remove")
def skills_remove_cmd(
    skill_name: str = typer.Argument(..., help="Custom repo skill name to delete."),
    whole: bool = typer.Option(False, "--whole", help="Also delete the skill's further files."),
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Delete a per-repo custom skill (locked Core MCP skills cannot be deleted)."""
    from leafgit.skills_manager import SkillsManager

    proj = _get_project(project)
    with _cli_errors(PermissionError, ValueError):
        deleted = SkillsManager.at(proj.path).delete_skill(skill_name, whole=whole)
    if not deleted:
        console.print(f"[yellow]Repo skill '{skill_name}' not found.[/yellow]")
        raise typer.Exit(code=1)
    console.print(f"[green]Deleted repo skill '{skill_name}'.[/green]")


@auth_app.command("status")
def auth_status_cmd() -> None:
    """Display masked GitHub & Overleaf connection status."""
    from leafgit.auth_manager import AuthManager

    st = AuthManager().get_status()
    gh = st["github"]
    ol = st["overleaf"]
    gh_state = "[green]connected[/green]" if gh["connected"] else "[yellow]disconnected[/yellow]"
    ol_state = "[green]connected[/green]" if ol["connected"] else "[yellow]disconnected[/yellow]"
    console.print(f"GitHub:   {gh_state} ({gh['username'] or '-'} / {gh['source'] or 'none'})")
    console.print(f"Overleaf: {ol_state} ({ol['source'] or 'none'})")


@auth_app.command("github")
def auth_github_cmd(
    logout: bool = typer.Option(False, "--logout", help="Sign out instead."),
) -> None:
    """Sign in to GitHub with `gh auth login` (or out); LeafGit's Git then uses it."""
    from leafgit.auth_manager import AuthManager
    from leafgit.desktop import Desktop, DesktopError

    if logout:
        AuthManager().clear_github_auth()
        console.print("Signed out of GitHub.")
        return
    with _cli_errors(DesktopError):
        user = Desktop().github_login(
            lambda text: console.print(text, markup=False, soft_wrap=True)
        )
    console.print(f"[green]Signed in to GitHub as {user}.[/green]")


def _browser_sign_in(provider: str, label: str, server: str = "") -> None:
    """Open Firefox and wait until the user has signed in there, for here or for a server."""
    from leafgit.desktop import Desktop, login_key

    desktop = Desktop()
    console.print(f"Opening Firefox: sign in to {label} in that window.")
    desktop.browser_login(provider, server)
    result = desktop.status(login_key(provider, server))
    if result["state"] != "success":
        console.print(f"Error: {result['message']}", markup=False, soft_wrap=True)
        raise typer.Exit(1)
    where = f" on {server}" if server else ""
    console.print(f"[green]Signed in to {label}{where}.[/green]")


@auth_app.command("overleaf")
def auth_overleaf_cmd(
    cookie: str | None = typer.Option(
        None, "--cookie", "-c", help="Paste a session cookie instead of opening Firefox."
    ),
) -> None:
    """Sign in to Overleaf (in Firefox, or with a pasted session cookie)."""
    from leafgit.auth_manager import AuthManager

    if cookie is None:
        _browser_sign_in("overleaf", "Overleaf")
        return
    with _cli_errors(ValueError, OverleafError):
        res = AuthManager().save_overleaf_auth(cookie=cookie)
    console.print(f"[green]Overleaf cookie saved[/green] ({res['cookie_masked']})")


@auth_app.command("notebooklm")
def auth_notebooklm_cmd() -> None:
    """Sign in to NotebookLM in Firefox."""
    _browser_sign_in("notebooklm", "NotebookLM")


@app.command("login")
def login(
    cookie: str = typer.Option(..., "--cookie", help="Overleaf overleaf_session2 cookie value."),
) -> None:
    """Authenticate overleaf-cli using an Overleaf session cookie."""
    from leafgit.auth_manager import AuthManager

    try:
        AuthManager().save_overleaf_auth(cookie, client=OverleafClient())
    except (OverleafError, ValueError) as exc:
        console.print(f"[red]Login failed:[/red] {exc}")
        raise typer.Exit(code=1) from exc
    console.print("[green]Overleaf session saved successfully.[/green]")


def _project_row(proj: ProjectConfig, active: bool) -> dict[str, object]:
    """One line of `lgit ps`: where a project is and whether it can be worked on."""
    row: dict[str, object] = {
        "name": proj.name,
        "active": active,
        "path": proj.local_path,
        "main_tex": proj.main_tex,
        "overleaf_id": None if proj.overleaf_id in ("", "none", "local_only") else proj.overleaf_id,
        "overleaf_name": proj.overleaf_name or None,
        "overleaf_locked": proj.overleaf_locked,
        "notebook_id": None,
        "notebook_title": None,
        "notebook_locked": False,
        "state": "missing",  # not mounted into the container, or deleted
        "branch": None,
        "changes": None,
    }
    if proj.path.is_dir():
        from leafgit.links import current

        notebook = current(proj)["notebooklm"]
        row.update(
            notebook_id=notebook["id"] or None,
            notebook_title=notebook["title"] or None,
            notebook_locked=notebook["locked"],
        )
        try:
            status = GitManager(proj.path).status()
        except (GitError, OSError):
            row["state"] = "no git"
        else:
            changed = {*status.modified, *status.untracked, *status.staged}
            row.update(state="ok", branch=status.branch, changes=len(changed))
    return row


def _link_cell(remote_id: object, title: object, locked: object) -> str:
    if not remote_id:
        return "-"
    return f"{title or 'linked'}{' (locked)' if locked else ''}"


def _require_person() -> None:
    """Linking is the author's choice: an agent's shell has no terminal to answer on."""
    if not sys.stdin.isatty():
        console.print(
            "[red]Only the author links or unlocks a paper.[/red] Run this in a terminal, "
            "or use Settings > Active paper in the Web UI."
        )
        raise typer.Exit(code=1)


@contextlib.contextmanager
def _link_errors() -> Iterator[None]:
    from leafgit.notebooklm_bridge import NotebookLMError

    with _cli_errors(ValueError, OverleafError, NotebookLMError, RegistryError):
        yield


def _show_choices(service: str, as_json: bool) -> list[dict[str, Any]]:
    from leafgit.links import choices

    with _link_errors():
        found = choices(ProjectRegistry(), service, OverleafClient())
    if as_json:
        typer.echo(json.dumps(found, ensure_ascii=False, indent=2))
        return found
    table = Table(box=None, pad_edge=False)
    for title in ("#", "ID", "TITLE", "USED BY"):
        table.add_column(title, overflow="fold")
    for number, item in enumerate(found, 1):
        table.add_row(
            str(number),
            Text(item["id"]),
            Text(item["title"]),
            Text(", ".join(item["linked_to"]) or "-"),
        )
    console.print(table)
    return found


@overleaf_app.command("list")
def overleaf_list_cmd(
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """List the Overleaf projects of the signed-in account."""
    _show_choices("overleaf", as_json)


@nlm_app.command("list")
def nlm_list_cmd(
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """List the notebooks of the signed-in NotebookLM account."""
    _show_choices("notebooklm", as_json)


@app.command("link")
def link_cmd(
    service: str = typer.Argument(..., help="overleaf|notebooklm"),
    remote_id: str | None = typer.Argument(None, help="ID to link (default: pick from a list)."),
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Pick the paper's Overleaf project or notebook and lock it (asks in a terminal)."""
    from leafgit.links import link

    _require_person()
    proj = _get_project(project)
    if remote_id is None:
        found = _show_choices(service, False)
        number = typer.prompt(f"Number to link to '{proj.name}'", type=int)
        if not 1 <= number <= len(found):
            console.print("[red]No such number.[/red]")
            raise typer.Exit(code=1)
        remote_id = found[number - 1]["id"]
    with _link_errors():
        done = link(ProjectRegistry(), proj.name, service, remote_id, OverleafClient())
    console.print(
        f"Linked '{done['project']}' to {done['service']} '{done['title']}' "
        f"({done['id']}) and locked it.",
        markup=False,
    )


@app.command("unlock")
def unlock_cmd(
    service: str = typer.Argument(..., help="overleaf|notebooklm"),
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Allow a paper's link to be changed again (asks in a terminal)."""
    from leafgit.links import unlock

    _require_person()
    proj = _get_project(project)
    if typer.prompt(f"Type the project name to unlock its {service} link") != proj.name:
        console.print("Nothing changed.")
        raise typer.Exit(code=1)
    with _link_errors():
        unlock(ProjectRegistry(), proj.name, service)
    console.print(f"Unlocked. Link another one with: lgit link {service} -p {proj.name}")


@app.command("ps")
def ps_cmd(
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output for agents."),
) -> None:
    """List registered projects and their state, like `podman ps`."""
    reg = ProjectRegistry()
    active = reg.get_active()
    current = active.name if active else None
    rows = [_project_row(p, p.name == current) for p in reg.list_projects()]
    if as_json:
        typer.echo(json.dumps(rows, ensure_ascii=False, indent=2))
        return
    if not rows:
        console.print("No projects registered. Run `lgit register` inside a paper repo.")
        return
    table = Table(box=None, pad_edge=False)
    for title in ("NAME", "STATE", "BRANCH", "CHANGES", "OVERLEAF", "NOTEBOOK", "PATH"):
        table.add_column(title, overflow="fold")
    for row in rows:
        table.add_row(
            f"{row['name']}{' *' if row['active'] else ''}",
            str(row["state"]),
            str(row["branch"] or "-"),
            "-" if row["changes"] is None else str(row["changes"]),
            _link_cell(row["overleaf_id"], row["overleaf_name"], row["overleaf_locked"]),
            _link_cell(row["notebook_id"], row["notebook_title"], row["notebook_locked"]),
            str(row["path"]),
        )
    console.print(table)
    console.print("Work on one in this terminal: lgit attach <name>", markup=False)


@app.command("attach")
def attach_cmd(
    name: str = typer.Argument(..., help="Project to work on (see `lgit ps`)."),
) -> None:
    """Open a shell in a project: lgit commands typed there act on it. `exit` leaves."""
    try:
        proj = ProjectRegistry().get_project(name)
    except RegistryError as exc:
        console.print(f"Error: {exc}", markup=False)
        raise typer.Exit(code=1) from exc
    if not proj.path.is_dir():
        console.print(f"Error: no such folder: {proj.path}", markup=False, soft_wrap=True)
        raise typer.Exit(code=1)
    console.print(f"Attached to '{name}' in {proj.path}. Type `exit` to leave.", markup=False)
    shell = os.environ.get("SHELL") or "/bin/bash"
    subprocess.run([shell], cwd=proj.path, env={**os.environ, PROJECT_ENV: name}, check=False)
    console.print(f"Left '{name}'.", markup=False)


@app.command("language")
def language_cmd(
    language: str = typer.Argument("", help="en or vi; empty shows the current one."),
    project: str | None = typer.Option(None, "--project", "-p", help="Project name."),
    packages: bool = typer.Option(
        False, "--add-packages", help="Add the Vietnamese packages to the main .tex file."
    ),
) -> None:
    """The language the paper is written in; agents writing it are bound to it."""
    from leafgit.language import LANGUAGES, add_vietnamese_packages, has_vietnamese_setup

    try:
        from leafgit import manifest

        registry = ProjectRegistry()
        proj = registry.get_project(project)
        if language:
            if language not in LANGUAGES:
                console.print("Error: the language is 'en' or 'vi'.", markup=False)
                raise typer.Exit(code=1)
            proj = registry.update_project(proj.name, language=language)
            manifest.record(proj, "language")
    except RegistryError as exc:
        console.print(f"Error: {exc}", markup=False)
        raise typer.Exit(code=1) from exc
    console.print(f"{proj.name}: written in {LANGUAGES[proj.language]}.", markup=False)
    if proj.language != "vi":
        return
    if packages:
        problem = add_vietnamese_packages(proj.path, proj.main_tex, proj.engine)
        if problem:
            console.print(f"Error: {problem}", markup=False, soft_wrap=True)
            raise typer.Exit(code=1)
        console.print(f"Vietnamese packages are in {proj.main_tex}.", markup=False)
    elif not has_vietnamese_setup(proj.path, proj.main_tex):
        console.print(
            f"{proj.main_tex} has no Vietnamese packages: lgit language vi --add-packages",
            markup=False,
        )


@app.command("status")
def status() -> None:
    """Show active project, Git working tree status, and Overleaf session health."""
    reg = ProjectRegistry()
    active = reg.get_active()
    try:
        session_ok = OverleafClient().check_session()
        ol_status = "[green]valid[/green]" if session_ok else "[red]expired[/red]"
    except OverleafError:
        ol_status = "[yellow]unavailable[/yellow]"
    console.print(f"Overleaf session: {ol_status}")
    if active is None:
        console.print("Active project: [yellow]none[/yellow]")
        return
    console.print(f"Active project: [bold]{active.name}[/bold] ({active.local_path})")
    if not active.path.is_dir():
        # a folder moved or deleted outside LeafGit: say so instead of Git's "cannot change to"
        console.print(
            "[red]Its folder is missing.[/red] Switch with `lgit project use <name>`, or "
            f"unregister it with `lgit project remove {active.name}` (this deletes no files)."
        )
        raise typer.Exit(1)
    gm = GitManager(active.path)
    st = gm.status()
    console.print(f"Git branch: {st.branch} | clean={st.clean}")
    remote = gm.remote_state()
    if remote["ahead"] or remote["behind"]:
        console.print(f"GitHub: {remote['ahead']} to push, {remote['behind']} to pull")


@app.command("pull")
def pull(
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
    no_backup: bool = typer.Option(False, "--no-backup", help="Skip Git auto-backup before pull."),
) -> None:
    """Auto-backup local Git repo and pull latest files from Overleaf."""
    proj = _get_project(project)
    from leafgit.sync_engine import SyncEngine

    engine = SyncEngine(proj.path, proj.overleaf_id, proj.name, OverleafClient(), EventBus())
    with _cli_errors(OverleafError):
        backup_sha, files = engine.mirror_pull(backup=not no_backup)
    if backup_sha:
        console.print(f"[cyan]Created Git auto-backup commit {backup_sha}[/cyan]")
    EventBus().publish_sync(
        SyncEvent(
            event_type="overleaf_pull",
            project=proj.name,
            message=f"CLI pulled {len(files)} file(s)",
            payload={"files": files, "backup_commit": backup_sha},
        )
    )
    console.print(f"[green]Pulled {len(files)} file(s) from Overleaf into '{proj.name}'.[/green]")


def _push_to_github(gm: GitManager, project: str) -> None:
    with _git_errors():
        result = gm.publish()
    EventBus().publish_sync(
        SyncEvent(
            event_type="git_push",
            project=project,
            message=f"CLI pushed {result['branch']} to origin",
            payload=result,
        )
    )
    console.print(
        f"[green]Pushed '{result['branch']}' to origin[/green] ({result['pushed']} new commit(s))."
    )


@contextlib.contextmanager
def _git_errors() -> Iterator[None]:
    try:
        yield
    except GitError as exc:
        console.print(Text(f"Error: {exc}", style="red"))
        raise typer.Exit(code=1) from exc


@git_app.command("commit")
def git_commit_cmd(
    paths: list[str] = typer.Argument(None, help="Files to commit; all changes when left out."),
    message: str = typer.Option(..., "--message", "-m", help="Commit message."),
    push_after: bool = typer.Option(False, "--push", help="Then push the branch to GitHub."),
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Commit the paper's changes (nothing is sent to Overleaf)."""
    proj = _get_project(project)
    if not message.strip():
        console.print("[red]Error:[/red] Write a commit message.")
        raise typer.Exit(code=1)
    gm = GitManager(proj.path)
    with _git_errors():
        sha = gm.commit(message, paths=paths or None)
    if sha is None:
        console.print("Nothing to commit.")
    else:
        EventBus().publish_sync(
            SyncEvent(
                event_type="git_commit",
                project=proj.name,
                message=f"CLI committed {sha}",
                payload={"commit": sha, "pushed": False},
            )
        )
        console.print(f"[green]Committed {sha}[/green] in '{proj.name}'.")
    if push_after:
        _push_to_github(gm, proj.name)
    else:
        ahead = gm.remote_state()["ahead"]
        if ahead:
            console.print(f"{ahead} commit(s) not on GitHub yet: lgit git push")


@git_app.command("push")
def git_push_cmd(
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Push the current branch to GitHub (never forced; Overleaf is not touched)."""
    proj = _get_project(project)
    _push_to_github(GitManager(proj.path), proj.name)


@git_app.command("pull")
def git_pull_cmd(
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Merge what other computers pushed to GitHub (Overleaf is not touched)."""
    from leafgit.sync_engine import SyncEngine

    proj = _get_project(project)
    engine = SyncEngine(proj.path, proj.overleaf_id, proj.name, OverleafClient(), EventBus())
    with _git_errors():
        report = engine.pull_github()
    console.print(report.message, markup=False, soft_wrap=True)
    if report.status == "conflict":
        raise typer.Exit(code=1)


@app.command("push")
def push(
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
    message: str = typer.Option(
        "chore(leafgit): sync paper", "--message", "-m", help="Commit msg."
    ),
    no_github: bool = typer.Option(False, "--no-github", help="Skip git push to GitHub."),
    force: bool = typer.Option(
        False, "--force", help="Overwrite changes made on Overleaf since the last sync."
    ),
) -> None:
    """Commit local changes, optionally push to GitHub, and push files to Overleaf."""
    proj = _get_project(project)
    gm = GitManager(proj.path)
    commit_sha = gm.commit(message, add_all=True)
    if not no_github:
        gm.push()
    from leafgit.sync_engine import SyncEngine

    engine = SyncEngine(proj.path, proj.overleaf_id, proj.name, OverleafClient(), EventBus())
    with _cli_errors(OverleafError):
        files = engine.mirror_push(force=force)
    EventBus().publish_sync(
        SyncEvent(
            event_type="overleaf_push",
            project=proj.name,
            message=f"CLI pushed {len(files)} file(s)",
            payload={"files": files, "commit": commit_sha},
        )
    )
    console.print(f"[green]Pushed {len(files)} file(s) to Overleaf for '{proj.name}'.[/green]")
    for label, paths in (
        ("Left on Overleaf (not synced here yet)", engine.kept_remote),
        ("Changed on Overleaf, not overwritten (run sync, or --force)", engine.changed_on_overleaf),
        ("Did not arrive", engine.not_synced),
        ("Too large for Overleaf (2 MB)", engine.too_large),
        ("Git-ignored here but on Overleaf (delete there)", engine.ignored_on_overleaf),
    ):
        if paths:
            console.print(f"{label}: {', '.join(paths)}", soft_wrap=True, markup=False)
    if not engine.verified:
        console.print("Could not verify what arrived on Overleaf; run sync later.")


@app.command("export-zip")
def export_zip_cmd(
    output: Path | None = typer.Option(
        None, "--output", "-o", help="Zip to write (default: ~/Downloads)."
    ),
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Pack the paper's sources and figures to upload to Overleaf by hand (needs no sign-in)."""
    from leafgit.export import default_zip_path, export_zip

    proj = _get_project(project)
    target = output or default_zip_path(proj.name)
    with _cli_errors(OSError, ValueError, OverleafError):
        files = export_zip(proj.path, target)
    console.print(f"{len(files)} file(s) -> {target.expanduser().resolve()}", markup=False)


@app.command("compile")
def compile_cmd(
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
    engine: str | None = typer.Option(None, "--engine", "-e", help="Override LaTeX engine."),
    clean: bool = typer.Option(
        False, "--clean", help="Delete the files of earlier builds first (from scratch)."
    ),
    highlight: bool | None = typer.Option(
        None,
        "--highlight/--no-highlight",
        help="Coloured, clickable citations and bookmarks; remembered for this paper.",
    ),
) -> None:
    """Compile the active LaTeX project locally using TeX Live."""
    proj = _get_project(project)
    if highlight is not None:
        proj = ProjectRegistry().update_project(proj.name, highlight_links=highlight)
    with _cli_errors(ValueError):  # an unknown --engine
        res = LatexCompiler().compile(
            proj.path,
            main_tex=proj.main_tex,
            engine=engine or proj.engine,
            clean=clean,
            highlight=proj.highlight_links,
        )
    EventBus().publish_sync(
        SyncEvent(
            event_type="compile_finished",
            project=proj.name,
            message="CLI compile succeeded" if res.success else "CLI compile failed",
            payload={"success": res.success, "duration_ms": res.duration_ms},
        )
    )
    if not res.success:
        for err in res.errors:
            console.print(
                f"[red]ERROR[/red] ({err.file or proj.main_tex}:{err.line or '?'}): {err.message}"
            )
        raise typer.Exit(code=1)
    console.print(f"[green]Compiled successfully[/green] -> {res.pdf_path} ({res.duration_ms}ms)")


@app.command("clean")
def clean_cmd(
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Delete the build files (.aux, .bbl, .log, ...) so the next compile starts from scratch."""
    from leafgit.compiler import clean_build_files

    proj = _get_project(project)
    done = clean_build_files(proj.path)
    for name in done["removed"]:  # type: ignore[attr-defined]
        console.print(f"removed {name}")
    console.print(f"[green]Deleted {done['count']} build files[/green] ({done['bytes']} bytes)")


@app.command("sync")
def sync(
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
    direction: str = typer.Option("3way", "--direction", "-d", help="3way|pull|push|both"),
    message: str = typer.Option("chore(leafgit): sync", "--message", "-m", help="Commit message."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview incremental sync changes only."),
    no_github: bool = typer.Option(False, "--no-github", help="Skip pushing merged branch."),
) -> None:
    """Bidirectional sync (default: safe 3-way Git merge) between GitHub repo and Overleaf."""
    if direction not in {"3way", "pull", "push", "both"}:
        console.print(f"[red]Invalid direction '{direction}'. Use 3way, pull, push, or both.[/red]")
        raise typer.Exit(code=1)
    if dry_run:
        from leafgit.sync_engine import SyncEngine

        proj = _get_project(project)
        plan = SyncEngine(proj.path, proj.overleaf_id, proj.name).dry_run_plan()
        console.print(f"[bold cyan]Dry-Run Sync Plan ({proj.name})[/bold cyan]")
        console.print(f"  Push to Overleaf ({len(plan.to_push)}): {plan.to_push}")
        console.print(
            f"  Delete on Overleaf ({len(plan.to_delete_remote)}): {plan.to_delete_remote}"
        )
        console.print(f"  Only on Overleaf ({len(plan.only_remote)}): {plan.only_remote}")
        return
    if direction == "3way":
        from leafgit.sync_engine import SyncEngine

        proj = _get_project(project)
        report = SyncEngine(proj.path, proj.overleaf_id, proj.name).sync_bidirectional(
            push_github=not no_github
        )
        if report.status == "conflict":
            console.print(f"[red]CONFLICT:[/red] {report.message}")
            raise typer.Exit(code=1)
        console.print(f"[green]{report.message}[/green]")
        return
    if direction in {"pull", "both"}:
        pull(project=project, no_backup=False)
    if direction in {"push", "both"}:
        push(project=project, message=message, no_github=no_github, force=False)


@app.command("daemon")
def daemon_cmd(
    interval: int = typer.Option(300, "--interval", "-i", help="Sync interval in seconds."),
    once: bool = typer.Option(False, "--once", help="Run a single auto-sync cycle and exit."),
    no_github: bool = typer.Option(False, "--no-github", help="Skip GitHub push during sync."),
) -> None:
    """Run the background Auto-Sync Daemon (3-way merge Git <-> Overleaf)."""
    import time

    from leafgit.sync_engine import AutoSyncDaemon

    if interval < 1:
        console.print("[red]Error:[/red] --interval must be at least 1 second.")
        raise typer.Exit(code=1)

    daemon = AutoSyncDaemon()
    daemon.push_github = not no_github
    if once:
        report = daemon.run_once(push_github=not no_github)
        console.print(
            f"[green]{report.message}[/green]" if report else "[yellow]No active project.[/yellow]"
        )
        return
    console.print(f"[cyan]Starting LeafGit Auto-Sync Daemon (every {interval}s)...[/cyan]")
    while True:
        try:
            report = daemon.run_once(push_github=not no_github)
            if report:
                console.print(f"[{report.status}] {report.message}")
        except (OverleafError, GitError) as exc:
            console.print(f"[red]Error:[/red] {exc}")  # retry on the next cycle
        time.sleep(interval)


@app.command("monitor")
def monitor(
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
    events: int = typer.Option(10, "--events", "-n", help="Number of recent sync events to show."),
) -> None:
    """Display sync status dashboard, Git worktree <-> Overleaf parity, and GitTree graph."""
    proj = _get_project(project)
    gm = GitManager(proj.path)
    st = gm.status()

    console.print(f"[bold green]LeafGit Sync Monitor[/bold green] — [bold]{proj.name}[/bold]")
    console.print(
        f"Git Branch: [cyan]{st.branch}[/cyan] | "
        f"Worktree: {'[green]clean[/green]' if st.clean else '[yellow]modified[/yellow]'} "
        f"(M:{len(st.modified)} S:{len(st.staged)} ?:{len(st.untracked)})"
    )

    try:
        parity = OverleafClient().check_parity(proj.overleaf_id, proj.path)
        parity_label = (
            "[green]In Sync (1-to-1 Parity)[/green]"
            if parity.in_sync
            else f"[yellow]Diverged (local:+{len(parity.only_local)} "
            f"remote:+{len(parity.only_remote)})[/yellow]"
        )
        console.print(f"Overleaf Parity: {parity_label} | matched={len(parity.matched)}")
    except OverleafError as exc:
        console.print(f"Overleaf Parity: [red]Session expired / unavailable[/red] ({exc})")

    console.print("\n[bold]GitTree Commit Graph:[/bold]")
    for entry in gm.graph(limit=10):
        refs = f" [cyan]({entry['refs']})[/cyan]" if entry["refs"] else ""
        console.print(
            f"  [green]{entry['graph']}[/green][yellow]{entry['sha']}[/yellow]"
            f"{refs} {entry['message']} [dim]({entry['date']})[/dim]"
        )

    recent = EventBus().recent_events(limit=events)
    if recent:
        table = Table(title="Recent Sync Events")
        table.add_column("Event")
        table.add_column("Project")
        table.add_column("Message")
        for ev in reversed(recent):
            table.add_row(ev.event_type, ev.project or "-", ev.message)
        console.print(table)


@app.command("guide")
def guide_cmd(
    topic: list[str] | None = typer.Argument(None, help="Words of a section name."),
) -> None:
    """The user guide: lists the sections, or shows the ones named."""
    from rich.markdown import Markdown

    from leafgit import guide

    words = " ".join(topic or [])
    found = guide.find(words) if words else guide.sections()
    if not found:
        console.print(f"No section '{words}'. Run: lgit guide" if words else "No guide found.")
        raise typer.Exit(code=1)
    if words:
        for part in found:
            console.print(Markdown(part["text"]))
        return
    console.print("Sections of the user guide (lgit guide <name>):", markup=False)
    for part in found:
        console.print(f"  {part['id']}", markup=False, soft_wrap=True)


@app.command("help")
def help_cmd(
    name: str = typer.Argument("", help="A skill or command to explain."),
) -> None:
    """Explain LeafGit's chat commands and skills."""
    from leafgit.help import help_groups

    try:
        repo = ProjectRegistry().get_project(None).path
    except (RegistryError, ValueError):
        repo = None
    shown = 0
    for group in help_groups(repo):
        items = [i for i in group["items"] if not name or i["name"].lstrip("/") == name.lstrip("/")]
        if not items:
            continue
        console.print(f"\n{group['title']}", markup=False, style="bold")
        for item in items:
            shown += 1
            console.print(f"  {item['name']}", markup=False, style="cyan")
            console.print(f"    {item['does']}\n    When: {item['when']}", markup=False)
    if not shown:
        console.print(f"No skill or command named '{name}'. Run: lgit help", markup=False)
        raise typer.Exit(code=1)


@app.command("ui")
def ui(
    host: str = typer.Option("127.0.0.1", "--host", help="Bind host."),
    port: int = typer.Option(8765, "--port", min=1, max=65535, help="Bind port."),
) -> None:
    """Start the LeafGit Web IDE & Sync Dashboard server."""
    os.environ.pop(PROJECT_ENV, None)  # the Web UI follows its own project picker
    os.environ["LEAFGIT_BIND_HOST"] = host
    uvicorn.run("leafgit.web.app:app", host=host, port=port, reload=False)


@app.command("mcp")
def mcp_cmd() -> None:
    """Start the LeafGit FastMCP server over stdio."""
    run_mcp_server()


@app.command("config")
def config_cmd(
    device: str | None = typer.Option(None, "--device", help="Device name (home-pc / laptop)."),
    role: str | None = typer.Option(None, "--role", help="Node role: primary or secondary."),
) -> None:
    """View or configure this machine's device name and Overleaf sync role."""
    from leafgit.agent_sessions import get_device_id

    reg = ProjectRegistry()
    if role is not None and role not in {"primary", "secondary"}:
        console.print("[red]Error:[/red] --role must be 'primary' or 'secondary'.")
        raise typer.Exit(code=1)
    if device is not None or role is not None:
        cfg = reg.set_node_config(device_name=device, node_role=role)  # type: ignore[arg-type]
    else:
        cfg = reg.get_node_config()
    eff_dev = cfg.get("device_name") or get_device_id()
    console.print(f"Device: [cyan]{eff_dev}[/cyan] | Role: [green]{cfg.get('node_role')}[/green]")


@remote_app.command("list")
def remote_list(
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """List live /remote-control URLs published in .paper_materials/agent_sessions/."""
    from leafgit.agent_sessions import load_active_remotes

    proj = _get_project(project)
    remotes = load_active_remotes(proj.path)
    if not remotes:
        console.print("[yellow]No active /remote-control sessions published yet.[/yellow]")
        return
    table = Table(title=f"Active Remote-Control Sessions — {proj.name}")
    table.add_column("Provider", style="cyan")
    table.add_column("Device")
    table.add_column("Model")
    table.add_column("URL", style="green")
    for prov, info in remotes.items():
        table.add_row(
            prov,
            str(info.get("device_id") or "-"),
            str(info.get("model_name") or "-"),
            str(info.get("url") or ""),
        )
    console.print(table)


@remote_app.command("publish")
def remote_publish(
    provider: str = typer.Argument(..., help="Provider: claude, agy, or codex."),
    url: str = typer.Argument(..., help="Live /remote-control web URL."),
    model: str | None = typer.Option(None, "--model", "-m", help="Active model ID."),
    push: bool = typer.Option(False, "--push", help="Commit & push active_remotes.json to GitHub."),
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Publish a live /remote-control URL to the paper repo so Laptop can open it in 1 click."""
    from leafgit.agent_sessions import get_device_id, save_active_remote

    reg = ProjectRegistry()
    proj = _get_project(project)
    dev = reg.get_node_config().get("device_name") or get_device_id()
    with _cli_errors(ValueError):
        entry = save_active_remote(
            repo_path=proj.path,
            provider=provider,
            url=url,
            device_id=dev,
            model_name=model,
        )
    console.print(f"[green]Published {provider} remote URL ({dev}):[/green] {entry['url']}")
    if push:
        gm = GitManager(proj.path)
        gm.commit(f"chore(remote): publish {provider} remote-control URL from {dev}")
        gm.push()


@remote_app.command("open")
def remote_open(
    provider: str = typer.Argument("claude", help="Provider: claude, agy, or codex."),
    pull: bool = typer.Option(False, "--pull", help="Run git pull before reading active remotes."),
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Print the latest live /remote-control URL for quick 1-click launch on Remote Laptop."""
    from leafgit.agent_sessions import load_active_remotes

    proj = _get_project(project)
    if pull:
        GitManager(proj.path).pull()
    remotes = load_active_remotes(proj.path)
    entry = remotes.get(provider)
    if not entry:
        console.print(f"[red]No active remote URL published for '{provider}'.[/red]")
        raise typer.Exit(code=1)
    console.print(f"[green]{provider} ({entry.get('device_id')}):[/green] {entry['url']}")


@remote_app.command("init-hooks")
def remote_init_hooks(
    url: str = typer.Option("http://localhost:8765", "--url", help="LeafGit server base URL."),
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Install /leafgit-remote slash command and stdlib Claude Code real-time hooks into repo."""
    from leafgit.remote_bridge import install_remote_command_and_hooks

    proj = _get_project(project)
    with _cli_errors(ValueError):
        res = install_remote_command_and_hooks(proj.path, leafgit_url=url)
    console.print(
        f"[green]Installed /leafgit-remote & hooks for '{proj.name}':[/green]\n"
        f"  Command:  {res['command_file']}\n"
        f"  Hook:     {res['hook_script']}\n"
        f"  Settings: {res['settings_file']}\n"
        f"  Target:   {res['leafgit_url']}/api/remote-sync/event"
    )


@app.command("bootstrap")
def bootstrap_cmd(
    repo_url: str = typer.Argument(..., help="GitHub repository URL or local path to clone."),
    dest_dir: Path | None = typer.Option(None, "--dir", help="Destination folder to clone into."),
    name: str | None = typer.Option(None, "--name", help="Project name to register."),
    overleaf_id: str = typer.Option("local_only", "--overleaf-id", help="Linked Overleaf ID."),
) -> None:
    """One-command Laptop bootstrap: clone paper repo, register project & hydrate AI sessions."""
    import subprocess

    from leafgit.agent_sessions import AgentSessionStore, load_active_remotes

    clean_url = repo_url.strip()
    if not clean_url or clean_url.startswith("-"):
        console.print("[red]Error:[/red] Invalid repository URL or path.")
        raise typer.Exit(code=1)

    inferred = Path(clean_url.rstrip("/")).stem
    proj_name = name or inferred
    target = (dest_dir or (Path.cwd() / proj_name)).expanduser().resolve()
    try:
        subprocess.run(
            ["git", "clone", "--", clean_url, str(target)],
            check=True,
            capture_output=True,
            text=True,
            timeout=120,
        )
    except subprocess.CalledProcessError as exc:
        detail = _redact_url_creds((exc.stderr or exc.stdout or str(exc)).strip())
        console.print(f"[red]Error:[/red] git clone failed: {detail}")
        raise typer.Exit(code=1) from exc
    except (OSError, subprocess.TimeoutExpired) as exc:
        console.print(f"[red]Error:[/red] git clone failed: {_redact_url_creds(str(exc))}")
        raise typer.Exit(code=1) from exc

    reg = ProjectRegistry()
    with _cli_errors(ProjectAlreadyExistsError, ValueError):
        reg.add_project(name=proj_name, local_path=target, overleaf_id=overleaf_id)
        reg.set_active(proj_name)
    stats = AgentSessionStore().hydrate_from_repo(target, proj_name)
    remotes = load_active_remotes(target)
    console.print(
        f"[green]Bootstrapped '{proj_name}'[/green] -> {target} "
        f"(hydrated {stats['imported']} sessions, {len(remotes)} active remote(s))"
    )


@repo_app.command("init-lfs")
def repo_init_lfs(
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Configure Git LFS for large files in .paper_materials/ and others/."""
    proj = _get_project(project)
    attrs = proj.path / ".gitattributes"
    rules = [
        ".paper_materials/**/*.pdf filter=lfs diff=lfs merge=lfs -text",
        ".paper_materials/**/*.png filter=lfs diff=lfs merge=lfs -text",
        ".paper_materials/**/*.webp filter=lfs diff=lfs merge=lfs -text",
        ".paper_materials/**/*.csv filter=lfs diff=lfs merge=lfs -text",
    ]
    rules += [
        f"others/**/*.{suffix} filter=lfs diff=lfs merge=lfs -text"
        for suffix in [
            "bin",
            "csv",
            "gz",
            "h5",
            "mat",
            "npy",
            "npz",
            "parquet",
            "pdf",
            "pkl",
            "png",
            "tar",
            "zip",
        ]
    ]
    existing = attrs.read_text(encoding="utf-8", errors="replace") if attrs.is_file() else ""
    to_add = [r for r in rules if r not in existing]
    if to_add:
        prefix = existing + ("\n" if existing and not existing.endswith("\n") else "")
        atomic_write_text(attrs, prefix + "\n".join(to_add) + "\n")
    console.print(f"[green]Git LFS rules ready in {attrs} ({len(to_add)} added).[/green]")


def _layout_targets(path: Path | None, project: str | None, every: bool) -> list[tuple[Path, str]]:
    """(repo folder, main file) pairs: all projects, one project, or the repo around `path`."""
    if every:
        return [(p.path, p.main_tex) for p in ProjectRegistry().list_projects()]
    if project:
        proj = _get_project(project)
        return [(proj.path, proj.main_tex)]
    here = (path or Path.cwd()).expanduser().resolve()
    root = next((f for f in (here, *here.parents) if (f / ".git").exists()), here)
    known = {p.path: p.main_tex for p in ProjectRegistry().list_projects()}
    return [(root, known.get(root, "main.tex"))]


@repo_app.command("init")
def repo_init_cmd(
    path: Path | None = typer.Argument(None, help="Repo folder (default: here)."),
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
    title: str = typer.Option("", "--title", help="Title for a new main.tex."),
    kind: str = typer.Option("paper", "--type", help="paper|thesis, for a new project."),
) -> None:
    """Add what the standard paper tree lacks; existing files are never changed or moved."""
    from leafgit.repo_layout import ProjectKind, RepoLayoutError, init_layout

    root, main_tex = _layout_targets(path, project, False)[0]
    with _cli_errors(RepoLayoutError, OSError, UnicodeDecodeError):
        created = init_layout(root, title, main_tex, cast(ProjectKind, kind))
    for rel in created:
        console.print(f"  + {rel}", markup=False)
    console.print(f"[green]Standard layout ready[/green] ({len(created)} added or extended).")


@repo_app.command("check")
def repo_check_cmd(
    path: Path | None = typer.Argument(None, help="Repo folder (default: here)."),
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
    every: bool = typer.Option(False, "--all", help="Check every registered project."),
    strict: bool = typer.Option(False, "--strict", help="Fail on warnings too."),
) -> None:
    """Report where a paper repo differs from the standard tree (exit code 1 on errors)."""
    from leafgit.repo_layout import RepoLayoutError, check_layout

    failed = False
    for root, main_tex in _layout_targets(path, project, every):
        console.print(f"{root}", markup=False, soft_wrap=True)
        try:
            found = check_layout(root, main_tex)
        except (RepoLayoutError, OSError) as exc:
            console.print(f"  error: {exc}", markup=False, soft_wrap=True)
            failed = True
            continue
        for item in found:
            line = f"  {item.level}: {item.path}: {item.message}"
            console.print(line, markup=False, soft_wrap=True)
        if not found:
            console.print("  matches the standard layout")
        failed = failed or any(strict or item.level == "error" for item in found)
    if failed:
        raise typer.Exit(code=1)


@latex_app.command("outline")
def latex_outline_cmd(
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Sections, figures, tables and labels with file:line."""
    from leafgit import latex_tools

    proj = _get_project(project)
    for item in latex_tools.outline(proj.path, proj.main_tex):
        indent = "  " * min(item["level"], 6)
        label = f"{indent}{item['kind']}: {item['title']}"
        console.print(f"{label}  [{item['file']}:{item['line']}]", markup=False, soft_wrap=True)


@latex_app.command("problems")
def latex_problems_cmd(
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Errors and warnings of the last compile (exit code 1 when there are errors)."""
    from leafgit import latex_tools

    proj = _get_project(project)
    report = latex_tools.problems(proj.path, proj.main_tex)
    if not report["log_found"]:
        console.print("No compile log yet: run `lgit compile` first.", markup=False)
        raise typer.Exit(code=1)
    for item in report["problems"]:
        where = f"{item['file'] or '?'}:{item['line'] or '?'}"
        console.print(
            f"{item['severity']}: {where}: {item['message']}", markup=False, soft_wrap=True
        )
    console.print(f"{report['errors']} error(s), {report['warnings']} warning(s)", markup=False)
    if report["errors"]:
        raise typer.Exit(code=1)


@latex_app.command("lint")
def latex_lint_cmd(
    file: str | None = typer.Argument(None, help="File to check (default: the whole document)."),
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Check the sources without compiling (exit code 1 when there are errors)."""
    from leafgit import latex_tools
    from leafgit.latex_lint import lint

    proj = _get_project(project)
    root = proj.path.resolve()
    files = [file] if file else latex_tools.source_files(root, proj.main_tex)
    errors = total = 0
    for rel in files:
        path = (root / rel).resolve()
        if not path.is_file() or not path.is_relative_to(root):
            console.print(f"File not found: {rel}", markup=False)
            raise typer.Exit(code=1)
        text = path.read_text(encoding="utf-8", errors="replace")
        for item in lint(root, proj.main_tex, rel, text):
            total += 1
            errors += item["severity"] == "error"
            hint = f" ({item['suggestion']})" if item["suggestion"] else ""
            where = f"{rel}:{item['line']}:{item['column']}"
            console.print(
                f"{item['severity']}: {where}: {item['message']}{hint}",
                markup=False,
                soft_wrap=True,
            )
    console.print(f"{errors} error(s), {total} problem(s)", markup=False)
    if errors:
        raise typer.Exit(code=1)


@latex_app.command("spell")
def latex_spell_cmd(
    file: str | None = typer.Argument(None, help="File to check (default: the whole document)."),
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
    add: str = typer.Option("", "--add", help="Add a word to the paper's own dictionary."),
) -> None:
    """Check the spelling (English and Vietnamese) of the prose."""
    from leafgit import latex_tools, spelling

    proj = _get_project(project)
    root = proj.path.resolve()
    total = 0
    with _cli_errors(spelling.SpellingError):
        if add:
            spelling.add_word(root, add)
            console.print(f"Added '{add}' to {spelling.PERSONAL}", markup=False)
            return
        for rel in [file] if file else latex_tools.source_files(root, proj.main_tex):
            path = (root / rel).resolve()
            if not path.is_file() or not path.is_relative_to(root):
                console.print(f"File not found: {rel}", markup=False)
                raise typer.Exit(code=1)
            text = path.read_text(encoding="utf-8", errors="replace")
            for item in spelling.check(root, text, proj.language):
                total += 1
                ideas = ", ".join(item["suggestions"])
                console.print(
                    f"{rel}:{item['line']}:{item['column']}: {item['word']}"
                    f" ({item['language']}){': ' + ideas if ideas else ''}",
                    markup=False,
                    soft_wrap=True,
                )
    console.print(f"{total} misspelt word(s)", markup=False)


@latex_app.command("wordcount")
def latex_wordcount_cmd(
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Words in the prose, per file and in total."""
    from leafgit import latex_tools

    proj = _get_project(project)
    report = latex_tools.word_count(proj.path, proj.main_tex)
    for rel, count in report["files"].items():
        console.print(f"{count:6d}  {rel}", markup=False)
    console.print(f"{report['words']:6d}  total", markup=False)


@nlm_app.command("status")
def nlm_status_cmd(
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Show bound NotebookLM notebook, notebooklm-py CLI status, synced sources & Q&A cache."""
    from leafgit.notebooklm_bridge import NotebookLMBridge

    proj = _get_project(project)
    st = NotebookLMBridge(proj.path).status()
    cli_lbl = "[green]installed[/green]" if st["cli_installed"] else "[yellow]missing[/yellow]"
    nb_lbl = (
        f"[green]{st['notebook_title']}[/green] ({st['notebook_id']})"
        if st["bound"]
        else "[yellow]not bound[/yellow]"
    )
    console.print(f"NotebookLM CLI (notebooklm-py): {cli_lbl}")
    console.print(f"Bound Notebook:                 {nb_lbl}")
    console.print(
        f"Synced Sources: {st['synced_source_count']} | Cached Q&A: {st['cached_qa_count']}"
    )


@nlm_app.command("bind")
def nlm_bind_cmd(
    notebook_id: str = typer.Argument(..., help="Google NotebookLM notebook ID."),
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Same as `lgit link notebooklm <id>`."""
    link_cmd("notebooklm", notebook_id, project)


@nlm_app.command("sync")
def nlm_sync_cmd(
    direction: str = typer.Option(
        "both", "--direction", "-d", help="Sync direction: both (2-way), pull, or push."
    ),
    no_bib: bool = typer.Option(False, "--no-bib", help="Skip extracting URLs from *.bib files."),
    materials: bool = typer.Option(
        False, "--materials", help="Also upload PDFs/Markdown/CSV from .paper_materials/."
    ),
    pull_to_bib: bool = typer.Option(
        False, "--pull-to-bib", help="Append newly pulled NotebookLM web URLs into refs.bib."
    ),
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """2-way sync sources between LeafGit (refs.bib/.paper_materials) and bound NotebookLM."""
    from leafgit.notebooklm_bridge import NotebookLMBridge, NotebookLMError

    proj = _get_project(project)
    if pull_to_bib:
        _bib_write_allowed(proj, "refs.bib")
    with _cli_errors(ValueError, NotebookLMError):
        res = NotebookLMBridge(proj.path).sync_sources(
            sync_bib_urls=not no_bib,
            sync_materials=materials,
            direction=direction,
            pull_to_bib=pull_to_bib,
        )
    console.print(
        f"[green]NotebookLM 2-way sync ({res['direction']}):[/green] "
        f"{len(res['pulled'])} pulled, {len(res['added'])} pushed, "
        f"{len(res['removed_remote'])} pruned, {len(res['errors'])} errors."
    )
    for src in res.get("matched_by_name", []):
        _say(f"Not uploaded, the notebook has a file of this name (contents not compared): {src}")
    for err in res["errors"]:
        _say(f"{err['source']}: {err['error']}")


@nlm_app.command("ask")
def nlm_ask_cmd(
    question: str = typer.Argument(..., help="Grounded literature question to ask NotebookLM."),
    keys: list[str] = typer.Option([], "--key", "-k", help="Only this citation key; repeatable."),
    after: str = typer.Option("", "--after", help="Go on from the answer with this ID."),
    no_cache: bool = typer.Option(False, "--no-cache", help="Bypass local Q&A cache."),
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """Query the paper's bound NotebookLM via notebooklm-py and print grounded answer."""
    from leafgit.notebooklm_bridge import NotebookLMBridge, NotebookLMError
    from leafgit.ref_query import RefQuery

    proj = _get_project(project)
    with _cli_errors(ValueError, NotebookLMError):
        papers = RefQuery(proj.path, proj.path / "refs.bib").sources_of(keys) if keys else []
        res = NotebookLMBridge(proj.path).query(question, not no_cache, papers, after)
    if res.degraded:
        console.print(res.answer, markup=False)
        return
    tag = "[cyan](cached)[/cyan]" if res.cached else "[green](live notebooklm-py)[/green]"
    console.print(tag)
    _say(res.named)
    _say(f"\nTo go on from this answer: --after {res.id}")


@app.command("worktrees")
def worktrees_cmd(
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
) -> None:
    """List all attached Git worktrees and flag sibling branches with newer .tex edits."""
    proj = _get_project(project)
    wts = GitManager(proj.path).list_worktrees()
    for wt in wts:
        role = "[bold green]YOU[/bold green]" if wt["is_current"] else "[cyan]AGENT/WT[/cyan]"
        console.print(
            f"{role} {wt['branch']} ({wt['head_sha']}) — {wt['freshness']} "
            f"(+{wt['ahead']}/-{wt['behind']})"
        )


@app.command("up")
def up_cmd(
    port: int | None = typer.Option(None, "--port", min=1, max=65535, help="Port (default 8765)."),
) -> None:
    """Start the Web IDE and MCP server in the background, on localhost only."""
    from leafgit import server

    with _cli_errors(server.ServiceError):
        port = server.up(port)
    if server.SKILLS_INSTALLER.is_file() and (Path.home() / ".agents/global-skills").is_dir():
        subprocess.run([str(server.SKILLS_INSTALLER)], capture_output=True, check=False)
    console.print(f"Web UI: {server.url(port)}", soft_wrap=True)
    console.print(f"MCP:    {server.url(port)}/mcp", soft_wrap=True)
    if server.auth_token():
        _say("Server mode is on: open the Web UI with `lgit serve open`.")


@app.command("down")
def down_cmd() -> None:
    """Stop the background server (waits for a running sync)."""
    from leafgit import server

    with _cli_errors(server.ServiceError):
        stopped = server.down()
    console.print("Stopped." if stopped else "It was not running.")


@contextlib.contextmanager
def _remote_errors() -> Iterator[None]:
    from leafgit import server
    from leafgit.remote import RemoteError

    try:
        yield
    except (RemoteError, server.ServiceError, RegistryError) as exc:
        _say(f"Error: {exc}")  # may quote ssh, which is not Rich markup
        raise typer.Exit(code=1) from exc


@serve_app.command("on")
def serve_on_cmd() -> None:
    """Require a token and (re)start the server, so a laptop can connect over SSH."""
    from leafgit import server

    with _remote_errors():
        port = server.serve_on()
    _say(f"Server mode is on, port {port}.")
    _say(f"Web UI, API and MCP over HTTP now need the token in {server.token_file()}")
    _say("On this PC, open the Web UI with `lgit serve open`.")
    _say("Check this PC with `lgit serve status`.")


@serve_app.command("off")
def serve_off_cmd() -> None:
    """Stop requiring the token (a running server is restarted)."""
    from leafgit import server

    with _remote_errors():
        restarted = server.serve_off()
    _say("Server mode is off." + (" The server was restarted." if restarted else ""))


@serve_app.command("share")
def serve_share_cmd(
    lan: str = typer.Argument("", metavar="[on|off]", help="Share with the Wi-Fi or LAN, or stop."),
    qr: bool = typer.Option(True, "--qr/--no-qr", help="Print the QR codes too."),
) -> None:
    """Links and QR codes for a phone or laptop (no SSH). Tailscale and ZeroTier are always open;
    the Wi-Fi or LAN needs `on`, which also ends the earlier links of that network."""
    from leafgit import server
    from leafgit.mesh_share import build_share_status, qr_text, set_sharing

    if lan not in ("", "on", "off"):
        _say("Use `lgit serve share`, `lgit serve share on` or `lgit serve share off`.")
        raise typer.Exit(code=2)
    if lan:
        if not sys.stdin.isatty():
            _say("Opening LeafGit to a network is yours to decide: run this in a terminal.")
            raise typer.Exit(code=1)
        set_sharing(lan == "on")
    if lan == "on":
        with _remote_errors():
            server.up()  # over SSH, one command is enough
    state = server.running()
    port = int(state["port"]) if state else server.DEFAULT_PORT
    status = build_share_status(port, server_token=server.auth_token())
    if not status["links"]:
        _say("No Tailscale, ZeroTier, or LAN IPv4 addresses detected on this machine.")
        return
    for item in status["links"]:
        closed = "closed; `lgit serve share on` opens it"
        _say(f"  [{item['label']}] ({item['interface']}) {item['url'] or closed}")
        if qr and item["url"]:
            _say(qr_text(item["url"]))
    if not state:
        _say("LeafGit is not running: start it with `lgit up`.")
    if status["lan_shared"]:
        _say("Who has a link with a token can use the Web IDE and its terminal: keep it private.")


@serve_app.command("open")
def serve_open_cmd() -> None:
    """Open the Web UI in this PC's own browser, signed in with the token."""
    from leafgit import platforms, remote, server

    with _remote_errors():
        port = server.up()
    page = server.login_page(port).as_uri() if server.auth_token() else server.url(port)
    remote.host_output(platforms.open_command(page))
    _say(f"If no browser opened, open this in it: {page}")


@serve_app.command("status")
def serve_status_cmd(
    as_json: bool = typer.Option(False, "--json", help="What `lgit connect` reads."),
) -> None:
    """Check this PC and print what to run; no system setting is changed."""
    from leafgit import remote

    with _remote_errors():
        info = remote.serve_info()
    if as_json:
        typer.echo(json.dumps(info))
        return
    user = getpass.getuser()
    _say(f"Server mode: {'on' if info['serve'] else 'off (`lgit serve on`)'}")
    port = f"port {info['port']}" if info["port"] else "stopped"
    _say(f"Server:      {port}")
    for what, fine, fix in remote.serve_checks(user):
        _say(f"{'ok     ' if fine else 'MISSING'} {what}" + ("" if fine else f"  ->  {fix}"))
    _say("Not checked: that this PC never sleeps.")
    _say(f"On the laptop: ssh-copy-id {user}@<this PC>, then `lgit connect add <name>`.")


@serve_app.command("token", hidden=True)
def serve_token_cmd() -> None:
    """Print the token; `lgit connect` reads it through SSH."""
    from leafgit import server

    if not server.auth_token():
        _say("Server mode is off: run `lgit serve on`.")
        raise typer.Exit(code=1)
    typer.echo(server.auth_token())


@serve_app.command("projects", hidden=True)
def serve_projects_cmd() -> None:
    """The projects as JSON, for a laptop's project picker."""
    from leafgit import remote

    with _remote_errors():
        typer.echo(json.dumps(remote.local_projects(None)))


@serve_app.command("import-cookies", hidden=True)
def serve_import_cookies_cmd(provider: str = typer.Argument(...)) -> None:
    """Test and store a browser session read from stdin; a laptop sends it through SSH."""
    from leafgit import remote
    from leafgit.desktop import Desktop, DesktopError

    try:
        Desktop().import_cookies(provider, sys.stdin.read())
    except DesktopError as exc:
        _say(str(exc))
        raise typer.Exit(code=remote.REJECTED) from exc


def _scan_file() -> Path:
    return get_default_config_dir() / "status" / "remote_scan.json"


def _print_found(found: list[dict[str, Any]]) -> None:
    row = "{:<3} {:<10} {:<20} {:<24} {:<10} {}"
    _say(row.format("#", "NETWORK", "MACHINE", "ADDRESS", "SSH", "LEAFGIT"))
    for number, entry in enumerate(found, 1):
        name = "".join(ch for ch in entry["name"] if ch.isprintable()) or "(unknown)"
        version = "".join(ch for ch in entry["leafgit"] if ch.isprintable()) or "?"
        if entry["running"]:
            version += " (server running)"
        ssh = entry["ssh"] if entry["online"] else "offline"
        _say(row.format(number, entry["network"], name, entry["address"], ssh, version))


@connect_app.command("scan")
def connect_scan_cmd() -> None:
    """Look for machines on Tailscale and ZeroTier."""
    from leafgit import remote

    _say("Scanning Tailscale and ZeroTier...")
    found = remote.scan()
    atomic_write_text(_scan_file(), json.dumps(found))
    if not found:
        _say("Nothing found. Add one by hand: lgit connect add <name> --address <address>")
        return
    _print_found(found)
    _say("Save one with: lgit connect add <name>")


@connect_app.command("add")
def connect_add_cmd(
    name: str = typer.Argument(..., help="A short name for the server."),
    address: str = typer.Option("", "--address", help="Host name or IP; else pick from the scan."),
    user: str = typer.Option("", "--user", help="SSH user (default: yours)."),
    toolbox: str = typer.Option("ai-agents", "--toolbox", help="Toolbox with LeafGit there."),
) -> None:
    """Save a server, picked from the last scan or given by address."""
    from leafgit import remote

    network = "manual"
    if not address:
        try:
            found = json.loads(_scan_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            found = []
        if not found:
            _say("Run `lgit connect scan` first, or give --address.")
            raise typer.Exit(code=1)
        _print_found(found)
        number = typer.prompt("Number", type=int)
        if not 1 <= number <= len(found):
            _say("No such number.")
            raise typer.Exit(code=1)
        address, network = found[number - 1]["address"], found[number - 1]["network"]
        user = user or typer.prompt("SSH user", default=getpass.getuser())
    with _remote_errors():
        added = remote.add_remote(None, name, address, user or getpass.getuser(), network, toolbox)
    _say(f"Saved {added.name}: {added.user}@{added.address}, local port {added.port}.")
    _say(f"No SSH key there yet? Run: ssh-copy-id {added.user}@{added.address}")
    _say(f"Then: lgit connect {added.name}")


@connect_app.command("list")
def connect_list_cmd() -> None:
    """Saved servers and whether they are connected."""
    from leafgit import remote

    with _remote_errors():
        saved = remote.list_remotes(None)
        for r in saved:
            state = remote.status(None, r.name)
            shown = state["url"] if state["connected"] else state["error"] or "not connected"
            _say(f"{r.name:<16} {r.user}@{r.address} ({r.network}, {r.toolbox})  {shown}")
    if not saved:
        _say("No servers yet: lgit connect scan")


@connect_app.command("stop")
def connect_stop_cmd(name: str = typer.Argument(...)) -> None:
    """Close the tunnel; jobs on the server keep running."""
    from leafgit import remote

    with _remote_errors():
        remote.disconnect(None, name)
    _say(f"Disconnected from {name}.")


@connect_app.command("remove")
def connect_remove_cmd(name: str = typer.Argument(...)) -> None:
    """Disconnect and forget a server."""
    from leafgit import remote

    with _remote_errors():
        remote.remove_remote(None, name)
    _say(f"Removed {name}.")


@connect_app.command("login")
def connect_login_cmd(
    name: str = typer.Argument(..., help="A saved server."),
    service: str = typer.Argument(..., help="overleaf or notebooklm."),
) -> None:
    """Sign a server in to Overleaf or NotebookLM with this machine's Firefox."""
    from leafgit import remote

    labels = {"overleaf": "Overleaf", "notebooklm": "NotebookLM"}
    if service not in labels:
        _say("Choose overleaf or notebooklm.")
        raise typer.Exit(code=2)
    with _remote_errors():
        remote.get_remote(None, name)
    _browser_sign_in(service, labels[service], name)


@connect_app.command("open", hidden=True)
def connect_open_cmd(
    name: str = typer.Argument(...),
    browser: bool = typer.Option(True, "--browser/--no-browser", help="Open the Web UI."),
) -> None:
    """Connect to a saved server and open its Web UI (`lgit connect <name>`)."""
    from leafgit import platforms, remote

    with _remote_errors():
        address = remote.connect(None, name)["url"]
        warning = remote.version_warning(remote.status(None, name)["version"])
    if warning:
        _say(f"Warning: {warning}")
    _say(f"Connected. Web UI of {name}: {address}")
    if browser:
        remote.host_output(platforms.open_command(address))


@app.command("memory")
def memory_cmd(
    name: str | None = typer.Argument(None, help="Print one memory file, e.g. DECISIONS."),
    project: str | None = typer.Option(None, "--project", "-p", help="Target project name."),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """Show the paper's agent memory (.agents/): entries, timeline, skills and tickets."""
    from leafgit.memory_view import overview

    proj = _get_project(project)
    data = overview(proj.path)
    if name:
        wanted = name.removesuffix(".md").upper()
        data["files"] = [f for f in data["files"] if f["name"].upper() == wanted]
        if not data["files"]:
            console.print(Text(f"Error: no memory file named '{name}'.", style="red"))
            raise typer.Exit(code=1)
    if as_json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return
    if not data["present"]:
        console.print("This paper has no .agents/ memory. `lgit new` creates one.")
        return
    if name:
        _print_memory_file(data["files"][0])
        return
    _print_memory_overview(proj.name, data)


def _print_memory_file(memory: dict[str, Any]) -> None:
    console.print(Text(f"{memory['path']}  ({len(memory['entries'])} entries)", style="bold"))
    for entry in memory["entries"]:
        console.print(Text(f"• {entry['title']}", style="cyan"))
        if entry["body"]:
            console.print(Text("  " + entry["body"].replace("\n", "\n  ")))


def _print_memory_overview(project: str, data: dict[str, Any]) -> None:
    # Text objects: the memory is written by agents and must not be read as Rich markup.
    most = max([len(f["entries"]) for f in data["files"]] or [1]) or 1
    table = Table("File", "Entries", "", "Updated", title=f"Agent memory of {project}")
    for memory in data["files"]:
        count = len(memory["entries"])
        bar = "█" * round(20 * count / most)
        table.add_row(Text(memory["name"]), str(count), Text(bar, style="green"), memory["updated"])
    console.print(table)
    tickets = ", ".join(f"{n} {status}" for status, n in sorted(data["tickets"].items()))
    console.print(Text(f"Tickets: {tickets or 'none'}"))
    if data["skills"]:
        console.print(Text("Skills:  " + ", ".join(s["name"] for s in data["skills"])))
    if data["timeline"]:
        console.print(Text("Timeline", style="bold"))
        for event in data["timeline"][:15]:
            console.print(Text(f"  {event['date']} ┤ {event['file']:<10} {event['title']}"))


@app.command("info")
def info_cmd() -> None:
    """Versions of LeafGit, TeX Live, plugins, tools and agents, and the server state."""
    from leafgit import sysinfo

    for line in sysinfo.lines(sysinfo.collect()):
        _say(line)


@app.command("logs")
def logs_cmd(
    follow: bool = typer.Option(False, "--follow", "-f", help="Keep printing."),
) -> None:
    """Show the server log."""
    from leafgit import server

    if not server.log_file().is_file():
        console.print("No log yet.")
        return
    subprocess.run(["tail", "-n", "100", *(["-f"] if follow else []), str(server.log_file())])


@app.command("update")
def update_cmd(
    check_only: bool = typer.Option(False, "--check", help="Only say whether one exists."),
    tex: bool = typer.Option(True, "--tex/--no-tex", help="Also update the TeX Live packages."),
    with_plugins: bool = typer.Option(
        True, "--plugins/--no-plugins", help="Also offer newer overleaf and notebooklm."
    ),
) -> None:
    """Update LeafGit, TeX Live and the plugins (asks first, and for the password)."""
    from leafgit import __version__, plugins, updates
    from leafgit.server import ServiceError

    with _cli_errors(updates.UpdateError, ServiceError):
        if check_only:
            version = updates.latest_release()[0]
            console.print(f"Installed {__version__}, newest release {version}.")
            pending = updates.tex_pending(refresh=True) if tex else None
            if pending is not None:
                console.print(f"TeX Live {updates.tex_year()}: {pending} package update(s).")
            for row in plugins.report() if with_plugins else []:
                console.print(
                    f"{row['name']} {row['version']}, newest {row['latest'] or 'unknown'}.",
                    soft_wrap=True,
                )
        else:
            updates.update(_say, tex, _confirm if with_plugins else None)


def _say(text: str) -> None:
    console.print(text, markup=False, soft_wrap=True)


def _confirm(question: str) -> bool:
    return typer.confirm(question, default=False)


@plugin_app.command("list")
def plugin_list_cmd() -> None:
    """Which overleaf and notebooklm are in use."""
    from leafgit import plugins

    for name in plugins.NAMES:
        found = plugins.plugin(name)
        if not found.version:
            _say(f"{name}: not packaged (development checkout)")
            continue
        source = "updated from its project" if found.updated else "shipped with LeafGit"
        _say(f"{name} {plugins.short(found.version)} ({source})")


@plugin_app.command("update")
def plugin_update_cmd(
    name: str | None = typer.Argument(None, help="overleaf or notebooklm (default: both)."),
) -> None:
    """Install the newest version a plugin's own project publishes, after asking."""
    from leafgit import plugins, updates

    if not updates.update_plugins(_say, _confirm, (name,) if name else plugins.NAMES):
        raise typer.Exit(1)


@plugin_app.command("reset")
def plugin_reset_cmd(name: str = typer.Argument(..., help="overleaf or notebooklm.")) -> None:
    """Go back to the version shipped with LeafGit."""
    from leafgit import plugins

    with _cli_errors(plugins.PluginError):
        plugins.reset(name)
    _say(f"{name} is back to the shipped version.")


@app.command("register")
def register_cmd(
    path: Path = typer.Argument(Path("."), help="Folder in the repo (default: here)."),
    name: str = typer.Option("", "--name", help="Project name (default: folder name)."),
    overleaf_id: str = typer.Option("", "--overleaf-id", help="Overleaf project ID."),
) -> None:
    """Add the Git repo you are in to LeafGit's projects."""
    with _cli_errors(RegistryError, ValueError):
        project = register_repo(ProjectRegistry(), path, name, overleaf_id)
    console.print(f"Registered '{project.name}' -> {project.local_path}", soft_wrap=True)


@app.command("unregister")
def unregister_cmd(
    path: Path = typer.Argument(Path("."), help="Folder in the repo (default: here)."),
) -> None:
    """Forget the project of a folder; its files are untouched."""
    registry = ProjectRegistry()
    real = path.expanduser().resolve()
    found = [p for p in registry.list_projects() if real.is_relative_to(p.local_path)]
    if not found:
        console.print(f"[red]Error:[/red] {real} is not registered.")
        raise typer.Exit(code=1)
    for project in found:
        registry.remove_project(project.name)
        console.print(f"Removed '{project.name}'.")


@app.command("mcp-config")
def mcp_config_cmd() -> None:
    """Print how to connect agents to LeafGit."""
    typer.echo("# Claude Code (no server needed)")
    typer.echo("claude mcp add leafgit -- lgit mcp\n")
    typer.echo("# Any client that reads JSON (agy: mcp_config.json)")
    typer.echo(
        json.dumps({"mcpServers": {"leafgit": {"command": "lgit", "args": ["mcp"]}}}, indent=2)
    )
    typer.echo("\n# Or over HTTP while `lgit up` runs: http://127.0.0.1:8765/mcp?agent=<name>")


def main() -> None:
    """Console script entrypoint for `lgit`."""
    setup_env()
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per request otherwise
    try:
        app()
    except (OverleafError, GitError, RegistryError, WorktreeRegistryError) as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise SystemExit(1) from exc
    except OSError as exc:  # a folder moved away under a command, a full disk: say which
        from leafgit.fsutil import os_error_text

        console.print(f"[red]Error:[/red] {os_error_text(exc)}")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
