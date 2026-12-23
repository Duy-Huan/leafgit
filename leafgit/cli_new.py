"""`lgit new` and `lgit remotes`, registered by leafgit/cli.py."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import typer

from leafgit import remotes
from leafgit.console import Console
from leafgit.git_ops import GitError
from leafgit.language import LANGUAGES
from leafgit.registry import (
    ProjectRegistry,
    RegistryError,
    default_projects_dir,
    get_default_config_dir,
)
from leafgit.scaffold import DEFAULT_TEMPLATE, ScaffoldError, create_project, list_templates

console = Console()
Wishes = dict[remotes.Remote, tuple[remotes.Mode, str]]
_NOUNS = {"github": "repository", "overleaf": "project", "notebooklm": "notebook"}
_COLOURS = {"done": "green", "failed": "red", "conflict": "yellow", "waiting": "yellow"}
_CHOICE = "none, create, create:NAME or an existing "


def _say(text: str, style: str | None = None) -> None:
    console.print(text, markup=False, soft_wrap=True, style=style)


def _fail(text: str) -> typer.Exit:
    _say(f"Error: {text}", "red")
    return typer.Exit(code=1)


def _wishes(github: str, overleaf: str, notebooklm: str) -> Wishes:
    found: Wishes = {}
    for service, text in zip(remotes.REMOTES, (github, overleaf, notebooklm), strict=True):
        text = text.strip()
        if text in ("", "none"):
            continue
        if text == "create" or text.startswith("create:"):
            found[service] = ("create", text.partition(":")[2])
        else:
            found[service] = ("existing", text)
    return found


def _visibility(visibility: str, private: bool) -> remotes.Visibility:
    chosen = visibility.strip().lower()
    if private:
        if chosen not in ("", "private"):
            raise _fail("--private and --visibility say different things.")
        return "private"
    if chosen not in ("", "private", "public", "internal"):
        raise _fail("--visibility is public, private or internal.")
    return chosen or "public"  # type: ignore[return-value]


def _confirm(name: str, wishes: Wishes, visibility: remotes.Visibility) -> None:
    """The author's say-so, in a terminal: nothing is created or linked without it."""
    if not sys.stdin.isatty():
        raise _fail("Creating or linking a remote needs a terminal: run this yourself.")
    mode, value = wishes.get("github", ("existing", ""))
    if mode == "create" and visibility == "internal" and "/" not in value:
        raise _fail(remotes.INTERNAL_NEEDS_ORG)  # before anything is made
    for service, (mode, value) in wishes.items():
        label, noun = remotes.LABELS[service], _NOUNS[service]
        if mode == "existing":
            _say(f"  Use your {label} {noun} {value}, sync and lock it.")
            continue
        kind = f"{visibility} " if service == "github" else ""
        _say(f"  Create a {kind}{label} {noun} '{value or name}' on your account.")
        if service == "github" and visibility == "public":
            _say(f"  {remotes.PUBLIC_WARNING}", "bold yellow")
    if not typer.confirm("Go ahead?"):
        _say("Nothing was done.")
        raise typer.Exit(code=1)


def _report(step: dict[str, Any]) -> None:
    label = remotes.LABELS[step["service"]]
    _say(f"{label}: {step['status']}. {step.get('message', '')}", _COLOURS.get(step["status"]))


def _set_up(
    registry: ProjectRegistry, name: str, wishes: Wishes, visibility: remotes.Visibility
) -> None:
    """Run each step; a failed one does not stop the others."""
    left = False
    for service, (mode, value) in wishes.items():
        try:
            step = remotes.set_up(registry, name, service, mode, value, visibility)
        except (remotes.RemoteError, RegistryError) as exc:
            raise _fail(str(exc)) from exc
        _report(step)
        left = left or step["status"] != "done"
    if left:
        _say(f"What was made is kept. Retry what is left with: lgit remotes -p {name} --retry")
        raise typer.Exit(code=1)


def _pick(label: str, items: list[str], default: int = 1) -> int:
    for number, item in enumerate(items, 1):
        _say(f"  {number}) {item}")
    while True:
        chosen = typer.prompt(label, default=default, type=int)
        if 1 <= chosen <= len(items):
            return int(chosen) - 1
        _say(f"Give a number from 1 to {len(items)}.", "red")


def _ask_remotes(registry: ProjectRegistry) -> Wishes:
    _say("Checking your accounts…")
    wishes: Wishes = {}
    for key, found in remotes.options(registry).items():
        service: remotes.Remote = key  # type: ignore[assignment]
        label, noun = remotes.LABELS[service], _NOUNS[service]
        if not found["ok"]:
            _say(f"{label}: not available. {found['reason']}", "yellow")
            continue
        _say(f"{label}:", "bold")
        modes = ["none", f"create a {noun}", f"use an existing {noun}"]
        mode = _pick("Choice", modes if found["items"] else modes[:2])
        if mode == 1:
            wishes[service] = ("create", "")
        elif mode == 2:
            index = _pick(f"Which {noun}", [item["title"] for item in found["items"]])
            wishes[service] = ("existing", found["items"][index]["id"])
    return wishes


def _wizard(config_dir: Path, name: str) -> dict[str, Any]:
    """Ask for everything `lgit new` takes."""
    if not sys.stdin.isatty():
        raise _fail("Give the project name; the guided setup needs a terminal.")
    name = name or typer.prompt("Project name")
    parent = typer.prompt("Create it in", default=str(default_projects_dir()))
    wishes = _ask_remotes(ProjectRegistry(config_dir))
    visibility = "public"
    if wishes.get("github", ("", ""))[0] == "create":
        _say("Visibility of the new repository:", "bold")
        kinds = ["public", "private", "internal"]
        visibility = kinds[_pick("Choice", ["public: anyone can read it ⚠", *kinds[1:]])]
        if visibility == "internal":
            owner = typer.prompt("Organization that owns it")
            wishes["github"] = ("create", f"{owner.strip()}/{name}")
    sources = [f"template {t['name']} ({t['source']})" for t in list_templates(config_dir)]
    names: list[str | None] = [t["name"] for t in list_templates(config_dir)]
    sources.append("a template ZIP file")
    names.append(None)
    has_files = any(
        wishes.get(s, ("", ""))[0] == "existing" for s in ("github", "overleaf")
    )  # their content is already a paper
    default = names.index(DEFAULT_TEMPLATE) + 1 if DEFAULT_TEMPLATE in names else 1
    if has_files:
        sources.append("the files of the existing remote")
        names.append("")
        default = len(names)
    _say("Start from:", "bold")
    chosen = names[_pick("Choice", sources, default)]
    zip_file = typer.prompt("ZIP file") if chosen is None else None
    return {
        "name": name,
        "parent": Path(parent),
        "template": chosen or None,
        "from_zip": Path(zip_file) if zip_file else None,
        "language": typer.prompt("Writing language (en or vi)", default="en"),
        "memory": typer.confirm("Agent memory files?", default=True),
        "wishes": wishes,
        "visibility": visibility,
    }


def new_cmd(
    name: str = typer.Argument("", help="Project and folder name; empty: guided setup."),
    template: str | None = typer.Option(None, "--template", "-t", help="Template name."),
    overleaf_id: str | None = typer.Option(
        None, "--from-overleaf", help="Copy an Overleaf project you already have (its ID)."
    ),
    parent: Path | None = typer.Option(
        None, "--parent", help="Folder to create it in (default: ~/leafgit)."
    ),
    memory: bool = typer.Option(True, "--with-memory/--no-memory", help="Agent memory files."),
    language: str = typer.Option("en", "--language", help="Language of the paper: en or vi."),
    from_zip: Path | None = typer.Option(
        None, "--from-zip", help="Use a template ZIP, e.g. downloaded from Overleaf."
    ),
    save_template: str | None = typer.Option(
        None, "--save-template", help="Also keep the ZIP as your template of this name."
    ),
    github: str = typer.Option("none", "--github", help=f"{_CHOICE}owner/name."),
    overleaf: str = typer.Option("none", "--overleaf", help=f"{_CHOICE}project ID."),
    notebooklm: str = typer.Option("none", "--notebooklm", help=f"{_CHOICE}notebook ID."),
    visibility: str = typer.Option(
        "", "--visibility", help="Of a new repository: public (default), private or internal."
    ),
    private: bool = typer.Option(False, "--private", help="Short for --visibility private."),
    interactive: bool = typer.Option(False, "--interactive", "-i", help="Guided setup."),
) -> None:
    """Create a new paper project on branch main and make it the active one."""
    config_dir = get_default_config_dir()
    wishes = _wishes(github, overleaf, notebooklm)
    kind = _visibility(visibility, private)
    if interactive or not name:
        asked = _wizard(config_dir, name)
        name, parent, template, from_zip, language, memory, wishes = (
            asked[k]
            for k in ("name", "parent", "template", "from_zip", "language", "memory", "wishes")
        )
        overleaf_id, kind = None, asked["visibility"]
    if language not in LANGUAGES:
        raise _fail("the language is 'en' or 'vi'.")
    github_repo = None
    if not template and not overleaf_id and not from_zip:
        # Without a source of its own, the paper starts from what the picked remote holds.
        if wishes.get("github", ("", ""))[0] == "existing":
            github_repo = wishes["github"][1]
        elif wishes.get("overleaf", ("", ""))[0] == "existing":
            overleaf_id = wishes["overleaf"][1]
        elif not wishes and not interactive:
            _say("Give --template <name>, --from-zip <file> or --from-overleaf <ID>. Templates:")
            for item in list_templates(config_dir):
                tags = ", ".join([item["source"], *item.get("tags", [])])
                _say(f"  {item['name']} ({tags})")
            _say("Or run `lgit new` without a name to be guided.")
            raise typer.Exit(code=1)
    if wishes:
        _confirm(name, wishes, kind)
    try:
        done = create_project(
            name,
            (parent or default_projects_dir()).expanduser().resolve(),
            config_dir,
            template,
            overleaf_id,
            memory,
            zip_file=from_zip.expanduser().resolve() if from_zip else None,
            save_template=save_template,
            language=language,
            github_repo=github_repo,
        )
    except ScaffoldError as exc:
        raise _fail(str(exc)) from exc
    _say(f"Created '{done['name']}' in {done['path']} on branch {done['branch']}.")
    if done.get("skipped"):
        _say(f"Left out of the ZIP: {', '.join(done['skipped'])}")
    if save_template:
        _say(f"Saved as template '{save_template}'.")
    if wishes:
        _set_up(ProjectRegistry(config_dir), done["name"], wishes, kind)
    elif overleaf_id:
        _say(f"Not linked yet. To sync it: lgit link overleaf {overleaf_id} -p {done['name']}")


remotes_app = typer.Typer()


def _show_visibility(found: dict[str, str]) -> None:
    kind = found["visibility"]
    shown = "PUBLIC ⚠" if kind == "public" else kind
    _say(f"GitHub {found['slug']}: {shown}", "bold yellow" if kind == "public" else None)
    if kind == "public":
        _say("To make it private: lgit remotes visibility private")


@remotes_app.callback(invoke_without_command=True)
def remotes_cmd(
    ctx: typer.Context,
    project: str | None = typer.Option(None, "--project", "-p", help="Project name."),
    github: str = typer.Option("none", "--github", help=f"{_CHOICE}owner/name."),
    overleaf: str = typer.Option("none", "--overleaf", help=f"{_CHOICE}project ID."),
    notebooklm: str = typer.Option("none", "--notebooklm", help=f"{_CHOICE}notebook ID."),
    visibility: str = typer.Option(
        "", "--visibility", help="Of a new repository: public (default), private or internal."
    ),
    private: bool = typer.Option(False, "--private", help="Short for --visibility private."),
    retry: bool = typer.Option(False, "--retry", help="Run the steps that are not done."),
) -> None:
    """Create or pick a paper's GitHub, Overleaf and NotebookLM remotes, or retry a step."""
    if ctx.invoked_subcommand:
        ctx.obj = project
        return
    registry = ProjectRegistry(get_default_config_dir())
    try:
        proj = registry.get_project(project)
        steps = remotes.status(registry, proj.name)
    except RegistryError as exc:
        raise _fail(str(exc)) from exc
    wishes = _wishes(github, overleaf, notebooklm)
    kind = _visibility(visibility, private)
    if retry:
        for step in steps:
            if step["status"] != "done" and step["service"] not in wishes:
                wishes[step["service"]] = (step["mode"], step["value"])
                kind = step.get("visibility", kind)
        if not wishes:
            _say("Nothing is left to retry.")
            return
    if not wishes:
        for step in steps:
            _report(step)
        if (found := remotes.repo_visibility(proj.path, refresh=True))["slug"]:
            _show_visibility(found)
        if not steps:
            _say(f"No remote was set up for '{proj.name}' here. See `lgit remotes --help`.")
        return
    _confirm(proj.name, wishes, kind)
    _set_up(registry, proj.name, wishes, kind)


@remotes_app.command("visibility")
def visibility_cmd(
    ctx: typer.Context,
    to: str = typer.Argument("", help="'private' to make a public repository private."),
    project: str | None = typer.Option(None, "--project", "-p", help="Project name."),
) -> None:
    """Show who can read the paper's GitHub repository now, or make it private."""
    registry = ProjectRegistry(get_default_config_dir())
    try:
        proj = registry.get_project(project or ctx.obj)
    except RegistryError as exc:
        raise _fail(str(exc)) from exc
    found = remotes.repo_visibility(proj.path, refresh=True)
    if not found["slug"]:
        raise _fail("This paper's origin is not a GitHub repository.")
    if not to:
        _show_visibility(found)
        return
    if to != "private":
        raise _fail("LeafGit only makes a repository private; change anything else on GitHub.")
    if not sys.stdin.isatty():
        raise _fail("Changing the visibility needs a terminal: run this yourself.")
    _say(f"  Make {found['slug']} private. {remotes.COPIES_STAY}", "bold yellow")
    if not typer.confirm("Go ahead?"):
        _say("Nothing was done.")
        raise typer.Exit(code=1)
    try:
        _show_visibility(remotes.make_private(registry, proj.name))
    except (remotes.RemoteError, GitError) as exc:
        raise _fail(str(exc)) from exc
