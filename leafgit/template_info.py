"""What a template asks the author when a paper is created from it.

A template may have a `template.yaml` beside its sources (never copied into the paper):

    tags: [leafgit-templates]          # shown in the list of templates
    fields: [school, supervisor]       # asked in this order, besides title and authors
    authors: ieee-journal              # how authors are written where @AUTHORS@ stands
    defaults:                          # used for what the author skips, per language
      en: {school: University X, authors: [{name: First Author}]}

`@SCHOOL@` and the like in `.tex` files take the values. Everything typed is escaped, so it is
text in the paper and never LaTeX. A template from a ZIP file is untrusted: the file is
size-limited and only these keys are read.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from leafgit.compiler import with_vietnamese_fontenc
from leafgit.fsutil import atomic_write_bytes
from leafgit.registry import LatexEngine

SPEC_FILE = "template.yaml"
MAX_SPEC_BYTES = 16_384
FIELD_LABELS = {
    "school": "University or school",
    "faculty": "Faculty or department",
    "major": "Major",
    "supervisor": "Supervisor",
    "city": "City",
    "date": "Date",
    "keywords": "Keywords",
    "covers": "Cover pages (1 or 2)",
}
AuthorStyle = Literal["plain", "ieee-conference", "ieee-journal", "ieee-sps", "thesis", "slides"]

_ORCID = re.compile(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_ESCAPES = {
    "\\": r"\textbackslash{}",
    "{": r"\{",
    "}": r"\}",
    "$": r"\$",
    "&": r"\&",
    "#": r"\#",
    "%": r"\%",
    "_": r"\_",
    "^": r"\textasciicircum{}",
    "~": r"\textasciitilde{}",
}


class InfoError(ValueError):
    """What was typed cannot be used; the message is for the author."""


def _line(value: str) -> str:
    value = value.strip()
    if len(value) > 300 or not value.isprintable():
        raise ValueError("give one line of at most 300 characters")
    return value


class Author(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    email: str = ""
    orcid: str = ""
    affiliation: str = ""

    @field_validator("name", "affiliation")
    @classmethod
    def _text(cls, value: str) -> str:
        return _line(value)

    @field_validator("name")
    @classmethod
    def _not_empty(cls, value: str) -> str:
        if not value:
            raise ValueError("an author needs a name")
        return value

    @field_validator("email")
    @classmethod
    def _address(cls, value: str) -> str:
        value = value.strip()
        if value and not _EMAIL.fullmatch(value):
            raise ValueError(f"'{value}' is not an e-mail address")
        return value

    @field_validator("orcid")
    @classmethod
    def _identifier(cls, value: str) -> str:
        value = value.strip().removeprefix("https://orcid.org/")
        if value and not _ORCID.fullmatch(value):
            raise ValueError("an ORCID looks like 0000-0002-1825-0097")
        return value


class PaperInfo(BaseModel):
    """All of it optional: what is left out keeps the template's own text."""

    model_config = ConfigDict(extra="forbid")

    title: str = ""
    school: str = ""
    faculty: str = ""
    major: str = ""
    supervisor: str = ""
    city: str = ""
    date: str = ""
    keywords: str = ""
    covers: Literal["", "1", "2"] = ""
    authors: list[Author] = Field(default_factory=list, max_length=30)

    @field_validator("title", *FIELD_LABELS)
    @classmethod
    def _text(cls, value: str) -> str:
        return _line(value)


class TemplateSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tags: list[str] = Field(default_factory=list, max_length=10)
    fields: list[str] = Field(default_factory=list)
    authors: AuthorStyle = "plain"
    engine: LatexEngine = "pdflatex"
    defaults: dict[str, PaperInfo] = Field(default_factory=dict)

    @field_validator("tags")
    @classmethod
    def _short(cls, value: list[str]) -> list[str]:
        if any(not re.fullmatch(r"[a-z0-9-]{1,40}", tag) for tag in value):
            raise ValueError("a tag is up to 40 of a-z, 0-9 and -")
        return value

    @field_validator("fields")
    @classmethod
    def _known(cls, value: list[str]) -> list[str]:
        if unknown := [f for f in value if f not in FIELD_LABELS]:
            raise ValueError(f"unknown field {unknown[0]}")
        return value


def read_info(data: Any) -> PaperInfo:
    try:
        return PaperInfo.model_validate(data or {})
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first["loc"])
        raise InfoError(f"{where}: {first['msg'].removeprefix('Value error, ')}") from exc


def read_spec(template: Path) -> TemplateSpec:
    path = template / SPEC_FILE
    if path.is_symlink() or not path.is_file():
        return TemplateSpec()
    try:
        with path.open("rb") as handle:
            data = handle.read(MAX_SPEC_BYTES + 1)
        if len(data) > MAX_SPEC_BYTES:
            raise InfoError(f"The {SPEC_FILE} of this template is too large.")
        return TemplateSpec.model_validate(yaml.safe_load(data.decode("utf-8")) or {})
    except (OSError, UnicodeDecodeError, yaml.YAMLError, ValidationError, RecursionError) as exc:
        raise InfoError(f"The {SPEC_FILE} of this template is not valid: {exc}") from exc


def escape(text: str) -> str:
    return "".join(_ESCAPES.get(char, char) for char in text)


def _details(author: Author) -> list[str]:
    """Affiliation, e-mail and ORCID, those that were given."""
    found = [escape(author.affiliation)] if author.affiliation else []
    if author.email:
        found.append(f"e-mail: {escape(author.email)}")
    if author.orcid:
        found.append(f"ORCID: {author.orcid}")
    return found


def _sps_authors(authors: list[Author]) -> str:
    """For ieeeconf.cls: authors point at numbered affiliations, which carry the e-mails."""
    emails: dict[str, list[str]] = {}
    ids: dict[str, int] = {}
    lines = []
    for author in authors:
        name, notes = escape(author.name), []
        number = ""
        if author.affiliation:
            number = str(ids.setdefault(author.affiliation, len(ids) + 1))
            if author.email:
                emails.setdefault(number, []).append(escape(author.email))
        elif author.email:
            notes.append(f"e-mail: {escape(author.email)}")
        if author.orcid:
            notes.append(f"ORCID: {author.orcid}")
        note = f"\\thanks{{{name}: {'; '.join(notes)}.}}" if notes else ""
        lines.append(f"\\addauthor{{{name}{note}}}{{{number}}}")
    lines += [f"\\addaffiliation{{{number}}}{{{escape(text)}}}" for text, number in ids.items()]
    lines += [f"\\addemail{{{number}}}{{{', '.join(found)}}}" for number, found in emails.items()]
    return "\n".join(lines)


def format_authors(authors: list[Author], style: AuthorStyle) -> str:
    """The LaTeX that stands where a template says @AUTHORS@."""
    names = [escape(a.name) for a in authors]
    if style == "thesis":
        return " \\\\ ".join(names)
    if style == "ieee-conference":
        blocks = []
        for name, author in zip(names, authors, strict=True):
            lines = " \\\\ ".join(_details(author))
            blocks.append(f"\\IEEEauthorblockN{{{name}}}\n\\IEEEauthorblockA{{{lines}}}")
        return "\n\\and\n".join(blocks)
    if style == "ieee-sps":
        return _sps_authors(authors)
    if style == "slides":
        small = "\\\\ {\\scriptsize "
        return " \\and ".join(
            name + (f"{small}{escape(a.email)}}}" if a.email else "")
            for name, a in zip(names, authors, strict=True)
        )
    if style == "ieee-journal":
        notes = "".join(
            f"%\n\\thanks{{{name}: {'; '.join(found)}.}}"
            for name, a in zip(names, authors, strict=True)
            if (found := _details(a))
        )
        return ",~".join(names) + notes
    return "\n\\and\n".join(
        name + (f"\\thanks{{{'; '.join(found)}}}" if (found := _details(a)) else "")
        for name, a in zip(names, authors, strict=True)
    )


def fill(root: Path, spec: TemplateSpec, info: PaperInfo, title: str, language: str) -> None:
    """Put the author's details, or the template's defaults, into the paper's sources."""
    default = spec.defaults.get(language) or spec.defaults.get("en") or PaperInfo()
    authors = info.authors or default.authors
    values = {}
    for field in FIELD_LABELS:
        typed, own = getattr(info, field), getattr(default, field)
        latex = field == "date" and own == r"\today"
        values[f"@{field.upper()}@"] = escape(typed) if typed else own if latex else escape(own)
    # Not text: it stands before the line of the second cover, and "1" comments that line out.
    values["@COVERS@"] = "% " if (info.covers or default.covers) == "1" else ""
    values["@TITLE@"] = escape(info.title or title)
    values["@AUTHORS@"] = format_authors(authors, spec.authors)
    values["@LEADAUTHOR@"] = escape(authors[0].name) if authors else ""
    if (
        spec.model_copy(update={"tags": []}) == TemplateSpec()
    ):  # no form: a marker nobody filled is left as the author wrote it
        values = {marker: value for marker, value in values.items() if value}
    marker = re.compile("|".join(map(re.escape, values)).encode())
    for path in root.rglob("*.tex"):
        data = path.read_bytes()
        # In one pass, so a value that looks like a marker stays as typed.
        filled = marker.sub(lambda m: values[m[0].decode()].encode(), data)
        if filled != data:
            atomic_write_bytes(path, filled)
    # XeLaTeX and LuaLaTeX read Unicode, and a Vietnamese paper gets its packages anyway.
    if language != "vi" and spec.engine == "pdflatex":
        _allow_vietnamese(root, "".join(values.values()))


def _allow_vietnamese(root: Path, text: str) -> None:
    """Vietnamese names in an English paper: pdflatex needs the T5 font encoding for them."""
    # The compiler's own test of "has Vietnamese letters": it adds the line to an empty preamble.
    probe = "\\documentclass{x}\n"
    if with_vietnamese_fontenc(probe, text) == probe:
        return
    for path in root.glob("*.tex"):
        data = path.read_bytes()
        if b"\\documentclass" not in data:
            continue
        document = data.decode("utf-8", errors="surrogateescape")
        document = document.replace("[T1]{fontenc}", "[T5]{fontenc}")
        document = with_vietnamese_fontenc(document, text)
        atomic_write_bytes(path, document.encode("utf-8", errors="surrogateescape"))
