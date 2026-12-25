"""Questions about references, answered in a few hundred characters (`ref_query`, `ref_search`).

NotebookLM reads the papers so that an agent does not have to: one answer replaces the text of
several PDFs. Its answers come with evidence, the paper's own words, because NotebookLM can miss
what a paper says. Words are looked for in the PDF on this computer first: that finds a number more
often than NotebookLM's own search, and gives the page. The whole text of a paper is never
returned.

Answers are kept in `.ref/`, on this computer. The card of a paper is one small file in
`.paper_materials/ref_cards/`, which goes to GitHub: another computer does not ask again.
"""

from __future__ import annotations

import contextlib
import json
import math
import re
import textwrap
import time
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Literal, TypeVar

from pydantic import BaseModel, Field, ValidationError

from leafgit.bib_manager import BibEntry, BibManager, PaperReader, load_renames
from leafgit.claims import numbers
from leafgit.fsutil import atomic_write_text
from leafgit.materials import MATERIALS_DIR_NAME
from leafgit.notebooklm_bridge import NotebookLMBridge, NotebookLMError, _normalize_question
from leafgit.ref_pdf import RefError, _poppler
from leafgit.ref_sync import JOBS, Step, _workspace, link, publisher_link, sources_of
from leafgit.refs import RefStore

MAX_PAPERS = 12
MAX_ANSWERS = 300  # kept; the oldest are forgotten
ANSWER_CHARS = 3000
PASSAGE_CHARS = 1500  # for one paper
TOTAL_CHARS = 3000  # for several
CARD_SECONDS = 40  # an agent's client gives up on a tool after about a minute
ABOUT_SECONDS = 20  # for the summaries that a list of references lacks
MAX_EVIDENCE = 5  # quotes under an answer of NotebookLM
MAX_FOUND = 8  # passages of one search
AT_ONCE = 4  # questions side by side: 27 s for four, against 21 s for one
_EVIDENCE = 300
_ABOUT = 240  # one line in a list of references; none in a list of more than 50
_ABOUT_ALL = 6000
_CHUNK = 450
_STYLE = (
    "Answer in at most 120 words. Keep numbers, units and dataset names exactly as the sources "
    'write them. Say "not stated" for what they do not say. '
    "This question stands alone: do not rely on earlier questions or answers."
)
_LIGATURES = {"ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl"}
_MARKERS_RE = re.compile(r"\s*\[(\d+(?:\s*[,–-]\s*\d+)*)\]")
# NotebookLM's last line: "📊 Would you like a table of ...?"
_OFFER_RE = re.compile(r"\n+[^\w\s*\[(\"'#>|-]+ [^\n]*\?\s*$")
_STOP = frozenset(
    re.findall(
        r"\w+",
        "the and for with that this from are was were what which how does did its their than into "
        "paper papers method methods use used using show shows report reports between",
    )
)
Mode = Literal["auto", "verify"]
_Item = TypeVar("_Item")
_Result = TypeVar("_Result")


class Passage(BaseModel):
    """A few lines of a paper, word for word. Page 0: the abstract that a register gives, or words
    that NotebookLM found (`origin`), which come without a page."""

    citekey: str
    page: int
    text: str
    origin: Literal["", "notebooklm"] = ""

    @property
    def where(self) -> str:
        return f"p. {self.page}" if self.page else "NotebookLM" if self.origin else "abstract"


class Card(BaseModel):
    """What NotebookLM says a paper is about."""

    summary: str
    keywords: list[str] = Field(default_factory=list)


class RefAnswer(BaseModel):
    """What was found out about some references."""

    answer: str = ""  # `[citekey]` marks which paper a statement comes from
    answers: dict[str, str] = Field(default_factory=dict)  # one for each paper, with `each`
    evidence: list[Passage] = Field(default_factory=list)  # the papers' words behind the answer
    pending: list[str] = Field(default_factory=list)  # still being asked: call again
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
    keys: list[str] = Field(default_factory=list)  # of the sources when it was asked
    answer: str
    evidence: list[Passage] = Field(default_factory=list)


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
        self.renames = load_renames(_workspace(bib_path))
        link(sources, list(self.entries.values()), self.renames)
        self.sources: dict[str, str] = {}
        for key in self.entries:
            if source := next(filter(None, sources_of(key, sources)), None):
                self.sources[key] = source["remote_id"]
        self.answers_path = self.store.folder / "answers.json"
        self.cards_folder = self.store.root / MATERIALS_DIR_NAME / "ref_cards"
        self._pages: dict[str, list[str]] = {}

    def pages(self, key: str) -> list[str]:
        """The pages of the PDF on this computer; none without one."""
        if key not in self._pages:
            path = self.store.pdf(self.entries[key])
            self._pages[key] = _text(path).split("\f") if path else []
        return self._pages[key]

    def _chosen(self, keys: Iterable[str]) -> list[str]:
        chosen = list(dict.fromkeys(key.strip() for key in keys if key.strip()))
        if not chosen:
            raise ValueError("Name at least one citation key.")
        if unknown := [key for key in chosen if key not in self.entries]:
            raise ValueError(f"Not in {self.bib_path.name}: {', '.join(unknown)}.")
        if len(chosen) > MAX_PAPERS:
            raise ValueError(f"Ask about at most {MAX_PAPERS} papers at a time.")
        return chosen

    def sources_of(self, keys: Iterable[str]) -> list[str]:
        """The NotebookLM sources of these papers; an error names those it does not have."""
        chosen = self._chosen(keys)
        if absent := [key for key in chosen if key not in self.sources]:
            raise ValueError(
                f"NotebookLM does not have {', '.join(absent)}. Leave them out, or use "
                "`ref_query`, which quotes their PDFs."
            )
        return [self.sources[key] for key in chosen]

    def ask(self, keys: Iterable[str], question: str, mode: Mode = "auto") -> RefAnswer:
        """NotebookLM first (or its earlier answer), then passages of the PDFs."""
        chosen, clean, result = self._chosen(keys), question.strip(), RefAnswer()
        if not clean:
            return self.cards(chosen)
        rest = chosen
        if mode == "auto" and (asked := [key for key in chosen if key in self.sources]):
            try:
                kept, result.backend = self._notebook(clean, asked)
                result.answer, result.evidence = kept.answer, kept.evidence
                rest = [key for key in chosen if key not in self.sources]
            except NotebookLMError as exc:
                result.degraded = str(exc)[:200]
        self._quote_all(result, rest, clean, mode)
        return result

    def _quote_all(
        self, result: RefAnswer, keys: list[str], question: str, mode: Mode, total: int = 0
    ) -> None:
        budget = min(PASSAGE_CHARS, (total or TOTAL_CHARS) // max(1, len(keys)))
        for key in keys:
            found = passages(self.pages(key), question, budget)
            if not found and mode == "auto":
                found = self._abstract(key, budget)
            elif not found and key in self.sources and not result.degraded:
                self._quote_notebook(result, key, question)
                continue
            self._quote(result, key, found)

    def _quote_notebook(self, result: RefAnswer, key: str, question: str) -> None:
        """Words of a paper whose PDF is not on this computer."""
        try:
            rows = self.bridge.search_passages(question, self.sources[key], 3)
        except NotebookLMError as exc:
            result.degraded, rows = str(exc)[:200], []
        result.passages += [
            Passage(citekey=key, page=0, text=row["text"].strip()[:_CHUNK], origin="notebooklm")
            for row in rows
        ]
        if not rows:
            result.missing[key] = self._why_nothing(key, bool(result.degraded))

    # -- one paper at a time ---------------------------------------------------------------------

    def ask_each(
        self, keys: Iterable[str], question: str, seconds: float = CARD_SECONDS
    ) -> RefAnswer:
        """The same question to each paper alone: slower, but NotebookLM reads each one closer.

        The questions go on in the background; `pending` names the papers still without an answer.
        """
        chosen, clean, result = self._chosen(keys), question.strip(), RefAnswer()
        if not clean:
            raise ValueError("Ask a question; without one, `ref_query` gives a card of each paper.")
        asked = [key for key in chosen if key in self.sources]
        if any(self._kept(clean, [key]) is None for key in asked):
            JOBS.start(self.store.root, "ask", lambda stop: self.asking(asked, clean, stop))
            result.degraded = JOBS.wait(self.store.root, "ask", seconds)
        for key in asked:
            if kept := self._kept(clean, [key]):
                alone = kept.answer.replace(f" [{key}]", "")  # one paper: nothing to tell apart
                result.answers[key] = alone.replace(f"[{key}]", "")
                result.evidence += kept.evidence[:2]
            elif not result.degraded:
                result.pending.append(key)
        result.backend = "notebooklm" if result.answers else ""
        done = [*result.answers, *result.pending]
        self._quote_all(result, [key for key in chosen if key not in done], clean, "auto")
        return result

    def asking(
        self, keys: list[str], question: str, stop: Callable[[], bool] = lambda: False
    ) -> Iterator[Step]:
        """Ask about each paper that has no answer yet."""
        new = [key for key in keys if self._kept(question, [key]) is None]
        try:
            for key, _ in at_once(lambda key: (key, self._notebook(question, [key])), new, stop):
                yield Step(citekey=key, status="asked")
        except NotebookLMError as exc:
            yield Step(status="failed", detail=str(exc)[:200])

    # -- the papers' own words -------------------------------------------------------------------

    def search(self, words: str, keys: Iterable[str] = (), limit: int = 5) -> RefAnswer:
        """Where the papers say something, word for word; every paper of the .bib without `keys`."""
        clean, result, limit = words.strip(), RefAnswer(), max(1, min(limit, MAX_FOUND))
        if not clean:
            raise ValueError("Say what to look for.")
        named = [key for key in keys if key.strip()]
        if named and len(chosen := self._chosen(named)) <= 3:
            self._quote_all(result, chosen, clean, "verify", limit * _CHUNK)
            return result
        wanted = {self.sources[k]: k for k in named or self.entries if k in self.sources}
        try:
            rows = self.bridge.search_passages(clean, limit=limit * 6)
        except NotebookLMError as exc:
            result.degraded, rows = str(exc)[:200], []
            result.passages = self._in_pdfs(clean, named or list(self.entries), limit)
        found: list[Passage] = []
        for row in rows:
            if key := wanted.get(str(row.get("source_id"))):
                best = self._closest(key, clean, row["text"], _CHUNK)
                found += [best] if best and not _is_among(best, found) else []
        # NotebookLM always finds something: leave out what shares few of the words.
        shared = [sum(word in _plain(p.text) for word in _asked_words(clean)) for p in found]
        enough = max(shared, default=0) / 2
        result.passages += [p for p, n in zip(found, shared, strict=True) if n > enough][:limit]
        return result

    def _in_pdfs(self, words: str, keys: list[str], limit: int) -> list[Passage]:
        """The best passages of all these PDFs together."""
        places = [(key, i) for key in keys for i in range(len(self.pages(key)))]
        pages = [self.pages(key)[i] for key, i in places]
        return [
            Passage(citekey=places[at - 1][0], page=places[at - 1][1] + 1, text=text)
            for at, text in passages(pages, words, limit * _CHUNK)
        ]

    def _closest(self, key: str, words: str, given: str, size: int = _EVIDENCE) -> Passage | None:
        """The words of a paper closest to a statement: from its PDF, else from `given`, a piece
        that NotebookLM named."""
        for page, text in passages(self.pages(key), words, size, size):
            return Passage(citekey=key, page=page, text=text)
        text = closest_words(given, words, size)
        return Passage(citekey=key, page=0, text=text, origin="notebooklm") if text else None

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
            self._quote(result, key, self._abstract(key, _CHUNK * 2) or _opening(self.pages(key)))
        return result

    # -- NotebookLM ------------------------------------------------------------------------------

    def _kept(self, question: str, keys: list[str]) -> _Kept | None:
        """The answer that the same question about the same papers got before."""
        ids, same = sorted(self.sources[key] for key in keys), _normalize_question(question)
        now = sorted(keys, key=lambda key: self.sources[key])
        for old in reversed(self._answers()):
            if old.sources == ids and _normalize_question(old.question) == same:
                if old.keys == now:
                    return old
                # A key changed since: the answer names the papers as the .bib does now.
                was = dict(zip(old.keys, now, strict=False)) or self.renames
                new = {o: n for o, n in was.items() if n in now and (old.keys or o not in now)}
                evidence = [
                    p.model_copy(update={"citekey": new.get(p.citekey, p.citekey)})
                    for p in old.evidence
                ]
                answer = _with_keys(old.answer, new)
                return old.model_copy(update={"keys": now, "answer": answer, "evidence": evidence})
        return None

    def _notebook(self, question: str, keys: list[str]) -> tuple[_Kept, str]:
        if old := self._kept(question, keys):
            return old, "cache"
        ids = sorted(self.sources[key] for key in keys)
        raw, references = self.bridge.ask_sources(f"{question}\n\n{_STYLE}", ids)
        raw = _OFFER_RE.sub("", raw.replace("**", ""))
        cited = _cited(references, {self.sources[k]: k for k in keys})
        answer = _name_papers(raw, cited)[:ANSWER_CHARS]
        new = _Kept(question=question, sources=ids, answer=answer)
        new.keys = sorted(keys, key=lambda key: self.sources[key])
        new.evidence = self._evidence(raw, cited)
        with contextlib.suppress(RefError, OSError):  # the answer counts, not its copy
            self.store.ensure()
            with self.store._lock():
                kept = [*self._answers(), new]
                _write(self.answers_path, [item.model_dump() for item in kept[-MAX_ANSWERS:]])
        return new, "notebooklm"

    def _evidence(self, answer: str, cited: dict[int, tuple[str, str]]) -> list[Passage]:
        found: list[Passage] = []
        for statement, key, given in statements(answer, cited):
            best = self._closest(key, statement, given)
            if best and len(found) < MAX_EVIDENCE and not _is_among(best, found):
                found.append(best)
        return found

    def _answers(self) -> list[_Kept]:
        raw, kept = _load(self.answers_path), []
        for row in raw if isinstance(raw, list) else []:
            try:
                kept.append(_Kept.model_validate(row))
            except ValidationError:
                continue
        return kept

    def _card_path(self, key: str) -> Path:
        # The ID comes from a file in Git: as a file name it may not leave the folder.
        return self.cards_folder / (re.sub(r"[^\w-]", "_", self.sources[key])[:80] + ".json")

    def card(self, key: str) -> Card | None:
        """The summary of one paper; NotebookLM is asked the first time. None without a source."""
        source_id = self.sources.get(key)
        if not source_id:
            return None
        path = self._card_path(key)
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

    def about(self, keys: list[str], seconds: float = ABOUT_SECONDS) -> dict[str, str]:
        """One line on what each paper is about, so that nobody has to ask that first. Cards that
        are not here yet are fetched in the background, and the next call has them."""
        if not keys or (size := min(_ABOUT, _ABOUT_ALL // len(keys))) < _ABOUT // 2:
            return {}
        new = [key for key in keys if key in self.sources and not self._card_path(key).is_file()]
        if new:
            JOBS.start(self.store.root, "cards", lambda stop: self._fetch_cards(new, stop))
            JOBS.wait(self.store.root, "cards", seconds)
        lines = {}
        for key in keys:
            card = _load(self._card_path(key)) if key in self.sources else None
            text = str(card.get("summary") or "") if isinstance(card, dict) else ""
            if text := text or "".join(words for _, words in self._abstract(key, size * 2)):
                lines[key] = textwrap.shorten(text, size, placeholder=" ...")
        return lines

    def _fetch_cards(self, keys: list[str], stop: Callable[[], bool]) -> Iterator[Step]:
        for _ in at_once(self.card, keys, stop):
            yield Step(status="asked")

    # -- what is on this computer ----------------------------------------------------------------

    def _abstract(self, key: str, budget: int) -> list[tuple[int, str]]:
        known, fields = self.knowledge.get(key, {}), self.entries[key].fields
        text = known.get("abstract") or fields.get("abstract") or known.get("tldr") or ""
        return [(0, str(text).strip()[:budget])] if str(text).strip() else []

    def _quote(self, result: RefAnswer, key: str, found: list[tuple[int, str]]) -> None:
        if not found:
            result.missing[key] = self._why_nothing(key, bool(result.degraded))
            return
        result.passages += [Passage(citekey=key, page=page, text=text) for page, text in found]
        result.backend = result.backend or "pdf"

    def _why_nothing(self, key: str, degraded: bool) -> str:
        if self.pages(key) or (key in self.sources and not degraded):
            return "The paper has no passage with these words. Try the words it uses."
        if key in self.sources:
            return "In NotebookLM, but its PDF is not on this computer."
        return _ask_for(self.entries[key])


def at_once(
    work: Callable[[_Item], _Result], items: list[_Item], stop: Callable[[], bool]
) -> Iterator[_Result]:
    """Ask several questions side by side; NotebookLM keeps their answers and sources apart."""
    with ThreadPoolExecutor(AT_ONCE) as pool:
        for i in range(0, len(items), AT_ONCE):
            if stop():
                return
            yield from pool.map(work, items[i : i + AT_ONCE])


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


def _opening(pages: list[str]) -> list[tuple[int, str]]:
    """The first lines of the abstract, which may come after a cover sheet."""
    for number, page in enumerate(pages[:3], 1):
        if start := re.search("abstract", page, re.IGNORECASE):
            return [(number, "\n".join(_lines(page[start.start() :]))[: _CHUNK * 2])]
    text = "\n".join(_lines("".join(pages[:1])))[: _CHUNK * 2]
    return [(1, text)] if text else []


def passages(
    pages: list[str], question: str, budget: int, size: int = _CHUNK
) -> list[tuple[int, str]]:
    """The passages that share the rarest words with the question, in reading order."""
    windows = [
        (page, first, last, text)
        for page, content in enumerate(pages, 1)
        for first, last, text in _windows(_lines(content), size)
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
        if not overlaps and len(chosen) < max(1, budget // size):
            chosen.append(windows[i])
    return [(page, text) for page, *_, text in sorted(chosen)]


def _is_among(passage: Passage, others: list[Passage]) -> bool:
    words = _plain(passage.text)
    return any(p.citekey == passage.citekey and words in _plain(p.text) for p in others)


def closest_words(text: str, words: str, size: int = _EVIDENCE) -> str:
    """The lines of a longer quote that are closest to a statement."""
    lines = "\n".join(textwrap.wrap(text, size // 2))
    near = passages([lines], words, size, size)
    return near[0][1] if near else lines[:size]


def statements(answer: str, cited: dict[int, tuple[str, str]]) -> list[tuple[str, str, str]]:
    """(statement, paper, quoted words) behind every `[1]` of an answer, numbers first."""
    found, last = [], 0
    for match in _MARKERS_RE.finditer(answer):
        statement = answer[last : match.start()].rsplit("\n", 1)[-1]
        last = match.end()
        found += [(statement, *cited[n]) for n in _marked(match.group(1), cited)]
    return sorted(found, key=lambda item: not numbers(item[0]))


def _windows(lines: list[str], size: int) -> list[tuple[int, int, str]]:
    """Pieces of about `size` characters with their first and last line. Each overlaps half of
    the one before: a sentence that one piece cuts is whole in the other."""
    found, first = [], 0
    while first < len(lines):
        last, text = first, lines[first]
        while last + 1 < len(lines) and len(text) + len(lines[last + 1]) < size:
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


def _cited(references: list[Any], by_id: dict[str, str]) -> dict[int, tuple[str, str]]:
    """What each number of an answer points to: the citation key and the source's words."""
    found: dict[int, tuple[str, str]] = {}
    for item in references:
        key = by_id.get(str(item.get("source_id"))) if isinstance(item, dict) else None
        if key and str(item.get("citation_number", "")).isdecimal():
            found[int(item["citation_number"])] = key, str(item.get("cited_text") or "")
    return found


def _marked(marker: str, cited: dict[int, Any]) -> list[int]:
    """The numbers of `1, 2` or `2-4` that point to a paper."""
    ends = [[int(end) for end in re.split(r"[–-]", part)] for part in marker.split(",")]
    return [n for first, *rest in ends for n in cited if first <= n <= [first, *rest][-1]]


def _name_papers(answer: str, cited: dict[int, tuple[str, str]]) -> str:
    """Turn NotebookLM's `[1, 2]` into the citation keys of those papers."""

    def _keys(match: re.Match[str]) -> str:
        keys = dict.fromkeys(cited[n][0] for n in _marked(match.group(1), cited))
        return f" [{', '.join(keys)}]" if keys else match.group(0)

    return _MARKERS_RE.sub(_keys, answer)


def _with_keys(text: str, new: dict[str, str], count: int = 0) -> str:
    """Give the papers named in `[key, key]` the keys they have now."""

    def _keys(match: re.Match[str]) -> str:
        return f"[{', '.join(new.get(key, key) for key in match.group(1).split(', '))}]"

    return re.sub(r"\[([^\[\]]+)\]", _keys, text, count=count)


def _load(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(data, indent=1, ensure_ascii=False) + "\n")
