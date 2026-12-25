"""TikZ blocks: find them in a .tex source and render one standalone for a live preview.

The block is compiled alone with TeX Live (no shell escape, a time limit, a temporary
folder that is always removed) and turned into a PNG. Nothing here touches the paper.
"""

from __future__ import annotations

import base64
import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any

ENVIRONMENTS = ("tikzpicture", "tikzcd", "axis")
MAX_CODE_CHARS = 200_000
RENDER_TIMEOUT = 30
DEFAULT_DPI = 150
_SLOTS = threading.BoundedSemaphore(2)  # previews run in parallel, but never a flood

_BLOCK_RE = re.compile(
    r"\\begin\{(tikzpicture|tikzcd)\}.*?\\end\{\1\}",
    re.S,
)
_COMMENT_RE = re.compile(r"(?<!\\)%[^\n]*")
_PREAMBLE_RE = re.compile(
    r"^[ \t]*\\(?:usetikzlibrary|usepgfplotslibrary|tikzcdset|pgfplotsset)\s*\{[^\n]*$",
    re.M,
)


def _editor_offset(text: str, at: int) -> int:
    """`at` as the browser counts: a character such as an emoji takes two places there."""
    return at + sum(1 for c in text[:at] if ord(c) > 0xFFFF)


def find_blocks(text: str) -> list[dict[str, Any]]:
    """Every tikzpicture / tikzcd block outside comments: kind, offsets, line, code."""
    masked = _COMMENT_RE.sub(lambda m: " " * len(m.group(0)), text)
    found = []
    for match in _BLOCK_RE.finditer(masked):
        start, end = match.start(), match.end()
        code = text[start:end]
        kind = match.group(1)
        if kind == "tikzpicture" and "{axis}" in code:
            kind = "pgfplots"
        found.append(
            {
                "kind": kind,
                "start": _editor_offset(text, start),
                "end": _editor_offset(text, end),
                "line": text.count("\n", 0, start) + 1,
                "code": code,
            }
        )
    return found


def preamble_lines(text: str) -> str:
    """The TikZ/pgfplots library lines of a document, so a block renders as it will in place."""
    head = text.split("\\begin{document}", 1)[0]
    head = _COMMENT_RE.sub("", head)
    return "\n".join(m.group(0).strip() for m in _PREAMBLE_RE.finditer(head))


def build_document(code: str, preamble: str = "") -> str:
    """A standalone document around `code`."""
    return (
        "\\documentclass[border=4pt]{standalone}\n"
        "\\usepackage{tikz}\n"
        "\\usepackage{tikz-cd}\n"
        "\\usepackage{pgfplots}\n"
        "\\pgfplotsset{compat=newest}\n"
        "\\usetikzlibrary{arrows.meta,positioning,calc,shapes.geometric,decorations.pathmorphing}\n"
        f"{preamble}\n"
        "\\begin{document}\n"
        f"{code}\n"
        "\\end{document}\n"
    )


def _error_lines(log: str) -> list[str]:
    lines = log.splitlines()
    found: list[str] = []
    for index, line in enumerate(lines):
        if line.startswith("!"):
            extra = next((x for x in lines[index + 1 : index + 6] if x.startswith("l.")), "")
            found.append(f"{line} {extra}".strip())
    return found[:5]


def render(code: str, preamble: str = "", dpi: int = DEFAULT_DPI) -> dict[str, Any]:
    """Compile `code` alone. Returns {success, png (base64) | None, errors, log}."""
    if not code.strip():
        return {"success": False, "png": None, "errors": ["Empty TikZ code"], "log": ""}
    if len(code) > MAX_CODE_CHARS or len(preamble) > MAX_CODE_CHARS:
        return {"success": False, "png": None, "errors": ["TikZ code is too long"], "log": ""}
    dpi = max(50, min(int(dpi), 300))
    engine = shutil.which("pdflatex")
    raster = shutil.which("pdftoppm")
    if not engine or not raster:
        return {
            "success": False,
            "png": None,
            "errors": ["TeX Live (pdflatex, pdftoppm) is not installed"],
            "log": "",
        }
    with _SLOTS:
        work = Path(tempfile.mkdtemp(prefix="leafgit-tikz-"))
        try:
            (work / "block.tex").write_text(build_document(code, preamble), encoding="utf-8")
            try:
                proc = subprocess.run(
                    [
                        engine,
                        "-no-shell-escape",
                        "-interaction=nonstopmode",
                        "-halt-on-error",
                        "block.tex",
                    ],
                    cwd=work,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    errors="replace",
                    timeout=RENDER_TIMEOUT,
                    start_new_session=True,
                )
            except subprocess.TimeoutExpired:
                return {
                    "success": False,
                    "png": None,
                    "errors": [f"Compile timed out after {RENDER_TIMEOUT}s"],
                    "log": "",
                }
            log_file = work / "block.log"
            log = (
                log_file.read_text(encoding="utf-8", errors="replace") if log_file.exists() else ""
            )
            if proc.returncode != 0 or not (work / "block.pdf").exists():
                return {
                    "success": False,
                    "png": None,
                    "errors": _error_lines(log or proc.stdout) or ["Compile failed"],
                    "log": (log or proc.stdout)[-3000:],
                }
            subprocess.run(
                [raster, "-png", "-singlefile", "-r", str(dpi), "block.pdf", "out"],
                cwd=work,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=RENDER_TIMEOUT,
                check=False,
            )
            out = work / "out.png"
            if not out.exists():
                return {
                    "success": False,
                    "png": None,
                    "errors": ["PNG conversion failed"],
                    "log": "",
                }
            png = base64.b64encode(out.read_bytes()).decode("ascii")
            return {"success": True, "png": png, "errors": [], "log": ""}
        finally:
            shutil.rmtree(work, ignore_errors=True)
