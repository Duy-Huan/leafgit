"""Reverse SyncTeX & LaTeX-aware fuzzy span mapper (PDF selection -> exact file.tex:lines)."""

from __future__ import annotations

import difflib
import re
import subprocess
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from leafgit.compiler import BUILD_DIR, pdf_path_for, revise_pdf_path_for
from leafgit.overleaf_wrapper import IGNORED_DIRS

_MACRO_ARG_RE = re.compile(r"\\(?:textbf|textit|emph|texttt|underline|textrm|textsf)\{([^{}]*)\}")
_CITE_REF_RE = re.compile(r"\\(?:cite|citep|citet|ref|eqref|label)\{[^}]*\}")
_CMD_RE = re.compile(r"\\[a-zA-Z@]+\*?(?:\[[^\]]*\])?")
_COMMENT_RE = re.compile(r"(?<!\\)%.*$")


class ResolvedSelection(BaseModel):
    """Exact LaTeX source span resolved from a PDF highlight or double-click."""

    file_path: str
    start_line: int
    end_line: int
    exact_latex: str
    method: Literal["synctex", "fuzzy", "anchor"]


def _normalize_plain(text: str) -> str:
    """Strip LaTeX inline formatting and normalize whitespace for fuzzy text alignment."""
    cleaned = _COMMENT_RE.sub("", text)
    for _ in range(3):
        cleaned = _MACRO_ARG_RE.sub(r"\1", cleaned)
    cleaned = _CITE_REF_RE.sub(" ", cleaned)
    cleaned = _CMD_RE.sub(" ", cleaned)
    cleaned = re.sub(r"[{}~]", " ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip().lower()


def _parse_synctex_output(stdout: str, project_dir: Path) -> tuple[Path, int] | None:
    """Parse `synctex edit` stdout into (resolved_tex_path, 1-indexed line)."""
    input_path: str | None = None
    line_num: int | None = None
    for raw_line in stdout.splitlines():
        if raw_line.startswith("Input:"):
            input_path = raw_line.split(":", 1)[1].strip()
        elif raw_line.startswith("Line:"):
            try:
                line_num = int(raw_line.split(":", 1)[1].strip())
            except ValueError:
                line_num = None
        if input_path and line_num is not None:
            break
    if not input_path or line_num is None or line_num < 1:
        return None
    root = project_dir.resolve()
    candidate = Path(input_path)
    candidate = (root / candidate).resolve() if not candidate.is_absolute() else candidate.resolve()
    if not candidate.is_file() or not candidate.is_relative_to(root):
        return None
    return candidate, line_num


def _run_synctex_edit(
    project_dir: Path, pdf_path: Path, page: int, x_pt: float, y_pt: float
) -> tuple[Path, int] | None:
    """Run TeX Live `synctex edit` to map a PDF coordinate to a .tex file and line."""
    if not pdf_path.is_file():
        return None
    try:
        proc = subprocess.run(
            ["synctex", "edit", "-o", f"{page}:{x_pt:.1f}:{y_pt:.1f}:{pdf_path}"],
            cwd=project_dir,
            text=True,
            capture_output=True,
            timeout=5,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    return _parse_synctex_output(proc.stdout, project_dir)


def _align_snippet_in_file(
    tex_path: Path,
    selected_text: str,
    anchor_line: int | None = None,
    window: int = 20,
) -> tuple[int, int, str, float] | None:
    """Find best matching (start_line, end_line, exact_latex, score) for selected_text."""
    needle = _normalize_plain(selected_text)
    if not needle:
        return None
    lines = tex_path.read_text(encoding="utf-8", errors="replace").splitlines()
    if not lines:
        return None

    lo = max(0, (anchor_line - 1 - window)) if anchor_line else 0
    hi = min(len(lines), (anchor_line - 1 + window + 1)) if anchor_line else len(lines)

    best_score = 0.0
    best_span: tuple[int, int] | None = None
    max_span_lines = min(14, max(3, len(needle) // 35 + 3))

    for i in range(lo, hi):
        acc_plain: list[str] = []
        for j in range(i, min(hi, i + max_span_lines)):
            norm_line = _normalize_plain(lines[j])
            if norm_line:
                acc_plain.append(norm_line)
            joined = " ".join(acc_plain)
            if not joined:
                continue
            if needle in joined:
                score = 1.0 - 0.01 * (j - i)
                if score > best_score:
                    best_score = score
                    best_span = (i + 1, j + 1)
                break
            ratio = difflib.SequenceMatcher(None, needle, joined).ratio()
            if ratio > best_score:
                best_score = ratio
                best_span = (i + 1, j + 1)

    if best_span is None or best_score < 0.45:
        return None
    start_l, end_l = best_span
    exact = "\n".join(lines[start_l - 1 : end_l])
    return start_l, end_l, exact, best_score


def resolve_pdf_selection(
    project_dir: Path,
    main_tex: str,
    page: int,
    x_pt: float,
    y_pt: float,
    selected_text: str = "",
) -> ResolvedSelection:
    """Resolve a PDF text highlight or double-click to exact LaTeX file.tex:start..end."""
    root = project_dir.resolve()
    pdf_path = pdf_path_for(root, main_tex)
    synctex_hit = _run_synctex_edit(root, pdf_path, page, x_pt, y_pt)

    if synctex_hit is not None:
        tex_path, anchor = synctex_hit
        rel = tex_path.relative_to(root).as_posix()
        if selected_text.strip():
            aligned = _align_snippet_in_file(tex_path, selected_text, anchor_line=anchor)
            if aligned is not None:
                s_line, e_line, exact, _ = aligned
                return ResolvedSelection(
                    file_path=rel,
                    start_line=s_line,
                    end_line=e_line,
                    exact_latex=exact,
                    method="synctex",
                )
        all_lines = tex_path.read_text(encoding="utf-8", errors="replace").splitlines()
        clamped = min(max(1, anchor), max(1, len(all_lines)))
        exact_line = all_lines[clamped - 1] if all_lines else ""
        return ResolvedSelection(
            file_path=rel,
            start_line=clamped,
            end_line=clamped,
            exact_latex=exact_line,
            method="anchor",
        )

    # Fallback: fuzzy scan across all project .tex files when synctex.gz is unavailable
    if selected_text.strip():
        best: tuple[float, str, int, int, str] | None = None
        for tex_file in sorted(root.rglob("*.tex")):
            rel_parts = tex_file.relative_to(root).parts
            if any(p in IGNORED_DIRS for p in rel_parts):
                continue
            aligned = _align_snippet_in_file(tex_file, selected_text, anchor_line=None)
            if aligned is not None:
                s_line, e_line, exact, score = aligned
                if best is None or score > best[0]:
                    best = (score, tex_file.relative_to(root).as_posix(), s_line, e_line, exact)
        if best is not None:
            _, rel, s_line, e_line, exact = best
            return ResolvedSelection(
                file_path=rel,
                start_line=s_line,
                end_line=e_line,
                exact_latex=exact,
                method="fuzzy",
            )

    # Final fallback: anchor to line 1 of main_tex
    main_path = root / main_tex
    first_line = (
        main_path.read_text(encoding="utf-8", errors="replace").splitlines()[0]
        if main_path.is_file() and main_path.read_text(encoding="utf-8", errors="replace").strip()
        else ""
    )
    return ResolvedSelection(
        file_path=main_tex,
        start_line=1,
        end_line=1,
        exact_latex=first_line,
        method="anchor",
    )


def synctex_inverse(
    project_dir: Path,
    main_tex: str,
    page: int,
    x_pt: float,
    y_pt: float,
    *,
    mode: str = "auto",
    selected_text: str = "",
) -> dict[str, object]:
    """Inverse SyncTeX jump from PDF click (Clean or Revise Colored) to author `.tex` line."""
    root = project_dir.resolve()
    rev_pdf = revise_pdf_path_for(root, main_tex)
    use_revise = mode == "revise" and rev_pdf.is_file()
    target_pdf = rev_pdf if use_revise else pdf_path_for(root, main_tex)
    hit = _run_synctex_edit(root, target_pdf, page, x_pt, y_pt)

    if hit is not None:
        tex_path, anchor = hit
        rel = tex_path.relative_to(root).as_posix()
        # If Revise Mode PDF pointed into build/<stem>_revise.tex, map back to author source
        if rel.startswith(f"{BUILD_DIR}/"):
            lines = tex_path.read_text(encoding="utf-8", errors="replace").splitlines()
            idx = min(max(0, anchor - 1), max(0, len(lines) - 1))
            snippet = selected_text.strip() or (lines[idx] if lines else "")
            snippet = re.sub(r"\\DIF(?:add|del|addFL|delFL)\{([^}]*)\}", r"\1", snippet)
            if snippet.strip():
                best: tuple[float, str, int] | None = None
                for cand in sorted(root.rglob("*.tex")):
                    parts = cand.relative_to(root).parts
                    if parts[0] == BUILD_DIR or any(p in IGNORED_DIRS for p in parts):
                        continue
                    aligned = _align_snippet_in_file(cand, snippet, anchor_line=None)
                    if aligned is not None and (best is None or aligned[3] > best[0]):
                        best = (aligned[3], cand.relative_to(root).as_posix(), aligned[0])
                if best is not None:
                    return {"file": best[1], "line": best[2], "method": "revise_mapped"}
        else:
            if selected_text.strip():
                aligned = _align_snippet_in_file(tex_path, selected_text, anchor_line=anchor)
                if aligned is not None:
                    return {"file": rel, "line": max(1, aligned[0]), "method": "synctex"}
            return {"file": rel, "line": max(1, anchor), "method": "synctex"}

    fallback = resolve_pdf_selection(root, main_tex, page, x_pt, y_pt, selected_text)
    return {"file": fallback.file_path, "line": fallback.start_line, "method": fallback.method}
