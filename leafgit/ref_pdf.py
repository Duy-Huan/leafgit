"""What the PDF of a reference says about itself, and where an open copy of a reference is.

A PDF comes from the author, an agent or the network, so it is untrusted: only poppler reads it
(with a timeout), and nothing found in it is believed before the title it leads to is seen on its
first page. That is what keeps the DOI of a *cited* paper from naming the file.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import subprocess
from collections.abc import Iterator
from pathlib import Path
from xml.etree import ElementTree as ET

import httpx
from pydantic import BaseModel, Field

from leafgit.bib_manager import (
    _ARXIV_PREFIX_RE,
    _DOI_RE,
    _POLITE_UA,
    ArxivClient,
    BibEntry,
    CrossrefClient,
    OpenAlexClient,
    PaperMetadata,
    ScholarBibClient,
    ScholarError,
    SemanticScholarClient,
    _ascii_fold,
    _extract_arxiv_id,
    _extract_doi,
    _norm_title_words,
    _normalize_fetched_bibtex,
    format_bibtex_entry,
    parse_bibtex,
    same_paper,
    scholar_style_key,
)

MAX_PDF_BYTES = 200 * 1024 * 1024  # NotebookLM takes no larger file
_TIMEOUT = 30
_MAX_REDIRECTS = 5
_MAX_DOIS = 4  # the paper's own DOI is among the first ones on its first pages
_TITLE_ZONE = 3000  # letters of page 1 within which a paper's own title appears
_MIN_TITLE = 12  # letters; a shorter title ("BERT") matches too much to prove anything
_ARXIV_DOI = "10.48550/arxiv."
_OWN_DOI_RES = (  # how a page introduces its own DOI, the surest first
    re.compile(r"(?i)digital\s+object\s+identifier[\s:]*(?:https?://\S*?)?$"),
    re.compile(r"(?i)doi[\s:]*(?:https?://\S*?)?$"),
)
_CAPITALS_RE = re.compile(r"(?<![\w{\\])(\w*[A-Z]\w*[A-Z]\w*|\w+[A-Z]\w*)")
_WANTED = {
    "article": ("journal", "year", "volume", "pages"),
    "inproceedings": ("booktitle", "year", "pages"),
}


class RefError(ValueError):
    """A file that cannot be used as the PDF of a reference; the text is for the user."""


class PdfFacts(BaseModel):
    """What was found out about one PDF."""

    title: str = ""
    doi: str = ""
    arxiv_id: str = ""
    bibtex: str = ""
    source: str = ""  # crossref, openalex, arxiv, semantic_scholar, google_scholar; "" = by hand
    verified: bool = False  # official metadata whose title is on the first page
    warnings: list[str] = Field(default_factory=list)


def check_pdf(path: Path) -> None:
    """Refuse what is not a PDF, or too large for NotebookLM."""
    size = path.stat().st_size
    if size > MAX_PDF_BYTES:
        raise RefError(f"The file is larger than {MAX_PDF_BYTES // 1024**2} MB.")
    with path.open("rb") as fp:
        if b"%PDF-" not in fp.read(1024):
            raise RefError("This is not a PDF file.")


def _poppler(path: Path, *options: str) -> str:
    """Text output of pdftotext for a file, "" when poppler is missing or gives up."""
    try:
        proc = subprocess.run(
            ["pdftotext", "-q", *options, "--", str(path), "-"],
            capture_output=True,
            timeout=_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if b"password" in proc.stderr.lower():
        raise RefError("The PDF is protected by a password.")
    return proc.stdout.decode("utf-8", errors="replace")


def head_text(path: Path, pages: int = 2) -> str:
    """The text of the first pages; pages are separated by a form feed."""
    return _poppler(path, "-l", str(pages))


def _letters(text: str) -> str:
    """Only the letters and digits: line breaks, hyphens and ligatures no longer matter."""
    return "".join(_norm_title_words(_ascii_fold(text)))


def title_on_page(title: str, text: str) -> bool:
    """Whether the first page is that of a paper with this title."""
    wanted = _letters(title)
    page = _letters(text.split("\f", 1)[0])
    return len(wanted) >= _MIN_TITLE and wanted in page[: _TITLE_ZONE + len(wanted)]


def find_dois(text: str) -> list[str]:
    """DOIs in reading order, those introduced as the paper's own first."""
    ranked: list[tuple[int, str]] = []
    for match in _DOI_RE.finditer(text):
        before = text[max(0, match.start() - 60) : match.start()]
        rank = next((i for i, own in enumerate(_OWN_DOI_RES) if own.search(before)), 9)
        ranked.append((rank, match.group(1).rstrip(".,;:)")))
    return list(dict.fromkeys(doi for _, doi in sorted(ranked, key=lambda item: item[0])))


def find_arxiv_id(text: str) -> str:
    """The arXiv ID stamped on the first page."""
    match = _ARXIV_PREFIX_RE.search(text.split("\f", 1)[0])
    return match.group(1) if match else ""


def _big_lines(path: Path) -> list[str]:
    """The texts of page 1 in the largest letters, largest first: usually the title is one."""
    raw = _poppler(path, "-l", "1", "-bbox-layout")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return []
    sizes: dict[int, list[str]] = {}
    for line in root.iter("{http://www.w3.org/1999/xhtml}line"):
        box = [float(line.get(side, "0")) for side in ("xMin", "yMin", "xMax", "yMax")]
        width, height = box[2] - box[0], box[3] - box[1]
        if width > height > 0:  # the arXiv stamp runs up the margin
            words = " ".join(word.text or "" for word in line)
            sizes.setdefault(round(height), []).append(words)
    found = [" ".join(sizes[size]).strip() for size in sorted(sizes, reverse=True)[:3]]
    return [text for text in found if _MIN_TITLE <= len(text) <= 300]


def guess_titles(path: Path, text: str) -> list[str]:
    """Candidate titles: the one in the file's properties if page 1 shows it, then big print."""
    try:
        proc = subprocess.run(
            ["pdfinfo", "--", str(path)], capture_output=True, timeout=_TIMEOUT, check=False
        )
        info = proc.stdout.decode("utf-8", errors="replace")
    except (OSError, subprocess.TimeoutExpired):
        info = ""
    match = re.search(r"(?m)^Title:[ \t]*(.+)$", info)
    named = [match.group(1).strip()] if match and title_on_page(match.group(1), text) else []
    return list(dict.fromkeys(named + _big_lines(path)))


def protect_capitals(title: str) -> str:
    """Brace the words BibTeX styles would put in lower case (`FPGA`, `ResNet`, `3D`)."""
    if "{" in title or title.upper() == title:
        return title
    return _CAPITALS_RE.sub(r"{\1}", title)


def _entry(bibtex: str) -> BibEntry | None:
    parsed = parse_bibtex(bibtex)
    return parsed[0] if parsed else None


def _by_doi(doi: str) -> tuple[str, str]:
    """(BibTeX, source) of a DOI from an official register."""
    if doi.lower().startswith(_ARXIV_DOI):
        return _by_arxiv(doi[len(_ARXIV_DOI) :])
    if raw := CrossrefClient().fetch_bibtex_by_doi(doi):
        return _normalize_fetched_bibtex(raw), "crossref"
    meta = OpenAlexClient().search_paper(doi, doi=doi)
    return (meta.bibtex, "openalex") if meta else ("", "")


def _by_arxiv(arxiv_id: str) -> tuple[str, str]:
    meta = ArxivClient().fetch_by_id(arxiv_id)
    return (meta.bibtex, "arxiv") if meta else ("", "")


def lookup(name: str) -> str:
    """The official BibTeX of a DOI or arXiv ID, "" when there is none."""
    doi, arxiv_id = _extract_doi(name), _extract_arxiv_id(name)
    if doi:
        return _by_doi(doi)[0]
    return _by_arxiv(arxiv_id)[0] if arxiv_id else ""


def _by_title(titles: list[str]) -> Iterator[tuple[str, str]]:
    """Official registers for every candidate, Google Scholar only when none knows it."""
    client = ScholarBibClient()
    for title in titles:
        if found := client._fallback_official_apis(title):
            yield found.bibtex, found.source
    if titles:
        try:
            if found := client.search_and_fetch_bibtex(titles[0]):
                yield found.bibtex, found.source
        except ScholarError:
            return


def _candidates(text: str, titles: list[str]) -> Iterator[tuple[str, str]]:
    """Metadata that may be the paper's, the most reliable way first."""
    if arxiv_id := find_arxiv_id(text):
        yield _by_arxiv(arxiv_id)
    for doi in find_dois(text)[:_MAX_DOIS]:
        yield _by_doi(doi)
    yield from _by_title(titles)


def missing_fields(entry: BibEntry) -> list[str]:
    """What a complete entry of this type has and this one lacks."""
    if entry.fields.get("eprint"):
        return []
    return [name for name in _WANTED.get(entry.entry_type, ()) if not entry.fields.get(name)]


def arxiv_id_of(entry: BibEntry) -> str:
    """The arXiv ID an entry names in `eprint`, its DOI or its URL."""
    eprint = entry.fields.get("eprint", "").strip()
    doi = entry.doi.strip()
    if doi.lower().startswith(_ARXIV_DOI):
        eprint = eprint or doi[len(_ARXIV_DOI) :]
    found = _extract_arxiv_id(eprint) or _extract_arxiv_id(f"{entry.url} ")
    return re.sub(r"v\d+$", "", found)


def identify(path: Path) -> PdfFacts:
    """Find the official BibTeX of a PDF; without one, a draft for the author to fill in."""
    text = head_text(path)
    titles = guess_titles(path, text)
    for bibtex, source in _candidates(text, titles):
        entry = _entry(bibtex)
        if entry is None or not title_on_page(entry.title, text):
            continue
        entry.fields["title"] = protect_capitals(entry.title)
        entry.raw_bibtex = format_bibtex_entry(entry)
        lacking = missing_fields(entry)
        return PdfFacts(
            title=entry.title,
            doi=entry.doi,
            arxiv_id=arxiv_id_of(entry),
            bibtex=entry.raw_bibtex,
            source=source,
            verified=True,
            warnings=[f"Missing: {', '.join(lacking)}."] if lacking else [],
        )
    title = titles[0] if titles else ""
    draft = BibEntry(cite_key="ref", entry_type="misc", title=title, fields={"title": title})
    draft.cite_key = scholar_style_key(draft)
    why = (
        "No official metadata matches this PDF (or the services could not be reached)."
        if text.strip()
        else "The PDF has no readable text on its first pages (a scan?)."
    )
    return PdfFacts(
        title=title,
        arxiv_id=find_arxiv_id(text),
        bibtex=format_bibtex_entry(draft),
        warnings=[f"{why} Fill in the entry by hand."],
    )


# -- an open copy of a reference -----------------------------------------------------------------


def open_copies(entry: BibEntry) -> Iterator[tuple[str, str]]:
    """(URL, source) of free copies, from official registers only: a URL written in the .bib is
    never fetched, because a co-author can put anything there."""
    if arxiv_id := arxiv_id_of(entry):
        yield f"https://arxiv.org/pdf/{arxiv_id}", "arxiv"
    title = entry.title.replace("{", "").replace("}", "")
    lookups = (
        ("openalex", lambda: OpenAlexClient().search_paper(title, doi=entry.doi)),
        ("arxiv", lambda: ArxivClient().search_paper(title)),
        ("semantic_scholar", lambda: SemanticScholarClient().search_paper(title)),
    )
    for source, lookup in lookups:
        meta = lookup() if title else None
        if not meta or not _same_work(entry, meta):
            continue
        if meta.arxiv_id and not arxiv_id:
            arxiv_id = meta.arxiv_id
            yield f"https://arxiv.org/pdf/{arxiv_id}", "arxiv"
        if meta.open_access_pdf:
            yield re.sub(r"^http://", "https://", meta.open_access_pdf), source


def _same_work(entry: BibEntry, meta: PaperMetadata) -> bool:
    """The same title, whatever the year: a preprint is older than the paper it became."""
    found = BibEntry(cite_key="x", title=meta.title)
    return same_paper(entry.model_copy(update={"doi": "", "year": ""}), found)


def _refuse_private(url: httpx.URL) -> None:
    """https to a public address only, so that a register cannot send LeafGit into the LAN."""
    if url.scheme != "https":
        raise RefError("The copy is not offered over https.")
    try:
        found = socket.getaddrinfo(url.host, url.port or 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise RefError(f"{url.host} could not be reached.") from exc
    if not all(ipaddress.ip_address(str(info[4][0])).is_global for info in found):
        raise RefError(f"{url.host} is not a public address.")


def download(url: str, target: Path) -> None:
    """Fetch a PDF into `target`; every redirect is checked, and nothing is kept on failure."""
    target.parent.mkdir(parents=True, exist_ok=True)
    here = httpx.URL(url)
    try:
        with httpx.Client(timeout=60.0, headers={"User-Agent": _POLITE_UA}) as client:
            for _ in range(_MAX_REDIRECTS + 1):
                _refuse_private(here)
                with client.stream("GET", here) as resp:
                    if resp.is_redirect:
                        here = here.join(resp.headers["location"])
                        continue
                    if resp.status_code != 200:
                        raise RefError(f"{here.host} answered HTTP {resp.status_code}.")
                    _store(resp, target)
                break
            else:
                raise RefError(f"{here.host} redirects too often.")
        check_pdf(target)
    except httpx.HTTPError as exc:
        target.unlink(missing_ok=True)
        raise RefError(f"{here.host} could not be reached.") from exc
    except RefError:
        target.unlink(missing_ok=True)
        raise


def _store(resp: httpx.Response, target: Path) -> None:
    size = 0
    with target.open("wb") as fp:
        for block in resp.iter_bytes():
            size += len(block)
            if size > MAX_PDF_BYTES:
                raise RefError(f"The copy is larger than {MAX_PDF_BYTES // 1024**2} MB.")
            fp.write(block)
