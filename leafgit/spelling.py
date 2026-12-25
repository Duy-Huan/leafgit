"""Spell check of a LaTeX source, with the system's `hunspell` dictionaries (English, Vietnamese).

Only prose is checked: commands, maths, keys, paths and comments are blanked out first. Each
word is judged by its language: one with Vietnamese letters by the Vietnamese dictionary
(English accepted too), a plain one by the language the paper is written in, and in a
Vietnamese paper an English term is also accepted.
"""

from __future__ import annotations

import re
import subprocess
import unicodedata
from pathlib import Path
from typing import Any

from leafgit.fsutil import atomic_write_text, one_writer

DICTIONARIES = {"en": "en_US", "vi": "vi_VN"}
LANGUAGE_NAMES = {"en": "English", "vi": "Vietnamese"}
PERSONAL = ".paper_materials/dictionary.txt"
MAX_SUGGESTED = 50  # words that get suggestions in one check

_BRACES = r"\{(?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*\}"
_ARG = rf"\s*(?:\[[^\]]*\]|{_BRACES})"
_SKIP_ENVIRONMENTS = (
    "verbatim|Verbatim|lstlisting|minted|comment|equation|align|alignat|flalign|gather|"
    "multline|eqnarray|IEEEeqnarray|displaymath|math|tikzpicture|thebibliography"
)
_SKIPPED = (
    re.compile(rf"\\begin\{{({_SKIP_ENVIRONMENTS})(\*?)\}}.*?(?:\\end\{{\1\2\}}|\Z)", re.S),
    re.compile(r"\\verb\*?(\W).*?\1"),
    re.compile(r"(?<!\\)\$\$.*?(?<!\\)\$\$", re.S),
    re.compile(r"(?<!\\)\$(?:\\.|[^$\\])*\$", re.S),
    re.compile(r"(?<!\\)\\\[.*?\\\]|\\\(.*?\\\)", re.S),
    # Table and box environments take a width or a column list after their name.
    re.compile(rf"\\begin\{{(?:tabular|tabularx|longtable|array|minipage|column)\*?\}}(?:{_ARG})+"),
    # Commands whose arguments are keys, files, names or settings, not prose.
    re.compile(
        r"\\(?:[A-Za-z]*cite[A-Za-z]*|[cC]?ref|eqref|autoref|pageref|label|input|include|"
        r"includegraphics|usepackage|RequirePackage|documentclass|bibliography|"
        r"bibliographystyle|addbibresource|url|path|bibitem|usetikzlibrary|graphicspath|"
        r"pagestyle|thispagestyle|selectlanguage|hypersetup|geometry|setmainfont|begin|end)"
        rf"\*?(?:{_ARG})?"
    ),
    re.compile(
        r"\\(?:newcommand|renewcommand|newenvironment|setlength|addtolength|setcounter|"
        rf"definecolor)\*?(?:\s*\\[A-Za-z]+)?(?:{_ARG})+"
    ),
    re.compile(rf"\\(?:href|color|textcolor|foreignlanguage|hspace|vspace)\*?(?:{_BRACES})"),
    re.compile(r"""\S*\\["'`^~=.]\{?\\?[A-Za-z]\}?\S*"""),  # a word with a TeX accent
    re.compile(r"\\[A-Za-z@]+\*?|\\."),
)
_COMMENT = re.compile(r"(?<!\\)((?:\\\\)*)%.*")
_TITLE = re.compile(rf"\\title\s*(?:\[[^\]]*\])?\s*({_BRACES})")
_WORD = re.compile("(?:[^\\W_]|[\u0300-\u036f])+(?:['\u2019](?:[^\\W\\d_]|[\u0300-\u036f])+)*")
# `hunspell-vi` knows only one place for the tone mark; both are correct Vietnamese.
_TONES = [
    (old + second, "o" + new) if first == "o" else (old + second, "u" + new)
    for first, second, olds, news in (
        ("o", "a", "òóỏõọ", ("à", "á", "ả", "ã", "ạ")),
        ("o", "e", "òóỏõọ", ("è", "é", "ẻ", "ẽ", "ẹ")),
        ("u", "y", "ùúủũụ", ("ỳ", "ý", "ỷ", "ỹ", "ỵ")),
    )
    for old, new in zip(olds, news, strict=True)
]


class SpellingError(RuntimeError):
    """Spell checking is not possible; the message is for the author."""


def _blank(match: re.Match[str]) -> str:
    return re.sub(r"[^\n]", " ", match.group(0))


def prose(text: str) -> str:
    """`text` with everything that is not prose turned into spaces; positions stay."""
    text = _COMMENT.sub(lambda m: m.group(1) + " " * (len(m.group(0)) - len(m.group(1))), text)
    start = text.find("\\begin{document}")
    if start > 0:  # a preamble is settings, except the title
        head = list(re.sub(r"[^\n]", " ", text[:start]))
        for title in _TITLE.finditer(text, 0, start):
            head[title.start(1) : title.end(1)] = title.group(1)
        text = "".join(head) + text[start:]
    for pattern in _SKIPPED:
        text = pattern.sub(_blank, text)
    return text


def _checkable(word: str) -> bool:
    # Numbers, single letters, acronyms and names such as LaTeX or IEEEtran are left alone.
    return (
        len(word) > 1
        and not any(c.isdigit() for c in word)
        and not any(c.isupper() for c in word[1:])
    )


def _hunspell(language: str, words: list[str], mode: str) -> str:
    try:
        done = subprocess.run(
            ["hunspell", "-i", "utf-8", "-d", DICTIONARIES[language], mode],
            input="".join(f"{'^' if mode == '-a' else ''}{w}\n" for w in words),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
    except FileNotFoundError as exc:
        raise SpellingError("Spell checking needs the `hunspell` package.") from exc
    except subprocess.TimeoutExpired as exc:
        raise SpellingError("Spell checking took too long.") from exc
    if done.returncode != 0:
        raise SpellingError(
            f"The {LANGUAGE_NAMES[language]} dictionary is not installed "
            f"(hunspell-{DICTIONARIES[language].replace('_', '-')})."
        )
    return done.stdout


def _rejected(language: str, words: set[str]) -> set[str]:
    if not words:
        return set()
    return words & set(_hunspell(language, sorted(words), "-l").split("\n"))


def _other_tone(word: str) -> str:
    for old, new in _TONES:
        if old in word:
            return word.replace(old, new)
    return word


def wrong_words(words: set[str], language: str) -> dict[str, str]:
    """The misspelt ones of `words`, each with the language it was judged in."""
    accented = {w for w in words if not w.isascii()}
    plain = words - accented
    wrong = _rejected(language, plain)
    if language == "vi":
        wrong = _rejected("en", wrong)
    judged = dict.fromkeys(wrong, language)
    bad = _rejected("vi", accented)
    others = _rejected("vi", {_other_tone(w) for w in bad})
    bad = {w for w in bad if _other_tone(w) in others}
    # A foreign name or loan word with accents ("café") may be in the English dictionary.
    judged.update(dict.fromkeys(_rejected("en", bad), "vi"))
    return judged


def suggestions(word: str, language: str) -> list[str]:
    for line in _hunspell(language, [word], "-a").split("\n"):
        if line.startswith("&") and ": " in line:
            return line.split(": ", 1)[1].split(", ")[:3]
    return []


def personal_words(repo: Path) -> set[str]:
    path = repo / PERSONAL
    if path.is_symlink() or not path.is_file():
        return set()
    return {w.strip().casefold() for w in path.read_text("utf-8", "replace").split("\n")} - {""}


@one_writer(lambda repo, *_a, **_k: repo)
def add_word(repo: Path, word: str) -> None:
    """Keep `word` in the paper's own dictionary; it travels with the repository."""
    word = unicodedata.normalize("NFC", word.strip())
    if not _WORD.fullmatch(word) or len(word) > 64:
        raise SpellingError("Give a single word.")
    path = repo / PERSONAL
    if path.parent.is_symlink() or path.is_symlink():
        raise SpellingError(f"{PERSONAL} is a symbolic link; LeafGit does not follow it.")
    if word.casefold() in personal_words(repo):
        return
    old = path.read_text("utf-8", "replace") if path.is_file() else ""
    path.parent.mkdir(exist_ok=True)
    atomic_write_text(path, old + ("" if old.endswith("\n") or not old else "\n") + word + "\n")


def check(repo: Path, text: str, language: str) -> list[dict[str, Any]]:
    """The misspelt words of `text` with their place (line and column from 1)."""
    known = personal_words(repo)
    found = []
    for number, line in enumerate(prose(text).split("\n"), 1):
        for match in _WORD.finditer(line):
            word = unicodedata.normalize("NFC", match.group(0)).replace("\u2019", "'")
            if _checkable(word) and word.casefold() not in known:
                found.append((number, match.start() + 1, match.end() + 1, match.group(0), word))
    wrong = wrong_words({item[4] for item in found}, language)
    ideas = {w: suggestions(w, wrong[w]) for w in sorted(wrong)[:MAX_SUGGESTED]}
    for word, found_in in wrong.items():
        # In a Vietnamese paper a plain word may be a misspelt English term.
        if found_in == "vi" and word.isascii() and word in ideas and not ideas[word]:
            ideas[word] = suggestions(word, "en")
    return [
        {
            "line": line,
            "column": column,
            "end_line": line,
            "end_column": end,
            "word": written,
            "language": LANGUAGE_NAMES[wrong[word]],
            "suggestions": ideas.get(word, []),
        }
        for line, column, end, written, word in found
        if word in wrong
    ]
