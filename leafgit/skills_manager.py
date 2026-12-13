"""Per-repo paper writing skills (`skills/`) and standalone TikZ figure pipeline (`images/`)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from leafgit.compiler import LatexCompiler, with_vietnamese_fontenc
from leafgit.fsutil import atomic_write_text
from leafgit.orchestra import PaperOrchestra

SKILLS_DIR_NAME = "skills"
IMAGES_DIR_NAME = "images"

DEFAULT_SKILLS: dict[str, str] = {
    "ieee_conference": (
        "# IEEE Conference / Journal Writing Skill\n\n"
        "## Mandatory Rules\n"
        "- Use `IEEEtran` two-column format (`\\documentclass[conference]{IEEEtran}`).\n"
        "- Keep Abstract under 200 words, self-contained with quantitative highlights.\n"
        "- Every figure MUST be standalone TikZ in `images/<name>.tex`, compiled to "
        "`images/<name>.pdf`, and included via "
        "`\\includegraphics[width=\\columnwidth]{images/<name>.pdf}`.\n"
        "- Verify every `\\cite{...}` via `verify_citations()` and `read_cited_paper()`.\n"
    ),
    "acm_sigconf": (
        "# ACM SIGCONF Writing Skill\n\n"
        "## Mandatory Rules\n"
        "- Use `acmart` (`\\documentclass[sigconf]{acmart}`) with CCS concepts and keywords.\n"
        "- Include explicit Threat Model / Ethics / Limitations section when applicable.\n"
        "- Store all TikZ figures in `images/` compiled to PDF and imported in `main.tex`.\n"
    ),
    "thesis_monograph": (
        "# Thesis / Dissertation Monograph Skill\n\n"
        "## Mandatory Rules\n"
        "- One file per chapter in `chapters/`, each imported from `main.tex` with "
        "`\\include{chapters/<name>}`; keep the mathematical notation consistent.\n"
        "- ALL figures (TikZ diagrams, plots, photos) MUST live in `images/`, compiled "
        "standalone to PDF, and imported with `width=0.85\\linewidth`.\n"
        "- Maintain Nomenclature / Acronyms and verify all `\\ref` & `\\eqref` links.\n"
    ),
    "tikz_diagram": (
        "# Official TikZ Standalone Diagram Skill\n\n"
        "## Mandatory Rules\n"
        "1. NEVER inline huge TikZ code blocks inside `main.tex`.\n"
        "2. Create standalone `images/<figure_name>.tex` using "
        "`\\documentclass[tikz,border=2pt]{standalone}` with libraries "
        "`arrows.meta,positioning,shapes.geometric,calc,fit,backgrounds`.\n"
        "3. Compile `images/<figure_name>.tex` -> `images/<figure_name>.pdf` via "
        "`create_and_compile_tikz_figure(...)`.\n"
        "4. Import compiled PDF into `main.tex` (or thesis chapters) with "
        "`\\columnwidth` (two-column) or `0.85\\linewidth` (single-column / thesis).\n"
    ),
    "leafgit_remote": (
        "# LeafGit Remote-Session Sync Skill (`/leafgit-remote`)\n\n"
        "## Mandatory Protocol when `/leafgit-remote` is Invoked\n"
        "1. Immediately call MCP tool `bind_remote_session(provider, session_title, "
        "remote_url, native_session_id, model_name)` so this live session is mapped in "
        "real time to LeafGit Web UI Tab 5 and "
        "`.paper_materials/agent_sessions/active_remotes.json`.\n"
        "2. If the user also ran `/remote-control` (Claude Web / Antigravity Web), pass that "
        "official remote URL in `remote_url` so both Web UIs stay linked simultaneously.\n"
        "3. After every substantive LaTeX edit or milestone, call `push_remote_turn(...)` "
        "(or rely on the installed Claude Code Hook) to stream progress live to LeafGit.\n"
    ),
    "scoped_inline_edit": (
        "# LeafGit Scoped Inline Edit Skill (`apply_scoped_edit`)\n\n"
        "## Strict Zero-Collateral Rule\n"
        "1. When given a `Scoped Edit` task (`edit_id`), call `get_scoped_edit_task(edit_id)` "
        "to inspect the locked span (`file_path:start_line..end_line`) and read-only context.\n"
        "2. NEVER call `write_latex_file` on the whole document for a scoped edit.\n"
        "3. Revise ONLY the locked `original_latex` snippet while preserving surrounding "
        "macros, labels, citations, and formatting.\n"
        "4. Submit the revision via `apply_scoped_edit(edit_id, replacement_latex, explanation)` "
        "— LeafGit enforces a hard line-slice lock so lines outside the highlight cannot change.\n"
    ),
    "leafgit_revise": (
        "# LeafGit Deep Reviewer Revision Skill (`/leafgit-revise`)\n\n"
        "## Strict Zero-Hallucination & Pinpoint Revision Protocol\n"
        "1. Call `ingest_and_parse_review(review_file)` to parse every reviewer comment into "
        "structured items (`R1-C1`, `R1-C2`, ...) classified as `text_edit`, `experiment_needed`, "
        "`figure_table`, or `rebuttal_only`.\n"
        "2. For `text_edit` items: locate exact lines via `grep_project`/`read_latex_file`, "
        "call `create_review_scoped_edit(review_file, item_id, file_path, start_line, end_line, "
        "instruction)`, then submit ONLY the locked slice via `apply_scoped_edit`.\n"
        "3. For `experiment_needed` items: NEVER fabricate numbers. Check "
        "`.paper_materials/02_experimental_logs/` via `orchestra_get_materials()`. If data is "
        "missing, call `update_review_item(..., status='needs_experiment', experiment_spec=...)`.\n"
        "4. For `figure_table` items: generate standalone TikZ via "
        "`create_and_compile_tikz_figure` and insert via `apply_scoped_edit`.\n"
        "5. After addressing items, call `export_rebuttal_letter()` to generate point-by-point "
        "Markdown and LaTeX rebuttal letters.\n"
    ),
    "notebooklm_research": (
        "# LeafGit NotebookLM Grounded Research Skill (`notebooklm-py`)\n\n"
        "## Purpose (Token-Saving & Zero-Hallucination Grounding)\n"
        "Each LeafGit paper repository binds 1-to-1 to a dedicated Google NotebookLM notebook "
        "containing all reference PDFs, arXiv papers, and background notes. Querying NotebookLM "
        "via `notebooklm-py` returns concise, source-cited facts and saves 80-95% tokens.\n\n"
        "## Mandatory Agent Protocol\n"
        "1. **Check Binding:** Always call `notebooklm_status()` before drafting Related Work, "
        "Baseline Comparisons, Method justifications, or Reviewer Rebuttals.\n"
        "2. **Never create or choose a notebook:** If none is bound, ask the author to link one "
        "(`lgit link notebooklm`, or Settings > Active paper), and keep writing from local "
        "references meanwhile (rule 5). Never create notebooks or Overleaf projects. Use "
        "`notebooklm_sync_sources(sync_bib_urls=True)` to push arXiv/DOI URLs from `refs.bib`.\n"
        "3. **Query Instead of Dumping Raw PDFs:** Call `notebooklm_query(question)` with "
        "focused questions (exact baseline numbers, dataset splits, equations, limitations). "
        "Repeated questions are served instantly from `.paper_materials/"
        "notebooklm_cache.json`.\n"
        "4. **Verify Citations Before Writing LaTeX:** NEVER invent a `\\cite{...}` key. Cross-"
        "check every retrieved paper against `refs.bib` via `list_references()` and "
        "`verify_citations()`, and enrich missing BibTeX via `enrich_bib_metadata()`.\n"
        "5. **When NotebookLM is unavailable:** never stop writing. `notebooklm_query` then "
        "returns the local `.bib` entries and `materials/REFERENCES.md` with a `degraded` "
        "reason: use only what those files say, tell the author the reason once, and suggest "
        "signing in again in Settings > Accounts.\n"
    ),
}

CORE_MCP_SKILLS: dict[str, str] = dict(DEFAULT_SKILLS)

_STANDALONE_DOC_TEMPLATE = r"""\documentclass[tikz,border=2pt]{standalone}
\usepackage{amsmath,amssymb}
\usetikzlibrary{arrows.meta,positioning,shapes.geometric,calc,fit,backgrounds}

\begin{document}
__DOC_BODY__
\end{document}
"""

_STANDALONE_TEMPLATE = _STANDALONE_DOC_TEMPLATE.replace(
    "__DOC_BODY__",
    "\\begin{tikzpicture}[>=Stealth, node distance=1.2cm, font=\\small]\n"
    "__TIKZ_BODY__\n"
    "\\end{tikzpicture}",
)


def _render_standalone_tikz(tikz_code: str) -> str:
    """Wrap TikZ snippets into a standalone LaTeX document without double-wrapping."""
    return with_vietnamese_fontenc(_wrap_tikz(tikz_code), tikz_code)


def _wrap_tikz(tikz_code: str) -> str:
    body = tikz_code.strip()
    if r"\documentclass" in body:
        return body + "\n"
    if r"\begin{tikzpicture}" in body:
        return _STANDALONE_DOC_TEMPLATE.replace("__DOC_BODY__", body)
    return _STANDALONE_TEMPLATE.replace("__TIKZ_BODY__", body)


class SkillsManager:
    """Manages locked Core MCP skills and per-repository custom skills inside <repo>/skills/."""

    def __init__(self, repo_path: Path) -> None:
        self.repo_path = repo_path.resolve()
        self.skills_dir = self.repo_path / SKILLS_DIR_NAME

    def _safe_skill_path(self, skill_name: str) -> Path:
        clean = skill_name.removesuffix(".md").strip()
        if (
            not clean
            or clean in {".", ".."}
            or "/" in clean
            or "\\" in clean
            or ".." in clean
            or "\x00" in clean
        ):
            raise ValueError(f"Unsafe skill name: {skill_name}")
        target = self.skills_dir / f"{clean}.md"
        if not target.resolve().is_relative_to(self.skills_dir.resolve()):
            raise ValueError(f"Unsafe skill name: {skill_name}")
        return target

    def init_default_skills(self) -> list[str]:
        """Populate default core skill references into <repo>/skills/ if missing."""
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        created: list[str] = []
        for name, content in CORE_MCP_SKILLS.items():
            target = self.skills_dir / f"{name}.md"
            if not target.exists():
                atomic_write_text(target, content)
                created.append(name)
        return sorted(created)

    def list_skills(self) -> list[dict[str, Any]]:
        """List locked Core MCP skills alongside per-repo custom skills in <repo>/skills/."""
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        for name, content in sorted(CORE_MCP_SKILLS.items()):
            first_line = content.splitlines()
            title = first_line[0].lstrip("# ").strip() if first_line else name
            items.append(
                {
                    "name": name,
                    "title": title,
                    "rel_path": f"core://{name}.md",
                    "size": len(content.encode("utf-8")),
                    "source": "core",
                    "locked": True,
                }
            )
            seen.add(name)

        if self.skills_dir.exists():
            for path in sorted(self.skills_dir.glob("*.md")):
                if path.stem in seen:
                    continue
                first_line = path.read_text(encoding="utf-8", errors="replace").splitlines()
                title = first_line[0].lstrip("# ").strip() if first_line else path.stem
                items.append(
                    {
                        "name": path.stem,
                        "title": title,
                        "rel_path": path.relative_to(self.repo_path).as_posix(),
                        "size": path.stat().st_size,
                        "source": "repo",
                        "locked": False,
                    }
                )
        return items

    def get_skill(self, skill_name: str) -> str:
        """Read full markdown instructions of a locked Core MCP skill or repo custom skill."""
        clean = skill_name.removesuffix(".md").strip()
        if clean in CORE_MCP_SKILLS:
            return CORE_MCP_SKILLS[clean]
        target = self._safe_skill_path(skill_name)
        if not target.is_file():
            raise FileNotFoundError(f"Skill not found: {skill_name}")
        return target.read_text(encoding="utf-8", errors="replace")

    def save_skill(self, skill_name: str, content: str) -> dict[str, Any]:
        """Create or update a per-repo custom skill (locked Core MCP skills cannot be modified)."""
        target = self._safe_skill_path(skill_name)
        if target.stem in CORE_MCP_SKILLS:
            raise PermissionError(
                f"Core MCP skill '{target.stem}' is locked. Save a custom repo skill name instead."
            )
        atomic_write_text(target, content)
        return {
            "name": target.stem,
            "rel_path": target.relative_to(self.repo_path).as_posix(),
            "bytes": len(content.encode("utf-8")),
            "source": "repo",
            "locked": False,
        }

    def delete_skill(self, skill_name: str) -> bool:
        """Delete a per-repo custom skill by name (locked Core MCP skills cannot be deleted)."""
        target = self._safe_skill_path(skill_name)
        if target.stem in CORE_MCP_SKILLS:
            raise PermissionError(
                f"Core MCP skill '{target.stem}' is locked and cannot be deleted."
            )
        if not target.is_file():
            return False
        target.unlink()
        return True


def create_and_compile_tikz_figure(
    repo_path: Path,
    figure_name: str,
    tikz_code: str,
    layout: str = "two_column",
    caption: str = "",
    engine: str = "pdflatex",
) -> dict[str, Any]:
    """Create standalone images/<figure_name>.tex, compile to PDF, return import snippet."""
    clean = figure_name.removesuffix(".tex").strip()
    if (
        not clean
        or clean in {".", ".."}
        or clean.startswith("-")
        or "/" in clean
        or "\\" in clean
        or ".." in clean
        or "\x00" in clean
    ):
        raise ValueError(f"Unsafe figure name: {figure_name}")

    root = repo_path.resolve()
    images_dir = root / IMAGES_DIR_NAME
    images_dir.mkdir(parents=True, exist_ok=True)

    tex_path = images_dir / f"{clean}.tex"
    if not tex_path.resolve().is_relative_to(images_dir.resolve()):
        raise ValueError(f"Unsafe figure name: {figure_name}")
    tex_source = _render_standalone_tikz(tikz_code)
    atomic_write_text(tex_path, tex_source)

    result = LatexCompiler().compile(project_dir=images_dir, main_tex=tex_path.name, engine=engine)
    pdf_rel = f"{IMAGES_DIR_NAME}/{clean}.pdf"
    width = r"\columnwidth" if layout == "two_column" else r"0.85\linewidth"
    label = f"fig:{clean}"
    cap = caption or clean.replace("_", " ").title()
    snippet = (
        "\\begin{figure}[t]\n"
        "  \\centering\n"
        f"  \\includegraphics[width={width}]{{{pdf_rel}}}\n"
        f"  \\caption{{{cap}}}\n"
        f"  \\label{{{label}}}\n"
        "\\end{figure}\n"
    )

    if result.success:
        PaperOrchestra(root).register_figure(
            path=pdf_rel,
            caption=cap,
            source_script=f"{IMAGES_DIR_NAME}/{clean}.tex",
        )

    return {
        "success": result.success,
        "tex_path": f"{IMAGES_DIR_NAME}/{clean}.tex",
        "pdf_path": pdf_rel if result.success else None,
        "latex_snippet": snippet if result.success else "",
        "errors": [e.model_dump() for e in result.errors],
        "duration_ms": result.duration_ms,
    }
