"""LaTeX Workshop style helpers: outline, problems from the log, word count, refs, SyncTeX."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from leafgit.bib_manager import parse_bibtex
from leafgit.fsutil import lines_of
from leafgit.overleaf_wrapper import IGNORED_DIRS, is_ignored_path

SECTION_LEVELS = {
    "part": 0,
    "chapter": 1,
    "section": 2,
    "subsection": 3,
    "subsubsection": 4,
    "paragraph": 5,
    "subparagraph": 6,
}
_COMMENT_RE = re.compile(r"(?<!\\)%.*$")
_INPUT_RE = re.compile(
    r"\\(?:input|include|subfile)\s*\{([^{}]+)\}|\\input\s+([^\s{}\\%]+)"
    r"|\\(?:sub)?(?:import|inputfrom|includefrom)\*?\s*\{([^{}]*)\}\s*\{([^{}]+)\}"
)
_SECTION_RE = re.compile(
    r"\\(part|chapter|section|subsection|subsubsection|paragraph)\*?\s*(?:\[[^\]]*\])?\s*\{"
)
_LABEL_RE = re.compile(r"\\label\s*\{([^{}]+)\}")
_FLOAT_RE = re.compile(r"\\begin\{(figure|table)\*?\}")
_CAPTION_RE = re.compile(r"\\caption\s*(?:\[[^\]]*\])?\s*\{")
MAX_FILES = 200
MAX_LISTED = 2000
IMAGE_SUFFIXES = {".pdf", ".png", ".jpg", ".jpeg", ".eps"}
_COMMAND_DEF_RE = re.compile(
    r"\\(?:(?:re)?newcommand|providecommand|DeclareRobustCommand|DeclareMathOperator)\*?"
    r"\s*\{?\s*\\([a-zA-Z@]+)\s*\}?\s*(?:\[(\d)\])?(\s*\[)?"
)
_DEF_RE = re.compile(r"\\def\s*\\([a-zA-Z@]+)((?:#\d)*)")
_ENV_DEF_RE = re.compile(r"\\(?:(?:re)?newenvironment|newtheorem)\*?\s*\{([a-zA-Z*]+)\}")


def _brace_text(text: str, start: int) -> str:
    """The text of the group that opened just before `start`, with nested braces kept."""
    depth = 1
    for pos in range(start, len(text)):
        depth += {"{": 1, "}": -1}.get(text[pos], 0)
        if depth == 0:
            return text[start:pos]
    return text[start:]


def _clean_title(text: str) -> str:
    text = re.sub(r"\\(?:label|footnote|thanks)\s*\{[^{}]*\}", "", text)
    text = re.sub(r"\\[a-zA-Z]+\*?\s*", "", text)
    return re.sub(r"\s+", " ", text.replace("{", "").replace("}", "")).strip()


def _build_path(kind: str, root: Path, main_tex: str) -> Path:
    """Where the compiler leaves the PDF or log (in `build/`, or beside an older build)."""
    from leafgit import compiler

    helper = compiler.pdf_path_for if kind == "pdf" else compiler.log_path_for
    return helper(root, main_tex)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def source_files(root: Path, main_tex: str) -> list[str]:
    """The main file and every .tex file it pulls in, in reading order (relative paths)."""
    root = root.resolve()
    found: list[str] = []

    def visit(rel: str) -> None:
        if rel in found or len(found) >= MAX_FILES:
            return
        path = (root / rel).resolve()
        if not path.is_file() or not path.is_relative_to(root) or is_ignored_path(rel):
            return
        found.append(rel)
        for line in _read(path).splitlines():
            for braced, bare, folder, file in _INPUT_RE.findall(_COMMENT_RE.sub("", line)):
                name = (Path(folder.strip()) / file.strip()).as_posix() if file else braced or bare
                name = name.strip()
                if not name.endswith(".tex"):
                    name += ".tex"
                visit((Path(rel).parent / name).as_posix())
                visit(name)  # \input paths are relative to the main file's folder too

    visit(Path(main_tex).as_posix())
    return found


def outline(root: Path, main_tex: str) -> list[dict[str, Any]]:
    """Sections, figures, tables and labels of the document, with file and line."""
    root = root.resolve()
    items: list[dict[str, Any]] = []
    files = source_files(root, main_tex)
    for rel in files:
        lines = [_COMMENT_RE.sub("", ln) for ln in lines_of(_read(root / rel))]
        text = "\n".join(lines)
        offsets = [0]
        for ln in lines:
            offsets.append(offsets[-1] + len(ln) + 1)

        def line_of(pos: int, offsets: list[int] = offsets) -> int:
            return sum(1 for o in offsets[1:] if o <= pos) + 1

        for match in _SECTION_RE.finditer(text):
            kind = match.group(1)
            items.append(
                {
                    "kind": "section",
                    "level": SECTION_LEVELS[kind],
                    "name": kind,
                    "title": _clean_title(_brace_text(text, match.end())),
                    "file": rel,
                    "line": line_of(match.start()),
                    "pos": match.start(),
                }
            )
        for match in _FLOAT_RE.finditer(text):
            end = text.find("\\end{" + match.group(1), match.end())
            body = text[match.end() : end if end >= 0 else len(text)]
            cap = _CAPTION_RE.search(body)
            title = _clean_title(_brace_text(body, cap.end())) if cap else ""
            items.append(
                {
                    "kind": match.group(1),
                    "level": 7,
                    "name": match.group(1),
                    "title": title,
                    "file": rel,
                    "line": line_of(match.start()),
                    "pos": match.start(),
                }
            )
        for match in _LABEL_RE.finditer(text):
            items.append(
                {
                    "kind": "label",
                    "level": 7,
                    "name": "label",
                    "title": match.group(1).strip(),
                    "file": rel,
                    "line": line_of(match.start()),
                    "pos": match.start(),
                }
            )
    ordered = sorted(items, key=lambda i: (files.index(i["file"]), i["pos"]))
    for item in ordered:
        del item["pos"]
    return ordered


_WORD_RE = re.compile(r"[^\W_]+(?:['’\-][^\W_]+)*", re.UNICODE)
_SKIP_ENV_RE = re.compile(
    r"\\begin\{(equation\*?|align\*?|eqnarray\*?|gather\*?|multline\*?|verbatim|lstlisting|"
    r"tikzpicture|thebibliography|comment)\}.*?\\end\{\1\}",
    re.S,
)
_DROP_ARG_RE = re.compile(
    r"\\(?:cite[a-z]*|ref|eqref|autoref|cref|Cref|label|input|include|includegraphics|"
    r"usepackage|documentclass|bibliography|bibliographystyle|begin|end|url|href|pagestyle|"
    r"newcommand|renewcommand|setlength|vspace|hspace)\s*(?:\[[^\]]*\])*\s*\{[^{}]*\}"
)


def _count_words(text: str) -> int:
    text = "\n".join(_COMMENT_RE.sub("", ln) for ln in text.splitlines())
    if "\\begin{document}" in text:
        text = text.split("\\begin{document}", 1)[1]
    text = text.split("\\end{document}", 1)[0]
    text = _SKIP_ENV_RE.sub(" ", text)
    text = re.sub(r"\$\$.*?\$\$|\$[^$]*\$|\\\[.*?\\\]|\\\(.*?\\\)", " ", text, flags=re.S)
    text = _DROP_ARG_RE.sub(" ", text)
    text = re.sub(r"\\[a-zA-Z@]+\*?", " ", text)
    return len(_WORD_RE.findall(text))


def word_count(root: Path, main_tex: str) -> dict[str, Any]:
    """Words in the prose of the document (math, commands, citations and comments excluded)."""
    root = root.resolve()
    files = {rel: _count_words(_read(root / rel)) for rel in source_files(root, main_tex)}
    return {"words": sum(files.values()), "files": files, "method": "builtin"}


_LOG_FILE_RE = re.compile(r"\((\.?/?[^\s()]*?\.(?:tex|sty|cls|bib|def|cfg|clo|fd|ldf|bbl|aux))")
_FILE_LINE_RE = re.compile(r"^(?:\./)?([^\s:]+\.(?:tex|sty|cls|bib)):(\d+):\s*(.+)$")
_WARN_RE = re.compile(r"^(?:LaTeX|Package\s+\S+|Class\s+\S+)\s+Warning:\s*(.*)$")
_ON_LINE_RE = re.compile(r"on input line (\d+)")
_BOX_RE = re.compile(r"^(Overfull|Underfull) \\[hv]box .*?(?:at lines? (\d+)(?:--(\d+))?)?")
_BOX_LOCATION_RE = re.compile(r"at lines? (\d+)")


def parse_problems(log_text: str, main_tex: str = "main.tex") -> list[dict[str, Any]]:
    """Errors, warnings and bad boxes of a TeX log, each with file and line when known."""
    problems: list[dict[str, Any]] = []
    stack: list[str] = [main_tex]
    lines = log_text.splitlines()

    def current() -> str:
        return stack[-1].removeprefix("./") if stack else main_tex

    def add(severity: str, message: str, file: str | None, line: int | None) -> None:
        item = {"severity": severity, "message": message, "file": file, "line": line}
        if item not in problems:
            problems.append(item)

    idx = 0
    while idx < len(lines):
        raw = lines[idx]
        text = raw.strip()
        fl = _FILE_LINE_RE.match(text)
        if fl:
            add("error", fl.group(3).strip(), fl.group(1), int(fl.group(2)))
        elif text.startswith("!"):
            line_no = None
            for ahead in lines[idx + 1 : idx + 8]:
                if re.match(r"^l\.(\d+)\b", ahead.strip()):
                    line_no = int(ahead.strip()[2:].split()[0])
                    break
            if not _has_file_line_twin(lines, idx):
                add("error", text.lstrip("!").strip(), current(), line_no)
        elif _BOX_RE.match(text):
            at = _BOX_LOCATION_RE.search(text)
            add("badbox", text, current(), int(at.group(1)) if at else None)
        elif _WARN_RE.match(text):
            message = _WARN_RE.match(text).group(1).strip()  # type: ignore[union-attr]
            while idx + 1 < len(lines) and re.match(r"^\(\S+\)\s", lines[idx + 1]):
                idx += 1
                message += " " + lines[idx].split(")", 1)[1].strip()
            at = _ON_LINE_RE.search(message)
            add("warning", message, current(), int(at.group(1)) if at else None)
        else:
            for token in re.finditer(
                r"\((\.?/?[^\s()]*?\.(?:tex|sty|cls|bib|def|cfg|clo|fd|ldf|bbl|aux))|\)", text
            ):
                if token.group(1):
                    stack.append(token.group(1))
                elif len(stack) > 1:
                    stack.pop()
        idx += 1
    return problems


def _has_file_line_twin(lines: list[str], idx: int) -> bool:
    """With -file-line-error the `! message` line repeats the `file:line:` one before it."""
    return idx > 0 and bool(_FILE_LINE_RE.match(lines[idx - 1].strip()))


def problems(root: Path, main_tex: str) -> dict[str, Any]:
    """Problems of the last compile, read from the `.log` beside the main file."""
    root = root.resolve()
    log = _build_path("log", root, main_tex)
    if not log.is_file():
        return {"log_found": False, "problems": [], "errors": 0, "warnings": 0, "badboxes": 0}
    from leafgit.latex_lint import explain

    items = parse_problems(_read(log), main_tex)
    for item in items:
        item["suggestion"] = explain(item["message"])
    count = lambda sev: sum(1 for i in items if i["severity"] == sev)  # noqa: E731
    return {
        "log_found": True,
        "problems": items,
        "errors": count("error"),
        "warnings": count("warning"),
        "badboxes": count("badbox"),
    }


def _project_files(root: Path) -> list[Path]:
    """Files of the paper, skipping build output, hidden data and `others/` (never imported)."""
    found: list[Path] = []
    for folder, dirs, names in os.walk(root):
        dirs[:] = sorted(
            d for d in dirs if d not in IGNORED_DIRS and d != "others" and not d.startswith(".")
        )
        found.extend(Path(folder) / n for n in sorted(names) if not n.startswith("."))
        if len(found) >= MAX_LISTED:
            break
    return found[:MAX_LISTED]


def _definitions(texts: list[str]) -> tuple[list[dict[str, Any]], list[str]]:
    """Commands (with their number of mandatory arguments) and environments the paper defines."""
    commands: dict[str, int] = {}
    environments: set[str] = set()
    for text in texts:
        text = "\n".join(_COMMENT_RE.sub("", ln) for ln in text.splitlines())
        for name, args, optional in _COMMAND_DEF_RE.findall(text):
            commands[name] = max(0, int(args or 0) - (1 if optional else 0))
        for name, params in _DEF_RE.findall(text):
            commands[name] = params.count("#")
        environments.update(_ENV_DEF_RE.findall(text))
    return [{"name": n, "args": a} for n, a in sorted(commands.items())], sorted(environments)


def completions(root: Path, main_tex: str) -> dict[str, Any]:
    """What the editor completes from the project: keys, file names and its own commands."""
    root = root.resolve()
    labels = [
        {"key": i["title"], "file": i["file"], "line": i["line"]}
        for i in outline(root, main_tex)
        if i["kind"] == "label"
    ]
    cites: list[dict[str, str]] = []
    for bib in sorted(root.rglob("*.bib")):
        rel = bib.relative_to(root)
        if any(part in IGNORED_DIRS for part in rel.parts):
            continue
        for entry in parse_bibtex(_read(bib)):
            cites.append(
                {
                    "key": entry.cite_key,
                    "title": entry.title,
                    "author": entry.author,
                    "year": entry.year,
                }
            )
    files = _project_files(root)
    # LaTeX reads paths from the folder of the main file.
    base = (root / main_tex).parent
    shown = {f: Path(os.path.relpath(f, base)).as_posix() for f in files}
    commands, environments = _definitions(
        [_read(f) for f in files if f.suffix in {".tex", ".sty", ".cls"}][:MAX_FILES]
    )
    return {
        "labels": labels,
        "cites": cites,
        "commands": commands,
        "environments": environments,
        "files": {
            "tex": [
                shown[f] for f in files if f.suffix == ".tex" and shown[f] != Path(main_tex).name
            ],
            "image": [
                shown[f]
                for f in files
                if f.suffix.lower() in IMAGE_SUFFIXES
                and not (f.suffix.lower() == ".pdf" and f.with_suffix(".tex").is_file())
            ],
            "bib": [shown[f] for f in files if f.suffix == ".bib"],
        },
    }


_SYNCTEX_FIELD_RE = re.compile(r"^(Page|x|y|h|v|W|H):\s*(-?[\d.]+)\s*$", re.M)


def synctex_forward(
    root: Path, main_tex: str, file: str, line: int, column: int = 0
) -> dict[str, Any]:
    """Where a source line lands in the PDF (SyncTeX forward search); degrades to a reason."""
    root = root.resolve()
    pdf = _build_path("pdf", root, main_tex)
    source = (root / file).resolve()
    if not source.is_file() or not source.is_relative_to(root):
        return {"available": False, "reason": "File not found."}
    if not pdf.is_file():
        return {"available": False, "reason": "Compile first: there is no PDF yet."}
    if shutil.which("synctex") is None:
        return {"available": False, "reason": "synctex is not installed (texlive-synctex)."}
    try:
        proc = subprocess.run(
            [
                "synctex",
                "view",
                "-i",
                f"{max(1, line)}:{max(0, column)}:{source.relative_to(root).as_posix()}",
                "-o",
                str(pdf),
            ],
            cwd=root,
            text=True,
            capture_output=True,
            timeout=10,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"available": False, "reason": "synctex timed out."}
    fields: dict[str, float] = {}
    for k, v in _SYNCTEX_FIELD_RE.findall(proc.stdout.split("SyncTeX result end")[0]):
        if k == "Page" and "Page" in fields:
            break
        fields.setdefault(k, float(v))
    if "Page" not in fields:
        return {"available": False, "reason": "No PDF position for this line (compile again?)."}
    return {
        "available": True,
        "page": int(fields["Page"]),
        "x": fields.get("x", 0.0),
        "y": fields.get("y", 0.0),
        "h": fields.get("h", 0.0),
        "v": fields.get("v", 0.0),
        "width": fields.get("W", 0.0),
        "height": fields.get("H", 0.0),
    }
