"""Local TeX Live compiler runner and compact log parser."""

from __future__ import annotations

import contextlib
import io
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
import unicodedata
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

SUPPORTED_ENGINES = {"pdflatex", "xelatex", "lualatex", "latexmk"}

_FILE_LINE_ERR_RE = re.compile(r"^(?:\./)?([^\s:]+\.(?:tex|sty|cls|bib)):(\d+):\s*(.+)$")
_BANG_ERR_RE = re.compile(r"^!\s*(.+)$")
_LINE_NUM_RE = re.compile(r"^l\.(\d+)\b")
_WARNING_RE = re.compile(r"^(?:LaTeX|Package\s+\S+)\s+Warning:\s*(.+)$")
_INPUT_LINE_RE = re.compile(r"on input line (\d+)")
# Text past the margin is not a "Warning:" line, yet reviewers see it.
_OVERFULL_RE = re.compile(r"^Overfull \\[hv]box .*")
_BOX_LINE_RE = re.compile(r"at lines? (\d+)")


LATEXMK_RC_NAMES = {".latexmkrc", "latexmkrc"}  # latexmk executes these as Perl
_LATEXMK_ENGINE_FLAG = {"pdflatex": "-pdf", "xelatex": "-pdfxe", "lualatex": "-pdflua"}
# Added in front of the document at compile time only; the sources stay as the author wrote
# them. `cleveref` must come after `hyperref`, hence the first hook.
_HIGHLIGHT = (
    r"\AddToHook{package/cleveref/before}{\RequirePackage{hyperref}}"
    r"\AddToHook{begindocument/before}{\RequirePackage{hyperref}"
    r"\hypersetup{colorlinks=true}\RequirePackage{bookmark}}"
)


class CompileErrorItem(BaseModel):
    """Single parsed LaTeX error or warning."""

    file: str | None = None
    line: int | None = None
    message: str
    severity: Literal["error", "warning"] = "error"


class ReviseDiffOptions(BaseModel):
    """Options for compiling a colored latexdiff PDF against a locked submission baseline."""

    baseline_sha: str
    color_hex: str = "#1d4ed8"
    show_deletions: bool = False


class CompileResult(BaseModel):
    """Structured result of a local LaTeX compilation."""

    success: bool
    pdf_path: str | None = None
    engine: str
    duration_ms: int
    mode: Literal["clean", "revise"] = "clean"
    errors: list[CompileErrorItem] = Field(default_factory=list)
    warnings: list[CompileErrorItem] = Field(default_factory=list)
    raw_log_excerpt: str = ""


# Letters that need the Vietnamese font encoding: pdflatex rejects them otherwise.
_VIETNAMESE_RE = re.compile("[\u0102\u0103\u0110\u0111\u01a0\u01a1\u01af\u01b0\u1ea0-\u1ef9]")


def with_vietnamese_fontenc(document: str, text: str) -> str:
    """Add the T5 font encoding to `document` when `text` has Vietnamese letters."""
    if not _VIETNAMESE_RE.search(unicodedata.normalize("NFC", text)) or "{fontenc}" in document:
        return document
    return re.sub(r"(\\documentclass[^\n]*\n)", r"\1\\usepackage[T5]{fontenc}\n", document, count=1)


# Vietnamese letters (precomposed) that the default font encoding cannot print.
_VIETNAMESE_ERR_RE = re.compile(
    r"Unicode character .*\(U\+(010[23]|011[01]|01A[01F]|01B0|1E[A-F][0-9A-F])\)"
)
_VIETNAMESE_HINT = " [Vietnamese text: add \\usepackage[T5]{fontenc} to the preamble]"


def parse_latex_log(log_text: str) -> tuple[list[CompileErrorItem], list[CompileErrorItem]]:
    """Parse TeX/LaTeX stdout or .log text into compact structured errors and warnings."""
    errors: list[CompileErrorItem] = []
    warnings: list[CompileErrorItem] = []
    lines = log_text.splitlines()

    idx = 0
    while idx < len(lines):
        line = lines[idx].strip()

        fl_match = _FILE_LINE_ERR_RE.match(line)
        if fl_match:
            errors.append(
                CompileErrorItem(
                    file=fl_match.group(1),
                    line=int(fl_match.group(2)),
                    message=fl_match.group(3).strip(),
                    severity="error",
                )
            )
            idx += 1
            continue

        bang_match = _BANG_ERR_RE.match(line)
        if bang_match:
            err_line: int | None = None
            if idx + 1 < len(lines):
                ln_match = _LINE_NUM_RE.match(lines[idx + 1].strip())
                if ln_match:
                    err_line = int(ln_match.group(1))
            errors.append(
                CompileErrorItem(
                    file=None,
                    line=err_line,
                    message=bang_match.group(1).strip(),
                    severity="error",
                )
            )
            idx += 1
            continue

        if _OVERFULL_RE.match(line):
            at = _BOX_LINE_RE.search(line)
            warnings.append(
                CompileErrorItem(
                    file=None,
                    line=int(at.group(1)) if at else None,
                    message=line,
                    severity="warning",
                )
            )

        warn_match = _WARNING_RE.match(line)
        if warn_match:
            msg = warn_match.group(1).strip()
            line_match = _INPUT_LINE_RE.search(msg)
            warnings.append(
                CompileErrorItem(
                    file=None,
                    line=int(line_match.group(1)) if line_match else None,
                    message=msg,
                    severity="warning",
                )
            )

        idx += 1

    for item in errors:
        if _VIETNAMESE_ERR_RE.search(item.message):
            item.message += _VIETNAMESE_HINT
    return errors, warnings


# Files a LaTeX run leaves beside the sources. `.bbl` is handled apart: with no `.bib` it may be
# the only bibliography the paper has.
BUILD_SUFFIXES = (
    ".aux", ".blg", ".bcf", ".run.xml", ".fdb_latexmk", ".fls", ".log", ".out", ".toc", ".lof",
    ".lot", ".nav", ".snm", ".vrb", ".xdv", ".dvi", ".synctex.gz", ".synctex", ".idx", ".ind",
    ".ilg", ".glo", ".gls", ".glg", ".acn", ".acr", ".alg", ".lol", ".brf", ".auxlock",
)  # fmt: skip
BUILD_DIR = "build"  # every build output goes here, so the sources stay clean
_CLEAN_SKIP_DIRS = {
    ".git", ".agents", ".claude", ".leafgit", ".paper_materials", "skills", "others",
    "__pycache__", ".venv", "node_modules",
}  # fmt: skip


def build_dir(project_dir: Path) -> Path:
    """The folder where a compile writes its PDF, log, aux and SyncTeX files."""
    return project_dir.resolve() / BUILD_DIR


def _build_file(project_dir: Path, main_tex: str, suffix: str) -> Path:
    """`build/<name><suffix>`; an older build beside the sources is used until a new one exists."""
    root = project_dir.resolve()
    new = root / BUILD_DIR / (Path(main_tex).stem + suffix)
    old = (root / main_tex).with_suffix(suffix)
    return old if not new.exists() and old.exists() else new


def pdf_path_for(project_dir: Path, main_tex: str) -> Path:
    """Where the compiled PDF of `main_tex` is (or will be)."""
    return _build_file(project_dir, main_tex, ".pdf")


def revise_pdf_path_for(project_dir: Path, main_tex: str) -> Path:
    """Where the colored Revise Mode PDF of `main_tex` is (or will be)."""
    return project_dir.resolve() / BUILD_DIR / f"{Path(main_tex).stem}_revise.pdf"


def _tail_excerpt(text: str, limit: int = 2000) -> str:
    """Return the last `limit` characters starting on a clean line boundary."""
    if len(text) <= limit:
        return text
    tail = text[-limit:]
    nl = tail.find("\n")
    return tail[nl + 1 :] if 0 <= nl < len(tail) - 1 else tail


def log_path_for(project_dir: Path, main_tex: str) -> Path:
    """Where the LaTeX log of `main_tex` is (or will be)."""
    return _build_file(project_dir, main_tex, ".log")


_HEX_COLOR_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")


def inject_revise_preamble(diff_tex: str, color_hex: str, show_deletions: bool) -> str:
    """Inject LeafGit Revise Mode color/deletion macros into latexdiff output."""
    match = _HEX_COLOR_RE.fullmatch(color_hex.strip())
    hex_code = match.group(1).upper() if match else "1D4ED8"
    deletion_block = (
        "\\IfFileExists{ulem.sty}{\\RequirePackage[normalem]{ulem}}{}\n"
        "\\ifdefined\\sout\n"
        "  \\renewcommand{\\DIFdel}[1]{{\\color{red}\\sout{#1}}}\n"
        "\\else\n"
        "  \\renewcommand{\\DIFdel}[1]{{\\color{red}[#1]}}\n"
        "\\fi\n"
        if show_deletions
        else "\\renewcommand{\\DIFdel}[1]{}\n"
    )
    override = (
        "% LEAFGIT REVISE MODE OVERRIDE\n"
        "\\RequirePackage{xcolor}\n"
        f"\\definecolor{{leafgitrevise}}{{HTML}}{{{hex_code}}}\n"
        "\\renewcommand{\\DIFadd}[1]{{\\color{leafgitrevise}#1}}\n"
        f"{deletion_block}"
    )
    marker = "\\begin{document}"
    if marker in diff_tex:
        return diff_tex.replace(marker, override + marker, 1)
    return override + diff_tex


def _prepare_revise_diff_tex(
    root: Path, main_tex: str, options: ReviseDiffOptions, timeout: int
) -> str:
    """Generate `build/<stem>_revise.tex` via `git archive` + `latexdiff --flatten`."""
    try:
        archive = subprocess.run(
            [
                "git",
                "--no-optional-locks",
                "-C",
                str(root),
                "archive",
                "--format=tar",
                options.baseline_sha,
            ],
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"git archive failed: {exc}") from exc
    if archive.returncode != 0:
        msg = archive.stderr.decode("utf-8", errors="replace").strip() or "git archive failed"
        raise RuntimeError(msg)

    with tempfile.TemporaryDirectory(prefix="leafgit_revise_") as tmp:
        tmp_root = Path(tmp).resolve()
        try:
            with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
                tar.extractall(tmp_root, filter="data")
        except tarfile.TarError as exc:
            raise RuntimeError(f"cannot unpack baseline archive: {exc}") from exc
        old_tex = (tmp_root / main_tex).resolve()
        if not old_tex.is_file() or not old_tex.is_relative_to(tmp_root):
            raise RuntimeError(f"{main_tex} not found in baseline {options.baseline_sha[:8]}")
        try:
            diff_proc = subprocess.run(
                ["latexdiff", "--flatten", str(old_tex), str((root / main_tex).resolve())],
                cwd=root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise RuntimeError("latexdiff is not installed") from exc
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"latexdiff timed out after {timeout}s") from exc
        if diff_proc.returncode != 0 or not diff_proc.stdout.strip():
            err = diff_proc.stderr.strip() or f"latexdiff exited with {diff_proc.returncode}"
            raise RuntimeError(err)

    prepare_build_dir(root)
    rel_out = f"{BUILD_DIR}/{Path(main_tex).stem}_revise.tex"
    out_path = root / rel_out
    out_path.write_text(
        inject_revise_preamble(diff_proc.stdout, options.color_hex, options.show_deletions),
        encoding="utf-8",
    )
    return rel_out


def prepare_build_dir(root: Path) -> None:
    """Create `build/` with a copy of the source folders: `\\include` writes one .aux per file."""
    out = root / BUILD_DIR
    out.mkdir(exist_ok=True)
    # Git ignores the folder by itself, so a paper whose .gitignore predates `build/` never
    # commits its PDF and aux files in an automatic backup.
    ignore = out / ".gitignore"
    if not ignore.exists():
        ignore.write_text("*\n", encoding="utf-8")
    for folder, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if d not in _CLEAN_SKIP_DIRS and d != BUILD_DIR]
        base = Path(folder)
        if base != root and any(name.endswith(".tex") for name in names):
            (out / base.relative_to(root)).mkdir(parents=True, exist_ok=True)


def _tracked_files(root: Path) -> set[str]:
    """Paths Git tracks, so that a build clean never deletes a file the author committed."""
    try:
        proc = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(root), "ls-files", "-z"],
            capture_output=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return set()
    if proc.returncode != 0:
        return set()
    return {name for name in proc.stdout.decode("utf-8", errors="replace").split("\0") if name}


def _is_output(name: str) -> bool:
    """A compiled PDF or its SyncTeX map: what the preview shows, not what breaks a build."""
    lower = name.lower()
    return lower.endswith((".pdf", ".synctex.gz", ".synctex"))


def clean_build_files(project_dir: Path, *, keep_outputs: bool = False) -> dict[str, object]:
    """Delete the files a build leaves behind ("Recompile from scratch" in Overleaf).

    Stale `.aux`/`.bbl` files make LaTeX fail on a paper that is correct. Only untracked build
    outputs go: tracked files, PDF figures the sources include, and `.bbl` files of a paper with
    no `.bib` stay. Folders such as `.git` and `others/` are never entered. `keep_outputs`
    keeps the compiled PDFs and their SyncTeX maps (a branch switch: the preview stays until the
    next compile, as in Overleaf).
    """
    from leafgit.overleaf_wrapper import referenced_pdfs

    root = project_dir.resolve()
    tracked = _tracked_files(root)
    has_bib = any(root.rglob("*.bib"))
    figures = referenced_pdfs(root)
    removed: list[str] = []
    freed = 0
    out = root / BUILD_DIR
    if out.is_dir() and not out.is_symlink():
        for path in sorted(out.rglob("*"), reverse=True):  # files before their folders
            rel = path.relative_to(root).as_posix()
            if path.is_dir() and not path.is_symlink():
                with contextlib.suppress(OSError):  # a tracked file keeps its folder
                    path.rmdir()
            elif rel not in tracked and not (keep_outputs and _is_output(path.name)):
                freed += path.lstat().st_size
                path.unlink()
                removed.append(rel)
        with contextlib.suppress(OSError):
            out.rmdir()
    for folder, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if d not in _CLEAN_SKIP_DIRS and d != BUILD_DIR]
        base = Path(folder)
        for name in names:
            path = base / name
            rel = path.relative_to(root).as_posix()
            lower = name.lower()
            if path.is_symlink() or not path.is_file() or rel in tracked:
                continue
            if keep_outputs and _is_output(name):
                continue
            if lower.endswith(".bbl"):
                wanted = has_bib
            elif lower.endswith(".pdf"):
                wanted = path.with_suffix(".tex").is_file() and rel not in figures
            else:
                wanted = lower.endswith(BUILD_SUFFIXES)
            if wanted:
                freed += path.stat().st_size
                path.unlink()
                removed.append(rel)
        for name in list(dirs):
            if name.startswith("_minted-") and (base / name).is_dir():
                shutil.rmtree(base / name, ignore_errors=True)
                dirs.remove(name)
                removed.append(f"{(base / name).relative_to(root).as_posix()}/")
    return {"removed": sorted(removed), "count": len(removed), "bytes": freed}


_STALE_AUX_RE = re.compile(
    r"(?:build/[^\s:]+\.(?:aux|bbl|toc|out|nav)|File ended while scanning use of)",
    re.IGNORECASE,
)


def _has_stale_aux_error(text: str) -> bool:
    return bool(_STALE_AUX_RE.search(text))


_LOCKS_GUARD = threading.Lock()
_BUILD_LOCKS: dict[str, threading.Lock] = {}


def _build_lock(project_dir: Path) -> threading.Lock:
    key = str(project_dir.resolve())
    with _LOCKS_GUARD:
        return _BUILD_LOCKS.setdefault(key, threading.Lock())


class LatexCompiler:
    """Executes TeX Live engines (pdflatex, xelatex, lualatex, latexmk) locally."""

    def _build_command(self, engine: str, main_tex: str) -> list[str]:
        if engine not in SUPPORTED_ENGINES:
            raise ValueError(f"Unsupported LaTeX engine: {engine}")
        if engine == "latexmk":
            return [
                "latexmk",
                "-pdf",
                "-synctex=1",
                "-interaction=nonstopmode",
                "-file-line-error",
                main_tex,
            ]
        return [engine, "-synctex=1", "-interaction=nonstopmode", "-file-line-error", main_tex]

    def _run_compile(
        self,
        root: Path,
        target_tex: str,
        engine: str,
        timeout: int,
        highlight: bool,
        mode: Literal["clean", "revise"],
        start: float,
    ) -> CompileResult:
        def _failure(message: str, file: str | None = None) -> CompileResult:
            return CompileResult(
                success=False,
                engine=engine,
                mode=mode,
                duration_ms=int((time.monotonic() - start) * 1000),
                errors=[CompileErrorItem(file=file, message=message)],
            )

        cmd = self._build_command(engine, target_tex)
        use_latexmk = engine == "latexmk"
        if not use_latexmk and shutil.which("latexmk"):
            # One engine pass leaves citations and references as [?]: bibtex/biber, a manual
            # `thebibliography`, \ref and the contents all need further runs.
            # -norc: choosing an engine must not start executing a project's latexmkrc.
            cmd = [
                "latexmk",
                "-norc",
                _LATEXMK_ENGINE_FLAG[engine],
                *self._build_command("latexmk", target_tex)[2:],
            ]
            use_latexmk = True
        if use_latexmk:
            # -g: run even if the sources are unchanged, so an option or a newly installed
            # package takes effect and an old failure is not repeated from memory.
            extra = ["-g", f"-usepretex={_HIGHLIGHT}"] if highlight else ["-g"]
            cmd[-1:-1] = extra
        prepare_build_dir(root)
        flag = "-outdir" if use_latexmk else "-output-directory"
        cmd.insert(-1, f"{flag}={BUILD_DIR}")
        try:
            proc = subprocess.run(
                cmd,
                cwd=root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError:
            return _failure(f"LaTeX engine '{engine}' is not installed.")
        except subprocess.TimeoutExpired:
            return _failure(f"Compilation timed out after {timeout}s.")

        log_path = log_path_for(root, target_tex)
        log_content = (
            log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
        )
        combined = f"{proc.stdout}\n{proc.stderr}\n{log_content}".strip()
        # The .log describes the final pass only. stdout repeats it, and latexmk's also holds
        # "undefined reference" warnings that a later pass resolves.
        errors, warnings = parse_latex_log(log_content or combined)
        if proc.returncode != 0 and not errors:
            errors, _ = parse_latex_log(combined)

        pdf_candidate = pdf_path_for(root, target_tex)
        success = proc.returncode == 0 and pdf_candidate.exists()
        duration_ms = int((time.monotonic() - start) * 1000)

        return CompileResult(
            success=success,
            pdf_path=str(pdf_candidate) if success else None,
            engine=engine,
            mode=mode,
            duration_ms=duration_ms,
            errors=errors,
            warnings=warnings,
            raw_log_excerpt=_tail_excerpt(combined, 2000),
        )

    def compile(
        self,
        project_dir: Path,
        main_tex: str = "main.tex",
        engine: str = "pdflatex",
        timeout: int = 120,
        clean: bool = False,
        highlight: bool = False,
        revise_diff: ReviseDiffOptions | None = None,
    ) -> CompileResult:
        """Compile one folder at a time: two runs in one `build/` spoil each other's files
        (a second click on Compile, Ctrl+S right after it, an agent compiling meanwhile)."""
        with _build_lock(project_dir):
            return self._compile(
                project_dir, main_tex, engine, timeout, clean, highlight, revise_diff
            )

    def _compile(
        self,
        project_dir: Path,
        main_tex: str,
        engine: str,
        timeout: int,
        clean: bool,
        highlight: bool,
        revise_diff: ReviseDiffOptions | None,
    ) -> CompileResult:
        """Compile main_tex inside project_dir and return structured diagnostics.

        `clean` first deletes the files an earlier build left (see `clean_build_files`).
        `highlight` colours citations and references and adds bookmarks (needs latexmk).
        `revise_diff` runs `latexdiff --flatten` against a locked submission and writes
        `build/<stem>_revise.pdf` without touching author `.tex` files; falls back cleanly
        to a normal compile with a warning if diff generation or compilation fails.
        """
        start = time.monotonic()
        root = project_dir.resolve()
        tex_path = root / main_tex
        if not tex_path.is_file():
            return CompileResult(
                success=False,
                engine=engine,
                duration_ms=int((time.monotonic() - start) * 1000),
                errors=[CompileErrorItem(file=main_tex, message=f"File not found: {main_tex}")],
            )

        if clean:
            clean_build_files(root)

        if revise_diff is not None:
            try:
                revise_tex = _prepare_revise_diff_tex(root, main_tex, revise_diff, timeout)
            except RuntimeError as exc:
                fallback = self._run_compile(
                    root, main_tex, engine, timeout, highlight, "clean", start
                )
                fallback.warnings.insert(
                    0,
                    CompileErrorItem(
                        file=main_tex,
                        message=f"Revise diff unavailable ({exc}); compiled clean PDF instead.",
                        severity="warning",
                    ),
                )
                return fallback

            revise_res = self._run_compile(
                root, revise_tex, engine, timeout, highlight, "revise", start
            )
            if revise_res.success:
                return revise_res
            fallback = self._run_compile(root, main_tex, engine, timeout, highlight, "clean", start)
            fallback.warnings.insert(
                0,
                CompileErrorItem(
                    file=main_tex,
                    message="Revise diff compile failed; fell back to clean compile.",
                    severity="warning",
                ),
            )
            return fallback

        res = self._run_compile(root, main_tex, engine, timeout, highlight, "clean", start)
        if not res.success and not clean and _has_stale_aux_error(res.raw_log_excerpt):
            clean_build_files(root)
            res = self._run_compile(root, main_tex, engine, timeout, highlight, "clean", start)
        return res
