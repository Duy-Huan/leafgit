"""NotebookLM (notebooklm-py) grounded research bridge with 1-to-1 repo binding & Q&A cache."""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import shutil
import subprocess
import time
import uuid
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from leafgit.event_bus import FileLock
from leafgit.export import local_references
from leafgit.fsutil import atomic_write_bytes, atomic_write_text, one_writer, save_json, writing
from leafgit.materials import MATERIALS_DIR_NAME
from leafgit.registry import get_default_config_dir

_URL_RE = re.compile(r"https?://[^\s{}\"<>]+")
_ARXIV_ID_RE = re.compile(r"eprint\s*=\s*[\{\"]([0-9]{4}\.[0-9]{4,5}(?:v\d+)?)[\}\"]", re.I)
_DOI_RE = re.compile(r"doi\s*=\s*[\{\"](10\.[^\s\}\"]+)[\}\"]", re.I)
_CITATION_MARKER_RE = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")
_SOURCE_ADD_TIMEOUT = 180
_ASK_TIMEOUT = 240
_NO_CONNECTION = "connection attempts failed"
_RETRY_PAUSE = 1.0


def _said(proc: subprocess.CompletedProcess[str]) -> str:
    """The error of a failed command; with --json it is the `message` of an object on stdout."""
    try:
        return str(json.loads(proc.stdout)["message"]).strip()
    except (ValueError, KeyError, TypeError):
        return (proc.stderr or proc.stdout or "").strip()


def _is_empty_source_list(raw_out: str) -> bool:
    """Return True when `notebooklm source list --json` validly reports zero sources."""
    try:
        parsed = json.loads(raw_out)
    except json.JSONDecodeError:
        return False
    if isinstance(parsed, list):
        return len(parsed) == 0
    return isinstance(parsed, dict) and (not parsed or parsed.get("sources") == [])


def _extract_added_source_id(raw_out: str) -> str:
    """Extract the remote source UUID from `notebooklm source add --json` output."""
    try:
        parsed = json.loads(raw_out)
    except json.JSONDecodeError:
        return ""
    if isinstance(parsed, dict):
        source_obj = parsed.get("source")
        inner = source_obj if isinstance(source_obj, dict) else parsed
        return str(inner.get("id") or inner.get("source_id") or "").strip()
    return ""


def _grouped(items: list[Any], titles_by_id: dict[str, str]) -> list[str]:
    """One line for each source with all its numbers: `[1, 2] Title (key)`."""
    numbered: dict[str, list[str]] = {}
    for text in dict.fromkeys(_format_citation(item, titles_by_id) for item in items):
        match = re.match(r"\[(\d+)\] (.+)", text, re.S)
        numbered.setdefault(match.group(2) if match else text, []).extend(
            [match.group(1)] if match else []
        )
    return [f"[{', '.join(n)}] {title}" if n else title for title, n in numbered.items()]


def _format_citation(item: Any, titles_by_id: dict[str, str]) -> str:
    """Normalize citation entries from both legacy and notebooklm-py 0.8+ `ask --json`."""
    if not isinstance(item, dict):
        return str(item)
    if label := (item.get("source") or item.get("title")):
        return str(label)
    src_id = str(item.get("source_id") or "").strip()
    resolved = titles_by_id.get(src_id) or src_id
    num = item.get("citation_number")
    if resolved:
        return f"[{num}] {resolved}" if num is not None else resolved
    return str(item)


# notebooklm-py says "run notebooklm login", a command LeafGit does not put on PATH.
NOTEBOOKLM_SIGN_IN = (
    "NotebookLM is not signed in, or the session expired. "
    "Sign in under Settings > Accounts in the Web UI."
)
NO_NOTEBOOK = (
    "No NotebookLM notebook is linked. The author picks it under Settings > Active paper "
    "in the Web UI, or with `lgit link notebooklm`."
)


class NotebookLMError(Exception):
    """Raised when notebooklm-py CLI is missing, unauthenticated, or fails."""


class QuestionTooLong(NotebookLMError):
    """NotebookLM did not take the question; a shorter one can be answered."""


class NotebookLMConfig(BaseModel):
    """1-to-1 paper repository binding to a Google NotebookLM notebook."""

    notebook_id: str = ""
    notebook_title: str = ""
    notebook_url: str = ""
    cli_binary: str = "notebooklm"
    locked: bool = False  # chosen by the author: change it only after unlocking
    synced_sources: list[dict[str, str]] = Field(default_factory=list)
    updated_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


_BRIEF = "Answer in at most 250 words, and say so when the sources do not tell."
_GOING_ON = "Go on from this part of our conversation, whatever was asked in between.\n\n"
MAX_TURNS = 3  # of a conversation, sent along with a question that goes on from it
_TURN_CHARS = 1200
# NotebookLM refuses a long question. Measured on 2026-12-23: English text of 5,300 bytes passed and
# 5,700 did not, Vietnamese of 4,285 passed and 4,860 did not.
ASK_BYTES = 4200
_REFUSED = "rejected by the server (status 3)"  # also said of other bad requests


class NotebookLMQueryResult(BaseModel):
    """Compact grounded answer + citations returned from NotebookLM or local Q&A cache."""

    id: str = ""  # to go on from this answer with `after`
    after: str = ""
    sources: list[str] = Field(default_factory=list)  # asked about these only; empty: all
    names: dict[int, str] = Field(default_factory=dict)  # number in the answer -> citation key
    question: str
    answer: str
    citations: list[str] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)  # `[paper] its words` behind the answer
    notebook_id: str
    backend: str = "notebooklm-py"
    cached: bool = False
    degraded: str = ""  # why NotebookLM was not asked; `answer` then quotes local files
    timestamp: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())

    @property
    def named(self) -> str:
        """The answer with `[citekey]` (or a title) in place of NotebookLM's numbers."""
        from leafgit.ref_query import _OFFER_RE, _name_papers

        plain = _OFFER_RE.sub("", self.answer.replace("**", ""))
        return _name_papers(plain, {n: (name, "") for n, name in self.names.items()})

    def for_agent(self) -> dict[str, Any]:
        """What an agent needs to use the answer and to go on from it."""
        found: dict[str, Any] = {"id": self.id, "answer": self.named, "evidence": self.evidence}
        if _CITATION_MARKER_RE.search(self.named) or not self.names:
            found["citations"] = self.citations  # numbers that no name stands for
        if self.degraded:
            found["backend"] = self.backend
        found |= {"cached": self.cached, "degraded": self.degraded}
        return {name: value for name, value in found.items() if value}


def _quotes(answer: str, references: list[Any], names: dict[str, str]) -> list[str]:
    """The sources' words behind an answer, each cut to the part that fits its statement."""
    from leafgit.ref_query import MAX_EVIDENCE, _cited, closest_words, statements

    found = dict[str, None]()
    for statement, name, given in statements(answer, _cited(references, names)):
        if given.strip():
            found[f"[{name}] {closest_words(given, statement)}"] = None
    return list(found)[:MAX_EVIDENCE]


def _said_before(turns: list[NotebookLMQueryResult], room: int) -> str:
    """The turns of a conversation in at most about `room` bytes; the oldest is cut first."""
    said = ""
    for turn in reversed(turns):
        text = f"I asked: {turn.question}\nYou said: {turn.named[:_TURN_CHARS]}"
        text = text.encode()[: max(0, room)].decode(errors="ignore")
        said = f"{text}\n\n{said}" if text else said
        room -= len(text.encode())
    return said


def _new_id() -> str:
    return uuid.uuid4().hex[:6]


def _json(raw: str) -> Any:
    """What the tool printed with `--json`; None when it printed something else."""
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.casefold())


def _normalize_question(q: str) -> str:
    return re.sub(r"\s+", " ", q.strip().lower())


def _extract_bib_urls(repo_path: Path, without: set[str] | None = None) -> list[str]:
    """Extract unique arXiv, DOI, and HTTP reference URLs from all .bib files in repo.

    Entries whose key is in `without` are left out: the notebook has their PDF.
    """
    from leafgit.bib_manager import parse_bibtex

    urls: list[str] = []
    seen: set[str] = set()
    for bib_file in sorted(repo_path.glob("*.bib")):
        text = bib_file.read_text(encoding="utf-8", errors="replace")
        if without:
            kept = [e.raw_bibtex for e in parse_bibtex(text) if e.cite_key not in without]
            text = "\n".join(kept)
        for m in _URL_RE.findall(text):
            clean = m.rstrip(".,;)")
            if clean not in seen:
                seen.add(clean)
                urls.append(clean)
        for arxiv_id in _ARXIV_ID_RE.findall(text):
            arxiv_url = f"https://arxiv.org/abs/{arxiv_id}"
            if arxiv_url not in seen:
                seen.add(arxiv_url)
                urls.append(arxiv_url)
        for doi in _DOI_RE.findall(text):
            doi_url = f"https://doi.org/{doi}"
            if doi_url not in seen:
                seen.add(doi_url)
                urls.append(doi_url)
    return urls


class NotebookLMBridge:
    """Connects a LeafGit paper repo 1-to-1 with a NotebookLM notebook via `notebooklm-py`."""

    def __init__(self, repo_path: Path, cli_binary: str = "notebooklm") -> None:
        self.repo_path = repo_path.resolve()
        self.cli_binary = cli_binary
        self.materials_dir = self.repo_path / MATERIALS_DIR_NAME
        self.config_path = self.materials_dir / "notebooklm_config.json"
        self.cache_path = self.materials_dir / "notebooklm_cache.json"
        self.notes_path = self.materials_dir / "notebooklm_studio_notes.json"

    def _load_notes(self) -> list[dict[str, str]]:
        if not self.notes_path.is_file():
            return []
        try:
            raw = json.loads(self.notes_path.read_text(encoding="utf-8"))
            if not isinstance(raw, list):
                return []
            return [item for item in raw if isinstance(item, dict)]
        except (json.JSONDecodeError, ValueError, TypeError, OSError):
            return []

    def _save_notes(self, notes: list[dict[str, str]]) -> None:
        save_json(self.notes_path, json.dumps(notes, indent=2) + "\n")

    @one_writer(lambda self, *_a, **_k: self.repo_path)
    def save_note(self, title: str, content: str, kind: str = "note") -> dict[str, str]:
        """Save a grounded Studio Note in .paper_materials/notebooklm_studio_notes.json."""
        import uuid

        clean_content = content.strip()
        if not clean_content:
            raise ValueError("Note content cannot be empty.")
        note = {
            "id": f"note_{uuid.uuid4().hex[:8]}",
            "title": title.strip() or "Studio Note",
            "content": clean_content,
            "kind": kind.strip() or "note",
            "created_at": datetime.now(UTC).isoformat(),
        }
        notes = self._load_notes()
        notes.append(note)
        self._save_notes(notes)
        return note

    @one_writer(lambda self, *_a, **_k: self.repo_path)
    def delete_note(self, note_id: str) -> bool:
        """Delete a Studio Note by ID."""
        notes = self._load_notes()
        kept = [n for n in notes if n.get("id") != note_id]
        if len(kept) == len(notes):
            return False
        self._save_notes(kept)
        return True

    def _load_config(self) -> NotebookLMConfig:
        if not self.config_path.is_file():
            return NotebookLMConfig(cli_binary=self.cli_binary)
        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return NotebookLMConfig(cli_binary=self.cli_binary)
            return NotebookLMConfig(**raw)
        except (json.JSONDecodeError, ValueError, TypeError, OSError):
            return NotebookLMConfig(cli_binary=self.cli_binary)

    def _save_config(self, cfg: NotebookLMConfig) -> None:
        cfg.updated_at = datetime.now(UTC).isoformat()
        save_json(self.config_path, json.dumps(cfg.model_dump(), indent=2) + "\n")

    def _load_cache(self) -> list[NotebookLMQueryResult]:
        if not self.cache_path.is_file():
            return []
        try:
            raw = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if not isinstance(raw, list):
                return []
            return [NotebookLMQueryResult(**item) for item in raw if isinstance(item, dict)]
        except (json.JSONDecodeError, ValueError, TypeError, OSError):
            return []

    def _save_cache(self, entries: list[NotebookLMQueryResult]) -> None:
        atomic_write_text(
            self.cache_path,
            json.dumps([e.model_dump() for e in entries[-100:]], indent=2) + "\n",
        )

    def _lock(self, kind: str = "") -> FileLock:
        """One writer of the source list at a time: uploads run in the background for minutes."""
        name = hashlib.sha256(str(self.repo_path).encode()).hexdigest()[:16]
        return FileLock(get_default_config_dir() / "status" / f"notebooklm-{name}{kind}.lock")

    def _save_sources(self, cfg: NotebookLMConfig) -> None:
        """Record the sources. The author may have locked or changed the notebook meanwhile."""
        with writing(self.repo_path):
            now = self._load_config()
            if now.notebook_id != cfg.notebook_id:
                return  # these belong to the notebook before
            now.synced_sources = cfg.synced_sources
            self._save_config(now)
            self._write_sources_index(cfg.synced_sources)

    def refresh_sources(self) -> list[dict[str, str]]:
        """Read the notebook's sources again; raise when NotebookLM cannot be asked."""
        with self._lock():
            cfg = self._load_config()
            if not cfg.notebook_id:
                raise NotebookLMError(NO_NOTEBOOK)
            before = [dict(item) for item in cfg.synced_sources]
            *_, errors = self._pull_remote_sources(cfg, False)
            if errors:
                raise NotebookLMError(errors[0]["error"])
            if cfg.synced_sources != before:
                self._save_sources(cfg)
            return cfg.synced_sources

    def change_sources(
        self, change: Callable[[list[dict[str, str]]], bool]
    ) -> list[dict[str, str]]:
        """Let `change` edit the recorded sources; they are saved when it returns True."""
        with self._lock():
            cfg = self._load_config()
            if change(cfg.synced_sources):
                self._save_sources(cfg)
            return cfg.synced_sources

    def add_reference(self, path: Path, title: str, *, cite_key: str, doi: str) -> dict[str, str]:
        """Upload the PDF of a .bib entry and record which entry it is."""
        with self._lock():
            cfg = self._load_config()
            if not cfg.notebook_id:
                raise NotebookLMError(NO_NOTEBOOK)
            raw = self._run_cli(
                ["source", "add", str(path), "--title", title]
                + ["--notebook", cfg.notebook_id, "--json"],
                timeout=_SOURCE_ADD_TIMEOUT,
            )
            source = {
                "source": f".ref/pdfs/{path.name}",
                "title": title,
                "url": "",
                "remote_id": _extract_added_source_id(raw),
                "origin": "local",
                "type": "file",
                "cite_key": cite_key,
                "doi": doi,
                "synced_at": datetime.now(UTC).isoformat(),
            }
            if not source["remote_id"]:
                raise NotebookLMError("NotebookLM did not confirm the upload; sync again.")
            cfg.synced_sources.append(source)
            self._save_sources(cfg)
        # NotebookLM names an uploaded file after the file, whatever `--title` says. When this
        # fails too, the next sync sees the file name and renames the source.
        with contextlib.suppress(NotebookLMError):
            self.rename_source(source["remote_id"], title)
        return source

    def rename_source(self, remote_id: str, title: str) -> None:
        """Give a source of the notebook another title."""

        def _title(sources: list[dict[str, str]]) -> bool:
            for item in sources:
                if item.get("remote_id") == remote_id:
                    item["title"] = title
            return True

        cfg = self._load_config()
        self._run_cli(
            ["source", "rename", remote_id, title, "--notebook", cfg.notebook_id, "--json"]
        )
        self.change_sources(_title)

    def _cli_path(self) -> str | None:
        return shutil.which(self.cli_binary)

    def _run_cli(self, args: list[str], timeout: int = 60) -> str:
        """Run the tool; once more when it could not even connect (nothing was sent then)."""
        try:
            return self._run_once(args, timeout)
        except NotebookLMError as exc:
            if _NO_CONNECTION not in str(exc):
                raise
        time.sleep(_RETRY_PAUSE)
        return self._run_once(args, timeout)

    def _run_once(self, args: list[str], timeout: int) -> str:
        bin_path = self._cli_path()
        if not bin_path:
            raise NotebookLMError(
                f"'{self.cli_binary}' CLI not found. It comes with the LeafGit RPM; "
                "from a source checkout run `pip install -e '.[notebooklm]'`."
            )
        try:
            proc = subprocess.run(
                [bin_path, *args],
                cwd=self.repo_path,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise NotebookLMError(
                f"'{self.cli_binary}' command timed out after {timeout}s."
            ) from exc
        except OSError as exc:
            raise NotebookLMError(f"Failed to execute '{self.cli_binary}': {exc}") from exc
        if proc.returncode != 0:
            err = _said(proc) or f"{self.cli_binary} failed"
            said = f"{proc.stdout}\n{proc.stderr}"
            if "AUTH_REQUIRED" in said or "notebooklm login" in said:
                err = NOTEBOOKLM_SIGN_IN
            raise NotebookLMError(err)
        return proc.stdout.strip()

    def status(self) -> dict[str, Any]:
        """Return NotebookLM binding status, CLI availability, synced sources, cache & notes."""
        cfg = self._load_config()
        cache = self._load_cache()
        notes = self._load_notes()
        cli_path = self._cli_path()
        return {
            "bound": bool(cfg.notebook_id),
            "locked": bool(cfg.notebook_id) and cfg.locked,
            "notebook_id": cfg.notebook_id,
            "notebook_title": cfg.notebook_title,
            "notebook_url": cfg.notebook_url,
            "backend": "notebooklm-py",
            "cli_installed": cli_path is not None,
            "cli_path": cli_path,
            "synced_source_count": len(cfg.synced_sources),
            "synced_sources": cfg.synced_sources,
            "cached_qa_count": len(cache),
            "recent_qa": [c.model_dump() for c in reversed(cache[-15:])],
            "studio_notes": list(reversed(notes)),
        }

    @one_writer(lambda self, *_a, **_k: self.repo_path)
    def bind_notebook(
        self,
        notebook_id: str,
        title: str = "",
        url: str = "",
    ) -> dict[str, Any]:
        """Bind this paper repository 1-to-1 to a Google NotebookLM notebook ID."""
        clean_id = notebook_id.strip()
        if not clean_id or clean_id.startswith("-") or any(ch.isspace() for ch in clean_id):
            raise ValueError("notebook_id cannot be empty or start with '-'.")
        cfg = self._load_config()
        if clean_id != cfg.notebook_id:
            if cfg.locked and cfg.notebook_id:
                raise ValueError(
                    f"This paper is locked to notebook '{cfg.notebook_title}'. "
                    "Unlock it first: lgit unlock notebooklm"
                )
            # The title and sources recorded so far belong to the other notebook.
            cfg.notebook_title, cfg.synced_sources = "", []
        cfg.notebook_id = clean_id
        cfg.notebook_title = title.strip() or cfg.notebook_title or f"Notebook {clean_id[:8]}"
        cfg.notebook_url = url.strip() or f"https://notebooklm.google.com/notebook/{clean_id}"
        self._save_config(cfg)
        return self.status()

    @one_writer(lambda self, *_a, **_k: self.repo_path)
    def set_lock(self, locked: bool) -> None:
        cfg = self._load_config()
        cfg.locked = locked
        self._save_config(cfg)

    def list_notebooks(self) -> list[dict[str, str]]:
        """The signed-in account's notebooks."""
        raw = self._run_cli(["list", "--json"])
        try:
            items = json.loads(raw)["notebooks"]
            return [
                {"id": str(item["id"]), "title": str(item.get("title") or "")} for item in items
            ]
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            raise NotebookLMError(f"Unexpected answer from '{self.cli_binary} list'.") from exc

    def create_notebook(self, title: str) -> str:
        """A new notebook on the account (only the author may ask); return its ID."""
        if not title.strip() or title.startswith("-"):
            raise ValueError(f"Invalid notebook title: {title!r}")
        raw = self._run_cli(["create", title.strip(), "--json"])
        try:
            return str(json.loads(raw)["notebook"]["id"])
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            raise NotebookLMError(f"Unexpected answer from '{self.cli_binary} create'.") from exc

    def _parse_remote_sources(self, raw_out: str) -> list[dict[str, str]]:
        """Parse `notebooklm source list --json` output into normalized source dicts."""
        if not raw_out:
            return []
        try:
            parsed = json.loads(raw_out)
        except json.JSONDecodeError:
            return []
        items = parsed.get("sources", []) if isinstance(parsed, dict) else parsed
        if not isinstance(items, list):
            return []
        normalized: list[dict[str, str]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            remote_id = str(item.get("id") or item.get("source_id") or "").strip()
            title = str(item.get("title") or item.get("name") or "").strip()
            url = str(item.get("url") or item.get("source") or "").strip()
            src_type = str(item.get("type") or item.get("kind") or "remote").strip()
            source_label = url or title or remote_id
            if not source_label:
                continue
            normalized.append(
                {
                    "source": source_label,
                    "title": title or source_label,
                    "url": url,
                    "remote_id": remote_id,
                    "type": src_type,
                    "origin": "remote",
                }
            )
        return normalized

    @one_writer(lambda self, *_a, **_k: self.repo_path)
    def _append_remote_url_to_bib(self, title: str, url: str, remote_id: str) -> bool:
        """Append a remote NotebookLM web URL into refs.bib if not already present."""
        clean_url = url.strip().replace("\r", "").replace("\n", "")
        if not clean_url.startswith(("http://", "https://")) or any(ch in clean_url for ch in "{}"):
            return False
        existing_urls = set(_extract_bib_urls(self.repo_path))
        if clean_url in existing_urls:
            return False
        bib_path = self.repo_path / "refs.bib"
        before = bib_path.read_bytes() if bib_path.is_file() else b""
        prev = before.decode("utf-8", "replace")
        safe_title = (
            title.replace("{", "").replace("}", "").replace("\r", " ").replace("\n", " ").strip()
        )
        safe_key = re.sub(r"[^a-zA-Z0-9]+", "", remote_id or safe_title)[:16] or "source"
        base_key = f"nlm_{safe_key.lower()}"
        cite_key = base_key
        suffix = 2
        while f"{{{cite_key}," in prev:
            cite_key = f"{base_key}_{suffix}"
            suffix += 1
        entry = (
            f"\n@misc{{{cite_key},\n"
            f"  title = {{{safe_title or cite_key}}},\n"
            f"  url = {{{clean_url}}},\n"
            f"  note = {{Synced from NotebookLM}}\n"
            f"}}\n"
        )
        atomic_write_bytes(bib_path.resolve(), before + entry.encode())  # its own bytes stay
        return True

    def _write_sources_index(self, synced_sources: list[dict[str, str]]) -> None:
        """Write a compact Markdown index of all synced sources for AI agents."""
        lines = [
            "# NotebookLM Synced Sources Index",
            "",
            "| Origin | Title / Source | Type | Remote ID |",
            "|---|---|---|---|",
        ]
        for s in synced_sources:
            origin = str(s.get("origin", "local")).replace("|", "\\|").replace("\n", " ")
            label = (
                str(s.get("title") or s.get("source", "")).replace("|", "\\|").replace("\n", " ")
            )
            stype = str(s.get("type", "url")).replace("|", "\\|").replace("\n", " ")
            rid = str(s.get("remote_id", "")).replace("|", "\\|").replace("\n", " ")
            lines.append(f"| {origin} | {label} | {stype} | {rid} |")
        atomic_write_text(
            self.materials_dir / "notebooklm_sources_index.md", "\n".join(lines) + "\n"
        )

    def _pull_remote_sources(
        self, cfg: NotebookLMConfig, pull_to_bib: bool
    ) -> tuple[list[dict[str, str]], list[str], list[str], list[dict[str, str]]]:
        pulled: list[dict[str, str]] = []
        removed_remote: list[str] = []
        added_to_bib: list[str] = []
        errors: list[dict[str, str]] = []
        try:
            raw_list = self._run_cli(["source", "list", "--notebook", cfg.notebook_id, "--json"])
            remote_items = self._parse_remote_sources(raw_list)
            remote_ids = {r["remote_id"] for r in remote_items if r["remote_id"]}
            remote_keys = {r["source"] for r in remote_items}

            if remote_items or _is_empty_source_list(raw_list):
                kept: list[dict[str, str]] = []
                for existing in cfg.synced_sources:
                    rid = existing.get("remote_id", "")
                    if rid and rid not in remote_ids and existing.get("source") not in remote_keys:
                        removed_remote.append(existing.get("title") or existing["source"])
                        continue
                    kept.append(existing)
                cfg.synced_sources = kept
                titles = {r["remote_id"]: r["title"] for r in remote_items}
                for item in kept:
                    if item.get("cite_key"):  # a reference: its title shows an old key
                        item["title"] = titles.get(item.get("remote_id", ""), item["title"])

            known_sources = {item["source"] for item in cfg.synced_sources}
            known_rids = {item["remote_id"] for item in cfg.synced_sources if item.get("remote_id")}
            unlinked_by_title = {
                item["title"]: item
                for item in cfg.synced_sources
                if item.get("origin") == "local" and not item.get("remote_id") and item.get("title")
            }
            for r in remote_items:
                if r["source"] in known_sources or (
                    r["remote_id"] and r["remote_id"] in known_rids
                ):
                    continue
                if r["title"] in unlinked_by_title and r["remote_id"]:
                    local_entry = unlinked_by_title.pop(r["title"])
                    local_entry["remote_id"] = r["remote_id"]
                    known_rids.add(r["remote_id"])
                    continue
                entry = {**r, "synced_at": datetime.now(UTC).isoformat()}
                cfg.synced_sources.append(entry)
                known_sources.add(r["source"])
                if r["remote_id"]:
                    known_rids.add(r["remote_id"])
                pulled.append(entry)
                if pull_to_bib and self._append_remote_url_to_bib(
                    r["title"], r["url"], r["remote_id"]
                ):
                    added_to_bib.append(r["url"])
        except NotebookLMError as exc:
            errors.append({"source": "remote:list", "error": str(exc)})
        return pulled, removed_remote, added_to_bib, errors

    def _same_text(self, notebook_id: str, remote_id: str, path: Path) -> bool:
        """Whether a source holds the words of this file (NotebookLM drops the markup)."""
        raw = self._run_cli(["source", "fulltext", remote_id, "--notebook", notebook_id, "--json"])
        try:
            there = str(json.loads(raw)["content"])
        except (ValueError, KeyError, TypeError) as exc:
            raise NotebookLMError(f"Could not read the source to compare: {exc}") from exc
        here = path.read_text(encoding="utf-8", errors="replace")
        return _words(here) == _words(there)

    def _push_local_sources(
        self,
        cfg: NotebookLMConfig,
        sources: list[str] | None,
        sync_bib_urls: bool,
        sync_materials: bool,
        matched_by_name: list[str],
    ) -> tuple[list[str], list[str], list[dict[str, str]]]:
        added: list[str] = []
        skipped: list[str] = []
        errors: list[dict[str, str]] = []
        candidates: list[str] = []
        if sources:
            candidates.extend([s.strip() for s in sources if s.strip()])
        if sync_bib_urls:
            uploaded = {
                item["cite_key"]
                for item in cfg.synced_sources
                if item.get("cite_key") and item.get("remote_id") and not item.get("url")
            }
            candidates.extend(_extract_bib_urls(self.repo_path, uploaded))
        if sync_materials and self.materials_dir.is_dir():
            for p in sorted(self.materials_dir.rglob("*")):
                if p.is_file() and p.suffix.lower() in {".pdf", ".md", ".txt", ".csv"}:
                    if p.name.startswith("notebooklm_"):
                        continue
                    candidates.append(str(p))

        already = {item["source"] for item in cfg.synced_sources}
        already_urls = {item.get("url", "") for item in cfg.synced_sources if item.get("url")}
        # Files the notebook already holds, pulled from it or added from another folder: they
        # are known by name only, so uploading ours would make a second copy.
        by_name: dict[str, list[dict[str, str]]] = {}
        for item in cfg.synced_sources:
            if item.get("remote_id") and not item.get("url") and item["source"] not in candidates:
                by_name.setdefault(item.get("title", ""), []).append(item)
        for src in dict.fromkeys(candidates):
            if src in already or src in already_urls:
                skipped.append(src)
                continue
            if not src.startswith("http") and (named := by_name.get(Path(src).name)):
                path = Path(src)
                try:
                    if path.suffix.lower() in {".md", ".txt", ".csv"}:
                        same = next(
                            (
                                i
                                for i in named
                                if self._same_text(cfg.notebook_id, i["remote_id"], path)
                            ),
                            None,
                        )
                    else:  # nothing to compare a PDF with: say so instead of guessing silently
                        same = named[-1]
                        matched_by_name.append(src)
                except (NotebookLMError, OSError) as exc:
                    errors.append({"source": src, "error": str(exc)})
                    continue
                if same:
                    named.remove(same)
                    same.update(source=src, origin="local")
                    skipped.append(src)
                    continue
            if src.startswith("-"):
                errors.append({"source": src, "error": "Source cannot start with '-'."})
                continue
            try:
                raw_add = self._run_cli(
                    ["source", "add", src, "--notebook", cfg.notebook_id, "--json"],
                    timeout=_SOURCE_ADD_TIMEOUT,
                )
                cfg.synced_sources.append(
                    {
                        "source": src,
                        "title": Path(src).name if not src.startswith("http") else src,
                        "url": src if src.startswith("http") else "",
                        "remote_id": _extract_added_source_id(raw_add),
                        "origin": "local",
                        "type": "url" if src.startswith("http") else "file",
                        "synced_at": datetime.now(UTC).isoformat(),
                    }
                )
                already.add(src)
                added.append(src)
            except NotebookLMError as exc:
                errors.append({"source": src, "error": str(exc)})
        return added, skipped, errors

    def sync_sources(
        self,
        sources: list[str] | None = None,
        sync_bib_urls: bool = True,
        sync_materials: bool = False,
        direction: str = "both",
        pull_to_bib: bool = False,
    ) -> dict[str, Any]:
        """2-way sync between LeafGit (refs.bib / .paper_materials) and bound NotebookLM.

        - ``direction="both"`` (default): pull remote NotebookLM sources -> local, then push new
          local sources -> NotebookLM.
        - ``direction="pull"``: only pull remote sources (and prune deleted remote ones).
        - ``direction="push"``: only push local sources -> NotebookLM.
        """
        if direction not in {"both", "pull", "push"}:
            raise ValueError("direction must be one of: both, pull, push.")
        with self._lock():
            return self._sync_sources(
                sources, sync_bib_urls, sync_materials, direction, pull_to_bib
            )

    def _sync_sources(
        self,
        sources: list[str] | None,
        sync_bib_urls: bool,
        sync_materials: bool,
        direction: str,
        pull_to_bib: bool,
    ) -> dict[str, Any]:
        cfg = self._load_config()
        if not cfg.notebook_id:
            raise ValueError(NO_NOTEBOOK)

        pulled: list[dict[str, str]] = []
        removed_remote: list[str] = []
        added_to_bib: list[str] = []
        added: list[str] = []
        skipped: list[str] = []
        errors: list[dict[str, str]] = []
        matched_by_name: list[str] = []

        if direction in {"both", "pull"}:
            pulled, removed_remote, added_to_bib, pull_errs = self._pull_remote_sources(
                cfg, pull_to_bib
            )
            errors.extend(pull_errs)

        if direction in {"both", "push"}:
            added, skipped, push_errs = self._push_local_sources(
                cfg, sources, sync_bib_urls, sync_materials, matched_by_name
            )
            errors.extend(push_errs)

        self._save_sources(cfg)
        return {
            "notebook_id": cfg.notebook_id,
            "direction": direction,
            "pulled": pulled,
            "removed_remote": removed_remote,
            "added_to_bib": added_to_bib,
            "added": added,
            "skipped": skipped,
            "matched_by_name": matched_by_name,
            "errors": errors,
            "total_synced": len(cfg.synced_sources),
        }

    def delete_source(self, source_key: str, delete_remote: bool = True) -> dict[str, Any]:
        """Remove a synced source locally and optionally delete it on NotebookLM Web."""
        with self._lock():
            return self._delete_source(source_key, delete_remote)

    def _delete_source(self, source_key: str, delete_remote: bool) -> dict[str, Any]:
        cfg = self._load_config()
        target: dict[str, str] | None = None
        kept: list[dict[str, str]] = []
        for item in cfg.synced_sources:
            if target is None and (
                item.get("source") == source_key or item.get("remote_id") == source_key
            ):
                target = item
                continue
            kept.append(item)
        if target is None:
            raise ValueError(f"Source '{source_key}' not found in synced sources.")

        remote_deleted = False
        remote_error = ""
        rid = target.get("remote_id", "")
        if delete_remote and rid and cfg.notebook_id and not rid.startswith("-"):
            try:
                self._run_cli(["source", "delete", rid, "--notebook", cfg.notebook_id, "--yes"])
                remote_deleted = True
            except NotebookLMError as exc:
                remote_error = str(exc)

        cfg.synced_sources = kept
        self._save_sources(cfg)
        return {
            "deleted": target.get("source", source_key),
            "remote_id": rid,
            "remote_deleted": remote_deleted,
            "remote_error": remote_error,
            "total_synced": len(cfg.synced_sources),
        }

    def _local_answer(self, question: str, reason: str) -> NotebookLMQueryResult:
        """Writing goes on without NotebookLM: quote the repo's own references."""
        text, files = local_references(self.repo_path, question)
        found = text or "There is no .bib file or REFERENCES.md in this paper yet."
        return NotebookLMQueryResult(
            question=question,
            answer=(
                f"NotebookLM is unavailable: {reason[:300]}\n"
                "These are excerpts of local files, not an answer. Check them yourself.\n\n"
                f"{found}"
            ),
            citations=files,
            notebook_id="",
            backend="local-files",
            degraded=reason[:300],
        )

    def _ask(
        self, cfg: NotebookLMConfig, question: str, sources: Iterable[str] = ()
    ) -> tuple[str, list[Any]]:
        """The answer and its references; `sources` limits the question to these source IDs."""
        only = [arg for source_id in sources for arg in ("-s", source_id)]
        try:
            raw = self._run_cli(
                ["ask", *only, "--notebook", cfg.notebook_id, "--json", "--", question],
                timeout=_ASK_TIMEOUT,
            )
        except NotebookLMError as exc:
            if _REFUSED not in str(exc) or len(question.encode()) <= ASK_BYTES:
                raise
            raise QuestionTooLong(
                "NotebookLM does not take a question this long. Keep it under 4,000 characters, "
                "or 3,000 in a language with many accents."
            ) from exc
        parsed = _json(raw)
        if not isinstance(parsed, dict):
            parsed = {"answer": raw}
        answer = str(parsed.get("answer") or parsed.get("response") or "").strip()
        if not answer:
            raise NotebookLMError(
                f"NotebookLM gave no answer. {parsed.get('empty_answer_reason') or ''}".strip()
            )
        cites = parsed.get("citations") or parsed.get("references") or []
        return answer, cites if isinstance(cites, list) else []

    def ask_sources(self, question: str, sources: Iterable[str]) -> tuple[str, list[Any]]:
        """Ask about some sources only; raise when NotebookLM cannot answer."""
        cfg = self._load_config()
        if not cfg.notebook_id:
            raise NotebookLMError(NO_NOTEBOOK)
        return self._ask(cfg, question, sources)

    def search_passages(
        self, query: str, source_id: str = "", limit: int = 5
    ) -> list[dict[str, Any]]:
        """Passages that fit a query, word for word, best first; `source_id` limits it to one
        source. It asks no question. With several sources the tool only reads the first one, so
        a caller that wants some of them searches the whole notebook and picks."""
        cfg = self._load_config()
        if not cfg.notebook_id:
            raise NotebookLMError(NO_NOTEBOOK)
        only = ["-s", source_id] if source_id else []
        raw = self._run_cli(
            ["source", "search", *only, "--notebook", cfg.notebook_id]
            + ["--limit", str(limit), "--json", "--", query]
        )
        rows = _json(raw)
        return [
            {**row, "text": str(row["text"])}
            for row in (rows if isinstance(rows, list) else [])
            if isinstance(row, dict) and str(row.get("text") or "").strip()
        ]

    def source_text(self, source_id: str) -> str:
        """The whole text NotebookLM reads of a source."""
        cfg = self._load_config()
        raw = self._run_cli(
            ["source", "fulltext", "--notebook", cfg.notebook_id, "--json", "--", source_id]
        )
        found = _json(raw)
        return str(found.get("content") or "") if isinstance(found, dict) else ""

    def suggest_questions(self) -> list[str]:
        """What NotebookLM would ask next about the notebook."""
        cfg = self._load_config()
        if not cfg.notebook_id:
            raise NotebookLMError(NO_NOTEBOOK)
        found = _json(
            self._run_cli(["suggest-next-steps", "--notebook", cfg.notebook_id, "--json"])
        )
        rows = found.get("suggestions") if isinstance(found, dict) else None
        return [
            str(row["question"])
            for row in (rows if isinstance(rows, list) else [])
            if isinstance(row, dict) and row.get("question")
        ]

    def source_guide(self, source_id: str) -> dict[str, Any]:
        """NotebookLM's own summary and keywords of a source. It costs no question."""
        cfg = self._load_config()
        raw = self._run_cli(
            ["source", "guide", "--notebook", cfg.notebook_id, "--json", "--", source_id]
        )
        guide = _json(raw)
        if not isinstance(guide, dict) or not str(guide.get("summary") or "").strip():
            raise NotebookLMError("NotebookLM has no summary of this source yet.")
        return guide

    def _asked_before(
        self, notebook_id: str, question: str, sources: list[str], after: str
    ) -> NotebookLMQueryResult | None:
        same = (notebook_id, _normalize_question(question), sources, after)
        with self._lock("-cache"):
            cache = self._load_cache()
            for item in reversed(cache):
                asked = _normalize_question(item.question)
                if (item.notebook_id, asked, item.sources, item.after) == same:
                    # Asked again: the answer moves to the end of the history, so the
                    # chat shows it where the user just typed instead of far above.
                    now = datetime.now(UTC).isoformat()
                    hit = item.model_copy(update={"timestamp": now, "id": item.id or _new_id()})
                    hit = self._with_new_keys(hit)
                    cache.remove(item)
                    self._save_cache([*cache, hit])
                    return hit.model_copy(update={"cached": True})
        return None

    def _with_new_keys(self, hit: NotebookLMQueryResult) -> NotebookLMQueryResult:
        """An earlier answer, naming its papers by the citation keys they have now."""
        from leafgit.bib_manager import BibManager, load_renames
        from leafgit.ref_query import _with_keys

        bibs = self.repo_path.glob("*.bib")
        here = {e.cite_key for bib in bibs for e in BibManager().list_entries(bib)}
        new = {o: n for o, n in load_renames(self.repo_path).items() if o not in here}
        names = {n: new.get(name, name) for n, name in hit.names.items()}
        evidence = [_with_keys(text, new, 1) for text in hit.evidence]
        return hit.model_copy(update={"names": names, "evidence": evidence})

    def _turns(self, last: str) -> list[NotebookLMQueryResult]:
        """The answer with this ID and those it went on from, oldest first."""
        known = {item.id: item for item in self._load_cache() if item.id}
        turns: list[NotebookLMQueryResult] = []
        while last in known and len(turns) < MAX_TURNS:
            turns.insert(0, known[last])
            last = known[last].after
        return turns

    def query(
        self,
        question: str,
        use_cache: bool = True,
        sources: Iterable[str] = (),
        after: str = "",
        brief: bool = False,
    ) -> NotebookLMQueryResult:
        """Ask the bound NotebookLM notebook via `notebooklm ask --json` with local Q&A cache.

        `sources` limits the question to these source IDs. `after` is the ID of the answer that it
        goes on from. NotebookLM has one conversation for everybody who asks, so what was said is
        sent along: another question in between does no harm.
        """
        clean_q = question.strip()
        if not clean_q:
            raise ValueError("Question cannot be empty.")
        cfg = self._load_config()
        if not cfg.notebook_id:
            return self._local_answer(clean_q, NO_NOTEBOOK)

        only, turns = sorted(sources), self._turns(after)
        if after and not turns:
            raise ValueError(f"There is no answer '{after}' to go on from. Ask without `after`.")
        only = only or (turns[-1].sources if turns else [])
        if use_cache and (hit := self._asked_before(cfg.notebook_id, clean_q, only, after)):
            return hit
        full = f"{clean_q}\n\n{_BRIEF}" if brief else clean_q
        if turns:
            full = f"{_GOING_ON}{_said_before(turns, ASK_BYTES - len(full.encode()))}Now: {full}"
        try:
            answer, raw_cites = self._ask(cfg, full, only)
        except QuestionTooLong as exc:
            raise ValueError(str(exc)) from exc
        except NotebookLMError as exc:
            return self._local_answer(clean_q, str(exc))
        from leafgit.ref_query import _cited

        titles_by_id, names = {}, {}
        for s in cfg.synced_sources:
            if s.get("remote_id"):
                title, key = s.get("title") or s["source"], s.get("cite_key")
                titles_by_id[s["remote_id"]] = f"{title} ({key})" if key else title
                names[s["remote_id"]] = key or title
        citations = _grouped(raw_cites, titles_by_id)
        if not citations:
            citations = [f"[{m}]" for m in dict.fromkeys(_CITATION_MARKER_RE.findall(answer))]

        result = NotebookLMQueryResult(
            id=_new_id(),
            after=after,
            sources=only,
            names={n: name for n, (name, _) in _cited(raw_cites, names).items()},
            question=clean_q,
            answer=answer,
            citations=citations,
            evidence=_quotes(answer, raw_cites, names),
            notebook_id=cfg.notebook_id,
            backend="notebooklm-py",
            cached=False,
        )
        with self._lock("-cache"):  # agents ask side by side
            self._save_cache([*self._load_cache(), result])
        return result
