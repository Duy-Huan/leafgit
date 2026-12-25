"""`lgit new`: a new paper repository from a template or an existing Overleaf project.

Templates are data files: the user's own in <config>/templates/<name>/ come before the
built-in ones. Nothing is created or linked on a service here (see leafgit/remotes.py).
"""

from __future__ import annotations

import contextlib
import re
import shutil
import tempfile
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import IO, Any

from leafgit.fsutil import atomic_write_bytes
from leafgit.git_ops import GitError, GitManager
from leafgit.github_repo import run_gh
from leafgit.language import add_vietnamese_packages
from leafgit.links import choices
from leafgit.overleaf_wrapper import DATA_DIR, OverleafClient, OverleafError
from leafgit.registry import (
    PROJECT_NAME,
    LatexEngine,
    ProjectRegistry,
    RegistryError,
    default_projects_dir,
    register_repo,
)
from leafgit.remotes import check_slug, save_baseline
from leafgit.repo_layout import RepoLayoutError, init_layout
from leafgit.sync_engine import compute_file_hashes
from leafgit.template_info import SPEC_FILE, InfoError, PaperInfo, fill, read_spec
from leafgit.zip_import import unpack_template

DATA = Path(__file__).parent / "templates"
DEFAULT_TEMPLATE = "article"
_FOLDERS = ("sections", "images/exp", f"{DATA_DIR}/raw_outputs")


class ScaffoldError(RuntimeError):
    """The project was not created; nothing of it is left behind."""


def _templates(config_dir: Path) -> dict[str, tuple[str, Path]]:
    found: dict[str, tuple[str, Path]] = {}
    for source, root in (("built-in", DATA / "papers"), ("user", config_dir / "templates")):
        if root.is_dir():
            found.update({p.name: (source, p) for p in root.iterdir() if p.is_dir()})
    return found


def list_templates(config_dir: Path) -> list[dict[str, Any]]:
    """The templates by name; a user's template hides the built-in one of that name."""
    listed = []
    for name, (source, root) in sorted(_templates(config_dir).items()):
        item: dict[str, Any] = {"name": name, "source": source}
        # A broken template.yaml is reported when the template is used, not by the list.
        with contextlib.suppress(InfoError):
            if tags := read_spec(root).tags:
                item["tags"] = tags
        listed.append(item)
    return listed


def create_project(
    name: str,
    parent: Path,
    config_dir: Path,
    template: str | None = None,
    overleaf_id: str | None = None,
    memory: bool = True,
    zip_file: Path | IO[bytes] | None = None,
    save_template: str | None = None,
    language: str = "en",
    info: PaperInfo | None = None,
    github_repo: str | None = None,
) -> dict[str, Any]:
    """Create <parent>/<name>, commit it on main, switch to dev, register and activate it.

    With zip_file the template comes out of an untrusted ZIP, "skipped" in the answer lists
    what was left out, and save_template keeps the rest as a user template. `info` is what the
    author typed for the template's form; what it leaves out keeps the template's own text.
    """
    if sum(map(bool, (template, overleaf_id, zip_file, github_repo))) > 1:
        raise ScaffoldError(
            "Give only one of a template, an Overleaf project, a GitHub repository or a ZIP file."
        )
    if save_template and not zip_file:
        raise ScaffoldError("Only an imported ZIP file can be saved as a template.")
    try:
        registry = ProjectRegistry(config_dir)
        if any(p.name == name for p in registry.list_projects()):
            raise ScaffoldError(f"Project '{name}' already exists.")
        # The same rule as `lgit register`; checked here because the name becomes a path.
        if not PROJECT_NAME.fullmatch(name):
            raise ScaffoldError("The project name may only have letters, digits, '.', '_' and '-'.")
        parent = parent.expanduser()
        if parent == default_projects_dir():
            parent.mkdir(exist_ok=True)  # the only folder LeafGit makes by itself
        if not parent.is_absolute() or not parent.is_dir():
            raise ScaffoldError(f"No such folder: {parent}")
        target = parent.resolve() / name
        with _alone(target), tempfile.TemporaryDirectory(prefix="leafgit-new-") as scratch:
            existed = target.exists() or target.is_symlink()
            if existed and (target.is_symlink() or not target.is_dir() or any(target.iterdir())):
                raise ScaffoldError(f"{target} already exists and is not an empty folder.")
            saved = _new_template(config_dir, save_template) if save_template else None
            source, skipped = None, []
            if zip_file:
                source = Path(scratch) / "template"
                skipped = unpack_template(zip_file, source)
                if not _documents(source):
                    raise ScaffoldError(
                        "No .tex file at the top of the ZIP file has \\documentclass."
                    )
            elif not overleaf_id and not github_repo:
                wanted = template or DEFAULT_TEMPLATE
                found = _templates(config_dir)
                if wanted not in found:
                    raise ScaffoldError(
                        f"No template '{wanted}'. Available: {', '.join(sorted(found))}."
                    )
                source = found[wanted][1]
            if github_repo:
                check_slug(github_repo)
            client = OverleafClient()
            if overleaf_id and overleaf_id not in {
                c["id"] for c in choices(registry, "overleaf", client)
            }:
                raise ScaffoldError(
                    f"Your Overleaf account has no '{overleaf_id}'. LeafGit never creates one."
                )
            target.mkdir(exist_ok=existed)
            kept = False
            try:
                if saved and source:
                    saved.mkdir(parents=True)
                    kept = True
                    shutil.copytree(source, saved, dirs_exist_ok=True)
                done: dict[str, Any] = _fill(
                    registry,
                    target,
                    source,
                    overleaf_id,
                    client,
                    memory,
                    language,
                    info,
                    github_repo,
                )
            except BaseException:
                _remove(target, keep_folder=existed)
                if saved and kept:
                    shutil.rmtree(saved, ignore_errors=True)
                raise
            return {**done, "skipped": skipped} if zip_file else done
    # ValueError covers a refused GitHub name (RemoteError).
    except (OSError, ValueError, GitError, OverleafError, RegistryError, RepoLayoutError) as exc:
        raise ScaffoldError(str(exc)) from exc


_creating: set[Path] = set()
_creating_lock = threading.Lock()


@contextlib.contextmanager
def _alone(target: Path) -> Iterator[None]:
    """A second request for the same folder would undo what the first one is writing there."""
    with _creating_lock:
        if target in _creating:
            raise ScaffoldError(f"{target} is already being created.")
        _creating.add(target)
    try:
        yield
    finally:
        _creating.discard(target)


def _fill(
    registry: ProjectRegistry,
    target: Path,
    source: Path | None,
    overleaf_id: str | None,
    client: OverleafClient,
    memory: bool,
    language: str,
    info: PaperInfo | None,
    github_repo: str | None,
) -> dict[str, str]:
    name = target.name
    git = GitManager(target)
    engine: LatexEngine = "pdflatex"
    baseline: dict[str, str] = {}
    if github_repo:
        _clone(git, github_repo)
    else:
        git._run(["init", "-b", "main"])
    if github_repo:
        pass
    elif source is None:
        # Into an empty folder and without mirroring, so nothing can be deleted.
        if not client.pull(str(overleaf_id), target, mirror=False):
            raise ScaffoldError("The Overleaf project has no files.")
        baseline = compute_file_hashes(target)
    else:
        shutil.copytree(
            source, target, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".git", SPEC_FILE)
        )
        # A built-in template may have its text in Vietnamese; a user's own is taken as it is.
        translated = DATA / "vi" / source.name
        if language == "vi" and source.parent == DATA / "papers" and translated.is_dir():
            shutil.copytree(translated, target, dirs_exist_ok=True)
        # A project name has no LaTeX special character once "_" is a space.
        title = name.replace("_", " ").replace("-", " ")
        spec = read_spec(source)
        engine = spec.engine
        fill(target, spec, info or PaperInfo(), title, language)
    main_tex = _main_tex(target)
    if language == "vi":  # a preamble that loads its own language package is left alone
        add_vietnamese_packages(target, main_tex, engine)
    init_layout(target, main_tex=main_tex)
    for rel in _FOLDERS:
        (target / rel).mkdir(parents=True, exist_ok=True)
    if memory:
        _add_memory(target, name)
    if github_repo:
        git.commit("chore: LeafGit layout")
    else:
        git.commit("chore: new paper project")
    register_repo(registry, target, name)
    try:
        registry.update_project(name, main_tex=main_tex, language=language, engine=engine)
        registry.set_active(name)
        if overleaf_id:
            save_baseline(target, overleaf_id, baseline)
    except BaseException:
        registry.remove_project(name)
        raise
    return {"name": name, "path": str(target), "branch": git.current_branch() or "main"}


def _clone(git: GitManager, slug: str) -> None:
    """The files of an existing GitHub repository, into the new empty folder."""
    run_gh(["repo", "clone", slug, str(git.repo_path)])
    if git.run_raw(["rev-parse", "--verify", "--quiet", "HEAD"]).returncode != 0:
        raise ScaffoldError(f"{slug} has no files yet: start from a template instead.")


def _new_template(config_dir: Path, name: str) -> Path:
    if not PROJECT_NAME.fullmatch(name):
        raise ScaffoldError("The template name may only have letters, digits, '.', '_' and '-'.")
    path = config_dir / "templates" / name
    if path.exists() or path.is_symlink():
        raise ScaffoldError(f"You already have a template '{name}'.")
    return path


def _documents(root: Path) -> list[str]:
    """The top-level files that are documents: main.tex first, a figure by itself last."""
    found = [
        path.name
        for path in sorted(root.glob("*.tex"))
        if path.is_file() and re.search(rb"(?m)^[^%\n]*\\documentclass", path.read_bytes())
    ]
    alone = rb"(?m)^[^%\n]*\\documentclass\s*(?:\[[^\]]*\])?\s*\{standalone\}"
    drawn = {name for name in found if re.search(alone, (root / name).read_bytes())}
    return sorted(found, key=lambda name: (name != "main.tex", name in drawn))


def _main_tex(root: Path) -> str:
    """The document of the paper: main.tex if it is one or there is no other."""
    return next(iter(_documents(root)), "main.tex")


def _add_memory(target: Path, name: str) -> None:
    """The agent memory files; what the template already has is kept."""
    base = DATA / "memory"
    for path in sorted(base.rglob("*")):
        dest = target / path.relative_to(base)
        if path.is_file() and not dest.exists():
            atomic_write_bytes(dest, path.read_bytes().replace(b"@NAME@", name.encode()))


def _remove(target: Path, keep_folder: bool) -> None:
    if not keep_folder:
        shutil.rmtree(target, ignore_errors=True)
        return
    for child in target.iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child, ignore_errors=True)
        else:
            child.unlink(missing_ok=True)
