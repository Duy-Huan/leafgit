"""Raw materials manager using the .paper_materials/ layout (excluded from Overleaf sync)."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from leafgit.fsutil import atomic_write_bytes, atomic_write_text

MATERIALS_DIR_NAME = ".paper_materials"

MAX_EDIT_BYTES = 5_000_000  # what the page still lets the author edit

MaterialKind = Literal["idea", "experiment", "template", "guideline"]
IDEA_SKELETON = "# Idea Summary & Contributions\n"
GUIDE_SKELETON = "# Conference Guideline\n- Page limit: 8 pages\n- Double-blind: true\n"
SKELETONS = (IDEA_SKELETON, GUIDE_SKELETON)
SUPPORTED_KINDS = {"idea", "experiment", "template", "guideline"}


class MaterialItem(BaseModel):
    """Single imported raw material inside .paper_materials/."""

    kind: MaterialKind
    name: str
    rel_path: str
    size: int


class MaterialsManager:
    """Manages .paper_materials/ (Idea, Experimental Logs, Template, Conference Guideline)."""

    def __init__(self, repo_path: Path) -> None:
        self.repo_path = repo_path.resolve()
        self.base_dir = self.repo_path / MATERIALS_DIR_NAME

    def ensure_structure(self) -> Path:
        """Create the canonical .paper_materials/ folder structure if missing."""
        self.base_dir.mkdir(parents=True, exist_ok=True)
        (self.base_dir / "02_experimental_logs").mkdir(exist_ok=True)
        (self.base_dir / "03_latex_template").mkdir(exist_ok=True)
        idea_file = self.base_dir / "01_idea_summary.md"
        if not idea_file.exists():
            atomic_write_text(idea_file, IDEA_SKELETON)
        guide_file = self.base_dir / "04_conference_guideline.md"
        if not guide_file.exists():
            atomic_write_text(guide_file, GUIDE_SKELETON)
        return self.base_dir

    def _validate_kind(self, kind: str) -> MaterialKind:
        if kind not in SUPPORTED_KINDS:
            raise ValueError(
                f"Unsupported material kind: {kind}. Use one of: {', '.join(SUPPORTED_KINDS)}."
            )
        return kind  # type: ignore[return-value]

    def _make_item(self, kind: MaterialKind, path: Path) -> MaterialItem:
        return MaterialItem(
            kind=kind,
            name=path.name,
            rel_path=path.relative_to(self.repo_path).as_posix(),
            size=path.stat().st_size,
        )

    def _resolve_target(self, kind: str, filename: str) -> Path:
        valid_kind = self._validate_kind(kind)
        clean = filename.strip()
        if (
            not clean
            or clean in {".", ".."}
            or "/" in filename
            or "\\" in filename
            or ".." in filename
            or "\x00" in filename
        ):
            raise ValueError(f"Unsafe filename: {filename}")
        self.ensure_structure()
        if valid_kind == "idea":
            target = self.base_dir / "01_idea_summary.md"
            allowed_dir = self.base_dir
        elif valid_kind == "guideline":
            target = self.base_dir / "04_conference_guideline.md"
            allowed_dir = self.base_dir
        elif valid_kind == "experiment":
            allowed_dir = self.base_dir / "02_experimental_logs"
            target = allowed_dir / clean
        else:
            allowed_dir = self.base_dir / "03_latex_template"
            target = allowed_dir / clean
        resolved = target.resolve()
        if not resolved.is_relative_to(allowed_dir.resolve()):
            raise ValueError(f"Unsafe filename: {filename}")
        return target

    def import_text(self, kind: str, filename: str, content: str) -> MaterialItem:
        """Save text content into the appropriate .paper_materials/ slot."""
        valid_kind = self._validate_kind(kind)
        target = self._resolve_target(valid_kind, filename)
        atomic_write_text(target, content)
        return self._make_item(valid_kind, target)

    def for_editing(self, kind: str, filename: str) -> dict[str, Any]:
        """A material for the author's editor: all of its text, or `editable` false when saving
        what is shown would lose something (a PDF, a file that is no text, a very long log)."""
        target = self._resolve_target(kind, filename)
        if not target.is_file():
            raise FileNotFoundError(f"Material not found: {kind}/{filename}")
        data = target.read_bytes()
        shown = {"hash": hashlib.sha256(data).hexdigest(), "editable": False}
        if len(data) <= MAX_EDIT_BYTES and target.suffix.lower() != ".pdf" and b"\0" not in data:
            try:
                return {**shown, "content": data.decode("utf-8"), "editable": True}
            except UnicodeDecodeError:
                pass
        return {**shown, "content": self.read_material(kind, filename)}

    def changed_since(self, kind: str, filename: str, base: str) -> bool:
        """Whether a material is another one on disk than the one with this hash."""
        target = self._resolve_target(kind, filename)
        now = hashlib.sha256(target.read_bytes()).hexdigest() if target.is_file() else ""
        return now != base

    def replaces(self, kind: str, filename: str, data: bytes) -> str:
        """The path of the material that an upload would write over, when it says something else."""
        target = self._resolve_target(kind, filename)
        old = target.read_bytes() if target.is_file() else b""
        if old in (b"", data) or old.decode("utf-8", "replace") in SKELETONS:
            return ""
        return target.relative_to(self.repo_path).as_posix()

    def import_bytes(self, kind: str, filename: str, data: bytes) -> MaterialItem:
        """Save binary or uploaded file bytes into .paper_materials/."""
        valid_kind = self._validate_kind(kind)
        target = self._resolve_target(valid_kind, filename)
        atomic_write_bytes(target, data)
        return self._make_item(valid_kind, target)

    def import_file(self, src_path: Path, kind: str) -> MaterialItem:
        """Copy an existing local file into .paper_materials/."""
        valid_kind = self._validate_kind(kind)
        src = src_path.expanduser().resolve()
        if not src.is_file():
            raise FileNotFoundError(f"Source file not found: {src_path}")
        target = self._resolve_target(valid_kind, src.name)
        target.parent.mkdir(parents=True, exist_ok=True)
        if src != target.resolve():
            shutil.copy2(src, target)
        return self._make_item(valid_kind, target)

    def list_materials(self, kind: str | None = None) -> list[MaterialItem]:
        """List all raw materials (optionally filtered by kind)."""
        if kind is not None:
            self._validate_kind(kind)
        self.ensure_structure()
        items: list[MaterialItem] = []

        def _add(k: MaterialKind, p: Path) -> None:
            if p.is_file():
                items.append(self._make_item(k, p))

        if kind in (None, "idea"):
            _add("idea", self.base_dir / "01_idea_summary.md")
        if kind in (None, "experiment"):
            for p in sorted((self.base_dir / "02_experimental_logs").iterdir()):
                _add("experiment", p)
        if kind in (None, "template"):
            for p in sorted((self.base_dir / "03_latex_template").iterdir()):
                _add("template", p)
        if kind in (None, "guideline"):
            _add("guideline", self.base_dir / "04_conference_guideline.md")
        return items

    def read_material(self, kind: str, filename: str, max_chars: int = 12000) -> str:
        """Read text from a material file (extracts text via pypdf if .pdf)."""
        target = self._resolve_target(kind, filename)
        if not target.is_file():
            raise FileNotFoundError(f"Material not found: {kind}/{filename}")
        if target.suffix.lower() == ".pdf":
            from pypdf import PdfReader

            try:
                reader = PdfReader(str(target))
                extracted = "\n".join(page.extract_text() or "" for page in reader.pages)
            except Exception as exc:
                raise ValueError(f"Failed to read PDF material '{target.name}': {exc}") from exc
            return extracted[:max_chars]
        return target.read_text(encoding="utf-8", errors="replace")[:max_chars]

    def delete_material(self, kind: str, filename: str) -> bool:
        """Delete a material file; returns True if deleted."""
        target = self._resolve_target(kind, filename)
        # "idea" and "guideline" are single files: another name must not delete them.
        if target.name != filename.strip() or not target.is_file():
            return False
        target.unlink()
        return True
