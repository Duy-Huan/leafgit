"""Python wrapper around dylantmoore/overleaf-cli for Overleaf Free sync."""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from leafgit.fsutil import atomic_write_bytes

AUTH_ERROR_MARKERS = (
    "401",
    "unauthorized",
    "session expired",
    "not logged in",
    "not authenticated",
    "invalid cookie",
    "login required",
)

IGNORED_DIRS = {
    ".git",
    ".agents",  # agent memory, tickets and skills: never for co-authors
    ".claude",
    ".leafgit",
    ".config",  # LeafGit's project file (manifest.py): not part of the paper
    "build",  # LaTeX build outputs (see compiler.BUILD_DIR)
    ".paper_materials",
    ".ref",  # PDFs of the references (refs.py): on this computer only
    "skills",
    "__pycache__",
    ".venv",
    "node_modules",
}
# overleaf-cli says "Run: overleaf login", a command LeafGit does not put on PATH.
OVERLEAF_SIGN_IN = (
    "Overleaf is not signed in, or the session expired. Sign in under Settings > Accounts "
    "in the Web UI, or run `lgit auth overleaf`."
)
IGNORED_SUFFIXES = {
    ".aux",
    ".bbl",
    ".blg",
    ".fdb_latexmk",
    ".fls",
    ".log",
    ".out",
    ".pdf",
    ".synctex.gz",
    ".toc",
    ".lof",
    ".lot",
    ".nav",
    ".snm",
    ".xdv",
}
TEXT_SUFFIXES = {
    ".tex",
    ".bib",
    ".bst",
    ".cls",
    ".sty",
    ".txt",
    ".md",
    ".csv",
    ".json",
    ".yaml",
    ".yml",
    ".tikz",
}


# The socket never opened, so nothing was sent: the command is safe to run again.
_NOT_CONNECTED = "Socket connection timeout"
_CONNECT_ATTEMPTS = 3
# A dropped request may have reached the server, so only reads are repeated for it.
_READ_ONLY = {"projects", "files", "tree", "read", "zip"}

# Overleaf refuses longer documents, leaving an empty one behind.
MAX_DOC_CHARS = 2 * 1024 * 1024
DATA_DIR = "others"  # data of a project, at its top level: kept in Git, never on Overleaf
AGENT_NOTES = {"AGENT.md", "AGENTS.md", "CLAUDE.md"}  # for agents, not for co-authors


def _is_private(parts: tuple[str, ...]) -> bool:
    """Whether sync never reads or writes this repo path."""
    if len(parts) == 1 and parts[0] in AGENT_NOTES:
        return True
    return bool(parts) and (parts[0] == DATA_DIR or any(part in IGNORED_DIRS for part in parts))


_GRAPHICS_RE = re.compile(r"\\includegraphics\*?\s*(?:\[[^\]]*\])?\s*\{((?:[^{}]|\{[^{}]*\})+)\}")
_PICTURES = (".pdf", ".png", ".jpg", ".jpeg", ".eps", ".svg")
_GRAPHICSPATH_RE = re.compile(r"\\graphicspath\s*\{((?:\s*\{[^}]*\})+)\s*\}")
_COMMENT_RE = re.compile(r"(?<!\\)%.*")

_REDACTED_FLAGS = {"--cookie", "--content"}


def is_ignored_path(rel_posix: str) -> bool:
    """Return True for paths intentionally excluded from Overleaf sync."""
    rel = Path(rel_posix)
    return (
        _is_private(rel.parts)
        or rel.name.endswith(".synctex.gz")
        or rel.suffix.lower() in IGNORED_SUFFIXES
    )


def source_files(root: Path) -> list[str]:
    """Relative paths of the files a person or agent writes: no build outputs or hidden folders."""
    found = []
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if any(part in IGNORED_DIRS for part in rel.parts) or path.is_symlink():
            continue
        if not path.is_file():
            continue
        if path.suffix.lower() == ".pdf":
            if path.with_suffix(".tex").is_file():
                continue  # the compiled paper; other PDFs are figures
        elif path.name.lower().endswith(tuple(IGNORED_SUFFIXES)):
            continue
        found.append(rel.as_posix())
    return found


def referenced_pdfs(root: Path) -> set[str]:
    """PDF figures the LaTeX sources include: unlike build outputs, Overleaf needs them."""
    root = root.resolve()
    sources = [
        (path, _COMMENT_RE.sub("", path.read_text(encoding="utf-8", errors="replace")))
        for path in root.rglob("*.tex")
        if path.is_file() and not _is_private(path.relative_to(root).parts)
    ]
    prefixes = [""]
    for _, text in sources:
        for group in _GRAPHICSPATH_RE.findall(text):
            prefixes += re.findall(r"\{([^}]*)\}", group)
    found: set[str] = set()
    for source, text in sources:
        for name in _GRAPHICS_RE.findall(text):
            wanted = re.sub(r"[{}]", "", name).strip()  # `{{plot.v1}.pdf}`
            if not wanted.lower().endswith(_PICTURES):
                wanted += ".pdf"
            if not wanted.lower().endswith(".pdf"):
                continue
            for base in (root, source.parent):
                for prefix in prefixes:
                    target = (base / prefix / wanted).resolve()
                    if target.is_relative_to(root) and target.is_file():
                        rel = target.relative_to(root)
                        if not _is_private(rel.parts):
                            found.add(rel.as_posix())
    return found


def prune_empty_dirs(root: Path, keep: set[str] | None = None) -> None:
    for directory in sorted(
        (p for p in root.rglob("*") if p.is_dir() and not p.is_symlink()),
        key=lambda p: len(p.parts),
        reverse=True,
    ):
        rel_parts = directory.relative_to(root).parts
        if _is_private(rel_parts) or "/".join(rel_parts) in (keep or ()):
            continue
        if not any(directory.iterdir()):
            directory.rmdir()


def withheld_files(root: Path) -> set[str]:
    """Files Git ignores and does not track: they never go to Overleaf.

    PDF figures the sources include are the exception, as Overleaf needs them to compile.
    """
    proc = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", "--others", "--ignored", "--exclude-standard"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="surrogateescape",
        check=False,
    )
    if proc.returncode != 0:
        dot_git = root / ".git"
        if dot_git.is_file() or (dot_git / "HEAD").is_file():
            # A repository Git cannot read: sending anything could send a secret.
            raise OverleafCommandError(f"git ls-files failed: {proc.stderr[:200]}")
        return set()  # not a Git repository
    found: set[str] = set()
    for entry in filter(None, proc.stdout.split("\0")):
        if entry.endswith("/"):  # a nested repository is listed as a whole
            found.update(p.relative_to(root).as_posix() for p in (root / entry).rglob("*"))
        else:
            found.add(entry)
    return found - referenced_pdfs(root)


def _redact_cmd(cmd: list[str]) -> list[str]:
    """Mask sensitive flag values (e.g. cookies, document bodies) before formatting error text."""
    redacted: list[str] = []
    hide_next = False
    for part in cmd:
        if hide_next:
            redacted.append("<redacted>")
            hide_next = False
            continue
        redacted.append(part)
        if part in _REDACTED_FLAGS:
            hide_next = True
    return redacted


def is_local_only(rel_posix: str) -> bool:
    """Repository files Overleaf does not keep; mirroring a snapshot must not delete them."""
    parts = Path(rel_posix).parts
    if any(part.startswith(".") for part in parts) or parts[:1] == (DATA_DIR,):
        return True
    return rel_posix in {"README.md", "LICENSE", *AGENT_NOTES}


def _validate_project_id(project_id: str) -> str:
    clean = project_id.strip()
    if clean in ("", "local_only"):
        raise OverleafCommandError("This project is not linked to an Overleaf project.")
    if clean.startswith("-") or any(ch.isspace() for ch in clean):
        raise ValueError(f"Invalid Overleaf project ID: {project_id!r}")
    return clean


class WorktreeParity(BaseModel):
    """Comparison between local Git worktree files and remote Overleaf files."""

    in_sync: bool
    matched: list[str] = Field(default_factory=list)
    only_local: list[str] = Field(default_factory=list)
    only_remote: list[str] = Field(default_factory=list)


class OverleafError(Exception):
    """Base exception for Overleaf CLI operations."""


class OverleafAuthError(OverleafError):
    """Raised when the Overleaf session cookie is missing or expired."""


class OverleafCommandError(OverleafError):
    """Raised when an overleaf-cli command fails."""


class OverleafClient:
    """Subprocess wrapper for the `overleaf` CLI (dylantmoore/overleaf-cli)."""

    def __init__(
        self, binary: str = "overleaf", timeout: int = 120, home: Path | None = None
    ) -> None:
        self.binary = binary
        self.home = home  # where overleaf-cli keeps its session, when not the real home
        self.timeout = timeout
        self.skipped: list[str] = []  # files the last push could not place
        self.folders: dict[str, str] = {}  # folder path -> id, from the last list_files()
        self.too_large: list[str] = []  # documents the last push left out for their size
        self.stale: list[str] = []  # changed on Overleaf since the caller read them

    def _run(self, args: list[str], stdin: str | None = None) -> str:
        for _ in range(_CONNECT_ATTEMPTS - 1):
            try:
                return self._run_once(args, stdin)
            except OverleafCommandError as exc:
                dropped_read = args[0] in _READ_ONLY and "fetch failed" in str(exc)
                if _NOT_CONNECTED not in str(exc) and not dropped_read:
                    raise
        return self._run_once(args, stdin)

    def _run_once(self, args: list[str], stdin: str | None) -> str:
        cmd = [self.binary, *args]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                input=stdin,
                timeout=self.timeout,
                check=False,
                env={**os.environ, "HOME": str(self.home)} if self.home else None,
            )
        except FileNotFoundError as exc:
            raise OverleafCommandError(
                f"overleaf-cli binary '{self.binary}' not found in PATH."
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise OverleafCommandError(
                f"overleaf-cli command timed out after {self.timeout}s."
            ) from exc
        except OSError as exc:
            raise OverleafCommandError(f"Failed to execute overleaf-cli: {exc}") from exc

        combined = f"{proc.stdout}\n{proc.stderr}".lower()
        if proc.returncode != 0:
            if any(marker in combined for marker in AUTH_ERROR_MARKERS):
                raise OverleafAuthError(OVERLEAF_SIGN_IN)
            raise OverleafCommandError(
                proc.stderr.strip() or proc.stdout.strip() or f"Command failed: {_redact_cmd(cmd)}"
            )
        return proc.stdout.strip()

    def _parse_json(self, output: str) -> Any:
        try:
            return json.loads(output)
        except json.JSONDecodeError as exc:
            raise OverleafCommandError(f"Invalid JSON from overleaf-cli: {output[:200]}") from exc

    def _extract_list(self, data: Any, key: str) -> list[dict[str, Any]]:
        if isinstance(data, dict) and key not in data:
            raise OverleafCommandError(f"overleaf-cli response has no '{key}' list.")
        items = data[key] if isinstance(data, dict) else data
        if not isinstance(items, list):
            raise OverleafCommandError(f"Unexpected JSON structure from overleaf-cli for '{key}'.")
        return [item for item in items if isinstance(item, dict)]

    def login_cookie(self, cookie: str) -> dict[str, Any]:
        """Authenticate headless overleaf-cli using an overleaf_session2 cookie."""
        output = self._run(["login", "--cookie", "-"], stdin=cookie)
        try:
            parsed = json.loads(output)
            return dict(parsed) if isinstance(parsed, dict) else {"status": "ok", "data": parsed}
        except json.JSONDecodeError:
            return {"status": "ok", "output": output}

    def list_projects(self) -> list[dict[str, Any]]:
        """List Overleaf projects accessible by the current session."""
        return self._extract_list(self._parse_json(self._run(["projects"])), "projects")

    def create_project(self, name: str) -> str:
        """A new blank project on the account (only the author may ask); return its ID."""
        if not name.strip() or name.startswith("-"):
            raise ValueError(f"Invalid Overleaf project name: {name!r}")
        data = self._parse_json(self._run(["create-project", name.strip()]))
        found = data.get("project_id") or data.get("_id") if isinstance(data, dict) else None
        if not found:
            raise OverleafCommandError("Overleaf did not say which project it created.")
        return _validate_project_id(str(found))

    def check_session(self) -> bool:
        """Return True if the current Overleaf session is valid, False if expired."""
        try:
            self.list_projects()
            return True
        except OverleafAuthError:
            return False

    def list_files(self, project_id: str) -> list[dict[str, Any]]:
        """List remote files, with ids when the CLI can report the project tree."""
        clean_id = _validate_project_id(project_id)
        self.folders = {}
        if (entries := self._tree(clean_id)) is not None:
            return entries
        data = self._parse_json(self._run(["files", clean_id]))
        # dylantmoore/overleaf-cli answers {"entities": [{"path", "type"}]} without ids.
        key = "entities" if isinstance(data, dict) and "entities" in data else "files"
        return self._extract_list(data, key)

    def _tree(self, project_id: str) -> list[dict[str, Any]] | None:
        """Files from `tree` (added by packaging/patch_overleaf_cli.py), or None without it."""
        try:
            data = self._parse_json(self._run(["tree", project_id]))
        except OverleafCommandError as exc:
            if "Unknown command" not in str(exc):
                raise  # a real failure must not silently drop the folder ids
            return None
        if not isinstance(data, dict) or "rootFolderId" not in data:
            return None
        entries = self._extract_list(data, "entries")
        self.folders = {"": str(data["rootFolderId"])}
        self.folders.update({e["path"]: str(e["id"]) for e in entries if e["type"] == "folder"})
        return [e for e in entries if e["type"] != "folder"]

    def _ensure_folder(self, project_id: str, folder: str) -> str | None:
        """Return the id of a remote folder, creating it; None if the tree is unknown."""
        if folder in self.folders or not self.folders:
            return self.folders.get(folder)
        parent, _, name = folder.rpartition("/")
        parent_id = self._ensure_folder(project_id, parent)
        args = ["create-folder", project_id, name, "--parent", str(parent_id)]
        data = self._parse_json(self._run(args))
        if not isinstance(data, dict) or not data.get("_id"):
            raise OverleafCommandError(f"Overleaf did not create folder '{folder}'.")
        self.folders[folder] = str(data["_id"])
        return self.folders[folder]

    @staticmethod
    def delete_args(project_id: str, item: dict[str, Any]) -> list[str] | None:
        """The command removing a listed remote file, or None if it carries no usable id."""
        entity_id = str(item.get("id") or "").strip()
        if not entity_id or entity_id.startswith("-"):
            return None
        command = "delete-file" if item.get("type") == "file" else "delete-doc"
        return [command, project_id, entity_id]

    def pull(self, project_id: str, dest_dir: Path, mirror: bool = True) -> list[str]:
        """Download Overleaf project archive and mirror it into dest_dir for worktree parity."""
        clean_id = _validate_project_id(project_id)
        dest_root = dest_dir.resolve()
        dest_root.mkdir(parents=True, exist_ok=True)
        extracted: set[str] = set()

        with tempfile.TemporaryDirectory(prefix="leafgit_ol_") as tmpdir:
            zip_path = Path(tmpdir) / "project.zip"
            self._run(["zip", clean_id, "-o", str(zip_path)])

            try:
                zf_ctx = zipfile.ZipFile(zip_path, "r")
            except (zipfile.BadZipFile, OSError) as exc:
                raise OverleafCommandError(f"Invalid Overleaf archive: {exc}") from exc

            with zf_ctx as zf:
                if mirror and not any(not info.is_dir() for info in zf.infolist()):
                    raise OverleafCommandError("Overleaf archive is empty; nothing was changed.")
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    if stat.S_ISLNK(info.external_attr >> 16):
                        raise OverleafCommandError(f"Unsafe symlink in archive: {info.filename}")
                    rel_parts = Path(info.filename).parts
                    if _is_private(rel_parts):
                        continue
                    target = (dest_root / info.filename).resolve()
                    if not target.is_relative_to(dest_root):
                        raise OverleafCommandError(f"Unsafe zip path detected: {info.filename}")
                    atomic_write_bytes(target, zf.read(info.filename))
                    extracted.add(target.relative_to(dest_root).as_posix())

        if mirror:
            for existing in self._collect_local_files(dest_root):
                rel_posix = existing.relative_to(dest_root).as_posix()
                if rel_posix not in extracted and not is_local_only(rel_posix):
                    existing.unlink()
            prune_empty_dirs(dest_root)

        return sorted(extracted)

    def _upload(self, project_id: str, local_file: Path, parent: list[str]) -> bool:
        """overleaf-cli exits 0 even when the server rejects an upload: read the answer."""
        data = self._parse_json(self._run(["upload", project_id, str(local_file), *parent]))
        return isinstance(data, dict) and data.get("success") is True

    def _collect_local_files(self, src_root: Path, files: list[str] | None = None) -> list[Path]:
        if files is not None:
            resolved_files: list[Path] = []
            for rel in files:
                target = (src_root / rel).resolve()
                if not target.is_relative_to(src_root):
                    raise OverleafCommandError(f"Unsafe file path outside project: {rel}")
                if not target.is_file():
                    raise OverleafCommandError(f"Local file not found: {rel}")
                resolved_files.append(src_root / rel)
            return resolved_files
        collected: list[Path] = []
        for path in sorted(src_root.rglob("*")):
            if not path.is_file():
                continue
            rel_path = path.relative_to(src_root)
            if is_ignored_path(rel_path.as_posix()):
                continue
            collected.append(path)
        return collected

    def check_parity(self, project_id: str, local_dir: Path) -> WorktreeParity:
        """Compare local Git worktree files against remote Overleaf files."""
        clean_id = _validate_project_id(project_id)
        src_root = local_dir.resolve()
        local_set = {
            p.relative_to(src_root).as_posix() for p in self._collect_local_files(src_root)
        } - withheld_files(src_root)
        remote_files = self.list_files(clean_id)
        remote_set = {
            path
            for item in remote_files
            if (path := str(item.get("path", "")).lstrip("/")) and not is_ignored_path(path)
        }
        matched = sorted(local_set & remote_set)
        only_local = sorted(local_set - remote_set)
        only_remote = sorted(remote_set - local_set)
        return WorktreeParity(
            in_sync=not only_local and not only_remote,
            matched=matched,
            only_local=only_local,
            only_remote=only_remote,
        )

    def _edit(self, project_id: str, rel_posix: str, content: str, known: bytes | None) -> None:
        """Replace a document's text, only if it still holds `known` when that is given."""
        args = ["edit", project_id, rel_posix]
        # stdin, because argv rejects arguments larger than 128 KiB
        if known is None:
            self._run(args, stdin=content)
            return
        with tempfile.NamedTemporaryFile(prefix="leafgit_expect_") as expect:
            expect.write(known)
            expect.flush()
            # Added by packaging/patch_overleaf_cli.py, which checks before it writes.
            self._run([*args, "--expect-file", expect.name], stdin=content)

    def _send(
        self,
        project_id: str,
        local_file: Path,
        rel_posix: str,
        exists: bool,
        known: bytes | None = None,
    ) -> bool:
        """Create or replace one remote file; False if Overleaf cannot take it."""
        is_text = local_file.suffix.lower() in TEXT_SUFFIXES
        content = ""
        if is_text:
            try:
                content = local_file.read_text(encoding="utf-8")
            except UnicodeDecodeError as exc:
                raise OverleafCommandError(
                    f"Text file '{rel_posix}' is not valid UTF-8: {exc}"
                ) from exc
            if len(content) > MAX_DOC_CHARS:
                self.too_large.append(rel_posix)
                return False
        folder, _, name = rel_posix.rpartition("/")
        parent: list[str] = []
        # An existing document is edited by path; anything else needs its folder's id.
        if folder and not (is_text and exists):
            folder_id = self._ensure_folder(project_id, folder)
            if folder_id is None:
                return False
            parent = ["--parent", folder_id]
        if not is_text:
            return self._upload(project_id, local_file, parent)
        if not exists:
            self._run(["create-doc", project_id, name, *parent])
        self._edit(project_id, rel_posix, content, known)
        return True

    def push(
        self,
        project_id: str,
        src_dir: Path,
        files: list[str] | None = None,
        mirror: bool = True,
        expected: dict[str, bytes] | None = None,
    ) -> list[str]:
        """Push local LaTeX and asset files to Overleaf, mirroring deletions when mirror=True.

        `expected` holds what the caller last read from Overleaf. A document that no longer
        matches it, or a file deleted there since, is left alone and listed in `stale`.
        """
        clean_id = _validate_project_id(project_id)
        src_root = src_dir.resolve()
        remote_files = self.list_files(clean_id)
        remote_by_path = {
            str(item.get("path", "")).lstrip("/"): item for item in remote_files if item.get("path")
        }

        self.skipped = []
        self.too_large = []
        self.stale = []
        local_files = self._collect_local_files(src_root, files)
        withheld: set[str] = set()
        if files is None:
            local_files += [src_root / rel for rel in sorted(referenced_pdfs(src_root))]
            withheld = withheld_files(src_root)
            local_files = [
                p for p in local_files if p.relative_to(src_root).as_posix() not in withheld
            ]
        local_rel_set = set(withheld)  # an ignored file is not deleted on Overleaf either
        pushed: list[str] = []
        for local_file in local_files:
            rel_posix = local_file.relative_to(src_root).as_posix()
            local_rel_set.add(rel_posix)
            exists = rel_posix in remote_by_path
            if expected is not None and not exists and rel_posix in expected:
                self.stale.append(rel_posix)  # deleted there: do not bring it back
                continue
            places = {parent.as_posix() for parent in Path(rel_posix).parents}
            if (
                rel_posix in self.folders
                or not places.isdisjoint(remote_by_path)
                or any(path.startswith(f"{rel_posix}/") for path in remote_by_path)
            ):
                self.skipped.append(rel_posix)  # a file there where this needs a folder, or so
                continue
            # A document the caller has not seen must still be empty.
            known = None if expected is None else expected.get(rel_posix, b"")
            try:
                sent = self._send(clean_id, local_file, rel_posix, exists, known)
            except OverleafCommandError as exc:
                if "CHANGED_ON_OVERLEAF" in str(exc):
                    self.stale.append(rel_posix)
                    continue
                raise OverleafCommandError(f"{rel_posix}: {exc}") from exc
            if not sent:
                self.skipped.append(rel_posix)
                continue
            pushed.append(rel_posix)

        if mirror and files is None:
            for remote_path, item in remote_by_path.items():
                if remote_path in local_rel_set or is_ignored_path(remote_path):
                    continue
                if args := self.delete_args(clean_id, item):
                    self._run(args)

        return sorted(pushed)
