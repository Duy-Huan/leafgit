"""Keep the three names of a paper together: the .bib entry, its PDF and its NotebookLM source.

The link lives in `.paper_materials/notebooklm_config.json` (`cite_key` of each source), which goes
to GitHub, so another computer knows the sources although `.ref/` stays here. Sources are matched
by that key, by the `[citekey]` LeafGit writes in front of a title, by DOI, arXiv ID or URL, and
last by title when only one entry fits; a source that fits several is left to the author.

LeafGit only uploads to the notebook the author linked. It never makes or picks one, and never
deletes a source by itself.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from leafgit.bib_manager import (
    BibEntry,
    BibManager,
    PaperReader,
    _extract_arxiv_id,
    _extract_doi,
    far_apart,
    load_renames,
    parse_bibtex,
    same_paper,
)
from leafgit.notebooklm_bridge import NOTEBOOKLM_SIGN_IN, NotebookLMBridge, NotebookLMError
from leafgit.overleaf_wrapper import IGNORED_DIRS
from leafgit.ref_pdf import (
    RefError,
    arxiv_id_of,
    check_pdf,
    download,
    head_text,
    lookup,
    open_copies,
    title_on_page,
)
from leafgit.refs import Author, Draft, RefStore, _now, pdf_name

Source = dict[str, str]
_TAG_RE = re.compile(r"^\[([^\[\]\s]+)\]\s*")
_MAX_FAILURES = 3  # in a row: the notebook is full, or NotebookLM is away
_PAUSE = 1.0  # seconds between papers, so that no service is hammered


class Step(BaseModel):
    """What happened to one paper."""

    citekey: str = ""
    status: str  # uploaded, renamed, fetched, manual, failed
    detail: str = ""
    link: str = ""


# -- which source is which entry -----------------------------------------------------------------


def _was_another(source: Source, entry: BibEntry) -> bool:
    """Whether the key that LeafGit wrote on a source was given to another paper since."""
    title, mine, now = source.get("title", ""), source.get("doi", "").lower(), entry.doi.strip()
    tag = _TAG_RE.match(title)
    named = _TAG_RE.sub("", title)
    if mine and now and mine != now.lower():  # unless its DOI was only corrected
        return not same_paper(BibEntry(cite_key="x", title=named), entry)
    if (mine and now) or not source.get("source", "").startswith(".ref/pdfs/"):
        return False
    # LeafGit named it `[key] Title` itself, and the author linked it to no other key since.
    return bool(tag and tag.group(1) == entry.cite_key) and far_apart(named, entry.title)


def _key_of(source: Source, entries: list[BibEntry], renames: dict[str, str]) -> str:
    """The entry a source belongs to, "" when unknown or unclear."""
    keys = {e.cite_key for e in entries if not _was_another(source, e)}
    title = source.get("title", "")
    tag = _TAG_RE.match(title)
    for name in (source.get("cite_key", ""), tag.group(1) if tag else ""):
        for key in (name, renames.get(name, "")):
            if key in keys:
                return key
    url = source.get("url", "")
    doi = (source.get("doi") or _extract_doi(url)).lower()
    arxiv_id = re.sub(r"v\d+$", "", _extract_arxiv_id(url))
    bare = re.sub(r"(?i)\.pdf$", "", _TAG_RE.sub("", title))
    for entry in entries:
        if (
            (doi and entry.doi.strip().lower() == doi)
            or (arxiv_id and arxiv_id_of(entry) == arxiv_id)
            or (url and entry.url == url)
            or pdf_name(entry.cite_key) == f"{bare}.pdf"
        ):
            return entry.cite_key
    named = BibEntry(cite_key="x", title=bare)
    same = [e for e in entries if same_paper(named, e)]
    return same[0].cite_key if len(same) == 1 else ""


def link(sources: list[Source], entries: list[BibEntry], renames: dict[str, str]) -> bool:
    """Write the key of its entry into every source that has one; whether anything changed."""
    dois = {e.cite_key: e.doi.strip() for e in entries}
    changed = False
    for source in sources:
        key = _key_of(source, entries, renames)
        if key and (source.get("cite_key") != key or source.get("doi", "") != dois[key]):
            source.update(cite_key=key, doi=dois[key])
            changed = True
        elif not key and source.get("cite_key") in dois:  # the key is another paper's now
            source["cite_key"] = ""
            changed = True
    return changed


def sources_of(cite_key: str, sources: Iterable[Source]) -> tuple[Source | None, Source | None]:
    """(the uploaded PDF, a web link) of an entry in the notebook."""
    mine = [s for s in sources if s.get("cite_key") == cite_key and s.get("remote_id")]
    pdf = next((s for s in mine if not s.get("url")), None)
    return pdf, next((s for s in mine if s.get("url")), None)


def publisher_link(entry: BibEntry) -> str:
    """Where the author gets the PDF by hand."""
    if entry.doi:
        return f"https://doi.org/{entry.doi.strip()}"
    return entry.url if entry.url.startswith(("https://", "http://")) else ""


def _workspace(bib_path: Path) -> Path:
    """The checkout (main or worktree) a .bib file is in."""
    parents = bib_path.resolve().parents
    return next((folder for folder in parents if (folder / ".git").exists()), parents[0])


def _keys_elsewhere(bib_path: Path) -> set[str]:
    """The keys of the paper's other .bib files. The same paper may have another key there, and
    each file would take the PDF and the source back under its own key at every sync."""
    root, keys = _workspace(bib_path), set[str]()
    for path in root.rglob("*.bib"):
        if path.resolve() != bib_path.resolve() and not (
            set(path.relative_to(root).parts) & IGNORED_DIRS
        ):
            keys.update(e.cite_key for e in BibManager().list_entries(path))
    return keys


def overview(repo: Path, bib_path: Path) -> dict[str, Any]:
    """Every entry with its PDF and source. Reads local files only and writes nothing."""
    store, bridge = RefStore(repo), NotebookLMBridge(repo)
    entries = BibManager().list_entries(bib_path)
    cfg = bridge._load_config()
    link(cfg.synced_sources, entries, load_renames(_workspace(bib_path)))
    items = store.items()
    rows: list[dict[str, Any]] = []
    filed: set[str] = set()
    for entry in entries:
        item = store.find(entry, items)
        pdf, web = sources_of(entry.cite_key, cfg.synced_sources)
        if item:
            filed.add(item.citekey)
            status = "synced" if pdf else "pending-sync"
        else:
            status = "remote-only" if pdf or web else "no-pdf"
        rows.append(
            {
                "citekey": entry.cite_key,
                "title": entry.title.replace("{", "").replace("}", ""),
                "year": entry.year,
                "status": status,
                "has_pdf": item is not None,
                "pdf_name": item.original_filename if item else "",
                "added_by": item.added_by if item else "",
                "verified": bool(item and item.verified),
                "source_id": (pdf or web or {}).get("remote_id", ""),
                "web_source_id": web["remote_id"] if web else "",
                "error": item.notebooklm.error if item and not pdf else "",
                "link": publisher_link(entry),
            }
        )
    keys = {e.cite_key for e in entries} | _keys_elsewhere(bib_path)
    return {
        "bib_file": bib_path.name,
        "notebook": {"linked": bool(cfg.notebook_id), "title": cfg.notebook_title},
        "refs": rows,
        "counts": {s: sum(r["status"] == s for r in rows) for s in STATUSES},
        "waiting": len(store.waiting()),
        "bytes": sum(p.stat().st_size for i in items.values() if (p := store.path_of(i))),
        "other_pdfs": sorted(set(items) - filed),
        "unlinked_sources": [
            {"source_id": s.get("remote_id", ""), "title": s.get("title", "")}
            for s in cfg.synced_sources
            if s.get("cite_key", "") not in keys
        ]
        if cfg.notebook_id
        else [],
    }


STATUSES = ("synced", "pending-sync", "remote-only", "no-pdf")


# -- NotebookLM ----------------------------------------------------------------------------------


def _source_title(entry: BibEntry) -> str:
    title = entry.title.replace("{", "").replace("}", "")
    return f"[{entry.cite_key}] {title}"[:200].strip()


def sync(
    repo: Path,
    bib_path: Path,
    *,
    upload: bool = True,
    retry: bool = True,
    stop: Callable[[], bool] = lambda: False,
) -> Iterator[Step]:
    """Match the notebook's sources with the .bib, then upload the PDFs it does not have.

    `retry` is for a sync the author asked for: a PDF that failed before, or that the author
    removed from the notebook, is not sent again behind their back.
    """
    store, bridge = RefStore(repo), NotebookLMBridge(repo)
    entries = BibManager().list_entries(bib_path)
    elsewhere = _keys_elsewhere(bib_path)
    if store.root == _workspace(bib_path):  # a worktree's keys are not the paper's yet
        for old, new in store.realign(entries, elsewhere).items():
            yield Step(citekey=new, status="renamed", detail=f"The PDF of '{old}' is now '{new}'.")
    renames = load_renames(_workspace(bib_path))
    try:
        bridge.refresh_sources()
        sources = bridge.change_sources(
            lambda found: link(
                [s for s in found if s.get("cite_key") not in elsewhere], entries, renames
            )
        )
    except NotebookLMError as exc:
        yield Step(status="failed", detail=str(exc))
        return
    yield from _retitle(bridge, entries, sources, renames)
    sources = [dict(source) for source in sources]
    link(sources, entries, renames)  # as this .bib sees them
    notebook = bridge._load_config().notebook_id
    failures = 0
    for entry in entries:
        item = store.find(entry)
        if item is None or stop():
            continue
        pdf, _ = sources_of(entry.cite_key, sources)
        if pdf:
            _note(store, bridge, item.citekey, pdf)
            continue
        if item.notebooklm.synced and item.notebooklm.notebook_id == notebook:
            gone = "It was removed from the notebook. Sync again to upload it."
            store.update_notebook(item.citekey, synced=False, source_id="", error=gone)
            continue
        if not upload or failures >= _MAX_FAILURES or (item.notebooklm.error and not retry):
            continue
        try:
            added = bridge.add_reference(
                store.pdfs / Path(item.pdf_path).name,
                _source_title(entry),
                cite_key=entry.cite_key,
                doi=entry.doi.strip(),
            )
        except NotebookLMError as exc:
            failures = _MAX_FAILURES if str(exc) == NOTEBOOKLM_SIGN_IN else failures + 1
            store.update_notebook(item.citekey, synced=False, error=str(exc)[:300])
            yield Step(citekey=entry.cite_key, status="failed", detail=str(exc)[:300])
            continue
        failures = 0
        _note(store, bridge, item.citekey, added)
        yield Step(citekey=entry.cite_key, status="uploaded")


def _note(store: RefStore, bridge: NotebookLMBridge, cite_key: str, source: Source) -> None:
    cfg = bridge._load_config()
    item = store.items().get(cite_key)
    if item and not (item.notebooklm.synced and item.notebooklm.source_id == source["remote_id"]):
        store.update_notebook(
            cite_key,
            notebook_id=cfg.notebook_id,
            source_id=source["remote_id"],
            url=cfg.notebook_url,
            synced=True,
            last_synced_at=_now(),
            error="",
        )


def _is_outdated(source: Source, cite_key: str, renames: dict[str, str]) -> bool:
    """Whether a title LeafGit gave names another key, or is still the name of the file.

    Other titles are not LeafGit's to change: arXiv pages are called "[1706.03762] Title" too.
    """
    title = source.get("title", "")
    tag = _TAG_RE.match(title)
    if source.get("source", "").startswith(".ref/pdfs/"):
        return tag.group(1) != cite_key if tag else title.lower().endswith(".pdf")
    return bool(tag and tag.group(1) != cite_key and tag.group(1) in renames)


def _retitle(
    bridge: NotebookLMBridge,
    entries: list[BibEntry],
    sources: list[Source],
    renames: dict[str, str],
) -> Iterator[Step]:
    """Name the sources LeafGit uploaded `[citekey] Title`, also after the key changed."""
    by_key = {e.cite_key: e for e in entries}
    for source in sources:
        entry = by_key.get(source.get("cite_key", ""))
        if not entry or not source.get("remote_id"):
            continue
        if not _is_outdated(source, entry.cite_key, renames):
            continue
        try:
            bridge.rename_source(source["remote_id"], _source_title(entry))
        except NotebookLMError as exc:
            yield Step(citekey=entry.cite_key, status="failed", detail=str(exc)[:300])
            return
        yield Step(citekey=entry.cite_key, status="renamed", detail="Renamed on NotebookLM.")


# -- the PDFs again, on another computer ---------------------------------------------------------


def missing(store: RefStore, entries: list[BibEntry]) -> list[BibEntry]:
    items = store.items()
    return [e for e in entries if store.find(e, items) is None]


def pull(
    repo: Path,
    bib_path: Path,
    *,
    keys: list[str] | None = None,
    stop: Callable[[], bool] = lambda: False,
) -> Iterator[Step]:
    """Fetch the open copies of the papers that have no PDF here. The others are the author's
    to download: LeafGit signs in to no publisher."""
    store = RefStore(repo)
    entries = BibManager().list_entries(bib_path)
    for entry in missing(store, entries):
        if keys is not None and entry.cite_key not in keys:
            continue
        if stop():
            return
        yield fetch(store, entry, _copies(repo, entry))
        time.sleep(_PAUSE)


def fetch(
    store: RefStore,
    entry: BibEntry,
    copies: Iterable[tuple[str, str]],
    added_by: Author = "author",
) -> Step:
    """File the first of these copies whose first page shows the title of the entry."""
    store.ensure()
    target = store.tmp / f"fetch-{pdf_name(entry.cite_key)}"
    why = "No open copy was found."
    for url, source in copies:
        try:
            if source != "cache":
                download(url, target)
            elif Path(url).is_file():
                shutil.copyfile(url, target)
                check_pdf(target)
            else:
                continue
            if not title_on_page(entry.title, head_text(target)):
                raise RefError("The copy found is another paper, or a scan without text.")
            name = target.name.removeprefix("fetch-")
            store.adopt(target, entry, name=name, source=source, verified=True, added_by=added_by)
            return Step(citekey=entry.cite_key, status="fetched", detail=source)
        except (RefError, OSError) as exc:
            why = f"No open copy could be used ({source}: {exc})"
        finally:
            target.unlink(missing_ok=True)
    return Step(citekey=entry.cite_key, status="manual", detail=why, link=publisher_link(entry))


def _copies(repo: Path, entry: BibEntry) -> Iterator[tuple[str, str]]:
    """The file LeafGit downloaded before 1.33, if there is one, then the open copies."""
    yield str(PaperReader(repo)._safe_pdf_cache_path(entry.cite_key)), "cache"
    yield from open_copies(entry)


def draft_online(repo: Path, bib_path: Path, name: str) -> Draft:
    """Fetch the open copy of a DOI or arXiv ID and draft it."""
    bibtex = lookup(name)
    entry = parse_bibtex(bibtex)[0] if bibtex else None
    if entry is None:
        raise RefError(f"No paper was found for '{name.strip()}'. Give a DOI or an arXiv ID.")
    store = RefStore(repo)
    store.ensure()
    target = store.tmp / f"online-{hashlib.sha256(name.encode()).hexdigest()[:16]}.pdf"
    for url, _ in open_copies(entry):
        try:
            download(url, target)
            return store.draft(target, bib_path, name=pdf_name(entry.cite_key))
        except RefError:
            continue
        finally:
            target.unlink(missing_ok=True)
    where = publisher_link(entry) or "the publisher"
    raise RefError(
        f"'{entry.title}' has no open-access copy. Ask the author to download it from {where} "
        "and to add it in the References tab."
    )


# -- long work, in the background ----------------------------------------------------------------


class Job(BaseModel):
    """A pull or a sync that is running, or the last one that ran."""

    kind: str
    started_at: str = Field(default_factory=_now)
    running: bool = True
    total: int = 0
    steps: list[Step] = Field(default_factory=list)
    error: str = ""


class Jobs:
    """At most one pull and one sync per paper; a start during a run makes it run once more."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._jobs: dict[tuple[str, str], Job] = {}
        self._again: dict[tuple[str, str], Callable[[], Job]] = {}
        self._stopped: set[tuple[str, str]] = set()

    def get(self, repo: Path, kind: str) -> Job | None:
        return self._jobs.get((str(repo), kind))

    def wait(self, repo: Path, kind: str, seconds: float) -> str:
        """Wait for the end of a job, but not longer than `seconds`; why it failed, or ""."""
        end = time.monotonic() + seconds
        while (job := self.get(repo, kind)) and job.running and time.monotonic() < end:
            time.sleep(0.05)
        failed = [step.detail for step in job.steps if step.status == "failed"] if job else []
        return failed[0] if failed else job.error if job else ""

    def stop(self, repo: Path, kind: str) -> None:
        with self._guard:
            self._stopped.add((str(repo), kind))
            self._again.pop((str(repo), kind), None)

    def start(
        self,
        repo: Path,
        kind: str,
        work: Callable[[Callable[[], bool]], Iterator[Step]],
        *,
        total: int = 0,
        tell: Callable[[Job], None] = lambda job: None,
    ) -> Job:
        """Run `work(stop)` in a thread; `tell` hears of every step and of the end."""
        ident = (str(repo), kind)
        with self._guard:
            running = self._jobs.get(ident)
            if running and running.running:
                self._again[ident] = lambda: self.start(repo, kind, work, total=total, tell=tell)
                return running
            self._stopped.discard(ident)
            job = self._jobs[ident] = Job(kind=kind, total=total)

        def _run() -> None:
            try:
                for step in work(lambda: ident in self._stopped):
                    job.steps.append(step)
                    tell(job)
            except Exception as exc:  # a thread's error would be lost
                job.error = str(exc) or type(exc).__name__
            with self._guard:
                job.running = False
                again = self._again.pop(ident, None)
            tell(job)
            if again:
                again()

        threading.Thread(target=_run, name=f"refs-{kind}", daemon=True).start()
        return job


JOBS = Jobs()


def start_sync(
    repo: Path,
    bib_path: Path,
    *,
    upload: bool = True,
    retry: bool = False,
    tell: Callable[[Job], None] = lambda job: None,
) -> Job | None:
    """Sync in the background; None when the author linked no notebook."""
    if not NotebookLMBridge(repo).status()["bound"]:
        return None
    return JOBS.start(
        repo,
        "sync",
        lambda stop: sync(repo, bib_path, upload=upload, retry=retry, stop=stop),
        tell=tell,
    )
