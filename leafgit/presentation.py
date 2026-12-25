"""Optional Paper-to-Beamer Slides & Academic Poster generator (stored in others/)."""

from __future__ import annotations

import hashlib
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from leafgit.compiler import LatexCompiler
from leafgit.fsutil import atomic_write_text
from leafgit.latex_tools import source_files

BEAMER_THEMES = ("Madrid", "Boadilla", "Singapore", "metropolis")
_ARG = r"\s*(?:\[[^\]]*\])?\s*\{((?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*)\}"
_TITLE_RE = re.compile(rf"\\title{_ARG}")
_AUTHOR_RE = re.compile(rf"\\author{_ARG}")
_ABSTRACT_RE = re.compile(r"\\begin\{abstract\}(.*?)\\end\{abstract\}", re.DOTALL)
_SECTION_RE = re.compile(rf"\\section\*?{_ARG}")
_FIGURE_RE = re.compile(r"\\begin\{figure\*?\}(.*?)\\end\{figure\*?\}", re.DOTALL)
_INCGRAPH_RE = re.compile(rf"\\includegraphics\*?{_ARG}")
_CAPTION_RE = re.compile(rf"\\caption{_ARG}")
# What cannot stand in one line of a slide: formulas and tables of their own, code, drawings.
_BLOCK_RE = re.compile(
    r"\\begin\{((?:figure|table|equation|align|alignat|gather|multline|eqnarray|displaymath|tabular|"
    r"tabularx|longtable|tikzpicture|algorithm|algorithmic|lstlisting|minted|verbatim)\*?)\}"
    r".*?\\end\{\1\}|\$\$.*?\$\$|(?<!\\)\\\[.*?\\\]",
    re.DOTALL,
)
_MATH_RE = re.compile(r"(?<!\\)\$[^$]+(?<!\\)\$|(?<!\\)\\\(.+?\\\)", re.DOTALL)
_OWN_COMMAND_RE = re.compile(
    r"\\(?:newcommand|providecommand|renewcommand|DeclareMathOperator|"
    r"DeclarePairedDelimiter\w*|def)\*?\s*\{?\s*(\\[a-zA-Z]+)"
)
_LETTER_RE = re.compile(rf"{_MATH_RE.pattern}|\\[a-zA-Z]+\{{\}}|\\.|.", re.DOTALL)


_MARK = 0xF0000  # characters of no script stand for the formulas while the text is cleaned


def _cut(tex: str, most: int) -> str:
    """The start of a cleaned text, never cut inside a formula or `\\%`."""
    return "".join(m.group(0) for m in _LETTER_RE.finditer(tex) if m.end() <= most)


def _clean_tex(text: str) -> str:
    formulas: list[str] = []

    def _keep(match: re.Match[str]) -> str:
        formulas.append(" ".join(match.group(0).split()))
        return chr(_MARK + len(formulas) - 1)

    cleaned = _MATH_RE.sub(_keep, text)
    cleaned = re.sub(r"\\\\\*?(?:\[[^\]]*\])?", " ", cleaned)
    cleaned = re.sub(
        r"\\(?:label|(?:eq|auto|page|[cC])?ref|[a-zA-Z]*cite[a-zA-Z]*\*?(?:\[[^\]]*\])*|footnote|begin|"
        r"end)\{[^}]*\}",
        "",
        cleaned,
    )
    cleaned = re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?", " ", cleaned)
    cleaned = cleaned.replace("{", "").replace("}", "").replace("\\", "")
    cleaned = re.sub(r"([%#&_$])", r"\\\1", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    for at, formula in enumerate(formulas):
        cleaned = cleaned.replace(chr(_MARK + at), formula)
    return cleaned


def _sentences(text: str, limit: int = 3) -> list[str]:
    clean = _clean_tex(text)
    if not clean:
        return []
    parts = [s.strip() for s in re.split(r"(?<=[.!?])\s+", clean) if len(s.strip()) > 15]
    return parts[:limit] if parts else [_cut(clean, 180)]


def extract_paper_structure(project_dir: Path, main_tex: str = "main.tex") -> dict[str, Any]:
    """Extract title, authors, abstract, sections, and figures from a LaTeX manuscript."""
    root = project_dir.resolve()
    combined_parts: list[str] = []
    for rel in source_files(root, main_tex):
        text = (root / rel).read_text(encoding="utf-8", errors="replace")
        combined_parts.append(re.sub(r"(?<!\\)%.*", "", text))
    full = "\n".join(combined_parts)
    # The slides do not know the paper's own commands.
    own = set(_OWN_COMMAND_RE.findall(full))
    full = _MATH_RE.sub(
        lambda m: (
            "\\(\\ldots\\)" if own & set(re.findall(r"\\[a-zA-Z]+", m.group(0))) else m.group(0)
        ),
        full,
    )

    m_title = _TITLE_RE.search(full)
    m_author = _AUTHOR_RE.search(full)
    m_abs = _ABSTRACT_RE.search(full)

    title = _clean_tex(m_title.group(1)) if m_title else root.name
    author = _clean_tex(m_author.group(1)) if m_author else "Author"
    abstract_pts = _sentences(_BLOCK_RE.sub("", m_abs.group(1)), limit=3) if m_abs else []

    sections: list[dict[str, Any]] = []
    sec_matches = list(_SECTION_RE.finditer(full))
    for i, m in enumerate(sec_matches):
        sec_title = _clean_tex(m.group(1))
        start = m.end()
        end = sec_matches[i + 1].start() if i + 1 < len(sec_matches) else len(full)
        body = full[start:end]
        bullets = _sentences(_BLOCK_RE.sub("", body), limit=3)
        sections.append({"title": sec_title, "bullets": bullets})

    figures: list[dict[str, str]] = []
    for fm in _FIGURE_RE.finditer(full):
        block = fm.group(1)
        ig = _INCGRAPH_RE.search(block)
        if not ig:
            continue
        cap = _CAPTION_RE.search(block)
        figures.append(
            {
                "path": ig.group(1).strip(),
                "caption": _clean_tex(cap.group(1)) if cap else Path(ig.group(1)).stem,
            }
        )

    return {
        "title": title,
        "author": author,
        "abstract": abstract_pts,
        "sections": sections[:8],
        "figures": figures[:4],
    }


def _render_beamer_tex(struct: dict[str, Any], theme: str, aspect: str) -> str:
    safe_theme = theme if theme in BEAMER_THEMES else "Madrid"
    aspect_opt = "aspectratio=169" if aspect == "169" else "aspectratio=43"
    lines = [
        f"\\documentclass[{aspect_opt}]{{beamer}}",
        f"\\usetheme{{{safe_theme}}}",
        "\\IfFileExists{t5enc.def}{\\usepackage[T5]{fontenc}}{}",
        "\\usepackage[utf8]{inputenc}",
        "\\usepackage{graphicx}",
        "\\usepackage{amsmath,amssymb,bm}",
        "\\usepackage{booktabs}",
        "\\graphicspath{{../../}{../../images/}{../../figures/}{../../figs/}}",
        f"\\title{{{struct['title']}}}",
        f"\\author{{{struct['author']}}}",
        "\\date{\\today}",
        "\\begin{document}",
        "\\begin{frame}",
        "  \\titlepage",
        "\\end{frame}",
    ]
    if struct["abstract"]:
        lines.extend(["\\begin{frame}{Motivation \\& Overview}", "  \\begin{itemize}"])
        for pt in struct["abstract"]:
            lines.append(f"    \\item {pt}")
        lines.extend(["  \\end{itemize}", "\\end{frame}"])

    for sec in struct["sections"]:
        lines.extend([f"\\begin{{frame}}{{{sec['title']}}}", "  \\begin{itemize}"])
        for pt in sec["bullets"] or ["Key points from this section."]:
            lines.append(f"    \\item {pt}")
        lines.extend(["  \\end{itemize}", "\\end{frame}"])

    for fig in struct["figures"]:
        lines.extend(
            [
                f"\\begin{{frame}}{{{_cut(fig['caption'], 60)}}}",
                "  \\centering",
                f"  \\includegraphics[width=0.82\\textwidth,height=0.68\\textheight,"
                f"keepaspectratio]{{{fig['path']}}}",
                "\\end{frame}",
            ]
        )

    lines.extend(
        [
            "\\begin{frame}{Thank You \\& Questions}",
            "  \\centering\\Large Questions \\& Discussion",
            "\\end{frame}",
            "\\end{document}",
            "",
        ]
    )
    return "\n".join(lines)


def _render_poster_tex(struct: dict[str, Any]) -> str:
    lines = [
        "\\documentclass[12pt]{article}",
        "\\usepackage[a0paper,landscape,margin=2.5cm]{geometry}",
        "\\IfFileExists{t5enc.def}{\\usepackage[T5]{fontenc}}{}",
        "\\usepackage[utf8]{inputenc}",
        "\\usepackage{multicol}",
        "\\usepackage{graphicx}",
        "\\usepackage{amsmath,amssymb,bm}",
        "\\usepackage{xcolor}",
        "\\graphicspath{{../../}{../../images/}{../../figures/}{../../figs/}}",
        "\\definecolor{posterhead}{HTML}{0F766E}",
        "\\pagestyle{empty}",
        "\\begin{document}",
        "\\noindent\\colorbox{posterhead}{\\parbox{\\dimexpr\\textwidth-2\\fboxsep}{",
        "  \\centering\\color{white}",
        f"  {{\\Huge\\bfseries {struct['title']}}}\\\\[1em]",
        f"  {{\\Large {struct['author']}}}",
        "}}",
        "\\vspace{1.5em}",
        "\\begin{multicols}{3}",
    ]
    if struct["abstract"]:
        lines.append("\\section*{Overview}")
        lines.append("\\begin{itemize}")
        for pt in struct["abstract"]:
            lines.append(f"  \\item {pt}")
        lines.append("\\end{itemize}")
    for sec in struct["sections"][:6]:
        lines.append(f"\\section*{{{sec['title']}}}")
        lines.append("\\begin{itemize}")
        for pt in sec["bullets"] or ["Summary of key findings."]:
            lines.append(f"  \\item {pt}")
        lines.append("\\end{itemize}")
    for fig in struct["figures"][:2]:
        lines.extend(
            [
                "\\begin{center}",
                f"  \\includegraphics[width=0.92\\columnwidth]{{{fig['path']}}}\\\\",
                f"  \\textit{{{fig['caption']}}}",
                "\\end{center}",
            ]
        )
    lines.extend(["\\end{multicols}", "\\end{document}", ""])
    return "\n".join(lines)


_WRITTEN = "% Written by LeafGit "


def _signed(tex: str) -> str:
    return f"{_WRITTEN}{hashlib.sha256(tex.encode('utf-8')).hexdigest()[:16]}\n{tex}"


def _keep_edited(tex_path: Path) -> str:
    """Slides that somebody worked on since LeafGit wrote them get a name of their own."""
    if not tex_path.is_file():
        return ""
    old = tex_path.read_text(encoding="utf-8", errors="replace")
    if _signed(old.partition("\n")[2]) == old:
        return ""
    kept = tex_path.with_name(f"{tex_path.stem}-{datetime.now():%Y%m%d-%H%M%S-%f}.tex")
    tex_path.rename(kept)
    return kept.name


def presentation_pdf_path(project_dir: Path, kind: Literal["slides", "poster"] = "slides") -> Path:
    root = project_dir.resolve()
    sub = "presentation" if kind == "slides" else "poster"
    name = "presentation.pdf" if kind == "slides" else "poster.pdf"
    return root / "others" / sub / "build" / name


def generate_presentation(
    project_dir: Path,
    main_tex: str = "main.tex",
    *,
    kind: Literal["slides", "poster"] = "slides",
    theme: str = "Madrid",
    aspect: Literal["169", "43"] = "169",
    compile_pdf: bool = True,
) -> dict[str, Any]:
    """Generate optional Beamer slides or an A0 Academic Poster in `others/`."""
    root = project_dir.resolve()
    struct = extract_paper_structure(root, main_tex)
    sub = "presentation" if kind == "slides" else "poster"
    tex_name = "presentation.tex" if kind == "slides" else "poster.tex"
    out_dir = root / "others" / sub
    out_dir.mkdir(parents=True, exist_ok=True)
    tex_path = out_dir / tex_name
    tex_source = (
        _render_beamer_tex(struct, theme, aspect)
        if kind == "slides"
        else _render_poster_tex(struct)
    )
    kept = _keep_edited(tex_path)
    atomic_write_text(tex_path, _signed(tex_source))

    compile_ok = False
    pdf_rel = ""
    compile_errors: list[str] = []
    if compile_pdf:
        res = LatexCompiler().compile(out_dir, tex_name, engine="pdflatex")
        compile_ok = res.success
        compile_errors = [e.message for e in res.errors]
        if res.success and res.pdf_path:
            pdf_rel = Path(res.pdf_path).resolve().relative_to(root).as_posix()

    return {
        "kind": kind,
        "tex_path": tex_path.relative_to(root).as_posix(),
        "kept": (out_dir / kept).relative_to(root).as_posix() if kept else "",
        "pdf_path": pdf_rel,
        "compile_success": compile_ok,
        "compile_errors": compile_errors,
        "slide_sections": len(struct["sections"]),
        "figures_included": len(struct["figures"]),
    }
