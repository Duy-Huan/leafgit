"""BibTeX parser, normalizer, and Google Scholar (Cite -> BibTeX) client."""

from __future__ import annotations

import difflib
import hashlib
import html
import json
import os
import random
import re
import time
import unicodedata
import urllib.parse
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel, Field

from leafgit import __version__
from leafgit.fsutil import (
    atomic_write_bytes,
    one_writer,
    os_error_text,
    save_json,
    save_source,
    writing,
)

_POLITE_UA = f"LeafGit/{__version__} (https://github.com/Duy-Huan/leafgit)"

USER_AGENTS = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_7) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/18.0 Safari/605.1.15",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:132.0) Gecko/20100101 Firefox/132.0",
    "Mozilla/5.0 (X11; Fedora; Linux x86_64; rv:131.0) Gecko/20100101 Firefox/131.0",
)

_SCHOLAR_FIELD_ORDER = (
    "title",
    "author",
    "journal",
    "booktitle",
    "volume",
    "number",
    "pages",
    "year",
    "organization",
    "publisher",
)
# Field names are parsed case-insensitively; these are conventionally written in camel case.
_FIELD_CASE = {"archiveprefix": "archivePrefix", "primaryclass": "primaryClass"}

_ENTRY_START_RE = re.compile(r"@([a-zA-Z]+)\s*([{(])\s*([^,\s]+)\s*,")  # `@book(key,` is BibTeX too
_NEXT_ENTRY_RE = re.compile(r"^[ \t]*@[a-zA-Z]+\s*[{(]", re.MULTILINE)
_CID_RE = re.compile(r'data-cid="([^"]+)"')
_PAPER_LINK_RE = re.compile(r'<h3[^>]*class="gs_rt"[^>]*>.*?<a[^>]*href="([^"]+)"', re.DOTALL)
_BIB_LINK_RE = re.compile(r'href="(https://scholar\.googleusercontent\.com/scholar\.bib[^"]+)"')
_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"'<>}{\\^`]+)")
# Old DOIs hold `<0130:DNF>`; the `>` of a DOI written between angle brackets is not a part of it.
_ASKED_DOI_RE = re.compile(r"\b(10\.\d{4,9}/(?:<\w[^\s<>]*>|[^\s\"'<>}{\\^`])+)")
_ARXIV_ID = r"(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[a-z]{2})?/\d{7})(?:v\d+)?"  # also hep-th/9711200
_ARXIV_PREFIX_RE = re.compile(
    rf"(?:arxiv\.org/(?:abs|pdf|html)/|arxiv:\s*)({_ARXIV_ID})", re.IGNORECASE
)
_ARXIV_BARE_RE = re.compile(rf"^{_ARXIV_ID}$", re.IGNORECASE)
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def _extract_doi(text: str) -> str:
    text = text.strip()
    if "://" in text:  # a link: `%3C` is `<`, and `?utm_source=` or `#page` is no part of the DOI
        text = re.sub(r"[?#]\w[^\s>]*", "", urllib.parse.unquote(text))
    m = _ASKED_DOI_RE.search(text)
    return m.group(1).rstrip(".,;:)") if m else ""


def _plain_doi(text: str) -> str:
    """The DOI of a `doi` field, which may hold a link or `\\_`; what is no DOI stays."""
    text = text.replace("\\_", "_").strip()
    return re.sub(r"(?i)^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", text)


def _extract_arxiv_id(text: str) -> str:
    cleaned = text.strip()
    m = _ARXIV_PREFIX_RE.search(cleaned)
    if m:
        return m.group(1)
    if _ARXIV_BARE_RE.match(cleaned):
        return cleaned
    return ""


def _norm_title_words(text: str) -> list[str]:
    clean = text.replace("{", "").replace("}", "").lower()
    return [w for w in _NON_ALNUM_RE.split(clean) if w]


def _title_similarity(query: str, candidate: str) -> float:
    q_words = _norm_title_words(query)
    c_words = _norm_title_words(candidate)
    if not q_words or not c_words:
        return 0.0
    q_set, c_set = set(q_words), set(c_words)
    jaccard = len(q_set & c_set) / len(q_set | c_set)
    contain = len(q_set & c_set) / min(len(q_set), len(c_set))
    seq = difflib.SequenceMatcher(None, " ".join(q_words), " ".join(c_words)).ratio()
    return max(seq, 0.5 * jaccard + 0.5 * contain)


def far_apart(title: str, other: str) -> bool:
    """Whether two titles are certainly of two papers, and not one of them corrected."""
    one, two = (
        {w for w in _norm_title_words(_ascii_fold(t)) if len(w) > 3} for t in (title, other)
    )
    if not one or not two or _title_similarity(title, other) >= 0.8:
        return False
    return len(one & two) <= min(len(one), len(two)) / 2


_TEX_ACCENT_RE = re.compile(r"\\[a-zA-Z]+\s*|\\.")


def _ascii_fold(text: str) -> str:
    """`Nguy{\\~e}n`, `Nguyễn` and `Đặng` -> `Nguyen`, `Dang` (how Scholar writes its keys)."""
    text = _TEX_ACCENT_RE.sub("", text).replace("{", "").replace("}", "")
    text = text.replace("đ", "d").replace("Đ", "D")
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")


def same_paper(a: BibEntry, b: BibEntry) -> bool:
    """Whether two entries describe one paper, strictly enough to move `\\cite{}` from a to b.

    Same DOI; or the same title words; or one title is the other plus a subtitle (both at least
    four words); or nearly the same title. Years that differ rule a title match out, and so do
    two different DOIs. A wrong "yes" makes the paper cite another work, so when unsure: no.
    """
    doi_a, doi_b = a.doi.strip().lower(), b.doi.strip().lower()
    if doi_a and doi_b:
        return doi_a == doi_b
    wa, wb = _norm_title_words(_ascii_fold(a.title)), _norm_title_words(_ascii_fold(b.title))
    if not wa or not wb:
        return False
    ya, yb = a.year.strip(), b.year.strip()
    if ya and yb and ya != yb:
        return False
    if wa == wb:
        return True
    short, long_ = (wa, wb) if len(wa) <= len(wb) else (wb, wa)
    if len(short) >= 4 and long_[: len(short)] == short:
        return True
    ratio = difflib.SequenceMatcher(None, " ".join(wa), " ".join(wb)).ratio()
    return ratio >= 0.95 and len(short) >= 3


def _make_cite_key(first_author: str, year: str, title: str) -> str:
    first_author = _ascii_fold(first_author)
    tokens = first_author.split(",")[0].split() if first_author.strip() else []
    surname = _NON_ALNUM_RE.sub("", tokens[-1].lower()) if tokens else "ref"
    stop = {"a", "an", "the", "of", "for", "on", "in", "to"}
    words = [w for w in _norm_title_words(_ascii_fold(title)) if w not in stop]
    head = words[0] if words else "paper"
    return f"{surname or 'ref'}{year or 'nd'}{head}"


def _reconstruct_openalex_abstract(inv_index: Any) -> str:
    if not isinstance(inv_index, dict) or not inv_index:
        return ""
    pairs: list[tuple[int, str]] = []
    for word, positions in inv_index.items():
        if isinstance(positions, list):
            for pos in positions:
                if isinstance(pos, int):
                    pairs.append((pos, str(word)))
    pairs.sort(key=lambda item: item[0])
    return " ".join(w for _, w in pairs)


def _normalize_fetched_bibtex(raw: str) -> str:
    parsed = parse_bibtex(raw)
    if not parsed:
        return raw.strip()
    entry = parsed[0]
    cleaned: dict[str, str] = {}
    for k, v in entry.fields.items():
        val = html.unescape(v)
        if k == "pages":
            val = val.replace("\u2013", "--").replace("\u2014", "--")
        cleaned[k] = val
    entry.fields = cleaned
    return format_bibtex_entry(entry)


class ScholarError(Exception):
    """Base error for Google Scholar requests."""


class ScholarRateLimitError(ScholarError):
    """Raised when Google Scholar rate-limits (HTTP 429) or requires CAPTCHA verification."""


class ChangedEntryError(ValueError):
    """The entry the author edited is not the one in the file any more."""


class ScholarResult(BaseModel):
    """Official BibTeX and metadata fetched from academic registries / Google Scholar."""

    title: str = ""
    bibtex: str
    scholar_url: str
    paper_url: str = ""
    source: str = "google_scholar"


class BibEntry(BaseModel):
    """Structured representation of a single BibTeX entry."""

    cite_key: str
    entry_type: str = "article"
    title: str = ""
    author: str = ""
    year: str = ""
    venue: str = ""
    url: str = ""
    doi: str = ""
    scholar_url: str = ""
    fields: dict[str, str] = Field(default_factory=dict)
    raw_bibtex: str = ""
    # Fields that name a macro (`journal = tip`, `month = jan`): in braces they would be its name.
    macros: list[str] = Field(default_factory=list)
    # LeafGit cannot read all of it (a missing brace, `"a" # b`): it is written back as it was.
    verbatim: bool = False


def scholar_style_key(entry: BibEntry) -> str:
    """The key Google Scholar's Cite -> BibTeX gives: first author's surname, year, title word."""
    first = re.split(r"\s+and\s+", entry.author.strip(), maxsplit=1)[0] if entry.author else ""
    return _make_cite_key(first, entry.year.strip(), entry.title)


def _scholar_search_url(query: str) -> str:
    return f"https://scholar.google.com/scholar?q={urllib.parse.quote_plus(query)}"


def _parse_fields(body: str) -> tuple[dict[str, str], list[str], bool]:
    """(fields, those of them that are macros, whether all of the text was understood)."""
    fields: dict[str, str] = {}
    macros: list[str] = []
    i = 0
    n = len(body)
    while i < n:
        while i < n and body[i] in " \t\r\n,":
            i += 1
        if i >= n:
            return fields, macros, True
        key_start = i
        while i < n and (body[i].isalnum() or body[i] in "_-"):
            i += 1
        key = body[key_start:i].strip().lower()
        while i < n and body[i] in " \t\r\n":
            i += 1
        if not key or i >= n or body[i] != "=":
            break
        i += 1
        while i < n and body[i] in " \t\r\n":
            i += 1
        if i >= n:
            break
        if body[i] == "{":
            depth = 1
            i += 1
            val_start = i
            while i < n and depth > 0:
                if body[i] == "{":
                    depth += 1
                elif body[i] == "}":
                    depth -= 1
                i += 1
            end = i - 1 if depth == 0 else i
            value = body[val_start:end].strip()
        elif body[i] == '"':
            i += 1
            val_start = i
            brace_depth = 0
            while i < n:
                ch = body[i]
                if ch == "\\" and i + 1 < n:
                    i += 2
                    continue
                if ch == "{":
                    brace_depth += 1
                elif ch == "}" and brace_depth > 0:
                    brace_depth -= 1
                elif ch == '"' and brace_depth == 0:
                    break
                i += 1
            value = body[val_start:i].strip()
            if i < n and body[i] == '"':
                i += 1
        else:
            val_start = i
            while i < n and body[i] not in ",\r\n}":
                i += 1
            value = body[val_start:i].strip()
            if value and not value.isdigit():
                macros.append(key)
        fields[key] = re.sub(r"\s+", " ", value)
    return fields, macros, not body[i:].strip()


def format_bibtex_entry(entry: BibEntry) -> str:
    """Format a BibEntry the way Google Scholar's Cite -> BibTeX writes it."""
    if entry.verbatim:
        return re.sub(
            r"([{(])\s*[^,\s]+", lambda m: m.group(1) + entry.cite_key, entry.raw_bibtex, count=1
        )
    present = [k for k in _SCHOLAR_FIELD_ORDER if entry.fields.get(k)]
    present += sorted(k for k, v in entry.fields.items() if v and k not in _SCHOLAR_FIELD_ORDER)
    value = {k: v if k in entry.macros else f"{{{v}}}" for k, v in entry.fields.items()}
    body = ",\n".join(f"  {_FIELD_CASE.get(k, k)}={value[k]}" for k in present)
    return "\n".join(
        part for part in (f"@{entry.entry_type}{{{entry.cite_key},", body, "}") if part
    )


def parse_bibtex(text: str) -> list[BibEntry]:
    """Parse a .bib string into structured BibEntry objects with Google Scholar links."""
    return _parse_with_rest(text)[0]


def _parse_with_rest(text: str) -> tuple[list[BibEntry], list[str]]:
    """(the entries, the text before each of them and after the last): `@string`, comments."""
    entries: list[BibEntry] = []
    rest: list[str] = []
    end = 0
    pos = 0
    length = len(text)

    while pos < length:
        match = _ENTRY_START_RE.search(text, pos)
        if not match:
            break
        entry_type = match.group(1).lower()
        cite_key = match.group(3).strip()
        body_start = match.end()
        round_ = match.group(2) == "("  # ends at the `)` outside every brace
        if round_ and text[text.rfind("\n", 0, match.start()) + 1 : match.start()].strip():
            pos = body_start  # words of a comment, "@home (a, b)"
            continue
        depth = 1
        idx = body_start
        while idx < length and depth > 0:
            if text[idx] == "{":
                depth += 1
            elif text[idx] == "}" or (round_ and depth == 1 and text[idx] == ")"):
                depth -= 1
            idx += 1
        if entry_type in {"comment", "preamble", "string"}:
            pos = idx
            continue
        if depth:  # a brace is missing: the next entry is not a part of this one
            following = _NEXT_ENTRY_RE.search(text, body_start)
            idx = following.start() if following else length
        body = text[body_start : idx if depth else idx - 1]
        fields, macros, understood = _parse_fields(body)
        title = fields.get("title", "")
        venue = fields.get("journal") or fields.get("journaltitle")  # biblatex: `journaltitle`
        venue = venue or fields.get("booktitle") or fields.get("publisher", "")
        year = fields.get("year") or re.sub(r"^\D*(\d{4}).*|.*", r"\1", fields.get("date", ""))
        clean_title = title.replace("{", "").replace("}", "")
        scholar_url = _scholar_search_url(clean_title or cite_key)

        entry = BibEntry(
            cite_key=cite_key,
            entry_type=entry_type,
            title=title,
            author=fields.get("author", ""),
            year=year,
            venue=venue,
            url=fields.get("url", ""),
            doi=_plain_doi(fields.get("doi", "")),
            scholar_url=scholar_url,
            fields=fields,
            macros=macros,
            verbatim=bool(depth) or not understood,
        )
        entry.raw_bibtex = text[match.start() : idx].strip()
        entries.append(entry)
        rest.append(text[end : match.start()])
        pos = end = idx

    return entries, [*rest, text[end:]]


def write_bib(path: Path, entries: Sequence[BibEntry | None]) -> None:
    """Put `entries` in place of those in the file: one for each (None: deleted), then new ones.

    What is no entry (`@string`, `@preamble`, comments) stays where it is.
    """
    text = path.read_bytes().decode("utf-8", "replace") if path.is_file() else ""
    _, rest = _parse_with_rest(text)
    parts = [rest[0].removeprefix("\ufeff")]
    for at, entry in enumerate(entries, 1):
        parts += [format_bibtex_entry(entry) if entry else "", rest[at] if at < len(rest) else ""]
    whole = "\n\n".join(part.strip() for part in parts if part.strip())
    save_source(path, whole.replace("\r\n", "\n") + ("\n" if whole else ""))


class ScholarBibClient:
    """Fetches canonical BibTeX via official academic APIs (Crossref, OpenAlex, arXiv) + Scholar."""

    def __init__(
        self,
        delay_range: tuple[float, float] = (2.0, 4.0),
        proxy: str | None = None,
        timeout: float = 20.0,
    ) -> None:
        self.delay_range = delay_range
        self.proxy = proxy if proxy is not None else os.environ.get("LEAFGIT_SCHOLAR_PROXY")
        self.timeout = timeout
        self._scholar_cooldown_until: float = 0.0
        # Set when Google answered with HTTP 429 or its robot check: what came back is then
        # Crossref/OpenAlex/arXiv BibTeX, and the author can paste Scholar's own from a browser.
        self.scholar_blocked = False

    def _headers(self) -> dict[str, str]:
        return {
            "User-Agent": random.choice(USER_AGENTS),
            "Accept-Language": "en-US,en;q=0.9",
        }

    def _polite_sleep(self) -> None:
        lo, hi = self.delay_range
        if hi > 0:
            time.sleep(random.uniform(lo, hi))

    def _get_checked(self, client: httpx.Client, url: str) -> str:
        try:
            resp = client.get(url, headers=self._headers(), follow_redirects=True)
        except httpx.HTTPError as exc:
            raise ScholarError(f"Google Scholar request failed: {os_error_text(exc)}") from exc
        if resp.status_code == 429:
            raise ScholarRateLimitError("Google Scholar rate limit (HTTP 429). Try later or proxy.")
        if resp.status_code >= 400:
            raise ScholarError(f"Google Scholar HTTP error {resp.status_code}.")
        text = resp.text
        lowered = text.lower()
        blocked = ("not a robot", "gs_captcha", "/sorry/", "<title>verifying")
        if any(marker in lowered for marker in blocked):
            raise ScholarRateLimitError(
                "Google Scholar requested human verification (CAPTCHA). Configure a proxy or retry."
            )
        return text

    def _fallback_official_apis(
        self, query: str, *, doi: str = "", arxiv_id: str = ""
    ) -> ScholarResult | None:
        """Resolve canonical BibTeX via zero-CAPTCHA official APIs (Crossref/OpenAlex/arXiv/S2)."""
        scholar_url = _scholar_search_url(query)
        crossref = CrossrefClient(timeout=min(self.timeout, 15.0))
        openalex = OpenAlexClient(timeout=min(self.timeout, 15.0))
        arxiv = ArxivClient(timeout=min(self.timeout, 15.0))

        if doi:
            bib = crossref.fetch_bibtex_by_doi(doi)
            if bib:
                norm = _normalize_fetched_bibtex(bib)
                parsed = parse_bibtex(norm)
                return ScholarResult(
                    title=parsed[0].title if parsed else query,
                    bibtex=norm,
                    scholar_url=scholar_url,
                    paper_url=f"https://doi.org/{doi}",
                    source="crossref",
                )
            oa = openalex.search_paper(query, doi=doi)
            if oa and oa.bibtex:
                return ScholarResult(
                    title=oa.title or query,
                    bibtex=oa.bibtex,
                    scholar_url=scholar_url,
                    paper_url=oa.open_access_pdf or f"https://doi.org/{doi}",
                    source="openalex",
                )

        if arxiv_id:
            ax = arxiv.fetch_by_id(arxiv_id)
            if ax and ax.bibtex:
                return ScholarResult(
                    title=ax.title or query,
                    bibtex=ax.bibtex,
                    scholar_url=scholar_url,
                    paper_url=ax.open_access_pdf or f"https://arxiv.org/abs/{arxiv_id}",
                    source="arxiv",
                )

        oa = openalex.search_paper(query)
        if oa and oa.bibtex:
            if oa.doi and not oa.doi.lower().startswith("10.48550/"):
                cr_bib = crossref.fetch_bibtex_by_doi(oa.doi)
                if cr_bib:
                    norm = _normalize_fetched_bibtex(cr_bib)
                    parsed = parse_bibtex(norm)
                    return ScholarResult(
                        title=parsed[0].title if parsed else (oa.title or query),
                        bibtex=norm,
                        scholar_url=scholar_url,
                        paper_url=oa.open_access_pdf or f"https://doi.org/{oa.doi}",
                        source="crossref",
                    )
            return ScholarResult(
                title=oa.title or query,
                bibtex=oa.bibtex,
                scholar_url=scholar_url,
                paper_url=oa.open_access_pdf or (f"https://doi.org/{oa.doi}" if oa.doi else ""),
                source="openalex",
            )

        cr = crossref.search_bibtex(query)
        if cr is not None:
            return cr

        ax = arxiv.search_paper(query)
        if ax and ax.bibtex:
            return ScholarResult(
                title=ax.title or query,
                bibtex=ax.bibtex,
                scholar_url=scholar_url,
                paper_url=ax.open_access_pdf,
                source="arxiv",
            )

        s2 = SemanticScholarClient(timeout=min(self.timeout, 15.0)).search_paper(query)
        if s2 and s2.bibtex:
            norm = _normalize_fetched_bibtex(s2.bibtex)
            return ScholarResult(
                title=s2.title or query,
                bibtex=norm,
                scholar_url=scholar_url,
                paper_url=s2.open_access_pdf or (f"https://doi.org/{s2.doi}" if s2.doi else ""),
                source="semantic_scholar",
            )
        return None

    def search_and_fetch_bibtex(self, query: str) -> ScholarResult | None:
        """Fetch official BibTeX, using DOI/arXiv directly and falling back automatically on 429."""
        doi = _extract_doi(query)
        arxiv_id = _extract_arxiv_id(query)
        if doi or arxiv_id:
            direct = self._fallback_official_apis(query, doi=doi, arxiv_id=arxiv_id)
            if direct is not None:
                return direct

        scholar_url = _scholar_search_url(query)
        if time.monotonic() < self._scholar_cooldown_until:
            self.scholar_blocked = True
            return self._fallback_official_apis(query, doi=doi, arxiv_id=arxiv_id)

        client_kwargs: dict[str, Any] = {"timeout": self.timeout}
        if self.proxy:
            client_kwargs["proxy"] = self.proxy

        try:
            with httpx.Client(**client_kwargs) as client:
                search_html = self._get_checked(client, scholar_url)
                cid_match = _CID_RE.search(search_html)
                if not cid_match:
                    return self._fallback_official_apis(query, doi=doi, arxiv_id=arxiv_id)
                cid = cid_match.group(1)
                link_match = _PAPER_LINK_RE.search(search_html)
                paper_url = html.unescape(link_match.group(1)) if link_match else ""

                self._polite_sleep()
                cite_url = (
                    f"https://scholar.google.com/scholar?q=info:{cid}:scholar.google.com/"
                    "&output=cite&scirp=0&hl=en"
                )
                cite_html = self._get_checked(client, cite_url)
                bib_match = _BIB_LINK_RE.search(cite_html)
                if not bib_match:
                    return self._fallback_official_apis(query, doi=doi, arxiv_id=arxiv_id)

                self._polite_sleep()
                bib_url = html.unescape(bib_match.group(1))
                bibtex = self._get_checked(client, bib_url).strip()
        except ScholarRateLimitError:
            self.scholar_blocked = True
            fallback = self._fallback_official_apis(query, doi=doi, arxiv_id=arxiv_id)
            if fallback is not None:
                self._scholar_cooldown_until = time.monotonic() + 300.0
                return fallback
            raise
        except ScholarError:
            fallback = self._fallback_official_apis(query, doi=doi, arxiv_id=arxiv_id)
            if fallback is not None:
                return fallback
            raise

        parsed = parse_bibtex(bibtex)
        title = parsed[0].title if parsed else query
        return ScholarResult(
            title=title,
            bibtex=bibtex,
            scholar_url=scholar_url,
            paper_url=paper_url,
            source="google_scholar",
        )


class BibManager:
    """High-level manager for reading, normalizing, and syncing .bib files with Google Scholar."""

    def __init__(self, scholar_client: ScholarBibClient | None = None) -> None:
        self.scholar = scholar_client if scholar_client is not None else ScholarBibClient()

    def list_entries(self, bib_path: Path) -> list[BibEntry]:
        """Parse and return all BibTeX entries from bib_path."""
        if not bib_path.exists():
            return []
        return parse_bibtex(bib_path.read_text(encoding="utf-8", errors="replace"))

    def add_entry(self, bib_path: Path, raw_bibtex: str) -> BibEntry:
        """Parse and add (or update by cite_key) a BibTeX entry in bib_path."""
        entry, _, _ = self.add_or_rename_entry(bib_path, raw_bibtex)
        return entry

    @one_writer(lambda self, bib_path, *_a, **_k: bib_path)
    def add_or_rename_entry(
        self,
        bib_path: Path,
        raw_bibtex: str,
        *,
        replace_cite_key: str | None = None,
        repo_path: Path | None = None,
        log_root: Path | None = None,
        base: str | None = None,
    ) -> tuple[BibEntry, dict[str, str], dict[str, int]]:
        """Add/update a BibTeX entry; if `replace_cite_key` changed, rewrite `\\cite{}` in .tex.

        A key change is remembered under `log_root` (default `repo_path`) even when the .tex files
        are left alone, so "Sync \\cite{} with paper" can apply it later. `base` is the text of
        the old entry that the author edited: ChangedEntryError when the file has another one now.
        """
        log_root = log_root if log_root is not None else repo_path
        parsed = parse_bibtex(raw_bibtex)
        if not parsed:
            raise ValueError("No valid BibTeX entry found.")
        if len(parsed) > 1:  # the others would be lost without a word
            raise ValueError(f"The text holds {len(parsed)} BibTeX entries: add them one by one.")
        new_entry = parsed[0]
        existing = self.list_entries(bib_path)
        renamed_keys: dict[str, str] = {}
        tex_updates: dict[str, int] = {}

        old_key = (replace_cite_key or "").strip()
        old_entry = next((e for e in existing if old_key and e.cite_key == old_key), None)
        now = old_entry.raw_bibtex.replace("\r\n", "\n") if old_entry else ""
        if base is not None and now != base.replace("\r\n", "\n"):
            raise ChangedEntryError(f"'{old_key}' changed in {bib_path.name} meanwhile.")
        if (
            old_entry is not None
            and old_key != new_entry.cite_key
            and not (same_paper(old_entry, new_entry) or _unknown_paper(old_entry))
        ):
            # Another paper than the selected one: never move its \cite{} to it. Add it next
            # to the old entry under a key of its own; the old entry is left as it was.
            new_entry.cite_key = _unique_cite_key(
                new_entry.cite_key, {e.cite_key for e in existing}
            )
            new_entry.raw_bibtex = format_bibtex_entry(new_entry)
            bib_path.parent.mkdir(parents=True, exist_ok=True)
            write_bib(bib_path, [*existing, new_entry])
            return new_entry, renamed_keys, tex_updates
        others = {e.cite_key for e in existing if e.cite_key != old_key}
        if old_entry is not None and old_key != new_entry.cite_key:
            # The key of another entry is never taken over: that would delete the other paper
            # and point its \cite{} at this one.
            new_entry.cite_key = _unique_cite_key(new_entry.cite_key, others)
            updated_list = [new_entry if e is old_entry else e for e in existing]
            if new_entry.cite_key != old_key:
                renamed_keys[old_key] = new_entry.cite_key
        else:
            same = next((e for e in existing if e.cite_key == new_entry.cite_key), None)
            if (
                same is not None
                and old_key != new_entry.cite_key
                and not same_paper(same, new_entry)
            ):
                # adding another paper under a key already in use: give it its own key
                new_entry.cite_key = _unique_cite_key(new_entry.cite_key, others | {same.cite_key})
            at = [i for i, e in enumerate(existing) if e.cite_key == new_entry.cite_key]
            updated_list = [*existing, *([] if at else [new_entry])]
            if at:
                updated_list[at[0]] = new_entry
        new_entry.raw_bibtex = format_bibtex_entry(new_entry)

        bib_path.parent.mkdir(parents=True, exist_ok=True)
        write_bib(bib_path, updated_list)
        if renamed_keys and log_root is not None:
            record_renames(log_root, renamed_keys, bib_path.name)
        if renamed_keys and repo_path is not None:
            tex_updates = rewrite_cite_keys_in_tex(repo_path, renamed_keys)
            migrate_knowledge_keys(repo_path, renamed_keys)
        return new_entry, renamed_keys, tex_updates

    @one_writer(lambda self, bib_path, *_a, **_k: bib_path)
    def delete_entry(self, bib_path: Path, cite_key: str) -> bool:
        """Delete a BibTeX entry by cite_key; return True if removed."""
        existing = self.list_entries(bib_path)
        at = [i for i, e in enumerate(existing) if e.cite_key == cite_key]
        if not at:
            return False
        # Two papers under one key: BibTeX prints the first, so the last one goes.
        write_bib(bib_path, [None if i == at[-1] else e for i, e in enumerate(existing)])
        return True

    def normalize_file(
        self,
        bib_path: Path,
        sync_scholar: bool = True,
        cite_key: str | None = None,
        *,
        sync_cite_keys: bool = False,
        repo_path: Path | None = None,
    ) -> dict[str, Any]:
        """Normalize formatting and optionally enrich entries via official APIs + Scholar.

        When `sync_cite_keys=True`, adopts the official cite key (collision-safe) and, if
        `repo_path` is provided, automatically rewrites every `\\cite{old}` -> `\\cite{new}` across
        all `.tex` files in that workspace (active worktree or branch).
        """
        entries = self.list_entries(bib_path)
        updated: list[str] = []
        sources: dict[str, str] = {}
        renamed_keys: dict[str, str] = {}
        rate_limited: list[str] = []
        mismatched: list[str] = []
        last_rate_exc: ScholarRateLimitError | None = None
        attempted = 0
        new_list: list[BibEntry] = []
        taken_keys: set[str] = {e.cite_key for e in entries}

        for entry in entries:
            if sync_scholar and (cite_key is None or entry.cite_key == cite_key):
                attempted += 1
                eprint = entry.fields.get("eprint", "").strip()
                query = (
                    entry.doi.strip()
                    or (f"arXiv:{eprint}" if eprint else "")
                    or entry.title.replace("{", "").replace("}", "").strip()
                    or entry.cite_key
                )
                try:
                    res = self.scholar.search_and_fetch_bibtex(query)
                except ScholarRateLimitError as exc:
                    rate_limited.append(entry.cite_key)
                    last_rate_exc = exc
                    new_list.append(entry)
                    continue
                if res:
                    fetched = parse_bibtex(res.bibtex)
                    if fetched and not (
                        same_paper(entry, fetched[0])
                        or _unknown_paper(entry)
                        or not _norm_title_words(fetched[0].title)
                    ):
                        # The lookup found another paper: keep the entry and its \cite{} as is.
                        mismatched.append(entry.cite_key)
                        fetched = []
                    if fetched:
                        enriched = fetched[0]
                        source = getattr(res, "source", "google_scholar")
                        if source != "google_scholar" and enriched.author.strip():
                            # Crossref writes `Vaswani_2017`, arXiv its own: use Scholar's form.
                            enriched.cite_key = scholar_style_key(enriched)
                        if sync_cite_keys and enriched.cite_key != entry.cite_key:
                            taken_keys.discard(entry.cite_key)
                            new_key = _unique_cite_key(enriched.cite_key, taken_keys)
                            taken_keys.add(new_key)
                            enriched.cite_key = new_key
                            if new_key != entry.cite_key and _is_cited(entry, entries):
                                renamed_keys[entry.cite_key] = new_key
                        else:
                            # Preserve original cite_key when sync_cite_keys is disabled
                            enriched.cite_key = entry.cite_key
                        for keep_key in ("doi", "url", "eprint", "archiveprefix", "primaryclass"):
                            if entry.fields.get(keep_key) and not enriched.fields.get(keep_key):
                                enriched.fields[keep_key] = entry.fields[keep_key]
                        if res.paper_url and not enriched.fields.get("url"):
                            enriched.fields["url"] = res.paper_url
                        enriched.url = enriched.fields.get("url", "")
                        enriched.doi = enriched.fields.get("doi", "")
                        enriched.raw_bibtex = format_bibtex_entry(enriched)
                        new_list.append(enriched)
                        updated.append(enriched.cite_key)
                        sources[enriched.cite_key] = getattr(res, "source", "google_scholar")
                        continue
            new_list.append(entry)

        if last_rate_exc is not None and attempted > 0 and len(rate_limited) == attempted:
            raise last_rate_exc

        tex_updates: dict[str, int] = {}
        with writing(bib_path):
            # The lookups take minutes: what was added, edited or deleted meanwhile stays so.
            found = list(zip(entries, new_list, strict=True))
            now = self.list_entries(bib_path)
            others = {e.cite_key for e in now if e not in entries}
            new_list, done = [], set[str]()
            for entry in now:
                pair = next((pair for pair in found if pair[0] == entry), (entry, entry))
                new = pair[1]
                if pair in found:
                    found.remove(pair)
                    done.add(new.cite_key)
                if new.cite_key != entry.cite_key and new.cite_key in others:
                    done.discard(new.cite_key)  # given to another paper in between
                    new = entry
                new_list.append(new)
            updated = [key for key in updated if key in done]
            sources = {key: name for key, name in sources.items() if key in done}
            renamed_keys = {old: new for old, new in renamed_keys.items() if new in done}
            write_bib(bib_path, new_list)
            if renamed_keys and repo_path is not None:
                record_renames(repo_path, renamed_keys, bib_path.name)
                tex_updates = rewrite_cite_keys_in_tex(repo_path, renamed_keys)
                migrate_knowledge_keys(repo_path, renamed_keys)
        return {
            "total": len(new_list),
            "updated": updated,
            "sources": sources,
            "renamed_keys": renamed_keys,
            "tex_updates": tex_updates,
            "skipped_rate_limit": rate_limited,
            "skipped_other_paper": mismatched,
            "sync_scholar": sync_scholar,
            "scholar_blocked": bool(getattr(self.scholar, "scholar_blocked", False)),
        }

    @one_writer(lambda self, bib_path, *_a, **_k: bib_path)
    def apply_pasted(
        self,
        bib_path: Path,
        raw_bibtex: str,
        *,
        sync_cite_keys: bool = True,
        repo_path: Path | None = None,
    ) -> dict[str, Any]:
        """Put BibTeX copied from Google Scholar (Cite -> BibTeX) in place of the matching entries.

        Each pasted entry replaces the entry with the same DOI, else the one with the same title,
        else the one with the same key; one that matches nothing is added. With `sync_cite_keys`
        the pasted key is adopted (made unique) and every `\\cite{old}` in the `.tex` files of
        `repo_path` becomes `\\cite{new}`.
        """
        pasted = parse_bibtex(raw_bibtex)
        if not pasted:
            raise ValueError("No BibTeX entry found in the pasted text.")
        existing = self.list_entries(bib_path)
        result: list[BibEntry] = list(existing)
        used: set[int] = set()
        taken = {e.cite_key for e in existing}
        replaced: dict[str, str] = {}
        added: list[str] = []
        renamed_keys: dict[str, str] = {}

        for new in pasted:
            idx = _match_existing(new, existing, used)
            if idx is None:
                new.cite_key = _unique_cite_key(new.cite_key, taken)
                taken.add(new.cite_key)
                new.raw_bibtex = format_bibtex_entry(new)
                result.append(new)
                added.append(new.cite_key)
                continue
            used.add(idx)
            old = existing[idx]
            if sync_cite_keys and new.cite_key != old.cite_key:
                taken.discard(old.cite_key)
                new.cite_key = _unique_cite_key(new.cite_key, taken)
                if new.cite_key != old.cite_key and _is_cited(old, existing):
                    renamed_keys[old.cite_key] = new.cite_key
            else:
                new.cite_key = old.cite_key
            taken.add(new.cite_key)
            for keep_key in ("doi", "url", "eprint", "archiveprefix", "primaryclass"):
                if old.fields.get(keep_key) and not new.fields.get(keep_key):
                    new.fields[keep_key] = old.fields[keep_key]
            new.url = new.fields.get("url", "")
            new.doi = new.fields.get("doi", "")
            new.raw_bibtex = format_bibtex_entry(new)
            result[idx] = new
            replaced[old.cite_key] = new.cite_key

        write_bib(bib_path, result)
        tex_updates: dict[str, int] = {}
        if renamed_keys and repo_path is not None:
            record_renames(repo_path, renamed_keys, bib_path.name)
            tex_updates = rewrite_cite_keys_in_tex(repo_path, renamed_keys)
            migrate_knowledge_keys(repo_path, renamed_keys)
        return {
            "total": len(result),
            "replaced": replaced,
            "added": added,
            "renamed_keys": renamed_keys,
            "tex_updates": tex_updates,
        }


def _is_cited(entry: BibEntry, entries: list[BibEntry]) -> bool:
    """Whether `\\cite{}` with its key means this entry: of two with one key, BibTeX takes the
    first."""
    return next(e for e in entries if e.cite_key == entry.cite_key) is entry


def _match_existing(new: BibEntry, existing: list[BibEntry], used: set[int]) -> int | None:
    """Index of the entry a pasted one stands for: the same paper (`same_paper`), else the
    entry with the same key when it is not clearly another paper."""
    free = [i for i in range(len(existing)) if i not in used]
    doi = new.doi.strip().lower()
    if doi:
        for i in free:
            if existing[i].doi.strip().lower() == doi:
                return i
    for i in free:
        if same_paper(new, existing[i]):
            return i
    for i in free:
        old = existing[i]
        if old.cite_key == new.cite_key and (_unknown_paper(old) or _unknown_paper(new)):
            return i
    return None


def _unknown_paper(entry: BibEntry) -> bool:
    """Too little is known to tell it from another paper: no title and no DOI."""
    return not entry.doi.strip() and not _norm_title_words(entry.title)


class PaperMetadata(BaseModel):
    """Official academic metadata fetched from Semantic Scholar / Crossref / arXiv."""

    paper_id: str = ""
    title: str = ""
    authors: list[str] = Field(default_factory=list)
    year: str = ""
    venue: str = ""
    citation_count: int = 0
    abstract: str = ""
    tldr: str = ""
    open_access_pdf: str = ""
    doi: str = ""
    arxiv_id: str = ""
    bibtex: str = ""
    source: str = "semantic_scholar"


class SemanticScholarClient:
    """Official Semantic Scholar Academic Graph API client (zero CAPTCHA)."""

    BASE_URL = "https://api.semanticscholar.org/graph/v1/paper/search"
    FIELDS = (
        "paperId,title,authors,year,venue,abstract,tldr,citationCount,"
        "openAccessPdf,externalIds,citationStyles"
    )

    def __init__(self, api_key: str | None = None, timeout: float = 20.0) -> None:
        self.api_key = (
            api_key if api_key is not None else os.environ.get("SEMANTIC_SCHOLAR_API_KEY")
        )
        self.timeout = timeout
        self.last_error = ""  # why the last search returned nothing

    def search_paper(self, query: str) -> PaperMetadata | None:
        """Query Semantic Scholar Graph API and return rich verified paper metadata."""
        headers = {"Accept": "application/json"}
        if self.api_key:
            headers["x-api-key"] = self.api_key
        params = {"query": query, "limit": "1", "fields": self.FIELDS}
        self.last_error = ""
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.get(self.BASE_URL, params=params, headers=headers)
            if resp.status_code == 429:
                self.last_error = (
                    "Semantic Scholar rate limit (HTTP 429); retry later or set "
                    "SEMANTIC_SCHOLAR_API_KEY."
                )
                return None
            if resp.status_code != 200:
                self.last_error = f"Semantic Scholar answered HTTP {resp.status_code}."
                return None
            payload = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            self.last_error = f"Semantic Scholar could not be reached: {os_error_text(exc)}"
            return None
        items = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(items, list) or not items or not isinstance(items[0], dict):
            self.last_error = "Semantic Scholar has no paper with this title."
            return None
        item = items[0]
        ext = item.get("externalIds") or {}
        tldr_obj = item.get("tldr") or {}
        pdf_obj = item.get("openAccessPdf") or {}
        styles = item.get("citationStyles") or {}
        return PaperMetadata(
            paper_id=str(item.get("paperId", "")),
            title=str(item.get("title", "")),
            authors=[str(a.get("name", "")) for a in (item.get("authors") or []) if a.get("name")],
            year=str(item.get("year") or ""),
            venue=str(item.get("venue") or ""),
            citation_count=int(item.get("citationCount") or 0),
            abstract=str(item.get("abstract") or ""),
            tldr=str(tldr_obj.get("text") or ""),
            open_access_pdf=str(pdf_obj.get("url") or ""),
            doi=str(ext.get("DOI") or ""),
            arxiv_id=str(ext.get("ArXiv") or ""),
            bibtex=str(styles.get("bibtex") or ""),
        )


class CrossrefClient:
    """Official Crossref REST API client for DOI-exact and title-verified BibTeX retrieval."""

    SEARCH_URL = "https://api.crossref.org/works"

    def __init__(self, timeout: float = 15.0) -> None:
        self.timeout = timeout

    def fetch_bibtex_by_doi(self, doi: str) -> str | None:
        """Fetch official BibTeX directly from Crossref for a DOI."""
        encoded = urllib.parse.quote(doi, safe="/")
        url = f"https://api.crossref.org/works/{encoded}/transform/application/x-bibtex"
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.get(
                    url,
                    headers={"User-Agent": _POLITE_UA, "Accept": "application/x-bibtex"},
                    follow_redirects=True,
                )
        except httpx.HTTPError:
            return None
        if resp.status_code != 200:
            return None
        return resp.text.strip()

    def search_bibtex(self, query: str) -> ScholarResult | None:
        """Search Crossref bibliographic works, verify title match, and fetch DOI BibTeX."""
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.get(
                    self.SEARCH_URL,
                    params={"query.bibliographic": query, "rows": "5"},
                    headers={"User-Agent": _POLITE_UA, "Accept": "application/json"},
                    follow_redirects=True,
                )
            if resp.status_code != 200:
                return None
            payload = resp.json()
        except (httpx.HTTPError, ValueError):
            return None
        items = (payload.get("message") or {}).get("items") if isinstance(payload, dict) else None
        if not isinstance(items, list):
            return None
        best_doi = ""
        best_title = ""
        best_score = 0.0
        for item in items:
            if not isinstance(item, dict):
                continue
            doi = str(item.get("DOI") or "").strip()
            titles = item.get("title") or []
            title = str(titles[0]).strip() if isinstance(titles, list) and titles else ""
            if not doi or not title:
                continue
            score = _title_similarity(query, title)
            if score > best_score:
                best_score = score
                best_doi = doi
                best_title = title
        if not best_doi or best_score < 0.70:
            return None
        bib = self.fetch_bibtex_by_doi(best_doi)
        if not bib:
            return None
        return ScholarResult(
            title=best_title,
            bibtex=_normalize_fetched_bibtex(bib),
            scholar_url=_scholar_search_url(best_title),
            paper_url=f"https://doi.org/{best_doi}",
            source="crossref",
        )


class OpenAlexClient:
    """Official OpenAlex REST API client (free, 100k req/day, zero CAPTCHA)."""

    BASE_URL = "https://api.openalex.org/works"

    def __init__(self, timeout: float = 15.0) -> None:
        self.timeout = timeout

    def _work_to_metadata(self, work: dict[str, Any]) -> PaperMetadata:
        title = str(work.get("title") or "").strip()
        year = str(work.get("publication_year") or "").strip()
        authors = [
            str((a.get("author") or {}).get("display_name") or "").strip()
            for a in (work.get("authorships") or [])
            if isinstance(a, dict) and (a.get("author") or {}).get("display_name")
        ]
        loc = work.get("primary_location") or {}
        src = loc.get("source") or {} if isinstance(loc, dict) else {}
        venue = str(src.get("display_name") or "").strip() if isinstance(src, dict) else ""
        if venue and venue == venue.lower():
            venue = venue.title()
        raw_doi = str(work.get("doi") or "").strip()
        doi = re.sub(r"^https?://doi\.org/", "", raw_doi, flags=re.IGNORECASE)
        oa_info = work.get("open_access") or {}
        oa_url = str(oa_info.get("oa_url") or "").strip() if isinstance(oa_info, dict) else ""
        # `oa_url` is often the page of the article; `pdf_url` is the file itself.
        places = [work.get("best_oa_location"), *(work.get("locations") or [])]
        pdf_urls = [str(p.get("pdf_url") or "").strip() for p in places if isinstance(p, dict)]
        pdf_url = next(filter(None, pdf_urls), "")
        abstract = _reconstruct_openalex_abstract(work.get("abstract_inverted_index"))
        biblio = work.get("biblio") or {}
        volume = str(biblio.get("volume") or "").strip() if isinstance(biblio, dict) else ""
        issue = str(biblio.get("issue") or "").strip() if isinstance(biblio, dict) else ""
        first_p = str(biblio.get("first_page") or "").strip() if isinstance(biblio, dict) else ""
        last_p = str(biblio.get("last_page") or "").strip() if isinstance(biblio, dict) else ""
        pages = f"{first_p}--{last_p}" if first_p and last_p else first_p
        wtype = str(work.get("type") or "").lower()
        is_proc = "proceeding" in wtype or "conference" in venue.lower()
        entry_type = "inproceedings" if is_proc else "article"
        fields: dict[str, str] = {"title": title}
        if authors:
            fields["author"] = " and ".join(authors)
        if venue:
            fields["booktitle" if is_proc else "journal"] = venue
        if volume:
            fields["volume"] = volume
        if issue:
            fields["number"] = issue
        if pages:
            fields["pages"] = pages
        if year:
            fields["year"] = year
        if doi:
            fields["doi"] = doi
        if oa_url:
            fields["url"] = oa_url
        cite_key = _make_cite_key(authors[0] if authors else "", year, title)
        bibtex = format_bibtex_entry(
            BibEntry(cite_key=cite_key, entry_type=entry_type, fields=fields)
        )
        return PaperMetadata(
            paper_id=str(work.get("id") or ""),
            title=title,
            authors=authors,
            year=year,
            venue=venue,
            citation_count=int(work.get("cited_by_count") or 0),
            abstract=abstract,
            open_access_pdf=pdf_url or oa_url,
            doi=doi,
            arxiv_id=_extract_arxiv_id(doi or oa_url),
            bibtex=bibtex,
            source="openalex",
        )

    def search_paper(
        self, query: str, *, doi: str = "", arxiv_id: str = ""
    ) -> PaperMetadata | None:
        """Query OpenAlex by DOI or title search and return verified PaperMetadata + BibTeX."""
        headers = {"User-Agent": _POLITE_UA, "Accept": "application/json"}
        try:
            with httpx.Client(timeout=self.timeout) as client:
                if doi:
                    url = f"{self.BASE_URL}/https://doi.org/{urllib.parse.quote(doi, safe='/')}"
                    resp = client.get(url, headers=headers, follow_redirects=True)
                    if resp.status_code == 200:
                        work = resp.json()
                        if isinstance(work, dict) and work.get("title"):
                            return self._work_to_metadata(work)
                q = f"arXiv:{arxiv_id}" if arxiv_id and not query else query
                resp = client.get(
                    self.BASE_URL,
                    params={"search": q, "per-page": "5"},
                    headers=headers,
                    follow_redirects=True,
                )
            if resp.status_code != 200:
                return None
            payload = resp.json()
        except (httpx.HTTPError, ValueError):
            return None
        results = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(results, list) or not results:
            return None
        best_work: dict[str, Any] | None = None
        best_rank = (-1.0, -1)
        for work in results:
            if not isinstance(work, dict) or not work.get("title"):
                continue
            sim = _title_similarity(query, str(work["title"]))
            if sim < 0.65:
                continue
            rank = (round(sim, 2), int(work.get("cited_by_count") or 0))
            if rank > best_rank:
                best_rank = rank
                best_work = work
        return self._work_to_metadata(best_work) if best_work is not None else None


class ArxivClient:
    """Official arXiv Atom API client (zero CAPTCHA, direct canonical eprint BibTeX)."""

    BASE_URL = "https://export.arxiv.org/api/query"
    _NS = {
        "atom": "http://www.w3.org/2005/Atom",
        "arxiv": "http://arxiv.org/schemas/atom",
    }

    def __init__(self, timeout: float = 15.0) -> None:
        self.timeout = timeout

    def _parse_atom(self, xml_text: str, *, query: str = "") -> PaperMetadata | None:
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError:
            return None
        entries = root.findall("atom:entry", self._NS)
        best: tuple[float, ET.Element] | None = None
        for el in entries:
            title_el = el.find("atom:title", self._NS)
            title = " ".join((title_el.text or "").split()) if title_el is not None else ""
            if not title:
                continue
            sim = 1.0 if not query else _title_similarity(query, title)
            if query and sim < 0.70:
                continue
            if best is None or sim > best[0]:
                best = (sim, el)
        if best is None:
            return None
        el = best[1]
        title = " ".join((el.findtext("atom:title", "", self._NS) or "").split())
        abstract = " ".join((el.findtext("atom:summary", "", self._NS) or "").split())
        published = (el.findtext("atom:published", "", self._NS) or "").strip()
        year = published[:4] if len(published) >= 4 else ""
        raw_id = (el.findtext("atom:id", "", self._NS) or "").strip()
        arxiv_id = _extract_arxiv_id(raw_id) or raw_id.rsplit("/", 1)[-1]
        authors = [
            " ".join((a.findtext("atom:name", "", self._NS) or "").split())
            for a in el.findall("atom:author", self._NS)
            if (a.findtext("atom:name", "", self._NS) or "").strip()
        ]
        prim_el = el.find("arxiv:primary_category", self._NS)
        primary_class = str(prim_el.attrib.get("term", "")) if prim_el is not None else ""
        pdf_url = f"https://arxiv.org/pdf/{arxiv_id}.pdf" if arxiv_id else ""
        fields: dict[str, str] = {"title": title}
        if authors:
            fields["author"] = " and ".join(authors)
        if year:
            fields["year"] = year
        if arxiv_id:
            fields["eprint"] = arxiv_id
            fields["archiveprefix"] = "arXiv"
        if primary_class:
            fields["primaryclass"] = primary_class
        if raw_id:
            fields["url"] = raw_id
        cite_key = _make_cite_key(authors[0] if authors else "", year, title)
        bibtex = format_bibtex_entry(
            BibEntry(cite_key=cite_key, entry_type="article", fields=fields)
        )
        return PaperMetadata(
            paper_id=arxiv_id,
            title=title,
            authors=authors,
            year=year,
            venue=f"arXiv:{arxiv_id}" if arxiv_id else "arXiv",
            abstract=abstract,
            open_access_pdf=pdf_url,
            arxiv_id=arxiv_id,
            bibtex=bibtex,
            source="arxiv",
        )

    def fetch_by_id(self, arxiv_id: str) -> PaperMetadata | None:
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.get(
                    self.BASE_URL,
                    params={"id_list": arxiv_id},
                    headers={"User-Agent": _POLITE_UA},
                    follow_redirects=True,
                )
        except httpx.HTTPError:
            return None
        if resp.status_code != 200:
            return None
        return self._parse_atom(resp.text)

    def search_paper(self, query: str) -> PaperMetadata | None:
        clean = query.replace('"', "").strip()
        if not clean:
            return None
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.get(
                    self.BASE_URL,
                    params={"search_query": f'ti:"{clean}"', "max_results": "3"},
                    headers={"User-Agent": _POLITE_UA},
                    follow_redirects=True,
                )
        except httpx.HTTPError:
            return None
        if resp.status_code != 200:
            return None
        return self._parse_atom(resp.text, query=clean)


class PaperReader:
    """Enriches .bib entries with Official API metadata and extracts open-access PDF text."""

    def __init__(
        self,
        repo_path: Path,
        cache_dir: Path | None = None,
        s2_client: SemanticScholarClient | None = None,
        *,
        by_agent: bool = False,
    ) -> None:
        from leafgit.materials import MATERIALS_DIR_NAME
        from leafgit.registry import get_default_config_dir

        self.repo_path = repo_path.resolve()
        self.knowledge_path = self.repo_path / MATERIALS_DIR_NAME / "bib_knowledge.json"
        self.cache_dir = (
            cache_dir if cache_dir is not None else get_default_config_dir() / "paper_cache"
        )
        self.s2 = s2_client if s2_client is not None else SemanticScholarClient()
        self.by_agent = by_agent

    def load_knowledge(self) -> dict[str, dict[str, Any]]:
        """Load cached paper metadata sidecar from .paper_materials/bib_knowledge.json."""
        if not self.knowledge_path.exists():
            return {}
        try:
            data = json.loads(self.knowledge_path.read_text(encoding="utf-8"))
            return dict(data) if isinstance(data, dict) else {}
        except (json.JSONDecodeError, ValueError, OSError):
            return {}

    def save_knowledge(self, knowledge: dict[str, dict[str, Any]]) -> None:
        """Persist enriched paper knowledge sidecar."""
        save_json(self.knowledge_path, json.dumps(knowledge, indent=2))

    def _safe_pdf_cache_path(self, cite_key: str) -> Path:
        """Where versions before 1.33 kept a downloaded PDF; it is only read now."""
        cache_root = self.cache_dir.resolve()
        if (
            cite_key
            and cite_key not in {".", ".."}
            and "/" not in cite_key
            and "\\" not in cite_key
            and ".." not in cite_key
            and "\x00" not in cite_key
        ):
            candidate = (cache_root / f"{cite_key}.pdf").resolve()
            if candidate.is_relative_to(cache_root):
                return candidate
        digest = hashlib.sha256(cite_key.encode("utf-8", errors="replace")).hexdigest()[:16]
        return cache_root / f"paper_{digest}.pdf"

    def enrich_bib(self, bib_path: Path, cite_key: str | None = None) -> dict[str, Any]:
        """Enrich BibTeX entries via Semantic Scholar with automatic OpenAlex & arXiv fallback."""
        entries = BibManager().list_entries(bib_path)
        knowledge = self.load_knowledge()
        enriched: list[str] = []
        failed: dict[str, str] = {}
        sources: dict[str, str] = {}
        openalex = OpenAlexClient()
        arxiv = ArxivClient()

        for entry in entries:
            if cite_key is not None and entry.cite_key != cite_key:
                continue
            query = entry.title.replace("{", "").replace("}", "") or entry.cite_key
            meta = self.s2.search_paper(query)
            if meta is None:
                eprint = entry.fields.get("eprint", "").strip()
                meta = openalex.search_paper(query, doi=entry.doi, arxiv_id=eprint)
                if meta is None and eprint:
                    meta = arxiv.fetch_by_id(eprint)
                if meta is None:
                    meta = arxiv.search_paper(query)
            if meta is not None:
                knowledge[entry.cite_key] = meta.model_dump()
                enriched.append(entry.cite_key)
                sources[entry.cite_key] = meta.source
            else:
                failed[entry.cite_key] = getattr(self.s2, "last_error", "") or "No metadata found."

        if enriched:
            with writing(self.repo_path):  # others may have written during the lookups
                found = {key: knowledge[key] for key in enriched}
                self.save_knowledge(self.load_knowledge() | found)
        return {"total": len(entries), "enriched": enriched, "failed": failed, "sources": sources}

    def read_paper(self, cite_key: str, bib_path: Path, max_chars: int = 8000) -> dict[str, Any]:
        """Return verified abstract, TLDR, and extracted open-access PDF text for a cited paper."""
        knowledge = self.load_knowledge()
        error = ""
        if cite_key not in knowledge:
            report = self.enrich_bib(bib_path, cite_key=cite_key)
            error = report["failed"].get(cite_key, "")
            if not report["total"] or (not error and cite_key not in report["enriched"]):
                error = f"'{cite_key}' is not in {bib_path.name}."
            knowledge = self.load_knowledge()

        meta = knowledge.get(cite_key, {})
        pdf_url = str(meta.get("open_access_pdf") or "")
        if not pdf_url and meta.get("arxiv_id"):
            pdf_url = f"https://arxiv.org/pdf/{meta['arxiv_id']}.pdf"

        pdf_file, why = self._pdf(cite_key, bib_path, pdf_url)
        error = error or why
        pdf_text = ""
        pdf_cached = False
        if pdf_file is not None:
            from pypdf import PdfReader

            try:
                reader = PdfReader(str(pdf_file))
                pdf_text = "\n".join(page.extract_text() or "" for page in reader.pages)[:max_chars]
                pdf_cached = True
            except Exception:
                pdf_cached = False

        return {
            "cite_key": cite_key,
            "title": meta.get("title", ""),
            "year": meta.get("year", ""),
            "venue": meta.get("venue", ""),
            "citation_count": meta.get("citation_count", 0),
            "tldr": meta.get("tldr", ""),
            "abstract": meta.get("abstract", ""),
            "pdf_url": pdf_url,
            "pdf_cached": pdf_cached,
            "pdf_text_excerpt": pdf_text,
            "error": error,
        }

    def _pdf(self, cite_key: str, bib_path: Path, pdf_url: str) -> tuple[Path | None, str]:
        """The PDF in the paper's `.ref/`, or why there is none. An open copy is fetched into it
        the first time."""
        from leafgit import ref_sync, refs

        entries = BibManager().list_entries(bib_path)
        entry = next((e for e in entries if e.cite_key == cite_key), None)
        if entry is None:
            return None, ""
        store = refs.RefStore(self.repo_path)
        copies = [(str(self._safe_pdf_cache_path(cite_key)), "cache")]
        copies += [(pdf_url.replace("http://", "https://", 1), "open access")] if pdf_url else []
        if path := store.pdf(entry):
            return path, ""
        step = ref_sync.fetch(store, entry, copies, added_by="agent" if self.by_agent else "author")
        return store.pdf(entry), step.detail if pdf_url and step.status == "manual" else ""


# An option may hold a `]` inside braces, and spaces or a line end may stand before the braces.
_CITE_OPT = r"(?:\[(?:\{[^{}]*\}|[^\]{]|\{(?![^{}]*\}))*\]\s*)*"
_CITE_REWRITE_RE = re.compile(
    rf"(\\(?:[a-zA-Z]*[cC]ite[a-zA-Z*]*|bibentry)\s*{_CITE_OPT}\{{)([^}}]+)(\}})"
)
# biblatex multicite: `\parencites[see][]{a}[p.~2]{b}` - the groups after the first one.
_MULTICITE_RE = re.compile(rf"\\[a-zA-Z]*[cC]ites\*?(?:\([^)]*\))*(?:\s*{_CITE_OPT}\{{[^}}]*\}})+")
_KEY_RE = re.compile(r"%[^\n]*|[^\s,%](?:[^,%\n]*[^\s,%])?")  # a key, or a comment in the list
_KEY_GROUP_RE = re.compile(r"(\{)([^}]*)(\})")
_MULTICITE_HEAD_RE = re.compile(r"\\[a-zA-Z]*[cC]ites\*?(?![a-zA-Z])")
# Commands with "cite" in their name whose argument is no key.
_CITE_SETUP_RE = re.compile(r"\\(?:(?:set)?citestyle|Declare\w*Cite\w*|citetext)\b")
_MAX_PLACES = 5  # where a missing key is cited; more would only cost an agent tokens


def _unique_cite_key(desired: str, taken: set[str]) -> str:
    base = desired.strip() or "ref"
    if base not in taken:
        return base
    for ch in "abcdefghijklmnopqrstuvwxyz":
        cand = f"{base}{ch}"
        if cand not in taken:
            return cand
    idx = 2
    while f"{base}_{idx}" in taken:
        idx += 1
    return f"{base}_{idx}"


@one_writer(lambda repo_path, *_a, **_k: repo_path)
def rewrite_cite_keys_in_tex(repo_path: Path, key_map: dict[str, str]) -> dict[str, int]:
    """Rewrite `\\cite{old}` (and natbib/biblatex variants) across all `.tex` files in workspace."""
    from leafgit.overleaf_wrapper import IGNORED_DIRS

    clean_map = {
        k.strip(): v.strip()
        for k, v in key_map.items()
        if k.strip() and v.strip() and k.strip() != v.strip()
    }
    if not clean_map:
        return {}
    root = repo_path.resolve()
    updates: dict[str, int] = {}

    for tex_file in sorted(root.rglob("*.tex")):
        rel = tex_file.relative_to(root)
        if any(part in IGNORED_DIRS for part in rel.parts):
            continue
        # Bytes that are no UTF-8, and Windows line ends, come back out as they went in.
        original = tex_file.read_bytes().decode("utf-8", "surrogateescape")
        file_hits = 0

        def _replace_match(m: re.Match[str]) -> str:
            nonlocal file_hits

            def _key(key: re.Match[str]) -> str:
                nonlocal file_hits
                mapped = clean_map.get(key.group(0))  # a comment is never a key
                file_hits += mapped is not None
                return key.group(0) if mapped is None else mapped

            return m.group(1) + _KEY_RE.sub(_key, m.group(2)) + m.group(3)

        def _single(m: re.Match[str]) -> str:
            # multicite commands are rewritten group by group below
            return m.group(0) if _MULTICITE_HEAD_RE.match(m.group(1)) else _replace_match(m)

        rewritten = _CITE_REWRITE_RE.sub(_single, original)
        rewritten = _MULTICITE_RE.sub(
            lambda m: _KEY_GROUP_RE.sub(_replace_match, m.group(0)), rewritten
        )
        if file_hits > 0 and rewritten != original:
            atomic_write_bytes(tex_file, rewritten.encode("utf-8", "surrogateescape"))
            updates[rel.as_posix()] = file_hits
    return updates


RENAMES_FILE = Path(".leafgit") / "bib_renames.json"
MAX_RENAMES = 500


def _renames_path(repo_path: Path) -> Path:
    return repo_path / RENAMES_FILE


def load_renames(repo_path: Path) -> dict[str, str]:
    """Every key change LeafGit made to a .bib entry here, chains followed (a->b->c is a->c)."""
    try:
        raw = json.loads(_renames_path(repo_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    pairs = (
        [
            (str(r["old"]), str(r["new"]))
            for r in raw
            if isinstance(r, dict) and r.get("old") and r.get("new")
        ]
        if isinstance(raw, list)
        else []
    )
    direct: dict[str, str] = {}
    for old, new in pairs:
        direct[old] = new
    resolved: dict[str, str] = {}
    for old in direct:
        seen = {old}
        new = direct[old]
        while new in direct and new not in seen:  # follow a->b->c, stop on a cycle
            seen.add(new)
            new = direct[new]
        if new != old:
            resolved[old] = new
    return resolved


@one_writer(lambda repo_path, *_a, **_k: repo_path)
def record_renames(repo_path: Path, renames: dict[str, str], bib_file: str = "") -> None:
    """Remember key changes, so `\\cite{}` can still be brought in line later."""
    clean = {o: n for o, n in renames.items() if o and n and o != n}
    if not clean:
        return
    path = _renames_path(repo_path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = []
    rows = raw if isinstance(raw, list) else []
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    rows += [{"old": o, "new": n, "bib_file": bib_file, "at": now} for o, n in clean.items()]
    path.parent.mkdir(parents=True, exist_ok=True)
    save_json(path, json.dumps(rows[-MAX_RENAMES:], indent=1))


def cite_sync_plan(repo_path: Path, bib_path: Path) -> dict[str, Any]:
    """What it takes for every `\\cite{}` in the paper to name a key of `bib_path`.

    ``renames``: cited keys that LeafGit renamed and whose new key is in the .bib (safe to
    apply). ``suggestions``: other missing keys with close .bib keys (the author picks).
    ``missing``: keys with neither. ``uses``: how often each missing key is cited.
    """
    keys = [e.cite_key for e in BibManager().list_entries(bib_path)]
    in_bib = set(keys)
    counts = cited_key_counts(repo_path)
    log = load_renames(repo_path)
    renames: dict[str, str] = {}
    suggestions: dict[str, list[str]] = {}
    missing: list[str] = []
    for key in sorted(k for k in counts if k not in in_bib):
        target = log.get(key)
        if target in in_bib:
            renames[key] = str(target)
            continue
        close = _close_keys(key, keys)
        if close:
            suggestions[key] = close
        else:
            missing.append(key)
    gone = [*renames, *suggestions, *missing]
    return {
        "renames": renames,
        "suggestions": suggestions,
        "missing": missing,
        "uses": {k: counts[k] for k in gone},
        "in_sync": not gone,
    }


def _close_keys(key: str, keys: list[str]) -> list[str]:
    low = key.lower()
    scored: list[tuple[float, str]] = []
    for cand in keys:
        c = cand.lower()
        if c.startswith(low) or low.startswith(c):
            score = 1.0
        else:
            score = difflib.SequenceMatcher(None, low, c).ratio()
        if score >= 0.75:
            scored.append((score, cand))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [c for _, c in scored[:3]]


@one_writer(lambda repo_path, *_a, **_k: repo_path)
def sync_cites(
    repo_path: Path, bib_path: Path, mapping: dict[str, str] | None = None
) -> dict[str, Any]:
    """Rewrite `\\cite{old}` -> `\\cite{new}` in every .tex file.

    Without ``mapping`` the safe renames of `cite_sync_plan` are applied. A mapping whose new key
    is not in the .bib is refused, so the paper never cites a key that does not exist.
    """
    in_bib = {e.cite_key for e in BibManager().list_entries(bib_path)}
    chosen = cite_sync_plan(repo_path, bib_path)["renames"] if mapping is None else mapping
    bad = sorted(n for n in chosen.values() if n not in in_bib)
    if bad:
        raise ValueError(f"Not in {bib_path.name}: {', '.join(bad)}")
    tex_updates = rewrite_cite_keys_in_tex(repo_path, chosen)
    if tex_updates:
        migrate_knowledge_keys(repo_path, chosen)
    return {"applied": chosen, "tex_updates": tex_updates}


@one_writer(lambda repo_path, *_a, **_k: repo_path)
def migrate_knowledge_keys(repo_path: Path, key_map: dict[str, str]) -> None:
    """Migrate `.paper_materials/bib_knowledge.json` entries when cite keys are renamed."""
    reader = PaperReader(repo_path)
    knowledge = reader.load_knowledge()
    if not knowledge:
        return
    changed = False
    for old_key, new_key in key_map.items():
        if old_key in knowledge and old_key != new_key:
            knowledge[new_key] = knowledge.pop(old_key)
            changed = True
    if changed:
        reader.save_knowledge(knowledge)


def _tex_files(root: Path) -> list[Path]:
    from leafgit.overleaf_wrapper import IGNORED_DIRS

    return [
        f
        for f in sorted(root.rglob("*.tex"))
        if not any(part in IGNORED_DIRS for part in f.relative_to(root).parts)
    ]


def cite_groups(text: str) -> list[tuple[int, int, list[str]]]:
    """(start, end, keys) of every citation command: `\\cite`, `\\parencite`, `\\Citep`, and
    multicite commands such as `\\parencites{a}{b}` as one. `text` has no comments."""
    text = _CITE_SETUP_RE.sub(lambda m: " " * len(m.group(0)), text)
    found = [
        (m.start(), m.end(), m.group(2))
        for m in _CITE_REWRITE_RE.finditer(text)
        if not _MULTICITE_HEAD_RE.match(m.group(1))
    ]
    for m in _MULTICITE_RE.finditer(text):
        keys = ",".join(g.group(2) for g in _KEY_GROUP_RE.finditer(m.group(0)))
        found.append((m.start(), m.end(), keys))
    return [
        (start, end, [key for raw in keys.split(",") if (key := raw.strip())])
        for start, end, keys in sorted(found)
    ]


def citations(repo_path: Path) -> Iterator[tuple[str, str, int]]:
    """(key, file, line) of every citation LaTeX sees. `\\nocite{*}` gives `*`; comments and
    verbatim text give nothing."""
    from leafgit.latex_lint import _code_only

    root = repo_path.resolve()
    for tex_file in _tex_files(root):
        text = _code_only(tex_file.read_text(encoding="utf-8", errors="replace"))
        name = tex_file.relative_to(root).as_posix()
        for start, _, keys in cite_groups(text):
            line = text.count("\n", 0, start) + 1
            for key in keys:
                yield key, name, line


def cited_key_counts(repo_path: Path) -> dict[str, int]:
    """How often each key is cited in the .tex files."""
    return dict(Counter(key for key, *_ in citations(repo_path) if key != "*"))


def verify_citations(repo_path: Path, bib_path: Path, state: Path | None = None) -> dict[str, Any]:
    """Scan all .tex files and verify every \\cite{...} key against .bib and knowledge sidecar
    (of the folder `state`, when the text is a worktree's and the sidecar is main's)."""
    root = repo_path.resolve()
    bib_entries = {e.cite_key for e in BibManager().list_entries(bib_path)}
    knowledge = PaperReader(state or root).load_knowledge()
    places: dict[str, list[dict[str, Any]]] = {}
    for key, file, line in citations(root):
        places.setdefault(key, []).append({"file": file, "line": line})
    everything = places.pop("*", None)  # \\nocite{*} lists the whole .bib
    cited_keys = set(places)

    bib_missing = not bib_path.is_file()
    valid_keys = sorted(cited_keys & bib_entries)
    missing_in_bib = sorted(cited_keys - bib_entries)
    uncited_in_tex = [] if everything else sorted(bib_entries - cited_keys)
    verified_metadata = sorted(k for k in valid_keys if k in knowledge)

    return {
        "all_valid": not bib_missing and len(missing_in_bib) == 0,
        "bib_missing": bib_missing,
        "valid_keys": valid_keys,
        "missing_in_bib": missing_in_bib,
        "missing_at": {key: places[key][:_MAX_PLACES] for key in missing_in_bib},
        "uncited_in_tex": uncited_in_tex,
        "verified_metadata": verified_metadata,
    }
