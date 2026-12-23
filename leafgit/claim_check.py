"""Whether the papers say what the text claims of them (`ref_check`).

However an agent wrote a paragraph, this reads the result: every sentence that cites a paper is
put to NotebookLM, which answers with a verdict and the paper's words, and LeafGit then checks
those words and the sentence's numbers against the paper's text. Measured with
`tests/qa/claims/`: every wrong sentence found, at most 3% of the right ones questioned.

Verdicts are kept in `.paper_materials/claim_checks/`, one file for each source, so that only a
changed sentence is asked about again. Accepting a sentence that a paper does not support is the
author's: the Web UI or a terminal, no MCP tool. A verdict file that an agent wrote by itself
during a chat turn is put back (`is_ours`, `chat_changes.record`).
"""

from __future__ import annotations

import hashlib
import re
import subprocess
from collections.abc import Callable, Iterable, Iterator
from functools import partial
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from leafgit.bib_manager import _tex_files
from leafgit.claims import OWN_RE, Claim, claims_in, copied_from, is_quote_of, numbers
from leafgit.event_bus import FileLock
from leafgit.latex_tools import source_files
from leafgit.materials import MATERIALS_DIR_NAME
from leafgit.notebooklm_bridge import (
    ASK_BYTES,
    NotebookLMBridge,
    NotebookLMError,
    QuestionTooLong,
)
from leafgit.overleaf_wrapper import IGNORED_DIRS
from leafgit.ref_query import RefQuery, _load, _write, at_once, passages
from leafgit.ref_sync import JOBS, Step, _workspace
from leafgit.refs import RefStore, _now

VERDICTS_DIR = f"{MATERIALS_DIR_NAME}/claim_checks/"
_WRITTEN = ".leafgit/claim_checks.json"  # what LeafGit wrote there: file name -> sha256
GATE_SECONDS = 10  # the other tools of the paper wait meanwhile
CHECK_SECONDS = 40  # as for the cards: an agent's client gives up after about a minute
MAX_KEPT = 500  # verdicts for one source
MAX_PROBLEMS = 15  # told to an agent at once
MAX_UNCITED = 5
_ASIDE = "w"  # ends the ID of a sentence of which only the wording is looked at
_PAIRS = 20  # citations in one question
_SOURCES = 12
_CONTEXT = 250
_QUESTION = """\
Check statements against the selected sources. A name in brackets, such as [smith2020], is the \
source that a statement cites. Judge each statement only for the source named before it, and only \
by what that source says: not by your general knowledge, nor by earlier questions. If the \
statement cites several sources, judge only the part that it attributes to this source.
What a statement tells of its writers' own work ("we", "our model", "the proposed method") is \
not about the source: leave that part out. Words in parentheses at the start of a statement are \
only its context: judge what comes after them.
Verdicts:
SUPPORTED: the source states every part of it, every number, and what the number refers to.
GENERAL: it claims no specific fact, number, comparison or result of the source; it only names a \
topic, a method or a common background, and the source is about that.
PARTLY: true only in part, or stronger or broader than what the source says.
CONTRADICTED: the source says otherwise.
NOT FOUND: the source says nothing about it, or is about something else.
Reply with exactly one line for each statement and nothing else:
number | verdict | words of the source that decide it, copied exactly, with the numbers, at most \
40 words | what is wrong, at most 12 words

"""
_LINE_RE = re.compile(
    r"^\W*(\d+)\W*\|\W*(SUPPORTED|GENERAL|PARTLY|CONTRADICTED|NOT FOUND)\W*\|(.*)$",
    re.IGNORECASE | re.MULTILINE,
)
_SAID: dict[str, Verdict] = {
    "SUPPORTED": "ok",
    "GENERAL": "ok",
    "PARTLY": "overstated",
    "CONTRADICTED": "contradicted",
    "NOT FOUND": "not_found",
}
Verdict = Literal[
    "ok",
    "overstated",
    "contradicted",
    "not_found",
    "unproven",
    "copied",
    "uncited",
    "unchecked",
    "new",
]
# "copied": true, but in the paper's words instead of the writers' own.
# "uncited": a number without a citation, after a paper that does not have it: perhaps the writers'
# own. "unchecked": it cannot be asked (no source). "new": it was not asked yet.
_COPIED = "These are the paper's words. Write what it found in your own, and keep the citation."
WRONG: tuple[Verdict, ...] = ("overstated", "contradicted", "not_found", "unproven", "copied")


class Kept(BaseModel):
    """What was found out about one sentence and one source."""

    text: str
    verdict: Verdict
    quote: str = ""
    page: int = 0
    note: str = ""
    closest: str = ""  # another paper of the .bib that is about this
    accepted: str = ""  # why the author keeps the sentence all the same
    checked_at: str = Field(default_factory=_now)


class Finding(Kept):
    """A verdict with its place in the paper."""

    id: str  # `<citekey>:<sentence>`, for accepting it
    citekey: str
    file: str = ""
    line: int = 0
    after: str = ""  # see `Claim`
    aside: bool = False

    @property
    def place(self) -> str:
        return f"{self.file or 'text'}:{self.line} [{self.citekey}]"

    @property
    def blocks(self) -> bool:
        return self.verdict in WRONG and not self.accepted

    def compact(self) -> dict[str, Any]:
        """What an agent needs to correct the sentence."""
        short = self.model_copy(update={"text": self.text[:300], "quote": self.quote[:300]})
        return short.model_dump(
            exclude_defaults=True, exclude={"id", "checked_at", "after", "aside"}
        )


class Report(BaseModel):
    """The state of all sentences that were looked at."""

    ok: int = 0
    accepted: int = 0
    findings: list[Finding] = Field(default_factory=list)  # wrong, unchecked and new ones
    degraded: str = ""  # why NotebookLM did not answer

    @property
    def pending(self) -> int:
        """How many sentences were not looked at yet."""
        return len({(f.file, f.line, f.text) for f in self.findings if f.verdict == "new"})

    @property
    def wrong(self) -> list[Finding]:
        return [finding for finding in self.findings if finding.blocks]

    def compact(self) -> dict[str, Any]:
        """What an agent needs: the sentences to correct, and how much is not known yet."""
        wrong, unchecked = self.wrong, [f for f in self.findings if f.verdict == "unchecked"]
        found: dict[str, Any] = {
            "ok": self.ok,
            "accepted": self.accepted,
            "problems": [finding.compact() for finding in wrong[:MAX_PROBLEMS]],
            "more_problems": max(0, len(wrong) - MAX_PROBLEMS),
            "uncited": [f.compact() for f in self.findings if f.verdict == "uncited"][:MAX_UNCITED],
            "pending": self.pending,  # call again
            "unchecked": {finding.citekey: finding.note for finding in unchecked},
            "degraded": self.degraded,
        }
        return {name: value for name, value in found.items() if value or name == "ok"}


def _sentence_id(text: str, key: str) -> str:
    """The same for a sentence as long as its words, and where it cites this paper, stay."""

    def _mark(match: re.Match[str]) -> str:
        return "[*]" if key in match.group(1).split(", ") else "[]"

    same = " ".join(re.sub(r"\[([^\[\]]*)\]", _mark, text).casefold().split())
    return hashlib.sha256(same.encode()).hexdigest()[:12]


class ClaimCheck:
    """Check the citing sentences of one paper (or of a draft that is not in a file yet)."""

    def __init__(self, repo: Path, bib_path: Path, main_tex: str = "main.tex") -> None:
        self.query = RefQuery(repo, bib_path)
        self.main_tex = main_tex
        self.root = _workspace(bib_path)
        self.folder = self.query.store.root / VERDICTS_DIR
        self._texts: dict[str, str] = {}

    def claims(self, files: Iterable[str] = ()) -> list[Claim]:
        """The citing sentences of these .tex files, or of the paper (every file, when its main
        file is not there)."""
        names = list(files) or source_files(self.root, self.main_tex)
        paths = [(self.root / name).resolve() for name in names] or _tex_files(self.root)
        found = []
        for path in paths:
            if not path.is_relative_to(self.root) or path.suffix != ".tex" or not path.is_file():
                raise ValueError(f"Not a .tex file of the paper: {path.name}")
            text = path.read_text(encoding="utf-8", errors="replace")
            found += claims_in(text, path.relative_to(self.root).as_posix())
        return found

    # -- what is known ---------------------------------------------------------------------------

    def _path(self, source_id: str) -> Path:
        # The ID comes from a file in Git: as a file name it may not leave the folder.
        return self.folder / (re.sub(r"[^\w-]", "_", source_id)[:80] + ".json")

    def _kept(self, source_id: str) -> dict[str, Kept]:
        raw, kept = _load(self._path(source_id)), {}
        for ident, row in (raw if isinstance(raw, dict) else {}).items():
            try:
                kept[str(ident)] = Kept.model_validate(row)
            except ValidationError:
                continue
        return kept

    def _keep(self, source_id: str, rows: dict[str, Kept]) -> None:
        root, path = self.query.store.root, self._path(source_id)
        with FileLock(root / ".leafgit" / "claim_checks.lock"):
            known = {i: row for i, row in self._kept(source_id).items() if i not in rows} | rows
            # Those about the wording alone are many, and must not push out the others.
            asides = [i for i in known if i.endswith(_ASIDE)][:-MAX_KEPT]
            others = [i for i in known if not i.endswith(_ASIDE)][:-MAX_KEPT]
            data = {i: r.model_dump() for i, r in known.items() if i not in {*asides, *others}}
            _write(path, data)
            _write(root / _WRITTEN, _written(root) | {path.name: _sha(path.read_bytes())})

    def report(self, claims: list[Claim]) -> Report:
        """What is known about these sentences, without asking anyone."""
        report, kept = Report(), dict[str, dict[str, Kept]]()
        for claim in claims:
            for key in claim.keys:
                ident, source_id = _sentence_id(claim.text, key), self.query.sources.get(key, "")
                ident += _ASIDE * claim.aside
                known = Kept(text=claim.text, verdict="new")
                if key not in self.query.entries:
                    known = known.model_copy(
                        update={"verdict": "unchecked", "note": "This key is not in the .bib."}
                    )
                elif not source_id:
                    why = "The paper is not in NotebookLM."
                    known = known.model_copy(update={"verdict": "unchecked", "note": why})
                else:
                    if source_id not in kept:
                        kept[source_id] = self._kept(source_id)
                    known = kept[source_id].get(ident, known)
                if claim.aside and known.verdict in ("ok", "unchecked"):
                    continue  # it claims nothing that could be counted
                if known.verdict == "ok":
                    report.ok += 1
                    continue
                report.accepted += bool(known.accepted)
                data: dict[str, Any] = {**known.model_dump(), "text": claim.text}
                data |= {"id": f"{key}:{ident}", "citekey": key}
                data |= {"file": claim.file, "line": claim.line, "after": claim.after}
                data["aside"] = claim.aside
                report.findings.append(Finding(**data))
        return report

    # -- asking ----------------------------------------------------------------------------------

    def check(self, claims: list[Claim], seconds: float = CHECK_SECONDS) -> Report:
        """Ask about what is new, in the background, and report after at most `seconds`."""
        if self.report(claims).pending:
            root = self.query.store.root
            JOBS.start(root, "check", lambda stop: self.checking(claims, stop))
            degraded = JOBS.wait(root, "check", seconds)
            return self.report(claims).model_copy(update={"degraded": degraded})
        return self.report(claims)

    def checking(
        self, claims: list[Claim], stop: Callable[[], bool] = lambda: False
    ) -> Iterator[Step]:
        """Ask NotebookLM about every new sentence, several papers in one question."""
        new = [f for f in self.report(claims).findings if f.verdict == "new"]
        new = sorted({f.id: f for f in new}.values(), key=lambda f: f.citekey)
        try:
            asides, new = [f for f in new if f.aside], [f for f in new if not f.aside]
            for last in (False, True):  # what an answer left out is asked about once more
                parts, new = _parts(new), []
                asked = at_once(partial(self._ask, last=last), parts, stop)
                for part, unanswered in zip(parts, asked, strict=False):  # shorter when stopped
                    new += unanswered
                    for key in dict.fromkeys(f.citekey for f in part):
                        yield Step(citekey=key, status="checked")
            for key in dict.fromkeys(f.citekey for f in asides):
                if stop():
                    return
                rows = {
                    f.id.rpartition(":")[2]: self._wording(f) for f in asides if f.citekey == key
                }
                self._keep(self.query.sources[key], rows)
        except NotebookLMError as exc:
            yield Step(status="failed", detail=str(exc)[:300])

    def _ask(self, part: list[Finding], last: bool) -> list[Finding]:
        """Ask about some sentences and keep the verdicts. Returns those that got none."""
        keys = list(dict.fromkeys(f.citekey for f in part))
        lines = [f"{i}. [{f.citekey}] {_in_context(f)}" for i, f in enumerate(part, 1)]
        ids = [self.query.sources[key] for key in keys]
        try:
            answer, _ = self.query.bridge.ask_sources(_QUESTION + "\n".join(lines), ids)
        except QuestionTooLong:
            if half := len(part) // 2:
                return self._ask(part[:half], last) + self._ask(part[half:], last)
            answer, last = "", True  # a single sentence: no use in asking again
        said = {int(m.group(1)): (m.group(2), m.group(3)) for m in _LINE_RE.finditer(answer)}
        if not said and not last:
            raise NotebookLMError("NotebookLM gave no verdict. Check again later.")
        rows: dict[str, dict[str, Kept]] = {key: {} for key in keys}
        unanswered = []
        for i, finding in enumerate(part, 1):
            if i in said:
                verdict, rest = said[i]
                quote, _, note = rest.strip().strip("|").rpartition("|")
                kept = self._judge(finding, _SAID[verdict.upper()], _clean(quote), _clean(note))
                kept = self._worded(finding, kept)
            elif last:
                note = "NotebookLM gave no verdict on this sentence. Make it simpler."
                kept = Kept(text=finding.text, verdict="unproven", note=note)
            else:
                unanswered.append(finding)
                continue
            rows[finding.citekey][finding.id.rpartition(":")[2]] = kept
        for key, found in rows.items():
            self._keep(self.query.sources[key], found)
        return unanswered

    def _judge(self, finding: Finding, verdict: Verdict, quote: str, note: str) -> Kept:
        """NotebookLM's verdict, held against the text of the paper."""
        key, known = finding.citekey, Kept(text=finding.text, verdict=verdict)
        if verdict != "ok":
            known.quote, known.note = quote, note
            if verdict == "not_found" and finding.after:
                known.verdict = "uncited"
            elif verdict == "not_found":
                known.closest = self._closest_paper(finding.text, key)
            return known
        if not (text := self._text(key)):
            return known  # nothing to hold it against
        if quote and not is_quote_of(quote, text):
            known.verdict, known.quote = "unproven", quote
            known.note = "NotebookLM agrees, but its quote is not in the paper."
            return known
        known.quote = quote
        if finding.text.count("[") > 1 or OWN_RE.search(finding.text):
            return known  # which numbers are this paper's is not certain
        claimed = numbers(finding.text)
        if absent := sorted(claimed - numbers(text, everywhere=True)):
            known.verdict = "unproven"
            known.note = f"The paper does not contain {', '.join(absent)}."
        elif claimed - numbers(quote, everywhere=True):
            for page, near in passages(self.query.pages(key), finding.text, 1500):
                if claimed <= numbers(near, everywhere=True):
                    known.page, known.quote = page, near
        return known

    def _worded(self, finding: Finding, known: Kept) -> Kept:
        """A sentence that is right has to be in the writers' own words, too."""
        key = finding.citekey
        title = re.escape(re.sub(r"[{}]", "", self.query.entries[key].title))
        text = re.sub(title, "“”", finding.text, flags=re.IGNORECASE) if title else finding.text
        if known.verdict == "ok" and (same := copied_from(text, self._text(key))):
            known.verdict, known.quote = "copied", same
            known.note = _COPIED
            pages = self.query.pages(key)
            known.page = next((n for n, page in enumerate(pages, 1) if is_quote_of(same, page)), 0)
        return known

    def _wording(self, finding: Finding) -> Kept:
        kept = self._worded(finding, Kept(text=finding.text, verdict="ok"))
        return kept if kept.verdict == "copied" else Kept(text="", verdict="ok")

    def _text(self, key: str) -> str:
        """All words of a paper: of its PDF, or as NotebookLM reads it."""
        if key not in self._texts:
            text = "\n".join(self.query.pages(key))
            if not text.strip():
                text = self.query.bridge.source_text(self.query.sources[key])
            self._texts[key] = text
        return self._texts[key]

    def _closest_paper(self, text: str, key: str) -> str:
        """Another paper of the .bib that is about this: the wrong key may have been cited."""
        named = {source: k for k, source in self.query.sources.items() if k != key}
        words = re.sub(r"\[[^\[\]]*\]", "", text)
        for row in self.query.bridge.search_passages(words, limit=12):
            if other := named.get(str(row.get("source_id"))):
                return other
        return ""

    # -- the author's word -----------------------------------------------------------------------

    def known(self, ident: str) -> Kept:
        """The verdict under an ID of a finding, when there is something to accept."""
        key, _, sentence = ident.rpartition(":")
        source_id = self.query.sources.get(key, "")
        kept = self._kept(source_id).get(sentence) if source_id else None
        if kept is None or kept.verdict not in WRONG:
            raise ValueError(f"There is nothing to accept under '{ident}'.")
        return kept

    def accept(self, ident: str, reason: str) -> Kept:
        """Keep a sentence that its paper does not support; without a reason, no longer. Only
        the author does this."""
        kept = self.known(ident)
        kept.accepted = " ".join(reason.split())[:300]
        key, _, sentence = ident.rpartition(":")
        self._keep(self.query.sources[key], {sentence: kept})
        return kept


def _sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _written(root: Path) -> dict[str, str]:
    raw = _load(root / _WRITTEN)
    return raw if isinstance(raw, dict) else {}


def is_ours(repo: Path, name: str, content: bytes) -> bool:
    """Whether LeafGit wrote this verdict file, or it is the committed one (from another
    computer). With one of its own an agent would accept its own sentences."""
    if _written(RefStore(repo).root).get(Path(name).name) == _sha(content):
        return True
    shown = subprocess.run(
        ["git", "show", f"HEAD:{name}"], cwd=repo, capture_output=True, check=False
    )
    return shown.returncode == 0 and shown.stdout == content


def literature_gate(
    repo: Path, root: Path, main_tex: str = "main.tex", seconds: float = GATE_SECONDS
) -> str:
    """Let PaperOrchestra leave the Literature step only when the papers support its sentences.

    Raises ValueError with what is open. Returns what could not be checked, a note for the agent:
    a NotebookLM that does not answer, or a paper without a notebook, stops nothing.
    """
    if not NotebookLMBridge(repo).status()["bound"]:
        return ""
    failed, pending = JOBS.wait(RefStore(repo).root, "check", 0), 0  # of the check before this one
    for bib in sorted(root.rglob("*.bib")):
        if set(bib.relative_to(root).parts) & IGNORED_DIRS:
            continue
        check = ClaimCheck(repo, bib, main_tex)
        claims = [c for c in check.claims() if check.query.entries.keys() & set(c.keys)]
        report = check.check(claims, seconds)
        if report.wrong:
            raise ValueError(
                f"The Literature step is not done: papers do not support {len(report.wrong)} "
                "sentence(s), or the text copies their words. Correct them and run "
                "`ref_check()` again. Only the author can accept one as it is, in the "
                "References tab or with `lgit ref accept`.\n"
                + "\n".join(
                    f"- {f.place}: {f.verdict}. {f.note}" for f in report.wrong[:MAX_PROBLEMS]
                )
            )
        failed = report.degraded or failed
        pending += report.pending
    if pending and not failed:
        raise ValueError(
            f"{pending} sentence(s) are still being checked against their papers. Run "
            "`ref_check()` until nothing is pending, then ask again."
        )
    return f"\n\n{pending} sentence(s) could not be checked: {failed}" if pending else ""


def _parts(findings: list[Finding]) -> list[list[Finding]]:
    """What goes into one question: at most `_PAIRS` citations of `_SOURCES` papers, and no more
    than NotebookLM takes."""
    parts: list[list[Finding]] = []
    room = 0
    for finding in findings:
        keys = {f.citekey for f in parts[-1]} if parts else set[str]()
        size = len(f"20. [{finding.citekey}] {_in_context(finding)}\n".encode())
        full = not parts or len(parts[-1]) == _PAIRS or size > room
        if full or len(keys | {finding.citekey}) > _SOURCES:
            parts.append([])
            room = ASK_BYTES - len(_QUESTION.encode())
        parts[-1].append(finding)
        room -= size
    return parts


def _in_context(finding: Finding) -> str:
    """A sentence, after the words that say what its "it" is."""
    if not (before := finding.after):
        return finding.text
    if len(before) > 2 * _CONTEXT:
        before = f"{before[:_CONTEXT]} ... {before[-_CONTEXT:]}"
    return f'(It follows on "{before}") {finding.text}'


def _clean(text: str) -> str:
    """A field of an answer without its quotation marks; "none" is empty."""
    text = re.sub(r"\s*\[\d+(?:\s*[,–-]\s*\d+)*\]", "", text).strip().strip("*\"“”' ")
    return "" if text.casefold().strip(".") in ("none", "n/a", "-") else text[:500]
