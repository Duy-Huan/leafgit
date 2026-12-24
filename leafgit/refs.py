"""The PDFs of a paper's references, kept in `.ref/` on this computer.

`.ref/` never goes to GitHub or Overleaf: publishers' PDFs may not be republished, and repositories
are often public. What travels with the repository is the .bib file and, in
`.paper_materials/notebooklm_config.json`, which NotebookLM source belongs to which entry
(`ref_sync.py`). So another computer knows every paper and fetches the PDFs again.

    .ref/pdfs/<citekey>.pdf   the PDFs
    .ref/inbox/               PDFs the author copied in by hand, waiting to be recognised
    .ref/.tmp/                drafts under review, dropped after a day
    .ref/index.json           PDF <-> entry <-> NotebookLM source

A PDF is found by its key and, when a key changed anywhere (the editor, Overleaf, a pull), by DOI,
arXiv ID or title. Every worktree of a paper shares the store of the main checkout.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import shutil
import time
from collections.abc import Container, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from leafgit.bib_manager import (
    BibEntry,
    BibManager,
    _unique_cite_key,
    far_apart,
    format_bibtex_entry,
    parse_bibtex,
    same_paper,
)
from leafgit.event_bus import FileLock
from leafgit.fsutil import atomic_write_text
from leafgit.ref_pdf import (
    PdfFacts,
    RefError,
    arxiv_id_of,
    check_pdf,
    find_arxiv_id,
    find_dois,
    head_text,
    identify,
    missing_fields,
    title_on_page,
)
from leafgit.worktree_manager import WorktreeError, ensure_git_exclude, git_common_dir

STORE_DIR = ".ref"
IGNORE_LINE = f"{STORE_DIR}/"
INDEX_VERSION = "1.1"
DRAFT_HOURS = 24
Author = Literal["author", "agent"]

_KEY_RE = re.compile(r"[^\s{}(),%#\\\"~'=]{1,200}")
_TEMP_ID_RE = re.compile(r"[0-9a-f]{64}")
_PAGE_CHARS = 20_000  # what a draft remembers of the first pages


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class RefNotebook(BaseModel):
    """Where the PDF is in the paper's NotebookLM notebook."""

    notebook_id: str = ""
    source_id: str = ""
    url: str = ""
    synced: bool = False
    last_synced_at: str = ""
    error: str = ""  # why the last upload failed


class RefItem(BaseModel):
    """One PDF of the store."""

    citekey: str
    pdf_path: str
    original_filename: str = ""
    sha256: str = ""
    title: str = ""
    doi: str = ""
    arxiv_id: str = ""
    source: str = ""
    verified: bool = False
    added_at: str = Field(default_factory=_now)
    added_by: Author = "author"
    notebooklm: RefNotebook = Field(default_factory=RefNotebook)

    def is_for(self, entry: BibEntry) -> bool:
        """Whether this is the PDF of an entry, whatever key the entry has now."""
        if self.doi and entry.doi:
            return self.doi.lower() == entry.doi.strip().lower()
        if self.arxiv_id and self.arxiv_id == arxiv_id_of(entry):
            return True
        mine = BibEntry(cite_key=self.citekey, title=self.title)
        return same_paper(mine, entry.model_copy(update={"doi": "", "year": ""}))

    def is_of_another(self, entry: BibEntry) -> bool:
        """Whether the key was given to another paper since. A title that was corrected is no other
        paper, so the titles have to be far apart."""
        if self.is_for(entry):
            return False
        if self.doi and entry.doi:
            return True
        return bool(self.title and entry.title) and far_apart(self.title, entry.title)


class Draft(BaseModel):
    """What LeafGit proposes for a PDF; nothing is written before the author agrees.

    kind: `attach` (certainly the PDF of an entry), `suggest` (probably of `matched_citekey`),
    `new` (not in the .bib yet) or `duplicate` (`matched_citekey` has a PDF already).
    """

    temp_id: str
    sha256: str
    kind: Literal["attach", "suggest", "new", "duplicate"]
    is_duplicate: bool = False
    original_filename: str = ""
    source: str = ""
    verified: bool = False
    suggested_citekey: str = ""
    matched_citekey: str = ""
    parsed_fields: dict[str, str] = Field(default_factory=dict)
    entry_type: str = ""
    raw_bibtex: str = ""
    missing_fields: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class _Record(BaseModel):
    """What is remembered of a file under review (`.ref/.tmp/<sha256>.json`)."""

    name: str
    origin: str = ""  # the inbox file it came from, removed once it is filed
    page: str = ""
    facts: PdfFacts | None = None


def main_checkout(repo: Path) -> Path:
    """The main checkout of a repository, so that deleting a worktree never deletes PDFs."""
    root = repo.resolve()
    try:
        common = git_common_dir(root)
    except (WorktreeError, OSError):
        return root
    return common.parent if common.name == ".git" else root


def pdf_name(cite_key: str) -> str:
    """A file name for a key; `DBLP:conf/nips/X` holds characters a file name cannot."""
    safe = re.sub(r"[^A-Za-z0-9_.+-]", "_", cite_key).lstrip(".")[:120]
    if safe == cite_key:
        return f"{safe}.pdf"
    return f"{safe}-{hashlib.sha256(cite_key.encode()).hexdigest()[:8]}.pdf"


def file_sha256(path: Path) -> str:
    with path.open("rb") as fp:
        return hashlib.file_digest(fp, "sha256").hexdigest()


class RefStore:
    """The `.ref/` folder of one paper."""

    def __init__(self, repo: Path) -> None:
        self.root = main_checkout(repo)
        self.folder = self.root / STORE_DIR
        self.pdfs = self.folder / "pdfs"
        self.inbox = self.folder / "inbox"
        self.tmp = self.folder / ".tmp"
        self.index_path = self.folder / "index.json"

    # -- the folder and its index ----------------------------------------------------------------

    def ensure(self) -> None:
        """Create the folder, ignored by Git before anything is in it."""
        if self.folder.is_symlink():
            raise RefError(f"{STORE_DIR}/ is a link; LeafGit keeps PDFs only inside the paper.")
        with contextlib.suppress(WorktreeError, OSError):  # no Git repository: nothing to ignore
            ensure_git_exclude(self.root, IGNORE_LINE)
        ignore = self.root / ".gitignore"
        text = ignore.read_text(encoding="utf-8") if ignore.is_file() else ""
        if IGNORE_LINE not in (line.strip() for line in text.splitlines()):
            sep = "\n" if text and not text.endswith("\n") else ""
            atomic_write_text(ignore, f"{text}{sep}{IGNORE_LINE}\n")
        for folder in (self.pdfs, self.inbox, self.tmp):
            folder.mkdir(parents=True, exist_ok=True)

    def _lock(self) -> FileLock:
        return FileLock(self.folder / ".lock")

    def items(self) -> dict[str, RefItem]:
        """The index by key. One that cannot be read counts as empty: the PDFs are recognised
        again from the files themselves."""
        try:
            raw = json.loads(self.index_path.read_text(encoding="utf-8"))["items"]
            return {str(key): RefItem.model_validate(item) for key, item in raw.items()}
        except (OSError, ValueError, KeyError, TypeError, AttributeError, ValidationError):
            return {}

    def _save(self, items: dict[str, RefItem]) -> None:
        data = {"version": INDEX_VERSION, "items": {k: v.model_dump() for k, v in items.items()}}
        atomic_write_text(self.index_path, json.dumps(data, indent=2, ensure_ascii=False))

    def path_of(self, item: RefItem) -> Path | None:
        """The PDF of an item; the index is a file on disk, so its path is not trusted."""
        path = self.pdfs / Path(item.pdf_path).name
        return path if path.is_file() and not path.is_symlink() else None

    def find(self, entry: BibEntry, items: dict[str, RefItem] | None = None) -> RefItem | None:
        """The PDF of an entry: under its key, or under another key but for the same paper."""
        known = self.items() if items is None else items
        named = known.get(entry.cite_key)
        if named and not named.is_of_another(entry):
            return named if self.path_of(named) else None
        return next((i for i in known.values() if i.is_for(entry) and self.path_of(i)), None)

    def pdf(self, entry: BibEntry) -> Path | None:
        item = self.find(entry)
        return self.path_of(item) if item else None

    def update_notebook(self, cite_key: str, **changes: Any) -> None:
        """Note what happened to the upload of a PDF."""
        with self._lock():
            items = self.items()
            if item := items.get(cite_key):
                item.notebooklm = item.notebooklm.model_copy(update=changes)
                self._save(items)

    # -- filing a PDF ----------------------------------------------------------------------------

    def adopt(
        self,
        file: Path,
        entry: BibEntry,
        *,
        name: str = "",
        source: str = "",
        verified: bool = False,
        added_by: Author = "author",
        replace: bool = False,
    ) -> RefItem:
        """Move a checked PDF into the store as the PDF of an entry."""
        self.ensure()
        with self._lock():
            items = self.items()
            old = self.find(entry, items)
            sha = file_sha256(file)
            if old and old.sha256 != sha and not replace:
                raise RefError(f"'{entry.cite_key}' already has a PDF ({old.original_filename}).")
            target = self.pdfs / pdf_name(entry.cite_key)
            other = items.get(entry.cite_key)
            if other and other is not old and (theirs := self.path_of(other)):
                # The PDF of the paper that had this key before stays, under a key of its own.
                other.citekey = _unique_cite_key(entry.cite_key, set(items))
                theirs = theirs.replace(self.pdfs / pdf_name(other.citekey))
                other.pdf_path = theirs.relative_to(self.root).as_posix()
                items[other.citekey] = other
            if old and (previous := self.path_of(old)) and previous not in (file, target):
                previous.unlink()
            if file != target:
                shutil.move(file, target)
            if old:
                items.pop(old.citekey, None)
            item = RefItem(
                citekey=entry.cite_key,
                pdf_path=target.relative_to(self.root).as_posix(),
                original_filename=name or file.name,
                sha256=sha,
                title=entry.title,
                doi=entry.doi.strip(),
                arxiv_id=arxiv_id_of(entry),
                source=source,
                verified=verified,
                added_by=added_by,
                notebooklm=old.notebooklm if old and old.sha256 == sha else RefNotebook(),
            )
            items[entry.cite_key] = item
            self._save(items)
        return item

    def remove(self, cite_key: str) -> None:
        """Delete a PDF. Only the author asks for this; the .bib and NotebookLM keep the paper."""
        with self._lock():
            items = self.items()
            item = items.pop(cite_key, None)
            if item is None:
                raise RefError(f"'{cite_key}' has no PDF here.")
            if path := self.path_of(item):
                path.unlink()
            self._save(items)

    def realign(self, entries: Iterable[BibEntry], keep: Container[str] = ()) -> dict[str, str]:
        """Rename PDFs whose entry has a new key; return {old: new}.

        Keys in `keep` are still used, by another .bib of the paper."""
        by_key = {entry.cite_key: entry for entry in entries}
        renamed: dict[str, str] = {}
        if not self.items():
            return renamed
        with self._lock():
            items = self.items()
            for old in [key for key in items if key not in by_key and key not in keep]:
                item, path = items[old], self.path_of(items[old])
                new = next((k for k, e in by_key.items() if k not in items and item.is_for(e)), "")
                if not new or path is None:
                    continue
                target = self.pdfs / pdf_name(new)
                path.replace(target)
                del items[old]
                item.citekey, item.pdf_path = new, target.relative_to(self.root).as_posix()
                items[new] = item
                renamed[old] = new
            if renamed:
                self._save(items)
        return renamed

    # -- draft and commit ------------------------------------------------------------------------

    def waiting(self) -> list[Path]:
        """PDFs the author copied into the folder and LeafGit has not filed yet."""
        filed = {Path(item.pdf_path).name for item in self.items().values()}
        dropped = sorted(self.inbox.glob("*")) if self.inbox.is_dir() else []
        loose = sorted(self.pdfs.glob("*")) if self.pdfs.is_dir() else []
        return [
            path
            for path in dropped + [p for p in loose if p.name not in filed]
            if path.suffix.lower() == ".pdf" and path.is_file() and not path.is_symlink()
        ]

    def draft(
        self, file: Path, bib_path: Path, *, name: str = "", from_folder: bool = False
    ) -> Draft:
        """Recognise a PDF. It is copied to `.tmp/`; nothing else changes."""
        check_pdf(file)
        self.ensure()
        self.clean_drafts()
        sha = file_sha256(file)
        record = self._record(sha) or _Record(name=name or file.name, page=self._page(file))
        if from_folder:
            record.origin = file.name
        if not self._tmp_pdf(sha).is_file():
            shutil.copyfile(file, self._tmp_pdf(sha))
        entries = BibManager().list_entries(bib_path)
        draft = self._classify(sha, record, entries)
        self._tmp_record(sha).write_text(record.model_dump_json(), encoding="utf-8")
        return draft

    @staticmethod
    def _page(file: Path) -> str:
        return head_text(file)[:_PAGE_CHARS]

    def _tmp_pdf(self, temp_id: str) -> Path:
        return self.tmp / f"{temp_id}.pdf"

    def _tmp_record(self, temp_id: str) -> Path:
        return self.tmp / f"{temp_id}.json"

    def _record(self, temp_id: str) -> _Record | None:
        try:
            return _Record.model_validate_json(self._tmp_record(temp_id).read_bytes())
        except (OSError, ValueError):
            return None

    def _classify(self, sha: str, record: _Record, entries: list[BibEntry]) -> Draft:
        """Look in the .bib first: a PDF for an entry the paper has needs no lookup online."""
        base: dict[str, Any] = {"temp_id": sha, "sha256": sha, "original_filename": record.name}
        items = self.items()
        same = next((i for i in items.values() if i.sha256 == sha and self.path_of(i)), None)
        if same:
            return Draft(
                **base,
                kind="duplicate",
                is_duplicate=True,
                matched_citekey=same.citekey,
                warnings=[f"This file is already the PDF of '{same.citekey}'."],
            )
        titled = [e for e in entries if title_on_page(e.title, record.page)]
        dois = {doi.lower() for doi in find_dois(record.page)}
        arxiv_id = re.sub(r"v\d+$", "", find_arxiv_id(record.page))
        sure = [
            e
            for e in titled
            if e.doi.strip().lower() in dois or (arxiv_id and arxiv_id_of(e) == arxiv_id)
        ]
        match = max(sure or titled, key=lambda e: len(e.title), default=None)
        kind: Literal["attach", "suggest"] = "attach" if sure else "suggest"
        if match is None:
            record.facts = record.facts or identify(self._tmp_pdf(sha))
            found = parse_bibtex(record.facts.bibtex)[0]
            match = next((e for e in entries if same_paper(e, found)), None)
            if match is None:
                return self._new(base, record.facts, found, entries)
        elif self.find(match, items) is None:
            return Draft(
                **base,
                kind=kind,
                verified=kind == "attach",
                matched_citekey=match.cite_key,
                suggested_citekey=match.cite_key,
                parsed_fields=match.fields,
                entry_type=match.entry_type,
                raw_bibtex=match.raw_bibtex,
            )
        taken = self.find(match, items) is not None
        return Draft(
            **base,
            kind="duplicate" if taken else "suggest",
            is_duplicate=taken,
            matched_citekey=match.cite_key,
            suggested_citekey=match.cite_key,
            parsed_fields=match.fields,
            entry_type=match.entry_type,
            raw_bibtex=match.raw_bibtex,
            warnings=[f"'{match.cite_key}' already has a PDF."] if taken else [],
        )

    @staticmethod
    def _new(
        base: dict[str, Any], facts: PdfFacts, found: BibEntry, entries: list[BibEntry]
    ) -> Draft:
        key = _unique_cite_key(found.cite_key, {e.cite_key for e in entries})
        entry = found.model_copy(update={"cite_key": key})
        return Draft(
            **base,
            kind="new",
            source=facts.source,
            verified=facts.verified,
            suggested_citekey=key,
            parsed_fields=entry.fields,
            entry_type=entry.entry_type,
            raw_bibtex=format_bibtex_entry(entry),
            missing_fields=missing_fields(entry),
            warnings=facts.warnings,
        )

    def commit(
        self,
        temp_id: str,
        bib_path: Path,
        citekey: str,
        bibtex: str = "",
        *,
        added_by: Author = "author",
        replace: bool = False,
    ) -> RefItem:
        """File a drafted PDF. With `bibtex` the entry is added to (or updated in) the .bib;
        without, `citekey` is an entry the .bib already has and the .bib stays as it is."""
        record = self._record(temp_id) if _TEMP_ID_RE.fullmatch(temp_id) else None
        file = self._tmp_pdf(temp_id)
        if record is None or not file.is_file():
            raise RefError("This draft has expired. Add the PDF again.")
        key = citekey.strip()
        if not _KEY_RE.fullmatch(key):
            raise RefError(f"'{key}' is not a valid citation key.")
        entries = BibManager().list_entries(bib_path)
        entry = next((e for e in entries if e.cite_key == key), None)
        if bibtex.strip():
            parsed = parse_bibtex(bibtex)
            if len(parsed) != 1:
                raise RefError("Give exactly one BibTeX entry.")
            wanted = parsed[0].model_copy(update={"cite_key": key})
            if self.find(wanted) and not replace:
                raise RefError(f"'{key}' already has a PDF.")
            entry = BibManager().add_entry(bib_path, format_bibtex_entry(wanted))
        elif entry is None:
            raise RefError(f"'{key}' is not in {bib_path.name}.")
        facts = record.facts or PdfFacts(verified=title_on_page(entry.title, record.page))
        item = self.adopt(
            file,
            entry,
            name=record.name,
            source=facts.source or "bib",
            verified=facts.verified,
            added_by=added_by,
            replace=replace,
        )
        self.discard(temp_id, filed=True)
        return item

    def discard(self, temp_id: str, *, filed: bool = False) -> None:
        """Drop a draft. A file from the inbox goes only once its PDF is filed."""
        if not _TEMP_ID_RE.fullmatch(temp_id):
            return
        record = self._record(temp_id)
        if filed and record and record.origin:
            for path in self.waiting():
                if path.name == record.origin:
                    path.unlink()
        self._tmp_pdf(temp_id).unlink(missing_ok=True)
        self._tmp_record(temp_id).unlink(missing_ok=True)

    def clean_drafts(self) -> None:
        """Forget drafts nobody finished within a day."""
        limit = time.time() - DRAFT_HOURS * 3600
        for path in self.tmp.glob("*"):
            if path.is_file() and path.stat().st_mtime < limit:
                path.unlink()
