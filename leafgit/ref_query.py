"""Questions about references, answered in a few hundred characters (`ref_query`).

NotebookLM reads the papers so that an agent does not have to: one answer replaces the text of
several PDFs. The PDFs on this computer are quoted, a few passages with their page, only when
NotebookLM cannot answer or when a number or formula is checked (`mode="verify"`). The whole text
of a paper is never returned.

Answers are kept in `.ref/`, on this computer. The card of a paper is one small file in
`.paper_materials/ref_cards/`, which goes to GitHub: another computer does not ask again.
"""

from __future__ import annotations

import contextlib
import json
import math
import re
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from leafgit.bib_manager import BibEntry, BibManager, PaperReader, load_renames
from leafgit.fsutil import atomic_write_text
from leafgit.materials import MATERIALS_DIR_NAME
from leafgit.notebooklm_bridge import NotebookLMBridge, NotebookLMError, _normalize_question
from leafgit.ref_pdf import RefError, _poppler
from leafgit.ref_sync import _workspace, link, publisher_link, sources_of
from leafgit.refs import RefStore

MAX_PAPERS = 12
MAX_ANSWERS = 300  # kept; the oldest are forgotten
ANSWER_CHARS = 3000
PASSAGE_CHARS = 1500  # for one paper
TOTAL_CHARS = 3000  # for several
CARD_SECONDS = 40  # an agent's client gives up on a tool after about a minute
_CHUNK = 450
_STYLE = (
    "Answer in at most 120 words. Keep numbers, units and dataset names exactly as the sources "
    'write them. Say "not stated" for what they do not say.'
)
_LIGATURES = {"ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl"}
_MARKERS_RE = re.compile(r"\s*\[(\d+(?:\s*[,–-]\s*\d+)*)\]")
_STOP = frozenset(
    re.findall(
        r"\w+",
        "the and for with that this from are was were what which how does did its their than into "
        "paper papers method methods use used using show shows report reports between",
    )
)
Mode = Literal["auto", "verify"]


class Passage(BaseModel):
    """A few lines of a PDF, word for word; page 0 is the abstract that a register gives."""

    citekey: str
    page: int
    text: str


class Card(BaseModel):
    """What NotebookLM says a paper is about."""

    summary: str
    keywords: list[str] = Field(default_factory=list)


class RefAnswer(BaseModel):
    """What was found out about some references."""

    answer: str = ""  # `[citekey]` marks which paper a statement comes from
    backend: str = ""  # notebooklm, cache or pdf
    cards: dict[str, Card] = Field(default_factory=dict)
    passages: list[Passage] = Field(default_factory=list)
    missing: dict[str, str] = Field(default_factory=dict)  # citekey -> why nothing was found
    degraded: str = ""  # why NotebookLM did not answer

    def compact(self) -> dict[str, Any]:
        """Without the empty fields: an agent pays for every character."""
        return self.model_dump(exclude_defaults=True)


class _Kept(BaseModel):
    question: str
    sources: list[str]
    answer: str


class RefQuery:
    """Ask about the references of one paper."""

    def __init__(self, repo: Path, bib_path: Path) -> None:
        self.bib_path = bib_path
        self.store = RefStore(repo)
        self.bridge = NotebookLMBridge(repo)
        self.entries = {e.cite_key: e for e in BibManager().list_entries(bib_path)}
        self.knowledge = PaperReader(_workspace(bib_path)).load_knowledge()
        cfg = self.bridge._load_config()
        sources = cfg.synced_sources if cfg.notebook_id else []
        link(sources, list(self.entries.values()), load_renames(_workspace(bib_path)))
        self.sources: dict[str, str] = {}
        for key in self.entries:
            if source := next(filter(None, sources_of(key, sources)), None):
                self.sources[key] = source["remote_id"]
        self.answers_path = self.store.folder / "answers.json"
        self.cards_folder = self.store.root / MATERIALS_DIR_NAME / "ref_cards"

    def _chosen(self, keys: Iterable[str]) -> list[str]:
        chosen = list(dict.fromkeys(key.strip() for key in keys if key.strip()))
        if not chosen:
            raise ValueError("Name at least one citation key.")
        if unknown := [key for key in chosen if key not in self.entries]:
            raise ValueError(f"Not in {self.bib_path.name}: {', '.join(unknown)}.")
        if len(chosen) > MAX_PAPERS:
            raise ValueError(f"Ask about at most {MAX_PAPERS} papers at a time.")
        return chosen

    def ask(self, keys: Iterable[str], question: str, mode: Mode = "auto") -> RefAnswer:
        """NotebookLM first (or its earlier answer), then passages of the PDFs."""
        chosen, clean, result = self._chosen(keys), question.strip(), RefAnswer()
        if not clean:
            return self.cards(chosen)
        rest = chosen
        if mode == "auto" and (asked := [key for key in chosen if key in self.sources]):
            try:
                result.answer, result.backend = self._notebook(clean, asked)
                rest = [key for key in chosen if key not in self.sources]
            except NotebookLMError as exc:
                result.degraded = str(exc)[:200]
        budget = min(PASSAGE_CHARS, TOTAL_CHARS // max(1, len(rest)))
        for key in rest:
            path = self.store.pdf(self.entries[key])
            found = passages(path, clean, budget) if path else []
            if not found and mode == "auto":
                found = self._abstract(key, budget)
            self._quote(result, key, found, path)
        return result

    def cards(self, keys: Iterable[str]) -> RefAnswer:
        """What each paper is about: NotebookLM's summary, or else the abstract."""
        result, end = RefAnswer(), time.monotonic() + CARD_SECONDS
        for key in self._chosen(keys):
            if time.monotonic() > end:
                result.missing[key] = "Not asked yet: call again for this one."
                continue
            card = None
            if not result.degraded:
                try:
                    card = self.card(key)
                except NotebookLMError as exc:
                    result.degraded = str(exc)[:200]
            if card:
                result.cards[key] = card
                continue
            path = self.store.pdf(self.entries[key])
            found = self._abstract(key, _CHUNK * 2) or (_opening(path) if path else [])
            self._quote(result, key, found, path)
        return result

    # -- NotebookLM ------------------------------------------------------------------------------

    def _notebook(self, question: str, keys: list[str]) -> tuple[str, str]:
        ids = sorted(self.sources[key] for key in keys)
        same = _normalize_question(question)
        for old in reversed(self._answers()):
            if old.sources == ids and _normalize_question(old.question) == same:
                return old.answer, "cache"
        raw, references = self.bridge.ask_sources(f"{question}\n\n{_STYLE}", ids)
        by_id = {self.sources[key]: key for key in keys}
        answer = _name_papers(raw.replace("**", ""), references, by_id)[:ANSWER_CHARS]
        with contextlib.suppress(RefError, OSError):  # the answer counts, not its copy
            self.store.ensure()
            with self.store._lock():
                kept = [*self._answers(), _Kept(question=question, sources=ids, answer=answer)]
                _write(self.answers_path, [item.model_dump() for item in kept[-MAX_ANSWERS:]])
        return answer, "notebooklm"

    def _answers(self) -> list[_Kept]:
        raw, kept = _load(self.answers_path), []
        for row in raw if isinstance(raw, list) else []:
            try:
                kept.append(_Kept.model_validate(row))
            except ValidationError:
                continue
        return kept

    def card(self, key: str) -> Card | None:
        """The summary of one paper; NotebookLM is asked the first time. None without a source."""
        source_id = self.sources.get(key)
        if not source_id:
            return None
        # The ID comes from a file in Git: as a file name it may not leave the folder.
        path = self.cards_folder / (re.sub(r"[^\w-]", "_", source_id)[:80] + ".json")
        try:
            return Card.model_validate(_load(path))
        except ValidationError:
            guide = self.bridge.source_guide(source_id)
        words = guide.get("keywords")
        card = Card(
            summary=str(guide["summary"]).replace("**", "").strip()[:ANSWER_CHARS],
            keywords=[str(word) for word in words][:12] if isinstance(words, list) else [],
        )
        with contextlib.suppress(OSError):
            _write(path, {"title": self.entries[key].title, **card.model_dump()})
        return card

    # -- what is on this computer ----------------------------------------------------------------

    def _abstract(self, key: str, budget: int) -> list[tuple[int, str]]:
        known, fields = self.knowledge.get(key, {}), self.entries[key].fields
        text = known.get("abstract") or fields.get("abstract") or known.get("tldr") or ""
        return [(0, str(text).strip()[:budget])] if str(text).strip() else []

    def _quote(
        self, result: RefAnswer, key: str, found: list[tuple[int, str]], path: Path | None
    ) -> None:
        if not found:
            result.missing[key] = self._why_nothing(key, path)
            return
        result.passages += [Passage(citekey=key, page=page, text=text) for page, text in found]
        result.backend = result.backend or "pdf"

    def _why_nothing(self, key: str, path: Path | None) -> str:
        if path:
            return "The PDF has no passage with these words. Try the words the paper uses."
        if key in self.sources:
            return "In NotebookLM, but its PDF is not on this computer."
        return _ask_for(self.entries[key])


def _ask_for(entry: BibEntry) -> str:
    where = publisher_link(entry)
    return (
        "Neither in NotebookLM nor here. `ref_draft_pdf` finds an open copy; "
        "without one, ask the author for the PDF" + (f": {where}" if where else ".")
    )


def _text(path: Path) -> str:
    """The text in the order it was written: a table stays in rows, and pdftotext does not join a
    line that ends in a hyphen with the next one ("10-" and "20" would read "1020")."""
    try:
        text = _poppler(path, "-raw")
    except RefError:  # protected by a password
        return ""
    for sign, letters in _LIGATURES.items():
        text = text.replace(sign, letters)
    return text


def _lines(page: str) -> list[str]:
    return [line for raw in page.splitlines() if (line := " ".join(raw.split())[:_CHUNK])]


def _opening(path: Path) -> list[tuple[int, str]]:
    """The first lines of the abstract, which may come after a cover sheet."""
    pages = _text(path).split("\f")
    for number, page in enumerate(pages[:3], 1):
        if start := re.search("abstract", page, re.IGNORECASE):
            return [(number, "\n".join(_lines(page[start.start() :]))[: _CHUNK * 2])]
    text = "\n".join(_lines(pages[0]))[: _CHUNK * 2]
    return [(1, text)] if text else []


def passages(path: Path, question: str, budget: int) -> list[tuple[int, str]]:
    """The passages of a PDF that share the rarest words with the question, in reading order."""
    windows = [
        (page, first, last, text)
        for page, content in enumerate(_text(path).split("\f"), 1)
        for first, last, text in _windows(_lines(content))
    ]
    plain = [_plain(text) for *_, text in windows]
    weight = {}
    for word in _asked_words(question):
        if hits := sum(word in text for text in plain):
            weight[word] = math.log(1 + len(windows) / hits)
    scores = [sum(w for word, w in weight.items() if word in text) for text in plain]
    chosen: list[tuple[int, int, int, str]] = []
    for i in sorted((i for i, score in enumerate(scores) if score), key=lambda i: -scores[i]):
        page, first, last, _ = windows[i]
        overlaps = any(p == page and f <= last and first <= la for p, f, la, _ in chosen)
        if not overlaps and len(chosen) < max(1, budget // _CHUNK):
            chosen.append(windows[i])
    return [(page, text) for page, *_, text in sorted(chosen)]


def _windows(lines: list[str]) -> list[tuple[int, int, str]]:
    """Pieces of at most _CHUNK characters with their first and last line. Each overlaps half of
    the one before: a sentence that one piece cuts is whole in the other."""
    found, first = [], 0
    while first < len(lines):
        last, text = first, lines[first]
        while last + 1 < len(lines) and len(text) + len(lines[last + 1]) < _CHUNK:
            last += 1
            text += f"\n{lines[last]}"
        found.append((first, last, text))
        if last + 1 == len(lines):
            break
        first += max(1, (last - first + 1) // 2)
    return found


def _asked_words(question: str) -> set[str]:
    """The words worth looking for; numbers keep their point and sign ("28.4%")."""
    words = {word.strip(".") for word in re.findall(r"[\w.%]+", _plain(question))}
    return {word for word in words - _STOP if len(word) > 2 or word[:1].isdigit()}


def _plain(text: str) -> str:
    """For comparing only: without case, line breaks and hyphens."""
    return text.casefold().replace("-\n", "").replace("-", "").replace("\n", " ")


def _name_papers(answer: str, references: list[Any], by_id: dict[str, str]) -> str:
    """Turn NotebookLM's `[1, 2]` into the citation keys of those papers."""
    keys: dict[int, str] = {}
    for item in references:
        if isinstance(item, dict) and str(item.get("citation_number", "")).isdecimal():
            keys[int(item["citation_number"])] = by_id.get(str(item.get("source_id")), "")

    def _keys(match: re.Match[str]) -> str:
        cited: list[str] = []
        for part in match.group(1).split(","):
            ends = [int(end) for end in re.split(r"[–-]", part)]
            cited += [key for n, key in keys.items() if key and ends[0] <= n <= ends[-1]]
        return f" [{', '.join(dict.fromkeys(cited))}]" if cited else match.group(0)

    return _MARKERS_RE.sub(_keys, answer)


def _load(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(data, indent=1, ensure_ascii=False) + "\n")
