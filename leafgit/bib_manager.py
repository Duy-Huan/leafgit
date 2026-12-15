"""BibTeX parser, normalizer, and Google Scholar (Cite -> BibTeX) client."""

from __future__ import annotations

import hashlib
import html
import json
import os
import random
import re
import time
import urllib.parse
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel, Field

from leafgit.fsutil import atomic_write_bytes, atomic_write_text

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

_ENTRY_START_RE = re.compile(r"@([a-zA-Z]+)\s*\{\s*([^,\s]+)\s*,")
_CID_RE = re.compile(r'data-cid="([^"]+)"')
_PAPER_LINK_RE = re.compile(r'<h3[^>]*class="gs_rt"[^>]*>.*?<a[^>]*href="([^"]+)"', re.DOTALL)
_BIB_LINK_RE = re.compile(r'href="(https://scholar\.googleusercontent\.com/scholar\.bib[^"]+)"')


class ScholarError(Exception):
    """Base error for Google Scholar requests."""


class ScholarRateLimitError(ScholarError):
    """Raised when Google Scholar rate-limits (HTTP 429) or requires CAPTCHA verification."""


class ScholarResult(BaseModel):
    """Official BibTeX and metadata fetched from Google Scholar Cite -> BibTeX."""

    title: str = ""
    bibtex: str
    scholar_url: str
    paper_url: str = ""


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


def _scholar_search_url(query: str) -> str:
    return f"https://scholar.google.com/scholar?q={urllib.parse.quote_plus(query)}"


def _parse_fields(body: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    i = 0
    n = len(body)
    while i < n:
        while i < n and body[i] in " \t\r\n,":
            i += 1
        if i >= n:
            break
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
        fields[key] = re.sub(r"\s+", " ", value)
    return fields


def format_bibtex_entry(entry: BibEntry) -> str:
    """Format a BibEntry the way Google Scholar's Cite -> BibTeX writes it."""
    present = [k for k in _SCHOLAR_FIELD_ORDER if entry.fields.get(k)]
    present += sorted(k for k, v in entry.fields.items() if v and k not in _SCHOLAR_FIELD_ORDER)
    body = ",\n".join(f"  {_FIELD_CASE.get(k, k)}={{{entry.fields[k]}}}" for k in present)
    return "\n".join(
        part for part in (f"@{entry.entry_type}{{{entry.cite_key},", body, "}") if part
    )


def parse_bibtex(text: str) -> list[BibEntry]:
    """Parse a .bib string into structured BibEntry objects with Google Scholar links."""
    entries: list[BibEntry] = []
    pos = 0
    length = len(text)

    while pos < length:
        match = _ENTRY_START_RE.search(text, pos)
        if not match:
            break
        entry_type = match.group(1).lower()
        cite_key = match.group(2).strip()
        body_start = match.end()
        depth = 1
        idx = body_start
        while idx < length and depth > 0:
            if text[idx] == "{":
                depth += 1
            elif text[idx] == "}":
                depth -= 1
            idx += 1
        if entry_type in {"comment", "preamble", "string"}:
            pos = idx
            continue
        body_end = idx - 1 if depth == 0 else idx
        body = text[body_start:body_end]
        fields = _parse_fields(body)
        title = fields.get("title", "")
        venue = fields.get("journal") or fields.get("booktitle") or fields.get("publisher", "")
        clean_title = title.replace("{", "").replace("}", "")
        scholar_url = _scholar_search_url(clean_title or cite_key)

        entry = BibEntry(
            cite_key=cite_key,
            entry_type=entry_type,
            title=title,
            author=fields.get("author", ""),
            year=fields.get("year", ""),
            venue=venue,
            url=fields.get("url", ""),
            doi=fields.get("doi", ""),
            scholar_url=scholar_url,
            fields=fields,
        )
        entry.raw_bibtex = text[match.start() : idx].strip()
        entries.append(entry)
        pos = idx

    return entries


def serialize_bibtex(entries: list[BibEntry]) -> str:
    """Serialize a list of BibEntry items into a normalized .bib file string."""
    return "\n\n".join(format_bibtex_entry(e) for e in entries) + ("\n" if entries else "")


class ScholarBibClient:
    """Fetches official BibTeX from Google Scholar (Cite -> BibTeX) with polite rate-limiting."""

    def __init__(
        self,
        delay_range: tuple[float, float] = (2.0, 4.0),
        proxy: str | None = None,
        timeout: float = 20.0,
    ) -> None:
        self.delay_range = delay_range
        self.proxy = proxy if proxy is not None else os.environ.get("LEAFGIT_SCHOLAR_PROXY")
        self.timeout = timeout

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
            raise ScholarError(f"Google Scholar request failed: {exc}") from exc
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

    def search_and_fetch_bibtex(self, query: str) -> ScholarResult | None:
        """Query Google Scholar and fetch the official Cite -> BibTeX string."""
        scholar_url = _scholar_search_url(query)
        client_kwargs: dict[str, Any] = {"timeout": self.timeout}
        if self.proxy:
            client_kwargs["proxy"] = self.proxy

        with httpx.Client(**client_kwargs) as client:
            search_html = self._get_checked(client, scholar_url)
            cid_match = _CID_RE.search(search_html)
            if not cid_match:
                return None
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
                return None

            self._polite_sleep()
            bib_url = html.unescape(bib_match.group(1))
            bibtex = self._get_checked(client, bib_url).strip()

        parsed = parse_bibtex(bibtex)
        title = parsed[0].title if parsed else query
        return ScholarResult(
            title=title,
            bibtex=bibtex,
            scholar_url=scholar_url,
            paper_url=paper_url,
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
        parsed = parse_bibtex(raw_bibtex)
        if not parsed:
            raise ValueError("No valid BibTeX entry found.")
        new_entry = parsed[0]
        existing = self.list_entries(bib_path)
        by_key = {e.cite_key: e for e in existing}
        by_key[new_entry.cite_key] = new_entry
        bib_path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(bib_path, serialize_bibtex(list(by_key.values())))
        return new_entry

    def delete_entry(self, bib_path: Path, cite_key: str) -> bool:
        """Delete a BibTeX entry by cite_key; return True if removed."""
        existing = self.list_entries(bib_path)
        remaining = [e for e in existing if e.cite_key != cite_key]
        if len(remaining) == len(existing):
            return False
        atomic_write_text(bib_path, serialize_bibtex(remaining))
        return True

    def normalize_file(
        self,
        bib_path: Path,
        sync_scholar: bool = True,
        cite_key: str | None = None,
    ) -> dict[str, Any]:
        """Normalize formatting and optionally enrich entries from Google Scholar."""
        entries = self.list_entries(bib_path)
        updated: list[str] = []
        new_list: list[BibEntry] = []

        for entry in entries:
            if sync_scholar and (cite_key is None or entry.cite_key == cite_key):
                query = entry.title.replace("{", "").replace("}", "") or entry.cite_key
                res = self.scholar.search_and_fetch_bibtex(query)
                if res:
                    fetched = parse_bibtex(res.bibtex)
                    if fetched:
                        enriched = fetched[0]
                        # Always preserve original cite_key so \cite{...} in .tex never breaks
                        enriched.cite_key = entry.cite_key
                        if res.paper_url and not enriched.fields.get("url"):
                            enriched.fields["url"] = res.paper_url
                            enriched.url = res.paper_url
                        enriched.raw_bibtex = format_bibtex_entry(enriched)
                        new_list.append(enriched)
                        updated.append(entry.cite_key)
                        continue
            new_list.append(entry)

        atomic_write_text(bib_path, serialize_bibtex(new_list))
        return {
            "total": len(new_list),
            "updated": updated,
            "sync_scholar": sync_scholar,
        }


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
            self.last_error = f"Semantic Scholar could not be reached: {exc}"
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
    """Official Crossref REST API client for DOI-exact BibTeX retrieval."""

    def __init__(self, timeout: float = 15.0) -> None:
        self.timeout = timeout

    def fetch_bibtex_by_doi(self, doi: str) -> str | None:
        """Fetch official BibTeX directly from Crossref for a DOI."""
        encoded = urllib.parse.quote(doi, safe="/")
        url = f"https://api.crossref.org/works/{encoded}/transform/application/x-bibtex"
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.get(url, follow_redirects=True)
        except httpx.HTTPError:
            return None
        if resp.status_code != 200:
            return None
        return resp.text.strip()


class PaperReader:
    """Enriches .bib entries with Official API metadata and extracts open-access PDF text."""

    def __init__(
        self,
        repo_path: Path,
        cache_dir: Path | None = None,
        s2_client: SemanticScholarClient | None = None,
    ) -> None:
        from leafgit.materials import MATERIALS_DIR_NAME
        from leafgit.registry import get_default_config_dir

        self.repo_path = repo_path.resolve()
        self.knowledge_path = self.repo_path / MATERIALS_DIR_NAME / "bib_knowledge.json"
        self.cache_dir = (
            cache_dir if cache_dir is not None else get_default_config_dir() / "paper_cache"
        )
        self.s2 = s2_client if s2_client is not None else SemanticScholarClient()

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
        atomic_write_text(self.knowledge_path, json.dumps(knowledge, indent=2))

    def _safe_pdf_cache_path(self, cite_key: str) -> Path:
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
        """Enrich BibTeX entries using the official Semantic Scholar Graph API."""
        entries = BibManager().list_entries(bib_path)
        knowledge = self.load_knowledge()
        enriched: list[str] = []
        failed: dict[str, str] = {}

        for entry in entries:
            if cite_key is not None and entry.cite_key != cite_key:
                continue
            query = entry.title.replace("{", "").replace("}", "") or entry.cite_key
            meta = self.s2.search_paper(query)
            if meta is not None:
                knowledge[entry.cite_key] = meta.model_dump()
                enriched.append(entry.cite_key)
            else:
                failed[entry.cite_key] = getattr(self.s2, "last_error", "") or "No metadata found."

        if enriched:
            self.save_knowledge(knowledge)
        return {"total": len(entries), "enriched": enriched, "failed": failed}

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

        pdf_text = ""
        pdf_cached = False
        if pdf_url.startswith(("http://", "https://")):
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            pdf_file = self._safe_pdf_cache_path(cite_key)
            if not pdf_file.exists():
                try:
                    with httpx.Client(timeout=25.0) as client:
                        resp = client.get(pdf_url, follow_redirects=True)
                    if resp.status_code == 200 and resp.content.startswith(b"%PDF"):
                        atomic_write_bytes(pdf_file, resp.content)
                except httpx.HTTPError:
                    pass
            if pdf_file.exists():
                from pypdf import PdfReader

                try:
                    reader = PdfReader(str(pdf_file))
                    pdf_text = "\n".join(page.extract_text() or "" for page in reader.pages)[
                        :max_chars
                    ]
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


_CITE_CMD_RE = re.compile(r"\\cite[a-zA-Z*]*(?:\[[^\]]*\])*\{([^}]+)\}")


def verify_citations(repo_path: Path, bib_path: Path) -> dict[str, Any]:
    """Scan all .tex files and verify every \\cite{...} key against .bib and knowledge sidecar."""
    from leafgit.overleaf_wrapper import IGNORED_DIRS

    root = repo_path.resolve()
    bib_entries = {e.cite_key for e in BibManager().list_entries(bib_path)}
    knowledge = PaperReader(root).load_knowledge()

    cited_keys: set[str] = set()
    for tex_file in sorted(root.rglob("*.tex")):
        rel = tex_file.relative_to(root)
        if any(part in IGNORED_DIRS for part in rel.parts):
            continue
        text = tex_file.read_text(encoding="utf-8", errors="replace")
        for match in _CITE_CMD_RE.finditer(text):
            for raw_key in match.group(1).split(","):
                key = raw_key.strip()
                if key:
                    cited_keys.add(key)

    bib_missing = not bib_path.is_file()
    valid_keys = sorted(cited_keys & bib_entries)
    missing_in_bib = sorted(cited_keys - bib_entries)
    uncited_in_tex = sorted(bib_entries - cited_keys)
    verified_metadata = sorted(k for k in valid_keys if k in knowledge)

    return {
        "all_valid": not bib_missing and len(missing_in_bib) == 0,
        "bib_missing": bib_missing,
        "valid_keys": valid_keys,
        "missing_in_bib": missing_in_bib,
        "uncited_in_tex": uncited_in_tex,
        "verified_metadata": verified_metadata,
    }
