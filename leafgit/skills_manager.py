"""Per-repo paper writing skills (`skills/`) and standalone TikZ figure pipeline (`images/`)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from leafgit.compiler import LatexCompiler, with_vietnamese_fontenc
from leafgit.fsutil import atomic_write_text
from leafgit.orchestra import PaperOrchestra

SKILLS_DIR_NAME = "skills"
IMAGES_DIR_NAME = "images"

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


CORE_SKILLS_DIR = Path(__file__).parent / "core_skills"
SKILL_FILE = "SKILL.md"
# LeafGit's own rules for a skill, appended to it so the skill file stays as written.
NOTES_FILE = "LEAFGIT.md"
# Names used before 1.29 (and in the skill texts) for skills that now live under another name.
SKILL_ALIASES = {
    "ieee_conference": "ieee-academic-style",
    "notebooklm_research": "notebooklm-query-protocol",
    "tikz_diagram": "ieee-tikz-design-system",
    "ieee-data-visual-encoding": "ieee-scientific-data-representation",
    "ieee-rebuttal-revision": "revision-response-letter",
}
# Starter copies written into a new paper's skills/ folder for agents without the MCP server.
STARTER_SKILLS = (
    "acm_sigconf",
    "ieee_conference",
    "leafgit_remote",
    "leafgit_revise",
    "notebooklm_research",
    "scoped_inline_edit",
    "thesis_monograph",
    "tikz_diagram",
)
# PaperOrchestra stage (or a word in a worktree's name) -> skills worth attaching.
STAGE_SUGGESTIONS: dict[str, tuple[str, ...]] = {
    "materials": ("orchestra_material_gate",),
    "outline": ("orchestra_outline_graph",),
    "plotting_and_lit": ("orchestra_plot_lit_sync", "notebooklm_research", "tikz_diagram"),
    "writing": ("orchestra_section_dispatch", "ieee-academic-style"),
    "refinement": ("orchestra_review_rollback", "leafgit_revise", "self-review-orchestrator"),
}
_WORKTREE_WORDS = {
    "material": "materials",
    "outline": "outline",
    "plot": "plotting_and_lit",
    "lit": "plotting_and_lit",
    "writ": "writing",
    "draft": "writing",
    "review": "refinement",
    "revis": "refinement",
}
MAX_TURN_SKILLS = 12


@dataclass(frozen=True)
class Skill:
    """One skill: a locked Core MCP skill or a file under the paper's skills/ folder."""

    id: str
    description: str
    category: str
    path: str
    content: str

    @property
    def title(self) -> str:
        for line in _split_frontmatter(self.content)[1].splitlines():
            if line.strip():
                return line.lstrip("# ").strip()
        return self.id


def _split_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """(YAML frontmatter, body). Broken or absent frontmatter gives an empty mapping."""
    match = re.match(r"\A---\r?\n(.*?)\r?\n---\r?\n?", text, re.DOTALL)
    if not match:
        return {}, text
    try:
        meta = yaml.safe_load(match.group(1))
    except yaml.YAMLError:
        meta = None
    return (meta if isinstance(meta, dict) else {}), text[match.end() :]


@lru_cache(maxsize=1)
def load_core_skills() -> dict[str, Skill]:
    """Every locked skill shipped with LeafGit, read once, ordered by category and name."""
    skills: dict[str, Skill] = {}
    for path in sorted(CORE_SKILLS_DIR.rglob(SKILL_FILE)):
        text = path.read_text(encoding="utf-8")
        meta = _split_frontmatter(text)[0]
        notes = path.with_name(NOTES_FILE)
        if notes.is_file():
            text = f"{text.rstrip()}\n\n{notes.read_text(encoding='utf-8')}"
        skill_id = str(meta.get("name") or path.parent.name)
        skills[skill_id] = Skill(
            id=skill_id,
            description=str(meta.get("description") or ""),
            category=path.parent.parent.relative_to(CORE_SKILLS_DIR).as_posix(),
            path=path.relative_to(CORE_SKILLS_DIR).as_posix(),
            content=text,
        )
    return skills


def _clean_name(skill_name: str) -> str:
    return skill_name.removesuffix(".md").strip()


def core_skill(skill_name: str) -> Skill | None:
    """A Core skill by name or by a name it had before."""
    clean = _clean_name(skill_name)
    return load_core_skills().get(SKILL_ALIASES.get(clean, clean))


def is_locked_name(skill_name: str) -> bool:
    return core_skill(skill_name) is not None


CORE_MCP_SKILLS: dict[str, str] = {k: v.content for k, v in load_core_skills().items()}
DEFAULT_SKILLS: dict[str, str] = {
    name: CORE_MCP_SKILLS[SKILL_ALIASES.get(name, name)] for name in STARTER_SKILLS
}


def suggest_skills(stage: str | None = None, worktree: str | None = None) -> list[str]:
    """Skill names that fit the PaperOrchestra stage; the worktree's name wins over the stage."""
    words = re.split(r"[^a-z]+", (worktree or "").lower())
    for word in words:
        for prefix, found in _WORKTREE_WORDS.items():
            if word.startswith(prefix):
                return list(STAGE_SUGGESTIONS[found])
    return list(STAGE_SUGGESTIONS.get(stage or "", ()))


class SkillsManager:
    """Manages locked Core MCP skills and per-repository custom skills inside <repo>/skills/."""

    def __init__(self, repo_path: Path) -> None:
        self.repo_path = repo_path.resolve()
        self.skills_dir = self.repo_path / SKILLS_DIR_NAME

    def _safe_skill_path(self, skill_name: str) -> Path:
        clean = _clean_name(skill_name)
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
        """Populate the starter skill references into <repo>/skills/ if missing."""
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        created: list[str] = []
        for name, content in DEFAULT_SKILLS.items():
            target = self.skills_dir / f"{name}.md"
            if not target.exists():
                atomic_write_text(target, content)
                created.append(name)
        return sorted(created)

    def repo_skills(self) -> dict[str, Skill]:
        """The paper's own skills, at any depth. A folder with SKILL.md is one skill."""
        if not self.skills_dir.is_dir():
            return {}
        root = self.skills_dir.resolve()
        files = [
            p
            for p in sorted(self.skills_dir.rglob("*.md"))
            if p.is_file() and p.resolve().is_relative_to(root)
        ]
        folders = {p.parent for p in files if p.name == SKILL_FILE and p.parent != self.skills_dir}
        skills: dict[str, Skill] = {}
        for path in files:
            owner = next((d for d in (path.parent, *path.parent.parents) if d in folders), None)
            if owner is not None and path != owner / SKILL_FILE:
                continue  # A reference file of a folder skill, not a skill of its own.
            node = path.parent if owner is not None else path.with_suffix("")
            rel = node.relative_to(self.skills_dir)
            skill_id = rel.name if rel.name not in skills else rel.as_posix()
            if is_locked_name(skill_id):
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            parent = rel.parent.as_posix()
            skills[skill_id] = Skill(
                id=skill_id,
                description=str(_split_frontmatter(text)[0].get("description") or ""),
                category="" if parent == "." else parent,
                path=path.relative_to(self.repo_path).as_posix(),
                content=text,
            )
        return skills

    def list_skills(self) -> list[dict[str, Any]]:
        """List locked Core MCP skills alongside per-repo custom skills in <repo>/skills/."""
        items: list[dict[str, Any]] = []
        for scope, skills in (("core", load_core_skills()), ("repo", self.repo_skills())):
            for skill in skills.values():
                locked = scope == "core"
                items.append(
                    {
                        "id": skill.id,
                        "name": skill.id,
                        "title": skill.title,
                        "description": skill.description,
                        "category": skill.category,
                        "path": skill.path,
                        "rel_path": f"core://{skill.id}.md" if locked else skill.path,
                        "aliases": [
                            a for a, t in SKILL_ALIASES.items() if locked and t == skill.id
                        ],
                        "size": len(skill.content.encode("utf-8")),
                        "scope": scope,
                        "source": scope,
                        "locked": locked,
                    }
                )
        return items

    def find_skill(self, skill_name: str) -> Skill:
        """A Core skill (by name or old name) or one of the paper's own."""
        core = core_skill(skill_name)
        if core is not None:
            return core
        clean = _clean_name(skill_name)
        own = self.repo_skills()
        if clean in own:
            return own[clean]
        self._safe_skill_path(skill_name)
        raise FileNotFoundError(f"Skill not found: {skill_name}")

    def get_skill(self, skill_name: str) -> str:
        """Read full markdown instructions of a locked Core MCP skill or repo custom skill."""
        return self.find_skill(skill_name).content

    def _repo_file(self, skill_name: str) -> Path:
        """Where a repo skill is stored: its file if it exists, else skills/<name>.md."""
        own = self.repo_skills().get(_clean_name(skill_name))
        if own is not None:
            return self.repo_path / own.path
        return self._safe_skill_path(skill_name)

    def save_skill(self, skill_name: str, content: str) -> dict[str, Any]:
        """Create or update a per-repo custom skill (locked Core MCP skills cannot be modified)."""
        clean = _clean_name(skill_name)
        if is_locked_name(clean):
            raise PermissionError(
                f"Core MCP skill '{clean}' is locked. Save a custom repo skill name instead."
            )
        target = self._repo_file(skill_name)
        atomic_write_text(target, content)
        return {
            "name": clean,
            "rel_path": target.relative_to(self.repo_path).as_posix(),
            "bytes": len(content.encode("utf-8")),
            "source": "repo",
            "locked": False,
        }

    def delete_skill(self, skill_name: str) -> bool:
        """Delete a per-repo custom skill by name (locked Core MCP skills cannot be deleted)."""
        clean = _clean_name(skill_name)
        if is_locked_name(clean):
            raise PermissionError(f"Core MCP skill '{clean}' is locked and cannot be deleted.")
        target = self._repo_file(skill_name)
        if not target.is_file():
            return False
        target.unlink()
        return True

    def turn_context(self, skills: list[tuple[str, str]]) -> dict[str, Any]:
        """The instruction block for the (name, mode) skills attached to one chat turn.

        Unknown names raise FileNotFoundError: a turn never silently loses a skill.
        A skill attached twice counts once; the pinned mode wins over once.
        """
        chosen: dict[str, Skill] = {}
        modes: dict[str, str] = {}
        for name, mode in skills:
            skill = self.find_skill(name)
            chosen[skill.id] = skill
            if modes.get(skill.id) != "pinned":
                modes[skill.id] = mode
        if len(chosen) > MAX_TURN_SKILLS:
            raise ValueError(f"Attach at most {MAX_TURN_SKILLS} skills to one message.")
        if not chosen:
            return {"block": "", "skills": [], "modes": {}, "estimated_tokens": 0}
        parts = [f"### Skill: {s.id}\n\n{s.content.strip()}" for s in chosen.values()]
        block = (
            "[Attached skills: follow these instructions for this message]\n\n"
            + "\n\n".join(parts)
            + "\n\n[End of attached skills]"
        )
        return {
            "block": block,
            "skills": list(chosen),
            "modes": modes,
            "estimated_tokens": len(block) // 4,
        }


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
