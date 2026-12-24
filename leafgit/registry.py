"""Multi-repository project registry for LeafGit."""

from __future__ import annotations

import contextlib
import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

from leafgit.fsutil import atomic_write_text, writing

# `lgit attach` sets it in the shell it opens: that terminal works on this project.
PROJECT_ENV = "LEAFGIT_PROJECT"

Language = Literal["en", "vi"]
LatexEngine = Literal["pdflatex", "xelatex", "lualatex", "latexmk"]


class RegistryError(Exception):
    """Base error for project registry operations."""


class ProjectNotFoundError(RegistryError):
    """Raised when a requested project or active project does not exist."""


class ProjectAlreadyExistsError(RegistryError):
    """Raised when attempting to register a project name that already exists."""


class ProjectConfig(BaseModel):
    """Configuration for a single local GitHub LaTeX repository linked to Overleaf."""

    name: str
    local_path: str
    overleaf_id: str
    overleaf_name: str = ""
    overleaf_locked: bool = False  # chosen by the author: change it only after unlocking
    main_tex: str = "main.tex"
    engine: LatexEngine = "pdflatex"
    branch: str = "main"
    language: Language = "en"  # what the paper is written in
    highlight_links: bool = False  # coloured, clickable citations and bookmarks in the PDF
    protect_main_branch: bool = True  # block direct AI writes on main unless disabled
    # Files (relative paths, e.g. refs.bib) that AI agents may not change; see file_locks.py.
    locked_files: list[str] = Field(default_factory=list)

    @property
    def path(self) -> Path:
        """Return resolved Path object for the local repository."""
        return Path(self.local_path).expanduser().resolve()


NodeRole = Literal["primary", "secondary"]


class RegistryData(BaseModel):
    """Serializable registry state persisted in projects.yaml."""

    active_project: str | None = None
    device_name: str | None = None
    node_role: NodeRole = "primary"
    projects: dict[str, ProjectConfig] = Field(default_factory=dict)


def get_default_config_dir() -> Path:
    """Return LeafGit config directory from LEAFGIT_CONFIG_DIR or ~/.config/leafgit."""
    env_dir = os.environ.get("LEAFGIT_CONFIG_DIR")
    if env_dir:
        return Path(env_dir).expanduser()
    return Path.home() / ".config" / "leafgit"


def default_projects_dir() -> Path:
    """Where new papers go unless the author picks another folder: ~/leafgit/<name>."""
    return Path.home() / "leafgit"


class ProjectRegistry:
    """Manages multiple LaTeX GitHub repositories mapped to Overleaf projects."""

    def __init__(self, config_dir: Path | None = None) -> None:
        self.config_dir = config_dir if config_dir is not None else get_default_config_dir()
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.registry_file = self.config_dir / "projects.yaml"
        self._data = self.load()

    def load(self) -> RegistryData:
        """Load registry state from projects.yaml."""
        if not self.registry_file.exists():
            return RegistryData()
        try:
            raw = yaml.safe_load(self.registry_file.read_text(encoding="utf-8"))
            if not raw:
                return RegistryData()
            return RegistryData.model_validate(raw)
        except (yaml.YAMLError, ValueError) as exc:
            # Never fall back to an empty registry: the next save would erase every project.
            raise RegistryError(
                f"The project list {self.registry_file} cannot be read ({exc}). Fix it by hand, "
                "or move it away to start with an empty list."
            ) from exc

    def save(self) -> None:
        """Persist current registry state to projects.yaml."""
        payload = self._data.model_dump(mode="json")
        atomic_write_text(
            self.registry_file, yaml.safe_dump(payload, sort_keys=True, allow_unicode=True)
        )

    @contextlib.contextmanager
    def changing(self) -> Iterator[None]:
        """Read the list again, change it and save it, with no other process in between."""
        with writing(self.config_dir):
            self._data = self.load()
            yield
            self.save()

    def add_project(
        self,
        name: str,
        local_path: str | Path,
        overleaf_id: str,
        main_tex: str = "main.tex",
        engine: LatexEngine = "pdflatex",
        branch: str = "main",
    ) -> ProjectConfig:
        """Register a new LaTeX project repository."""
        project = ProjectConfig(
            name=name,
            local_path=str(Path(local_path).expanduser().resolve()),
            overleaf_id=overleaf_id,
            main_tex=main_tex,
            engine=engine,
            branch=branch,
        )
        with self.changing():
            if name in self._data.projects:
                raise ProjectAlreadyExistsError(f"Project '{name}' already exists.")
            self._data.projects[name] = project
            if self._data.active_project is None:
                self._data.active_project = name
        return project

    def update_project(self, name: str, **changes: object) -> ProjectConfig:
        """Change fields of a registered project."""
        with self.changing():
            project = self.get_project(name)
            updated = ProjectConfig.model_validate({**project.model_dump(), **changes})
            self._data.projects[project.name] = updated
        return updated

    def remove_project(self, name: str) -> None:
        """Unregister a project by name."""
        with self.changing():
            if name not in self._data.projects:
                raise ProjectNotFoundError(f"Project '{name}' not found.")
            del self._data.projects[name]
            if self._data.active_project == name:
                remaining = sorted(self._data.projects.keys())
                self._data.active_project = remaining[0] if remaining else None

    def list_projects(self) -> list[ProjectConfig]:
        """Return all registered projects sorted by name."""
        return [self._data.projects[k] for k in sorted(self._data.projects.keys())]

    def set_active(self, name: str) -> ProjectConfig:
        """Switch the active project."""
        with self.changing():
            if name not in self._data.projects:
                raise ProjectNotFoundError(f"Project '{name}' not found.")
            self._data.active_project = name
        return self._data.projects[name]

    def get_active(self) -> ProjectConfig | None:
        """Return the currently active project, or None if none registered."""
        current = self._current()
        return self._data.projects.get(current) if current is not None else None

    def _current(self) -> str | None:
        """The attached project of this terminal, else the active one of this computer."""
        return os.environ.get(PROJECT_ENV) or self._data.active_project

    def get_project(self, name: str | None = None) -> ProjectConfig:
        """Return the named project or the active project if name is omitted."""
        target = name if name is not None else self._current()
        if target is None or target not in self._data.projects:
            raise ProjectNotFoundError(
                f"Project '{target}' not found." if target else "No active project configured."
            )
        return self._data.projects[target]

    def get_node_config(self) -> dict[str, str | None]:
        """Return this machine's device_name and node_role (primary|secondary)."""
        return {
            "device_name": self._data.device_name,
            "node_role": self._data.node_role,
        }

    def set_node_config(
        self,
        device_name: str | None = None,
        node_role: NodeRole | None = None,
    ) -> dict[str, str | None]:
        """Persist device_name and/or node_role for this machine."""
        with self.changing():
            if device_name is not None:
                self._data.device_name = device_name.strip() or None
            if node_role is not None:
                self._data.node_role = node_role
        return self.get_node_config()


PROJECT_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,63}")


def repo_root(path: Path) -> Path:
    """The Git repository (or worktree) that holds a path."""
    real = path.expanduser().resolve()
    for folder in (real, *real.parents):
        if (folder / ".git").exists():
            return folder
    raise RegistryError(f"{real} is not in a Git repository.")


def register_repo(
    registry: ProjectRegistry, path: Path, name: str = "", overleaf_id: str = ""
) -> ProjectConfig:
    """Add the repository holding a path to the projects; one already there is returned as is."""
    root = repo_root(path)
    for project in registry.list_projects():
        if Path(project.local_path) == root and name in ("", project.name):
            return project
    name = name or re.sub(r"[^A-Za-z0-9._-]", "-", root.name).lstrip(".-")
    if not PROJECT_NAME.fullmatch(name):
        raise RegistryError("The project name may only have letters, digits, '.', '_' and '-'.")
    # "local_only" is LeafGit's mark for a project not linked to Overleaf yet.
    return registry.add_project(name, root, overleaf_id or "local_only")
