"""The standard source tree of a paper repo: create its skeleton and report what deviates.

See docs/PROJECT_LAYOUT.md. Nothing here moves, renames or overwrites an existing file.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

from leafgit.compiler import LATEXMK_RC_NAMES, with_vietnamese_fontenc
from leafgit.fsutil import atomic_write_text
from leafgit.materials import MaterialsManager
from leafgit.overleaf_wrapper import DATA_DIR, IGNORED_DIRS, MAX_DOC_CHARS, TEXT_SUFFIXES
from leafgit.skills_manager import SkillsManager

# Root-level PDFs only: the figures in images/ are PDFs too and must be committed.
_BUILD_LINES = (
    ".leafgit/",
    ".ref/",  # PDFs of the references: publishers' files stay on this computer
    "/build/",
    "/*.pdf",
    "*.aux",
    "*.bbl",
    "*.log",
    "*.out",
    "*.toc",
    "*.lof",
    "*.lot",
    "*.blg",
    "*.fls",
    "*.fdb_latexmk",
    "*.synctex.gz",
    "*.nav",
    "*.snm",
    "*.xdv",
)
_DATA_FOLDERS = (DATA_DIR, ".paper_materials")
# A training log or a program's output in these folders is data, not a LaTeX leftover.
GITIGNORE_LINES = _BUILD_LINES + tuple(
    f"!{folder}/**/{line}"
    for folder in _DATA_FOLDERS
    for line in _BUILD_LINES
    if line.startswith("*.")
)
_BUILD_SUFFIXES = tuple(line[1:] for line in _BUILD_LINES if line.startswith("*."))
_MAX_FILE_MB, _BIG_FILE_MB = 100, 50  # GitHub refuses the first and warns about the second
_SECRET_NAMES = {
    ".env",
    ".git-credentials",
    "git-credentials",
    "credentials.json",
    "session.json",
    "storage_state.json",
    "cookies.txt",
    "cookies.json",
    "cookies.sqlite",
    "id_rsa",
    "id_ed25519",
}
_SECRET_SUFFIXES = (".pem", ".key", ".p12")
_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".pdf", ".eps", ".svg")
# Files that belong in others/ when they lie loose at the top of the repo.
_DATA_SUFFIXES = (
    ".csv",
    ".tsv",
    ".dat",
    ".json",
    ".xlsx",
    ".xls",
    ".docx",
    ".pptx",
    ".zip",
    ".tar",
    ".gz",
    ".py",
    ".ipynb",
    ".m",
    ".r",
    ".sh",
    ".mat",
    ".npy",
    ".npz",
    ".pkl",
    ".h5",
    ".parquet",
)
_SOURCE_SUFFIXES = (".tex", ".bib", ".cls", ".sty", ".bst")
# written at the top level by `lgit issue export-rebuttal`
_GENERATED_TEX = ("response_to_reviewers.tex", "manuscript_diff.tex")
_STANDARD_DIRS = {"sections", "chapters", "frontmatter", "appendices", "tables", "images", DATA_DIR}
_PLAIN_NAME = re.compile(r"[A-Za-z0-9._/+-]+")
_COMMENT = re.compile(r"(?<!\\)%.*")
_INPUT = re.compile(r"\\(?:input|include)\s*\{([^}]+)\}")
_BIB = re.compile(r"\\(bibliography|addbibresource)\s*(?:\[[^\]]*\])?\s*\{([^}]+)\}")
_GRAPHIC = re.compile(r"\\includegraphics\*?\s*(?:\[[^\]]*\])?\s*\{((?:[^{}]|\{[^{}]*\})+)\}")
_HEADING = re.compile(r"\\(chapter|section)\*?\s*[\[{]")
_GRAPHICSPATH = re.compile(r"\\graphicspath\s*\{((?:\s*\{[^}]*\})+)\s*\}")

_MAIN_TEMPLATE = r"""\documentclass{article}
\usepackage[utf8]{inputenc}
\usepackage{graphicx}
\usepackage{booktabs}
\usepackage{hyperref}

\title{@TITLE@}
\author{}

\begin{document}
\maketitle

@SECTIONS@

\bibliographystyle{plain}
\bibliography{refs}
\end{document}
"""
_PAPER_SECTIONS = ("introduction", "related_work", "methodology", "experiments", "conclusion")
_THESIS_CHAPTERS = ("introduction", "related_work", "methodology", "results", "conclusion")
_THESIS_TEMPLATE = r"""\documentclass[12pt,a4paper]{report}
\usepackage[utf8]{inputenc}
\usepackage{graphicx}
\usepackage{booktabs}
\usepackage{hyperref}

\title{@TITLE@}
\author{}

\begin{document}
\maketitle
\input{frontmatter/abstract}
\tableofcontents

@CHAPTERS@

\bibliographystyle{plain}
\bibliography{refs}
\end{document}
"""
ProjectKind = Literal["paper", "thesis"]


def _skeleton(kind: ProjectKind, title: str) -> dict[str, str]:
    """The main document of a new project (first) and the parts it imports."""
    if kind == "paper":
        imports = "\n".join(
            f"\\input{{sections/{name}}}" for name in ("abstract", *_PAPER_SECTIONS)
        )
        parts = {
            "": with_vietnamese_fontenc(_MAIN_TEMPLATE, title)
            .replace("@TITLE@", title)
            .replace("@SECTIONS@", imports),
            "sections/abstract.tex": "\\begin{abstract}\n\\end{abstract}\n",
        }
        for name in _PAPER_SECTIONS:
            heading = name.replace("_", " ").title()
            parts[f"sections/{name}.tex"] = f"\\section{{{heading}}}\n"
        return parts
    imports = "\n".join(f"\\include{{chapters/{name}}}" for name in _THESIS_CHAPTERS)
    parts = {
        "": with_vietnamese_fontenc(_THESIS_TEMPLATE, title)
        .replace("@TITLE@", title)
        .replace("@CHAPTERS@", imports),
        "frontmatter/abstract.tex": "\\begin{abstract}\n\\end{abstract}\n",
    }
    for name in _THESIS_CHAPTERS:
        parts[f"chapters/{name}.tex"] = f"\\chapter{{{name.replace('_', ' ').title()}}}\n"
    return parts


class RepoLayoutError(Exception):
    """Raised when a folder cannot hold a paper project."""


@dataclass(frozen=True)
class Finding:
    level: Literal["error", "warning"]
    path: str
    message: str

    def as_dict(self) -> dict[str, str]:
        return asdict(self)


def _require_repo(root: Path) -> Path:
    repo = root.expanduser().resolve()
    if not (repo / ".git").exists():
        raise RepoLayoutError(
            f"{repo} is not the top folder of a Git repository that LeafGit can see. "
            "Run `git init`, then `lgit register`."
        )
    return repo


def _escape_latex(text: str) -> str:
    return re.sub(r"([&%$#_{}])", r"\\\1", re.sub(r"[\\^~]", " ", text))


def init_layout(
    root: Path, title: str = "", main_tex: str = "main.tex", kind: ProjectKind = "paper"
) -> list[str]:
    """Add whatever the standard tree lacks and return what was created or extended."""
    if kind not in ("paper", "thesis"):
        raise RepoLayoutError(f"Unknown project type '{kind}'; use paper or thesis.")
    repo = _require_repo(root)
    created: list[str] = []

    def create(rel: str, content: str) -> None:
        target = repo / rel
        if not target.resolve().is_relative_to(repo):
            return  # a folder on the way is a link that leaves the repo
        if not target.exists() and not target.is_symlink():
            atomic_write_text(target, content)
            created.append(rel)

    # An existing paper keeps its own structure: no sample section or main file for it.
    if not (repo / main_tex).exists() and not any(repo.glob("*.tex")):
        heading = _escape_latex(title or repo.name.replace("_", " ").replace("-", " "))
        for rel, content in _skeleton(kind, heading).items():
            create(rel or main_tex, content)
    create("refs.bib", "")

    def folder(rel: str) -> bool:
        target = repo / rel
        if target.exists() or target.is_symlink() or not target.resolve().is_relative_to(repo):
            return False
        target.mkdir(parents=True)
        created.append(f"{rel}/")
        return True

    for rel in ("images", DATA_DIR, f"{DATA_DIR}/data"):
        folder(rel)
    materials = repo / ".paper_materials"
    if not materials.is_symlink() and (materials.is_dir() or not materials.exists()):
        if not materials.exists():
            MaterialsManager(repo).ensure_structure()
            created.append(".paper_materials/")
        folder(".paper_materials/reviews")

    gitignore = repo / ".gitignore"
    existing = gitignore.read_text(encoding="utf-8") if gitignore.is_file() else ""
    present = {line.strip() for line in existing.splitlines()}
    missing = [line for line in GITIGNORE_LINES if line not in present]
    if missing:
        sep = "\n" if existing and not existing.endswith("\n") else ""
        atomic_write_text(gitignore, existing + sep + "\n".join(missing) + "\n")
        created.append(".gitignore")

    created += [f"skills/{name}.md" for name in SkillsManager(repo).init_default_skills()]
    return created


def _git_files(repo: Path, *options: str) -> list[str]:
    cmd = ["git", "-c", f"safe.directory={repo}", "-C", str(repo), "ls-files", "-z", *options]
    proc = subprocess.run(cmd, capture_output=True, timeout=60, check=False)
    if proc.returncode != 0:
        raise RepoLayoutError(proc.stderr.decode("utf-8", errors="replace").strip())
    return [name for name in proc.stdout.decode("utf-8", errors="replace").split("\0") if name]


def _check_sizes(repo: Path, rels: list[str]) -> list[Finding]:
    """GitHub refuses large files unless Git LFS holds them."""
    large = {}
    for rel in rels:
        path = repo / rel
        if path.is_file() and (size := path.stat().st_size) > _BIG_FILE_MB * 1024 * 1024:
            large[rel] = size
    found: list[Finding] = []
    for rel, size in large.items():
        attr = ["git", "-c", f"safe.directory={repo}", "-C", str(repo), "check-attr", "filter"]
        out = subprocess.run([*attr, "--", rel], capture_output=True, timeout=60, check=False)
        if out.stdout.rstrip().endswith(b": lfs"):
            continue
        level: Literal["error", "warning"] = (
            "error" if size > _MAX_FILE_MB * 1024 * 1024 else "warning"
        )
        note = f"{size // (1024 * 1024)} MB; GitHub limits files, run `lgit repo init-lfs`"
        found.append(Finding(level, rel, note))
    return found


def _exists(repo: Path, name: str, suffixes: tuple[str, ...], folders: list[str]) -> bool:
    for folder in folders:
        base = repo / folder / name
        if base.is_file() or any(Path(f"{base}{suffix}").is_file() for suffix in suffixes):
            return True
    return False


def _check_references(repo: Path, sources: dict[str, str]) -> list[Finding]:
    """Files the sources pull in must exist."""
    folders = [""]
    for text in sources.values():
        for group in _GRAPHICSPATH.findall(text):
            folders += re.findall(r"\{([^}]*)\}", group)
    found: list[Finding] = []

    def missing(level: Literal["error", "warning"], source: str, what: str) -> None:
        found.append(Finding(level, source, f"includes '{what}', which does not exist"))

    for source, text in sources.items():
        # LaTeX resolves names from the main folder; standalone figures from their own.
        here = [Path(source).parent.as_posix()]
        wanted: list[tuple[Literal["error", "warning"], str, tuple[str, ...], list[str]]] = []
        wanted += [("error", n, (".tex",), ["", *here]) for n in _INPUT.findall(text)]
        for command, names in _BIB.findall(text):
            items = names.split(",") if command == "bibliography" else [names]
            wanted += [("error", n, (".bib",), ["", *here]) for n in items]
        # A warning: some figures come with TeX packages, such as example-image.
        wanted += [
            ("warning", n, _IMAGE_SUFFIXES, [*folders, *here]) for n in _GRAPHIC.findall(text)
        ]
        for level, raw, suffixes, where in wanted:
            name = re.sub(r"[{}]", "", raw).strip()  # `{{plot.v1}.png}`
            if not name or "\\" in name or "#" in name:
                continue  # empty or built by a macro
            if Path(name).parts[:1] == (DATA_DIR,):
                found.append(
                    Finding(
                        "error", source, f"'{name}' is in {DATA_DIR}/, which Overleaf never gets"
                    )
                )
            elif not _exists(repo, name, suffixes, where):
                missing(level, source, name)
    return found


def check_layout(root: Path, main_tex: str = "main.tex") -> list[Finding]:
    """Compare a repo with the standard tree; errors break a build or a sync."""
    repo = _require_repo(root)
    found: list[Finding] = []

    def error(path: str, message: str) -> None:
        found.append(Finding("error", path, message))

    def warning(path: str, message: str) -> None:
        found.append(Finding("warning", path, message))

    main = repo / main_tex
    if not main.is_file():
        error(main_tex, "the main document is missing")
    elif "\\documentclass" not in main.read_text(encoding="utf-8", errors="replace"):
        error(main_tex, "the main document has no \\documentclass")
    if not (repo / "refs.bib").is_file():
        warning("refs.bib", "missing; keep the bibliography in refs.bib")

    gitignore = repo / ".gitignore"
    ignored = gitignore.read_text(encoding="utf-8").split() if gitignore.is_file() else []
    if absent := [line for line in (".leafgit/", "*.aux", "*.log") if line not in ignored]:
        warning(".gitignore", f"should list {', '.join(absent)}")

    ignored_data = _git_files(
        repo, "--others", "--ignored", "--exclude-standard", "--", *_DATA_FOLDERS
    )
    for rel in ignored_data:
        # Hidden sub-folders hold LeafGit's own scratch files, which are ignored on purpose.
        inner = Path(rel).parts[1:-1]
        if not any(part.startswith(".") or part == "__pycache__" for part in inner):
            warning(rel, "ignored by Git, so it never reaches GitHub")

    tracked = set(_git_files(repo))
    if any(rel.startswith(".ref/") for rel in tracked):
        error(".ref/", "PDFs of references are committed; run: git rm -r --cached .ref")
    sources: dict[str, str] = {}
    loose_folders: dict[str, list[str]] = {}
    for rel in sorted(tracked | set(_git_files(repo, "--others", "--exclude-standard"))):
        path = repo / rel
        parts = Path(rel).parts
        name, suffix = parts[-1].lower(), path.suffix.lower()
        if not path.is_file():
            continue
        if name in _SECRET_NAMES or name.startswith(".env.") or suffix in _SECRET_SUFFIXES:
            error(rel, "looks like a secret; keep it out of the repository")
        if any(part in IGNORED_DIRS for part in parts) or parts[0] == DATA_DIR:
            continue  # data folders are free-form; only secrets matter there
        if len(parts) > 1 and parts[0] not in _STANDARD_DIRS:
            loose_folders.setdefault(parts[0], []).append(suffix)
        if len(parts) == 1 and name.endswith(_DATA_SUFFIXES) and not name.endswith(_BUILD_SUFFIXES):
            warning(rel, f"move data and scripts into {DATA_DIR}/")
        if name.endswith(_BUILD_SUFFIXES) and rel in tracked:
            warning(rel, "build output committed to Git")
        if name in LATEXMK_RC_NAMES:
            warning(rel, "latexmkrc runs code; LeafGit does not let it be edited")
        if not _PLAIN_NAME.fullmatch(rel):
            warning(rel, "use only unaccented letters, digits, '.', '_', '-' in names")
        if len(parts) == 1 and suffix == ".tex" and rel not in (main_tex, *_GENERATED_TEX):
            warning(
                rel, "move sections into sections/ (a thesis: chapters/) and figures into images/"
            )
        if len(parts) == 1 and suffix in _IMAGE_SUFFIXES and rel != f"{main.stem}.pdf":
            warning(rel, "move figures into images/")
        if suffix in TEXT_SUFFIXES:
            text = path.read_text(encoding="utf-8", errors="replace")
            if len(text) > MAX_DOC_CHARS:
                error(rel, "larger than Overleaf's 2 MB limit, so it is never pushed")
            if suffix == ".tex":
                sources[rel] = _COMMENT.sub("", text)
    for folder, suffixes in sorted(loose_folders.items()):
        if not any(suffix in _SOURCE_SUFFIXES for suffix in suffixes):
            warning(f"{folder}/", f"move it into {DATA_DIR}/ (figures: images/)")
    if heading := _HEADING.search(sources.get(main_tex, "")):
        folder = "chapters/" if heading[1] == "chapter" else "sections/"
        warning(main_tex, f"keep each {heading[1]} in its own file in {folder} and import it")
    committed = sorted(tracked | set(_git_files(repo, "--others", "--exclude-standard")))
    return found + _check_sizes(repo, committed) + _check_references(repo, sources)


def check_report(root: Path, main_tex: str = "main.tex") -> dict[str, Any]:
    """check_layout as plain data for agents."""
    found = check_layout(root, main_tex)
    return {
        "ok": not any(f.level == "error" for f in found),
        "findings": [f.as_dict() for f in found],
    }
