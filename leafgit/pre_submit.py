"""Optional Pre-Submission Journal Gate: deterministic, non-blocking manuscript checks."""

from __future__ import annotations

import re
import shutil
import struct
import subprocess
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from leafgit.compiler import log_path_for, pdf_path_for
from leafgit.fsutil import lines_of
from leafgit.latex_tools import source_files, word_count
from leafgit.overleaf_wrapper import _GRAPHICSPATH_RE

VENUE_PRESETS: dict[str, dict[str, Any]] = {
    "custom": {"label": "Custom", "max_pages": None, "max_words": None, "double_blind": False},
    "ieee_conf": {
        "label": "IEEE Conference (8p)",
        "max_pages": 8,
        "max_words": None,
        "double_blind": False,
    },
    "neurips": {
        "label": "NeurIPS / ICML (9p, Double-Blind)",
        "max_pages": 9,
        "max_words": None,
        "double_blind": True,
    },
    "ieee_trans": {
        "label": "IEEE Transactions (14p)",
        "max_pages": 14,
        "max_words": None,
        "double_blind": False,
    },
    "thesis": {
        "label": "Master's / PhD Thesis",
        "max_pages": None,
        "max_words": None,
        "double_blind": False,
    },
}

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_GITHUB_URL_RE = re.compile(r"https?://(?:www\.)?github\.com/([A-Za-z0-9_.-]+)")
_ACK_RE = re.compile(
    r"\\begin\{acks?\}|\\begin\{acknowledge?ments?\}|\\(?:section|subsection|paragraph)\*?\{[^}]*(?:acknowledg|funding)[^}]*\}",
    re.I,
)
_TODO_RE = re.compile(r"(?:\\todo\{|\b(?:TODO|FIXME|XXX)\b)")
_UNRESOLVED_TEX_RE = re.compile(r"\[\?\]|\?\?")
_OVERFULL_RE = re.compile(r"Overfull \\hbox \((\d+(?:\.\d+)?)pt too wide\).*?lines? (\d+)")
_INCLUDEGRAPHICS_RE = re.compile(
    r"\\includegraphics\*?\s*(?:\[[^\]]*\])?\s*\{((?:[^{}]|\{[^{}]*\})+)\}"
)
_AUTHOR_BLOCK_RE = re.compile(r"\\author\s*(?:\[[^\]]*\]\s*)?\{([^}]*)\}", re.DOTALL)
# "Citation `a' on page 1 undefined"; biblatex names its keys on the lines after this one.
_UNDEFINED_RE = re.compile(r"(?:Citation|Reference) [`'].*undefined")
_NOT_IN_BIB = "The following entry could not be found"


class PreSubmitCheckItem(BaseModel):
    id: str
    title: str
    status: Literal["pass", "warn", "fail"]
    detail: str
    locations: list[str] = Field(default_factory=list)


class PreSubmitReport(BaseModel):
    passed: bool
    fail_count: int
    warn_count: int
    pass_count: int
    double_blind: bool
    venue_preset: str
    page_count: int | None = None
    word_count: int = 0
    items: list[PreSubmitCheckItem] = Field(default_factory=list)


def _pdf_info(pdf: Path) -> dict[str, str]:
    """Read key-value metadata from `pdfinfo` if available."""
    if not pdf.is_file() or not shutil.which("pdfinfo"):
        return {}
    proc = subprocess.run(
        ["pdfinfo", str(pdf)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
        check=False,
    )
    if proc.returncode != 0:
        return {}
    info: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            info[k.strip()] = v.strip()
    return info


def _image_pixel_width(path: Path) -> int | None:
    """Read PNG or JPEG pixel width from binary header without external imaging deps."""
    try:
        head = path.read_bytes()[:65536]
    except OSError:
        return None
    if head.startswith(b"\x89PNG\r\n\x1a\n") and len(head) >= 24:
        return int(struct.unpack(">I", head[16:20])[0])
    if head.startswith(b"\xff\xd8"):
        idx = 2
        while idx + 9 < len(head):
            if head[idx] != 0xFF:
                idx += 1
                continue
            marker = head[idx + 1]
            if marker in (0xC0, 0xC1, 0xC2):
                return int(struct.unpack(">H", head[idx + 7 : idx + 9])[0])
            if marker in (0xD8, 0xD9, 0x01) or 0xD0 <= marker <= 0xD7:
                idx += 2
                continue
            seg_len = int(struct.unpack(">H", head[idx + 2 : idx + 4])[0])
            if seg_len < 2:
                break
            idx += 2 + seg_len
    return None


def _resolve_figure(root: Path, clean: str, folders: list[str]) -> Path | None:
    for folder in folders:
        for ext in ("", ".pdf", ".png", ".jpg", ".jpeg", ".eps"):
            cand = root / folder / f"{clean}{ext}"
            if cand.is_file():
                return cand
    return None


def _log_lines(log: str) -> list[str]:
    """The lines of a TeX log, those joined again that TeX broke after 79 characters."""
    lines: list[str] = []
    broken = False
    for line in log.splitlines():
        if broken:
            lines[-1] += line
        else:
            lines.append(line)
        broken = 79 in (len(line), len(line.encode()))
    return lines


def run_pre_submit_check(
    project_dir: Path,
    main_tex: str = "main.tex",
    *,
    double_blind: bool | None = None,
    max_pages: int | None = None,
    max_words: int | None = None,
    venue_preset: str = "custom",
) -> PreSubmitReport:
    """Run 7 fast, advisory pre-submission checks without modifying or blocking anything."""
    root = project_dir.resolve()
    preset_key = venue_preset if venue_preset in VENUE_PRESETS else "custom"
    preset = VENUE_PRESETS[preset_key]
    eff_blind = preset["double_blind"] if double_blind is None else double_blind
    eff_max_pages = preset["max_pages"] if max_pages is None else max_pages
    eff_max_words = preset["max_words"] if max_words is None else max_words

    tex_rel_files = source_files(root, main_tex)
    tex_texts: dict[str, str] = {}
    for rel in tex_rel_files:
        tex_texts[rel] = (root / rel).read_text(encoding="utf-8", errors="replace")

    log_path = log_path_for(root, main_tex)
    log_text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.is_file() else ""
    pdf_path = pdf_path_for(root, main_tex)
    pdf_meta = _pdf_info(pdf_path)
    pages_val = int(pdf_meta["Pages"]) if pdf_meta.get("Pages", "").isdigit() else None
    wc = word_count(root, main_tex)
    total_words = int(wc.get("words", 0))

    items: list[PreSubmitCheckItem] = []

    # 1. Double-Blind Anonymity
    if eff_blind:
        leaks: list[str] = []
        for rel, content in tex_texts.items():
            uncommented = "\n".join(
                re.sub(r"(?<!\\)%.*$", "", line) for line in content.splitlines()
            )
            names = [name.strip().lower() for name in _AUTHOR_BLOCK_RE.findall(uncommented)]
            if any(name and "anonymous" not in name for name in names):
                leaks.append(f"{rel}: non-anonymous \\author{{...}}")
            if "\\thanks{" in uncommented:
                leaks.append(f"{rel}: \\thanks{{...}} funding/affiliation block")
            if _ACK_RE.search(uncommented):
                leaks.append(f"{rel}: Acknowledgments/Funding section")
            for m_em in _EMAIL_RE.finditer(uncommented):
                leaks.append(f"{rel}: email {m_em.group(0)}")
            for m_gh in _GITHUB_URL_RE.finditer(uncommented):
                if "anonymous" not in m_gh.group(1).lower():
                    leaks.append(f"{rel}: GitHub URL ({m_gh.group(0)})")
        pdf_author = pdf_meta.get("Author", "").strip()
        if pdf_author and "anonymous" not in pdf_author.lower():
            leaks.append(f"PDF metadata Author='{pdf_author}'")
        items.append(
            PreSubmitCheckItem(
                id="anonymity",
                title="Double-Blind Anonymity",
                status="fail" if leaks else "pass",
                detail=(
                    f"{len(leaks)} potential identity leak(s) detected"
                    if leaks
                    else "No author, affiliation, email, or GitHub leaks found"
                ),
                locations=leaks[:10],
            )
        )
    else:
        items.append(
            PreSubmitCheckItem(
                id="anonymity",
                title="Double-Blind Anonymity",
                status="pass",
                detail="Single-blind mode (double-blind scan skipped)",
            )
        )

    # 2. Unresolved References & Citations
    built = bool(log_text) or pdf_path.is_file()
    unresolved: list[str] = []
    for line in _log_lines(log_text):
        if _UNDEFINED_RE.search(line) or _NOT_IN_BIB in line:
            unresolved.append(line.strip())
    for rel, content in tex_texts.items():
        for lineno, line in enumerate(lines_of(content), start=1):
            clean_l = re.sub(r"(?<!\\)%.*$", "", line)
            if _UNRESOLVED_TEX_RE.search(clean_l):
                unresolved.append(f"{rel}:{lineno}")
    items.append(
        PreSubmitCheckItem(
            id="unresolved_refs",
            title="Citations & Cross-References",
            status="fail" if unresolved else ("pass" if built else "warn"),
            detail=(
                f"{len(unresolved)} unresolved citation/reference marker(s)"
                if unresolved
                else "All citations and \\ref targets resolved"
                if built
                else "Not checked: the paper is not compiled yet"
            ),
            locations=unresolved[:10],
        )
    )

    # 3. Draft / TODO Markers
    todos: list[str] = []
    for rel, content in tex_texts.items():
        for lineno, line in enumerate(lines_of(content), start=1):
            if _TODO_RE.search(line):
                todos.append(f"{rel}:{lineno}")
    items.append(
        PreSubmitCheckItem(
            id="todo_markers",
            title="Draft / TODO Markers",
            status="warn" if todos else "pass",
            detail=(
                f"{len(todos)} TODO/FIXME/\\todo marker(s) remaining"
                if todos
                else "No draft TODO/FIXME markers found"
            ),
            locations=todos[:10],
        )
    )

    # 4. Overfull \hbox (> 10pt)
    overfulls: list[str] = []
    for m in _OVERFULL_RE.finditer(log_text):
        pts = float(m.group(1))
        if pts > 10.0:
            overfulls.append(f"line {m.group(2)} ({pts:.1f}pt too wide)")
    items.append(
        PreSubmitCheckItem(
            id="overfull_hbox",
            title="Margin Overflow (Overfull \\hbox > 10pt)",
            status="warn" if overfulls else "pass",
            detail=(
                f"{len(overfulls)} severe line overflow(s) in build log"
                if overfulls
                else "No severe margin overflows (> 10pt)"
            ),
            locations=overfulls[:10],
        )
    )

    # 5. Page & Word Limits
    limit_issues: list[str] = []
    if eff_max_pages is not None and pages_val is not None and pages_val > eff_max_pages:
        limit_issues.append(f"PDF has {pages_val} pages (limit: {eff_max_pages})")
    if eff_max_words is not None and total_words > eff_max_words:
        limit_issues.append(f"Manuscript has {total_words} words (limit: {eff_max_words})")
    no_pages = eff_max_pages is not None and pages_val is None
    pages_desc = f"{pages_val} pages" if pages_val is not None else "PDF not compiled"
    items.append(
        PreSubmitCheckItem(
            id="page_word_limits",
            title="Page & Word Limits",
            status="fail" if limit_issues else ("warn" if no_pages else "pass"),
            detail=(
                "; ".join(limit_issues)
                if limit_issues
                else f"The limit of {eff_max_pages} pages was not checked: {pages_desc}"
                if no_pages
                else f"{pages_desc}, ~{total_words} words (within limits)"
            ),
            locations=limit_issues,
        )
    )

    # 6. Figure Existence & Resolution Quality
    missing_figs: list[str] = []
    low_res_figs: list[str] = []
    fig_count = 0
    folders = [""]
    for content in tex_texts.values():
        for group in _GRAPHICSPATH_RE.findall(re.sub(r"(?<!\\)%.*", "", content)):
            folders += re.findall(r"\{([^}]*)\}", group)
    for rel, content in tex_texts.items():
        uncommented = "\n".join(re.sub(r"(?<!\\)%.*$", "", ln) for ln in content.splitlines())
        for m in _INCLUDEGRAPHICS_RE.finditer(uncommented):
            fig_count += 1
            ref = re.sub(r"[{}]", "", m.group(1)).strip()  # `{{plot.v1}.png}`
            if "\\" in ref or "#" in ref or ref.startswith("example-image"):
                continue  # built by a macro, or a picture of the package mwe
            resolved = _resolve_figure(root, ref, folders)
            if resolved is None:
                missing_figs.append(f"{rel}: missing '{ref}'")
            elif resolved.suffix.lower() in {".png", ".jpg", ".jpeg"}:
                width = _image_pixel_width(resolved)
                if width is not None and width < 800:
                    low_res_figs.append(f"{ref} ({width}px wide; consider >=800px or PDF vector)")
    fig_status: Literal["pass", "warn", "fail"] = (
        "fail" if missing_figs else ("warn" if low_res_figs else "pass")
    )
    items.append(
        PreSubmitCheckItem(
            id="figure_quality",
            title="Figures & Resolution",
            status=fig_status,
            detail=(
                f"{len(missing_figs)} missing figure(s)"
                if missing_figs
                else (
                    f"{len(low_res_figs)} low-res raster figure(s)"
                    if low_res_figs
                    else f"{fig_count} figure(s) verified"
                )
            ),
            locations=(missing_figs + low_res_figs)[:10],
        )
    )

    # 7. Build Freshness
    if not pdf_path.is_file():
        items.append(
            PreSubmitCheckItem(
                id="build_freshness",
                title="Compiled PDF Freshness",
                status="warn",
                detail="No compiled PDF found in build/; compile before submitting",
            )
        )
    else:
        pdf_mtime = pdf_path.stat().st_mtime
        stale = [rel for rel in tex_texts if (root / rel).stat().st_mtime > pdf_mtime + 0.5]
        items.append(
            PreSubmitCheckItem(
                id="build_freshness",
                title="Compiled PDF Freshness",
                status="warn" if stale else "pass",
                detail=(
                    f"PDF older than {len(stale)} modified .tex file(s)"
                    if stale
                    else "Compiled PDF is up to date"
                ),
                locations=stale[:10],
            )
        )

    fail_count = sum(1 for i in items if i.status == "fail")
    warn_count = sum(1 for i in items if i.status == "warn")
    pass_count = sum(1 for i in items if i.status == "pass")
    return PreSubmitReport(
        passed=fail_count == 0,
        fail_count=fail_count,
        warn_count=warn_count,
        pass_count=pass_count,
        double_blind=eff_blind,
        venue_preset=preset_key,
        page_count=pages_val,
        word_count=total_words,
        items=items,
    )
