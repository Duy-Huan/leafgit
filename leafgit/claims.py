"""The sentences of a paper that cite something, and what a source's text proves about them.

`claim_check.py` asks NotebookLM whether a paper says what a sentence claims. What is here only
reads: it finds the sentences, and it checks NotebookLM's answer against the words of the paper.
Tables are left out: a number in a cell says nothing without its headings.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from difflib import SequenceMatcher
from functools import lru_cache
from itertools import pairwise

from pydantic import BaseModel

from leafgit.bib_manager import cite_groups
from leafgit.latex_lint import _blank, _code_only

MAX_CLAIM = 700  # characters of one sentence
_NOT_PROSE_RE = re.compile(
    r"\\begin\{((?:tabular[xy]?|longtable|tabulary|tblr|array|equation|align|gather|multline|"
    r"eqnarray|tikzpicture|algorithmic|thebibliography)\*?)\}.*?\\end\{\1\}|\\nocite\{[^{}]*\}",
    re.S,
)
# Where a sentence cannot go on: a new paragraph, heading, item, caption or environment.
_BREAK_RE = re.compile(
    r"\n[ \t]*\n\s*"
    r"|\\(?:chapter|(?:sub)*section|(?:sub)?paragraph)\*?(?:\[[^\]]*\])?\{[^{}]*\}"
    r"|\\(?:begin|end)\{[^{}]*\}(?:\[[^\]]*\])?"
    r"|\\item\b(?:\[[^\]]*\])?|\\caption\*?(?:\[[^\]]*\])?(?=\{)"
)
_CITED = "\ue000"  # stands for the characters of a citation while sentences are looked for
# "...of 28.4.~\\cite{x} Next": a citation tied to the full stop belongs to that sentence.
_STOP_RE = re.compile(rf"[.!?][)\]'’”}}]*(?:~{_CITED}+)?\s+(?=[\\({{\[“`\"$]*(?:[^\W_]|{_CITED}))")
_SHORT_RE = re.compile(
    r"(?:\b(?:et al|e\.g|i\.e|cf|vs|figs?|eqs?|secs?|refs?|no|dr|resp|approx|ca)|\b[^\W\d_])\.$",
    re.IGNORECASE,
)
_DROP_RE = re.compile(
    r"\\(?:label|ref|eqref|autoref|[cC]ref|pageref|index|[vh]space|includegraphics)\*?"
    r"(?:\[[^\]]*\])?\{[^{}]*\}|\\href\{[^{}]*\}"
)
_SIGNS = {"\\\\": " ", "\\,": " ", "\\ ": " "}
_SIGNS |= {"\\times": "×", "\\pm": "±", "\\approx": "≈", "\\sim": "~"}
_THOUSANDS_RE = re.compile(r"(?<![\d.,])[1-9]\d{0,2}(?:[ ,]\d{3})+(?!\d)")  # after NFKC
# Not the 5 of "LeNet-5", the 1.1 of "v1.1" or the 8 of "10-8".
_NUMBER_RE = re.compile(r"(?<![\w.,/–-])\d+(?:[.,]\d+)?")
_ANY_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)?")
_WORDS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
_MARK_RE = re.compile(r"\[\d+(?:\s*[,;–-]\s*\d+)*\]")
# A sentence about the writers' own work: its numbers are not those of a cited paper.
OWN_RE = re.compile(
    r"\b(?:we|our|ours|proposed|this (?:paper|work|study|thesis))\b"
    r"|chúng tôi|đề xuất|(?:bài báo|nghiên cứu|luận văn|luận án|khóa luận) này",
    re.IGNORECASE,
)
_PIECE = 12  # letters compared at a time, so that a header inside a quote does not matter
_ENOUGH = 0.6
# Whose words a sentence uses. Measured on 451 sentences that people and agents wrote about papers
# they had read: none shared more than 8 words in a row with them, or more than 64% of its words
# in the order of one passage. A copy with every fourth word changed shares 71% or more.
COPIED_RUN = 9  # words in a row
_COPIED_WORDS, _COPIED_SHARE = 14, 0.66  # of the words of a sentence that is not a short one
_STEP, _PASSAGES = 6, 12  # words that passages are apart, and how many are compared
# A quotation may begin or end in another sentence.
_QUOTED_RE = re.compile(r"``.*?(?:''|\"|$)|“.*?(?:”|$)|\".*?\"|^[^`“\"]*?(?:''|”)")


class Claim(BaseModel):
    """A sentence with `[key]` in place of its citations."""

    text: str
    keys: list[str]
    file: str = ""
    line: int = 0
    # The sentences before it, back to the citation, when it has a number but no citation itself:
    # "BERT raises the score~\\cite{devlin}. Its large version has 340M parameters."
    after: str = ""
    # It cites nothing itself and has no number to prove. Only its wording is compared, with every
    # paper that its paragraph cites.
    aside: bool = False


def claims_in(text: str, file: str = "") -> list[Claim]:
    """Every sentence of a LaTeX text that says something of a cited paper, in reading order."""
    code = _code_only(text.replace("\r\n", "\n"))
    if (start := code.find("\\begin{document}")) >= 0:
        code = _blank(code[:start]) + code[start:]
    code = _NOT_PROSE_RE.sub(lambda m: _blank(m.group(0)), code)
    groups = [group for group in cite_groups(code) if group[2]]
    found = []
    for paragraph in _sentences(code, groups):
        cited, before = list[str](), list[str]()
        near = [k for g in groups if paragraph[0][0] <= g[0] < paragraph[-1][1] for k in g[2]]
        for start, end in paragraph:
            inside = [g for g in groups if start <= g[0] < end]
            marked, at = "", start
            for first, last, keys in inside:
                marked += f"{code[at:first]} [{', '.join(keys)}]"
                at = last
            words = readable(marked + code[at:end])[:MAX_CLAIM]
            if inside:
                cited, before = list(dict.fromkeys(key for *_, keys in inside for key in keys)), []
            proves = len(cited) == 1 and numbers(words) and not OWN_RE.search(words)
            aside = not inside and not proves
            if inside or proves or (near and len(words.split()) >= COPIED_RUN):
                first_word = start + len(code[start:end]) - len(code[start:end].lstrip())
                line = code.count("\n", 0, first_word) + 1
                keys = list(dict.fromkeys(near)) if aside else cited
                claim = Claim(text=words, keys=keys, file=file, line=line, aside=aside)
                claim.after = "" if aside else " ".join(before)
                found.append(claim)
            before.append(words)
    return found


def _sentences(code: str, groups: list[tuple[int, int, list[str]]]) -> list[list[tuple[int, int]]]:
    """(start, end) of the sentences of each paragraph."""
    masked = bare = code
    for first, last, _ in groups:  # a full stop in `\\cite[p.~2]{x}` ends nothing
        masked = masked[:first] + _CITED * (last - first) + masked[last:]
        bare = bare[:first] + " " * (last - first) + bare[last:]
    paragraphs, start = [], 0
    for block in [*_BREAK_RE.finditer(masked), None]:
        stop = block.start() if block else len(masked)
        parts = []
        for m in _STOP_RE.finditer(masked, start, stop):
            if not _SHORT_RE.search(masked, start, m.start() + 1):
                parts.append((start, m.end()))
                start = m.end()
        if parts and not re.search(r"\w", readable(bare[start:stop])):
            start, _ = parts.pop()  # only a citation is left: it ends the sentence before
        paragraphs.append([*parts, (start, stop)])
        start = block.end() if block else stop
    return paragraphs


def readable(text: str) -> str:
    """LaTeX as a reader sees it, roughly: without commands, braces and references."""
    text = _DROP_RE.sub(" ", text)
    for command, sign in _SIGNS.items():
        text = text.replace(command, sign)
    text = re.sub(r"(?<!\\)\$", "", text).replace("~", " ").replace("|", "/")
    text = re.sub(r"\\[a-zA-Z@]+\*?(?:\[[^\]]*\])?", " ", text)
    text = re.sub(r"\\([%&#_${}])", r"\1", re.sub(r"(?<!\\)[{}]", "", text))
    return re.sub(r"\s+([.,;:!?)])", r"\1", " ".join(text.split()))


def numbers(text: str, *, everywhere: bool = False) -> set[str]:
    """The numbers of a text, "60 000", "60,000" and "28,4" written like "60000" and "28.4".

    Numbers inside names and years are not results, so they count only with `everywhere`. That
    is for the text of a paper, where "28 213" may also be two cells of a table.
    """
    plain = unicodedata.normalize("NFKC", text)
    joined = _THOUSANDS_RE.sub(lambda m: re.sub(r"\D", "", m.group(0)), plain)
    found = _NUMBER_RE.findall(joined)
    if everywhere:
        found = _ANY_NUMBER_RE.findall(joined) + _ANY_NUMBER_RE.findall(plain)
    values = {f"{float(number.replace(',', '.')):.10g}" for number in found}
    if everywhere:
        words = set(re.findall(r"[a-z]+", plain.casefold()))
        return values | {str(n) for n, word in enumerate(_WORDS) if word in words}
    return {value for value in values if not re.fullmatch(r"(?:19|20)\d\d", value)}


def _letters(text: str) -> str:
    text = _MARK_RE.sub("", text)  # `[13]`: NotebookLM leaves these out or numbers them anew
    return re.sub(r"[\W_]", "", unicodedata.normalize("NFKC", text).casefold())


@lru_cache(maxsize=32)
def _source_letters(source: str) -> str:
    return _letters(source)


def _run(words: list[str], there: str) -> str:
    """The longest run of these words that a source has, too."""
    longest, end = (0, 0), 0
    for start in range(len(words)):
        end = max(start, end)
        while end < len(words) and _letters("".join(words[start : end + 1])) in there:
            end += 1
        longest = max(longest, (end - start, start))
    length, start = longest
    return " ".join(words[start : start + length]) if length >= COPIED_RUN else ""


@lru_cache(maxsize=32)
def _source_words(source: str) -> tuple[list[str], list[str], dict[tuple[str, str], list[int]]]:
    """(words, their letters, where each pair of neighbours stands) of a source."""
    whole = re.sub(r"(?<=\w)-\s*\n\s*", "", _MARK_RE.sub("", source))
    words = [word for word in whole.split() if _letters(word)]
    letters = [_letters(word) for word in words]
    pairs: dict[tuple[str, str], list[int]] = {}
    for at, pair in enumerate(pairwise(letters)):
        pairs.setdefault(pair, []).append(at)
    return words, letters, pairs


def _in_common(left: list[str], right: list[str]) -> int:
    """How many words two passages share in the same order."""
    row = [0] * (len(right) + 1)
    for word in left:
        before = 0
        for at, other in enumerate(right, 1):
            before, row[at] = row[at], before + 1 if word == other else max(row[at], row[at - 1])
    return row[-1]


def _reworded(said: list[str], source: str) -> str:
    """The passage of a source that a sentence follows word by word, with a few words changed."""
    words, letters, pairs = _source_words(source)
    votes: Counter[int] = Counter()  # which passages have several of its pairs of neighbours
    for at, pair in enumerate(pairwise(said)):
        votes.update((place - at) // _STEP for place in pairs.get(pair, ()))
    for part, _ in votes.most_common(_PASSAGES):
        start = max(0, part * _STEP - _STEP)
        near = letters[start : start + len(said) + 3 * _STEP]
        if _in_common(said, near) >= _COPIED_SHARE * len(said):
            same = SequenceMatcher(None, said, near, autojunk=False).get_matching_blocks()
            last = same[-2].b + same[-2].size  # the last block of all is empty
            return " ".join(words[start + same[0].b : start + last])
    return ""


def copied_from(text: str, source: str) -> str:
    """The words of a source that a sentence takes over, as they stand or with a few of them
    changed; empty when it is written in words of its own. What stands in quotation marks is a
    quotation, and terms are no copy."""
    parts = [
        [word for word in part.split() if _letters(word)]
        for part in _QUOTED_RE.split(re.sub(r"\[[^\[\]]*\]", " ", text))
    ]
    there = _source_letters(source)
    if run := next(filter(None, (_run(words, there) for words in parts)), ""):
        return run
    said = [_letters(word) for words in parts for word in words]
    return _reworded(said, source) if len(said) >= _COPIED_WORDS else ""


def is_quote_of(quote: str, source: str) -> bool:
    """Whether these words are in the source, whatever its line breaks, hyphens and headers.
    A quote may consist of several places: "SOTA 68.0 ... GPT-3 Few-Shot 86.4"."""
    there, right, total = _letters(source), 0.0, 0
    for part in re.split(r"\.{2,}|[…|]", quote):
        wanted = _letters(part)
        pieces = [wanted[i : i + _PIECE] for i in range(0, max(1, len(wanted) - _PIECE + 1), 4)]
        right += len(wanted) * sum(piece in there for piece in pieces) / len(pieces)
        total += len(wanted)
    return right > 0 and right >= _ENOUGH * total
