"""Add and remove your own paper templates without creating a paper.

A template comes from a ZIP file or from an Overleaf project of your account (for example one
made with "Open as Template" in the Overleaf Gallery). Overleaf is only read. Built-in templates
cannot be replaced or removed.
"""

from __future__ import annotations

import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import IO, Any

from leafgit.overleaf_wrapper import OverleafClient
from leafgit.registry import PROJECT_NAME
from leafgit.scaffold import DATA, ScaffoldError, _documents, _new_template, list_templates
from leafgit.zip_import import unpack_template


def add_template(
    config_dir: Path,
    name: str,
    zip_file: Path | IO[bytes] | None = None,
    overleaf_id: str | None = None,
    client: OverleafClient | None = None,
) -> dict[str, Any]:
    """Keep a ZIP or an Overleaf project as your template `name`; return what was left out."""
    if (zip_file is None) == (not overleaf_id):
        raise ScaffoldError("Give either a ZIP file or an Overleaf project.")
    if (DATA / "papers" / name).is_dir():
        raise ScaffoldError(f"'{name}' is a built-in template; choose another name.")
    target = _new_template(config_dir, name)
    with tempfile.TemporaryDirectory(prefix="leafgit-template-") as scratch:
        if zip_file is None:
            # The same filters as for a ZIP apply to what Overleaf holds.
            pulled = Path(scratch) / "overleaf"
            (client or OverleafClient()).pull(str(overleaf_id), pulled, mirror=False)
            zip_file = Path(scratch) / "overleaf.zip"
            with zipfile.ZipFile(zip_file, "w", zipfile.ZIP_DEFLATED) as archive:
                for path in sorted(pulled.rglob("*")):
                    if path.is_file() and not path.is_symlink():
                        archive.write(path, path.relative_to(pulled).as_posix())
        source = Path(scratch) / "template"
        skipped = unpack_template(zip_file, source)
        if not _documents(source):
            raise ScaffoldError("No .tex file at the top level has \\documentclass.")
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copytree(source, target)
        except FileExistsError:  # added a moment ago, by a second click
            raise ScaffoldError(f"You already have a template '{name}'.") from None
    return {"name": name, "skipped": skipped}


def remove_template(config_dir: Path, name: str) -> None:
    """Delete one of your own templates."""
    path = config_dir / "templates" / name
    if not PROJECT_NAME.fullmatch(name) or path.is_symlink() or not path.is_dir():
        own = [t["name"] for t in list_templates(config_dir) if t["source"] == "user"]
        raise ScaffoldError(
            f"You have no template '{name}' (yours: {', '.join(own) or 'none'}); "
            "built-in templates cannot be removed."
        )
    shutil.rmtree(path)
