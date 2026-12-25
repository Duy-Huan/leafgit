"""`.config/leafgit.yaml`: what a paper repository says about itself, so another computer can
set it up the same way.

The file travels through Git, so a co-author can change it. Reading it changes nothing: only
`apply`, after the author confirmed, links what it names, and only to projects and notebooks
the signed-in account has. It holds no secrets and no paths of this computer.
"""

from __future__ import annotations

import contextlib
from pathlib import Path, PurePosixPath
from typing import get_args

import yaml
from pydantic import BaseModel, Field, ValidationError, field_validator

from leafgit import links
from leafgit.fsutil import atomic_write_text
from leafgit.git_ops import GitError, GitManager
from leafgit.overleaf_wrapper import OverleafClient
from leafgit.registry import (
    PROJECT_NAME,
    Language,
    LatexEngine,
    ProjectConfig,
    ProjectRegistry,
)

MANIFEST = ".config/leafgit.yaml"
MAX_BYTES = 16_384
SETTINGS = ("main_tex", "engine", "language", "protect_main_branch")
FIELDS = (*SETTINGS, *links.SERVICES)
LABELS = {
    "main_tex": "Main document",
    "engine": "LaTeX engine",
    "language": "Writing language",
    "protect_main_branch": "Protect main branch",
    "overleaf": "Overleaf project",
    "notebooklm": "NotebookLM notebook",
}


class ManifestError(ValueError):
    """The file cannot be used; the message is for the author."""


class Remote(BaseModel):
    id: str = ""
    title: str = ""

    @field_validator("id")
    @classmethod
    def _plain_id(cls, value: str) -> str:
        # The id reaches a command line.
        if value.startswith("-") or any(c.isspace() or not c.isprintable() for c in value):
            raise ValueError("not an ID")
        return value

    @field_validator("title")
    @classmethod
    def _one_line(cls, value: str) -> str:
        return "".join(c for c in value if c.isprintable())[:200]


class Manifest(BaseModel):
    version: int = 1
    name: str
    main_tex: str = "main.tex"
    engine: LatexEngine = "pdflatex"
    language: Language = "en"
    protect_main_branch: bool = True
    overleaf: Remote = Field(default_factory=Remote)
    notebooklm: Remote = Field(default_factory=Remote)

    @field_validator("name")
    @classmethod
    def _safe_name(cls, value: str) -> str:
        if not PROJECT_NAME.fullmatch(value):
            raise ValueError("not a project name")
        return value

    @field_validator("main_tex")
    @classmethod
    def _inside_the_repo(cls, value: str) -> str:
        path = PurePosixPath(value)
        if path.is_absolute() or ".." in path.parts or path.suffix != ".tex":
            raise ValueError("not a .tex file inside the repository")
        if value.startswith("-") or not value.isprintable():
            raise ValueError("not a file name")
        return value


def parse(text: str) -> Manifest:
    if len(text.encode()) > MAX_BYTES:
        raise ManifestError(f"{MANIFEST} is too large.")
    try:
        return Manifest.model_validate(yaml.safe_load(text))
    except (yaml.YAMLError, ValidationError, RecursionError) as exc:
        raise ManifestError(f"{MANIFEST} is not valid: {exc}") from exc


def _path(repo: Path) -> Path:
    """The file in this repository; a link could lead a write out of it."""
    path = repo / MANIFEST
    if path.parent.is_symlink() or path.is_symlink():
        raise ManifestError(f"{MANIFEST} is a symbolic link; LeafGit does not follow it.")
    return path


def read(repo: Path) -> Manifest | None:
    path = _path(repo)
    if not path.is_file():
        return None
    try:
        with path.open("rb") as handle:
            data = handle.read(MAX_BYTES + 1)
        return parse(data.decode("utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise ManifestError(f"Cannot read {MANIFEST}: {exc}") from exc


def _here(proj: ProjectConfig) -> Manifest:
    """What this computer knows about the paper."""
    linked = links.current(proj)
    return Manifest(
        name=proj.name,
        main_tex=proj.main_tex,
        engine=proj.engine,
        language=proj.language,
        overleaf=Remote(**{k: linked["overleaf"][k] for k in ("id", "title")}),
        notebooklm=Remote(**{k: linked["notebooklm"][k] for k in ("id", "title")}),
    )


def record(proj: ProjectConfig, *fields: str) -> bool:
    """Write what the author just set here, and commit that file alone.

    Only `fields` are taken from this computer, so a link not yet applied here stays in the
    file. Without a file everything is written. Returns whether the file changed.
    """
    try:
        old = read(proj.path)
        here = _here(proj)
        new = here if old is None else old.model_copy(update={f: getattr(here, f) for f in fields})
        if new == old:
            return False
        path = _path(proj.path)
        path.parent.mkdir(exist_ok=True)
        atomic_write_text(
            path, yaml.safe_dump(new.model_dump(), sort_keys=False, allow_unicode=True)
        )
    except (OSError, ValueError):
        return False  # a broken or unwritable file must never stop what the author asked for
    # Ignored by Git, no repository or a merge in progress: the next commit takes it.
    with contextlib.suppress(GitError):
        GitManager(proj.path).commit("chore(leafgit): project settings", paths=[MANIFEST])
    return True


def differences(proj: ProjectConfig) -> list[dict[str, str]]:
    """Where the repository's file and this computer disagree."""
    found = read(proj.path)
    if found is None:
        return []
    here = _here(proj)
    result = []
    for field in FIELDS:
        theirs, mine = getattr(found, field), getattr(here, field)
        if field in links.SERVICES:
            # A file that names nothing asks for nothing.
            if not theirs.id or theirs.id == mine.id:
                continue
            theirs, mine = theirs.title or theirs.id, mine.title or mine.id
        elif field == "protect_main_branch":
            mine = proj.protect_main_branch
            if (
                theirs or not mine
            ):  # protection is the default: only a file without it says something
                continue
            theirs, mine = "off", "on"
        elif theirs == mine:
            continue
        result.append({"field": field, "label": LABELS[field], "repo": theirs, "here": mine})
    return result


def apply(
    registry: ProjectRegistry, project: str | None, client: OverleafClient | None = None
) -> list[str]:
    """Set this computer up as the file says; only the author may ask. Return what changed."""
    proj = registry.get_project(project)
    found = read(proj.path)
    if found is None:
        raise ManifestError(f"{proj.name} has no {MANIFEST}.")
    wanted = [d["field"] for d in differences(proj)]
    chosen = [s for s in get_args(links.Service) if s in wanted]
    client = client or OverleafClient()
    for service in chosen:  # all checked before anything is changed
        target = getattr(found, service).id
        if target not in {c["id"] for c in links.choices(registry, service, client)}:
            raise ManifestError(
                f"Your {service} account has no '{target}' named in {MANIFEST}. Nothing changed."
            )
    settings = {f: getattr(found, f) for f in SETTINGS if f in wanted}
    if settings:
        registry.update_project(proj.name, **settings)
    for service in chosen:
        links.unlock(registry, proj.name, service)
        links.link(registry, proj.name, service, getattr(found, service).id, client)
    return wanted


def keep_mine(registry: ProjectRegistry, project: str | None) -> bool:
    """Write this computer's settings over the file; only the author may ask."""
    proj = registry.get_project(project)
    return record(proj, *FIELDS)
