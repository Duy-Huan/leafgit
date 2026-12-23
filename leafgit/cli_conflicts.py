"""`lgit conflicts` and `lgit resolve`: pick between your version and Overleaf's (or GitHub's).

Listing and showing change nothing. Choices are saved in `.leafgit/` so a session can be left
and resumed; only a confirmed `lgit resolve` in a terminal merges them.
"""

from __future__ import annotations

import contextlib
import difflib
import os
import shlex
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import typer
from rich.table import Table
from rich.text import Text

from leafgit import conflicts as cf
from leafgit.console import Console
from leafgit.event_bus import EventBus
from leafgit.git_ops import GitError
from leafgit.overleaf_wrapper import OverleafClient, OverleafError
from leafgit.registry import ProjectNotFoundError, ProjectRegistry
from leafgit.sync_engine import SyncEngine

console = Console()
_PROJECT = typer.Option(None, "--project", "-p", help="Target project name.")
_SOURCE = typer.Option(
    None, "--source", help="overleaf|github (default: whichever conflicts, GitHub first)."
)
conflicts_app = typer.Typer(help="Sync conflicts: list them, or `show` both versions.")

_CONTEXT = 3
_LONG = 40  # lines of a whole file worth printing


def _say(text: str = "", style: str = "") -> None:
    console.print(Text(text, style=style), soft_wrap=True)


@contextlib.contextmanager
def _errors() -> Iterator[None]:
    try:
        yield
    except (cf.ConflictError, GitError, OverleafError, ProjectNotFoundError, OSError) as exc:
        _say(f"Error: {exc}", "red")
        raise typer.Exit(code=1) from exc


def _load(project: str | None, source: str | None) -> tuple[SyncEngine, cf.ConflictSet]:
    if source not in (None, *cf.SOURCES):
        _say("Error: --source is 'overleaf' or 'github'.", "red")
        raise typer.Exit(code=1)
    with _errors():
        proj = ProjectRegistry().get_project(project)
        engine = SyncEngine(proj.path, proj.overleaf_id, proj.name, OverleafClient(), EventBus())
        return engine, cf.scan(engine, cast("cf.Source | None", source))


def _none_left(found: cf.ConflictSet) -> None:
    _say(f"No conflict with {cf.LABELS[found.source]} as of the last sync.", "green")


def _other_sources(found: cf.ConflictSet) -> None:
    for other in found.other_sources:
        _say(f"There are also conflicts with {cf.LABELS[other]}: add --source {other}.", "yellow")


def _taken(choice: cf.Choice, label: str) -> str:
    names = {"local": "local", "remote": label, "edit": "edited by hand"}
    names["local-remote"] = f"both (local, then {label})"
    names["remote-local"] = f"both ({label}, then local)"
    return names[choice.take]


def _table(found: cf.ConflictSet, choices: dict[str, cf.Choice]) -> None:
    label = cf.LABELS[found.source]
    table = Table(title=f"Conflicts with {label}")
    for column in ("File", "Kind", "Chosen", "Choices"):
        table.add_column(column, overflow="fold")
    for file in found.files:
        done = [choices[u.id] for u in file.units if u.id in choices]
        picked = sorted({_taken(c, label) for c in done}) or ["-"]
        table.add_row(
            Text(file.path),
            file.kind.replace("deleted-remote", f"deleted on {label}"),
            f"{len(done)}/{len(file.units)}",
            Text(", ".join(picked)),
        )
    console.print(table)


# Showing ----------------------------------------------------------------------------


def _version(title: str, text: str | None, marked: Any, colour: str) -> None:
    _say(f"--- {title}", f"bold {colour}")
    if text is None:
        _say("    (deleted)", "italic")
        return
    if not text:
        _say("    (nothing: these lines were removed)", "italic")
        return
    out = Text()
    for piece, changed in marked or [(text, False)]:
        out.append(piece, style=f"{colour} reverse" if changed else colour)
    lines = list(out.split("\n"))
    for line in lines[:_LONG]:
        console.print(Text("    ").append_text(line), soft_wrap=True)
    if len(lines) > _LONG:
        _say(f"    ... {len(lines) - _LONG} more line(s)", "dim")


def _context(file: cf.FileConflict, unit: cf.Unit, before: bool) -> None:
    at = file.segments.index(unit) + (-1 if before else 1)
    if 0 <= at < len(file.segments) and isinstance(segment := file.segments[at], bytes):
        lines = segment.decode("utf-8", errors="replace").splitlines()
        for line in lines[-_CONTEXT:] if before else lines[:_CONTEXT]:
            _say(f"    {line}", "dim")


def _card(
    found: cf.ConflictSet,
    file: cf.FileConflict,
    unit: cf.Unit,
    choice: cf.Choice | None,
) -> None:
    label = cf.LABELS[found.source]
    what = "whole file" if unit.whole else f"hunk {unit.index}/{len(file.units)}"
    _say()
    _say(f"=== {file.path}  {what}  [{file.kind}]", "bold")
    view = cf.unit_view(file, unit)
    if file.binary:
        for title, side in (("local", unit.local), (label, unit.remote)):
            state = "deleted" if side is None else f"binary, {len(side)} bytes"
            _say(f"--- {title}: {state}", "bold")
    else:
        _context(file, unit, before=True)
        if view["base"]:
            _version("base (last common version)", view["base"], None, "white")
        _version("local", view["local"], view["local_words"], "green")
        _version(label, view["remote"], view["remote_words"], "cyan")
        _context(file, unit, before=False)
    if choice:
        _say(f"chosen: {_taken(choice, label)}", "yellow")


def _pairs(found: cf.ConflictSet) -> list[tuple[cf.FileConflict, cf.Unit]]:
    return [(file, unit) for file in found.files for unit in file.units]


def _wanted(
    found: cf.ConflictSet, path: str | None, hunk: int | None
) -> list[tuple[cf.FileConflict, cf.Unit]]:
    pairs = _pairs(found)
    if path is not None:
        path = path.removeprefix("./")
        pairs = [p for p in pairs if p[0].path == path]
        if not pairs:
            _say(f"Error: {path} is not in conflict.", "red")
            raise typer.Exit(code=1)
    if hunk is not None:
        if len({f.path for f, _ in pairs}) > 1:
            _say("Error: --hunk needs --file when several files conflict.", "red")
            raise typer.Exit(code=1)
        pairs = [p for p in pairs if p[1].index == hunk]
        if not pairs:
            _say(f"Error: there is no hunk {hunk}.", "red")
            raise typer.Exit(code=1)
    return pairs


@conflicts_app.callback(invoke_without_command=True)
def list_cmd(
    ctx: typer.Context,
    project: str | None = _PROJECT,
    source: str | None = _SOURCE,
) -> None:
    """List the files in conflict and what has been chosen for them."""
    if ctx.invoked_subcommand:
        ctx.obj = (project, source)
        return
    engine, found = _load(project, source)
    if not found.files:
        _none_left(found)
        return
    _table(found, cf.load_draft(engine, found))
    _say("`lgit conflicts show` prints both versions; `lgit resolve` picks.")
    _other_sources(found)


@conflicts_app.command("show")
def show_cmd(
    ctx: typer.Context,
    file: str | None = typer.Argument(None, help="Only this file."),
    hunk: int | None = typer.Option(None, "--hunk", help="Only this hunk of the file."),
    project: str | None = _PROJECT,
    source: str | None = _SOURCE,
) -> None:
    """Print base, local and Overleaf (or GitHub) for every conflicting hunk."""
    group = ctx.obj or (None, None)
    engine, found = _load(project or group[0], source or group[1])
    if not found.files:
        _none_left(found)
        return
    draft = cf.load_draft(engine, found)
    for conflict, unit in _wanted(found, file, hunk):
        _card(found, conflict, unit, draft.get(unit.id))
    _other_sources(found)


# Choosing ---------------------------------------------------------------------------


def _editor_text(initial: str, suffix: str) -> str | None:
    """Let the author write the result in $VISUAL / $EDITOR; None if the editor failed."""
    command = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi"
    with tempfile.TemporaryDirectory(prefix="leafgit_edit_") as tmp:
        path = Path(tmp) / f"hunk{suffix}"
        path.write_bytes(initial.encode("utf-8"))
        if subprocess.run([*shlex.split(command), str(path)], check=False).returncode != 0:
            return None
        return path.read_bytes().decode("utf-8", errors="replace")


def _by_hand(
    found: cf.ConflictSet, file: cf.FileConflict, unit: cf.Unit, current: cf.Choice | None
) -> cf.Choice | None:
    label = cf.LABELS[found.source]
    view = cf.unit_view(file, unit)
    top, bottom = "<<<<<<< local", f">>>>>>> {label}"
    if current and current.take == "edit":
        initial = current.text or ""
    elif current:
        initial = cf._text(cf._chosen(file, unit, current)) or ""
    else:
        local, remote = view["local"] or "", view["remote"] or ""
        local += "\n" if local and not local.endswith("\n") else ""
        remote += "\n" if remote and not remote.endswith("\n") else ""
        initial = f"{top}\n{local}=======\n{remote}{bottom}\n"
    text = _editor_text(initial, Path(file.path).suffix)
    if text is None:
        _say("The editor failed; nothing changed.", "red")
        return None
    if {top, bottom} & set(text.splitlines()):
        _say("The conflict markers are still there; nothing changed.", "red")
        return None
    return cf.Choice(take="edit", text=text)


_KEYS: dict[str, cf.Take] = {"l": "local", "o": "remote", "b": "local-remote", "r": "remote-local"}


def _help_line(label: str, file: cf.FileConflict, unit: cf.Unit) -> str:
    parts = ["[l] local", f"[o] {label}"]
    if not unit.whole:
        parts += ["[b] both", f"[r] both, {label} first"]
    if not file.binary:
        parts.append("[e] edit")
    parts += ["[L]/[O] rest of this file", "[s] skip", "[p] previous", "[q] quit"]
    return "  ".join(parts)


def _interactive(engine: SyncEngine, found: cf.ConflictSet, choices: dict[str, cf.Choice]) -> bool:
    """Ask hunk by hunk, saving each answer. False if the author quit."""
    pairs = _pairs(found)
    label = cf.LABELS[found.source]
    at = next((i for i, (_, u) in enumerate(pairs) if u.id not in choices), len(pairs))
    while at < len(pairs):
        file, unit = pairs[at]
        _card(found, file, unit, choices.get(unit.id))
        _say(_help_line(label, file, unit), "dim")
        _say(f"{len(choices)}/{len(pairs)} resolved")
        key = typer.prompt("Choice", default="", show_default=False).strip()
        step = at + 1
        if key == "q":
            return False
        if key == "s":
            at = step
            continue
        if key == "p":
            at = max(at - 1, 0)
            continue
        if key == "e" and not file.binary:
            choice = _by_hand(found, file, unit, choices.get(unit.id))
            if choice is None:
                continue
            choices[unit.id] = choice
        elif key in _KEYS and not (unit.whole and key in "br"):
            choices[unit.id] = cf.Choice(take=_KEYS[key])
        elif key in ("L", "O"):
            take = _KEYS[key.lower()]
            rest = [i for i in range(at, len(pairs)) if pairs[i][0] is file]
            choices.update({pairs[i][1].id: cf.Choice(take=take) for i in rest})
            step = rest[-1] + 1
        else:
            _say("Type one of the letters shown.", "red")
            continue
        cf.save_draft(engine, choices)
        # Forwards to the next undecided one; ones skipped earlier are left skipped.
        at = next((i for i in range(step, len(pairs)) if pairs[i][1].id not in choices), len(pairs))
    return True


def _from_flags(
    found: cf.ConflictSet,
    choices: dict[str, cf.Choice],
    choice: cf.Choice,
    path: str | None,
    hunk: int | None,
) -> None:
    pairs = _wanted(found, path, hunk)
    if choice.take == "edit" and len(pairs) != 1:
        _say("Error: --text-file is for one hunk: add --file and --hunk.", "red")
        raise typer.Exit(code=1)
    if choice.take == "edit" and pairs[0][0].binary:
        _say("Error: a binary file takes one side.", "red")
        raise typer.Exit(code=1)
    both = choice.take in ("local-remote", "remote-local")
    skipped = [f.path for f, u in pairs if both and u.whole]
    for _, unit in pairs:
        if not (both and unit.whole):
            choices[unit.id] = choice
    if skipped:
        _say(
            f"Decided as a whole file, take one side for: {', '.join(sorted(set(skipped)))}",
            "yellow",
        )


def _result(found: cf.ConflictSet, choices: dict[str, cf.Choice]) -> None:
    """How each file would end up, as a diff from the local version."""
    for entry, file in zip(cf.preview(found, choices), found.files, strict=True):
        _say()
        _say(f"=== {file.path}", "bold")
        if entry["deleted"]:
            _say("deleted", "red")
        elif file.binary:
            _say(f"binary file, {entry['size']} bytes")
        else:
            before = (cf._text(file.local) or "").splitlines()
            after = entry["content"].splitlines()
            diff = list(difflib.unified_diff(before, after, "local", "result", lineterm=""))
            for line in diff or ["same as your local version"]:
                _say(line, {"+": "green", "-": "red"}.get(line[:1], ""))


def _apply(
    engine: SyncEngine,
    found: cf.ConflictSet,
    choices: dict[str, cf.Choice],
    yes: bool,
    no_github: bool,
) -> None:
    label = cf.LABELS[found.source]
    _table(found, choices)
    if not sys.stdin.isatty():
        _say("Not applied: applying needs a terminal. Your choices are saved.", "red")
        raise typer.Exit(code=1)
    while not yes:
        answer = typer.prompt(
            "Merge these and sync? [y]es, [v]iew the result, [n]o", default="n"
        ).strip()
        if answer == "v":
            _result(found, choices)
        elif answer == "y":
            break
        else:
            _say("Nothing merged; your choices are saved (`lgit resolve --reset` drops them).")
            return
    push_github = not no_github and bool(engine.git.remote_state()["remote"])
    with _errors():
        done = cf.apply(engine, found.token, choices, found.source, push_github=push_github)
    _say(f"Merged with your choices: commit {done['commit']}.", "green")
    if done["error"]:
        _say(f"The sync did not finish: {done['error']}", "red")
        _say(f"Your resolution is committed; run `lgit sync` to send it to {label}.")
        raise typer.Exit(code=1)
    report = done["report"]
    if report["status"] == "conflict":
        _say(report["message"], "red")
        raise typer.Exit(code=1)
    _say(report["message"], "green")


def resolve_cmd(
    project: str | None = _PROJECT,
    source: str | None = _SOURCE,
    file: str | None = typer.Option(None, "--file", "-f", help="Choose for this file only."),
    hunk: int | None = typer.Option(None, "--hunk", help="Choose for this hunk only."),
    local: bool = typer.Option(False, "--local", help="Keep your version."),
    overleaf: bool = typer.Option(False, "--overleaf", help="Take Overleaf's version."),
    github: bool = typer.Option(False, "--github", help="Take GitHub's version."),
    both: bool = typer.Option(False, "--both", help="Keep both, yours first."),
    both_reversed: bool = typer.Option(
        False, "--both-reversed", help="Keep both, the other side first."
    ),
    text_file: Path | None = typer.Option(
        None, "--text-file", help="Use this file's text for one hunk."
    ),
    reset: bool = typer.Option(False, "--reset", help="Forget the choices saved so far."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Do not ask again (needs a terminal)."),
    no_github: bool = typer.Option(False, "--no-github", help="Do not push to GitHub after."),
) -> None:
    """Resolve a sync conflict: pick per hunk, or with --local / --overleaf for many at once."""
    flags = {
        "--local": local,
        "--overleaf": overleaf,
        "--github": github,
        "--both": both,
        "--both-reversed": both_reversed,
        "--text-file": text_file is not None,
    }
    used = [name for name, on in flags.items() if on]
    if len(used) > 1:
        _say(f"Error: choose one of {', '.join(used)}.", "red")
        raise typer.Exit(code=1)
    if source is None and github:
        source = "github"
    engine, found = _load(project, source)
    if reset:
        cf.save_draft(engine, {})
        _say("Saved choices dropped.")
        if not used:
            return
    if not found.files:
        _none_left(found)
        return
    if (overleaf and found.source != "overleaf") or (github and found.source != "github"):
        _say(f"Error: this conflict is with {cf.LABELS[found.source]}.", "red")
        raise typer.Exit(code=1)
    choices = cf.load_draft(engine, found)
    if used:
        takes: dict[str, cf.Take] = {
            "--local": "local",
            "--both": "local-remote",
            "--both-reversed": "remote-local",
        }
        if text_file is not None:
            with _errors():
                choice = cf.Choice(take="edit", text=text_file.read_text(encoding="utf-8"))
        else:
            choice = cf.Choice(take=takes.get(used[0], "remote"))
        _from_flags(found, choices, choice, file, hunk)
        cf.save_draft(engine, choices)
    elif file is not None or hunk is not None:
        _say("Error: --file and --hunk go with --local, --overleaf, --both or --text-file.", "red")
        raise typer.Exit(code=1)
    elif not sys.stdin.isatty():
        _say("Run `lgit resolve` in a terminal, or pass --local / --overleaf.", "red")
        raise typer.Exit(code=1)
    elif not _interactive(engine, found, choices):
        _say("Left as it was; your choices are saved for next time.")
        return
    left = len(found.unit_ids()) - len(choices)
    if left:
        _say(f"{len(choices)} chosen, {left} left. Nothing merged yet: run `lgit resolve`.")
        return
    _apply(engine, found, choices, yes, no_github)
    _other_sources(found)
