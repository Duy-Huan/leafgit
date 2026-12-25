"""Cut a file of reviews into the comments of each reviewer, word for word.

Only the form is read here: headings, numbers, bullets and paragraphs. What a comment asks for is
the agent's to understand and the author's to decide. No word of a review may get lost, so what
is no comment (a greeting, a summary, praise) is kept as a remark.
"""

from __future__ import annotations

import re
from itertools import takewhile

from pydantic import BaseModel

# "Reviewer 2", "## Referee #1", "**Associate Editor**", "Comments from Reviewer 3:"
_WHO_RE = re.compile(
    r"^\W{0,4}(?:(?:comments?|report|review)\s+(?:of|from|by)\s+)?(?:the\s+)?"
    r"(?:(?P<reviewer>reviewer|referee|phản biện)\s*[#:.]?\s*(?P<number>\d+|[A-D])\b"
    r"|(?P<editor>(?:associate |handling |area |guest )?editor|area chair|meta-?review(?:er)?))"
    r"(?P<rest>[^\n]{0,60})$",
    re.IGNORECASE,
)
# "Reviewer #1: This paper proposes ...": the name and the review on one line.
_SAYS_RE = re.compile(
    r"^\W{0,4}(?:reviewer|referee|phản biện)\s*#?\s*(?P<number>\d+|[A-D])\s*:\W{0,4}\s"
    r"(?P<text>\s*\S.*)$",
    re.IGNORECASE,
)
_ITEM_RE = re.compile(
    r"^(?P<indent>\s*)(?P<mark>(?:\(?\d{1,3}[.)]|[a-zA-Z]\d{1,2}[.:)]|[-*+•])\s+"
    r"|(?:comment|weakness|question|point|concern|issue|nhận xét|câu hỏi)\s*#?\d*\s*[:.]\s*)"
    r"(?P<text>\S.*)$",
    re.IGNORECASE,
)
_HEADING_RE = re.compile(r"^\s*(?:#{1,6}\s+(?P<md>.+?)\s*#*|\*\*(?P<bold>[^*]+)\*\*:?)\s*$")
_LABEL_RE = re.compile(
    r"^(?:minor|major|typos?|weakness(?:es)?|questions?|specific|detailed|other)\b[^.\n]{0,30}:",
    re.IGNORECASE,
)
# Sections that say what is good or what the paper is about.
_REMARKS_RE = re.compile(
    r"\b(?:strengths?|summary|recommendation|overall (?:score|rating)|confidence|ưu điểm)\b",
    re.IGNORECASE,
)
_ASKS_RE = re.compile(
    r"\b(?:weakness|question|comment|concern|issue|minor|major|typo|detail|nhận xét|câu hỏi)",
    re.IGNORECASE,
)
_SIGNATURE_RE = re.compile(r"\b(?:dear|sincerely|regards|thank you)\b", re.IGNORECASE)
_LEAST = 8  # letters of a comment


class Comment(BaseModel):
    """One piece of a review. `severity` only where the review itself says it."""

    reviewer: str
    text: str
    severity: str = ""
    remark: bool = False


def _severity(text: str) -> str:
    found = re.match(r"\W*(major|minor|typos?)\b", text, re.IGNORECASE)
    if not found:
        return ""
    return "Major" if found.group(1).lower() == "major" else "Minor"


def _who(line: str) -> str:
    """The short name of the reviewer whose part starts with this line; else empty."""
    found = _WHO_RE.match(line)
    # "Reviewer 2 is right about ..." is a sentence, and so is a signature without a mark.
    if not found or re.search(r"[a-zà-ỹ]{3,}\s+[a-zà-ỹ]{2,}", found.group("rest"), re.IGNORECASE):
        return ""
    if found.group("reviewer"):
        return f"R{found.group('number').upper()}"
    return "AE" if _HEADING_RE.match(line) or line.rstrip().endswith(":") else ""


def _blocks(lines: list[str]) -> list[tuple[str, str]]:
    """("head" | "item" | "text", words) of one reviewer's part."""
    found: list[tuple[str, str]] = []
    kind, words = "", list[str]()
    blank = numbered = False

    def close() -> None:
        if text := "\n".join(words).strip():
            found.append((kind, text))
        words.clear()

    for line in lines:
        if not line.strip():
            blank = True
            words.append("")
            continue
        heading, item = _HEADING_RE.match(line), _ITEM_RE.match(line)
        if heading:
            close()
            kind, numbered = "head", False
            words.append(heading.group("md") or heading.group("bold"))
            close()
        elif item and not (
            # A bullet inside a numbered comment, or anything that is indented under an item.
            kind == "item"
            and (numbered and not blank and item["mark"][0] in "-*+•")
            or (kind == "item" and len(item["indent"]) >= 2)
        ):
            close()
            kind, numbered = "item", item["mark"][0] not in "-*+•"
            words.append(item["text"] if item["mark"].strip()[-1] in ".)-*+•" else line.strip())
        elif blank and not (kind == "item" and line[:1].isspace()):
            close()
            kind, numbered = "text", False
            words.append(line.strip())
        else:
            kind = kind if kind and kind != "head" else "text"
            words.append(line.strip())
        blank = False
    close()
    return found


def split_review(raw: str, name: str) -> list[Comment]:
    """The comments and remarks of a file, in its order. `name` stands for a single reviewer."""
    parts: list[tuple[str, list[str]]] = [("", [])]
    for line in raw.replace("\r\n", "\n").split("\n"):
        if who := _who(line):
            parts.append((who, []))
        elif said := _SAYS_RE.match(line):
            parts.append((f"R{said['number'].upper()}", [said["text"].strip()]))
        else:
            parts[-1][1].append(line)
    several = len({who for who, _ in parts if who}) > 1
    found = []
    for who, lines in parts:
        reviewer = who if who and several else ("AE" if several else name)
        blocks = _blocks(lines)
        listed = any(kind == "item" for kind, _ in blocks)
        severity, remarks, asks = "", False, False
        for at, (kind, text) in enumerate(blocks):
            if kind == "head":
                severity, remarks = _severity(text), bool(_REMARKS_RE.search(text))
                below = [k for k, _ in takewhile(lambda b: b[0] != "head", blocks[at + 1 :])]
                asks = bool(_ASKS_RE.search(text)) and "item" not in below
                continue
            label = _LABEL_RE.match(text)
            comment = kind == "item" or bool(label) or asks or not listed
            asked = text.endswith("?") or bool(_severity(text))
            short = several and len(text) < 40 and not asked  # "The Associate Editor"
            if not listed and (short or _SIGNATURE_RE.search(text[:40])):
                comment = False
            if sum(char.isalnum() for char in text) < _LEAST:
                comment = False
            if kind == "text" and label and label.group() == text:  # a heading of its own
                severity, remarks = _severity(text), False
                continue
            found.append(
                Comment(
                    reviewer=reviewer,
                    text=text,
                    severity=_severity(text) or severity,
                    remark=remarks or not comment,
                )
            )
    return found


def same_words(parts: list[str], whole: str) -> bool:
    """Whether the parts are the whole again, whatever its spaces and line breaks."""
    return "".join("".join(parts).split()) == "".join(whole.split())
