"""Per-repo paper writing skills (`skills/`) and standalone TikZ figure pipeline (`images/`)."""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

import yaml

from leafgit.compiler import LatexCompiler, with_vietnamese_fontenc
from leafgit.fsutil import atomic_write_text, one_writer
from leafgit.orchestra import PaperOrchestra

if TYPE_CHECKING:
    from leafgit.worktree_registry import WorktreeRecord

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
THESIS_SKILL = "thesis-chapter-orchestrator"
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
# Folders of tools that may land in skills/ and hold nothing an agent should follow.
NOT_SKILLS = {".git", ".venv", "__pycache__", "node_modules"}
NOT_UTF8 = re.compile(r"[\ud800-\udfff]")  # what Python makes of such bytes in a file name


class SkillChanged(Exception):
    """The file is no longer the one that was opened: saving would lose somebody's change."""


@dataclass(frozen=True)
class Skill:
    """One skill: a locked Core MCP skill or a file under the paper's skills/ folder."""

    id: str
    description: str
    category: str
    path: str
    content: str
    # The rest is for the paper's own skills. `worktree` names the worktree that holds a version
    # main does not have yet ("" for the paper's main folder).
    file: Path = Path()
    worktree: str = ""
    sha: str = ""
    problem: str = ""

    @property
    def node(self) -> str:
        """The skill in the tree: its folder, or its own file."""
        path = PurePosixPath(self.path)
        return path.parent.as_posix() if _is_skill_file(path) else self.path

    @property
    def title(self) -> str:
        for line in _split_frontmatter(self.content)[1].splitlines():
            if line.strip():
                return line.lstrip("# ").strip()
        return self.id


# The lines between --- at the top. A byte order mark may come first (Notepad writes one).
FRONTMATTER = re.compile(r"\A(\ufeff?---[ \t]*\r?\n)(.*?\r?\n)??(---[ \t]*(?:\r?\n|\Z))", re.DOTALL)


def _split_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """(YAML frontmatter, body). Broken or absent frontmatter gives an empty mapping."""
    match = FRONTMATTER.match(text)
    if not match:
        return {}, text.removeprefix("\ufeff")
    try:
        meta = yaml.safe_load(match.group(2) or "")
    except yaml.YAMLError:
        meta = None
    return (meta if isinstance(meta, dict) else {}), text[match.end() :]


def _is_skill_file(path: PurePosixPath) -> bool:
    """`skills/<folder>/SKILL.md`, in any case: people and agents write `skill.md` as well."""
    return path.name.lower() == SKILL_FILE.lower() and len(path.parts) > 2


def file_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@lru_cache(maxsize=1024)
def _read_skill(path: str, _stamp: tuple[int, ...]) -> tuple[str, str, str, str]:
    """(text, hash, description, problem) of a skill file, read again only when it changed."""
    data = Path(path).read_bytes()
    text = data.decode("utf-8", errors="replace")
    meta, body = _split_frontmatter(text)
    problem = ""
    if not text.strip():
        problem = "The file is empty."
    elif not meta and re.match(r"\ufeff?---[ \t]*\r?\n\s*[\w-]+\s*:", text):
        problem = "The lines between --- at the top cannot be read, so its description is lost."
    elif not body.strip():
        problem = "There are no instructions below the description."
    return text, file_hash(data), str(meta.get("description") or ""), problem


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


def suggest_skills(
    stage: str | None = None, worktree: str | None = None, *, thesis: bool = False
) -> list[str]:
    """Skill names that fit the PaperOrchestra stage; the worktree's name wins over the stage.

    A thesis gets the way into its own group first: it says which paper skills help with what.
    """
    if thesis:
        return [THESIS_SKILL, *suggest_skills(stage, worktree)]
    words = re.split(r"[^a-z]+", (worktree or "").lower())
    for word in words:
        for prefix, found in _WORKTREE_WORDS.items():
            if word.startswith(prefix):
                return list(STAGE_SUGGESTIONS[found])
    return list(STAGE_SUGGESTIONS.get(stage or "", ()))


class SkillsManager:
    """Manages locked Core MCP skills and per-repository custom skills inside <repo>/skills/."""

    def __init__(self, repo_path: Path, worktree: WorktreeRecord | None = None) -> None:
        self.repo_path = repo_path.resolve()
        self.skills_dir = self.repo_path / SKILLS_DIR_NAME
        self.worktree = worktree

    @classmethod
    def at(cls, repo_path: Path, worktree_id: str | None = None) -> SkillsManager:
        """The skills as a worktree sees them (None: the active one), else the main folder."""
        from leafgit.worktree_manager import WorktreeError, resolve_workspace_path
        from leafgit.worktree_registry import WorktreeRegistryError

        try:
            return cls(repo_path, resolve_workspace_path(repo_path, worktree_id)[2])
        except (WorktreeError, WorktreeRegistryError):
            return cls(repo_path)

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

    @property
    def workspace(self) -> Path:
        """The worktree's folder, or the main one."""
        if self.worktree is None:
            return self.repo_path
        return (self.repo_path / self.worktree.rel_path).resolve()

    def files(self) -> dict[str, tuple[Path, str]]:
        """`skills/...` -> (file, worktree) of every file, as the agent should see it.

        A worktree starts with a copy of main's skills that soon is an old one. Its version counts
        only where the worktree itself changed the file and main does not hold the change yet.
        """
        found: dict[str, tuple[Path, str]] = {}
        root = self.skills_dir.resolve()
        for folder, dirs, names in os.walk(self.skills_dir):
            dirs[:] = [d for d in dirs if d not in NOT_SKILLS]
            for name in names:
                path = Path(folder, name)
                if name.startswith(".") and not name.lower().endswith(".md"):
                    continue
                if path.is_file() and path.resolve().is_relative_to(root):
                    found[path.relative_to(self.repo_path).as_posix()] = (path, "")
        if self.worktree is not None:
            from leafgit.worktree_manager import WorktreeError
            from leafgit.worktree_merge import unmerged_files

            record, root = self.worktree, (self.workspace / SKILLS_DIR_NAME).resolve()
            try:
                changed = unmerged_files(
                    self.repo_path, record.rel_path, record.branch, SKILLS_DIR_NAME
                )
            except (WorktreeError, OSError):
                changed = []
            for rel in changed:
                path = self.workspace / rel
                if path.resolve().is_relative_to(root) and not NOT_SKILLS & set(Path(rel).parts):
                    found[rel] = (path, record.name)
        # A name that is not UTF-8 (an old ZIP from Windows) cannot be shown or sent anywhere.
        names = sorted((rel for rel in found if not NOT_UTF8.search(rel)), key=PurePosixPath)
        return {rel: found[rel] for rel in names}

    def scan(
        self, listed: dict[str, tuple[Path, str]] | None = None
    ) -> tuple[dict[str, Skill], list[Skill]]:
        """(the paper's own skills, the files that carry the name of a Core skill)."""
        files = {
            PurePosixPath(rel): where
            for rel, where in (self.files() if listed is None else listed).items()
            if rel.lower().endswith(".md")
        }
        # A folder has one skill file; `SKILL.md` wins over another spelling beside it.
        heads: dict[PurePosixPath, PurePosixPath] = {}
        for path in files:
            if _is_skill_file(path) and (path.name == SKILL_FILE or path.parent not in heads):
                heads[path.parent] = path
        nodes: dict[PurePosixPath, PurePosixPath] = {}
        for path in files:
            owner = next((d for d in path.parents if d in heads), None)
            if owner is not None and path != heads[owner]:
                continue  # A reference file of a folder skill, not a skill of its own.
            node = owner if owner is not None else path.with_suffix("")
            nodes[path] = node.relative_to("skills")
        # The plain name goes to a skill at the top of skills/, else to the first one that has it.
        top = {node.name for node in nodes.values() if len(node.parts) == 1}
        skills: dict[str, Skill] = {}
        shadowed: list[Skill] = []
        for path, node in nodes.items():
            file, worktree = files[path]
            try:
                stat = file.stat()
                stamp = (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino)
                text, sha, description, problem = _read_skill(str(file), stamp)
            except OSError:
                continue  # Deleted or closed to us since it was listed.
            names = [node.as_posix(), path.as_posix()]
            if len(node.parts) == 1 or node.name not in top:
                names.insert(0, node.name)
            skill_id = next(name for name in names if name not in skills)
            category = node.parent.as_posix()
            skill = Skill(
                id=skill_id,
                description=description,
                category="" if category == "." else category,
                path=path.as_posix(),
                content=text,
                file=file,
                worktree=worktree,
                sha=sha,
                problem=problem,
            )
            if is_locked_name(node.name):
                shadowed.append(skill)
            else:
                skills[skill_id] = skill
        return skills, shadowed

    def repo_skills(self) -> dict[str, Skill]:
        """The paper's own skills, at any depth. A folder with SKILL.md is one skill."""
        return self.scan()[0]

    def list_skills(self, own: dict[str, Skill] | None = None) -> list[dict[str, Any]]:
        """List locked Core MCP skills alongside per-repo custom skills in <repo>/skills/."""
        items: list[dict[str, Any]] = []
        for scope, skills in (
            ("core", load_core_skills()),
            ("repo", self.repo_skills() if own is None else own),
        ):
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
                        "worktree": skill.worktree,
                        "hash": skill.sha,
                        "problem": skill.problem,
                    }
                )
        return items

    def find_skill(self, skill_name: str) -> Skill:
        """A Core skill (by name or old name) or one of the paper's own."""
        core = core_skill(skill_name)
        if core is not None:
            return core
        own = self._own(skill_name)
        if own is not None:
            return own
        self._safe_skill_path(skill_name)
        raise FileNotFoundError(f"Skill not found: {skill_name}")

    def _own(self, skill_name: str) -> Skill | None:
        """A skill of the paper by its name, or by its path when two have the same name."""
        clean = _clean_name(skill_name)
        skills = self.repo_skills()
        nodes = (f"skills/{clean}", f"skills/{clean}.md")
        by_path = (s for s in skills.values() if s.node in nodes)
        return skills.get(skill_name) or skills.get(clean) or next(by_path, None)

    def get_skill(self, skill_name: str) -> str:
        """Read full markdown instructions of a locked Core MCP skill or repo custom skill."""
        return self.find_skill(skill_name).content

    def skill_rel_path(self, skill_name: str, folder: str = "") -> str:
        """Where a skill is stored: its file if it exists, else skills/<name>.md, or
        skills/<folder>/<name>/SKILL.md when a folder is given."""
        if folder.strip("/ "):
            from leafgit.skill_files import safe_rel

            node = safe_rel(f"{folder}/{_clean_name(skill_name)}")
            own = self._own(node.removeprefix("skills/"))
            return own.path if own else f"{node}/{SKILL_FILE}"
        own = self._own(skill_name)
        if own is not None:
            return own.path
        return self._safe_skill_path(skill_name).relative_to(self.repo_path).as_posix()

    @one_writer(lambda self, *_args, **_more: self.repo_path)
    def save_skill(
        self,
        skill_name: str,
        content: str,
        *,
        folder: str = "",
        expected: str | None = None,
    ) -> dict[str, Any]:
        """Create or update a per-repo custom skill (locked Core MCP skills cannot be modified).

        In a worktree everything is saved there and reaches main with the merge.
        `expected` is the hash of the version that was opened: another one raises SkillChanged.
        """
        clean = _clean_name(skill_name)
        if is_locked_name(PurePosixPath(clean).name):
            raise PermissionError(
                f"Core MCP skill '{clean}' is locked. Save a custom repo skill name instead."
            )
        rel = self.skill_rel_path(skill_name, folder)
        held = self.files().get(rel)
        current = held[0] if held else self.repo_path / rel
        if expected is not None:
            now = file_hash(current.read_bytes()) if current.is_file() else ""
            if now != expected:
                raise SkillChanged(f"{rel} changed since you opened it.")
        target, top = self.workspace / rel, self.workspace / SKILLS_DIR_NAME
        if not target.resolve().is_relative_to(top.resolve()):
            raise ValueError(f"Unsafe skill name: {skill_name}")
        atomic_write_text(target, content)
        return {
            "name": clean,
            "rel_path": rel,
            "bytes": len(content.encode("utf-8")),
            "source": "repo",
            "locked": False,
            "hash": file_hash(content.encode("utf-8")),
        }

    def delete_skill(self, skill_name: str, *, whole: bool = False) -> bool:
        """Delete a per-repo custom skill by name (locked Core MCP skills cannot be deleted).

        A folder skill with further files goes only with `whole`: without its SKILL.md they
        would turn into skills of their own.
        """
        from leafgit import skill_files

        clean = _clean_name(skill_name)
        if is_locked_name(clean):
            raise PermissionError(f"Core MCP skill '{clean}' is locked and cannot be deleted.")
        own = self._own(skill_name)
        if own is None:
            self._safe_skill_path(skill_name)
            return False
        files = [f["path"] for f in skill_files.what_goes(self, own.node)]
        if len(files) > 1 and not whole:
            raise ValueError(f"Skill '{clean}' has further files: {', '.join(files)}")
        skill_files.delete(self, own.node, files)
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
            + (
                f"LeafGit chose {', '.join(auto)} from the wording of the message, not the author. "
                "Use what helps with it, and leave the rest.\n\n"
                if (auto := [name for name in chosen if modes[name] == "auto"])
                else ""
            )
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
